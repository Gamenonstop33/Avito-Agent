"""Кабинет «PlayStation» (23.12, Леонид: «подготовь пока доп кабинет для пс, таблицу в бд, правила и прочее»): прайс,
кошелёк USDT, учётки PS с местами, резервными кодами и периодами подписок, закупки, заказы, выдача и замены, итоги.
Правила учёта — shared/ps.py. С 24.12 продаёт и бот (заказ, оплата, выдача — shared/ps_sale.py). В кабинете «Учётки»
PS — таблица, как у Xbox (/sheet): ручную продажу и замену Макс вписывает сам; заказы и прайс на экране не показываем."""
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from services.panel.analytics import SHOPS
from services.panel.deps import db, user
from shared import ps, ps_sale, replace

router = APIRouter(prefix="/api/ps")
MSK = timezone(timedelta(hours=3))
SCHEMA = ps.SCHEMA
_MSK = "AT TIME ZONE 'Europe/Moscow'"
NS = {shop: crm.replace("crm", "") for shop, crm, _, _ in SHOPS}     # GameNonStop — '', PREMIUM MARKET — '2'
# объявления PlayStation — по названию (как bidder_market._subscription отсекает их от Xbox)
PS_TITLE = r"(playstation|play\s*station|\mps\s*[45]\M|ps\s*plus|плейст[еэ]йш)"
KIND_NAME = {"account": "учётка", "plus": "PS Plus", "ea": "EA Play", "upgrade": "повышение тарифа", "fee": "комиссия",
             "other": "прочее"}


def today() -> date:
    return datetime.now(MSK).date()


def dec(x) -> Decimal | None:
    return None if x is None else Decimal(str(x))


async def setting(d, key: str, default):
    v = await d.fetchval("SELECT value FROM ps.settings WHERE key=$1", key)
    return json.loads(v) if isinstance(v, str) else (v if v is not None else default)


async def log(con, who: str, what: str, ref, detail: dict | None = None) -> None:
    await con.execute("INSERT INTO ps.log (who, what, ref, detail) VALUES ($1,$2,$3,$4::jsonb)", who, what, str(ref),
                      json.dumps(detail or {}, ensure_ascii=False, default=str))


async def rate_now(d) -> Decimal:
    """Курс USDT из «Расходов» PS (настройка rate); не задан — ps.DEFAULT_RATE."""
    v = await setting(d, "rate", None)
    return Decimal(str(v)) if v else ps.DEFAULT_RATE


async def wallet_now(d) -> ps.Wallet:   # старый кошелёк (до 24.12): пополнения больше не вносят, курс — rate_now
    ev = [(r["at"], "topup", r["usdt"], r["rub"]) for r in await d.fetch("SELECT at, usdt, rub FROM ps.topups")]
    ev += [(r["paid_at"], "spend", r["usdt"], None)
           for r in await d.fetch("SELECT paid_at, usdt FROM ps.purchases WHERE usdt IS NOT NULL")]
    return ps.wallet(ev)


async def current_prices(d) -> list[dict]:
    rows = await d.fetch(
        "SELECT s.*, p.id AS price_id, p.price_rub, p.valid_from FROM ps.skus s LEFT JOIN LATERAL ("
        "  SELECT id, price_rub, valid_from FROM ps.prices WHERE sku = s.sku AND valid_from <= now() "
        "  ORDER BY valid_from DESC, id DESC LIMIT 1) p ON true ORDER BY s.sort, s.sku")
    return [dict(r, title=ps.title(r["console"], r["tariff"], r["ea"], r["months"])) for r in rows]


async def places_for(con) -> list[ps.Place]:
    """Места действующих учёток с периодами подписок и числом продаж — для подбора (shared/ps_sale.py, общее с ботом)."""
    return await ps_sale.places(con)


# ---------- обзор ----------

@router.get("")
async def overview(u=Depends(user), d=Depends(db)):
    t = today()
    rate = await rate_now(d)
    prices = await current_prices(d)
    accounts = [dict(r) for r in await d.fetch(
        "SELECT a.id, a.region, a.supplier, a.login, a.status, a.created_at, a.note, a.totp IS NOT NULL AS has_2fa, "
        "  (SELECT count(*) FROM ps.codes c WHERE c.account_id = a.id AND c.used_at IS NULL) AS codes_left, "
        "  (SELECT coalesce(sum(rub), 0) FROM ps.purchases p WHERE p.account_id = a.id) AS cost, "
        "  (SELECT coalesce(sum(i.extra_cost), 0) FROM ps.issues i WHERE i.account_id = a.id) AS extra "
        "FROM ps.accounts a ORDER BY a.status, a.id DESC LIMIT 500")]
    by_acc = {a["id"]: a for a in accounts}
    for a in accounts:
        a.update(places=[], cycles=[], revenue=Decimal(0), sold=0)
    for c in await d.fetch("SELECT * FROM ps.cycles ORDER BY starts_on"):
        if c["account_id"] in by_acc:
            by_acc[c["account_id"]]["cycles"].append(dict(c))
    for p in await d.fetch(
            "SELECT p.*, i.id AS issue_id, i.order_id, i.until, i.kind AS issue_kind, o.client, o.shop, o.chat_id "
            "FROM ps.places p LEFT JOIN ps.issues i ON i.account_id = p.account_id AND i.n = p.n AND i.ended_at IS NULL "
            "LEFT JOIN ps.orders o ON o.id = i.order_id ORDER BY p.account_id, p.n"):
        if p["account_id"] in by_acc:
            by_acc[p["account_id"]]["places"].append(dict(p))
    for r in await d.fetch(
            "SELECT account_id, count(*) FILTER (WHERE kind = 'first') AS sold FROM ps.issues GROUP BY account_id"):
        if r["account_id"] in by_acc:
            by_acc[r["account_id"]].update(sold=r["sold"])
    money_by_acc = await account_money(d)
    for a in accounts:
        m = money_by_acc.get(a["id"], {})
        a["revenue"] = m.get("revenue", Decimal(0))
        a["result"] = a["revenue"] - Decimal(str(a["cost"])) - Decimal(str(a["extra"]))
        plus = [c for c in a["cycles"] if c["component"] == "plus"]
        ea = [c for c in a["cycles"] if c["component"] == "ea"]
        a["tariff"] = plus[-1]["tariff"] if plus else None
        a["plus_until"] = ps.covered_until(a["cycles"], "plus", "essential", t)
        a["ea_until"] = ps.covered_until(a["cycles"], "ea", None, t) if ea else None
        a["free"] = sum(1 for p in a["places"] if not p["issue_id"])
        a["expired"] = a["plus_until"] is None
    orders = [dict(r) for r in await d.fetch(
        "SELECT o.*, s.console, s.tariff, s.ea, i.account_id, i.n, i.kind AS issue_kind, i.issued_at AS place_at "
        "FROM ps.orders o JOIN ps.skus s ON s.sku = o.sku "
        "LEFT JOIN LATERAL (SELECT * FROM ps.issues x WHERE x.order_id = o.id ORDER BY x.issued_at DESC LIMIT 1) i ON true "
        "ORDER BY o.id DESC LIMIT 300")]
    # нехватка срока у выданных: компонент кончается раньше обещанного (ТЗ стр. 3) — задача на продление
    renew = []
    for o in orders:
        if o["status"] in ("issued", "part_refunded") and o["account_id"] in by_acc and o["until"]:
            df = ps.deficit(o["until"], by_acc[o["account_id"]]["cycles"], o["tariff"], o["ea"], t)
            o["deficit"] = df
            if any(df.values()):
                renew.append({"order_id": o["id"], "account_id": o["account_id"], "client": o["client"], **df})
    free = {}
    for a in accounts:
        if a["status"] == "active" and not a["expired"]:
            for p in a["places"]:
                if not p["issue_id"]:
                    k = f"{p['console']}:{a['tariff']}{'+ea' if a['ea_until'] else ''}"
                    free[k] = free.get(k, 0) + 1
    return {
        "today": t, "shops": [s for s, *_ in SHOPS], "prices": prices,
        "rate": rate,
        "accounts": accounts, "orders": orders, "renew": renew, "free": free,
        "queue": [o for o in orders if o["status"] == "paid"],
        "settings": {"supplier": await setting(d, "supplier", ps.DEFAULT_SUPPLIER)},
        "templates": {r["code"]: r["text"] for r in await d.fetch("SELECT code, text FROM ps.templates")},
        "kinds": KIND_NAME,
    }


