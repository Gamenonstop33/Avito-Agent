"""owner-bot: бот сообщества VK для Макса (owner) и Леонида (admin).

Запуск: python -m services.owner_bot.main
Всё через кнопки: показать прайс, изменить прайс (скопировал → поправил → прислал → подтвердил).
"""
import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from services.broadcast.worker import SCHEMA as BROADCAST_SCHEMA
from services.dialog import brain, night
from services.dialog import lessons as lesson_rules
from services.dialog.worker import SCHEMA as DIALOG_SCHEMA
from services.owner_bot import issue
from services.owner_bot.broadcast_flow import BroadcastFlow
from shared import alerts, catalog, debt, games, replace, sales
from shared.avito import AvitoClient, AvitoError, item_id
from shared.config import NS, RULES_FROM, STORE, env
from shared.db import connect, single_instance
from shared.llm import LLM
from shared.vk import VK, button, keyboard, payload_cmd

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("owner_bot")

MENU = keyboard([
    [button("📋 Показать прайс", "price_show", "primary"), button("🎮 Игры", "games_menu", "primary"),
     button("🔁 Замены", "repl_menu", "primary")],
    [button("✏️ Изменить прайс", "price_edit", "positive")],
    [button("📣 Рассылки", "bc_menu", "primary"), button("🎁 Подарки", "gift_menu", "primary")],
    [button("🔑 Выдать учётку", "issue", "positive"), button("🤖 Автовыдача", "auto_menu", "primary")],
    [button("📦 Аккаунты", "stock_menu", "primary"), button("💳 Способ оплаты", "pay_menu", "primary")],
    *([] if RULES_FROM else [[button("✍️ Добавить правило", "rule_add", "positive")]]),   # правила — у RULES_FROM
    [button("⛔ Стоп Агент", "agent_stop", "negative"), button("▶️ Старт Агент", "agent_start", "positive")],
    [button("🔔 Алерты вкл/выкл", "alerts"), button("❓ Помощь", "help")],
])
REQ_STEPS = """✏️ Меняем реквизиты карт. Следующим сообщением пришлю текущий список — по банку в строке:
Банк | номер | получатель

1️⃣ Нажмите на сообщение со списком и держите палец → «Копировать».
2️⃣ Вставьте в поле ввода и поправьте: номер или получателя — в строке банка; банк отлетел — удалите строку; новый — \
добавьте строку. Порядок строк — порядок, в котором бот даёт банки по кругу.
3️⃣ Отправьте список целиком. Пока не нажмёте «✅ Сохранить», ничего не изменится."""
CANCEL = keyboard([[button("❌ Отмена", "cancel", "negative")]])
CONFIRM = keyboard([[button("✅ Сохранить", "price_save", "positive"), button("❌ Отмена", "cancel", "negative")]],
                   inline=True)

HELP = """Это пульт управления ботом """ + STORE + """.

📋 Показать прайс — пришлю цены, которые сейчас называет бот клиентам.
✏️ Изменить прайс — пришлю прайс и объясню, как его поправить.
📣 Рассылки — написать клиентам: описываете словами кому, присылаете текст, бот сам рассылает понемногу (до 40 в день).
🎁 Подарки — список игр в подарок (бот присылает клиенту на выбор) и игры для розыгрыша.
🔁 Замены — кому кончается учётка (сейчас и за неделю): нажмите на клиента — подберу учётку на остаток срока, впишу в таблицу и отправлю клиенту данные. Список приходит и сам, утром в 10:00.
🎮 Игры — продажи игр за последние дни: бот каждое утро в 10:00 сам присылает список за вчера (нашёл в переписке); здесь можно открыть любой из 7 дней, подтвердить или исправить.
🔑 Выдать учётку — подключаете клиента сами: пришлите ссылку на чат, приставка или ПК и срок — выдам учётку по нашим правилам, впишу в таблицу, клиенту отправлю шаги и инструкцию, Вам — данные учётки.
📦 Аккаунты — склад учёток: сколько свободно, добавить, списать. На консольную учётку — два клиента.
🤖 Автовыдача — после оплаты бот сам выдаёт учётку: с логином и паролем клиенту или с входом по коду (входите Вы); ВЫКЛ — учётку выдаёте Вы.
💳 Способ оплаты — микс (до 6 мес на ИП, от 8 мес на карты), только ИП, только Platega (ссылка СБП QR) или только карты. По ссылке СБП бот сам видит оплату и выдаёт учётку. Там же «✏️ Изменить реквизиты карт» — банки, номера и получатели для переводов.
✍️ Добавить правило — напишите своими словами, как бот должен поступать; покажу формулировку, после «Сохранить» бот сразу ей следует. Готовый текст для клиента (инструкцию, шаги) пришлите целиком — бот будет отправлять его слово в слово.
⛔ Стоп Агент — бот сразу перестаёт отвечать в Avito (рассылки и автопостинг работают). ▶️ Старт Агент — включить снова.
🔔 Алерты — включить/выключить уведомления «нужен человек» (оплата, вопросы, картинки).

Когда боту нужен человек (оплата, скидка, спорный вопрос), придёт уведомление с кнопками:
✍️ Ответить клиенту — напишите ответ здесь, я сразу отправлю его в Avito;
✅ Отправить вариант бота — если бот предложил хороший ответ;
▶️ Пусть бот ответит сам — бот ответит и продолжит диалог.
Можно просто ответить на уведомление (свайп влево) — это тоже уйдёт клиенту.
Ваши ответы бот запоминает и в похожих случаях дальше отвечает так же сам.

Кнопки внизу экрана. Если их не видно — нажмите на значок ⌨ рядом с полем ввода."""
RULES_RO = (f"📚 Правила бота и база знаний — общие с магазином {RULES_FROM}: приходят оттуда сами раз в 15 минут, "
            "здесь их не меняют. Нужно новое правило — напишите Леониду." if RULES_FROM else "")
if RULES_FROM:   # 19.11, XBOXGARANT: правила и база знаний — с сервера Макса (scripts/rules_sync.sh)
    HELP = re.sub(r"(?m)^✍️ Добавить правило.*$", RULES_RO, HELP).replace(
        "Ваши ответы бот запоминает и в похожих случаях дальше отвечает так же сам.\n", "")

EDIT_STEPS = """✏️ Меняем прайс. Следующим сообщением пришлю текущий прайс.

1️⃣ Нажмите на сообщение с прайсом и держите палец → «Копировать».
2️⃣ Нажмите на поле ввода внизу → «Вставить».
3️⃣ Поменяйте нужные цифры. Всё остальное оставьте как есть.
   • убрать срок — сотрите эту строку целиком;
   • добавить срок — допишите строку так же: 9 мес — 2600₽
4️⃣ Отправьте мне.

Я покажу, что поменяется, и спрошу подтверждение. Пока не нажмёте «✅ Сохранить» — ничего не изменится.
Передумали — нажмите «❌ Отмена»."""

NOT_A_PRICE = """🤔 Не нашёл в сообщении цен.

Нужно прислать прайс целиком: скопируйте сообщение с прайсом выше, поменяйте цифры и отправьте.
Строки с ценами должны выглядеть так: 6 мес — 2290₽

Или нажмите «❌ Отмена»."""


