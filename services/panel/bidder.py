"""Биддер ставок Avito.

11.12: strategy=market_test переделана по вводным Макса (bidder_market_rules.py, подробности там). Ведём только
топ-5 по продажам за 30 дней (кроме лидера по просмотрам — он защищён) и «стрельнувшие» (2+ продажи за 7 дней):
ставка ходит по 1 ₽ за полный обход от рабочей (panel.bidder_working) — вверх в высокий спрос рынка до рабочей +30%
и предела по экономике, вниз в низкий спрос и ночью GameNonStop до рабочей −20%, в обычный — обратно к рабочей.
Остальные стоят на рабочей ставке. Спрос — два крупных конкурента в топ-8 Москвы и просмотры объявлений топ-30
к тем же часам прошлых дней (bidder_market.market_state). Пробы «+1 ₽ раз в сутки» и лестница 1 → 2 → 3 убраны
(09–11.12 дали +2 ₽ 260 объявлениям без единого снижения; 11.12 откачены). Плюс: утреннее окно, тестовое
объявление «дотянуть до топ-4» в полупустой выдаче, разгон «стрельнувших», наши просмотры против рынка.
Ниже — историческое описание strategy=legacy, оно не применяется к market_test.

Подготовлен 02.12, в тот же день запущен: сначала на двух тестовых объявлениях, потом — Леонид:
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
Запись — POST /cpxpromo/1/setManual {itemID, actionTypeID, bidPenny}, 20 в минуту; проверена живьём 02.12.

Шаг 5 учёта (06.12; Макс 04–05.12: «правильно считать экономику», «добавить ограничения», «контролировать понижение
или повышение», «если аванса нет — не к минимуму, а быть готовыми к спросу», п.10 «понимать: спроса нет или потеряли
позиции / отклонили объявление»):
 - маржа с продажи — от чистой прибыли: консоль — закупка на весь проданный срок (TERMS, как «Чистая прибыль» в
   кабинете), личный — по прайсу поставщика, игры — их закупка (crm.game_sales — к объявлению по чату), ПК — 0;
   у объявлений с играми и с подписками своя маржа и доля покупающих (kind), пока у объявления меньше 3 продаж;
 - днём за сутки — не выше ставки суток назад × (1 + day_up) (30%); ступени вечера/ночи/утра — возврат к дневной;
 - нет продаж в магазине dead_hours (3 ч) — не поднимаем;
 - галочки up / down: биддер поднимает / снижает (ступени ночи — отдельной настройкой «Ночь»);
 - на рекламном счёте меньше cash_min — просмотров нет из-за денег, а не спроса: не снижаем;
 - позиция: доля объявления в просмотрах магазина (2 дня к неделе до них) упала на pos_drop и больше, а ставка — нет:
   не снижаем и раз в 3 дня алерт «похоже, потеряли позицию»; упали просмотры всего магазина — это спрос;
 - объявление заблокировали или отклонили — алерт сразу (panel.avito_ads, сверка раз в 3 ч).

Выдача (08.12, Леонид: «логику для биддера»; Макс 07.12 — биддер на данных рынка и позициях): свой парсер снимает
поиск Москвы по 7 запросам каждые 10 мин (market.py). У объявления, которое есть в этих снимках, берём запрос, где оно
стоит выше всего, и среднее место за последний час против среднего за сутки до него (не нашлось в топ-50 — 51-е):
 - днём уже на serp_top месте и выше (топ-3) — не поднимаем: выше некуда, платим лишнее;
 - было в топ-30, а место ухудшилось на serp_drop (5) мест и на половину и больше, ставку при этом не снижали —
   «теряем позицию» по настоящей выдаче (вместо доли в просмотрах магазина): не снижаем, раз в 3 дня — алерт.
Снимков мало (меньше 2 за час или 6 за сутки до него) — как раньше, по доле в просмотрах."""
import asyncio
import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from services.panel import bids
from services.panel.bidder_market import market_state, shop_share
from services.panel.bidder_market_rules import market_decision
from services.panel.bidder_protection import protected_leader
from services.panel.analytics import (GAMES_FROM, MSK, NOT_OTHER, PURCHASE_FEE, SHOPS, TAX_PAY, TAX_RATE, _TERM, _client,
                                      spend_by_hour)
from services.panel.deps import db, user
from shared import alerts

log = logging.getLogger("panel.bidder")
VK_ALERTS_ENABLED = False  # 10.12: ошибки и наблюдения биддера остаются в панели и логах.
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
ALTER TABLE panel.bidder_decisions ADD COLUMN IF NOT EXISTS extra jsonb NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS panel.bidder_market_rounds (
 shop text NOT NULL, round_id text NOT NULL, round_at timestamptz NOT NULL,
 status text NOT NULL DEFAULT 'started', started_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz, run_id bigint, error text,
 PRIMARY KEY(shop,round_id), UNIQUE(shop,round_at));
CREATE TABLE IF NOT EXISTS panel.bidder_market_progress (
 shop text NOT NULL, item_id bigint NOT NULL, round_id text NOT NULL,
 round_at timestamptz NOT NULL, direction int NOT NULL, streak int NOT NULL,
 PRIMARY KEY(shop,item_id));
-- 11.12: рабочая ставка объявления для market_test — от неё ведомые ходят вверх/вниз, остальные стоят на ней
CREATE TABLE IF NOT EXISTS panel.bidder_working (
 shop text NOT NULL, item_id bigint PRIMARY KEY, bid numeric(10,2) NOT NULL,
 set_at timestamptz NOT NULL DEFAULT now(), source text NOT NULL);
