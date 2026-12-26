"""Бот PS Plus (24.12, Леонид: «мы должны сделать каркас для работы бота автоматической… базовые вещи мы сами можем
ответить: инструкции по входу, что-то продать… список игр из подписки»).

Чат PS — объявление PlayStation (по названию, без Xbox) или клиент сам спросил про PlayStation; дальше чат ведёт этот
модуль, пока клиент не заговорит про Xbox. Свой промпт: прайс и наличие мест из кабинета PS, каталог игр Sony (ps_games),
инструкции и правила из «Прайс и тексты». Счёт и оплата — как у Xbox (sales.orders, product='ps'), выдача после оплаты —
shared/ps_sale.settle (сразу, без Макса). Чего бот не знает или не продаёт — «Уточню и напишу Вам» и Максу в VK.
Xbox-бот (brain) этих чатов не видит."""
import json
import logging
import random
import re
from datetime import datetime, timedelta, timezone

from services.dialog import brain, night, ps_games
from shared import alerts, alfa, platega, ps, ps_sale, sales
from shared.config import STORE

log = logging.getLogger("ps_bot")

PS_TITLE = re.compile(r"(?i)playstation|play\s*station|(?<![a-zа-я])ps\s*[45](?!\d)|ps\s*plus|плейст[еэ]йш")
XBOX = re.compile(r"(?i)xbox|x\s*box|иксбокс|икс\s*бокс|game\s*pass|гейм\s*пасс|геймпасс")
PS_SAID = re.compile(r"(?i)ps\s*plus|пс\s*плюс|playstation|play\s*station|плейст[еэ]йш|плейстей|(?<!\w)psn(?!\w)|"
                     r"ps\s*\+|(?<![a-zа-я])(ps|пс)\s*-?\s*[45](?!\d)|плойк|соньк|"
                     r"подписк\w*\s+(на\s+)?(ps|пс|сони)(?!\w)")
HANDOFF = brain.GOODS_HANDOFF
MONTHS = 12
SHOW = {"main": "основная — предлагать", "alt": "альтернатива", "request": "дешевле — по просьбе"}


def ps_title(title: str | None) -> bool:
    return bool(title and PS_TITLE.search(title) and not XBOX.search(title))


async def route(db, chat_id: str, chat, title: str | None, client_text: str) -> bool:
    """Чат ведёт бот PS? Объявление PlayStation — всегда; иначе — клиент сам заговорил про PlayStation (и помним это
    в dialog.chats.ps_at, пока не заговорит про Xbox) или в чате ждёт оплаты заказ PS."""
    if ps_title(title):
        return True
    x, p = XBOX.search(client_text or ""), PS_SAID.search(client_text or "")
    if x and not p:
        if chat["ps_at"]:
            await db.execute("UPDATE dialog.chats SET ps_at=NULL WHERE chat_id=$1", chat_id)
        return False
    if x and p:   # «играл на пс4, теперь xbox» — чат остаётся у того бота, что его вёл
        return bool(chat["ps_at"])
    if chat["ps_at"] or p:
        return True
    o = await sales.open_order(db, chat_id)
    return bool(o and o["product"] == "ps")


def price_lines(offer: list[dict]) -> str:
    return "\n".join(f"- {r['sku']} | {r['title']} | {int(r['price_rub'])} ₽ | {SHOW.get(r['show'], r['show'])} | "
                     + ("есть место" if r["free"] else "нет места") for r in offer) or "- (прайс пуст)"


