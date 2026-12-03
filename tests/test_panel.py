"""Кабинет Макса (01.12): пароли, сессии, подбор пароля, защита изменений, почта — без настоящей базы."""
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from services.panel import app as panel
from services.panel import auth


class FakeDB:
    """Только запросы кабинета: пользователи, сессии, ящики, письма."""

    def __init__(self):
        self.users = {"max": {"id": 1, "login": "max", "name": "Максим", "pw": auth.hash_password("правильный-пароль"),
                              "must_change": False}}
        self.sessions = {}
        self.inbox = {7: {"id": 7, "received_at": datetime(2026, 12, 1, 12, tzinfo=timezone.utc), "rcpt": "acc2024@x",
                          "mail_from": "account-security-noreply@accountprotection.microsoft.com",
                          "subject": "Код безопасности", "code": "123456", "body": "<script>alert(1)</script> Код: 123456",
                          "stock_id": 2024, "sent_ns": "", "sent_chat": "u2i-abc", "sent_at": None, "note": None,
                          "seen": False}}

    async def fetchrow(self, sql, *a):
        if "FROM panel.users WHERE login" in sql:   # вход и смена пароля
            return self.users.get(a[0])
        if "FROM panel.sessions" in sql:
            uid = self.sessions.get(a[0])
            return next((u for u in self.users.values() if u["id"] == uid), None)
        if "FROM mail.inbox WHERE id" in sql:
            return self.inbox.get(a[0])
        if "FROM sales.accounts WHERE id" in sql:
            return {"id": a[0], "login": "seller@outlook.com", "recovery_email": f"acc{a[0]}@x", "status": "full",
                    "product": "console", "months": 2, "expires_at": None,
                    "slot1_client": "Иван", "slot2_client": None, "slot3_client": None} if a[0] == 2024 else None
        if "stock_id IS NULL" in sql:
            return {"n": 0, "unseen": 0, "last_at": None}
        raise AssertionError(sql)

    async def fetch(self, sql, *a):
        if "FROM sales.accounts a" in sql:
            self.box_args = a
            return [{"id": 2024, "login": "seller@outlook.com", "recovery_email": "acc2024@x", "status": "full",
                     "product": "console", "n": 1, "unseen": 1, "last_at": None, "last_code": "123456",
                     "last_subject": "Код безопасности"}]
        if "FROM mail.inbox WHERE stock_id = $1" in sql:
            return [m for m in self.inbox.values() if m["stock_id"] == a[0]]
        raise AssertionError(sql)

    async def execute(self, sql, *a):
        if sql.startswith("INSERT INTO panel.sessions"):
            self.sessions[a[0]] = a[1]
        elif sql.startswith("DELETE FROM panel.sessions"):
            self.sessions.pop(a[0], None)
        elif sql.startswith("UPDATE panel.users SET pw"):
            u = next(u for u in self.users.values() if u["id"] == a[0])
            u["pw"], u["must_change"] = a[1], False
        elif "SET seen_at" in sql:
            self.inbox[a[0]]["seen"] = True
        return "OK"


def client():
    panel.throttle.fails.clear()
    panel.app.state.db = FakeDB()
    return TestClient(panel.app)   # без with — lifespan (настоящая база) не запускается


def login(c, pw="правильный-пароль"):
    return c.post("/api/login", json={"login": "max", "password": pw})


def test_password_hash_roundtrip():
    h = auth.hash_password("секрет-12345")
    assert h.startswith("scrypt$") and "секрет" not in h
    assert auth.check_password("секрет-12345", h)
    assert not auth.check_password("секрет-12346", h)
    assert not auth.check_password("x", "мусор")
    assert auth.hash_password("a") != auth.hash_password("a")   # соль


def test_login_sets_httponly_cookie_and_stores_only_hash():
    c = client()
    r = login(c)
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    token = c.cookies.get(auth.COOKIE)
    assert token and token not in panel.app.state.db.sessions          # в базе только sha256
    assert auth.token_id(token) in panel.app.state.db.sessions
    assert c.get("/api/me").json()["name"] == "Максим"


def test_wrong_password_and_throttle():
    c = client()
    for _ in range(auth.Throttle.LIMIT):
        assert login(c, "не тот").status_code == 401
    assert login(c).status_code == 429   # даже верный пароль — подождать


def test_api_needs_login():
    c = client()
    assert c.get("/api/me").status_code == 401
    assert c.get("/api/mail/boxes").status_code == 401
    assert c.get("/api/mail/messages/7").status_code == 401


