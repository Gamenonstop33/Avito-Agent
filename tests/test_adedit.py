"""Правка действующих объявлений из кабинета (24.12, adedit.py): правки в фиде и сквозной прогон на настоящей базе —
только если задан CARDS_TEST_DATABASE_URL (пустая тестовая база; Avito и бакет — заглушки, наружу ничего не уходит)."""
import base64
import io
import json
import os
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager

import pytest

from services.panel import adedit, cards
from tests.test_cards import PSV

FEED = """<?xml version='1.0' encoding='utf-8'?>
<Ads formatVersion="3" target="Avito.ru">
  <Ad><Id>A</Id><ListingFee>Package</ListingFee><AvitoId>1001</AvitoId><Title>Подписка xbox game pass ultimate</Title>
    <Description>&lt;p&gt;Старое описание объявления A&lt;/p&gt;</Description><Category>Игры, приставки и программы</Category>
    <Price>990</Price><Images><Image url="https://x/a1.jpg" /><Image url="https://x/a2.jpg" /></Images></Ad>
  <Ad><Id>B</Id><ListingFee>Package</ListingFee><AvitoId>1002</AvitoId><Title>Закрытое</Title><Price>500</Price><Images /></Ad>
  <Ad><Id>GNS-CARD-X</Id><ListingFee>Package</ListingFee><AvitoId>1004</AvitoId><Title>Наша карточка</Title><Price>4390</Price>
    <Description>&lt;p&gt;текст карточки&lt;/p&gt;</Description><Images><Image url="https://x/c1.jpg" /></Images></Ad>
</Ads>"""


def test_build_feed_edits():
    active = {1001: {"title": "Подписка xbox game pass ultimate", "price": 990}, 1004: {"title": "Наша карточка", "price": 4390}}
    edits = {"A": {"title": "Новое название", "description": "<p>новое</p>", "price": None, "images": ["https://x/a2.jpg", "https://b/e1.jpg"]},
             "B": {"title": "закрытое не воскрешаем", "description": None, "price": 100, "images": None}}
    xml, st = cards.build_feed(FEED.encode(), active, {}, set(), {}, [], edits)
    ads = {a.findtext("Id"): a for a in ET.fromstring(xml).findall("Ad")}
    assert list(ads) == ["A", "GNS-CARD-X"] and st["dropped"] == ["B"]
    a = ads["A"]
    assert (a.findtext("Title"), a.findtext("Description"), a.findtext("Price")) == ("Новое название", "<p>новое</p>", "990")
    assert [i.get("url") for i in a.findall("Images/Image")] == ["https://x/a2.jpg", "https://b/e1.jpg"]
    assert {("A", "Title"), ("A", "Description"), ("A", "Images")} <= set(st["changed"])
    # без правок — как было
    xml2, st2 = cards.build_feed(FEED.encode(), active, {}, set(), {}, [])
    assert "Новое название" not in xml2.decode() and not st2["changed"]


def test_thumb_url():
    assert adedit.thumb_url(7, "http://avito.ru/autoload/1/items-to-feed/images?imageSlug=/image/1/1.x") == \
        "https://avito.ru/autoload/1/items-to-feed/images?imageSlug=/image/1/1.x"
    assert adedit.thumb_url(7, "https://disk.yandex.ru/i/abc") == f"/api/cards/ads/7/img/{adedit.key('https://disk.yandex.ru/i/abc')}"
    assert adedit.is_avito("https://www.avito.ru/x") and not adedit.is_avito("https://notavito.ru/x")


