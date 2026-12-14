"""Кабинет (01.12): учётки, аналитика, ИИ-аналитик — разбор значений, расчёты и защита запросов нейросети."""
import asyncio
from datetime import date

import pytest
from fastapi import HTTPException

from services.panel import accounts, ai, analytics


def test_account_fields_whitelist_and_types():
    assert accounts.parse("term", "6") == ("term = $2::sales.term", "6")
    assert accounts.parse("platform", "пк")[1] == "пк"
    assert accounts.parse("slot1_from", "2026-12-01")[1] == date(2026, 12, 1)
    assert accounts.parse("slot2_months", "")[1] is None
    assert accounts.parse("email", "  a@b.c ")[1] == "a@b.c"
    assert accounts.parse("note", "")[1] is None
    assert accounts.parse("written_off", True)[1] is True
    for field, value in (("term", "13"), ("platform", "ps5"), ("slot1_from", "вчера"), ("activated", ""),
                         ("status", "free"), ("free_slots", "x"), ("expires_at", "2026-01-01"), ("id", 5)):
        with pytest.raises(HTTPException):
            accounts.parse(field, value)
    # колонки, которые считает триггер, руками не меняются
    assert not {"status", "free_slots", "until", "slot1_until", "expires_at", "months", "product"} & set(accounts.EDIT)


def test_buckets_and_units():
    assert analytics.unit_for(30) == "day" and analytics.unit_for(90) == "week" and analytics.unit_for(365) == "month"
    assert analytics.bucket_of(date(2026, 12, 3), "week") == date(2026, 11, 30)
    assert analytics.bucket_of(date(2026, 12, 3), "month") == date(2026, 12, 1)


def fake_facts():
    return {"sales": [{"day": date(2026, 11, 1), "shop": "GameNonStop", "n": 2, "rev": 3000, "est_n": 1, "est": 1000},
                      {"day": date(2026, 11, 2), "shop": "PREMIUM MARKET", "n": 1, "rev": None, "est_n": 0, "est": 0}],
            "spend": [{"day": date(2026, 11, 1), "shop": "GameNonStop", "kind": "presence", "amt": 500}],
            "own": [{"day": date(2026, 11, 2), "shop": "Общие", "category": "Закупка учёток", "amt": 700}],
            "traffic": [{"day": date(2026, 11, 1), "shop": "GameNonStop", "views": 100, "contacts": 10}]}


def test_totals_and_series():
    t = analytics.totals(fake_facts())
    assert t["revenue"] == 3000 and t["sales"] == 3 and t["expenses"] == 1200 and t["profit"] == 1800
    assert t["avg_check"] == 1000 and t["conversion"] == 0.3 and t["cost_per_sale"] == pytest.approx(500 / 3)
    s = analytics.series(fake_facts(), date(2026, 11, 1), date(2026, 11, 3), "day")
    assert [x["t"] for x in s] == ["2026-11-01", "2026-11-02", "2026-11-03"]
    assert s[0]["revenue"] == {"GameNonStop": 3000} and s[0]["profit"] == 2500 and s[1]["profit"] == -700
    assert s[2]["sales"] == 0
    assert analytics.totals({"sales": [], "spend": [], "own": [], "traffic": []})["conversion"] is None


def test_period_limits():
    assert analytics.period("2026-01-01", "2026-01-31") == (date(2026, 1, 1), date(2026, 1, 31))
    for a, b in (("2026-02-01", "2026-01-01"), ("x", None), ("2020-01-01", "2026-01-01")):
        with pytest.raises(HTTPException):
            analytics.period(a, b)


