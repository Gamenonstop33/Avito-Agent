"""PlayStation (23.12): правила учёта shared/ps на примерах из ТЗ PS Plus 22.12 и сквозной прогон кабинета /api/ps
на настоящей базе — только если задан PS_TEST_DATABASE_URL (пустая тестовая база: схему ps и заглушки создаём сами)."""
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal as D

import pytest

from shared import ps

RATE = ps.batch_rate(D("84.40"), D("0.985"))   # ТЗ стр. 2: котировка 84,40, WhiteBird удерживает 1,5%


def test_rate_and_purchase_rub():
    assert RATE == D("85.68527919") == ps.DEFAULT_RATE        # курс по умолчанию в «Расходах» PS (24.12)
    assert ps.money(D("60") * RATE) == D("5141.12")          # D: 59,5 + 0,5
    assert ps.money(D("80.5") * RATE) == D("6897.66")        # D+EA
    assert ps.money(D("53") * RATE) == D("4541.32")          # X
    assert ps.money(D("73.5") * RATE) == D("6297.87")        # X+EA
    with pytest.raises(ValueError):
        ps.batch_rate(100, 0)


def test_wallet_weighted_rate():
    w = ps.Wallet()
    assert w.spend(10) is None and w.usdt == -10               # закупка раньше пополнения
    w.topup(8440, D("98.5"))                                   # остаток 88,5 по курсу партии
    assert w.rate == RATE and w.usdt == D("88.5")
    assert w.spend(60) == RATE
    w.topup(9000, 100)                                         # средневзвешенный: 28,5 по 85,69 + 100 по 90
    assert w.rate == ((D("28.5") * RATE + 9000) / D("128.5")).quantize(D("0.00000001"))
    ev = [(datetime(2026, 12, 2), "spend", D(60), None), (datetime(2026, 12, 1), "topup", D("98.5"), D(8440))]
    assert ps.wallet(ev).rate == RATE and ps.wallet(ev).usdt == D("38.5")


def test_sku_and_dates():
    assert ps.sku("ps5", "deluxe", True) == "UA-P3-PS5-D-EA-12"
    assert ps.sku("ps4", "extra", False) == "UA-P3-PS4-X-12"
    assert ps.add_months(date(2026, 12, 23), 12) == date(2027, 12, 23)
    assert ps.add_months(date(2027, 1, 31), 1) == date(2027, 2, 28)      # короткий месяц — последний день
    assert ps.add_months(date(2027, 3, 31), 11) == date(2028, 2, 29)


def test_tariffs_and_deficit():
    assert ps.tariff_covers("deluxe", "extra") and ps.tariff_covers("deluxe", "deluxe")
    assert not ps.tariff_covers("extra", "deluxe")                         # Extra на заказ Deluxe — нельзя
    today = date(2026, 12, 23)
    cyc = [{"component": "plus", "tariff": "deluxe", "starts_on": date(2026, 12, 1), "ends_on": date(2027, 12, 1)},
           {"component": "ea", "tariff": None, "starts_on": date(2026, 12, 1), "ends_on": date(2027, 12, 9)}]
    # ТЗ стр. 7, п. 5: EA Play кончается на 14 дней раньше обещанного — предупреждение на 14 дней
    assert ps.deficit(date(2027, 12, 23), cyc, "deluxe", True, today) == {"plus": 22, "ea": 14}
    # продление встык — непрерывно
    cyc.append({"component": "plus", "tariff": "deluxe", "starts_on": date(2027, 12, 1), "ends_on": date(2028, 12, 1)})
    assert ps.deficit(date(2027, 12, 23), cyc, "deluxe", False, today) == {"plus": 0}
    assert ps.covered_until(cyc, "plus", "deluxe", today) == date(2028, 12, 1)
    assert ps.covered_until(cyc, "plus", "deluxe", date(2029, 1, 1)) is None


