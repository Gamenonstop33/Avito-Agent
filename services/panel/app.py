"""Кабинет Макса (01.12, Леонид: «сервис, в котором у Макса будет аналитика полная по заработку, расходам, дашборды…
+ сервис просмотра почты, где по номеру он может быстро ящик найти и зайти посмотреть все сообщения»).
Вход — логин и пароль (services/panel/users.py), оба магазина Макса. Этап 1 — вход и почта резервных адресов учёток.

    uvicorn services.panel.app:app --host 0.0.0.0 --port 8000"""
import asyncio
import hashlib
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from services.mailin.main import DOMAIN, SCHEMA as MAIL_SCHEMA
from services.panel import (accounts, adedit, ads, ai, analytics, auth, bidder, bids, cards, market, market_rounds, mirror, ps, psdb,
                            replacements)
from services.panel.deps import any_user, db, user
from shared.db import connect

STATIC = Path(__file__).parent / "static"
# прочитано ли письмо — только для кабинета (mailin эту колонку не трогает)
SCHEMA = (auth.SCHEMA + MAIL_SCHEMA + "ALTER TABLE mail.inbox ADD COLUMN IF NOT EXISTS seen_at timestamptz;\n"
          + analytics.SCHEMA + bids.SCHEMA + bidder.SCHEMA + ai.SCHEMA + market.SCHEMA + ps.SCHEMA + cards.SCHEMA
          + psdb.SCHEMA + psdb.AI_SCHEMA)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
throttle = auth.Throttle()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = await connect(SCHEMA)
    # фоном: расходы и статистика Avito (первый раз — за год), сводка ИИ за вчера в 8:00 МСК
    tasks = [asyncio.create_task(analytics.sync_loop(app.state.db)), asyncio.create_task(ai.summary_loop(app.state.db)),
             asyncio.create_task(analytics.balance_loop(app.state.db))]
    # статистика каждого объявления по дням (02.12): свежие дни каждые 3 ч, история за год — фоном
    tasks += [asyncio.create_task(analytics.items_loop(app.state.db, shop, prefix))
              for shop, _, _, prefix in analytics.SHOPS]
    # ставки объявлений (только чтение): текущие — каждые 30 мин, рекомендованные Avito — раз в сутки
    tasks += [asyncio.create_task(bids.bids_loop(app.state.db, shop, prefix)) for shop, _, _, prefix in analytics.SHOPS]
    # биддер: по умолчанию режим 'off' — ничего не делает (bidder.py)
    tasks.append(asyncio.create_task(bidder.bidder_loop(app.state.db)))
    tasks.append(asyncio.create_task(market_rounds.dispatch_loop(app.state.db)))
    # копия кабинета «только просмотр» в бакете Яндекса: без MIRROR_* в .env — ничего не делает (mirror.py)
    tasks.append(asyncio.create_task(mirror.mirror_loop(app.state.db)))
    # выдача Avito со своего парсера на VPS (08.12): снимков нет 45 мин — админам (market.py)
    tasks.append(asyncio.create_task(market.stale_loop(app.state.db)))
    # вкладка «Карточки» (24.12): тексты и фото новых объявлений, выкладка фида, ставки новых (cards.py)
    tasks += [asyncio.create_task(cards.gen_loop(app.state.db)), asyncio.create_task(cards.work_loop(app.state.db))]
    yield
    for t in tasks:
        t.cancel()
    await app.state.db.close()


