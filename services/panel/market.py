"""Выдача Avito (08.12, Леонид: «делаем на своём парсере»; запросы, города, конкуренты — Макс 07.12).

Снимки собирает свой парсер на отдельном VPS (Chrome на виртуальном экране, scripts/market_parser/) и шлёт сюда:
POST /api/market/* с заголовком X-Market-Token (MARKET_TOKEN в .env здесь и на VPS; пусто — приём выключен).
Не с этого сервера: Avito видит не IP магазинов, а VPS; проверку (капчу) парсер не проходит — Avito закрыл IP дольше
15 мин — шлёт status 'blocked' (здесь — сообщение админам), ждёт и пробует снова; снялся — 'ok'.

Что лежит (схема market — общая для обоих магазинов, выдача одна):
 - serp / serp_items — снимок выдачи по запросу и городу: места, цены, «продвинуто», XL, продавец. Места до 50-го все,
   дальше — только наши и конкурентов (листаем, пока не увидим оба магазина, не дальше 3 страниц). total — сколько
   объявлений Avito нашёл по запросу;
 - views — просмотры объявлений топ-30 (всего / сегодня), время ответа, значки, закрыто ли объявление;
 - sellers — карточки продавцов: на Avito с, подписчики, рейтинг, отзывы, активных / завершённых;
 - reviews — отзывы конкурентов: день, по какому объявлению, оценка. Имён покупателей и текстов не храним — только
   ключ отзыва (хэш, считает парсер), чтобы не задвоить.
Средняя позиция за сутки / неделю / месяц и «объявление пропало из выдачи» считаются из serp_items."""
import asyncio
import hmac
import json
import logging
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from services.panel.deps import db, user
from shared import alerts
from shared.config import env

log = logging.getLogger("panel.market")
router = APIRouter(prefix="/api/market")
STALE = timedelta(minutes=45)   # снимков выдачи нет дольше — парсер встал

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
"""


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


class Status(BaseModel):
    state: str = Field(pattern="^(ok|blocked|error)$")
    detail: str = Field("", max_length=500)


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
    """Парсер сообщает о себе. Админам — только смена состояния (встал / снова работает), не каждый вызов."""
    prev = await d.fetchval("SELECT value FROM market.state WHERE key = 'collector'")
    await d.execute("""INSERT INTO market.state (key, value, at) VALUES ('collector', $1, now())
                       ON CONFLICT (key) DO UPDATE SET value = $1, at = now()""", s.state)
    if s.state != (prev or "ok"):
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
    Сообщаем один раз на перерыв; до первого снимка не шумим."""
    now = now or datetime.now(timezone.utc)
    last = await db.fetchval("SELECT max(at) FROM market.serp WHERE at > $1", now - timedelta(days=1))
    flag = await db.fetchval("SELECT value FROM market.state WHERE key = 'stale'")
    stale = bool(last and now - last > STALE)
    if stale and flag != "1":
        msk = last.astimezone(timezone(timedelta(hours=3)))
        await alerts.notify_admins(f"⚠️ Парсер выдачи: последний снимок {msk:%d.%m %H:%M} МСК, новых нет больше 45 мин — "
                                   "проверить VPS парсера.")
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


