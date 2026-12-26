"""Вкладка «Карточки» (24.12): правила ставок и снятия (правило Макса 24.12), сборка фида автозагрузки и сквозной прогон
кабинета на настоящей базе — только если задан CARDS_TEST_DATABASE_URL (пустая тестовая база; Avito, бакет, DeepSeek и
OpenAI — заглушки, наружу ничего не уходит)."""
import asyncio
import io
import json
import os
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest

from services.panel import cards, psdb

CFG = dict(cards.DEFAULTS)
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def card(hours=10, photos=2, bid=None, manual=False):
    return {"published_at": NOW - timedelta(hours=hours), "photos": photos, "photos_full": 5, "bid": bid, "bid_manual": manual}


def st(views=0, contacts=0, spend=0.0, sales30=0, cur_bid=None):
    return {"views": views, "contacts": contacts, "spend": spend, "sales30": sales30, "cur_bid": cur_bid}


def test_months_and_cost():
    assert [cards.months_text(n) for n in (1, 2, 5, 11, 12, 14, 21, 22)] == [
        "1 месяц", "2 месяца", "5 месяцев", "11 месяцев", "12 месяцев", "14 месяцев", "21 месяц", "22 месяца"]
    # 24.12: 5488 выходных + 1452 картинки на входе + 250 текста ≈ $0,18
    u = {"output_tokens": 5488, "input_tokens": 1702, "input_tokens_details": {"image_tokens": 1452, "text_tokens": 250}}
    assert cards.photo_cost(u) == round(5488 * 30e-6 + 1452 * 8e-6 + 250 * 5e-6, 4) and 0.17 < cards.photo_cost(u) < 0.19
    assert cards.photo_cost(None) == cards.EST_PHOTO


def test_roles_and_products():
    assert cards.roles_for("Гарантия", 2) == ["cover", "guarantee"]
    assert cards.roles_for("Подарок", 5) == ["cover", "gift", "profile", "guarantee", "howto"]
    assert cards.roles_for("", 1) == ["cover"] and cards.roles_for(None, 9)[:2] == ["cover", "profile"]
    assert cards.product_of("Xbox Game Pass Ultimate на ваш аккаунт") == "personal"
    assert cards.product_of("Game Pass Ultimate для ПК") == "pc"
    assert cards.product_of("Game Pass Ultimate для Series XS, Xbox One и пк") == "console"
    assert cards.product_of("Подписка xbox game pass ultimate гарантия") == "console"


def test_clean_html():
    s = cards.clean_html('<p style="x">Привет <b>да</b><br/><a href="http://x">ссылка</a><script>alert(1)</script></p><h1>Т</h1>')
    assert s == "<p>Привет <strong>да</strong><br>ссылка</p>Т"


def test_decide_rules():
    d = cards.decide(card(10), st(views=3), NOW, CFG)
    assert (d["bid"], d["stage"], d["remove"]) == (4.0, "старт", None)           # первые 2 дня — 4 ₽
    d = cards.decide(card(10, bid=4), st(views=12, contacts=1, cur_bid=4), NOW, CFG)
    assert (d["bid"], d["more_photos"]) == (9.0, True)                         # контакт и >10 просмотров — 9 ₽ и догрузить фото
    d = cards.decide(card(10, photos=5, bid=9), st(views=25, contacts=3, cur_bid=9), NOW, CFG)
    assert (d["bid"], d["stage"], d["more_photos"]) == (18.0, "разгон", False)  # 20+ просмотров и больше 2 контактов
    assert cards.decide(card(10, bid=4), st(views=11, contacts=0, cur_bid=4), NOW, CFG)["bid"] is None   # уже стоит
    d = cards.decide(card(30), st(views=40, contacts=0, spend=510), NOW, CFG)
    assert d["remove"] and "510" in d["remove"]                                 # 500 ₽ без контактов
    d = cards.decide(card(73), st(views=40, contacts=0, spend=100), NOW, CFG)
    assert d["remove"] and "3 дня" in d["remove"]                               # 3 дня без контактов
    assert cards.decide(card(60), st(views=8), NOW, CFG)["stage"] == "ждём контакт"
    d = cards.decide(card(10, bid=9), st(views=30, contacts=5, cur_bid=15), NOW, CFG)
    assert d["manual"] and d["bid"] is None                                     # руками поставили 15 — не трогаем
    assert cards.decide(card(10, manual=True), st(views=30, contacts=5), NOW, CFG)["bid"] is None
    d = cards.decide(card(200), st(views=300, contacts=0, spend=900, sales30=2), NOW, CFG)
    assert d["stage"] == "ведёт биддер" and not d["remove"] and d["bid"] is None


FEED = """<?xml version='1.0' encoding='utf-8'?>
<Ads formatVersion="3" target="Avito.ru">
  <Ad><Id>A</Id><ListingFee>Package</ListingFee><AvitoId>1001</AvitoId><ManagerName>М</ManagerName><ContactPhone>000</ContactPhone>
    <Title>Подписка xbox game pass ultimate</Title><Description>&lt;p&gt;Образец: подключаем на вашу консоль&lt;/p&gt;</Description>
    <ContactMethod>В сообщениях</ContactMethod><Category>Игры, приставки и программы</Category><Price>990</Price>
    <GoodsType>Игры для приставок</GoodsType><AdType>Продаю своё</AdType><Condition>Новое</Condition><MultiItem>Да</MultiItem>
    <EditionType>Цифровой</EditionType><Type>Подписка</Type><SubscriptionType>Xbox Game Pass</SubscriptionType>
    <Platform>Xbox Series X</Platform><Localization>Русская озвучка, субтитры и интерфейс</Localization>
    <Images><Image url="https://x/a.jpg" /></Images></Ad>
  <Ad><Id>B</Id><ListingFee>Package</ListingFee><AvitoId>1002</AvitoId><Title>Закрытое</Title><Price>500</Price><Images /></Ad>
  <Ad><Id>D</Id><ListingFee>Package</ListingFee><Title>Без AvitoId</Title><Price>700</Price><Images /></Ad>
  <Ad><Id>GNS-CARD-X</Id><ListingFee>Package</ListingFee><Title>Наша карточка</Title><Price>4390</Price><Description>старое</Description>
    <Images><Image url="https://x/c1.jpg" /></Images></Ad>
</Ads>"""


