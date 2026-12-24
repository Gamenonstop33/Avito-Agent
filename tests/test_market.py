"""Выдача Avito (08.12): приём снимков своего парсера — токен, разбор, сообщения админам — без настоящей базы."""
import asyncio
import copy
import importlib.util
import json
import os
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import pytest


def isolated_market():
    """Load the real staged router without importing app/config or reading .env."""
    deps = types.ModuleType("services.panel.deps")

    def database(request: Request):
        return request.app.state.db

    async def logged_in():
        return {"id": 1}

    deps.db, deps.user = database, logged_in
    alerts = types.ModuleType("shared.alerts")

    async def notify_admins(text):
        return None

    alerts.notify_admins = notify_admins
    config = types.ModuleType("shared.config")
    config.env = os.environ.get
    shared = types.ModuleType("shared")
    shared.alerts = alerts
    path = Path(__file__).resolve().parents[1] / "services/panel/market.py"
    services, package = types.ModuleType("services"), types.ModuleType("services.panel")
    services.__path__, package.__path__ = [], []
    services.panel = package
    rounds_spec = importlib.util.spec_from_file_location("market_rounds_for_router_tests", path.with_name("market_rounds.py"))
    package.market_rounds = importlib.util.module_from_spec(rounds_spec)
    rounds_spec.loader.exec_module(package.market_rounds)
    spec = importlib.util.spec_from_file_location("market_under_test", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"services": services, "services.panel": package,
                                 "services.panel.market_rounds": package.market_rounds, "services.panel.deps": deps, "shared": shared,
                                 "shared.alerts": alerts, "shared.config": config, spec.name: module}):
        spec.loader.exec_module(module)
    return module


market = isolated_market()
panel = types.SimpleNamespace(app=FastAPI())
panel.app.include_router(market.router)

TOKEN = "t" * 40
AT = "2026-12-08T09:00:00+00:00"


class FakeDB:
    def __init__(self):
        self.calls, self.state, self.last = [], {}, None
        self.catalogs = {}
        self.state_at = {}

    async def execute(self, sql, *a):
        self.calls.append((sql, a))
        if "INSERT INTO market.state" in sql:
            key = "collector" if "'collector'" in sql else "stale"
            self.state[key] = a[0]
        return "OK"

    async def fetchval(self, sql, *a):
        self.calls.append((sql, a))
        if "EXISTS" in sql and "market.full_rounds" in sql:
            return False
        if "INSERT INTO market.state" in sql:
            key, value, at = a
            if key not in self.state_at or at >= self.state_at[key]:
                self.state[key], self.state_at[key] = value, at
                return value
            return None
        if "FROM market.state" in sql:
            return self.state.get(a[0] if a else "collector" if "'collector'" in sql else "stale")
        if "max(at) FROM market.serp" in sql:
            return self.last
        if "INSERT INTO market.reviews" in sql:
            return len(a[0])
        raise AssertionError(sql)

    async def fetchrow(self, sql, *a):
        self.calls.append((sql, a))
        if "FROM market.full_rounds" in sql:
            return None
        if "INSERT INTO market.catalog_runs" in sql:
            key = (a[0], a[1])
            previous = self.catalogs.get(key)
            old_hash = previous["payload_hash"] if previous else None
            accepted = previous is None or (previous["status"] == "partial"
                and previous["started_at"] == a[2] and previous["finished_at"] <= a[3])
            if accepted:
                self.catalogs[key] = {"started_at": a[2], "finished_at": a[3], "status": a[4],
                                      "payload_hash": a[16], "rows": json.loads(a[17])}
            return {"saved_id": 1 if accepted else None, "written": len(json.loads(a[17])) if accepted else 0,
                    "previous_hash": old_hash,
                    "previous_started_at": previous["started_at"] if previous else None,
                    "previous_finished_at": previous["finished_at"] if previous else None,
                    "previous_status": previous["status"] if previous else None}
        if "FROM market.state" in sql:
            return None
        raise AssertionError(sql)

    async def fetch(self, sql, *a):
        self.calls.append((sql, a))
        return []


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


