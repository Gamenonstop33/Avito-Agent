"""Вкладка «Карточки» (24.12, Леонид: «инструмент в панели, чтобы задавать промт и кол-во объявлений, чтобы Макс мог из
панели создавать всё сам»). Умолчания — Леонид и Макс 24.12.

1. Форма: магазин, товар и срок (цена — из прайса магазина), повод, что выделить, город, сколько объявлений, сколько фото
   на тест (по умолчанию 2 — Макс: «если тест, одну-две фото и смотреть»), пожелания.
2. Фоном (gen_loop): текст пишет DeepSeek по образцу лучшего действующего объявления этого товара (только его факты),
   фото рисует gpt-image-2 (OpenAI через прокси запасной нейросети, LLM_BACKUP_*) в стиле наборов Макса (data/cards/refs).
   Лимит трат на картинки в день (МСК) — в настройках, по умолчанию $10. Цена картинки берётся из usage ответа.
3. Черновик обязательно смотрит человек: правит текст, перерисовывает фото, жмёт «Выложить» (сейчас или с даты).
4. Выкладка (work_loop): в фид идут действующие объявления автозагрузки (по /core/v1/items, названия и цены — текущие)
   плюс одобренные новые, без снимаемых. Фид кладётся в бакет по тому же адресу, что в профиле автозагрузки, дальше
   POST /autoload/v1/upload (не чаще раза в час). Старые закрытые объявления в фид не попадают: Avito их опубликовал бы
   заново, с оплатой. После загрузки смотрим списания по новым: разовая оплата (не из пакета) — пауза выкладок и
   сообщение админам («по умолчанию только в пакет»).
5. Ведение, правило Макса 24.12:
   - первые 2 дня — 4 ₽;
   - контакт и больше 10 просмотров — 9 ₽ (8–10) и догружаем остальные фото;
   - от 20 просмотров и больше 2 контактов — 18 ₽ (16–20);
   - без контактов: потрачено 500 ₽ или прошло 3 дня — снимаем (Леонид: «снимается само»).
   Ставку поменяли руками — дальше её не трогаем. 2+ продажи за 30 дней — объявление дальше ведёт биддер.
6. PlayStation (25.12, Леонид: «сделай все, чтобы запустится сразу после инфы от него»): тот же экран и тот же путь, что у
   Xbox (?plat=ps). Товар — позиция кабинета PS (ps.skus, без скрытых), цена — его прайс, срок — срок позиции. Поля Avito —
   из справочника автозагрузки (Игры для приставок → Подписка → PlayStation Plus, платформа PS4/PS5), контакты и вид
   объявления — с объявления того же магазина. Название обязательно с PS и без Xbox — по нему бот и разделы PS узнают
   объявление (ps_bot.is_ps_title, psdb). Факты для текста — из кабинета PS (суть подключения и правила; пошаговая
   инструкция консоли — только в чат после оплаты), образца на Avito нет. Описание PS — до 2000 знаков.
   Ведение ставок — то же правило Макса; биддер PS не ведёт, поэтому передачи биддеру у PS нет (продажи PS не в panel.sales)."""
import asyncio
import base64
import hashlib
import html
import io
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from services.panel import analytics, bidder, mirror
from services.panel.analytics import SHOPS
from services.panel.deps import db, user
from shared import alerts
from shared.config import env

log = logging.getLogger("cards")
router = APIRouter(prefix="/api/cards")
MSK = timezone(timedelta(hours=3))
ROOT = Path(__file__).resolve().parents[2] / "data" / "cards"
CODE = {"GameNonStop": "GNS", "PREMIUM MARKET": "PM"}
# PlayStation: значения полей — GET /autoload/v1/user-docs/node/igry_dlia_pristavok/fields (25.12); локализация необязательна
PS_FEED = {"Category": "Игры, приставки и программы", "GoodsType": "Игры для приставок", "Type": "Подписка",
           "EditionType": "Цифровой", "SubscriptionType": "PlayStation Plus", "Localization": None}
PS_PLATFORM = {"ps4": "PlayStation 4", "ps5": "PlayStation 5"}
PS_RX = re.compile(r"(?i)playstation|play\s*station|(?<![a-zа-я])ps\s*[45](?!\d)|ps\s*plus|плейст[еэ]йш")   # = ps_bot.PS_TITLE
XBOX_RX = re.compile(r"(?i)xbox|x\s*box|иксбокс")                                                       # = psdb.NOT_PS
PS_DESC_MAX = 2000                   # знаков: просим 700–1500; 25.12 без ограничения вышло 2500 с инструкцией консоли
PREFIX = {shop: prefix for shop, _, _, prefix in SHOPS}
CATALOG = {shop: cat for shop, _, cat, _ in SHOPS}
HOST = "storage.yandexcloud.net"
OPENAI = "https://api.openai.com/v1"
EST_PHOTO = 0.18                                  # $ за картинку 1536x1024 high с образцом (24.12: 5488 + 1452 + ~250 ток.)
PRICE_OUT, PRICE_IMG_IN, PRICE_TEXT_IN = 30e-6, 8e-6, 5e-6   # $ за токен gpt-image-2
ROLES = ["cover", "gift", "profile", "guarantee", "howto"]
ROLE_NAME = {"cover": "обложка", "gift": "подарок / сюжет", "profile": "свой профиль", "guarantee": "гарантия", "howto": "как купить"}
HL_ROLE = {"Подарок": "gift", "Гарантия": "guarantee", "Подключение за 5 минут": "profile", "Скидка": "howto"}
REFS = {"GNS": {"cover": "PHOTO_02.png", "gift": "PHOTO_06.png", "profile": "PHOTO_04.png", "guarantee": "PHOTO_08.png",
                "howto": "PHOTO_09.png"},
        "PM": {"cover": "PHOTO_10.png", "gift": "PHOTO_05.png", "profile": "PHOTO_03.png", "guarantee": "PHOTO_08.png",
               "howto": "PHOTO_09.png"}}
PALETTE = {"GNS": "Palette: deep violet and purple with bright gold/yellow neon accents, dark glossy stage. ",
           "PM": "Palette: emerald green neon on a dark evening mountain forest background. "}
BRAND = {"GNS": "GameNonStop", "PM": "Premium Market"}
THEME = {
    "Новый год": "New Year winter holiday theme: soft falling snow, warm fairy-light garlands, a few wrapped gift boxes "
                 "with ribbons, small fir branches, festive but premium and clean, not cluttered. ",
    "23 февраля": "February 23 (Defender of the Fatherland Day) greeting theme: deep navy and steel-blue accents, subtle "
                  "gold stars, a few wrapped gift boxes with dark ribbons; no weapons, no military vehicles, no flags. ",
    "8 марта": "March 8 (International Women's Day) spring theme: tulips and mimosa sprigs, soft spring light, a few gift "
               "boxes with satin ribbons, elegant and clean. ",
    "Без повода": "No holiday decorations: clean premium gaming showcase. ",
}
RIBBON = {"Новый год": "НОВОГОДНЕЕ ПРЕДЛОЖЕНИЕ", "23 февраля": "ПОДАРОК К 23 ФЕВРАЛЯ", "8 марта": "ПОДАРОК К 8 МАРТА",
          "Без повода": ""}
COMMON = ("Use the attached image only as a brand style reference (color palette, glossy 3D neon look, bold typography "
          "weight). Create a NEW advertising image for an online marketplace listing, landscape. All text must be in "
          "Russian, spelled EXACTLY as given in quotes, large, bold and perfectly legible; do not add any other words, "
          "letters, logos with text, watermarks or small gibberish labels anywhere. Keep all text and the main objects "
          "inside the central 80% of the width; nothing important near the left or right edges. No people. Any gamepad "
          "shown MUST be a black Xbox Wireless Controller: asymmetric offset thumbsticks (left stick high, D-pad low-left), "
          "colored A B X Y buttons on the right, round Xbox guide button on top; never a PlayStation-style controller with "
          "symmetric sticks, never a touchpad. ")
COMMON_PS = COMMON.split(" Any gamepad shown MUST")[0] + (
    " Any gamepad shown MUST be a modern PlayStation-style wireless controller: symmetric thumbsticks, a touchpad in the "
    "center, shape buttons on the right; never an Xbox controller. No PlayStation or Sony logos. ")
