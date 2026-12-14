"""Выдача Avito (08.12): приём снимков своего парсера — токен, разбор, сообщения админам — без настоящей базы."""
import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from services.panel import app as panel
from services.panel import market

TOKEN = "t" * 40
AT = "2026-12-08T09:00:00+00:00"


class FakeDB:
    def __init__(self):
        self.calls, self.state, self.last = [], {}, None

    async def execute(self, sql, *a):
        self.calls.append((sql, a))
        if "INSERT INTO market.state" in sql:
            key = "collector" if "'collector'" in sql else "stale"
            self.state[key] = a[0]
        return "OK"

    async def fetchval(self, sql, *a):
        self.calls.append((sql, a))
        if "FROM market.state" in sql:
            return self.state.get("collector" if "'collector'" in sql else "stale")
        if "max(at) FROM market.serp" in sql:
            return self.last
        if "INSERT INTO market.reviews" in sql:
            return len(a[0])
        raise AssertionError(sql)


def client(monkeypatch, token=TOKEN):
    monkeypatch.setenv("MARKET_TOKEN", token)
    panel.app.state.db = FakeDB()
    return TestClient(panel.app)


def snap(n=3):
    return {"at": AT, "city": "moskva", "query": "Xbox Game Pass Ultimate", "pages": 1, "total": 12616,
            "items": [{"pos": i + 1, "id": 100 + i, "seller": "GameNonStop", "seller_url": "/brands/137i",
                       "title": f"Подписка {i}", "price": 300, "promoted": i == 0, "xl": False} for i in range(n)]}


def test_needs_token(monkeypatch):
    c = client(monkeypatch)
    assert c.post("/api/market/serp", json=snap()).status_code == 401
    assert c.post("/api/market/serp", json=snap(), headers={"X-Market-Token": "wrong"}).status_code == 401
    assert c.post("/api/market/serp", json=snap(), headers={"X-Market-Token": TOKEN}).status_code == 200


def test_empty_token_in_env_closes_intake(monkeypatch):
    c = client(monkeypatch, token="")
    assert c.post("/api/market/serp", json=snap(), headers={"X-Market-Token": ""}).status_code == 401


def test_serp_goes_in_one_statement(monkeypatch):
    c = client(monkeypatch)
    r = c.post("/api/market/serp", json=snap(), headers={"X-Market-Token": TOKEN})
    assert r.json() == {"ok": True, "items": 3}
    sql, a = panel.app.state.db.calls[-1]
    assert "INSERT INTO market.serp " in sql and "ON CONFLICT (city, query, at) DO NOTHING" in sql
    assert a[1:5] == ("moskva", "Xbox Game Pass Ultimate", 1, 12616)
    assert a[5] == [1, 2, 3] and a[6] == [100, 101, 102] and a[11] == [True, False, False]


def test_limits(monkeypatch):
    c = client(monkeypatch)
    h = {"X-Market-Token": TOKEN}
    assert c.post("/api/market/serp", json=snap(301), headers=h).status_code == 422
    bad = {"rows": [{"seller_url": "/brands/x", "key": "k", "day": "2026-12-07", "score": 6}]}
    assert c.post("/api/market/reviews", json=bad, headers=h).status_code == 422
    assert c.post("/api/market/status", json={"state": "рандом"}, headers=h).status_code == 422


def test_views_reviews_sellers(monkeypatch):
    c = client(monkeypatch)
    h = {"X-Market-Token": TOKEN}
    v = {"at": AT, "rows": [{"item_id": 1, "total": 8223, "today": 78, "reply": "Отвечает за 5 минут",
                             "badges": ["Надёжный продавец", "Быстрый ответ"]}, {"item_id": 2, "closed": True}]}
    assert c.post("/api/market/views", json=v, headers=h).json() == {"ok": True, "rows": 2}
    sql, a = panel.app.state.db.calls[-1]
    assert a[5] == ["Надёжный продавец; Быстрый ответ", ""] and a[6] == [False, True]
    r = {"rows": [{"seller_url": "/brands/x", "key": "abc", "day": "2026-12-07", "item_title": "Game Pass", "score": 5}]}
    assert c.post("/api/market/reviews", json=r, headers=h).json() == {"ok": True, "new": 1}
    s = {"at": AT, "rows": [{"seller_url": "/brands/x", "name": "INFINITY SHOP", "score": 5.0, "reviews": 3213}]}
    assert c.post("/api/market/sellers", json=s, headers=h).json() == {"ok": True, "rows": 1}


def test_status_tells_admins_only_on_change(monkeypatch):
    sent = []

    async def fake(text):
        sent.append(text)
    monkeypatch.setattr(market.alerts, "notify_admins", fake)
    c = client(monkeypatch)
    h = {"X-Market-Token": TOKEN}
    c.post("/api/market/status", json={"state": "ok"}, headers=h)
    assert sent == []                                   # был ok — молчим
    c.post("/api/market/status", json={"state": "blocked", "detail": "item 123"}, headers=h)
    c.post("/api/market/status", json={"state": "blocked"}, headers=h)
    assert len(sent) == 1 and "закрыл IP" in sent[0] and "item 123" in sent[0]
    c.post("/api/market/status", json={"state": "ok"}, headers=h)
    assert len(sent) == 2 and "снова" in sent[1]


def test_stale_once_per_outage(monkeypatch):
    sent = []

    async def fake(text):
        sent.append(text)
    monkeypatch.setattr(market.alerts, "notify_admins", fake)
    d = FakeDB()
    now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    asyncio.run(market.stale_check(d, now))              # снимков не было вовсе — не шумим
    d.last = now - timedelta(minutes=20)
    asyncio.run(market.stale_check(d, now))
    assert sent == []
    d.last = now - timedelta(hours=2)
    asyncio.run(market.stale_check(d, now))
    asyncio.run(market.stale_check(d, now + timedelta(minutes=10)))
    assert len(sent) == 1 and "13:00 МСК" in sent[0]
    d.last = now + timedelta(minutes=15)                 # снова пошли — флаг снят, следующий перерыв — новое сообщение
    asyncio.run(market.stale_check(d, now + timedelta(minutes=20)))
    assert d.state["stale"] == "0"
