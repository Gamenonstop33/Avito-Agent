"""Копия кабинета «только просмотр» в бакете Яндекса (03.12, Леонид: «чтобы можно было в панель заходить при белых списках…
у меня есть бакет, с белыми списками всё работает»). Мобильный оператор при белых списках не пускает на наш сервер и на
API Gateway, а на сайты в Object Storage — пускает. Кабинету нужна база, поэтому раз в EVERY сервер кладёт в бакет готовые
ответы тех же запросов, что делает страница, и саму страницу (static/*, данные — через static/mirror.js).

Что попадает: дашборд, реклама, биддер (настройки и решения), сводка ИИ. НЕ попадают учётки, почта, расходы вручную, вход.
Бакет открыт всем, поэтому данные — одним файлом data.bin: gzip → AES-256-GCM. Ключ — в ссылке после «#» (на сервер Яндекса
браузер эту часть не отправляет) и в .env; в бакете его нет. Ссылку даёт кабинет после входа (значок телефона).
Утекла ссылка — поменять MIRROR_KEY в .env и перезапустить кабинет: старая перестанет читать новые данные.

.env: MIRROR_BUCKET, MIRROR_KEY_ID, MIRROR_SECRET (статический ключ сервисного аккаунта с записью только в этот бакет),
MIRROR_KEY (32 байта, base64url). Чего-то нет — копия выключена."""
import asyncio
import base64
import gzip
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder

from services.panel import ads, ai, analytics, bidder
from services.panel.analytics import MSK, SHOPS
from services.panel.deps import user
from shared.config import env

log = logging.getLogger("panel.mirror")
router = APIRouter(prefix="/api")
EVERY = 15 * 60
STATIC = Path(__file__).parent / "static"
HOST = "storage.yandexcloud.net"
FILES = ("app.css", "mirror.js", "charts.js", "dash.js", "accounts.js", "ads.js", "costs.js", "replacements.js", "serp.js", "ai.js", "ps.js", "cards.js", "app.js")
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'none'")


def settings() -> dict | None:
    s = {k: env(f"MIRROR_{k}") for k in ("BUCKET", "KEY_ID", "SECRET", "KEY")}
    if not all(s.values()):
        return None
    if len(raw_key(s["KEY"])) != 32:
        log.error("MIRROR_KEY — не 32 байта: копия кабинета выключена")
        return None
    return s


