"""PlayStation в тех же разделах, что Xbox (24.12, Леонид: «должно быть все то же самое… плитки на даше, как все
выглядит»; «отличие в выдаче может быть, структуре учеток»).

Разделы Xbox (дашборд, реклама, замены, аналитик, расходы) читают panel.sales, panel.avito_* и т.д. Запрос раздела с
?plat=ps получает вместо базы обёртку PsDB (deps.db): она подменяет в SQL эти таблицы видами схемы psv с теми же
колонками, собранными из учёта PS — заказы и оплаты (ps.orders, ps.payments), закупки в USDT (ps.purchases), объявления
PS (название подходит под ps.PS_TITLE и без «xbox»: общие объявления игр «PS / Xbox» остаются в Xbox). Код разделов Xbox не меняется; чего у PS нет (игры, личные аккаунты, прайс
учёток Xbox, баланс рекламного счёта по часам — он общий на магазин), — пустые виды. Свои расходы и сводки ИИ у PS —
свои таблицы ps.expenses и ps.ai_summary.

Учёт PS — как в ps.report (ТЗ стр. 4): продажа — оплаченный заказ в день оплаты, выручка — оплаты минус возвраты;
«Деньги» — закупка в день оплаты поставщику; «Чистая прибыль» — закупка учётки при первой продаже с неё (ps.recognized_on),
учётка без продаж — в день окончания подписки; налог 6% и эквайринг 0,7% — с оплат на ИП, как у Xbox."""
import re
from datetime import date, timedelta
from decimal import Decimal

from services.panel import ps as pps
from services.panel.analytics import SHOPS
from services.panel.ps import KIND_NAME, PS_TITLE
from shared import ps

NS = {shop: crm.replace("crm", "") for shop, crm, _, _ in SHOPS}     # GameNonStop — '', PREMIUM MARKET — '2'

# таблица Xbox → её вид для PS. Порядок не важен: границы слов, panel.avito_intraday не задевает avito_intraday_runs
SWAP = {
    "panel.sales": "psv.sales", "panel.avito_items_daily": "psv.avito_items_daily", "panel.avito_ads": "psv.avito_ads",
    "panel.avito_bids": "psv.avito_bids", "panel.avito_spend": "psv.avito_spend", "panel.avito_daily": "psv.avito_daily",
    "panel.avito_intraday": "psv.avito_intraday", "panel.avito_balance": "psv.avito_balance",
    "panel.account_costs": "psv.account_costs", "panel.purchase_prices": "psv.purchase_prices",
    "panel.personal_prices": "psv.personal_prices", "panel.expenses": "ps.expenses", "panel.ai_summary": "ps.ai_summary",
    **{f"{crm}.game_sales": "psv.game_sales" for _, crm, _, _ in SHOPS},
}
_RX = re.compile(r"(?<![\w.])(" + "|".join(re.escape(k) for k in sorted(SWAP, key=len, reverse=True)) + r")(?![\w])")
_AI = re.compile(r"(?<![\w.])ai\.(?=[a-z_])")   # запросы аналитика: схема ai → ai_ps


def sql(q: str) -> str:
    return _AI.sub("ai_ps.", _RX.sub(lambda m: SWAP[m.group(1)], q))


class _Con:
    """Соединение с подменой таблиц; transaction() и остальное — как у asyncpg."""
    ps = True

    def __init__(self, con):
        self._c = con

    def __getattr__(self, k):
        return getattr(self._c, k)

    async def fetch(self, q, *a, **k):
        return await self._c.fetch(sql(q), *a, **k)

    async def fetchrow(self, q, *a, **k):
        return await self._c.fetchrow(sql(q), *a, **k)

    async def fetchval(self, q, *a, **k):
        return await self._c.fetchval(sql(q), *a, **k)

    async def execute(self, q, *a, **k):
        return await self._c.execute(sql(q), *a, **k)

    async def executemany(self, q, *a, **k):
        return await self._c.executemany(sql(q), *a, **k)

    async def prepare(self, q, *a, **k):
        return await self._c.prepare(sql(q), *a, **k)


class _Acquire:
    def __init__(self, ctx):
        self._ctx = ctx

    async def __aenter__(self):
        return _Con(await self._ctx.__aenter__())

    async def __aexit__(self, *exc):
        return await self._ctx.__aexit__(*exc)