"""
LOG_DAYS = 30            # расчёты храним столько; смены ставок (bidder_log, bid_changes) — всегда

# черновик настроек по документу — согласовать с заказчиком (п. 6 «Рамки для управления ставками»)
DEFAULTS = {
    "mode": "off",
    # Opt-in test: legacy night/sales rules below do not run in this strategy.
    "strategy": "legacy",
    "market_top_period": "7d",
    "market_step": 0.15,
    "market_step_rub": 3,
    "market_day_up": 0.3,       # 11.12 (Макс): ведомое — от рабочей ставки +30% / −20%
    "market_day_down": 0.2,
    "market_hold_minutes": 0,
    "market_day_floor_rub": 3,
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
    # шаг 5 учёта (06.12)
    "up": True,                 # галочка «Поднимать» (Макс 04.12: «контролировать понижение или повышение»)
    "down": True,               # галочка «Снижать»
    "day_up": 0.3,              # днём за сутки — не выше ставки суток назад × 1,3 (Макс 05.12, п.10)
    "cash_min": 100,            # на рекламном счёте меньше, ₽ — не снижаем: показов нет из-за денег (Макс 04.12)
    "pos_drop": 0.4,            # доля объявления в просмотрах магазина упала на 40% — потеряли позицию
    # выдача (08.12, market.py)
    "serp_top": 3,              # днём на этом месте и выше — не поднимаем
    "serp_drop": 5,             # место ухудшилось на столько (и на половину) — теряем позицию
}
GAME_RX = re.compile(r"(?i)\b(gta|гта|rdr|red dead|ea ?(sports )?fc|fifa|mortal|cyberpunk|elden|hogwarts|call of duty|"
                     r"forza|minecraft|ключ|steam|игр[аыу])")
SUB_RX = re.compile(r"(?i)game ?pass|подписк|ultimate|гейм ?пасс")
POS_DAYS, POS_BASE_DAYS, POS_MIN_VIEWS = 2, 7, 15   # 2 дня к 7 дням до них; меньше 15 просмотров в день — не судим
ANCHOR_DAYS = 30
RAMP_RULES = ("evening", "night", "morning")
SHOP_DEFAULTS = {"GameNonStop": {"style": "top"}, "PREMIUM MARKET": {"style": "low"}}   # 11.12, Леонид: ночь и у PREMIUM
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
    kind: str = "sub"                       # 'sub' — подписки, 'game' — игры (продажи объявления, иначе название)
    day_base: float | None = None           # ставка сутки назад (дневная) — потолок +day_up за сутки
    bid_then: float | None = None           # ставка POS_DAYS + 1 дн. назад — объясняет ли она падение просмотров
    share_base: float | None = None         # доля в просмотрах магазина за POS_BASE_DAYS дней до последних POS_DAYS
    share_now: float | None = None          # … за последние POS_DAYS полных дня
    serp_query: str | None = None           # выдача Москвы: запрос, где объявление выше всего
    serp_now: float | None = None           # … среднее место за последний час (нет в топ-50 — 51)
    serp_base: float | None = None          # … за сутки до последних 2 часов


    market: dict = field(default_factory=dict)
    protected: bool = False
    protection_ready: bool = False
    protection_reason: str = ""
    market_progress: dict = field(default_factory=dict)
    market_probe_at: datetime | None = None
    bounds_at: datetime | None = None
    working: float | None = None            # 11.12: рабочая ставка (panel.bidder_working)
    core: bool = False                      # … ведём: топ-N по продажам или «стрельнуло»
    core_why: str = ""
    bidder_set: bool = False                # … текущую ставку поставил биддер (после рабочей)
    hot: bool = False                       # … «стрельнуло»: продажи за 7 дней обгоняют обычный темп
    test: bool = False                      # … тестовое: в полупустой выдаче тянем к топ-4 (Макс 11.12)
    views_today: int | None = None
    contacts_today: int | None = None
    contacts7: int | None = None            # 23.12 (ТЗ стр. 9): контакты за 7 полных дней — «стабильное» объявление
    contact_days7: int | None = None        # … в скольких днях были контакты
    cpl7: float | None = None               # … цена контакта за 7 полных дней, ₽
    cpl_cap: float | None = None            # … потолок цены контакта: (маржа с продажи − прибыль) × доля оплат от контактов
    changes_today: int = 0                  # … смен ставки биддером за сутки МСК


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
    cash: float | None = None           # рекламный счёт (CPA), ₽, последний замер
    kind_margin: dict = field(default_factory=dict)   # маржа с продажи: подписки / игры (чистая)
    kind_conv: dict = field(default_factory=dict)     # доля покупающих: подписки / игры
    views_base: float | None = None     # просмотров магазина в день: неделя до последних 2 дней
    views_now: float | None = None      # … последние 2 полных дня


    market: dict = field(default_factory=dict)
    protection: dict = field(default_factory=dict)
    economic_evidence: bool = False
    market_demand: dict = field(default_factory=dict)   # 11.12: спрос рынка (bidder_market.market_state)
    market_share: dict = field(default_factory=dict)    # … наши просмотры против рынка (bidder_market.shop_share)
    contact_conv: float | None = None   # 23.12: доля контактов, которые заканчиваются оплатой (за окно)
    cpl_cap: float | None = None        # … потолок цены контакта магазина при желаемой прибыли с продажи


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
    prior = ctx.kind_conv.get(it.kind, ctx.shop_conv)
    conv = (it.sales + k * prior) / (it.views + k) if it.views + k else 0
    per_sale = it.margin / it.sales if it.sales >= 3 else ctx.kind_margin.get(it.kind, ctx.shop_margin)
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


def serp_lost(it: Item, cfg: dict) -> str | None:
    """По настоящей выдаче: было в топ-30, место ухудшилось на serp_drop+ и на половину, ставку не снижали на 10%+."""
    if it.serp_now is None or it.serp_base is None or it.serp_base > 30:
        return None
    worse = it.serp_now - it.serp_base
    fell_bid = 1 - it.bid / it.bid_then if it.bid_then else 0.0
    if worse < max(cfg["serp_drop"], it.serp_base * 0.5) or fell_bid >= 0.1:
        return None
    now = "нет в топ-50" if it.serp_now > 50 else f"{it.serp_now:.0f}-е"
    return f"в выдаче «{it.serp_query}» место {it.serp_base:.0f}-е → {now} — похоже, теряем позицию"


def lost_position(it: Item, ctx: Ctx, cfg: dict) -> str | None:
    """Доля объявления в просмотрах магазина упала на pos_drop+, а ставку не снижали так сильно — теряем позицию (у
    конкурентов выше, объявление отклонено, упало в выдаче). Упали просмотры всего магазина — это спрос, доля та же.
    Есть снимки выдачи (08.12) — решает настоящее место (serp_lost), а не доля."""
    if it.serp_now is not None and it.serp_base is not None:
        return serp_lost(it, cfg)
    if not it.share_base or it.share_now is None:
        return None
    fell = 1 - it.share_now / it.share_base
    fell_bid = 1 - it.bid / it.bid_then if it.bid_then else 0.0
    if fell < cfg["pos_drop"] or fell_bid >= fell / 2:
        return None
    shop = ""
    if ctx.views_base and ctx.views_now is not None:
        d = ctx.views_now / ctx.views_base - 1
        shop = f", у магазина {'+' if d >= 0 else '−'}{abs(round(d * 100))}%"
    return (f"доля объявления в просмотрах магазина за {POS_DAYS} дня упала на {round(fell * 100)}%{shop} — "
            "похоже, теряем позицию")


def limits(it: Item, ctx: Ctx, cfg: dict, new: float, lo: float) -> tuple[float, str]:
    """Ограничения шага 5 после расчёта: +day_up за сутки, галочки «поднимать»/«снижать», нет денег — не снижаем."""
    bid, why = it.bid, []
    if new > bid and it.day_base:
        cap = float(int(max(it.day_base * (1 + cfg["day_up"]), it.day_base + 1)))
        if new > cap:
            new = max(bid, cap)
            why.append(f"за сутки не выше +{round(cfg['day_up'] * 100)}% ({_rub(it.day_base)} → {_rub(cap)})")
    if new > bid and not cfg["up"]:
        new = bid
        why.append("галочка «Поднимать» снята")
    if new < bid and not cfg["down"]:
        new = bid
        why.append("галочка «Снижать» снята")
    if new < bid and ctx.cash is not None and ctx.cash < cfg["cash_min"]:
        new = bid
        why.append(f"на рекламном счёте {_rub(ctx.cash)} — просмотров нет из-за денег, не снижаем: ждём пополнения")
    return new, "; ".join(why)


def kind_of(title: str | None, sales: int = 0, games: int = 0) -> str:
    """Игры или подписки: по продажам объявления (игр больше половины), без продаж — по названию."""
    if sales:
        return "game" if games * 2 > sales else "sub"
    t = title or ""
    return "sub" if SUB_RX.search(t) or not GAME_RX.search(t) else "game"


def decide(it: Item, ctx: Ctx, cfg: dict) -> Decision:
    anchor = it.sales30 >= cfg["anchor_sales"]
    pilot = it.item_id in (cfg["pilot"] or [])
    base = dict(item_id=it.item_id, title=it.title, bid=it.bid, views=it.views, sales=it.sales, rec=it.rec,
                anchor=anchor, sales30=it.sales30)
    if it.item_id in (cfg["exclude"] or []):
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", rule="exclude",
                        reason="галочка «Ведёт биддер» снята — не трогаем")
    if cfg.get("strategy") == "market_test" and it.protected:
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", rule="market_top1",
                        reason="лидер магазина по просмотрам — защищён от изменения ставки")
    if it.mode != "manual" or it.bid is None:
        why = {"auto": "автостратегия Avito", "none": "без продвижения"}.get(it.mode or "", "ставка неизвестна")
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", reason=f"{why} — не трогаем")
    if it.manual_at and ctx.now - it.manual_at < timedelta(hours=24):
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", rule="manual",
                        reason=f"ставку поменяли вручную {it.manual_at:%d.%m в %H:%M} — не трогаем сутки")
    if it.last_set is not None and it.last_set_at and abs(it.bid - it.last_set) >= 0.005 \
            and ctx.now - it.last_set_at < timedelta(hours=24):
        return Decision(**base, new_bid=None, target=None, lim=None, action="skip", rule="manual",
                        reason=f"ставку поменяли вручную после биддера ({_rub(it.last_set)} → {_rub(it.bid)}) — не трогаем сутки")
    if cfg.get("strategy") == "market_test":
        lim = limit_bid(it, ctx, cfg)
        if not it.protection_ready:
            return Decision(**base, new_bid=it.bid, target=None, lim=lim, action="keep", rule="market_protection",
                            reason=it.protection_reason or "не удалось проверить лидера магазина — держим ставку")
        m = market_decision(it, ctx, cfg, lim)
        off = "up" if m["action"] == "up" and not cfg["up"] else "down" if m["action"] == "down" and not cfg["down"] else None
        if off:
            m |= {"new_bid": it.bid, "action": "keep", "rule": "market_hold",
                  "reason": m["reason"] + f"; галочка «{'Поднимать' if off == 'up' else 'Снижать'}» снята — не меняем"}
        return Decision(**base, **m)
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
        if target > ref and ctx.dead == 0:
            target = ref
            notes.append(f"в магазине нет продаж {cfg['dead_hours']} ч — не поднимаем")
        if target > ref and it.serp_now is not None and it.serp_now <= cfg["serp_top"]:
            target, rule = ref, "serp_top"
            notes.append(f"в выдаче «{it.serp_query}» уже {it.serp_now:.0f}-е место — выше поднимать незачем")
        if target < ref and (lost := lost_position(it, ctx, cfg)):
            target, rule = ref, "position"
            notes.append(lost + " — не снижаем")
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
    if rule not in RAMP_RULES and rule != "budget":
        new, why = limits(it, ctx, cfg, new, lo)
        if why:
            reason += "; " + why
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


def net_sales_sql(shop: str) -> str:
    """Продажи объявлений с чистой маржой (шаг 5): выручка − закупка на весь срок − эквайринг − налог; игры с GAMES_FROM —
    из crm.game_sales (к объявлению — по чату), до — покупки 'other' с наценкой 800 ₽, не больше 30% цены."""
    crm = next(c for name, c, _, _ in SHOPS if name == shop)
    gw = "gateway" + crm[3:]
    term = _TERM.format(m="s.months")
    return f"""