def test_build_feed():
    active = {1001: {"title": "Xbox Game Pass Ultimate — новое название", "price": 1090}, 1003: {"title": "Без AvitoId", "price": 700}}
    ours = {"GNS-CARD-X": {"title": "Наша карточка", "description": "<p>новое</p>", "price_rub": 4390,
                           "images": ["https://x/c1.jpg", "https://x/c2.jpg"]}}
    new = [{"ad_key": "GNS-CARD-20261224-00007", "product": "console", "title": "Xbox Game Pass Ultimate 6 месяцев",
            "description": "<p>Текст</p>", "price_rub": 2390, "months": 6, "city": "", "images": ["https://x/n1.jpg", "https://x/n2.jpg"]}]
    xml, s = cards.build_feed(FEED.encode(), active, {"D": 1003}, set(), ours, new)
    root = ET.fromstring(xml)
    ads = {a.findtext("Id"): a for a in root.findall("Ad")}
    assert list(ads) == ["A", "D", "GNS-CARD-X", "GNS-CARD-20261224-00007"] and s["dropped"] == ["B"]
    assert ads["A"].findtext("Title") == "Xbox Game Pass Ultimate — новое название" and ads["A"].findtext("Price") == "1090"
    assert [i.get("url") for i in ads["GNS-CARD-X"].findall("Images/Image")] == ["https://x/c1.jpg", "https://x/c2.jpg"]
    assert ads["GNS-CARD-X"].findtext("Description") == "<p>новое</p>"
    n = ads["GNS-CARD-20261224-00007"]
    assert [c.tag for c in n][:3] == ["Id", "ListingFee", "ManagerName"]
    assert (n.findtext("ListingFee"), n.findtext("SubscriptionPeriod"), n.findtext("Price"), n.findtext("MultiItem")) == (
        "Package", "6 месяцев", "2390", "Нет")
    assert n.findtext("Category") == "Игры, приставки и программы" and n.findtext("ContactPhone") == "000"
    assert n.find("Address") is None and n.find("AvitoId") is None
    assert len(n.findall("Images/Image")) == 2
    # снимаем нашу карточку; новый товар без образца — ошибка
    xml, s = cards.build_feed(FEED.encode(), active, {"D": 1003}, {"GNS-CARD-X"}, {}, [])
    assert s["removed"] == ["GNS-CARD-X"] and "GNS-CARD-X" not in xml.decode()
    with pytest.raises(ValueError):
        cards.build_feed(FEED.encode(), active, {}, set(), {}, [dict(new[0], product="pc")])


def test_prompts():
    c = {"shop": "GameNonStop", "months": 12, "price_rub": 4390, "occasion": "23 февраля", "highlight": "Скидка"}
    t = cards.cover_texts(c, "console", gift=True)
    assert t == {"ribbon": "ПОДАРОК К 23 ФЕВРАЛЯ", "title": "XBOX GAME PASS ULTIMATE", "sub": "", "big": "12 МЕСЯЦЕВ",
                 "badge": "4390 ₽", "tag": "366 ₽ В МЕСЯЦ"}
    p = cards.photo_prompt("GNS", "cover", c, {"cover": t})
    assert "\"4390 ₽\"" in p and "\"12 МЕСЯЦЕВ\"" in p and "February 23" in p and "GameNonStop" in p and "Xbox Wireless" in p
    p = cards.photo_prompt("PM", "gift", dict(c, occasion="Без повода"), {"gift": {"title": "ИГРЫ НА ВСЮ ЗИМУ", "sub": ""}},
                           "больше снега")
    assert "TV showing" in p and "ИГРЫ НА ВСЮ ЗИМУ" in p and "больше снега" in p and "emerald" in p


