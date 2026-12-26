"""Бот PS Plus (24.12): какие чаты ведёт, каталог игр Sony, промпт; на тестовой базе — счёт, «оплатил», выдача места
после оплаты (shared/ps_sale.settle), нет места, тестовый заказ. Данные учёток — выдуманные."""
import asyncio
import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from services.dialog import ps_bot, ps_games
from shared import ps, ps_sale, sales

DB_URL = os.environ.get("PS_TEST_DATABASE_URL")


def test_route_titles_and_words():
    assert ps_bot.ps_title("Подписка PS Plus Deluxe PS5 12 месяцев")
    assert ps_bot.ps_title("PlayStation Plus Extra Украина")
    assert not ps_bot.ps_title("GTA 5 на xbox или PS 4 / 5")          # общее объявление — у Xbox-бота
    assert not ps_bot.ps_title("Xbox Game Pass Ultimate 12 месяцев")
    assert not ps_bot.ps_title(None)
    for t in ("а на пс5 есть подписка?", "PS Plus сколько", "у меня плойка 4", "а для playstation делаете?",
              "ps4 подойдёт?", "подписка на сони есть?"):
        assert ps_bot.PS_SAID.search(t), t
    for t in ("ps. спасибо", "сколько стоит game pass", "у меня xbox series s", "прошу оформить"):
        assert not ps_bot.PS_SAID.search(t), t
    assert ps_bot.XBOX.search("а гейм пасс есть?")


def test_games_parse():
    page = ('<p><a href="https://store.playstation.com/ru-ua/concept/1" target="_blank" dtm-position="1" '
            'module-name="PS Plus Games List" data-dtm-label="A Plague Tale: Requiem">A Plague Tale</a></p>'
            '<a href="https://store.playstation.com/ru-ua/concept/2" module-name="PS Plus Games List" '
            'data-dtm-label="Marvel&#39;s Spider-Man: Miles Morales">x</a>'
            '<a href="x" module-name="PS Plus Games List" data-dtm-label="A Plague Tale: Requiem">дубль</a>'
            '<a href="y" module-name="Other" data-dtm-label="Не игра">нет</a>')
    games = ps_games.parse(page)
    assert [g["title"] for g in games] == ["A Plague Tale: Requiem", "Marvel's Spider-Man: Miles Morales"]
    assert games[0]["url"].endswith("/concept/1")


def test_prompt_and_parse():
    offer = [{"sku": "UA-P3-PS5-D-12", "title": "PS Plus Deluxe PS5 12 мес", "price_rub": 2890, "show": "main",
              "free": True},
             {"sku": "UA-P3-PS4-X-12", "title": "PS Plus Extra PS4 12 мес", "price_rub": 1390, "show": "request",
              "free": False}]
    p = ps_bot.system_prompt(offer, ps.TEMPLATES, ["Ghost of Tsushima", "God of War"], datetime(2026, 12, 24, 3, tzinfo=timezone.utc))
    assert "UA-P3-PS5-D-12 | PS Plus Deluxe PS5 12 мес | 2890 ₽ | основная — предлагать | есть место" in p
    assert "1390 ₽ | дешевле — по просьбе | нет места" in p and "Ghost of Tsushima; God of War" in p and "24.12.2026, 2 игр" in p
    assert "Логин:" not in p                      # шаблон с данными учётки в промпт не идёт
    # 26.12, Леонид: продаём только 12 мес, что бы ни было в объявлении; другой срок — бот отвечает сам, не Максу
    assert "Срок — только 12 месяцев, даже если в объявлении" in p and "Не продаём: другие сроки" not in p
    assert ps_bot.parse('ответ: {"reply": "Здравствуйте!", "sku": null, "paid": false, "handoff": null}') == \
        {"reply": "Здравствуйте!", "sku": None, "paid": False, "handoff": None}
    assert ps_bot.parse('{"reply": "", "paid": "да", "handoff": " "}')["paid"] is False
    with pytest.raises(ValueError):
        ps_bot.parse("не json")
    from services.dialog.brain import Msg
    now = datetime(2026, 12, 24, 15, tzinfo=timezone.utc)
    u = ps_bot.user_message(None, [], [Msg("client", "есть ps5?", now, "client"), Msg("seller", "Да", now, "bot"),
                                       Msg("seller", "Сейчас", now, "owner")], now)
    assert "ЗАКАЗ" not in u and "сейчас 24.12.2026 18:00" in u and u.endswith("Только JSON по формату из инструкции.")
    assert "Клиент: есть ps5?\n[24.12 18:00] Продавец (ты): Да\n[24.12 18:00] Продавец (владелец): Сейчас" in u
    u = ps_bot.user_message({"id": 5, "sku": "X", "amount": 2890, "status": "checking"},
                            [{"status": "issued", "sku": "X", "until": date(2027, 12, 24)}], [], now)
    assert "счёт №5" in u and "проверяем" in u and "до 24.12.2027" in u


