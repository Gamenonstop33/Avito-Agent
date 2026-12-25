"""Правка действующих объявлений из кабинета (24.12, Леонид: название, цена, описание, фото, ставка — «да, это все»;
правки Макса прямо на сайте Avito — «похуй на его правки, заново через панель сделает»).

Как уходит в Avito:
- цена — сразу, через API (POST /core/v1/items/{id}/update_price); Avito не принял — едет с фидом;
- название, описание, фото — с фидом автозагрузки, тем же путём, что новые карточки (cards.publish): не чаще раза в час,
  весь фид магазина, закрытые не воскрешаем, выпадает больше max_drop — стоп;
- ставка — сразу (bidder.set_bid) и становится рабочей ставкой биддера (panel.bidder_working), чтобы он не вернул прежнюю.
Объявления, выложенные руками на сайте (их нет в фиде), — только цена и ставка: описание и фото Avito через API не отдаёт.
Наши новые карточки правятся в самих карточках (cards.items), иначе следующая выкладка вернёт их старый текст.
PlayStation (25.12) — тот же экран с ?plat=ps: читаем через psdb (видны только объявления PS), пишем в обычные таблицы."""
import base64
import binascii
import hashlib
import io
import json
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from services.panel import analytics, bidder, cards, psdb
from services.panel.deps import db, user

log = logging.getLogger("panel.adedit")
router = APIRouter(prefix="/api/cards/ads")
MAX_IMAGES = 10
MAX_BYTES = 15 * 1024 * 1024
TITLE_MAX = 50
DESC_MAX = 7500
NOT_IN_FEED = ("Это объявление выложено на сайте Avito вручную, его нет в автозагрузке: здесь меняются только цена и ставка. "
               "Название, описание и фото Avito через API не отдаёт и не принимает.")
OURS_PHOTOS = "Фото новой карточки меняются в её блоке выше: «Перерисовать» или «Догрузить фото»."


def key(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:16]


def _host(url: str) -> str:
    return url.split("/")[2].lower() if "//" in url else ""


def is_avito(url: str) -> bool:
    h = _host(url)
    return h == "avito.ru" or h.endswith(".avito.ru")


def thumb_url(avito_id: int, url: str) -> str:
    """Миниатюра для кабинета. Фото на avito.ru грузит сам браузер: с сервера Avito такие запросы режет (439) — не обходим.
    Яндекс-диск и бакет — через кабинет (ссылка диска — страница, а не картинка)."""
    if is_avito(url):
        return "https://" + url.split("://", 1)[1]
    return f"/api/cards/ads/{avito_id}/img/{key(url)}"


def images_of(ad: ET.Element | None) -> list[str]:
    return [] if ad is None else [i.get("url") for i in ad.findall("Images/Image") if i.get("url")]


def stored_images(v) -> list[dict] | None:
    if v is None:
        return None
    return json.loads(v) if isinstance(v, str) else v


# ---------- фид: объявление по номеру Avito ----------

_maps: dict[str, tuple[ET.Element, dict[int, ET.Element]]] = {}


async def feed_map(shop: str) -> dict[int, ET.Element]:
    """{номер Avito: строка фида}; строки без AvitoId — через autoload/v2/items/avito_ids. Фид — из кеша cards (10 мин)."""
    root = await cards.current_feed(shop)
    hit = _maps.get(shop)
    if hit and hit[0] is root:
        return hit[1]
    ads = root.findall("Ad")
    missing = [a.findtext("Id") for a in ads if not (a.findtext("AvitoId") or "").strip()]
    known: dict[str, int] = {}
    if missing:
        av = analytics._client(cards.PREFIX[shop])
        try:
            for i in range(0, len(missing), 50):
                r = await av._req("GET", "/autoload/v2/items/avito_ids", params={"query": ",".join(missing[i:i + 50])})
                known.update({x["ad_id"]: int(x["avito_id"]) for x in r.get("items") or [] if x.get("avito_id")})
        finally:
            await av.close()
    out = {}
    for a in ads:
        v = (a.findtext("AvitoId") or "").strip()
        n = int(v) if v.isdigit() else known.get(a.findtext("Id") or "")
        if n:
            out[n] = a
    _maps[shop] = (root, out)
    return out


