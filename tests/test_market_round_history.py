"""Replay parser history offline, including both bidder entry points."""
import ast
import asyncio
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from test_market_rounds import FINISH, FakeDB, accept, bidder_stub, market, payload, rounds


class HistoryDB(FakeDB):
    async def execute(self, sql, *args):
        result = await super().execute(sql, *args)
        if "INSERT INTO market.full_rounds" in sql:
            assert "payload_hash,bidder_done)" in sql
            self.events[args[0]]["bidder_done"] = "$9,TRUE)" in sql
        return result


def archive(body, db):
    return asyncio.run(market.round_history(rounds.CompleteRound.model_validate(body), db))


def test_history_requires_token_and_never_queues_or_updates_status():
    body = payload()
    db = HistoryDB(body)
    blocked = {"value": "blocked", "at": FINISH - timedelta(seconds=1)}
    db.states["collector"] = blocked.copy()
    app = FastAPI()
    app.include_router(market.router)
    app.dependency_overrides[market.db] = lambda: db
    data = rounds.CompleteRound.model_validate(body).model_dump(mode="json")
    ack = {"ok": True, "run_id": body["run_id"], "history_only": True}
    with patch.object(market, "env", return_value="test"), TestClient(app) as client:
        url = "/api/market/round-history"
        assert client.post(url, json=data).status_code == 401
        assert not db.events
        assert client.post(url, json=data, headers={"X-Market-Token": "test"}).json() == ack
    assert archive(body, db) == ack
    assert accept(body, db) == {"ok": True, "run_id": body["run_id"], "idempotent": True}
    assert len(db.events) == 1
    assert next(iter(db.events.values()))["bidder_done"] is True
    assert db.states == {"collector": blocked}
    assert not any("INSERT INTO market.state" in sql for sql, _ in db.calls)

    async def dispatch():
        process = AsyncMock()
        async with bidder_stub(process):
            assert await rounds.dispatch_once(db) is False
        process.assert_not_awaited()

    asyncio.run(dispatch())


def test_history_retires_only_an_identical_pending_round_after_lost_live_ack():
    body = payload()
    db = HistoryDB(body)
    assert "history_only" not in accept(body, db)
    original = next(iter(db.events.values())).copy()
    assert original["bidder_done"] is False
    with pytest.raises(HTTPException) as exc:
        archive({**body, "finished_at": FINISH + timedelta(seconds=1)}, db)
    assert exc.value.detail["code"] == "round_immutable_conflict"
    assert list(db.events.values()) == [original]
    assert archive(body, db)["history_only"] is True
    assert list(db.events.values()) == [{**original, "bidder_done": True}]
    assert accept(body, db)["idempotent"] is True
    assert list(db.events.values()) == [{**original, "bidder_done": True}]


@pytest.mark.parametrize("missing", ["snapshots", "samples"])
def test_history_requires_complete_evidence(missing):
    body = payload()
    db = HistoryDB(body)
    getattr(db, missing).pop()
    with pytest.raises(HTTPException) as exc:
        archive(body, db)
    assert exc.value.status_code == 409
    assert not db.events and not db.states


def test_timer_cannot_use_archived_latest_or_fall_back_to_older_pending_round():
    path = Path(__file__).resolve().parents[1] / "services/panel/bidder.py"
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    cycle = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "cycle")
    query = next(n.value for n in ast.walk(cycle) if isinstance(n, ast.Constant)
                 and isinstance(n.value, str) and "FROM market.full_rounds" in n.value)
    with closing(sqlite3.connect(":memory:")) as db:
        db.create_function("now", 0, lambda: 10)
        db.execute("ATTACH ':memory:' AS market")
        db.execute("CREATE TABLE market.full_rounds(run_id,round_at,finished_at,bidder_done)")
        db.execute("INSERT INTO market.full_rounds VALUES ('older',1,2,0),('archive',3,4,1)")
        sql = query.replace("run_id::text", "run_id")
        assert db.execute(sql).fetchone() is None
        db.execute("INSERT INTO market.full_rounds VALUES ('live',5,6,0),('future',11,12,1)")
        assert db.execute(sql).fetchone() == ("live", 5)