def clash_text(rows: list) -> str:
    """Проверка нашла, что правило спорит с действующими (lessons.check); 03.11: «ошибка сети» спутала с «без
    интернета» и выключила бы чужое правило — теперь решает владелец."""
    lines = [f"{f'{i}. ' if len(rows) > 1 else ''}«{o['rule']}»" for i, o in enumerate(rows, 1)]
    return "⚠️ Похоже, спорит с действующим:\n" + "\n".join(lines)


@dataclass
class Session:
    mode: str = "menu"             # menu | await_price | await_confirm | await_reply
    changes: list = field(default_factory=list)
    handoff_id: int | None = None
    bc_filter_text: str | None = None   # рассылка в процессе создания
    bc_filter: object = None
    bc_audience: object = None
    bc_message: str | None = None
    bc_topic: str | None = None
    bc_topics: list = field(default_factory=list)
    bc_kind: str | None = None          # None — обычная; renew / invite / unfinished — из утренней сводки
    tpl: str | None = None              # «🎁 Подарки»: какой текст правим (catalog.TEMPLATES) и новый вариант
    tpl_text: str | None = None
    stock_rows: list = field(default_factory=list)   # «📦 Аккаунты»: разобранные строки до «Сохранить»
    rule_id: int | None = None          # ✏️ правило: какое правим и вариант по мысли владельца
    rule_text: str | None = None
    rule_off: list = field(default_factory=list)   # действующие, похожие на противоречие: выключает владелец (03.11)
    banks: list = field(default_factory=list)      # «Изменить реквизиты карт»: разобранный список до «Сохранить»
    games_day: date | None = None                  # утренний список игр (06.12): какой день правим и новый список
    games_rows: list = field(default_factory=list)
    repl: tuple | None = None                      # «🔁 Замены» (06.12): какое место меняем (учётка, место) и чат
    repl_chat: str | None = None