async def next_upload(d, shop: str) -> str:
    last = await d.fetchrow("SELECT status, at FROM cards.uploads WHERE shop=$1 ORDER BY id DESC LIMIT 1", shop)
    if last and last["status"] == "sent":
        return "после текущей выгрузки — Avito её ещё обрабатывает"
    now = datetime.now(timezone.utc)
    at = max(now, last["at"] + timedelta(minutes=62)) if last else now
    return f"около {(at + timedelta(minutes=2)).astimezone(cards.MSK):%H:%M} МСК"


# ---------- для cards.publish ----------

async def feed_edits(d, eds, http, s: dict, folder: str) -> dict[str, dict]:
    """Ожидающие правки → {Id в фиде: {title, description, price, images: [url]}}; свои фото — в бакет рядом с фидом."""
    out = {}
    for e in eds:
        ims = None
        if e["images"] is not None:
            ims = []
            for x in stored_images(e["images"]):
                if x.get("url"):
                    ims.append(x["url"])
                    continue
                p = await d.fetchrow("SELECT * FROM cards.edit_photos WHERE id=$1", int(x["photo"]))
                if not p:
                    continue
                if not p["url"]:
                    body = (cards.ROOT / p["path"]).read_bytes()
                    name = f"{folder}/e{p['id']}-{hashlib.sha1(body).hexdigest()[:10]}.jpg"
                    await cards.mirror.put(http, s, name, body, "image/jpeg")
                    url = f"https://{cards.HOST}/{s['BUCKET']}/{name}"
                    await d.execute("UPDATE cards.edit_photos SET url=$2 WHERE id=$1", p["id"], url)
                    ims.append(url)
                else:
                    ims.append(p["url"])
        out[e["ad_key"]] = {"title": e["title"], "description": e["description"], "price": e["price"], "images": ims or None}
    return out


# ---------- API ----------

class ImgIn(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    photo: int | None = None


class EditIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=20000)
    price: int | None = Field(default=None, ge=1, le=1_000_000)
    images: list[ImgIn] | None = None


class BidIn(BaseModel):
    bid: float = Field(gt=0, le=10_000)


