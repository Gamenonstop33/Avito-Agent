"""02.12: биддер ставок — правила (документ «Учёт и реклама Avito», п. 2.2 и 3.2); подготовлен, не включён."""
import asyncio
from datetime import date, datetime, timedelta

from services.panel import bidder
from services.panel.analytics import MSK

GNS, PREM = bidder.config("GameNonStop"), bidder.config("PREMIUM MARKET")


def item(**kw):
    base = dict(item_id=1, title="x", mode="manual", bid=20.0, avito_min=2.4, avito_max=1920.0, rec=37.0,
                views=500, sales=10, margin=10 * 1000.0)
    return bidder.Item(**(base | kw))


def ctx(hour=19, **kw):
    base = dict(now=datetime(2026, 12, 4, hour, 0, tzinfo=MSK), demand=1.0, shop_conv=0.02, shop_margin=900.0,
                alive=0, dead=1, spent_today=None, peak=False)
    return bidder.Ctx(**(base | kw))


def test_defaults_are_off_and_shops_differ():
    assert GNS["mode"] == "off" and PREM["mode"] == "off" and not GNS["pilot"]
    assert GNS["style"] == "top" and PREM["style"] == "low" and PREM["night"] == GNS["night"]   # 11.12: ночь у обоих


def test_limit_from_sale_economics():
    # (1000 маржи с продажи − 300 прибыли) × доля покупающих: (10 + 200×0,02) / (500 + 200) = 0,02 → 14 ₽ за просмотр
    assert round(bidder.limit_bid(item(), ctx(), GNS), 2) == 14.0
    # мало продаж — маржа магазина
    assert round(bidder.limit_bid(item(sales=1, margin=5000, views=100), ctx(), GNS), 2) == round((900 - 300) * 5 / 300, 2)


def test_step_is_limited_and_whole_rubles():
    x = bidder.decide(item(bid=20.0), ctx(), GNS)                  # предел 14 — вниз, но не больше 15% за раз
    assert x.action == "down" and x.new_bid == 17.0 and x.new_bid == int(x.new_bid)
    up = bidder.decide(item(bid=8.0), ctx(), GNS)
    assert up.action == "up" and up.new_bid == 9.0                   # шаг не меньше 1 ₽
    cold = bidder.decide(item(bid=8.0, sales=0, margin=0, views=40), ctx(), GNS)
    assert cold.action == "keep" and "не поднимаем" in cold.reason   # без продаж за окно — не поднимаем


def test_skip_auto_and_manual_override():
    assert bidder.decide(item(mode="auto"), ctx(), GNS).action == "skip"
    assert bidder.decide(item(mode="none", bid=None), ctx(), GNS).action == "skip"
    now = ctx().now
    x = bidder.decide(item(bid=25.0, last_set=17.0, last_set_at=now - timedelta(hours=3)), ctx(), GNS)
    assert x.action == "skip" and "вручную" in x.reason
    held = bidder.decide(item(bid=17.0, last_set=17.0, last_set_at=now - timedelta(minutes=20)), ctx(), GNS)
    assert held.action == "keep" and held.new_bid == 17.0


def test_night_top_shop_goes_to_minimum_low_shop_keeps_working():
    x = bidder.decide(item(bid=20.0), ctx(hour=3), GNS)
    assert x.action == "down" and x.new_bid == 3.0                   # минимум Avito 2,40 → целые 3 ₽, ночью — сразу
    y = bidder.decide(item(bid=8.0), ctx(hour=3), PREM)
    assert y.new_bid != 3.0 and "низких ставках" in y.reason
    assert bidder.decide(item(bid=20.0), ctx(hour=3, peak=True), GNS).new_bid != 3.0   # в пик ночью не выключаем