DB_URL = os.environ.get("CARDS_TEST_DATABASE_URL")
STUBS = """
DROP SCHEMA IF EXISTS cards, psv CASCADE;
CREATE SCHEMA IF NOT EXISTS panel;
DROP TABLE IF EXISTS panel.avito_ads, panel.avito_items_daily, panel.avito_bids, panel.sales, panel.bidder_working, panel.bidder_log;
CREATE TABLE panel.avito_ads (item_id bigint PRIMARY KEY, shop text, title text, price int, status text, url text);
CREATE TABLE panel.avito_items_daily (shop text, day date, item_id bigint, views int, contacts int, spend_kop bigint);
CREATE TABLE panel.avito_bids (item_id bigint PRIMARY KEY, shop text, mode text, bid_penny int, rec_penny int, min_penny int,
    max_penny int);
CREATE TABLE panel.sales (item_id bigint, paid_at timestamptz);
CREATE TABLE panel.bidder_working (shop text, item_id bigint PRIMARY KEY, bid numeric, set_at timestamptz, source text);
CREATE TABLE panel.bidder_log (id bigserial PRIMARY KEY, item_id bigint, error text);
INSERT INTO panel.avito_ads VALUES (1001, 'GameNonStop', 'Подписка xbox game pass ultimate', 990, 'active', 'https://avito/1001'),
    (1004, 'GameNonStop', 'Наша карточка', 4390, 'active', 'https://avito/1004'),
    (1005, 'GameNonStop', 'Выложено руками на сайте', 1500, 'active', 'https://avito/1005'),
    (1006, 'GameNonStop', 'PS Plus Deluxe PS5 12 месяцев', 2890, 'active', 'https://avito/1006');
INSERT INTO panel.avito_bids VALUES (1001, 'GameNonStop', 'manual', 600, 700, 300, 5000);
INSERT INTO panel.avito_items_daily VALUES ('GameNonStop', current_date, 1001, 50, 3, 1000);
"""


class FakeAvito:
    def __init__(self, world):
        self.w = world

    async def close(self):
        pass

    async def _req(self, method, path, **kw):
        w = self.w
        w["calls"].append((method, path))
        if path == "/autoload/v2/profile":
            return {"uploadMode": "manual", "feeds_data": [{"feed_url": "https://storage.yandexcloud.net/bkt/f/GNS.xml"}]}
        if path == "/core/v1/items":
            return {"resources": [{"id": k, **v} for k, v in w["active"].items()]}
        if path == "/autoload/v4/uploads/current":
            return w["current"]
        if path == "/autoload/v1/upload":
            w["triggered"] += 1
            return {}
        if path == "/autoload/v4/uploads/current/items":
            keys = kw["params"]["query"].split(",")
            return {"items": [it for k, it in w["items"].items() if k in keys]}
        if path.endswith("/items/fees"):
            return {"fees": []}
        if path.endswith("/update_price"):
            item = int(path.split("/")[4])
            if w["price_fail"]:
                raise RuntimeError("POST update_price: 400 нельзя")
            w["active"].setdefault(item, {"title": "", "price": 0})["price"] = kw["json"]["price"]
            return {"result": {"success": True}}
        raise AssertionError(path)


def jpeg(size=(400, 300)):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", size, (90, 30, 160)).save(b, "JPEG")
    return b.getvalue()