def test_pick_place_fills_sold_accounts_first():
    t = date(2026, 12, 23)
    deluxe = [{"component": "plus", "tariff": "deluxe", "starts_on": date(2026, 12, 20), "ends_on": date(2027, 12, 25)}]
    extra = [{"component": "plus", "tariff": "extra", "starts_on": date(2026, 12, 20), "ends_on": date(2027, 12, 25)}]
    old, new = datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2026, 12, 20, tzinfo=timezone.utc)
    places = [ps.Place(1, 1, "ps5", "primary", old, cycles=deluxe), ps.Place(1, 2, "ps5", "extra", old, cycles=deluxe),
              ps.Place(2, 1, "ps5", "primary", new, busy=True, cycles=deluxe, sold=1), ps.Place(2, 2, "ps5", "extra", new, cycles=deluxe, sold=1),
              ps.Place(3, 1, "ps5", "primary", old, cycles=extra), ps.Place(3, 3, "ps4", "primary", old, cycles=deluxe)]
    until = ps.add_months(t, 12)
    p, df = ps.pick_place(places, "ps5", "deluxe", False, until, t)
    assert (p.account_id, p.n) == (2, 2) and df == {"plus": 0}               # учётка с продажей — первой
    p, _ = ps.pick_place(places, "ps5", "deluxe", False, until, t, allow_extra=False)
    assert (p.account_id, p.n) == (1, 1)
    p, _ = ps.pick_place(places, "ps5", "extra", False, until, t)            # Extra — сначала учётка Extra
    assert p.account_id == 3
    p, _ = ps.pick_place([x for x in places if x.account_id != 3], "ps5", "extra", False, until, t)
    assert p.account_id == 2                                                  # нет Extra — Deluxe закрывает Extra
    ea = [{"component": "ea", "tariff": None, "starts_on": date(2026, 12, 20), "ends_on": date(2027, 12, 25)}]
    p, _ = ps.pick_place([ps.Place(4, 1, "ps5", "extra", old, cycles=deluxe + ea, sold=3), ps.Place(5, 1, "ps5", "primary", new, cycles=deluxe)],
                         "ps5", "deluxe", False, until, t)
    assert p.account_id == 5                                                  # без EA — не на учётку с EA Play
    assert ps.pick_place(places, "ps5", "deluxe", True, until, t) == (None, {})   # EA Play нет ни на одной


def test_split_and_period_result():
    assert ps.split(D("5141.12"), 1) == [D("5141.12")]
    assert ps.split(D("5141.12"), 2) == [D("2570.56"), D("2570.56")]       # ТЗ стр. 7, п. 2: по 50%
    assert sum(ps.split(D("100"), 3)) == D("100") and ps.split(D("100"), 3)[-1] == D("33.34")
    assert ps.order_money([{"kind": "in", "amount": 3690}, {"kind": "refund", "amount": 500}]) == D("3190.00")   # п. 4
    # ТЗ стр. 6: D+EA, две PS4 и две PS5 — 11 760 ₽, закуп 80,5 USDT, валовая 4 862,34
    r = ps.period_result(D(2 * 2190 + 2 * 3690), ps.money(D("80.5") * RATE), D("1333.33"))
    assert r["revenue"] == D("11760.00") and r["gross"] == D("4862.34")
    assert r["result"] == D("11760.00") - D("6897.66") - D("1333.33") - D("705.60") - D("82.32")
    assert ps.period_result(0, 100, 0)["margin"] is None                    # при нулевой выручке — прочерк
    assert ps.period_result(0, 0, 2000)["result"] == D("-2000.00")          # п. 3: реклама без продаж — убыток