class PhotoIn(BaseModel):
    shop: str
    data: str = Field(max_length=MAX_BYTES * 4 // 3 + 200)


def _rw(d):
    """Разделы PS: проверка «это объявление PS» уже прошла через psdb (виды psv только читаются) — запись в обычные таблицы."""
    return d.raw if psdb.is_ps(d) else d


async def _ad(d, avito_id: int):
    row = await d.fetchrow("SELECT * FROM panel.avito_ads WHERE item_id=$1", avito_id)
    if not row or row["shop"] not in cards.PREFIX:
        raise HTTPException(404, "нет такого объявления")
    try:
        ad = (await feed_map(row["shop"])).get(avito_id)
    except Exception as e:
        raise HTTPException(502, f"не прочитал фид автозагрузки: {str(e)[:200]}")
    card = await d.fetchrow("SELECT * FROM cards.items WHERE avito_id=$1 AND status IN ('live', 'publishing') "
                            "ORDER BY id DESC LIMIT 1", avito_id)
    return row, ad, card


async def _card_images(d, card) -> list[str]:
    return [p["url"] for p in await d.fetch("SELECT url FROM cards.photos WHERE item_id=$1 AND url IS NOT NULL ORDER BY n",
                                            card["id"])]


async def _last_edit(d, avito_id: int):
    return await d.fetchrow("SELECT * FROM cards.edits WHERE avito_id=$1 AND (status IN ('pending', 'sent') OR "
                            "coalesce(done_at, updated_at) > now() - interval '3 days') ORDER BY id DESC LIMIT 1", avito_id)


def _edit_out(e) -> dict | None:
    if not e:
        return None
    return {"status": e["status"], "error": e["error"], "at": e["updated_at"], "done_at": e["done_at"], "by": e["created_by"],
            "fields": [k for k in ("title", "description", "price", "images") if e[k] is not None]}


@router.get("")
async def ads(u=Depends(user), d=Depends(db)):
    feeds, errors = {}, []
    for shop in cards.PREFIX:
        try:
            feeds[shop] = await feed_map(shop)
        except Exception as e:
            feeds[shop] = None
            errors.append(f"{shop}: не прочитал фид автозагрузки — {str(e)[:200]}")
    rows = await d.fetch(
        "SELECT a.item_id, a.shop, a.title, a.price, a.url, b.mode, b.bid_penny, b.rec_penny, "
        "(SELECT coalesce(sum(x.contacts), 0) FROM panel.avito_items_daily x WHERE x.item_id = a.item_id "
        " AND x.day >= current_date - 7) AS contacts7 "
        "FROM panel.avito_ads a LEFT JOIN panel.avito_bids b ON b.item_id = a.item_id "
        "WHERE a.status = 'active' AND a.shop = ANY($1::text[]) ORDER BY a.shop, a.title", list(cards.PREFIX))
    last = {r["avito_id"]: r for r in await d.fetch(
        "SELECT DISTINCT ON (avito_id) * FROM cards.edits WHERE status IN ('pending', 'sent') OR "
        "coalesce(done_at, updated_at) > now() - interval '3 days' ORDER BY avito_id, id DESC")}
    ours = {r["avito_id"]: r["id"] for r in await d.fetch(
        "SELECT id, avito_id FROM cards.items WHERE avito_id IS NOT NULL AND status IN ('live', 'publishing')")}
    items = []
    for r in rows:
        f = feeds.get(r["shop"])
        ad = f.get(r["item_id"]) if f else None
        items.append({"avito_id": r["item_id"], "shop": r["shop"], "title": r["title"], "price": r["price"], "url": r["url"],
                      "bid": r["bid_penny"] / 100 if r["mode"] == "manual" and r["bid_penny"] is not None else None,
                      "mode": r["mode"] or "none", "rec": r["rec_penny"] / 100 if r["rec_penny"] else None,
                      "contacts7": int(r["contacts7"] or 0), "in_feed": ad is not None if f is not None else None,
                      "photos": len(images_of(ad)), "card": ours.get(r["item_id"]), "edit": _edit_out(last.get(r["item_id"]))})
    return {"items": items, "errors": errors, "next": {s: await next_upload(d, s) for s in cards.PREFIX}}


@router.get("/{avito_id:int}")
async def one(avito_id: int, u=Depends(user), d=Depends(db)):
    row, ad, card = await _ad(d, avito_id)
    e = await _last_edit(d, avito_id)
    pend = e if e and e["status"] == "pending" else None
    title = (pend and pend["title"]) or row["title"] or (ad.findtext("Title") if ad is not None else "")
    desc = (pend and pend["description"]) or (ad.findtext("Description") if ad is not None else None)
    price = (pend and pend["price"]) or row["price"]
    if card:
        title, desc, price = card["title"], card["description"], row["price"] or card["price_rub"]
        imgs = [{"url": x, "thumb": thumb_url(avito_id, x)} for x in await _card_images(d, card)]
    elif pend and pend["images"] is not None:
        imgs = [dict(x, thumb=f"/api/cards/ads/photo/{x['photo']}" if x.get("photo") else thumb_url(avito_id, x["url"]))
                for x in stored_images(pend["images"])]
    else:
        imgs = [{"url": x, "thumb": thumb_url(avito_id, x)} for x in images_of(ad)]
    b = await d.fetchrow("SELECT * FROM panel.avito_bids WHERE item_id=$1", avito_id)
    pen = lambda k: b[k] / 100 if b and b[k] is not None else None
    return {"avito_id": avito_id, "shop": row["shop"], "url": row["url"], "in_feed": ad is not None,
            "card": card["id"] if card else None, "title": title, "description": desc, "price": price, "images": imgs,
            "edit": _edit_out(e), "next": await next_upload(d, row["shop"]),
            "bid": {"mode": (b["mode"] if b else None) or "none", "bid": pen("bid_penny") if b and b["mode"] == "manual" else None,
                    "rec": pen("rec_penny"), "min": pen("min_penny"), "max": pen("max_penny")}}


async def _price_now(shop: str, avito_id: int, price: int) -> str | None:
    """Цена сразу через API; None — принято, иначе текст ошибки."""
    av = analytics._client(cards.PREFIX[shop])
    try:
        await av._req("POST", f"/core/v1/items/{avito_id}/update_price", json={"price": int(price)})
        return None
    except Exception as e:
        return str(e)[:300]
    finally:
        await av.close()


def _norm(t: str | None) -> str:
    return " ".join((t or "").split())


def _check_title(t: str) -> str:
    t = _norm(t)
    if not t or len(t) > TITLE_MAX:
        raise HTTPException(400, f"название — от 1 до {TITLE_MAX} знаков")
    return t


def _check_desc(s: str) -> str:
    s = cards.clean_html(s)
    if len(cards.plain(s)) < 20 or len(s) > DESC_MAX:
        raise HTTPException(400, f"описание — от 20 знаков текста и не длиннее {DESC_MAX} знаков с разметкой")
    return s


@router.put("/{avito_id:int}")
async def save(avito_id: int, body: EditIn, u=Depends(user), d=Depends(db)):
    row, ad, card = await _ad(d, avito_id)
    d = _rw(d)
    shop = row["shop"]
    out = {"ok": True, "price": None, "feed": [], "next": None}
    if card:
        base_imgs = await _card_images(d, card)
        if body.images is not None and [x.url for x in body.images] != base_imgs:
            raise HTTPException(409, OURS_PHOTOS)
        title = _check_title(body.title) if body.title is not None else card["title"]
        desc = _check_desc(body.description) if body.description is not None else card["description"]
        price = body.price or card["price_rub"]
        api_err = None
        if price != (row["price"] or card["price_rub"]):
            api_err = await _price_now(shop, avito_id, price)
            out["price"] = "сразу" if api_err is None else "с фидом"
            if api_err is None:
                await d.execute("UPDATE panel.avito_ads SET price=$2 WHERE item_id=$1", avito_id, price)
        text = (title, cards.clean_html(desc or "")) != (card["title"], cards.clean_html(card["description"] or ""))
        # цена карточки живёт в cards.items: следующая выкладка берёт её оттуда
        if text or price != card["price_rub"]:
            upload = text or api_err is not None
            await d.execute("UPDATE cards.items SET title=$2, description=$3, price_rub=$4, updated_at=now(), "
                            "need_upload = need_upload OR $5 WHERE id=$1", card["id"], title, desc, price, upload)
            if upload:
                out["feed"], out["next"] = ["карточка"], await next_upload(d, shop)
        await cards.note(d, u["login"], "ad_edit", avito_id, {"card": card["id"], "price": out["price"], "text": text})
        return out

    fields: dict = {}
    if ad is None:
        if body.title is not None and _norm(body.title) != _norm(row["title"]):
            raise HTTPException(409, NOT_IN_FEED)
        if body.description is not None or body.images is not None:
            raise HTTPException(409, NOT_IN_FEED)
    else:
        if body.title is not None:
            t = _check_title(body.title)
            if t != _norm(row["title"] or ad.findtext("Title")):
                fields["title"] = t
        if body.description is not None:
            s = _check_desc(body.description)
            if s != cards.clean_html(ad.findtext("Description") or ""):
                fields["description"] = s
        if body.images is not None:
            base = images_of(ad)
            pend = await d.fetchrow("SELECT images FROM cards.edits WHERE avito_id=$1 AND status='pending'", avito_id)
            allowed = set(base) | {x["url"] for x in stored_images(pend["images"]) or [] if x.get("url")} if pend else set(base)
            imgs = []
            for x in body.images:
                if x.photo is not None:
                    if not await d.fetchval("SELECT 1 FROM cards.edit_photos WHERE id=$1 AND shop=$2", x.photo, shop):
                        raise HTTPException(400, "нет такого загруженного фото")
                    imgs.append({"photo": x.photo})
                elif x.url and x.url in allowed:
                    imgs.append({"url": x.url})
                else:
                    raise HTTPException(400, "фото не из этого объявления — загрузите его кнопкой «Добавить фото»")
            if not 1 <= len(imgs) <= MAX_IMAGES:
                raise HTTPException(400, f"фото — от 1 до {MAX_IMAGES}")
            if imgs != [{"url": x} for x in base]:
                fields["images"] = imgs
    if body.price is not None and body.price != row["price"]:
        err = await _price_now(shop, avito_id, body.price)
        if err is None:
            out["price"] = "сразу"
            await d.execute("UPDATE panel.avito_ads SET price=$2 WHERE item_id=$1", avito_id, body.price)
        elif ad is not None:
            out["price"] = "с фидом"
            fields["price"] = body.price
        else:
            raise HTTPException(502, f"Avito не принял цену: {err}")
    if fields:
        await d.execute(
            "INSERT INTO cards.edits (shop, avito_id, ad_key, title, description, price, images, created_by) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8) ON CONFLICT (avito_id) WHERE status = 'pending' DO UPDATE SET "
            "title=EXCLUDED.title, description=EXCLUDED.description, price=EXCLUDED.price, images=EXCLUDED.images, "
            "created_by=EXCLUDED.created_by, error=NULL, updated_at=now()",
            shop, avito_id, ad.findtext("Id"), fields.get("title"), fields.get("description"), fields.get("price"),
            json.dumps(fields["images"]) if "images" in fields else None, u["login"])
        out["feed"], out["next"] = list(fields), await next_upload(d, shop)
    else:
        await d.execute("DELETE FROM cards.edits WHERE avito_id=$1 AND status='pending'", avito_id)
    await cards.note(d, u["login"], "ad_edit", avito_id, {"feed": list(fields), "price": out["price"]})
    return out


@router.delete("/{avito_id:int}/edit")
async def cancel(avito_id: int, u=Depends(user), d=Depends(db)):
    if not await d.fetchval("SELECT 1 FROM panel.avito_ads WHERE item_id=$1", avito_id):
        raise HTTPException(404, "нет такого объявления")
    d = _rw(d)
    n = await d.fetchval("WITH x AS (DELETE FROM cards.edits WHERE avito_id=$1 AND status='pending' RETURNING 1) "
                         "SELECT count(*) FROM x", avito_id)
    if not n:
        raise HTTPException(409, "правка уже ушла в Avito или её нет")
    await cards.note(d, u["login"], "ad_edit_cancel", avito_id)
    return {"ok": True}


@router.post("/{avito_id:int}/bid")
async def set_bid(avito_id: int, body: BidIn, u=Depends(user), d=Depends(db)):
    row = await d.fetchrow("SELECT * FROM panel.avito_ads WHERE item_id=$1", avito_id)
    if not row or row["shop"] not in cards.PREFIX:
        raise HTTPException(404, "нет такого объявления")
    d = _rw(d)
    bid = round(body.bid, 2)
    b = await d.fetchrow("SELECT * FROM panel.avito_bids WHERE item_id=$1", avito_id)
    lo, hi = (b["min_penny"], b["max_penny"]) if b else (None, None)
    if (lo and bid * 100 < lo) or (hi and bid * 100 > hi):
        raise HTTPException(400, f"Avito принимает ставку от {lo / 100:g} до {hi / 100:g} ₽" if lo and hi else
                            "Avito не примет такую ставку")
    if not hi and bid > 500:
        raise HTTPException(400, "ставка больше 500 ₽ — проверьте")
    old = b["bid_penny"] / 100 if b and b["mode"] == "manual" and b["bid_penny"] is not None else None
    av = analytics._client(cards.PREFIX[row["shop"]])
    try:
        ok = await bidder.set_bid(d, av, row["shop"], avito_id, old, bid, f"вручную в кабинете ({u['login']})")
    finally:
        await av.close()
    if not ok:
        err = await d.fetchval("SELECT error FROM panel.bidder_log WHERE item_id=$1 ORDER BY id DESC LIMIT 1", avito_id)
        raise HTTPException(502, f"Avito не принял ставку: {(err or '')[:300]}")
    # рабочая ставка биддера: от неё он ходит и к ней возвращает (bidder.market_context)
    await d.execute("INSERT INTO panel.bidder_working (shop, item_id, bid, set_at, source) VALUES ($1,$2,$3,now(),'manual') "
                    "ON CONFLICT (item_id) DO UPDATE SET bid=EXCLUDED.bid, set_at=now(), source=EXCLUDED.source",
                    row["shop"], avito_id, bid)
    await d.execute("UPDATE cards.items SET bid=$2, bid_manual=true WHERE avito_id=$1 AND status IN ('live', 'publishing')",
                    avito_id, bid)
    await cards.note(d, u["login"], "ad_bid", avito_id, {"old": old, "new": bid})
    return {"ok": True, "bid": bid}


@router.post("/photo")
async def upload(body: PhotoIn, u=Depends(user), d=Depends(db)):
    """Своё фото для объявления: JPEG до 1920 px; в бакет уходит при выкладке фида."""
    d = _rw(d)
    if body.shop not in cards.PREFIX:
        raise HTTPException(400, "нет такого магазина")
    raw = body.data.split(",", 1)[1] if body.data.startswith("data:") else body.data
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "не похоже на картинку")
    if len(data) > MAX_BYTES:
        raise HTTPException(400, "фото больше 15 МБ")
    from PIL import Image, ImageOps
    try:
        im = Image.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im).convert("RGB")
    except Exception:
        raise HTTPException(400, "не похоже на картинку")
    if min(im.size) < 300:
        raise HTTPException(400, "фото меньше 300 px по короткой стороне — Avito такое режет")
    im.thumbnail((1920, 1920))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    jpg = buf.getvalue()
    folder = cards.ROOT / "edits"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"edits/{hashlib.sha1(jpg).hexdigest()[:20]}.jpg"
    (cards.ROOT / name).write_bytes(jpg)
    pid = await d.fetchval("INSERT INTO cards.edit_photos (shop, path, created_by) VALUES ($1,$2,$3) RETURNING id",
                           body.shop, name, u["login"])
    return {"photo": pid, "thumb": f"/api/cards/ads/photo/{pid}"}