class OwnerBot:
    def __init__(self, db, vk: VK):
        self.db, self.vk = db, vk
        self.sessions: dict[int, Session] = {}
        self.bc = None  # BroadcastFlow, подключается в main
        self.llm = None

    async def to_bot(self, chat_id: str, account_id: int, answer_now: bool, assist: bool = False) -> None:
        await self.db.execute("UPDATE dialog.chats SET state='bot', handoff_reason=NULL, updated_at=now() "
                              "WHERE chat_id=$1", chat_id)
        # чат снова у бота — висящие случаи закрыты, иначе ночью придёт повтор и «ответим утром»
        await self.db.execute("UPDATE dialog.handoffs SET status='resumed' WHERE chat_id=$1 "
                              "AND status IN ('open','info','deferred')", chat_id)
        if answer_now:  # dialog увидит событие и ответит на последнее сообщение клиента
            await self.db.execute("INSERT INTO gateway.events (account_id, chat_id, kind, payload) "
                                  "VALUES ($1,$2,'resume',$3::jsonb)", account_id, chat_id,
                                  '{"assist": true}' if assist else "{}")

    async def assist(self, say, chat_id: str, mode: str, who: str) -> None:
        """«ассистент» из VK — чат у бота, он сразу отвечает на последнее сообщение клиента; «стоп ассистент» —
        бот молчит, пока не скажут «ассистент» (в Avito или здесь)."""
        account_id = await self.db.fetchval("SELECT account_id FROM dialog.chats WHERE chat_id=$1", chat_id)
        if not account_id:
            return await say("Не нашёл этот чат — бот в нём ещё не отвечал.", MENU)
        if mode == "on":
            await self.to_bot(chat_id, account_id, answer_now=True, assist=True)
            log.info("%s: «ассистент» из VK (%s)", chat_id, who)
            return await say(f"▶️ Чат у бота — он сейчас ответит клиенту.\n{chat_url(chat_id)}", MENU)
        await self.db.execute("UPDATE dialog.chats SET state='human', handoff_reason='stopped', owner_at=now(), "
                              "handoff_at=now(), updated_at=now() WHERE chat_id=$1", chat_id)
        await self.db.execute("UPDATE gateway.outbox SET status='cancelled', error='стоп ассистент' "
                              "WHERE chat_id=$1 AND status='pending' AND NOT broadcast", chat_id)
        log.info("%s: «стоп ассистент» из VK (%s)", chat_id, who)
        return await say(f"⏸ Бот в этом чате молчит, пока не напишете «ассистент».\n{chat_url(chat_id)}", MENU)

    async def answer(self, say, h, text: str, who: str) -> None:
        """Ответ Макса из VK → сразу в Avito; случай сохраняется как пример для бота."""
        await self.db.execute("INSERT INTO gateway.outbox (account_id, chat_id, text) VALUES ($1,$2,$3)",
                              h["account_id"], h["chat_id"], text)
        await self.db.execute("UPDATE dialog.handoffs SET owner_answer=$2, answered_by=$3, answered_at=now(), "
                              "status='answered' WHERE id=$1", h["id"], text, who)
        await self.to_bot(h["chat_id"], h["account_id"], answer_now=False)
        await say("✅ Отправлено клиенту в Avito. Бот продолжит диалог сам и запомнит, как Вы ответили.",
                  keyboard([[button("⏸ Оставить чат мне", f"keep:{h['id']}")]], inline=True))

    async def ensure_chat(self, chat_id: str) -> bool:
        """Чат есть в базе; нет (свежий, бот его ещё не видел) — берём клиента и объявление из Avito, как gateway."""
        if await self.db.fetchval("SELECT 1 FROM gateway.chats WHERE id=$1", chat_id):
            return True
        me = await self.db.fetchval("SELECT user_id FROM gateway.accounts ORDER BY user_id LIMIT 1")
        av = AvitoClient(env("AVITO_CLIENT_ID"), env("AVITO_CLIENT_SECRET"))
        try:
            chat = await av.chat(me, chat_id)
        except AvitoError as e:
            log.warning("выдача учётки: чат %s не найден в Avito: %s", chat_id, e)
            return False
        finally:
            await av.close()
        item = (chat.get("context") or {}).get("value") or {}
        client = next((u for u in chat.get("users", []) if u.get("id") != me), {})
        await self.db.execute(
            "INSERT INTO gateway.chats (id, account_id, item_title, item_url, client_name, client_id, item_id) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (id) DO NOTHING",
            chat_id, me, item.get("title"), item.get("url"), client.get("name"), client.get("id"), item_id(item))
        return True

    async def payment(self, say, h, ok: bool, who: str) -> None:
        """Макс проверил поступление: пришла — выдаём аккаунт, не пришла — просим клиента проверить реквизиты."""
        order = await sales.open_order(self.db, h["chat_id"])
        if not order or order["status"] != "checking":
            return await say("Этот заказ уже обработан 👌", MENU)

        async def send(text: str) -> None:
            await self.db.execute("INSERT INTO gateway.outbox (account_id, chat_id, text) VALUES ($1,$2,$3)",
                                  h["account_id"], h["chat_id"], text)

        if not ok:
            if not await sales.reject(self.db, order["id"]):   # шлюз ИП успел подтвердить оплату
                return await say("Этот заказ уже обработан 👌", MENU)
            await send(sales.PAY_NOT_FOUND.format(req=sales.pay_text(order)))
            await self.to_bot(h["chat_id"], h["account_id"], answer_now=False)
            return await say("↩️ Попросил клиента проверить реквизиты и оплату. Чат снова у бота.", MENU)
        order, stock, lines = await sales.settle(self.db, order["id"], who, told=True)
        await self.db.execute("UPDATE dialog.handoffs SET status='answered', answered_by=$2, answered_at=now() "
                              "WHERE id=$1", h["id"], who)
        if lines is None:   # оплату на ИП в эту же секунду подтвердил шлюз — клиенту уже всё отправлено
            return await say("Этот заказ уже обработан 👌", MENU)
        if stock:   # учётка выдана — дальше ведёт бот, человек нужен только для входа по коду
            await self.to_bot(h["chat_id"], h["account_id"], answer_now=False)
            lines.append("Чат ведёт бот. Пришлёт клиент код или попросит код с почты — придёт уведомление.")
            kb = alerts.issued_keyboard(h["id"], order["id"] if order["product"] == "console"
                                        and not order["connected_at"] else None, order["slot"])
        else:
            lines.append("Чат за Вами; когда закончите — «Вернуть боту».")
            kb = alerts.resume_keyboard(h["id"])
        await say("\n".join(lines), kb)

    async def on_message(self, msg: dict, who: str) -> None:
        peer, uid = msg["peer_id"], msg["from_id"]
        s = self.sessions.setdefault(uid, Session())
        cmd, text = payload_cmd(msg), (msg.get("text") or "").strip()
        say = lambda t, kb=None: self.vk.send(peer, t, kb)  # noqa: E731

        # «ассистент <ссылка на чат>» / «стоп ассистент <ссылка>» — как кодовые слова в Avito (владелец 11.11)
        if not cmd and (m := re.match(r"(?i)^\W*(стоп\W+)?ассистент\b.*?(u2i-[\w~-]+)", text, re.S)):
            return await self.assist(say, m.group(2), "off" if m.group(1) else "on", who)
        if not cmd and brain.assist_cmd(text):
            return await say("Пришлите вместе со ссылкой на чат Avito: «ассистент ссылка» — чат у бота, "
                             "«стоп ассистент ссылка» — бот в этом чате молчит.", MENU)
        if cmd in ("cancel", "start") or text.lower() in ("отмена", "начать", "меню", "start"):
            self.sessions[uid] = Session()
            return await say("Хорошо, ничего не меняю. Выберите действие кнопкой внизу 👇" if cmd == "cancel"
                             else HELP, MENU)
        # ---- ответы по спорным ситуациям ----
        if cmd and ":" in cmd and cmd.split(":")[0] in ("reply", "draft", "resume", "keep", "payok", "payno"):
            action, hid = cmd.split(":", 1)
            h = await self.db.fetchrow("SELECT * FROM dialog.handoffs WHERE id=$1", int(hid))
            if not h:
                return await say("Не нашёл этот случай 🤷", MENU)
            if action in ("payok", "payno"):
                return await self.payment(say, h, action == "payok", who)
            if action == "reply":
                s.mode, s.handoff_id = "await_reply", h["id"]
                return await say(f"✍️ Напишите ответ клиенту одним сообщением — я сразу отправлю его в Avito.\n\n"
                                 f"Клиент писал: «{(h['client_text'] or '')[:300]}»", CANCEL)
            if action == "draft":
                if not h["bot_draft"]:
                    return await say("У бота не было своего варианта.", MENU)
                return await self.answer(say, h, h["bot_draft"], who)
            if action == "resume":
                await self.to_bot(h["chat_id"], h["account_id"], answer_now=True)
                await self.db.execute("UPDATE dialog.handoffs SET status='resumed', answered_by=$2, answered_at=now() "
                                      "WHERE id=$1 AND status='open'", h["id"], who)
                return await say("▶️ Хорошо, бот сейчас сам ответит клиенту и продолжит диалог.", MENU)
            if action == "keep":
                await self.db.execute("UPDATE dialog.chats SET state='human', owner_at=now(), updated_at=now() "
                                      "WHERE chat_id=$1", h["chat_id"])
                return await say("⏸ Чат за Вами, бот молчит. Новые сообщения клиента пришлю сюда — отвечайте прямо "
                                 "из VK или в Avito. Напишете в Avito — через 10 мин после Вашего последнего сообщения "
                                 "(у клиента действует подписка или покупка игры — через час) бот снова ведёт чат. Не пишете, а клиент ждёт час — напишу ему «нужно ещё немного "
                                 "времени» и напомню Вам; через 8 ч чат вернётся к боту.", MENU)
        swipe = (msg.get("reply_message") or {}).get("conversation_message_id")
        if swipe and text and not cmd:
            hid = await self.db.fetchval("SELECT handoff_id FROM dialog.alert_msgs WHERE vk_peer=$1 AND conv_msg_id=$2",
                                         peer, swipe)
            if hid:
                h = await self.db.fetchrow("SELECT * FROM dialog.handoffs WHERE id=$1", hid)
                return await self.answer(say, h, text, who)
        if s.mode == "await_reply" and text and not cmd:
            h = await self.db.fetchrow("SELECT * FROM dialog.handoffs WHERE id=$1", s.handoff_id)
            self.sessions[uid] = Session()
            return await self.answer(say, h, text, who)
        # ---- правила, выведенные ночью из ответов владельца (services/dialog/lessons.py) ----
        if RULES_FROM and cmd and cmd.startswith("rule_"):   # старые кнопки правил и «✍️» — здесь не правят
            return await say(RULES_RO, MENU)
        if cmd and cmd.startswith("rule_del:"):
            rule = await self.db.fetchval("UPDATE dialog.rules SET active=false, removed_by=$2 WHERE id=$1 "
                                          "AND removed_by IS NULL RETURNING rule", int(cmd[9:]), who)
            return await say(f"🗑 Убрал правило, бот им не пользуется:\n«{rule}»" if rule else
                             "Это правило уже убрано 👌", MENU)
        if cmd and cmd.startswith("rule_ok:"):
            ids = [int(x) for x in cmd[8:].split(",") if x.isdigit()]
            rules = await self.db.fetch("SELECT id, rule FROM dialog.rules WHERE id = ANY($1::bigint[]) "
                                        "AND removed_by IS NULL AND NOT active ORDER BY id", ids)
            on, notes, clash = [], [], []
            for r in rules:   # повтор по смыслу не включаем (31.10); похожее на противоречие — выключает владелец (03.11)
                same, off = await lesson_rules.check(self.llm, r["rule"], await lesson_rules.active_rows(self.db))
                if same:
                    await self.db.execute("UPDATE dialog.rules SET removed_by='dup' WHERE id=$1", r["id"])
                    notes.append(f"Такое уже есть, не включаю:\n«{same[0]['rule']}»")
                    continue
                await self.db.execute("UPDATE dialog.rules SET active=true, approved_by=$2 WHERE id=$1", r["id"], who)
                on.append(r["rule"])
                clash += [o for o in off if o not in clash]
            done = "✅ Включил, бот уже пользуется:\n" + "\n".join(f"• {r}" for r in on) if on else ""
            if clash:
                notes.append(clash_text(clash) + "\n\nВыключить — кнопка ниже, оставить оба — ничего не нажимайте.")
            kb = keyboard([[button(f"🗑 Выключить старое{f' {i}' if len(clash) > 1 else ''}", f"rule_del:{o['id']}",
                                   "negative")] for i, o in enumerate(clash[:5], 1)], inline=True) if clash else MENU
            return await say("\n\n".join(t for t in [done, *notes] if t) or "Уже решено 👌", kb)
        if cmd and cmd.startswith("rule_edit:"):
            rule = await self.db.fetchval("SELECT rule FROM dialog.rules WHERE id=$1 AND removed_by IS NULL",
                                          int(cmd[10:]))
            if not rule:
                return await say("Это правило уже убрано 👌", MENU)
            s.mode, s.rule_id, s.rule_text = "await_rule", int(cmd[10:]), None
            return await say(f"✏️ Бот понял так:\n«{rule}»\n\nНапишите своими словами, как надо на самом деле, — "
                             "переформулирую и покажу, что получилось.", CANCEL)
        if cmd == "rule_add":   # правило в любой момент, не только из утренней сводки (15.10)
            s.mode, s.rule_id, s.rule_text = "await_rule", None, None
            return await say("✍️ Напишите своими словами, как бот должен поступать: в какой ситуации и что делать. "
                             "Покажу формулировку — после «✅ Сохранить» бот сразу начнёт ей следовать.", CANCEL)
        if s.mode == "await_rule" and text and not cmd:
            old = s.rule_id and await self.db.fetchval("SELECT rule FROM dialog.rules WHERE id=$1", s.rule_id)
            s.rule_text = await lesson_rules.rewrite(self.llm, old or "", text)
            same, s.rule_off = await lesson_rules.check(self.llm, s.rule_text,
                                                        await lesson_rules.active_rows(self.db, s.rule_id))
            if same:   # повтор по смыслу — не сохраняем (31.10)
                s.rule_text = None
                return await say(f"Такое правило уже есть:\n«{same[0]['rule']}»\n\nНовое не нужно. Хотите иначе — "
                                 "напишите ещё раз.", CANCEL)
            warn = clash_text(s.rule_off) + "\n\nВыключить его или оставить оба — решаете Вы.\n\n" if s.rule_off else ""
            rows = [[button("✅ Сохранить, старое оставить" if s.rule_off else "✅ Сохранить", "rule_save", "positive")],
                    [button("❌ Отмена", "cancel", "negative")]]
            if s.rule_off:
                rows.insert(1, [button("✅ Сохранить, старое выключить", "rule_save_off", "positive")])
            return await say(f"Будет так:\n«{s.rule_text}»\n\n{warn}Не то — напишите ещё раз по-другому.",
                             keyboard(rows, inline=True))
        if cmd in ("rule_save", "rule_save_off"):
            if s.mode != "await_rule" or not s.rule_text:
                return await say("Нечего сохранять 🤷", MENU)
            if cmd == "rule_save":   # старое оставили (03.11)
                s.rule_off = []
            if s.rule_id is None:   # «✍️ Добавить правило» — новое, сразу включено
                rid = await self.db.fetchval("INSERT INTO dialog.rules (rule, active, approved_by, announced_at) "
                                             "VALUES ($1, true, $2, now()) RETURNING id", s.rule_text, who)
            else:
                rid = s.rule_id
                await self.db.execute("UPDATE dialog.rules SET rule=$2, active=true, approved_by=$3, removed_by=NULL "
                                      "WHERE id=$1", s.rule_id, s.rule_text, who)
            await lesson_rules.replace(self.db, rid, s.rule_off)
            self.sessions[uid] = Session()
            return await say(f"✅ Сохранил и включил, бот уже пользуется:\n«{s.rule_text}»"
                             + "".join(f"\n\nСтарое выключено:\n«{o['rule']}»" for o in s.rule_off), MENU)
        if cmd == "alerts":
            on = await self.db.fetchval("UPDATE owner.subscribers SET alerts = NOT alerts, refused_at = NULL "
                                        "WHERE vk_id=$1 RETURNING alerts", uid)
            return await say("🔔 Уведомления включены." if on else
                             "🔕 Уведомления выключены. Включить обратно — эта же кнопка.", MENU)
        if cmd == "help":
            return await say(HELP, MENU)
        if cmd == "price_show":
            return await say(f"📋 Текущий прайс (эти цены бот называет клиентам):\n\n"
                             f"{await catalog.price_text(self.db)}\n\nЧтобы поменять — «✏️ Изменить прайс».", MENU)
        if cmd == "price_edit":
            s.mode = "await_price"
            await say(EDIT_STEPS)
            return await say(await catalog.price_text(self.db), CANCEL)
        if cmd == "price_save":
            if s.mode != "await_confirm" or not s.changes:
                return await say("Нечего сохранять. Нажмите «✏️ Изменить прайс», чтобы начать заново.", MENU)
            await catalog.apply(self.db, s.changes, who)
            self.sessions[uid] = Session()
            return await say(f"✅ Сохранено! С этой минуты бот называет клиентам новые цены:\n\n"
                             f"{await catalog.price_text(self.db)}", MENU)

        # ---- аварийная остановка: бот не отвечает в Avito; рассылки (outbox.broadcast) и автопостинг идут ----
        if cmd == "agent_stop":
            await self.db.execute("UPDATE gateway.accounts SET started_at=NULL, stopped_at=now()")
            await self.db.execute("UPDATE gateway.events SET processed_at=now() WHERE processed_at IS NULL")
            await self.db.execute("UPDATE gateway.outbox SET status='cancelled', error='агент остановлен' "
                                  "WHERE status='pending' AND NOT broadcast")
            log.warning("агент остановлен: %s", who)
            await say("⛔ Готово.", MENU)
            return await alerts.send_alert(self.db, f"⛔ Агент остановлен ({who}): в Avito не отвечает, неотправленные "
                                                    "ответы отменены. Рассылки и автопостинг работают.\n"
                                                    "Включить — «▶️ Старт Агент».")
        if cmd == "agent_start":
            await self.db.execute("UPDATE gateway.accounts SET started_at=now()")
            log.warning("агент запущен: %s", who)
            await say("▶️ Готово.", MENU)
            return await alerts.send_alert(self.db, f"▶️ Агент запущен ({who}): отвечает на новые сообщения в Avito "
                                                    "(пришедшие во время остановки не трогает).")
        # ---- способ оплаты: микс / только ИП / только карты (по умолчанию карты); два шага — случайно не сменить ----
        if cmd in ("pay_menu", "ip_menu", "ip_on", "ip_off"):   # ip_* — кнопки прежней версии в старых сообщениях
            mode = await sales.pay_mode(self.db)
            return await say(sales.pay_mode_text(mode), keyboard(
                [[button(name, f"pay_set:{m}", "positive" if m == mode else "secondary")]
                 for m, (name, _) in sales.shown_modes(mode).items()]
                + [[button("✏️ Изменить реквизиты карт", "req_edit", "primary")]], inline=True))
        # ---- реквизиты карт: список «банк | номер | получатель» → правка → «Сохранить» (18.11, как с прайсом) ----
        if cmd == "req_edit":
            s.mode, s.banks = "await_banks", []
            await say(REQ_STEPS)
            return await say(sales.bank_lines(await sales.load_banks(self.db)) or "—", CANCEL)
        if s.mode == "await_banks" and text and not cmd:
            rows, errors = sales.parse_banks(text)
            warn = "\n\n⚠ Эти строки я не понял:\n" + "\n".join(errors) if errors else ""
            if errors or not rows:
                return await say((("Не нашёл ни одного банка." if not rows else "Поправьте и пришлите список целиком ещё "
                                   "раз.") + warn + "\n\nФормат строки: Банк | номер | получатель"), CANCEL)
            s.banks = rows
            return await say(f"Будет так — бот даёт банки по кругу в этом порядке:\n\n"
                             f"{sales.describe_banks(rows, await sales.load_banks(self.db))}\n\n"
                             "Всё верно? Нажмите «✅ Сохранить». Если нет — пришлите исправленный список.", keyboard(
                [[button("✅ Сохранить", "req_save", "positive"), button("❌ Отмена", "cancel", "negative")]],
                inline=True))
        if cmd == "req_save":
            if s.mode != "await_banks" or not s.banks:
                return await say("Нечего сохранять. Нажмите «💳 Способ оплаты» → «✏️ Изменить реквизиты карт».", MENU)
            await sales.set_banks(self.db, s.banks, who)
            self.sessions[uid] = Session()
            log.warning("реквизиты карт изменены (%s)", who)
            text_now = sales.bank_lines(await sales.load_banks(self.db))
            await say(f"✅ Сохранено — новые реквизиты бот даёт со следующего счёта (в обоих магазинах):\n\n{text_now}",
                      MENU)
            return await alerts.send_alert(self.db, f"💳 Реквизиты карт изменены ({who}):\n\n{text_now}")
        if cmd and cmd.startswith("pay_set:") and cmd[8:] in sales.PAY_MODES:
            mode = cmd[8:]
            if mode != "card" and not sales.gate_ready(sales.gate(mode)):
                return await say("⚠️ Не заданы ключи Platega (PLATEGA_MERCHANT_ID / PLATEGA_SECRET) — режим Platega "
                                 "не работает, оставил как было." if sales.gate(mode) == "platega" else
                                 "⚠️ Не заданы логин и пароль Альфа-Банка (ALFA_USER / ALFA_PASSWORD) — "
                                 "оплата на ИП не работает, оставил как было.", MENU)
            await sales.set_pay_mode(self.db, mode, who)
            log.warning("способ оплаты: %s (%s)", mode, who)
            await say("Готово.", MENU)
            return await alerts.send_alert(self.db, f"{sales.pay_mode_text(mode)}\n\nИзменил: {who}")
        # ---- автовыдача: логин и пароль / подключаете сами / выкл, менять может любой подписчик (22–23.10) ----
        if cmd == "auto_menu":
            mode = await sales.auto_issue(self.db)
            return await say(sales.auto_issue_text(mode), keyboard(
                [[button(name, f"auto_set:{m}", "positive" if m == mode else "secondary")]
                 for m, (name, _) in sales.ISSUE_MODES.items()], inline=True))
        if cmd and cmd.startswith("auto_set:"):
            mode = {"1": "self", "0": "off"}.get(cmd[9:], cmd[9:])   # 1/0 — кнопки до 23.10 в старых сообщениях
            if mode not in sales.ISSUE_MODES:
                return await say("Не понял режим 🤷", MENU)
            await sales.set_auto_issue(self.db, mode, who)
            log.warning("автовыдача: %s (%s)", mode, who)
            await say("Готово.", MENU)
            return await alerts.send_alert(self.db, f"{sales.auto_issue_text(mode)}\n\nИзменил: {who}")
        # ---- склад учёток ----
        if cmd and cmd.startswith("instr:"):   # владелец вошёл по коду клиента — инструкция 1-му или 2-му клиенту
            o = await self.db.fetchrow("SELECT * FROM sales.orders WHERE id=$1", int(cmd[6:]))
            if not o:
                return await say("Не нашёл заказ 🤷", MENU)
            await self.db.execute("INSERT INTO gateway.outbox (account_id, chat_id, text) VALUES ($1,$2,$3)",
                                  o["account_id"], o["chat_id"], sales.instruction(o["slot"], o["discount"] > 0))
            await self.db.execute("UPDATE sales.orders SET connected_at=coalesce(connected_at, now()) WHERE id=$1",
                                  o["id"])   # вошли по коду — клиент подключён (sales.issued)
            await self.to_bot(o["chat_id"], o["account_id"], answer_now=False)
            return await say(f"📨 Инструкция для {o['slot'] or 1}-го клиента отправлена, чат ведёт бот.", MENU)
        if cmd == "issue":   # ручная выдача: ссылка на чат, приставка/ПК, срок (20.10)
            s.mode = "await_issue"
            return await say(issue.HELP, CANCEL)
        if s.mode == "await_issue" and text and not cmd:
            req = await issue.parse(self.llm, text)
            if isinstance(req, str):
                return await say(req, CANCEL)
            if not await self.ensure_chat(req["chat_id"]):
                return await say("Не нашёл такой чат в Avito 🤷 Проверьте ссылку.", CANCEL)
            err, lines = await sales.manual_issue(self.db, req["chat_id"], req["product"], req["months"], who)
            if err:
                return await say(err, CANCEL)
            self.sessions[uid] = Session()
            return await say("\n".join(lines), MENU)
        if cmd == "stock_menu":
            return await say(await sales.stock_text(self.db), keyboard(
                [[button("➕ Добавить", "stock_add", "positive"), button("🗑 Списать", "stock_off", "negative")]],
                inline=True))
        if cmd == "stock_add":
            s.mode, s.stock_rows = "await_stock_add", []
            return await say("➕ Пришлите учётки — по одной в строке:\n"
                             f"{sales.ACCOUNT_FORMAT}\n\nПример:\nmail@outlook.com Пароль123 reserve@mail.ru 6\n"
                             "mail2@outlook.com Пароль456 reserve2@mail.ru 4 01.10\n\n"
                             "Дата — когда активирована подписка (без даты — сегодня), с неё идёт срок. "
                             "Для ПК допишите в строку «пк». Покажу, что добавлю, и спрошу подтверждение.", CANCEL)
        if cmd == "stock_off":
            s.mode = "await_stock_off"
            return await say("🗑 Пришлите почты учёток, которые списать (по одной в строке). "
                             "Учётки с закончившейся подпиской списываются сами.", CANCEL)
        if s.mode == "await_stock_add" and text and not cmd:
            rows, errors = sales.parse_accounts(text, datetime.now(timezone.utc))
            warn = ("\n\n⚠ Не понял и пропущу:\n" + "\n".join(errors) + f"\n\nНужно так: {sales.ACCOUNT_FORMAT}\n"
                    f"например: {sales.ACCOUNT_EXAMPLE}") if errors else ""
            if not rows:
                return await say("Не нашёл учёток в сообщении." + warn, CANCEL)
            s.stock_rows = rows
            items = [f"• {sales.NAMES.get(r['product'], r['product'])} {r['months']} мес до "
                     f"{r['expires_at']:%d.%m.%Y}: {r['email']}" + (f", резервная {r['recovery_email']}"
                                                                    if r["recovery_email"] else ", без резервной")
                     for r in rows]
            return await say(f"Добавлю {len(rows)}:\n" + "\n".join(items) + warn, keyboard(
                [[button("✅ Сохранить", "stock_save", "positive"), button("❌ Отмена", "cancel", "negative")]],
                inline=True))
        if cmd == "stock_save":
            if s.mode != "await_stock_add" or not s.stock_rows:
                return await say("Нечего сохранять. Нажмите «📦 Аккаунты» → «➕ Добавить».", MENU)
            added, skipped = await sales.add_accounts(self.db, s.stock_rows, who)
            self.sessions[uid] = Session()
            note = f"\nУже есть на складе, пропустил: {', '.join(skipped)}" if skipped else ""
            return await say(f"✅ Добавлено учёток: {added}.{note}\n\n{await sales.stock_text(self.db)}", MENU)
        if s.mode == "await_stock_off" and text and not cmd:
            n = await sales.write_off(self.db, re.findall(r"[^@\s;,]+@[^@\s;,]+", text))
            self.sessions[uid] = Session()
            return await say(f"🗑 Списано учёток: {n}.\n\n{await sales.stock_text(self.db)}", MENU)

        # ---- подарки: список игр на выбор и игры для розыгрыша ----
        if cmd == "gift_menu":
            parts = [f"{title}:\n\n{await catalog.template(self.db, code) or '—'}"
                     for code, title in catalog.TEMPLATES.items()]
            return await say("\n\n— — —\n\n".join(parts), keyboard(
                [[button("✏️ " + t.split(" — ")[0][2:], f"tpl_edit:{c}")] for c, t in catalog.TEMPLATES.items()],
                inline=True))
        if cmd and cmd.startswith("tpl_edit:") and cmd[9:] in catalog.TEMPLATES:
            s.mode, s.tpl, s.tpl_text = "await_template", cmd[9:], None
            await say(f"✏️ {catalog.TEMPLATES[s.tpl]}.\n\nСкопируйте текст ниже, поправьте и пришлите целиком — "
                      "он заменит текущий. Пока не нажмёте «✅ Сохранить», ничего не изменится.")
            return await say(await catalog.template(self.db, s.tpl) or "—", CANCEL)
        if s.mode == "await_template" and text and not cmd:
            s.tpl_text = text
            return await say(f"Будет так:\n\n{text}", keyboard(
                [[button("✅ Сохранить", "tpl_save", "positive"), button("❌ Отмена", "cancel", "negative")]],
                inline=True))
        if cmd == "tpl_save":
            if s.mode != "await_template" or not s.tpl_text:
                return await say("Нечего сохранять. Нажмите «🎁 Подарки», чтобы начать заново.", MENU)
            await catalog.set_template(self.db, s.tpl, s.tpl_text, who)
            self.sessions[uid] = Session()
            return await say("✅ Сохранено — бот уже использует новый текст.", MENU)

        # ---- игры за вчера (06.12): утренний список → «✅ Всё верно» или правка списком, как прайс ----
        # ---- замены (06.12): список → клиент → подтверждение → выдача (shared/replace) ----
        if cmd == "repl_menu":
            text, kb = await repl_report(self.db)
            return await say(text, kb or MENU)
        if cmd and cmd.split(":")[0] in ("repl", "repl_ok"):
            try:
                _, acc, n = cmd.split(":")
                acc, n = int(acc), int(n)
            except ValueError:
                return await say("Не понял, какое место 🤷", MENU)
            place = await repl_place(self.db, acc, n)
            if not place:
                return await say("На этом месте уже нет клиента — откройте «🔁 Замены» ещё раз.", MENU)
            chat = place["chat_id"] or (s.repl_chat if s.repl == (acc, n) else None)
            if not chat:
                s.mode, s.repl, s.repl_chat = "await_repl_chat", (acc, n), None
                return await say(f"У места {debt.place_label(place)} ({place['client']}) нет чата клиента. Пришлите "
                                 "ссылку на чат Avito — выдам замену туда.", CANCEL)
            if cmd.startswith("repl:"):
                s.repl, s.repl_chat = (acc, n), chat
                return await say(repl_confirm(place, chat), keyboard(
                    [[button("✅ Выдать", f"repl_ok:{acc}:{n}", "positive"), button("❌ Отмена", "cancel", "negative")]],
                    inline=True))
            err, lines = await replace.replace(self.db, acc, n, who, NS, chat, STORE)
            self.sessions[uid] = Session()
            if err == "NO_CHAT":
                err = "Нет чата клиента — нажмите на клиента ещё раз и пришлите ссылку."
            if err:
                return await say(err, MENU)
            log.warning("замена %s/%s выдана (%s)", acc, n, who)
            return await say("\n\n".join(lines), MENU)
        if s.mode == "await_repl_chat" and text and not cmd:
            chats = replace.CHAT.findall(text)
            if len(set(chats)) != 1:
                return await say("Не нашёл ссылку на чат Avito 🤷 Пришлите одну ссылку или нажмите «❌ Отмена».", CANCEL)
            acc, n = s.repl
            place = await repl_place(self.db, acc, n)
            if not place:
                self.sessions[uid] = Session()
                return await say("На этом месте уже нет клиента — откройте «🔁 Замены» ещё раз.", MENU)
            s.mode, s.repl_chat = "menu", chats[0]
            return await say(repl_confirm(place, chats[0]), keyboard(
                [[button("✅ Выдать", f"repl_ok:{acc}:{n}", "positive"), button("❌ Отмена", "cancel", "negative")]],
                inline=True))
        if cmd == "games_menu":
            return await say("🎮 За какой день показать игры? Список за вчера бот присылает сам в 10:00.",
                             await games_days(self.db))
        if cmd and cmd.startswith("games_day:"):
            try:
                day = date.fromisoformat(cmd.split(":", 1)[1])
            except ValueError:
                return await say("Не понял, за какой день список 🤷", MENU)
            rows = [dict(r) for r in await games.day_rows(self.db, day)]
            return await say(games.report(day, STORE, rows), games_keyboard(day))
        if cmd and cmd.split(":")[0] in ("games_ok", "games_edit"):
            try:
                day = date.fromisoformat(cmd.split(":", 1)[1])
            except ValueError:
                return await say("Не понял, за какой день список 🤷", MENU)
            if cmd.startswith("games_ok"):
                n = await games.confirm_day(self.db, day, who)
                rows = await games.day_rows(self.db, day)
                return await say(f"✅ Игры за {day:%d.%m} — в кабинете" + (f" (подтвердил {n})" if n else "") + ":\n\n"
                                 + games.describe([dict(r) for r in rows]), MENU)
            s.mode, s.games_day, s.games_rows = "await_games", day, []
            await say(games.EDIT_STEPS.format(day=f"{day:%d.%m}"))
            return await say(games.lines(await games.day_rows(self.db, day)) or "0", CANCEL)
        if s.mode == "await_games" and text and not cmd:
            rows, errors = games.parse(text)
            if errors:
                return await say("⚠ Эти строки я не понял:\n" + "\n".join(errors) + "\n\nФормат строки: игра | продал клиенту "
                                 "за … | сам заплатил … | чат (чат и «сам заплатил» — можно не писать). Поправьте и "
                                 "пришлите список целиком ещё раз.", CANCEL)
            s.games_rows = rows
            return await say(f"Будет так — игры за {s.games_day:%d.%m}:\n\n{games.describe(rows)}\n\n"
                             "Всё верно? Нажмите «✅ Сохранить». Если нет — пришлите исправленный список.", keyboard(
                [[button("✅ Сохранить", "games_save", "positive"), button("❌ Отмена", "cancel", "negative")]],
                inline=True))
        if cmd == "games_save":
            if s.mode != "await_games" or not s.games_day:
                return await say("Нечего сохранять — нажмите «✏️ Исправить» под списком игр.", MENU)
            day, rows = s.games_day, s.games_rows
            await games.replace_day(self.db, day, rows, who)
            self.sessions[uid] = Session()
            log.warning("игры за %s исправлены (%s): %d", day, who, len(rows))
            return await say(f"✅ Сохранено — игры за {day:%d.%m} в кабинете:\n\n{games.describe(rows)}", MENU)

        if self.bc and await self.bc.handle(s, cmd, text, say, who):
            return
        # обычный текст: ждём прайс — или прислали прайс без кнопки
        if s.mode in ("await_price", "await_confirm") or re.search(r"\d+\s*мес", text):
            if not re.search(r"\d+\s*мес", text):
                return await say(NOT_A_PRICE, CANCEL)
            changes, errors, products = await catalog.preview(self.db, text)
            warn = ("\n\n⚠ Эти строки я не понял и пропущу:\n" + "\n".join(errors) +
                    "\nЕсли они важны — исправьте и пришлите прайс ещё раз.") if errors else ""
            if not changes:
                s.mode = "await_price"
                return await say("Цены совпадают с текущими — менять нечего. "
                                 "Поменяйте цифры и пришлите ещё раз, или нажмите «❌ Отмена»." + warn, CANCEL)
            s.mode, s.changes = "await_confirm", changes
            return await say(f"Проверьте, что поменяется ({len(changes)}):\n\n"
                             f"{catalog.describe(changes, products)}{warn}\n\n"
                             "Всё верно? Нажмите «✅ Сохранить». Если нет — пришлите исправленный прайс "
                             "или нажмите «❌ Отмена».", CONFIRM)

        await say("Я понимаю только кнопки 🙂 Выберите действие внизу 👇", MENU)