class PsDB(_Con):
    """Пул базы для запросов раздела PS."""

    def __init__(self, pool):
        super().__init__(pool)
        self.raw = pool

    def acquire(self, *a, **k):
        return _Acquire(self._c.acquire(*a, **k))


def is_ps(d) -> bool:
    return getattr(d, "ps", False) is True


# ---------- виды ----------

_MSK = "AT TIME ZONE 'Europe/Moscow'"
NOT_PS = r"(xbox|x\s*box|иксбокс)"   # «GTA 5 PS4 / PS5 / xbox» — объявление обеих платформ, считаем у Xbox
_PS_ADS = "(SELECT item_id FROM psv.avito_ads)"
_CHATS = " ".join(f"LEFT JOIN gateway{ns}.chats c{i} ON o.shop = '{shop}' AND c{i}.id = o.chat_id"
                  for i, (shop, ns) in enumerate(NS.items()))
_CHAT = lambda col: "coalesce(" + ", ".join(f"c{i}.{col}" for i in range(len(NS))) + ")"

SCHEMA = f"""
CREATE SCHEMA IF NOT EXISTS psv;
CREATE TABLE IF NOT EXISTS ps.expenses (
  id serial PRIMARY KEY, day date NOT NULL, shop text, category text NOT NULL, amount numeric(12,2) NOT NULL,
  note text, created_by text, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ps.ai_summary (day date PRIMARY KEY, text text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
-- OFFSET 0 — вид только для чтения: запись через него в таблицу Xbox невозможна
CREATE OR REPLACE VIEW psv.avito_ads AS SELECT * FROM panel.avito_ads
    WHERE title ~* $re${PS_TITLE}$re$ AND title !~* $re${NOT_PS}$re$ OFFSET 0;
CREATE OR REPLACE VIEW psv.avito_items_daily AS SELECT * FROM panel.avito_items_daily WHERE item_id IN {_PS_ADS} OFFSET 0;
CREATE OR REPLACE VIEW psv.avito_bids AS SELECT * FROM panel.avito_bids WHERE item_id IN {_PS_ADS} OFFSET 0;
CREATE OR REPLACE VIEW psv.avito_intraday AS SELECT * FROM panel.avito_intraday WHERE item_id IN {_PS_ADS} OFFSET 0;
CREATE OR REPLACE VIEW psv.avito_balance AS SELECT * FROM panel.avito_balance WHERE false OFFSET 0;
-- расход и просмотры PS — сумма по объявлениям PS (общий тариф магазина и пакеты на PS не делим)
CREATE OR REPLACE VIEW psv.avito_spend AS
  SELECT shop, day, 'presence'::text AS kind, 'items'::text AS service, round(sum(spend_kop) / 100.0, 2)::numeric(12,2) AS amount
    FROM psv.avito_items_daily GROUP BY 1, 2 HAVING sum(spend_kop) > 0;
CREATE OR REPLACE VIEW psv.avito_daily AS
  SELECT shop, day, sum(impressions)::int AS impressions, sum(views)::int AS views, sum(contacts)::int AS contacts,
         sum(favorites)::int AS favorites, sum(spend_kop)::bigint AS spending_kop
    FROM psv.avito_items_daily GROUP BY 1, 2;
CREATE OR REPLACE VIEW psv.game_sales AS
  SELECT NULL::date AS day, NULL::numeric AS amount, NULL::numeric AS cost, NULL::text AS status WHERE false;
CREATE OR REPLACE VIEW psv.purchase_prices AS SELECT NULL::int AS months, NULL::numeric AS price, NULL::text AS note WHERE false;
CREATE OR REPLACE VIEW psv.personal_prices AS SELECT NULL::int AS months, NULL::numeric AS price, NULL::text AS note WHERE false;
-- закупка («Деньги»): каждая оплата поставщику в день оплаты и затраты замен в день замены
CREATE OR REPLACE VIEW psv.account_costs AS
  SELECT p.id::bigint AS id, (p.paid_at {_MSK})::date AS day, NULL::int AS months, p.rub AS price, p.paid_at AS at, p.kind
    FROM ps.purchases p
  UNION ALL
  SELECT -i.id::bigint, (i.issued_at {_MSK})::date, NULL::int, i.extra_cost, i.issued_at, 'replace'::text
    FROM ps.issues i WHERE i.extra_cost > 0;
-- продажи: оплаченные заказы, выручка — оплаты минус возвраты; закупка места — закупка учётки до первой продажи с неё
CREATE OR REPLACE VIEW psv.sales AS
  WITH pay AS (SELECT order_id, sum(CASE WHEN kind = 'in' THEN amount ELSE -amount END) AS net,
                      min(at) FILTER (WHERE kind = 'in') AS at, (array_agg(channel ORDER BY at) FILTER (WHERE kind = 'in'))[1] AS channel
                 FROM ps.payments GROUP BY 1),
       fi AS (SELECT DISTINCT ON (account_id) account_id, order_id, issued_at FROM ps.issues WHERE kind = 'first'
               ORDER BY account_id, issued_at, id),
       cost AS (SELECT fi.order_id, sum(p.rub) AS rub FROM fi JOIN ps.purchases p ON p.account_id = fi.account_id
                 AND p.paid_at <= fi.issued_at GROUP BY 1),
       extra AS (SELECT order_id, sum(extra_cost) AS rub FROM ps.issues GROUP BY 1),
       o AS (SELECT o.*, coalesce(o.paid_at, pay.at) AS paid, pay.net, pay.channel,
                    row_number() OVER (PARTITION BY coalesce(o.client_id::text, o.chat_id, o.client, o.id::text)
                                       ORDER BY coalesce(o.paid_at, pay.at), o.id) AS k
               FROM ps.orders o LEFT JOIN pay ON pay.order_id = o.id
              WHERE o.status IN ('paid', 'issued', 'part_refunded') AND coalesce(o.paid_at, pay.at) IS NOT NULL),
       s AS (SELECT o.*, CASE WHEN o.channel ~* 'карт|перевод' THEN 'Перевод' WHEN o.channel ~* 'platega|крипт'
                              THEN 'Крипта (Platega)' ELSE 'ИП' END AS pay_, coalesce(o.net, o.amount) AS rev FROM o)
  SELECT o.shop, o.id::bigint AS id, o.paid AS paid_at, (o.paid {_MSK})::date AS day,
         coalesce(o.client_id, {_CHAT("client_id")}::bigint) AS client_id,
         upper(k.console) || ' ' || initcap(k.tariff) || CASE WHEN k.ea THEN ' + EA' ELSE '' END AS product, o.months,
         {_CHAT("item_id")}::bigint AS item_id, {_CHAT("item_title")}::text AS item_title,
         o.amount, o.rev AS revenue, false AS estimated, o.pay_ AS pay, o.k = 1 AS new_client,
         coalesce(cost.rub, 0) + coalesce(extra.rub, 0) AS stock_cost,
         CASE WHEN o.pay_ = 'ИП' THEN o.rev * 0.007 ELSE 0 END AS acq
    FROM s o JOIN ps.skus k ON k.sku = o.sku LEFT JOIN cost ON cost.order_id = o.id LEFT JOIN extra ON extra.order_id = o.id
         {_CHATS};
"""