def test_recognized_on():
    assert ps.recognized_on(date(2026, 12, 1), date(2026, 12, 5), None) == date(2026, 12, 5)   # при первой продаже
    assert ps.recognized_on(date(2027, 1, 10), date(2026, 12, 5), None) == date(2027, 1, 10)   # докупка после продаж
    assert ps.recognized_on(date(2026, 12, 1), None, date(2027, 12, 1)) == date(2027, 12, 1)   # без продаж — списание
    assert ps.recognized_on(date(2026, 12, 1), None, None) is None                             # нераспределённая


def test_issue_texts_and_seed():
    texts = ps.issue_text({}, "ps5", title="PS Plus Deluxe · PS5 · 12 мес", until="23.12.2027", login="a@b.c",
                          password="pw", code="123456")
    assert "Резервный код: 123456" in texts[0] and "общий доступ" in texts[1] and "Важная информация" in texts[2]
    assert "основную PS4" in ps.issue_text({}, "ps4", title="", until="", login="", password="", code="")[1]
    assert ps.SCHEMA.count("CREATE TABLE IF NOT EXISTS ps.") == 14
    assert "UA-P3-PS5-D-EA-12', 'ps5', 'deluxe', true, 'main'" in ps.SCHEMA and "('UA-P3-PS4-X-12', 1390)" in ps.SCHEMA


# формат сообщения поставщика — как прислал Макс 21.12 (данные выдуманные)
SUPPLIER_MSG = """Deluxe + EA 12m UA
Почта - a1@ps.test
 Пароль от PSN - pw&1-x
 Пароль от Почты - mailpw
 Дата рождения: 1/6/1990
 
 2FA : GEZDGNBVGY3TQOJQ GEZDGNBVGY3TQOJQ
 Резервные коды - Hsp111, 222222, 333333"""
RFC_KEY = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"              # RFC 6238: ключ «12345678901234567890»


def test_supplier_prices():
    sup = ps.DEFAULT_SUPPLIER
    assert ps.supplier_cost(sup, "UA", "deluxe") == 59.5 and ps.supplier_cost(sup, "UA", "extra") == 52.5
    assert ps.supplier_cost(sup, "UA", "ea") == 20.5 and ps.supplier_cost(sup, "TR", "deluxe", 3) == 44.0
    assert ps.supplier_cost(sup, "UA", "account") == 0.5 and ps.supplier_cost(sup, "UA", "ea", 3) is None
    assert ps.supplier_cost(sup, "KZ", "deluxe") is None and len(ps.DEFAULT_PLACES) == 4


def test_parse_supplier_message():
    r = ps.parse_supplier(SUPPLIER_MSG)
    assert r == {"tariff": "deluxe", "ea": True, "months": 12, "region": "UA", "login": "a1@ps.test", "password": "pw&1-x",
                 "mail_password": "mailpw", "birthday": "1/6/1990", "totp": RFC_KEY, "codes": ["Hsp111", "222222", "333333"]}
    # клиентский формат Макса: значение строкой ниже, коды столбиком, лишний текст не мешает
    r = ps.parse_supplier("Extra 12 мес\nЛогин:\nb@ps.test\nпароль: password123\nКоды:\nabc123 def456\nGhI789\nспасибо")
    assert (r["tariff"], r["ea"], r["login"], r["password"], r["codes"]) == ("extra", False, "b@ps.test", "password123",
                                                                             ["abc123", "def456", "GhI789"])
    assert ps.clean_codes(["4jFBbu, 4jFBbu 4jfbbu"]) == ["4jFBbu", "4jfbbu"]          # регистр важен


def test_totp():
    assert ps.totp(RFC_KEY, 59) == ("287082", 1)
    assert ps.totp(RFC_KEY.lower(), 1111111109)[0] == "081804"
    assert ps.totp(RFC_KEY, 1234567890)[0] == "005924"
    assert ps.clean_totp(" gezd gnbv gy3t qojq gezd gnbv gy3t qojq ") == RFC_KEY and ps.clean_totp("") is None
    with pytest.raises(ValueError):
        ps.clean_totp("пароль18")