async def account_money(d) -> dict:
    """Выручка по учётке: оплаты минус возвраты по заказам, у которых первичная выдача — с этой учётки."""
    out = {}
    for r in await d.fetch(
            "SELECT i.account_id, coalesce(sum(CASE WHEN p.kind = 'in' THEN p.amount ELSE -p.amount END), 0) AS revenue "
            "FROM ps.issues i JOIN ps.payments p ON p.order_id = i.order_id WHERE i.kind = 'first' GROUP BY i.account_id"):
        out[r["account_id"]] = {"revenue": r["revenue"]}
    return out


# ---------- прайс ----------

class PriceIn(BaseModel):
    sku: str
    price_rub: float = Field(gt=0)
    note: str | None = None


@router.post("/prices")
async def set_price(body: PriceIn, u=Depends(user), d=Depends(db)):
    """Новая цена — новой строкой: проведённые заказы не меняются (ТЗ стр. 1)."""
    if not await d.fetchval("SELECT 1 FROM ps.skus WHERE sku=$1", body.sku):
        raise HTTPException(404, "нет такой позиции")
    async with d.acquire() as con, con.transaction():
        pid = await con.fetchval("INSERT INTO ps.prices (sku, price_rub, created_by, note) VALUES ($1,$2,$3,$4) RETURNING id",
                                 body.sku, ps.money(body.price_rub), u["login"], body.note)
        await log(con, u["login"], "цена", body.sku, {"price": body.price_rub, "price_id": pid})
    return {"ok": True, "price_id": pid}


class ShowIn(BaseModel):
    show: str


@router.post("/skus/{code}/show")
async def set_show(code: str, body: ShowIn, u=Depends(user), d=Depends(db)):
    if body.show not in ("main", "alt", "request", "off"):
        raise HTTPException(400, "показ: main, alt, request или off")
    async with d.acquire() as con, con.transaction():
        if await con.execute("UPDATE ps.skus SET show=$2 WHERE sku=$1", code, body.show) == "UPDATE 0":
            raise HTTPException(404, "нет такой позиции")
        await log(con, u["login"], "показ", code, {"show": body.show})
    return {"ok": True}


# ---------- пополнения USDT (до 24.12; в кабинете больше не вносят — курс одной настройкой rate) ----------

class TopupIn(BaseModel):
    rub: float = Field(gt=0)
    usdt: float = Field(gt=0)
    at: datetime | None = None
    source: str | None = None
    note: str | None = None


@router.post("/topups")
async def topup(body: TopupIn, u=Depends(user), d=Depends(db)):
    async with d.acquire() as con, con.transaction():
        tid = await con.fetchval("INSERT INTO ps.topups (at, rub, usdt, source, note, created_by) "
                                 "VALUES (coalesce($1, now()),$2,$3,$4,$5,$6) RETURNING id",
                                 body.at, ps.money(body.rub), dec(body.usdt), body.source, body.note, u["login"])
        await log(con, u["login"], "пополнение USDT", tid, {"rub": body.rub, "usdt": body.usdt,
                                                           "rate": ps.batch_rate(body.rub, body.usdt)})
    return {"ok": True, "rate": ps.batch_rate(body.rub, body.usdt)}


@router.get("/topups")
async def topups(u=Depends(user), d=Depends(db)):
    rows = await d.fetch("SELECT * FROM ps.topups ORDER BY at DESC LIMIT 200")
    return {"rows": [dict(r, rate=ps.batch_rate(r["rub"], r["usdt"])) for r in rows]}


# ---------- учётки ----------

class Cost(BaseModel):
    usdt: float | None = Field(default=None, ge=0)
    rub: float | None = Field(default=None, ge=0)     # если платили рублями, не в USDT


class AccountIn(BaseModel):
    login: str = Field(min_length=3)
    password: str | None = None                        # PSN — уходит клиенту
    mail_password: str | None = None                   # почта, дата рождения, 2FA — клиенту не уходят
    birthday: str | None = None
    totp: str | None = None
    supplier: str | None = None
    region: str = "UA"
    tariff: str = "deluxe"
    starts_on: date | None = None
    months: int = Field(default=12, ge=1, le=24)
    ea: bool = False
    plus: Cost = Cost()
    ea_cost: Cost = Cost()
    account: Cost = Cost()                             # сама учётка под подписку (по прайсу 0,5 USDT)
    rate: float | None = Field(default=None, gt=0)    # курс вручную; нет — курс USDT из «Расходов» PS
    codes: list[str] = []
    note: str | None = None


clean_codes = ps.clean_codes


class ParseIn(BaseModel):
    text: str = Field(max_length=20000)


@router.post("/accounts/parse")
async def parse_account(body: ParseIn, u=Depends(user)):
    """Сообщение поставщика → поля формы «Новая учётка»; ничего не сохраняет (сохранит кнопка «Добавить учётку»)."""
    r = ps.parse_supplier(body.text)
    if not r.get("login"):
        raise HTTPException(400, "Не нашёл почту учётки: нужна строка «Почта - …» или «Логин: …»")
    return r


async def add_purchase(con, account_id: int, kind: str, cost: Cost, rate, who: str, cycle_id=None, note=None,
                       paid_at=None):
    if cost.usdt is None and cost.rub is None:
        return None
    if cost.usdt is not None and rate is None:
        raise HTTPException(409, "Курс USDT неизвестен: задайте его в «Расходах» PS или укажите вручную")
    rub = ps.money(cost.rub) if cost.rub is not None else ps.money(Decimal(str(cost.usdt)) * Decimal(str(rate)))
    return await con.fetchval(
        "INSERT INTO ps.purchases (account_id, cycle_id, kind, usdt, rate, rub, paid_at, note, created_by) "
        "VALUES ($1,$2,$3,$4,$5,$6,coalesce($7, now()),$8,$9) RETURNING id",
        account_id, cycle_id, kind, dec(cost.usdt), dec(rate) if cost.usdt is not None else None, rub, paid_at, note, who)