ALERTS_OFF = (f"🔕 Уведомления {STORE} у вас выключены: вопросы клиентов, оплаты и коды сюда не приходят.\n"
              "Включить — кнопка «🔔 Алерты вкл/выкл» внизу.")


async def alerts_watch(db, vk: VK, now: datetime | None = None) -> None:
    """Раз в день с начала рабочего дня: владельцу с выключенными алертами (или кому VK их не пропускает) —
    напоминание ему и админам. 02–06.12 алерты PREMIUM у Макса были выключены 4 дня, и никто не знал."""
    now = (now or datetime.now(timezone.utc)).astimezone(night.TZ)
    if now.hour < night.DAY_START or \
            await db.fetchval("SELECT day FROM owner.daily WHERE key='alerts_off'") == now.date():
        return
    await db.execute("INSERT INTO owner.daily (key, day) VALUES ('alerts_off', $1) "
                     "ON CONFLICT (key) DO UPDATE SET day=$1", now.date())
    rows = await db.fetch("SELECT vk_id, alerts, refused_at FROM owner.subscribers "
                          "WHERE role='owner' AND (NOT alerts OR refused_at IS NOT NULL) ORDER BY vk_id")
    for r in rows:
        if not r["alerts"]:
            try:
                await vk.send(r["vk_id"], ALERTS_OFF, MENU)
            except Exception as e:
                log.warning("не напомнил %s о выключенных алертах: %s", r["vk_id"], e)
    if rows:
        await alerts.notify_admins(f"⚠️ {STORE}: владельцу не приходят алерты — " + "; ".join(
            f"VK {r['vk_id']}: " + ("выключены (кнопка «🔔 Алерты вкл/выкл»)" if not r["alerts"] else
                                    f"VK не пропускает с {r['refused_at'].astimezone(night.TZ):%d.%m %H:%M}")
            for r in rows))