STUBS = """
DROP SCHEMA IF EXISTS ps, sales, gateway, dialog CASCADE;
CREATE SCHEMA sales; CREATE SCHEMA gateway; CREATE SCHEMA dialog;
CREATE TABLE sales.orders (id bigserial PRIMARY KEY, chat_id text NOT NULL, account_id bigint NOT NULL, client_id bigint,
  product text NOT NULL, months int NOT NULL, amount int NOT NULL, bank text NOT NULL, status text NOT NULL DEFAULT 'awaiting',
  created_at timestamptz NOT NULL DEFAULT now(), claimed_at timestamptz, paid_at timestamptz, confirmed_by text,
  expires_at timestamptz, method text NOT NULL DEFAULT 'card', pay_gate text NOT NULL DEFAULT 'alfa', pay_id text,
  pay_url text, pay_until timestamptz, discount int NOT NULL DEFAULT 0, test boolean NOT NULL DEFAULT false, sku text);
CREATE TABLE gateway.chats (id text PRIMARY KEY, account_id bigint, client_name text, client_id bigint);
CREATE TABLE gateway.outbox (id serial, account_id bigint, chat_id text, text text, send_after timestamptz,
  reply_to timestamptz, status text NOT NULL DEFAULT 'pending');
CREATE TABLE dialog.chats (chat_id text PRIMARY KEY, ps_at timestamptz);
INSERT INTO gateway.chats VALUES ('u2i-ps1', 7, 'Иван', 77), ('u2i-ps2', 7, 'Пётр', 78);
INSERT INTO dialog.chats VALUES ('u2i-ps1', NULL), ('u2i-ps2', NULL);
"""
D5 = ps.sku("ps5", "deluxe", False)
X4 = ps.sku("ps4", "extra", False)


async def _seed(db):
    await db.execute(STUBS)
    await db.execute(ps.SCHEMA)
    await db.execute(ps_games.SCHEMA)
    t = ps_sale.today()
    acc = await db.fetchval("INSERT INTO ps.accounts (login, password) VALUES ('test1@example.com', 'Пароль-1') RETURNING id")
    await db.execute("INSERT INTO ps.places (account_id, n, console) VALUES ($1,1,'ps5'), ($1,2,'ps5'), ($1,3,'ps4')", acc)
    await db.execute("INSERT INTO ps.cycles (account_id, component, tariff, starts_on, ends_on) VALUES ($1,'plus','deluxe',$2,$3)",
                     acc, t - timedelta(days=1), t + timedelta(days=380))
    await db.execute("INSERT INTO ps.codes (account_id, code) VALUES ($1,'111111'), ($1,'222222')", acc)
    return acc


async def _order(db, chat, sku, amount, test=False):
    return await db.fetchrow("INSERT INTO sales.orders (chat_id, account_id, client_id, product, months, amount, bank, sku, test) "
                             "VALUES ($1,7,77,'ps',12,$2,'Тестбанк',$3,$4) RETURNING *", chat, amount, sku, test)