def test_no_sales_budget_and_live_market():
    x = bidder.decide(item(bid=20.0, sales=0, margin=0, views=300), ctx(), GNS)
    assert x.action == "down" and "ни одной продажи" in x.reason and x.new_bid == 17.0
    b = bidder.decide(item(bid=20.0), ctx(spent_today=9000.0), GNS | {"daily_budget": 8000})
    assert b.new_bid == 3.0 and "бюджет" in b.reason
    # продажи идут — держим ставку, если она в пределе, даже в тихий час
    held = bidder.decide(item(bid=12.0), ctx(demand=0.4, alive=3), GNS)
    assert held.action == "keep" and held.new_bid == 12.0 and "рынок живой" in held.reason
    quiet = bidder.decide(item(bid=12.0), ctx(demand=0.4, alive=0), GNS)
    assert quiet.action == "down"
    dead = bidder.decide(item(bid=14.0), ctx(demand=1.0, dead=0), GNS)
    assert dead.action == "down" and "продаж нет" in dead.reason


def test_peaks_and_hours():
    assert bidder.is_peak(date(2026, 12, 25)) and bidder.is_peak(date(2027, 1, 9)) and bidder.is_peak(date(2027, 3, 8))
    assert not bidder.is_peak(date(2026, 12, 24)) and not bidder.is_peak(date(2027, 1, 10))
    assert bidder.in_hours(3, [1, 9]) and not bidder.in_hours(9, [1, 9])
    assert bidder.in_hours(23, [23, 8]) and bidder.in_hours(2, [23, 8]) and not bidder.in_hours(12, [23, 8])


def test_nothing_is_written_without_live_flag(monkeypatch):
    monkeypatch.delenv("BIDDER_LIVE", raising=False)

    class AV:
        async def _req(self, *a, **kw):
            raise AssertionError("ставка ушла в Avito")
    dec = [{"action": "up", "item_id": 1, "bid": 8.0, "new_bid": 9.0, "reason": "r"}]
    assert asyncio.run(bidder.apply(None, AV(), "GameNonStop", dec, GNS | {"mode": "auto", "pilot": [1]}))["sent"] == 0
    assert asyncio.run(bidder.rollback(None, AV(), "GameNonStop", datetime.now(MSK))) == 0


class FakeDB:
    """Ставки и настройки в памяти: bids — {номер: (режим, копейки)}, cfg — то, что сохранено в кабинете."""
    def __init__(self, bids, cfg):
        self.bids, self.cfg, self.log = bids, cfg, []

    async def fetchval(self, sql, *a):
        assert "bidder_config" in sql
        return self.cfg

    async def fetchrow(self, sql, item):
        mode, penny = self.bids[item]
        return {"mode": mode, "bid_penny": penny}

    async def execute(self, sql, *a):
        if sql.startswith("INSERT INTO panel.bidder_log"):
            self.log.append((a[1], a[2], a[3], a[5]))
        elif sql.startswith("UPDATE panel.avito_bids"):
            self.bids[a[0]] = ("manual", a[1])


class FakeAvito:
    def __init__(self, fail=()):
        self.sent, self.fail, self.hook = [], fail, None

    async def _req(self, method, path, json=None):
        self.sent.append(json)
        if self.hook:
            self.hook()
        if json["itemID"] in self.fail:
            raise RuntimeError("400")
        return {}


def dec(item_id, bid, new):
    return {"action": "up" if new > bid else "down" if new < bid else "keep", "item_id": item_id, "bid": bid, "new_bid": new,
            "reason": "r"}


