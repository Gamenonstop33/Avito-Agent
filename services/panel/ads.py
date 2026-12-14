"""Реклама в кабинете (02.12, Леонид: «затраты итого по аккаунту считаются, а не по объявлению — так мы не сможем
подключить биддер»; «выкладывай и запускай в работу правки по панели… 1–6»):
1) каждое объявление — расход, просмотры, контакты, продажи, прибыль и окупаемая цена контакта;
2) когда покупают — продажи по дням недели и часам;
3) сегодня — расход по часам (по замерам баланса Avito) против продаж;
4) отчёт по неделям; 5) новые и повторные покупатели; 6) предельная цена контакта по магазину.

Прибыль объявления = выручка − закупка мест (консоль — половина цены учётки срока, ПК — вся) − налог 6% с оплат на
ИП и Platega − расход Avito на это объявление (без тарифа магазина). Окупаемая цена контакта = (выручка − закупка −
налог) / контакты: дороже — объявление работает в минус."""
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException

from services.panel.analytics import MSK, SHOPS, TAX_PAY, TAX_RATE, period, spend_by_hour
from services.panel.deps import db, user

router = APIRouter(prefix="/api")
SHOP_NAMES = {s[0] for s in SHOPS}


def _shop(shop: str) -> str | None:
    return shop if shop in SHOP_NAMES else None


def econ(x: dict) -> dict:
    """Добавляет к строке расчётные: маржа до рекламы, прибыль, цена контакта и продажи, окупаемая цена контакта."""
    rev, stock, tax, acq, spend = (float(x.get(k) or 0) for k in ("revenue", "stock", "tax", "acq", "spend"))
    contacts, sales, views = x.get("contacts") or 0, x.get("sales") or 0, x.get("views") or 0
    margin = rev - stock - tax - acq
    return x | {
        "margin": margin, "profit": margin - spend,
        "contact_cost": spend / contacts if contacts else None,
        "sale_cost": spend / sales if sales else None,
        "conversion": sales / contacts if contacts else None,
        "breakeven": margin / contacts if contacts else None,
        # ставка = цена просмотра: средняя за период и до какой объявление окупается (bids.py)
        "avg_bid": spend / views if views else None,
        "breakeven_bid": margin / views if views else None,
    }


SALES_BY_ITEM = """
SELECT shop, coalesce(item_id, 0) AS item_id, max(item_title) AS title, count(*) AS sales,
       count(*) FILTER (WHERE new_client) AS new_sales, sum(revenue) AS revenue, sum(stock_cost) AS stock,
       round(sum(revenue) FILTER (WHERE pay = ANY($4::text[])) * $5::numeric, 2) AS tax, round(sum(acq), 2) AS acq
  FROM panel.sales WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop = $3)
   AND ($6::timestamptz IS NULL OR paid_at < $6) GROUP BY 1, 2"""
ADS_BY_ITEM = """
SELECT i.shop, i.item_id, sum(i.views) AS views, sum(i.contacts) AS contacts, sum(i.impressions) AS impressions,
       sum(i.spend_kop) / 100.0 AS spend
  FROM panel.avito_items_daily i WHERE i.day BETWEEN $1 AND $2 AND ($3::text IS NULL OR i.shop = $3) GROUP BY 1, 2"""