def test_ps_rules():
    assert (cards.ps_console("UA-P3-PS5-D-EA-12"), cards.ps_tariff("UA-P3-PS5-D-EA-12")) == ("ps5", ("deluxe", True))
    assert (cards.ps_console("UA-P3-PS4-X-12"), cards.ps_tariff("UA-P3-PS4-X-12")) == ("ps4", ("extra", False))
    with pytest.raises(ValueError):
        cards.ps_console("console")
    assert cards.is_ps_title("PS Plus Deluxe PS5 на 12 месяцев") and cards.is_ps_title("Подписка PlayStation Plus Extra")
    assert not cards.is_ps_title("Подписка PS Plus и Xbox Game Pass") and not cards.is_ps_title("Xbox Game Pass Ultimate")
    f = cards.ps_fields("UA-P3-PS4-D-12")
    assert (f["SubscriptionType"], f["Platform"], f["Type"], f["Localization"]) == ("PlayStation Plus", "PlayStation 4", "Подписка", None)
    c = {"shop": "PREMIUM MARKET", "plat": "ps", "product": "UA-P3-PS5-D-EA-12", "months": 12, "price_rub": 3690,
         "occasion": "Новый год", "highlight": "Гарантия"}
    t = cards.ps_cover_texts(c)
    assert t == {"ribbon": "НОВОГОДНЕЕ ПРЕДЛОЖЕНИЕ", "title": "PS PLUS DELUXE", "sub": "PS5", "big": "12 МЕСЯЦЕВ",
                 "badge": "3690 ₽", "tag": "+ EA PLAY"}
    p = cards.photo_prompt("PM", "cover", c, {"cover": t})
    assert "PlayStation-style" in p and "Xbox Wireless" not in p and "\"PS PLUS DELUXE\"" in p and "emerald" in p
    assert "Xbox Wireless" in cards.photo_prompt("PM", "cover", dict(c, plat="xbox"), {"cover": t})
    # в фид: поля PlayStation, контакты — с объявления магазина, локализации нет
    new = [{"ad_key": "PM-PS-20261225-00009", "product": "UA-P3-PS5-D-EA-12", "plat": "ps", "title": "PS Plus Deluxe + EA PS5 12 мес",
            "description": "<p>Текст</p>", "price_rub": 3690, "months": 12, "city": "Москва", "images": ["https://x/p1.jpg"]}]
    xml, st_ = cards.build_feed(FEED.encode(), {1001: {"title": "x", "price": 990}}, {}, set(), {}, new)
    n = [a for a in ET.fromstring(xml).findall("Ad") if a.findtext("Id") == "PM-PS-20261225-00009"][0]
    assert (n.findtext("Category"), n.findtext("GoodsType"), n.findtext("Type"), n.findtext("EditionType"),
            n.findtext("SubscriptionType"), n.findtext("Platform"), n.findtext("SubscriptionPeriod")) == (
        "Игры, приставки и программы", "Игры для приставок", "Подписка", "Цифровой", "PlayStation Plus", "PlayStation 5",
        "12 месяцев")
    assert (n.findtext("ContactPhone"), n.findtext("ManagerName"), n.findtext("AdType"), n.findtext("Address")) == (
        "000", "М", "Продаю своё", "Москва")
    assert n.find("Localization") is None and st_["added"] == ["PM-PS-20261225-00009"]


def test_caption_fit_and_ps_facts():
    # 25.12: срез по 50 символам дал на картинке «…трофеи и сохранения с»
    assert cards.fit("короткая", 30) == "короткая"
    assert cards.fit("Играете со своего профиля — трофеи и сохранения с вами", 50) == "Играете со своего профиля"
    assert cards.fit("Играете со своего личного аккаунта на любой консоли", 38) == "Играете со своего личного аккаунта"
    assert cards.fit("Сохранения и трофеи остаются на вашем аккаунте навсегда", 50) == "Сохранения и трофеи остаются на вашем аккаунте"
    from shared import ps
    r = cards.ps_rules_text(ps.RULES)
    assert r.startswith("Игры скачиваем с предоставленного аккаунта; играем исключительно") and r.endswith("в чат.")
    assert "клиент" not in r and "📌" not in r and "💚" not in r
    assert cards.ps_rules_text("просто текст без пунктов") == "просто текст без пунктов"


def test_write_text_ps_limits():
    """Описание PS длиннее 2000 и длинная подпись — переспрашиваем; на последней попытке подпись подрезаем по смыслу."""
    calls = []
    long_sub = "Играете со своего профиля — трофеи и сохранения с вами"

    class LLM:
        async def chat(self, messages, **kw):
            calls.append(json.loads(messages[-1]["content"]))
            body = "Аккаунт с подпиской на вашу консоль. " * (70 if len(calls) == 1 else 12)
            return json.dumps({"title": "PS Plus Deluxe PS5 на 12 месяцев", "description_html": f"<p>{body}Цена 2890 ₽.</p>",
                               "gift": {"title": "подарок", "sub": ""}, "guarantee": {"title": "поддержка", "sub": ""},
                               "profile": {"title": "подключение за 5 минут", "sub": long_sub}})

    c = {"shop": "GameNonStop", "plat": "ps", "product": "UA-P3-PS5-D-12", "months": 12, "price_rub": 2890}
    t = asyncio.run(cards.write_text(LLM(), c, {"title": "PS Plus Deluxe · PS5 · 12 мес", "note": ""}, None, [], False))
    assert len(calls) == 3
    assert "знаков" in calls[1]["ошибка_прошлого_ответа"] and "длиннее 50" in calls[2]["ошибка_прошлого_ответа"]
    assert t["texts"]["profile"] == {"title": "ПОДКЛЮЧЕНИЕ ЗА 5 МИНУТ", "sub": "Играете со своего профиля"}
    assert len(cards.plain(t["description"])) < 600


# ---------- сквозной прогон на тестовой базе ----------

DB_URL = os.environ.get("CARDS_TEST_DATABASE_URL")
STUBS = """
DROP SCHEMA IF EXISTS cards, psv CASCADE;
CREATE SCHEMA IF NOT EXISTS panel; CREATE SCHEMA IF NOT EXISTS catalog; CREATE SCHEMA IF NOT EXISTS catalog2;
DROP TABLE IF EXISTS panel.avito_ads, panel.avito_items_daily, panel.avito_bids, panel.sales, panel.bidder_working,
    catalog.products, catalog.prices, catalog2.products, catalog2.prices;
CREATE TABLE panel.avito_ads (item_id bigint, shop text, title text, status text);
CREATE TABLE panel.avito_items_daily (shop text, day date, item_id bigint, views int, contacts int, spend_kop bigint);
CREATE TABLE panel.avito_bids (item_id bigint PRIMARY KEY, bid_penny int);
CREATE TABLE panel.sales (item_id bigint, paid_at timestamptz);
CREATE TABLE panel.bidder_working (shop text, item_id bigint PRIMARY KEY, bid numeric, set_at timestamptz, source text);
CREATE TABLE catalog.products (code text PRIMARY KEY, title text, note text, sort int);
CREATE TABLE catalog.prices (product text, months int, price_rub int, gifts int);
CREATE TABLE catalog2.products (LIKE catalog.products); CREATE TABLE catalog2.prices (LIKE catalog.prices);
INSERT INTO catalog.products VALUES ('console', '🎮 XBOX ULTIMATE дом консоль', '🎁 Игра в подарок от 10 мес; от 14 мес — розыгрыш: {розыгрыш}', 1),
    ('pc', '💻 ПК', NULL, 2);
INSERT INTO catalog.prices VALUES ('console', 6, 2390, 0), ('console', 12, 4390, 1), ('pc', 4, 1200, 0);
INSERT INTO catalog2.products SELECT * FROM catalog.products; INSERT INTO catalog2.prices SELECT * FROM catalog.prices;
INSERT INTO panel.avito_ads VALUES (1001, 'GameNonStop', 'Подписка xbox game pass ultimate', 'active');
"""