WITH x AS (
  SELECT coalesce(s.item_id, 0) AS item_id, s.revenue, s.acq, s.pay, s.product,
         CASE s.product WHEN 'console' THEN coalesce(s.months, t.term) * pp.price / 2 / t.term * {1 + PURCHASE_FEE}
                        WHEN 'personal' THEN ps.price
                        WHEN 'other' THEN s.revenue - least(800, round(s.revenue * 0.3, -1))
                        ELSE 0 END AS cost
    FROM panel.sales s CROSS JOIN LATERAL (SELECT {term} AS term) t
    LEFT JOIN panel.purchase_prices pp ON pp.months = t.term
    LEFT JOIN panel.personal_prices ps ON ps.months = s.months
   WHERE s.shop = $1 AND s.day >= $2 AND s.day < $3 AND {NOT_OTHER}
  UNION ALL
  SELECT coalesce(c.item_id, 0), g.amount, 0, NULL, 'other', g.cost
    FROM {crm}.game_sales g LEFT JOIN {gw}.chats c ON c.id = g.chat_id
   WHERE g.day >= greatest($2, DATE '{GAMES_FROM}') AND g.day < $3)
SELECT item_id, count(*) AS n, count(*) FILTER (WHERE product = 'other') AS games,
       sum(revenue - coalesce(cost, 0) - acq) - coalesce(sum(revenue) FILTER (WHERE pay = ANY($4::text[])), 0) * $5::numeric
         AS margin
  FROM x GROUP BY 1"""


# ставка на момент $2 по журналу биддера (ступени — дневная ставка) и ручным сменам; нет записей до — «было» у первой после
BID_AT = """
WITH ev AS (
  SELECT item_id, at, CASE WHEN rule = ANY($3::text[]) AND day_bid IS NOT NULL THEN day_bid ELSE new_bid END::float8 AS v,
         old_bid::float8 AS ov FROM panel.bidder_log WHERE shop=$1 AND ok
  UNION ALL
  SELECT item_id, at, new_penny / 100.0, old_penny / 100.0 FROM panel.bid_changes WHERE shop=$1 AND new_mode='manual')