async def item_rows(d, a: date, b: date, sh: str | None, until: datetime | None = None, live: dict | None = None) -> list[dict]:
    """Каждое объявление за период: расход и воронка Avito, продажи, выручка, закупка мест, налог, ставки и `econ`
    (прибыль, цена контакта и продажи, конверсия, средняя и окупаемая ставка). item_id 0 — продажи без объявления.
    until — продажи до этой минуты, live — реклама по замерам (`today_pair`) вместо итогов дня."""
    rows: dict[tuple, dict] = {}
    ads_ = await d.fetch(ADS_BY_ITEM, a, b, sh) if live is None else [
        {"shop": s, "item_id": i, **x} for s, items in live.items() for i, x in items.items()]
    for r in ads_:
        rows[(r["shop"], r["item_id"])] = {k: (float(v) if k == "spend" else v) for k, v in dict(r).items()}
    for r in await d.fetch(SALES_BY_ITEM, a, b, sh, list(TAX_PAY), TAX_RATE, until):
        x = rows.setdefault((r["shop"], r["item_id"]), {"shop": r["shop"], "item_id": r["item_id"]})
        x.update({k: (float(v) if k in ("revenue", "stock", "tax", "acq") and v is not None else v) for k, v in dict(r).items()
                  if k not in ("shop", "item_id")})
    meta = {r["item_id"]: dict(r) for r in await d.fetch(
        "SELECT a.item_id, a.title, a.price, a.status, b.mode AS bid_mode, b.bid_penny, b.rec_penny "
        "FROM panel.avito_ads a LEFT JOIN panel.avito_bids b USING (item_id) WHERE a.item_id = ANY($1::bigint[])",
        [k[1] for k in rows])}
    out = []
    for (s, item), x in rows.items():
        m = meta.get(item) or {}
        x["title"] = m.get("title") or x.get("title") or ("Без объявления (номер неизвестен)" if not item else f"№ {item}")
        x["status"], x["price"], x["bid_mode"] = m.get("status"), m.get("price"), m.get("bid_mode")
        x["bid"] = m["bid_penny"] / 100 if m.get("bid_penny") else None
        x["rec"] = m["rec_penny"] / 100 if m.get("rec_penny") else None
        out.append(econ(x))
    return out


@router.get("/ads")
async def ads(start: str | None = None, end: str | None = None, shop: str = "", u=Depends(user), d=Depends(db)):
    a, b = period(start, end)
    shops: dict[str, list] = {}
    for x in await item_rows(d, a, b, _shop(shop)):
        shops.setdefault(x["shop"], []).append(x)
    keys = ("views", "contacts", "spend", "sales", "new_sales", "revenue", "stock", "tax", "acq")
    tree = []
    for s, items in sorted(shops.items()):
        total = {k: sum(float(i.get(k) or 0) for i in items) for k in keys}
        items.sort(key=lambda i: (-(i.get("spend") or 0), -(float(i.get("revenue") or 0))))
        tree.append(econ({"shop": s, "title": s, **total, "items": items}))
    progress = {r["key"].split(":", 1)[1]: r["value"] for r in await d.fetch(
        "SELECT key, value FROM panel.state WHERE key LIKE 'items_from:%'")}
    return {"start": a.isoformat(), "end": b.isoformat(), "shops": tree, "loaded_from": progress}


@router.get("/ads/item/{item_id}")
async def ad_days(item_id: int, start: str | None = None, end: str | None = None, u=Depends(user), d=Depends(db)):
    a, b = period(start, end)
    days = {r["day"]: dict(r) for r in await d.fetch(
        "SELECT day, sum(views) AS views, sum(contacts) AS contacts, sum(spend_kop) / 100.0 AS spend "
        "FROM panel.avito_items_daily WHERE item_id=$1 AND day BETWEEN $2 AND $3 GROUP BY 1", item_id, a, b)}
    for r in await d.fetch("SELECT day, count(*) AS sales, sum(revenue) AS revenue FROM panel.sales "
                           "WHERE item_id=$1 AND day BETWEEN $2 AND $3 GROUP BY 1", item_id, a, b):
        days.setdefault(r["day"], {"day": r["day"]}).update(sales=r["sales"], revenue=float(r["revenue"] or 0))
    out, day = [], a
    while day <= b:
        x = days.get(day, {})
        out.append({"day": day.isoformat(), "views": x.get("views") or 0, "contacts": x.get("contacts") or 0,
                    "spend": float(x.get("spend") or 0), "sales": x.get("sales") or 0, "revenue": x.get("revenue") or 0})
        day += timedelta(days=1)
    meta = await d.fetchrow("SELECT title, shop, status, price FROM panel.avito_ads WHERE item_id=$1", item_id)
    return {"item_id": item_id, "meta": meta and dict(meta), "days": out}


