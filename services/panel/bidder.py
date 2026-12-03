"""Биддер ставок Avito. Подготовлен 02.12, в тот же день запущен: сначала на двух тестовых объявлениях, потом — Леонид:
«макс говорит запускай везде все, кроме топ 1 объявлений. нужно писать все подробные логи, если кто-то ставку изменит
вручную, сразу алерт всем».

Основа — документ «Учёт, аналитика и управление рекламой на Avito — понимание задачи и план работ» (docs/, ред. 02.12):
п. 2.2 (тратить, когда покупают; время спроса; пики; два магазина — два режима; не менять резко; пока продажи идут —
держим позиции, остановились — снижаем расход) и п. 3.2 (предел цены — от экономики продажи минус желаемая прибыль).

Ставка Avito — цена ПРОСМОТРА объявления (bids.py), поэтому предел считается на просмотр:
    предел = (остаётся с продажи после закупки, налога и эквайринга − желаемая прибыль с продажи) × продажи / просмотры
Продажи и просмотры — за последние window_days по объявлению, сглаженные долей магазина (prior_views «просмотров
магазина»): у объявления с 30 просмотрами своя доля случайна. Маржа с продажи — своя при 3+ продажах, иначе магазина.

Опорные объявления (02.12, после замечаний Макса «модель доверия»): в ноябре 6 старых объявлений дали больше половины
продаж и почти всю прибыль, а 398 из 460 новых не продали ничего. Опорное — anchor_sales+ продаж за 30 дней: днём
позицию держим — не ниже текущей ставки, пока она в пределе. Новое объявление без единой продажи за 30 дней —
«испытательный срок»: ставка не выше средней по магазину.

Голосовые Макса 02.12 (согласовано: «по утверждению все так»):
 - GameNonStop ночью не работает: с 1:00 до 7:00 минимум у всех, и у опорных («ночью просто реклама не крутится»).
   Переходы плавные («авито не любит таких резкостей»): за ramp_hours до ночи ставка снижается ступенями от дневной
   (23:00 — ⅔, 0:00 — ⅓, 1:00 — минимум), за ramp_hours до конца ночи поднимается так же (5:00 — ⅓, 6:00 — ⅔ дневной);
   дневная ставка до вечера — panel.bidder_log.day_bid.
 - Спрос — на ahead_hours вперёд (наибольший из этого и следующих часов): к выходным и пикам ставку подводим заранее.
 - Пилот «в безубыток» (второе по продажам объявление GameNonStop): у pilot цель — ставка, при которой продажа в ноль
   (pilot_profit = 0), вниз — шагом pilot_step не чаще pilot_hold_minutes. Позиции Avito не отдаёт — смотрим просмотры:
   упали в сутки сильнее, чем снизилась ставка, на views_drop и больше — дальше не снижаем («теряем позицию»).
 - PREMIUM работает круглосуточно; объявления из push поднимаем до предела (без low_share) — «к топ-20».
 - Дневной бюджет — только для объявлений без продаж (крутятся «на проверку»), в пики не действует.

Правила по порядку (первое сработавшее решает; см. decide):
 1) не ручная ставка (автостратегия / без продвижения) — не трогаем;
 2) ставку поменяли руками — не трогаем сутки с момента, как заметили (ставки ведёт и подрядчик — п. 6 документа);
 3) меняли меньше hold_minutes назад — ждём;
 4) дневной бюджет магазина исчерпан — объявления без продаж на минимум;
 5) много просмотров за окно и ни одной продажи — вниз (каждый просмотр без покупки ухудшает и расход, и позицию);
 6) магазин «в топе» (GameNonStop): вечерняя ступень / ночь — минимум / утренняя ступень;
 7) иначе цель = предел × спрос (0,3…1); в пик — предел целиком; продаж за alive_hours ≥ alive_sales — «рынок
    живой»: не ниже текущей ставки, если она в пределе; в часы спроса нет продаж dead_hours — цель × 0,7; опорное —
    не ниже текущей, если она в пределе; без продаж за 30 дней — не выше средней ставки магазина; без продаж за окно
    не поднимаем; PREMIUM — не выше low_share предела (кроме push).
Утро (7:00): шаг считается от дневной ставки до вечера. Шаг — не больше step (15%) за раз, целые рубли (Avito не
принимает копейки), в пределах Avito и настроек. Резко — только бюджет и ступени вечера/утра.

Режимы магазина (panel.bidder_config, по умолчанию 'off'): 'off' — ничего; 'advise' — каждые EVERY пишет предложения в
panel.bidder_plan, ставок не меняет; 'auto' — меняет ставки, только при BIDDER_LIVE=1 в .env. Кого ведёт 'auto' — scope:
'all' — все объявления с ручной ставкой, кроме exclude («не трогать»: топ-1 магазина), 'pilot' — только тестовые.

Журнал: каждый круг — panel.bidder_runs (настройки, спрос, итог) и panel.bidder_decisions (решение и причина по каждому
объявлению), LOG_DAYS дней; каждая смена — panel.bidder_log, ручные — panel.bid_changes (bids.py), эти — навсегда.
Откат (rollback) — к ставкам до первой смены биддером. Выключили режим посреди серии — остальные смены не уходят.
Запись — POST /cpxpromo/1/setManual {itemID, actionTypeID, bidPenny}, 20 в минуту; проверена живьём 02.12."""
import asyncio
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from services.panel import bids
from services.panel.analytics import MSK, SHOPS, TAX_PAY, TAX_RATE, _client, spend_by_hour
from services.panel.deps import db, user
from shared import alerts

log = logging.getLogger("panel.bidder")
router = APIRouter(prefix="/api")
EVERY = 30 * 60
SET_PAUSE = 3.2          # setManual — не больше 20 в минуту
ACTION_VIEW = 5          # целевое действие «просмотр» — так стоят все ставки магазинов (02.12)

