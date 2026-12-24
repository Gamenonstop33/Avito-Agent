"""Аналитика кабинета (01.12, Леонид: «аналитика полная по заработку, расходам, дашборды»; расходы — «Avito + ручные»;
«анализы за оба магазина сделай ретроспективно за год прошлый весь»).

Выручка — продажи crm.purchases обоих магазинов (поддержка product='none' — не продажа). Сумма — из реквизитов в чате
(sales.ad_fill); не нашлась — цена срока по текущему прайсу магазина, такие продажи помечены «оценка».
Расходы Avito — /stats/v2/…/spendings по дням (рубли), просмотры и контакты — /stats/v2/…/items по дням; служба panel
забирает их сама: первый раз — за 365 дней, дальше каждые 3 часа последние дни (Avito дописывает расходы задним числом).
Свои расходы — panel.expenses (вводят в кабинете); без магазина — общий расход, в разрезе одного магазина не виден.
Закупка учёток (01.12, Леонид прислал закупочный прайс: «добавь в расходы») — каждая учётка таблицы sales.accounts по цене
своего срока из panel.purchase_prices в день активации; склад общий на оба магазина, поэтому расход общий. Сверху —
PURCHASE_FEE (02.12, Леонид: «добавь 1,5% комиссию от стоимости закупа учёток, макс её платит при конвертации в USDT»):
в прайсе — цена поставщика, комиссия прибавляется в видах panel.sales (stock_cost) и panel.account_costs (price).
Налог (01.12, Леонид: «и налоги добавь, при оплате через ИП, 6%») — TAX_RATE от выручки продаж со способом оплаты из
TAX_PAY, в день продажи, по магазину продажи.
Эквайринг (02.12, Леонид: «добавь ещё на оплату по ИП 0,7% на эквайринг, отдельной статьей затрат») — ACQ_RATE от выручки
продаж с оплатой ACQ_PAY (СБП через Альфа-Банк; Platega — другой шлюз, сюда не входит): колонка acq вида panel.sales.

Учёт с декабря (06.12, согласовано с Максом 05–06.12) — три цифры:
- «Деньги» (totals profit) — сколько пришло минус всё, что реально заплатили: реклама, учётки в день активации, закупка
  игр и личных аккаунтов, налог, эквайринг, свои расходы (компенсация от Димана — минус расход). Должно сходиться с
  картами, ИП и USDT.
- «Чистая прибыль» (net) — то же, но учётки — сразу на весь проданный срок: месяцы × половина учётки того срока, которым
  его закрывают (самый длинный из TERMS, не длиннее купленного; Макс: «если в базе 6 мес — 6, нет — 4, нет — 2»).
- «Долг клиентам» — по всем местам в учётках, shared/debt (кабинет «Замены», шаг 2 учёта, 06.12).
Игры — crm.game_sales обоих магазинов (shared/games: утренний список владельцу, закупка = сумма − наценка); покупки
'other' из шаблонов в чате с GAMES_FROM не считаем, иначе игра вдвое. Личный аккаунт — закупка по panel.personal_prices
(прайс поставщика) в день продажи; ПК — закупка 0 (третье место на консольной учётке)."""
import asyncio
import logging
import time
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from services.panel.deps import db, user
from shared import debt, games
from shared.avito import AvitoClient, AvitoError
from shared.config import env

log = logging.getLogger("panel.analytics")
router = APIRouter(prefix="/api")
MSK = timezone(timedelta(hours=3))

# магазины Макса в одной базе: название, схема покупок, схема прайса, ключи Avito
SHOPS = [("GameNonStop", "crm", "catalog", "AVITO"), ("PREMIUM MARKET", "crm2", "catalog2", "AVITO2")]
HISTORY_DAYS = 365
SYNC_EVERY = 3 * 3600
TODAY_EVERY = 30 * 60     # сегодняшние просмотры и расход объявлений — замер для сравнения «к этому же часу»
REFRESH_DAYS = 5          # последние дни перезабираем: расходы Avito доходят с задержкой
AVITO_PAUSE = 65          # stats v2 — не чаще раза в минуту на аккаунт
# закупочный прайс учёток (Леонид, 01.12): срок, мес → ₽; пометки поставщика убраны (Леонид 06.12: «почисти пометки»)
PURCHASE_PRICES = [(2, 990), (4, 1940), (5, 2550), (6, 2890), (7, 3450), (8, 3810), (9, 4370), (10, 4810), (11, 5330),
                   (12, 5700), (13, 6320), (14, 6640), (15, 7550), (16, 7550), (17, 8460), (18, 8510), (19, 9580),
                   (20, 9960)]
# прайс поставщика личных аккаунтов (Леонид 06.12, «закупка на личный аккаунт»): срок, мес → ₽
PERSONAL_PRICES = [(1, 840), (2, 1840), (3, 2110), (4, 2740), (6, 3290), (8, 4440), (11, 5600), (12, 6530), (13, 6840),
                   (14, 7760)]
PURCHASE_FEE = 0.015      # комиссия за конвертацию в USDT при оплате поставщику — от закупочной цены
STOCK = "Закупка учёток"
TAX_RATE, TAX_PAY = 0.06, ("ИП", "Крипта (Platega)")   # Platega — тоже на ИП (Леонид: «Да, и Platega»)
TAX = "Налог 6% (ИП)"
ACQ_RATE, ACQ_PAY = 0.007, "ИП"
ACQ = "Эквайринг 0,7% (ИП)"
COMP = "Компенсация от Димана"   # не расход, а возврат: в итогах — с минусом (Макс 05.12, п.7)
INCOME = (COMP,)
CATEGORIES = ["Авитологи", "Подарочные игры", "Реклама вне Avito", "Сервисы и подписки", "Зарплата", "Налоги и банк",
              "Прочее"]   # 14.12: COMP в выборе больше нет (Димана убрали, Макс 10.12), ноябрьская запись — в итогах
GAMES = "Закупка игр"
PERSONAL = "Закупка личных аккаунтов"
GAMES_FROM = date(2026, 12, 1)    # с этого дня игры — из crm.game_sales, покупки 'other' из шаблонов не считаем
TERMS = (2, 4, 6, 10)             # сроки учёток, которыми закрывают купленный срок
NOT_OTHER = f"NOT (product IS NOT DISTINCT FROM 'other' AND day >= DATE '{GAMES_FROM}')"
KINDS = {"presence": "Размещение и целевые действия", "promotion": "Продвижение", "commission": "Комиссия",
         "rest": "Тариф и прочее"}

_sales = " UNION ALL ".join(
    f"""SELECT '{shop}'::text AS shop, p.id, p.paid_at, (p.paid_at AT TIME ZONE 'Europe/Moscow')::date AS day,
               p.client_id, p.product, p.months, p.item_id, p.item_title, p.amount,
               coalesce(p.amount, pr.price_rub) AS revenue, p.amount IS NULL AS estimated,
               coalesce(nullif(p.pay, 'Без заказа бота'), 'Не найдено') AS pay
          FROM {crm}.purchases p LEFT JOIN {cat}.prices pr ON pr.product = p.product AND pr.months = p.months
         WHERE coalesce(p.product, '') <> 'none'"""
    for shop, crm, cat, _ in SHOPS)

