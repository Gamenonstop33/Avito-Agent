"""PS Plus: склад и выдача мест (общие для кабинета, бота и VK) и оплата заказа бота (24.12, Леонид: «продаёт сам
конечно, мы для этого всё и делаем»).

Заказ бота — строка sales.orders с product='ps' и sku: счёт, ссылка СБП, проверка шлюзом, «✅ Оплата пришла» в VK — как у
Xbox. Оплата пришла — settle(): заказ и оплата в кабинете PS (ps.orders, ps.payments), место на учётке, данные, резервный
код и инструкция клиенту — сразу, без владельца. Места нет — клиенту «оплату получили», владельцу — вписать клиента и чат
в таблицу «Учётки» PS (место уходит оплаченному заказу).
Покупки PS в crm.purchases не пишем: это учёт Xbox (продажи панели, напоминания о продлении)."""
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from shared import ps
from shared.config import NS, STORE

MSK = timezone(timedelta(hours=3))
LOCK = "SELECT pg_advisory_xact_lock(hashtext('ps.stock'))"   # место не выдаётся дважды: кабинет, бот, два магазина
BOT = "бот"


class NoPlace(Exception):
    """Выдать нечего: нет места, нет такого места или кончились резервные коды. status — код ответа кабинета."""

    def __init__(self, text: str, status: int = 409):
        super().__init__(text)
        self.text, self.status = text, status


def today() -> date:
    return datetime.now(MSK).date()


async def log(con, who: str, what: str, ref, detail: dict | None = None) -> None:
    await con.execute("INSERT INTO ps.log (who, what, ref, detail) VALUES ($1,$2,$3,$4::jsonb)", who, what, str(ref),
                      json.dumps(detail or {}, ensure_ascii=False, default=str))


async def places(con) -> list[ps.Place]:
    """Места действующих учёток с периодами подписок и числом продаж — для подбора."""
    cyc = {}
    for c in await con.fetch("SELECT c.* FROM ps.cycles c JOIN ps.accounts a ON a.id = c.account_id WHERE a.status='active'"):
        cyc.setdefault(c["account_id"], []).append(dict(c))
    rows = await con.fetch(
        "SELECT p.*, a.created_at, "
        "  EXISTS (SELECT 1 FROM ps.issues i WHERE i.account_id = p.account_id AND i.n = p.n AND i.ended_at IS NULL) AS busy, "
        "  (SELECT count(*) FROM ps.issues i WHERE i.account_id = p.account_id AND i.kind = 'first') AS sold "
        "FROM ps.places p JOIN ps.accounts a ON a.id = p.account_id WHERE a.status = 'active' ORDER BY p.account_id, p.n")
    return [ps.Place(r["account_id"], r["n"], r["console"], r["kind"], r["created_at"], r["busy"],
                     cyc.get(r["account_id"], []), r["sold"]) for r in rows]


