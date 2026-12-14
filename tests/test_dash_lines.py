"""Дашборд: подписки и игры раздельно (14.12) — analytics.only + totals."""
from datetime import date

from services.panel import analytics

D, SHOP = date(2026, 12, 10), "GameNonStop"


def facts():
    return {"sales": [{"day": D, "shop": SHOP, "n": 2, "rev": 3000, "est": 0, "est_n": 0, "new_n": 1}],
            "spend": [{"day": D, "shop": SHOP, "kind": "presence", "amt": 500}],
            "own": [{"day": D, "shop": SHOP, "category": "Авитологи", "amt": 100}],
            "traffic": [{"day": D, "shop": SHOP, "views": 100, "contacts": 10}],
            "stock": [{"day": D, "shop": SHOP, "n": 1, "unpriced": 0, "amt": 990}],
            "tax": [{"day": D, "shop": SHOP, "amt": 180}], "acq": [{"day": D, "shop": SHOP, "amt": 21}],
            "games": [{"day": D, "shop": SHOP, "n": 1, "rev": 5000, "amt": 4200, "draft": 1}],
            "personal": [], "full": [{"day": D, "shop": SHOP, "amt": 1000}]}


def test_games_line_is_only_games():
    g = analytics.totals(analytics.only(facts(), "games"))
    assert g["revenue"] == 5000 and g["sales"] == 1 and g["expenses"] == 4200
    assert g["net"] == g["profit"] == 800 and g["avito"] == g["tax"] == g["own"] == g["stock"] == 0


def test_subs_line_has_ads_and_own_costs_without_games():
    s = analytics.totals(analytics.only(facts(), "subs"))
    assert s["revenue"] == 3000 and s["sales"] == 2 and s["games"] == 0 and s["games_n"] == 0
    assert s["avito"] == 500 and s["own"] == 100 and s["tax"] == 180


def test_lines_add_up_to_whole():
    f = facts()
    whole, s, g = (analytics.totals(analytics.only(f, x)) for x in ("", "subs", "games"))
    for k in ("revenue", "expenses", "profit", "net", "sales"):
        assert whole[k] == s[k] + g[k], k
    assert analytics.only(f, "") is f and analytics.only(f, "что-то") is f