DEFAULTS = {
    "day_limit_usd": 10,                     # Леонид 24.12: «лимит на генерацию в день, по умолчанию 10$ (~11 объявлений)»
    "test_photos": 2, "full_photos": 5,      # Макс 24.12: тест — 1–2 фото, «стрельнуло» — догружаем
    "occasions": ["Новый год", "23 февраля", "8 марта", "Без повода"],
    "highlights": ["Подарок", "Скидка", "Гарантия", "Подключение за 5 минут"],
    "products": ["console", "pc", "personal"],
    "cities": {"GameNonStop": [""], "PREMIUM MARKET": ["Москва"]},   # «как сейчас»: у ГНС адреса почти нигде нет
    "start_bid": 4, "start_hours": 48,       # Макс 24.12: «в начале его само авито продвигает два дня — 4 руб»
    "t1_views": 10, "t1_contacts": 1, "t1_bid": 9,       # «контакт и выше 10 просмотров — 8–10 руб»
    "t2_views": 20, "t2_contacts": 3, "t2_bid": 18,      # «20 просмотров и больше 2 контактов — от 16 до 20 руб»
    "stop_spend": 500, "stop_hours": 72,     # Макс: «500 руб достаточно понять»; Леонид: «нет контактов за 3 дня — снимается»
    "handoff_sales": 2,                      # 2+ продажи за 30 дней — дальше биддер, как остальные
    "paused": False,                         # платное размещение (не из пакета) — выкладки на паузе
    "max_drop": 10,                          # больше закрытых в Avito за раз — не выкладываем, пусть посмотрит человек
}
SCHEMA = """
CREATE SCHEMA IF NOT EXISTS cards;
CREATE TABLE IF NOT EXISTS cards.settings (
    key text PRIMARY KEY, value jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(), updated_by text);
CREATE TABLE IF NOT EXISTS cards.items (
    id bigserial PRIMARY KEY,
    shop text NOT NULL,
    ad_key text UNIQUE,                       -- Id в фиде автозагрузки
    product text NOT NULL, months int NOT NULL, price_rub int NOT NULL,
    occasion text, highlight text, wishes text, city text,
    title text, description text, texts jsonb,
    photos_planned int NOT NULL DEFAULT 2,
    status text NOT NULL DEFAULT 'queued',    -- queued generating limit draft approved publishing live removing removed failed
    publish_at timestamptz,
    need_upload boolean NOT NULL DEFAULT false,   -- живое объявление изменилось (фото, текст) — в следующий фид
    avito_id bigint, url text,
    published_at timestamptz, removed_at timestamptz, reason text, error text,
    bid numeric(10,2), bid_manual boolean NOT NULL DEFAULT false, stage text,
    upload_id bigint,
    created_by text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS cards.photos (
    id bigserial PRIMARY KEY,
    item_id bigint NOT NULL REFERENCES cards.items ON DELETE CASCADE,
    n int NOT NULL, role text NOT NULL,
    note text, prompt text, path text, url text,
    status text NOT NULL DEFAULT 'queued',    -- queued generating ready failed
    cost_usd numeric(10,4) NOT NULL DEFAULT 0, error text,
    done_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (item_id, n));
CREATE TABLE IF NOT EXISTS cards.uploads (
    id bigserial PRIMARY KEY, shop text NOT NULL, at timestamptz NOT NULL DEFAULT now(),
    prev_upload bigint, upload_id bigint, status text NOT NULL DEFAULT 'sent',   -- sent done failed
    ads int, new_keys text[], removed_keys text[], fees jsonb, note text, done_at timestamptz);
CREATE TABLE IF NOT EXISTS cards.log (
    id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), who text, what text, ref text, detail jsonb);
-- правка действующих объявлений из кабинета (adedit.py): null — поле не меняем; images — [{"url"} | {"photo": id}]
CREATE TABLE IF NOT EXISTS cards.edits (
    id bigserial PRIMARY KEY, shop text NOT NULL, avito_id bigint NOT NULL, ad_key text NOT NULL,
    title text, description text, price int, images jsonb,
    status text NOT NULL DEFAULT 'pending',   -- pending sent done failed
    upload_id bigint, error text, created_by text,
    created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), done_at timestamptz);
CREATE UNIQUE INDEX IF NOT EXISTS edits_pending ON cards.edits (avito_id) WHERE status = 'pending';
-- 25.12: карточки PlayStation — тот же путь, товар — позиция ps.skus
ALTER TABLE cards.items ADD COLUMN IF NOT EXISTS plat text NOT NULL DEFAULT 'xbox';
CREATE TABLE IF NOT EXISTS cards.edit_photos (
    id bigserial PRIMARY KEY, shop text NOT NULL, path text NOT NULL, url text, created_by text,
    created_at timestamptz NOT NULL DEFAULT now());
"""


# ---------- чистые правила (tests/test_cards.py) ----------

def months_text(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} месяц"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return f"{n} месяца"
    return f"{n} месяцев"


def photo_cost(usage: dict | None) -> float:
    if not usage:
        return EST_PHOTO
    det = usage.get("input_tokens_details") or {}
    img, text = det.get("image_tokens"), det.get("text_tokens")
    if img is None and text is None:
        img, text = 0, usage.get("input_tokens") or 0
    return round((usage.get("output_tokens") or 0) * PRICE_OUT + (img or 0) * PRICE_IMG_IN + (text or 0) * PRICE_TEXT_IN, 4)


def roles_for(highlight: str | None, n: int) -> list[str]:
    first = HL_ROLE.get(highlight or "", "profile")
    order = ["cover", first] + [r for r in ROLES if r not in ("cover", first)]
    return order[:max(1, min(n, len(ROLES)))]


def product_of(title: str) -> str:
    t = (title or "").lower()
    if re.search(r"(ваш|свой|личн)\w*\s+(аккаунт|профил)|на ваш", t):
        return "personal"
    if re.search(r"(?<![а-яa-z])(пк|pc)(?![а-яa-z])|компьютер", t) and not re.search(r"xbox one|series|консол|xbox и", t):
        return "pc"
    return "console"


def is_ps_title(title: str) -> bool:
    return bool(title and PS_RX.search(title) and not XBOX_RX.search(title))


def title_error(title: str, plat: str) -> str | None:
    """Название пишет Макс (26.12, Леонид: «название товаров макс пишет сам»): бот и разделы PS узнают объявление по нему."""
    if not 10 <= len(title) <= 50:
        return "название — от 10 до 50 знаков"
    if plat == "ps" and not is_ps_title(title):
        return "в названии нужно PS Plus, PS4 или PS5 и без слова Xbox — иначе бот не узнает объявление"
    if plat != "ps" and is_ps_title(title):
        return "это название PlayStation — такое объявление делайте в разделе PlayStation"
    return None


CAP_TAIL = re.compile(r"(?i)(?:\s+(?:и|а|но|или|в|во|с|со|на|для|от|по|к|ко|у|о|об|из|за|без|до|не))+$")
CAP = {"title": 30, "sub": 50}        # подписи картинок: просим 26 / 45, длиннее — переспрашиваем, потом подрезаем


def fit(s: str, n: int) -> str:
    """Подпись на картинку не длиннее n и без обрубка в конце (25.12: срез по 50 символам дал «…трофеи и сохранения с»):
    режем по смысловой границе (тире, запятая), иначе по слову, висящие предлоги и союзы убираем."""
    s = re.sub(r"\s+", " ", s or "").strip()
    if len(s) <= n:
        return s
    head = s[:n + 1]
    for sep in (" — ", " – ", " - ", ", ", "; ", ": ", ". "):
        k = head.rfind(sep)
        if k >= n // 2:
            return CAP_TAIL.sub("", s[:k]).rstrip(" ,;:—–-.")
    k = head.rfind(" ")
    return CAP_TAIL.sub("", s[:k] if k > 0 else s[:n]).rstrip(" ,;:—–-.")


def ps_rules_text(rules: str) -> str:
    """Правила из кабинета PS одной строкой: только пункты списка, без заголовка «для клиента» и эмодзи."""
    rx = re.compile(r"^\s*(?:[•*\-–—]|\d+[.)])\s+")
    pts = [rx.sub("", line).strip().rstrip(".") for line in (rules or "").splitlines() if rx.match(line)]
    pts = [p if i == 0 else p[:1].lower() + p[1:] for i, p in enumerate(pts)]
    return "; ".join(pts) + "." if pts else plain(rules)


def ps_console(sku: str) -> str:
    """UA-P3-PS5-D-EA-12 → ps5 (shared.ps.sku)."""
    m = re.search(r"-(PS[45])-", sku or "")
    if not m:
        raise ValueError(f"не понял консоль в позиции «{sku}»")
    return m.group(1).lower()


def ps_tariff(sku: str) -> tuple[str, bool]:
    m = re.search(r"-PS[45]-([A-Z])(-EA)?-", sku or "")
    tariff = {"D": "deluxe", "X": "extra", "E": "essential"}.get(m.group(1) if m else "")
    if not tariff:
        raise ValueError(f"не понял тариф в позиции «{sku}»")
    return tariff, bool(m.group(2))


ALLOWED_TAGS = {"p", "br", "strong", "em", "ul", "ol", "li"}


def clean_html(s: str) -> str:
    """Только теги, которые понимает Avito; атрибуты — прочь."""
    s = re.sub(r"<\s*(script|style)[^>]*>.*?<\s*/\s*\1\s*>", "", s or "", flags=re.S | re.I)

    def tag(m):
        close, name = m.group(1), m.group(2).lower()
        if name == "b":
            name = "strong"
        if name == "i":
            name = "em"
        if name not in ALLOWED_TAGS:
            return ""
        return f"<{'/' if close else ''}{name}{' /' if name == 'br' and not close else ''}>".replace(" />", ">")
    return re.sub(r"<\s*(/?)\s*([a-zA-Z0-9]+)[^>]*>", tag, s).strip()