STAT = ("views", "contacts", "spend")
STAT_GAP = timedelta(minutes=50)     # замер прошлого дня не старше этого от нужной минуты — иначе сравнивать не с чем


async def stat_days(d, shop: str, a: date, b: date) -> dict[int, dict]:
    return {r["item_id"]: {"views": r["v"] or 0, "contacts": r["c"] or 0, "spend": float(r["s"] or 0)} for r in await d.fetch(
        "SELECT item_id, sum(views) AS v, sum(contacts) AS c, sum(spend_kop) / 100.0 AS s FROM panel.avito_items_daily "
        "WHERE shop=$1 AND day BETWEEN $2 AND $3 GROUP BY 1", shop, a, b)}


async def stat_until(d, shop: str, at: datetime) -> dict[int, dict] | None:
    """Накопленное за день к минуте at — по последним замерам до неё; None — замеров в это время не было."""
    if not await d.fetchval("SELECT 1 FROM panel.avito_intraday_runs WHERE shop=$1 AND at BETWEEN $2 AND $3 LIMIT 1",
                            shop, at - STAT_GAP, at + timedelta(minutes=5)):
        return None
    return {r["item_id"]: {"views": r["views"], "contacts": r["contacts"], "spend": r["spend_kop"] / 100} for r in await d.fetch(
        "SELECT DISTINCT ON (item_id) item_id, views, contacts, spend_kop FROM panel.avito_intraday "
        "WHERE shop=$1 AND day=$2 AND at <= $3 ORDER BY item_id, at DESC", shop, at.astimezone(MSK).date(),
        at + timedelta(minutes=5))}


async def today_pair(d, shops: list[str], day: date) -> tuple[dict[str, tuple[dict, dict]], datetime | None, bool]:
    """Реклама сегодня к последнему замеру и вчера к той же минуте: {магазин: (сегодня, вчера)}, время замера, full_day.
    Хоть у одного магазина замеров за вчера нет — вчера целиком у всех (иначе итог сложит разные отрезки)."""
    data, as_of = {}, None
    for s in shops:
        at = await d.fetchval("SELECT max(at) FROM panel.avito_intraday_runs WHERE shop=$1 AND at >= $2", s,
                              datetime.combine(day, datetime.min.time(), MSK))
        as_of = min(x for x in (as_of, at) if x) if as_of or at else None
        data[s] = (await stat_days(d, s, day, day), await stat_until(d, s, at - timedelta(days=1)) if at else None)
    full_day = any(p is None for _, p in data.values())
    if full_day:
        y = day - timedelta(days=1)
        data = {s: (cur, await stat_days(d, s, y, y)) for s, (cur, _) in data.items()}
    return data, as_of, full_day


def stat_node(label: str, cur: dict, prev: dict | None, **extra) -> dict:
    """Просмотры, контакты, расход и средняя ставка (расход / просмотры) — сейчас и в прошлом периоде."""
    out = {"label": label, **extra}
    for pre, x in (("", cur), ("prev_", prev)):
        for k in STAT:
            out[pre + k] = x[k] if x is not None else None
        out[pre + "avg_bid"] = x["spend"] / x["views"] if x and x["views"] else None
    return out


def stat_sum(rows) -> dict:
    rows = list(rows)
    return {k: sum(r[k] for r in rows) for k in STAT}


