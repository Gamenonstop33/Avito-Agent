"""Isolated real-router tests for the explicit all-cities overview scope."""
import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
import sys
import types
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient


def load_market():
    deps = types.ModuleType("services.panel.deps")
    def database(request: Request):
        return request.app.state.db
    async def user():
        return {"id": 1}
    deps.db, deps.user = database, user
    alerts = types.ModuleType("shared.alerts")
    config = types.ModuleType("shared.config")
    config.env = os.environ.get
    shared = types.ModuleType("shared")
    shared.alerts = alerts
    path = Path(__file__).resolve().parents[1] / "services/panel/market.py"
    services, package = types.ModuleType("services"), types.ModuleType("services.panel")
    services.__path__, package.__path__ = [], []
    services.panel = package
    rounds_spec = importlib.util.spec_from_file_location("market_rounds_for_totals_tests", path.with_name("market_rounds.py"))
    package.market_rounds = importlib.util.module_from_spec(rounds_spec)
    rounds_spec.loader.exec_module(package.market_rounds)
    spec = importlib.util.spec_from_file_location("market_totals_under_test", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"services": services, "services.panel": package,
                                 "services.panel.market_rounds": package.market_rounds,
                                 "services.panel.deps": deps, "shared": shared, "shared.alerts": alerts,
                                 "shared.config": config, spec.name: module}):
        spec.loader.exec_module(module)
    return module


market = load_market()
NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


market.datetime = FixedClock


class DB:
    def __init__(self):
        self.calls = []
        self.snapshots = [{"id": ci * 10 + qi + 1, "city": city, "query": query,
            "at": NOW - timedelta(minutes=10), "total": 2000, "pages": 3}
            for ci, city in enumerate(market.CITY) for qi, query in enumerate(market.TARGET_QUERIES)]
        self.snapshots[-1]["at"] = NOW - timedelta(hours=30)
        self.snapshots += [dict(self.snapshots[0], id=999, at=NOW - timedelta(days=1)),
            dict(self.snapshots[0], id=1000, query="Геймпасс"),
            dict(self.snapshots[0], id=1001, city="unsupported_city"),
            dict(self.snapshots[-1], id=1002, at=NOW - timedelta(days=3))]

    def selected(self, cities, queries, age_days):
        chosen = {}
        for row in sorted(self.snapshots, key=lambda row: (row["at"], row["id"])):
            if row["city"] in cities and row["query"] in queries and row["at"] > NOW - timedelta(days=age_days):
                chosen[row["city"], row["query"]] = dict(row)
        return list(chosen.values())

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        if sql.strip().startswith("SELECT DISTINCT ON (city, query)"):
            assert "city = ANY($1::text[])" in sql and "query = ANY($2::text[])" in sql
            assert "interval '2 days'" in sql and "at DESC, id DESC" in sql
            return self.selected(args[0], args[1], 2)
        if sql.strip().startswith("SELECT DISTINCT ON (query)"):
            assert "city = $1" in sql
            return [{k: v for k, v in row.items() if k != "city"} for row in self.selected([args[0]], args[1], 2)]
        if "v.at AS vat" in sql:
            assert "si.serp_id = ANY($1::bigint[])" in sql and "si.pos <= $2" in sql
            assert args[1] == 30
            return [{"serp_id": identifier, "pos": pos, "item_id": 100 + pos, "seller": "Shop",
                "seller_url": "/brands/example", "title": "Xbox Game Pass Ultimate", "price": 300,
                "promoted": True, "xl": False, "total": 100, "today": 0 if pos == 1 else None if pos == 2 else pos,
                "vat": NOW, "closed": False, "reply": "", "badges": "", "p_total": None, "pat": None}
                for identifier in args[0] for pos in range(1, 31)]
        if "count(*) FILTER (WHERE si.pos <= $4)" in sql:
            return [{"serp_id": identifier, "shop": "GameNonStop", "pos": identifier % 20 + 1, "in_top": 1}
                    for identifier in args[0]]
        if "avg(pos) FILTER" in sql:
            return [{"query": market.TARGET_QUERIES[0], "shop": "GameNonStop", "d1": 7}]
        if "date_trunc('hour'" in sql:
            return [{"query": market.TARGET_QUERIES[0], "shop": "GameNonStop", "h": NOW, "pos": 7, "n": 2}]
        if "WITH s AS (SELECT DISTINCT ON (city, query)" in sql:
            return [{"city": row["city"], "query": row["query"], "at": row["at"], "pages": row["pages"],
                     "shop": shop, "pos": 7 if shop == "GameNonStop" else None}
                    for row in self.selected(market.CITY, args[2], 1) for shop in market.OURS.values()]
        if "FROM unnest($1::text[]) r(url)" in sql:
            return [{"url": url, "card": None, "rev_y": 0, "rev_7": 0} for url in args[0]]
        if "FROM market.catalog_runs" in sql:
            return []
        raise AssertionError(sql)

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        if "FROM market.full_rounds" in sql:
            return {"run_id": "test-full-round", "round_at": NOW - timedelta(minutes=15),
                    "finished_at": NOW - timedelta(minutes=10), "groups": 60,
                    "unique_items": 30, "measured_items": 30, "closed_items": 0, "bidder_done": False}
        assert "FROM market.state" in sql
        return {"value": "ok", "at": NOW}

    async def fetchval(self, sql, *args):
        self.calls.append((sql, args))
        assert "SELECT max(at) FROM market.serp" in sql
        if len(args) == 2:
            assert args == (market.TARGET_QUERIES, list(market.CITY))
            assert "city = ANY($2::text[])" in sql
        return NOW


