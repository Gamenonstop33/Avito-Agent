"""Independent offline completion/dispatch/status checks. No app, config, .env or network imports."""
import ast
import asyncio
import copy
import importlib.util
import json
import os
import sys
import types
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

PANEL = Path(__file__).resolve().parents[1] / "services/panel"


def load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, PANEL / filename)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: module}):
        spec.loader.exec_module(module)
    return module


rounds = load_module("rounds_under_test", "market_rounds.py")


def isolated_market():
    services, panel = types.ModuleType("services"), types.ModuleType("services.panel")
    services.__path__, panel.__path__ = [], []
    services.panel, panel.market_rounds = panel, rounds
    deps = types.ModuleType("services.panel.deps")
    deps.db, deps.user = lambda: None, lambda: None
    shared, alerts, config = (types.ModuleType(n) for n in ("shared", "shared.alerts", "shared.config"))
    shared.alerts, config.env = alerts, os.environ.get
    notifications = []

    async def notify(message):
        notifications.append(message)

    alerts.notify_admins = notify
    with patch.dict(sys.modules, {"services": services, "services.panel": panel, "services.panel.deps": deps,
                                 "services.panel.market_rounds": rounds, "shared": shared, "shared.alerts": alerts,
                                 "shared.config": config}):
        market = load_module("market_rounds_router_under_test", "market.py")
    return market, notifications


market, notifications = isolated_market()
CITIES, QUERIES = list(market.CITY), market.TARGET_QUERIES
START = datetime(2026, 12, 9, 18, tzinfo=timezone.utc)
FINISH = START + timedelta(minutes=4)


def payload():
    groups = [{"city": c, "query": q} for c in CITIES for q in QUERIES]
    return {"run_id": str(uuid4()), "started_at": START, "finished_at": FINISH,
            "scope": "all_cities", "serp_pages": 1, "expected_groups": groups,
            "serp_refs": [{**g, "at": START + timedelta(seconds=index)} for index, g in enumerate(groups)],
            "views": [{"item_id": i, "at": FINISH - timedelta(seconds=1)} for i in range(1, 31)]}


class FakeDB:
    """Stored rows and transactions; rejects unknown SQL instead of silently passing."""
    def __init__(self, body):
        self.calls, self.events, self.states = [], {}, {}
        self.snapshots = [{"id": index + 1, **ref, "pages": 1, "positions": 30, "unique_ids": 30}
                          for index, ref in enumerate(body["serp_refs"])]
        self.targets = set(range(1, 31))
        self.samples = [{"item_id": i, "total": 0, "today": 0, "closed": False} for i in sorted(self.targets)]
        self.lock = True

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        old = copy.deepcopy((self.events, self.states))
        try:
            yield self
        except BaseException:
            self.events, self.states = old
            raise

    async def execute(self, sql, *args):
        self.calls.append((sql, args))
        if "advisory" in sql:
            return "SELECT 1"
        if "INSERT INTO market.full_rounds" in sql:
            run, anchor, started, finished, ids, unique, measured, closed, digest = args
            self.events[run] = {"run_id": run, "round_at": anchor, "started_at": started, "finished_at": finished,
                                "snapshot_ids": ids, "unique_items": unique, "measured_items": measured,
                                "closed_items": closed, "payload_hash": digest, "bidder_done": False}
            return "INSERT 0 1"
        if "INSERT INTO market.state" in sql:
            assert "WHERE market.state.at<=EXCLUDED.at" in sql
            if not self.states.get("collector") or self.states["collector"]["at"] <= args[0]:
                self.states["collector"] = {"value": "ok", "at": args[0]}
            return "INSERT 0 1"
        if "SET bidder_done=true" in sql:
            self.events[args[0]]["bidder_done"] = True
            return "UPDATE 1"
        raise AssertionError(sql)

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        if "FROM market.full_rounds WHERE run_id=$1" in sql:
            return self.events.get(args[0])
        if "WHERE NOT bidder_done" in sql:
            return next((e for e in sorted(self.events.values(), key=lambda e: e["finished_at"]) if not e["bidder_done"]), None)
        if "FROM market.full_rounds" in sql and "ORDER BY finished_at DESC" in sql:
            return max(self.events.values(), key=lambda e: e["finished_at"], default=None)
        if "FROM market.full_rounds" in sql and "round_at" in sql:
            return next((e for e in self.events.values() if e["round_at"] == args[0]), None)
        raise AssertionError(sql)

    async def fetchval(self, sql, *args):
        self.calls.append((sql, args))
        if "SELECT run_id FROM market.full_rounds WHERE round_at=$1" in sql:
            return next((e["run_id"] for e in self.events.values() if e["round_at"] == args[0]), None)
        if "EXISTS" in sql and "market.full_rounds" in sql:
            return bool(self.events)
        if "pg_try_advisory_lock" in sql:
            return self.lock
        if "array_agg(DISTINCT item_id)" in sql:
            return sorted(self.targets)
        if "SELECT value FROM market.state" in sql:
            return self.states.get(args[0], {}).get("value")
        if "INSERT INTO market.state" in sql:
            assert "WHERE market.state.at<=EXCLUDED.at" in sql
            key, value, at = args
            if not self.states.get(key) or self.states[key]["at"] <= at:
                self.states[key] = {"value": value, "at": at}
                return value
            return None
        raise AssertionError(sql)

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        if "JOIN market.serp s" in sql:
            return self.snapshots
        if "JOIN market.views v" in sql:
            return self.samples
        raise AssertionError(sql)