def plain(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def decide(c: dict, st: dict, now: datetime, cfg: dict) -> dict:
    """Что делать с живой новой карточкой. c: published_at, photos, photos_full, bid (наша последняя), bid_manual;
    st: views, contacts, spend, sales30, cur_bid (в Avito сейчас)."""
    age = (now - c["published_at"]).total_seconds() / 3600
    out = {"bid": None, "more_photos": False, "remove": None, "stage": "старт", "manual": False}
    if st.get("sales30", 0) >= cfg["handoff_sales"]:
        out["stage"] = "ведёт биддер"
        return out
    if st["contacts"] == 0 and (st["spend"] >= cfg["stop_spend"] or age >= cfg["stop_hours"]):
        out["remove"] = (f"нет контактов, потрачено {st['spend']:.0f} ₽" if st["spend"] >= cfg["stop_spend"]
                         else f"нет контактов за {cfg['stop_hours'] // 24} дня")
        out["stage"] = "снять"
        return out
    if st["views"] >= cfg["t2_views"] and st["contacts"] >= cfg["t2_contacts"]:
        out.update(bid=float(cfg["t2_bid"]), stage="разгон")
    elif st["contacts"] >= cfg["t1_contacts"] and st["views"] > cfg["t1_views"]:
        out.update(bid=float(cfg["t1_bid"]), stage="есть отклик")
    else:
        out.update(bid=float(cfg["start_bid"]), stage="старт" if age < cfg["start_hours"] else "ждём контакт")
    if out["stage"] in ("есть отклик", "разгон") and c["photos"] < c["photos_full"]:
        out["more_photos"] = True
    manual = c.get("bid_manual") or (c.get("bid") is not None and st.get("cur_bid") is not None
                                     and abs(float(st["cur_bid"]) - float(c["bid"])) >= 0.5)
    if manual:
        out.update(bid=None, manual=True)
    elif st.get("cur_bid") is not None and out["bid"] is not None and abs(float(st["cur_bid"]) - out["bid"]) < 0.5:
        out["bid"] = None                                     # уже стоит
    return out


FEED_ORDER = ["Id", "ListingFee", "AvitoId", "ManagerName", "ContactPhone", "Address", "Title", "Description",
              "ContactMethod", "Category", "Price", "GoodsType", "AdType", "Condition", "MultiItem", "EditionType", "Type",
              "SubscriptionPeriod", "SubscriptionType", "Platform", "Localization", "Images"]
COPY_TAGS = ["ManagerName", "ContactPhone", "ContactMethod", "Category", "GoodsType", "AdType", "Condition", "EditionType",
             "Type", "SubscriptionType", "Platform", "Localization"]


def _set(ad: ET.Element, tag: str, value: str | None) -> None:
    el = ad.find(tag)
    if value in (None, ""):
        if el is not None:
            ad.remove(el)
        return
    if el is None:
        el = ET.Element(tag)
        pos = FEED_ORDER.index(tag) if tag in FEED_ORDER else len(FEED_ORDER)
        idx = next((i for i, ch in enumerate(list(ad)) if ch.tag in FEED_ORDER and FEED_ORDER.index(ch.tag) > pos), len(ad))
        ad.insert(idx, el)
    el.text = value


def _images(ad: ET.Element, urls: list[str]) -> None:
    old = ad.find("Images")
    if old is not None:
        ad.remove(old)
    im = ET.SubElement(ad, "Images")
    for u in urls:
        ET.SubElement(im, "Image", url=u)


def template(root: ET.Element, product: str) -> ET.Element | None:
    """Образец полей для нового объявления: действующее объявление того же товара (подписка Game Pass, Series X)."""
    ads = [a for a in root.findall("Ad") if product_of(a.findtext("Title") or "") == product]
    ads.sort(key=lambda a: (a.findtext("SubscriptionType") != "Xbox Game Pass", a.findtext("Platform") != "Xbox Series X",
                            a.find("ManagerName") is None))
    return ads[0] if ads else None


def shop_template(root: ET.Element) -> ET.Element | None:
    """Для PlayStation: контакты и вид объявления — с любого объявления магазина (поля товара — PS_FEED)."""
    ads = sorted(root.findall("Ad"), key=lambda a: (a.find("ManagerName") is None, a.find("ContactPhone") is None,
                                                   a.findtext("Category") != PS_FEED["Category"]))
    return ads[0] if ads else None


def ps_fields(sku: str) -> dict:
    return {**PS_FEED, "Platform": PS_PLATFORM[ps_console(sku)]}


def new_ad(tpl: ET.Element, c: dict, over: dict | None = None) -> ET.Element:
    ad = ET.Element("Ad")
    vals = {t: tpl.findtext(t) for t in COPY_TAGS}
    vals.update(over or {})
    vals.update(Id=c["ad_key"], ListingFee="Package", Title=c["title"], Description=c["description"],
                Price=str(c["price_rub"]), MultiItem="Нет", SubscriptionPeriod=months_text(c["months"]),
                Address=c.get("city") or None, ContactMethod="В сообщениях")
    for t in FEED_ORDER:
        if t == "Images":
            _images(ad, c["images"])
        elif vals.get(t) not in (None, ""):
            ET.SubElement(ad, t).text = str(vals[t])
    return ad


def build_feed(old_xml: bytes, active: dict[int, dict], id_map: dict[str, int], remove: set[str],
               ours: dict[str, dict], new: list[dict], edits: dict[str, dict] | None = None) -> tuple[bytes, dict]:
    """Новый фид магазина. active — действующие объявления Avito {avito_id: {title, price}}; id_map — Id из фида → avito_id
    (для строк без AvitoId); remove — Id, которые снимаем; ours — наши живые карточки {Id: {title, description, price_rub,
    images}} (правки из кабинета); new — одобренные новые (поля как в new_ad + product); edits — правки действующих
    объявлений из кабинета {Id: {title, description, price, images}}, None — поле не трогаем (adedit.py).
    Строка остаётся, только если объявление сейчас активно: закрытые и истёкшие не воскрешаем (с оплатой)."""
    root = ET.fromstring(old_xml)
    out = ET.Element("Ads", dict(root.attrib) or {"formatVersion": "3", "target": "Avito.ru"})
    st = {"kept": [], "dropped": [], "removed": [], "changed": [], "added": []}
    for ad in root.findall("Ad"):
        aid = ad.findtext("Id") or ""
        av = ad.findtext("AvitoId")
        av = int(av) if av and av.strip().isdigit() else id_map.get(aid)
        if aid in remove:
            st["removed"].append(aid)
            continue
        if aid not in ours and (av is None or av not in active):
            st["dropped"].append(aid)                 # закрыто или истекло в Avito — не воскрешаем
            continue
        if aid in ours:
            o = ours[aid]
            for tag, v in (("Title", o["title"]), ("Description", o["description"]), ("Price", str(o["price_rub"]))):
                if (ad.findtext(tag) or "") != v:
                    _set(ad, tag, v)
                    st["changed"].append((aid, tag))
            if [i.get("url") for i in ad.findall("Images/Image")] != o["images"]:
                _images(ad, o["images"])
                st["changed"].append((aid, "Images"))
        else:
            cur = active[av]
            for tag, key in (("Title", "title"), ("Price", "price")):
                v = cur.get(key)
                if v not in (None, "") and (ad.findtext(tag) or "") != str(v):
                    _set(ad, tag, str(v))
                    st["changed"].append((aid, tag))
        e = (edits or {}).get(aid)
        if e:
            for tag, key in (("Title", "title"), ("Description", "description"), ("Price", "price")):
                if e.get(key) not in (None, "") and (ad.findtext(tag) or "") != str(e[key]):
                    _set(ad, tag, str(e[key]))
                    st["changed"].append((aid, tag))
            if e.get("images") and [i.get("url") for i in ad.findall("Images/Image")] != e["images"]:
                _images(ad, e["images"])
                st["changed"].append((aid, "Images"))
        out.append(ad)
        st["kept"].append(aid)
    for c in new:
        ps_ = c.get("plat") == "ps"
        tpl = shop_template(root) if ps_ else template(root, c["product"])
        if tpl is None:
            raise ValueError(f"в фиде нет образца для товара «{c['product']}»")
        out.append(new_ad(tpl, c, ps_fields(c["product"]) if ps_ else None))
        st["added"].append(c["ad_key"])
    ids = [a.findtext("Id") for a in out.findall("Ad")]
    if len(ids) != len(set(ids)):
        raise ValueError("в фиде повторяются Id")
    ET.indent(out)
    buf = io.BytesIO()
    ET.ElementTree(out).write(buf, encoding="utf-8", xml_declaration=True)
    return buf.getvalue(), st


# ---------- настройки, журнал ----------

async def settings(d) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    for r in await d.fetch("SELECT key, value FROM cards.settings"):
        v = r["value"]
        cfg[r["key"]] = json.loads(v) if isinstance(v, str) else v
    return cfg


async def put_setting(d, key: str, value, who: str) -> None:
    await d.execute("INSERT INTO cards.settings (key, value, updated_by) VALUES ($1, $2::jsonb, $3) ON CONFLICT (key) DO "
                    "UPDATE SET value=EXCLUDED.value, updated_at=now(), updated_by=EXCLUDED.updated_by",
                    key, json.dumps(value, ensure_ascii=False), who)


async def note(d, who: str, what: str, ref, detail: dict | None = None) -> None:
    await d.execute("INSERT INTO cards.log (who, what, ref, detail) VALUES ($1,$2,$3,$4::jsonb)", who, what, str(ref),
                    json.dumps(detail or {}, ensure_ascii=False, default=str))


async def spent_today(d) -> float:
    start = datetime.now(MSK).replace(hour=0, minute=0, second=0, microsecond=0)
    return float(await d.fetchval("SELECT coalesce(sum(cost_usd), 0) FROM cards.photos WHERE done_at >= $1", start))


# ---------- генерация ----------

def ref_image(code: str, role: str) -> bytes:
    p = ROOT / "refs" / code / REFS[code][role]
    if not p.exists():
        raise RuntimeError(f"нет образца стиля {p.relative_to(ROOT.parent)}")
    return p.read_bytes()


async def reference_ad(d, shop: str, product: str) -> dict | None:
    """Лучшее по контактам за 30 дней действующее объявление этого товара — образец фактов для текста."""
    rows = await d.fetch(
        "SELECT a.item_id, a.title, coalesce(sum(i.contacts), 0) AS c FROM panel.avito_ads a LEFT JOIN panel.avito_items_daily i "
        "ON i.item_id = a.item_id AND i.day >= current_date - 30 WHERE a.shop=$1 AND a.status='active' "
        "GROUP BY 1, 2 ORDER BY c DESC", shop)
    ids = [r["item_id"] for r in rows if product_of(r["title"] or "") == product]
    if not ids:
        return None
    try:
        feed = await current_feed(shop)
    except Exception as e:
        log.warning("карточки %s: фид для образца недоступен: %s", shop, e)
        return None
    by_av = {a.findtext("AvitoId"): a for a in feed.findall("Ad")}
    for i in ids:
        a = by_av.get(str(i))
        if a is not None and a.findtext("Description"):
            return {"item_id": i, "title": a.findtext("Title"), "text": plain(a.findtext("Description"))[:3000]}
    return None


async def ps_reference(d, sku: str, months: int = 12) -> dict:
    """Образец фактов для текста PS: объявлений PS на Avito нет — факты из кабинета PS (как подключаем, правила)."""
    # 25.12: пошаговую инструкцию консоли сюда не кладём — нейросеть переписывала её в объявление целиком (2500 знаков,
    # «клиент добавляет…»); инструкция уходит в чат после оплаты, в объявлении — суть подключения и правила, на «вы»
    from shared import ps
    console = ps_console(sku)
    tariff, ea = ps_tariff(sku)
    rules = await d.fetchval("SELECT text FROM ps.templates WHERE code='rules'") or ps.RULES
    games = await d.fetchval("SELECT count(*) FROM ps.games") if await d.fetchval("SELECT to_regclass('ps.games')") else 0
    what = {"deluxe": "всё из Extra (каталог игр PS4 и PS5, сетевая игра) плюс каталог классики и пробные версии новинок",
            "extra": "каталог игр PS4 и PS5 и сетевая игра", "essential": "сетевая игра и игры месяца"}[tariff]
    facts = [f"Тариф {ps.TARIFF_NAME[tariff]}{' + EA Play (каталог игр EA)' if ea else ''}: {what}.",
             f"Консоль: {console.upper()}. Регион аккаунта: Украина.",
             "Как подключаем: после оплаты сразу в чат приходят логин, пароль и резервный код аккаунта с подпиской. "
             "Вы добавляете этот аккаунт на свою консоль и включаете на нём общий доступ к консоли, скачиваете игры с него "
             "и играете со своего личного аккаунта (сохранения и трофеи — на вашем). "
             f"Пошаговая инструкция для {PS_PLATFORM[console]} приходит в чат вместе с данными.",
             "Правила: " + ps_rules_text(rules)]
    if games and tariff != "essential":
        facts.append(f"В каталоге Extra сейчас около {games // 10 * 10} игр.")
    return {"item_id": None, "title": ps.title(console, tariff, ea, months), "text": plain("\n".join(facts))[:3000]}


async def product_info(d, shop: str, product: str) -> dict:
    r = await d.fetchrow(f"SELECT title, note FROM {CATALOG[shop]}.products WHERE code=$1", product)
    if not r:
        raise HTTPException(400, "нет такого товара в прайсе")
    note_ = (r["note"] or "").split(";")[0].strip()          # «Игра в подарок от 10 мес» — без розыгрыша с подстановкой
    return {"title": re.sub(r"^[^\wА-Яа-я]+", "", r["title"] or "").strip(), "note": note_ if "{" not in note_ else ""}


def ps_cover_texts(c: dict) -> dict:
    tariff, ea = ps_tariff(c["product"])
    tag = "+ EA PLAY" if ea else ""
    if c.get("highlight") == "Скидка":
        tag = f"{round(c['price_rub'] / c['months'])} ₽ В МЕСЯЦ"
    return {"ribbon": RIBBON.get(c.get("occasion") or "", ""), "title": f"PS PLUS {tariff.upper()}",
            "sub": ps_console(c["product"]).upper(), "big": months_text(c["months"]).upper(), "badge": f"{c['price_rub']} ₽",
            "tag": tag}


def cover_texts(c: dict, product: str, gift: bool) -> dict:
    sub = {"pc": "ДЛЯ ПК", "personal": "НА ВАШ АККАУНТ"}.get(product, "")
    tag = "+ ИГРА В ПОДАРОК" if gift else ""
    if c.get("highlight") == "Скидка":
        tag = f"{round(c['price_rub'] / c['months'])} ₽ В МЕСЯЦ"
    return {"ribbon": RIBBON.get(c.get("occasion") or "", ""), "title": "XBOX GAME PASS ULTIMATE", "sub": sub,
            "big": months_text(c["months"]).upper(), "badge": f"{c['price_rub']} ₽", "tag": tag}


def photo_prompt(code: str, role: str, c: dict, texts: dict, note_: str | None = None) -> str:
    theme = THEME.get(c.get("occasion") or "", f"Gentle festive mood for the occasion «{c.get('occasion')}», "
                                                f"premium and clean, not cluttered. ")
    q = lambda s: f"\"{s}\""
    if role == "cover":
        t = texts["cover"]
        parts = []
        if t["ribbon"]:
            parts.append(f"a small red-gold ribbon on top with {q(t['ribbon'])}")
        parts.append(f"main title {q(t['title'])}")
        if t["sub"]:
            parts.append(f"under it {q(t['sub'])}")
        parts += [f"very large {q(t['big'])}", f"a bright price badge {q(t['badge'])}"]
        if t["tag"]:
            parts.append(f"a gold tag {q(t['tag'])}")
        parts.append(f"a small line at the bottom {q(BRAND[code])}")
        body = "Text layout: " + "; ".join(parts) + "."
    elif role == "howto":
        body = ("Title \"КАК КУПИТЬ\" and three numbered panels in a row: \"1 НАПИШИТЕ В ЧАТ\", \"2 ВЫБЕРИТЕ СРОК\", "
                "\"3 ИГРАЙТЕ\".")
    else:
        t = texts.get(role) or {}
        scene = {"gift": "A big open gift box with a gamepad inside." if (c.get("occasion") or "Без повода") != "Без повода"
                 else "A TV showing colorful game worlds and a gamepad on a cozy sofa.",
                 "profile": "A console with a profile icon and a stopwatch.",
                 "guarantee": "A glossy shield with a check mark and five stars."}[role]
        body = f"{scene} Text: large title {q(t.get('title', ''))}" + (f" and below a smaller line {q(t['sub'])}" if t.get("sub") else "") + "."
    extra = f" Extra wishes from the shop owner (follow them unless they break the rules above): {note_}." if note_ else ""
    return (COMMON_PS if c.get("plat") == "ps" else COMMON) + theme + PALETTE[code] + body + extra


TEXT_SYS = ("Ты пишешь объявления для Avito, магазин подписок Xbox «{brand}». По-русски, живо и по делу, без воды и без "
            "КАПСЛОКА в тексте (кроме коротких заголовков абзацев). Факты бери ТОЛЬКО из образца и вводных: не придумывай "
            "условий, гарантий, цифр, отзывов, игр, сроков и бонусов, которых там нет. Не упоминай другие магазины, ссылки, "
            "телефоны, мессенджеры. Отвечай JSON.")


TEXT_SYS_PS = TEXT_SYS.replace("магазин подписок Xbox", "магазин подписок PlayStation Plus") + (
    " Слово Xbox не пиши нигде.")


async def write_text(llm, c: dict, info: dict, ref: dict | None, avoid: list[str], gift: bool) -> dict:
    ps_ = c.get("plat") == "ps"
    own = c.get("title")                 # 26.12: название пишет Макс — нейросеть пишет только описание и подписи под него
    want = {
        "title": ("название объявления, до 50 символов, с «PS Plus», тарифом, консолью (PS4 или PS5) и сроком; без слова "
                  "Xbox; не повторяй названия из avoid") if ps_ else
                 "название объявления, до 50 символов, с «Xbox Game Pass Ultimate» и сроком; не повторяй названия из avoid",
        "description_html": ("описание 700–1500 знаков; теги только <p>, <br>, <strong>, <em>, <ul>, <li>; обязательно полная "
                             "цена за весь срок и срок; как подключаем и гарантия — по образцу; в конце — «напишите в чат»"),
        "gift": {"title": "заголовок картинки про повод/подарок, до 26 символов, ВЕРХНИМ регистром", "sub": "строка до 45 символов"},
        "profile": {"title": "заголовок картинки про подключение и свой профиль, до 26 символов, ВЕРХНИМ", "sub": "до 45 символов"},
        "guarantee": {"title": "заголовок картинки про гарантию, до 26 символов, ВЕРХНИМ", "sub": "до 45 символов, только факты образца"},
    }
    task = {"товар": info["title"], "срок": months_text(c["months"]), "цена_за_весь_срок": f"{c['price_rub']} ₽",
            "подарок": info["note"] if gift else "", "повод": c.get("occasion") or "без повода",
            "выделить": c.get("highlight") or "", "город": c.get("city") or "", "пожелания": c.get("wishes") or "",
            "образец": ref or "нет — пиши только по вводным", "avoid": avoid[:40], "верни": want}
    if own:
        del want["title"], task["avoid"]
        task["название"] = own + " (написал владелец магазина, не меняй; описание — под это название)"
    last = None
    for k in range(3):
        strict = k < 2                   # длина описания PS и подписей: переспрашиваем, на последней попытке — подрезаем
        raw = await llm.chat([{"role": "system", "content": (TEXT_SYS_PS if ps_ else TEXT_SYS).format(brand=BRAND[CODE[c["shop"]]])},
                              {"role": "user", "content": json.dumps(task, ensure_ascii=False)}],
                             json_mode=True, temperature=0.9, max_tokens=2500)
        try:
            j = json.loads(raw)
            title = own or re.sub(r"\s+", " ", str(j.get("title") or "")).strip()
            desc = clean_html(str(j.get("description_html") or ""))
            if not 10 <= len(title) <= 50:
                raise ValueError(f"название {len(title)} симв.")
            if ps_ and not own and not is_ps_title(title):
                raise ValueError("в названии нужно PS Plus / PS4 / PS5 и не должно быть Xbox")
            if ps_ and XBOX_RX.search(plain(desc)):
                raise ValueError("в описании PlayStation не должно быть Xbox")
            if str(c["price_rub"]) not in plain(desc).replace(" ", "").replace("\u00a0", ""):
                raise ValueError("в описании нет цены")
            if len(plain(desc)) < 300:
                raise ValueError("описание короткое")
            if ps_ and strict and len(plain(desc)) > PS_DESC_MAX:
                raise ValueError(f"описание {len(plain(desc))} знаков — нужно 700–1500, пошаговую инструкцию не переписывай")
            texts = {}
            for r in ("gift", "profile", "guarantee"):
                v = j.get(r) if isinstance(j.get(r), dict) else {}
                cap = {"title": re.sub(r"\s+", " ", str(v.get("title") or "")).strip().upper(),
                       "sub": re.sub(r"\s+", " ", str(v.get("sub") or "")).strip()}
                for f, n in CAP.items():
                    if strict and len(cap[f]) > n:
                        raise ValueError(f"подпись картинки «{cap[f]}» длиннее {n} символов")
                texts[r] = {f: fit(cap[f], n) for f, n in CAP.items()}
            return {"title": title, "description": desc, "texts": texts}
        except (ValueError, TypeError, AttributeError) as e:
            last = e
            task["ошибка_прошлого_ответа"] = str(e)
    raise RuntimeError(f"нейросеть не написала текст: {last}")


async def draw(http: httpx.AsyncClient, model: str, prompt: str, ref: bytes) -> tuple[bytes, float]:
    from PIL import Image
    last = None
    for _ in range(3):
        try:
            r = await http.post(f"{OPENAI}/images/edits", data={"model": model, "prompt": prompt, "size": "1536x1024",
                                                                 "quality": "high", "n": "1"},
                                files={"image": ("ref.png", ref, "image/png")})
            j = r.json()
            if r.status_code != 200:
                last = f"HTTP {r.status_code}: {str(j.get('error', j))[:200]}"
                if r.status_code in (400, 401, 403):
                    break
                await asyncio.sleep(15)
                continue
            raw = base64.b64decode(j["data"][0]["b64_json"])
            im = Image.open(io.BytesIO(raw)).convert("RGB")
            w, h = im.size
            nw = int(h * 4 / 3)
            out = io.BytesIO()
            im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h)).save(out, "JPEG", quality=90)
            return out.getvalue(), photo_cost(j.get("usage"))
        except (httpx.HTTPError, KeyError, ValueError) as e:
            last = f"{type(e).__name__}: {e}"
            await asyncio.sleep(15)
    raise RuntimeError(f"картинка не получилась: {last}")