def test_ai_sql_only_select():
    assert ai.check_sql(" select shop, sum(revenue) from ai.sales group by 1; ") == "select shop, sum(revenue) from ai.sales group by 1"
    assert ai.check_sql("WITH m AS (SELECT 1) SELECT * FROM m").startswith("WITH")
    assert ai.check_sql("SELECT 'delete; drop' AS x")   # слова в строке — не команды
    for bad in ("DELETE FROM ai.sales", "SELECT 1; DROP TABLE x", "update sales.accounts set password = 1",
                "SELECT 1 FROM x; SELECT 2", "with x as (delete from panel.expenses returning *) select * from x",
                "SELECT set_config('role', 'agent', false)", "COPY x TO '/tmp/a'", 'SELECT "set_config"(\'role\', \'a\', true)',
                "SELECT pg_read_file('/etc/passwd')", "SELECT query_to_xml('select 1', true, true, '')",
                "SELECT current_setting('is_superuser')"):
        with pytest.raises(ValueError):
            ai.check_sql(bad)


def test_ai_loop_runs_queries_and_answers(monkeypatch):
    calls = []

    async def fake_run(d, sql):
        calls.append(sql)
        if "bad" in sql:
            raise ValueError("разрешён только один запрос SELECT")
        return {"columns": ["shop", "revenue"], "rows": [["GameNonStop", 100.0]], "more": False}

    class LLM:
        def __init__(self):
            self.n = 0

        async def chat(self, msgs, **kw):
            self.n += 1
            return ['{"sql": "select bad"}', '{"sql": "select shop, sum(revenue) from ai.sales group by 1"}',
                    '{"answer": "**99 ₽**"}', '{"answer": "**100 ₽**"}'][self.n - 1]   # второй ответ — после проверки
    monkeypatch.setattr(ai, "run_sql", fake_run)
    res = asyncio.run(ai.ask(None, LLM(), [{"role": "user", "content": "выручка?"}], date(2026, 12, 1)))
    assert res["answer"] == "**100 ₽**" and len(res["steps"]) == 2 and "error" in res["steps"][0]
    assert res["table"]["rows"] == [["GameNonStop", 100.0]]


def test_ai_does_not_answer_from_memory(monkeypatch):
    """03.12: «как биддер отработал сегодня?» → «0 смен» (смотрел не ту таблицу) и «данных нет» без единого запроса."""
    async def fake_run(d, sql):
        return {"columns": ["changes"], "rows": [[767]], "more": False}

    class LLM:
        def __init__(self, *out):
            self.out, self.seen = list(out), []

        async def chat(self, msgs, **kw):
            self.seen.append(msgs[-1]["content"])
            return self.out.pop(0)
    monkeypatch.setattr(ai, "run_sql", fake_run)
    q = [{"role": "user", "content": "как биддер отработал сегодня?"}]
    m = LLM('{"answer": "данных нет"}', '{"sql": "select changes from ai.bidder_days"}', '{"answer": "**767 смен**"}')
    res = asyncio.run(ai.ask(None, m, q, date(2026, 12, 3)))
    assert res["answer"] == "**767 смен**" and m.seen[1] == ai.NO_SQL and len(res["steps"]) == 1
    m = LLM('{"sql": "select 1"}', '{"answer": "767"}', "не JSON", *["{}"] * 9)          # проверка сорвалась — остаётся сам ответ
    assert asyncio.run(ai.ask(None, m, q, date(2026, 12, 3)))["answer"] == "767" and m.seen[2] == ai.REVIEW


def test_ai_knows_the_bidder():
    for v in ("bid_changes", "bidder_days", "bidder_runs", "bidder_decisions", "bidder_settings", "avito_by_time", "days", "item_days"):
        assert f"CREATE OR REPLACE VIEW ai.{v} AS" in ai.SCHEMA and f"ai.{v} —" in ai.TABLES
    assert "{" not in ai.SYSTEM.split("Отвечай строго JSON")[0]


def test_ai_views_hide_secrets():
    # ни почт, ни паролей, ни переписки в представлениях для нейросети
    for word in ("password", "email", "login", "chat", "body"):
        assert word not in ai.SCHEMA.split("CREATE TABLE IF NOT EXISTS panel.ai_summary")[0].lower().replace("recovery", "")
    assert "SET LOCAL ROLE panel_ai" in open(ai.__file__, encoding="utf-8").read()