def system_prompt(offer: list[dict], tpl: dict, games: list[str], updated: datetime | None) -> str:
    when = updated.astimezone(night.TZ).strftime("%d.%m.%Y") if updated else "—"
    return f"""Ты — продавец магазина {STORE} на Avito, ведёшь чат о подписке PlayStation Plus. Пиши по-русски, на «Вы», коротко (1–4 предложения), дружелюбно, без markdown; эмодзи — изредка. Не говори, что ты бот или нейросеть.

ЧТО ПРОДАЁМ
- PS Plus на украинском аккаунте, 12 месяцев, формат П3: игры скачиваются с нашего аккаунта, играет клиент со своего личного аккаунта (трофеи и сохранения — у него).
- Позиции — только эти, цена за весь срок 12 мес (код | название | цена | показ | наличие):
{price_lines(offer)}
- Сначала узнай консоль: PS4 или PS5 — цены разные, без консоли цену не называй. На вопрос о цене называй все позиции «основная — предлагать» для его консоли, с ценами, и только их. «Дешевле — по просьбе» — только если клиент просит дешевле или сам спрашивает про Extra; «альтернатива» — если спросит про EA Play или другие варианты.
- «нет места» — свободной учётки сейчас нет: цену назвать можно, счёт не выставляй (sku не ставь). Есть такая же позиция с местом — предложи её; клиент готов платить за позицию без места — reply «Уточню и напишу Вам.» и handoff «готов оплатить <позиция>, свободного места нет».
- Тарифы: Extra — каталог игр PS4/PS5 (список ниже); Deluxe — всё из Extra плюс классика PS1/PS2/PSP/PS3 и пробные версии новинок; EA Play — ещё каталог игр EA (EA Sports FC, Battlefield, Need for Speed, It Takes Two и другие).
- До оплаты назови: тариф, консоль, срок 12 мес, сумму, формат (качаете с нашего аккаунта, играете со своего).
- Срок — только 12 месяцев, даже если в объявлении написан другой срок или другая цена. Клиент просит 1, 3, 6 мес и т. п. — сам, без handoff: скажи, что сейчас подписка только на 12 месяцев, и предложи ту же позицию на 12 мес с ценой из списка. Цена — только из списка. Вопрос про срок или цену из объявления — тоже сам, handoff не ставь; почему в объявлении другое, не объясняй и не придумывай («устарела», «ошибка», «акция») — просто скажи, что сейчас так. Handoff только если клиент уже услышал от тебя про 12 месяцев и цену из списка, но отказывается и настаивает на цене из объявления: reply «Уточню и напишу Вам.», handoff «хочет по цене из объявления: <сумма>».
- Не продаём: Essential, EA Play отдельно, П2, Турцию, подписку на личный аккаунт клиента, отдельные игры, пополнение кошелька. На такое — reply «Уточню и напишу Вам.» и handoff.

ВХОД И ИНСТРУКЦИИ
Данные для входа (логин, пароль, резервный код) и инструкцию под консоль клиент получает сразу после оплаты. Вопросы «как войти / как скачать / как играть» — отвечай по инструкции ниже, коротко, по шагам. Логины, пароли и коды сам никогда не пиши и не придумывай.
PS4:
{tpl.get('instr_ps4', '')}
PS5:
{tpl.get('instr_ps5', '')}
Правила для клиента:
{tpl.get('rules', '')}

ИГРЫ
Каталог игр PS Plus Extra и Deluxe (Украина), официальная страница Sony на {when}, {len(games)} игр:
{'; '.join(games) if games else '(список не загружен — про наличие игр: handoff)'}
- Игра есть в списке — она есть и в Extra, и в Deluxe.
- Нет в списке — сейчас её в каталоге нет (каталог меняется каждый месяц). Старая игра PS1/PS2/PSP/PS3 может быть в классике Deluxe — тогда handoff.
- Названия в списке английские, клиенты пишут по-русски и с ошибками — сопоставляй по смыслу. Не уверен — handoff.
- Клиент на PS4, а игра только для PS5 — скажи об этом.

ОПЛАТА
- Клиент выбрал консоль и позицию и готов платить («давайте», «оформляем», «как оплатить») — поставь "sku": код позиции. Реквизиты или ссылку код добавит сразу после твоего текста: ничего о них не пиши («реквизиты придут», «сейчас пришлю» и т. п.).
- Счёт уже выставлен (ЗАКАЗ ниже) — sku не ставь, пока клиент не меняет позицию или не просит реквизиты снова.
- Пишет, что оплатил, или прислал скрин оплаты — "paid": true.

ПОДДЕРЖКА — всегда Максу (handoff): замок на играх, просит код или код не подходит, не активируется как основная, вылетел из аккаунта, сменились данные, возврат денег, жалоба, всё, чего нет в этом промпте. Тогда reply — «Уточню и напишу Вам.»

ОТВЕТ — только JSON: {{"reply": "текст клиенту", "sku": "код" | null, "paid": false, "handoff": null | "кратко для Макса: что нужно"}}"""


