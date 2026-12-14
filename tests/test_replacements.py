"""Замены и долг клиентам (06.12, шаг 2 учёта): состояния мест, долг по цене месяца учётки остатка, выдача замены."""
import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone

import pytest

from services.owner_bot import main as owner_main
from services.panel import accounts
from shared import debt, replace

TODAY = date(2026, 12, 10)


def place(**kw):
    r = {"id": 1, "n": 1, "client": "Иван", "aend": date(2027, 1, 1), "u": date(2027, 6, 1), "burned": False,
         "replaced": False, "chat_id": "u2i-a", "shop": "GameNonStop"}
    return r | kw


def test_states():
    assert debt.classify(place(aend=date(2027, 7, 1)), TODAY) == "covered"
    assert debt.classify(place(aend=date(2026, 12, 12), u=date(2026, 12, 15)), TODAY) == "covered"   # 3 дня — погрешность
    assert debt.classify(place(replaced=True, aend=date(2026, 12, 1)), TODAY) == "replaced"
    # кончилась до учёта замен без видимой замены — считаем заменённым (Леонид 06.12)
    assert debt.classify(place(aend=date(2026, 12, 1)), TODAY) == "legacy"
    assert debt.classify(place(aend=date(2026, 12, 8)), TODAY) == "overdue"      # кончилась после 06.12
    assert debt.classify(place(aend=date(2026, 11, 20), burned=True), TODAY) == "overdue"   # сгорела — всегда
    assert debt.classify(place(aend=date(2026, 12, 15)), TODAY) == "week"
    assert debt.classify(place(aend=date(2026, 12, 30)), TODAY) == "month"
    assert debt.classify(place(aend=date(2027, 2, 1)), TODAY) == "later"


def test_term_and_owed():
    assert [debt.term_for(x) for x in (0.3, 1.2, 2, 3.5, 4.01, 5.9, 6.5, 9.9, 10.2, 14)] == [2, 2, 2, 4, 4, 6, 6, 10, 10, 10]   # остаток округляем вверх: 3,5 мес — учётка на 4
    assert debt.owed_months(place(aend=date(2027, 1, 1), u=date(2027, 7, 2)), TODAY) == pytest.approx(182 / 30.44)
    assert debt.owed_months(place(aend=date(2026, 12, 8), u=date(2027, 1, 9)), TODAY) == pytest.approx(30 / 30.44)
    pp = {2: 990, 4: 1940, 6: 2890}
    assert debt.rate(pp, 2) == pytest.approx(990 / 4 * 1.015) and debt.rate(pp, 6) == pytest.approx(2890 / 12 * 1.015)


class PlacesDB:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, sql, *a):
        if "purchase_prices" in sql:
            return [{"months": 2, "price": 990}, {"months": 4, "price": 1940}, {"months": 6, "price": 2890},
                    {"months": 10, "price": 4810}]
        assert "sales.accounts" in sql and "диман" in sql and a[0] == TODAY
        return self.rows


def test_places_summary_and_due():
    rows = [place(id=1, aend=date(2026, 12, 8), u=date(2027, 2, 8)),                 # просрочено, 2 мес
            place(id=2, aend=date(2026, 12, 14), u=date(2027, 6, 14)),               # неделя, 6 мес
            place(id=3, aend=date(2027, 3, 1), u=date(2027, 4, 1)),                  # позже, 1 мес
            place(id=4, aend=date(2026, 11, 1), u=date(2027, 4, 1)),                 # legacy
            place(id=5, aend=date(2027, 8, 1), u=date(2027, 4, 1))]                  # хватает
    got = asyncio.run(debt.places(PlacesDB(rows), [("GameNonStop", "gateway")], TODAY))
    by = {r["id"]: r for r in got}
    assert [by[i]["state"] for i in range(1, 6)] == ["overdue", "week", "later", "legacy", "covered"]
    assert by[2]["term"] == 6 and by[2]["buy"] == pytest.approx(2890 / 2 * 1.015)
    assert by[1]["term"] == 2 and by[4]["debt"] == 0 and by[5]["owed"] == 0
    s = debt.summary(got)
    assert s["clients"] == 3 and s["overdue"] == 1 and s["week"] == 1 and s["legacy"] == 1
    assert s["buy30_n"] == 2 and s["buy30"] == round((990 + 2890) / 2 * 1.015)
    assert s["amount"] == round(sum(r["debt"] for r in got))
    assert [r["id"] for r in debt.due(got)] == [1, 2]
    assert debt.place_label(by[1]) == "№1/осн" and debt.place_label(place(n=2)) == "№1/доп"


def test_months_left_and_basis():
    assert replace.months_left(date(2027, 6, 10), TODAY) == 6 and replace.months_left(date(2026, 12, 20), TODAY) == 1
    assert replace.months_left(date(2026, 12, 1), TODAY) == 0
    assert accounts.parse("slot1_basis", "Замена") == ("slot1_basis = $2", "замена")
    assert accounts.parse("slot3_basis", "")[1] is None
    with pytest.raises(Exception):
        accounts.parse("slot2_basis", "подарок")


