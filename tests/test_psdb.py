"""PlayStation в разделах Xbox (psdb): подмена таблиц в SQL, места PS с долгом, виды аналитика. Без базы."""
from datetime import date

from services.panel import psdb
from shared import ps


def test_sql_swaps_only_xbox_tables():
    q = ("SELECT * FROM panel.sales s JOIN panel.avito_ads a USING (item_id) JOIN panel.avito_intraday_runs r ON true "
         "JOIN panel.avito_intraday i ON true, panel.state, panel.bidder_log, crm.game_sales g, crm2.game_sales, "
         "panel.expenses, panel.ai_summary, panel.ai_log, panel.sales_x")
    out = psdb.sql(q)
    assert "psv.sales s" in out and "psv.avito_ads a" in out and "psv.avito_intraday i" in out
    assert "panel.avito_intraday_runs" in out and "panel.state" in out and "panel.bidder_log" in out   # общие — как были
    assert out.count("psv.game_sales") == 2 and "ps.expenses" in out and "ps.ai_summary" in out
    assert "panel.ai_log" in out and "panel.sales_x" in out
    # запрос аналитика: схема ai → ai_ps, а столбцы и чужие имена с «ai» не трогаем
    assert psdb.sql("SELECT x.ai, d.day FROM ai.days d JOIN ai.item_days USING (day)") == \
        "SELECT x.ai, d.day FROM ai_ps.days d JOIN ai_ps.item_days USING (day)"


def test_ps_wrapper_flag():
    class Pool:
        pass
    assert psdb.is_ps(psdb.PsDB(Pool())) and not psdb.is_ps(Pool())


def _place(**kw):
    base = {"account_id": 2, "n": 1, "u": date(2027, 12, 20), "issued_on": date(2026, 12, 20), "order_id": 2, "client": "К",
            "chat_id": None, "shop": "PREMIUM MARKET", "months": 12, "amount": 1200, "tariff": "extra", "ea": False,
            "console": "ps4", "region": "UA", "status": "active", "off_on": None}
    return base | kw


def test_place_rows_debt_and_buy():
    today = date(2026, 12, 24)
    cyc = {2: [{"component": "plus", "tariff": "extra", "starts_on": date(2026, 11, 1), "ends_on": date(2027, 1, 10)}],
           1: [{"component": "plus", "tariff": "deluxe", "starts_on": date(2026, 12, 1), "ends_on": date(2028, 1, 1)}]}
    rows = psdb.place_rows([_place(), _place(account_id=1, n=3, order_id=1)], cyc, ps.DEFAULT_SUPPLIER, 100, today)
    assert len(rows) == 1                                           # у учётки 1 подписки хватает до срока клиента
    r = rows[0]
    assert r["state"] == "month" and r["aend"] == date(2027, 1, 10) and r["owed"] == round(344 / 30.44, 1)
    assert r["debt"] == round(r["owed"] * 100, 2) and r["term"] == 12 and r["buy"] == 5250   # 52,5 USDT × 100 ₽
    s = psdb.summary(rows)
    assert s["month"] == 1 and s["overdue"] == 0 and s["buy30"] == 5250 and s["clients"] == 1
    # подписка кончилась — замена нужна сейчас; учётку списали — тоже; курса нет — закупка без цены
    gone = psdb.place_rows([_place()], {2: []}, ps.DEFAULT_SUPPLIER, None, today)[0]
    assert gone["state"] == "overdue" and gone["buy"] is None and psdb.summary([gone])["unpriced"] == 1
    off = psdb.place_rows([_place(status="off", off_on=date(2026, 12, 23))], cyc, ps.DEFAULT_SUPPLIER, 100, today)[0]
    assert off["state"] == "overdue" and off["burned"]
    # EA Play у клиента — считаем по меньшему из двух сроков
    ea = psdb.place_rows([_place(ea=True)], {2: cyc[2] + [{"component": "ea", "tariff": None, "starts_on": date(2026, 11, 1),
                                                          "ends_on": date(2026, 12, 30)}]}, ps.DEFAULT_SUPPLIER, 100, today)[0]
    assert ea["aend"] == date(2026, 12, 30) and ea["state"] == "week" and ea["buy"] == (52.5 + 20.5) * 100


def test_ai_schema_and_prompt():
    sql = psdb.AI_SCHEMA
    for v in psdb.AI_VIEWS + ("accounts", "purchases"):
        assert f"VIEW ai_ps.{v} AS" in sql
    assert "panel.sales" not in sql and "panel.account_costs" not in sql and "bidder" not in sql
    assert "GRANT SELECT ON ALL TABLES IN SCHEMA ai_ps TO panel_ai" in sql
    text = psdb.ai_system()
    assert "PlayStation" in text and "ai.days" in text and "ai.bidder" not in text and "Отвечай строго JSON" in text
