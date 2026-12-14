"""03.12 (Макс): «нет аккаунта» — продаём подписку, владельца зовём после оплаты; «ассистент» — следующий шаг и после слов владельца."""
import asyncio
from datetime import datetime, timedelta, timezone

from services.dialog import brain
from services.dialog.worker import Dialog
from shared import sales

NOW = datetime.now(timezone.utc)
ROWS = {"console": {2: 1190, 12: 4390}, "pc": {1: 400}, "personal": {12: 8490}}


def msg(origin, text, minutes=1):
    return brain.Msg("client" if origin == "client" else "seller", text, NOW - timedelta(minutes=minutes), origin)


def test_no_account_words():
    for t in ("У меня аккаунта нету можете вместе с аккаунтом гейм пасс подключить", "Аккаунта нет, сможете ли создать ?",
              "Просто у меня совсем нету аккаунта", "У меня своего аккаунта иксбокс нету", "Если нет учетной записи?",
              "Сможешь создать акк", "xbox one s, аккаунта нет, какой прайс"):
        assert brain.NO_ACC_Q.search(t), t
    for t in ("В моем аккаунте нет NHL 26", "снова нету подписки на аккаунте", "активной подписки на аккаунте нет",
              "на мой аккаунт будет?", "Слипинг догса нету на аккаунте", "оставим 2"):
        assert not brain.NO_ACC_Q.search(t), t
    assert not brain.own_unclear(["Просто у меня своего аккаунта нету", "6 мес"])     # это не «на мой аккаунт?»
    assert brain.own_unclear(["на мой аккаунт будет?", "6 мес"])


def test_guard_sells_instead_of_handoff():
    h = {"reason": "nonstandard", "summary": "У клиента нет аккаунта Xbox — нужен пустой личный аккаунт"}
    text, handoff = brain.no_account_guard("Уточню и напишу Вам.", h, "{прайс}")
    assert handoff is None and "предоставим" in text and "Уточню" not in text and "{прайс}" in text
    game = {"reason": "game", "summary": "цена GTA 6"}                 # другая причина — владельцу, как раньше
    assert brain.no_account_guard("Уточню и напишу Вам.", game) == ("Уточню и напишу Вам.", game)
    text, _ = brain.no_account_guard("Аккаунт предоставим. На какой срок?", None, "На какой срок оформляем?")
    assert text == "Аккаунт предоставим. На какой срок?"


def test_assistant_word():
    assert brain.assist_cmd("Ассистент") == "on" and brain.assist_cmd("ассистнет") == "on" and brain.assist_cmd("стоп ассистент") == "off"
    assert brain.assist_cmd("Ассистент продублируй ссылку") == "on"
    assert brain.assist_note("Ассистент продублируй ссылку") == "продублируй ссылку" and brain.assist_note("ассистент") == ""
    for t in ("Ассортимент большой", "ассистент подключит", "Ассистент ответит Вам позже", "аккаунт предоставим", "2 мес за 1090 сделаем", "", None, "Здравствуйте"):
        assert brain.assist_cmd(t) is None, t
    assert "остановился продавец" in brain.assist_block([msg("client", "2"), msg("owner", "2 мес за 1090 сделаем")])
    assert "осталось без ответа" in brain.assist_block([msg("client", "2")]) and "{first}" not in brain.assist_block([])


def test_owner_offer():
    def offer(text, origin="owner", minutes=1):
        o = brain.owner_offer([msg("client", "2"), msg(origin, text, minutes)], ROWS, NOW)
        return o and (o["months"], o["price"])
    assert offer("2 мес за 990 выйдет со скидкой") == (2, 990) and offer("12 мес за 4290 ссылку на оплату пришлю") == (12, 4290)
    assert offer("2 мес за 99 сделаем") is None and offer("гта 6 7100 стандарт") is None         # опечатка, игра
    assert offer("2 мес — 1190\n12 мес — 4390") is None                                           # прайс, не предложение
    assert offer("2 мес за 990", "bot") is None and offer("2 мес за 990", minutes=60 * 25) is None


class DB:
    def __init__(self, rows):
        self.rows, self.done = rows, []

    async def fetch(self, sql, *a):
        return self.rows

    async def execute(self, sql, *a):
        self.done.append((sql, a))


def watch(row, dark=False):
    d = Dialog.__new__(Dialog)
    d.db, said = DB([row]), []

    async def alert(chat_id, head):
        said.append(head)

    async def is_dark(now):
        return dark
    d.account_alert, d.dark = alert, is_dark
    asyncio.run(d.account_watch(NOW))
    return said, d.db.done


def test_owner_is_called_after_payment_and_reminded_once():
    row = {"chat_id": "u2i-a", "acc_need_at": NOW, "acc_pings": 0, "done": False}
    said, done = watch(row)
    assert len(said) == 1 and "создайте пустую учётку" in said[0] and done[0][1] == ("u2i-a", True)
    said, done = watch(row | {"acc_pings": 1})
    assert "Напоминание" in said[0] and done[0][1] == ("u2i-a", False)         # acc_need_at обнуляется — больше не зовём
    assert watch(row, dark=True) == ([], [])                                   # ночью ждём утра
    said, done = watch(row | {"done": True})                                   # владелец уже написал в чат
    assert not said and "no_account=false" in done[0][0]


def test_client_is_asked_once_after_payment():
    assert "точно нет своего аккаунта" in sales.ACC_AFTER.format(when="пришлём сюда отдельным сообщением")
