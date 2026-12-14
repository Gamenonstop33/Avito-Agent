"""Приём почты на резервные адреса учёток (01.12, Леонид: «при автовыдаче код будет приходить на эти почты, у каждого
купленного аккаунта своя, и система будет отсылать его тому, кому нужно»). Пока только сервер Макса.

Почта домена MAIL_DOMAIN (MX → этот сервер, порт 25 → контейнер MAIL_PORT) принимается и хранится в mail.inbox; чужие
домены — отказ (не пересылаем почту). Код из письма уходит в чат клиента этой учётки, с которым сейчас идёт переписка
(Леонид: «с кем ведётся диалог сейчас») — клиент писал за последние 30 мин; нет такого — Максу в VK. Письма без кода
только хранятся (Леонид). Учётка — по адресу acc<номер>@… или по «резервной почте» в таблице учёток. Учёткам, которые
добавят после запуска, с пустой резервной почтой бот сам ставит acc<номер>@MAIL_DOMAIN (Макс вписывает её в Microsoft).

    python -m services.mailin.main"""
import asyncio
import logging
from datetime import datetime, timezone

from aiosmtpd.smtp import SMTP

from services.mailin import logic
from shared import alerts
from shared.config import env
from shared.db import connect, single_instance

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
        return   # без кода — только храним (Леонид 01.12)
    if not stock:
        await db.execute("UPDATE mail.inbox SET note='учётка не найдена' WHERE id=$1", inbox_id)
        await alerts.send_alert(db, f"🔑 Пришёл код {code} на {rcpt}, а учётки с такой резервной почтой нет в таблице.")
        return
    await deliver(db, inbox_id, stock, code)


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
    cands = await candidates(db, stock)
    pick = logic.pick_chat([(ns, chat, last, n) for ns, chat, last, _, n in cands], datetime.now(timezone.utc))
    if not pick:
        return False
    ns, chat = pick
    account = next(a for n, c, _, a, _ in cands if n == ns and c == chat)
    await db.execute(f"INSERT INTO gateway{ns}.outbox (account_id, chat_id, text) VALUES ($1,$2,$3)",
                     account, chat, logic.code_message(code))
    await db.execute("UPDATE mail.inbox SET sent_ns=$2, sent_chat=$3, sent_at=now() WHERE id=$1", inbox_id, ns, chat)
    log.info("код по учётке %s — в чат %s (магазин %r)", stock, chat, ns)
    return True


async def to_owner(db, inbox_id: int, stock: int, code: str, cands: list) -> None:
    if not cands:   # новая учётка: Макс добавляет резервную почту, Microsoft прислал код подтверждения
        text = (f"🔑 Код для учётки №{stock}: {code}\nКлиентов на ней нет — наверное, вы её настраиваете "
                "(добавляете резервную почту).")
    else:
        links = "\n".join(alerts.chat_url(chat) for _, chat, _, _, _ in cands)
        text = (f"🔑 Код для учётки №{stock}: {code}\nНикто из её клиентов не писал в чат за последние 30 мин — "
                f"передайте код сами.\n{links}")
    await alerts.send_alert(db, text)
    await db.execute("UPDATE mail.inbox SET note='Максу в VK' WHERE id=$1", inbox_id)
    log.info("код по учётке %s — Максу: активного чата нет (%d чатов)", stock, len(cands))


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