# «Чистая прибыль» PS (ps.recognized_on): закупка — при первой продаже с учётки (поздние закупки — в день оплаты),
# учётка без продаж — в день окончания подписки на магазины поровну по доле продаж ('Общие'); затраты замен — в день замены
FULL = f"""
WITH fi AS (SELECT DISTINCT ON (i.account_id) i.account_id, i.issued_at, o.shop
              FROM ps.issues i JOIN ps.orders o ON o.id = i.order_id WHERE i.kind = 'first'
             ORDER BY i.account_id, i.issued_at, i.id),
     ex AS (SELECT account_id, max(ends_on) AS ends_on FROM ps.cycles WHERE component = 'plus' GROUP BY 1),
     rec AS (SELECT CASE WHEN fi.account_id IS NOT NULL THEN greatest((p.paid_at {_MSK})::date, (fi.issued_at {_MSK})::date)
                         WHEN ex.ends_on <= (now() {_MSK})::date THEN ex.ends_on END AS day,
                    coalesce(fi.shop, 'Общие') AS shop, p.rub AS amt, greatest(p.paid_at, fi.issued_at) AS at
               FROM ps.purchases p LEFT JOIN fi USING (account_id) LEFT JOIN ex USING (account_id)
             UNION ALL
             SELECT (i.issued_at {_MSK})::date, o.shop, i.extra_cost, i.issued_at
               FROM ps.issues i JOIN ps.orders o ON o.id = i.order_id WHERE i.extra_cost > 0)
SELECT day, shop, sum(amt) AS amt FROM rec WHERE day BETWEEN $1 AND $2 AND ($3::timestamptz IS NULL OR at < $3) GROUP BY 1, 2"""

