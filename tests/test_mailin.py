"""Коды с резервных почт учёток (01.12)."""
from datetime import datetime, timedelta, timezone

from services.mailin import logic

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

MS_RU = (b"From: Microsoft account team <account-security-noreply@accountprotection.microsoft.com>\r\n"
         b"To: acc1950@codes.podpiskatut.store\r\n"
         b"Subject: =?utf-8?b?0JrQvtC0INCx0LXQt9C+0L/QsNGB0L3QvtGB0YLQuA==?=\r\n"
         b"Content-Type: text/html; charset=utf-8\r\n\r\n" +
         ("<html><body><p>Используйте этот код безопасности для учетной записи Майкрософт ma***@outlook.com.</p>"
         "<p>Код безопасности: <b>4821736</b></p><p>Если вы не узнаете учетную запись…</p></body></html>").encode())


def test_code_from_microsoft_html():
    sender, subject, text = logic.text_of(MS_RU)
    assert "microsoft" in sender and subject == "Код безопасности"
    assert "<" not in text and logic.find_code(subject, text) == "4821736"


def test_code_variants():
    assert logic.find_code("Microsoft account security code", "Security code: 853021\nIf you didn't request") == "853021"
    assert logic.find_code("", "Your single-use code is: 1234567") == "1234567"
    assert logic.find_code("Xbox", "Ваш код подтверждения\n\n662190\n") == "662190"
    assert logic.find_code("Новый вход", "Мы заметили вход в учётную запись 15.11.2026") is None   # дата — не код


def test_stock_and_chat():
    assert logic.stock_id("ACC1950@codes.podpiskatut.store") == 1950
    assert logic.stock_id("ivan@codes.podpiskatut.store") is None
    assert logic.chat_id("https://www.avito.ru/profile/messenger/channel/u2i-ab~C_d-1") == "u2i-ab~C_d-1"
    assert logic.chat_id("u2u-XyZ") == "u2u-XyZ" and logic.chat_id("Иван 20.10") is None


def test_pick_chat_who_writes_now():
    """Леонид: код — «с кем ведётся диалог сейчас»: писал последним и не раньше 30 мин назад."""
    c = [("", "u2i-a", NOW - timedelta(minutes=50), 0), ("2", "u2i-b", NOW - timedelta(minutes=3), 1),
         ("", "u2i-c", NOW - timedelta(minutes=10), 1), ("", "u2i-d", None, 0)]
    assert logic.pick_chat(c, NOW) == ("2", "u2i-b")
    assert logic.pick_chat([("", "u2i-a", NOW - timedelta(hours=2), 0)], NOW) is None


def test_pick_chat_who_writes_more():
    """02.12, Леонид: «код приходит тому, кто писал последние полчаса, и чаще»."""
    c = [("", "u2i-a", NOW - timedelta(minutes=2), 1),      # написал последним, но одно сообщение
         ("2", "u2i-b", NOW - timedelta(minutes=6), 5),     # переписывается сейчас — ему код
         ("", "u2i-c", NOW - timedelta(minutes=40), 9)]     # писал много, но не в эти полчаса
    assert logic.pick_chat(c, NOW) == ("2", "u2i-b")
    assert "4821736" in logic.code_message("4821736")


def test_wait_prompt_and_answer():
    """13.12: что видит DeepSeek — факты по учётке и переписка каждого клиента за час."""
    now = NOW
    chats = [{"msgs": [(now - timedelta(minutes=5), "owner", "text", "Дело просто в интернете"),
                       (now - timedelta(minutes=4), "client", "image", None)],
              "got": now - timedelta(minutes=56), "code_sent": now - timedelta(minutes=48), "wait": None},
             {"msgs": [(now - timedelta(minutes=9), "bot", "text", "Логин: x@y.z\nПароль: y37zQ")],
              "got": now - timedelta(minutes=9), "code_sent": None, "wait": now - timedelta(minutes=1)}]
    p = logic.wait_prompt(chats, now)
    assert "Клиент A: получил эту учётку 56 мин назад; код по этой учётке ему уже пересылали 48 мин назад" in p
    assert "клиент: [фото]" in p and "продавец: Дело просто в интернете" in p
    assert "Клиент B:" in p and "ещё не пересылали" in p and "написал «код»" in p and "y37zQ" not in p and "Пароль: ***" in p
    assert logic.waiting_from({"waiting": ["b"], "why": "только что получил"}, 2) == ([1], "только что получил")
    assert logic.waiting_from({"waiting": ["A", "B", "Z", 5]}, 2)[0] == [0, 1]
    assert logic.waiting_from({}, 2) == ([], "")