REPL_LIST = 30     # строк в списке замен VK (дальше — «ещё N, в кабинете»)
REPL_BUTTONS = 10  # кнопок под списком (ограничение VK для сообщения)


async def repl_rows(db) -> list[dict]:
    """Места этого магазина (по чату) — и места без чата: их показывает основная копия (06.12)."""
    rows = await debt.places(db, [(STORE, "gateway")])
    return [r for r in rows if r["shop"] == STORE or (not r["chat_id"] and not NS)]


async def repl_place(db, acc: int, n: int) -> dict | None:
    for r in await repl_rows(db):
        if r["id"] == acc and r["n"] == n:
            return r
    return None


def repl_line(i: int, r: dict) -> str:
    owed = f"{r['owed']:.1f}".replace(".", ",")
    when = (f"учётка кончилась {r['aend']:%d.%m}" + (" (сгорела)" if r["burned"] else "") if r["state"] == "overdue"
            else f"учётка до {r['aend']:%d.%m}")
    return (f"{i}. {'❗ ' if r['state'] == 'overdue' else ''}{debt.place_label(r)} {r['client']} — {when}, клиенту до "
            f"{r['u']:%d.%m.%Y} ({owed} мес)" + ("" if r["chat_id"] else " · нет ссылки на чат"))


def repl_confirm(place: dict, chat: str) -> str:
    left = replace.months_left(place["u"], datetime.now(night.TZ).date())
    return (f"🔁 Выдать замену {debt.place_label(place)} — {place['client']}?\nКлиенту положено до {place['u']:%d.%m.%Y}: "
            f"подберу учётку на {left} мес и меньше с пустым местом «{'основа' if place['n'] == 1 else 'доп'}», впишу "
            f"его туда с тем же сроком и отправлю данные в чат:\n{sales.CHAT_URL}{chat}")


