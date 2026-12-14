"""Ставки Avito по объявлениям (02.12, Леонид: «топ 3 объявления по каждому магазину и их ставки средние за период»,
«нигде про ставки и управление ими не увидел»).

Ставка — цена целевого действия «просмотр объявления» (actionTypeID 5): Avito списывает её за каждый просмотр.
Сверено 02.12 на 6 объявлениях: расход / просмотры за неделю = ставке. Поэтому средняя ставка за любой период =
расход объявления / его просмотры (история — с 02.12.2025), а «окупается до» = (выручка − закупка − налог − эквайринг) / просмотры.

Сейчас — POST /cpxpromo/1/getPromotionsByItemIds (до 200 номеров): manualPromotion.bidPenny — ручная ставка,
autoPromotion — автостратегия, нет ни того ни другого — базовая цена без продвижения. Раз в BIDS_EVERY по активным
объявлениям и тем, на которые тратили за 30 дней; смены ставки по дням — panel.avito_bids_log.
Рекомендованная Avito и пределы — GET /cpxpromo/1/getBids/{id} (лимит 20 в минуту) — раз в сутки по объявлениям с
расходом за неделю. Меняет ставки только биддер (bidder.py).

Ручные смены (02.12, Макс: «если кто-то ставку изменит вручную, сразу алерт всем»): ставки сверяем каждые BIDS_EVERY; новое
значение, которое биддер не ставил, — ручная смена: строка в panel.bid_changes и алерт в VK всем, у кого включены
алерты. Кто именно поменял, Avito не сообщает. Свои смены отличаем по panel.bidder_log; чтение и запись ставок магазина
идут под одним замком (lock), иначе ответ, запрошенный до смены биддером, выглядел бы ручной правкой."""
import asyncio
import logging
from datetime import date, datetime, timedelta

from services.panel.analytics import MSK, SHOPS, TAX_PAY, TAX_RATE, _client
from shared import alerts
from shared.avito import AvitoClient

log = logging.getLogger("panel.bids")
VK_ALERTS_ENABLED = False  # 10.12: ручные смены сохраняются в bid_changes, без уведомлений VK.
BIDS_EVERY = 3 * 60      # сверка ставок: ручную смену замечаем за 3 минуты
OURS = timedelta(minutes=10)    # столько Avito может отдавать прежнюю ставку после смены биддером
ALERT_ROWS = 15
REC_PAUSE = 3.5          # getBids — не больше 20 в минуту
BATCH = 200

SCHEMA = """
CREATE TABLE IF NOT EXISTS panel.avito_bids (
    item_id bigint PRIMARY KEY, shop text NOT NULL, mode text NOT NULL, bid_penny int,
    rec_penny int, min_penny int, max_penny int, checked_at timestamptz NOT NULL DEFAULT now(), rec_at timestamptz);
CREATE TABLE IF NOT EXISTS panel.avito_bids_log (
    item_id bigint NOT NULL, day date NOT NULL, mode text NOT NULL, bid_penny int, PRIMARY KEY (item_id, day));
-- смены ставок не биддером (вручную в кабинете Avito или через другой сервис)
CREATE TABLE IF NOT EXISTS panel.bid_changes (
    id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), shop text NOT NULL, item_id bigint NOT NULL,
    old_mode text NOT NULL, old_penny int, new_mode text NOT NULL, new_penny int, alerted boolean NOT NULL DEFAULT false);
CREATE INDEX IF NOT EXISTS bid_changes_item ON panel.bid_changes (item_id, at DESC);
"""
_locks: dict[str, asyncio.Lock] = {}
_sending: dict[str, asyncio.Lock] = {}     # сверка и круг биддера не должны послать один алерт дважды
_gone: dict[int, int] = {}      # объявление пропало из ответа Avito: верим со второго раза подряд
_rec_lock = asyncio.Lock()     # Background and candidate checks share the 20/min endpoint.
_rec_last_call = 0.0


def lock(shop: str) -> asyncio.Lock:
    return _locks.setdefault(shop, asyncio.Lock())