SCHEMA = """
CREATE TABLE IF NOT EXISTS panel.bidder_config (
    shop text PRIMARY KEY, cfg jsonb NOT NULL DEFAULT '{}', updated_at timestamptz NOT NULL DEFAULT now(), updated_by text);
CREATE TABLE IF NOT EXISTS panel.bidder_plan (
    shop text NOT NULL, item_id bigint NOT NULL, at timestamptz NOT NULL DEFAULT now(), bid numeric(10,2),
    new_bid numeric(10,2), target numeric(10,2), lim numeric(10,2), action text NOT NULL, reason text,
    PRIMARY KEY (shop, item_id));
CREATE TABLE IF NOT EXISTS panel.bidder_log (
    id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), shop text NOT NULL, item_id bigint NOT NULL,
    old_bid numeric(10,2), new_bid numeric(10,2) NOT NULL, reason text, ok boolean NOT NULL, error text,
    rollback boolean NOT NULL DEFAULT false);
CREATE INDEX IF NOT EXISTS bidder_log_item ON panel.bidder_log (item_id, at DESC);
ALTER TABLE panel.bidder_log ADD COLUMN IF NOT EXISTS rule text;
ALTER TABLE panel.bidder_log ADD COLUMN IF NOT EXISTS day_bid numeric(10,2);
-- подробный журнал (02.12, Макс: «писать все подробные логи»): каждый расчёт — run, в нём решение по каждому объявлению
CREATE TABLE IF NOT EXISTS panel.bidder_runs (
    id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), shop text NOT NULL, mode text NOT NULL,
    cfg jsonb NOT NULL, ctx jsonb NOT NULL, counts jsonb NOT NULL, sent int, failed int, skipped int, seconds int, note text);
CREATE INDEX IF NOT EXISTS bidder_runs_at ON panel.bidder_runs (at);
CREATE TABLE IF NOT EXISTS panel.bidder_decisions (
    run_id bigint NOT NULL REFERENCES panel.bidder_runs ON DELETE CASCADE, item_id bigint NOT NULL,
    bid numeric(10,2), new_bid numeric(10,2), target numeric(10,2), lim numeric(10,2), action text NOT NULL, rule text,
    reason text, views int, sales int, sales30 int, managed boolean NOT NULL, PRIMARY KEY (run_id, item_id));
CREATE INDEX IF NOT EXISTS bidder_decisions_item ON panel.bidder_decisions (item_id, run_id DESC);
"""
LOG_DAYS = 30            # расчёты храним столько; смены ставок (bidder_log, bid_changes) — всегда

# черновик настроек по документу — согласовать с заказчиком (п. 6 «Рамки для управления ставками»)
DEFAULTS = {
    "mode": "off",
    "style": "top",             # 'top' — ближе к топу, ночью выключен; 'low' — ниже, низкие ставки, круглосуточно
    "profit_per_sale": 300,     # желаемая прибыль с продажи, ₽ (пример из п. 3.2)
    "min_bid": None,            # ₽; None — минимум Avito
    "max_bid": None,            # ₽; None — максимум Avito
    "daily_budget": None,       # ₽ в сутки на магазин; None — не задан
    "night": [1, 7],            # часы МСК [с, до), когда магазин «в топе» выключен: 1–7 — 3% продаж (сен–ноя), с 7 до 9 — уже 8%
    "low_share": 0.6,           # магазин «ниже»: не выше этой доли от предела
    "step": 0.15,               # не больше 15% за одну смену
    "hold_minutes": 60,         # не чаще раза в час на объявление
    "alive_sales": 2,           # «рынок живой»: столько продаж…
    "alive_hours": 2,           # …за столько последних часов
    "dead_hours": 3,            # в часы спроса нет продаж столько часов — снижаем
    "demand_hot": 0.8,          # индекс спроса часа, с которого час считается «часом спроса»
    "window_days": 14,
    "prior_views": 200,
    "no_sale_views": 150,       # столько просмотров за окно без продаж — вниз
    "scope": "pilot",           # кого ведёт режим 'auto': 'pilot' — только тестовые, 'all' — все, кроме exclude
    "exclude": [],              # не трогать никогда: топ-1 магазина (02.12, Макс: «везде все, кроме топ-1 объявлений»)
    "pilot": [],                # тестовые номера: цель — безубыток
    "anchor_sales": 10,         # опорное объявление: столько продаж за ANCHOR_DAYS
    "ramp_hours": 2,            # ступеней до ночи и до утра (GameNonStop)
    "ahead_hours": 2,           # спрос — наибольший из этого и стольких следующих часов
    "pilot_profit": 0,          # пилот: желаемая прибыль с продажи — 0, «в безубыток»
    "pilot_step": 0.05,         # пилот: вниз не больше 5% за раз (не меньше 1 ₽)
    "pilot_hold_minutes": 360,  # пилот: вниз не чаще раза в 6 ч
    "views_drop": 0.15,         # пилот: просмотры упали сильнее снижения ставки на столько — стоп
    "push": [],                 # PREMIUM: поднимаем до предела, без low_share
}
ANCHOR_DAYS = 30
RAMP_RULES = ("evening", "night", "morning")
SHOP_DEFAULTS = {"GameNonStop": {"style": "top"}, "PREMIUM MARKET": {"style": "low", "night": None}}
# пики года (п. 2.2): (месяц, день) с — по включительно; через Новый год — два отрезка
PEAKS = [((12, 25), (12, 31)), ((1, 1), (1, 9)), ((2, 14), (2, 14)), ((2, 23), (2, 23)), ((3, 8), (3, 8))]


def is_peak(day: date) -> bool:
    md = (day.month, day.day)
    return any(a <= md <= b for a, b in PEAKS)


def config(shop: str, stored: dict | None = None) -> dict:
    return DEFAULTS | SHOP_DEFAULTS.get(shop, {}) | (stored or {})


@dataclass
class Item:
    item_id: int
    title: str | None
    mode: str | None            # 'manual' | 'auto' | 'none'
    bid: float | None           # ₽, текущая ручная
    avito_min: float | None
    avito_max: float | None
    rec: float | None
    views: int                  # за окно
    sales: int
    margin: float               # выручка − закупка − налог − эквайринг за окно
    last_set: float | None = None          # что поставил биддер последним
    last_set_at: datetime | None = None
    sales30: int = 0                        # продаж за ANCHOR_DAYS — опорное / испытательный срок
    day_bid: float | None = None            # последняя смена — вечер/ночь/утро: дневная ставка до вечера
    bid_base: float | None = None           # пилот: ставка до первой смены биддером
    views_base: float | None = None         # пилот: просмотров в сутки за неделю до первой смены
    views_now: float | None = None          # пилот: просмотров в сутки за последние 2 полных дня
    manual_at: datetime | None = None       # когда заметили последнюю ручную смену ставки (panel.bid_changes)