async def repl_report(db) -> tuple[str, dict | None]:
    rows = await repl_rows(db)
    s, need = debt.summary(rows), debt.due(rows)
    head = (f"🔁 Замены — {STORE}\nНужна сейчас: {s['overdue']}, кончится за 7 дней: {s['week']}. На замены за 30 дней "
            f"нужно ~{games.rub(s['buy30'])} ({s['buy30_n']} мест). Долг клиентам: {games.rub(s['amount'])}.")
    if not need:
        return head + "\n\nНа этой неделе менять никого не нужно 👍", None
    lines = [repl_line(i, r) for i, r in enumerate(need[:REPL_LIST], 1)]
    more = f"\n…и ещё {len(need) - REPL_LIST} — в кабинете «Замены»." if len(need) > REPL_LIST else ""
    btns = [button(f"🔁 {debt.place_label(r)} {r['client']}"[:40], f"repl:{r['id']}:{r['n']}") for r in need[:REPL_BUTTONS]]
    return (head + "\n\n" + "\n".join(lines) + more + "\n\nНажмите на клиента — подберу учётку на остаток и выдам. "
            "Весь список — в кабинете «Замены».", keyboard([btns[i:i + 2] for i in range(0, len(btns), 2)], inline=True))


async def repl_morning(db, now: datetime | None = None) -> bool:
    """Раз в день с games.REPORT_HOUR: замены на неделю (Леонид 06.12: «утром список на неделю»); нечего — молчим."""
    now = (now or datetime.now(timezone.utc)).astimezone(night.TZ)
    if now.hour < games.REPORT_HOUR or \
            await db.fetchval("SELECT day FROM owner.daily WHERE key='repl'") == now.date():
        return False
    await db.execute("INSERT INTO owner.daily (key, day) VALUES ('repl', $1) "
                     "ON CONFLICT (key) DO UPDATE SET day=$1", now.date())
    text, kb = await repl_report(db)
    if kb:
        await alerts.send_alert(db, text, kb)
    return bool(kb)