def test_apply_scope_pilot_and_all(monkeypatch):
    """02.12: «запускай везде все, кроме топ 1 объявлений»."""
    monkeypatch.setenv("BIDDER_LIVE", "1")
    monkeypatch.setattr(bidder, "SET_PAUSE", 0)
    ds = [dec(1, 8.0, 9.0), dec(2, 8.0, 7.0), dec(3, 8.0, 8.0), dec(4, 8.0, 7.0)]
    for cfg, want in (({"mode": "auto", "pilot": [1, 3]}, [1]),
                      ({"mode": "auto", "scope": "all", "exclude": [4], "pilot": [1]}, [1, 2]),
                      ({"mode": "advise", "scope": "all"}, [])):
        db, av = FakeDB({i: ("manual", 800) for i in range(1, 5)}, cfg), FakeAvito()
        r = asyncio.run(bidder.apply(db, av, "GameNonStop", ds, bidder.config("GameNonStop", cfg)))
        assert [x["itemID"] for x in av.sent] == want and r["sent"] == len(want)
    assert not bidder.is_managed(bidder.config("GameNonStop", {"mode": "auto", "pilot": [5], "exclude": [5]}), 5)
    top = bidder.decide(item(item_id=4), ctx(), GNS | {"exclude": [4]})
    assert top.action == "skip" and top.rule == "exclude" and "галочка" in top.reason


def test_apply_stops_and_skips(monkeypatch):
    monkeypatch.setenv("BIDDER_LIVE", "1")
    monkeypatch.setattr(bidder, "SET_PAUSE", 0)
    warned = []

    async def warn(shop, text):
        warned.append(text)
    monkeypatch.setattr(bidder, "warn", warn)
    cfg = {"mode": "auto", "scope": "all"}
    ds = [dec(i, 8.0, 7.0) for i in range(1, 9)]
    run = lambda db, av: asyncio.run(bidder.apply(db, av, "GameNonStop", ds, bidder.config("GameNonStop", cfg)))
    bids_ = lambda: {i: ("manual", 800) for i in range(1, 9)}
    # один отказ не останавливает остальных
    r = run(FakeDB(bids_(), cfg), FakeAvito(fail=[1]))
    assert (r["sent"], r["failed"]) == (7, 1) and not warned
    # Avito не принимает ничего — прекращаем и предупреждаем
    av = FakeAvito(fail=range(1, 9))
    r = run(FakeDB(bids_(), cfg), av)
    assert len(av.sent) == bidder.MAX_FAILS and r["sent"] == 0 and warned
    # выключили посреди серии — остальное не уходит
    db, av = FakeDB(bids_(), cfg), FakeAvito()
    av.hook = lambda: setattr(db, "cfg", {"mode": "off"}) if len(av.sent) == 2 else None
    r = run(db, av)
    assert len(av.sent) == 2 and "выключили" in r["note"]
    # ставку поменяли, пока шла серия — не перезаписываем
    db = FakeDB(bids_() | {3: ("manual", 2000), 4: ("auto", None)}, cfg)
    r = run(db, FakeAvito())
    assert (r["sent"], r["skipped"]) == (6, 2) and db.bids[3] == ("manual", 2000)


def test_manual_changes_found_and_ours_not():
    """02.12, Макс: «если кто-то ставку изменит вручную, сразу алерт всем»."""
    from services.panel import bids
    bids._gone.clear()
    now = datetime(2026, 12, 2, 22, 0, tzinfo=MSK)
    m = lambda p: ("manual", p)
    prev = {1: m(3400), 2: m(1000), 3: m(1000), 4: m(1000), 5: m(1000), 6: m(1000)}
    got = {1: m(5000), 2: m(1000), 3: m(1200), 4: ("auto", None), 5: m(900), 6: ("none", None), 7: m(700)}
    ours = {3: (12.0, 10.0, now - timedelta(minutes=1), True, 33),        # Avito ещё отдаёт прежнюю — ждём
            5: (10.0, 9.0, now - timedelta(minutes=1), False, 55)}       # ответ не дошёл, но ставка встала — это биддер
    changed, wait, confirmed = bids.manual_changes(prev, got, ours, now)
    assert changed == [(1, m(3400), m(5000)), (4, m(1000), ("auto", None))]      # 7 — новое объявление, не смена
    assert wait == {3, 6} and confirmed == [55]
    changed, wait, _ = bids.manual_changes(prev, {6: ("none", None)}, {}, now)     # второй раз подряд — верим
    assert changed == [(6, m(1000), ("none", None))] and not wait
    late = {3: (12.0, 10.0, now - timedelta(minutes=20), True, 33)}                 # давно — вернули руками
    assert bids.manual_changes(prev, {3: m(1200)}, late, now)[0] == [(3, m(1000), m(1200))]