SELECT i.item_id,
       coalesce((SELECT v FROM ev e WHERE e.item_id=i.item_id AND e.at <= $2 ORDER BY e.at DESC LIMIT 1),
                (SELECT coalesce(ov,v) FROM ev e WHERE e.item_id=i.item_id AND e.at > $2 ORDER BY e.at LIMIT 1)) AS bid
  FROM (SELECT DISTINCT item_id FROM ev) i"""


async def bids_at(d, shop: str, at: datetime) -> dict[int, float]:
    return {r["item_id"]: r["bid"] for r in await d.fetch(BID_AT, shop, at, list(RAMP_RULES)) if r["bid"]}


async def context(d, shop: str, cfg: dict, now: datetime, market_round_at: datetime | None = None) -> tuple[Ctx, list[Item]]:
    today = now.date()
    since = today - timedelta(days=cfg["window_days"])
    sales = {r["item_id"]: r for r in await d.fetch(net_sales_sql(shop), shop, since, today, list(TAX_PAY), TAX_RATE)}
    vrows = await d.fetch(
        "SELECT item_id, sum(views) AS v, sum(contacts) AS c, sum(spend_kop) / 100.0 AS sp FROM panel.avito_items_daily "
        "WHERE shop=$1 AND day >= $2 AND day < $3 GROUP BY 1", shop, since, today)
    views = {r["item_id"]: r["v"] for r in vrows}
    # 23.12: доля контактов, которые заканчиваются оплатой. Продаж объявления — не больше его контактов: постоянные
    # клиенты пишут в старый чат (PREMIUM 7887191944: 13 контактов, 25 продаж) и иначе завышают долю
    contacts_all = sum(int(r["c"] or 0) for r in vrows)
    paid_contacts = sum(min(sales[r["item_id"]]["n"], int(r["c"] or 0)) for r in vrows if r["item_id"] in sales)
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
    titles = {r["item_id"]: r["title"] for r in await d.fetch(
        "SELECT item_id, title FROM panel.avito_ads WHERE shop=$1", shop)}
    kinds = {k: kind_of(titles.get(k), r["n"], r["games"]) for k, r in sales.items() if k}
    kind_margin, kind_conv = {}, {}
    for kd in ("sub", "game"):     # подписки и игры — своя маржа и доля покупающих (шаг 5), мало данных — магазина
        ks = [r for k, r in sales.items() if k and views.get(k) and kinds.get(k) == kd]
        n = sum(r["n"] for r in ks)
        v = sum(views.get(k, 0) or 0 for k in views if kinds.get(k, kind_of(titles.get(k))) == kd)
        if n >= 3:
            kind_margin[kd] = sum(float(r["margin"] or 0) for r in ks) / n
        if n >= 3 and v >= 500:
            kind_conv[kd] = n / v
    # позиция: доля объявления в просмотрах магазина — последние POS_DAYS полных дня к POS_BASE_DAYS до них
    cut = today - timedelta(days=POS_DAYS)
    pos = {r["item_id"]: (float(r["vb"] or 0), float(r["vn"] or 0)) for r in await d.fetch(
        "SELECT item_id, sum(views) FILTER (WHERE day < $3) AS vb, sum(views) FILTER (WHERE day >= $3) AS vn "
        "FROM panel.avito_items_daily WHERE shop=$1 AND day >= $2 AND day < $4 GROUP BY 1",
        shop, cut - timedelta(days=POS_BASE_DAYS), cut, today)}
    vb_all, vn_all = sum(x[0] for x in pos.values()), sum(x[1] for x in pos.values())
    if cfg.get("strategy") == "market_test":
        day_base = {r["item_id"]: float(r["bid"]) for r in await d.fetch(
            BID_AT, shop, now - timedelta(hours=24), []) if r["bid"] is not None}
    else:
        day_base = await bids_at(d, shop, now - timedelta(hours=24))
    bid_then = await bids_at(d, shop, now - timedelta(days=POS_DAYS + 1))

    def share(item_id: int) -> tuple[float | None, float | None]:
        vb, vn = pos.get(item_id, (0.0, 0.0))
        if not vb_all or not vn_all or vb / POS_BASE_DAYS < POS_MIN_VIEWS:
            return None, None
        return vb / vb_all, vn / vn_all
    last = {r["item_id"]: r for r in await d.fetch(
        "SELECT DISTINCT ON (item_id) item_id, old_bid, new_bid, at, rule, day_bid FROM panel.bidder_log WHERE shop=$1 "
        "AND ok ORDER BY item_id, at DESC", shop)}
    manual = {r["item_id"]: r["at"] for r in await d.fetch(
        "SELECT item_id, max(at) AS at FROM panel.bid_changes WHERE shop=$1 GROUP BY 1", shop)}
    # пилот: ставка и просмотры до первой смены биддером и просмотры за последние 2 полных дня
    pil = {}
    serp = await serp_positions(d, shop, now)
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
            "SELECT b.item_id, a.title, b.mode, b.bid_penny, b.rec_penny, b.min_penny, b.max_penny, b.rec_at FROM panel.avito_bids b "
            "JOIN panel.avito_ads a USING (item_id) WHERE b.shop=$1 AND a.status='active' ORDER BY b.item_id", shop):
        s, lg, man = sales.get(r["item_id"]), last.get(r["item_id"]), manual.get(r["item_id"])
        p = lambda k: r[k] / 100 if r[k] else None
        items.append(Item(item_id=r["item_id"], title=r["title"], mode=r["mode"], bid=p("bid_penny"), avito_min=p("min_penny"),
                          avito_max=p("max_penny"), rec=p("rec_penny"), bounds_at=r["rec_at"], views=views.get(r["item_id"], 0) or 0,
                          sales=s["n"] if s else 0, margin=float(s["margin"] or 0) if s else 0.0,
                          last_set=float(lg["new_bid"]) if lg else None,
                          last_set_at=lg["at"].astimezone(MSK) if lg else None,
                          sales30=sales30.get(r["item_id"], 0),
                          day_bid=float(lg["day_bid"]) if lg and lg["rule"] in RAMP_RULES and lg["day_bid"] is not None
                          and not (man and man > lg["at"]) else None,      # после ручной смены дневная ставка устарела
                          manual_at=man.astimezone(MSK) if man else None,
                          kind=kinds.get(r["item_id"]) or kind_of(r["title"]), day_base=day_base.get(r["item_id"]),
                          bid_then=bid_then.get(r["item_id"]),
                          **dict(zip(("share_base", "share_now"), share(r["item_id"]))),
                          **serp.get(r["item_id"], {}),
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
              shop_avg_bid=round(spend_all / v_all, 2) if v_all else None,
              cash=await d.fetchval("SELECT cpa FROM panel.avito_balance WHERE shop=$1 AND cpa IS NOT NULL "
                                    "AND at > $2::timestamptz - interval '30 minutes' ORDER BY at DESC LIMIT 1", shop, now),
              kind_margin=kind_margin, kind_conv=kind_conv,
              views_base=vb_all / POS_BASE_DAYS if vb_all else None, views_now=vn_all / POS_DAYS if vb_all else None,
              contact_conv=paid_contacts / contacts_all if contacts_all >= 50 and paid_contacts >= 5 else None)
    if ctx.contact_conv is not None:
        ctx.cpl_cap = round(max(0.0, (ctx.shop_margin - cfg["profit_per_sale"]) * ctx.contact_conv), 2)
    if ctx.cash is not None:
        ctx.cash = float(ctx.cash)
    if cfg.get("strategy") == "market_test":
        await market_context(d, shop, cfg, now, ctx, items, last, manual, market_round_at)
        ctx.economic_evidence = n_all >= 3 and v_all >= 50
    return ctx, items


def _when(value) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


LEVEL_HISTORY = """
SELECT DISTINCT ON (r) r, level FROM (
  SELECT id, ctx->'market_demand'->>'round_at' AS r, ctx->'market_demand'->>'level' AS level FROM panel.bidder_runs
   WHERE shop=$1 AND at > $2::timestamptz - interval '4 hours' AND ctx->'market_demand'->>'ready' = 'true') x
 ORDER BY r, id DESC"""


async def level_history(d, shop: str, demand: dict) -> list[str]:
    """23.12 (ТЗ стр. 9): уровни спроса прошлых полных обходов магазина, свежие первыми, пока обходы идут без разрыва
    больше CONFIRM_GAP. Пишутся только в режимах «советует» и «работает» (panel.bidder_runs)."""
    from services.panel.bidder_market_rules import CONFIRM_GAP
    cur = _when(demand.get("round_at"))
    if cur is None:
        return []
    past = sorted(((t, r["level"]) for r in await d.fetch(LEVEL_HISTORY, shop, cur)
                   if (t := _when(r["r"])) is not None and t < cur), key=lambda x: x[0], reverse=True)
    out, prev = [], cur
    for t, level in past:
        if prev - t > CONFIRM_GAP:
            break
        out.append(level)
        prev = t
    return out


async def market_context(d, shop, cfg, now, ctx, items, last, manual, market_round_at=None) -> None:
    """11.12: вводные правил market_test — лидер, спрос рынка, места в Москве, рабочие ставки, кого ведём, сегодня."""
    from services.panel.bidder_market_rules import setting
    protection = await protected_leader(d, shop, now, cfg["market_top_period"])
    demand, positions = await market_state(d, now, [it.item_id for it in items], requested_round_at=market_round_at)
    ctx.market, ctx.protection, ctx.market_demand = demand, protection, demand
    ctx.market_share = await shop_share(d, shop, now, demand.get("market_ratio_3h"))
    # рабочие ставки: первая запись — текущая ставка; ручная смена после записи — новая рабочая
    work = {r["item_id"]: r for r in await d.fetch(
        "SELECT item_id, bid, set_at FROM panel.bidder_working WHERE shop=$1", shop)}
    for it in items:
        if it.mode != "manual" or it.bid is None:
            continue
        w, man = work.get(it.item_id), manual.get(it.item_id)
        if w is None or (man and man > w["set_at"] and abs(float(w["bid"]) - it.bid) >= 0.005):
            src = "seed" if w is None else "manual"
            await d.execute("INSERT INTO panel.bidder_working (shop, item_id, bid, set_at, source) VALUES ($1,$2,$3,now(),$4) "
                            "ON CONFLICT (item_id) DO UPDATE SET bid=EXCLUDED.bid, set_at=now(), source=EXCLUDED.source",
                            shop, it.item_id, it.bid, src)
            work[it.item_id] = {"item_id": it.item_id, "bid": it.bid, "set_at": now}
    # кого ведём: топ-N по продажам за 30 дней (при равенстве — за 60), кроме лидера; «стрельнуло» — продажи за 7 дней
    sold = {r["item_id"]: r for r in await d.fetch(
        "SELECT item_id, count(*) FILTER (WHERE paid_at >= $2::timestamptz - interval '30 days') AS s30, "
        "count(*) AS s60, count(*) FILTER (WHERE paid_at >= $2::timestamptz - interval '7 days') AS s7 "
        "FROM panel.sales WHERE shop=$1 AND item_id > 0 AND paid_at >= $2::timestamptz - interval '60 days' GROUP BY 1",
        shop, now)}
    excluded = set(cfg.get("exclude") or [])     # сняли галочку «Ведёт биддер» — место в топ-5 занимает следующее
    ranked = sorted((it for it in items if it.item_id not in protection["ids"] and it.mode == "manual"
                     and it.item_id not in excluded and sold.get(it.item_id) and sold[it.item_id]["s30"] >= 2),
                    key=lambda it: (-sold[it.item_id]["s30"], -sold[it.item_id]["s60"], it.item_id))
    # 24.12, пилот по ТЗ (раздел 13, Леонид: «оставляй по тз»): ведёт только market_only; остальные — как не в топе:
    # сдвинутую биддером ставку один раз возвращает к рабочей и дальше не трогает
    only = set(cfg.get("market_only") or [])
    if only:
        ranked = [it for it in ranked if it.item_id in only]
    top_n = int(setting(cfg, "market_top_n"))
    top = {it.item_id: n + 1 for n, it in enumerate(ranked[:top_n])}
    hot_n, pace = int(setting(cfg, "market_hot_sales7")), setting(cfg, "market_hot_pace")
    is_hot = lambda s: bool(s) and s["s7"] >= hot_n and s["s7"] >= pace * s["s30"]
    today = {r["item_id"]: r for r in await d.fetch(
        "SELECT item_id, views, contacts FROM panel.avito_items_daily WHERE shop=$1 AND day=$2", shop, now.date())}
    # 23.12 (ТЗ стр. 9, архив Макса): контакты за 7 полных дней, смены биддером за сутки МСК, история уровня спроса
    week = {r["item_id"]: r for r in await d.fetch(
        "SELECT item_id, sum(contacts) AS c, count(*) FILTER (WHERE contacts > 0) AS days, sum(spend_kop) / 100.0 AS sp "
        "FROM panel.avito_items_daily WHERE shop=$1 AND day >= $2::date - 7 AND day < $2::date GROUP BY 1", shop, now.date())}
    changed = {r["item_id"]: r["n"] for r in await d.fetch(
        "SELECT item_id, count(*) AS n FROM panel.bidder_log WHERE shop=$1 AND ok AND NOT rollback AND at >= $2 GROUP BY 1",
        shop, datetime.combine(now.date(), datetime.min.time(), MSK))}
    if demand.get("ready"):
        demand["history"] = await level_history(d, shop, demand)
    for it in items:
        wk = week.get(it.item_id)
        it.contacts7 = int(wk["c"] or 0) if wk else 0
        it.contact_days7 = int(wk["days"] or 0) if wk else 0
        it.cpl7 = round(float(wk["sp"] or 0) / it.contacts7, 2) if wk and it.contacts7 else None
        it.changes_today = changed.get(it.item_id, 0)
        if ctx.contact_conv is not None:
            per_sale = it.margin / it.sales if it.sales >= 3 else ctx.kind_margin.get(it.kind, ctx.shop_margin)
            it.cpl_cap = round(max(0.0, (per_sale - cfg["profit_per_sale"]) * ctx.contact_conv), 2)
    for it in items:
        s = sold.get(it.item_id)
        it.hot = it.item_id not in protection["ids"] and it.item_id not in excluded and is_hot(s) \
            and (not only or it.item_id in only)
        if it.item_id in top:
            it.core, it.core_why = True, ("пилот по ТЗ, " if only else "") + f"топ-{top[it.item_id]} по продажам ({s['s30']} за 30 дн.)"
            if it.hot:
                it.core_why += f", «стрельнуло»: {s['s7']} за 7 дн."
        elif it.hot:
            it.core, it.core_why = True, ("пилот по ТЗ, " if only else "") + f"«стрельнуло»: {s['s7']} продаж за 7 дн. (за 30 — {s['s30']})"
        elif it.item_id in only and it.mode == "manual" and it.item_id not in protection["ids"] and it.item_id not in excluded:
            it.core, it.core_why = True, f"пилот по ТЗ ({s['s30'] if s else 0} продаж за 30 дн.)"
        w = work.get(it.item_id)
        it.working = float(w["bid"]) if w else None
        lg = last.get(it.item_id)
        it.bidder_set = bool(w and lg and it.bid is not None and abs(float(lg["new_bid"]) - it.bid) < 0.005
                             and lg["at"] > w["set_at"])
        t = today.get(it.item_id)
        it.views_today = t["views"] if t else 0
        it.contacts_today = t["contacts"] if t else 0
        it.protected = it.item_id in protection["ids"]
        it.protection_ready = protection["ready"]
        it.protection_reason = protection["reason"]
        it.market = {"ready": demand.get("ready", False), "position": positions.get(it.item_id),
                     "round_id": demand.get("round_id"), "round_at": demand.get("round_at")}
    # тестовое объявление (Макс 11.12): одно на магазин — с трастом Avito, то есть лучшее по продажам после главного
    # («пример — второе по продажам у gamenonstop»); можно задать вручную market_test_item
    chosen = cfg.get("market_test_item") or (ranked[0].item_id if ranked else None)
    for it in items:
        it.test = it.core and it.item_id == chosen
        if it.test:
            it.core_why += "; тестовое"


SERP_SQL = """
WITH s AS (SELECT id, query, at FROM market.serp
           WHERE city = 'moskva' AND at > $2::timestamptz - interval '26 hours' AND at <= $2::timestamptz),