class Con:
    """Поддельная база для replace(): учётки, журнал, чат, настройки, очередь сообщений."""
    def __init__(self, mode="creds"):
        self.accounts = {
            7: {"id": 7, "slot1_client": "Иван", "slot1_from": date(2026, 9, 1), "slot1_months": 12,
                "slot1_until": date(2027, 9, 1), "slot1_chat": None},
            9: {"id": 9, "months": 6, "email": "n@x.y", "login": None, "password": "pw", "recovery_email": None,
                "expires_at": datetime(2027, 6, 1, tzinfo=timezone.utc)}}
        self.log, self.outbox, self.mode, self.picked = [], [], mode, None

    @asynccontextmanager
    async def acquire(self):
        yield self

    def transaction(self):
        @asynccontextmanager
        async def t():
            yield
        return t()

    async def execute(self, sql, *a):
        if "INSERT INTO sales.replacements" in sql:
            self.log.append(a)
        elif "outbox" in sql:
            self.outbox.append((sql, a))
        elif "SET slot1_chat" in sql:
            self.accounts[a[0]]["slot1_chat"] = a[1]

    async def fetchval(self, sql, *a):
        if "FROM sales.replacements" in sql:
            return bool(self.log)
        if "settings" in sql:
            assert "sales2.settings" in sql
            return self.mode

    async def fetch(self, sql, *a):
        assert "status = 'free'" in sql and "LIMIT 200" in sql
        self.picked = a
        return [self.accounts[9] | {"months": 6}]

    async def fetchrow(self, sql, *a):
        if "FOR UPDATE" in sql:
            return self.accounts.get(a[0])
        if "gateway2.chats" in sql:
            return {"account_id": 55} if a[0] == "u2i-x" else None
        if "UPDATE sales.accounts SET slot1_client" in sql:
            assert "'замена'" in sql and a[1] == "Иван" and a[2] == date(2026, 9, 1) and a[3] == 12
            return self.accounts[9] | {"slot1_client": a[1]}
        raise AssertionError(sql)


def test_replace_issues_and_logs():
    con = Con()
    assert asyncio.run(replace.replace(con, 7, 1, "vk:1", "2", None, "PREMIUM MARKET", TODAY))[0] == "NO_CHAT"
    err, lines = asyncio.run(replace.replace(con, 7, 1, "vk:1", "2", "u2i-x", "PREMIUM MARKET", TODAY))
    assert err is None and con.picked == ("console", 9, 1, False)   # остаток 9 мес, место «основа»
    assert con.log and con.log[0][:4] == (7, 1, 9, 1) and con.log[0][8] == "PREMIUM MARKET"
    assert con.accounts[7]["slot1_chat"].endswith("u2i-x")             # ссылку владельца запомнили
    assert len(con.outbox) == 3 and "gateway2.outbox" in con.outbox[0][0] and "до 01.09.2027" in con.outbox[0][1][2]
    assert "Логин: n@x.y" in con.outbox[1][1][2] and "сделать домашней" in con.outbox[2][1][2]
    assert "№7 на №9" in lines[0] and "понадобится ещё замена" in lines[1]
    # второй раз — уже заменён
    assert "уже выдали" in asyncio.run(replace.replace(con, 7, 1, "vk:1", "2", "u2i-x", "PREMIUM MARKET", TODAY))[0]


def test_replace_without_creds_mode_does_not_message_client():
    con = Con(mode="self")
    err, lines = asyncio.run(replace.replace(con, 7, 1, "vk:1", "2", "u2i-x", "PREMIUM MARKET", TODAY))
    assert err is None and not con.outbox and "подключите его сами" in lines[-1]


def test_vk_list_lines_and_buttons(monkeypatch):
    rows = [place(id=i, aend=date(2026, 12, 8), u=date(2027, 2, 8), owed=2.0, debt=500.0, buy=500.0, term=2,
                  state="overdue") for i in range(1, 13)]

    async def fake_rows(db):
        return rows
    monkeypatch.setattr(owner_main, "repl_rows", fake_rows)
    text, kb = asyncio.run(owner_main.repl_report(None))
    assert "Нужна сейчас: 12" in text and "1. ❗ №1/осн Иван — учётка кончилась 08.12, клиенту до 08.02.2027 (2,0 мес)" in text
    btns = [b for row in kb["buttons"] for b in row]
    assert len(btns) == owner_main.REPL_BUTTONS and "repl:1:1" in btns[0]["action"]["payload"]
    async def no_rows(db):
        return []
    monkeypatch.setattr(owner_main, "repl_rows", no_rows)
    text, kb = asyncio.run(owner_main.repl_report(None))
    assert kb is None and "менять никого не нужно" in text


def test_account_life_check():
    """Шаг 3 (Макс п.12): учётке не хватает больше недели до срока клиента на ней — берём другую; нет свежих — живущую дольше."""
    from shared import sales
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    old6 = {"id": 1, "months": 6, "expires_at": datetime(2027, 3, 1, tzinfo=timezone.utc)}    # 6-мес, живёт ещё ~2,7 мес
    new4 = {"id": 2, "months": 4, "expires_at": datetime(2027, 4, 8, tzinfo=timezone.utc)}    # 4-мес, свежая
    old4 = {"id": 3, "months": 4, "expires_at": datetime(2027, 1, 20, tzinfo=timezone.utc)}
    assert not sales.fresh(old6, 12, now) and sales.fresh(new4, 12, now)
    assert sales.fresh(new4 | {"expires_at": datetime(2027, 4, 4, tzinfo=timezone.utc)}, 12, now)   # не хватает 6 дней — ок
    assert sales.fresh(old6, 2, now)                       # купили 2 мес — 6-мес учётки с 2,7 мес жизни хватает
    assert sales.choose([old6, new4, old4], 12, now)["id"] == 2      # длинная, но старая — пропускаем
    assert sales.choose([old6, old4], 12, now)["id"] == 1            # свежих нет — та, что проживёт дольше
    assert sales.choose([], 12, now) is None
    assert sales.fresh({"months": 2, "expires_at": None}, 2, now)