def test_manual_alert_text():
    from services.panel import bids
    r = {"title": "Подписка", "old_mode": "manual", "old_penny": 3400, "new_mode": "manual", "new_penny": 5000,
         "at": datetime(2026, 12, 2, 22, 5, tzinfo=MSK), "item_id": 77}
    t = bids.alert_text("GameNonStop", [r], 1)
    assert "ВРУЧНУЮ · GameNonStop" in t and "34 ₽ → 50 ₽" in t and "avito.ru/77" in t and "сутки" in t and "22:05" in t
    assert "сутки" not in bids.alert_text("GameNonStop", [r], 0)                  # топ-1 биддер не ведёт
    many = bids.alert_text("GameNonStop", [r | {"new_mode": "none", "new_penny": None}] * 40, 38)
    assert "объявлений: 40" in many and "и ещё 25" in many and "продвижение выключено" in many and "38 из 40" in many


def test_manual_change_respected_for_a_day():
    now = ctx().now
    x = bidder.decide(item(manual_at=now - timedelta(hours=23)), ctx(), GNS)
    assert x.action == "skip" and x.rule == "manual" and "вручную" in x.reason
    assert bidder.decide(item(manual_at=now - timedelta(hours=25)), ctx(), GNS).action != "skip"


def test_config_from_panel_is_checked():
    """02.12: настройки биддера правятся в кабинете — только известные ключи и в разумных пределах."""
    import pytest
    from fastapi import HTTPException
    c = bidder.clean_config({"mode": "advise", "profit_per_sale": "250", "daily_budget": "", "min_bid": 3, "max_bid": "60",
                             "night": [1, 7], "step": 0.2, "pilot": ["8546793300", 7961174460, 7961174460], "evil": 1})
    assert c == {"mode": "advise", "profit_per_sale": 250, "daily_budget": None, "min_bid": 3, "max_bid": 60,
                 "night": [1, 7], "step": 0.2, "pilot": [7961174460, 8546793300]}
    assert bidder.clean_config({"night": None}) == {"night": None}
    for bad in ({"mode": "on"}, {"profit_per_sale": -1}, {"min_bid": 50, "max_bid": 10}, {"night": [3, 3]},
                {"step": 0.9}, {"scope": "top"}, {"exclude": ["x"]}, {"pilot": "123"}, {"pilot": ["x"]}, {"hold_minutes": 5}):
        with pytest.raises(HTTPException):
            bidder.clean_config(bad)


def test_anchor_ads_held_by_day():
    """02.12, Макс: опорные объявления (доверие Avito) днём держат позицию."""
    assert bidder.decide(item(bid=12.0), ctx(demand=0.4), GNS).action == "down"
    held = bidder.decide(item(bid=12.0, sales30=12), ctx(demand=0.4), GNS)
    assert held.action == "keep" and "позицию держим" in held.reason and held.anchor
    # дороже предела — опорное тоже снижаем, но шагом
    assert bidder.decide(item(bid=20.0, sales30=12), ctx(), GNS).new_bid == 17.0
    # «без продаж за окно» опорного не роняет
    assert bidder.decide(item(bid=10.0, sales=0, margin=0, views=300, sales30=12), ctx(), GNS).rule != "no_sale"


def test_phase_ramps_around_night():
    """Голосовые Макса 02.12: GameNonStop ночью не работает, переходы плавные (23 — ⅔, 0 — ⅓, 1–4 — ночь, 5 — ⅓, 6 — ⅔)."""
    ph = lambda h: bidder.phase(h, [1, 7], 2)
    assert ph(22) == ("day", 1.0) and ph(7) == ("day", 1.0) and ph(12)[0] == "day"
    assert ph(23)[0] == "evening" and round(ph(23)[1], 2) == 0.67 and round(ph(0)[1], 2) == 0.33
    assert all(ph(h) == ("night", 0.0) for h in (1, 2, 3, 4))
    assert ph(5)[0] == "morning" and round(ph(5)[1], 2) == 0.33 and round(ph(6)[1], 2) == 0.67
    assert bidder.phase(3, None, 2) == ("day", 1.0) and bidder.phase(0, [1, 7], 0) == ("day", 1.0)