KINDS = {**KIND_NAME, "replace": "затраты замен"}
STOCK_TERMS = ("SELECT kind, count(*) AS n, 0 AS unpriced, coalesce(sum(price), 0) AS amt FROM psv.account_costs "
               "WHERE day BETWEEN $1 AND $2 AND ($3::timestamptz IS NULL OR at < $3) GROUP BY 1 ORDER BY 1")
STOCK_MONTHS = ("SELECT date_trunc('month', day)::date AS month, kind, count(*) AS n, coalesce(sum(price), 0) AS amount, "
                "0 AS unpriced FROM psv.account_costs WHERE day BETWEEN $1 AND $2 GROUP BY 1, 2 ORDER BY 1 DESC, 2")
TERM = "product || ' · ' || coalesce(months::text || ' мес', 'срок ?')"   # «PS5 Deluxe + EA · 12 мес»


async def stock_terms(d, a: date, b: date, f: dict, until=None) -> list[dict]:
    rows = await d.fetch(STOCK_TERMS, a, b, until)
    raw = sum(float(r["amt"]) for r in rows)
    k = sum(float(r["amt"]) for r in f["stock"]) / raw if raw else 1
    return [{"months": r["kind"], "label": f"{KINDS.get(r['kind'], r['kind'])} — {round(r['n'] * k)} шт",
             "n": r["n"] * k, "unpriced": 0, "amt": float(r["amt"]) * k} for r in rows]


async def stock_months(d, a: date, b: date) -> list[dict]:
    return [dict(r) | {"months": None, "label": KINDS.get(r["kind"], r["kind"])} for r in await d.fetch(STOCK_MONTHS, a, b)]


# ---------- замены и долг: клиенту обещано дольше, чем оплачена подписка на учётке ----------

TERMS = (1, 3, 12)   # сроки в прайсе поставщика


def _buy_term(months: float) -> int:
    return next((t for t in TERMS if t >= months), TERMS[-1])


def place_rows(places: list[dict], cycles: dict[int, list], sup: dict, rate, today: date) -> list[dict]:
    """Места PS с долгом в виде строк «Замен» Xbox: state, aend (до какого дня учётка даёт клиенту его тариф), u (клиенту
    до), owed (мес), debt (₽ — месяцы × цена месяца заказа), buy (₽ — продлить по прайсу поставщика × курс USDT)."""
    out = []
    for p in places:
        cyc = cycles.get(p["account_id"], [])
        ends = [ps.covered_until(cyc, "plus", p["tariff"], today)] + ([ps.covered_until(cyc, "ea", None, today)] if p["ea"] else [])
        aend = None if any(e is None for e in ends) else min(ends)
        burned = p["status"] == "off"
        if burned:
            aend = min(aend or today, p["off_on"] or today)
        aend = aend or today
        days = (p["u"] - aend).days
        if days <= 0:
            continue
        owed = round(days / 30.44, 1)
        state = "overdue" if aend <= today else "week" if aend <= today + timedelta(days=7) else \
            "month" if aend <= today + timedelta(days=30) else "later"
        term = _buy_term(owed)
        usdt = [ps.supplier_cost(sup, p["region"], p["tariff"], term)] + ([ps.supplier_cost(sup, p["region"], "ea", term)] if p["ea"] else [])
        buy = float(sum(Decimal(str(x)) for x in usdt) * Decimal(str(rate))) if rate and all(x is not None for x in usdt) else None
        month_price = float(p["amount"]) / p["months"] if p["months"] else 0
        out.append({"id": p["account_id"], "n": p["n"], "client": p["client"] or "клиент", "u": p["u"], "aend": aend,
                    "aexp": aend, "burned": burned, "chat_id": p["chat_id"], "shop": p["shop"],
                    "basis": f"{p['console'].upper()} {ps.TARIFF_NAME[p['tariff']].replace('PS Plus ', '')}{' + EA' if p['ea'] else ''}",
                    "state": state, "owed": owed, "debt": round(owed * month_price, 2), "buy": round(buy) if buy is not None else None,
                    "term": term, "order_id": p["order_id"], "issued_on": p["issued_on"]})
    return out


