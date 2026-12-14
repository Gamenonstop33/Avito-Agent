"""Продажи игр (06.12, Леонид: «бот читает чаты внимательно на предмет продажи игры: если есть запрос и реквизиты, но
нет данных о продаже учётки, то это игра, но по контексту тоже нужно подтверждать. Каждое утро в 10 приходит список
проданных игр за прошлый день, за сколько продали и за сколько предположительно купили. Макс вносит правки, по примеру
прайса, и потом всё это заводится в панель»).

Игры бот не продаёт — передаёт владельцу, продажа видна только в переписке. Утром (REPORT_HOUR) — разбор чатов за
вчера: кандидаты (candidates) — чаты, где была речь об игре и реквизиты или оплата; продажу, игру и сумму подтверждает
нейросеть (find). Закупка — сумма минус наценка (markup: GTA 6 — 1000, остальные — 800; Леонид: «всегда 800, Макс
поправит»), но наценка не больше MARKUP_SHARE цены (06.12, Леонид про MK11 за 1100: «300 — это прибыль, а не за сколько
купили»). В строке списка — подписи «продал клиенту за» / «сам заплатил»: голые цифры путали. Найденное — status 'draft': в кабинете считается сразу, «✅ Всё верно» или исправленный список владельца —
'ok'. Игры в подарок — не продажа (они в расходах кабинета).
"""
import logging
import re
from datetime import date, datetime, time, timedelta, timezone

from shared.textmask import mask

log = logging.getLogger("games")

MSK = timezone(timedelta(hours=3))
REPORT_HOUR = 10
MARKUP, MARKUP_GTA6 = 800, 1000
MARKUP_SHARE = 0.3      # дешёвые игры: наценка не больше 30% цены (MK11 за 1100 — наценка 330, заплатил ~770)
GTA6 = re.compile(r"(?i)\b(gta|гта)\s*(6|vi)\b|grand\s+theft\s+auto\s+(6|vi)\b")
MAX_CHATS = 120         # кандидатов в день на магазин — дальше не читаем (о пропуске пишем в списке)
MAX_CHARS = 7000        # переписка одного чата для нейросети — последние сообщения


def schema(ns: str = "") -> str:
    """ns — копия магазина («2» — PREMIUM): кабинет создаёт таблицы обоих магазинов, бот — свою (shared/db)."""
    return f"""
CREATE TABLE IF NOT EXISTS crm{ns}.game_sales (
    id         bigserial PRIMARY KEY,
    day        date NOT NULL,                    -- день продажи, МСК
    chat_id    text,                             -- NULL — владелец дописал без ссылки на чат
    game       text NOT NULL,
    amount     int NOT NULL CHECK (amount >= 0), -- продали за, ₽
    cost       int NOT NULL CHECK (cost >= 0),   -- купили за, ₽
    status     text NOT NULL DEFAULT 'draft',    -- draft — нашёл бот | ok — проверил владелец
    created_at timestamptz NOT NULL DEFAULT now(),
    checked_by text,
    checked_at timestamptz
);
CREATE INDEX IF NOT EXISTS game_sales_day ON crm{ns}.game_sales (day);
"""


SCHEMA = schema()


def markup(game: str, amount: int) -> int:
    base = MARKUP_GTA6 if GTA6.search(game or "") else MARKUP
    return min(base, int(round(amount * MARKUP_SHARE, -1)))


def cost_of(game: str, amount: int) -> int:
    return max(amount - markup(game, amount), 0)


# ---------- кандидаты и разбор переписки ----------

GAME_WORDS = (r"(?i)(игр[аыуое]|ключ|gta|гта|steam|стим|rdr|red dead|forza|форз|fc ?2[4-9]|fifa|фифа|call of duty|"
              r"minecraft|майнкрафт|hogwarts|cyberpunk|киберпанк|elden|diablo|mortal|assassin|ассасин|battlefield|nba|"
              r"ufc|nhl|resident evil|god of war|spider|marvel|star wars|halo|witcher|ведьмак|dlc|дополнени|издани)")