async def image_model(http: httpx.AsyncClient) -> str:
    try:
        ms = {m["id"] for m in (await http.get(f"{OPENAI}/models")).json().get("data", [])}
        for m in ("gpt-image-2", "gpt-image-1.5", "gpt-image-1"):
            if m in ms:
                return m
    except Exception as e:
        log.warning("список моделей OpenAI: %s", e)
    return "gpt-image-2"


def openai_http() -> httpx.AsyncClient | None:
    key = env("LLM_BACKUP_KEY")
    if not key or "openai.com" not in (env("LLM_BACKUP_URL") or ""):
        return None
    return httpx.AsyncClient(proxy=env("LLM_BACKUP_PROXY") or None, timeout=httpx.Timeout(400, connect=30),
                             headers={"Authorization": f"Bearer {key}"})


def texts_of(c) -> dict | None:
    t = c["texts"]
    t = json.loads(t) if isinstance(t, str) else t
    return t if isinstance(t, dict) and t.get("cover") else None


async def gen_texts(d, llm, c: dict) -> None:
    if c.get("plat") == "ps":
        ref = await ps_reference(d, c["product"], c["months"])
        info, gift = {"title": ref["title"], "note": ""}, False
    else:
        info = await product_info(d, c["shop"], c["product"])
        gifts = await d.fetchval(f"SELECT gifts FROM {CATALOG[c['shop']]}.prices WHERE product=$1 AND months=$2", c["product"], c["months"])
        gift = bool(gifts) and bool(info["note"])            # прайс: игра в подарок у консоли от 10 мес
        ref = await reference_ad(d, c["shop"], c["product"])
    avoid = [] if c.get("title") else [r["title"] for r in await d.fetch("SELECT title FROM panel.avito_ads WHERE shop=$1 AND status='active' "
                                               "UNION SELECT title FROM cards.items WHERE shop=$1 AND title IS NOT NULL",
                                               c["shop"]) if r["title"]]
    t = await write_text(llm, c, info, ref, avoid, gift)
    texts = {"cover": ps_cover_texts(c) if c.get("plat") == "ps" else cover_texts(c, c["product"], gift), **t["texts"]}
    code = CODE[c["shop"]]
    await d.execute("UPDATE cards.items SET title=$2, description=$3, updated_at=now() WHERE id=$1", c["id"], t["title"],
                    t["description"])
    for n, role in enumerate(roles_for(c.get("highlight"), c["photos_planned"]), 1):
        await d.execute("INSERT INTO cards.photos (item_id, n, role, prompt) VALUES ($1,$2,$3,$4) ON CONFLICT (item_id, n) "
                        "DO NOTHING", c["id"], n, role, photo_prompt(code, role, c, texts))
    await d.execute("UPDATE cards.items SET texts=$2::jsonb WHERE id=$1", c["id"],
                    json.dumps({**texts, "_ref": ref and ref["item_id"]}, ensure_ascii=False))