def test_night_off_for_all_with_smooth_steps():
    now = lambda h: ctx(hour=h).now
    ev = bidder.decide(item(bid=30.0, sales30=12), ctx(hour=23), GNS)
    assert ev.rule == "evening" and ev.new_bid == 20.0 and ev.day_bid == 30.0          # ⅔ дневной, и у опорного
    ev2 = bidder.decide(item(bid=20.0, sales30=12, day_bid=30.0, last_set=20.0, last_set_at=now(0) - timedelta(minutes=70)),
                        ctx(hour=0), GNS)
    assert ev2.new_bid == 10.0 and ev2.day_bid == 30.0
    n = bidder.decide(item(bid=10.0, sales30=12, day_bid=30.0, last_set=10.0, last_set_at=now(1) - timedelta(minutes=70)),
                      ctx(hour=1), GNS)
    assert n.rule == "night" and n.new_bid == 3.0 and n.day_bid == 30.0                 # ночью минимум и опорным
    m = bidder.decide(item(bid=3.0, day_bid=30.0, last_set=3.0, last_set_at=now(5) - timedelta(hours=4)), ctx(hour=5), GNS)
    assert m.rule == "morning" and m.new_bid == 10.0
    m2 = bidder.decide(item(bid=10.0, day_bid=30.0, last_set=10.0, last_set_at=now(6) - timedelta(minutes=70)), ctx(hour=6), GNS)
    assert m2.new_bid == 20.0
    # 7:00 — день, шаг от дневной ставки 30 (предел 14 → 30 − 15% = 25,5 → 26)
    d7 = bidder.decide(item(bid=20.0, day_bid=30.0, last_set=20.0, last_set_at=now(7) - timedelta(minutes=70)), ctx(hour=7), GNS)
    assert d7.rule == "day" and d7.new_bid == 26.0 and "дневной ставки" in d7.reason
    # PREMIUM и пики — ночи нет
    assert bidder.decide(item(bid=8.0), ctx(hour=3), PREM).rule == "day"
    assert bidder.decide(item(bid=20.0), ctx(hour=3, peak=True), GNS).rule == "day"


def test_budget_only_for_unsold_and_not_in_peak():
    cfg = GNS | {"daily_budget": 8000}
    assert bidder.decide(item(bid=8.0, sales=0, sales30=0, views=40, margin=0), ctx(spent_today=9000.0), cfg).rule == "budget"
    assert bidder.decide(item(bid=20.0, sales30=12), ctx(spent_today=9000.0), cfg).rule == "day"
    assert bidder.decide(item(bid=8.0, sales=0, sales30=0, views=40, margin=0), ctx(spent_today=9000.0, peak=True), cfg).rule == "day"


def test_pilot_breakeven_slow_and_position_guard():
    cfg = GNS | {"pilot": [1]}
    # в безубыток: предел без 300 ₽ прибыли — (1000 − 0) × 0,02 = 20 ₽
    x = bidder.decide(item(bid=30.0), ctx(), cfg)
    assert x.lim == 20.0 and x.action == "down" and x.new_bid == 28.0 and "безубыток" in x.reason   # шаг 5%, не 15%
    now = ctx().now
    wait = bidder.decide(item(bid=28.0, last_set=28.0, last_set_at=now - timedelta(hours=3)), ctx(), cfg)
    assert wait.action == "keep" and "не чаще" in wait.reason
    go = bidder.decide(item(bid=28.0, last_set=28.0, last_set_at=now - timedelta(hours=7)), ctx(), cfg)
    assert go.action == "down"
    # ставка ниже на 10%, а просмотры упали на 40% — теряем позицию, дальше не снижаем
    stop = bidder.decide(item(bid=27.0, last_set=27.0, last_set_at=now - timedelta(hours=7), bid_base=30.0,
                              views_base=100.0, views_now=60.0), ctx(), cfg)
    assert stop.rule == "position" and stop.action == "keep" and "теряем позицию" in stop.reason
    fine = bidder.decide(item(bid=27.0, last_set=27.0, last_set_at=now - timedelta(hours=7), bid_base=30.0,
                              views_base=100.0, views_now=85.0), ctx(), cfg)
    assert fine.rule == "day" and fine.action == "down"