n AS (SELECT query, count(*) FILTER (WHERE at > $2::timestamptz - interval '1 hour') AS n_now,
             count(*) FILTER (WHERE at <= $2::timestamptz - interval '2 hours') AS n_base FROM s GROUP BY 1),
p AS (SELECT si.item_id, s.query, s.at, min(si.pos) AS pos FROM market.serp_items si JOIN s ON s.id = si.serp_id
      WHERE si.seller_url = $1 AND si.pos <= 50 GROUP BY 1, 2, 3)
SELECT p.item_id, p.query, n.n_now, n.n_base,
       count(*) FILTER (WHERE p.at > $2::timestamptz - interval '1 hour') AS k_now,
       coalesce(sum(p.pos) FILTER (WHERE p.at > $2::timestamptz - interval '1 hour'), 0) AS s_now,
       count(*) FILTER (WHERE p.at <= $2::timestamptz - interval '2 hours') AS k_base,
       coalesce(sum(p.pos) FILTER (WHERE p.at <= $2::timestamptz - interval '2 hours'), 0) AS s_base
  FROM p JOIN n USING (query) GROUP BY 1, 2, 3, 4"""


async def serp_positions(d, shop: str, now: datetime) -> dict[int, dict]:
    """Место объявления в выдаче Москвы (снимки своего парсера, market.py): запрос, где оно выше всего за сутки, и
    среднее место за последний час / за сутки до последних 2 часов; снимка без объявления — 51-е место."""
    from services.panel.market import OURS
    url = next((u for u, name in OURS.items() if name == shop), None)
    if not url:
        return {}
    try:
        rows = await d.fetch(SERP_SQL, url, now)
    except Exception:            # схемы market ещё нет — без выдачи, как раньше
        log.exception("выдача для биддера")
        return {}
    best: dict[int, dict] = {}
    for r in rows:
        if r["n_now"] < 2 or r["n_base"] < 6:
            continue
        pos_now = (float(r["s_now"]) + (r["n_now"] - r["k_now"]) * 51) / r["n_now"]
        pos_base = (float(r["s_base"]) + (r["n_base"] - r["k_base"]) * 51) / r["n_base"]
        cur = best.get(r["item_id"])
        if cur is None or min(pos_base, pos_now) < min(cur["serp_base"], cur["serp_now"]):
            best[r["item_id"]] = {"serp_query": r["query"], "serp_now": round(pos_now, 1), "serp_base": round(pos_base, 1)}
    return best


async def plan(d, shop: str, now: datetime | None = None, market_round_at: datetime | None = None) -> dict:
    now = now or datetime.now(MSK)
    cfg = await load_config(d, shop)
    ctx, items = await context(d, shop, cfg, now, market_round_at=market_round_at)
    out = [decide(it, ctx, cfg) for it in items]
    lost = [] if cfg.get("strategy") == "market_test" else [
        {"item_id": it.item_id, "title": it.title, "bid": it.bid, "bid_then": it.bid_then, "why": why}
        for it in items if (why := lost_position(it, ctx, cfg))]
    days = cfg["window_days"]
    # при тех же просмотрах: Σ просмотров в сутки × (новая − текущая ставка)
    delta = sum(x.views / days * ((x.new_bid or 0) - (x.bid or 0)) for x in out if x.action in ("up", "down"))
    order = {"up": 0, "down": 1, "keep": 2, "skip": 3}
    out.sort(key=lambda x: (order[x.action], -x.views))
    rules = {}
    if cfg.get("strategy") == "market_test":     # действующие правила рынка (свои или по умолчанию) — для кабинета
        from services.panel.bidder_market_rules import MARKET_DEFAULTS, setting
        rules = {k: setting(cfg, k) for k in MARKET_DEFAULTS}
    return {"shop": shop, "cfg": cfg, "rules": rules, "ctx": asdict(ctx) | {"now": now.isoformat()},
            "counts": {k: sum(1 for x in out if x.action == k) for k in order}, "spend_delta_day": round(delta, 2),
            "live": live(), "items": [asdict(x) for x in out], "lost": lost}


def live() -> bool:
    return os.environ.get("BIDDER_LIVE") == "1"


# ---------- запись ставок (только режим 'auto' и BIDDER_LIVE=1) ----------

_busy: dict[str, asyncio.Lock] = {}     # серия смен магазина: откат ждёт, пока она прервётся
_warned: dict[str, datetime] = {}
MAX_FAILS = 5                           # столько отказов Avito подряд — прекращаем до следующего круга


def busy(shop: str) -> asyncio.Lock:
    return _busy.setdefault(shop, asyncio.Lock())


async def warn(shop: str, text: str) -> None:
    """Сбой биддера — в журнал, не чаще раза в 3 часа на магазин; VK отключён."""
    now = datetime.now(MSK)
    if shop in _warned and now - _warned[shop] < timedelta(hours=3):
        return
    _warned[shop] = now
    log.warning("Биддер %s: %s", shop, text)
    if not VK_ALERTS_ENABLED:
        return
    try:
        await alerts.notify_admins(f"⚠️ Биддер {shop}: {text}"[:1500])
    except Exception:
        log.exception("биддер %s: предупреждение не отправлено", shop)


async def set_bid(d, av, shop: str, item_id: int, old: float | None, new: float, reason: str, rollback: bool = False,
                  rule: str | None = None, day_bid: float | None = None) -> bool:
    if rule and rule.startswith("market_"):
        return await _set_market_bid(d, av, shop, item_id, old, new, reason, rule)
    async with bids.lock(shop):                # сверка ставок не должна увидеть половину смены (bids.refresh_bids)
        try:
            await av._req("POST", "/cpxpromo/1/setManual",
                          json={"itemID": int(item_id), "actionTypeID": ACTION_VIEW, "bidPenny": int(round(new * 100))})
            ok, err = True, None
        except Exception as e:
            ok, err = False, str(e)[:500]
        await d.execute("INSERT INTO panel.bidder_log (shop, item_id, old_bid, new_bid, reason, ok, error, rollback, rule, "
                        "day_bid) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
                        shop, item_id, old, new, reason, ok, err, rollback, rule, day_bid)
        if ok:
            await d.execute("UPDATE panel.avito_bids SET bid_penny=$2, mode='manual', checked_at=now() WHERE item_id=$1",
                            item_id, int(round(new * 100)))
    log.info("биддер %s %s: %s → %s%s%s", shop, item_id, old, new, " (откат)" if rollback else "",
             "" if ok else f" — ОШИБКА: {err}")
    return ok


def _market_provider_error(response, secret=None):
    """Only bounded, redacted code/message fields; never response headers/body dumps."""
    try:
        raw = response.json()
    except Exception:
        return ""
    if not isinstance(raw, dict):
        return ""
    error = raw.get("error")
    fields = error if isinstance(error, dict) else raw
    code = fields.get("code")
    message = fields.get("message")
    parts = []
    if type(code) in (int, str):
        code = str(code)
        if secret:
            code = code.replace(secret, "[redacted]")
        if re.fullmatch(r"[\w.-]{1,60}", code):
            parts.append("code=" + code)
    if isinstance(message, str):
        if secret:
            message = message.replace(secret, "[redacted]")
        message = re.sub(r"https?://\S+", "[url]", message, flags=re.I)
        message = re.sub(r"\bBearer\s+\S+", "Bearer [redacted]", message, flags=re.I)
        message = re.sub(r'''(?i)\b(authorization|cookie|set-cookie|(?:access[_-]?)?token|api[_-]?key|secret|password)["']?\s*[:=]\s*["']?[^\s,;"']+''', r"\1=[redacted]", message)
        # Opaque long values are not useful validation diagnostics.
        message = re.sub(r"[A-Za-z0-9_+/=.-]{40,}", "[redacted]", message)
        message = " ".join(message.split())[:240]
        if message:
            parts.append("message=" + message)
    return "; ".join(parts)


async def _set_market_bid(d, av, shop, item_id, old, new, reason, rule):
    """One write attempt; log and provider readback precede any cache/progress update."""
    penny = int(round(new * 100))
    if penny % 100 or abs(new * 100 - penny) > 0.000001:
        raise ValueError("market bid must be a whole number of rubles")
    async with bids.lock(shop):
        log_id = await d.fetchval("INSERT INTO panel.bidder_log(shop,item_id,old_bid,new_bid,reason,ok,error,rule) "
            "VALUES($1,$2,$3,$4,$5,false,'awaiting provider confirmation',$6) RETURNING id", shop,item_id,old,new,reason,rule)
        status, provider_error = None, ""
        try:
            token = await av._get_token()
            response = await av._http.request("POST","/cpxpromo/1/setManual",
                headers={"Authorization":"Bearer "+token},
                json={"itemID":item_id,"actionTypeID":ACTION_VIEW,"bidPenny":penny})
            status = response.status_code
            provider_error = _market_provider_error(response, token)
        except Exception:
            pass  # The outcome may be unknown; never repeat the write blindly.
        confirmed = False
        for delay in (0,1,2):
            if delay:
                await asyncio.sleep(delay)
            try:
                raw = await av._req("POST","/cpxpromo/1/getPromotionsByItemIds",json={"itemIDs":[item_id]})
                rows = raw.get("items") if isinstance(raw,dict) else None
                matches = [r for r in rows if isinstance(r,dict) and r.get("itemID")==item_id] if isinstance(rows,list) else []
                manual = matches[0].get("manualPromotion") if len(matches)==1 else None
                confirmed = isinstance(manual,dict) and type(manual.get("bidPenny")) is int and manual["bidPenny"]==penny
                if confirmed:
                    break
            except Exception:
                continue
        outcome = "provider rejected" if status == 400 else "provider confirmation pending"
        error = f"{outcome}; http={status}; {provider_error or 'no safe details'}"
        await d.execute("UPDATE panel.bidder_log SET ok=$2,error=$3 WHERE id=$1",log_id,confirmed,
                        None if confirmed else error)
        if confirmed:
            await d.execute("UPDATE panel.avito_bids SET bid_penny=$2,mode='manual',checked_at=now() WHERE item_id=$1",item_id,penny)
        return confirmed


async def apply(d, av, shop: str, decisions: list[dict], cfg: dict) -> dict:
    """Записать решения в Avito. Перед каждой сменой: режим не выключили и ставка та же, от которой считали."""
    out = {"sent": 0, "failed": 0, "skipped": 0, "note": None, "sent_ids": []}
    if not live():
        return out
    row = 0
    async with busy(shop):
        for x in decisions:
            if x["action"] not in ("up", "down") or not is_managed(cfg, x["item_id"]):
                continue
            now_cfg = await load_config(d, shop)
            if now_cfg != cfg:
                out["note"] = "режим выключили — остальные смены не отправлены" if now_cfg["mode"] != "auto" else \
                    "настройки изменились после расчёта — ждём нового плана"
                break
            if not is_managed(now_cfg, x["item_id"]):
                if now_cfg["mode"] != "auto":
                    out["note"] = "режим выключили — остальные смены не отправлены"
                    break
                out["skipped"] += 1
                continue
            if now_cfg.get("strategy") == "market_test":
                round_at = x.get("extra", {}).get("market", {}).get("round_at")
                check_ctx, check_items = await context(d, shop, now_cfg, datetime.now(MSK),
                    market_round_at=datetime.fromisoformat(round_at) if round_at else None)
                item = next((it for it in check_items if it.item_id == x["item_id"]), None)
                check = decide(item, check_ctx, now_cfg) if item else None
                if check is None or check.action != x["action"] or check.new_bid != x["new_bid"] \
                        or check.bid != x["bid"]:
                    out["skipped"] += 1
                    continue
                if await load_config(d, shop) != now_cfg:
                    out["note"] = "настройки изменились при проверке — ждём нового плана"
                    break
            cur = await d.fetchrow("SELECT b.mode, b.bid_penny FROM panel.avito_bids b "
                                  "JOIN panel.avito_ads a USING(item_id) "
                                  "WHERE b.item_id=$1 AND a.status='active'", x["item_id"])
            if not cur or cur["mode"] != "manual" or abs((cur["bid_penny"] or 0) / 100 - x["bid"]) >= 0.005:
                out["skipped"] += 1            # поменяли, пока шла серия — решим в следующий раз
                continue
            if await set_bid(d, av, shop, x["item_id"], x["bid"], x["new_bid"], x["reason"], rule=x.get("rule"),
                             day_bid=x.get("day_bid")):
                out["sent"] += 1
                out["sent_ids"].append(x["item_id"])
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
            if cur is not None and abs(cur / 100 - float(r["old_bid"])) < 0.005:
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
        "sales30, managed, extra) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14::jsonb)",
        [(run, x["item_id"], x["bid"], x["new_bid"], x["target"], x["lim"], x["action"], x["rule"], x["reason"], x["views"],
          x["sales"], x["sales30"], is_managed(cfg, x["item_id"]) and x["rule"] != "market_top1",
          json.dumps(x.get("extra", {}), default=str))
         for x in p["items"] if x["action"] != "skip" or x["rule"]])
    await d.execute("DELETE FROM panel.bidder_runs WHERE at < now() - make_interval(days => $1)", LOG_DAYS)
    return run



async def _store_round_plan(d, shop, p):
    await d.execute("DELETE FROM panel.bidder_plan WHERE shop=$1", shop)
    await d.executemany("INSERT INTO panel.bidder_plan(shop,item_id,bid,new_bid,target,lim,action,reason) "
                        "VALUES($1,$2,$3,$4,$5,$6,$7,$8)",
        [(shop,x["item_id"],x["bid"],x["new_bid"],x["target"],x["lim"],x["action"],x["reason"]) for x in p["items"]])
    return await save_run(d, shop, p)


async def _refresh_market_bounds(d, av, shop, p, budget):
    """Refresh only eligible stale candidates, within one completion's GET budget."""
    out = {"attempted":0, "updated":0, "failed":0, "rate_limited":False}
    for x in p["items"]:
        if budget["remaining"] <= 0:
            break
        remaining = budget["deadline"] - asyncio.get_running_loop().time()
        if remaining <= 0:
            break
        extra = x.get("extra",{})
        if not is_managed(p["cfg"],x["item_id"]) or extra.get("market",{}).get("ready") is not True \
                or not (x["action"] in ("up","down") or x.get("rule") == "market_bounds") \
                or (extra.get("guards",{}).get("bounds_fresh") is True and x.get("rule") != "market_bounds") \
                or x.get("lim") is None or not x["lim"] > 0:
            continue
        budget["remaining"] -= 1
        out["attempted"] += 1
        try:
            values = await asyncio.wait_for(bids.read_rec_once(av,x["item_id"]), timeout=remaining)
            remaining = budget["deadline"] - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            await asyncio.wait_for(bids.save_rec(d,shop,x["item_id"],values), timeout=remaining)
            out["updated"] += 1
        except Exception as error:
            out["failed"] += 1
            if getattr(error,"status",None) == 429:
                out["rate_limited"] = True
                budget["remaining"] = 0
                break
            if isinstance(error,TimeoutError):
                break
    return out