def parse_promotions(r) -> dict[int, tuple[str, int | None]]:
    """Ответ getPromotionsByItemIds → {номер: (режим, ставка в копейках)}."""
    out = {}
    for x in (r.get("items") or []) if isinstance(r, dict) else []:
        try:
            item = int(x.get("itemID"))
        except (TypeError, ValueError):
            continue
        manual, auto = x.get("manualPromotion"), x.get("autoPromotion")
        if manual:
            out[item] = ("manual", manual.get("bidPenny"))
        elif auto:
            out[item] = ("auto", None)
        else:
            out[item] = ("none", None)
    return out


def parse_rec(r) -> tuple[int | None, int | None, int | None]:
    """Ответ getBids → (рекомендованная, минимальная, максимальная) ставка в копейках."""
    m = (r.get("manual") or {}) if isinstance(r, dict) else {}
    return m.get("recBidPenny"), m.get("minBidPenny"), m.get("maxBidPenny")


async def read_rec_once(av: AvitoClient, item: int):
    """One read request, globally paced with background checks; never auto-retry."""
    from shared.avito import AvitoError
    global _rec_last_call
    async with _rec_lock:
        loop = asyncio.get_running_loop()
        while (wait := REC_PAUSE - (loop.time() - _rec_last_call)) > 0:
            await asyncio.sleep(wait)
        token = await av._get_token()
        _rec_last_call = loop.time()
        response = await av._http.request("GET", f"/cpxpromo/1/getBids/{item}",
                                          headers={"Authorization": "Bearer " + token})
        if response.status_code >= 400:
            raise AvitoError(f"getBids HTTP {response.status_code}", response.status_code)
        try:
            rec, lo, hi = parse_rec(response.json())
        except (ValueError, AttributeError, TypeError):
            raise AvitoError("getBids: invalid response") from None
        if type(lo) is not int or type(hi) is not int or lo <= 0 or hi < lo \
                or (rec is not None and (type(rec) is not int or rec < 0)):
            raise AvitoError("getBids: missing or invalid bounds")
        return rec, lo, hi


async def save_rec(d, shop, item, values):
    rec, lo, hi = values
    await d.execute(
        "INSERT INTO panel.avito_bids (item_id, shop, mode, rec_penny, min_penny, max_penny, rec_at) "
        "VALUES ($1,$2,'none',$3,$4,$5,now()) ON CONFLICT (item_id) DO UPDATE SET rec_penny=EXCLUDED.rec_penny, "
        "min_penny=EXCLUDED.min_penny, max_penny=EXCLUDED.max_penny, rec_at=now()", item, shop, rec, lo, hi)


def manual_changes(prev: dict, got: dict, ours: dict, now: datetime) -> tuple[list[tuple], set[int], list[int]]:
    """Что поменялось не биддером. prev и got — {номер: (режим, копейки)}; ours — последняя смена биддером {номер:
    (было ₽, стало ₽, когда, принята, id журнала)}. Возвращает: ручные смены (номер, было, стало); кого пока не
    записывать (Avito ещё отдаёт прежнюю ставку или объявление пропало из ответа в первый раз); id смен биддера, которые
    Avito принял, хотя ответ до нас не дошёл."""
    changed, wait, confirmed = [], set(), []
    for item, new in got.items():
        old = prev.get(item)
        if new[0] != "none" or not old or old[0] == "none":
            _gone.pop(item, None)
        if old is None or old == new:
            continue
        o = ours.get(item)
        if o and now - o[2] < OURS and new[0] == "manual" and new[1] is not None:
            if o[0] is not None and new[1] == round(o[0] * 100) and o[3]:
                wait.add(item)
                continue
            if new[1] == round(o[1] * 100):
                if not o[3]:
                    confirmed.append(o[4])
                continue
        if new[0] == "none":
            _gone[item] = _gone.get(item, 0) + 1
            if _gone[item] < 2:
                wait.add(item)
                continue
            _gone.pop(item)
        changed.append((item, old, new))
    return changed, wait, confirmed