@router.get("/bidstat")
async def bidstat(range: str = "today", shop: str = "", u=Depends(user), d=Depends(db)):
    """Средняя ставка и просмотры за период против такого же периода сразу перед ним: итог → магазин → объявление
    (03.12, Леонид). today — сегодня к последнему замеру против вчера к той же минуте; замеров за вчера ещё нет — против
    вчера целиком (full_day: сравнима только ставка, не количество). yesterday, 7, 30 — полные дни по вчера."""
    if range not in ("today", "yesterday", "7", "30"):
        raise HTTPException(400, "период: today, yesterday, 7 или 30")
    sh, now = _shop(shop), datetime.now(MSK)
    today_, full_day, as_of = now.date(), False, None
    n = {"today": 1, "yesterday": 1}.get(range) or int(range)
    b = today_ if range == "today" else today_ - timedelta(days=1)
    a = b - timedelta(days=n - 1)
    pa, pb = a - timedelta(days=n), a - timedelta(days=1)
    names = [sh] if sh else [x[0] for x in SHOPS]
    if range == "today":
        data, as_of, full_day = await today_pair(d, names, today_)
    else:
        data = {s: (await stat_days(d, s, a, b), await stat_days(d, s, pa, pb)) for s in names}
    ids = [i for cur, prev in data.values() for i in {*cur, *prev}]
    meta = {r["item_id"]: r for r in await d.fetch(
        "SELECT a.item_id, a.title, a.status, b.mode, b.bid_penny FROM panel.avito_ads a LEFT JOIN panel.avito_bids b "
        "USING (item_id) WHERE a.item_id = ANY($1::bigint[])", ids)}
    zero, shops = dict.fromkeys(STAT, 0), []
    for s, (cur, prev) in data.items():
        items = []
        for i in {*cur, *prev}:
            c, p, m = cur.get(i, zero), prev.get(i, zero), meta.get(i)
            if not (c["views"] or p["views"] or c["spend"] or p["spend"]):
                continue
            items.append(stat_node((m and m["title"]) or f"№ {i}", c, p, item_id=i, status=m and m["status"],
                                   bid_mode=m and m["mode"], bid=m["bid_penny"] / 100 if m and m["bid_penny"] else None))
        items.sort(key=lambda x: (-x["spend"], -x["views"], -x["prev_spend"]))
        shops.append(stat_node(s, stat_sum(cur.values()), stat_sum(prev.values()), children=items))
    total = {p: {k: sum(x[p + k] for x in shops) for k in STAT} for p in ("", "prev_")}
    return {"range": range, "start": a.isoformat(), "end": b.isoformat(), "prev_start": pa.isoformat(), "prev_end": pb.isoformat(),
            "as_of": as_of, "full_day": full_day,
            "total": stat_node("Итого", total[""], total["prev_"], children=shops)}


@router.get("/today")
async def today(shop: str = "", u=Depends(user), d=Depends(db)):
    """Сегодня и вчера по часам МСК: расход Avito (падение баланса между замерами) и продажи."""
    sh = _shop(shop)
    now = datetime.now(MSK)
    out = {}
    for label, day in (("today", now.date()), ("yesterday", now.date() - timedelta(days=1))):
        t0 = datetime.combine(day, datetime.min.time(), MSK)
        spend: dict[int, float] = {}
        topup: dict[int, float] = {}
        for s in [sh] if sh else [x[0] for x in SHOPS]:
            pts = [(r["at"], float(r["real"])) for r in await d.fetch(
                "SELECT at, cpa AS real FROM panel.avito_balance WHERE shop=$1 AND cpa IS NOT NULL "
                "AND at >= $2::timestamptz - interval '10 minutes' AND at < $2::timestamptz + interval '1 day' ORDER BY at", s, t0)]
            sp, tp = spend_by_hour([p for p in pts])
            for h, v in sp.items():
                spend[h] = spend.get(h, 0) + v
            for h, v in tp.items():
                topup[h] = topup.get(h, 0) + v
        sales = {r["h"]: (r["n"], float(r["rev"] or 0)) for r in await d.fetch(
            "SELECT extract(hour FROM paid_at AT TIME ZONE 'Europe/Moscow')::int AS h, count(*) AS n, sum(revenue) AS rev "
            "FROM panel.sales WHERE day=$1 AND ($2::text IS NULL OR shop=$2) GROUP BY 1", day, sh)}
        out[label] = [{"hour": h, "spend": round(spend.get(h, 0), 2), "topup": round(topup.get(h, 0), 2),
                       "sales": sales.get(h, (0, 0))[0], "revenue": sales.get(h, (0, 0))[1]} for h in range(24)]
    bal = await d.fetch("SELECT DISTINCT ON (shop) shop, at, real, cpa FROM panel.avito_balance "
                        "WHERE ($1::text IS NULL OR shop=$1) ORDER BY shop, at DESC", sh)
    return {"hour": now.hour, **out, "balance": [dict(r) for r in bal],
            "first_point": await d.fetchval("SELECT min(at) FROM panel.avito_balance WHERE cpa IS NOT NULL")}