def test_post_needs_page_header():
    c = client()
    login(c)
    r = c.post("/api/logout")   # logout без сессии-зависимости — проверяем сам user()
    assert r.status_code == 200
    login(c)
    # чужая страница не пришлёт X-Requested-With без разрешения CORS
    from fastapi import HTTPException
    import asyncio

    class Req:
        method = "POST"
        headers = {}
        cookies = {auth.COOKIE: c.cookies.get(auth.COOKIE)}
        app = panel.app
    try:
        asyncio.run(panel.any_user(Req()))
        raise AssertionError("должен быть отказ")
    except HTTPException as e:
        assert e.status_code == 403
    Req.headers = {"x-requested-with": "panel"}
    assert asyncio.run(panel.any_user(Req()))["login"] == "max"


def test_logout_kills_session():
    c = client()
    login(c)
    c.post("/api/logout", headers={"X-Requested-With": "panel"})
    assert not panel.app.state.db.sessions
    assert c.get("/api/me").status_code == 401


def test_mail_flow():
    c = client()
    login(c)
    boxes = c.get("/api/mail/boxes", params={"q": " 2024 "}).json()
    assert boxes["boxes"][0]["id"] == 2024
    assert panel.app.state.db.box_args[1] == "2024"   # поиск без пробелов, в нижнем регистре
    box = c.get("/api/mail/boxes/2024").json()
    assert box["account"]["slot1_client"] == "Иван" and box["messages"][0]["code"] == "123456"
    assert c.get("/api/mail/boxes/9999").status_code == 404
    assert c.get("/api/mail/boxes/abc").status_code == 404
    m = c.get("/api/mail/messages/7").json()
    assert m["code"] == "123456" and "<script>" in m["body"]   # текст как есть — страница вставляет его textContent
    assert panel.app.state.db.inbox[7]["seen"]
    assert c.get("/api/mail/messages/8").status_code == 404


def test_page_and_static():
    c = client()
    r = c.get("/")
    assert r.status_code == 200 and "app.js" in r.text
    js = c.get("/static/app.js").text
    assert "innerHTML" not in js.replace('s.innerHTML = \'<path', "")   # письма — только textContent
    assert c.get("/docs").status_code == 404


def test_temp_password_must_be_changed_first():
    c = client()
    db = panel.app.state.db
    tmp = auth.temp_password()
    assert len(tmp) == 19 and tmp.count("-") == 3
    db.users["max"].update(pw=auth.hash_password(tmp), must_change=True)
    assert login(c, tmp).status_code == 200
    assert c.get("/api/me").json()["must_change"] is True
    assert c.get("/api/mail/boxes").status_code == 403          # почта — только после смены
    hdr = {"X-Requested-With": "panel"}
    assert c.post("/api/password", json={"old": "не тот", "new": "новый-пароль-1"}, headers=hdr).status_code == 400
    assert c.post("/api/password", json={"old": tmp, "new": "короткий"}, headers=hdr).status_code == 400
    assert c.post("/api/password", json={"old": tmp, "new": tmp}, headers=hdr).status_code == 400
    assert c.post("/api/password", json={"old": tmp, "new": "новый-пароль-1"}).status_code == 403   # без заголовка
    assert c.post("/api/password", json={"old": tmp, "new": "новый-пароль-1"}, headers=hdr).status_code == 200
    assert auth.check_password("новый-пароль-1", db.users["max"]["pw"])
    assert c.get("/api/me").json()["must_change"] is False
    assert c.get("/api/mail/boxes").status_code == 200


def test_cli_allows_only_two_users(monkeypatch, capsys):
    import asyncio
    from services.panel import users

    class DB:
        def __init__(self, n):
            self.n, self.added = n, []
        async def fetchval(self, sql, *a):
            return self.n
        async def execute(self, sql, *a):
            self.added.append(a)
        async def close(self):
            pass

    for n, ok in ((1, True), (2, False)):
        db = DB(n)
        async def fake_connect(_schema, db=db):
            return db
        monkeypatch.setattr(users, "connect", fake_connect)
        asyncio.run(users.main(["add", "leonid", "Леонид", "--temp"]))
        out = capsys.readouterr().out
        assert bool(db.added) == ok
        if ok:
            login_, name, pw_hash, must = db.added[0]
            assert must is True and "временный пароль" in out
            assert auth.check_password(out.split("временный пароль ")[1].split()[0], pw_hash)
        else:
            assert "больше нельзя" in out


def test_static_links_are_versioned():
    """02.12: после выкладки браузер держал старый ads.js — ссылки на статику с отпечатком, статика с no-cache."""
    from services.panel import app as panel_app
    html = '<link rel="stylesheet" href="/static/app.css"><script src="/static/ads.js"></script><a href="/x">'
    out = panel_app.versioned(html, "abc123")
    assert 'href="/static/app.css?v=abc123"' in out and 'src="/static/ads.js?v=abc123"' in out and 'href="/x"' in out
    assert "?v=" in panel_app.INDEX and len(panel_app.asset_version()) == 10