async def refresh_bids(d, shop: str, av: AvitoClient, *, notify: bool = True) -> int:
    async with lock(shop):
        prev = {r["item_id"]: (r["mode"], r["bid_penny"]) for r in await d.fetch(
            "SELECT item_id, mode, bid_penny FROM panel.avito_bids WHERE shop=$1", shop)}
        ids = [r[0] for r in await d.fetch(
            "SELECT item_id FROM panel.avito_ads WHERE shop=$1 AND status='active' UNION "
            "SELECT item_id FROM panel.avito_items_daily WHERE shop=$1 AND day >= current_date - 30 AND spend_kop > 0", shop)]
        got: dict[int, tuple] = {}
        for i in range(0, len(ids), BATCH):
            got.update(parse_promotions(await av._req("POST", "/cpxpromo/1/getPromotionsByItemIds",
                                                      json={"itemIDs": ids[i:i + BATCH]})))
        got = {item: got.get(item, ("none", None)) for item in ids}
        ours = {r["item_id"]: (float(r["old_bid"]) if r["old_bid"] is not None else None, float(r["new_bid"]), r["at"],
                               r["ok"], r["id"]) for r in await d.fetch(
            "SELECT DISTINCT ON (item_id) id, item_id, old_bid, new_bid, at, ok FROM panel.bidder_log "
            "WHERE shop=$1 AND at > now() - interval '15 minutes' ORDER BY item_id, id DESC", shop)}
        changed, wait, confirmed = manual_changes(prev, got, ours, datetime.now(MSK))
        if confirmed:
            await d.execute("UPDATE panel.bidder_log SET ok=true, error='ответ Avito не дошёл, ставка подтверждена "
                            "сверкой' WHERE id = ANY($1::bigint[])", confirmed)
        if changed:
            await d.executemany(
                "INSERT INTO panel.bid_changes (shop, item_id, old_mode, old_penny, new_mode, new_penny) "
                "VALUES ($1,$2,$3,$4,$5,$6)", [(shop, item, *old, *new) for item, old, new in changed])
            for item, old, new in changed:
                log.info("ставка вручную %s %s: %s → %s", shop, item, bid_text(*old), bid_text(*new))
        rows = [(item, shop, *new) for item, new in got.items() if item not in wait]
        await d.executemany(
            "INSERT INTO panel.avito_bids (item_id, shop, mode, bid_penny) VALUES ($1,$2,$3,$4) "
            "ON CONFLICT (item_id) DO UPDATE SET shop=EXCLUDED.shop, mode=EXCLUDED.mode, bid_penny=EXCLUDED.bid_penny, "
            "checked_at=now()", rows)
        today = datetime.now(MSK).date()
        await d.executemany(
            "INSERT INTO panel.avito_bids_log (item_id, day, mode, bid_penny) VALUES ($1,$2,$3,$4) "
            "ON CONFLICT (item_id, day) DO UPDATE SET mode=EXCLUDED.mode, bid_penny=EXCLUDED.bid_penny",
            [(item, today, mode, bid) for item, _, mode, bid in rows])
    if notify:
        await alert_changes(d, shop)
    return len(rows)


def bid_text(mode: str, penny: int | None) -> str:
    if mode == "manual":
        return f"{penny / 100:g} ₽".replace(".", ",") if penny is not None else "ручная ставка"
    return "автостратегия Avito" if mode == "auto" else "продвижение выключено"


def alert_text(shop: str, rows: list[dict], managed: int) -> str:
    """managed — сколько из этих объявлений ведёт биддер."""
    n = len(rows)
    head = f"⚠️ СТАВКУ ПОМЕНЯЛИ ВРУЧНУЮ · {shop}" if n == 1 else f"⚠️ СТАВКИ ПОМЕНЯЛИ ВРУЧНУЮ · {shop}, объявлений: {n}"
    out = [head]
    for r in rows[:ALERT_ROWS]:
        out.append(f"{r['title'] or 'Объявление'}\n{bid_text(r['old_mode'], r['old_penny'])} → "
                   f"{bid_text(r['new_mode'], r['new_penny'])}, замечено в "
                   f"{r['at'].astimezone(MSK):%H:%M}\nhttps://www.avito.ru/{r['item_id']}")
    if n > ALERT_ROWS:
        out.append(f"…и ещё {n - ALERT_ROWS}. Все смены — в кабинете: «Реклама» → «Биддер» → журнал.")
    if managed:
        who = "это объявление" if n == 1 else "эти объявления" if managed == n else f"те, что ведёт сам ({managed} из {n}),"
        out.append(f"Биддер сутки не трогает {who} и потом снова меняет ставку по правилам.")
    return "\n\n".join(out)