async def gen_photo(d, http, model: str, p: dict, c: dict) -> None:
    code = CODE[c["shop"]]
    prompt = p["prompt"]
    if p.get("note"):
        prompt = prompt + f" Extra wishes from the shop owner (follow them unless they break the rules above): {p['note']}."
    await d.execute("UPDATE cards.photos SET status='generating', error=NULL WHERE id=$1", p["id"])
    try:
        jpg, cost = await draw(http, model, prompt, ref_image(code, p["role"]))
    except Exception as e:
        await d.execute("UPDATE cards.photos SET status='failed', error=$2, done_at=now(), cost_usd=cost_usd WHERE id=$1",
                        p["id"], str(e)[:500])
        raise
    folder = ROOT / str(c["id"])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{p['n']}-{hashlib.sha1(jpg).hexdigest()[:10]}.jpg"
    path.write_bytes(jpg)
    await d.execute("UPDATE cards.photos SET status='ready', path=$2, url=NULL, cost_usd=cost_usd + $3, done_at=now() "
                    "WHERE id=$1", p["id"], str(path.relative_to(ROOT)), cost)
    if c["status"] in ("live", "publishing"):
        await d.execute("UPDATE cards.items SET need_upload=true, updated_at=now() WHERE id=$1", c["id"])


async def gen_step(d, llm, http, model: str) -> bool:
    """Одно действие: тексты одной карточки или одна картинка. True — что-то сделали (сразу следующее)."""
    cfg = await settings(d)
    c = await d.fetchrow("SELECT * FROM cards.items WHERE status IN ('queued', 'limit') AND description IS NULL ORDER BY id LIMIT 1")
    if c:
        await d.execute("UPDATE cards.items SET status='generating', error=NULL WHERE id=$1", c["id"])
        try:
            await gen_texts(d, llm, dict(c))
        except Exception as e:
            log.exception("текст карточки %s", c["id"])
            await d.execute("UPDATE cards.items SET status='failed', error=$2 WHERE id=$1", c["id"], str(e)[:500])
            return True
        await d.execute("UPDATE cards.items SET status='queued' WHERE id=$1", c["id"])
        return True
    p = await d.fetchrow(
        "SELECT p.* FROM cards.photos p JOIN cards.items i ON i.id = p.item_id WHERE p.status='queued' "
        "AND i.status IN ('queued', 'limit', 'generating', 'draft', 'approved', 'live', 'publishing') ORDER BY i.id, p.n LIMIT 1")
    if p:
        c = await d.fetchrow("SELECT * FROM cards.items WHERE id=$1", p["item_id"])
        if await spent_today(d) + EST_PHOTO > float(cfg["day_limit_usd"]):
            if c["status"] in ("queued", "generating"):
                await d.execute("UPDATE cards.items SET status='limit' WHERE id=$1", c["id"])
            return False
        if c["status"] in ("queued", "limit"):
            await d.execute("UPDATE cards.items SET status='generating' WHERE id=$1", c["id"])
            c = await d.fetchrow("SELECT * FROM cards.items WHERE id=$1", p["item_id"])
        try:
            await gen_photo(d, http, model, dict(p), dict(c))
        except Exception as e:
            log.error("фото %s карточки %s: %s", p["n"], c["id"], e)
    # всё нарисовано — черновик на проверку
    await d.execute("UPDATE cards.items i SET status='draft', updated_at=now() WHERE status='generating' AND NOT EXISTS ("
                    "SELECT 1 FROM cards.photos p WHERE p.item_id=i.id AND p.status IN ('queued', 'generating'))")
    return p is not None


async def gen_loop(d) -> None:
    await asyncio.sleep(20)
    http = openai_http()
    if not http:
        log.warning("карточки: нет LLM_BACKUP_KEY для OpenAI — картинки не рисуем")
    from shared.llm import LLM
    llm = LLM(timeout=120, tries=2)
    model = await image_model(http) if http else ""
    await d.execute("UPDATE cards.photos SET status='queued' WHERE status='generating'")     # оборвались перезапуском
    while True:
        try:
            busy = await gen_step(d, llm, http, model) if http else False
        except Exception:
            log.exception("карточки: генерация")
            busy = False
        await asyncio.sleep(1 if busy else 20)


# ---------- выкладка ----------

async def profile_feed(av) -> tuple[str, str]:
    """(ключ объекта в бакете, публичный адрес) фида из профиля автозагрузки; чужой адрес — выкладку не трогаем."""
    pr = await av._req("GET", "/autoload/v2/profile")
    url = ((pr.get("feeds_data") or [{}])[0] or {}).get("feed_url") or ""
    s = mirror.settings()
    head = f"https://{HOST}/{s['BUCKET']}/" if s else None
    if not head or not url.startswith(head) or pr.get("uploadMode") not in (None, "manual"):
        raise RuntimeError("профиль автозагрузки смотрит не на файл в нашем бакете (или режим не ручной) — выкладка остановлена")
    return url[len(head):], url


_feed_cache: dict[str, tuple[float, ET.Element]] = {}


async def fetch(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=60) as http:
        r = await http.get(url)
        r.raise_for_status()
        return r.content


async def current_feed(shop: str) -> ET.Element:
    hit = _feed_cache.get(shop)
    if hit and hit[0] > asyncio.get_running_loop().time() - 600:
        return hit[1]
    av = analytics._client(PREFIX[shop])
    try:
        _, url = await profile_feed(av)
    finally:
        await av.close()
    root = ET.fromstring(await fetch(url))
    _feed_cache[shop] = (asyncio.get_running_loop().time(), root)
    return root


async def active_items(av) -> dict[int, dict]:
    out, page = {}, 1
    while True:
        res = (await av._req("GET", "/core/v1/items", params={"per_page": 100, "page": page, "status": "active"})).get("resources") or []
        for it in res:
            out[int(it["id"])] = {"title": it.get("title"), "price": it.get("price")}
        if len(res) < 100:
            return out
        page += 1
        await asyncio.sleep(1)