def test_premium_push_up_to_limit():
    low = bidder.decide(item(bid=8.0), ctx(), PREM)
    push = bidder.decide(item(bid=8.0), ctx(), PREM | {"push": [1]})
    assert low.target < push.target and "до предела" in push.reason


def test_new_ads_probation():
    x = bidder.decide(item(bid=8.0, sales=0, margin=0, views=40, sales30=0), ctx(shop_avg_bid=5.0), GNS)
    assert x.action == "down" and x.new_bid == 7.0 and "испытательный срок" in x.reason
    # первая продажа за 30 дней — испытательный срок кончился
    assert "испытательный" not in bidder.decide(item(bid=8.0, sales30=1), ctx(shop_avg_bid=5.0), GNS).reason


def test_new_config_keys():
    c = bidder.clean_config({"anchor_sales": "15", "ramp_hours": 2, "ahead_hours": "3", "pilot_profit": 0,
                             "pilot_step": 0.05, "pilot_hold_minutes": 360, "views_drop": 0.2, "push": ["2", 1],
                             "night_hold": [1]})
    assert c == {"anchor_sales": 15, "ramp_hours": 2, "ahead_hours": 3, "pilot_profit": 0, "pilot_step": 0.05,
                 "pilot_hold_minutes": 360, "views_drop": 0.2, "push": [1, 2]}
    import pytest
    from fastapi import HTTPException
    for bad in ({"anchor_sales": 1}, {"ramp_hours": 9}, {"pilot_step": 0.9}, {"push": "1"}, {"views_drop": 0}):
        with pytest.raises(HTTPException):
            bidder.clean_config(bad)


def test_demand_looks_ahead():
    class D:
        async def fetch(self, sql, *a):
            # среда (3): 19 ч — тихо, 20 ч — много
            return [{"dow": 3, "h": 19, "n": 0}, {"dow": 3, "h": 20, "n": 100}] + [{"dow": 1, "h": 1, "n": 68}]
    now = datetime(2026, 12, 2, 19, 0, tzinfo=MSK)
    assert asyncio.run(bidder.demand_index(D(), "GameNonStop", now)) < 1
    assert asyncio.run(bidder.demand_index(D(), "GameNonStop", now, 2)) > 1


def test_step5_day_cap_and_no_raise_without_sales():
    """Шаг 5 (06.12): днём за сутки не выше +30% к ставке суток назад; нет продаж 3 ч — не поднимаем."""
    cfg = GNS | {"step": 0.5}
    free = bidder.decide(item(bid=8.0), ctx(), cfg)
    assert free.action == "up" and free.new_bid == 12.0
    capped = bidder.decide(item(bid=8.0, day_base=8.0), ctx(), cfg)
    assert capped.new_bid == 10.0 and "за сутки не выше +30%" in capped.reason
    assert bidder.decide(item(bid=8.0, day_base=10.0), ctx(), cfg).new_bid == 12.0     # с утра уже был выше — можно
    still = bidder.decide(item(bid=8.0), ctx(dead=0), GNS)
    assert still.action == "keep" and "нет продаж 3 ч — не поднимаем" in still.reason
    # ступени ночи — возврат к дневной: потолок суток их не касается
    assert bidder.decide(item(bid=3.0, day_bid=20.0, day_base=3.0), ctx(hour=6), GNS).new_bid == 13.0