def test_all_keeps_60_city_query_snapshots_and_1800_contextual_rows():
    db = DB()
    result = asyncio.run(market.overview(db, "all"))
    assert result["city"] == "all" and result["cities"] == market.CITY and "all" not in result["cities"]
    assert len(result["snaps"]) == 60 and len(result["items"]) == 1800
    assert len({(s["city"], s["query"]) for s in result["snaps"]}) == 60
    assert not {999, 1000, 1001, 1002} & {s["id"] for s in result["snaps"]}
    scopes = {s["id"]: (s["city"], s["query"]) for s in result["snaps"]}
    for row in result["items"]:
        assert (row["city"], row["query"]) == scopes[row["serp_id"]]
        assert row["day"] == row["today_observed"]
    assert len({r["item_id"] for r in result["items"]}) == 30  # duplicate appearances retain their city context
    assert len(result["now"]) == 60 and {r["serp_id"] for r in result["now"]} == set(scopes)
    assert result["stats"] == result["hours"] == []
    assert not any("avg(pos)" in sql or "date_trunc('hour'" in sql for sql, _ in db.calls)
    assert len(result["catalog_latest"]) == 7


def test_all_matrix_uses_exact_selected_snapshots_including_30_hour_old_group():
    db = DB()
    result = asyncio.run(market.overview(db, "all"))
    assert len(result["by_city"]) == 120
    assert not any("WITH s AS (SELECT DISTINCT ON (city, query)" in sql for sql, _ in db.calls)
    positions = {(row["serp_id"], row["shop"]): row["pos"] for row in result["now"]}
    for snapshot in result["snaps"]:
        rows = [r for r in result["by_city"] if (r["city"], r["query"]) == (snapshot["city"], snapshot["query"])]
        assert len(rows) == 2
        assert all(r["at"] == snapshot["at"] for r in rows)
        for row in rows:
            assert row["pos"] == positions.get((snapshot["id"], row["shop"]))
    assert any(r["at"] == NOW - timedelta(hours=30) for r in result["by_city"])


def test_single_city_preserves_history_and_existing_response_shape():
    db = DB()
    result = asyncio.run(market.overview(db, "kazan"))
    assert result["city"] == "kazan" and len(result["snaps"]) == 10 and len(result["items"]) == 300
    assert result["stats"][0]["d1"] == 7 and result["hours"] == []
    assert not any("date_trunc('hour'" in sql for sql, _ in db.calls)
    assert result["last_successful_round"]["groups"] == 60
    assert result["last_successful_round_at"] == NOW - timedelta(minutes=10)
    assert all("city" not in row for row in result["snaps"])
    assert all("city" not in row and "query" not in row for row in result["items"])
    assert any("WITH s AS (SELECT DISTINCT ON (city, query)" in sql for sql, _ in db.calls)
    assert any("avg(pos) FILTER" in sql for sql, _ in db.calls)


def test_router_accepts_all_and_rejects_unknown_city():
    app = FastAPI()
    app.include_router(market.router)
    app.state.db = DB()
    client = TestClient(app)
    response = client.get("/api/market/overview?city=all")
    assert response.status_code == 200 and response.json()["city"] == "all"
    assert len(response.json()["items"]) == 1800
    assert client.get("/api/market/overview?city=unknown").status_code == 400
    assert client.get("/api/market/overview").json()["city"] == "moskva"


def test_all_does_not_invent_missing_city_query_groups():
    db = DB()
    omitted = ("kazan", market.TARGET_QUERIES[-1])
    db.snapshots = [s for s in db.snapshots if (s["city"], s["query"]) != omitted]
    result = asyncio.run(market.overview(db, "all"))
    assert len(result["snaps"]) == 59 and len(result["items"]) == 59 * 30
    assert len(result["by_city"]) == 118
    assert omitted not in {(s["city"], s["query"]) for s in result["snaps"]}