@dataclass
class Ctx:
    now: datetime               # МСК
    demand: float               # индекс спроса этого дня недели и часа (1 — средний час)
    shop_conv: float            # продажи / просмотры магазина за окно
    shop_margin: float          # маржа с продажи магазина за окно
    alive: int                  # продаж за alive_hours
    dead: int                   # продаж за dead_hours
    spent_today: float | None   # ₽, по замерам баланса
    peak: bool
    shop_avg_bid: float | None = None   # расход / просмотры магазина за окно


@dataclass
class Decision:
    item_id: int
    title: str | None
    bid: float | None
    new_bid: float | None
    target: float | None
    lim: float | None
    action: str                 # 'up' | 'down' | 'keep' | 'skip'
    reason: str
    views: int = 0
    sales: int = 0
    rec: float | None = None
    rule: str = ""              # какое правило решило: budget, no_sale, evening, night, morning, day, position
    day_bid: float | None = None   # для журнала: дневная ставка, от которой идут ступени
    anchor: bool = False
    sales30: int = 0
    extra: dict = field(default_factory=dict)


def limit_bid(it: Item, ctx: Ctx, cfg: dict, profit: float | None = None) -> float:
    """Предел ставки за просмотр: (маржа с продажи − желаемая прибыль) × сглаженная доля покупающих из просмотров."""
    k = cfg["prior_views"]
    conv = (it.sales + k * ctx.shop_conv) / (it.views + k) if it.views + k else 0
    per_sale = it.margin / it.sales if it.sales >= 3 else ctx.shop_margin
    return max(0.0, (per_sale - (cfg["profit_per_sale"] if profit is None else profit)) * conv)


def phase(hour: int, night: list[int] | None, ramp: int) -> tuple[str, float]:
    """Где час относительно ночи магазина «в топе»: ('day', 1) | ('evening', ⅔…) | ('night', 0) | ('morning', ⅓…).
    night [1, 7], ramp 2: 23 — ⅔, 0 — ⅓, 1–4 — ночь, 5 — ⅓, 6 — ⅔."""
    if not night:
        return "day", 1.0
    a, b = night
    length = (b - a) % 24
    ramp = max(0, min(ramp, length - 1))
    if ramp and 1 <= (a - hour) % 24 <= ramp:
        k = (a - hour) % 24
        return "evening", k / (ramp + 1)
    if in_hours(hour, night):
        k = (hour - (b - ramp)) % 24 + 1
        if ramp and k <= ramp:
            return "morning", k / (ramp + 1)
        return "night", 0.0
    return "day", 1.0


def in_hours(hour: int, span: list[int]) -> bool:
    a, b = span
    return a <= hour < b if a < b else hour >= a or hour < b      # [23, 8] — через полночь