def test_status_persists_changes_without_vk_alerts(monkeypatch):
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
    assert sent == []
    assert c.app.state.db.state["collector"] == "blocked"
    c.post("/api/market/status", json={"state": "ok"}, headers=h)
    assert sent == []
    assert c.app.state.db.state["collector"] == "ok"


def test_stale_state_without_vk_alerts(monkeypatch):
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
    assert sent == []
    assert d.state["stale"] == "1"
    d.last = now + timedelta(minutes=15)                 # снова пошли — флаг снят, следующий перерыв — новое сообщение
    asyncio.run(market.stale_check(d, now + timedelta(minutes=20)))
    assert d.state["stale"] == "0"


def item_record(today, observed_at):
    return {"item_id": 1, "total": 120, "today": today, "vat": observed_at,
            "p_total": 100, "pat": observed_at - timedelta(hours=2) if observed_at else None,
            "y_total": 5}


@pytest.mark.parametrize("today", [0, 7, None])
def test_day_is_direct_avito_counter_and_preserves_zero(today):
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    row = market._item(item_record(today, now - timedelta(minutes=10)), now)
    assert row["day"] == today and row["today"] == today
    assert row["today_observed"] == today and row["today_current"] is True
    assert row["per_hour"] == 10
    assert "y_total" not in row


def test_yesterday_today_counter_is_not_presented_as_today_at_moscow_midnight():
    now = datetime(2026, 12, 9, 21, 1, tzinfo=timezone.utc)  # 10 December in Moscow
    row = market._item(item_record(43, now - timedelta(minutes=2)), now)
    assert row["day"] is None and row["today"] is None
    assert row["today_observed"] == 43 and row["today_current"] is False
    assert row["today_date"].isoformat() == "2026-12-09"


def test_no_observation_is_unknown_not_zero():
    row = market._item(item_record(None, None))
    assert row["day"] is None and row["today_current"] is False


def test_all_overview_history_uses_exact_ten_target_queries():
    class OverviewDB(FakeDB):
        async def fetch(self, sql, *args):
            self.calls.append((sql, args))
            if "FROM market.serp" in sql and "FROM market.serp_items" not in sql:
                assert "query = ANY(" in sql
                assert market.TARGET_QUERIES in args
            return []

    db = OverviewDB()
    result = asyncio.run(market.overview(db, "kazan"))
    assert result["target_queries"] == [
        "Xbox Game Pass Ultimate", "Xbox Game Pass", "Game Pass Ultimate", "Game Pass",
        "Подписка Xbox Game Pass Ultimate", "Подписка Xbox Game Pass", "Подписка Game Pass Ultimate",
        "Подписка Game Pass", "Подписка Xbox", "Xbox Ultimate"]
    history = [(sql, args) for sql, args in db.calls if "FROM market.serp" in sql and "SELECT max(at)" not in sql]
    # Selected snapshots, statistics and cities bind the target list; the deleted
    # hourly graph no longer requests hourly history.
    # current-position/items queries are constrained to the selected snapshot IDs.
    filtered = [(sql, args) for sql, args in history if market.TARGET_QUERIES in args]
    assert len(filtered) == 3
    assert result["hours"] == []
    assert result["last_successful_round"] is None and result["last_successful_round_at"] is None
    assert all("query = ANY(" in sql for sql, _ in filtered)
    assert all("23 hours" not in sql for sql, _ in db.calls)
    assert any("max(at) FROM market.serp WHERE query = ANY" in sql for sql, _ in db.calls)
    assert len(result["catalog_latest"]) == 7
    assert all(r["status"] == "missing" and r["sum_today"] is None for r in result["catalog_latest"])