def summary(rows: list[dict]) -> dict:
    due = [r for r in rows if r["state"] in ("overdue", "week", "month")]
    return {"amount": round(sum(r["debt"] for r in rows), 2), "months": round(sum(r["owed"] for r in rows), 1),
            "clients": len({r["order_id"] for r in rows}), "buy30": round(sum(r["buy"] or 0 for r in due)), "buy30_n": len(due),
            "overdue": sum(r["state"] == "overdue" for r in rows), "week": sum(r["state"] == "week" for r in rows),
            "month": sum(r["state"] == "month" for r in rows), "cutoff": None, "legacy": 0,
            "unpriced": sum(r["buy"] is None for r in due)}


async def places(d) -> list[dict]:
    today = pps.today()
    rows = [dict(r) for r in await d.fetch(
        f"SELECT i.account_id, i.n, i.until AS u, (i.issued_at {_MSK})::date AS issued_on, o.id AS order_id, o.client, "
        f"o.chat_id, o.shop, o.months, coalesce(pay.net, o.amount) AS amount, k.tariff, k.ea, k.console, a.region, a.status, "
        f"(a.off_at {_MSK})::date AS off_on "
        "FROM ps.issues i JOIN ps.orders o ON o.id = i.order_id JOIN ps.skus k ON k.sku = o.sku "
        "JOIN ps.accounts a ON a.id = i.account_id "
        "LEFT JOIN (SELECT order_id, sum(CASE WHEN kind = 'in' THEN amount ELSE -amount END) AS net FROM ps.payments GROUP BY 1) pay "
        "ON pay.order_id = o.id WHERE i.ended_at IS NULL AND o.status IN ('issued', 'part_refunded')")]
    cycles: dict[int, list] = {}
    for c in await d.fetch("SELECT * FROM ps.cycles WHERE account_id = ANY($1::int[]) ORDER BY starts_on",
                           list({r["account_id"] for r in rows})):
        cycles.setdefault(c["account_id"], []).append(dict(c))
    sup = await pps.setting(d, "supplier", ps.DEFAULT_SUPPLIER)
    w = await pps.wallet_now(d)
    return place_rows(rows, cycles, sup, w.rate, today)


async def debt_now(d) -> dict:
    return summary(await places(d))


async def debt_period(d, a: date, b: date) -> dict:
    """Долг, набранный продажами периода: места, выданные в эти дни, у которых подписки учётки не хватает до срока
    клиента (на сегодня). Закрытое заменами у PS пока не считаем — ноль."""
    rows = [r for r in await places(d) if a <= r["issued_on"] <= b]
    added = round(sum(r["debt"] for r in rows), 2)
    return {"net": added, "added": added, "added_m": round(sum(r["owed"] for r in rows), 1), "closed": 0}


async def replacements(d) -> dict:
    rows = await places(d)
    order = ["overdue", "week", "month", "later"]
    rows.sort(key=lambda r: (order.index(r["state"]), r["aend"], r["id"], r["n"]))
    done = await d.fetch(
        f"SELECT i.issued_at AS at, p.account_id AS old_account, p.n AS old_slot, i.account_id AS new_account, o.client, "
        "i.until, o.months, o.shop, i.created_by AS who FROM ps.issues i JOIN ps.orders o ON o.id = i.order_id "
        "LEFT JOIN LATERAL (SELECT account_id, n FROM ps.issues x WHERE x.order_id = i.order_id AND x.issued_at < i.issued_at "
        "ORDER BY x.issued_at DESC LIMIT 1) p ON true WHERE i.kind = 'replacement' ORDER BY i.issued_at DESC LIMIT 50")
    return {"summary": summary(rows), "rows": rows, "done": [dict(x) for x in done],
            "states": {"overdue": "подписка на учётке уже кончилась, а клиенту положено дольше",
                       "week": "подписка на учётке кончится в ближайшие 7 дней", "month": "кончится за 8–30 дней",
                       "later": "кончится позже, чем через 30 дней"}}


# ---------- аналитик: те же виды ai.* поверх psv (схема ai_ps), без биддера и склада Xbox ----------

AI_VIEWS = ("sales", "avito_spend", "avito_daily", "avito_items", "ads", "bids", "avito_by_time", "expenses", "days", "item_days")