async def _process_market_shop(d, shop, prefix, round_id, round_at, *, preflight_budget=None):
    """At most one execution per coherent completed round, across app processes.

    Claim precedes any provider write. A crashed claim is not blindly replayed;
    the next fresh completion reconciles provider bids before another decision.
    """
    key = "bidder-market-round:" + shop
    locked = await d.fetchval("SELECT pg_try_advisory_lock(hashtextextended($1,0))", key)
    if not locked:
        return {"shop":shop,"status":"busy","retry":True}
    av, claimed, apply_started = None, False, False
    try:
        cfg = await load_config(d, shop)
        if cfg.get("strategy") != "market_test" or cfg["mode"] not in ("advise","auto"):
            return {"shop":shop,"status":"disabled"}
        registered = await d.fetchrow("SELECT round_at,finished_at FROM market.full_rounds "
            "WHERE run_id::text=$1 AND round_at=$2", str(round_id), round_at)
        if registered is None:
            return {"shop":shop,"status":"unregistered"}
        now = datetime.now(MSK)
        claim = await d.fetchval("INSERT INTO panel.bidder_market_rounds(shop,round_id,round_at) "
            "VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING round_id",shop,str(round_id),round_at)
        if claim is None:
            return {"shop":shop,"status":"duplicate"}
        claimed = True
        newer = await d.fetchval("SELECT EXISTS(SELECT 1 FROM panel.bidder_market_rounds WHERE shop=$1 "
            "AND round_at>$2)",shop,round_at)
        if newer or not timedelta(0) <= now-round_at <= timedelta(minutes=45) or registered["finished_at"] > now:
            await d.execute("UPDATE panel.bidder_market_rounds SET status='stale',finished_at=now() WHERE shop=$1 AND round_id=$2",shop,str(round_id))
            return {"shop":shop,"status":"stale"}
        if cfg["mode"] == "auto" and live():
            av = _client(prefix)
            await bids.refresh_bids(d,shop,av,notify=False)
        p = await plan(d, shop, market_round_at=round_at)
        preflight = None
        if av:
            budget = preflight_budget if preflight_budget is not None else {
                "remaining":20,"deadline":asyncio.get_running_loop().time()+90}
            preflight = await _refresh_market_bounds(d,av,shop,p,budget)
            if preflight["updated"]:
                p = await plan(d, shop, market_round_at=round_at)
        run = await _store_round_plan(d, shop, p)
        apply_started = bool(av)
        result = await apply(d,av,shop,p["items"],p["cfg"]) if av else {"sent":0,"failed":0,"skipped":0,"note":None,"sent_ids":[]}
        progress = []
        for x in p["items"]:
            state = x.get("extra",{}).get("signal",{})
            if not state.get("round_id") or not state.get("round_at"):
                # Exclusions/manual holds also break confirmation sequences.
                state = {"round_id":round_at.isoformat(),"round_at":round_at.isoformat(),"direction":0,"streak":0}
            direction, streak = state.get("direction",0), state.get("streak",0)
            if x["action"] in ("up","down") and (not av or x["item_id"] not in result["sent_ids"]):
                direction, streak = 0, 0
            # A rejected/neutral completed event still breaks the previous sequence,
            # even if its feature diagnostic mentions an older usable snapshot.
            progress.append((shop,x["item_id"],round_at.astimezone(timezone.utc).isoformat(),round_at,direction,streak))
        async with d.transaction():
            await d.executemany("INSERT INTO panel.bidder_market_progress(shop,item_id,round_id,round_at,direction,streak) "
                "VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(shop,item_id) DO UPDATE SET round_id=EXCLUDED.round_id,"
                "round_at=EXCLUDED.round_at,direction=EXCLUDED.direction,streak=EXCLUDED.streak "
                "WHERE panel.bidder_market_progress.round_at < EXCLUDED.round_at",progress)
            await d.execute("UPDATE panel.bidder_runs SET sent=$2,failed=$3,skipped=$4,note=$5,seconds=$6 WHERE id=$1",
                run,result["sent"],result["failed"],result["skipped"],result["note"],int((datetime.now(MSK)-now).total_seconds()))
            await d.execute("UPDATE panel.bidder_market_rounds SET status='done',finished_at=now(),run_id=$3 WHERE shop=$1 AND round_id=$2",shop,str(round_id),run)
        return {"shop":shop,"status":"done","run_id":run,"bounds_preflight":preflight,**result}
    except Exception as error:
        if not apply_started:
            if claimed:
                await d.execute("DELETE FROM panel.bidder_market_rounds WHERE shop=$1 AND round_id=$2",shop,str(round_id))
            return {"shop":shop,"status":"retry_prewrite","error_type":type(error).__name__,"retry":True}
        if claimed:
            await d.execute("UPDATE panel.bidder_market_rounds SET status='failed',finished_at=now(),error=$3 "
                "WHERE shop=$1 AND round_id=$2",shop,str(round_id),type(error).__name__)
        return {"shop":shop,"status":"failed","error_type":type(error).__name__}
    finally:
        if av:
            await av.close()
        await d.execute("SELECT pg_advisory_unlock(hashtextextended($1,0))", key)