async def issue_place(con, o, kind: str, who: str, until: date | None = None, account_id: int | None = None,
                      n: int | None = None, exclude: int | None = None, extra_cost: float = 0
                      ) -> tuple[dict, list[str], dict]:
    """Место под заказ ps.orders o: подбор (или account_id/n), резервный код, запись выдачи, тексты клиенту.
    Блокировку LOCK берёт вызывающий. Возвращает (место, тексты, нехватка срока); выдать нечего — NoPlace."""
    s = await con.fetchrow("SELECT * FROM ps.skus WHERE sku=$1", o["sku"])
    t = today()
    until = until or ps.add_months(t, o["months"])
    pl = await places(con)
    if account_id:
        cand = [p for p in pl if p.account_id == account_id and (n is None or p.n == n)]
        if not cand:
            raise NoPlace("нет такого места на действующей учётке", 404)
    else:
        cand = [p for p in pl if p.account_id != exclude]
    pick, df = ps.pick_place(cand, s["console"], s["tariff"], s["ea"], until, t)
    if not pick:
        raise NoPlace(f"Нет свободного места {s['console'].upper()} с действующей подпиской "
                      f"{ps.TARIFF_NAME[s['tariff']]}{' + EA Play' if s['ea'] else ''}. Добавьте учётку.")
    code = await con.fetchrow("SELECT id, code FROM ps.codes WHERE account_id=$1 AND used_at IS NULL ORDER BY id LIMIT 1 "
                              "FOR UPDATE SKIP LOCKED", pick.account_id)
    if not code:
        raise NoPlace(f"На учётке №{pick.account_id} кончились резервные коды — добавьте коды")
    iid = await con.fetchval("INSERT INTO ps.issues (order_id, account_id, n, kind, until, extra_cost, created_by) "
                             "VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING id", o["id"], pick.account_id, pick.n, kind, until,
                             ps.money(extra_cost), who)
    await con.execute("UPDATE ps.codes SET used_at=now(), issue_id=$2 WHERE id=$1", code["id"], iid)
    a = await con.fetchrow("SELECT login, password FROM ps.accounts WHERE id=$1", pick.account_id)
    tpl = {r["code"]: r["text"] for r in await con.fetch("SELECT code, text FROM ps.templates")}
    texts = ps.issue_text(tpl, s["console"], title=ps.title(s["console"], s["tariff"], s["ea"], s["months"]),
                          until=until.strftime("%d.%m.%Y"), login=a["login"], password=a["password"] or "—",
                          code=code["code"])
    return ({"account_id": pick.account_id, "n": pick.n, "kind": pick.kind, "until": until, "issue_id": iid,
             "login": a["login"]}, texts, df)


# ---------- для бота ----------
async def offer(con) -> list[dict]:
    """Что бот может продать: позиции с ценой, кроме скрытых (show='off'), с отметкой, есть ли свободное место с
    резервным кодом (иначе оплату не берём — бот предложит другое или позовёт Макса)."""
    rows = [dict(r, title=ps.title(r["console"], r["tariff"], r["ea"], r["months"])) for r in await con.fetch(
        "SELECT s.*, p.id AS price_id, p.price_rub FROM ps.skus s JOIN LATERAL ("
        "  SELECT id, price_rub FROM ps.prices WHERE sku = s.sku AND valid_from <= now() "
        "  ORDER BY valid_from DESC, id DESC LIMIT 1) p ON true WHERE s.show <> 'off' ORDER BY s.sort, s.sku")]
    coded = {r["account_id"] for r in await con.fetch("SELECT DISTINCT account_id FROM ps.codes WHERE used_at IS NULL")}
    pl = [p for p in await places(con) if p.account_id in coded]
    t = today()
    for r in rows:
        r["free"] = ps.pick_place(pl, r["console"], r["tariff"], r["ea"], ps.add_months(t, r["months"]), t)[0] is not None
    return rows


async def chat_orders(con, chat_id: str) -> list[dict]:
    """Заказы PS этого чата в кабинете (бот видит, что клиенту уже выдано и до какого числа)."""
    return [dict(r) for r in await con.fetch(
        "SELECT o.id, o.sku, o.status, o.until, o.paid_at, s.console, s.tariff, s.ea FROM ps.orders o "
        "JOIN ps.skus s ON s.sku = o.sku WHERE o.chat_id=$1 AND o.shop=$2 ORDER BY o.id DESC LIMIT 5", chat_id, STORE)]


def channel(order) -> str:
    """Куда пришли деньги — в «Куда пришла» кабинета."""
    if order["method"] == "ip":
        return "Platega" if order["pay_gate"] == "platega" else "ИП"
    return f"карта {order['bank']}"


def short_text(df: dict) -> str:
    parts = [f"{'EA Play' if k == 'ea' else 'PS Plus'} — {v} дн." for k, v in df.items() if v]
    return ", ".join(parts)