def user_message(order, mine: list[dict], history, now: datetime) -> str:
    """Состояние заказа и переписка одним сообщением, как у Xbox-бота (brain.user_prompt): ответы продавца прошлыми
    репликами assistant сбивали режим JSON у DeepSeek — вместо ответа одни пробелы (живой прогон 24.12)."""
    lines = []
    if order:
        lines.append(f"ЗАКАЗ: счёт №{order['id']} выставлен, позиция {order['sku']}, {order['amount']} ₽, "
                     + ("клиент сообщил об оплате — проверяем" if order["status"] == "checking" else "ждём оплату") + ".")
    for o in mine:
        if o["status"] in ("issued", "part_refunded"):
            lines.append(f"Клиенту уже выдано: {o['sku']}, подписка до {o['until']:%d.%m.%Y} — данные и инструкция "
                         "в переписке выше.")
        elif o["status"] == "paid":
            lines.append(f"Оплачен заказ {o['sku']}, место ещё не выдано — выдаёт коллега.")
    head = "\n".join(lines) + "\n\n" if lines else ""
    return (f"{head}ПЕРЕПИСКА (последнее — внизу; время МСК, сейчас {now.astimezone(night.TZ):%d.%m.%Y %H:%M}):\n"
            + "\n".join(brain.history_lines(history))
            + "\n\nОтветь на последнее сообщение клиента. Только JSON по формату из инструкции.")


def parse(raw: str) -> dict:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        raise ValueError("нет JSON")
    d = json.loads(m.group(0))
    if not isinstance(d, dict):
        raise ValueError("не объект")
    return {"reply": str(d.get("reply") or "").strip(), "sku": d.get("sku") or None, "paid": d.get("paid") is True, "handoff": (str(d["handoff"]).strip() or None) if d.get("handoff") else None}


async def ask(dlg, messages: list[dict]) -> dict:
    for attempt in range(2):
        raw = await dlg.llm.chat(messages, json_mode=True, temperature=0.3, max_tokens=1200)
        try:
            return parse(raw)
        except (ValueError, json.JSONDecodeError):
            if attempt:
                raise
            log.warning("ответ нейросети (PS) не разобран — спрашиваю ещё раз: %r", (raw or "")[:200])


async def bill(dlg, chat_id: str, account_id: int, client_id, item: dict):
    """Счёт на позицию: на ИП/Platega — ссылка, иначе реквизиты на карту (как у Xbox, make_order)."""
    db = dlg.db
    mode = "card" if await dlg.link_failed(chat_id) else await dlg.pay_mode()
    ip = sales.ip_mode(client_id, chat_id, mode) if mode != "card" or dlg.alfa else None
    amount = sales.ALFA_TEST_AMOUNT if ip == "test" else int(item["price_rub"])
    order, n, limit = await sales.create_order(db, chat_id, account_id, client_id, "ps", MONTHS, amount, night.TZ, 0,
                                               ip, sales.gate(mode))
    if order["method"] == "ip":
        try:
            order = await (dlg.platega_order(order) if order["pay_gate"] == "platega" else dlg.alfa_order(order))
        except (alfa.AlfaError, platega.PlategaError) as e:   # шлюз недоступен — на карту, чтобы не терять клиента
            gate = sales.GATES[order["pay_gate"]]
            log.error("%s: заказ PS №%d в %s не ушёл: %s", chat_id, order["id"], gate, e)
            await alerts.notify_admins(f"⚠️ {gate}: заказ PS №{order['id']} не создан ({e}) — клиенту реквизиты на "
                                       f"карту.\nЧат: {alerts.chat_url(chat_id)}")
            order, n, limit = await sales.create_order(db, chat_id, account_id, client_id, "ps", MONTHS, amount,
                                                       night.TZ, 0)
    order = await db.fetchrow("UPDATE sales.orders SET sku=$2 WHERE id=$1 RETURNING *", order["id"], item["sku"])
    log.info("%s: заказ PS №%d (%s), %s", chat_id, order["id"], item["sku"], order["bank"])
    if order["method"] == "card" and n > limit:
        await alerts.send_alert(db, f"{alerts.TAG_PAY} · ⚠️ Сегодня уже {n}-й счёт на карту: {sales.ROUNDS} круга по "
                                    f"банкам пройдены. Заказ №{order['id']}, банк {order['bank']}.\n"
                                    f"Чат: {alerts.chat_url(chat_id)}")
    return order