async def publish(d, shop: str, cfg: dict) -> None:
    """Собрать и отправить фид магазина, если есть что выкладывать, снимать или обновлять."""
    due = await d.fetch("SELECT * FROM cards.items WHERE shop=$1 AND status='approved' AND (publish_at IS NULL OR "
                        "publish_at <= now()) ORDER BY id", shop)
    rem = await d.fetch("SELECT * FROM cards.items WHERE shop=$1 AND status='removing'", shop)
    upd = await d.fetch("SELECT * FROM cards.items WHERE shop=$1 AND status='live' AND need_upload", shop)
    started = await d.fetchval("SELECT now()")
    eds = await d.fetch("SELECT * FROM cards.edits WHERE shop=$1 AND status='pending' ORDER BY id", shop)
    if not (due or rem or upd or eds):
        return
    if cfg.get("paused") and due:
        due = []                                                  # пауза — только для новых (оплата не из пакета)
        if not (rem or upd or eds):
            return
    last = await d.fetchrow("SELECT * FROM cards.uploads WHERE shop=$1 ORDER BY id DESC LIMIT 1", shop)
    if last and (last["status"] == "sent" or last["at"] > datetime.now(timezone.utc) - timedelta(minutes=62)):
        return                                                    # Avito: одна выгрузка в час; прошлая ещё идёт
    av = analytics._client(PREFIX[shop])
    s = mirror.settings()
    try:
        key, url = await profile_feed(av)
        folder = key.rsplit("/", 1)[0]
        async with httpx.AsyncClient(timeout=120) as http:
            old = await fetch(url)
            active = await active_items(av)
            known = {r["ad_key"]: int(r["avito_id"]) for r in await d.fetch(
                "SELECT ad_key, avito_id FROM cards.items WHERE shop=$1 AND avito_id IS NOT NULL", shop)}
            root = ET.fromstring(old)
            missing = [a.findtext("Id") for a in root.findall("Ad") if not (a.findtext("AvitoId") or "").strip()
                       and a.findtext("Id") not in known]
            for i in range(0, len(missing), 50):
                r = await av._req("GET", "/autoload/v2/items/avito_ids", params={"query": ",".join(missing[i:i + 50])})
                known.update({x["ad_id"]: int(x["avito_id"]) for x in r.get("items") or [] if x.get("avito_id")})

            async def images(c) -> list[str]:
                urls = []
                for p in await d.fetch("SELECT * FROM cards.photos WHERE item_id=$1 AND (status='ready' OR url IS NOT NULL) "
                                       "ORDER BY n", c["id"]):
                    if not p["url"] and p["path"]:
                        body = (ROOT / p["path"]).read_bytes()
                        name = f"{folder}/c{c['id']}-{p['n']}-{hashlib.sha1(body).hexdigest()[:10]}.jpg"
                        await mirror.put(http, s, name, body, "image/jpeg")
                        u = f"https://{HOST}/{s['BUCKET']}/{name}"
                        await d.execute("UPDATE cards.photos SET url=$2 WHERE id=$1", p["id"], u)
                        urls.append(u)
                    elif p["url"]:
                        urls.append(p["url"])
                return urls
            ours = {}
            for c in await d.fetch("SELECT * FROM cards.items WHERE shop=$1 AND status IN ('live', 'publishing') "
                                   "AND ad_key IS NOT NULL", shop):
                ours[c["ad_key"]] = {"title": c["title"], "description": c["description"], "price_rub": c["price_rub"],
                                     "images": await images(c)}
            new = []
            for c in due:
                ims = await images(c)
                if not ims:
                    continue
                new.append({"ad_key": c["ad_key"], "product": c["product"], "title": c["title"], "description": c["description"],
                            "price_rub": c["price_rub"], "months": c["months"], "city": c["city"], "images": ims,
                            "plat": c["plat"]})
            from services.panel import adedit
            edits = await adedit.feed_edits(d, eds, http, s, folder)
            xml, st = build_feed(old, active, known, {c["ad_key"] for c in rem}, ours, new, edits)
            if len(st["dropped"]) > int(cfg["max_drop"]):
                raise RuntimeError(f"из фида выпадает {len(st['dropped'])} объявлений (закрыты в Avito?): "
                                   f"{', '.join(st['dropped'][:10])} — выкладка остановлена, проверьте")
            backup = ROOT / "feeds"
            backup.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(MSK).strftime("%Y%m%d-%H%M%S")
            (backup / f"{CODE[shop]}-{stamp}-before.xml").write_bytes(old)
            (backup / f"{CODE[shop]}-{stamp}.xml").write_bytes(xml)
            prev = (await av._req("GET", "/autoload/v4/uploads/current")).get("upload_id")
            await mirror.put(http, s, key, xml, "application/xml")
        _feed_cache.pop(shop, None)
        try:
            await av._req("POST", "/autoload/v1/upload")
        except Exception as e:
            log.error("карточки %s: запуск выгрузки: %s", shop, e)
            await mirror_restore(s, key, old)
            raise RuntimeError(f"Avito не запустил выгрузку: {str(e)[:200]} — фид вернул прежний")
        uid = await d.fetchval("INSERT INTO cards.uploads (shop, prev_upload, ads, new_keys, removed_keys, note) VALUES "
                               "($1,$2,$3,$4,$5,$6) RETURNING id", shop, prev, len(st["kept"]) + len(st["added"]),
                               st["added"], st["removed"], json.dumps({"changed": st["changed"][:50],
                                                                       "dropped": st["dropped"][:50]}, ensure_ascii=False))
        await d.execute("UPDATE cards.items SET status='publishing', updated_at=now(), error=NULL WHERE ad_key = ANY($1::text[])",
                        st["added"])
        await d.execute("UPDATE cards.items SET need_upload=false WHERE shop=$1 AND status='live' AND need_upload", shop)
        kept = set(st["kept"])
        await d.execute("UPDATE cards.edits SET status='sent', upload_id=$2 WHERE id = ANY($1::bigint[]) AND status='pending' "
                        "AND updated_at <= $3", [e["id"] for e in eds if e["ad_key"] in kept], uid, started)
        await d.execute("UPDATE cards.edits SET status='failed', done_at=now(), error='объявления больше нет в фиде — закрыто "
                        "или истекло в Avito' WHERE id = ANY($1::bigint[]) AND status='pending' AND updated_at <= $2",
                        [e["id"] for e in eds if e["ad_key"] not in kept], started)
        await note(d, "cards", "upload", uid, {"shop": shop, **{k: v for k, v in st.items() if k != "changed"}})
    finally:
        await av.close()


async def mirror_restore(s: dict, key: str, old: bytes) -> None:
    try:
        async with httpx.AsyncClient(timeout=60) as http:
            await mirror.put(http, s, key, old, "application/xml")
    except Exception as e:
        log.error("карточки: не вернул прежний фид: %s", e)


async def track(d, shop: str, cfg: dict) -> None:
    """Отправленная выгрузка: номера новых объявлений, ошибки, списания; закончилась — снятые помечаем."""
    up = await d.fetchrow("SELECT * FROM cards.uploads WHERE shop=$1 AND status='sent' ORDER BY id DESC LIMIT 1", shop)
    if not up:
        return
    av = analytics._client(PREFIX[shop])
    try:
        cur = await av._req("GET", "/autoload/v4/uploads/current")
        uid = cur.get("upload_id")
        if uid == up["prev_upload"]:
            if up["at"] < datetime.now(timezone.utc) - timedelta(hours=2):
                await d.execute("UPDATE cards.uploads SET status='failed', note=coalesce(note,'') || ' / Avito не начал выгрузку' "
                                "WHERE id=$1", up["id"])
                await d.execute("UPDATE cards.items SET status='approved' WHERE ad_key = ANY($1::text[]) AND status='publishing'",
                                up["new_keys"] or [])
                await d.execute("UPDATE cards.edits e SET status='pending', upload_id=NULL WHERE upload_id=$1 AND status='sent' "
                                "AND NOT EXISTS (SELECT 1 FROM cards.edits p WHERE p.avito_id=e.avito_id AND p.status='pending')",
                                up["id"])
                await d.execute("UPDATE cards.edits SET status='failed', done_at=now(), error='Avito не начал выгрузку' "
                                "WHERE upload_id=$1 AND status='sent'", up["id"])
                await alerts.notify_admins(f"⚠️ Карточки {shop}: Avito за 2 часа не начал выгрузку фида — новые вернул в очередь")
            return
        if up["upload_id"] != uid:
            await d.execute("UPDATE cards.uploads SET upload_id=$2 WHERE id=$1", up["id"], uid)
        keys = list(up["new_keys"] or [])
        live = [r["ad_key"] for r in await d.fetch("SELECT ad_key FROM cards.items WHERE shop=$1 AND status='publishing'", shop)]
        edited = {r["ad_key"] for r in await d.fetch("SELECT ad_key FROM cards.edits WHERE upload_id=$1 AND status='sent'", up["id"])}
        keys = sorted(set(keys) | set(live) | edited)
        if keys:
            r = await av._req("GET", "/autoload/v4/uploads/current/items", params={"query": ",".join(keys), "perPage": 100})
            for it in r.get("items") or []:
                k, status = it.get("ad_id"), it.get("avito_status")
                msgs = "; ".join(m.get("description") or m.get("title") or "" for m in it.get("messages") or []
                                 if m.get("type") in ("error", "alarm"))
                if it.get("avito_id"):
                    await d.execute("UPDATE cards.items SET avito_id=$2, url=$3 WHERE ad_key=$1", k, it["avito_id"], it.get("url"))
                if status == "active":
                    await d.execute("UPDATE cards.items SET status='live', published_at=coalesce(published_at, now()), "
                                    "updated_at=now() WHERE ad_key=$1 AND status='publishing'", k)
                elif status in ("blocked", "rejected") or ((it.get("section") or {}).get("slug") or "").startswith("error"):
                    await d.execute("UPDATE cards.items SET status='failed', error=$2 WHERE ad_key=$1 AND status='publishing'",
                                    k, (msgs or status or "ошибка выгрузки")[:500])
                    if k in edited:
                        await d.execute("UPDATE cards.edits SET status='failed', done_at=now(), error=$3 WHERE upload_id=$1 "
                                        "AND ad_key=$2 AND status='sent'", up["id"], k, (msgs or status or "ошибка выгрузки")[:500])
                if k in edited and msgs:
                    await d.execute("UPDATE cards.edits SET error=$3 WHERE upload_id=$1 AND ad_key=$2 AND status='sent'",
                                    up["id"], k, ("Avito: " + msgs)[:500])
        if keys:
            try:
                f = await av._req("GET", f"/autoload/v2/reports/{uid}/items/fees", params={"ad_ids": ",".join(keys)})
                fees = f.get("fees") or []
            except Exception:
                fees = []
            paid = [x for x in fees if x.get("fees_type") == "single" and (x.get("fees_amount") or 0) > 0]
            if fees:
                await d.execute("UPDATE cards.uploads SET fees=$2::jsonb WHERE id=$1", up["id"], json.dumps(fees))
            if paid and not cfg.get("paused"):
                await put_setting(d, "paused", True, "cards")
                await alerts.notify_admins(
                    f"⚠️ Карточки {shop}: Avito списал деньги за размещение, не из пакета — "
                    + ", ".join(f"{x['ad_id']} {x['fees_amount'] / 100:.0f} ₽" for x in paid)
                    + ". Новые выкладки на паузе (вкладка «Карточки»).")
        if cur.get("status") not in ("processing", None):
            await d.execute("UPDATE cards.uploads SET status='done', done_at=now() WHERE id=$1", up["id"])
            await d.execute("UPDATE cards.items SET status='removed', removed_at=now() WHERE shop=$1 AND status='removing' "
                            "AND ad_key = ANY($2::text[])", shop, up["removed_keys"] or [])
            await d.execute("UPDATE cards.edits SET status='done', done_at=now() WHERE upload_id=$1 AND status='sent'", up["id"])
    finally:
        await av.close()