def accept(body, db):
    return asyncio.run(rounds.accept(rounds.CompleteRound.model_validate(body), db, CITIES, QUERIES))


def test_exact_sixty_and_real_zero_counters_commit_one_durable_event():
    body = payload(); db = FakeDB(body)
    result = accept(body, db)
    assert result["groups"] == 60 and result["unique_items"] == 30
    event = next(iter(db.events.values()))
    assert event["measured_items"] == 30 and event["closed_items"] == 0
    assert event["bidder_done"] is False
    assert db.states["collector"] == {"value": "ok", "at": FINISH}


def test_closed_terminal_card_can_have_absent_counters():
    body = payload(); db = FakeDB(body)
    db.samples[0].update(closed=True, total=None, today=None)
    result = accept(body, db)
    assert result["closed_items"] == 1
    assert next(iter(db.events.values()))["measured_items"] == 29


@pytest.mark.parametrize("mutation", ["missing_snapshot", "missing_position", "duplicate_item_positions", "missing_ref", "missing_db_counter", "null_counter", "negative_counter", "wrong_depth"])
def test_incomplete_or_corrupt_evidence_never_commits(mutation):
    body = payload(); db = FakeDB(body)
    if mutation == "missing_snapshot": db.snapshots.pop()
    if mutation == "missing_position": db.snapshots[0]["positions"] = 29
    if mutation == "duplicate_item_positions": db.snapshots[0]["unique_ids"] = 29
    if mutation == "missing_ref": body["views"].pop()
    if mutation == "missing_db_counter": db.samples.pop()
    if mutation == "null_counter": db.samples[0]["today"] = None
    if mutation == "negative_counter": db.samples[0]["total"] = -1
    if mutation == "wrong_depth": db.snapshots[0]["pages"] = 3
    with pytest.raises(HTTPException) as exc:
        accept(body, db)
    assert exc.value.status_code == 409
    assert not db.events and not db.states


@pytest.mark.parametrize("field", ["expected_groups", "serp_refs"])
def test_scope_drift_is_rejected(field):
    body = payload(); db = FakeDB(body)
    body[field][0] = {**body[field][0], "query": "obsolete query"}
    with pytest.raises(HTTPException) as exc:
        accept(body, db)
    assert exc.value.status_code == 422 and not db.events


def test_identical_replay_idempotent_and_changed_payload_rejected():
    body = payload(); db = FakeDB(body)
    accept(body, db)
    old = copy.deepcopy((db.events, db.states))
    assert accept(body, db)["idempotent"] is True
    assert (db.events, db.states) == old
    changed = {**body, "finished_at": FINISH + timedelta(seconds=1)}
    with pytest.raises(HTTPException) as exc:
        accept(changed, db)
    assert exc.value.status_code == 409 and (db.events, db.states) == old


def test_same_anchor_with_different_run_id_returns_conflict_without_duplicate():
    body = payload(); db = FakeDB(body); accept(body, db)
    old = copy.deepcopy((db.events, db.states))
    with pytest.raises(HTTPException) as exc:
        accept({**body, "run_id": str(uuid4())}, db)
    assert exc.value.status_code == 409 and (db.events, db.states) == old


def test_older_completed_round_cannot_erase_later_block():
    body = payload(); db = FakeDB(body)
    db.states["collector"] = {"value": "blocked", "at": FINISH + timedelta(minutes=1)}
    accept(body, db)
    assert db.states["collector"]["value"] == "blocked"


def test_status_write_failure_rolls_back_completion_event():
    body = payload(); db = FakeDB(body)
    original_execute = db.execute
    async def execute(sql, *args):
        if "INSERT INTO market.state" in sql: raise RuntimeError("simulated transaction failure")
        return await original_execute(sql, *args)
    db.execute = execute
    with pytest.raises(RuntimeError): accept(body, db)
    assert db.events == {} and db.states == {}


@pytest.mark.parametrize("change", ["duplicate_group", "duplicate_view", "outside", "before_last_serp", "future", "reverse"])
def test_reference_model_validation(change):
    body = payload()
    if change == "duplicate_group": body["serp_refs"].append(body["serp_refs"][0])
    if change == "duplicate_view": body["views"].append(body["views"][0])
    if change == "outside": body["views"][0]["at"] = FINISH + timedelta(seconds=1)
    if change == "before_last_serp": body["views"][0]["at"] = START + timedelta(seconds=1)
    if change == "future": body["finished_at"] = datetime.now(timezone.utc) + timedelta(days=1)
    if change == "reverse": body["finished_at"] = START - timedelta(seconds=1)
    with pytest.raises(ValidationError):
        rounds.CompleteRound.model_validate(body)