async def handle(dlg, chat_id: str, account_id: int, client: list, history, title: str | None, client_id,
                 now: datetime, delay: tuple[float, float] = (7, 12)) -> None:
    db = dlg.db
    said = " / ".join(dlg.text_of(e) for e in client) if client else ""
    client_text = said or next((m[1] for m in reversed(history) if m[0] == "client"), "")
    await db.execute("UPDATE dialog.chats SET ps_at=now() WHERE chat_id=$1", chat_id)
    # не отправленный ещё ответ устарел — пересоберём с новыми сообщениями (как у Xbox)
    cancelled = await db.fetch("UPDATE gateway.outbox SET status='cancelled' WHERE chat_id=$1 AND status='pending' "
                               "AND reply_to IS NOT NULL RETURNING text", chat_id)
    lost_pay = any("Сумма:" in (r["text"] or "") for r in cancelled)
    if cancelled:
        history = await dlg.history(chat_id)
    order = await sales.open_order(db, chat_id)
    order = order if order and order["product"] == "ps" else None
    if order and client and await dlg.pay_trouble(order, said, history, title):
        return
    attached = any(json.loads(e["payload"]).get("type") not in ("text", None) for e in client)
    async with db.acquire() as con:
        offer = await ps_sale.offer(con)
        mine = await ps_sale.chat_orders(con, chat_id)
        tpl = {r["code"]: r["text"] for r in await con.fetch("SELECT code, text FROM ps.templates")}
    games, updated = await ps_games.load(db)
    tpl = {**ps.TEMPLATES, **{k: v for k, v in tpl.items() if v}}
    d = {"reply": "", "sku": None, "paid": False, "handoff": None}
    if not (attached and order):
        d = await ask(dlg, [{"role": "system", "content": system_prompt(offer, tpl, games, updated)},
                            {"role": "user", "content": user_message(order, mine, history, now)}])
    reply, handoff, text = d["reply"], d["handoff"], ""
    if order and (attached or d["paid"]):   # «оплатил» / скрин: ИП проверит шлюз, карту — Макс кнопкой в VK
        claimed = await sales.claim(db, order["id"])
        text = sales.PAY_CHECKING
        if claimed and order["method"] == "card":
            await dlg.handoff(chat_id, account_id, "payment", "PS Plus: клиент сообщил об оплате", client_text, None,
                              history, title=title, order=claimed, images=[u for e in client if (u := dlg.image_url(e))])
        handoff = None
    elif d["sku"] and not handoff:   # передаём Максу — счёт не выставляем (живой прогон: «на 3 месяца?» + sku)
        item = next((r for r in offer if r["sku"] == d["sku"]), None)
        if not item:
            log.warning("%s: нейросеть выбрала позицию PS не из прайса: %s", chat_id, d["sku"])
            text, handoff = HANDOFF, handoff or f"бот не смог выставить счёт: позиции {d['sku']} нет в прайсе"
        elif not item["free"]:
            text, handoff = HANDOFF, f"клиент готов оплатить {item['title']}, а свободного места нет — добавьте учётку"
        elif not sales.pay_ready():
            text, handoff = "Сейчас пришлю реквизиты для оплаты 🙏", "реквизиты не заданы — выставьте счёт сами"
        elif order and order["status"] == "checking":
            text = reply or sales.PAY_CHECKING
        elif order and order["sku"] == item["sku"] and not (lost_pay or brain.REQ_AGAIN.search(client_text)):
            text = reply   # счёт тот же и уже отправлен — реквизиты не повторяем
        else:
            if not (order and order["sku"] == item["sku"]):
                order = await bill(dlg, chat_id, account_id, client_id, item)
            text = "\n\n".join(x for x in (reply, sales.pay_text(order), sales.pay_after(order)) if x)
    else:
        text = reply
    if handoff and text == reply:   # передаём Максу — клиенту без да/нет (живой прогон: «не оформляем… Уточню»)
        text = HANDOFF
    if not text and client and "?" in client_text:
        text, handoff = HANDOFF, "бот PS не сформировал ответ на вопрос клиента"
    if text:
        base = client[-1]["created_at"] if client else now
        send_after = max(now, base + timedelta(seconds=random.uniform(*delay)))
        said_at = json.loads(client[-1]["payload"]).get("created") if client else None
        reply_to = datetime.fromtimestamp(said_at, timezone.utc) if said_at else base
        await db.execute("INSERT INTO gateway.outbox (account_id, chat_id, text, send_after, reply_to) "
                         "VALUES ($1,$2,$3,$4,$5)", account_id, chat_id, text, send_after, reply_to)
    log.info("%s: PS — ответ готов%s", chat_id, f", передаю человеку: {handoff}" if handoff else "")
    if handoff:
        await dlg.handoff(chat_id, account_id, "nonstandard", f"PS Plus: {handoff}", client_text, None, history,
                          title=title, bot_said=text or None, images=[u for e in client if (u := dlg.image_url(e))])
