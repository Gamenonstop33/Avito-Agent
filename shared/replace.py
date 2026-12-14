"""Выдать замену (06.12, шаг 2 учёта, Макс п.13: «кнопка "выдать замену": бот подберёт учётку на остаток срока,
отправит данные и запишет замену»; Леонид 06.12: «выдаёт сам»).

Место клиента (учётка, основа/доп) → свободная учётка того же места по правилам автовыдачи (PICK: самая длинная, не
длиннее остатка срока; на паузе после выдачи — нельзя), клиент вписан туда с тем же «с» и «мес» — «до» не меняется
(Макс п.14: «не прибавляем ничего, замену сделал — срок как купил»), основание «замена», запись в sales.replacements.
Клиенту — «меняем учётку», логин, пароль и инструкция места, если автовыдача «логин и пароль»; иначе подключает владелец
(ему в отчёте данные учётки). Чата у места нет (старые клиенты) — ссылку присылает владелец, её сохраняем в месте.

ns — копия магазина, в чьём Avito чат клиента ('' — GameNonStop, '2' — PREMIUM): имена gateway{ns}/sales{ns} явные,
поэтому функция одна для кабинета (видит оба магазина) и бота (в копии '2' запросы и так идут в её схемы, shared/db).
"""
import math
import re
from datetime import date, datetime

from shared import sales
from shared.debt import MONTH, MSK

CHAT = re.compile(r"u2[iu]-[\w~-]+")
INTRO = ("Здравствуйте! Меняем учётку по гарантии — подписка у Вас до {until:%d.%m.%Y}, как и была. "
         "Данные для входа ниже 👇")


def months_left(until: date, today: date) -> int:
    return max(0, math.ceil((until - today).days / MONTH - 1e-9))


async def chat_shop(db, chat_id: str) -> str | None:
    """В каком магазине чат: '' — GameNonStop, '2' — PREMIUM (кабинет: имена схем явные), нет — None."""
    for ns in ("", "2"):
        if await db.fetchval(f"SELECT 1 FROM gateway{ns}.chats WHERE id=$1", chat_id):
            return ns
    return None


async def replace(db, account_id: int, slot: int, who: str, ns: str, chat_id: str | None = None,
                  shop: str = "", today: date | None = None) -> tuple[str | None, list[str]]:
    """(что не так | None, строки отчёта владельцу). Ничего не меняем, если выдать нечего."""
    today = today or datetime.now(MSK).date()
    if slot not in (1, 2):
        return "Замену даём только на консольные места: основа или доп.", []
    async with db.acquire() as con, con.transaction():
        await con.execute("SELECT pg_advisory_xact_lock(hashtext('sales.stock'))")   # как выдача после оплаты
        await con.execute(sales.WRITE_OFF)
        old = await con.fetchrow("SELECT * FROM sales.accounts WHERE id=$1 FOR UPDATE", account_id)
        if not old or not old[f"slot{slot}_client"]:
            return "На этом месте уже нет клиента — обновите список.", []
        client, until = old[f"slot{slot}_client"], old[f"slot{slot}_until"]
        if await con.fetchval("SELECT 1 FROM sales.replacements WHERE old_account=$1 AND old_slot=$2", account_id, slot):
            return f"Клиенту {client} замену уже выдали.", []
        known = (CHAT.search(old[f"slot{slot}_chat"] or "") or [None])[0]
        chat_id = chat_id or known
        if not chat_id:
            return "NO_CHAT", []
        left = months_left(until, today) if until else 0
        if left < 1:
            return f"Срок клиента {client} уже кончился ({until:%d.%m.%Y}) — замена не нужна.", []
        chat = await con.fetchrow(f"SELECT account_id FROM gateway{ns}.chats WHERE id=$1", chat_id)
        if not chat:
            return "Не нашёл этот чат в Avito магазина 🤷 Проверьте ссылку.", []
        new = await sales.pick(con, "console", left, slot, False)   # свежая учётка — как при продаже (шаг 3)
        if not new:
            return (f"⚠️ Нет свободной учётки на {left} мес и меньше с пустым местом "
                    f"«{'основа' if slot == 1 else 'доп'}». Добавьте учётку и нажмите ещё раз.", [])
        new = await con.fetchrow(
            f"UPDATE sales.accounts SET slot{slot}_client=$2, slot{slot}_from=$3, slot{slot}_months=$4, "
            f"slot{slot}_chat=$5, slot{slot}_basis='замена', issued_at=now() WHERE id=$1 RETURNING *",
            new["id"], client, old[f"slot{slot}_from"], old[f"slot{slot}_months"], sales.CHAT_URL + chat_id)
        if not known:   # ссылку прислал владелец — запомним и у старого места
            await con.execute(f"UPDATE sales.accounts SET slot{slot}_chat=$2 WHERE id=$1", account_id,
                              sales.CHAT_URL + chat_id)
        await con.execute(
            "INSERT INTO sales.replacements (old_account, old_slot, new_account, new_slot, client, chat_id, until, "
            "months, shop, who) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)",
            account_id, slot, new["id"], slot, client, chat_id, until, new["months"], shop, who)
        mode = await con.fetchval(f"SELECT value FROM sales{ns}.settings WHERE key='auto_issue'")
        creds = mode == "creds"
        if creds:
            texts = [INTRO.format(until=until), f"Логин: {new['email'] or new['login']}\nПароль: {new['password']}",
                     sales.CREDS_SECOND if slot == 2 else sales.CREDS_FIRST]
            for i, text in enumerate(texts):   # по порядку, с паузой 2 с — как выдача после оплаты
                await con.execute(f"INSERT INTO gateway{ns}.outbox (account_id, chat_id, text, send_after) "
                                  "VALUES ($1,$2,$3, now() + make_interval(secs => $4))",
                                  chat["account_id"], chat_id, text, 2 * i)
    place = "основа (сделать домашней)" if slot == 1 else "доп (не изменять)"
    return None, [
        f"🔁 Замена: {client} — с учётки №{account_id} на №{new['id']}, место {place}.",
        f"Учётка №{new['id']}: {new['months']} мес, до {new['expires_at'].astimezone(MSK):%d.%m.%Y}; клиенту положено до "
        f"{until:%d.%m.%Y}" + (" — этой учётки хватит." if new["expires_at"].astimezone(MSK).date() >= until else
                              " — потом понадобится ещё замена."),
        "\n".join(x for x in (new["email"], new["password"], new["recovery_email"] and
                              f"резервная: {new['recovery_email']}") if x),
        f"Клиенту отправлены логин, пароль и инструкция ({sales.CHAT_URL}{chat_id})." if creds else
        f"⚠️ Автовыдача не «логин и пароль» — клиенту ничего не отправлял, подключите его сами: {sales.CHAT_URL}{chat_id}"]
