"""Долг клиентам и замены (06.12, шаг 2 учёта; согласовано с Максом 05–06.12, решения Леонида 06.12).

Место — клиент на консольной учётке (основа или доп; ПК, личные и игры в долг не идут — их выдают сразу). У места есть
«до» (slotN_until — сколько клиенту положено) и конец учётки (expires_at; списана раньше срока — off_at: сгорела).
Учётка кончается раньше, чем «до», — клиенту нужна замена, а остаток — наш долг. Долг считаем по цене месяца места на
учётке того срока, которой остаток закроют (Макс п.3: «пол учётки какими сроками ему остаток выдавать»): самая длинная
из TERMS, не длиннее остатка (Макс п.11: «если есть 6 мес — 6, нет — 4, нет — 2», учётки дольше 10 мес не будет).

Состояния места (state): covered — учётки хватает до конца срока клиента; replaced — клиента уже пересадили (журнал
sales.replacements или он же — по чату или имени — на другой учётке с начала около конца этой); legacy — учётка кончилась
до CUTOFF, а замены не видно: считаем заменённым (Леонид 06.12: «считать заменёнными» — Макс пересаживал, не помечая);
overdue — кончилась (или сгорела) после CUTOFF, замены нет; week / month / later — кончится через 7 / 30 / позже дней.
Места Димана (основание «диман») — не наш долг (Леонид 06.12).
"""
import math
from datetime import date, datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))
TERMS = (2, 4, 6, 10)
FEE = 0.015                    # комиссия USDT при закупке учёток (как в кабинете)
CUTOFF = date(2026, 12, 6)     # учёт замен — с этого дня; кончившиеся раньше без видимой замены — legacy
MONTH = 30.44
DUE = ("overdue", "week")      # кому замена нужна сейчас (утренний список, кнопки)
STATES = {"overdue": "учётка кончилась — нужна замена", "week": "кончится за 7 дней", "month": "кончится за 8–30 дней",
          "later": "кончится позже", "covered": "учётки хватает", "replaced": "уже заменён",
          "legacy": "кончилась до 06.12, считаем заменённым"}
CHAT_RX = r"u2[iu]-[A-Za-z0-9_~-]+"

# chats — подзапрос (id, shop): чаты магазинов, где место можно найти (кабинет — оба, бот — свой)
PLACES = """
WITH p AS (
  SELECT a.id, s.n, a.months AS am,
         (a.expires_at AT TIME ZONE 'Europe/Moscow')::date AS aexp,
         a.written_off AND a.off_at IS NOT NULL AND a.off_at < a.expires_at AS burned,
         CASE WHEN a.written_off AND a.off_at IS NOT NULL AND a.off_at < a.expires_at
              THEN (a.off_at AT TIME ZONE 'Europe/Moscow')::date
              ELSE (a.expires_at AT TIME ZONE 'Europe/Moscow')::date END AS aend,
         s.client, s.f, s.m, s.u, s.basis,
         substring(s.chat from '{chat_rx}') AS chat_id,
         lower(regexp_replace(s.client, '[^[:alpha:]]', '', 'g')) AS nm
    FROM sales.accounts a
   CROSS JOIN LATERAL (VALUES (1, a.slot1_client, a.slot1_from, a.slot1_months, a.slot1_until, a.slot1_chat, a.slot1_basis),
                              (2, a.slot2_client, a.slot2_from, a.slot2_months, a.slot2_until, a.slot2_chat, a.slot2_basis))
                       s(n, client, f, m, u, chat, basis)
   WHERE a.product = 'console' AND s.client IS NOT NULL AND s.u IS NOT NULL AND a.expires_at IS NOT NULL)
SELECT p.*, c.shop,
       EXISTS (SELECT 1 FROM sales.replacements r WHERE r.old_account = p.id AND r.old_slot = p.n)
       OR EXISTS (SELECT 1 FROM p q WHERE q.id <> p.id AND q.f BETWEEN p.aend - 10 AND p.aend + 45
                  AND ((p.chat_id IS NOT NULL AND q.chat_id = p.chat_id) OR (length(p.nm) >= 4 AND q.nm = p.nm)))
       AS replaced
  FROM p LEFT JOIN ({chats}) c ON c.id = p.chat_id
 WHERE p.u > $1 AND p.basis IS DISTINCT FROM 'диман'
"""


def chats_sql(shops: list[tuple[str, str]]) -> str:
    """[(название магазина, схема gateway)] → подзапрос чатов для PLACES."""
    return " UNION ALL ".join(f"SELECT id, '{name}'::text AS shop FROM {gw}.chats" for name, gw in shops)


def term_for(months: float) -> int:
    """Учётка, которой закроют остаток: самая длинная из TERMS, не длиннее остатка (меньше 2 мес — всё равно 2)."""
    need = max(1, math.ceil(months - 1e-9))
    return max([t for t in TERMS if t <= need] or [TERMS[0]])


SLACK = 3   # дней: срок клиента дольше учётки на 1–3 дня — не замена (Макс п.14: «наши подписки с погрешностью 2 дня»)


def classify(r: dict, today: date) -> str:
    if r["aend"] + timedelta(days=SLACK) >= r["u"]:
        return "covered"
    if r["replaced"]:
        return "replaced"
    if r["aend"] < today:
        return "overdue" if r["burned"] or r["aend"] >= CUTOFF else "legacy"
    if r["aend"] < today + timedelta(days=7):
        return "week"
    if r["aend"] < today + timedelta(days=30):
        return "month"
    return "later"