def catalog_payload(complete=True):
    return {"run_id": "93b4b2ec79024eba83c19615cc5dbdd0", "seller_url": next(iter(market.RIVALS)),
        "started_at": "2026-12-09T08:00:00+00:00", "finished_at": "2026-12-09T08:05:00+00:00",
        "status": "complete" if complete else "partial", "catalog_complete": True,
        "classification_complete": True, "counters_complete": complete, "pages": 1,
        "discovered_unique": 2, "included_unique": 1, "excluded_unique": 1, "ambiguous_unique": 0,
        "views_attempted": 1, "views_succeeded": 1 if complete else 0,
        "rows": [
            {"item_id": 100, "url": "https://www.avito.ru/100", "title": "Xbox и PlayStation", "price": 500,
             "match": "included", "reason": "xbox_playstation", "platform": ["xbox", "playstation"],
             "counter_status": "ok" if complete else "failed", "observed_at": "2026-12-09T08:04:00+00:00" if complete else None,
             "total": 100 if complete else None, "today": 0 if complete else None},
            {"item_id": 101, "url": "https://www.avito.ru/101", "title": "Кофеварка", "match": "excluded",
             "reason": "other_product", "platform": [], "counter_status": "not_attempted"}], "errors": []}


def test_catalog_authenticated_atomic_and_separate_from_serp(monkeypatch):
    c = client(monkeypatch)
    payload = catalog_payload()
    assert c.post("/api/market/catalog", json=payload).status_code == 401
    response = c.post("/api/market/catalog", json=payload, headers={"X-Market-Token": TOKEN})
    assert response.json() == {"ok": True, "rows": 2, "status": "complete", "idempotent": False}
    calls = panel.app.state.db.calls
    assert len(calls) == 1
    sql, args = calls[0]
    assert "INSERT INTO market.catalog_runs" in sql and "INSERT INTO market.catalog_items" in sql
    assert "DELETE FROM market.catalog_items" in sql
    assert "INSERT INTO market.serp" not in sql and "INSERT INTO market.views" not in sql
    assert json.loads(args[17])[0]["today"] == 0
    assert json.loads(args[17])[0]["platform"] == ["xbox", "playstation"]


def test_catalog_partial_resumes_but_complete_is_immutable(monkeypatch):
    c = client(monkeypatch)
    h = {"X-Market-Token": TOKEN}
    partial = catalog_payload(False)
    assert c.post("/api/market/catalog", json=partial, headers=h).status_code == 200
    older = dict(partial, finished_at="2026-12-09T08:03:00+00:00")
    assert c.post("/api/market/catalog", json=older, headers=h).json()["ignored_stale"] is True
    complete = catalog_payload()
    assert c.post("/api/market/catalog", json=complete, headers=h).status_code == 200
    assert c.post("/api/market/catalog", json=complete, headers=h).json()["idempotent"] is True
    changed = catalog_payload()
    changed["rows"][0]["today"] = 1
    assert c.post("/api/market/catalog", json=changed, headers=h).status_code == 409
    assert c.post("/api/market/catalog", json=partial, headers=h).status_code == 409
    sql = panel.app.state.db.calls[0][0]
    assert "market.catalog_runs.status = 'partial'" in sql
    assert "market.catalog_runs.started_at = EXCLUDED.started_at" in sql
    assert "market.catalog_runs.finished_at <= EXCLUDED.finished_at" in sql