@router.post("/accounts")
async def add_account(body: AccountIn, u=Depends(user), d=Depends(db)):
    if body.tariff not in ps.TARIFFS:
        raise HTTPException(400, "тариф: extra, deluxe или essential")
    layout = ps.DEFAULT_PLACES                          # всегда 2 PS4 + 2 PS5 (Леонид 24.12)
    start = body.starts_on or today()
    try:
        secret_2fa = ps.clean_totp(body.totp)
    except ValueError as e:
        raise HTTPException(400, str(e))
    rate = body.rate or await rate_now(d)
    # суммы не прислали — закупка по прайсу поставщика из «Расходов» (как прайс закупки у Xbox): USDT × курс
    sup = await setting(d, "supplier", ps.DEFAULT_SUPPLIER)
    auto = lambda c, item, m: c if c.usdt is not None or c.rub is not None else \
        Cost(usdt=ps.supplier_cost(sup, body.region, item, m))
    body.plus, body.ea_cost = auto(body.plus, body.tariff, body.months), auto(body.ea_cost, "ea", body.months)
    body.account = auto(body.account, "account", 12)
    async with d.acquire() as con, con.transaction():
        await con.execute(ps_sale.LOCK)
        if await con.fetchval("SELECT 1 FROM ps.accounts WHERE lower(login)=lower($1)", body.login.strip()):
            raise HTTPException(409, "Такая учётка уже есть")
        aid = await con.fetchval(
            "INSERT INTO ps.accounts (region, supplier, login, password, mail_password, birthday, totp, note, created_by) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id",
            body.region, body.supplier, body.login.strip(), body.password, body.mail_password, body.birthday, secret_2fa,
            body.note, u["login"])
        for n, p in enumerate(layout, 1):
            await con.execute("INSERT INTO ps.places (account_id, n, console, kind) VALUES ($1,$2,$3,$4)",
                              aid, n, p["console"], p.get("kind", "primary"))
        end = ps.add_months(start, body.months)
        plus = await con.fetchval("INSERT INTO ps.cycles (account_id, component, tariff, starts_on, ends_on) "
                                  "VALUES ($1,'plus',$2,$3,$4) RETURNING id", aid, body.tariff, start, end)
        await add_purchase(con, aid, "plus", body.plus, rate, u["login"], plus)
        if body.ea:
            ea = await con.fetchval("INSERT INTO ps.cycles (account_id, component, starts_on, ends_on) "
                                    "VALUES ($1,'ea',$2,$3) RETURNING id", aid, start, end)
            await add_purchase(con, aid, "ea", body.ea_cost, rate, u["login"], ea)
        await add_purchase(con, aid, "account", body.account, rate, u["login"])
        codes = clean_codes(body.codes)
        for c in codes:
            await con.execute("INSERT INTO ps.codes (account_id, code) VALUES ($1,$2) ON CONFLICT DO NOTHING", aid, c)
        await log(con, u["login"], "новая учётка", aid, {"login": body.login, "tariff": body.tariff, "ea": body.ea,
                                                        "codes": len(codes), "2fa": bool(secret_2fa), "rate": rate})
    return {"ok": True, "id": aid}


class CodesIn(BaseModel):
    codes: list[str]


@router.post("/accounts/{aid}/codes")
async def add_codes(aid: int, body: CodesIn, u=Depends(user), d=Depends(db)):
    codes = clean_codes(body.codes)
    if not codes:
        raise HTTPException(400, "нет кодов")
    async with d.acquire() as con, con.transaction():
        if not await con.fetchval("SELECT 1 FROM ps.accounts WHERE id=$1", aid):
            raise HTTPException(404, "нет такой учётки")
        added = 0
        for c in codes:
            added += (await con.execute("INSERT INTO ps.codes (account_id, code) VALUES ($1,$2) ON CONFLICT DO NOTHING",
                                        aid, c)).endswith(" 1")
        await log(con, u["login"], "резервные коды", aid, {"added": added})
    return {"ok": True, "added": added}


class PurchaseIn(BaseModel):
    kind: str                                    # plus (продление), ea, upgrade, fee, other
    usdt: float | None = Field(default=None, ge=0)
    rub: float | None = Field(default=None, ge=0)
    rate: float | None = Field(default=None, gt=0)
    tariff: str | None = None                    # для plus/upgrade — тариф периода
    starts_on: date | None = None
    ends_on: date | None = None
    note: str | None = None


@router.post("/accounts/{aid}/purchases")
async def add_account_purchase(aid: int, body: PurchaseIn, u=Depends(user), d=Depends(db)):
    """Продление, EA Play, повышение тарифа (доплата + 2,5 USDT поставщику — обе суммы по факту), комиссия, прочее.
    Повышение: новый период с новым тарифом с сегодняшнего дня до конца исходного PS Plus."""
    if body.kind not in KIND_NAME or body.kind == "account":
        raise HTTPException(400, "вид закупки: plus, ea, upgrade, fee, other")
    rate = body.rate or await rate_now(d)
    async with d.acquire() as con, con.transaction():
        if not await con.fetchval("SELECT 1 FROM ps.accounts WHERE id=$1", aid):
            raise HTTPException(404, "нет такой учётки")
        cyc = None
        if body.kind in ("plus", "ea", "upgrade"):
            comp = "ea" if body.kind == "ea" else "plus"
            tariff = None if comp == "ea" else body.tariff
            if comp == "plus" and tariff not in ps.TARIFFS:
                raise HTTPException(400, "укажите тариф периода")
            if body.kind == "upgrade":   # новый тариф с сегодняшнего дня до конца действующего PS Plus
                start = body.starts_on or today()
                cur = await con.fetchrow("SELECT * FROM ps.cycles WHERE account_id=$1 AND component='plus' AND starts_on <= $2 "
                                         "AND ends_on > $2 ORDER BY starts_on DESC LIMIT 1", aid, start)
                if not cur:
                    raise HTTPException(409, "Нет действующего PS Plus — повышать нечего, внесите продление")
                end = body.ends_on or cur["ends_on"]
                if cur["starts_on"] == start:
                    await con.execute("UPDATE ps.cycles SET tariff=$2, ends_on=$3 WHERE id=$1", cur["id"], tariff, end)
                    cyc = cur["id"]
                else:   # прежний тариф действует до начала нового
                    await con.execute("UPDATE ps.cycles SET ends_on=$2 WHERE id=$1", cur["id"], start)
            else:       # продление — с конца последнего периода (кончился — с сегодня)
                last = await con.fetchval("SELECT max(ends_on) FROM ps.cycles WHERE account_id=$1 AND component=$2", aid, comp)
                start = body.starts_on or (last if last and last >= today() else today())
                end = body.ends_on or ps.add_months(start, 12)
            if end <= start:
                raise HTTPException(400, "конец периода раньше начала")
            if cyc is None:
                cyc = await con.fetchval("INSERT INTO ps.cycles (account_id, component, tariff, starts_on, ends_on, note) "
                                         "VALUES ($1,$2,$3,$4,$5,$6) RETURNING id", aid, comp, tariff, start, end, body.note)
        pid = await add_purchase(con, aid, body.kind, Cost(usdt=body.usdt, rub=body.rub), rate, u["login"], cyc, body.note)
        if pid is None:
            raise HTTPException(400, "сумма: USDT или рубли")
        await log(con, u["login"], f"закупка: {body.kind}", aid, body.model_dump())
    return {"ok": True, "id": pid}