@pytest.mark.skipif(not DB_URL, reason="нужна тестовая база: PS_TEST_DATABASE_URL")
def test_settle_issue_real_db():
    import asyncpg

    async def run():
        db = await asyncpg.create_pool(DB_URL, min_size=1, max_size=3)
        try:
            acc = await _seed(db)
            async with db.acquire() as con:
                free = {r["sku"]: r["free"] for r in await ps_sale.offer(con)}
            assert free[D5] and free[ps.sku("ps4", "deluxe", False)] and not free[ps.sku("ps5", "deluxe", True)]
            o = await _order(db, "u2i-ps1", D5, 2890)
            order, place, lines = await sales.settle(db, o["id"], "platega")   # через sales — ветка PS
            assert order["status"] == "paid" and place["account_id"] == acc and place["n"] in (1, 2)
            po = await db.fetchrow("SELECT * FROM ps.orders WHERE chat_id='u2i-ps1'")
            assert (po["status"], po["shop"], po["amount"], po["client"], po["created_by"]) == \
                ("issued", "GameNonStop", 2890, "Иван", "бот")
            assert po["until"] == ps.add_months(ps_sale.today(), 12)
            pay = await db.fetchrow("SELECT * FROM ps.payments WHERE order_id=$1", po["id"])
            assert (pay["amount"], pay["channel"], pay["external_id"]) == (2890, "карта Тестбанк", f"sales:{o['id']}")
            out = [r["text"] for r in await db.fetch("SELECT text FROM gateway.outbox WHERE chat_id='u2i-ps1' ORDER BY id")]
            assert len(out) == 3 and out[0].startswith(sales.PAID) and "test1@example.com" in out[0] and "111111" in out[0]
            assert "PlayStation 5" in out[1] and "Важная информация" in out[2]
            assert any("Выдано место PS5" in x for x in lines) and not any("Пароль-1" in x for x in lines)
            assert await db.fetchval("SELECT count(*) FROM ps.codes WHERE used_at IS NOT NULL") == 1
            # повторное подтверждение (шлюз и кнопка разом) — ничего второй раз
            assert (await sales.settle(db, o["id"], "owner"))[2] is None
            assert await db.fetchval("SELECT count(*) FROM gateway.outbox") == 3
            # места нет (PS5 + EA Play): оплата в кабинете, клиенту «оплату получили», владельцу — выдать вручную
            o2 = await _order(db, "u2i-ps2", ps.sku("ps5", "deluxe", True), 3690)
            _, place2, lines2 = await sales.settle(db, o2["id"], "owner", "Доступ пришлём утром.")
            assert place2 is None and any("Нет свободного места PS5" in x and "в «Учётках» PS впишите клиента" in x for x in lines2)
            assert await db.fetchval("SELECT status FROM ps.orders WHERE chat_id='u2i-ps2'") == "paid"
            assert await db.fetchval("SELECT text FROM gateway.outbox WHERE chat_id='u2i-ps2'") == \
                f"{sales.PAID} Доступ пришлём утром."
            # тестовый заказ — кабинет и склад не трогаем
            o3 = await _order(db, "u2i-ps2", D5, 10, test=True)
            _, place3, lines3 = await sales.settle(db, o3["id"], "alfa")
            assert place3 is None and "Тестовый заказ" in lines3[1]
            assert await db.fetchval("SELECT count(*) FROM ps.orders") == 2
        finally:
            await db.close()

    asyncio.run(run())


class FakeLLM:
    def __init__(self):
        self.answers, self.seen = [], []

    async def chat(self, messages, **kw):
        self.seen.append(messages)
        return json.dumps(self.answers.pop(0), ensure_ascii=False)


class FakeDialog:
    alfa = platega = None

    def __init__(self, db):
        self.db, self.llm, self.handoffs = db, FakeLLM(), []

    @staticmethod
    def text_of(e):
        p = json.loads(e["payload"])
        return p.get("text") or f"<{p.get('type')}>"

    @staticmethod
    def image_url(e):
        return None

    async def history(self, chat_id):
        return []

    async def link_failed(self, chat_id):
        return False

    async def pay_mode(self):
        return "card"

    async def pay_trouble(self, *a, **kw):
        return False

    async def handoff(self, chat_id, account_id, reason, summary, *a, **kw):
        self.handoffs.append((reason, summary))


def _ev(text, kind="text"):
    now = datetime.now(timezone.utc)
    return {"kind": "client_message", "created_at": now,
            "payload": json.dumps({"type": kind, "text": text, "created": int(now.timestamp())})}