@asynccontextmanager
async def bidder_stub(process):
    services, panel, bidder = (types.ModuleType(n) for n in ("services", "services.panel", "services.panel.bidder"))
    services.panel, panel.bidder, bidder.process_market_round = panel, bidder, process
    with patch.dict(sys.modules, {"services": services, "services.panel": panel, "services.panel.bidder": bidder}):
        yield


def test_dispatch_failure_remains_pending_then_retry_completes_and_replay_does_nothing():
    body = payload(); db = FakeDB(body); accept(body, db)
    calls = []
    async def process(con, run_id, at):
        calls.append((run_id, at))
        if len(calls) == 1: raise RuntimeError("simulated pre-delivery crash")
        return {"retry": False}
    async def run():
        async with bidder_stub(process):
            with pytest.raises(RuntimeError): await rounds.dispatch_once(db)
            assert next(iter(db.events.values()))["bidder_done"] is False
            assert "pg_advisory_unlock" in db.calls[-1][0]
            assert await rounds.dispatch_once(db) is True
            assert await rounds.dispatch_once(db) is False
    asyncio.run(run())
    assert len(calls) == 2 and next(iter(db.events.values()))["bidder_done"] is True


def test_dispatch_explicit_retry_never_marks_delivered_until_bidder_accepts():
    body = payload(); db = FakeDB(body); accept(body, db)
    calls = []
    async def process(con, run_id, at):
        calls.append(run_id)
        return {"retry": len(calls) == 1}
    async def run():
        async with bidder_stub(process):
            assert await rounds.dispatch_once(db) is False
            assert next(iter(db.events.values()))["bidder_done"] is False
            assert "pg_advisory_unlock" in db.calls[-1][0]
            assert await rounds.dispatch_once(db) is True
            assert await rounds.dispatch_once(db) is False
    asyncio.run(run())
    assert len(calls) == 2 and next(iter(db.events.values()))["bidder_done"] is True


def test_dispatch_lock_contention_never_calls_bidder():
    body = payload(); db = FakeDB(body); accept(body, db); db.lock = False
    async def process(*args): raise AssertionError("must not dispatch without lock")
    async def run():
        async with bidder_stub(process): assert await rounds.dispatch_once(db) is False
    asyncio.run(run())
    assert next(iter(db.events.values()))["bidder_done"] is False


def test_old_timestamp_status_spool_cannot_replace_current_complete():
    body = payload(); db = FakeDB(body); accept(body, db)
    notifications.clear()
    asyncio.run(market.status(market.Status(state="blocked", at=START, source="full"), db))
    assert db.states["collector"] == {"value": "ok", "at": FINISH}
    assert notifications == []


def test_unversioned_legacy_status_cannot_replace_current_complete():
    body = payload(); db = FakeDB(body); accept(body, db)
    notifications.clear()
    asyncio.run(market.status(market.Status(state="blocked", source="full"), db))
    assert db.states["collector"] == {"value": "ok", "at": FINISH}
    assert notifications == []


def test_catalog_status_cannot_overwrite_full_collector():
    body = payload(); db = FakeDB(body); accept(body, db)
    asyncio.run(market.status(market.Status(state="blocked", at=FINISH + timedelta(minutes=1), source="catalog"), db))
    assert db.states["collector"]["value"] == "ok"
    assert db.states["catalog_collector"]["value"] == "blocked"


def manual_changes_from_ast():
    source = ast.parse((PANEL / "bids.py").read_text(encoding="utf-8-sig"))
    function = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == "manual_changes")
    namespace = {"datetime": datetime, "OURS": timedelta(minutes=10), "_gone": {}}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(PANEL / "bids.py"), "exec"), namespace)
    return namespace["manual_changes"]


@pytest.mark.parametrize("target", [Decimal("3.10"), Decimal("3.25"), Decimal("3.50")])
def test_manual_change_three_to_three_ten_is_not_hidden_by_half_ruble_tolerance(target):
    changed, wait, confirmed = manual_changes_from_ast()(
        {1: ("manual", 300)}, {1: ("manual", 310)},
        {1: (Decimal("3.00"), target, FINISH - timedelta(minutes=1), True, 44)}, FINISH)
    assert wait == set() and confirmed == []
    assert changed == ([] if target == Decimal("3.10") else [(1, ("manual", 300), ("manual", 310))])


def test_cent_precision_own_pending_change_is_confirmed_and_old_exact_value_waits():
    fn = manual_changes_from_ast()
    ours = {1: (Decimal("3.00"), Decimal("3.10"), FINISH - timedelta(minutes=1), False, 44)}
    assert fn({1: ("manual", 300)}, {1: ("manual", 310)}, ours, FINISH) == ([], set(), [44])
    ours[1] = (*ours[1][:3], True, 44)
    assert fn({1: ("manual", 310)}, {1: ("manual", 300)}, ours, FINISH) == ([], {1}, [])
