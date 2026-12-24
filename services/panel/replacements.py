"""Кабинет «Замены» (06.12, шаг 2 учёта; Макс п.8: «новый экран "замены": у кого учётка кончается в ближайшие 7 дней и
сколько ему ещё должны, по нему закупаешь заранее»): долг клиентам по всем местам, кому нужна замена, сколько денег на
закупку учёток для замен за 30 дней и кнопка «Выдать замену» (shared/replace). Расчёт — shared/debt."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from services.panel.analytics import SHOPS
from services.panel.deps import db, user
from shared import debt, replace

router = APIRouter(prefix="/api/replacements")
SHOP_GW = [(shop, crm.replace("crm", "gateway")) for shop, crm, _, _ in SHOPS]   # GameNonStop — gateway, PREMIUM — gateway2
NS = {shop: crm.replace("crm", "") for shop, crm, _, _ in SHOPS}
KEEP = ("id", "n", "client", "f", "m", "u", "aend", "aexp", "burned", "chat_id", "shop", "basis", "state", "owed", "debt",
        "buy", "term")


async def debt_now(d) -> dict:
    """Долг клиентам и замены сейчас — для плитки дашборда."""
    return debt.summary(await debt.places(d, SHOP_GW))


@router.get("")
async def listing(u=Depends(user), d=Depends(db)):
    from services.panel import psdb
    if psdb.is_ps(d):   # PlayStation: места, где подписки учётки не хватает до срока клиента
        return await psdb.replacements(d)
    rows = await debt.places(d, SHOP_GW)
    show = [r for r in rows if r["state"] in ("overdue", "week", "month", "later")]
    show.sort(key=lambda r: (["overdue", "week", "month", "later"].index(r["state"]), r["aend"], r["id"], r["n"]))
    done = await d.fetch("SELECT r.at, r.old_account, r.old_slot, r.new_account, r.client, r.until, r.months, r.shop, r.who "
                         "FROM sales.replacements r ORDER BY r.at DESC LIMIT 50")
    return {"summary": debt.summary(rows), "rows": [{k: r.get(k) for k in KEEP} for r in show],
            "done": [dict(x) for x in done], "states": debt.STATES}


class Give(BaseModel):
    account_id: int
    slot: int
    chat: str | None = None


@router.post("")
async def give(body: Give, u=Depends(user), d=Depends(db)):
    from services.panel import psdb
    if psdb.is_ps(d):
        return await give_ps(body, u, d)
    chat = (replace.CHAT.search(body.chat or "") or [None])[0]
    if body.chat and not chat:
        raise HTTPException(400, "в ссылке нет чата Avito (u2i-… или u2u-…)")
    if not chat:   # чат места — из таблицы
        raw = await d.fetchval(f"SELECT slot{1 if body.slot == 1 else 2}_chat FROM sales.accounts WHERE id=$1", body.account_id)
        chat = (replace.CHAT.search(raw or "") or [None])[0]
    if not chat:
        raise HTTPException(409, "У места нет чата клиента — вставьте ссылку на чат Avito")
    ns = await replace.chat_shop(d, chat)
    if ns is None:
        raise HTTPException(400, "Не нашёл этот чат ни в одном магазине — проверьте ссылку")
    shop = next(s for s, x in NS.items() if x == ns)
    err, lines = await replace.replace(d, body.account_id, body.slot, f"panel:{u['login']}", ns, chat, shop)
    if err == "NO_CHAT":
        raise HTTPException(409, "У места нет чата клиента — вставьте ссылку на чат Avito")
    if err:
        raise HTTPException(409, err)
    return {"ok": True, "lines": lines}


async def give_ps(body: Give, u, d) -> dict:
    """Замена PS: место клиента освобождается, кабинет подбирает другую учётку с подпиской на его срок (ps.replace_place),
    данные уходят в чат клиента, если чат заказа известен; иначе — тексты для копирования."""
    from services.panel import ps
    oid = await d.fetchval("SELECT order_id FROM ps.issues WHERE account_id=$1 AND n=$2 AND ended_at IS NULL",
                           body.account_id, body.slot)
    if not oid:
        raise HTTPException(404, "На этом месте уже никого нет — обновите страницу")
    res = await ps.replace_place(oid, ps.IssueIn(send=True), u, d.raw)
    p = res["place"]
    head = (f"Учётка №{p['account_id']}, место {p['n']}, до {p['until']:%d.%m.%Y}. " +
            ("Данные отправлены клиенту в чат." if res["sent"] else "Чата заказа нет — отправьте клиенту сами:"))
    return {"ok": True, "lines": [head] + ([] if res["sent"] else res["texts"])}