# ---------- сквозной прогон на настоящей базе ----------

DB_URL = os.environ.get("PS_TEST_DATABASE_URL")
STUBS = """
DROP SCHEMA IF EXISTS ps CASCADE;
CREATE SCHEMA IF NOT EXISTS panel; CREATE SCHEMA IF NOT EXISTS gateway; CREATE SCHEMA IF NOT EXISTS gateway2;
DROP TABLE IF EXISTS panel.avito_items_daily, panel.avito_ads, gateway.chats, gateway.outbox, gateway2.chats, gateway2.outbox;
CREATE TABLE panel.avito_items_daily (shop text, day date, item_id bigint, spend_kop bigint);
CREATE TABLE panel.avito_ads (item_id bigint, shop text, title text);
CREATE TABLE gateway.chats (id text PRIMARY KEY, account_id bigint, client_name text, client_id bigint);
CREATE TABLE gateway2.chats (id text PRIMARY KEY, account_id bigint, client_name text, client_id bigint);
CREATE TABLE gateway.outbox (id serial, account_id bigint, chat_id text, text text, send_after timestamptz);
CREATE TABLE gateway2.outbox (id serial, account_id bigint, chat_id text, text text, send_after timestamptz);
INSERT INTO gateway2.chats VALUES ('u2i-ps1', 319641330, 'Иван', 77);
INSERT INTO panel.avito_ads VALUES (1, 'PREMIUM MARKET', 'Подписка PS Plus Deluxe PS5'), (2, 'GameNonStop', 'Xbox Game Pass Ultimate');
"""


