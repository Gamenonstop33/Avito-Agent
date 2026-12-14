"""02.12: автовыдача с кодами — строка про код в инструкциях, ответ бота «код придёт сюда», почта ждёт клиента."""
import asyncio
from datetime import datetime, timedelta, timezone

from services.dialog import brain
from services.dialog import worker as W
from services.mailin import main as M
from shared import sales


def test_instructions_tell_to_write_code():
    for text in (sales.CREDS_FIRST, sales.CREDS_SECOND, sales.PC_STEPS):
        assert "«код»" in text and "придёт в этот чат" in text
    msgs = sales.issue_messages("console", {"email": "a@b.c", "login": None, "password": "p", "recovery_email": "x"},
                                creds=True, slot=1)
    assert sales.CODE_STEP in msgs[2] and "x" not in msgs[1]   # резервную почту консоли по-прежнему не показываем
    assert all(len(m) < 1000 for m in msgs)                     # Avito не принимает длиннее 1000


class FakeDB:
    def __init__(self, sent=False):
        self.sent, self.calls = sent, []

    async def fetchval(self, sql, *a):
        self.calls.append(sql)
        return 1 if self.sent and "mail.inbox" in sql else None

    async def execute(self, sql, *a):
        self.calls.append(sql)


def run_reply(monkeypatch, acc, mode, sent=False):
    async def account(db, chat):
        return acc

    async def auto(db):
        return mode
    monkeypatch.setattr(sales, "mail_code_account", account)
    monkeypatch.setattr(sales, "auto_issue", auto)
    w = W.Dialog.__new__(W.Dialog)
    w.db = FakeDB(sent)
    return asyncio.run(w.mail_code_reply("u2i-x")), w.db.calls


def test_bot_says_code_comes_here_in_creds_mode(monkeypatch):
    reply, calls = run_reply(monkeypatch, {"id": 2024, "product": "console"}, "creds")
    assert reply == brain.CODE_MAIL and any("code_wait_at=now()" in c for c in calls)
    reply, _ = run_reply(monkeypatch, {"id": 2024, "product": "console"}, "creds", sent=True)
    assert reply == brain.CODE_MAIL_SENT                        # код уже ушёл в чат — «он выше»
    assert run_reply(monkeypatch, {"id": 2024, "product": "console"}, "self")[0] is None   # код с экрана — Максу
    assert run_reply(monkeypatch, {"id": 7, "product": "pc"}, "off")[0] == brain.CODE_MAIL  # ПК всегда входит паролем
    assert run_reply(monkeypatch, None, "creds")[0] is None      # почта учётки не наша — как раньше


def test_mail_waits_for_client_then_sends(monkeypatch):
    now = datetime.now(timezone.utc)
    state = {"n": 0, "sent": [], "owner": []}

    async def cands(db, stock):
        state["n"] += 1   # сначала клиент молчит, со второй проверки — написал «код»
        last = now - timedelta(hours=2) if state["n"] < 3 else datetime.now(timezone.utc)
        return [("", "u2i-a", last, 327687164, 0 if state["n"] < 3 else 1)]

    class DB:
        async def execute(self, sql, *a):
            if "outbox" in sql:
                state["sent"].append(a[1])

    async def owner(*a):
        state["owner"].append(a)
    monkeypatch.setattr(M, "candidates", cands)
    monkeypatch.setattr(M, "to_owner", owner)

    async def go():
        await M.deliver(DB(), 1, 2024, "123456", wait=0.2, retry=0.05)
        await asyncio.sleep(0.4)
    asyncio.run(go())
    assert state["sent"] == ["u2i-a"] and not state["owner"]


def test_mail_gives_up_to_owner(monkeypatch):
    seen = []

    async def cands(db, stock):
        return [("", "u2i-a", datetime.now(timezone.utc) - timedelta(hours=2), 327687164, 0)]

    async def owner(db, inbox, stock, code, c, **kw):
        seen.append((stock, code, len(c)))
    monkeypatch.setattr(M, "candidates", cands)
    monkeypatch.setattr(M, "to_owner", owner)

    async def go():
        await M.deliver(None, 1, 2024, "777", wait=0.1, retry=0.03)
        await asyncio.sleep(0.3)
    asyncio.run(go())
    assert seen == [(2024, "777", 1)]


def test_code_request_words():
    for t in ("код", "Код.", "консоль просит код", "пришлите код пожалуйста", "нужен код подтверждения",
              "где код?", "код с почты не пришёл", "Код безопасности просит"):
        assert brain.MAIL_CODE_ASK.search(t), t
    for t in ("а код от игры дадите?", "промокод есть?", "скидка по коду"):
        assert not brain.MAIL_CODE_ASK.search(t), t


# ---------- 13.12: пишут несколько клиентов учётки — кто ждёт код, решает DeepSeek ----------
def two_writing(monkeypatch, answers, state):
    """Два клиента учётки пишут сейчас; answers — что по очереди «отвечает» DeepSeek (список номеров или исключение)."""
    now = datetime.now(timezone.utc)

    async def cands(db, stock):
        return [("", "u2i-old", now - timedelta(minutes=4), 327687164, 21),
                ("", "u2i-new", now - timedelta(minutes=14), 327687164, 6)]

    async def ctx(db, ns, chat, stock, now):
        return {"msgs": [], "chat": chat}

    async def ask(chats, now):
        state["asked"] += 1
        a = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(a, Exception):
            raise a
        return a, "почему"

    async def owner(db, inbox, stock, code, c, why="", chats=None):
        M._asked.pop(inbox, None)
        state["owner"].append((why, chats))

    class DB:
        async def execute(self, sql, *a):
            if "outbox" in sql:
                state["sent"].append(a[1])
    for name, f in (("candidates", cands), ("chat_context", ctx), ("ask_waiting", ask), ("to_owner", owner)):
        monkeypatch.setattr(M, name, f)
    return DB()


def go(db, inbox=7):
    async def run():
        await M.deliver(db, inbox, 3297, "041776", wait=0.2, retry=0.05)
        await asyncio.sleep(0.35)
    asyncio.run(run())


def test_code_goes_to_the_one_who_waits(monkeypatch):
    """Случай №3297: болтливый первый клиент код уже получил — DeepSeek видит, что ждёт новый."""
    st = {"asked": 0, "sent": [], "owner": []}
    go(two_writing(monkeypatch, [[1]], st))
    assert st["sent"] == ["u2i-new"] and not st["owner"] and st["asked"] == 1


def test_both_wait_goes_to_owner(monkeypatch):
    st = {"asked": 0, "sent": [], "owner": []}
    go(two_writing(monkeypatch, [[0, 1]], st))
    assert not st["sent"] and st["owner"][0][1] == ["u2i-old", "u2i-new"] and "сразу 2" in st["owner"][0][0]


def test_nobody_waits_then_owner_without_asking_again(monkeypatch):
    """Никто не ждёт — ждём WAIT (вдруг напишет «код»); пока новых сообщений нет, DeepSeek повторно не спрашиваем."""
    st = {"asked": 0, "sent": [], "owner": []}
    go(two_writing(monkeypatch, [[]], st))
    assert not st["sent"] and len(st["owner"]) == 1 and st["asked"] == 1


def test_deepseek_down_goes_to_owner_at_once(monkeypatch):
    st = {"asked": 0, "sent": [], "owner": []}
    go(two_writing(monkeypatch, [RuntimeError("down")], st))
    assert not st["sent"] and "разобрать переписку не вышло" in st["owner"][0][0]