def test_step5_checkboxes_and_no_money():
    assert bidder.decide(item(bid=8.0), ctx(), GNS | {"up": False}).action == "keep"
    down = bidder.decide(item(bid=20.0), ctx(), GNS | {"down": False})
    assert down.action == "keep" and "«Снижать» снята" in down.reason
    broke = bidder.decide(item(bid=20.0), ctx(cash=0.0), GNS)
    assert broke.action == "keep" and "рекламном счёте" in broke.reason      # Макс 04.12: без аванса не к минимуму
    assert bidder.decide(item(bid=20.0), ctx(cash=500.0), GNS).action == "down"
    assert bidder.decide(item(bid=20.0), ctx(hour=3, cash=0.0), GNS).new_bid == 3.0   # ночь — своя настройка
    c = bidder.clean_config({"up": False, "down": True, "day_up": "0.3", "cash_min": 100, "pos_drop": 0.4})
    assert c == {"up": False, "down": True, "day_up": 0.3, "cash_min": 100, "pos_drop": 0.4}
    import pytest
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        bidder.clean_config({"up": "да"})


def test_step5_position_vs_demand():
    """Макс п.10: доля объявления в просмотрах магазина упала, а ставку не снижали — теряем позицию, не снижаем."""
    lost = item(bid=20.0, bid_then=21.0, share_base=0.2, share_now=0.1)
    x = bidder.decide(lost, ctx(views_base=1000.0, views_now=980.0), GNS)
    assert x.rule == "position" and x.action == "keep" and "у магазина −2%" in x.reason
    # упал весь магазин — доля та же: это спрос, снижаем как обычно
    assert bidder.decide(item(bid=20.0, bid_then=21.0, share_base=0.2, share_now=0.19), ctx(), GNS).action == "down"
    # сами снизили ставку вдвое — падение доли этим и объясняется
    assert bidder.lost_position(item(bid=10.0, bid_then=20.0, share_base=0.2, share_now=0.1), ctx(), GNS) is None


def test_step5_kind_margin_prior():
    """Подписки и игры — своя маржа, пока у объявления меньше 3 продаж."""
    c = ctx(kind_margin={"sub": 700.0, "game": 900.0}, kind_conv={"game": 0.01})
    sub = bidder.limit_bid(item(sales=0, margin=0, views=0), c, GNS)
    game = bidder.limit_bid(item(sales=0, margin=0, views=0, kind="game"), c, GNS)
    assert round(sub, 2) == round((700 - 300) * 0.02, 2) and round(game, 2) == round((900 - 300) * 0.01, 2)
    assert bidder.kind_of("GTA 6 PS5 ключ") == "game" and bidder.kind_of("Подписка Xbox Game Pass Ultimate") == "sub"
    assert bidder.kind_of("Xbox Game Pass + GTA 6") == "sub" and bidder.kind_of("x", sales=4, games=3) == "game"
    sql = bidder.net_sales_sql("PREMIUM MARKET")
    assert "crm2.game_sales" in sql and "gateway2.chats" in sql and "personal_prices" in sql and "2026-12-01" in sql


def test_step5_watch_alerts(monkeypatch):
    sent = []

    async def alert(d, text, *a, **kw):
        sent.append(text)
    monkeypatch.setattr(bidder.alerts, "send_alert", alert)
    monkeypatch.setattr(bidder, "VK_ALERTS_ENABLED", True)   # с 10.12 в ВК выключено — проверяем саму логику

    class D:
        def __init__(self):
            self.state, self.ads = {}, [{"item_id": 5, "title": "GTA", "status": "blocked", "url": None}]

        async def fetch(self, sql, *a):
            if "panel.state" in sql:
                return [{"key": k, "value": v, "at": t} for k, (v, t) in self.state.items()]
            return self.ads

        async def execute(self, sql, k, v):
            self.state[k] = (v, datetime.now(MSK))
    d = D()
    asyncio.run(bidder.watch(d, "GameNonStop", []))
    assert not sent and d.state["ad:5"][0] == "blocked"            # первый запуск — запомнили без алерта
    d.ads.append({"item_id": 6, "title": "Game Pass", "status": "rejected", "url": None})
    lost = [{"item_id": 7, "title": "Подписка", "bid": 20.0, "bid_then": 21.0, "why": "доля упала"}]
    asyncio.run(bidder.watch(d, "GameNonStop", lost))
    assert len(sent) == 1 and "отклонено" in sent[0] and "заблокировано" not in sent[0] and "📉 «Подписка»" in sent[0]
    asyncio.run(bidder.watch(d, "GameNonStop", lost))
    assert len(sent) == 1                                          # повторно — не раньше чем через 3 дня