@pytest.mark.parametrize("stored_status", ["partial", "complete"])
def test_stale_partial_replay_acknowledged_without_changing_newer_snapshot(monkeypatch, stored_status):
    c = client(monkeypatch)
    h = {"X-Market-Token": TOKEN}
    old = catalog_payload(False)
    assert c.post("/api/market/catalog", json=old, headers=h).status_code == 200
    newer = catalog_payload(stored_status == "complete")
    newer["finished_at"] = "2026-12-09T08:06:00+00:00"
    newer["rows"][0]["title"] = "Newer observed title"
    newer["rows"].append({**newer["rows"][1], "item_id": 102, "url": "https://www.avito.ru/102"})
    newer.update(discovered_unique=3, excluded_unique=2)
    assert c.post("/api/market/catalog", json=newer, headers=h).status_code == 200
    db = panel.app.state.db
    before = copy.deepcopy(db.catalogs)
    calls = len(db.calls)
    replay = c.post("/api/market/catalog", json=old, headers=h)
    assert replay.status_code == 200
    assert replay.json() == {"ok": True, "rows": 0, "status": stored_status,
                             "idempotent": False, "ignored_stale": True}
    assert db.catalogs == before  # includes the newer title and extra row absent from the replay
    assert len(db.calls) == calls + 1  # no separate repair/update after the guarded atomic SQL
    sql = db.calls[-1][0]
    assert "DELETE FROM market.catalog_items i USING saved s" in sql
    assert "FROM saved s CROSS JOIN jsonb_to_recordset" in sql


def test_stale_ack_does_not_accept_other_start_or_conflicting_complete(monkeypatch):
    c = client(monkeypatch)
    h = {"X-Market-Token": TOKEN}
    stored = catalog_payload()
    stored["finished_at"] = "2026-12-09T08:06:00+00:00"
    assert c.post("/api/market/catalog", json=stored, headers=h).status_code == 200
    before = copy.deepcopy(panel.app.state.db.catalogs)
    other_start = catalog_payload(False)
    other_start["started_at"] = "2026-12-09T07:59:00+00:00"
    equal_time = catalog_payload(False)
    equal_time["finished_at"] = stored["finished_at"]
    newer_partial = catalog_payload(False)
    newer_partial["finished_at"] = "2026-12-09T08:07:00+00:00"
    changed_complete = catalog_payload()  # older, but complete is never ignored as stale
    changed_complete["rows"][0]["today"] = 1
    for rejected in (other_start, equal_time, newer_partial, changed_complete):
        assert c.post("/api/market/catalog", json=rejected, headers=h).status_code == 409
        assert panel.app.state.db.catalogs == before
    assert c.post("/api/market/catalog", json=stored, headers=h).json()["idempotent"] is True


@pytest.mark.parametrize("change", [
    lambda p: p["rows"].append(dict(p["rows"][0])),
    lambda p: p.update(discovered_unique=3),
    lambda p: p["rows"][0].update(today=None),
    lambda p: p["rows"][0].update(today=True),
    lambda p: p["rows"][0].update(today=-1),
    lambda p: p["rows"][0].update(observed_at=None),
    lambda p: p["rows"][0].update(observed_at="2026-12-08T08:04:00+00:00"),
    lambda p: p["rows"][0].update(platform=["xbox", "xbox"]),
    lambda p: p.update(seller_url="/brands/unconfigured"),
    lambda p: p.update(views_succeeded=0),
])
def test_catalog_rejects_misleading_coverage(monkeypatch, change):
    c = client(monkeypatch)
    payload = catalog_payload()
    change(payload)
    assert c.post("/api/market/catalog", json=payload, headers={"X-Market-Token": TOKEN}).status_code == 422
    assert not panel.app.state.db.calls


