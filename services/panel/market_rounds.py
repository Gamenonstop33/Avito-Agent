"""Validated full collections and durable delivery to the bidder."""
import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, Field, model_validator

log = logging.getLogger("panel.market.rounds")
SCHEMA = """
CREATE TABLE IF NOT EXISTS market.full_rounds (
    run_id uuid PRIMARY KEY, round_at timestamptz NOT NULL UNIQUE,
    started_at timestamptz NOT NULL, finished_at timestamptz NOT NULL,
    snapshot_ids bigint[] NOT NULL, unique_items int NOT NULL,
    measured_items int NOT NULL, closed_items int NOT NULL,
    payload_hash text NOT NULL, bidder_done boolean NOT NULL DEFAULT false,
    received_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS full_rounds_pending ON market.full_rounds (finished_at)
    WHERE NOT bidder_done;
"""


class Group(BaseModel):
    city: str = Field(max_length=60)
    query: str = Field(max_length=200)


class SerpRef(Group):
    at: AwareDatetime


class ViewRef(BaseModel):
    item_id: int = Field(ge=1)
    at: AwareDatetime


class CompleteRound(BaseModel):
    run_id: UUID
    started_at: AwareDatetime
    finished_at: AwareDatetime
    expected_groups: list[Group] = Field(min_length=1, max_length=100)
    serp_refs: list[SerpRef] = Field(min_length=1, max_length=100)
    views: list[ViewRef] = Field(max_length=3000)
    scope: Literal["all_cities"]
    serp_pages: Literal[1]

    @model_validator(mode="after")
    def valid_times_and_keys(self):
        if self.finished_at < self.started_at:
            raise ValueError("finish precedes start")
        if self.finished_at > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError("collection is in the future")
        for rows, key in ((self.expected_groups, lambda x: (x.city, x.query)),
                          (self.serp_refs, lambda x: (x.city, x.query)),
                          (self.views, lambda x: x.item_id)):
            if len({key(x) for x in rows}) != len(rows):
                raise ValueError("duplicate collection reference")
        for ref in [*self.serp_refs, *self.views]:
            if not self.started_at <= ref.at <= self.finished_at:
                raise ValueError("reference is outside collection interval")
        if self.views and min(x.at for x in self.views) < max(x.at for x in self.serp_refs):
            raise ValueError("counters precede the completed search collection")
        return self