@pytest.mark.skipif(not DB_URL, reason="нужна тестовая база: PS_TEST_DATABASE_URL")
def test_bot_flow_real_db(monkeypatch):
    import asyncpg
    from services.dialog.brain import Msg

    async def create_order(db, chat_id, account_id, client_id, product, months, amount, tz, discount=0, ip=None,
                           pay_gate="alfa"):
        row = await db.fetchrow("INSERT INTO sales.orders (chat_id, account_id, client_id, product, months, amount, bank) "
                                "VALUES ($1,$2,$3,$4,$5,$6,'Тестбанк') RETURNING *", chat_id, account_id, client_id,
                                product, months, amount)
        return row, 1, 10

    monkeypatch.setattr(sales, "create_order", create_order)
    monkeypatch.setattr(sales, "pay_ready", lambda: True)
    monkeypatch.setattr(sales, "pay_text", lambda o: f"Перевод на карту Тестбанк\nСумма: {o['amount']} ₽")

    async def run():
        db = await asyncpg.create_pool(DB_URL, min_size=1, max_size=3)
        try:
            await _seed(db)
            await db.execute("INSERT INTO ps.games (title) VALUES ('Ghost of Tsushima')")
            dlg = FakeDialog(db)
            now = datetime.now(timezone.utc)
            chat = await db.fetchrow("SELECT * FROM dialog.chats WHERE chat_id='u2i-ps1'")
            assert await ps_bot.route(db, "u2i-ps1", chat, "Подписка PS Plus Deluxe PS5", "")
            assert not await ps_bot.route(db, "u2i-ps1", chat, "Xbox Game Pass", "сколько стоит?")
            assert await ps_bot.route(db, "u2i-ps1", chat, "Xbox Game Pass", "а на пс5 есть?")
            assert not await ps_bot.route(db, "u2i-ps1", chat, "Xbox Game Pass", "играл на пс4, теперь купил xbox")
            hist = [Msg("client", "Deluxe на PS5, давайте")]
            # клиент выбрал — счёт: ответ нейросети + реквизиты кодом, заказ PS с позицией
            dlg.llm.answers.append({"reply": "Оформляю PS Plus Deluxe для PS5 на 12 мес — 2 890 ₽.", "sku": D5,
                                    "paid": False, "handoff": None})
            await db.execute("UPDATE gateway.outbox SET status='sent'")   # прошлый ответ ушёл клиенту
            await ps_bot.handle(dlg, "u2i-ps1", 7, [_ev("Deluxe на PS5, давайте")], hist, "PS Plus", 77, now, (0, 0))
            o = await db.fetchrow("SELECT * FROM sales.orders WHERE chat_id='u2i-ps1'")
            assert (o["product"], o["sku"], o["amount"], o["months"]) == ("ps", D5, 2890, 12)
            text = await db.fetchval("SELECT text FROM gateway.outbox WHERE chat_id='u2i-ps1' ORDER BY id DESC LIMIT 1")
            assert text.startswith("Оформляю") and "Сумма: 2890 ₽" in text and "Xbox" not in text
            assert await db.fetchval("SELECT ps_at IS NOT NULL FROM dialog.chats WHERE chat_id='u2i-ps1'")
            system = dlg.llm.seen[0][0]["content"]
            assert "Ghost of Tsushima" in system and D5 in system and "ЗАКАЗ" not in dlg.llm.seen[0][1]["content"]
            assert dlg.llm.seen[0][1]["role"] == "user" and len(dlg.llm.seen[0]) == 2
            # тот же выбор ещё раз — второй счёт не заводим, реквизиты не повторяем
            dlg.llm.answers.append({"reply": "Да, всё верно.", "sku": D5, "paid": False, "handoff": None})
            await db.execute("UPDATE gateway.outbox SET status='sent'")   # прошлый ответ ушёл клиенту
            await ps_bot.handle(dlg, "u2i-ps1", 7, [_ev("точно 12 мес?")], hist, "PS Plus", 77, now, (0, 0))
            assert await db.fetchval("SELECT count(*) FROM sales.orders") == 1
            assert await db.fetchval("SELECT text FROM gateway.outbox ORDER BY id DESC LIMIT 1") == "Да, всё верно."
            assert "ЗАКАЗ: счёт" in dlg.llm.seen[1][1]["content"]
            # «оплатил» — на проверку, карту подтверждает Макс (кнопка в VK)
            dlg.llm.answers.append({"reply": "Спасибо!", "sku": None, "paid": True, "handoff": None})
            await db.execute("UPDATE gateway.outbox SET status='sent'")   # прошлый ответ ушёл клиенту
            await ps_bot.handle(dlg, "u2i-ps1", 7, [_ev("оплатил")], hist, "PS Plus", 77, now, (0, 0))
            assert await db.fetchval("SELECT status FROM sales.orders") == "checking"
            assert await db.fetchval("SELECT text FROM gateway.outbox ORDER BY id DESC LIMIT 1") == sales.PAY_CHECKING
            assert dlg.handoffs[-1][0] == "payment"
            # нет места (PS5 + EA Play) — счёт не выставляем, Максу
            dlg.llm.answers.append({"reply": "Оформляю.", "sku": ps.sku("ps5", "deluxe", True), "paid": False,
                                    "handoff": None})
            await db.execute("UPDATE gateway.outbox SET status='sent'")   # прошлый ответ ушёл клиенту
            await ps_bot.handle(dlg, "u2i-ps2", 7, [_ev("давайте с EA")], hist, "PS Plus", 78, now, (0, 0))
            assert await db.fetchval("SELECT count(*) FROM sales.orders WHERE chat_id='u2i-ps2'") == 0
            assert await db.fetchval("SELECT text FROM gateway.outbox ORDER BY id DESC LIMIT 1") == ps_bot.HANDOFF
            assert dlg.handoffs[-1][0] == "nonstandard" and "свободного места нет" in dlg.handoffs[-1][1]
            # вопрос не по силам — без да/нет, Максу
            dlg.llm.answers.append({"reply": "Да, конечно можно!", "sku": X4, "paid": False,
                                    "handoff": "просит подписку на 3 месяца"})
            await db.execute("UPDATE gateway.outbox SET status='sent'")   # прошлый ответ ушёл клиенту
            await ps_bot.handle(dlg, "u2i-ps2", 7, [_ev("а на 3 месяца можно?")], hist, "PS Plus", 78, now, (0, 0))
            assert await db.fetchval("SELECT text FROM gateway.outbox ORDER BY id DESC LIMIT 1") == ps_bot.HANDOFF
            assert dlg.handoffs[-1] == ("nonstandard", "PS Plus: просит подписку на 3 месяца")
            assert await db.fetchval("SELECT count(*) FROM sales.orders WHERE chat_id='u2i-ps2'") == 0   # и без счёта
            # про Xbox — снова Xbox-бот
            chat = await db.fetchrow("SELECT * FROM dialog.chats WHERE chat_id='u2i-ps2'")
            assert chat["ps_at"] and not await ps_bot.route(db, "u2i-ps2", chat, None, "а game pass сколько?")
            assert await db.fetchval("SELECT ps_at FROM dialog.chats WHERE chat_id='u2i-ps2'") is None
        finally:
            await db.close()

    asyncio.run(run())