PAY_WORDS = (r"(?i)(реквизит|<карта>|по номеру|сбп|qr\.nspk|перевед|перевел|перевёл|переве[сл]|оплатил|оплатила|оплачено|"
             r"оплата прошла|скрин|чек|получил[аи]? оплату|оплату получил|деньги пришли)")


async def candidates(db, day: date) -> list[dict]:
    """Чаты, где за день была речь об игре (передача «игра» или слова клиента/владельца) и признак оплаты: реквизиты,
    слова об оплате, картинка клиента (скрин чека) или «готово» владельца. 06.12, проверка на ноябре: из 15 игр сверки
    по одним словам об оплате прошло 9 — оплата обычно скрином, а реквизиты были днём раньше."""
    a = datetime.combine(day, time(0), MSK)
    b = a + timedelta(days=1)
    rows = await db.fetch(
        "SELECT m.chat_id, bool_or(m.origin IN ('client','owner') AND m.text ~ $3) AS game_talk, "
        "bool_or(m.text ~ $4 OR m.text ~ '\\d{4}[ -]?\\d{4}[ -]?\\d{4}[ -]?\\d{4}' OR (m.origin = 'client' AND m.type = 'image') "
        "OR (m.origin = 'owner' AND m.text ~* '^\\W*(готово|сделал|сделано|выдал|добавил)')) AS pay_talk "
        "FROM gateway.messages m WHERE m.created_at >= $1 AND m.created_at < $2 GROUP BY 1", a, b, GAME_WORDS, PAY_WORDS)
    handed = {r["chat_id"] for r in await db.fetch(
        "SELECT DISTINCT chat_id FROM dialog.handoffs WHERE reason='game' AND created_at >= $1::timestamptz - interval '1 day' "
        "AND created_at < $2::timestamptz", a, b)}
    out = [dict(r) for r in rows if (r["game_talk"] or r["chat_id"] in handed) and r["pay_talk"]]
    out.sort(key=lambda r: (r["chat_id"] not in handed, r["chat_id"]))   # сначала, где бот звал владельца из-за игры
    return out


WHO = {"client": "Клиент", "bot": "Бот", "owner": "Продавец", "system": "Система"}


async def transcript(db, chat_id: str, day: date) -> str:
    """Переписка за вчера и позавчера (запрос игры бывает накануне оплаты), без карт, почт и паролей."""
    a = datetime.combine(day - timedelta(days=1), time(0), MSK)
    b = datetime.combine(day + timedelta(days=1), time(0), MSK)
    rows = await db.fetch("SELECT origin, type, text, created_at FROM gateway.messages WHERE chat_id=$1 "
                          "AND created_at >= $2 AND created_at < $3 ORDER BY created_at", chat_id, a, b)
    lines = []
    for r in rows:
        body = re.sub(r"\s+", " ", mask(r["text"])) if r["text"] else f"[{r['type']}]"
        lines.append(f"{r['created_at'].astimezone(MSK):%d.%m %H:%M} {WHO.get(r['origin'], r['origin'])}: {body[:600]}")
    text = "\n".join(lines)
    return text[-MAX_CHARS:]


SYSTEM = """Ты проверяешь переписку магазина подписок Xbox Game Pass на Avito. Кроме подписок, продавец продаёт игры
(ключи, игры на аккаунт клиента, GTA 6 и др.) — их оплачивают переводом на карту. Найди ИГРЫ, которые клиент купил и
ОПЛАТИЛ в день {day}.

Считай продажей игры, только если:
- клиент хотел купить конкретную игру (не подписку Game Pass, не ПК-подписку, не личный аккаунт),
- ему назвали цену игры и дали реквизиты или ссылку для оплаты,
- оплата была в день {day}: клиент прислал чек/скрин или написал, что оплатил, или продавец подтвердил оплату,
  выдал ключ или инструкцию активации игры.

НЕ продажа: подписка Game Pass Ultimate/Core (консоль, ПК, личный аккаунт), игра в подарок к подписке, вопрос «есть ли
игра в подписке», клиент передумал или не оплатил, оплата была в другой день.
{orders}
Ответь JSON: {{"games": [{{"game": "название игры", "amount": сумма_за_игру_в_рублях_или_null, "why": "коротко,
чем подтверждена оплата"}}]}}. Нет оплаченных игр — {{"games": []}}."""