class FakeAvito:
    """Ровно те методы Avito, что зовёт cards; состояние — в общем словаре."""
    def __init__(self, world):
        self.w = world

    async def close(self):
        pass

    async def _req(self, method, path, **kw):
        w = self.w
        w["calls"].append((method, path, kw.get("params")))
        if path == "/autoload/v2/profile":
            return {"uploadMode": "manual", "feeds_data": [{"feed_url": "https://storage.yandexcloud.net/bkt/f/GNS.xml"}]}
        if path == "/core/v1/items":
            return {"resources": [{"id": k, **v} for k, v in w["active"].items()]}
        if path == "/autoload/v2/items/avito_ids":
            return {"items": [{"ad_id": "D", "avito_id": 1003}]}
        if path == "/autoload/v4/uploads/current":
            return w["current"]
        if path == "/autoload/v1/upload":
            w["triggered"] += 1
            return {}
        if path == "/autoload/v4/uploads/current/items":
            keys = kw["params"]["query"].split(",")
            return {"items": [it for k, it in w["items"].items() if k in keys]}
        if path.endswith("/items/fees"):
            return {"fees": w["fees"]}
        raise AssertionError(path)


def jpeg():
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (8, 6), (90, 30, 160)).save(b, "JPEG")
    return b.getvalue()


