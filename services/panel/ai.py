"""ИИ-аналитик кабинета на DeepSeek (01.12, Леонид: «диппер, который работает через LLM дипсик» — чат по данным
магазинов и сводка за день; биддер — позже, логику опишет Макс).

Нейросеть пишет SQL-запрос, кабинет выполняет его и возвращает строки, она отвечает словами. Запрос — только SELECT по
представлениям схемы ai (без почт, паролей, переписки), в транзакции «только чтение», под ролью panel_ai без прав на
остальные таблицы, не дольше 8 с, не больше 200 строк."""
import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta

import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from services.panel.analytics import MSK, SHOPS, facts, totals
from services.panel.deps import db, user
from shared.llm import LLM

log = logging.getLogger("panel.ai")
router = APIRouter(prefix="/api/ai")
ROWS, STEPS, TIMEOUT = 200, 5, "8s"
SUMMARY_AT = 11   # час МСК: сводка за вчера — после 10:00, когда purchases.sync допишет продажи, оформленные владельцем

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS ai;
CREATE OR REPLACE VIEW ai.sales AS
    SELECT shop, day, paid_at, product, months, item_id, item_title, revenue, estimated, pay, client_id FROM panel.sales;
CREATE OR REPLACE VIEW ai.avito_spend AS SELECT shop, day, kind, service, amount FROM panel.avito_spend;
CREATE OR REPLACE VIEW ai.avito_daily AS SELECT shop, day, impressions, views, contacts, favorites FROM panel.avito_daily;
CREATE OR REPLACE VIEW ai.avito_items AS
    SELECT i.shop, i.day, i.item_id, a.title, i.impressions, i.views, i.contacts, i.favorites,
           (i.spend_kop / 100.0)::numeric(12,2) AS spend
      FROM panel.avito_items_daily i LEFT JOIN panel.avito_ads a USING (item_id);
CREATE OR REPLACE VIEW ai.ads AS SELECT item_id, shop, title, price, status, url FROM panel.avito_ads;
CREATE OR REPLACE VIEW ai.bids AS
    SELECT item_id, shop, mode, bid_penny / 100.0 AS bid, rec_penny / 100.0 AS rec, min_penny / 100.0 AS min_bid,
           max_penny / 100.0 AS max_bid, checked_at FROM panel.avito_bids;
CREATE OR REPLACE VIEW ai.bids_log AS SELECT item_id, day, mode, bid_penny / 100.0 AS bid FROM panel.avito_bids_log;
CREATE OR REPLACE VIEW ai.expenses AS
    SELECT day, coalesce(shop, 'Общие') AS shop, category, amount, note FROM panel.expenses
    UNION ALL
    SELECT day, 'Общие', 'Закупка учёток', price::numeric(12,2), 'учётка №' || id || ', ' || months || ' мес'
      FROM panel.account_costs WHERE price IS NOT NULL
    UNION ALL
    SELECT day, shop, 'Налог 6% (ИП)', round(sum(revenue) * 0.06, 2)::numeric(12,2), 'с выручки оплат на ИП'
      FROM panel.sales WHERE pay IN ('ИП', 'Крипта (Platega)') GROUP BY day, shop
    UNION ALL
    SELECT day, shop, 'Эквайринг 0,7% (ИП)', round(sum(acq), 2)::numeric(12,2), 'комиссия банка с оплат СБП на ИП'
      FROM panel.sales WHERE acq > 0 GROUP BY day, shop;
CREATE OR REPLACE VIEW ai.accounts AS
    SELECT id, platform::text AS platform, months, (activated_at AT TIME ZONE 'Europe/Moscow')::date AS activated,
           (expires_at AT TIME ZONE 'Europe/Moscow')::date AS until, status, free_slots, coalesce(written_off, false) AS written_off,
           (slot1_client IS NOT NULL)::int + (slot2_client IS NOT NULL)::int + (slot3_client IS NOT NULL)::int AS clients
      FROM sales.accounts;
CREATE TABLE IF NOT EXISTS panel.ai_summary (day date PRIMARY KEY, text text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS panel.ai_log (
    id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), login text, question text, steps jsonb, answer text);
DO $do$ BEGIN
    CREATE ROLE panel_ai NOLOGIN;
EXCEPTION WHEN duplicate_object THEN NULL;
END $do$;
GRANT USAGE ON SCHEMA ai TO panel_ai;
GRANT SELECT ON ALL TABLES IN SCHEMA ai TO panel_ai;
GRANT panel_ai TO CURRENT_USER;
"""

TABLES = """ai.sales — продажи подписок (поддержка без оплаты не входит), строка = одна покупка:
  shop ('GameNonStop' | 'PREMIUM MARKET'), day date (МСК), paid_at timestamptz, product ('console' — консоль через доп. аккаунт,
  'pc' — аренда на ПК, 'personal' — на личный аккаунт клиента), months int (срок), item_id bigint (номер объявления
  Avito, 0/NULL — неизвестно), item_title text, revenue numeric (₽), estimated bool (сумма не найдена в чате — взята
  цена по прайсу), pay ('Перевод' — на карту, 'ИП' — СБП на ИП, 'Крипта (Platega)', 'Не найдено'), client_id bigint
  (клиент Avito; повторные покупки — тот же client_id).