app = FastAPI(title="panel", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class Login(BaseModel):
    login: str
    password: str


@app.post("/api/login")
async def login(body: Login, request: Request, response: Response):
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "").split(",")[0].strip()
    if throttle.blocked(ip):
        raise HTTPException(429, "Слишком много попыток. Подождите 15 минут.")
    row = await request.app.state.db.fetchrow("SELECT id, pw FROM panel.users WHERE login=$1", body.login.strip())
    if not row or not auth.check_password(body.password, row["pw"]):
        throttle.fail(ip)
        raise HTTPException(401, "Неверный логин или пароль")
    token = await auth.new_session(request.app.state.db, row["id"])
    response.set_cookie(auth.COOKIE, token, max_age=int(auth.TTL.total_seconds()), httponly=True, samesite="lax",
                        secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https")
    return {"ok": True}


class NewPassword(BaseModel):
    old: str
    new: str


@app.post("/api/password")
async def password(body: NewPassword, request: Request, u=Depends(any_user)):
    d = request.app.state.db
    row = await d.fetchrow("SELECT id, pw FROM panel.users WHERE login=$1", u["login"])
    if not auth.check_password(body.old, row["pw"]):
        raise HTTPException(400, "Текущий пароль неверный")
    if len(body.new) < auth.MIN_LEN:
        raise HTTPException(400, f"Новый пароль — не меньше {auth.MIN_LEN} символов")
    if body.new == body.old:
        raise HTTPException(400, "Новый пароль совпадает со старым")
    await d.execute("UPDATE panel.users SET pw=$2, must_change=false WHERE id=$1", row["id"], auth.hash_password(body.new))
    # другие входы с этим паролем сбрасываются, текущий остаётся
    await d.execute("DELETE FROM panel.sessions WHERE user_id=$1 AND id<>$2", row["id"],
                    auth.token_id(request.cookies.get(auth.COOKIE)))
    return {"ok": True}


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    token = request.cookies.get(auth.COOKIE)
    if token:
        await request.app.state.db.execute("DELETE FROM panel.sessions WHERE id=$1", auth.token_id(token))
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


@app.get("/api/me")
async def me(u=Depends(any_user)):
    return {"login": u["login"], "name": u["name"] or u["login"], "mail_domain": DOMAIN, "must_change": u["must_change"]}


# ---------- почта резервных адресов учёток ----------

@app.get("/api/mail/boxes")
async def boxes(q: str = "", u=Depends(user), d=Depends(db)):
    """Ящики: учётки с резервной почтой на нашем домене или с письмами; поиск — номер, логин, адрес."""
    q = q.strip().lower()
    rows = await d.fetch(
        """SELECT a.id, coalesce(a.login, a.email) AS login, a.recovery_email, a.status, a.product,
                  m.n, m.unseen, m.last_at, m.last_code, m.last_subject
             FROM sales.accounts a
             LEFT JOIN LATERAL (
                 SELECT count(*) AS n, count(*) FILTER (WHERE i.seen_at IS NULL) AS unseen, max(i.received_at) AS last_at,
                        (array_agg(i.code ORDER BY i.received_at DESC) FILTER (WHERE i.code IS NOT NULL))[1] AS last_code,
                        (array_agg(i.subject ORDER BY i.received_at DESC))[1] AS last_subject
                   FROM mail.inbox i WHERE i.stock_id = a.id) m ON true
            WHERE (lower(a.recovery_email) LIKE '%@' || $1 OR m.n > 0)
              AND ($2 = '' OR a.id::text = $2 OR a.id::text LIKE $2 || '%' OR lower(coalesce(a.login, '')) LIKE '%' || $2 || '%'
                   OR lower(coalesce(a.email, '')) LIKE '%' || $2 || '%' OR lower(coalesce(a.recovery_email, '')) LIKE '%' || $2 || '%')
            ORDER BY (a.id::text = $2) DESC, m.last_at DESC NULLS LAST, a.id DESC
            LIMIT 200""", DOMAIN, q)
    orphan = await d.fetchrow("SELECT count(*) AS n, count(*) FILTER (WHERE seen_at IS NULL) AS unseen, "
                              "max(received_at) AS last_at FROM mail.inbox WHERE stock_id IS NULL")
    return {"boxes": [dict(r) for r in rows], "orphan": dict(orphan)}


@app.get("/api/mail/boxes/{box}")
async def box(box: str, u=Depends(user), d=Depends(db)):
    """Письма ящика: номер учётки или «none» — письма, для которых учётка не нашлась."""
    if box == "none":
        acc, where, args = None, "stock_id IS NULL", []
    else:
        if not box.isdigit():
            raise HTTPException(404, "нет такого ящика")
        acc = await d.fetchrow("SELECT id, coalesce(login, email) AS login, recovery_email, status, product, months, expires_at, "
                               "slot1_client, slot2_client, slot3_client FROM sales.accounts WHERE id=$1", int(box))
        if not acc:
            raise HTTPException(404, "нет такой учётки")
        where, args = "stock_id = $1", [int(box)]
    rows = await d.fetch(f"SELECT id, received_at, rcpt, mail_from, subject, code, left(body, 160) AS snippet, "
                         f"seen_at IS NOT NULL AS seen, sent_chat, note FROM mail.inbox WHERE {where} "
                         f"ORDER BY received_at DESC LIMIT 500", *args)
    return {"account": acc and dict(acc), "messages": [dict(r) for r in rows]}


@app.get("/api/mail/messages/{mid}")
async def message(mid: int, u=Depends(user), d=Depends(db)):
    row = await d.fetchrow("SELECT id, received_at, rcpt, mail_from, subject, code, body, stock_id, sent_ns, sent_chat, "
                           "sent_at, note FROM mail.inbox WHERE id=$1", mid)
    if not row:
        raise HTTPException(404, "нет такого письма")
    await d.execute("UPDATE mail.inbox SET seen_at = coalesce(seen_at, now()) WHERE id=$1", mid)
    return dict(row)


app.include_router(accounts.router)
app.include_router(analytics.router)
app.include_router(ads.router)
app.include_router(ai.router)
app.include_router(bidder.router)
app.include_router(adedit.router)        # /api/cards/ads — правка действующих объявлений
app.include_router(cards.router)
app.include_router(market.router)
app.include_router(mirror.router)
app.include_router(ps.router)
app.include_router(replacements.router)


# ---------- страница ----------

def asset_version() -> str:
    """Отпечаток статики: меняется с любой правкой файла — ссылки на скрипты и стили новые, браузер берёт свежие
    (02.12: после выкладки у Леонида не было вкладки «Биддер» — браузер держал старый ads.js из кэша)."""
    h = hashlib.sha1()
    for f in sorted(STATIC.iterdir()):
        if f.is_file():
            h.update(f.name.encode() + f.read_bytes())
    return h.hexdigest()[:10]


def versioned(html: str, ver: str) -> str:
    return re.sub(r'(src|href)="(/static/[^"?]+)"', rf'\1="\2?v={ver}"', html)


INDEX = versioned((STATIC / "index.html").read_text(encoding="utf-8"), asset_version())


@app.get("/")
async def index():
    return HTMLResponse(INDEX, headers={"Cache-Control": "no-cache"})


class Static(StaticFiles):
    """Статика — с проверкой у сервера (ETag → 304), а не из кэша вслепую."""
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        r.headers["Cache-Control"] = "no-cache"
        return r


app.mount("/static", Static(directory=STATIC), name="static")
