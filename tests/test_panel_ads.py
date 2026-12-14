"""02.12: реклама в кабинете — экономика объявления, расход по часам по замерам баланса, очередь запросов Avito."""
import asyncio
import time
from datetime import datetime, timedelta, timezone

from services.panel import ads, analytics


def test_ad_economics():
    x = ads.econ({"revenue": 10000, "stock": 3000, "tax": 600, "spend": 4000, "contacts": 40, "sales": 8})
    assert x["margin"] == 6400 and x["profit"] == 2400
    assert x["contact_cost"] == 100 and x["breakeven"] == 160      # платим 100 ₽, окупается до 160 ₽
    assert x["sale_cost"] == 500 and x["conversion"] == 0.2
    empty = ads.econ({"spend": 500})                                # расход есть, контактов и продаж нет
    assert empty["profit"] == -500 and empty["contact_cost"] is None and empty["breakeven"] is None


def test_spend_by_hour_from_balance():
    t = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)            # 09:00 МСК
    pts = [(t, 1000.0), (t + timedelta(minutes=5), 900.0), (t + timedelta(minutes=10), 2900.0),   # пополнение 2000
           (t + timedelta(minutes=65), 2800.0), (t + timedelta(minutes=70), 2800.0)]
    spend, topup = analytics.spend_by_hour(pts)
    assert spend == {9: 100.0, 10: 100.0} and topup == {9: 2000.0}


def test_stats_calls_are_paced_per_shop():
    calls = []

    class AV:
        async def _req(self, method, path, json=None):
            calls.append((path, time.monotonic()))
            return {}

    async def go():
        analytics._last_call.clear()
        await asyncio.gather(analytics.stats("A", AV(), "/x", {}, pause=0.2),
                             analytics.stats("A", AV(), "/y", {}, pause=0.2),
                             analytics.stats("B", AV(), "/z", {}, pause=0.2))
    asyncio.run(go())
    a = sorted(t for p, t in calls if p in ("/x", "/y"))
    assert a[1] - a[0] >= 0.19                                       # один магазин — не чаще паузы
    assert len(calls) == 3


def test_sales_view_has_new_client_and_stock_cost():
    assert "AS new_client" in analytics.SCHEMA and "AS stock_cost" in analytics.SCHEMA
    # новые колонки — в конце вида: CREATE OR REPLACE VIEW не даёт вставить их в середину
    view = analytics.SCHEMA.split("CREATE OR REPLACE VIEW panel.sales AS")[1]
    assert view.index("s.*") < view.index("new_client") < view.index("stock_cost")
    assert "panel.purchase_prices (" in analytics.SCHEMA.split("CREATE OR REPLACE VIEW panel.sales")[0]


def test_acquiring_in_ad_profit():
    a = ads.econ({"revenue": 10000, "stock": 3000, "tax": 600, "spend": 4000, "views": 100})
    b = ads.econ({"revenue": 10000, "stock": 3000, "tax": 600, "acq": 70, "spend": 4000, "views": 100})
    assert a["margin"] - b["margin"] == 70 and b["profit"] == 2330 and b["breakeven_bid"] == 63.3


def test_bids_parsing():
    """02.12: ставки Avito — getPromotionsByItemIds и getBids (ответы как у Avito 02.12)."""
    from services.panel import bids
    r = {"items": [{"actionTypeID": 5, "itemID": 8546793300, "manualPromotion": {"bidPenny": 1700}},
                   {"actionTypeID": 5, "itemID": 2, "autoPromotion": {"budgetPenny": 50000}},
                   {"actionTypeID": 5, "itemID": 3}, {"itemID": None}]}
    assert bids.parse_promotions(r) == {8546793300: ("manual", 1700), 2: ("auto", None), 3: ("none", None)}
    assert bids.parse_promotions({"items": []}) == {} and bids.parse_promotions([]) == {}
    rec = {"actionTypeID": 5, "manual": {"bids": [{"valuePenny": 240}], "recBidPenny": 3700, "minBidPenny": 240,
                                         "maxBidPenny": 192000}, "selectedType": "manual"}
    assert bids.parse_rec(rec) == (3700, 240, 192000) and bids.parse_rec({}) == (None, None, None)
    assert bids.avg_bid(46, 3) == 46 / 3 and bids.avg_bid(10, 0) is None and bids.avg_bid(None, 5) is None


def test_ad_bid_economics():
    """Средняя ставка = расход / просмотры (за просмотр списывается ставка); окупаемая — маржа / просмотры."""
    x = ads.econ({"revenue": 10000, "stock": 3000, "tax": 600, "spend": 4000, "contacts": 40, "sales": 8, "views": 400})
    assert x["avg_bid"] == 10 and x["breakeven_bid"] == 16
    assert ads.econ({"spend": 500})["avg_bid"] is None


def test_cpa_balance_is_the_ad_account():
    """02.12: просмотры списываются с рекламного счёта (cpa/v2/balanceInfo), кошелёк real за день не изменился."""
    from shared.avito import AvitoError

    class AV:
        def __init__(self, r):
            self.r = r

        async def _req(self, method, path, json=None):
            assert (method, path) == ("POST", "/cpa/v2/balanceInfo")
            if isinstance(self.r, Exception):
                raise self.r
            return self.r
    ok = asyncio.run(analytics.cpa_balance(AV({"result": {"balance": 43993, "debt": 0, "advance": 42000}})))
    assert ok == 43993 / analytics.CPA_DIV
    assert asyncio.run(analytics.cpa_balance(AV({"result": {}}))) is None
    assert asyncio.run(analytics.cpa_balance(AV(AvitoError("403")))) is None


def test_dash_ads_best_and_worst(monkeypatch):
    """02.12 (Леонид: «одна выручка не показатель»): на дашборде объявления по прибыли — лучшие и худшие, с прошлым периодом."""
    from datetime import date
    rows = [{"item_id": i, "shop": "GameNonStop", "title": f"#{i}", "sales": s, "spend": sp, "profit": p}
            for i, s, sp, p in ((1, 10, 100, 5000), (2, 3, 900, -700), (3, 0, 50, -50), (4, 1, 0, 800), (0, 9, 0, 9000))]
    prev = [{"item_id": 1, "profit": 3000, "sales": 7, "sale_cost": 20.0}]

    async def fake(d, a, b, shop, until=None, live=None):
        return prev if a.month == 10 else rows
    monkeypatch.setattr(ads, "item_rows", fake)
    out = asyncio.run(analytics.top_items(None, date(2026, 11, 2), date(2026, 12, 1), date(2026, 10, 3), date(2026, 11, 1), None,
                                          best=1, worst=5))
    assert [(x["item_id"], x["group"]) for x in out] == [(1, "best"), (2, "worst"), (3, "worst")]   # 0 — без объявления
    assert out[0]["prev_profit"] == 3000 and out[0]["prev_sales"] == 7 and out[1]["prev_profit"] is None