@router.get("/demand")
async def demand(start: str | None = None, end: str | None = None, shop: str = "", u=Depends(user), d=Depends(db)):
    """Когда покупают: продажи по дню недели × часу; по дням недели — в среднем продаж, контактов, расход, доля."""
    a, b = period(start, end)
    sh = _shop(shop)
    grid = [dict(r) for r in await d.fetch(
        "SELECT extract(isodow FROM paid_at AT TIME ZONE 'Europe/Moscow')::int AS dow, "
        "extract(hour FROM paid_at AT TIME ZONE 'Europe/Moscow')::int AS hour, count(*) AS n, sum(revenue) AS revenue "
        "FROM panel.sales WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop=$3) GROUP BY 1, 2", a, b, sh)]
    days = {}
    day = a
    while day <= b:
        days[day.isoweekday()] = days.get(day.isoweekday(), 0) + 1
        day += timedelta(days=1)
    by = {r["dow"]: dict(r) for r in await d.fetch(
        "SELECT extract(isodow FROM day)::int AS dow, sum(contacts) AS contacts, sum(views) AS views "
        "FROM panel.avito_daily WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop=$3) GROUP BY 1", a, b, sh)}
    sp = {r["dow"]: float(r["amt"]) for r in await d.fetch(
        "SELECT extract(isodow FROM day)::int AS dow, sum(amount) AS amt FROM panel.avito_spend "
        "WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop=$3) GROUP BY 1", a, b, sh)}
    # какой срок подписки покупают в какой час (голосовые Макса 02.12: «с 5–6 утра другие часовые пояса… бывает 12 и 6
    # месяцев… чтобы статистика была по продажам в какие часы были эти продажи»)
    terms = [dict(r) | {"revenue": float(r["revenue"] or 0)} for r in await d.fetch(
        "SELECT months, extract(hour FROM paid_at AT TIME ZONE 'Europe/Moscow')::int AS hour, count(*) AS n, "
        "sum(revenue) AS revenue FROM panel.sales WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop=$3) "
        "AND months IS NOT NULL GROUP BY 1, 2", a, b, sh)]
    weekdays = []
    for dow in range(1, 8):
        n = days.get(dow, 0) or 1
        sales = sum(g["n"] for g in grid if g["dow"] == dow)
        contacts = (by.get(dow) or {}).get("contacts") or 0
        weekdays.append({"dow": dow, "days": days.get(dow, 0), "sales": sales / n, "contacts": contacts / n,
                         "spend": sp.get(dow, 0) / n, "conversion": sales / contacts if contacts else None,
                         "revenue": sum(float(g["revenue"] or 0) for g in grid if g["dow"] == dow) / n})
    return {"start": a.isoformat(), "end": b.isoformat(), "grid": [g | {"revenue": float(g["revenue"] or 0)} for g in grid],
            "weekdays": weekdays, "terms": terms}