@router.post("/accounts/{aid}/off")
async def write_off(aid: int, u=Depends(user), d=Depends(db)):
    async with d.acquire() as con, con.transaction():
        busy = await con.fetchval("SELECT count(*) FROM ps.issues WHERE account_id=$1 AND ended_at IS NULL", aid)
        if busy:
            raise HTTPException(409, f"На учётке {busy} клиентов — сначала выдайте им замену")
        await con.execute("UPDATE ps.accounts SET status='off', off_at=now() WHERE id=$1", aid)
        await log(con, u["login"], "списана", aid)
    return {"ok": True}


@router.get("/accounts/{aid}/secret")
async def secret(aid: int, u=Depends(user), d=Depends(db)):
    """Пароли и свободные коды — только по кнопке, с записью в журнал (в общих списках их нет). Ключ 2FA не отдаём —
    только текущий код (/2fa)."""
    a = await d.fetchrow("SELECT login, password, mail_password, birthday, totp IS NOT NULL AS has_2fa "
                         "FROM ps.accounts WHERE id=$1", aid)
    if not a:
        raise HTTPException(404, "нет такой учётки")
    codes = await d.fetch("SELECT code, used_at FROM ps.codes WHERE account_id=$1 ORDER BY id", aid)
    await log(d, u["login"], "показан пароль", aid)
    return {**dict(a), "codes": [r["code"] for r in codes if not r["used_at"]],
            "used": sum(1 for r in codes if r["used_at"])}


@router.get("/accounts/{aid}/2fa")
async def code_2fa(aid: int, u=Depends(user), d=Depends(db)):
    """Код из приложения-аутентификатора по ключу 2FA учётки — для входа Макса; клиенту не уходит."""
    s = await d.fetchval("SELECT totp FROM ps.accounts WHERE id=$1", aid)
    if not s:
        raise HTTPException(404, "У учётки нет ключа 2FA")
    code, left = ps.totp(s)
    await log(d, u["login"], "показан код 2FA", aid)
    return {"code": code, "left": left}


# ---------- таблица учёток: как «Учётки» Xbox (24.12, Леонид: «то же самое, как в хбокс, только с небольшими правками»;
# «если макс продаст вручную, заполнит таблицу сам»). Строка — учётка, места 1–2 — PS4, 3–4 — PS5; правка по ячейке.
# Вписал клиента в пустое место — выдача «вручную в таблице» (заказ без оплаты: деньги ручной продажи кабинет не знает),
# стёр клиента — место свободно. Срок, «Активирована», тариф и EA меняют текущий период подписки; закупка по прайсу
# поставщика пересчитывается по тому же курсу.
SHEET_BASIS = ("", "замена", "без оплаты")
MANUAL = "вручную в таблице"
SHEET_VIEWS = ("active", "free", "all")
SLOT_FIELDS = ("client", "from", "months", "until", "chat", "basis", "code")
CHAT_RE = re.compile(r"u2[a-z]-[A-Za-z0-9_~-]+")


def term_of(a: date, b: date) -> int:
    for n in range(1, 37):
        if ps.add_months(a, n) == b:
            return n
    return max(1, round((b - a).days / 30.44))


async def sheet_rows(con, only: int | None = None) -> list[dict]:
    t = today()
    arg = [only] if only else []
    accs = await con.fetch("SELECT id, login, password, region, status, note FROM ps.accounts"
                           + (" WHERE id=$1" if only else "") + " ORDER BY id", *arg)
    ids = [a["id"] for a in accs]
    cyc: dict[int, dict] = {}
    for c in await con.fetch("SELECT * FROM ps.cycles WHERE account_id = ANY($1::int[]) ORDER BY ends_on, id", ids):
        cyc.setdefault(c["account_id"], {})[c["component"]] = c          # последний по сроку — текущий
    places: dict[int, list] = {}
    for p in await con.fetch("SELECT account_id, n, console FROM ps.places WHERE account_id = ANY($1::int[]) ORDER BY n", ids):
        places.setdefault(p["account_id"], []).append(p)
    busy = {(r["account_id"], r["n"]): r for r in await con.fetch(
        f"SELECT i.account_id, i.n, i.until, i.kind, i.basis, (i.issued_at {_MSK})::date AS from_, o.client, o.chat_id, "
        "o.months, c.code FROM ps.issues i JOIN ps.orders o ON o.id = i.order_id "
        "LEFT JOIN ps.codes c ON c.issue_id = i.id WHERE i.ended_at IS NULL AND i.account_id = ANY($1::int[])", ids)}
    codes = {r["account_id"]: r["n"] for r in await con.fetch(
        "SELECT account_id, count(*) AS n FROM ps.codes WHERE used_at IS NULL AND account_id = ANY($1::int[]) GROUP BY 1", ids)}
    rows = []
    for a in accs:
        plus, ea = cyc.get(a["id"], {}).get("plus"), cyc.get(a["id"], {}).get("ea")
        r = {"id": a["id"], "login": a["login"], "password": a["password"], "region": a["region"], "note": a["note"],
             "tariff": plus["tariff"] if plus else None,
             "ea": bool(plus and ea and ea["ends_on"] >= plus["ends_on"]),
             "term": term_of(plus["starts_on"], plus["ends_on"]) if plus else None,
             "activated": plus["starts_on"] if plus else None, "until": plus["ends_on"] if plus else None,
             "codes_left": codes.get(a["id"], 0), "written_off": a["status"] == "off"}
        free = 0
        for p in places.get(a["id"], []):
            b, k = busy.get((a["id"], p["n"])), f"s{p['n']}_"
            r[k + "console"] = p["console"]
            if b:
                r |= {k + "client": b["client"] or "", k + "from": b["from_"], k + "months": b["months"], k + "until": b["until"],
                      k + "chat": b["chat_id"], k + "code": b["code"],
                      k + "basis": b["basis"] or ("замена" if b["kind"] == "replacement" else "")}
            else:
                free += 1
        r["free_slots"] = free
        r["status"] = "off" if r["written_off"] else "free" if free and r["until"] and r["until"] >= t else "busy"
        rows.append(r)
    return rows


def _sheet_key(r: dict, key: str):
    v = r.get(key)
    return (v is None or v == "", str(v).lower() if isinstance(v, str) else v if v is not None else 0)