def owed_months(r: dict, today: date) -> float:
    return max(0, (r["u"] - max(r["aend"], today)).days) / MONTH


async def prices(db) -> dict[int, float]:
    return {r["months"]: float(r["price"]) for r in await db.fetch("SELECT months, price FROM panel.purchase_prices")}


def rate(pp: dict[int, float], t: int) -> float:
    """Цена месяца места на учётке срока t: половина учётки / t, с комиссией USDT."""
    return pp.get(t, 0) / 2 / t * (1 + FEE)


async def places(db, shops: list[tuple[str, str]], today: date | None = None) -> list[dict]:
    """Все места с долгом или заменой: state, owed (мес), debt (₽), buy (₽ — купить учётку на остаток сейчас)."""
    today = today or datetime.now(MSK).date()
    pp = await prices(db)
    out = []
    for r in await db.fetch(PLACES.format(chat_rx=CHAT_RX, chats=chats_sql(shops)), today):
        r = dict(r)
        r["state"] = classify(r, today)
        if r["state"] in ("covered", "replaced", "legacy"):
            r["owed"] = r["debt"] = r["buy"] = 0.0
        else:
            r["owed"] = owed_months(r, today)
            t = term_for(r["owed"])
            r["term"], r["debt"], r["buy"] = t, r["owed"] * rate(pp, t), pp.get(t, 0) / 2 * (1 + FEE)
        out.append(r)
    return out


def summary(rows: list[dict]) -> dict:
    debt = [r for r in rows if r["owed"]]
    soon = [r for r in debt if r["state"] in ("overdue", "week", "month")]
    return {"amount": round(sum(r["debt"] for r in debt)), "months": round(sum(r["owed"] for r in debt)),
            "clients": len(debt), "overdue": sum(r["state"] == "overdue" for r in rows),
            "week": sum(r["state"] == "week" for r in rows), "month": sum(r["state"] == "month" for r in rows),
            "buy30": round(sum(r["buy"] for r in soon)), "buy30_n": len(soon),
            "legacy": sum(r["state"] == "legacy" for r in rows), "cutoff": CUTOFF.isoformat()}


def due(rows: list[dict]) -> list[dict]:
    """Кому замена нужна сейчас: просроченные, потом кончающиеся за неделю — по дате конца учётки."""
    return sorted((r for r in rows if r["state"] in DUE), key=lambda r: (r["state"] != "overdue", r["aend"], r["id"], r["n"]))


def place_label(r: dict) -> str:
    return f"№{r['id']}/{'осн' if r['n'] == 1 else 'доп'}"


# ---------- долг за период (06.12, Леонид: «рядом с долгом сейчас — долг за выбранный период») ----------
# Набрали: места, посаженные в периоде (slotN_from), кроме замен и Димана, — месяцы сверх конца их учётки.
# Закрыли: замены периода — журнал sales.replacements (бот) и места с основанием «замена», посаженные в периоде вручную
# (не из журнала), — сколько месяцев срока клиента покрыла новая учётка.
PERIOD = """
WITH p AS (
  SELECT a.id, s.n, s.f, s.u, s.basis, (a.expires_at AT TIME ZONE 'Europe/Moscow')::date AS aend
    FROM sales.accounts a
   CROSS JOIN LATERAL (VALUES (1, a.slot1_from, a.slot1_until, a.slot1_basis),
                              (2, a.slot2_from, a.slot2_until, a.slot2_basis)) s(n, f, u, basis)
   WHERE a.product = 'console' AND s.f BETWEEN $1 AND $2 AND s.u IS NOT NULL AND a.expires_at IS NOT NULL)
SELECT 'added' AS kind, greatest(0, u - aend)::numeric / 30.44 AS m FROM p
 WHERE basis IS NULL OR basis NOT IN ('замена', 'диман')
UNION ALL
SELECT 'closed', greatest(0, least(p.u, p.aend) - p.f)::numeric / 30.44 FROM p
 WHERE p.basis = 'замена' AND NOT EXISTS (SELECT 1 FROM sales.replacements r WHERE r.new_account = p.id AND r.new_slot = p.n)
UNION ALL
SELECT 'closed', greatest(0, least(r.until, (a.expires_at AT TIME ZONE 'Europe/Moscow')::date)
                             - (r.at AT TIME ZONE 'Europe/Moscow')::date)::numeric / 30.44
  FROM sales.replacements r JOIN sales.accounts a ON a.id = r.new_account
 WHERE (r.at AT TIME ZONE 'Europe/Moscow')::date BETWEEN $1 AND $2
"""


async def for_period(db, a: date, b: date) -> dict:
    """Долг за период: added — набрали с продаж, closed — закрыли заменами, net — изменение (₽ и мес)."""
    pp = await prices(db)
    out = {"added": 0.0, "closed": 0.0, "added_m": 0.0, "closed_m": 0.0}
    for r in await db.fetch(PERIOD, a, b):
        m = float(r["m"])
        if m < SLACK / MONTH:   # 1–3 дня — погрешность, не долг
            continue
        out[r["kind"]] += m * rate(pp, term_for(m))
        out[r["kind"] + "_m"] += m
    out["net"] = out["added"] - out["closed"]
    return {k: round(v, 1) if k.endswith("_m") else round(v) for k, v in out.items()}
