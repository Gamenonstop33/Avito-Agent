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

    async def owner(db, inbox, stock, code, c):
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