ai.avito_spend — расходы Avito по дням, ₽: shop, day, kind ('presence' — размещение и целевые действия/клики,
  'promotion' — продвижение, 'commission' — комиссия, 'rest' — тариф и прочее), service (код услуги), amount.
ai.avito_daily — статистика объявлений по дням: shop, day, impressions (показы), views (просмотры), contacts (контакты),
  favorites (в избранное).
ai.avito_items — статистика и расходы Avito ПО КАЖДОМУ ОБЪЯВЛЕНИЮ по дням (с 02.12.2025): shop, day, item_id, title,
  impressions, views, contacts, favorites, spend (₽ — продвижение, размещение и целевые действия этого объявления; тариф
  магазина сюда не входит). Строки только за дни, когда у объявления было хоть что-то.
ai.ads — справочник объявлений: item_id, shop, title, price (₽), status, url.
ai.bids — ставки сейчас: item_id, shop, mode ('manual' — ручная, 'auto' — автостратегия, 'none' — без продвижения),
  bid (₽ за просмотр объявления, при manual), rec (рекомендует Avito), min_bid, max_bid, checked_at.
ai.bids_log — ставка по дням (с 02.12.2026): item_id, day, mode, bid.
ai.expenses — свои расходы: day, shop ('Общие' — на оба магазина), category, amount (₽), note. Категория
  'Закупка учёток' — считается сама: каждая учётка склада в день активации по закупочному прайсу её срока (строка = учётка);
  Категория 'Налог 6% (ИП)' — тоже сама: 6% от выручки продаж с оплатой на ИП и через Platega за день по магазину;
  Категория 'Эквайринг 0,7% (ИП)' — тоже сама: 0,7% от выручки продаж с оплатой 'ИП' (Platega не входит). Остальное внесено
  вручную.
ai.accounts — склад учёток Xbox (общий на оба магазина): id, platform ('консоль'|'пк'), months (срок учётки),
  activated, until (дата), status ('free' — есть место, 'full', 'off' — списана), free_slots, written_off, clients
  (занято мест)."""

SYSTEM = f"""Ты — аналитик двух магазинов подписок Xbox Game Pass на Avito (GameNonStop и PREMIUM MARKET, один владелец).
Отвечаешь владельцу по-русски, коротко и по делу, с цифрами. Данные — только из базы через SQL (PostgreSQL 16).

Таблицы (только они доступны):
{TABLES}

Прибыль = выручка − расходы Avito − свои расходы (в т.ч. закупка учёток с комиссией 1,5% за конвертацию в USDT налог 6% с оплат на ИП и Platega и эквайринг 0,7% с оплат на ИП). Средний чек = выручка / продаж. Конверсия = продажи / контакты.
Стоимость продажи магазина = расходы Avito (ai.avito_spend) / продажи. Всё «по объявлению» считай по ai.avito_items,
а не делением расходов магазина: стоимость продажи объявления = sum(spend) этого item_id / число продаж в ai.sales с тем же
item_id за период, цена контакта = sum(spend) / sum(contacts), конверсия = продажи / sum(contacts). Продажи без item_id
(0/NULL) к объявлению не привязать — назови их долю. Ставка — цена ПРОСМОТРА объявления: средняя ставка за любой период =
sum(spend) / sum(views) по ai.avito_items; окупаемая ставка = (выручка − закупка − налог − эквайринг) / просмотры. Расходы ai.avito_spend больше суммы ai.avito_items на тариф и прочее
общее. Даты — по Москве. Если в выручке есть оценка (estimated), скажи, какая доля.
Нет строк расходов Avito за дни — Avito в эти дни ничего не списывал (объявления не размещались), данные загружены.
Продажи, которые владелец оформил сам в чате, попадают в базу на следующий день около 10:00 — сегодняшний день неполный.

