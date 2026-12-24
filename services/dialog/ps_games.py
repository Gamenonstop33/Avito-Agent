"""Каталог игр PS Plus для бота PS (24.12, Леонид: «посмотри ещё, где актуальный список игр из подписки узнавать, чтобы
отвечать на вопросы»): официальная страница Sony для Украины — учётки наши украинские, каталог региона тот же.
На странице — каталог игр Extra и Deluxe списком A–Z (ссылки на store.playstation.com); классика Deluxe и игры месяца
Essential сюда не входят. Обновляет основная копия бота раз в сутки (worker), вручную: python -m services.dialog.ps_games
"""
import asyncio
import html
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx

from services.dialog import gamepass
from shared.db import connect

URL = "https://www.playstation.com/ru-ua/ps-plus/games/"
MIN_GAMES = 150    # меньше — страница сломалась или поменялась, прежний список не трогаем
EVERY = timedelta(hours=20)
LINK = re.compile(r'<a\s[^>]*?href="(?P<url>[^"]*)"[^>]*?module-name="PS Plus Games List"[^>]*?'
                  r'data-dtm-label="(?P<title>[^"]+)"', re.S)

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS ps;
CREATE TABLE IF NOT EXISTS ps.games (
    title      text PRIMARY KEY,
    url        text,
    first_seen timestamptz NOT NULL DEFAULT now(),   -- появилась в каталоге (по нашим обновлениям)
    updated_at timestamptz NOT NULL DEFAULT now()
);
"""
log = logging.getLogger("ps_games")


def parse(page: str) -> list[dict]:
    seen, out = set(), []
    for m in LINK.finditer(page):
        title = re.sub(r"\s+", " ", html.unescape(m["title"])).strip()
        if title and title.lower() not in seen:
            seen.add(title.lower())
            out.append({"title": title, "url": html.unescape(m["url"])})
    return out


async def fetch(http: httpx.AsyncClient) -> list[dict]:
    r = await http.get(URL, headers={"User-Agent": gamepass.UA, "Accept-Language": "ru-RU,ru;q=0.9"},
                       follow_redirects=True)
    r.raise_for_status()
    return parse(r.text)


async def refresh(db) -> int:
    async with httpx.AsyncClient(timeout=30) as http:
        games = await fetch(http)
    if len(games) < MIN_GAMES:
        raise RuntimeError(f"каталог PS Plus: всего {len(games)} игр — похоже на сбой, список не меняю")
    async with db.acquire() as con, con.transaction():
        await con.executemany("INSERT INTO ps.games (title, url) VALUES ($1,$2) ON CONFLICT (title) DO UPDATE "
                              "SET url=EXCLUDED.url, updated_at=now()", [(g["title"], g["url"]) for g in games])
        await con.execute("DELETE FROM ps.games WHERE NOT (title = ANY($1::text[]))", [g["title"] for g in games])
    return len(games)


async def refresh_if_old(db) -> None:
    """Из цикла бота: список старше EVERY (или пуст) — обновить; сбой — в лог, бот отвечает по прежнему списку."""
    try:
        last = await db.fetchval("SELECT max(updated_at) FROM ps.games")
        if last and datetime.now(timezone.utc) - last < EVERY:
            return
        log.info("каталог PS Plus обновлён: %d игр", await refresh(db))
    except Exception:
        log.exception("каталог PS Plus не обновился")


async def load(db) -> tuple[list[str], datetime | None]:
    rows = await db.fetch("SELECT title, updated_at FROM ps.games ORDER BY lower(title)")
    return [r["title"] for r in rows], max((r["updated_at"] for r in rows), default=None)


def find(titles: list[str], text: str, limit: int = 5) -> list[str]:
    """Игры каталога, похожие на слова клиента (как поиск Game Pass: все слова запроса, опечатки, звучание)."""
    games = [{"title_en": t, "title_ru": t} for t in titles]
    hits = gamepass.find(games, text, limit=limit) + gamepass.sound_alike(games, text, limit=limit, strict=True)
    return list(dict.fromkeys(g["title_en"] for g in hits))[:limit]


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    db = await connect(SCHEMA)
    log.info("каталог PS Plus обновлён: %d игр", await refresh(db))
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