_prices = ", ".join(f"({m}, {p})" for m, p in PURCHASE_PRICES)
_personal = ", ".join(f"({m}, {p})" for m, p in PERSONAL_PRICES)
_games = " UNION ALL ".join(f"SELECT '{shop}'::text AS shop, day, amount, cost, status FROM {crm}.game_sales"
                            for shop, crm, _, _ in SHOPS)
# цена месяца места на консольной учётке срока t: половина учётки / t, с комиссией USDT (TERMS — t не длиннее купленного)
_TERM = (f"(SELECT coalesce(max(x), {TERMS[0]}) FROM unnest(ARRAY{list(TERMS)}) x WHERE x <= coalesce({{m}}, {TERMS[0]}))")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS panel.avito_spend (
    shop    text NOT NULL,
    day     date NOT NULL,
    kind    text NOT NULL,            -- presence | promotion | commission | rest
    service text NOT NULL,            -- cpa_click_package, vas_xl, tariff_ext …
    amount  numeric(12,2) NOT NULL,   -- рубли
    PRIMARY KEY (shop, day, kind, service)
);
CREATE TABLE IF NOT EXISTS panel.avito_daily (
    shop         text NOT NULL,
    day          date NOT NULL,
    impressions  int, views int, contacts int, favorites int,
    spending_kop bigint,              -- allSpending статистики объявлений как есть (для сверки)
    PRIMARY KEY (shop, day)
);
CREATE TABLE IF NOT EXISTS panel.expenses (
    id         serial PRIMARY KEY,
    day        date NOT NULL,
    shop       text,                  -- NULL — общий на оба магазина
    category   text NOT NULL,
    amount     numeric(12,2) NOT NULL CHECK (amount > 0),
    note       text,
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS panel.state (key text PRIMARY KEY, value text, at timestamptz NOT NULL DEFAULT now());
-- прайс поставщика личных аккаунтов (06.12, Макс: «личный — закупка по прайсу поставщика в день продажи»)
CREATE TABLE IF NOT EXISTS panel.personal_prices (
    months     int PRIMARY KEY,
    price      numeric(12,2) NOT NULL CHECK (price >= 0),
    note       text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO panel.personal_prices (months, price) VALUES
    {_personal}
    ON CONFLICT (months) DO NOTHING;
CREATE TABLE IF NOT EXISTS panel.purchase_prices (
    months     int PRIMARY KEY,
    price      numeric(12,2) NOT NULL CHECK (price >= 0),
    note       text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO panel.purchase_prices (months, price) VALUES
    {_prices}
    ON CONFLICT (months) DO NOTHING;
-- продажи обоих магазинов (без поддержки). В конце (02.12): new_client — первая покупка клиента Avito в любом из
-- магазинов; stock_cost — закупка места с комиссией USDT: консоль — половина цены учётки срока (2 клиента), ПК — вся
CREATE OR REPLACE VIEW panel.sales AS
    SELECT s.*, row_number() OVER (PARTITION BY s.client_id ORDER BY s.paid_at, s.shop, s.id) = 1 AS new_client,
           coalesce(CASE s.product WHEN 'console' THEN pp.price / 2 WHEN 'pc' THEN pp.price END, 0) * {1 + PURCHASE_FEE} AS stock_cost,
           CASE WHEN s.pay = '{ACQ_PAY}' THEN coalesce(s.revenue, 0) * {ACQ_RATE} ELSE 0 END AS acq
      FROM ({_sales}) s LEFT JOIN panel.purchase_prices pp ON pp.months = s.months;
-- статистика каждого объявления по дням (02.12: «затраты итого по аккаунту, а не по объявлению — биддер не
-- подключить»): /stats/v2/…/items grouping item за один день; spend_kop — allSpending (копейки, без тарифа)
CREATE TABLE IF NOT EXISTS panel.avito_items_daily (
    shop text NOT NULL, day date NOT NULL, item_id bigint NOT NULL,
    impressions int, views int, contacts int, favorites int, spend_kop bigint,
    PRIMARY KEY (shop, day, item_id)
);
CREATE INDEX IF NOT EXISTS avito_items_daily_item ON panel.avito_items_daily (item_id, day);
-- накопленное за день по замерам (03.12, Леонид: «ставку среднюю и просмотры одновременно за сегодня со сравнением за
-- аналогичный период»): Avito отдаёт только день целиком, «вчера к этому же часу» — по своим замерам раз в TODAY_EVERY.
-- Строка — только если у объявления что-то изменилось; avito_intraday_runs — когда замер был (без него «нет строк» = 0)
CREATE TABLE IF NOT EXISTS panel.avito_intraday (
    shop text NOT NULL, day date NOT NULL, item_id bigint NOT NULL, at timestamptz NOT NULL DEFAULT now(),
    views int NOT NULL, contacts int NOT NULL, spend_kop bigint NOT NULL, PRIMARY KEY (shop, day, item_id, at)
);
CREATE TABLE IF NOT EXISTS panel.avito_intraday_runs (
    shop text NOT NULL, at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (shop, at)
);
CREATE TABLE IF NOT EXISTS panel.avito_ads (
    item_id bigint PRIMARY KEY, shop text NOT NULL, title text, price int, status text, url text,
    updated_at timestamptz NOT NULL DEFAULT now()
);
-- баланс кошелька Avito раз в 5 мин: падение между замерами — расход за этот отрезок (почасовой «сегодня»)
CREATE TABLE IF NOT EXISTS panel.avito_balance (
    shop text NOT NULL, at timestamptz NOT NULL DEFAULT now(), real numeric(12,2) NOT NULL,
    PRIMARY KEY (shop, at)
);
-- рекламный счёт (CPA) — с него списываются просмотры; кошелёк real за них не уменьшается (02.12)
ALTER TABLE panel.avito_balance ADD COLUMN IF NOT EXISTS cpa numeric(14,2);
-- закупка: учётка — в день активации по цене своего срока с комиссией USDT (нет срока в прайсе — price NULL); тип
-- numeric(12,2) обязателен: CREATE OR REPLACE VIEW не даёт менять тип колонки
CREATE OR REPLACE VIEW panel.account_costs AS
    SELECT a.id, (a.activated_at AT TIME ZONE 'Europe/Moscow')::date AS day, a.months,
           (p.price * {1 + PURCHASE_FEE})::numeric(12,2) AS price, a.activated_at AS at
      FROM sales.accounts a LEFT JOIN panel.purchase_prices p ON p.months = a.months;
""" + games.schema("") + games.schema("2")


# ---------- загрузка из Avito ----------

_last_call: dict[str, float] = {}
_locks: dict[str, asyncio.Lock] = {}


async def stats(shop: str, av: AvitoClient, path: str, body: dict, pause: float = AVITO_PAUSE) -> dict:
    """Запрос статистики Avito с паузой: не чаще раза в pause секунд на магазин — общий на все загрузки кабинета."""
    lock = _locks.setdefault(shop, asyncio.Lock())
    async with lock:
        wait = pause - (time.monotonic() - _last_call.get(shop, -1e9))
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            return await av._req("POST", path, json=body)
        finally:
            _last_call[shop] = time.monotonic()


def _groupings(r) -> list:
    return ((r.get("result") or r) if isinstance(r, dict) else {}).get("groupings", [])


async def sync_shop(d, shop: str, prefix: str, av: AvitoClient | None = None, pause: float = AVITO_PAUSE) -> str:
    """Расходы и статистика магазина за недостающие дни. Возвращает, что сделано (для журнала)."""
    cid, secret = env(f"{prefix}_CLIENT_ID"), env(f"{prefix}_CLIENT_SECRET")
    if not av and not (cid and secret):
        return f"{shop}: нет ключей Avito"
    own = av is None
    av = av or AvitoClient(cid, secret)
    try:
        today = datetime.now(MSK).date()
        last = await d.fetchval("SELECT max(day) FROM panel.avito_daily WHERE shop=$1", shop)
        start = max(last - timedelta(days=REFRESH_DAYS), today - timedelta(days=HISTORY_DAYS)) if last \
            else today - timedelta(days=HISTORY_DAYS)
        me = (await av.me())["id"]
        span = {"dateFrom": start.isoformat(), "dateTo": today.isoformat()}
        spend = _groupings(await stats(shop, av, f"/stats/v2/accounts/{me}/spendings", {
            **span, "grouping": "day", "spendingTypes": ["all", "promotion", "presence", "commission", "rest"]}, pause))
        items = _groupings(await stats(shop, av, f"/stats/v2/accounts/{me}/items", {
            **span, "metrics": ["impressions", "views", "contacts", "favorites", "allSpending"], "grouping": "day",
            "limit": 1000, "offset": 0}, pause))
        rows = [(shop, date.fromisoformat(g["date"][:10]), s["slug"], v["slug"], v["value"])
                for g in spend for s in g.get("spendings") or [] if s.get("slug") in KINDS
                for v in s.get("services") or [] if v.get("value")]
        daily = []
        for g in items:
            day = datetime.fromtimestamp(int(g["id"]), timezone.utc).date()
            m = {x["slug"]: x.get("value") or 0 for x in g.get("metrics") or []}
            daily.append((shop, day, m.get("impressions"), m.get("views"), m.get("contacts"), m.get("favorites"),
                          m.get("allSpending")))
        async with d.acquire() as con, con.transaction():
            await con.execute("DELETE FROM panel.avito_spend WHERE shop=$1 AND day >= $2", shop, start)
            await con.executemany("INSERT INTO panel.avito_spend VALUES ($1,$2,$3,$4,$5) ON CONFLICT (shop, day, kind, service) "
                                  "DO UPDATE SET amount = panel.avito_spend.amount + EXCLUDED.amount", rows)
            await con.executemany(
                "INSERT INTO panel.avito_daily VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (shop, day) DO UPDATE SET "
                "impressions=EXCLUDED.impressions, views=EXCLUDED.views, contacts=EXCLUDED.contacts, "
                "favorites=EXCLUDED.favorites, spending_kop=EXCLUDED.spending_kop", daily)
        return f"{shop}: {start:%d.%m.%Y}–{today:%d.%m.%Y}, расходов {len(rows)}, дней статистики {len(daily)}"
    finally:
        if own:
            await av.close()


async def sync_all(d) -> list[str]:
    done = []
    for shop, _, _, prefix in SHOPS:
        try:
            done.append(await sync_shop(d, shop, prefix))
        except AvitoError as e:
            done.append(f"{shop}: ошибка Avito — {e}")
            log.warning("Avito %s: %s", shop, e)
    await d.execute("INSERT INTO panel.state (key, value) VALUES ('avito_sync', $1) "
                    "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, at=now()", "; ".join(done))
    log.info("Avito: %s", "; ".join(done))
    return done


async def sync_loop(d) -> None:
    while True:
        ok = False
        try:
            ok = not any("ошибка" in x for x in await sync_all(d))
        except Exception:
            log.exception("выгрузка Avito не удалась")
        await asyncio.sleep(SYNC_EVERY if ok else 600)   # Avito ответил 429/5xx — снова через 10 мин


# ---------- объявления по дням, названия, баланс ----------

ITEM_METRICS = ["impressions", "views", "contacts", "favorites", "allSpending"]
ITEMS_REFRESH = 3          # последние дни перезабираем каждые SYNC_EVERY
BALANCE_EVERY = 300


def _client(prefix: str) -> AvitoClient | None:
    cid, secret = env(f"{prefix}_CLIENT_ID"), env(f"{prefix}_CLIENT_SECRET")
    return AvitoClient(cid, secret) if cid and secret else None


async def items_day(d, shop: str, av: AvitoClient, me: int, day: date, pause: float = AVITO_PAUSE) -> int:
    """Статистика всех объявлений магазина за один день — в panel.avito_items_daily (только с ненулевыми цифрами)."""
    rows, offset = [], 0
    while True:
        r = await stats(shop, av, f"/stats/v2/accounts/{me}/items", {
            "dateFrom": day.isoformat(), "dateTo": day.isoformat(), "metrics": ITEM_METRICS, "grouping": "item",
            "limit": 1000, "offset": offset}, pause)
        res = (r.get("result") or r) if isinstance(r, dict) else {}
        for g in res.get("groupings", []):
            m = {x["slug"]: x.get("value") or 0 for x in g.get("metrics") or []}
            if any(m.values()):
                rows.append((shop, day, int(g["id"]), m.get("impressions"), m.get("views"), m.get("contacts"),
                             m.get("favorites"), m.get("allSpending")))
        offset += 1000
        if offset >= (res.get("dataTotalCount") or 0):
            break
    async with d.acquire() as con, con.transaction():
        await con.execute("DELETE FROM panel.avito_items_daily WHERE shop=$1 AND day=$2", shop, day)
        await con.executemany("INSERT INTO panel.avito_items_daily VALUES ($1,$2,$3,$4,$5,$6,$7,$8)", rows)
    return len(rows)


async def ads_list(d, shop: str, av: AvitoClient) -> int:
    """Названия, цены и статусы объявлений (core/v1/items, все статусы) — в panel.avito_ads."""
    n, page = 0, 1
    while page < 100:
        params = {"per_page": 100, "page": page, "status": "active,old,removed,blocked,rejected"}
        try:
            r = await av._req("GET", "/core/v1/items", params=params)
        except AvitoError:   # фильтр статусов не принят — хотя бы активные
            params.pop("status")
            r = await av._req("GET", "/core/v1/items", params=params)
        res = (r.get("resources") or []) if isinstance(r, dict) else []
        if not res:
            break
        await d.executemany(
            "INSERT INTO panel.avito_ads (item_id, shop, title, price, status, url) VALUES ($1,$2,$3,$4,$5,$6) "
            "ON CONFLICT (item_id) DO UPDATE SET shop=EXCLUDED.shop, title=EXCLUDED.title, price=EXCLUDED.price, "
            "status=EXCLUDED.status, url=EXCLUDED.url, updated_at=now()",
            [(int(x["id"]), shop, x.get("title"), x.get("price"), x.get("status"), x.get("url")) for x in res])
        n += len(res)
        page += 1
    return n


async def items_today(d, shop: str, av: AvitoClient, me: int) -> None:
    """Сегодняшний день объявлений и замер накопленного (panel.avito_intraday)."""
    day = datetime.now(MSK).date()
    await items_day(d, shop, av, me, day)
    if datetime.now(MSK).date() != day:        # пока ждали очередь Avito, наступила полночь
        return
    async with d.acquire() as con, con.transaction():
        await con.execute(
            "INSERT INTO panel.avito_intraday (shop, day, item_id, views, contacts, spend_kop) "
            "SELECT i.shop, i.day, i.item_id, coalesce(i.views, 0), coalesce(i.contacts, 0), coalesce(i.spend_kop, 0) "
            "FROM panel.avito_items_daily i LEFT JOIN LATERAL (SELECT views, contacts, spend_kop FROM panel.avito_intraday p "
            "WHERE p.shop=i.shop AND p.day=i.day AND p.item_id=i.item_id ORDER BY p.at DESC LIMIT 1) p ON true "
            "WHERE i.shop=$1 AND i.day=$2 AND (coalesce(i.views, 0), coalesce(i.contacts, 0), coalesce(i.spend_kop, 0)) "
            "IS DISTINCT FROM (coalesce(p.views, 0), coalesce(p.contacts, 0), coalesce(p.spend_kop, 0))", shop, day)
        await con.execute("INSERT INTO panel.avito_intraday_runs (shop) VALUES ($1) ON CONFLICT DO NOTHING", shop)


async def items_loop(d, shop: str, prefix: str) -> None:
    """Каждые TODAY_EVERY — сегодня; каждые SYNC_EVERY — последние ITEMS_REFRESH дней и названия; в остальное время — история назад до HISTORY_DAYS
    по одному дню (лимит Avito — запрос в минуту: год ≈ 6–7 ч в фоне)."""
    av = _client(prefix)
    if not av:
        return
    me, refreshed, measured = None, -1e9, -1e9
    while True:
        try:
            me = me or (await av.me())["id"]
            today = datetime.now(MSK).date()
            if time.monotonic() - refreshed > SYNC_EVERY:
                await items_today(d, shop, av, me)
                measured = time.monotonic()
                for k in range(1, ITEMS_REFRESH):
                    await items_day(d, shop, av, me, today - timedelta(days=k))
                refreshed = time.monotonic()
                try:
                    log.info("Avito %s: объявлений %s", shop, await ads_list(d, shop, av))
                except AvitoError as e:
                    log.warning("Avito %s: список объявлений — %s", shop, e)
                continue
            if time.monotonic() - measured > TODAY_EVERY:
                await items_today(d, shop, av, me)
                measured = time.monotonic()
                continue
            oldest = await d.fetchval("SELECT value FROM panel.state WHERE key=$1", f"items_from:{shop}")
            nxt = date.fromisoformat(oldest) - timedelta(days=1) if oldest else today - timedelta(days=ITEMS_REFRESH)
            if nxt >= today - timedelta(days=HISTORY_DAYS):
                n = await items_day(d, shop, av, me, nxt)
                await d.execute("INSERT INTO panel.state (key, value) VALUES ($1,$2) ON CONFLICT (key) "
                                "DO UPDATE SET value=EXCLUDED.value, at=now()", f"items_from:{shop}", nxt.isoformat())
                if nxt.day == 1:
                    log.info("Avito %s: объявления загружены с %s (%s за день)", shop, nxt, n)
                continue
            await asyncio.sleep(120)
        except AvitoError as e:
            log.warning("Avito %s, объявления: %s", shop, e)
            await asyncio.sleep(300)
        except Exception:
            log.exception("Avito %s: объявления не загрузились", shop)
            await asyncio.sleep(600)


CPA_DIV = 100   # balanceInfo — в копейках


async def cpa_balance(av: AvitoClient) -> float | None:
    """Рекламный счёт Avito, ₽: POST /cpa/v2/balanceInfo → result.balance. 02.12: за день реклама списала 244 ₽,
    а кошелёк /core/v1/…/balance/ (real) не изменился — расход по часам считается по этому счёту."""
    try:
        r = await av._req("POST", "/cpa/v2/balanceInfo", json={})
        bal = ((r.get("result") or r) if isinstance(r, dict) else {}).get("balance")
        return bal / CPA_DIV if bal is not None else None
    except AvitoError as e:
        log.warning("Avito: рекламный счёт — %s", e)
        return None


async def balance_loop(d) -> None:
    clients = [(shop, _client(prefix)) for shop, _, _, prefix in SHOPS]
    ids: dict[str, int] = {}
    while True:
        for shop, av in clients:
            if not av:
                continue
            try:
                ids[shop] = ids.get(shop) or (await av.me())["id"]
                r = await av._req("GET", f"/core/v1/accounts/{ids[shop]}/balance/")
                await d.execute("INSERT INTO panel.avito_balance (shop, real, cpa) VALUES ($1,$2,$3)",
                                shop, r.get("real") or 0, await cpa_balance(av))
            except Exception as e:
                log.warning("Avito %s: баланс — %s", shop, e)
        await asyncio.sleep(BALANCE_EVERY)


def spend_by_hour(points: list[tuple[datetime, float]]) -> tuple[dict[int, float], dict[int, float]]:
    """Замеры баланса по порядку → расход и пополнения по часам МСК: падение баланса — расход, рост — пополнение."""
    spend: dict[int, float] = {}
    topup: dict[int, float] = {}
    for (t0, b0), (t1, b1) in zip(points, points[1:]):
        h = t1.astimezone(MSK).hour
        if b1 < b0:
            spend[h] = spend.get(h, 0) + (b0 - b1)
        elif b1 > b0:
            topup[h] = topup.get(h, 0) + (b1 - b0)
    return spend, topup


# ---------- дашборд ----------

def bucket_of(day: date, unit: str) -> date:
    if unit == "week":
        return day - timedelta(days=day.weekday())
    if unit == "month":
        return day.replace(day=1)
    return day


def unit_for(days: int) -> str:
    return "day" if days <= 62 else "week" if days <= 190 else "month"


def period(start: str | None, end: str | None) -> tuple[date, date]:
    today = datetime.now(MSK).date()
    try:
        b = date.fromisoformat(end) if end else today
        a = date.fromisoformat(start) if start else b - timedelta(days=29)
    except ValueError:
        raise HTTPException(400, "даты — ГГГГ-ММ-ДД")
    if a > b or (b - a).days > 800:
        raise HTTPException(400, "неверный период")
    return a, b


async def shares(d, a: date, b: date) -> dict[date, dict[str, float]]:
    """Доля магазина в продажах (штуках) за каждый календарный месяц периода — по ней делятся общие расходы."""
    rows = await d.fetch("SELECT date_trunc('month', day)::date AS m, shop, count(*) AS n FROM panel.sales "
                         "WHERE day >= date_trunc('month', $1::date) AND day < date_trunc('month', $2::date) + interval '1 month' "
                         "GROUP BY 1, 2", a, b)
    out: dict[date, dict[str, float]] = {}
    for r in rows:
        out.setdefault(r["m"], {})[r["shop"]] = r["n"]
    return out


def share_of(sh: dict, day: date, shop: str) -> float:
    m = sh.get(day.replace(day=1)) or {}
    total = sum(m.values())
    return m.get(shop, 0) / total if total else 1 / len(SHOPS)   # продаж в месяце не было — поровну


def split(rows, sh: dict, shop: str | None) -> list[dict]:
    """Общие строки (склад учёток, общие свои расходы) — на магазины по доле продаж в месяце; фильтр магазина."""
    out = []
    for r in rows:
        r = dict(r)
        if r["shop"] != "Общие":
            if not shop or r["shop"] == shop:
                out.append(r)
            continue
        for name in [shop] if shop else [x[0] for x in SHOPS]:
            k = share_of(sh, r["day"], name)
            if k:
                out.append(r | {"shop": name, "amt": float(r["amt"] or 0) * k, "share": k}
                           | {x: r[x] * k for x in ("n", "unpriced") if x in r})
    return out


def live_rows(day: date, spend, live: dict) -> tuple[list, list]:
    """День по замерам объявлений (раз в полчаса; общая статистика Avito — раз в 3 ч): просмотры с контактами и расход.
    Виды рекламы — в той же доле, что у Avito, сумма — по замеру; тариф магазина (rest) — за весь день."""
    traffic, out = [], []
    for s, items in live.items():
        traffic.append({"day": day, "shop": s, **{k: sum(x[k] for x in items.values()) for k in ("views", "contacts")}})
        total = sum(x["spend"] for x in items.values())
        rows = [dict(r) for r in spend if r["shop"] == s]
        base = sum(float(r["amt"]) for r in rows if r["kind"] != "rest")
        out += [r if r["kind"] == "rest" else r | {"amt": float(r["amt"]) * total / base} for r in rows if r["kind"] == "rest" or base]
        if total and not base:
            out.append({"day": day, "shop": s, "kind": "presence", "amt": total})
    return traffic, out


async def facts(d, a: date, b: date, shop: str | None, until: datetime | None = None, live: dict | None = None) -> dict:
    """Всё по дням за период: продажи, расходы Avito, свои расходы, закупка, налог, просмотры и контакты.
    Общие расходы (закупка учёток — склад один на оба магазина, свои расходы без магазина) делятся между магазинами
    по доле продаж в месяце (01.12, Леонид: строка «Общие» под итогом месяца не нужна). until — продажи и закупка до этой
    минуты, live — реклама одного дня по замерам {магазин: {объявление: …}} (срез «Сегодня»)."""
    sh = "($3::text IS NULL OR shop = $3)"
    cut = f"AND ($4::timestamptz IS NULL OR paid_at < $4) AND {NOT_OTHER}"
    sales = await d.fetch(f"SELECT day, shop, count(*) AS n, sum(revenue) AS rev, count(*) FILTER (WHERE estimated) AS est_n, "
                          f"count(*) FILTER (WHERE new_client) AS new_n, "
                          f"coalesce(sum(revenue) FILTER (WHERE estimated), 0) AS est FROM panel.sales "
                          f"WHERE day BETWEEN $1 AND $2 AND {sh} {cut} GROUP BY 1, 2", a, b, shop, until)
    spend = await d.fetch(f"SELECT day, shop, kind, sum(amount) AS amt FROM panel.avito_spend "
                          f"WHERE day BETWEEN $1 AND $2 AND {sh} GROUP BY 1, 2, 3", a, b, shop)
    own = await d.fetch("SELECT day, coalesce(shop, 'Общие') AS shop, category, "
                        "sum(CASE WHEN category = ANY($3::text[]) THEN -amount ELSE amount END) AS amt FROM panel.expenses "
                        "WHERE day BETWEEN $1 AND $2 GROUP BY 1, 2, 3", a, b, list(INCOME))
    traffic = await d.fetch(f"SELECT day, shop, sum(views) AS views, sum(contacts) AS contacts FROM panel.avito_daily "
                            f"WHERE day BETWEEN $1 AND $2 AND {sh} GROUP BY 1, 2", a, b, shop)
    tax = await d.fetch(f"SELECT day, shop, round(sum(revenue) * $5::numeric, 2) AS amt FROM panel.sales "
                        f"WHERE day BETWEEN $1 AND $2 AND {sh} {cut} AND pay = ANY($6::text[]) GROUP BY 1, 2",
                        a, b, shop, until, TAX_RATE, list(TAX_PAY))
    acq = await d.fetch(f"SELECT day, shop, round(sum(acq), 2) AS amt FROM panel.sales "
                        f"WHERE day BETWEEN $1 AND $2 AND {sh} {cut} AND acq > 0 GROUP BY 1, 2", a, b, shop, until)
    stock = await d.fetch(
        "SELECT day, 'Общие' AS shop, count(*) AS n, count(*) FILTER (WHERE price IS NULL) AS unpriced, "
        "coalesce(sum(price), 0) AS amt FROM panel.account_costs WHERE day BETWEEN $1 AND $2 "
        "AND ($3::timestamptz IS NULL OR at < $3) GROUP BY 1", a, b, until)
    game = await d.fetch(f"SELECT day, shop, count(*) AS n, sum(amount) AS rev, sum(cost) AS amt, "
                         f"count(*) FILTER (WHERE status = 'draft') AS draft FROM ({_games}) g "
                         f"WHERE day BETWEEN $1 AND $2 AND {sh} AND ($4::timestamptz IS NULL OR day < ($4 AT TIME ZONE "
                         f"'Europe/Moscow')::date) GROUP BY 1, 2", a, b, shop, until)
    personal = await d.fetch(f"SELECT s.day, s.shop, count(*) AS n, count(*) FILTER (WHERE pp.price IS NULL) AS unpriced, "
                             f"coalesce(sum(pp.price), 0) AS amt FROM panel.sales s "
                             f"LEFT JOIN panel.personal_prices pp ON pp.months = s.months "
                             f"WHERE s.product = 'personal' AND day BETWEEN $1 AND $2 AND {sh} {cut} GROUP BY 1, 2",
                             a, b, shop, until)
    sh_ = await shares(d, a, b)
    from services.panel import psdb
    if psdb.is_ps(d):   # PlayStation (psdb): закупка учётки — при первой продаже с неё
        full = split(await d.fetch(psdb.FULL, a, b, until), sh_, shop)
    else:
        term = _TERM.format(m="s.months")
        full = await d.fetch(f"SELECT s.day, s.shop, coalesce(sum(coalesce(s.months, t.term) * pp.price / 2 / t.term), 0) "
                             f"* {1 + PURCHASE_FEE} AS amt FROM panel.sales s CROSS JOIN LATERAL (SELECT {term} AS term) t "
                             f"LEFT JOIN panel.purchase_prices pp ON pp.months = t.term "
                             f"WHERE s.product = 'console' AND day BETWEEN $1 AND $2 AND {sh} {cut} GROUP BY 1, 2",
                             a, b, shop, until)
    if live is not None:
        traffic, spend = live_rows(a, spend, live)
    return {"sales": sales, "spend": spend, "own": split(own, sh_, shop), "traffic": traffic,
            "stock": split(stock, sh_, shop), "tax": tax, "acq": acq, "games": game, "personal": personal, "full": full}


# Подписки и игры раздельно (14.12, Макс: дашборд по играм и подпискам отдельно; решения Леонида 14.12): игры продают
# допродажей в чатах подписок, своих объявлений у них нет — реклама Avito, свои расходы (авитологи, подарочные игры),
# налог и эквайринг целиком на подписках; у игр — выручка, закупка и наценка (налог с игр не считаем, как и раньше).
LINES = {"subs": "Подписки", "games": "Игры"}
GAME_KEYS = ("games",)


def only(f: dict, line: str | None) -> dict:
    """Факты одной линии: subs — всё, кроме игр; games — только игры; пусто — всё как есть."""
    if line not in LINES:
        return f
    keep = (lambda k: k not in GAME_KEYS) if line == "subs" else (lambda k: k in GAME_KEYS)
    return {k: (v if keep(k) else []) for k, v in f.items()}


def totals(f: dict) -> dict:
    t = {"revenue": sum(float(r["rev"] or 0) for r in f["sales"]), "estimated": sum(float(r["est"]) for r in f["sales"]),
         "sales": sum(r["n"] for r in f["sales"]), "est_sales": sum(r["est_n"] for r in f["sales"]),
         "new_sales": sum(r.get("new_n", 0) or 0 for r in f["sales"]),
         "avito": sum(float(r["amt"]) for r in f["spend"]), "own": sum(float(r["amt"]) for r in f["own"]),
         "stock": sum(float(r["amt"]) for r in f.get("stock", [])), "accounts": sum(r["n"] for r in f.get("stock", [])),
         "unpriced": sum(r["unpriced"] for r in f.get("stock", [])),
         "tax": sum(float(r["amt"] or 0) for r in f.get("tax", [])),
         "acq": sum(float(r["amt"] or 0) for r in f.get("acq", [])),
         "views": sum(r["views"] or 0 for r in f["traffic"]), "contacts": sum(r["contacts"] or 0 for r in f["traffic"])}
    g = f.get("games", [])
    t["games_n"], t["games_rev"] = sum(r["n"] for r in g), sum(float(r["rev"] or 0) for r in g)
    t["games"], t["games_draft"] = sum(float(r["amt"] or 0) for r in g), sum(r["draft"] for r in g)
    t["revenue"] += t["games_rev"]
    t["sales"] += t["games_n"]
    t["personal"] = sum(float(r["amt"] or 0) for r in f.get("personal", []))
    t["personal_n"] = sum(r["n"] for r in f.get("personal", []))
    t["personal_unpriced"] = sum(r["unpriced"] for r in f.get("personal", []))
    t["full"] = sum(float(r["amt"] or 0) for r in f.get("full", []))
    base = t["avito"] + t["tax"] + t["acq"] + t["own"] + t["games"] + t["personal"]
    t["expenses"] = base + t["stock"]          # «Деньги»: учётки — в день активации
    t["profit"] = t["revenue"] - t["expenses"]
    t["net"] = t["revenue"] - base - t["full"]   # чистая прибыль: учётки — сразу на весь проданный срок
    t["net_margin"] = t["net"] / t["revenue"] if t["revenue"] else None
    t["avg_check"] = t["revenue"] / t["sales"] if t["sales"] else None
    t["cost_per_sale"] = t["avito"] / t["sales"] if t["sales"] else None
    t["conversion"] = t["sales"] / t["contacts"] if t["contacts"] else None
    t["new_cost"] = t["avito"] / t["new_sales"] if t["new_sales"] else None
    t["margin"] = t["profit"] / t["revenue"] if t["revenue"] else None
    return t


def series(f: dict, a: date, b: date, unit: str) -> list[dict]:
    out: dict[date, dict] = {}
    day = a
    while day <= b:
        out.setdefault(bucket_of(day, unit), {"revenue": {}, "sales": 0, "avito": 0.0, "stock": 0.0, "tax": 0.0, "acq": 0.0, "own": 0.0,
                                                 "games": 0.0, "personal": 0.0, "views": 0, "contacts": 0})
        day += timedelta(days=1)
    for r in f["sales"]:
        x = out[bucket_of(r["day"], unit)]
        x["revenue"][r["shop"]] = x["revenue"].get(r["shop"], 0) + float(r["rev"] or 0)
        x["sales"] += r["n"]
    for r in f.get("games", []):
        x = out[bucket_of(r["day"], unit)]
        x["revenue"][r["shop"]] = x["revenue"].get(r["shop"], 0) + float(r["rev"] or 0)
        x["sales"] += r["n"]
        x["games"] += float(r["amt"] or 0)
    for r in f.get("personal", []):
        out[bucket_of(r["day"], unit)]["personal"] += float(r["amt"] or 0)
    for r in f["spend"]:
        out[bucket_of(r["day"], unit)]["avito"] += float(r["amt"])
    for r in f["own"]:
        out[bucket_of(r["day"], unit)]["own"] += float(r["amt"])
    for r in f.get("stock", []):
        out[bucket_of(r["day"], unit)]["stock"] += float(r["amt"])
    for r in f.get("tax", []):
        out[bucket_of(r["day"], unit)]["tax"] += float(r["amt"] or 0)
    for r in f.get("acq", []):
        out[bucket_of(r["day"], unit)]["acq"] += float(r["amt"] or 0)
    for r in f["traffic"]:
        x = out[bucket_of(r["day"], unit)]
        x["views"] += r["views"] or 0
        x["contacts"] += r["contacts"] or 0
    return [{"t": k.isoformat(), **v, "profit": sum(v["revenue"].values())
             - v["avito"] - v["stock"] - v["tax"] - v["acq"] - v["own"] - v["games"] - v["personal"]}
            for k, v in sorted(out.items())]


def _node(key: str, label: str, children: list | None = None, amount: float | None = None) -> dict:
    children = sorted((c for c in children or [] if c["amount"]), key=lambda c: -c["amount"])
    return {"key": key, "label": label, "amount": amount if amount is not None else sum(c["amount"] for c in children),
            "children": children}


def _group(rows, *keys) -> dict:
    out: dict = {}
    for r in rows:
        k = tuple(r[x] for x in keys)
        out[k] = out.get(k, 0.0) + float(r["amt"] or 0)
    return out


def spend_tree(f: dict, terms: list) -> list[dict]:
    """Расходы деревом: статья → вид / срок / категория → магазин. У каждого узла — сумма его детей."""
    avito = _group(f["spend"], "kind", "shop")
    tree = [
        _node("avito", "Реклама на Avito", [_node(f"avito/{k}", KINDS.get(k, k), [
            _node(f"avito/{k}/{sh}", sh, amount=v) for (k2, sh), v in avito.items() if k2 == k])
            for k in sorted({k for k, _ in avito})]),
        _node("stock", STOCK, [_node(f"stock/{t['months']}", t.get("label") or f"учётки на {t['months']} мес — {round(t['n'])} шт"
                                     + (f", без цены {round(t['unpriced'])}" if t["unpriced"] else ""), amount=float(t["amt"]))
                               for t in terms]),
        _node("games", GAMES, [_node(f"games/{sh}", sh, amount=v) for (sh,), v in _group(f.get("games", []), "shop").items()]),
        _node("personal", PERSONAL, [_node(f"personal/{sh}", sh, amount=v)
                                     for (sh,), v in _group(f.get("personal", []), "shop").items()]),
        _node("tax", TAX, [_node(f"tax/{sh}", sh, amount=v) for (sh,), v in _group(f["tax"], "shop").items()]),
        _node("acq", ACQ, [_node(f"acq/{sh}", sh, amount=v) for (sh,), v in _group(f.get("acq", []), "shop").items()]),
    ]
    own = _group(f["own"], "category", "shop")
    tree.append(_node("own", "Прочие расходы", [_node(f"own/{c}", c, [
        _node(f"own/{c}/{sh}", sh, amount=v) for (c2, sh), v in own.items() if c2 == c])
        for c in sorted({c for c, _ in own})]))
    return [n for n in tree if n["amount"]]


def with_prev(tree: list[dict], prev: list[dict]) -> list[dict]:
    """К каждому узлу — сумма того же узла за прошлый период (по ключу пути)."""
    flat: dict[str, float] = {}

    def walk(nodes):
        for n in nodes:
            flat[n["key"]] = n["amount"]
            walk(n["children"])

    def put(nodes):
        for n in nodes:
            n["prev"] = flat.get(n["key"], 0.0)
            put(n["children"])
    walk(prev)
    put(tree)
    return tree


async def stock_terms(d, a: date, b: date, f: dict, until: datetime | None = None) -> list:
    """Закупка по срокам; при фильтре магазина — в той же доле, что закупка магазина в итогах (f). PS — по видам закупки."""
    from services.panel import psdb
    if psdb.is_ps(d):
        return await psdb.stock_terms(d, a, b, f, until)
    rows = await d.fetch("SELECT months, count(*) AS n, count(*) FILTER (WHERE price IS NULL) AS unpriced, "
                         "coalesce(sum(price), 0) AS amt FROM panel.account_costs WHERE day BETWEEN $1 AND $2 "
                         "AND ($3::timestamptz IS NULL OR at < $3) GROUP BY 1 ORDER BY 1", a, b, until)
    raw = sum(float(r["amt"]) for r in rows)
    k = sum(float(r["amt"]) for r in f["stock"]) / raw if raw else 1
    return [dict(r) | {"amt": float(r["amt"]) * k, "n": r["n"] * k, "unpriced": r["unpriced"] * k} for r in rows]


TOP_KEYS = ("item_id", "shop", "title", "status", "views", "contacts", "spend", "sales", "new_sales", "revenue", "profit",
            "sale_cost", "conversion", "avg_bid", "breakeven_bid", "bid", "bid_mode")


async def top_items(d, a: date, b: date, pa: date, pb: date, shop: str | None, best: int = 10, worst: int = 5,
                    until: datetime | None = None, live: dict | None = None) -> list[dict]:
    """Объявления по прибыли (выручка − закупка мест − налог − эквайринг − реклама объявления) — 02.12, Леонид: «одна выручка не
    показатель»: best самых прибыльных и worst самых убыточных (group 'best' / 'worst'), у каждого — прибыль, продажи
    и реклама на продажу за прошлый период той же длины."""
    from services.panel import ads   # ads импортирует analytics
    cur = [x for x in await ads.item_rows(d, a, b, shop) if x["item_id"] and (x.get("sales") or x.get("spend"))]
    cur.sort(key=lambda x: -x["profit"])
    prev = {x["item_id"]: x for x in await ads.item_rows(d, pa, pb, shop, until, live)}
    top = [x for x in cur if x["profit"] > 0][:best]
    low = [x for x in reversed(cur) if x["profit"] < 0][:worst]
    out = []
    for group, rows in (("best", top), ("worst", low)):
        for x in rows:
            p = prev.get(x["item_id"]) or {}
            out.append({k: x.get(k) for k in TOP_KEYS} | {"group": group, "prev_profit": p.get("profit"),
                                                          "prev_sales": p.get("sales"), "prev_sale_cost": p.get("sale_cost")})
    return out


@router.get("/dash")
async def dash(start: str | None = None, end: str | None = None, shop: str = "", u=Depends(user), d=Depends(db),
               line: str = ""):   # line — в конце: mirror.py зовёт dash(a, b, shop, None, d) по порядку
    a, b = period(start, end)
    shop = shop if shop in {s[0] for s in SHOPS} else None
    from services.panel import psdb
    plat = psdb.is_ps(d)                   # PlayStation: те же плитки на данных PS, игр у PS нет
    line = line if line in LINES and not plat else ""
    games_only = line == "games"   # у игр нет объявлений, оплат по способу, сроков и долга — эти блоки не считаем
    span = (b - a).days + 1
    pa, pb = a - timedelta(days=span), a - timedelta(days=1)   # прошлый период той же длины — сразу перед выбранным
    from services.panel import ads, bids, replacements   # импортируют analytics
    # срез «Сегодня» (03.12): день ещё идёт — сравниваем со вчера к этому же времени; замеров рекламы за вчера к этому
    # часу нет — со вчера целиком (full_day: страница не красит и не считает проценты у сумм)
    now, until, live, plive, today = datetime.now(MSK), None, None, None, None
    if a == b == now.date():
        pair, as_of, full_day = await ads.today_pair(d, [shop] if shop else [s[0] for s in SHOPS], a)
        live, plive = ({s: x[i] for s, x in pair.items()} for i in (0, 1))
        until = None if full_day else now - timedelta(days=1)
        today = {"now": now, "as_of": as_of, "full_day": full_day}
    f, prev = await facts(d, a, b, shop, None, live), await facts(d, pa, pb, shop, until, plive)
    split_now = {k: totals(only(f, k)) for k in LINES}            # для «Всё»: сколько дали подписки и игры
    split_prev = {k: totals(only(prev, k)) for k in LINES}
    f, prev = only(f, line), only(prev, line)
    unit = unit_for(span)
    sh = "($3::text IS NULL OR shop = $3)"
    by_pay = [] if games_only else await d.fetch(
        f"SELECT pay, count(*) AS n, sum(revenue) AS revenue FROM panel.sales "
        f"WHERE day BETWEEN $1 AND $2 AND {sh} AND {NOT_OTHER} GROUP BY 1 ORDER BY 3 DESC NULLS LAST", a, b, shop)
    term = psdb.TERM if plat else ("CASE product WHEN 'pc' THEN 'ПК' WHEN 'personal' THEN 'Личный' ELSE 'Консоль' END || ' · ' || "
                                   "coalesce(months::text || ' мес', 'срок ?')")
    by_term = [] if games_only else await d.fetch(
        f"SELECT {term} AS label, count(*) AS n, sum(revenue) AS revenue FROM panel.sales "
        f"WHERE day BETWEEN $1 AND $2 AND {sh} AND {NOT_OTHER} GROUP BY 1 ORDER BY 3 DESC NULLS LAST LIMIT 12", a, b, shop)
    tree = with_prev(spend_tree(f, await stock_terms(d, a, b, f)), spend_tree(prev, await stock_terms(d, pa, pb, prev, until)))
    months: dict[tuple, dict] = {}
    for key, rows in (("revenue", f["sales"]), ("avito", f["spend"]), ("own", f["own"]), ("stock", f["stock"]),
                      ("tax", f["tax"]), ("acq", f["acq"]), ("games", f["games"]), ("personal", f["personal"])):
        for r in rows:
            m = months.setdefault((r["day"].replace(day=1), r["shop"]),
                                  {"revenue": 0.0, "avito": 0.0, "stock": 0.0, "tax": 0.0, "acq": 0.0, "own": 0.0,
                                   "games": 0.0, "personal": 0.0, "sales": 0})
            m[key] += float((r["rev"] if key == "revenue" else r["amt"]) or 0)
            if key == "games":   # игра — и выручка, и продажа
                m["revenue"] += float(r["rev"] or 0)
            if key in ("revenue", "games"):
                m["sales"] += r["n"]
    state = await d.fetchrow("SELECT value, at FROM panel.state WHERE key='avito_sync'")
    t, tp = totals(f), totals(prev)
    for x, s, e, *day in (() if games_only else ((t, a, b, None, live), (tp, pa, pb, until, plive))):
        x["ads"] = await bids.ads_working(d, s, e, shop, day[1])
        x["profit_per_ad"] = x["profit"] / x["ads"] if x["ads"] else None
        x.update(await bids.bid_totals(d, s, e, shop, until=day[0], live=day[1]))
    return {
        "start": a.isoformat(), "end": b.isoformat(), "prev_start": pa.isoformat(), "prev_end": pb.isoformat(),
        "unit": unit, "shops": [s[0] for s in SHOPS], "today": today, "line": line, "lines": {} if plat else LINES,
        "split": None if line or plat else {k: {"now": split_now[k], "prev": split_prev[k]} for k in LINES},
        "totals": t, "prev": tp, "series": series(f, a, b, unit),
        "top_ads": {} if games_only else await bids.top_ads(d, a, b, pa, pb, shop, until, plive),
        "by_pay": [dict(r) for r in by_pay], "by_term": [dict(r) for r in by_term],
        "top_items": [] if games_only else await top_items(d, a, b, pa, pb, shop, until=until, live=plive),
        "spend_tree": tree,
        "debt": None if games_only else await (psdb.debt_now(d) if plat else replacements.debt_now(d)),
        "debt_period": None if games_only else await (psdb.debt_period if plat else debt.for_period)(d, a, b),
        "debt_prev": None if games_only else await (psdb.debt_period if plat else debt.for_period)(d, pa, pb),
        "months": [{"month": k[0].isoformat(), "shop": k[1], **v,
                    "profit": v["revenue"] - v["avito"] - v["stock"] - v["tax"] - v["acq"] - v["own"] - v["games"]
                    - v["personal"]}
                   for k, v in sorted(months.items(), key=lambda kv: (kv[0][0], kv[0][1]), reverse=True)],
        "sync": state and {"note": state["value"], "at": state["at"]},
    }


# ---------- свои расходы ----------

class Expense(BaseModel):
    day: str
    shop: str | None = None
    category: str
    amount: float
    note: str | None = None


@router.get("/expenses")
async def expenses(start: str | None = None, end: str | None = None, u=Depends(user), d=Depends(db)):
    a, b = period(start, end)
    rows = await d.fetch("SELECT id, day, shop, category, amount, note, created_by FROM panel.expenses "
                         "WHERE day BETWEEN $1 AND $2 ORDER BY day DESC, id DESC", a, b)
    avito = await d.fetch("SELECT date_trunc('month', day)::date AS month, shop, kind, sum(amount) AS amount "
                          "FROM panel.avito_spend WHERE day BETWEEN $1 AND $2 GROUP BY 1, 2, 3 ORDER BY 1 DESC, 2, 3", a, b)
    stock = await d.fetch("SELECT date_trunc('month', day)::date AS month, months, count(*) AS n, "
                          "coalesce(sum(price), 0) AS amount, count(*) FILTER (WHERE price IS NULL) AS unpriced "
                          "FROM panel.account_costs WHERE day BETWEEN $1 AND $2 GROUP BY 1, 2 ORDER BY 1 DESC, 2", a, b)
    prices = await d.fetch("SELECT months, price, note FROM panel.purchase_prices ORDER BY months")
    personal = await d.fetch("SELECT months, price, note FROM panel.personal_prices ORDER BY months")
    game = await d.fetch(f"SELECT day, shop, count(*) AS n, sum(amount) AS amount, sum(cost) AS cost, "
                         f"count(*) FILTER (WHERE status = 'draft') AS draft FROM ({_games}) g "
                         f"WHERE day BETWEEN $1 AND $2 GROUP BY 1, 2 ORDER BY 1 DESC, 2", a, b)
    from services.panel import psdb
    ps_ = None
    if psdb.is_ps(d):   # PlayStation: закупка — по видам (учётка, PS Plus, EA Play…), прайс — поставщика в USDT
        from services.panel import ps as pps
        from shared import ps as sps
        stock = await psdb.stock_months(d, a, b)
        w = await pps.wallet_now(d)
        ps_ = {"supplier": await pps.setting(d, "supplier", sps.DEFAULT_SUPPLIER),
               "wallet": {"usdt": w.usdt, "rate": w.rate, "rub": sps.money(w.rub)}}
    return {"rows": [dict(r) for r in rows], "avito": [dict(r) | {"kind": KINDS.get(r["kind"], r["kind"])} for r in avito],
            "ps": ps_, "stock": [dict(r) for r in stock], "prices": [dict(r) for r in prices],
            "personal_prices": [dict(r) for r in personal], "games": [dict(r) for r in game],
            "categories": CATEGORIES, "income": list(INCOME), "shops": [s[0] for s in SHOPS]}


class Price(BaseModel):
    months: int
    price: float
    note: str | None = None


class Prices(BaseModel):
    items: list[Price]


@router.put("/purchase-prices")
async def set_prices(body: Prices, u=Depends(user), d=Depends(db)):
    """Закупочный прайс целиком: срок, которого нет в списке, — без цены."""
    return await save_prices(d, "panel.purchase_prices", body)


@router.put("/personal-prices")
async def set_personal_prices(body: Prices, u=Depends(user), d=Depends(db)):
    """Прайс поставщика личных аккаунтов целиком (06.12)."""
    return await save_prices(d, "panel.personal_prices", body)


async def save_prices(d, table: str, body: Prices) -> dict:
    from services.panel import psdb
    if psdb.is_ps(d):   # прайс учёток Xbox из раздела PS не правим — у PS свой прайс поставщика
        raise HTTPException(409, "У PlayStation свой прайс поставщика — в «Расходах» PS")
    seen = set()
    for x in body.items:
        if not 1 <= x.months <= 36 or x.months in seen or not 0 <= x.price < 1_000_000:
            raise HTTPException(400, f"проверьте строку {x.months} мес")
        seen.add(x.months)
    assert table in ("panel.purchase_prices", "panel.personal_prices")
    async with d.acquire() as con, con.transaction():
        await con.execute(f"DELETE FROM {table}")
        await con.executemany(f"INSERT INTO {table} (months, price, note) VALUES ($1,$2,$3)",
                              [(x.months, round(x.price, 2), (x.note or "").strip()[:80] or None) for x in body.items])
    return {"ok": True}


@router.post("/expenses")
async def add_expense(body: Expense, u=Depends(user), d=Depends(db)):
    try:
        day = date.fromisoformat(body.day)
    except ValueError:
        raise HTTPException(400, "дата — ГГГГ-ММ-ДД")
    category = (body.category or "").strip()[:80]
    if not category:
        raise HTTPException(400, "укажите статью расхода")
    if not 0 < body.amount < 100_000_000:
        raise HTTPException(400, "сумма больше нуля")
    if body.shop and body.shop not in {s[0] for s in SHOPS}:
        raise HTTPException(400, "нет такого магазина")
    return dict(await d.fetchrow(
        "INSERT INTO panel.expenses (day, shop, category, amount, note, created_by) VALUES ($1,$2,$3,$4,$5,$6) "
        "RETURNING id, day, shop, category, amount, note, created_by",
        day, body.shop or None, category, round(body.amount, 2), (body.note or "").strip()[:300] or None, u["login"]))


@router.delete("/expenses/{eid}")
async def del_expense(eid: int, u=Depends(user), d=Depends(db)):
    if await d.execute("DELETE FROM panel.expenses WHERE id=$1", eid) == "DELETE 0":
        raise HTTPException(404, "нет такого расхода")
    return {"ok": True}