Отвечай строго JSON одним из двух видов:
{{"sql": "SELECT …", "why": "что проверяю"}} — нужен запрос (один SELECT или WITH … SELECT, без точки с запятой; группируй и
  считай в SQL, не выбирай тысячи строк);
{{"answer": "текст ответа"}} — когда данных достаточно. В ответе: главное число первым, потом 2–5 коротких пунктов
  (строки с «• »), выделение — **жирным**. Суммы — с пробелами по тысячам и «₽». Не выдумывай данные: чего нет в
  таблицах — так и скажи. Советы — только если они следуют из цифр."""

SQL_OK = re.compile(r"^\s*(select|with)\b", re.I)
SQL_BAD = re.compile(r";\s*\S|\b(insert|update|delete|drop|alter|create|grant|revoke|truncate|copy|call|do|"
                     r"set|reset|lock|vacuum|analyze|listen|notify|prepare|execute)\b\s", re.I)
# служебные функции: set_config('role', …) вернул бы права владельца базы, *_to_xml выполняет запрос из строки
SQL_FUNC = re.compile(r"\b(set_config|current_setting|pg_\w+|lo_\w+|dblink\w*|\w*_to_xml\w*|xpath\w*|"
                      r"query_to_\w+|txid_\w+|nextval|setval)\s*\(", re.I)


def check_sql(sql: str) -> str:
    sql = sql.strip().rstrip(";").strip()
    bare = re.sub(r"'[^']*'", "''", sql)
    if not SQL_OK.match(sql) or SQL_BAD.search(bare) or SQL_FUNC.search(bare.replace('"', "")):
        raise ValueError("разрешён только один запрос SELECT")
    return sql


def jsonable(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    return float(v) if hasattr(v, "is_finite") else str(v)


async def run_sql(d, sql: str) -> dict:
    sql = check_sql(sql)
    async with d.acquire() as con:
        async with con.transaction(readonly=True):
            await con.execute(f"SET LOCAL statement_timeout = '{TIMEOUT}'")
            await con.execute("SET LOCAL ROLE panel_ai")
            stmt = await con.prepare(f"SELECT * FROM ({sql}) q LIMIT {ROWS + 1}")
            cols = [a.name for a in stmt.get_attributes()]
            rows = await stmt.fetch()
    return {"columns": cols, "rows": [[jsonable(v) for v in r] for r in rows[:ROWS]], "more": len(rows) > ROWS}


def compact(res: dict, limit: int = 60) -> str:
    head = res["rows"][:limit]
    tail = f"\n… ещё {len(res['rows']) - limit} строк" if len(res["rows"]) > limit else ""
    return json.dumps({"columns": res["columns"], "rows": head}, ensure_ascii=False) + tail


async def ask(d, llm: LLM, history: list[dict], today: date) -> dict:
    msgs = [{"role": "system", "content": SYSTEM + f"\nСегодня {today:%d.%m.%Y} ({today.isoformat()})."}] + history
    steps, last = [], None
    for _ in range(STEPS):
        try:
            out = json.loads(await llm.chat(msgs, json_mode=True, temperature=0.2, max_tokens=1500))
        except (json.JSONDecodeError, TypeError):
            out = {}
        if isinstance(out, dict) and out.get("answer"):
            return {"answer": str(out["answer"]), "steps": steps, "table": last}
        sql = isinstance(out, dict) and out.get("sql")
        if not sql:
            msgs.append({"role": "user", "content": "Ответ не по формату. Верни JSON: sql или answer."})
            continue
        msgs.append({"role": "assistant", "content": json.dumps(out, ensure_ascii=False)})
        try:
            res = await run_sql(d, str(sql))
            last = {"sql": check_sql(str(sql)), **res}
            steps.append({"sql": last["sql"], "rows": len(res["rows"])})
            msgs.append({"role": "user", "content": "Результат запроса:\n" + compact(res)})
        except (ValueError, asyncpg.PostgresError) as e:
            steps.append({"sql": str(sql), "error": str(e)[:300]})
            msgs.append({"role": "user", "content": f"Ошибка запроса: {str(e)[:300]}. Исправь запрос."})
    msgs.append({"role": "user", "content": "Хватит запросов — ответь по тому, что уже получено (answer)."})
    try:
        out = json.loads(await llm.chat(msgs, json_mode=True, temperature=0.2, max_tokens=1500))
        answer = out.get("answer") if isinstance(out, dict) else None
    except (json.JSONDecodeError, TypeError):
        answer = None
    return {"answer": answer or "Не получилось посчитать — переформулируйте вопрос.", "steps": steps, "table": last}


class Question(BaseModel):
    messages: list[dict]


_llm: LLM | None = None


def llm() -> LLM:
    global _llm
    _llm = _llm or LLM(timeout=90, tries=2)
    return _llm


@router.post("/ask")
async def ask_route(body: Question, u=Depends(user), d=Depends(db)):
    hist = [{"role": "user" if m.get("role") == "user" else "assistant", "content": str(m.get("content", ""))[:4000]}
            for m in body.messages[-12:] if m.get("content")]
    if not hist or hist[-1]["role"] != "user":
        raise HTTPException(400, "нет вопроса")
    try:
        res = await ask(d, llm(), hist, datetime.now(MSK).date())
    except Exception as e:
        log.exception("аналитик")
        raise HTTPException(502, f"Нейросеть не ответила: {type(e).__name__}")
    await d.execute("INSERT INTO panel.ai_log (login, question, steps, answer) VALUES ($1,$2,$3,$4)",
                    u["login"], hist[-1]["content"], json.dumps(res["steps"], ensure_ascii=False), res["answer"])
    return res


# ---------- сводка за день ----------

def money(x: float | None) -> str:
    return "—" if x is None else f"{round(x):,}".replace(",", " ") + " ₽"


async def summary_facts(d, day: date) -> dict:
    """Цифры для сводки: вчера, среднее за 7 дней до него, месяц к дате и прошлый месяц к той же дате — по магазинам."""
    out = {}
    m0 = day.replace(day=1)
    pm_end = m0 - timedelta(days=1)
    pm0 = pm_end.replace(day=1)
    pm_to = min(pm0 + (day - m0), pm_end)
    for shop in [None] + [s[0] for s in SHOPS]:
        one = totals(await facts(d, day, day, shop))
        week = totals(await facts(d, day - timedelta(days=7), day - timedelta(days=1), shop))
        mtd = totals(await facts(d, m0, day, shop))
        pmtd = totals(await facts(d, pm0, pm_to, shop))
        pick = ("revenue", "sales", "avito", "stock", "accounts", "tax", "acq", "own", "profit", "avg_check", "contacts", "conversion",
                "estimated")
        out[shop or "Оба магазина"] = {
            "день": {k: one[k] for k in pick},
            "среднее за 7 дней до": {k: (week[k] / 7 if k in ("revenue", "sales", "avito", "stock", "accounts", "tax", "acq", "own",
                                                               "profit", "contacts", "estimated") and week[k] is not None else week[k])
                                     for k in pick},
            f"месяц с {m0:%d.%m}": {k: mtd[k] for k in pick},
            f"прошлый месяц {pm0:%d.%m}–{pm_to:%d.%m}": {k: pmtd[k] for k in pick},
        }
    return out


async def make_summary(d, day: date, model: LLM | None = None) -> str:
    data = await summary_facts(d, day)
    prompt = (f"Сводка для владельца за {day:%d.%m.%Y}. Цифры (₽; conversion — доля продаж от контактов; avito — расход "
              f"Avito, stock — закупка учёток (accounts — сколько учёток), tax — налог 6% с оплат на ИП, acq — эквайринг 0,7% с оплат на ИП, own — прочие свои расходы, estimated — часть выручки по прайсу):\n"
              f"{json.dumps(data, ensure_ascii=False, default=float)}\n\n"
              "Напиши 4–6 коротких строк «• …»: выручка и продажи за день по магазинам и в сравнении со средним за неделю, "
              "расходы Avito и прибыль, как идёт месяц к прошлому, одно-два заметных отклонения. Только факты из цифр, "
              "суммы с пробелами по тысячам. Без вступления и заключения. Верни JSON {\"text\": \"…\"}.")
    out = json.loads(await (model or llm()).chat(
        [{"role": "system", "content": "Ты — финансовый аналитик магазина. Пишешь кратко, по-русски."},
         {"role": "user", "content": prompt}], json_mode=True, temperature=0.3, max_tokens=900))
    text = str(out.get("text") or "").strip()
    if not text:
        raise ValueError("пустая сводка")
    await d.execute("INSERT INTO panel.ai_summary (day, text) VALUES ($1,$2) "
                    "ON CONFLICT (day) DO UPDATE SET text=EXCLUDED.text, created_at=now()", day, text)
    return text


async def summary_loop(d) -> None:
    while True:
        try:
            now = datetime.now(MSK)
            day = now.date() - timedelta(days=1)
            if now.hour >= SUMMARY_AT and not await d.fetchval("SELECT 1 FROM panel.ai_summary WHERE day=$1", day):
                await make_summary(d, day)
                log.info("сводка за %s готова", day)
        except Exception:
            log.exception("сводка не получилась")
        await asyncio.sleep(600)


@router.get("/summary")
async def summaries(u=Depends(user), d=Depends(db)):
    rows = await d.fetch("SELECT day, text, created_at FROM panel.ai_summary ORDER BY day DESC LIMIT 14")
    return {"items": [dict(r) for r in rows]}


@router.post("/summary")
async def summary_now(u=Depends(user), d=Depends(db)):
    day = datetime.now(MSK).date() - timedelta(days=1)
    try:
        text = await make_summary(d, day)
    except Exception as e:
        log.exception("сводка")
        raise HTTPException(502, f"Нейросеть не ответила: {type(e).__name__}")
    return {"day": day.isoformat(), "text": text}