@router.get("/sheet")
async def sheet(view: str = "active", q: str = "", sort: str = "", dir: str = "asc", u=Depends(user), d=Depends(db)):
    rows = await sheet_rows(d)
    counts = {"all": len(rows), "active": sum(not r["written_off"] for r in rows),
              "free": sum(r["status"] == "free" for r in rows)}
    view = view if view in SHEET_VIEWS else "active"
    rows = [r for r in rows if view == "all" or (view == "active" and not r["written_off"]) or
            (view == "free" and r["status"] == "free")]
    q = q.strip().lower()
    if q:
        hay = lambda r: " ".join(str(r.get(k) or "") for k in r if k in ("login", "note") or
                                 k.endswith(("_client", "_chat"))).lower()
        rows = [r for r in rows if str(r["id"]) == q or q in hay(r)]
    if sort and rows:
        rows.sort(key=lambda r: _sheet_key(r, sort), reverse=dir == "desc")
    return {"rows": rows, "more": False, "counts": counts}


class CellIn(BaseModel):
    field: str
    value: str | int | float | bool | None = None


async def _reprice(con, a, cycle, kind: str, who: str) -> None:
    """Закупка периода по прайсу поставщика: срок или тариф поменяли — USDT по прайсу × курс той же закупки.
    Закупку, внесённую рублями (не по прайсу), не трогаем."""
    sup = await setting(con, "supplier", ps.DEFAULT_SUPPLIER)
    item = cycle["tariff"] if kind == "plus" else "ea"
    usdt = ps.supplier_cost(sup, a["region"], item, term_of(cycle["starts_on"], cycle["ends_on"]))
    p = await con.fetchrow("SELECT id, usdt, rate FROM ps.purchases WHERE cycle_id=$1 AND kind=$2 ORDER BY id LIMIT 1",
                           cycle["id"], kind)
    if p and p["usdt"] is None:
        return
    rate = p["rate"] if p and p["rate"] else await rate_now(con)
    if p:
        await con.execute("UPDATE ps.purchases SET usdt=$2, rate=$3, rub=$4 WHERE id=$1", p["id"], dec(usdt),
                          dec(rate), ps.money(Decimal(str(usdt)) * Decimal(str(rate))) if usdt is not None else Decimal(0))
    elif usdt is not None:
        await add_purchase(con, a["id"], kind, Cost(usdt=usdt), rate, who, cycle["id"])


async def _set_period(con, a, field: str, value, who: str) -> None:
    plus = await con.fetchrow("SELECT * FROM ps.cycles WHERE account_id=$1 AND component='plus' "
                              "ORDER BY ends_on DESC, id DESC LIMIT 1 FOR UPDATE", a["id"])
    if not plus:
        raise HTTPException(409, "У учётки нет подписки — добавьте её заново")
    ea = await con.fetchrow("SELECT * FROM ps.cycles WHERE account_id=$1 AND component='ea' AND ends_on >= $2 "
                            "ORDER BY ends_on DESC, id DESC LIMIT 1 FOR UPDATE", a["id"], plus["ends_on"])
    start, months, tariff = plus["starts_on"], term_of(plus["starts_on"], plus["ends_on"]), plus["tariff"]
    try:
        if field == "tariff":
            if value not in ps.TARIFFS:
                raise ValueError
            tariff = value
        elif field == "term":
            months = int(value)
            if not 1 <= months <= 24:
                raise ValueError
        elif field == "activated":
            start = date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise HTTPException(400, {"tariff": "тариф: deluxe, extra или essential", "term": "срок — от 1 до 24 месяцев",
                                  "activated": "дата активации: ГГГГ-ММ-ДД"}.get(field, "неверное значение"))
    end = ps.add_months(start, months)
    plus = await con.fetchrow("UPDATE ps.cycles SET tariff=$2, starts_on=$3, ends_on=$4 WHERE id=$1 RETURNING *",
                              plus["id"], tariff, start, end)
    await _reprice(con, a, plus, "plus", who)
    want_ea = bool(value) if field == "ea" else ea is not None
    if want_ea and ea:
        ea = await con.fetchrow("UPDATE ps.cycles SET starts_on=$2, ends_on=$3 WHERE id=$1 RETURNING *", ea["id"], start, end)
        await _reprice(con, a, ea, "ea", who)
    elif want_ea:
        ea = await con.fetchrow("INSERT INTO ps.cycles (account_id, component, starts_on, ends_on) VALUES ($1,'ea',$2,$3) "
                                "RETURNING *", a["id"], start, end)
        await _reprice(con, a, ea, "ea", who)
    elif ea:
        await con.execute("DELETE FROM ps.purchases WHERE cycle_id=$1", ea["id"])
        await con.execute("DELETE FROM ps.cycles WHERE id=$1", ea["id"])