@pytest.mark.skipif(not DB_URL, reason="нужна тестовая база: CARDS_TEST_DATABASE_URL")
def test_cards_flow_real_db(monkeypatch, tmp_path):
    import asyncpg
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from services.panel import deps

    for code in ("GNS", "PM"):
        (tmp_path / "refs" / code).mkdir(parents=True)
        for f in cards.REFS[code].values():
            (tmp_path / "refs" / code / f).write_bytes(b"png")
    world = {"calls": [], "active": {1001: {"title": "Подписка xbox game pass ultimate", "price": 990},
                                     1003: {"title": "Без AvitoId", "price": 700}},
             "current": {"upload_id": 10, "status": "success"}, "triggered": 0, "items": {}, "fees": [],
             "bucket": {"f/GNS.xml": FEED.replace("<Ad><Id>GNS-CARD-X</Id>", "<Ad><Id>Z</Id>").encode()}, "alerts": []}
    world["active"][1004] = {"title": "Наша карточка", "price": 4390}
    world["bucket"]["f/GNS.xml"] = world["bucket"]["f/GNS.xml"].replace(b"<Id>Z</Id>", b"<Id>Z</Id><AvitoId>1004</AvitoId>")
    bids = []

    async def put(http, s, name, body, ctype):
        world["bucket"][name] = body

    async def fetch(url):
        return world["bucket"][url.split("/bkt/", 1)[1]]

    class LLM:
        n = 0

        async def chat(self, messages, **kw):
            LLM.n += 1
            task = json.loads(messages[-1]["content"])
            assert task["образец"]["item_id"] == 1001 and "подключаем" in task["образец"]["text"]
            assert "title" not in task["верни"] and task["название"].startswith("Xbox Game Pass Ultimate")   # название — от Макса
            return json.dumps({"title": f"Xbox Game Pass Ultimate {task['срок']} №{LLM.n}",
                               "description_html": "<p>" + "Играйте со своего профиля. " * 15 + f"Цена {task['цена_за_весь_срок']}.</p>",
                               "gift": {"title": "подарок", "sub": "к празднику"}, "profile": {"title": "свой профиль", "sub": "5 минут"},
                               "guarantee": {"title": "гарантия", "sub": "на весь срок"}})

    async def draw(http, model, prompt, ref):
        assert ref == b"png" and "Xbox Wireless" in prompt
        return jpeg(), 0.2

    async def set_bid(d, av, shop, item_id, old, new, reason, **kw):
        bids.append((item_id, new))
        return True

    async def notify(text):
        world["alerts"].append(text)

    monkeypatch.setattr(cards, "ROOT", tmp_path)
    monkeypatch.setattr(cards.analytics, "_client", lambda prefix: FakeAvito(world))
    monkeypatch.setattr(cards.mirror, "settings", lambda: {"BUCKET": "bkt", "KEY_ID": "k", "SECRET": "s", "KEY": "x"})
    monkeypatch.setattr(cards.mirror, "put", put)
    monkeypatch.setattr(cards, "fetch", fetch)
    monkeypatch.setattr(cards, "draw", draw)
    monkeypatch.setattr(cards.bidder, "set_bid", set_bid)
    monkeypatch.setattr(cards.bidder, "SET_PAUSE", 0)
    monkeypatch.setattr(cards.alerts, "notify_admins", notify)
    cards._feed_cache.clear()

    @asynccontextmanager
    async def lifespan(app):
        app.state.db = await asyncpg.create_pool(DB_URL, min_size=1, max_size=3)
        async with app.state.db.acquire() as con:
            await con.execute(STUBS)
            await con.execute(cards.SCHEMA)
            await con.execute(cards.SCHEMA)
        yield
        await app.state.db.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(cards.router)
    app.dependency_overrides[deps.user] = lambda: {"login": "test", "must_change": False}
    with TestClient(app) as c:
        d = app.state.db
        run = lambda coro: c.portal.call(lambda: coro)
        ok = lambda r: r.json() if r.status_code == 200 else pytest.fail(f"{r.status_code} {r.text}")

        async def gen_all():
            for _ in range(40):
                if not await cards.gen_step(d, LLM(), object(), "gpt-image-2"):
                    break

        o = ok(c.get("/api/cards"))
        gns = [s for s in o["shops"] if s["shop"] == "GameNonStop"][0]
        assert [p["code"] for p in gns["products"]] == ["console", "pc"] and o["spent_today"] == 0
        T = "Xbox Game Pass Ultimate на 12 месяцев"
        assert c.post("/api/cards/new", json={"shop": "GameNonStop", "product": "console", "months": 5, "title": T}).status_code == 400
        r5 = ok(c.post("/api/cards/new", json={"shop": "GameNonStop", "product": "console", "months": 5, "price_rub": 1990, "title": T}))
        assert run(d.fetchrow("SELECT months, price_rub FROM cards.items WHERE id=$1", r5["ids"][0])) == (5, 1990)
        run(d.execute("DELETE FROM cards.items WHERE id=$1", r5["ids"][0]))
        assert c.post("/api/cards/new", json={"shop": "GameNonStop", "product": "console", "months": 12}).status_code == 422   # без названия
        assert c.post("/api/cards/new", json={"shop": "GameNonStop", "product": "console", "months": 12,
                                              "title": "PS Plus Deluxe PS5 12 месяцев"}).status_code == 400     # это PS — в раздел PS
        r = ok(c.post("/api/cards/new", json={"shop": "GameNonStop", "product": "console", "months": 12, "title": "  " + T + " ", "occasion": "Новый год",
                                              "highlight": "Гарантия", "count": 2, "photos": 2, "wishes": "без снеговиков"}))
        assert len(r["ids"]) == 2 and not r["warn"]
        run(gen_all())
        items = {i["id"]: i for i in ok(c.get("/api/cards"))["items"]}
        a, b = items[r["ids"][0]], items[r["ids"][1]]
        assert a["status"] == b["status"] == "draft" and a["title"] == b["title"] == T
        assert [p["role"] for p in a["photos"]] == ["cover", "guarantee"] and a["cost_usd"] == 0.4
        assert ok(c.get("/api/cards"))["spent_today"] == 0.8
        assert c.get(f"/api/cards/photo/{a['photos'][0]['id']}").content == jpeg()
        # лимит дня: осталось меньше цены картинки — ждём завтра; подняли — дорисовали
        ok(c.put("/api/cards/settings", json={"values": {"day_limit_usd": 0.9}}))
        r2 = ok(c.post("/api/cards/new", json={"shop": "GameNonStop", "product": "console", "months": 6, "count": 1, "photos": 1,
                                               "title": "Xbox Game Pass Ultimate на 6 месяцев"}))
        assert r2["warn"]
        run(gen_all())
        assert {i["id"]: i for i in ok(c.get("/api/cards"))["items"]}[r2["ids"][0]]["status"] == "limit"
        ok(c.put("/api/cards/settings", json={"values": {"day_limit_usd": 10}}))
        run(gen_all())
        assert {i["id"]: i for i in ok(c.get("/api/cards"))["items"]}[r2["ids"][0]]["status"] == "draft"
        # правка текста, перерисовка фото с пожеланием
        ok(c.put(f"/api/cards/{a['id']}", json={"title": "Xbox Game Pass Ultimate 12 месяцев", "description": "<p>" + "Текст. " * 30 + "</p>"}))
        ok(c.post(f"/api/cards/{a['id']}/photo/2/redo", json={"note": "щит крупнее"}))
        assert c.post(f"/api/cards/{a['id']}/approve", json={}).status_code == 409        # фото ещё рисуется
        run(gen_all())
        ok(c.post(f"/api/cards/{a['id']}/approve", json={}))
        ok(c.post(f"/api/cards/{b['id']}/remove"))                                           # черновик — просто удалить
        ok(c.post(f"/api/cards/{r2['ids'][0]}/approve", json={"at": "2030-01-01T10:00:00+03:00"}))   # на будущее — ждёт

        # выкладка: фид = действующие + одобренная новая; закрытое B не воскрешаем
        cfg = run(cards.settings(d))
        run(cards.publish(d, "GameNonStop", cfg))
        assert world["triggered"] == 1
        root = ET.fromstring(world["bucket"]["f/GNS.xml"])
        ids = [x.findtext("Id") for x in root.findall("Ad")]
        assert ids == ["A", "D", "Z", a["ad_key"]]
        new = root.findall("Ad")[-1]
        assert new.findtext("Title") == "Xbox Game Pass Ultimate 12 месяцев" and new.findtext("Price") == "4390"
        urls = [x.get("url") for x in new.findall("Images/Image")]
        assert len(urls) == 2 and all(u.startswith("https://storage.yandexcloud.net/bkt/f/c") for u in urls)
        assert all(u.split("/bkt/", 1)[1] in world["bucket"] for u in urls)
        assert {i["id"]: i for i in ok(c.get("/api/cards"))["items"]}[a["id"]]["status"] == "publishing"
        run(cards.publish(d, "GameNonStop", cfg))
        assert world["triggered"] == 1                                       # прошлая выгрузка не закончилась — ждём
        # Avito начал выгрузку: объявление активно, списание из пакета — всё хорошо
        world["current"] = {"upload_id": 11, "status": "processing"}
        world["items"][a["ad_key"]] = {"ad_id": a["ad_key"], "avito_id": 2001, "avito_status": "active", "url": "https://avito/2001",
                                       "section": {"slug": "success_published"}, "messages": []}
        world["fees"] = [{"ad_id": a["ad_key"], "avito_id": 2001, "fees_type": "package", "fees_amount": 0}]
        run(cards.track(d, "GameNonStop", cfg))
        it = {i["id"]: i for i in ok(c.get("/api/cards"))["items"]}[a["id"]]
        assert (it["status"], it["avito_id"]) == ("live", 2001) and not run(cards.settings(d))["paused"]
        # разовая оплата — пауза и сообщение админам
        world["fees"] = [{"ad_id": a["ad_key"], "avito_id": 2001, "fees_type": "single", "fees_amount": 14900}]
        run(cards.track(d, "GameNonStop", cfg))
        assert run(cards.settings(d))["paused"] and "149 ₽" in world["alerts"][-1]
        world["current"] = {"upload_id": 11, "status": "success"}
        run(cards.track(d, "GameNonStop", run(cards.settings(d))))
        assert run(d.fetchval("SELECT status FROM cards.uploads ORDER BY id DESC LIMIT 1")) == "done"

        # ведение: контакт и 12 просмотров — 9 ₽ и догрузка до 5 фото
        today = datetime.now(cards.MSK).date()
        run(d.execute("INSERT INTO panel.avito_items_daily VALUES ('GameNonStop', $1, 2001, 12, 1, 3000)", today))
        run(cards.lead(d, "GameNonStop", cfg))
        assert bids == [(2001, 9.0)]
        assert run(d.fetchval("SELECT bid FROM panel.bidder_working WHERE item_id=2001")) == 9
        assert run(d.fetchval("SELECT count(*) FROM cards.photos WHERE item_id=$1 AND status='queued'", a["id"])) == 3
        run(gen_all())
        assert run(d.fetchval("SELECT need_upload FROM cards.items WHERE id=$1", a["id"]))
        # ставку поменяли руками — больше не трогаем
        run(d.execute("INSERT INTO panel.avito_bids VALUES (2001, 1500)"))
        run(d.execute("UPDATE panel.avito_items_daily SET views=30, contacts=4 WHERE item_id=2001"))
        run(cards.lead(d, "GameNonStop", cfg))
        assert bids == [(2001, 9.0)] and run(d.fetchval("SELECT bid_manual FROM cards.items WHERE id=$1", a["id"]))
        # обновление фото уходит в фид и на паузе (пауза только для новых); снятие по правилу — без контактов 3 дня
        run(d.execute("UPDATE cards.uploads SET at = at - interval '2 hours'"))
        run(cards.publish(d, "GameNonStop", run(cards.settings(d))))
        assert world["triggered"] == 2
        mine = [x for x in ET.fromstring(world["bucket"]["f/GNS.xml"]).findall("Ad") if x.findtext("Id") == a["ad_key"]][0]
        assert len(mine.findall("Images/Image")) == 5
        assert r2["ids"][0] not in [i for i in ids]                         # отложенная не выложена
        run(d.execute("UPDATE cards.uploads SET status='done', at = at - interval '2 hours'"))
        run(d.execute("UPDATE cards.items SET published_at = now() - interval '80 hours', bid_manual=false WHERE id=$1", a["id"]))
        run(d.execute("UPDATE panel.avito_items_daily SET views=40, contacts=0, day=$1 WHERE item_id=2001",
                      (datetime.now(cards.MSK) - timedelta(hours=80)).date()))
        run(cards.lead(d, "GameNonStop", cfg))
        assert run(d.fetchval("SELECT status FROM cards.items WHERE id=$1", a["id"])) == "removing"
        world["current"] = {"upload_id": 12, "status": "success"}
        run(cards.publish(d, "GameNonStop", run(cards.settings(d))))
        assert a["ad_key"] not in world["bucket"]["f/GNS.xml"].decode()
        world["current"] = {"upload_id": 13, "status": "success"}
        run(cards.track(d, "GameNonStop", cfg))
        assert run(d.fetchval("SELECT status FROM cards.items WHERE id=$1", a["id"])) == "removed"
        # профиль смотрит не в наш бакет — выкладку не трогаем
        FakeAvito_req = FakeAvito._req

        async def other_profile(self, method, path, **kw):
            if path == "/autoload/v2/profile":
                return {"uploadMode": "manual", "feeds_data": [{"feed_url": "https://disk.yandex.ru/x.xml"}]}
            return await FakeAvito_req(self, method, path, **kw)
        monkeypatch.setattr(FakeAvito, "_req", other_profile)
        run(d.execute("UPDATE cards.items SET status='approved', publish_at=NULL WHERE id=$1", r2["ids"][0]))
        run(d.execute("UPDATE cards.uploads SET status='done', at = at - interval '2 hours'"))
        run(cards.settings(d))
        with pytest.raises(RuntimeError, match="не на файл в нашем бакете"):
            run(cards.publish(d, "GameNonStop", dict(run(cards.settings(d)), paused=False)))