async def alert_changes(d, shop: str) -> None:
    """Совместимый вызов сверки ставок; уведомления VK отключены отдельно от учёта смен."""
    async with _sending.setdefault(shop, asyncio.Lock()):
        await _alert_changes(d, shop)


async def _alert_changes(d, shop: str) -> None:
    if not VK_ALERTS_ENABLED:
        return  # Не помечаем неотправленные уведомления доставленными и не меняем подписки.
    rows = [dict(r) for r in await d.fetch(
        "SELECT c.*, a.title FROM panel.bid_changes c LEFT JOIN panel.avito_ads a USING (item_id) "
        "WHERE c.shop=$1 AND NOT c.alerted AND c.at > now() - interval '1 day' ORDER BY c.id", shop)]
    if not rows:
        return
    from services.panel import bidder   # bidder импортирует bids
    try:
        cfg = await bidder.load_config(d, shop)
        await alerts.send_alert(d, alert_text(shop, rows, sum(bidder.is_managed(cfg, r["item_id"]) for r in rows)))
    except Exception:
        log.exception("алерт о ручной смене ставки не отправлен (%s)", shop)
        return
    await d.execute("UPDATE panel.bid_changes SET alerted=true WHERE id = ANY($1::bigint[])", [r["id"] for r in rows])


async def refresh_rec(d, shop: str, av: AvitoClient, pause: float = REC_PAUSE) -> int:
    ids = [r[0] for r in await d.fetch(
        "SELECT i.item_id FROM panel.avito_items_daily i LEFT JOIN panel.avito_bids b USING (item_id) "
        "WHERE i.shop=$1 AND i.day >= current_date - 7 AND i.spend_kop > 0 "
        "AND (b.rec_at IS NULL OR b.rec_at < now() - interval '20 hours') "
        "GROUP BY 1 ORDER BY sum(i.spend_kop) DESC LIMIT 300", shop)]
    n = 0
    for item in ids:
        try:
            values = await read_rec_once(av, item)
        except Exception as e:
            log.warning("Avito %s: рекомендованная ставка %s — %s", shop, item, e)
            await asyncio.sleep(60)
            continue
        await save_rec(d, shop, item, values)
        n += 1
        await asyncio.sleep(pause)
    return n


async def bids_loop(d, shop: str, prefix: str) -> None:
    av = _client(prefix)
    if not av:
        return
    rec_day: date | None = None
    rec: asyncio.Task | None = None      # рекомендованные ставки идут до 17 минут — отдельно, сверку не задерживают
    await asyncio.sleep(30)   # после старта — сначала названия объявлений (items_loop)
    while True:
        try:
            await refresh_bids(d, shop, av)
            today = datetime.now(MSK).date()
            if rec_day != today and (rec is None or rec.done()):
                rec, rec_day = asyncio.create_task(refresh_rec(d, shop, av)), today
        except Exception as e:
            log.warning("Avito %s: ставки — %s", shop, e)
        await asyncio.sleep(BIDS_EVERY)


TOP_ADS = """
WITH s AS (
    SELECT shop, item_id, count(*) AS sales, sum(revenue) AS revenue, max(item_title) AS t FROM panel.sales
     WHERE day BETWEEN $1 AND $2 AND item_id > 0 AND ($5::text IS NULL OR shop = $5) GROUP BY 1, 2),
r AS (SELECT *, row_number() OVER (PARTITION BY shop ORDER BY sales DESC, revenue DESC NULLS LAST) AS k FROM s)
SELECT r.shop, r.item_id, coalesce(a.title, r.t) AS title, r.sales, r.revenue,
       (SELECT count(*) FROM panel.sales p WHERE p.item_id = r.item_id AND p.day BETWEEN $3 AND $4
           AND ($6::timestamptz IS NULL OR p.paid_at < $6)) AS prev_sales,
       c.views, c.spend, c.prev_views, c.prev_spend, b.mode, b.bid_penny, b.rec_penny
  FROM r
  LEFT JOIN panel.avito_ads a ON a.item_id = r.item_id
  LEFT JOIN panel.avito_bids b ON b.item_id = r.item_id
  LEFT JOIN LATERAL (
       SELECT sum(views) FILTER (WHERE day >= $1) AS views, sum(spend_kop) FILTER (WHERE day >= $1) / 100.0 AS spend,
              sum(views) FILTER (WHERE day <= $4) AS prev_views, sum(spend_kop) FILTER (WHERE day <= $4) / 100.0 AS prev_spend
         FROM panel.avito_items_daily i WHERE i.item_id = r.item_id AND i.day BETWEEN $3 AND $2) c ON true
 WHERE r.k <= 3 ORDER BY r.shop, r.k"""