async def paid_orders(db, chat_id: str, day: date) -> str:
    a = datetime.combine(day, time(0), MSK)
    rows = await db.fetch("SELECT product, months, amount FROM sales.orders WHERE chat_id=$1 AND status='paid' "
                          "AND paid_at >= $2::timestamptz AND paid_at < $2::timestamptz + interval '1 day' AND NOT test", chat_id, a)
    if not rows:
        return ""
    names = {"console": "подписка на консоль", "pc": "подписка на ПК", "personal": "подписка на личный аккаунт"}
    return ("\nВ этот день в чате оплачен заказ подписки через бота (это НЕ игра): "
            + "; ".join(f"{names.get(r['product'], r['product'])} {r['months']} мес за {r['amount']} ₽" for r in rows)
            + ".\n")


def parse_found(data: dict) -> list[dict]:
    out = []
    for g in (data or {}).get("games") or []:
        name = re.sub(r"\s+", " ", str(g.get("game") or "")).strip(" .|")[:80]
        if not name:
            continue
        try:
            amount = int(round(float(g.get("amount")))) if g.get("amount") not in (None, "") else 0
        except (TypeError, ValueError):
            amount = 0
        out.append({"game": name.replace("|", "/"), "amount": max(amount, 0)})
    return out


async def find(db, llm, day: date) -> tuple[list[dict], int]:
    """Игры, проданные за день: [{chat_id, game, amount, cost}], и сколько кандидатов не прочитали (лимит MAX_CHATS)."""
    cands = await candidates(db, day)
    found = []
    for c in cands[:MAX_CHATS]:
        text = await transcript(db, c["chat_id"], day)
        if not text:
            continue
        system = SYSTEM.format(day=f"{day:%d.%m.%Y}", orders=await paid_orders(db, c["chat_id"], day))
        try:
            games = parse_found(await llm.chat_json(system, text, temperature=0, max_tokens=400))
        except Exception as e:
            log.warning("%s: разбор игр не удался — %s", c["chat_id"], e)
            continue
        for g in games:
            found.append({"chat_id": c["chat_id"], **g, "cost": cost_of(g["game"], g["amount"])})
    return found, max(len(cands) - MAX_CHATS, 0)


async def save_found(db, day: date, found: list[dict]) -> None:
    """Черновик дня: найденное заменяет прежний черновик (проверенное владельцем не трогаем)."""
    async with db.acquire() as con, con.transaction():
        await con.execute("DELETE FROM crm.game_sales WHERE day=$1 AND status='draft'", day)
        await con.executemany("INSERT INTO crm.game_sales (day, chat_id, game, amount, cost) VALUES ($1,$2,$3,$4,$5)",
                              [(day, g["chat_id"], g["game"], g["amount"], g["cost"]) for g in found])


async def day_rows(db, day: date) -> list:
    return await db.fetch("SELECT id, chat_id, game, amount, cost, status FROM crm.game_sales WHERE day=$1 ORDER BY id", day)


# ---------- список для владельца: «игра | продали за | купили за | чат» ----------

def chat_ref(chat_id: str | None) -> str:
    return f"https://www.avito.ru/profile/messenger/channel/{chat_id}" if chat_id else ""


SOLD, PAID = "продал клиенту за", "сам заплатил"


def lines(rows) -> str:
    """Строка с подписями — цифры не перепутать; parse берёт из частей только цифры, подписи ему не мешают."""
    return "\n".join(" | ".join(x for x in (r["game"], f"{SOLD} {r['amount'] or '?'}", f"{PAID} {r['cost']}",
                                            chat_ref(r["chat_id"])) if x) for r in rows)