def _rub(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " ₽" if abs(x) >= 100 or x == int(x) else f"{x:.1f} ₽".replace(".", ",")


def is_managed(cfg: dict, item_id: int) -> bool:
    """Меняет ли биддер ставку этого объявления в режиме 'auto'."""
    return cfg["mode"] == "auto" and item_id not in (cfg["exclude"] or []) \
        and (cfg["scope"] == "all" or item_id in (cfg["pilot"] or []))


def decide(it: Item, ctx: Ctx, cfg: dict) -> Decision:
    anchor = it.sales30 >= cfg["anchor_sales"]
    pilot = it.item_id in (cfg["pilot"] or [])
    base = dict(item_id=it.item_id, title=it.title, bid=it.bid, views=it.views, sales=it.sales, rec=it.rec,
                anchor=anchor, sales30=it.sales30)
    if it.item_id in (cfg["exclude"] or []):
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", rule="exclude",
                        reason="галочка «Ведёт биддер» снята — не трогаем")
    if it.mode != "manual" or it.bid is None:
        why = {"auto": "автостратегия Avito", "none": "без продвижения"}.get(it.mode or "", "ставка неизвестна")
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", reason=f"{why} — не трогаем")
    if it.manual_at and ctx.now - it.manual_at < timedelta(hours=24):
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", rule="manual",
                        reason=f"ставку поменяли вручную {it.manual_at:%d.%m в %H:%M} — не трогаем сутки")
    if it.last_set is not None and it.last_set_at and abs(it.bid - it.last_set) >= 0.5 \
            and ctx.now - it.last_set_at < timedelta(hours=24):
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", rule="manual",
                        reason=f"ставку поменяли вручную после биддера ({_rub(it.last_set)} → {_rub(it.bid)}) — не трогаем сутки")
    lim = limit_bid(it, ctx, cfg, cfg["pilot_profit"] if pilot else None)
    lo = max(it.avito_min or 1.0, cfg["min_bid"] or 0)
    lo = float(int(lo) + (lo % 1 > 0))            # целые рубли вверх: 2,40 → 3
    hi = min(it.avito_max or 1e9, cfg["max_bid"] or 1e9)
    over = bool(cfg["daily_budget"] and not ctx.peak and it.sales30 == 0 and ctx.spent_today is not None
                and ctx.spent_today >= cfg["daily_budget"])
    if not over and it.last_set_at and ctx.now - it.last_set_at < timedelta(minutes=cfg["hold_minutes"]):
        return Decision(**base, new_bid=it.bid, target=None, lim=lim, action="keep",
                        reason=f"меняли {int((ctx.now - it.last_set_at).total_seconds() // 60)} мин назад — ждём")
    abrupt = False
    ph, share = phase(ctx.now.hour, cfg["night"], cfg["ramp_hours"]) if cfg["style"] == "top" and not ctx.peak \
        else ("day", 1.0)
    ref = it.bid                                   # от какой ставки считаем шаг
    day_bid = None
    tag = f"опорное ({it.sales30} продаж за {ANCHOR_DAYS} дн.)" if anchor else ""
    night = cfg["night"]
    if over:
        target, abrupt, rule = lo, True, "budget"
        reason = (f"дневной бюджет {_rub(cfg['daily_budget'])} потрачен ({_rub(ctx.spent_today)}), продаж за "
                  f"{ANCHOR_DAYS} дн. нет — минимум")
    elif not anchor and it.sales == 0 and it.views >= cfg["no_sale_views"]:
        target, rule = lo, "no_sale"
        reason = f"{it.views} просмотров за {cfg['window_days']} дн. и ни одной продажи — снижаем"
    elif ph == "evening":
        day_bid = it.day_bid if it.day_bid is not None else it.bid
        target, abrupt, rule = min(it.bid, max(lo, float(round(day_bid * share)))), True, "evening"
        reason = f"до ночи ({night[0]}:00) — плавно вниз: {round(share * 100)}% дневной ставки {_rub(day_bid)}"
    elif ph == "night":
        day_bid = it.day_bid if it.day_bid is not None else it.bid
        target, abrupt, rule = lo, True, "night"
        reason = f"ночь ({night[0]}:00–{night[1]}:00) — магазин не работает, минимум"
    elif ph == "morning" and it.day_bid is not None:
        day_bid = it.day_bid
        target, abrupt, rule = max(it.bid, lo, float(round(day_bid * share))), True, "morning"
        reason = f"утро — плавно вверх: {round(share * 100)}% дневной ставки {_rub(day_bid)}"
    else:
        rule, notes = "day", []
        if it.day_bid is not None:                 # после ночи — от дневной ставки
            ref = it.day_bid
            notes.append(f"день — от дневной ставки {_rub(it.day_bid)}")
        if pilot:
            notes.append(f"пилот — в безубыток (прибыль с продажи {_rub(cfg['pilot_profit'])})")
        if ctx.peak:
            factor = 1.0
            notes.append("пик года — до предела")
        else:
            factor = min(1.0, max(0.3, ctx.demand))
            notes.append(f"спрос в этот и ближайшие {cfg['ahead_hours']} ч — {ctx.demand:.1f} от среднего")
        hot = ctx.peak or ctx.demand >= cfg["demand_hot"]
        if ctx.alive >= cfg["alive_sales"]:
            notes.append(f"продаж за {cfg['alive_hours']} ч: {ctx.alive} — рынок живой, не снижаем")
        elif hot and ctx.dead == 0:
            factor *= 0.7
            notes.append(f"час спроса, а продаж нет {cfg['dead_hours']} ч — снижаем")
        if cfg["style"] == "low" and it.item_id not in (cfg["push"] or []):
            factor = min(factor, cfg["low_share"])
            notes.append(f"магазин на низких ставках — не выше {int(cfg['low_share'] * 100)}% предела")
        elif cfg["style"] == "low":
            notes.append("поднимаем в выдаче — до предела")
        target = lim * factor
        if ctx.alive >= cfg["alive_sales"] and ref <= lim:
            target = max(target, ref)
        if anchor and ref <= lim:
            target = max(target, ref)
            notes.append(f"{tag} — днём позицию держим")
        if it.sales30 == 0 and ctx.shop_avg_bid and target > ctx.shop_avg_bid:
            target = ctx.shop_avg_bid
            notes.append(f"продаж ещё не было — испытательный срок: не выше средней ставки магазина {_rub(ctx.shop_avg_bid)}")
        if it.sales == 0 and target > ref:
            target = ref
            notes.append(f"продаж за {cfg['window_days']} дн. нет — не поднимаем")
        if pilot and target < ref and it.bid_base and it.views_base and it.views_now is not None:
            fell_views = 1 - it.views_now / it.views_base
            fell_bid = 1 - ref / it.bid_base
            if fell_views > fell_bid + cfg["views_drop"]:
                target, rule = ref, "position"
                notes.append(f"просмотры в сутки упали на {round(fell_views * 100)}% при ставке ниже на "
                             f"{round(fell_bid * 100)}% — похоже, теряем позицию: дальше не снижаем")
        reason = f"предел {_rub(lim)} за просмотр; " + "; ".join(notes)
    target = min(max(target, lo), hi)
    if abrupt:
        new = target
    else:
        down = cfg["pilot_step"] if pilot else cfg["step"]
        new = min(max(target, ref - max(1.0, ref * down)), ref + max(1.0, ref * cfg["step"]))
    new = float(round(new))
    new = min(max(new, lo), float(int(hi)))
    action = "up" if new > it.bid + 0.4 else "down" if new < it.bid - 0.4 else "keep"
    if pilot and rule == "day" and action == "down" and it.last_set_at \
            and ctx.now - it.last_set_at < timedelta(minutes=cfg["pilot_hold_minutes"]):
        return Decision(**base, new_bid=it.bid, target=round(target, 2), lim=round(lim, 2), action="keep", rule=rule,
                        reason=reason + f"; пилот снижаем не чаще раза в {cfg['pilot_hold_minutes'] // 60} ч — ждём")
    if action == "keep":
        new = it.bid
    return Decision(**base, new_bid=new, target=round(target, 2), lim=round(lim, 2), action=action, reason=reason,
                    rule=rule, day_bid=day_bid)


# ---------- данные ----------

async def load_config(d, shop: str) -> dict:
    raw = await d.fetchval("SELECT cfg FROM panel.bidder_config WHERE shop=$1", shop)
    return config(shop, json.loads(raw) if isinstance(raw, str) else raw)


async def demand_index(d, shop: str, now: datetime, ahead: int = 0) -> float:
    """Продажи этого дня недели и часа за 8 недель к среднему часу недели, сглаженно (тихий час не обнуляет); с ahead —
    наибольший из этого и ahead следующих часов: ставку к спросу подводим заранее (Макс: «впереди выходные»)."""
    rows = await d.fetch(
        "SELECT extract(isodow FROM paid_at AT TIME ZONE 'Europe/Moscow')::int AS dow, "
        "extract(hour FROM paid_at AT TIME ZONE 'Europe/Moscow')::int AS h, count(*) AS n FROM panel.sales "
        "WHERE shop=$1 AND paid_at >= $2 GROUP BY 1, 2", shop, now - timedelta(weeks=8))
    total = sum(r["n"] for r in rows)
    if total < 50:
        return 1.0
    avg = total / 168
    cnt = {(r["dow"], r["h"]): r["n"] for r in rows}
    idx = []
    for k in range(ahead + 1):
        t = now + timedelta(hours=k)
        idx.append((cnt.get((t.isoweekday(), t.hour), 0) + avg * 0.5) / (avg * 1.5))
    return max(idx)