async def stats(d, c) -> dict:
    r = await d.fetchrow("SELECT coalesce(sum(views), 0) v, coalesce(sum(contacts), 0) c, coalesce(sum(spend_kop), 0) / 100.0 s "
                         "FROM panel.avito_items_daily WHERE item_id=$1 AND day >= $2", c["avito_id"],
                         c["published_at"].astimezone(MSK).date())
    bid = await d.fetchval("SELECT bid_penny FROM panel.avito_bids WHERE item_id=$1", c["avito_id"])
    sales = await d.fetchval("SELECT count(*) FROM panel.sales WHERE item_id=$1 AND paid_at >= now() - interval '30 days'",
                             c["avito_id"])
    return {"views": int(r["v"]), "contacts": int(r["c"]), "spend": float(r["s"]), "sales30": int(sales or 0),
            "cur_bid": bid / 100 if bid is not None else None}


async def lead(d, shop: str, cfg: dict) -> None:
    """Живые новые карточки — ставки и снятие по правилу Макса."""
    rows = await d.fetch("SELECT * FROM cards.items WHERE shop=$1 AND status='live' AND avito_id IS NOT NULL", shop)
    if not rows:
        return
    av = analytics._client(PREFIX[shop])
    now = datetime.now(timezone.utc)
    try:
        for c in rows:
            st = await stats(d, c)
            n = await d.fetchval("SELECT count(*) FROM cards.photos WHERE item_id=$1", c["id"])
            act = decide({"published_at": c["published_at"], "photos": n, "photos_full": cfg["full_photos"],
                          "bid": c["bid"], "bid_manual": c["bid_manual"]}, st, now, cfg)
            if act["remove"]:
                await d.execute("UPDATE cards.items SET status='removing', reason=$2, stage=$3 WHERE id=$1", c["id"],
                                act["remove"], act["stage"])
                await note(d, "cards", "remove", c["id"], {"why": act["remove"], **st})
                continue
            if act["manual"] and not c["bid_manual"]:
                await d.execute("UPDATE cards.items SET bid_manual=true WHERE id=$1", c["id"])
            if act["bid"] is not None:
                ok = await bidder.set_bid(d, av, shop, int(c["avito_id"]), st["cur_bid"], act["bid"],
                                          f"новая карточка: {act['stage']}")
                if ok:
                    await d.execute("INSERT INTO panel.bidder_working (shop, item_id, bid, set_at, source) VALUES ($1,$2,$3,now(),"
                                    "'manual') ON CONFLICT (item_id) DO UPDATE SET bid=EXCLUDED.bid, set_at=now(), "
                                    "source=EXCLUDED.source", shop, int(c["avito_id"]), act["bid"])
                    await d.execute("UPDATE cards.items SET bid=$2 WHERE id=$1", c["id"], act["bid"])
                await asyncio.sleep(bidder.SET_PAUSE)
            if act["more_photos"]:
                have = {r["role"] for r in await d.fetch("SELECT role FROM cards.photos WHERE item_id=$1", c["id"])}
                texts = texts_of(c)
                if texts:
                    code = CODE[shop]
                    nmax = await d.fetchval("SELECT coalesce(max(n), 0) FROM cards.photos WHERE item_id=$1", c["id"])
                    for role in [r for r in roles_for(c["highlight"], cfg["full_photos"]) if r not in have]:
                        nmax += 1
                        await d.execute("INSERT INTO cards.photos (item_id, n, role, prompt) VALUES ($1,$2,$3,$4) "
                                        "ON CONFLICT DO NOTHING", c["id"], nmax, role, photo_prompt(code, role, dict(c), texts))
                    await note(d, "cards", "more_photos", c["id"], st)
            await d.execute("UPDATE cards.items SET stage=$2 WHERE id=$1", c["id"], act["stage"])
    finally:
        await av.close()


async def work_loop(d) -> None:
    await asyncio.sleep(60)
    last_lead = 0.0
    while True:
        cfg = await settings(d)
        for shop in PREFIX:
            for step in (track, publish):
                try:
                    await step(d, shop, cfg)
                except Exception as e:
                    log.exception("карточки %s: %s", shop, step.__name__)
                    msg = f"{step.__name__}: {str(e)[:300]}"
                    seen = await d.fetchval("SELECT 1 FROM cards.log WHERE what='error' AND ref=$1 AND at > now() - interval '6 hours' "
                                            "AND detail->>'msg' = $2", shop, msg)
                    if not seen:
                        await note(d, "cards", "error", shop, {"msg": msg})
                        await alerts.notify_admins(f"⚠️ Карточки {shop}: {msg}")
        if asyncio.get_running_loop().time() - last_lead > 1800:       # ставки — раз в 30 мин, как сверка ставок
            last_lead = asyncio.get_running_loop().time()
            for shop in PREFIX:
                try:
                    await lead(d, shop, cfg)
                except Exception:
                    log.exception("карточки %s: ведение", shop)
        await asyncio.sleep(60)


# ---------- API ----------

class NewIn(BaseModel):
    shop: str
    product: str
    title: str = Field(min_length=10, max_length=60)      # пишет Макс; 50 — после схлопывания пробелов (title_error)
    months: int = Field(ge=1, le=24)                       # Avito: «Срок действия» 1–24 мес
    price_rub: int | None = Field(default=None, ge=1, le=100000)   # своя цена; нет — из прайса
    occasion: str = Field(default="Без повода", max_length=60)
    highlight: str = Field(default="", max_length=60)
    city: str = Field(default="", max_length=120)
    count: int = Field(default=1, ge=1, le=20)
    photos: int = Field(default=2, ge=1, le=5)
    wishes: str = Field(default="", max_length=1500)


class EditIn(BaseModel):
    title: str = Field(min_length=10, max_length=50)
    description: str = Field(min_length=100, max_length=7500)


class RedoIn(BaseModel):
    note: str = Field(default="", max_length=600)


class ApproveIn(BaseModel):
    at: datetime | None = None


class SettingsIn(BaseModel):
    values: dict


async def prices(d, shop: str) -> list[dict]:
    rows = await d.fetch(f"SELECT p.code, p.title, x.months, x.price_rub FROM {CATALOG[shop]}.products p JOIN "
                         f"{CATALOG[shop]}.prices x ON x.product = p.code ORDER BY p.sort, x.months")
    out = {}
    for r in rows:
        out.setdefault(r["code"], {"code": r["code"], "title": re.sub(r"^[^\wА-Яа-я]+", "", r["title"]).strip(), "months": []})
        out[r["code"]]["months"].append({"months": r["months"], "price": r["price_rub"]})
    return list(out.values())


@router.get("")
async def overview(u=Depends(user), d=Depends(db)):
    cfg = await settings(d)
    from services.panel import psdb
    plat = "ps" if psdb.is_ps(d) else "xbox"     # PlayStation: тот же экран, свои карточки и товары кабинета PS
    items = [dict(r) for r in await d.fetch(
        "SELECT * FROM cards.items WHERE plat=$1 AND (status <> 'removed' OR removed_at > now() - interval '14 days') "
        "ORDER BY id DESC LIMIT 300", plat)]
    ph = {}
    for p in await d.fetch("SELECT id, item_id, n, role, status, error, cost_usd, note FROM cards.photos WHERE item_id = ANY($1::bigint[]) "
                           "ORDER BY n", [i["id"] for i in items]):
        ph.setdefault(p["item_id"], []).append(dict(p, role_name=ROLE_NAME.get(p["role"], p["role"])))
    for i in items:
        i["photos"] = ph.get(i["id"], [])
        i["cost_usd"] = round(sum(float(p["cost_usd"]) for p in i["photos"]), 2)
        i.pop("texts", None)
        if i["status"] in ("live", "removing") and i["avito_id"] and i["published_at"]:
            i["stats"] = await stats(d, i)
    uploads = [dict(r) for r in await d.fetch("SELECT * FROM cards.uploads ORDER BY id DESC LIMIT 10")]
    errors = [dict(r) for r in await d.fetch("SELECT at, ref, detail FROM cards.log WHERE what='error' AND at > now() - "
                                             "interval '24 hours' ORDER BY id DESC LIMIT 5")]
    pp = await ps_products(d) if plat == "ps" else None
    return {"settings": cfg, "spent_today": round(await spent_today(d), 2), "est_photo": EST_PHOTO, "plat": plat,
            "shops": [{"shop": s, "code": CODE[s], "products": pp if pp is not None else
                       [p for p in await prices(d, s) if p["code"] in cfg["products"]],
                       "cities": cfg["cities"].get(s, [""])} for s in PREFIX],
            "items": items, "uploads": uploads, "errors": errors, "openai": bool(env("LLM_BACKUP_KEY"))}


