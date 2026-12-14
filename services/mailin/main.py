"""Приём почты на резервные адреса учёток (01.12, Леонид: «при автовыдаче код будет приходить на эти почты, у каждого
купленного аккаунта своя, и система будет отсылать его тому, кому нужно»). Пока только сервер Макса.

Почта домена MAIL_DOMAIN (MX → этот сервер, порт 25 → контейнер MAIL_PORT) принимается и хранится в mail.inbox; чужие
домены — отказ (не пересылаем почту). Код из письма уходит в чат клиента этой учётки, с которым сейчас идёт переписка
(Леонид: «с кем ведётся диалог сейчас») — клиент писал за последние 30 мин; нет такого — Максу в VK. Пишут сразу
несколько клиентов учётки — кто ждёт код, DeepSeek решает по их переписке; ждут несколько — Максу (13.12). Письма без кода
только хранятся (Леонид), кроме смены защитных данных, пароля и приложений — о них сразу алерт Максу (14.12). Учётка —
по адресу acc<номер>@… или по «резервной почте» в таблице учёток. Учёткам, которые добавят после запуска, с пустой резервной почтой бот сам ставит acc<номер>@MAIL_DOMAIN (Макс вписывает её в Microsoft).

    python -m services.mailin.main"""
import asyncio
import json
import logging
from datetime import datetime, timezone

from aiosmtpd.smtp import SMTP

from services.mailin import logic
from shared import alerts
from shared.config import env
from shared.db import connect, single_instance
from shared.llm import LLM

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("mailin")