def test_stock_purchase_counts_in_expenses_and_profit():
    f = fake_facts() | {"stock": [{"day": date(2026, 11, 1), "shop": "Общие", "n": 2, "unpriced": 1, "amt": 990}]}
    t = analytics.totals(f)
    assert t["stock"] == 990 and t["accounts"] == 2 and t["unpriced"] == 1
    assert t["expenses"] == 500 + 990 + 700 and t["profit"] == 3000 - 2190
    s = analytics.series(f, date(2026, 11, 1), date(2026, 11, 2), "day")
    assert s[0]["stock"] == 990 and s[0]["profit"] == 3000 - 500 - 990
    # без закупки (фильтр одного магазина) — как раньше
    assert analytics.totals(fake_facts())["stock"] == 0


def test_purchase_price_list_seeded():
    prices = dict(analytics.PURCHASE_PRICES)
    assert prices[2] == 990 and prices[4] == 1940 and prices[12] == 5700 and prices[20] == 9960 and len(prices) == 18
    assert "INSERT INTO panel.purchase_prices" in analytics.SCHEMA and "(2, 990)" in analytics.SCHEMA and "(6, 3290)" in analytics.SCHEMA
    assert "ON CONFLICT (months) DO NOTHING" in analytics.SCHEMA   # правки прайса в кабинете не затираются при перезапуске
    assert analytics.STOCK not in analytics.CATEGORIES           # вручную закупку не вносят — задвоится


def test_purchase_fee_for_usdt():
    """02.12, Леонид: «добавь 1,5% комиссию от стоимости закупа учёток — макс платит при конвертации в USDT»."""
    assert analytics.PURCHASE_FEE == 0.015 and 1 + analytics.PURCHASE_FEE == 1.015
    sales = analytics.SCHEMA.split("CREATE OR REPLACE VIEW panel.sales AS")[1].split(";")[0]
    costs = analytics.SCHEMA.split("CREATE OR REPLACE VIEW panel.account_costs AS")[1].split(";")[0]
    assert "END, 0) * 1.015 AS stock_cost" in sales
    assert "(p.price * 1.015)::numeric(12,2) AS price" in costs      # тип прежний — иначе вид не заменится
    assert "(2, 990)" in analytics.SCHEMA and "(6, 3290)" in analytics.SCHEMA                        # в прайсе — цена поставщика, без комиссии


def test_set_prices_validation():
    class DB:
        def acquire(self):
            raise AssertionError("до базы не дошло")
    for items in ([{"months": 2, "price": 990}, {"months": 2, "price": 1}], [{"months": 0, "price": 1}],
                  [{"months": 2, "price": -5}]):
        with pytest.raises(HTTPException):
            asyncio.run(analytics.set_prices(analytics.Prices(items=items), u=None, d=DB()))


def test_tax_on_ip_payments():
    f = fake_facts() | {"stock": [], "tax": [{"day": date(2026, 11, 1), "shop": "GameNonStop", "amt": 120}]}
    t = analytics.totals(f)
    assert t["tax"] == 120 and t["expenses"] == 500 + 120 + 700 and t["profit"] == 3000 - 1320
    s = analytics.series(f, date(2026, 11, 1), date(2026, 11, 2), "day")
    assert s[0]["tax"] == 120 and s[0]["profit"] == 3000 - 500 - 120
    assert analytics.TAX_RATE == 0.06 and set(analytics.TAX_PAY) == {"ИП", "Крипта (Platega)"}
    assert "'Налог 6% (ИП)'" in ai.SCHEMA and "pay IN ('ИП', 'Крипта (Platega)')" in ai.SCHEMA


