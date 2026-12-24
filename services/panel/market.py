"""Данные HTTP-парсера Avito с отдельного VPS (scripts/market_parser/http_runner.py).

Приём: POST /api/market/* с X-Market-Token; пустой MARKET_TOKEN выключает приём.
Выдача: 10 целевых запросов × 6 городов, 60 групп за полный круг. Просмотры топ-30
собираются один раз на уникальный item_id по всем группам. Overview показывает выбранный
город и историю только TARGET_QUERIES; прежние снимки в базе сохраняются.

Схема market общая для двух магазинов:
 - serp / serp_items: позиции, продавцы, цены, метки «продвинуто» и XL. Первые 50 мест
   сохраняются полностью, глубже — наши и конкуренты; обход ограничен тремя страницами.
   serp.total — число результатов Avito, не частотность поискового запроса.
 - views: публичные счётчики карточки «всего» и «сегодня», время ответа, значки, закрытие.
   day в API — прямой today Avito с датой замера по Москве, не разность за 24 часа.
 - sellers / reviews: профили и отзывы; имена покупателей и тексты отзывов не сохраняются.
 - catalog_runs / catalog_items: три обхода в день по полным каталогам семи
   конкурентов с классификацией Xbox/PlayStation, уникальными ID, полнотой обхода и
   покрытия счётчиков. Эти суммы не смешиваются с топ-30. Partial можно продолжить;
   complete неизменяем, повтор идентичного снимка идемпотентен. catalog_daily_items
   даёт последнее доступное значение каждого объявления за московскую дату.

Статусы HTTP-сборщика и отсутствие новых целевых снимков используются для уведомлений.
"""
import asyncio
import hashlib
import hmac
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import AwareDatetime, BaseModel, Field, model_validator

from services.panel.deps import db, user
from services.panel import market_rounds
from shared import alerts
from shared.config import env

log = logging.getLogger("panel.market")
VK_ALERTS_ENABLED = False  # 10.12: состояния парсера остаются в панели и логах, без уведомлений VK.
router = APIRouter(prefix="/api/market")
STALE = timedelta(minutes=45)   # снимков выдачи нет дольше — парсер встал
MSK = timezone(timedelta(hours=3))
TARGET_QUERIES = [
    "Xbox Game Pass Ultimate", "Xbox Game Pass", "Game Pass Ultimate", "Game Pass",
    "Подписка Xbox Game Pass Ultimate", "Подписка Xbox Game Pass",
    "Подписка Game Pass Ultimate", "Подписка Game Pass", "Подписка Xbox", "Xbox Ultimate",
]

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS market;
CREATE TABLE IF NOT EXISTS market.serp (
    id bigserial PRIMARY KEY, at timestamptz NOT NULL, city text NOT NULL, query text NOT NULL,
    pages int NOT NULL, total int, UNIQUE (city, query, at));
CREATE TABLE IF NOT EXISTS market.serp_items (
    serp_id bigint NOT NULL REFERENCES market.serp ON DELETE CASCADE, pos int NOT NULL, item_id bigint NOT NULL,
    seller text NOT NULL, seller_url text NOT NULL, title text NOT NULL, price int, promoted boolean NOT NULL,
    xl boolean NOT NULL, PRIMARY KEY (serp_id, pos));
CREATE INDEX IF NOT EXISTS serp_items_item ON market.serp_items (item_id);
CREATE INDEX IF NOT EXISTS serp_items_seller ON market.serp_items (seller_url);
CREATE TABLE IF NOT EXISTS market.views (
    at timestamptz NOT NULL, item_id bigint NOT NULL, total int, today int, reply text, badges text,
    closed boolean NOT NULL DEFAULT false, PRIMARY KEY (item_id, at));
CREATE TABLE IF NOT EXISTS market.sellers (
    at timestamptz NOT NULL, seller_url text NOT NULL, name text, since text, subscribers int, score numeric,
    reviews int, active int, done int, PRIMARY KEY (seller_url, at));
CREATE TABLE IF NOT EXISTS market.reviews (
    seller_url text NOT NULL, key text NOT NULL, day date NOT NULL, item_title text, score int,
    seen_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (seller_url, key));
CREATE TABLE IF NOT EXISTS market.state (key text PRIMARY KEY, value text NOT NULL, at timestamptz NOT NULL);
CREATE TABLE IF NOT EXISTS market.catalog_runs (
    id bigserial PRIMARY KEY, run_id uuid NOT NULL, seller_url text NOT NULL,
    started_at timestamptz NOT NULL, finished_at timestamptz NOT NULL,
    status text NOT NULL CHECK (status IN ('complete', 'partial')),
    catalog_complete boolean NOT NULL, classification_complete boolean NOT NULL, counters_complete boolean NOT NULL,
    pages int NOT NULL, discovered_unique int NOT NULL, included_unique int NOT NULL,
    excluded_unique int NOT NULL, ambiguous_unique int NOT NULL,
    views_attempted int NOT NULL, views_succeeded int NOT NULL,
    errors jsonb NOT NULL DEFAULT '[]', payload_hash text NOT NULL,
    UNIQUE (run_id, seller_url));