DOMAIN = env("MAIL_DOMAIN", "codes.podpiskatut.store").lower()
NSS = [x.strip() for x in env("MAIL_NS", ",2").split(",")]   # магазины в этой базе: "" — основной, "2" — второй
PORT = int(env("MAIL_PORT", "2525"))
FILL_EVERY = 60   # Макс добавил учётку (NocoDB или VK) — адрес в «Резервной почте» через минуту

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS mail;
CREATE TABLE IF NOT EXISTS mail.inbox (
    id          bigserial PRIMARY KEY,
    received_at timestamptz NOT NULL DEFAULT now(),
    rcpt        text NOT NULL,
    mail_from   text,
    subject     text,
    body        text,
    code        text,
    stock_id    bigint,          -- учётка (sales.accounts.id)
    sent_ns     text,            -- магазин чата: '' — основной, '2' — второй
    sent_chat   text,            -- куда ушёл код
    sent_at     timestamptz,
    note        text             -- «Максу в VK», «учётка не найдена» …
);
CREATE INDEX IF NOT EXISTS inbox_stock_idx ON mail.inbox (stock_id, received_at);
CREATE TABLE IF NOT EXISTS mail.settings (key text PRIMARY KEY, value text NOT NULL);
"""


class Handler:
    def __init__(self, db):
        self.db = db

    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        if not address.lower().endswith("@" + DOMAIN):
            return "550 5.7.1 Relaying denied"
        if len(envelope.rcpt_tos) >= 20:
            return "452 4.5.3 Too many recipients"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        try:
            sender, subject, text = logic.text_of(envelope.original_content or envelope.content)
            code = logic.find_code(subject, text)
            for rcpt in envelope.rcpt_tos:
                await take(self.db, rcpt.lower(), sender or envelope.mail_from, subject, text, code)
        except Exception:
            log.exception("письмо не обработано")
            return "451 4.3.0 Try again later"
        return "250 OK"


async def take(db, rcpt: str, sender: str, subject: str, text: str, code: str | None) -> None:
    stock = logic.stock_id(rcpt) or await db.fetchval(
        "SELECT id FROM sales.accounts WHERE lower(btrim(recovery_email)) = $1 ORDER BY id DESC LIMIT 1", rcpt)
    if stock and not await db.fetchval("SELECT 1 FROM sales.accounts WHERE id=$1", stock):
        stock = None
    inbox_id = await db.fetchval(
        "INSERT INTO mail.inbox (rcpt, mail_from, subject, body, code, stock_id) VALUES ($1,$2,$3,$4,$5,$6) RETURNING id",
        rcpt, sender[:300], subject[:500], text[:20000], code, stock)
    log.info("письмо №%s на %s (учётка %s): %s%s", inbox_id, rcpt, stock, subject[:80], " — код" if code else "")
    if not code:
        event = logic.security_event(sender, subject, text)
        if event:   # 14.12: смена защитных данных, пароля, приложения — Максу сразу (раньше только хранили)
            try:    # письмо уже сохранено: сбой алерта не должен вернуть 451 — Microsoft прислал бы его ещё раз
                await security_alert(db, inbox_id, stock, rcpt, event)
            except Exception:
                log.exception("письмо №%s: алерт о безопасности учётки %s не ушёл", inbox_id, stock)
        return   # прочие письма без кода — только храним (Леонид 01.12)
    if not stock:
        await db.execute("UPDATE mail.inbox SET note='учётка не найдена' WHERE id=$1", inbox_id)
        await alerts.send_alert(db, f"🔑 Пришёл код {code} на {rcpt}, а учётки с такой резервной почтой нет в таблице.")
        return
    await deliver(db, inbox_id, stock, code)


async def security_alert(db, inbox_id: int, stock: int | None, rcpt: str, event: str) -> None:
    """Учётку могут увести: Максу — что случилось и чаты её клиентов (кто из них мог это сделать)."""
    chats = [c[1] for c in await candidates(db, stock)] if stock else []
    text = (f"🚨 Учётка {f'№{stock}' if stock else rcpt}: {event}.\n"
            "Если это не Вы — зайдите в учётку (account.live.com → Безопасность) и уберите чужое."
            + ("\nКлиенты учётки:\n" + "\n".join(alerts.chat_url(c) for c in chats) if chats else ""))
    await alerts.send_alert(db, text[:3500])
    await db.execute("UPDATE mail.inbox SET note=$2 WHERE id=$1", inbox_id, f"Максу в VK: {event}"[:500])
    log.warning("письмо №%s, учётка %s: %s — Максу", inbox_id, stock, event)


async def candidates(db, stock: int) -> list[tuple[str, str, datetime | None, int, int]]:
    """Чаты клиентов учётки во всех магазинах: места «Основа»/«Доп» в таблице, оплаченные заказы бота со склада и
    покупки по истории с этим логином, у которых не кончился срок; у каждого — когда клиент писал последний раз."""
    # ссылку на чат вписывают и в поле клиента места (01.12: тест на №2024 — ссылка в «Основа — клиент», чат пуст)
    acc = await db.fetchrow("SELECT slot1_chat, slot2_chat, slot1_client, slot2_client, slot3_client, login, email "
                            "FROM sales.accounts WHERE id=$1", stock)
    slots = {logic.chat_id(acc[f]) for f in ("slot1_chat", "slot2_chat", "slot1_client", "slot2_client",
                                             "slot3_client")} - {None}
    logins = [x.lower() for x in (acc["login"], acc["email"]) if x]
    out = []
    for ns in NSS:
        g, s, c = "gateway" + ns, "sales" + ns, "crm" + ns
        ids = set(slots)
        ids |= {r["chat_id"] for r in await db.fetch(
            f"SELECT chat_id FROM {s}.orders WHERE stock_id=$1 AND status='paid' AND NOT test "
            "AND (expires_at IS NULL OR expires_at > now())", stock)}
        if logins:
            ids |= {r["chat_id"] for r in await db.fetch(
                f"SELECT chat_id FROM {c}.purchases WHERE lower(btrim(login)) = ANY($1::text[]) "
                "AND (expires_at IS NULL OR expires_at > now())", logins)}
        for r in await db.fetch(
                f"SELECT ch.id, ch.account_id, (SELECT max(m.created_at) FROM {g}.messages m WHERE m.chat_id = ch.id "
                f"AND m.origin = 'client') AS last, (SELECT count(*) FROM {g}.messages m WHERE m.chat_id = ch.id "
                f"AND m.origin = 'client' AND m.created_at > now() - $2::interval) AS n "
                f"FROM {g}.chats ch WHERE ch.id = ANY($1::text[])", list(ids), logic.ACTIVE):
            out.append((ns, r["id"], r["last"], r["account_id"], r["n"]))
    return out


WAIT, RETRY = 300, 20   # клиенты учётки есть, но никто не пишет — ждём до 5 мин (письмо часто быстрее «код» в чат)
_waiting: set = set()


async def deliver(db, inbox_id: int, stock: int, code: str, wait: float = WAIT, retry: float = RETRY) -> None:
    """Код — клиенту учётки, который сейчас пишет в чат. Клиенты есть, но никто не писал — ждём до wait секунд
    (02.12: клиента просят написать «код» и выбрать отправку на почту, письмо может опередить сообщение), потом
    владельцу в VK. Ожидание — отдельной задачей: приём почты не держим."""
    if await send_to_active(db, inbox_id, stock, code):
        return
    cands = await candidates(db, stock)
    if cands and wait > 0:
        task = asyncio.create_task(wait_active(db, inbox_id, stock, code, wait, retry))
        _waiting.add(task)
        task.add_done_callback(_waiting.discard)
        return
    await to_owner(db, inbox_id, stock, code, cands)


async def wait_active(db, inbox_id: int, stock: int, code: str, wait: float, retry: float) -> None:
    left = wait
    try:
        while left > 0:
            await asyncio.sleep(min(retry, left))
            left -= retry
            if await send_to_active(db, inbox_id, stock, code):
                return
        await to_owner(db, inbox_id, stock, code, await candidates(db, stock))
    except Exception:
        log.exception("код по учётке %s не доставлен", stock)


async def send_to_active(db, inbox_id: int, stock: int, code: str) -> bool:
    """True — код ушёл клиенту или Максу; False — пока некому, ждём."""
    cands = await candidates(db, stock)
    now = datetime.now(timezone.utc)
    alive = logic.live([(ns, chat, last, n) for ns, chat, last, _, n in cands], now)
    if len(alive) >= 2:
        return await by_context(db, inbox_id, stock, code, cands, alive, now)
    pick = logic.pick_chat([(ns, chat, last, n) for ns, chat, last, _, n in cands], now)
    if not pick:
        return False
    await send_code(db, inbox_id, stock, code, cands, *pick)
    return True


async def send_code(db, inbox_id: int, stock: int, code: str, cands: list, ns: str, chat: str, why: str = "") -> None:
    _asked.pop(inbox_id, None)
    account = next(a for n, c, _, a, _ in cands if n == ns and c == chat)
    await db.execute(f"INSERT INTO gateway{ns}.outbox (account_id, chat_id, text) VALUES ($1,$2,$3)",
                     account, chat, logic.code_message(code))
    await db.execute("UPDATE mail.inbox SET sent_ns=$2, sent_chat=$3, sent_at=now(), note=$4 WHERE id=$1",
                     inbox_id, ns, chat, f"DeepSeek: {why}"[:500] if why else None)
    log.info("код по учётке %s — в чат %s (магазин %r)%s", stock, chat, ns, f": {why}" if why else "")


_llm: LLM | None = None
_asked: dict = {}   # письмо → (подпись переписки, кто ждёт, почему): пока никто не написал нового — повторно не спрашиваем


async def chat_context(db, ns: str, chat: str, stock: int, now: datetime) -> dict:
    msgs = await db.fetch(f"SELECT created_at, origin, type, text FROM gateway{ns}.messages WHERE chat_id=$1 "
                          "AND created_at > $2 AND deleted_at IS NULL ORDER BY created_at DESC LIMIT 25",
                          chat, now - logic.HISTORY)
    return {"msgs": [(m["created_at"], m["origin"], m["type"], m["text"]) for m in reversed(msgs)],
            "got": await db.fetchval(f"SELECT max(paid_at) FROM sales{ns}.orders WHERE chat_id=$1 AND stock_id=$2 "
                                     "AND status='paid'", chat, stock),
            "code_sent": await db.fetchval("SELECT max(sent_at) FROM mail.inbox WHERE stock_id=$1 AND sent_ns=$2 "
                                           "AND sent_chat=$3", stock, ns, chat),
            "wait": await db.fetchval(f"SELECT code_wait_at FROM dialog{ns}.chats WHERE chat_id=$1 "
                                      "AND code_wait_at > now() - interval '1 hour'", chat)}


async def ask_waiting(chats: list[dict], now: datetime) -> tuple[list[int], str]:
    global _llm
    _llm = _llm or LLM(timeout=20, tries=1, backup=True)
    answer = json.loads(await _llm.chat([{"role": "system", "content": logic.WAIT_SYSTEM},
                                         {"role": "user", "content": logic.wait_prompt(chats, now)}],
                                        json_mode=True, temperature=0, max_tokens=300))
    return logic.waiting_from(answer, len(chats))


async def by_context(db, inbox_id: int, stock: int, code: str, cands: list, alive: list, now: datetime) -> bool:
    """Пишут сразу несколько клиентов учётки: ждёт один — ему, несколько — Максу, никто — ждём (вдруг сейчас напишет
    «код»; через WAIT — Максу). DeepSeek не ответил — сразу Максу: код живёт недолго."""
    sig = tuple(sorted((ns, chat, last) for ns, chat, last, _ in alive))
    prev = _asked.get(inbox_id)
    if prev and prev[0] == sig:
        waiting, why = prev[1], prev[2]
    else:
        try:
            waiting, why = await ask_waiting([await chat_context(db, ns, chat, stock, now) for ns, chat, _, _ in alive],
                                             now)
        except Exception as e:
            log.exception("код по учётке %s: DeepSeek не разобрал переписку", stock)
            await to_owner(db, inbox_id, stock, code, cands, why=f"Пишут сразу {len(alive)} клиента учётки, а разобрать "
                           f"переписку не вышло ({type(e).__name__})", chats=[c[1] for c in alive])
            return True
        _asked[inbox_id] = (sig, waiting, why)
        log.info("код по учётке %s: пишут %d, ждут %s — %s", stock, len(alive),
                 [alive[i][1] for i in waiting] or "никто", why)
    if len(waiting) == 1:
        ns, chat = alive[waiting[0]][:2]
        await send_code(db, inbox_id, stock, code, cands, ns, chat, why)
        return True
    if waiting:
        await to_owner(db, inbox_id, stock, code, cands, why=f"Код ждут сразу {len(waiting)} клиента учётки ({why})",
                       chats=[alive[i][1] for i in waiting])
        return True
    return False


async def to_owner(db, inbox_id: int, stock: int, code: str, cands: list, why: str = "",
                   chats: list[str] | None = None) -> None:
    """why — почему не отдали сами (ждут несколько / DeepSeek не ответил / никто не ждёт); chats — чьи ссылки дать."""
    asked = _asked.pop(inbox_id, None)
    if not why and asked:   # ждали WAIT: писали несколько, но по переписке код никто не ждал
        why = f"Пишут несколько клиентов учётки, но по переписке код никто не ждёт ({asked[2]})"
    if not cands:   # новая учётка: Макс добавляет резервную почту, Microsoft прислал код подтверждения
        text = (f"🔑 Код для учётки №{stock}: {code}\nКлиентов на ней нет — наверное, вы её настраиваете "
                "(добавляете резервную почту).")
    else:
        links = "\n".join(alerts.chat_url(chat) for chat in (chats or [c[1] for c in cands]))
        text = (f"🔑 Код для учётки №{stock}: {code}\n"
                + (why or "Никто из её клиентов не писал в чат за последние 30 мин")
                + f" — передайте код сами.\n{links}")
    await alerts.send_alert(db, text[:3500])
    await db.execute("UPDATE mail.inbox SET note=$2 WHERE id=$1", inbox_id, ("Максу в VK: " + why if why else
                                                                             "Максу в VK")[:500])
    log.info("код по учётке %s — Максу: %s (%d чатов)", stock, why or "активного чата нет", len(cands))


async def fill_addresses(db) -> None:
    """Учёткам, добавленным после запуска службы, с пустой резервной почтой — acc<номер>@MAIL_DOMAIN. Старым не
    ставим: в Microsoft у них другая резервная почта, а её видит клиент ПК при выдаче (sales.issue_messages)."""
    start = await db.fetchval("SELECT value FROM mail.settings WHERE key='fill_from_id'")
    if start is None:
        start = await db.fetchval("SELECT coalesce(max(id), 0) + 1 FROM sales.accounts")
        await db.execute("INSERT INTO mail.settings (key, value) VALUES ('fill_from_id', $1) ON CONFLICT DO NOTHING",
                         str(start))
        log.info("адреса acc<номер>@%s — учёткам с номера %s", DOMAIN, start)
    done = await db.execute("UPDATE sales.accounts SET recovery_email = 'acc' || id || '@' || $1 "
                            "WHERE id >= $2 AND coalesce(btrim(recovery_email), '') = ''", DOMAIN, int(start))
    if done != "UPDATE 0":
        log.info("резервная почта проставлена: %s", done)


async def main() -> None:
    db = await connect(SCHEMA)
    lock = await single_instance(db, "mailin")
    server = await asyncio.get_running_loop().create_server(
        lambda: SMTP(Handler(db), hostname=DOMAIN, data_size_limit=2_000_000, enable_SMTPUTF8=True),
        host="0.0.0.0", port=PORT)
    log.info("принимаю почту для @%s на порту %s", DOMAIN, PORT)
    try:
        while True:
            try:
                await fill_addresses(db)
            except Exception:
                log.exception("резервные почты не проставлены")
            await asyncio.sleep(FILL_EVERY)
    finally:
        server.close()
        await lock.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