async def context(d, shop: str, cfg: dict, now: datetime) -> tuple[Ctx, list[Item]]:
    today = now.date()
    since = today - timedelta(days=cfg["window_days"])
    sales = {r["item_id"]: r for r in await d.fetch(
        "SELECT coalesce(item_id, 0) AS item_id, count(*) AS n, sum(revenue) - sum(stock_cost) - sum(acq) - "
        "coalesce(sum(revenue) FILTER (WHERE pay = ANY($4::text[])), 0) * $5::numeric AS margin "
        "FROM panel.sales WHERE shop=$1 AND day >= $2 AND day < $3 GROUP BY 1", shop, since, today, list(TAX_PAY), TAX_RATE)}
    vrows = await d.fetch(
        "SELECT item_id, sum(views) AS v, sum(spend_kop) / 100.0 AS sp FROM panel.avito_items_daily "
        "WHERE shop=$1 AND day >= $2 AND day < $3 GROUP BY 1", shop, since, today)
    views = {r["item_id"]: r["v"] for r in vrows}
    spend_all = sum(float(r["sp"] or 0) for r in vrows)
    sales30 = {r["item_id"]: r["n"] for r in await d.fetch(
        "SELECT item_id, count(*) AS n FROM panel.sales WHERE shop=$1 AND item_id > 0 AND day >= $2 AND day < $3 GROUP BY 1",
        shop, today - timedelta(days=ANCHOR_DAYS), today)}
    # доля покупающих магазина — только продажи объявлений, у которых были просмотры за окно: продажи без номера
    # объявления и повторные «напрямую» платными просмотрами не куплены — иначе предел завышен
    paid = [r for k, r in sales.items() if k and views.get(k)]
    n_all = sum(r["n"] for r in paid)
    m_all = sum(float(r["margin"] or 0) for r in paid)
    v_all = sum(views.values())
    last = {r["item_id"]: r for r in await d.fetch(
        "SELECT DISTINCT ON (item_id) item_id, old_bid, new_bid, at, rule, day_bid FROM panel.bidder_log WHERE shop=$1 "
        "AND ok ORDER BY item_id, at DESC", shop)}
    manual = {r["item_id"]: r["at"] for r in await d.fetch(
        "SELECT item_id, max(at) AS at FROM panel.bid_changes WHERE shop=$1 GROUP BY 1", shop)}
    # пилот: ставка и просмотры до первой смены биддером и просмотры за последние 2 полных дня
    pil = {}
    for item in cfg["pilot"] or []:
        first = await d.fetchrow("SELECT at, old_bid FROM panel.bidder_log WHERE item_id=$1 AND ok AND NOT rollback "
                                 "ORDER BY at LIMIT 1", item)
        if not first:
            continue
        t0 = first["at"].astimezone(MSK).date()
        v = await d.fetchrow(
            "SELECT sum(views) FILTER (WHERE day >= $2::date - 7 AND day < $2::date)::float / nullif(count(*) FILTER (WHERE day >= $2::date - 7 "
            "AND day < $2::date), 0) AS base, sum(views) FILTER (WHERE day > $2::date AND day >= $3::date - 2)::float / "
            "nullif(count(*) FILTER (WHERE day > $2::date AND day >= $3::date - 2), 0) AS now FROM panel.avito_items_daily "
            "WHERE item_id=$1 AND day >= $2::date - 7 AND day < $3::date", item, t0, today)
        pil[item] = (float(first["old_bid"]) if first["old_bid"] is not None else None, v["base"], v["now"])
    items = []
    for r in await d.fetch(
            "SELECT b.item_id, a.title, b.mode, b.bid_penny, b.rec_penny, b.min_penny, b.max_penny FROM panel.avito_bids b "
            "JOIN panel.avito_ads a USING (item_id) WHERE b.shop=$1 AND a.status='active' ORDER BY b.item_id", shop):
        s, lg, man = sales.get(r["item_id"]), last.get(r["item_id"]), manual.get(r["item_id"])
        p = lambda k: r[k] / 100 if r[k] else None
        items.append(Item(item_id=r["item_id"], title=r["title"], mode=r["mode"], bid=p("bid_penny"), avito_min=p("min_penny"),
                          avito_max=p("max_penny"), rec=p("rec_penny"), views=views.get(r["item_id"], 0) or 0,
                          sales=s["n"] if s else 0, margin=float(s["margin"] or 0) if s else 0.0,
                          last_set=float(lg["new_bid"]) if lg else None,
                          last_set_at=lg["at"].astimezone(MSK) if lg else None,
                          sales30=sales30.get(r["item_id"], 0),
                          day_bid=float(lg["day_bid"]) if lg and lg["rule"] in RAMP_RULES and lg["day_bid"] is not None
                          and not (man and man > lg["at"]) else None,      # после ручной смены дневная ставка устарела
                          manual_at=man.astimezone(MSK) if man else None,
                          **dict(zip(("bid_base", "views_base", "views_now"), pil.get(r["item_id"], (None,) * 3)))))
    t0 = datetime.combine(today, datetime.min.time(), MSK)
    pts = [(x["at"], float(x["real"])) for x in await d.fetch(
        "SELECT at, cpa AS real FROM panel.avito_balance WHERE shop=$1 AND cpa IS NOT NULL "
        "AND at >= $2::timestamptz - interval '10 minutes' ORDER BY at", shop, t0)]
    spent = sum(spend_by_hour(pts)[0].values()) if len(pts) > 1 else None
    recent = lambda hours: d.fetchval("SELECT count(*) FROM panel.sales WHERE shop=$1 AND paid_at >= $2",
                                      shop, now - timedelta(hours=hours))
    ctx = Ctx(now=now, demand=await demand_index(d, shop, now, cfg["ahead_hours"]), shop_conv=n_all / v_all if v_all else 0.0,
              shop_margin=m_all / n_all if n_all else 0.0, alive=await recent(cfg["alive_hours"]),
              dead=await recent(cfg["dead_hours"]), spent_today=spent, peak=is_peak(today),
              shop_avg_bid=round(spend_all / v_all, 2) if v_all else None)
    return ctx, items