def games_keyboard(day: date) -> dict:
    """Каждая кнопка — своим рядом (06.12, Леонид: «не вижу в VK кнопку Исправить» — в ряд по две плохо видно)."""
    return keyboard([[button("✅ Всё верно", f"games_ok:{day.isoformat()}", "positive")],
                     [button("✏️ Исправить", f"games_edit:{day.isoformat()}", "primary")]], inline=True)


async def games_days(db, now: datetime | None = None) -> dict:
    """«🎮 Игры» в меню: последние 7 дней (вчера первым) — сколько игр и есть ли непроверенные."""
    today = (now or datetime.now(timezone.utc)).astimezone(night.TZ).date()
    days = [today - timedelta(days=k) for k in range(1, 8)]
    stat = {r["day"]: r for r in await db.fetch(
        "SELECT day, count(*) AS n, count(*) FILTER (WHERE status='draft') AS draft FROM crm.game_sales "
        "WHERE day >= $1 GROUP BY 1", days[-1])}
    labels = [f"{d:%d.%m} — " + (f"{stat[d]['n']} шт" + (" ❗" if stat[d]["draft"] else "") if d in stat else "нет")
              for d in days]
    btns = [button(lab, f"games_day:{d.isoformat()}") for d, lab in zip(days, labels)]
    return keyboard([btns[i:i + 2] for i in range(0, len(btns), 2)], inline=True)