def test_catalog_latest_keeps_earlier_values_when_last_scan_is_empty():
    now = datetime(2026, 12, 24, 20, 10, tzinfo=timezone.utc)
    day = now.astimezone(market.MSK).date()
    shop, other = list(market.RIVALS)[:2]
    snapshot = dict(id=9, seller_url=shop, day_msk=day, finished_at=now,
                    status="complete", catalog_complete=True, classification_complete=True,
                    views_succeeded=0, views_attempted=0, included_unique=0)
    earlier = dict(seller_url=shop, item_id=1, classification="included", day_msk=day,
                   today=12, total=545, observed_at=now - timedelta(hours=5),
                   counter_status="ok", closed=True)

    class DailyDB:
        async def fetch(self, sql, *args):
            if "FROM market.catalog_runs" in sql:
                return [snapshot]
            assert "FROM market.catalog_daily_items" in sql
            assert args == ([day],)
            return [earlier, dict(earlier, item_id=2, today=0, total=91, closed=False),
                    dict(earlier, item_id=3, classification="excluded", today=None, total=None),
                    dict(earlier, item_id=4, day_msk=day - timedelta(days=1)),
                    dict(earlier, item_id=5, seller_url=other)]

    result = asyncio.run(market.catalog_latest(DailyDB(), now))
    assert result[0]["sum_today"] == 12 and result[0]["sum_total"] == 636
    assert result[0]["included_unique"] == 2 and result[0]["excluded_unique"] == 1
    assert result[0]["coverage"]["today_current_known"] == 2
    assert result[0]["coverage"]["closed_items"] == 1
    assert result[0]["views_attempted"] == 0 and result[1]["status"] == "missing"
    tomorrow = asyncio.run(market.catalog_latest(DailyDB(), now + timedelta(hours=1)))
    assert tomorrow[0]["sum_today"] is None and tomorrow[0]["sum_today_observed"] == 12


def test_catalog_summary_current_day_coverage_and_no_platform_double_count():
    now = datetime(2026, 12, 9, 21, 10, tzinfo=timezone.utc)
    snapshot = market.Catalog.model_validate(catalog_payload()).model_dump()
    snapshot.update(id=1, included_unique=3, status="partial", counters_complete=False)
    rows = [
        {"item_id": 100, "observed_at": now, "total": 100, "today": 0, "counter_status": "ok"},
        {"item_id": 101, "observed_at": now - timedelta(hours=1), "total": 200, "today": 43, "counter_status": "ok"},
        {"item_id": 102, "observed_at": None, "total": None, "today": None, "counter_status": "failed"},
    ]
    result = market._catalog_summary(snapshot, rows, now)
    assert result["sum_total"] == 300 and result["sum_today_observed"] == 43
    assert result["sum_today"] == 0  # one known current counter, not yesterday's 43
    assert result["coverage"] == {"included_unique": 3, "total_known": 2, "today_known": 2, "today_current_known": 1, "closed_items": 0}
    result = market._catalog_summary(snapshot, rows, now + timedelta(days=1))
    assert result["sum_today"] is None and result["sum_today_observed"] == 43
    assert result["today_current"] is False


def test_complete_known_empty_catalog_is_zero_but_unknown_partial_is_not():
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    snapshot = {"seller_url": next(iter(market.RIVALS)), "included_unique": 0,
                "catalog_complete": True, "classification_complete": True, "finished_at": now}
    assert market._catalog_summary(snapshot, [], now)["sum_today"] == 0
    snapshot["catalog_complete"] = False
    assert market._catalog_summary(snapshot, [], now)["sum_today"] is None


def test_complete_catalog_with_confirmed_closed_card_preserves_unknown_counters(monkeypatch):
    c = client(monkeypatch)
    payload = catalog_payload()
    payload["rows"][0].update(closed=True, total=None, today=None)
    response = c.post("/api/market/catalog", json=payload, headers={"X-Market-Token": TOKEN})
    assert response.status_code == 200 and response.json()["status"] == "complete"
    snapshot = market.Catalog.model_validate(payload).model_dump()
    row = snapshot["rows"][0]
    summary = market._catalog_summary(snapshot, [row], snapshot["finished_at"])
    assert summary["sum_today"] is None and summary["sum_total"] is None
    assert summary["sum_today_observed"] is None and summary["today_current"] is False
    assert summary["coverage"] == {"included_unique": 1, "total_known": 0, "today_known": 0,
                                   "today_current_known": 0, "closed_items": 1}
    payload["rows"][0]["closed"] = False
    assert c.post("/api/market/catalog", json=payload, headers={"X-Market-Token": TOKEN}).status_code == 422