@router.get("/photo/{pid:int}")
async def photo(pid: int, u=Depends(user), d=Depends(db)):
    p = await d.fetchrow("SELECT path FROM cards.edit_photos WHERE id=$1", pid)
    f = cards.ROOT / p["path"] if p else None
    if not f or not f.exists():
        raise HTTPException(404, "нет фото")
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


async def _download(url: str) -> bytes:
    if is_avito(url):
        raise ValueError("фото на avito.ru с сервера не качаем")
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as http:
        src = url
        if _host(url).endswith("disk.yandex.ru"):
            r = await http.get("https://cloud-api.yandex.net/v1/disk/public/resources/download", params={"public_key": url})
            r.raise_for_status()
            src = r.json()["href"]
        r = await http.get(src)
        r.raise_for_status()
        if len(r.content) > MAX_BYTES:
            raise ValueError("слишком большое")
        return r.content


@router.get("/{avito_id:int}/img/{k}")
async def thumb(avito_id: int, k: str, u=Depends(user), d=Depends(db)):
    """Миниатюра фото объявления. Качаем только адреса, которые есть в фиде этого объявления (или в его карточке)."""
    row, ad, card = await _ad(d, avito_id)
    urls = images_of(ad) + (await _card_images(d, card) if card else [])
    pend = await d.fetchrow("SELECT images FROM cards.edits WHERE avito_id=$1 AND status='pending'", avito_id)
    if pend:
        urls += [x["url"] for x in stored_images(pend["images"]) or [] if x.get("url")]
    url = next((x for x in urls if key(x) == k and not is_avito(x)), None)
    if not url:
        raise HTTPException(404, "нет такого фото")
    folder = cards.ROOT / "thumbs"
    f = folder / f"{hashlib.sha1(url.encode()).hexdigest()}.jpg"
    if not f.exists():
        try:
            raw = await _download(url)
            from PIL import Image, ImageOps
            im = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
            im.thumbnail((480, 480))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=82)
        except Exception as e:
            log.info("миниатюра %s: %s", avito_id, str(e)[:200])
            raise HTTPException(404, "фото не скачалось")
        folder.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(buf.getvalue())
        tmp.replace(f)
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