async def process_market_round(d, round_id: str, round_at: datetime) -> dict:
    """Completion-worker hook; d is one acquired asyncpg Connection, not a pool.

    Call only after market.full_rounds commit. round_at is the exact first SERP
    anchor timestamp. No external notifications or legacy sales/night cycle.
    Mark bidder_done only when retry=False; duplicate/crash claims are not replayed.
    """
    if not isinstance(round_id,str) or not round_id or len(round_id)>128:
        raise ValueError("invalid_round_id")
    if not isinstance(round_at,datetime) or round_at.tzinfo is None:
        raise ValueError("aware_round_at_required")
    budget = {"remaining":20,"deadline":asyncio.get_running_loop().time()+90}
    shops = [await _process_market_shop(d,shop,prefix,round_id,round_at,preflight_budget=budget) for shop,_,_,prefix in SHOPS]
    return {"round_id":round_id,"shops":shops,"retry":any(s.get("retry") for s in shops)}


async def cycle(d, shop: str, prefix: str) -> None:
    """Один круг магазина: сверить ставки → посчитать → записать в журнал → отправить в Avito."""
    cfg = await load_config(d, shop)
    if cfg["mode"] not in ("advise", "auto"):
        return
    if cfg.get("strategy") == "market_test":
        # Check the latest round first. An archived round must not trigger a
        # bid or make the periodic fallback walk back to an older pending one.
        row = await d.fetchrow("""SELECT run_id::text AS round_id,round_at FROM (
            SELECT run_id,round_at,bidder_done FROM market.full_rounds
            WHERE finished_at<=now() ORDER BY round_at DESC LIMIT 1
        ) AS latest WHERE NOT bidder_done""")
        if row:
            if hasattr(d, "acquire"):
                async with d.acquire() as con:
                    return await _process_market_shop(con, shop, prefix, row["round_id"], row["round_at"])
            return await _process_market_shop(d, shop, prefix, row["round_id"], row["round_at"])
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
        try:
            await watch(d, shop, p["lost"])
        except Exception:
            log.exception("биддер %s: алерты позиций не отправлены", shop)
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


AD_BAD = {"blocked": "заблокировано", "rejected": "отклонено"}
LOST_EVERY = timedelta(days=3)