async def ps_products(d) -> list[dict]:
    """Товары PS для формы, как у Xbox: товар — тариф, консоль и EA, сроки — позиции кабинета PS без скрытых (26.12, Леонид:
    «срок почему-то только на 12 мес в пс. добавь все варианты»); цена — действующая из прайса PS, sku — позиция срока."""
    from shared import ps
    rows = await d.fetch(
        "SELECT s.sku, s.console, s.tariff, s.ea, s.months, p.price_rub FROM ps.skus s JOIN LATERAL (SELECT price_rub FROM "
        "ps.prices WHERE sku = s.sku AND valid_from <= now() ORDER BY valid_from DESC, id DESC LIMIT 1) p ON true "
        "WHERE s.show <> 'off' ORDER BY s.sort, s.sku")
    out = {}
    for r in rows:
        code = r["sku"].rsplit("-", 1)[0] if r["sku"].endswith(f"-{r['months']}") else r["sku"]
        g = out.setdefault(code, {"code": code, "title": ps.title(r["console"], r["tariff"], r["ea"], r["months"]).rsplit(" · ", 1)[0],
                                  "months": []})
        g["months"].append({"months": r["months"], "price": int(r["price_rub"]), "sku": r["sku"]})
    for g in out.values():
        g["months"].sort(key=lambda m: m["months"])
    return list(out.values())



@router.post("/new")
async def create(body: NewIn, u=Depends(user), d=Depends(db)):
    from services.panel import psdb
    plat = "ps" if psdb.is_ps(d) else "xbox"
    if body.shop not in PREFIX:
        raise HTTPException(400, "нет такого магазина")
    cfg = await settings(d)
    title = re.sub(r"\s+", " ", body.title).strip()
    if err := title_error(title, plat):
        raise HTTPException(400, err)
    product = body.product
    if plat == "ps":
        p = next((x for x in await ps_products(d) if x["code"] == body.product or
                  any(m["sku"] == body.product for m in x["months"])), None)
        if not p:
            raise HTTPException(400, "нет такой позиции в кабинете PS (или она скрыта)")
        # срок и цену Макс ставит любые (26.12, Леонид): нет такого срока в кабинете — позиция с тем же тарифом и консолью
        m = next((m for m in p["months"] if m["months"] == body.months), None)
        price, product = body.price_rub or (m and m["price"]), (m or p["months"][-1])["sku"]
    elif body.product not in cfg["products"]:
        raise HTTPException(400, "этот товар выключен в настройках")
    else:
        price = body.price_rub or await d.fetchval(f"SELECT price_rub FROM {CATALOG[body.shop]}.prices WHERE product=$1 AND months=$2",
                                                   body.product, body.months)
    if not price:
        raise HTTPException(400, f"нет цены на {body.months} мес в прайсе — укажите цену")
    left = float(cfg["day_limit_usd"]) - await spent_today(d)
    need = body.count * body.photos * EST_PHOTO
    ids = []
    async with d.acquire() as con, con.transaction():
        for _ in range(body.count):
            i = await con.fetchval(
                "INSERT INTO cards.items (shop, product, months, price_rub, occasion, highlight, wishes, city, photos_planned, "
                "created_by, plat, title) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) RETURNING id", body.shop, product,
                body.months, price, body.occasion.strip() or "Без повода", body.highlight.strip(), body.wishes.strip(),
                body.city.strip(), body.photos, u["login"], plat, title)
            await con.execute("UPDATE cards.items SET ad_key=$2 WHERE id=$1", i,
                              f"{CODE[body.shop]}-{'PS' if plat == 'ps' else 'CARD'}-{datetime.now(MSK):%Y%m%d}-{i:05d}")
            ids.append(i)
    await note(d, u["login"], "new", ",".join(map(str, ids)), body.model_dump())
    return {"ids": ids, "est_usd": round(need, 2), "left_usd": round(left, 2),
            "warn": f"на сегодня осталось ${left:.2f}, нужно ~${need:.2f} — остальное дорисуется завтра" if need > left else ""}


async def item_or_404(d, iid: int):
    c = await d.fetchrow("SELECT * FROM cards.items WHERE id=$1", iid)
    if not c:
        raise HTTPException(404, "нет такой карточки")
    return c


@router.put("/{iid:int}")
async def edit(iid: int, body: EditIn, u=Depends(user), d=Depends(db)):
    c = await item_or_404(d, iid)
    if c["status"] not in ("draft", "approved", "live", "failed"):
        raise HTTPException(409, "сейчас править нельзя")
    title = re.sub(r"\s+", " ", body.title).strip()
    if err := title_error(title, c["plat"]):
        raise HTTPException(400, err)
    await d.execute("UPDATE cards.items SET title=$2, description=$3, need_upload=(status='live'), updated_at=now() WHERE id=$1",
                    iid, title, clean_html(body.description))
    await note(d, u["login"], "edit", iid)
    return {"ok": True}


@router.post("/{iid:int}/photo/{n}/redo")
async def redo(iid: int, n: int, body: RedoIn, u=Depends(user), d=Depends(db)):
    c = await item_or_404(d, iid)
    if c["status"] not in ("draft", "approved", "live", "failed", "limit"):
        raise HTTPException(409, "сейчас перерисовать нельзя")
    r = await d.execute("UPDATE cards.photos SET status='queued', note=$3, error=NULL WHERE item_id=$1 AND n=$2 AND status <> 'generating'",
                        iid, n, body.note.strip() or None)
    if r.endswith(" 0"):
        raise HTTPException(404, "нет такого фото или оно уже рисуется")
    if c["status"] in ("draft", "failed"):
        await d.execute("UPDATE cards.items SET status='generating', error=NULL WHERE id=$1", iid)
    await note(d, u["login"], "redo", iid, {"n": n, "note": body.note})
    return {"ok": True}


@router.post("/{iid:int}/more")
async def more(iid: int, u=Depends(user), d=Depends(db)):
    c = await item_or_404(d, iid)
    cfg = await settings(d)
    texts = texts_of(c)
    if not texts:
        raise HTTPException(409, "нет данных для догрузки фото")
    have = {r["role"] for r in await d.fetch("SELECT role FROM cards.photos WHERE item_id=$1", iid)}
    nmax = await d.fetchval("SELECT coalesce(max(n), 0) FROM cards.photos WHERE item_id=$1", iid)
    add = [r for r in roles_for(c["highlight"], cfg["full_photos"]) if r not in have]
    for role in add:
        nmax += 1
        await d.execute("INSERT INTO cards.photos (item_id, n, role, prompt) VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING",
                        iid, nmax, role, photo_prompt(CODE[c["shop"]], role, dict(c), texts))
    if add and c["status"] == "draft":
        await d.execute("UPDATE cards.items SET status='generating' WHERE id=$1", iid)
    await note(d, u["login"], "more", iid, {"add": add})
    return {"added": len(add)}


@router.post("/{iid:int}/approve")
async def approve(iid: int, body: ApproveIn, u=Depends(user), d=Depends(db)):
    c = await item_or_404(d, iid)
    if c["status"] not in ("draft", "approved"):
        raise HTTPException(409, "выложить можно только готовый черновик")
    if await d.fetchval("SELECT count(*) FROM cards.photos WHERE item_id=$1 AND status <> 'ready'", iid):
        raise HTTPException(409, "не все фото готовы")
    await d.execute("UPDATE cards.items SET status='approved', publish_at=$2, updated_at=now() WHERE id=$1", iid, body.at)
    await note(d, u["login"], "approve", iid, {"at": body.at})
    return {"ok": True}


@router.post("/{iid:int}/remove")
async def remove(iid: int, u=Depends(user), d=Depends(db)):
    c = await item_or_404(d, iid)
    if c["status"] in ("live", "publishing"):
        await d.execute("UPDATE cards.items SET status='removing', reason='снято вручную' WHERE id=$1", iid)
    elif c["status"] in ("queued", "limit", "draft", "approved", "failed"):
        await d.execute("UPDATE cards.items SET status='removed', removed_at=now(), reason='удалён черновик' WHERE id=$1", iid)
    else:
        raise HTTPException(409, "сейчас снять нельзя")
    await note(d, u["login"], "remove", iid)
    return {"ok": True}


@router.put("/settings")
async def set_settings(body: SettingsIn, u=Depends(user), d=Depends(db)):
    for k, v in body.values.items():
        if k not in DEFAULTS:
            raise HTTPException(400, f"нет настройки {k}")
        if isinstance(DEFAULTS[k], (int, float)) and not isinstance(DEFAULTS[k], bool):
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k}: нужно число")
            if v < 0 or (k == "day_limit_usd" and v > 200) or (k.endswith("_bid") and not 1 <= v <= 300):
                raise HTTPException(400, f"{k}: вне допустимого")
            v = int(v) if float(v).is_integer() and k != "day_limit_usd" else v
        elif isinstance(DEFAULTS[k], bool):
            v = bool(v)
        elif isinstance(DEFAULTS[k], list):
            if not isinstance(v, list) or not all(isinstance(x, str) and 0 < len(x.strip()) <= 60 for x in v):
                raise HTTPException(400, f"{k}: нужен список строк")
            v = [x.strip() for x in v]
        elif isinstance(DEFAULTS[k], dict):
            if not isinstance(v, dict):
                raise HTTPException(400, f"{k}: нужен словарь")
        await put_setting(d, k, v, u["login"])
    await note(d, u["login"], "settings", "-", body.values)
    return {"ok": True}


@router.get("/photo/{pid:int}")
async def photo(pid: int, u=Depends(user), d=Depends(db)):
    p = await d.fetchval("SELECT path FROM cards.photos WHERE id=$1 AND status='ready'", pid)
    if not p:
        raise HTTPException(404, "нет фото")
    f = (ROOT / p).resolve()
    if ROOT.resolve() not in f.parents or not f.exists():
        raise HTTPException(404, "нет файла")
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