@router.get("/weekly")
async def weekly(weeks: int = 12, shop: str = "", u=Depends(user), d=Depends(db)):
    """Отчёт по неделям (пн–вс), неделя → магазины: просмотры, контакты, продажи (новые), выручка, расход Avito,
    объявлений с просмотрами, цена контакта, конверсии, маржа до рекламы, изменение к прошлой неделе."""
    if not 1 <= weeks <= 60:
        raise HTTPException(400, "недель — от 1 до 60")
    sh = _shop(shop)
    today = datetime.now(MSK).date()
    last_monday = today - timedelta(days=today.weekday())
    a = last_monday - timedelta(weeks=weeks)   # +1 неделя до первой — для изменения
    b = today
    wk = "date_trunc('week', day)::date"
    data: dict[tuple, dict] = {}

    def put(rows, *keys):
        for r in rows:
            x = data.setdefault((r["w"], r["shop"]), {"week": r["w"].isoformat(), "shop": r["shop"]})
            for k in keys:
                x[k] = float(r[k] or 0) if k in ("revenue", "stock", "tax", "acq", "spend") else (r[k] or 0)
    put(await d.fetch(f"SELECT {wk} AS w, shop, sum(views) AS views, sum(contacts) AS contacts FROM panel.avito_daily "
                      f"WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop=$3) GROUP BY 1, 2", a, b, sh),
        "views", "contacts")
    put(await d.fetch(f"SELECT {wk} AS w, shop, sum(amount) AS spend FROM panel.avito_spend "
                      f"WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop=$3) GROUP BY 1, 2", a, b, sh), "spend")
    put(await d.fetch(f"SELECT {wk} AS w, shop, count(*) AS sales, count(*) FILTER (WHERE new_client) AS new_sales, "
                      f"sum(revenue) AS revenue, sum(stock_cost) AS stock, round(sum(revenue) FILTER "
                      f"(WHERE pay = ANY($4::text[])) * $5::numeric, 2) AS tax, round(sum(acq), 2) AS acq FROM panel.sales "
                      f"WHERE day BETWEEN $1 AND $2 AND ($3::text IS NULL OR shop=$3) GROUP BY 1, 2",
                      a, b, sh, list(TAX_PAY), TAX_RATE), "sales", "new_sales", "revenue", "stock", "tax", "acq")
    put(await d.fetch(f"SELECT {wk} AS w, shop, count(DISTINCT item_id) AS active FROM panel.avito_items_daily "
                      f"WHERE day BETWEEN $1 AND $2 AND views > 0 AND ($3::text IS NULL OR shop=$3) GROUP BY 1, 2",
                      a, b, sh), "active")
    keys = ("views", "contacts", "spend", "sales", "new_sales", "revenue", "stock", "tax", "acq", "active")

    def row(x: dict) -> dict:
        x = econ({k: x.get(k) or 0 for k in keys} | {k: x[k] for k in ("week", "shop") if k in x})
        x["view_contact"] = x["contacts"] / x["views"] if x["views"] else None
        return x
    weeks_out = []
    for i in range(weeks + 1):
        w = a + timedelta(weeks=i)
        shops = [row(v) for (ww, s), v in sorted(data.items()) if ww == w]
        total = row({k: sum(float(s.get(k) or 0) for s in shops) for k in keys} | {"week": w.isoformat()})
        total["children"] = shops
        weeks_out.append(total)
    for prev, cur in zip(weeks_out, weeks_out[1:]):   # изменение к прошлой неделе — у недели и у каждого магазина
        cur["prev"] = {k: prev.get(k) for k in ("contacts", "spend", "sales", "profit", "contact_cost")}
        pmap = {c["shop"]: c for c in prev["children"]}
        for c in cur["children"]:
            p = pmap.get(c["shop"], {})
            c["prev"] = {k: p.get(k) for k in ("contacts", "spend", "sales", "profit", "contact_cost")}
    return {"weeks": list(reversed(weeks_out[1:])), "current_week_from": last_monday.isoformat()}