@pytest.mark.skipif(not DB_URL, reason="нужна тестовая база: PS_TEST_DATABASE_URL")
def test_panel_flow_real_db(monkeypatch):
    import asyncpg
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from services.panel import deps, ps as panel_ps

    today = datetime.now(panel_ps.MSK).date()
    seed = STUBS + (f"INSERT INTO panel.avito_items_daily VALUES ('PREMIUM MARKET', '{today}', 1, 50000), "
                    f"('GameNonStop', '{today}', 2, 99900);")

    @asynccontextmanager
    async def lifespan(app):
        app.state.db = await asyncpg.create_pool(DB_URL, min_size=1, max_size=3)
        async with app.state.db.acquire() as con:
            await con.execute(seed)
            await con.execute(panel_ps.SCHEMA)
            await con.execute(panel_ps.SCHEMA)          # повторный старт сервиса — без ошибок и без дублей прайса
        yield
        await app.state.db.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(panel_ps.router)
    app.dependency_overrides[deps.user] = lambda: {"login": "test", "must_change": False}
    with TestClient(app) as c:
        ok = lambda r: (r.status_code == 200) or pytest.fail(f"{r.status_code} {r.text}")
        d = c.get("/api/ps").json()
        assert len(d["prices"]) == 8 and {p["sku"]: p["price_rub"] for p in d["prices"]}["UA-P3-PS5-D-EA-12"] == 3690
        # курс USDT — одна настройка (24.12): по умолчанию пример ТЗ, правится в «Расходах»; не число — нельзя
        assert float(d["rate"]) == float(RATE)
        assert c.put("/api/ps/settings/rate", json={"value": {"x": 1}}).status_code == 400
        assert c.put("/api/ps/settings/rate", json={"value": 0.5}).status_code == 400
        assert c.put("/api/ps/settings/supplier", json={"value": 85}).status_code == 400
        ok(c.put("/api/ps/settings/rate", json={"value": 90}))
        assert float(c.get("/api/ps").json()["rate"]) == 90
        ok(c.put("/api/ps/settings/rate", json={"value": float(RATE)}))
        ok(c.post("/api/ps/topups", json={"rub": 8440, "usdt": 98.5, "source": "WhiteBird"}))   # старые пополнения — в итоги
        # сообщение поставщика → поля формы; сохраняется только кнопкой «Добавить учётку»
        assert c.post("/api/ps/accounts/parse", json={"text": "привет"}).status_code == 400
        f = c.post("/api/ps/accounts/parse", json={"text": SUPPLIER_MSG}).json()
        assert c.get("/api/ps").json()["accounts"] == []
        assert c.post("/api/ps/accounts", json={**f, "login": "x@ps.test", "totp": "не ключ"}).status_code == 400
        ok(c.post("/api/ps/accounts", json={**f, "codes": [" ".join(f["codes"])], "plus": {"usdt": 59.5},
                                             "ea_cost": {"usdt": 20.5}, "account": {"usdt": 0.5}}))
        assert c.post("/api/ps/accounts", json={"login": "A1@ps.test"}).status_code == 409        # дубль логина
        d = c.get("/api/ps").json()
        acc = d["accounts"][0]
        assert acc["codes_left"] == 3 and float(acc["cost"]) == 6897.66 and len(acc["places"]) == 4 and acc["has_2fa"]
        assert not {"password", "mail_password", "totp", "birthday"} & set(acc)              # в списке секретов нет
        assert d["free"] == {"ps4:deluxe+ea": 2, "ps5:deluxe+ea": 2} and "wallet" not in d
        # заказ из чата PREMIUM: магазин и клиент — из чата
        ok(c.post("/api/ps/orders", json={"sku": "UA-P3-PS5-D-EA-12", "chat": "https://www.avito.ru/x/u2i-ps1", "paid": True}))
        o = c.get("/api/ps").json()["orders"][0]
        assert (o["shop"], o["client"], o["status"], float(o["amount"])) == ("PREMIUM MARKET", "Иван", "paid", 3690.0)
        r = c.post(f"/api/ps/orders/{o['id']}/issue", json={"send": True}).json()
        assert r["sent"] and r["place"]["account_id"] == acc["id"] and "Резервный код: Hsp111" in r["texts"][0]
        assert "pw&1-x" in r["texts"][0] and not any("mailpw" in t or "1990" in t for t in r["texts"])   # почта — не клиенту
        assert c.post(f"/api/ps/orders/{o['id']}/issue", json={}).status_code == 409             # второй раз — нельзя
        # второй заказ PS5 (Extra) без чата — второе место PS5 той же учётки (все места равные, Макс 23.12):
        # Deluxe закрывает Extra, код следующий
        ok(c.post("/api/ps/orders", json={"sku": "UA-P3-PS5-X-12", "shop": "GameNonStop", "client": "Пётр", "paid": True}))
        o2 = c.get("/api/ps").json()["orders"][0]
        r2 = c.post(f"/api/ps/orders/{o2['id']}/issue", json={}).json()
        assert (r2["place"]["account_id"], r2["place"]["kind"]) == (acc["id"], "primary") and r["place"]["n"] != r2["place"]["n"]
        assert "222222" in r2["texts"][0] and not r2["sent"]
        # третий PS5 — мест нет
        ok(c.post("/api/ps/orders", json={"sku": "UA-P3-PS5-D-12", "shop": "GameNonStop"}))
        o3 = c.get("/api/ps").json()["orders"][0]
        assert c.post(f"/api/ps/orders/{o3['id']}/issue", json={}).status_code == 409           # не оплачен
        # оплата и повтор той же оплаты (импорт) — выручка не меняется; оплаченный без суммы второй раз — нельзя
        assert c.post(f"/api/ps/orders/{o3['id']}/pay", json={"external_id": "x1"}).json()["ok"]
        assert c.post(f"/api/ps/orders/{o3['id']}/pay", json={"external_id": "x1"}).json().get("duplicate")
        assert c.post(f"/api/ps/orders/{o3['id']}/pay", json={}).status_code == 409
        assert "Нет свободного места PS5" in c.post(f"/api/ps/orders/{o3['id']}/issue", json={}).json()["detail"]
        ok(c.post(f"/api/ps/orders/{o['id']}/refund", json={"amount": 500}))
        assert c.post(f"/api/ps/orders/{o['id']}/refund", json={"amount": 5000}).status_code == 400   # больше оплаты
        # новая цена — новым заказам, проведённый хранит свою
        ok(c.post("/api/ps/prices", json={"sku": "UA-P3-PS5-D-EA-12", "price_rub": 3990}))
        d = c.get("/api/ps").json()
        assert {p["sku"]: p["price_rub"] for p in d["prices"]}["UA-P3-PS5-D-EA-12"] == 3990
        assert float(next(x for x in d["orders"] if x["id"] == o["id"])["amount"]) == 3690
        acc = d["accounts"][0]
        assert float(acc["revenue"]) == 3690 - 500 + 2590 and acc["sold"] == 2
        # outbox: три сообщения в чат PREMIUM (данные, инструкция PS5, правила)
        async def outbox():
            con = await asyncpg.connect(DB_URL)
            try:
                return await con.fetch("SELECT account_id, chat_id, text FROM gateway2.outbox ORDER BY send_after, id")
            finally:
                await con.close()
        import asyncio
        msgs = asyncio.run(outbox())
        assert [m["chat_id"] for m in msgs] == ["u2i-ps1"] * 3 and "PlayStation 5" in msgs[1]["text"]
        # итоги месяца: выручка выданных минус возврат, себестоимость учётки целиком (первая продажа), реклама только PS
        rep = c.get(f"/api/ps/report?start={today.replace(day=1)}&end={today}").json()
        s = rep["sales"]
        assert s["orders"] == 2 and s["revenue"] == 3690 - 500 + 2590 and s["cost"] == 6897.66 and s["ads"] == 500
        assert rep["cash"]["in"] == 3690 + 2590 + 2890 and rep["cash"]["refunds"] == 500 and rep["cash"]["topups"] == 8440
        # пароль — только по кнопке, в журнале
        sec = c.get(f"/api/ps/accounts/{acc['id']}/secret").json()
        assert (sec["password"], sec["mail_password"], sec["birthday"], sec["codes"], sec["used"], sec["has_2fa"]) == \
            ("pw&1-x", "mailpw", "1/6/1990", ["333333"], 2, True) and "totp" not in sec
        import time
        before = ps.totp(RFC_KEY)[0]
        got = c.get(f"/api/ps/accounts/{acc['id']}/2fa").json()
        assert got["code"] in (before, ps.totp(RFC_KEY)[0], ps.totp(RFC_KEY, time.time() - 30)[0]) and 0 < got["left"] <= 30
        # замена: на другую учётку; на складе другой нет — ошибка, место прежнее не теряется
        assert c.post(f"/api/ps/orders/{o['id']}/replace", json={}).status_code == 409
        assert c.post(f"/api/ps/accounts/{acc['id']}/off").status_code == 409                    # на ней клиенты
        # повышение тарифа и продление EA
        ok(c.post(f"/api/ps/accounts/{acc['id']}/purchases", json={"kind": "ea", "usdt": 20.5}))
        cyc = c.get("/api/ps").json()["accounts"][0]["cycles"]
        assert [x["component"] for x in cyc].count("ea") == 2
        # места на новой учётке всегда 2 PS4 + 2 PS5 (Леонид 24.12): настройки и поля в запросе нет
        assert c.put("/api/ps/settings/places", json={"value": [{"console": "ps4", "kind": "primary"}]}).status_code == 404
        ok(c.post("/api/ps/accounts", json={"login": "a2@ps.test", "tariff": "extra", "plus": {"rub": 4541.32},
                                            "places": [{"console": "ps5", "kind": "primary"}]}))
        assert [p["console"] for p in c.get("/api/ps").json()["accounts"][0]["places"]] == ["ps4", "ps4", "ps5", "ps5"]