CREATE INDEX IF NOT EXISTS catalog_runs_latest ON market.catalog_runs (seller_url, finished_at DESC);
CREATE TABLE IF NOT EXISTS market.catalog_items (
    catalog_id bigint NOT NULL REFERENCES market.catalog_runs ON DELETE CASCADE,
    item_id bigint NOT NULL, url text NOT NULL, title text NOT NULL, price int,
    classification text NOT NULL CHECK (classification IN ('included', 'excluded', 'ambiguous')),
    reason text NOT NULL, platforms text[] NOT NULL,
    counter_status text NOT NULL CHECK (counter_status IN ('ok', 'failed', 'not_attempted')),
    observed_at timestamptz, total int, today int, closed boolean NOT NULL DEFAULT false,
    PRIMARY KEY (catalog_id, item_id));
"""
# The original observations stay in catalog_items. Select by observation time
# even when the panel receives a delayed noon snapshot after the evening run.
CATALOG_DAILY_SQL = """
WITH observations AS (
    SELECT (coalesce(i.observed_at, r.finished_at) AT TIME ZONE 'Europe/Moscow')::date AS day_msk,
           i.item_id, r.seller_url, i.catalog_id, i.classification, i.counter_status,
           i.observed_at, i.today, i.total, i.closed,
           coalesce(i.observed_at, r.finished_at) AS sample_time,
           (i.classification = 'included' AND i.counter_status = 'ok'
            AND NOT i.closed AND i.today IS NOT NULL AND i.observed_at IS NOT NULL) AS measured
    FROM market.catalog_items i JOIN market.catalog_runs r ON r.id = i.catalog_id
)
SELECT DISTINCT ON (day_msk, item_id)
       day_msk, item_id, seller_url, catalog_id, classification, counter_status, observed_at,
       CASE WHEN measured THEN today END AS today,
       CASE WHEN measured THEN total END AS total,
       first_value(closed) OVER (
           PARTITION BY day_msk, item_id ORDER BY sample_time DESC, catalog_id DESC
       ) AS closed
FROM observations
ORDER BY day_msk, item_id, measured DESC, (classification = 'included') DESC,
         sample_time DESC, catalog_id DESC