# ---------- 14.12: письма без кода, после которых учётку могут увести — алерт Максу ----------
MS = "Microsoft account team <account-security-noreply@accountprotection.microsoft.com>"
REPLACE = ("Someone started a process to replace all of the security info for the Microsoft account wm***@outlook.com "
           "with the following info:skx@gmail.com.\nIf this was you, click https://account.live.com/Proofs/Manage")
ADDED = ("Microsoft account\nSecurity info was added\nThe following security info was recently added to the Microsoft "
         "account fq***@outlook.com\nx3x@mail.ru\nIf this was you, then you can safely ignore this email.")
PASSWORD = "The password for the Microsoft account ab***@outlook.com was just changed.\nIf this was you, ignore."
APP = "Ubisoft Club connected to the Microsoft account ab***@outlook.com\nIf you didn't grant this access, remove it."
SIGNIN = "Country/region: Russia\nDate: 14/12/2026 17:13 (GMT)\nService: Xbox\nIP address: 1.2.3.4"


def test_security_events_from_real_letters():
    """Письма 04–13.12 из mail.inbox (адреса заменены)."""
    ev = logic.security_event
    assert ev(MS, "Microsoft account security info", REPLACE) == (
        "запущена ЗАМЕНА всех защитных данных — Microsoft выждет около 30 дней, и учётка уйдёт: skx@gmail.com")
    assert ev(MS, "Microsoft account security info was added", ADDED) == (
        "в защитные данные добавили новую почту или телефон: x3x@mail.ru")
    assert ev(MS, "Microsoft account password change", PASSWORD) == "сменили пароль"
    assert ev(MS, "New app(s) connected to your Microsoft account", APP) == "подключили приложение: Ubisoft Club"


def test_security_event_quiet_and_unknown():
    ev = logic.security_event
    assert ev(MS, "New sign-in detected for your Microsoft account", SIGNIN) is None   # входы — только храним
    assert ev("redleon1996@gmail.com", "тема", "привет") is None                       # не Microsoft — молчим
    assert ev(MS, "Unusual sign-in activity", "We detected something unusual") == (
        "письмо Microsoft «Unusual sign-in activity»")                                 # незнакомое — тоже Максу


def test_security_letter_alerts_owner(monkeypatch):
    import asyncio
    from services.mailin import main as M
    from shared import alerts
    sent, notes = [], []

    class DB:
        async def fetchval(self, sql, *a):
            return 3240 if "sales.accounts" in sql else 77

        async def execute(self, sql, *a):
            notes.append(a)

    async def cands(db, stock):
        return [("2", "u2i-aaa", None, 1, 0), ("", "u2i-bbb", None, 1, 0)]

    async def alert(db, text, *a, **k):
        sent.append(text)
    monkeypatch.setattr(M, "candidates", cands)
    monkeypatch.setattr(alerts, "send_alert", alert)
    asyncio.run(M.take(DB(), "acc3240@codes.podpiskatut.store", MS, "Microsoft account security info", REPLACE, None))
    assert len(sent) == 1 and "Учётка №3240: запущена ЗАМЕНА" in sent[0] and "skx@gmail.com" in sent[0]
    assert "u2i-aaa" in sent[0] and "u2i-bbb" in sent[0]
    assert notes and notes[-1][1].startswith("Максу в VK: запущена ЗАМЕНА")
    sent.clear()
    asyncio.run(M.take(DB(), "acc3240@codes.podpiskatut.store", MS, "New sign-in detected", SIGNIN, None))
    assert not sent