async def settle(db, order_id: int, who: str, wait_text: str | None = None):
    """Оплата заказа бота PS пришла (шлюз, «✅ Оплата пришла», «да пришли» в чате) → (заказ, место | None, строки
    отчёта владельцу). Уже подтверждён — (заказ, None, None): повторно ничего не шлём."""
    from shared import sales   # sales.settle зовёт сюда — импорт здесь, без круга
    now = datetime.now(timezone.utc)
    place, texts, df, why, pid = None, None, {}, None, None
    async with db.acquire() as con, con.transaction():
        order = await con.fetchrow("SELECT * FROM sales.orders WHERE id=$1 FOR UPDATE", order_id)
        if order["status"] == "paid":
            return order, None, None
        order = await con.fetchrow(
            "UPDATE sales.orders SET status='paid', paid_at=$2, confirmed_by=$3, expires_at=$4 WHERE id=$1 RETURNING *",
            order_id, now, who, sales.add_months(now, order["months"]))
        if not order["test"]:
            price_id = await con.fetchval("SELECT id FROM ps.prices WHERE sku=$1 AND valid_from <= now() "
                                          "ORDER BY valid_from DESC, id DESC LIMIT 1", order["sku"])
            client = await con.fetchval("SELECT client_name FROM gateway.chats WHERE id=$1", order["chat_id"])
            pid = await con.fetchval(
                "INSERT INTO ps.orders (shop, chat_id, client_id, client, sku, price_id, price_rub, discount, amount, "
                "months, created_by, note, status, paid_at) VALUES ($1,$2,$3,$4,$5,$6,$7,0,$7,$8,$9,$10,'paid',$11) "
                "RETURNING id", STORE, order["chat_id"], order["client_id"], client, order["sku"], price_id,
                Decimal(order["amount"]), order["months"], BOT, f"заказ бота №{order['id']}", now)
            await con.execute("INSERT INTO ps.payments (order_id, kind, amount, channel, external_id, created_by) "
                              "VALUES ($1,'in',$2,$3,$4,$5)", pid, Decimal(order["amount"]), channel(order),
                              f"sales{NS}:{order['id']}", who)
            await log(con, BOT, "заказ", pid, {"sku": order["sku"], "amount": order["amount"], "paid": True,
                                               "sale": order["id"], "who": who})
            await con.execute(LOCK)
            po = await con.fetchrow("SELECT * FROM ps.orders WHERE id=$1", pid)
            try:
                async with con.transaction():   # не выдали — заказ и оплата в кабинете остаются
                    place, texts, df = await issue_place(con, po, "first", BOT)
                    await con.execute("UPDATE ps.orders SET status='issued', issued_at=now(), until=$2 WHERE id=$1",
                                      pid, place["until"])
                    await log(con, BOT, "выдача", pid, {k: v for k, v in place.items() if k != "login"})
            except NoPlace as e:
                why = e.text
    sku = await db.fetchrow("SELECT * FROM ps.skus WHERE sku=$1", order["sku"])
    title = ps.title(sku["console"], sku["tariff"], sku["ea"], sku["months"]) if sku else order["sku"]
    msgs = ([f"{sales.PAID}\n\n{texts[0]}", *texts[1:]] if texts else
            [f"{sales.PAID} {wait_text or 'Сейчас подготовлю доступ, пару минут.'}"])
    for i, text in enumerate(msgs):   # по порядку, с паузой 2 с — как выдача Xbox
        await db.execute("INSERT INTO gateway.outbox (account_id, chat_id, text, send_after) "
                         "VALUES ($1,$2,$3, now() + make_interval(secs => $4))",
                         order["account_id"], order["chat_id"], text, 2 * i)
    lines = [f"✅ Оплата PS Plus по заказу №{order['id']} подтверждена: {title}."]
    if order["test"]:
        lines.append("🧪 Тестовый заказ: склад и кабинет PS не тронуты. Клиенту написал «оплату получили».")
    elif place:
        lines.append(f"Выдано место {sku['console'].upper()} №{place['n']} на учётке PS №{place['account_id']} "
                     f"({place['login']}), до {place['until']:%d.%m.%Y}. Клиенту отправлены логин, пароль, резервный "
                     f"код, инструкция и правила. В кабинете PS — заказ №{pid}.")
        if short := short_text(df):
            lines.append(f"⚠️ На учётке №{place['account_id']} подписки не хватает до конца срока клиента: {short} "
                         "Продлите подписку на учётке или сделайте замену в кабинете.")
    else:
        lines.append(f"⚠️ {why} Клиенту написал «{msgs[0]}». Выдайте сами: в «Учётках» PS впишите клиента и его чат "
                     f"в свободное место и отправьте ему данные — оплата уже в кабинете (заказ №{pid}).")
    return order, place, lines