"""
SCHEMA += "CREATE OR REPLACE VIEW market.catalog_daily_items AS " + CATALOG_DAILY_SQL + ";\n"
SCHEMA += market_rounds.SCHEMA


def token(x_market_token: str = Header("")):
    want = env("MARKET_TOKEN")
    if not want or not hmac.compare_digest(want.encode(), x_market_token.encode()):
        raise HTTPException(401, "нет доступа")


class Item(BaseModel):
    pos: int = Field(ge=1, le=500)
    id: int
    seller: str = Field(max_length=200)
    seller_url: str = Field(max_length=200)
    title: str = Field(max_length=300)
    price: int | None = None
    promoted: bool = False
    xl: bool = False


class Serp(BaseModel):
    at: datetime
    city: str = Field(max_length=60)
    query: str = Field(max_length=200)
    pages: int = Field(ge=1, le=10)
    total: int | None = None
    items: list[Item] = Field(max_length=300)


class View(BaseModel):
    item_id: int
    total: int | None = None
    today: int | None = None
    reply: str = Field("", max_length=100)
    badges: list[str] = Field(default_factory=list, max_length=20)
    closed: bool = False


class Views(BaseModel):
    at: datetime
    rows: list[View] = Field(max_length=300)


class Seller(BaseModel):
    seller_url: str = Field(max_length=200)
    name: str = Field("", max_length=200)
    since: str = Field("", max_length=60)
    subscribers: int | None = None
    score: float | None = None
    reviews: int | None = None
    active: int | None = None
    done: int | None = None


class Sellers(BaseModel):
    at: datetime
    rows: list[Seller] = Field(max_length=100)


class Review(BaseModel):
    seller_url: str = Field(max_length=200)
    key: str = Field(max_length=64)
    day: date
    item_title: str = Field("", max_length=300)
    score: int | None = Field(None, ge=1, le=5)


class Reviews(BaseModel):
    rows: list[Review] = Field(max_length=500)


class CatalogItem(BaseModel):
    item_id: int = Field(ge=1)
    url: str = Field(max_length=2000, pattern=r"^https://www\.avito\.ru/")
    title: str = Field(max_length=300)
    price: int | None = Field(None, ge=0)
    match: Literal["included", "excluded", "ambiguous"]
    reason: str = Field(max_length=64, pattern=r"^[a-zA-Z0-9_]+$")
    platform: list[Literal["xbox", "playstation"]] = Field(default_factory=list, max_length=2)
    counter_status: Literal["ok", "failed", "not_attempted"]
    observed_at: AwareDatetime | None = None
    total: int | None = Field(None, ge=0, strict=True)
    today: int | None = Field(None, ge=0, strict=True)
    closed: bool = False


class CatalogError(BaseModel):
    code: str = Field(max_length=64, pattern=r"^[a-zA-Z0-9_]+$")
    item_id: int | None = Field(None, ge=1)


class Catalog(BaseModel):
    run_id: UUID
    seller_url: str = Field(max_length=200)
    started_at: AwareDatetime
    finished_at: AwareDatetime
    status: Literal["complete", "partial"]
    catalog_complete: bool
    classification_complete: bool
    counters_complete: bool
    pages: int = Field(ge=0)
    discovered_unique: int = Field(ge=0)
    included_unique: int = Field(ge=0)
    excluded_unique: int = Field(ge=0)
    ambiguous_unique: int = Field(ge=0)
    views_attempted: int = Field(ge=0)
    views_succeeded: int = Field(ge=0)
    rows: list[CatalogItem] = Field(max_length=20000)
    errors: list[CatalogError] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def consistent_snapshot(self):
        if self.seller_url not in RIVALS:
            raise ValueError("seller is not in the configured rival catalog")
        if self.finished_at < self.started_at:
            raise ValueError("catalog finish precedes start")
        if len({r.item_id for r in self.rows}) != len(self.rows):
            raise ValueError("duplicate catalog item_id")
        included = [r for r in self.rows if r.match == "included"]
        expected = (len(self.rows), len(included), sum(r.match == "excluded" for r in self.rows),
                    sum(r.match == "ambiguous" for r in self.rows))
        if (self.discovered_unique, self.included_unique, self.excluded_unique, self.ambiguous_unique) != expected:
            raise ValueError("catalog counts do not match unique rows")
        if self.views_attempted != sum(r.counter_status != "not_attempted" for r in included):
            raise ValueError("views_attempted does not match included rows")
        if self.views_succeeded != sum(r.counter_status == "ok" for r in included):
            raise ValueError("views_succeeded does not match included rows")
        for row in self.rows:
            if len(set(row.platform)) != len(row.platform) or (row.match == "included" and not row.platform):
                raise ValueError("included platforms must be nonempty and unique")
            if row.counter_status == "ok" and row.observed_at is None:
                raise ValueError("successful counters need observed_at")
            if row.observed_at and not self.started_at <= row.observed_at <= self.finished_at:
                raise ValueError("counter observation is outside this catalog run")
            if row.counter_status != "ok" and (row.total is not None or row.today is not None):
                raise ValueError("unsuccessful counters cannot contain values")
            if row.match != "included" and row.counter_status != "not_attempted":
                raise ValueError("counter collection is scoped to included items")
        if self.classification_complete and self.ambiguous_unique:
            raise ValueError("ambiguous rows prevent complete classification")
        if self.counters_complete and any(r.counter_status != "ok" or
                (not r.closed and (r.total is None or r.today is None)) for r in included):
            raise ValueError("complete counters require known values or confirmed closed status")
        complete = self.catalog_complete and self.classification_complete and self.counters_complete
        if (self.status == "complete") != complete:
            raise ValueError("catalog status does not match completeness flags")
        return self


class Status(BaseModel):
    state: str = Field(pattern="^(ok|blocked|error)$")
    detail: str = Field("", max_length=500)
    at: AwareDatetime | None = None
    run_id: UUID | None = None
    source: Literal["full", "catalog"] = "full"


@router.post("/round-complete", dependencies=[Depends(token)])
async def round_complete(body: market_rounds.CompleteRound, d=Depends(db)):
    return await market_rounds.accept(body, d, CITY, TARGET_QUERIES)


@router.post("/round-history", dependencies=[Depends(token)])
async def round_history(body: market_rounds.CompleteRound, d=Depends(db)):
    return await market_rounds.accept(body, d, CITY, TARGET_QUERIES, history_only=True)


@router.post("/serp", dependencies=[Depends(token)])
async def serp(s: Serp, d=Depends(db)):
    it = s.items
    await d.execute("""
        WITH s AS (INSERT INTO market.serp (at, city, query, pages, total) VALUES ($1, $2, $3, $4, $5)
                   ON CONFLICT (city, query, at) DO NOTHING RETURNING id)
        INSERT INTO market.serp_items (serp_id, pos, item_id, seller, seller_url, title, price, promoted, xl)
        SELECT s.id, x.* FROM s, unnest($6::int[], $7::bigint[], $8::text[], $9::text[], $10::text[], $11::int[],
                                        $12::boolean[], $13::boolean[]) x
        ON CONFLICT DO NOTHING""",
        s.at, s.city, s.query, s.pages, s.total, [i.pos for i in it], [i.id for i in it], [i.seller for i in it],
        [i.seller_url for i in it], [i.title for i in it], [i.price for i in it], [i.promoted for i in it],
        [i.xl for i in it])
    return {"ok": True, "items": len(it)}


@router.post("/views", dependencies=[Depends(token)])
async def views(v: Views, d=Depends(db)):
    r = v.rows
    await d.execute("""
        INSERT INTO market.views (at, item_id, total, today, reply, badges, closed)
        SELECT $1, * FROM unnest($2::bigint[], $3::int[], $4::int[], $5::text[], $6::text[], $7::boolean[])
        ON CONFLICT DO NOTHING""",
        v.at, [x.item_id for x in r], [x.total for x in r], [x.today for x in r], [x.reply for x in r],
        ["; ".join(x.badges) for x in r], [x.closed for x in r])
    return {"ok": True, "rows": len(r)}


@router.post("/catalog", dependencies=[Depends(token)])
async def catalog(snapshot: Catalog, d=Depends(db)):
    """One seller snapshot: resumable partial, immutable complete; no top-30 mixing."""
    payload = snapshot.model_dump(mode="json")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    rows = json.dumps(payload["rows"], ensure_ascii=False)
    result = await d.fetchrow("""
        WITH saved AS (
            INSERT INTO market.catalog_runs
                (run_id, seller_url, started_at, finished_at, status, catalog_complete, classification_complete,
                 counters_complete, pages, discovered_unique, included_unique, excluded_unique, ambiguous_unique,
                 views_attempted, views_succeeded, errors, payload_hash)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16::jsonb,$17)
            ON CONFLICT (run_id, seller_url) DO UPDATE SET
                finished_at=EXCLUDED.finished_at, status=EXCLUDED.status,
                catalog_complete=EXCLUDED.catalog_complete, classification_complete=EXCLUDED.classification_complete,
                counters_complete=EXCLUDED.counters_complete, pages=EXCLUDED.pages,
                discovered_unique=EXCLUDED.discovered_unique, included_unique=EXCLUDED.included_unique,
                excluded_unique=EXCLUDED.excluded_unique, ambiguous_unique=EXCLUDED.ambiguous_unique,
                views_attempted=EXCLUDED.views_attempted, views_succeeded=EXCLUDED.views_succeeded,
                errors=EXCLUDED.errors, payload_hash=EXCLUDED.payload_hash
            WHERE market.catalog_runs.status = 'partial'
              AND market.catalog_runs.started_at = EXCLUDED.started_at
              AND market.catalog_runs.finished_at <= EXCLUDED.finished_at
            RETURNING id
        ), removed AS (
            DELETE FROM market.catalog_items i USING saved s
            WHERE i.catalog_id = s.id AND NOT (i.item_id = ANY($19::bigint[])) RETURNING i.item_id
        ), written AS (
            INSERT INTO market.catalog_items
                (catalog_id,item_id,url,title,price,classification,reason,platforms,counter_status,observed_at,total,today,closed)
            SELECT s.id,r.item_id,r.url,r.title,r.price,r."match",r.reason,r.platform,r.counter_status,
                   r.observed_at,r.total,r.today,r.closed
            FROM saved s CROSS JOIN jsonb_to_recordset($18::jsonb) AS r(
                item_id bigint,url text,title text,price int,"match" text,reason text,platform text[],
                counter_status text,observed_at timestamptz,total int,today int,closed boolean)
            ON CONFLICT (catalog_id,item_id) DO UPDATE SET
                url=EXCLUDED.url,title=EXCLUDED.title,price=EXCLUDED.price,classification=EXCLUDED.classification,
                reason=EXCLUDED.reason,platforms=EXCLUDED.platforms,counter_status=EXCLUDED.counter_status,
                observed_at=EXCLUDED.observed_at,total=EXCLUDED.total,today=EXCLUDED.today,closed=EXCLUDED.closed
            RETURNING item_id
        )
        SELECT (SELECT id FROM saved) AS saved_id, (SELECT count(*) FROM written) AS written,
               (SELECT payload_hash FROM market.catalog_runs WHERE run_id=$1 AND seller_url=$2) AS previous_hash,
               (SELECT started_at FROM market.catalog_runs WHERE run_id=$1 AND seller_url=$2) AS previous_started_at,
               (SELECT finished_at FROM market.catalog_runs WHERE run_id=$1 AND seller_url=$2) AS previous_finished_at,
               (SELECT status FROM market.catalog_runs WHERE run_id=$1 AND seller_url=$2) AS previous_status
        """, snapshot.run_id, snapshot.seller_url, snapshot.started_at, snapshot.finished_at, snapshot.status,
        snapshot.catalog_complete, snapshot.classification_complete, snapshot.counters_complete, snapshot.pages,
        snapshot.discovered_unique, snapshot.included_unique, snapshot.excluded_unique, snapshot.ambiguous_unique,
        snapshot.views_attempted, snapshot.views_succeeded, json.dumps(payload["errors"]), digest, rows,
        [r.item_id for r in snapshot.rows])
    if result["saved_id"] is None and result["previous_hash"] != digest:
        # A crash can replay an older partial ahead of its already-stored successor
        # in the spool. Acknowledge it without changing either header or item rows:
        # both DML CTEs depend on the empty `saved` result in this branch.
        if (snapshot.status == "partial" and result["previous_started_at"] == snapshot.started_at
                and result["previous_finished_at"] is not None
                and snapshot.finished_at < result["previous_finished_at"]):
            return {"ok": True, "rows": 0, "status": result["previous_status"],
                    "idempotent": False, "ignored_stale": True}
        raise HTTPException(409, "catalog snapshot is complete or newer than this attempt")
    return {"ok": True, "rows": len(snapshot.rows), "status": snapshot.status,
            "idempotent": result["saved_id"] is None}


@router.post("/sellers", dependencies=[Depends(token)])
async def sellers(s: Sellers, d=Depends(db)):
    r = s.rows
    await d.execute("""
        INSERT INTO market.sellers (at, seller_url, name, since, subscribers, score, reviews, active, done)
        SELECT $1, * FROM unnest($2::text[], $3::text[], $4::text[], $5::int[], $6::numeric[], $7::int[], $8::int[],
                                 $9::int[])
        ON CONFLICT DO NOTHING""",
        s.at, [x.seller_url for x in r], [x.name for x in r], [x.since for x in r], [x.subscribers for x in r],
        [x.score for x in r], [x.reviews for x in r], [x.active for x in r], [x.done for x in r])
    return {"ok": True, "rows": len(r)}


@router.post("/reviews", dependencies=[Depends(token)])
async def reviews(v: Reviews, d=Depends(db)):
    r = v.rows
    n = await d.fetchval("""
        WITH x AS (INSERT INTO market.reviews (seller_url, key, day, item_title, score)
                   SELECT * FROM unnest($1::text[], $2::text[], $3::date[], $4::text[], $5::int[])
                   ON CONFLICT DO NOTHING RETURNING 1)
        SELECT count(*) FROM x""",
        [x.seller_url for x in r], [x.key for x in r], [x.day for x in r], [x.item_title for x in r],
        [x.score for x in r])
    return {"ok": True, "new": n}


@router.post("/status", dependencies=[Depends(token)])
async def status(s: Status, d=Depends(db)):
    """Сохраняем состояние парсера; уведомления VK отключены по настройке модуля."""
    key = "catalog_collector" if s.source == "catalog" else "collector"
    if s.at is None and s.source == "full" and s.state != "ok":
        if await d.fetchval("SELECT EXISTS(SELECT 1 FROM market.full_rounds)"):
            return {"ok": True, "ignored_unversioned": True}
    observed_at = s.at or datetime.now(timezone.utc)
    if observed_at > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise HTTPException(422, "Статус из будущего")
    prev = await d.fetchval("SELECT value FROM market.state WHERE key=$1", key)
    saved = await d.fetchval("""INSERT INTO market.state (key, value, at) VALUES ($1,$2,$3)
                       ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,at=EXCLUDED.at
                       WHERE market.state.at<=EXCLUDED.at RETURNING value""", key, s.state, observed_at)
    if saved is not None and s.state != (prev or "ok"):
        log.info("%s", _status_text(s.state, s.detail))
        if VK_ALERTS_ENABLED:
            await alerts.notify_admins(_status_text(s.state, s.detail))
    return {"ok": True}


def _status_text(state: str, detail: str) -> str:
    if state == "blocked":
        return f"⚠️ Парсер выдачи: Avito закрыл IP («Доступ ограничен») — {detail}".strip()
    if state == "error":
        return f"⚠️ Парсер выдачи: ошибка — {detail}".strip()
    return f"✅ Парсер выдачи снова собирает данные. {detail}".strip()


async def stale_check(db, now: datetime | None = None) -> None:
    """Раз в 10 мин: снимки выдачи были за сутки, но последний старше STALE — парсер молча встал (VPS, сеть, токен).
    Отмечаем в состоянии и логах один раз на перерыв; уведомления VK отключены."""
    now = now or datetime.now(timezone.utc)
    last = await db.fetchval("SELECT max(at) FROM market.serp WHERE at > $1 AND query = ANY($2::text[])",
                             now - timedelta(days=1), TARGET_QUERIES)
    flag = await db.fetchval("SELECT value FROM market.state WHERE key = 'stale'")
    stale = bool(last and now - last > STALE)
    if stale and flag != "1":
        msk = last.astimezone(timezone(timedelta(hours=3)))
        text = (f"⚠️ Парсер выдачи: последний снимок {msk:%d.%m %H:%M} МСК, новых нет больше 45 мин — "
                "проверить VPS парсера.")
        log.warning("%s", text)
        if VK_ALERTS_ENABLED:
            await alerts.notify_admins(text)
    if stale != (flag == "1"):
        await db.execute("""INSERT INTO market.state (key, value, at) VALUES ('stale', $1, now())
                            ON CONFLICT (key) DO UPDATE SET value = $1, at = now()""", "1" if stale else "0")


async def stale_loop(db) -> None:
    while True:
        try:
            await stale_check(db)
        except Exception:
            log.exception("проверка парсера выдачи")
        await asyncio.sleep(600)


# ---------- страница «Выдача» ----------
# Наши профили и конкуренты Макса (07.12) — те же, что у парсера (scripts/market_parser/runner.py)
OURS = {"/brands/137i": "GameNonStop", "/brands/14161c8ce57f651fe306b00ae8d98fda": "PREMIUM MARKET"}
RIVALS = {"/brands/e11e8e45511548fe57a02cce78a54f1e": "INFINITY SHOP", "/brands/5bb49dff8b188a2fbf3896bbe2e1066c": "RemyPlays",
          "/brands/trustcoshop": "TrustCo", "/brands/b1b27f8281d12c3deeca670590b599c1": "SIBA SHOP",
          "/brands/008e0b025e4519ea9596d068c3f2b1eb": "MoonlightStore",
          "/brands/479f7e5a59487f71f92d3b6cdf6fa659": "malinka gameshop", "/brands/i224623163": "GAMEPASSULTIMATE"}
CITY = {"moskva": "Москва", "sankt-peterburg": "Петербург", "ekaterinburg": "Екатеринбург", "kazan": "Казань",
        "krasnodar": "Краснодар", "voronezh": "Воронеж"}
TOP = 30


def _catalog_summary(snapshot, rows, now: datetime) -> dict:
    result = dict(snapshot)
    result.pop("payload_hash", None)
    result.pop("id", None)
    result["name"] = RIVALS[snapshot["seller_url"]]
    total_rows = [r for r in rows if r["total"] is not None]
    today_rows = [r for r in rows if r["today"] is not None]
    today = now.astimezone(MSK).date()
    current_rows = [r for r in today_rows if r["observed_at"] and r["observed_at"].astimezone(MSK).date() == today]
    observations = [r["observed_at"] for r in rows if r["counter_status"] == "ok" and r["observed_at"]]
    known_empty = snapshot["included_unique"] == 0 and snapshot["catalog_complete"] and snapshot["classification_complete"]
    current_empty = known_empty and snapshot["finished_at"].astimezone(MSK).date() == today
    result.update(
        sum_total=sum(r["total"] for r in total_rows) if total_rows else 0 if known_empty else None,
        sum_today_observed=sum(r["today"] for r in today_rows) if today_rows else 0 if known_empty else None,
        sum_today=sum(r["today"] for r in current_rows) if current_rows else 0 if current_empty else None,
        today_current=bool(current_rows or current_empty),
        today_date=today,
        observed_first_at=min(observations) if observations else None,
        observed_last_at=max(observations) if observations else None,
        coverage={"included_unique": snapshot["included_unique"], "total_known": len(total_rows),
                  "today_known": len(today_rows), "today_current_known": len(current_rows),
                  "closed_items": sum(bool(r.get("closed")) for r in rows)},
    )
    if isinstance(result.get("errors"), str):
        result["errors"] = json.loads(result["errors"])
    return result


def _catalog_day(snapshot, items, now):
    """Keep the last scan's status and show unique listings for its Moscow date."""
    snapshot = dict(snapshot)
    included = [i for i in items if i["classification"] == "included"]
    snapshot.update(discovered_unique=len(items), included_unique=len(included),
                    excluded_unique=sum(i["classification"] == "excluded" for i in items),
                    ambiguous_unique=sum(i["classification"] == "ambiguous" for i in items))
    return _catalog_summary(snapshot, included, now)


