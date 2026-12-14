"""Таблица учёток в кабинете (01.12, Леонид: «интегрировать noco в этот же сервис, чтобы была 1 панель для всего»).

Та же таблица sales.accounts, что в NocoDB: кабинет меняет только колонки, которые владелец заполняет руками, а всё
расчётное (срок учётки и мест, «Свободно», статус, product/months по платформе и сроку) по-прежнему считает триггер
sales.accounts_sheet. Правка — по одной ячейке: бот в это же время может вписать клиента в соседнее место."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from services.mailin.main import DOMAIN
from services.panel.deps import db, user

router = APIRouter(prefix="/api/accounts")

COLS = ("id, email, password, recovery_email, term::text AS term, months, platform::text AS platform, "
        "(activated_at AT TIME ZONE 'Europe/Moscow')::date AS activated, (expires_at AT TIME ZONE 'Europe/Moscow')::date AS until, "
        "free_slots, status, written_off, note, "
        "slot1_client, slot1_from, slot1_months, slot1_until, slot1_chat, slot1_basis, "
        "slot2_client, slot2_from, slot2_months, slot2_until, slot2_chat, slot2_basis, "
        "slot3_client, slot3_from, slot3_months, slot3_until, slot3_basis")
VIEWS = {"all": "true", "active": "NOT coalesce(written_off, false)", "free": "status = 'free'"}
PAGE = 300
# сортировка щелчком по заголовку (03.12): колонка страницы → выражение; пустое всегда внизу
SORT = {"id": "id", "term": "term", "activated": "activated_at", "until": "expires_at", "written_off": "coalesce(written_off, false)",
        **{k: f"lower(nullif({k}::text, ''))" for k in ("email", "password", "recovery_email", "platform", "free_slots", "note")},
        **{f"slot{n}_{k}": f"slot{n}_{k}" for n in (1, 2, 3) for k in ("from", "months", "until")},
        **{f"slot{n}_client": f"lower(nullif(slot{n}_client, ''))" for n in (1, 2, 3)},
        **{f"slot{n}_chat": f"nullif(slot{n}_chat, '')" for n in (1, 2)},
        **{f"slot{n}_basis": f"slot{n}_basis" for n in (1, 2, 3)}}


def order_by(sort: str, direction: str) -> str:
    if not sort:
        return "id DESC"
    if sort not in SORT or direction not in ("asc", "desc"):
        raise HTTPException(400, "так сортировать нельзя")
    return f"{SORT[sort]} {direction.upper()} NULLS LAST, id DESC"


def _text(v):
    v = (str(v).strip() if v is not None else "")
    if len(v) > 500:
        raise ValueError("слишком длинно")
    return v or None


def _date(v):
    return date.fromisoformat(str(v)[:10]) if v not in (None, "") else None


def _months(v):
    if v in (None, ""):
        return None
    n = int(v)
    if not 1 <= n <= 36:
        raise ValueError("срок места — от 1 до 36 мес")
    return n


def _term(v):
    n = int(v)
    if not 1 <= n <= 12:
        raise ValueError("срок учётки — от 1 до 12 мес")
    return str(n)


BASIS = ("продажа", "замена", "без оплаты")   # основание места (06.12, Макс п.19): пусто — продажа
# «диман» (14.12, Макс 10.12: клиентов Димана больше не подключает) новым местам не ставим; у старых мест остаётся,
# пока учётка не кончится (в долг и замены не входит — shared/debt)


def _basis(v):
    v = (str(v).strip().lower() if v is not None else "")
    if v and v not in BASIS:
        raise ValueError("основание — " + ", ".join(BASIS))
    return v or None


def _platform(v):
    if v not in ("консоль", "пк"):
        raise ValueError("платформа — консоль или пк")
    return v


# что можно менять руками: колонка → (выражение SET, разбор значения)
EDIT = {
    "email": ("email = $2", _text), "password": ("password = $2", _text),
    "recovery_email": ("recovery_email = $2", _text), "note": ("note = $2", _text),
    "term": ("term = $2::sales.term", _term), "platform": ("platform = $2::sales.platform", _platform),
    "activated": ("activated_at = ($2::date)::timestamp AT TIME ZONE 'Europe/Moscow'", _date),
    "written_off": ("written_off = $2", bool),
}
for n in (1, 2, 3):
    EDIT[f"slot{n}_client"] = (f"slot{n}_client = $2", _text)
    EDIT[f"slot{n}_from"] = (f"slot{n}_from = $2", _date)
    EDIT[f"slot{n}_months"] = (f"slot{n}_months = $2", _months)
    EDIT[f"slot{n}_basis"] = (f"slot{n}_basis = $2", _basis)
for n in (1, 2):
    EDIT[f"slot{n}_chat"] = (f"slot{n}_chat = $2", _text)


def parse(field: str, value):
    if field not in EDIT:
        raise HTTPException(400, f"колонку «{field}» руками не меняют")
    expr, conv = EDIT[field]
    if field == "activated" and value in (None, ""):
        raise HTTPException(400, "дата активации нужна")
    try:
        return expr, conv(value)
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e) if str(e) and not str(e).startswith("invalid") else "неверное значение")


@router.get("")
async def listing(view: str = "active", q: str = "", offset: int = 0, sort: str = "", dir: str = "asc", u=Depends(user), d=Depends(db)):
    where = VIEWS.get(view, VIEWS["active"])
    q = q.strip().lower()
    rows = await d.fetch(
        f"""SELECT {COLS} FROM sales.accounts
             WHERE {where} AND ($1 = '' OR id::text = $1
                   OR concat_ws(' ', lower(email), lower(login), lower(recovery_email), lower(note), lower(slot1_client),
                                lower(slot2_client), lower(slot3_client), slot1_chat, slot2_chat) LIKE '%' || $1 || '%')
             ORDER BY (id::text = $1) DESC, {order_by(sort, dir)} LIMIT {PAGE + 1} OFFSET $2""", q, max(offset, 0))
    counts = await d.fetchrow("SELECT count(*) AS all, count(*) FILTER (WHERE NOT coalesce(written_off, false)) AS active, "
                              "count(*) FILTER (WHERE status = 'free') AS free FROM sales.accounts")
    return {"rows": [dict(r) for r in rows[:PAGE]], "more": len(rows) > PAGE, "counts": dict(counts),
            "mail_domain": DOMAIN}


class Edit(BaseModel):
    field: str
    value: str | int | bool | None = None


@router.patch("/{acc_id}")
async def edit(acc_id: int, body: Edit, u=Depends(user), d=Depends(db)):
    expr, value = parse(body.field, body.value)
    row = await d.fetchrow(f"UPDATE sales.accounts SET {expr} WHERE id = $1 RETURNING {COLS}", acc_id, value)
    if not row:
        raise HTTPException(404, "нет такой учётки")
    return dict(row)


class New(BaseModel):
    email: str | None = None
    password: str | None = None
    recovery_email: str | None = None
    term: int = 2
    platform: str = "консоль"
    note: str | None = None


@router.post("")
async def create(body: New, u=Depends(user), d=Depends(db)):
    try:
        email, password, recovery, note = (_text(x) for x in (body.email, body.password, body.recovery_email, body.note))
        term, platform = _term(body.term), _platform(body.platform)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not email or not password:
        raise HTTPException(400, "нужны почта и пароль")
    async with d.acquire() as con, con.transaction():
        acc_id = await con.fetchval(
            "INSERT INTO sales.accounts (email, password, recovery_email, term, platform, note) "
            "VALUES ($1, $2, $3, $4::sales.term, $5::sales.platform, $6) RETURNING id",
            email, password, recovery, term, platform, note)
        if not recovery:   # как mailin.fill_addresses, только сразу: Максу вписывать этот адрес в Microsoft
            await con.execute("UPDATE sales.accounts SET recovery_email = 'acc' || id || '@' || $2 WHERE id = $1",
                              acc_id, DOMAIN)
        row = await con.fetchrow(f"SELECT {COLS} FROM sales.accounts WHERE id = $1", acc_id)
    return dict(row)