def rub(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " ₽"


def report(day: date, store: str, rows, skipped: int = 0) -> str:
    head = f"🎮 Игры за {day:%d.%m} — {store}\n"
    tail = (f"\n\n⚠ Ещё {skipped} чатов с играми и оплатой не успел прочитать — проверьте сами." if skipped else "")
    if not rows:
        return (head + "В переписке продаж игр не нашёл. Если были — «✏️ Исправить» и пришлите список строками:\n"
                f"игра | {SOLD} … | {PAID} …" + tail)
    sold = sum(r["amount"] or 0 for r in rows)
    bought = sum(r["cost"] for r in rows)
    return (head + f"Нашёл в переписке {len(rows)}: {SOLD} {rub(sold)}, {PAID} примерно {rub(bought)}, "
            f"наценка {rub(sold - bought)}.\n\n" + lines(rows)
            + f"\n\n«{PAID}» бот не знает — это оценка: цена минус наценка 800 ₽ (GTA 6 — 1000 ₽), но наценка не больше "
            "30% цены. «?» — сумму продажи не нашёл.\n✅ Всё верно — в кабинет как есть. ✏️ Исправить — пришлю список, "
            "впишите, сколько заплатили сами, и отправьте." + tail)


EDIT_STEPS = """✏️ Правим игры за {day}. Следующим сообщением пришлю список — по игре в строке:
игра | продал клиенту за … | сам заплатил … | чат

1️⃣ Нажмите на сообщение со списком и держите палец → «Копировать».
2️⃣ Вставьте в поле ввода и поправьте: суммы — цифрами; лишнюю игру — удалите строку; пропущенную — допишите строку
(чат можно не указывать; «сам заплатил» не знаете — не пишите, посчитаю: минус 800, GTA 6 минус 1000, но наценка
не больше 30% цены).
3️⃣ Отправьте список целиком. Продаж не было — пришлите «0».
Пока не нажмёте «✅ Сохранить», ничего не изменится."""

CHAT_RX = re.compile(r"(u2[iu]-[\w~-]+)")


def parse(text: str) -> tuple[list[dict], list[str]]:
    """Список владельца → строки и непонятые строки. «0» / «нет» — продаж не было."""
    rows, errors = [], []
    if re.fullmatch(r"(?i)\s*(0|нет|не было)\s*", text or ""):
        return [], []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        chat = CHAT_RX.search(line)
        parts = [p.strip() for p in CHAT_RX.sub("", re.sub(r"https?://\S+", "", line)).split("|")]
        parts = [p for p in parts if p]
        nums = [re.sub(r"[^\d]", "", p) for p in parts[1:3]]
        if len(parts) < 2 or len(parts) > 3 or not nums[0] or (len(nums) > 1 and not nums[1]):
            errors.append(raw.strip())
            continue
        amount = int(nums[0])
        cost = int(nums[1]) if len(nums) > 1 and nums[1] else cost_of(parts[0], amount)
        if not 0 <= cost <= 1_000_000 or not 0 < amount <= 1_000_000:
            errors.append(raw.strip())
            continue
        rows.append({"game": parts[0][:80], "amount": amount, "cost": cost, "chat_id": chat[1] if chat else None})
    return rows, errors


def describe(rows: list[dict]) -> str:
    if not rows:
        return "Продаж игр за этот день нет."
    sold, bought = sum(r["amount"] for r in rows), sum(r["cost"] for r in rows)
    return (lines(rows) + f"\n\nИтого {len(rows)}: {SOLD} {rub(sold)}, {PAID} {rub(bought)}, "
            f"наценка {rub(sold - bought)}")


async def replace_day(db, day: date, rows: list[dict], who: str) -> None:
    """Исправленный владельцем список — весь день заново, проверено."""
    async with db.acquire() as con, con.transaction():
        await con.execute("DELETE FROM crm.game_sales WHERE day=$1", day)
        await con.executemany(
            "INSERT INTO crm.game_sales (day, chat_id, game, amount, cost, status, checked_by, checked_at) "
            "VALUES ($1,$2,$3,$4,$5,'ok',$6,now())",
            [(day, r["chat_id"], r["game"], r["amount"], r["cost"], who) for r in rows])


async def confirm_day(db, day: date, who: str) -> int:
    r = await db.execute("UPDATE crm.game_sales SET status='ok', checked_by=$2, checked_at=now() "
                         "WHERE day=$1 AND status='draft'", day, who)
    return int(r.split()[-1])
