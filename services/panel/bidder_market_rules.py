"""Правила strategy=market_test (11.12, переделка по вводным Макса 07–11.12; Леонид: «скорректируй работу биддера
по вводным макса»).

Что было не так в версии 09–10.12: каждые сутки +1 ₽ всем объявлениям, которых нет в топ-30 («проба»), снижений
не было ни одного; «спрос» — прирост просмотров пяти конкурентов за соседние 30 минут (утренний рост и шум).
Наших объявлений в топ-30 выдачи всего два (лидер GameNonStop и 7961490760), поэтому позиция почти ничего не
говорит о наших объявлениях — решает спрос рынка и экономика.

Вводные Макса:
 - «логика на продажах — только на топовых объявлениях, где ставка плавает в зависимости от спроса; объявления,
   где совсем мало продаж, настроены быть под нужную цену, там не нужна игра ставками» → ведём топ-5 по продажам
   за 30 (60) дней; остальные держим на рабочей ставке;
 - «если какое-то вдруг стрельнуло — увидеть и разогнать» → объявление с 2+ продажами за 7 дней тоже ведём;
 - «нет продаж — не повод занижать, конверсия хорошая» → отсутствие продаж ставку не снижает;
 - «два крупных конкурента: когда спроса нет — одно объявление в топе, остальные ниже; 3+ объявления в топ-8 —
   спрос высокий» (11.12 00:41, «не основополагающее, одно из правил») → вместе с просмотрами рынка
   к тем же часам прошлых дней (bidder_market.market_demand);
 - «на топ-5 в высокий спрос те же продажи, что на топ-1» → видное объявление в топ-4 выше не поднимаем;
 - «просто просмотры летят и не пишут — понижаем до допустимых пределов» → есть просмотры за сегодня, нет
   контактов — не поднимаем, возвращаем к рабочей.

Рабочая ставка — panel.bidder_working: ставка объявления на момент запуска этих правил (после отката проб 11.12),
ручная смена ставки становится новой рабочей. Ведомое объявление ходит по 1 ₽ за полный обход:
 - спрос высокий — вверх, не выше рабочей × (1 + market_day_up) и не выше предела по экономике
   (если рабочая уже выше предела — не поднимаем, но и не режем: предел пока считается с ошибкой, см. учёт);
 - спрос низкий (и ночь GameNonStop) — вниз, не ниже рабочей × (1 − market_day_down);
 - обычный — обратно к рабочей.
Пустой рекламный счёт, нет свежего обхода, нет границ Avito — ставку держим.

Дополнено 11.12 (Леонид: «делай пункты 1–4»):
 1) утро (5–9, Макс 11.12 21:17; если ночь магазина заходит на утро — после ночи): «топ с ночи редеет, в него можно встать дешевле, чем днём» —
    ведомые поднимаем, как в высокий спрос, если просмотры рынка не упали (×0,7 и ниже);
 2) тестовое объявление — одно на магазин, с трастом Avito: лучшее по продажам после главного (или
    market_test_item): утром или когда у двух крупных в топ-8 не больше 2 объявлений тянем к топ-4 выше потолка
    +30% — до предела по экономике, но не выше рабочей × 2; смотрят, но не пишут (15+ просмотров за день без
    контактов) — возвращаем к рабочей;
 3) «стрельнуло» — продажи за 7 дней ≥ 2 и ≥ 35% продаж за 30 дней: разгоняем и в обычный спрос; смотрят, но не
    пишут — к рабочей;
 4) наши просмотры против рынка: прирост просмотров магазина за 3 часа к тем же часам прошлых дней против того же
    у объявлений топ-30. Нас смотрят заметно меньше рынка (×0,7) — поднимаем и в обычный спрос; заметно больше
    (×1,3) — в высокий спрос дальше не поднимаем.

Модуль чистый: без API, без базы.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import math
from typing import Any


MARKET_DEFAULTS = {
    "market_day_up": 0.3,       # ведомое объявление: не выше рабочей × 1,3
    "market_day_down": 0.2,     # … не ниже рабочей × 0,8
    "market_top_n": 5,          # ведём топ-N по продажам за 30 дней (Макс 08.12: «топ 5 по продажам за 30 и 60 дней»)
    "market_hot_sales7": 2,     # «стрельнуло»: столько продаж за 7 дней
    "market_top_pos": 4,        # видное объявление на этом месте и выше в высокий спрос не поднимаем
    "market_idle_views": 15,    # столько просмотров за сегодня без контактов — не поднимаем
    "market_morning_from": 5,   # утро (Макс 11.12 21:17: «с 5 до 9»): топ с ночи редеет, в него можно встать дешевле
    "market_morning_to": 9,
    "market_thin_top8": 2,      # у двух крупных конкурентов в топ-8 столько и меньше — выдача полупустая
    "market_test_cap": 2.0,     # тестовое объявление в полупустой выдаче: не выше рабочей × 2 и предела по экономике
    "market_hot_pace": 0.35,    # «стрельнуло»: продаж за 7 дней не меньше этой доли от продаж за 30
}
EPS = 1e-7
LEVELS = {"high": "высокий", "normal": "обычный", "low": "низкий", "night": "ночь магазина",
          "morning": "утро — топ полупустой"}


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def setting(cfg: dict, key: str) -> float:
    value = _number(cfg.get(key))
    return MARKET_DEFAULTS[key] if value is None or value < 0 else value


def in_night(hour: int, night) -> bool:
    if not night:
        return False
    a, b = night
    return a <= hour < b if a < b else hour >= a or hour < b


def market_decision(it: Any, ctx: Any, cfg: dict, lim: float | None) -> dict:
    """Решение по одному объявлению. Вызывающий уже отсеял exclude, лидера, не ручные ставки и ручную смену за сутки."""
    bid = _number(getattr(it, "bid", None))
    work = _number(getattr(it, "working", None))
    limit = _number(lim)
    demand = getattr(ctx, "market_demand", None) or {}
    market = getattr(it, "market", None) or {}
    level = demand.get("level")
    now = getattr(ctx, "now", None)
    view_ratio = _number(demand.get("view_ratio"))
    if isinstance(now, datetime) and level in ("high", "normal", "low"):
        if in_night(now.hour, cfg.get("night")):
            level = "night"
        elif level != "high" and in_night(now.hour, [int(setting(cfg, "market_morning_from")),
                                                      int(setting(cfg, "market_morning_to"))]) \
                and not (view_ratio is not None and view_ratio <= 0.7):
            level = "morning"
    lead = _number(demand.get("lead_top8"))
    thin = lead is not None and lead <= setting(cfg, "market_thin_top8")
    share = getattr(ctx, "market_share", None) or {}
    extra = {"strategy": "market_test", "working": work, "core": getattr(it, "core", False),
             "core_why": getattr(it, "core_why", ""), "demand": demand, "level": level,
             "position": market.get("position"), "views_today": getattr(it, "views_today", None),
             "contacts_today": getattr(it, "contacts_today", None), "market": market, "guards": {},
             "hot": getattr(it, "hot", False), "test": getattr(it, "test", False), "share": share, "thin": thin}
    signal = {"round_id": demand.get("round_id"), "round_at": demand.get("round_at"), "direction": 0, "streak": 0}
    extra["signal"] = signal

    def result(rule: str, reason: str, new: float | None = None) -> dict:
        chosen = bid if new is None else float(new)
        action = "keep"
        if bid is not None and chosen is not None:
            action = "up" if chosen > bid + EPS else "down" if chosen < bid - EPS else "keep"
        if action != "keep":
            signal.update(direction=1 if action == "up" else -1, streak=1)
        return {"new_bid": chosen, "target": None if new is None else float(new), "lim": limit,
                "action": action, "rule": rule, "reason": reason, "extra": extra}

    if bid is None or bid <= 0:
        return result("market_bid", "текущая ставка неизвестна — не трогаем")
    if work is None or work <= 0:
        return result("market_working", "рабочая ставка не записана — держим")

    cash = _number(getattr(ctx, "cash", None))
    cash_min = max(0.0, _number(cfg.get("cash_min", 100)) or 0.0)
    if cash is None or cash < cash_min or cash <= 0:
        why = "нет свежего остатка" if cash is None else f"на рекламном счёте {cash:g} ₽"
        return result("market_cash", f"{why} — держим ставку")

    avito_min = _number(getattr(it, "avito_min", None))
    avito_max = _number(getattr(it, "avito_max", None))
    floor = max(avito_min or 1.0, _number(cfg.get("min_bid")) or 0.0)
    ceiling = min(avito_max or 1e9, _number(cfg.get("max_bid")) or 1e9)
    floor = float(math.ceil(floor - EPS))
    ceiling = float(math.floor(ceiling + EPS))
    extra["bounds"] = {"min": floor, "max": ceiling, "avito_known": avito_min is not None and avito_max is not None}

    def step_to(target: float) -> float:
        """1 ₽ в сторону цели, целые рубли, в границах Avito и настроек."""
        target = min(max(float(round(target)), floor), ceiling)
        if target > bid + EPS:
            return float(min(target, math.floor(bid + EPS) + 1))
        if target < bid - EPS:
            return float(max(target, math.ceil(bid - EPS) - 1))
        return bid

    if not getattr(it, "core", False):
        # не ведём: держим рабочую; ставку, которую раньше сдвинул биддер, возвращаем к ней одним шагом
        if abs(bid - work) < 0.5 or not getattr(it, "bidder_set", False):
            return result("market_fixed", f"не в топ-{int(setting(cfg, 'market_top_n'))} по продажам и не «стрельнуло» — "
                                          f"рабочая ставка {work:g} ₽, не трогаем")
        target = min(max(float(round(work)), floor), ceiling)
        return result("market_fixed", f"не ведём — возвращаем ставку, сдвинутую биддером, к рабочей {work:g} ₽", target)

    if demand.get("ready") is not True or level is None:
        return result("market_wait", f"спрос рынка не определён ({demand.get('reason') or 'нет свежего обхода'}) — держим")
    bounds_at = getattr(it, "bounds_at", None)
    try:
        fresh = timedelta(0) <= now - bounds_at <= timedelta(hours=24)
    except TypeError:
        fresh = False
    extra["guards"] = {"bounds_fresh": fresh, "bounds_at": bounds_at.isoformat() if isinstance(bounds_at, datetime) else None}
    if avito_min is None or avito_max is None or not fresh:
        return result("market_bounds", "границы ставки Avito не проверены за сутки — обновляем, ставку держим")

    up_cap = float(math.floor(work * (1 + setting(cfg, "market_day_up")) + EPS))
    low_cap = float(math.ceil(work * (1 - setting(cfg, "market_day_down")) - EPS))
    head = f"{getattr(it, 'core_why', '') or 'ведём'}; спрос {LEVELS[level]} ({demand.get('why', '')})"
    extra.update(up_cap=up_cap, low_cap=low_cap)

    hot, test = getattr(it, "hot", False), getattr(it, "test", False)
    losing = share.get("state") == "losing"
    if level == "high":
        raise_why = "высокий спрос"
    elif level == "morning":
        raise_why = "утро: топ полупустой, в него дешевле, чем днём"
    elif level == "normal" and losing:
        raise_why = f"рынок смотрят как обычно, а нас меньше обычного ({share.get('why', '')})"
    elif level == "normal" and hot:
        raise_why = "«стрельнуло» — разгоняем"
    else:
        raise_why = None
    if raise_why:
        head = f"{head}; {raise_why}"
        cap = up_cap
        test_mode = test and level != "low" and (level == "morning" or thin)
        if test_mode and limit is not None:
            # тест Макса 11.12: в полупустой выдаче одно объявление тянем к топ-4, пока пишут, — до предела по экономике
            cap = max(up_cap, min(float(math.floor(limit + EPS)), float(math.floor(work * setting(cfg, "market_test_cap") + EPS))))
            head += f"; тестовое объявление — тянем к топ-{int(setting(cfg, 'market_top_pos'))}, до {cap:g} ₽"
        extra.update(up_cap=cap, test_mode=test_mode)
        views, contacts = getattr(it, "views_today", None), getattr(it, "contacts_today", None)
        idle = views is not None and views >= setting(cfg, "market_idle_views") and not contacts
        if idle and (test_mode or hot) and bid > work + EPS:
            return result("market_idle", f"{head}; сегодня {views} просмотров и ни одного контакта — смотрят, но не пишут: "
                                         f"к рабочей {work:g} ₽", step_to(work))
        blocks = []
        if limit is not None and limit + EPS < bid + 1:
            blocks.append(f"предел по экономике {limit:.1f} ₽")
        pos = market.get("position")
        if pos is not None and pos <= setting(cfg, "market_top_pos"):
            blocks.append(f"уже {pos:g}-е место в выдаче Москвы")
        if idle:
            blocks.append(f"сегодня {views} просмотров и ни одного контакта")
        if level == "high" and share.get("state") == "ahead":
            blocks.append(f"наши просмотры и так растут быстрее рынка ({share.get('why', '')})")
        if bid + EPS >= cap:
            blocks.append(f"потолок {cap:g} ₽")
        if blocks:
            if bid > cap + EPS:
                return result("market_return", f"{head}; ставка выше потолка {cap:g} ₽ — вниз", step_to(cap))
            return result("market_hold", f"{head}; не поднимаем: " + ", ".join(blocks))
        new = step_to(cap)
        if limit is not None:
            new = min(new, max(bid, float(math.floor(limit + EPS))))
        return result("market_raise", f"{head}; {bid:g} → {new:g} ₽", new)

    if level in ("low", "night"):
        if bid <= low_cap + EPS:
            return result("market_hold", f"{head}; уже на нижней границе рабочая −"
                                         f"{round(setting(cfg, 'market_day_down') * 100)}% = {low_cap:g} ₽")
        new = step_to(low_cap)
        return result("market_lower", f"{head}; {bid:g} → {new:g} ₽", new)

    if abs(bid - work) < 0.5:
        return result("market_hold", f"{head}; на рабочей ставке {work:g} ₽")
    new = step_to(work)
    return result("market_return", f"{head}; к рабочей {work:g} ₽: {bid:g} → {new:g} ₽", new)