async def plan(d, shop: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(MSK)
    cfg = await load_config(d, shop)
    ctx, items = await context(d, shop, cfg, now)
    out = [decide(it, ctx, cfg) for it in items]
    days = cfg["window_days"]
    # при тех же просмотрах: Σ просмотров в сутки × (новая − текущая ставка)
    delta = sum(x.views / days * ((x.new_bid or 0) - (x.bid or 0)) for x in out if x.action in ("up", "down"))
    order = {"up": 0, "down": 1, "keep": 2, "skip": 3}
    out.sort(key=lambda x: (order[x.action], -x.views))
    return {"shop": shop, "cfg": cfg, "ctx": asdict(ctx) | {"now": now.isoformat()},
            "counts": {k: sum(1 for x in out if x.action == k) for k in order}, "spend_delta_day": round(delta, 2),
            "live": live(), "items": [asdict(x) for x in out]}


def live() -> bool:
    return os.environ.get("BIDDER_LIVE") == "1"


# ---------- запись ставок (только режим 'auto' и BIDDER_LIVE=1) ----------

_busy: dict[str, asyncio.Lock] = {}     # серия смен магазина: откат ждёт, пока она прервётся
_warned: dict[str, datetime] = {}
MAX_FAILS = 5                           # столько отказов Avito подряд — прекращаем до следующего круга


def busy(shop: str) -> asyncio.Lock:
    return _busy.setdefault(shop, asyncio.Lock())


async def warn(shop: str, text: str) -> None:
    """Сбой биддера — техническим админам, не чаще раза в 3 часа на магазин."""
    now = datetime.now(MSK)
    if shop in _warned and now - _warned[shop] < timedelta(hours=3):
        return
    _warned[shop] = now
    try:
        await alerts.notify_admins(f"⚠️ Биддер {shop}: {text}"[:1500])
    except Exception:
        log.exception("биддер %s: предупреждение не отправлено", shop)


async def set_bid(d, av, shop: str, item_id: int, old: float | None, new: float, reason: str, rollback: bool = False,
                  rule: str | None = None, day_bid: float | None = None) -> bool:
    async with bids.lock(shop):                # сверка ставок не должна увидеть половину смены (bids.refresh_bids)
        try:
            await av._req("POST", "/cpxpromo/1/setManual",
                          json={"itemID": int(item_id), "actionTypeID": ACTION_VIEW, "bidPenny": int(round(new)) * 100})
            ok, err = True, None
        except Exception as e:
            ok, err = False, str(e)[:500]
        await d.execute("INSERT INTO panel.bidder_log (shop, item_id, old_bid, new_bid, reason, ok, error, rollback, rule, "
                        "day_bid) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                        shop, item_id, old, new, reason, ok, err, rollback, rule, day_bid)
        if ok:
            await d.execute("UPDATE panel.avito_bids SET bid_penny=$2, mode='manual', checked_at=now() WHERE item_id=$1",
                            item_id, int(round(new)) * 100)
    log.info("биддер %s %s: %s → %s%s%s", shop, item_id, old, new, " (откат)" if rollback else "",
             "" if ok else f" — ОШИБКА: {err}")
    return ok


async def apply(d, av, shop: str, decisions: list[dict], cfg: dict) -> dict:
    """Записать решения в Avito. Перед каждой сменой: режим не выключили и ставка та же, от которой считали."""
    out = {"sent": 0, "failed": 0, "skipped": 0, "note": None}
    if not live():
        return out
    row = 0
    async with busy(shop):
        for x in decisions:
            if x["action"] not in ("up", "down") or not is_managed(cfg, x["item_id"]):
                continue
            now_cfg = await load_config(d, shop)
            if not is_managed(now_cfg, x["item_id"]):
                if now_cfg["mode"] != "auto":
                    out["note"] = "режим выключили — остальные смены не отправлены"
                    break
                out["skipped"] += 1
                continue
            cur = await d.fetchrow("SELECT mode, bid_penny FROM panel.avito_bids WHERE item_id=$1", x["item_id"])
            if not cur or cur["mode"] != "manual" or abs((cur["bid_penny"] or 0) / 100 - x["bid"]) >= 0.5:
                out["skipped"] += 1            # поменяли, пока шла серия — решим в следующий раз
                continue
            if await set_bid(d, av, shop, x["item_id"], x["bid"], x["new_bid"], x["reason"], rule=x.get("rule"),
                             day_bid=x.get("day_bid")):
                out["sent"] += 1
                row = 0
            else:
                out["failed"] += 1
                row += 1
                if row >= MAX_FAILS:
                    out["note"] = f"Avito отказал {row} раз подряд — остальное в следующий круг"
                    await warn(shop, f"Avito не принимает ставки ({row} отказов подряд), ставки остались прежними. "
                                     "Ошибки — в журнале биддера.")
                    break
            await asyncio.sleep(SET_PAUSE)
    return out


ROLLBACK_ROWS = """
SELECT DISTINCT ON (l.item_id) l.item_id, l.old_bid FROM panel.bidder_log l
 WHERE l.shop=$1 AND l.ok AND NOT l.rollback AND l.old_bid IS NOT NULL
   AND l.at > coalesce($2::timestamptz, (SELECT max(r.at) FROM panel.bidder_log r
                                          WHERE r.shop=$1 AND r.item_id=l.item_id AND r.rollback AND r.ok), '-infinity')
   AND NOT EXISTS (SELECT 1 FROM panel.bid_changes c WHERE c.item_id=l.item_id
                      AND c.at > (SELECT max(m.at) FROM panel.bidder_log m WHERE m.item_id=l.item_id AND m.ok))
 ORDER BY l.item_id, l.id"""


async def rollback(d, av, shop: str, since: datetime | None = None) -> int:
    """Вернуть ставки, какими они были до биддера: до его первой смены после прошлого отката (или после since). Отсчёт
    от запуска, а не «за сутки»: суточный откат ночью вернул бы ночной минимум. Где последним ставку менял человек, —
    не трогаем."""
    if not live():
        return 0
    n = 0
    async with busy(shop):
        for r in await d.fetch(ROLLBACK_ROWS, shop, since):
            cur = await d.fetchval("SELECT bid_penny FROM panel.avito_bids WHERE item_id=$1", r["item_id"])
            if cur is not None and abs(cur / 100 - float(r["old_bid"])) < 0.5:
                continue
            n += await set_bid(d, av, shop, r["item_id"], cur / 100 if cur else None, float(r["old_bid"]), "откат",
                               rollback=True)
            await asyncio.sleep(SET_PAUSE)
    return n


async def save_run(d, shop: str, p: dict) -> int:
    """Подробный журнал: настройки, обстановка и решение по каждому объявлению с ручной ставкой."""
    cfg = p["cfg"]
    run = await d.fetchval(
        "INSERT INTO panel.bidder_runs (shop, mode, cfg, ctx, counts) VALUES ($1,$2,$3::jsonb,$4::jsonb,$5::jsonb) RETURNING id",
        shop, cfg["mode"], json.dumps(cfg, default=str), json.dumps(p["ctx"], default=str), json.dumps(p["counts"]))
    await d.executemany(
        "INSERT INTO panel.bidder_decisions (run_id, item_id, bid, new_bid, target, lim, action, rule, reason, views, sales, "
        "sales30, managed) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)",
        [(run, x["item_id"], x["bid"], x["new_bid"], x["target"], x["lim"], x["action"], x["rule"], x["reason"], x["views"],
          x["sales"], x["sales30"], is_managed(cfg, x["item_id"]))
         for x in p["items"] if x["action"] != "skip" or x["rule"]])
    await d.execute("DELETE FROM panel.bidder_runs WHERE at < now() - make_interval(days => $1)", LOG_DAYS)
    return run


async def cycle(d, shop: str, prefix: str) -> None:
    """Один круг магазина: сверить ставки → посчитать → записать в журнал → отправить в Avito."""
    cfg = await load_config(d, shop)
    if cfg["mode"] not in ("advise", "auto"):
        return
    t0 = datetime.now(MSK)
    av = _client(prefix) if cfg["mode"] == "auto" and live() else None
    try:
        if av:
            await bids.refresh_bids(d, shop, av)      # ставки свежие, ручные смены замечены до наших
        p = await plan(d, shop)
        await d.execute("DELETE FROM panel.bidder_plan WHERE shop=$1", shop)
        await d.executemany(
            "INSERT INTO panel.bidder_plan (shop, item_id, bid, new_bid, target, lim, action, reason) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
            [(shop, x["item_id"], x["bid"], x["new_bid"], x["target"], x["lim"], x["action"], x["reason"])
             for x in p["items"]])
        run = await save_run(d, shop, p)
        if av:
            r = await apply(d, av, shop, p["items"], p["cfg"])
            secs = int((datetime.now(MSK) - t0).total_seconds())
            await d.execute("UPDATE panel.bidder_runs SET sent=$2, failed=$3, skipped=$4, note=$5, seconds=$6 WHERE id=$1",
                            run, r["sent"], r["failed"], r["skipped"], r["note"], secs)
            log.info("биддер %s: сменил %s, ошибок %s, отложил %s, за %s с%s", shop, r["sent"], r["failed"], r["skipped"],
                     secs, f" — {r['note']}" if r["note"] else "")
    finally:
        if av:
            await av.close()


async def shop_loop(d, shop: str, prefix: str) -> None:
    while True:
        t0 = asyncio.get_running_loop().time()
        try:
            await cycle(d, shop, prefix)
        except Exception as e:
            log.exception("биддер %s", shop)
            await warn(shop, f"расчёт не прошёл, ставки не менялись: {type(e).__name__} {e}")
        await asyncio.sleep(max(60.0, EVERY - (asyncio.get_running_loop().time() - t0)))


async def bidder_loop(d) -> None:
    """Режим 'off' (по умолчанию) — ничего не делает; 'advise' — предложения в panel.bidder_plan; 'auto' — + запись.
    Магазины — независимо: серия смен одного (до 20 в минуту) не задерживает другой."""
    await asyncio.gather(*(shop_loop(d, shop, prefix) for shop, _, _, prefix in SHOPS))


@router.get("/bidder")
async def preview(shop: str = "", u=Depends(user), d=Depends(db)):
    """Что поставил бы биддер прямо сейчас — только расчёт, ставки не меняются."""
    shops = [s[0] for s in SHOPS if not shop or s[0] == shop]
    meta = {r["shop"]: {"updated_at": r["updated_at"], "updated_by": r["updated_by"]} for r in await d.fetch(
        "SELECT shop, updated_at, updated_by FROM panel.bidder_config")}
    out = []
    for s in shops:
        p = await plan(d, s)
        out.append(p | {"saved": meta.get(s)})
    return {"shops": out, "log": await journal(d, shop or None)}


JOURNAL = """
SELECT j.*, a.title FROM (
    SELECT at, shop, item_id, CASE WHEN NOT ok THEN 'error' WHEN rollback THEN 'rollback' ELSE 'bidder' END AS kind,
           'manual' AS old_mode, old_bid::float8 AS old_bid, 'manual' AS new_mode, new_bid::float8 AS new_bid,
           CASE WHEN ok THEN reason ELSE error END AS reason FROM panel.bidder_log
    UNION ALL
    SELECT at, shop, item_id, 'manual', old_mode, old_penny / 100.0::float8, new_mode, new_penny / 100.0::float8, NULL
      FROM panel.bid_changes) j LEFT JOIN panel.avito_ads a USING (item_id)
 WHERE ($1::text IS NULL OR j.shop=$1) AND ($2::text IS NULL OR j.kind=$2) AND ($3::bigint IS NULL OR j.item_id=$3)
 ORDER BY j.at DESC LIMIT $4"""


async def journal(d, shop: str | None = None, kind: str | None = None, item: int | None = None, limit: int = 100) -> list:
    return [dict(r) for r in await d.fetch(JOURNAL, shop, kind, item, limit)]


@router.get("/bidder/log")
async def log_api(shop: str = "", kind: str = "", item: int | None = None, limit: int = 300, u=Depends(user), d=Depends(db)):
    """Журнал смен ставок (биддер, вручную, ошибки, откаты); для одного объявления — ещё и расчёты биддера."""
    if kind not in ("", "bidder", "manual", "error", "rollback"):
        raise HTTPException(400, "вид: bidder, manual, error или rollback")
    out = {"log": await journal(d, shop or None, kind or None, item, max(1, min(limit, 1000)))}
    if item:
        out["decisions"] = [dict(r) for r in await d.fetch(
            "SELECT r.at, x.bid::float8 AS bid, x.new_bid::float8 AS new_bid, x.lim::float8 AS lim, x.target::float8 AS target, "
            "x.action, x.rule, x.reason, x.views, x.sales, x.managed, (r.ctx->>'demand')::float8 AS demand "
            "FROM panel.bidder_decisions x JOIN panel.bidder_runs r ON r.id = x.run_id WHERE x.item_id=$1 "
            "ORDER BY x.run_id DESC LIMIT 200", item)]
    return out


# ---------- управление из кабинета ----------

def _num(v, lo, hi, name, integer=False, none=False):
    if v is None or v == "":
        if none:
            return None
        raise HTTPException(400, f"{name}: нужно число")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise HTTPException(400, f"{name}: нужно число")
    if not lo <= x <= hi:
        raise HTTPException(400, f"{name}: от {lo:g} до {hi:g}")
    return int(round(x)) if integer else x


def clean_config(raw: dict) -> dict:
    """Настройки из кабинета → проверенный словарь только известных ключей (остальное — по умолчанию)."""
    c: dict = {}
    if "mode" in raw:
        if raw["mode"] not in ("off", "advise", "auto"):
            raise HTTPException(400, "режим: off, advise или auto")
        c["mode"] = raw["mode"]
    if "scope" in raw:
        if raw["scope"] not in ("pilot", "all"):
            raise HTTPException(400, "кого вести: pilot или all")
        c["scope"] = raw["scope"]
    if "style" in raw:
        if raw["style"] not in ("top", "low"):
            raise HTTPException(400, "тип магазина: top или low")
        c["style"] = raw["style"]
    for key, lo, hi, name, integer, none in (
            ("profit_per_sale", 0, 5000, "Желаемая прибыль с продажи", True, False),
            ("daily_budget", 100, 1_000_000, "Бюджет в день", True, True),
            ("min_bid", 1, 1000, "Ставка от", True, True),
            ("max_bid", 1, 5000, "Ставка до", True, True),
            ("low_share", 0.1, 1, "Доля предела", False, False),
            ("step", 0.05, 0.5, "Шаг", False, False),
            ("hold_minutes", 30, 1440, "Не чаще, мин", True, False),
            ("alive_sales", 1, 20, "Рынок живой: продаж", True, False),
            ("alive_hours", 1, 6, "Рынок живой: часов", True, False),
            ("dead_hours", 1, 12, "Нет продаж: часов", True, False),
            ("no_sale_views", 20, 5000, "Просмотров без продаж", True, False),
            ("anchor_sales", 3, 500, "Опорное: продаж за 30 дн.", True, False),
            ("ramp_hours", 0, 4, "Плавно до ночи и утра, ч", True, False),
            ("ahead_hours", 0, 4, "Спрос вперёд, ч", True, False),
            ("pilot_profit", 0, 5000, "Пилот: прибыль с продажи", True, False),
            ("pilot_step", 0.01, 0.3, "Пилот: шаг вниз", False, False),
            ("pilot_hold_minutes", 60, 1440, "Пилот: вниз не чаще, мин", True, False),
            ("views_drop", 0.05, 0.5, "Пилот: падение просмотров", False, False),
            ("window_days", 7, 60, "Окно, дней", True, False)):
        if key in raw:
            c[key] = _num(raw[key], lo, hi, name, integer, none)
    if c.get("min_bid") and c.get("max_bid") and c["min_bid"] > c["max_bid"]:
        raise HTTPException(400, "«Ставка от» больше «Ставка до»")
    if "night" in raw:
        n = raw["night"]
        if n in (None, "", []):
            c["night"] = None
        else:
            if not isinstance(n, list) or len(n) != 2:
                raise HTTPException(400, "Ночь: два часа — с и до")
            a, b = (_num(x, 0, 23, "Ночь", True) for x in n)
            if a == b:
                raise HTTPException(400, "Ночь: часы «с» и «до» совпадают")
            c["night"] = [a, b]
    for key, name in (("pilot", "Тест"), ("push", "Поднимать в выдаче"), ("exclude", "Без галочки «Ведёт биддер»")):
        if key in raw:
            p = raw[key]
            if not isinstance(p, list) or len(p) > 200:
                raise HTTPException(400, f"{name}: список номеров объявлений, не больше 200")
            try:
                c[key] = sorted({int(x) for x in p})
            except (TypeError, ValueError):
                raise HTTPException(400, f"{name}: номера объявлений — числа")
    return c


class ConfigIn(BaseModel):
    shop: str
    cfg: dict


@router.put("/bidder/config")
async def save_config(body: ConfigIn, u=Depends(user), d=Depends(db)):
    if body.shop not in {s[0] for s in SHOPS}:
        raise HTTPException(400, "нет такого магазина")
    new = clean_config(body.cfg)
    raw = await d.fetchval("SELECT cfg FROM panel.bidder_config WHERE shop=$1", body.shop)
    old = (json.loads(raw) if isinstance(raw, str) else raw) or {}
    merged = old | new
    await d.execute(
        "INSERT INTO panel.bidder_config (shop, cfg, updated_by) VALUES ($1, $2::jsonb, $3) "
        "ON CONFLICT (shop) DO UPDATE SET cfg=EXCLUDED.cfg, updated_at=now(), updated_by=EXCLUDED.updated_by",
        body.shop, json.dumps(merged), u["login"])
    log.info("биддер %s: настройки %s — %s", body.shop, u["login"], new)
    return {"cfg": config(body.shop, merged), "live": live()}


class RollbackIn(BaseModel):
    shop: str


_tasks: set = set()


async def _rollback_bg(d, prefix: str, shop: str, who: str) -> None:
    av = _client(prefix)
    try:
        log.info("биддер %s: откат %s ставок (%s)", shop, await rollback(d, av, shop), who)
    except Exception as e:
        log.exception("биддер %s: откат", shop)
        await warn(shop, f"откат прервался: {type(e).__name__} {e}. Нажмите откат ещё раз.")
    finally:
        await av.close()


@router.post("/bidder/rollback")
async def rollback_api(body: RollbackIn, u=Depends(user), d=Depends(db)):
    """Вернуть ставки, какими они были до биддера; ставит магазину режим «выключен». Идёт фоном (20 ставок в минуту)."""
    prefix = next((p for s, _, _, p in SHOPS if s == body.shop), None)
    if not prefix:
        raise HTTPException(400, "нет такого магазина")
    if not live():
        raise HTTPException(400, "Запись ставок в Avito выключена на сервере — биддер ничего не менял, откатывать нечего")
    raw = await d.fetchval("SELECT cfg FROM panel.bidder_config WHERE shop=$1", body.shop)
    old = (json.loads(raw) if isinstance(raw, str) else raw) or {}
    await d.execute(
        "INSERT INTO panel.bidder_config (shop, cfg, updated_by) VALUES ($1, $2::jsonb, $3) "
        "ON CONFLICT (shop) DO UPDATE SET cfg=EXCLUDED.cfg, updated_at=now(), updated_by=EXCLUDED.updated_by",
        body.shop, json.dumps(old | {"mode": "off"}), u["login"])
    n = len(await d.fetch(ROLLBACK_ROWS, body.shop, None))
    t = asyncio.create_task(_rollback_bg(d, prefix, body.shop, u["login"]))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return {"items": n, "minutes": max(1, round(n * SET_PAUSE / 60))}
