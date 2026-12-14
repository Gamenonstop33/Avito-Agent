"""Продажи игр (06.12): разбор переписки, утренний список владельцу, правка списком — и три цифры кабинета."""
import asyncio
from datetime import date, datetime, timezone

from services.owner_bot import main as owner_main
from services.panel import analytics
from shared import games


def test_markup_gta6_and_others():
    assert games.cost_of("GTA 6", 8200) == 7200 and games.cost_of("Grand Theft Auto VI", 7600) == 6600
    assert games.cost_of("EA FC 27", 4400) == 3600 and games.cost_of("GTA 5", 2350) == 1650   # 30% от 2350 — 700
    # дешёвые: наценка не больше 30% цены (Леонид: MK11 за 1100 — «300 это прибыль, а не за сколько купили»)
    assert games.cost_of("Mortal Kombat 11", 1100) == 770 and games.cost_of("Metro Exodus", 950) == 670


def test_parse_owner_list():
    rows, errors = games.parse("GTA 6 | 3 490 ₽ | 2490 | https://www.avito.ru/profile/messenger/channel/u2i-abc~D_1\n"
                               "EA FC 26 | 2500\nбред\nRDR2|2000|1200|u2i-x\nFC 26 | ? | 0")
    assert rows == [{"game": "GTA 6", "amount": 3490, "cost": 2490, "chat_id": "u2i-abc~D_1"},
                    {"game": "EA FC 26", "amount": 2500, "cost": 1750, "chat_id": None},
                    {"game": "RDR2", "amount": 2000, "cost": 1200, "chat_id": "u2i-x"}]
    assert errors == ["бред", "FC 26 | ? | 0"]
    assert games.parse("0") == ([], []) and games.parse("нет") == ([], [])


def test_report_lists_and_round_trip():
    rows = [{"game": "GTA 6", "amount": 3490, "cost": 2490, "chat_id": "u2i-abc"},
            {"game": "FC 26", "amount": 0, "cost": 0, "chat_id": None}]
    text = games.report(date(2026, 12, 5), "PREMIUM MARKET", rows, 2)
    assert "Игры за 05.12 — PREMIUM MARKET" in text and "продал клиенту за 3 490 ₽" in text
    assert "GTA 6 | продал клиенту за 3490 | сам заплатил 2490 |" in text and "FC 26 | продал клиенту за ? | сам заплатил 0" in text
    assert "Ещё 2 чатов" in text
    assert "не нашёл" in games.report(date(2026, 12, 5), "X", [])
    # список, который владелец копирует, разбирается обратно (кроме «?» — сумму надо вписать)
    back, errors = games.parse(games.lines(rows[:1]))
    assert back == [rows[0]] and not errors
    assert "наценка 1 000 ₽" in games.describe(rows[:1])


def test_parse_found_cleans_llm_answer():
    assert games.parse_found({"games": [{"game": "GTA 6 | PS", "amount": "3490.0"}, {"game": "", "amount": 1},
                                        {"game": "X", "amount": None}, {"game": "Y", "amount": "дорого"}]}) == [
        {"game": "GTA 6 / PS", "amount": 3490}, {"game": "X", "amount": 0}, {"game": "Y", "amount": 0}]
    assert games.parse_found({}) == [] and games.parse_found(None) == []


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.seen = answers, []

    async def chat_json(self, system, text, **kw):
        self.seen.append((system, text))
        return self.answers.pop(0)


def test_find_reads_candidates_and_counts_cost(monkeypatch):
    async def cands(db, day):
        return [{"chat_id": "u2i-a"}, {"chat_id": "u2i-b"}, {"chat_id": "u2i-c"}]

    async def text(db, chat_id, day):
        return "" if chat_id == "u2i-c" else f"переписка {chat_id}"

    async def orders(db, chat_id, day):
        return "\nзаказ подписки\n" if chat_id == "u2i-b" else ""
    monkeypatch.setattr(games, "candidates", cands)
    monkeypatch.setattr(games, "transcript", text)
    monkeypatch.setattr(games, "paid_orders", orders)
    monkeypatch.setattr(games, "MAX_CHATS", 2)
    llm = FakeLLM([{"games": [{"game": "GTA 6", "amount": 3490}]}, {"games": []}])
    found, skipped = asyncio.run(games.find(None, llm, date(2026, 12, 5)))
    assert found == [{"chat_id": "u2i-a", "game": "GTA 6", "amount": 3490, "cost": 2490}] and skipped == 1   # 30% — 1050
    assert "05.12.2026" in llm.seen[0][0] and "заказ подписки" in llm.seen[1][0]


class DailyDB:
    def __init__(self):
        self.daily = {}

    async def fetchval(self, sql, *a):
        return self.daily.get("games")

    async def execute(self, sql, *a):
        self.daily["games"] = a[0]