async def _set_slot(con, a, n: int, what: str, value, who: str) -> None:
    place = await con.fetchrow("SELECT * FROM ps.places WHERE account_id=$1 AND n=$2", a["id"], n)
    if not place:
        raise HTTPException(404, f"На учётке №{a['id']} нет места {n}")
    iss = await con.fetchrow(
        "SELECT i.*, o.months, o.created_by AS order_by, (SELECT count(*) FROM ps.payments p WHERE p.order_id = o.id) AS pays "
        "FROM ps.issues i JOIN ps.orders o ON o.id = i.order_id WHERE i.account_id=$1 AND i.n=$2 AND i.ended_at IS NULL "
        "FOR UPDATE OF i", a["id"], n)
    text = str(value).strip() if value is not None else ""
    if what == "client":
        if not text:
            if iss:
                await con.execute("UPDATE ps.issues SET ended_at=now() WHERE id=$1", iss["id"])
            return
        if iss:
            await con.execute("UPDATE ps.orders SET client=$2 WHERE id=$1", iss["order_id"], text)
            return
        if a["status"] != "active":
            raise HTTPException(409, f"Учётка №{a['id']} списана")
        plus = await con.fetchrow("SELECT * FROM ps.cycles WHERE account_id=$1 AND component='plus' "
                                  "ORDER BY ends_on DESC, id DESC LIMIT 1", a["id"])
        has_ea = bool(plus) and bool(await con.fetchval(
            "SELECT 1 FROM ps.cycles WHERE account_id=$1 AND component='ea' AND ends_on >= $2", a["id"], plus["ends_on"]))
        tariff = plus["tariff"] if plus else "deluxe"
        code = ps.sku(place["console"], tariff, has_ea)
        await con.execute("INSERT INTO ps.skus (sku, console, tariff, ea, show) VALUES ($1,$2,$3,$4,'off') "
                          "ON CONFLICT DO NOTHING", code, place["console"], tariff, has_ea)
        start, months = today(), 12
        until = ps.add_months(start, months)
        oid = await con.fetchval(
            "INSERT INTO ps.orders (shop, client, sku, price_rub, amount, months, status, issued_at, until, created_by, note) "
            "VALUES ('', $1, $2, 0, 0, $3, 'issued', now(), $4, $5, $6) RETURNING id", text, code, months, until, who, MANUAL)
        iid = await con.fetchval("INSERT INTO ps.issues (order_id, account_id, n, kind, until, created_by) "
                                 "VALUES ($1,$2,$3,'first',$4,$5) RETURNING id", oid, a["id"], n, until, who)
        await con.execute("UPDATE ps.codes SET used_at=now(), issue_id=$2 WHERE id = (SELECT id FROM ps.codes "
                          "WHERE account_id=$1 AND used_at IS NULL ORDER BY id LIMIT 1)", a["id"], iid)
        return
    if not iss:
        raise HTTPException(409, "Место свободно — сначала впишите клиента")
    try:
        if what == "from":
            start = date.fromisoformat(text)
            until = ps.add_months(start, iss["months"])
            await con.execute("UPDATE ps.issues SET issued_at=$2, until=$3 WHERE id=$1", iss["id"],
                              datetime.combine(start, datetime.min.time().replace(hour=12), MSK), until)
            await con.execute("UPDATE ps.orders SET until=$2 WHERE id=$1", iss["order_id"], until)
        elif what == "months":
            months = int(text)
            if not 1 <= months <= 36:
                raise ValueError
            until = ps.add_months(iss["issued_at"].astimezone(MSK).date(), months)
            await con.execute("UPDATE ps.issues SET until=$2 WHERE id=$1", iss["id"], until)
            await con.execute("UPDATE ps.orders SET months=$2, until=$3 WHERE id=$1", iss["order_id"], months, until)
        elif what == "chat":
            m = CHAT_RE.search(text)
            chat = m.group(0) if m else text or None
            await con.execute("UPDATE ps.orders SET chat_id=$2 WHERE id=$1", iss["order_id"], chat)
            # оплаченный заказ бота, которому не хватило места: вписали его чат — место уходит этому заказу
            if chat and iss["order_by"] != ps_sale.BOT and not iss["pays"]:
                paid = await con.fetchrow(
                    "SELECT o.id FROM ps.orders o WHERE o.chat_id=$1 AND o.status='paid' AND o.id<>$2 AND NOT EXISTS "
                    "(SELECT 1 FROM ps.issues i WHERE i.order_id = o.id AND i.ended_at IS NULL) ORDER BY o.paid_at LIMIT 1",
                    chat, iss["order_id"])
                if paid:
                    manual = await con.fetchrow("SELECT client FROM ps.orders WHERE id=$1", iss["order_id"])
                    await con.execute("UPDATE ps.issues SET order_id=$2 WHERE id=$1", iss["id"], paid["id"])
                    await con.execute("UPDATE ps.orders SET status='issued', issued_at=now(), until=$2, "
                                      "client=coalesce(nullif(client, ''), $3) WHERE id=$1", paid["id"], iss["until"],
                                      manual["client"])
                    await con.execute("DELETE FROM ps.orders WHERE id=$1", iss["order_id"])
        elif what == "basis":
            if text not in SHEET_BASIS:
                raise ValueError
            await con.execute("UPDATE ps.issues SET basis=$2, kind=$3 WHERE id=$1", iss["id"], text or None,
                              "replacement" if text == "замена" else "first")
        else:
            raise HTTPException(400, "Эту колонку кабинет считает сам")
    except (TypeError, ValueError):
        raise HTTPException(400, {"from": "дата: ГГГГ-ММ-ДД", "months": "месяцев — от 1 до 36",
                                  "basis": "основание: пусто, «замена» или «без оплаты»"}.get(what, "неверное значение"))


@router.patch("/sheet/{aid}")
async def sheet_cell(aid: int, body: CellIn, u=Depends(user), d=Depends(db)):
    f, v = body.field, body.value
    async with d.acquire() as con, con.transaction():
        await con.execute(ps_sale.LOCK)
        a = await con.fetchrow("SELECT * FROM ps.accounts WHERE id=$1 FOR UPDATE", aid)
        if not a:
            raise HTTPException(404, "нет такой учётки")
        text = str(v).strip() if v is not None and str(v).strip() else None
        if f == "login":
            if not text or len(text) < 3:
                raise HTTPException(400, "почта учётки — от 3 символов")
            if await con.fetchval("SELECT 1 FROM ps.accounts WHERE lower(login)=lower($1) AND id<>$2", text, aid):
                raise HTTPException(409, "Такая учётка уже есть")
            await con.execute("UPDATE ps.accounts SET login=$2 WHERE id=$1", aid, text)
        elif f in ("password", "note"):
            await con.execute(f"UPDATE ps.accounts SET {f}=$2 WHERE id=$1", aid, text)
        elif f == "written_off":
            if v in (True, "true", 1, "1"):
                busy = await con.fetchval("SELECT count(*) FROM ps.issues WHERE account_id=$1 AND ended_at IS NULL", aid)
                if busy:
                    raise HTTPException(409, f"На учётке {busy} клиентов — сначала перенесите их на другую")
                await con.execute("UPDATE ps.accounts SET status='off', off_at=now() WHERE id=$1", aid)
            else:
                await con.execute("UPDATE ps.accounts SET status='active', off_at=NULL WHERE id=$1", aid)
        elif f in ("tariff", "term", "activated", "ea"):
            await _set_period(con, a, f, v if f != "ea" else v in (True, "true", 1, "1"), u["login"])
        elif (m := re.fullmatch(r"s(\d)_(\w+)", f)) and m.group(2) in SLOT_FIELDS:
            await _set_slot(con, a, int(m.group(1)), m.group(2), v, u["login"])
        else:
            raise HTTPException(400, "Эту колонку кабинет считает сам")
        await log(con, u["login"], "таблица", aid, {"field": f, "value": "***" if f == "password" else v})
    return (await sheet_rows(d, aid))[0]


# ---------- заказы ----------

class OrderIn(BaseModel):
    sku: str
    shop: str | None = None
    chat: str | None = None
    client: str | None = None
    discount: float = Field(default=0, ge=0)
    paid: bool = False
    channel: str | None = None
    note: str | None = None


@router.post("/orders")
async def add_order(body: OrderIn, u=Depends(user), d=Depends(db)):
    price = next((p for p in await current_prices(d) if p["sku"] == body.sku), None)
    if not price or price["price_id"] is None:
        raise HTTPException(404, "нет такой позиции или у неё нет цены")
    chat = (replace.CHAT.search(body.chat or "") or [None])[0]
    if body.chat and not chat:
        raise HTTPException(400, "в ссылке нет чата Avito (u2i-… или u2u-…)")
    shop, client, client_id = body.shop, body.client, None
    if chat:
        ns = await replace.chat_shop(d, chat)
        if ns is None:
            raise HTTPException(400, "Не нашёл этот чат ни в одном магазине — проверьте ссылку")
        shop = next(s for s, x in NS.items() if x == ns)
        c = await d.fetchrow(f"SELECT client_name, client_id FROM gateway{ns}.chats WHERE id=$1", chat)
        client = client or (c and c["client_name"])
        client_id = c and c["client_id"]
    if shop not in NS:
        raise HTTPException(400, "укажите магазин или ссылку на чат")
    amount = ps.money(Decimal(str(price["price_rub"])) - Decimal(str(body.discount)))
    if amount < 0:
        raise HTTPException(400, "скидка больше цены")
    async with d.acquire() as con, con.transaction():
        oid = await con.fetchval(
            "INSERT INTO ps.orders (shop, chat_id, client_id, client, sku, price_id, price_rub, discount, amount, months, "
            "created_by, note, status, paid_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13, "
            "CASE WHEN $13 = 'paid' THEN now() END) RETURNING id",
            shop, chat, client_id, client, body.sku, price["price_id"], price["price_rub"], ps.money(body.discount),
            amount, price["months"], u["login"], body.note, "paid" if body.paid else "created")
        if body.paid and amount > 0:
            await con.execute("INSERT INTO ps.payments (order_id, kind, amount, channel, created_by) VALUES ($1,'in',$2,$3,$4)",
                              oid, amount, body.channel, u["login"])
        await log(con, u["login"], "заказ", oid, {"sku": body.sku, "amount": amount, "paid": body.paid})
    return {"ok": True, "id": oid}