def test_loyal_nudge_skips_ps_chats(monkeypatch):
    """Обзор 25.12: «скидка 100 ₽ постоянному» — Xbox-акция; в чате PS бот PS о ней не знает и выставил бы полную цену."""
    from services.dialog import worker
    from shared import crm

    class DB:
        def __init__(self):
            self.out = []

        async def fetch(self, sql, *a):
            if "FROM dialog.chats c" in sql:
                return [{"chat_id": "ps-title", "account_id": 1, "client_id": 11, "item_title": "PS Plus Deluxe PS5 12 мес", "ps_at": None},
                        {"chat_id": "ps-said", "account_id": 1, "client_id": 12, "item_title": "Xbox Game Pass Ultimate", "ps_at": datetime.now(timezone.utc)},
                        {"chat_id": "xbox", "account_id": 1, "client_id": 13, "item_title": "Xbox Game Pass Ultimate", "ps_at": None}]
            return []

        async def execute(self, sql, *a):
            if "gateway.outbox" in sql:
                self.out.append(a[1])

    async def no(*a, **kw):
        return False

    async def none(*a, **kw):
        return None
    monkeypatch.setattr(crm, "is_new", no)
    monkeypatch.setattr(sales, "open_order", none)
    w = worker.Dialog.__new__(worker.Dialog)
    w.db = DB()
    asyncio.run(w.loyal_watch())
    assert w.db.out == ["xbox"]