def test_games_report_once_a_day_after_ten(monkeypatch):
    sent, found_for = [], []

    async def find(db, llm, day):
        found_for.append(day)
        return [{"chat_id": "u2i-a", "game": "GTA 6", "amount": 3490, "cost": 2490}], 0

    async def save(db, day, found):
        pass

    async def rows(db, day):
        return [{"chat_id": "u2i-a", "game": "GTA 6", "amount": 3490, "cost": 2490, "status": "draft"}]

    async def alert(db, text, kb=None, **kw):
        sent.append((text, kb))
    monkeypatch.setattr(owner_main.games, "find", find)
    monkeypatch.setattr(owner_main.games, "save_found", save)
    monkeypatch.setattr(owner_main.games, "day_rows", rows)
    monkeypatch.setattr(owner_main.alerts, "send_alert", alert)
    db = DailyDB()
    early = datetime(2026, 12, 6, 6, 59, tzinfo=timezone.utc)   # 09:59 МСК
    assert not asyncio.run(owner_main.games_report(db, None, early))
    ten = datetime(2026, 12, 6, 7, 0, tzinfo=timezone.utc)
    assert asyncio.run(owner_main.games_report(db, None, ten))
    assert not asyncio.run(owner_main.games_report(db, None, ten.replace(hour=12)))
    assert found_for == [date(2026, 12, 5)] and len(sent) == 1
    text, kb = sent[0]
    assert "GTA 6 | продал клиенту за 3490 | сам заплатил 2490" in text and "games_ok:2026-12-05" in str(kb) and "games_edit:2026-12-05" in str(kb)


def test_three_figures():
    d1 = date(2026, 12, 2)
    f = {"sales": [{"day": d1, "shop": "GameNonStop", "n": 2, "rev": 4000, "est_n": 0, "est": 0}],
         "spend": [{"day": d1, "shop": "GameNonStop", "kind": "presence", "amt": 500}],
         "own": [{"day": d1, "shop": "GameNonStop", "category": "Авитологи", "amt": 300},
                 {"day": d1, "shop": "GameNonStop", "category": analytics.COMP, "amt": -100}],
         "traffic": [], "stock": [{"day": d1, "shop": "GameNonStop", "n": 1, "unpriced": 0, "amt": 1005}],
         "tax": [], "acq": [],
         "games": [{"day": d1, "shop": "GameNonStop", "n": 1, "rev": 3490, "amt": 2490, "draft": 1}],
         "personal": [{"day": d1, "shop": "GameNonStop", "n": 1, "unpriced": 0, "amt": 3000}],
         "full": [{"day": d1, "shop": "GameNonStop", "amt": 1500}]}
    t = analytics.totals(f)
    assert t["revenue"] == 7490 and t["sales"] == 3 and t["games_draft"] == 1
    assert t["expenses"] == 500 + 1005 + 2490 + 3000 + 200
    assert t["profit"] == 7490 - 7195                     # деньги: учётки в день активации
    assert t["net"] == 7490 - (500 + 2490 + 3000 + 200) - 1500   # чистая: учётки на весь проданный срок
    s = analytics.series(f, d1, d1, "day")[0]
    assert s["revenue"] == {"GameNonStop": 7490} and s["sales"] == 3 and s["profit"] == t["profit"]
    tree = {n["key"]: n["amount"] for n in analytics.spend_tree(f, [])}
    assert tree["games"] == 2490 and tree["personal"] == 3000 and tree["own"] == 200


def test_term_rule_and_not_other():
    assert "ARRAY[2, 4, 6, 10]" in analytics._TERM and "{m}" in analytics._TERM
    assert "2026-12-01" in analytics.NOT_OTHER and analytics.COMP in analytics.INCOME
    assert analytics.COMP not in analytics.CATEGORIES   # 14.12: Димана из выбора статей убрали
    assert "crm2.game_sales" in analytics.SCHEMA and "crm.game_sales" in analytics.SCHEMA


def test_buttons_each_in_own_row_and_days_menu():
    kb = owner_main.games_keyboard(date(2026, 12, 5))
    assert [[b["action"]["label"] for b in row] for row in kb["buttons"]] == [["✅ Всё верно"], ["✏️ Исправить"]]
    assert "games_menu" in str(owner_main.MENU)

    class DB:
        async def fetch(self, sql, *a):
            assert a[0] == date(2026, 11, 29)
            return [{"day": date(2026, 12, 5), "n": 1, "draft": 1}, {"day": date(2026, 12, 3), "n": 3, "draft": 0}]
    kb = asyncio.run(owner_main.games_days(DB(), datetime(2026, 12, 6, 13, tzinfo=timezone.utc)))
    labels = [b["action"]["label"] for row in kb["buttons"] for b in row]
    assert labels[0] == "05.12 — 1 шт ❗" and labels[2] == "03.12 — 3 шт" and labels[1] == "04.12 — нет" and len(labels) == 7
    assert kb["inline"] and len(kb["buttons"]) <= 6