class PayIn(BaseModel):
    amount: float | None = Field(default=None, gt=0)
    channel: str | None = None
    external_id: str | None = None


@router.post("/orders/{oid}/pay")
async def pay(oid: int, body: PayIn, u=Depends(user), d=Depends(db)):
    async with d.acquire() as con, con.transaction():
        o = await con.fetchrow("SELECT * FROM ps.orders WHERE id=$1 FOR UPDATE", oid)
        if not o:
            raise HTTPException(404, "нет такого заказа")
        if o["status"] in ("refunded", "cancelled"):
            raise HTTPException(409, "заказ закрыт")
        if body.external_id and await con.fetchval("SELECT 1 FROM ps.payments WHERE external_id=$1", body.external_id):
            return {"ok": True, "duplicate": True}   # повторный импорт той же оплаты выручку не меняет
        if o["status"] != "created" and body.amount is None:
            raise HTTPException(409, "Заказ уже оплачен — доплату вносите с суммой")
        await con.execute("INSERT INTO ps.payments (order_id, kind, amount, channel, external_id, created_by) "
                          "VALUES ($1,'in',$2,$3,$4,$5)", oid, ps.money(body.amount or o["amount"]), body.channel,
                          body.external_id, u["login"])
        if o["status"] == "created":
            await con.execute("UPDATE ps.orders SET status='paid', paid_at=now() WHERE id=$1", oid)
        await log(con, u["login"], "оплата", oid, body.model_dump())
    return {"ok": True}


class IssueIn(BaseModel):
    account_id: int | None = None
    n: int | None = None
    send: bool = False          # отправить клиенту в чат Avito (иначе — тексты для копирования)
    extra_cost: float = Field(default=0, ge=0)


async def _issue(con, o, body: IssueIn, kind: str, who: str, until: date | None = None,
                 exclude: int | None = None) -> tuple[dict, list[str], dict]:
    """Подбор места и тексты — shared/ps_sale.issue_place (тот же код выдаёт бот после оплаты)."""
    try:
        place, texts, df = await ps_sale.issue_place(con, o, kind, who, until, body.account_id, body.n, exclude,
                                                     body.extra_cost)
    except ps_sale.NoPlace as e:
        raise HTTPException(e.status, e.text)
    place.pop("login", None)
    return place, texts, df


async def _send(con, o, texts: list[str]) -> bool:
    if not o["chat_id"]:
        return False
    ns = NS[o["shop"]]
    chat = await con.fetchrow(f"SELECT account_id FROM gateway{ns}.chats WHERE id=$1", o["chat_id"])
    if not chat:
        return False
    for i, text in enumerate(texts):   # по порядку, с паузой 2 с — как выдача Xbox
        await con.execute(f"INSERT INTO gateway{ns}.outbox (account_id, chat_id, text, send_after) "
                          "VALUES ($1,$2,$3, now() + make_interval(secs => $4))", chat["account_id"], o["chat_id"], text, 2 * i)
    return True


@router.post("/orders/{oid}/issue")
async def issue(oid: int, body: IssueIn, u=Depends(user), d=Depends(db)):
    async with d.acquire() as con, con.transaction():
        await con.execute(ps_sale.LOCK)   # место не выдаётся дважды
        o = await con.fetchrow("SELECT * FROM ps.orders WHERE id=$1 FOR UPDATE", oid)
        if not o:
            raise HTTPException(404, "нет такого заказа")
        if o["status"] != "paid":
            raise HTTPException(409, "Выдать можно только оплаченный и ещё не выданный заказ")
        place, texts, df = await _issue(con, o, body, "first", u["login"])
        await con.execute("UPDATE ps.orders SET status='issued', issued_at=now(), until=$2 WHERE id=$1", oid, place["until"])
        sent = body.send and await _send(con, o, texts)
        await log(con, u["login"], "выдача", oid, {**place, "sent": sent})
    return {"ok": True, "place": place, "texts": texts, "deficit": df, "sent": sent}


@router.post("/orders/{oid}/replace")
async def replace_place(oid: int, body: IssueIn, u=Depends(user), d=Depends(db)):
    """Замена: прежнее место освобождается, клиенту — другая учётка на тот же срок «до»; затраты замены — в extra_cost
    (бесплатная замена увеличивает затраты исходного заказа без новой выручки)."""
    async with d.acquire() as con, con.transaction():
        await con.execute(ps_sale.LOCK)
        o = await con.fetchrow("SELECT * FROM ps.orders WHERE id=$1 FOR UPDATE", oid)
        if not o or o["status"] not in ("issued", "part_refunded"):
            raise HTTPException(409, "Замена — только по выданному заказу")
        cur = await con.fetchrow("SELECT * FROM ps.issues WHERE order_id=$1 AND ended_at IS NULL", oid)
        if cur:
            await con.execute("UPDATE ps.issues SET ended_at=now() WHERE id=$1", cur["id"])
        place, texts, df = await _issue(con, o, body, "replacement", u["login"], o["until"],
                                        exclude=cur["account_id"] if cur and body.account_id is None else None)
        sent = body.send and await _send(con, o, texts)
        await log(con, u["login"], "замена", oid, {**place, "from": cur and dict(cur), "sent": sent})
    return {"ok": True, "place": place, "texts": texts, "deficit": df, "sent": sent}


class RefundIn(BaseModel):
    amount: float = Field(gt=0)
    free_place: bool = False      # клиент ушёл — освободить место
    note: str | None = None


@router.post("/orders/{oid}/refund")
async def refund(oid: int, body: RefundIn, u=Depends(user), d=Depends(db)):
    async with d.acquire() as con, con.transaction():
        o = await con.fetchrow("SELECT * FROM ps.orders WHERE id=$1 FOR UPDATE", oid)
        if not o:
            raise HTTPException(404, "нет такого заказа")
        got = ps.order_money(await con.fetch("SELECT kind, amount FROM ps.payments WHERE order_id=$1", oid))
        if ps.money(body.amount) > got:
            raise HTTPException(400, f"вернуть можно не больше {got} ₽")
        await con.execute("INSERT INTO ps.payments (order_id, kind, amount, created_by) VALUES ($1,'refund',$2,$3)",
                          oid, ps.money(body.amount), u["login"])
        full = ps.money(body.amount) == got
        await con.execute("UPDATE ps.orders SET status=$2 WHERE id=$1", oid, "refunded" if full else "part_refunded")
        if body.free_place or full:
            await con.execute("UPDATE ps.issues SET ended_at=now() WHERE order_id=$1 AND ended_at IS NULL", oid)
        await log(con, u["login"], "возврат", oid, body.model_dump())
    return {"ok": True}


