"""11.12: правила market_test по вводным Макса — рабочая ставка, топ-5, спрос рынка (bidder_market_rules)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from services.panel.bidder_market import demand_level, round_positions, share_state, view_rate
from services.panel.bidder_market_rules import market_decision

MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 12, 11, 14, 0, tzinfo=MSK)
CFG = {"cash_min": 100, "min_bid": None, "max_bid": None, "night": None}
READY = {"ready": True, "level": "normal", "why": "", "round_id": "r", "round_at": "r"}


def item(**kw):
    base = dict(bid=10.0, working=10.0, core=True, core_why="топ-2", bidder_set=False, avito_min=3.0, avito_max=100.0,
                bounds_at=NOW - timedelta(hours=1), market={"position": None}, views_today=3, contacts_today=1)
    return SimpleNamespace(**(base | kw))


def ctx(level="normal", cash=900.0, now=NOW, share=None, **kw):
    return SimpleNamespace(now=now, cash=cash, market_demand=READY | {"level": level} | kw, market_share=share or {})


def run(it, c=None, cfg=None, lim=50.0):
    return market_decision(it, c or ctx(), CFG | (cfg or {}), lim)


def test_high_demand_raises_one_ruble_to_cap():
    d = run(item(), ctx("high"))
    assert (d["action"], d["new_bid"], d["rule"]) == ("up", 11.0, "market_raise")
    d = run(item(bid=13.0), ctx("high"))
    assert d["action"] == "keep" and "потолок" in d["reason"]          # 10 × 1,3 = 13


def test_high_demand_respects_economic_limit_and_position_and_idle_views():
    assert run(item(), ctx("high"), lim=10.5)["action"] == "keep"
    assert run(item(market={"position": 3.0}), ctx("high"))["action"] == "keep"
    d = run(item(views_today=20, contacts_today=0), ctx("high"))
    assert d["action"] == "keep" and "ни одного контакта" in d["reason"]


def test_limit_below_working_never_cuts():
    """Предел по экономике пока с ошибкой: выше предела — не поднимаем, но и не режем рабочую."""
    d = run(item(bid=27.0, working=27.0), ctx("normal"), lim=9.9)
    assert d["action"] == "keep"


def test_low_demand_and_night_lower_to_floor():
    d = run(item(), ctx("low"))
    assert (d["action"], d["new_bid"]) == ("down", 9.0)
    assert run(item(bid=8.0), ctx("low"))["action"] == "keep"         # 10 × 0,8 = 8
    night = run(item(bounds_at=NOW.replace(hour=2)), ctx("high", now=NOW.replace(hour=3)), cfg={"night": [1, 7]})
    assert night["action"] == "down" and "ночь" in night["reason"]


def test_normal_demand_returns_to_working():
    assert run(item(bid=12.0))["new_bid"] == 11.0
    assert run(item(bid=8.0))["new_bid"] == 9.0
    assert run(item())["action"] == "keep"


def test_not_core_stays_on_working_and_unwinds_bidder_moves():
    assert run(item(core=False, bid=12.0), ctx("high"))["action"] == "keep"     # ставку менял не биддер
    d = run(item(core=False, bid=12.0, bidder_set=True), ctx("high"))
    assert (d["action"], d["new_bid"], d["rule"]) == ("down", 10.0, "market_fixed")


def test_holds_without_cash_data_or_bounds():
    assert run(item(), ctx("high", cash=50.0))["rule"] == "market_cash"
    assert run(item(), ctx("high", cash=None))["rule"] == "market_cash"
    assert run(item(), SimpleNamespace(now=NOW, cash=900.0, market_demand={"ready": False}))["rule"] == "market_wait"
    assert run(item(bounds_at=NOW - timedelta(days=2)), ctx("high"))["rule"] == "market_bounds"
    assert run(item(working=None), ctx("high"))["rule"] == "market_working"


def test_no_probe_ratchet_for_invisible_ads():
    """09–11.12: +1 ₽ каждые сутки объявлениям вне топ-30. Теперь без спроса ничего не поднимается."""
    for _ in range(3):
        assert run(item(market={"position": None}), ctx("normal"))["action"] == "keep"


def test_demand_level():
    many = [{"a": 3, "b": 2}] * 6 + [{"a": 2, "b": 2}] * 4
    assert demand_level(many, 10.0, 10.0)[0] == "high"
    assert demand_level(many, 6.0, 10.0)[0] == "low"                     # просмотры рынка ×0,6
    assert demand_level([{"a": 0, "b": 0}] * 10, None, None)[0] == "low"  # оба ушли из топ-8
    assert demand_level([{"a": 2, "b": 2}] * 10, 10.0, 10.0)[0] == "normal"
    assert demand_level([], 1.0, 1.0)[0] is None


def test_view_rate_and_positions():
    t = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    rows = [{"item_id": i, "at": t + timedelta(minutes=m), "total": 100 + i + m, "closed": False}
            for i in range(12) for m in (0, 30)]
    rate, n = view_rate(rows, t, t + timedelta(hours=1))
    assert n == 12 and abs(rate - 60.0) < 1e-6
    assert view_rate(rows[:6], t, t + timedelta(hours=1))[0] is None
    pos = round_positions([[(1, 5), (2, 20)], [(1, 7)], [(1, 6), (2, 30)]], [1, 2, 3])
    assert pos == {1: 6.0, 2: 30.0}


MORNING = NOW.replace(hour=8)


def test_morning_window_raises_unless_market_views_fell():
    m = item(bounds_at=MORNING - timedelta(hours=1))
    d = run(m, ctx("normal", now=MORNING))
    assert d["action"] == "up" and "утро" in d["reason"]
    assert run(m, ctx("low", now=MORNING, view_ratio=0.6))["action"] == "down"
    gns = run(item(bounds_at=NOW.replace(hour=5)), ctx("normal", now=NOW.replace(hour=6)), cfg={"night": [1, 7]})
    assert gns["action"] == "down"                                      # ночь 1–7 перекрывает утро
    five = run(item(bounds_at=NOW.replace(hour=4)), ctx("normal", now=NOW.replace(hour=5)))
    assert five["action"] == "up"                                       # Макс 11.12: утро с 5 до 9
    assert run(item(bounds_at=NOW.replace(hour=8)), ctx("normal", now=NOW.replace(hour=9)))["action"] == "keep"


def test_test_ad_goes_past_cap_to_limit_in_thin_top():
    t = item(bid=13.0, test=True)
    d = run(t, ctx("normal", lead_top8=1.5, share={"state": "losing", "why": ""}), lim=18.4)
    assert d["action"] == "up" and d["new_bid"] == 14.0 and "тестовое" in d["reason"]
    assert run(item(bid=18.0, test=True), ctx("high", lead_top8=2.0), lim=18.4)["action"] == "keep"
    assert run(item(bid=20.0, test=True), ctx("high", lead_top8=2.0), lim=40.0)["action"] == "keep"   # рабочая × 2
    assert run(item(bid=13.0, test=True), ctx("high", lead_top8=5.0), lim=40.0)["action"] == "keep"   # топ не пустой


def test_idle_test_or_hot_ad_returns_to_working():
    d = run(item(bid=14.0, test=True, views_today=20, contacts_today=0), ctx("high", lead_top8=1.5), lim=30.0)
    assert (d["action"], d["new_bid"], d["rule"]) == ("down", 13.0, "market_idle")
    d = run(item(bid=12.0, hot=True, views_today=20, contacts_today=0), ctx("normal"))
    assert d["action"] == "down"


def test_hot_ad_raised_in_normal_demand():
    d = run(item(hot=True), ctx("normal"))
    assert d["action"] == "up" and "стрельнуло" in d["reason"]
    assert run(item(hot=True), ctx("low"))["action"] == "down"


def test_share_signal():
    assert run(item(), ctx("normal", share={"state": "losing", "why": "x"}))["action"] == "up"
    assert run(item(), ctx("high", share={"state": "ahead", "why": "x"}))["action"] == "keep"
    assert share_state(10, [20, 20, 22], 1.0)["state"] == "losing"
    assert share_state(30, [20, 20, 22], 1.0)["state"] == "ahead"
    assert share_state(20, [20, 20, 22], 1.0)["state"] is None
    assert share_state(2, [5, 5], 1.0)["state"] is None                 # мало просмотров — не судим
    assert share_state(10, [20], None)["state"] is None