def raw_key(k: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(k + "=" * (-len(k) % 4))
    except ValueError:
        return b""


# ---------- что кладём ----------

def ranges(t: date) -> list[tuple[str, str]]:
    """Периоды кнопок кабинета — как rangeDates в static/dash.js."""
    prev_end = t.replace(day=1) - timedelta(days=1)
    out = [(t - timedelta(days=n - 1), t) for n in (7, 30, 90, 365)]
    out += [(t.replace(day=1), t), (prev_end.replace(day=1), prev_end)]
    return [(a.isoformat(), b.isoformat()) for a, b in out]


def key(path: str, **params) -> str:
    """Имя ответа: путь и непустые параметры по алфавиту — так же собирает static/mirror.js."""
    q = "&".join(f"{k}={params[k]}" for k in sorted(params) if params[k] not in ("", None))
    return f"{path}?{q}" if q else path


def requests(d, today: date) -> dict:
    """Имя ответа → вызов обработчика кабинета. Только эти: новое в кабинете само в бакет не попадёт."""
    out = {"/api/ai/summary": lambda: ai.summaries(u=None, d=d)}
    for s in ["", *(x[0] for x in SHOPS)]:
        t = today.isoformat()                        # «Сегодня» — только на дашборде
        for a, b in [(t, t), *ranges(today)]:
            for ln in ("", *analytics.LINES):       # подписки и игры раздельно (14.12)
                out[key("/api/dash", start=a, end=b, shop=s, line=ln)] = (
                    lambda a=a, b=b, s=s, ln=ln: analytics.dash(a, b, s, None, d, ln))
        for a, b in ranges(today):
            out[key("/api/ads", start=a, end=b, shop=s)] = lambda a=a, b=b, s=s: ads.ads(a, b, s, None, d)
            out[key("/api/demand", start=a, end=b, shop=s)] = lambda a=a, b=b, s=s: ads.demand(a, b, s, None, d)
        for r in ("today", "yesterday", "7", "30"):
            out[key("/api/bidstat", range=r, shop=s)] = lambda r=r, s=s: ads.bidstat(r, s, None, d)
        out[key("/api/today", shop=s)] = lambda s=s: ads.today(s, None, d)
        out[key("/api/weekly", weeks=12, shop=s)] = lambda s=s: ads.weekly(12, s, None, d)
        out[key("/api/bidder", shop=s)] = lambda s=s: bidder.preview(s, None, d)
    return out


async def snapshot(d) -> dict:
    now = datetime.now(MSK)
    answers = {}
    for k, call in requests(d, now.date()).items():
        answers[k] = jsonable_encoder(await call())
        await asyncio.sleep(0)                      # кабинет тем временем отвечает людям
    return {"at": now.isoformat(), "today": now.date().isoformat(), "answers": answers}


def seal(data: dict, k: bytes) -> bytes:
    """JSON → gzip → AES-256-GCM: 12 байт случайного номера и шифротекст с подписью."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return nonce + AESGCM(k).encrypt(nonce, gzip.compress(json.dumps(data, ensure_ascii=False).encode(), 6), None)


def page() -> bytes:
    """index.html кабинета для бакета: без форм входа, относительные пути, mirror.js — первым."""
    s = (STATIC / "index.html").read_text(encoding="utf-8")
    s = re.sub(r'<div id="login".*?(?=<div id="app")', '<div id="login" hidden><input></div>\n'
               '<div id="pw" hidden><form id="pw-form"></form><button id="pw-cancel"></button></div>\n'
               '<form id="login-form" hidden></form>\n', s, count=1, flags=re.S)
    s = s.replace('<meta charset="utf-8">', f'<meta charset="utf-8">\n<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
                  '<meta name="referrer" content="no-referrer">', 1)
    s = s.replace('<script src="/static/charts.js">', '<script src="mirror.js"></script>\n<script src="/static/charts.js">', 1)
    return s.replace('"/static/', '"').encode()


# ---------- запись в бакет (S3, подпись AWS V4) ----------

def signed(s: dict, name: str, body: bytes, headers: dict, now: datetime) -> dict:
    day, stamp, sha = now.strftime("%Y%m%d"), now.strftime("%Y%m%dT%H%M%SZ"), hashlib.sha256(body).hexdigest()
    h = {"host": HOST, "x-amz-content-sha256": sha, "x-amz-date": stamp, **{k.lower(): v for k, v in headers.items()}}
    names = ";".join(sorted(h))
    canon = "\n".join(["PUT", f"/{s['BUCKET']}/{name}", "", *(f"{k}:{h[k]}" for k in sorted(h)), "", names, sha])
    scope = f"{day}/ru-central1/s3/aws4_request"
    k = b"AWS4" + s["SECRET"].encode()
    for part in (day, "ru-central1", "s3", "aws4_request"):
        k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sign = hmac.new(k, "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canon.encode()).hexdigest()]).encode(),
                    hashlib.sha256).hexdigest()
    h["authorization"] = f"AWS4-HMAC-SHA256 Credential={s['KEY_ID']}/{scope}, SignedHeaders={names}, Signature={sign}"
    return h


async def put(http: httpx.AsyncClient, s: dict, name: str, body: bytes, ctype: str) -> None:
    h = signed(s, name, body, {"content-type": ctype, "cache-control": "no-cache"}, datetime.now(timezone.utc))
    r = await http.put(f"https://{HOST}/{s['BUCKET']}/{name}", content=body, headers=h)
    if r.status_code != 200:
        raise RuntimeError(f"бакет не принял {name}: {r.status_code} {r.text[:200]}")


async def mirror_loop(d) -> None:
    s = settings()
    if not s:
        return
    page_sent = False
    async with httpx.AsyncClient(timeout=60) as http:
        while True:
            t0 = time.monotonic()
            try:
                if not page_sent:
                    for f in FILES:
                        await put(http, s, f, (STATIC / f).read_bytes(), (mimetypes.guess_type(f)[0] or "text/plain") + "; charset=utf-8")
                    await put(http, s, "index.html", page(), "text/html; charset=utf-8")
                    page_sent = True
                body = await asyncio.to_thread(seal, await snapshot(d), raw_key(s["KEY"]))
                await put(http, s, "data.bin", body, "application/octet-stream")
                log.info("копия кабинета в бакете: %s КБ за %.0f с", len(body) // 1024, time.monotonic() - t0)
            except Exception as e:
                log.warning("копия кабинета не обновилась: %s %s", type(e).__name__, e)
            await asyncio.sleep(max(60.0, EVERY - (time.monotonic() - t0)))


@router.get("/mirror")
async def link(u=Depends(user)):
    """Ссылка на копию для телефона — вместе с ключом, поэтому только после входа."""
    s = settings()
    if not s:
        raise HTTPException(404, "Копия для телефона не настроена")
    return {"url": f"https://{s['BUCKET']}.website.yandexcloud.net/#k={s['KEY']}"}