@router.post("/orders/{oid}/cancel")
async def cancel(oid: int, u=Depends(user), d=Depends(db)):
    async with d.acquire() as con, con.transaction():
        st = await con.fetchval("SELECT status FROM ps.orders WHERE id=$1 FOR UPDATE", oid)
        if st != "created":
            raise HTTPException(409, "Отменить можно только неоплаченный заказ (оплаченный — возвратом)")
        await con.execute("UPDATE ps.orders SET status='cancelled' WHERE id=$1", oid)
        await log(con, u["login"], "отмена", oid)
    return {"ok": True}


class TemplateIn(BaseModel):
    text: str = Field(min_length=10)


@router.put("/templates/{code}")
async def set_template(code: str, body: TemplateIn, u=Depends(user), d=Depends(db)):
    if code not in ps.TEMPLATES:
        raise HTTPException(404, "нет такого текста")
    if code == "creds":
        try:
            body.text.format(title="", until="", login="", password="", code="")
        except (KeyError, IndexError, ValueError):
            raise HTTPException(400, "в тексте данных можно только {title} {until} {login} {password} {code}")
    async with d.acquire() as con, con.transaction():
        await con.execute("INSERT INTO ps.templates (code, text, updated_by) VALUES ($1,$2,$3) ON CONFLICT (code) DO "
                          "UPDATE SET text=EXCLUDED.text, updated_by=EXCLUDED.updated_by, updated_at=now()",
                          code, body.text, u["login"])
        await log(con, u["login"], "текст", code)
    return {"ok": True}


class SettingIn(BaseModel):
    value: list | dict | float


@router.put("/settings/{key}")
async def set_setting(key: str, body: SettingIn, u=Depends(user), d=Depends(db)):
    if key not in ("supplier", "rate"):
        raise HTTPException(404, "нет такой настройки")
    if (key == "rate") != isinstance(body.value, (int, float)) or key == "rate" and not 1 <= body.value <= 1000:
        raise HTTPException(400, "курс USDT — число, рублей за 1 USDT")
    async with d.acquire() as con, con.transaction():
        await con.execute("INSERT INTO ps.settings (key, value, updated_by) VALUES ($1,$2::jsonb,$3) ON CONFLICT (key) DO "
                          "UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()",
                          key, json.dumps(body.value, ensure_ascii=False), u["login"])
        await log(con, u["login"], "настройка", key, {"value": body.value})
    return {"ok": True}


# ---------- итоги ----------

@router.get("/report")
async def report(start: date, end: date, u=Depends(user), d=Depends(db)):
    """Три отчёта (ТЗ стр. 4): деньги, результат продаж за период, итог по учётке. Даты — по Москве, end включительно."""
    if end < start:
        raise HTTPException(400, "конец раньше начала")
    day = "(({c}) AT TIME ZONE 'Europe/Moscow')::date"
    pays = await d.fetch(f"SELECT p.order_id, p.kind, p.amount, {day.format(c='p.at')} AS day, o.shop, o.issued_at "
                         f"FROM ps.payments p JOIN ps.orders o ON o.id = p.order_id")
    first = {r["account_id"]: r["day"] for r in await d.fetch(
        f"SELECT account_id, min({day.format(c='issued_at')}) AS day FROM ps.issues WHERE kind='first' GROUP BY 1")}
    expired = {r["account_id"]: r["day"] for r in await d.fetch(
        "SELECT account_id, max(ends_on) AS day FROM ps.cycles WHERE component='plus' GROUP BY 1")}
    purchases = await d.fetch(f"SELECT account_id, kind, rub, {day.format(c='paid_at')} AS day FROM ps.purchases")
    extras = await d.fetch(f"SELECT extra_cost, {day.format(c='issued_at')} AS day FROM ps.issues WHERE extra_cost > 0")
    issued = await d.fetch(f"SELECT o.id, o.shop, {day.format(c='o.issued_at')} AS day FROM ps.orders o "
                           f"WHERE o.issued_at IS NOT NULL")
    ads = await d.fetchval(
        "SELECT coalesce(sum(i.spend_kop), 0) / 100.0 FROM panel.avito_items_daily i JOIN panel.avito_ads a "
        "ON a.item_id = i.item_id AND a.shop = i.shop WHERE i.day BETWEEN $1 AND $2 AND a.title ~* $3", start, end, PS_TITLE)
    within = lambda x: x is not None and start <= x <= end
    # 1. деньги: по дате операции; пополнение USDT — перемещение между своими кошельками, не расход
    cash_in = sum((Decimal(str(p["amount"])) for p in pays if p["kind"] == "in" and within(p["day"])), Decimal(0))
    cash_ref = sum((Decimal(str(p["amount"])) for p in pays if p["kind"] == "refund" and within(p["day"])), Decimal(0))
    bought = sum((Decimal(str(p["rub"])) for p in purchases if within(p["day"])), Decimal(0))
    topped = await d.fetchval(f"SELECT coalesce(sum(rub), 0) FROM ps.topups WHERE {day.format(c='at')} BETWEEN $1 AND $2",
                              start, end)
    # 2. результат продаж: выручка выданных заказов по дню выдачи, возвраты — днём возврата; себестоимость — при первой
    # продаже с учётки (ps.recognized_on), без продаж — списание в день окончания подписки
    issued_ids = {r["id"] for r in issued if within(r["day"])}
    revenue = (sum((Decimal(str(p["amount"])) for p in pays if p["kind"] == "in" and p["order_id"] in issued_ids), Decimal(0))
               - sum((Decimal(str(p["amount"])) for p in pays if p["kind"] == "refund" and within(p["day"])
                      and p["issued_at"] is not None), Decimal(0)))
    t = today()
    cost, unalloc = Decimal(0), Decimal(0)
    for p in purchases:
        exp = expired.get(p["account_id"])
        on = ps.recognized_on(p["day"], first.get(p["account_id"]), exp if exp and exp <= t else None)
        if on is None:
            unalloc += Decimal(str(p["rub"]))
        elif within(on):
            cost += Decimal(str(p["rub"]))
    cost += sum((Decimal(str(x["extra_cost"])) for x in extras if within(x["day"])), Decimal(0))
    res = ps.period_result(revenue, cost, Decimal(str(ads)))
    by_shop = {}
    for r in issued:
        if within(r["day"]):
            by_shop[r["shop"]] = by_shop.get(r["shop"], 0) + 1
    return {"start": start, "end": end,
            "cash": {"in": ps.money(cash_in), "refunds": ps.money(cash_ref), "purchases": ps.money(bought),
                     "ads": ps.money(ads), "result": ps.money(cash_in - cash_ref - bought - Decimal(str(ads))),
                     "topups": ps.money(topped)},
            "sales": {**res, "orders": len(issued_ids), "by_shop": by_shop, "unallocated": ps.money(unalloc)}}