async def watch(d, shop: str, lost: list[dict]) -> None:
    """Макс п.10: продаж нет — спроса нет или что-то с объявлением. Владельцу: объявление заблокировали/отклонили —
    сразу (один раз на статус); доля в просмотрах магазина упала, а ставку не снижали — «похоже, потеряли позицию»
    (не чаще раза в 3 дня на объявление). Первый запуск запоминает уже заблокированные без алерта."""
    state = {r["key"]: (r["value"], r["at"]) for r in await d.fetch(
        "SELECT key, value, at FROM panel.state WHERE key LIKE 'ad:%' OR key LIKE 'lost:%' OR key = $1", f"adseed:{shop}")}
    put = lambda k, v: d.execute("INSERT INTO panel.state (key, value) VALUES ($1,$2) ON CONFLICT (key) DO UPDATE "  # noqa: E731
                                 "SET value=EXCLUDED.value, at=now()", k, v)
    seeded = f"adseed:{shop}" in state
    lines = []
    for r in await d.fetch("SELECT item_id, title, status, url FROM panel.avito_ads WHERE shop=$1", shop):
        key, st = f"ad:{r['item_id']}", r["status"] or ""
        if st in AD_BAD and state.get(key, ("",))[0] != st:
            if seeded:
                lines.append(f"🚫 «{r['title']}» (№{r['item_id']}) — Avito: {AD_BAD[st]}. Показов и продаж с него не "
                             f"будет, пока не исправите{': ' + r['url'] if r['url'] else ''}")
            await put(key, st)
        elif st not in AD_BAD and key in state and state[key][0] in AD_BAD:
            await put(key, st)
    if not seeded:
        await put(f"adseed:{shop}", "1")
    now = datetime.now(MSK)
    for x in lost:
        key = f"lost:{x['item_id']}"
        if key in state and now - state[key][1] < LOST_EVERY:
            continue
        bid = f"ставка {_rub(x['bid'])}" + (f" (3 дня назад {_rub(x['bid_then'])})" if x.get("bid_then") else "")
        lines.append(f"📉 «{x['title']}» (№{x['item_id']}): {x['why']}; {bid}. Проверьте объявление в Avito: место в "
                     "выдаче, не поднялись ли конкуренты, не отклонено ли. Биддер его не снижает.")
        await put(key, "1")
    if lines:
        log.info("Наблюдения по объявлениям %s: %s", shop, " | ".join(lines))
        if VK_ALERTS_ENABLED:
            await alerts.send_alert(d, f"{alerts.TAG_INFO} · Объявления {shop}\n\n" + "\n\n".join(lines))


async def shop_loop(d, shop: str, prefix: str) -> None:
    while True:
        t0 = asyncio.get_running_loop().time()
        every = EVERY
        try:
            await cycle(d, shop, prefix)
            cfg = await load_config(d, shop)
            if cfg.get("strategy") == "market_test":
                every = 15 * 60
        except Exception as e:
            log.exception("биддер %s", shop)
            await warn(shop, f"расчёт не прошёл, ставки не менялись: {type(e).__name__} {e}")
        await asyncio.sleep(max(60.0, every - (asyncio.get_running_loop().time() - t0)))


async def bidder_loop(d) -> None:
    """Режим 'off' (по умолчанию) — ничего не делает; 'advise' — предложения в panel.bidder_plan; 'auto' — + запись.
    Магазины — независимо: серия смен одного (до 20 в минуту) не задерживает другой."""
    await asyncio.gather(*(shop_loop(d, shop, prefix) for shop, _, _, prefix in SHOPS))


def public_actor(value):
    if value and re.match(r"(?i)^(codex|chatgpt|openai|user-authorized|system|script)(?:$|[:/ _-])", str(value)):
        return "служебное обновление"
    return value


@router.get("/bidder")
async def preview(shop: str = "", u=Depends(user), d=Depends(db)):
    """Что поставил бы биддер прямо сейчас — только расчёт, ставки не меняются."""
    shops = [s[0] for s in SHOPS if not shop or s[0] == shop]
    meta = {r["shop"]: {"updated_at": r["updated_at"], "updated_by": public_actor(r["updated_by"])} for r in await d.fetch(
        "SELECT shop, updated_at, updated_by FROM panel.bidder_config")}
    out = []
    for s in shops:
        p = await plan(d, s)
        out.append(p | {"saved": meta.get(s), "health": await health(d, s)})
    return {"shops": out, "log": await journal(d, shop or None)}


HEALTH = """
SELECT max(at) AS run_at, max(at) FILTER (WHERE sent > 0) AS sent_at,
       coalesce(sum(failed) FILTER (WHERE at > now() - interval '3 hours'), 0)::int AS failed_3h,
       (SELECT max(at) FROM panel.bidder_log WHERE shop=$1 AND NOT ok) AS error_at,
       (SELECT error FROM panel.bidder_log WHERE shop=$1 AND NOT ok ORDER BY at DESC LIMIT 1) AS error
  FROM panel.bidder_runs WHERE shop=$1 AND at > now() - interval '7 days'"""


async def health(d, shop: str) -> dict:
    """23.12 (ТЗ, контроль): жив ли биддер — последний расчёт и запись, ошибки Avito, когда закончился обход выдачи."""
    try:
        h = dict(await d.fetchrow(HEALTH, shop) or {})
        h["round_at"] = await d.fetchval("SELECT max(finished_at) FROM market.full_rounds WHERE finished_at > now() - interval '2 days'")
        return h
    except Exception:
        log.exception("биддер %s: состояние не прочитано", shop)
        return {}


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
    for key, allowed in (("strategy", ("legacy", "market_test")), ("market_top_period", ("7d", "today"))):
        if key in raw:
            if raw[key] not in allowed:
                raise HTTPException(400, f"{key}: допустимы {', '.join(allowed)}")
            c[key] = raw[key]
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
            ("market_step", 0.01, 0.15, "Тест рынка: шаг, доля", False, False),
            ("market_step_rub", 1, 3, "Тест рынка: шаг, ₽", True, False),
            ("market_day_up", 0.01, 1, "Рынок: выше рабочей ставки не больше", False, False),
            ("market_day_down", 0.01, 0.5, "Рынок: ниже рабочей ставки не больше", False, False),
            ("market_day_floor_rub", 0, 3, "Рынок: минимум суточного коридора, ₽", True, False),
            ("market_hold_minutes", 0, 1440, "Рынок: пауза, мин (0 — каждый полный обход)", True, False),
            ("market_step_pct", 0.01, 0.3, "Рынок: шаг, доля ставки", False, False),          # 23.12, ТЗ стр. 9
            ("market_pause_hours", 0, 24, "Рынок: пауза после смены, ч", False, False),
            ("market_max_changes", 0, 48, "Рынок: смен за сутки, не больше (0 — без предела)", True, False),
            ("market_confirm", 1, 10, "Рынок: обходов подряд для смены уровня спроса", True, False),
            ("market_min_contacts7", 0, 100, "Рынок: поднимать от стольких контактов за 7 дней", True, False),
            ("market_min_days7", 0, 7, "Рынок: … минимум в стольких днях", True, False),
            ("market_budget_day", 100, 1_000_000, "Рынок: бюджет дня, ₽", True, True),            # Макс 23.12
            ("market_budget_high", 100, 1_000_000, "Рынок: бюджет дня при высоком спросе, ₽", True, True),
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
            ("day_up", 0.05, 2, "За сутки вверх не больше", False, False),
            ("cash_min", 0, 100_000, "Рекламный счёт меньше — не снижаем", True, False),
            ("pos_drop", 0.1, 0.9, "Доля в просмотрах упала на", False, False),
            ("window_days", 7, 60, "Окно, дней", True, False)):
        if key in raw:
            c[key] = _num(raw[key], lo, hi, name, integer, none)
            if key in ("market_step_rub", "market_day_floor_rub") and (isinstance(raw[key], bool) or float(raw[key]) != c[key]):
                raise HTTPException(400, f"{name}: нужно целое число рублей")
    if c.get("market_budget_day") and c.get("market_budget_high") and c["market_budget_high"] < c["market_budget_day"]:
        raise HTTPException(400, "Бюджет при высоком спросе меньше бюджета обычного дня")
    if c.get("min_bid") and c.get("max_bid") and c["min_bid"] > c["max_bid"]:
        raise HTTPException(400, "«Ставка от» больше «Ставка до»")
    for key, name in (("up", "Поднимать"), ("down", "Снижать")):
        if key in raw:
            if not isinstance(raw[key], bool):
                raise HTTPException(400, f"{name}: да или нет")
            c[key] = raw[key]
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
    for key, name in (("pilot", "Тест"), ("push", "Поднимать в выдаче"), ("exclude", "Без галочки «Ведёт биддер»"),
                      ("market_only", "Пилот по ТЗ")):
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