def test_serp_top_does_not_raise_further():
    # 08.12: по выдаче — уже в топ-3, выше поднимать незачем (без выдачи то же объявление поднялось бы 8 → 9)
    x = bidder.decide(item(bid=8.0, serp_query="гейм пасс", serp_now=2.0, serp_base=2.5), ctx(), GNS)
    assert x.action == "keep" and x.rule == "serp_top" and "уже 2-е место" in x.reason
    assert bidder.decide(item(bid=8.0, serp_query="гейм пасс", serp_now=7.0, serp_base=7.0), ctx(), GNS).action == "up"


def test_serp_lost_position_beats_share():
    # было 8-е, стало 20-е, ставку не снижали — не снижаем, причина по выдаче
    lost = item(bid=20.0, bid_then=21.0, serp_query="гейм пасс", serp_base=8.0, serp_now=20.0)
    x = bidder.decide(lost, ctx(), GNS)
    assert x.action == "keep" and x.rule == "position" and "8-е → 20-е" in x.reason
    gone = bidder.serp_lost(item(bid=20.0, bid_then=20.0, serp_query="q", serp_base=10.0, serp_now=51.0), GNS)
    assert gone and "нет в топ-50" in gone
    # выдача есть и место то же — доля в просмотрах уже не решает: снижаем как обычно
    same = item(bid=20.0, bid_then=21.0, share_base=0.2, share_now=0.1, serp_query="q", serp_base=5.0, serp_now=6.0)
    assert bidder.lost_position(same, ctx(), GNS) is None and bidder.decide(same, ctx(), GNS).action == "down"
    # ставку снизили сами — падение места объяснимо
    assert bidder.serp_lost(item(bid=15.0, bid_then=20.0, serp_query="q", serp_base=8.0, serp_now=20.0), GNS) is None
    # было ниже топ-30 — не судим
    assert bidder.serp_lost(item(bid=20.0, bid_then=20.0, serp_query="q", serp_base=35.0, serp_now=51.0), GNS) is None


def test_serp_positions_best_query_and_absent_as_51():
    class D:
        async def fetch(self, sql, *a):
            assert "market.serp" in sql and a[0] == "/brands/137i"
            return [  # объявление 1: в «гейм пасс» стоит выше, в часе 1 снимок из 3 без него → (4+4+51)/3
                {"item_id": 1, "query": "xbox", "n_now": 6, "n_base": 100, "k_now": 6, "s_now": 60, "k_base": 100, "s_base": 1000},
                {"item_id": 1, "query": "гейм пасс", "n_now": 3, "n_base": 100, "k_now": 2, "s_now": 8, "k_base": 100, "s_base": 400},
                {"item_id": 2, "query": "xbox", "n_now": 1, "n_base": 100, "k_now": 1, "s_now": 5, "k_base": 100, "s_base": 500}]
    r = asyncio.run(bidder.serp_positions(D(), "GameNonStop", ctx().now))
    assert r == {1: {"serp_query": "гейм пасс", "serp_now": 19.7, "serp_base": 4.0}}   # у 2 — 1 снимок за час, мало
    assert asyncio.run(bidder.serp_positions(D(), "Неизвестный", ctx().now)) == {}