async def overview(d, city: str = "moskva") -> dict:
    """Всё для страницы: последний снимок каждого запроса (топ-30 с просмотрами), наши позиции за сутки / неделю /
    месяц и по часам за сутки, города, конкуренты. Позиция магазина в снимке — его лучшее место (min pos)."""
    urls, shops = list(OURS), list(OURS.values())
    snaps = await d.fetch("""
        SELECT DISTINCT ON (query) id, query, at, total, pages FROM market.serp
        WHERE city = $1 AND at > now() - interval '2 days' ORDER BY query, at DESC""", city)
    ids = [s["id"] for s in snaps]
    items = await d.fetch("""
        SELECT si.serp_id, si.pos, si.item_id, si.seller, si.seller_url, si.title, si.price, si.promoted, si.xl,
               v.total, v.today, v.at AS vat, v.closed, v.reply, v.badges, p.total AS p_total, p.at AS pat, y.total AS y_total
        FROM market.serp_items si
        LEFT JOIN LATERAL (SELECT * FROM market.views WHERE item_id = si.item_id ORDER BY at DESC LIMIT 1) v ON true
        LEFT JOIN LATERAL (SELECT total, at FROM market.views WHERE item_id = si.item_id AND at <= v.at - interval '50 minutes'
                           ORDER BY at DESC LIMIT 1) p ON true
        LEFT JOIN LATERAL (SELECT total FROM market.views WHERE item_id = si.item_id AND at <= v.at - interval '23 hours'
                           ORDER BY at DESC LIMIT 1) y ON true
        WHERE si.serp_id = ANY($1::bigint[]) AND si.pos <= $2 ORDER BY si.serp_id, si.pos""", ids, TOP)
    now = await d.fetch("""
        SELECT si.serp_id, o.shop, min(si.pos) AS pos, count(*) FILTER (WHERE si.pos <= $4) AS in_top
        FROM market.serp_items si JOIN unnest($2::text[], $3::text[]) o(url, shop) ON si.seller_url = o.url
        WHERE si.serp_id = ANY($1::bigint[]) GROUP BY 1, 2""", ids, urls, shops, TOP)
    stats = await d.fetch("""
        WITH s AS (SELECT id, query, at FROM market.serp WHERE city = $1 AND at > now() - interval '30 days'),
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
        FROM b GROUP BY 1, 2""", city, urls, shops, TOP)
    hours = await d.fetch("""
        WITH s AS (SELECT id, query, date_trunc('hour', at) AS h FROM market.serp
                   WHERE city = $1 AND at > now() - interval '24 hours'),
        b AS (SELECT s.query, s.h, o.shop,
                     (SELECT min(pos) FROM market.serp_items si WHERE si.serp_id = s.id AND si.seller_url = o.url) AS pos
              FROM s CROSS JOIN unnest($2::text[], $3::text[]) o(url, shop))
        SELECT query, h, shop, round(avg(pos))::int AS pos, count(*) AS n FROM b GROUP BY 1, 2, 3 ORDER BY 2""",
                          city, urls, shops)
    cities = await d.fetch("""
        WITH s AS (SELECT DISTINCT ON (city, query) id, city, query, at, pages FROM market.serp
                   WHERE at > now() - interval '1 day' ORDER BY city, query, at DESC)
        SELECT s.city, s.query, s.at, s.pages, o.shop,
               (SELECT min(pos) FROM market.serp_items si WHERE si.serp_id = s.id AND si.seller_url = o.url) AS pos
        FROM s CROSS JOIN unnest($1::text[], $2::text[]) o(url, shop)""", urls, shops)
    rivals = await d.fetch("""
        SELECT r.url, (SELECT row_to_json(x) FROM (SELECT score, reviews, active, done, since, at FROM market.sellers
                                                   WHERE seller_url = r.url ORDER BY at DESC LIMIT 1) x) AS card,
               (SELECT count(*) FROM market.reviews WHERE seller_url = r.url AND day = (now() AT TIME ZONE 'Europe/Moscow')::date - 1) AS rev_y,
               (SELECT count(*) FROM market.reviews WHERE seller_url = r.url
                  AND day >= (now() AT TIME ZONE 'Europe/Moscow')::date - 7) AS rev_7
        FROM unnest($1::text[]) r(url)""", urls + list(RIVALS))
    state = await d.fetchrow("SELECT value, at FROM market.state WHERE key = 'collector'")
    last = await d.fetchval("SELECT max(at) FROM market.serp")
    return {"city": city, "cities": CITY, "ours": OURS, "rivals": RIVALS, "top": TOP,
            "snaps": [dict(s) for s in snaps], "items": [_item(i) for i in items], "now": [dict(x) for x in now],
            "stats": [dict(s) for s in stats],
            "hours": [dict(x) for x in hours], "by_city": [dict(x) for x in cities],
            "sellers": [{"url": r["url"], "card": json.loads(r["card"]) if r["card"] else None, "rev_y": r["rev_y"],
                         "rev_7": r["rev_7"]} for r in rivals],
            "state": dict(state) if state else None, "last": last}


def _item(r) -> dict:
    x = dict(r)
    hours = (x["vat"] - x["pat"]).total_seconds() / 3600 if x["vat"] and x["pat"] else None
    x["per_hour"] = round((x["total"] - x["p_total"]) / hours, 1) if hours and x["total"] is not None and x["p_total"] is not None else None
    x["day"] = x["total"] - x["y_total"] if x["total"] is not None and x["y_total"] is not None else None
    for k in ("p_total", "pat", "y_total"):
        x.pop(k)
    return x


@router.get("/overview")
async def get_overview(city: str = "moskva", u=Depends(user), d=Depends(db)):
    if city not in CITY:
        raise HTTPException(400, "нет такого города")
    return await overview(d, city)