async def games_report(db, llm, now: datetime | None = None) -> bool:
    """Раз в день с games.REPORT_HOUR: игры, проданные вчера, — разбор переписки и список владельцу (06.12)."""
    now = (now or datetime.now(timezone.utc)).astimezone(night.TZ)
    if now.hour < games.REPORT_HOUR or \
            await db.fetchval("SELECT day FROM owner.daily WHERE key='games'") == now.date():
        return False
    await db.execute("INSERT INTO owner.daily (key, day) VALUES ('games', $1) "
                     "ON CONFLICT (key) DO UPDATE SET day=$1", now.date())
    day = now.date() - timedelta(days=1)
    found, skipped = await games.find(db, llm, day)
    await games.save_found(db, day, found)
    rows = [dict(r) for r in await games.day_rows(db, day)]
    log.info("игры за %s: нашёл %d, не прочитал %d", day, len(found), skipped)
    await alerts.send_alert(db, games.report(day, STORE, rows, skipped), games_keyboard(day))
    return True


async def main() -> None:
    db = await connect(catalog.SCHEMA + DIALOG_SCHEMA + alerts.SCHEMA + BROADCAST_SCHEMA + sales.SCHEMA + games.SCHEMA)
    await alerts.sync_subscribers(db)
    await single_instance(db, "owner_bot")
    vk = VK(env("VK_GROUP_TOKEN"), int(env("VK_GROUP_ID")))
    vk.on_sent = alerts.remember(db)   # ответы бота тоже исчезают через сутки
    roles = await alerts.access(db)
    llm = LLM()
    bot = OwnerBot(db, vk)
    bot.bc, bot.llm = BroadcastFlow(db, llm, MENU), llm
    log.info("слушаю VK, доступ: %s", roles)

    async def sweeper() -> None:   # чат с ботом не копится: его сообщения старше суток удаляются
        while True:
            try:
                await alerts.sweep(db, vk)
            except Exception:
                log.exception("уборка старых сообщений")
            try:   # заодно раз в день — не выключены ли алерты у владельца (06.12)
                await alerts_watch(db, vk)
            except Exception:
                log.exception("проверка выключенных алертов")
            await asyncio.sleep(600)

    async def games_loop() -> None:   # утренний список игр за вчера (06.12)
        while True:
            try:
                await games_report(db, llm)
            except Exception as e:
                log.exception("список игр за вчера")
                await alerts.notify_admins(f"⚠️ {STORE}: утренний список игр не собрался — {e}"[:1000])
            try:
                await repl_morning(db)
            except Exception as e:
                log.exception("утренний список замен")
                await alerts.notify_admins(f"⚠️ {STORE}: утренний список замен не собрался — {e}"[:1000])
            await asyncio.sleep(300)

    sweep_task = asyncio.create_task(sweeper())
    games_task = asyncio.create_task(games_loop())
    try:
        while True:  # любая неожиданная ошибка — переподключаемся, а не падаем
            try:
                async for msg in vk.listen():
                    uid = msg["from_id"]
                    if uid not in roles and uid not in (roles := await alerts.access(db)):  # список — в БД
                        continue
                    try:
                        await alerts.seen(db, uid)   # Макс на связи — ночью бот зовёт его, а не «ответим утром»
                        await bot.on_message(msg, f"vk:{uid}")
                    except Exception as e:
                        log.exception("ошибка обработки")
                        try:
                            await vk.send(msg["peer_id"], f"😬 Что-то сломалось: {e}\nНичего не сохранено. "
                                                          "Напишите Леониду.", MENU)
                        except Exception:
                            log.exception("не смог отправить сообщение об ошибке")
            except Exception:
                log.exception("VK: цикл упал, перезапуск через 5 с")
                await asyncio.sleep(5)
    finally:
        sweep_task.cancel()
        games_task.cancel()
        await vk.close()
        db.terminate()  # не ждём: одно соединение держит блокировку «единственной копии»


if __name__ == "__main__":
    asyncio.run(main())