def _ai_schema() -> str:
    from services.panel import ai
    views = {}
    for chunk in ai.SCHEMA.split(";\n"):
        body = "\n".join(x for x in chunk.strip().splitlines() if not x.lstrip().startswith("--"))
        m = re.match(r"CREATE OR REPLACE VIEW ai\.(\w+) AS", body)
        if m and m.group(1) in AI_VIEWS:
            views[m.group(1)] = sql(body) + ";\n"
    missing = set(AI_VIEWS) - set(views)
    assert not missing, f"в ai.SCHEMA нет видов {missing}"
    return ("CREATE SCHEMA IF NOT EXISTS ai_ps;\n" + "".join(views[k] for k in AI_VIEWS) + f"""
CREATE OR REPLACE VIEW ai_ps.accounts AS
  SELECT a.id, a.region, a.status, (a.created_at {_MSK})::date AS added,
         (SELECT max(ends_on) FROM ps.cycles c WHERE c.account_id = a.id AND c.component = 'plus') AS plus_until,
         (SELECT max(ends_on) FROM ps.cycles c WHERE c.account_id = a.id AND c.component = 'ea') AS ea_until,
         (SELECT count(*) FROM ps.places p WHERE p.account_id = a.id)::int AS places,
         (SELECT count(*) FROM ps.issues i WHERE i.account_id = a.id AND i.ended_at IS NULL)::int AS clients,
         (SELECT coalesce(sum(rub), 0) FROM ps.purchases p WHERE p.account_id = a.id) AS cost
    FROM ps.accounts a;
CREATE OR REPLACE VIEW ai_ps.purchases AS
  SELECT account_id, kind, usdt, rub, (paid_at {_MSK})::date AS day FROM ps.purchases;
GRANT USAGE ON SCHEMA ai_ps TO panel_ai;
GRANT SELECT ON ALL TABLES IN SCHEMA ai_ps TO panel_ai;
""")


AI_SCHEMA = _ai_schema()


def ai_system() -> str:
    from services.panel import ai
    parts = {m.group(1): m.group(0).strip() for m in re.finditer(r"(?ms)^ai\.(\w+) — .*?(?=^ai\.|\Z)", ai.TABLES)}
    parts["sales"] = ("ai.sales — продажи PS Plus, строка = оплаченный заказ: shop, day (МСК), paid_at, product (консоль и тариф, "
                      "например 'PS5 Deluxe + EA'), months (срок), item_id (объявление, если заказ из чата Avito), item_title, "
                      "revenue (оплаты минус возвраты, ₽), pay ('ИП' | 'Перевод' | 'Крипта (Platega)'), client_id, new_client "
                      "(первый заказ PS клиента), stock_cost (закупка учётки, если это первая продажа с неё), acq, tax.")
    parts["expenses"] = parts["expenses"].replace("каждая учётка склада в день активации по закупочному прайсу её срока",
                                                  "каждая оплата поставщику PS в день оплаты")
    tables = "\n".join(parts[k] for k in AI_VIEWS if k in parts) + (
        "\nai.accounts — склад учёток PS (общий на оба магазина): id, region, status ('active' | 'off' — списана), added, "
        "plus_until и ea_until (до какого дня оплачены PS Plus и EA Play), places (мест), clients (занято), cost (закупка, ₽)."
        "\nai.purchases — закупки PS: account_id, kind ('account' — учётка, 'plus', 'ea', 'upgrade' — повышение тарифа, 'fee', "
        "'other'), usdt, rub, day.")
    rules = ai.SYSTEM[ai.SYSTEM.index("Отвечай строго JSON"):]
    return (f"""Ты — аналитик продаж подписок PlayStation Plus в двух магазинах на Avito (GameNonStop и PREMIUM MARKET, один владелец).
Xbox у них считается отдельно — о нём не отвечай. Отвечаешь владельцу по-русски, коротко и по делу, с цифрами.
Данные — только из базы через SQL (PostgreSQL 16).

Таблицы (только они доступны, всё в них — только PlayStation):
{tables}

Выручку, расходы и ПРИБЫЛЬ за любой период бери только из ai.days (sum по дням): там всё вычтено, как на дашборде.
Закупка (stock) — каждая оплата поставщику в USDT в день оплаты по курсу кошелька (учётка, PS Plus, EA Play, повышение
тарифа); налог 6% и эквайринг 0,7% — с оплат на ИП. Объявления PS — те, в названии которых PlayStation, PS4, PS5 или
PS Plus; их реклама — расход этих объявлений. Биддер объявления PS не ведёт. Пусто — значит продаж или закупок PS
за эти дни не было, так и скажи. Даты — по Москве.

""" + rules)