@pytest.mark.skipif(not DB_URL, reason="нужна тестовая база: CARDS_TEST_DATABASE_URL")
def test_adedit_flow_real_db(monkeypatch, tmp_path):
    import asyncpg
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from services.panel import deps

    world = {"calls": [], "active": {1001: {"title": "Подписка xbox game pass ultimate", "price": 990},
                                     1004: {"title": "Наша карточка", "price": 4390},
                                     1005: {"title": "Выложено руками на сайте", "price": 1500},
                                     1006: {"title": "PS Plus Deluxe PS5 12 месяцев", "price": 2890}},
             "current": {"upload_id": 10, "status": "success"}, "triggered": 0, "items": {}, "price_fail": False,
             "bucket": {"f/GNS.xml": FEED.encode()}}
    bids, downloads = [], []

    async def put(http, s, name, body, ctype):
        world["bucket"][name] = body

    async def fetch(url):
        return world["bucket"][url.split("/bkt/", 1)[1]]

    async def set_bid(d, av, shop, item_id, old, new, reason, **kw):
        bids.append((item_id, old, new, reason))
        return True

    async def download(url):
        downloads.append(url)
        return jpeg((800, 600))

    monkeypatch.setattr(cards, "ROOT", tmp_path)
    monkeypatch.setattr(cards.analytics, "_client", lambda prefix: FakeAvito(world))
    monkeypatch.setattr(cards.mirror, "settings", lambda: {"BUCKET": "bkt", "KEY_ID": "k", "SECRET": "s", "KEY": "x"})
    monkeypatch.setattr(cards.mirror, "put", put)
    monkeypatch.setattr(cards, "fetch", fetch)
    monkeypatch.setattr(adedit.bidder, "set_bid", set_bid)
    monkeypatch.setattr(adedit, "_download", download)
    monkeypatch.setattr(cards, "PREFIX", {"GameNonStop": "AVITO"})
    cards._feed_cache.clear()
    adedit._maps.clear()

    @asynccontextmanager
    async def lifespan(app):
        app.state.db = await asyncpg.create_pool(DB_URL, min_size=1, max_size=3)
        async with app.state.db.acquire() as con:
            await con.execute(STUBS)
            await con.execute(PSV)
            await con.execute(cards.SCHEMA)
            await con.execute(cards.SCHEMA)
            await con.execute("INSERT INTO cards.items (shop, ad_key, product, months, price_rub, title, description, status, "
                              "avito_id) VALUES ('GameNonStop', 'GNS-CARD-X', 'console', 12, 4390, 'Наша карточка', "
                              "'<p>текст карточки</p>', 'live', 1004)")
        yield
        await app.state.db.execute("DROP SCHEMA IF EXISTS psv CASCADE")     # виды держат panel.*, другим тестам мешают
        await app.state.db.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(adedit.router)
    app.include_router(cards.router)
    app.dependency_overrides[deps.user] = lambda: {"login": "test", "must_change": False}
    with TestClient(app) as c:
        d = app.state.db
        run = lambda coro: c.portal.call(lambda: coro)
        ok = lambda r: r.json() if r.status_code == 200 else pytest.fail(f"{r.status_code} {r.text}")
        cfg = run(cards.settings(d))

        # список: в фиде / наша карточка / выложено руками
        lst = ok(c.get("/api/cards/ads"))
        items = {i["avito_id"]: i for i in lst["items"]}
        assert (items[1001]["in_feed"], items[1001]["photos"], items[1001]["bid"], items[1001]["contacts7"]) == (True, 2, 6.0, 3)
        assert items[1004]["card"] and items[1005]["in_feed"] is False and not lst["errors"]
        # PlayStation: тот же экран — только объявления PS; цена и ставка пишутся в обычные таблицы
        pl = ok(c.get("/api/cards/ads?plat=ps"))
        assert [i["avito_id"] for i in pl["items"]] == [1006] and pl["items"][0]["in_feed"] is False
        assert c.get("/api/cards/ads/1001?plat=ps").status_code == 404
        assert ok(c.get("/api/cards/ads/1006?plat=ps"))["title"] == "PS Plus Deluxe PS5 12 месяцев"
        assert c.put("/api/cards/ads/1006?plat=ps", json={"title": "PS Plus Deluxe PS5 — другое"}).status_code == 409   # не в фиде
        assert ok(c.put("/api/cards/ads/1006?plat=ps", json={"price": 2990}))["price"] == "сразу"
        assert run(d.fetchval("SELECT price FROM panel.avito_ads WHERE item_id=1006")) == 2990
        ok(c.post("/api/cards/ads/1006/bid?plat=ps", json={"bid": 8}))
        assert bids[-1][0] == 1006 and run(d.fetchval("SELECT bid FROM panel.bidder_working WHERE item_id=1006")) == 8
        assert c.post("/api/cards/ads/1001/bid?plat=ps", json={"bid": 8}).status_code == 404
        bids.clear()

        a = ok(c.get("/api/cards/ads/1001"))
        assert a["description"] == "<p>Старое описание объявления A</p>" and [x["url"] for x in a["images"]] == ["https://x/a1.jpg", "https://x/a2.jpg"]
        assert a["bid"] == {"mode": "manual", "bid": 6.0, "rec": 7.0, "min": 3.0, "max": 50.0}
        # миниатюра — только адреса из фида этого объявления
        assert c.get(a["images"][0]["thumb"]).headers["content-type"] == "image/jpeg" and downloads == ["https://x/a1.jpg"]
        c.get(a["images"][0]["thumb"])
        assert downloads == ["https://x/a1.jpg"]                                  # из кеша
        assert c.get("/api/cards/ads/1001/img/0123456789abcdef").status_code == 404

        # своё фото
        assert c.post("/api/cards/ads/photo", json={"shop": "GameNonStop", "data": "не картинка"}).status_code == 400
        small = base64.b64encode(jpeg((100, 100))).decode()
        assert c.post("/api/cards/ads/photo", json={"shop": "GameNonStop", "data": small}).status_code == 400
        p = ok(c.post("/api/cards/ads/photo", json={"shop": "GameNonStop",
                                                    "data": "data:image/jpeg;base64," + base64.b64encode(jpeg()).decode()}))
        assert c.get(p["thumb"]).content[:2] == b"\xff\xd8"

        # правка: цена сразу через API, остальное ждёт фида
        desc = "<p>" + "Новое описание с гарантией. " * 5 + "</p><script>x</script>"
        assert c.put("/api/cards/ads/1001", json={"images": [{"url": "https://evil/x.jpg"}]}).status_code == 400
        assert c.put("/api/cards/ads/1001", json={"title": "x" * 51}).status_code == 400
        r = ok(c.put("/api/cards/ads/1001", json={"title": "Game Pass Ultimate  на ваш аккаунт", "description": desc, "price": 1090,
                                                  "images": [{"photo": p["photo"]}, {"url": "https://x/a2.jpg"}]}))
        assert r["price"] == "сразу" and sorted(r["feed"]) == ["description", "images", "title"] and "МСК" in r["next"]
        assert world["active"][1001]["price"] == 1090 and run(d.fetchval("SELECT price FROM panel.avito_ads WHERE item_id=1001")) == 1090
        e = run(d.fetchrow("SELECT * FROM cards.edits WHERE avito_id=1001"))
        assert (e["status"], e["title"], e["price"], e["ad_key"]) == ("pending", "Game Pass Ultimate на ваш аккаунт", None, "A")
        assert "<script>" not in e["description"]
        a = ok(c.get("/api/cards/ads/1001"))
        assert a["title"] == "Game Pass Ultimate на ваш аккаунт" and a["images"][0]["photo"] == p["photo"] and a["edit"]["status"] == "pending"
        # вернули как в фиде — правка снимается; снова поменяли — снова ждёт
        ok(c.put("/api/cards/ads/1001", json={"title": "Подписка xbox game pass ultimate", "description": "<p>Старое описание объявления A</p>",
                                              "images": [{"url": "https://x/a1.jpg"}, {"url": "https://x/a2.jpg"}]}))
        assert run(d.fetchval("SELECT count(*) FROM cards.edits WHERE status='pending'")) == 0
        ok(c.put("/api/cards/ads/1001", json={"title": "Game Pass Ultimate на ваш аккаунт", "description": desc,
                                              "images": [{"photo": p["photo"]}, {"url": "https://x/a2.jpg"}]}))
        ok(c.delete("/api/cards/ads/1001/edit"))
        assert c.delete("/api/cards/ads/1001/edit").status_code == 409
        ok(c.put("/api/cards/ads/1001", json={"title": "Game Pass Ultimate на ваш аккаунт", "description": desc,
                                              "images": [{"photo": p["photo"]}, {"url": "https://x/a2.jpg"}]}))

        # выкладка: правка в фиде, своё фото — в бакет; закрытое B не воскрешаем
        run(cards.publish(d, "GameNonStop", cfg))
        assert world["triggered"] == 1
        ads = {x.findtext("Id"): x for x in ET.fromstring(world["bucket"]["f/GNS.xml"]).findall("Ad")}
        assert list(ads) == ["A", "GNS-CARD-X"]
        a_ = ads["A"]
        assert (a_.findtext("Title"), a_.findtext("Price")) == ("Game Pass Ultimate на ваш аккаунт", "1090")
        assert "гарантией" in a_.findtext("Description") and "<script>" not in a_.findtext("Description")
        urls = [x.get("url") for x in a_.findall("Images/Image")]
        assert urls[1] == "https://x/a2.jpg" and urls[0].startswith("https://storage.yandexcloud.net/bkt/f/e")
        assert urls[0].split("/bkt/", 1)[1] in world["bucket"]
        assert run(d.fetchval("SELECT status FROM cards.edits WHERE avito_id=1001")) == "sent"
        assert ok(c.get("/api/cards/ads/1001"))["edit"]["status"] == "sent"
        # Avito обработал: замечание сохраняем, правка применена
        world["current"] = {"upload_id": 11, "status": "processing"}
        world["items"]["A"] = {"ad_id": "A", "avito_id": 1001, "avito_status": "active", "section": {"slug": "success"},
                               "messages": [{"type": "alarm", "title": "фото маленькое"}]}
        run(cards.track(d, "GameNonStop", cfg))
        world["current"] = {"upload_id": 11, "status": "success"}
        run(cards.track(d, "GameNonStop", cfg))
        e = run(d.fetchrow("SELECT * FROM cards.edits WHERE avito_id=1001"))
        assert e["status"] == "done" and "фото маленькое" in e["error"]
        world["active"][1001]["title"] = "Game Pass Ultimate на ваш аккаунт"          # Avito применил название

        # Avito не принял цену через API — едет с фидом
        world["price_fail"] = True
        r = ok(c.put("/api/cards/ads/1001", json={"price": 1190}))
        assert r["price"] == "с фидом" and r["feed"] == ["price"]
        run(d.execute("UPDATE cards.uploads SET at = at - interval '2 hours'"))
        run(cards.publish(d, "GameNonStop", cfg))
        ads = {x.findtext("Id"): x for x in ET.fromstring(world["bucket"]["f/GNS.xml"]).findall("Ad")}
        assert ads["A"].findtext("Price") == "1190" and ads["A"].findtext("Title") == "Game Pass Ultimate на ваш аккаунт"
        world["current"] = {"upload_id": 12, "status": "success"}
        run(cards.track(d, "GameNonStop", cfg))
        world["price_fail"] = False

        # выложено руками на сайте: только цена и ставка
        assert c.put("/api/cards/ads/1005", json={"title": "Другое название"}).status_code == 409
        assert c.put("/api/cards/ads/1005", json={"description": "<p>" + "т" * 40 + "</p>"}).status_code == 409
        r = ok(c.put("/api/cards/ads/1005", json={"title": "Выложено руками  на сайте", "price": 1600}))
        assert r["price"] == "сразу" and not r["feed"] and world["active"][1005]["price"] == 1600
        world["price_fail"] = True
        assert c.put("/api/cards/ads/1005", json={"price": 1700}).status_code == 502
        world["price_fail"] = False

        # наша карточка: текст и цена — в cards.items (иначе выкладка вернёт старое), фото — в её блоке
        assert c.put("/api/cards/ads/1004", json={"images": [{"url": "https://x/other.jpg"}]}).status_code == 409
        r = ok(c.put("/api/cards/ads/1004", json={"title": "Наша карточка — правка", "price": 4490}))
        assert r["price"] == "сразу" and r["feed"] == ["карточка"]
        it = run(d.fetchrow("SELECT title, price_rub, need_upload FROM cards.items WHERE avito_id=1004"))
        assert tuple(it) == ("Наша карточка — правка", 4490, True)

        # ставка: сразу в Avito и рабочая для биддера; вне пределов Avito — отказ
        assert c.post("/api/cards/ads/1001/bid", json={"bid": 1}).status_code == 400
        assert c.post("/api/cards/ads/1001/bid", json={"bid": 60}).status_code == 400
        ok(c.post("/api/cards/ads/1001/bid", json={"bid": 9}))
        assert bids == [(1001, 6.0, 9.0, "вручную в кабинете (test)")]
        assert run(d.fetchval("SELECT bid FROM panel.bidder_working WHERE item_id=1001")) == 9
        ok(c.post("/api/cards/ads/1004/bid", json={"bid": 12}))
        assert tuple(run(d.fetchrow("SELECT bid, bid_manual FROM cards.items WHERE avito_id=1004"))) == (12, True)
        assert c.post("/api/cards/ads/9999/bid", json={"bid": 5}).status_code == 404

        # объявление закрыли в Avito, пока правка ждала, — правка не прошла
        run(d.execute("UPDATE cards.uploads SET at = at - interval '2 hours'"))
        ok(c.put("/api/cards/ads/1001", json={"title": "Ещё раз новое название"}))
        world["active"].pop(1001)
        run(cards.publish(d, "GameNonStop", cfg))
        e = run(d.fetchrow("SELECT * FROM cards.edits WHERE avito_id=1001 ORDER BY id DESC LIMIT 1"))
        assert e["status"] == "failed" and "нет в фиде" in e["error"]
        assert "A" not in [x.findtext("Id") for x in ET.fromstring(world["bucket"]["f/GNS.xml"]).findall("Ad")]
