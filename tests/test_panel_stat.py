"""03.12, Леонид: «ставку среднюю и просмотры одновременно за сегодня со сравнением за аналогичный период… итого, магазин, объявление»."""
import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from services.panel import ads
from services.panel.analytics import MSK


class DB:
    """days: {(магазин, день): {номер: (просмотры, контакты, копейки)}}; intra — накопленное вчера к этому часу."""
    def __init__(self, days, intra=None, run=True):
        self.days, self.intra, self.run = days, intra or {}, run
        self.at = datetime.now(MSK) if run else None

    async def fetch(self, sql, *a):
        if "FROM panel.avito_items_daily" in sql:
            out = {}
            for (shop, day), rows in self.days.items():
                if shop == a[0] and a[1] <= day <= a[2]:
                    for i, (v, c, s) in rows.items():
                        x = out.setdefault(i, [0, 0, 0])
                        x[0] += v; x[1] += c; x[2] += s / 100
            return [{"item_id": i, "v": x[0], "c": x[1], "s": x[2]} for i, x in out.items()]
        if "FROM panel.avito_intraday " in sql:
            return [{"item_id": i, "views": v, "contacts": c, "spend_kop": s} for i, (v, c, s) in self.intra[a[0]].items()]
        return [{"item_id": i, "title": f"Объявление {i}", "status": "active", "mode": "manual", "bid_penny": 1500} for i in a[0]]

    async def fetchval(self, sql, *a):
        return self.at if "max(at)" in sql else (1 if a[0] in self.intra else None)


def get(db, **kw):
    return asyncio.run(ads.bidstat(u=None, d=db, **{"range": "today", "shop": "", **kw}))


T = datetime.now(MSK).date()
G, P = "GameNonStop", "PREMIUM MARKET"
DAYS = {(G, T): {1: (10, 1, 30000), 2: (5, 0, 5000)}, (P, T): {3: (20, 2, 20000)},
        (G, T - timedelta(days=1)): {1: (40, 4, 100000)}, (P, T - timedelta(days=1)): {3: (50, 5, 60000)}}


def test_today_against_yesterday_same_time():
    r = get(DB(DAYS, {G: {1: (8, 1, 28800)}, P: {3: (25, 1, 30000)}}))
    t = r["total"]
    assert not r["full_day"] and (t["views"], t["prev_views"]) == (35, 33)
    assert round(t["avg_bid"], 2) == round(550 / 35, 2) and round(t["prev_avg_bid"], 2) == round(588 / 33, 2)
    g = next(x for x in t["children"] if x["label"] == G)
    assert (g["views"], g["prev_views"], g["avg_bid"], g["prev_avg_bid"]) == (15, 8, 350 / 15, 36.0)
    assert [i["item_id"] for i in g["children"]] == [1, 2] and g["children"][1]["prev_views"] == 0    # вчера не показывалось
    for k in ("views", "contacts", "spend", "prev_views", "prev_spend"):       # итог = сумма магазинов = сумма объявлений
        assert t[k] == sum(s[k] for s in t["children"]) == sum(i[k] for s in t["children"] for i in s["children"])


def test_no_snapshots_yesterday_is_marked():
    r = get(DB(DAYS, {G: {1: (8, 1, 28800)}}))                # у одного магазина замеров нет — целый день у обоих
    assert r["full_day"] and r["total"]["prev_views"] == 90


def test_full_periods_and_one_shop():
    r = get(DB(DAYS), range="yesterday", shop=G)
    assert r["start"] == r["end"] == (T - timedelta(days=1)).isoformat() and not r["full_day"]
    assert [s["label"] for s in r["total"]["children"]] == [G] and r["total"]["views"] == 40 and r["total"]["prev_avg_bid"] is None
    w = get(DB(DAYS), range="7")
    assert w["end"] == (T - timedelta(days=1)).isoformat() and w["prev_end"] == (T - timedelta(days=8)).isoformat()
    with pytest.raises(HTTPException):
        get(DB(DAYS), range="year")


def test_today_slice_ads_by_snapshots():
    """Срез «Сегодня» на дашборде: реклама — по замерам объявлений, виды — в доле Avito, тариф — целиком."""
    from services.panel import analytics
    live = {G: {1: {"views": 10, "contacts": 1, "spend": 300.0}, 2: {"views": 5, "contacts": 0, "spend": 100.0}},
            P: {3: {"views": 20, "contacts": 2, "spend": 50.0}}}
    spend = [{"day": T, "shop": G, "kind": "presence", "amt": 150}, {"day": T, "shop": G, "kind": "promotion", "amt": 50},
             {"day": T, "shop": G, "kind": "rest", "amt": 200}]
    traffic, out = analytics.live_rows(T, spend, live)
    assert {r["shop"]: (r["views"], r["contacts"]) for r in traffic} == {G: (15, 1), P: (20, 2)}
    assert {(r["shop"], r["kind"]): r["amt"] for r in out} == {(G, "presence"): 300, (G, "promotion"): 100, (G, "rest"): 200, (P, "presence"): 50}


def test_today_pair_one_rule_for_both_shops():
    data, as_of, full_day = asyncio.run(ads.today_pair(DB(DAYS, {G: {1: (8, 1, 28800)}, P: {3: (25, 1, 30000)}}), [G, P], T))
    assert not full_day and as_of and data[G][1][1]["spend"] == 288 and data[P][0][3]["views"] == 20
    data, _, full_day = asyncio.run(ads.today_pair(DB(DAYS, run=False), [G, P], T))   # ночью замеров ещё нет
    assert full_day and data[G][1][1]["views"] == 40