async def catalog_latest(d, now: datetime | None = None) -> list[dict]:
    """Daily totals are independent of top-30. Attempt metadata describes the latest scan."""
    now = now or datetime.now(timezone.utc)
    snapshots = await d.fetch("""
        SELECT DISTINCT ON (seller_url) *, (finished_at AT TIME ZONE 'Europe/Moscow')::date AS day_msk
        FROM market.catalog_runs
        WHERE seller_url = ANY($1::text[])
        ORDER BY seller_url, finished_at DESC, id DESC""", list(RIVALS))
    rows = await d.fetch("""
        SELECT day_msk, seller_url, item_id, classification, observed_at, total, today, counter_status, closed
        FROM market.catalog_daily_items WHERE day_msk = ANY($1::date[])
        """, sorted({s["day_msk"] for s in snapshots})) if snapshots else []
    daily = {}
    for row in rows:
        daily.setdefault((row["seller_url"], row["day_msk"]), []).append(row)
    by_seller = {s["seller_url"]: s for s in snapshots}
    result = []
    for seller_url, name in RIVALS.items():
        if seller_url in by_seller:
            snapshot = by_seller[seller_url]
            result.append(_catalog_day(snapshot, daily.get((seller_url, snapshot["day_msk"]), []), now))
        else:
            result.append({"seller_url": seller_url, "name": name, "status": "missing", "run_id": None,
                "started_at": None, "finished_at": None, "discovered_unique": None, "included_unique": None,
                "excluded_unique": None, "ambiguous_unique": None, "views_attempted": None, "views_succeeded": None,
                "sum_total": None, "sum_today": None, "sum_today_observed": None, "today_current": False,
                "today_date": now.astimezone(MSK).date(), "observed_first_at": None, "observed_last_at": None,
                "catalog_complete": False, "classification_complete": False, "counters_complete": False,
                "coverage": {"included_unique": None, "total_known": 0, "today_known": 0, "today_current_known": 0,
                             "closed_items": 0}})
    return result