# виды psv — как в psdb.SCHEMA, только то, что читают «Карточки» и правка объявлений
PSV = f"""
CREATE SCHEMA IF NOT EXISTS psv;
CREATE OR REPLACE VIEW psv.avito_ads AS SELECT * FROM panel.avito_ads
    WHERE title ~* $re${psdb.PS_TITLE}$re$ AND title !~* $re${psdb.NOT_PS}$re$ OFFSET 0;
CREATE OR REPLACE VIEW psv.avito_items_daily AS SELECT * FROM panel.avito_items_daily WHERE item_id IN (SELECT item_id FROM psv.avito_ads) OFFSET 0;
CREATE OR REPLACE VIEW psv.avito_bids AS SELECT * FROM panel.avito_bids WHERE item_id IN (SELECT item_id FROM psv.avito_ads) OFFSET 0;
CREATE OR REPLACE VIEW psv.sales AS SELECT * FROM panel.sales WHERE item_id IN (SELECT item_id FROM psv.avito_ads) OFFSET 0;
"""


@pytest.mark.skipif(not DB_URL, reason="нужна тестовая база: CARDS_TEST_DATABASE_URL")
def test_cards_ps_real_db(monkeypatch, tmp_path):
    """PlayStation (25.12): тот же экран с ?plat=ps — товары кабинета PS, текст без Xbox, в фиде поля PlayStation."""
    import asyncpg
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from services.panel import deps
    from shared import ps

    for code in ("GNS", "PM"):
        (tmp_path / "refs" / code).mkdir(parents=True)
        for f in cards.REFS[code].values():
            (tmp_path / "refs" / code / f).write_bytes(b"png")
    world = {"calls": [], "active": {1001: {"title": "Подписка xbox game pass ultimate", "price": 990}},
             "current": {"upload_id": 10, "status": "success"}, "triggered": 0, "items": {}, "fees": [],
             "bucket": {"f/GNS.xml": FEED.encode()}, "alerts": []}
    tasks, prompts = [], []

    async def put(http, s_, name, body, ctype):
        world["bucket"][name] = body

    async def fetch(url):
        return world["bucket"][url.split("/bkt/", 1)[1]]

    class LLM:
        async def chat(self, messages, **kw):
            task = json.loads(messages[-1]["content"])
            tasks.append((messages[0]["content"], task))
            bad = "Работает как Xbox Game Pass. " if len(tasks) == 1 else ""          # первый ответ с Xbox — переписывает
            return json.dumps({"title": "Нейросеть своё название не ставит",
                               "description_html": "<p>" + bad + "Аккаунт с подпиской на вашу консоль. " * 12
                                                   + f"Цена {task['цена_за_весь_срок']}.</p>",
                               "gift": {"title": "подарок", "sub": ""}, "profile": {"title": "своя консоль", "sub": "5 минут"},
                               "guarantee": {"title": "поддержка", "sub": "пишите в чат"}})

    async def draw(http, model, prompt, ref):
        prompts.append(prompt)
        return jpeg(), 0.2

    monkeypatch.setattr(cards, "ROOT", tmp_path)
    monkeypatch.setattr(cards.analytics, "_client", lambda prefix: FakeAvito(world))
    monkeypatch.setattr(cards.mirror, "settings", lambda: {"BUCKET": "bkt", "KEY_ID": "k", "SECRET": "s", "KEY": "x"})
    monkeypatch.setattr(cards.mirror, "put", put)
    monkeypatch.setattr(cards, "fetch", fetch)
    monkeypatch.setattr(cards, "draw", draw)
    cards._feed_cache.clear()

    @asynccontextmanager
    async def lifespan(app):
        app.state.db = await asyncpg.create_pool(DB_URL, min_size=1, max_size=3)
        async with app.state.db.acquire() as con:
            await con.execute(STUBS)
            await con.execute("DROP SCHEMA IF EXISTS ps CASCADE")
            await con.execute(ps.SCHEMA)
            await con.execute(PSV)
            await con.execute(cards.SCHEMA)
            await con.execute(cards.SCHEMA)
            # Xbox-карточка не должна попасть в экран PS
            await con.execute("INSERT INTO cards.items (shop, ad_key, product, months, price_rub, title, status) VALUES "
                              "('GameNonStop', 'GNS-CARD-1', 'console', 12, 4390, 'Xbox карточка', 'draft')")
        yield
        await app.state.db.execute("DROP SCHEMA IF EXISTS psv CASCADE")     # виды держат panel.*, другим тестам мешают
        await app.state.db.close()

    app = FastAPI(lifespan=lifespan)
    app.include_router(cards.router)
    app.dependency_overrides[deps.user] = lambda: {"login": "test", "must_change": False}
    with TestClient(app) as c:
        d = app.state.db
        run = lambda coro: c.portal.call(lambda: coro)
        ok = lambda r: r.json() if r.status_code == 200 else pytest.fail(f"{r.status_code} {r.text}")

        o = ok(c.get("/api/cards?plat=ps"))
        assert o["plat"] == "ps" and o["items"] == []
        pm = [s_ for s_ in o["shops"] if s_["shop"] == "PREMIUM MARKET"][0]
        assert [p["code"] for p in pm["products"]][:2] == ["UA-P3-PS4-D", "UA-P3-PS5-D"] and len(pm["products"]) == 8
        assert pm["products"][1] == {"code": "UA-P3-PS5-D", "title": "PS Plus Deluxe · PS5",
                                     "months": [{"months": 12, "price": 2890, "sku": "UA-P3-PS5-D-12"}]}
        # 26.12: все сроки — позиции кабинета PS на 1 и 3 мес встают в тот же товар
        run(d.execute("INSERT INTO ps.skus (sku, console, tariff, months, sort) VALUES ('UA-P3-PS5-D-1', 'ps5', 'deluxe', 1, 2), "
                      "('UA-P3-PS5-D-3', 'ps5', 'deluxe', 3, 2)"))
        run(d.execute("INSERT INTO ps.prices (sku, price_rub) VALUES ('UA-P3-PS5-D-1', 590), ('UA-P3-PS5-D-3', 1290)"))
        pm = [s_ for s_ in ok(c.get("/api/cards?plat=ps"))["shops"] if s_["shop"] == "PREMIUM MARKET"][0]
        assert len(pm["products"]) == 8 and [(m["months"], m["price"], m["sku"]) for m in pm["products"][1]["months"]] == [
            (1, 590, "UA-P3-PS5-D-1"), (3, 1290, "UA-P3-PS5-D-3"), (12, 2890, "UA-P3-PS5-D-12")]
        T = "PS Plus Deluxe PS5 на 1 месяц"
        r1 = ok(c.post("/api/cards/new?plat=ps", json={"shop": "GameNonStop", "product": "UA-P3-PS5-D", "months": 1, "title": T}))
        it = run(d.fetchrow("SELECT * FROM cards.items WHERE id=$1", r1["ids"][0]))
        assert (it["product"], it["months"], it["price_rub"], it["title"]) == ("UA-P3-PS5-D-1", 1, 590, T)
        assert cards.ps_cover_texts(dict(it))["big"] == "1 МЕСЯЦ"
        ok(c.post(f"/api/cards/{it['id']}/remove?plat=ps"))
        run(d.execute("DELETE FROM cards.items WHERE id=$1", it["id"]))
        assert [i["title"] for i in ok(c.get("/api/cards"))["items"]] == ["Xbox карточка"]
        # позиции PS — только из кабинета PS и со своими сроками; скрытую не продаём; название — PS и без Xbox
        T = "PS Plus Deluxe + EA Play PS5 на 12 месяцев"
        post = lambda **kw: c.post("/api/cards/new?plat=ps", json={"shop": "GameNonStop", "title": T, **kw})
        assert post(product="console", months=12).status_code == 400
        assert post(product="UA-P3-PS5-D-12", months=6).status_code == 400           # нет срока в кабинете и цены
        assert post(product="UA-P3-PS5-D-EA", months=25, price_rub=900).status_code == 422   # Avito — до 24 мес
        # своя цена и срок (26.12): позиция — с тем же тарифом и консолью
        r6 = ok(post(product="UA-P3-PS5-D-EA", months=6, price_rub=1990))
        it = run(d.fetchrow("SELECT * FROM cards.items WHERE id=$1", r6["ids"][0]))
        assert (it["product"], it["months"], it["price_rub"]) == ("UA-P3-PS5-D-EA-12", 6, 1990)
        assert cards.ps_cover_texts(dict(it))["big"] == "6 МЕСЯЦЕВ" and cards.ps_cover_texts(dict(it))["badge"] == "1990 ₽"
        run(d.execute("DELETE FROM cards.items WHERE id=$1", it["id"]))
        assert "Xbox" in post(product="UA-P3-PS5-D-EA", months=12, title="Xbox и PS Plus Deluxe PS5 12 мес").json()["detail"]
        assert post(product="UA-P3-PS5-D-EA", months=12, title="Подписка на 12 месяцев").status_code == 400
        run(d.execute("UPDATE ps.skus SET show='off' WHERE sku='UA-P3-PS4-X-12'"))
        assert post(product="UA-P3-PS4-X", months=12).status_code == 400
        assert c.post("/api/cards/new", json={"shop": "GameNonStop", "product": "console", "months": 12, "title": T}).status_code == 400
        r = ok(post(product="UA-P3-PS5-D-EA", months=12, occasion="Новый год", highlight="Гарантия", photos=2))
        it = run(d.fetchrow("SELECT * FROM cards.items WHERE id=$1", r["ids"][0]))
        assert (it["plat"], it["price_rub"], it["months"]) == ("ps", 3690, 12) and it["ad_key"].startswith("GNS-PS-")
        for _ in range(20):
            if not run(cards.gen_step(d, LLM(), object(), "gpt-image-2")):
                break
        it = run(d.fetchrow("SELECT * FROM cards.items WHERE id=$1", r["ids"][0]))
        assert (it["status"], it["title"], it["product"]) == ("draft", T, "UA-P3-PS5-D-EA-12")
        sys_, task = tasks[-1]
        assert len(tasks) == 2 and "Xbox" in task["ошибка_прошлого_ответа"]          # описание с Xbox — переписала
        assert "PlayStation Plus" in sys_ and "Слово Xbox не пиши" in sys_ and "title" not in task["верни"]
        assert task["название"].startswith(T) and "avoid" not in task
        assert "резервный код" in task["образец"]["text"] and "PlayStation 5" in task["образец"]["text"]
        # без пошаговой инструкции консоли и без «клиента» — 25.12 нейросеть переписывала их в объявление
        assert "общий доступ" in task["образец"]["text"] and "Вы добавляете" in task["образец"]["text"]
        assert "клиент" not in task["образец"]["text"].lower() and "1️⃣" not in task["образец"]["text"]
        assert "Правила: Игры скачиваем" in task["образец"]["text"] and len(task["образец"]["text"]) < 1200
        assert task["товар"] == "PS Plus Deluxe + EA Play · PS5 · 12 мес" and task["подарок"] == ""
        assert len(prompts) == 2 and all("PlayStation-style" in p and "Xbox Wireless" not in p for p in prompts)
        assert "\"PS PLUS DELUXE\"" in prompts[0] and "\"+ EA PLAY\"" in prompts[0]
        o = ok(c.get("/api/cards?plat=ps"))
        assert [i["id"] for i in o["items"]] == r["ids"] and o["items"][0]["photos"][0]["role"] == "cover"
        # выкладка: в фиде ГНС — поля PlayStation
        ok(c.post(f"/api/cards/{r['ids'][0]}/approve?plat=ps", json={}))
        run(cards.publish(d, "GameNonStop", run(cards.settings(d))))
        ad = [a for a in ET.fromstring(world["bucket"]["f/GNS.xml"]).findall("Ad") if a.findtext("Id") == it["ad_key"]][0]
        assert (ad.findtext("SubscriptionType"), ad.findtext("Platform"), ad.findtext("Price")) == ("PlayStation Plus", "PlayStation 5", "3690")
        assert ad.findtext("Title") == T and ad.find("Localization") is None