def test_acquiring_is_own_expense_line():
    """02.12, Леонид: «добавь ещё на оплату по ИП 0,7% на эквайринг, отдельной статьей затрат»."""
    f = fake_facts() | {"stock": [], "tax": [{"day": date(2026, 11, 1), "shop": "GameNonStop", "amt": 120}],
                        "acq": [{"day": date(2026, 11, 1), "shop": "GameNonStop", "amt": 14}]}
    t = analytics.totals(f)
    assert t["acq"] == 14 and t["expenses"] == 500 + 120 + 14 + 700 and t["profit"] == 3000 - 1334
    s = analytics.series(f, date(2026, 11, 1), date(2026, 11, 2), "day")
    assert s[0]["acq"] == 14 and s[0]["profit"] == 3000 - 500 - 134
    by = {n["key"]: n for n in analytics.spend_tree(f, [])}
    assert list(by) == ["avito", "tax", "acq", "own"] and by["acq"]["label"] == "Эквайринг 0,7% (ИП)" and by["acq"]["amount"] == 14
    view = analytics.SCHEMA.split("CREATE OR REPLACE VIEW panel.sales AS")[1].split(";")[0]
    assert "WHEN s.pay = 'ИП' THEN coalesce(s.revenue, 0) * 0.007" in view and view.index("stock_cost") < view.index("AS acq")
    assert "'Эквайринг 0,7% (ИП)'" in ai.SCHEMA


def test_spend_tree_and_prev():
    f = fake_facts() | {"tax": [{"day": date(2026, 11, 1), "shop": "GameNonStop", "amt": 120}],
                        "stock": [], "spend": [{"day": date(2026, 11, 1), "shop": "GameNonStop", "kind": "presence", "amt": 500},
                                               {"day": date(2026, 11, 2), "shop": "PREMIUM MARKET", "kind": "presence", "amt": 300},
                                               {"day": date(2026, 11, 2), "shop": "PREMIUM MARKET", "kind": "rest", "amt": 200}]}
    terms = [{"months": 2, "n": 3, "unpriced": 0, "amt": 2970}, {"months": 1, "n": 1, "unpriced": 1, "amt": 0}]
    tree = analytics.spend_tree(f, terms)
    by = {n["key"]: n for n in tree}
    assert list(by) == ["avito", "stock", "tax", "own"] and by["avito"]["amount"] == 1000
    presence = next(c for c in by["avito"]["children"] if c["key"] == "avito/presence")
    assert presence["amount"] == 800 and {c["label"] for c in presence["children"]} == {"GameNonStop", "PREMIUM MARKET"}
    assert by["stock"]["amount"] == 2970 and len(by["stock"]["children"]) == 1     # срок без цены (0 ₽) не строкой
    assert by["own"]["children"][0]["children"][0]["label"] == "Общие"
    prev = analytics.spend_tree(fake_facts() | {"tax": [], "stock": []}, [])
    out = analytics.with_prev(tree, prev)
    assert {n["key"]: n["prev"] for n in out} == {"avito": 500, "stock": 0, "tax": 0, "own": 700}
    assert presence["prev"] == 500 and presence["children"][0]["prev"] in (0, 500)


def test_common_costs_split_by_sales_share():
    sh = {date(2026, 11, 1): {"GameNonStop": 3, "PREMIUM MARKET": 1}}
    rows = [{"day": date(2026, 11, 5), "shop": "Общие", "n": 4, "unpriced": 0, "amt": 1000},
            {"day": date(2026, 11, 6), "shop": "GameNonStop", "category": "Сервисы", "amt": 50}]
    both = analytics.split(rows, sh, None)
    assert {(r["shop"], round(r["amt"])) for r in both if r.get("n")} == {("GameNonStop", 750), ("PREMIUM MARKET", 250)}
    assert sum(r["amt"] for r in both) == 1050 and not any(r["shop"] == "Общие" for r in both)
    one = analytics.split(rows, sh, "PREMIUM MARKET")
    assert [round(r["amt"]) for r in one] == [250] and one[0]["n"] == 1
    # в месяце без продаж — поровну
    assert analytics.share_of({}, date(2026, 8, 3), "GameNonStop") == 0.5


def test_ai_sees_spend_per_ad():
    """02.12: аналитик делил расходы магазина на все продажи — «стоимость продажи одинакова для всех объявлений»."""
    from services.panel import ai
    assert "VIEW ai.avito_items" in ai.SCHEMA and "spend_kop / 100.0" in ai.SCHEMA
    assert "ai.avito_items" in ai.SYSTEM and "по объявлению" in ai.SYSTEM