async def overview(d, city: str = "moskva") -> dict:
    """Всё для страницы: последний снимок каждого запроса (топ-30 с просмотрами), наши позиции за сутки / неделю /
    месяц и по часам за сутки, города, конкуренты. Позиция магазина в снимке — его лучшее место (min pos).
    all сохраняет отдельные городские снимки и позиции; общего ранга и средних по городам нет."""
    urls, shops = list(OURS), list(OURS.values())
    if city == "all":
        snaps = await d.fetch("""
            SELECT DISTINCT ON (city, query) id, city, query, at, total, pages FROM market.serp
            WHERE city = ANY($1::text[]) AND query = ANY($2::text[]) AND at > now() - interval '2 days'
            ORDER BY city, query, at DESC, id DESC""", list(CITY), TARGET_QUERIES)
    else:
        snaps = await d.fetch("""
        SELECT DISTINCT ON (query) id, query, at, total, pages FROM market.serp
        WHERE city = $1 AND query = ANY($2::text[]) AND at > now() - interval '2 days'
        ORDER BY query, at DESC""", city, TARGET_QUERIES)
    ids = [s["id"] for s in snaps]
    items = await d.fetch("""
        SELECT si.serp_id, si.pos, si.item_id, si.seller, si.seller_url, si.title, si.price, si.promoted, si.xl,
               v.total, v.today, v.at AS vat, v.closed, v.reply, v.badges, p.total AS p_total, p.at AS pat
        FROM market.serp_items si
        LEFT JOIN LATERAL (SELECT * FROM market.views WHERE item_id = si.item_id ORDER BY at DESC LIMIT 1) v ON true
        LEFT JOIN LATERAL (SELECT total, at FROM market.views WHERE item_id = si.item_id AND at <= v.at - interval '50 minutes'
                           ORDER BY at DESC LIMIT 1) p ON true
        WHERE si.serp_id = ANY($1::bigint[]) AND si.pos <= $2 ORDER BY si.serp_id, si.pos""", ids, TOP)
    now = await d.fetch("""
        SELECT si.serp_id, o.shop, min(si.pos) AS pos, count(*) FILTER (WHERE si.pos <= $4) AS in_top
        FROM market.serp_items si JOIN unnest($2::text[], $3::text[]) o(url, shop) ON si.seller_url = o.url
        WHERE si.serp_id = ANY($1::bigint[]) GROUP BY 1, 2""", ids, urls, shops, TOP)
    stats = [] if city == "all" else await d.fetch("""
        WITH s AS (SELECT id, query, at FROM market.serp WHERE city = $1 AND query = ANY($5::text[])
                   AND at > now() - interval '30 days'),
        b AS (SELECT s.query, s.at, o.shop,
                     (SELECT min(pos) FROM market.serp_items si WHERE si.serp_id = s.id AND si.seller_url = o.url) AS pos
              FROM s CROSS JOIN unnest($2::text[], $3::text[]) o(url, shop))
        SELECT query, shop,
               avg(pos) FILTER (WHERE pos <= 50 AND at > now() - interval '1 day') AS d1,
               avg(pos) FILTER (WHERE pos <= 50 AND at > now() - interval '7 days') AS d7,
               avg(pos) FILTER (WHERE pos <= 50) AS d30,
               count(*) FILTER (WHERE at > now() - interval '1 day') AS n1,
               count(*) FILTER (WHERE pos <= $4 AND at > now() - interval '1 day') AS top1,
               count(*) FILTER (WHERE at > now() - interval '7 days') AS n7,
               count(*) FILTER (WHERE pos <= $4 AND at > now() - interval '7 days') AS top7
        FROM b GROUP BY 1, 2""", city, urls, shops, TOP, TARGET_QUERIES)
    hours = []
    if city == "all":
        # Reuse the exact selected IDs (including a 1–2 day old group), rather than
        # silently showing a different city snapshot in the position matrix.
        positions = {(row["serp_id"], row["shop"]): row["pos"] for row in now}
        cities = [{"city": snap["city"], "query": snap["query"], "at": snap["at"], "pages": snap["pages"],
                   "shop": shop, "pos": positions.get((snap["id"], shop))}
                  for snap in snaps for shop in shops]
    else:
        cities = await d.fetch("""
        WITH s AS (SELECT DISTINCT ON (city, query) id, city, query, at, pages FROM market.serp
                   WHERE query = ANY($3::text[]) AND at > now() - interval '1 day' ORDER BY city, query, at DESC)
        SELECT s.city, s.query, s.at, s.pages, o.shop,
               (SELECT min(pos) FROM market.serp_items si WHERE si.serp_id = s.id AND si.seller_url = o.url) AS pos
        FROM s CROSS JOIN unnest($1::text[], $2::text[]) o(url, shop)""", urls, shops, TARGET_QUERIES)
    rivals = await d.fetch("""
        SELECT r.url, (SELECT row_to_json(x) FROM (SELECT score, reviews, active, done, since, at FROM market.sellers
                                                   WHERE seller_url = r.url ORDER BY at DESC LIMIT 1) x) AS card,
               (SELECT count(*) FROM market.reviews WHERE seller_url = r.url AND day = (now() AT TIME ZONE 'Europe/Moscow')::date - 1) AS rev_y,
               (SELECT count(*) FROM market.reviews WHERE seller_url = r.url
                  AND day >= (now() AT TIME ZONE 'Europe/Moscow')::date - 7) AS rev_7
        FROM unnest($1::text[]) r(url)""", urls + list(RIVALS))
    state = await d.fetchrow("SELECT value, at FROM market.state WHERE key = 'collector'")
    last = (await d.fetchval("SELECT max(at) FROM market.serp WHERE query = ANY($1::text[]) AND city = ANY($2::text[])",
                             TARGET_QUERIES, list(CITY)) if city == "all" else
            await d.fetchval("SELECT max(at) FROM market.serp WHERE query = ANY($1::text[])", TARGET_QUERIES))
    catalog = await catalog_latest(d)
    full_round = await market_rounds.latest(d)
    observed_now = datetime.now(timezone.utc)
    item_rows = [_item(i, observed_now) for i in items]
    if city == "all":
        snapshot_scope = {s["id"]: (s["city"], s["query"]) for s in snaps}
        for item in item_rows:
            item["city"], item["query"] = snapshot_scope[item["serp_id"]]
    return {"city": city, "cities": CITY, "ours": OURS, "rivals": RIVALS, "top": TOP,
            "target_queries": TARGET_QUERIES,
            "snaps": [dict(s) for s in snaps], "items": item_rows, "now": [dict(x) for x in now],
            "stats": [dict(s) for s in stats],
            "hours": [dict(x) for x in hours], "by_city": [dict(x) for x in cities],
            "sellers": [{"url": r["url"], "card": json.loads(r["card"]) if r["card"] else None, "rev_y": r["rev_y"],
                         "rev_7": r["rev_7"]} for r in rivals],
            "state": dict(state) if state else None, "last": last, "catalog_latest": catalog,
            "last_successful_round": full_round,
            "last_successful_round_at": full_round["finished_at"] if full_round else None}


def _item(r, now: datetime | None = None) -> dict:
    x = dict(r)
    now = now or datetime.now(timezone.utc)
    hours = (x["vat"] - x["pat"]).total_seconds() / 3600 if x["vat"] and x["pat"] else None
    x["per_hour"] = round((x["total"] - x["p_total"]) / hours, 1) if hours and x["total"] is not None and x["p_total"] is not None else None
    x["today_observed"] = x.get("today")
    x["today_date"] = x["vat"].astimezone(MSK).date() if x["vat"] else None
    x["today_current"] = bool(x["today_date"] == now.astimezone(MSK).date())
    x["today"] = x["today_observed"] if x["today_current"] else None
    x["day"] = x["today"]
    for k in ("p_total", "pat", "y_total"):
        x.pop(k, None)
    return x


@router.get("/overview")
async def get_overview(city: str = "moskva", u=Depends(user), d=Depends(db)):
    if city != "all" and city not in CITY:
        raise HTTPException(400, "нет такого города")
    return await overview(d, city)