async def accept(body: CompleteRound, d, cities, queries, *, history_only: bool = False):
    expected = {(c, q) for c in cities for q in queries}
    if {(x.city, x.query) for x in body.expected_groups} != expected:
        raise HTTPException(422, {"code": "round_scope_mismatch", "message": "Неверный набор городов и запросов"})
    if {(x.city, x.query) for x in body.serp_refs} != expected:
        raise HTTPException(422, {"code": "round_scope_mismatch", "message": "Полный круг должен содержать все целевые выдачи"})
    payload = body.model_dump(mode="json")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    # Delivery mode is deliberately outside the immutable collection payload.
    history_ack = {"ok": True, "run_id": str(body.run_id), "history_only": True}
    # One connection/transaction: validation, durable event and status are atomic.
    async with d.acquire() as con, con.transaction():
        await con.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"market-round:{body.run_id}")
        old = await con.fetchrow("SELECT payload_hash,bidder_done FROM market.full_rounds WHERE run_id=$1", body.run_id)
        if old:
            if old["payload_hash"] != digest:
                raise HTTPException(409, {"code": "round_immutable_conflict", "message": "Завершённый круг нельзя изменить"})
            if history_only:
                # A live acknowledgement may have been lost. Only retire pending
                # work, never requeue it or race the dispatcher's current claim.
                if not old["bidder_done"]:
                    await con.execute("SELECT pg_advisory_xact_lock(hashtext('market-round-worker'))")
                    await con.execute("UPDATE market.full_rounds SET bidder_done=true "
                                      "WHERE run_id=$1 AND NOT bidder_done", body.run_id)
                return history_ack
            return {"ok": True, "idempotent": True, "run_id": str(body.run_id)}
        snapshots = await con.fetch("""
            SELECT s.id,s.city,s.query,s.at,s.pages,
                   count(DISTINCT i.pos) FILTER (WHERE i.pos BETWEEN 1 AND 30) AS positions,
                   count(DISTINCT i.item_id) FILTER (WHERE i.pos BETWEEN 1 AND 30) AS unique_ids
            FROM jsonb_to_recordset($1::jsonb) AS r(city text,query text,at timestamptz)
            JOIN market.serp s ON (s.city,s.query,s.at)=(r.city,r.query,r.at)
            LEFT JOIN market.serp_items i ON i.serp_id=s.id
            GROUP BY s.id,s.city,s.query,s.at,s.pages""", json.dumps(payload["serp_refs"]))
        if len(snapshots) != len(expected) or any(
                x["positions"] != 30 or x["unique_ids"] != 30 or x["pages"] != 1 for x in snapshots):
            raise HTTPException(409, {"code": "round_serp_incomplete", "message": "Ещё не получены все позиции полного круга"})
        snapshot_ids = [x["id"] for x in snapshots]
        target_ids = set(await con.fetchval("""SELECT array_agg(DISTINCT item_id)
            FROM market.serp_items WHERE serp_id=ANY($1::bigint[]) AND pos<=30""", snapshot_ids) or [])
        if {v.item_id for v in body.views} != target_ids:
            raise HTTPException(409, {"code": "round_view_coverage", "message": "Счётчики не покрывают уникальные объявления топ-30"})
        samples = await con.fetch("""
            SELECT v.item_id,v.total,v.today,v.closed FROM
            jsonb_to_recordset($1::jsonb) AS r(item_id bigint,at timestamptz)
            JOIN market.views v ON (v.item_id,v.at)=(r.item_id,r.at)""", json.dumps(payload["views"]))
        if len(samples) != len(target_ids) or any(
            not x["closed"] and (x["total"] is None or x["today"] is None
                                 or x["total"] < 0 or x["today"] < 0) for x in samples):
            raise HTTPException(409, {"code": "round_counters_incomplete", "message": "Ещё не получены все счётчики полного круга"})
        closed = sum(bool(x["closed"]) for x in samples)
        anchor = next(x["at"] for x in snapshots if x["city"] == "moskva" and x["query"] == queries[0])
        previous = await con.fetchval("SELECT run_id FROM market.full_rounds WHERE round_at=$1", anchor)
        if previous is not None:
            raise HTTPException(409, {"code": "round_anchor_conflict", "message": "Эта выдача уже относится к другому завершённому кругу"})
        done = "TRUE" if history_only else "DEFAULT"
        await con.execute(f"""INSERT INTO market.full_rounds
            (run_id,round_at,started_at,finished_at,snapshot_ids,unique_items,measured_items,closed_items,payload_hash,bidder_done)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,{done})""",
            body.run_id, anchor, body.started_at, body.finished_at, snapshot_ids,
            len(target_ids), len(target_ids) - closed, closed, digest)
        if history_only:
            return history_ack
        await con.execute("""INSERT INTO market.state(key,value,at) VALUES('collector','ok',$1)
            ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,at=EXCLUDED.at
            WHERE market.state.at<=EXCLUDED.at""", body.finished_at)
    return {"ok": True, "idempotent": False, "run_id": str(body.run_id),
            "groups": len(snapshot_ids), "unique_items": len(target_ids), "closed_items": closed}


async def latest(d):
    row = await d.fetchrow("""SELECT run_id,round_at,finished_at,
        cardinality(snapshot_ids) AS groups,unique_items,measured_items,closed_items,bidder_done
        FROM market.full_rounds ORDER BY finished_at DESC LIMIT 1""")
    return dict(row) if row else None


async def dispatch_once(d):
    # A committed event survives HTTP retries and panel restarts. The bidder also
    # owns a persistent per-shop claim, so replay after a crash cannot double-bid.
    from services.panel import bidder
    async with d.acquire() as con:
        if not await con.fetchval("SELECT pg_try_advisory_lock(hashtext('market-round-worker'))"):
            return False
        try:
            row = await con.fetchrow("""SELECT run_id,round_at FROM market.full_rounds
                WHERE NOT bidder_done ORDER BY finished_at LIMIT 1""")
            if row is None:
                return False
            result = await bidder.process_market_round(con, str(row["run_id"]), row["round_at"])
            if result and result.get("retry"):
                return False
            await con.execute("UPDATE market.full_rounds SET bidder_done=true WHERE run_id=$1", row["run_id"])
            return True
        finally:
            await con.execute("SELECT pg_advisory_unlock(hashtext('market-round-worker'))")


async def dispatch_loop(d):
    while True:
        try:
            worked = await dispatch_once(d)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Обработка завершённого круга")
            worked = False
        await asyncio.sleep(1 if worked else 5)