def avg_bid(spend, views) -> float | None:
    return float(spend) / views if views and spend is not None else None


async def top_ads(d, a: date, b: date, pa: date, pb: date, shop: str | None, until=None, live: dict | None = None) -> dict[str, list]:
    """Топ-3 объявления каждого магазина по числу продаж: средняя ставка сейчас и в прошлом периоде, ставка сейчас."""
    out: dict[str, list] = {s[0]: [] for s in SHOPS if not shop or s[0] == shop}
    for r in await d.fetch(TOP_ADS, a, b, pa, pb, shop, until):
        was = r if live is None else {f"prev_{k}": v for k, v in live.get(r["shop"], {}).get(r["item_id"], {"views": 0, "spend": 0}).items()}
        out.setdefault(r["shop"], []).append({
            "item_id": r["item_id"], "title": r["title"], "sales": r["sales"], "prev_sales": r["prev_sales"],
            "revenue": float(r["revenue"] or 0), "avg_bid": avg_bid(r["spend"], r["views"]),
            "prev_avg_bid": avg_bid(was["prev_spend"], was["prev_views"]), "mode": r["mode"],
            "bid": r["bid_penny"] / 100 if r["bid_penny"] else None, "rec": r["rec_penny"] / 100 if r["rec_penny"] else None})
    return out


async def ads_working(d, a: date, b: date, shop: str | None, live: dict | None = None) -> int:
    """Объявлений в работе за период — тех, что показывались (были просмотры или расход); live — день по замерам."""
    if live is not None:
        return sum(1 for items in live.values() for x in items.values() if x["views"] or x["spend"])
    return await d.fetchval("SELECT count(DISTINCT item_id) FROM panel.avito_items_daily WHERE day BETWEEN $1 AND $2 "
                            "AND ($3::text IS NULL OR shop = $3) AND (views > 0 OR spend_kop > 0)", a, b, shop) or 0


async def bid_totals(d, a: date, b: date, shop: str | None, profit: float = 300, until=None, live: dict | None = None) -> dict:
    """Средняя ставка за просмотр за период (расход объявлений / их просмотры) и до какой ставки продажи окупаются:
    в ноль — маржа / просмотры, с желаемой прибылью с продажи — (маржа − прибыль × продажи) / просмотры. Маржа — как у
    объявлений и биддера: выручка − закупка проданных мест (`panel.sales.stock_cost`) − налог − эквайринг; закупка дашборда по таблице
    учёток здесь не годится (02.12: ноябрь — 66 тыс. ₽ против 403 тыс. ₽ по местам, ставка «окупается до» вышла 62,8 ₽)."""
    m = await d.fetchrow(
        "SELECT count(*) AS n, coalesce(sum(revenue), 0) - coalesce(sum(stock_cost), 0) - coalesce(sum(acq), 0) - "
        "coalesce(sum(revenue) FILTER (WHERE pay = ANY($4::text[])), 0) * $5::numeric AS margin "
        "FROM panel.sales WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop = $3) AND ($6::timestamptz IS NULL OR paid_at < $6)",
        a, b, shop, list(TAX_PAY), TAX_RATE, until)
    margin, sales = float(m["margin"] or 0), m["n"] or 0
    r = await d.fetchrow("SELECT sum(spend_kop) / 100.0 AS spend, sum(views) AS views FROM panel.avito_items_daily "
                         "WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop = $3)", a, b, shop) if live is None else {
        k: sum(x[k] for items in live.values() for x in items.values()) for k in ("spend", "views")}
    views = r["views"] or 0
    return {"avg_bid": avg_bid(r["spend"], views), "be_bid": margin / views if views else None,
            "target_bid": (margin - profit * sales) / views if views else None, "bid_views": views}
