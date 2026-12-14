"""14.12, Макс (GameNonStop): «нужно чтобы всегда прайс отправлял… там был конкретный запрос нужна подписка» — в первом
ответе прайс при любом вопросе; «не отправил реквизиты на оплату» — на «На 2 месяца» нейросеть заполнила заказ на 990 ₽
вместо 1 090 ₽, проверка цены его сняла, клиенту «Уточню», а Макс увидел через 2 ч — счёт по прайсу."""
import asyncio

import pytest

from services.dialog import brain, worker
from shared import catalog, sales

PRICE = "🎮 XBOX ULTIMATE дом консоль\n2 мес — 1 190₽\n6 мес — 2 390₽"


def test_first_reply_always_has_price():
    reply = "На Xbox One S подписка работает. Советую 6 или 12 мес — так выгоднее."
    assert "1 190₽" not in brain.render_reply(reply, PRICE, first=True)          # как было
    out = brain.render_reply(reply, PRICE, first=True, always=True)
    assert out.count("1 190₽") == 1 and out.index("One S") < out.index("1 190₽")   # сначала ответ, потом прайс
    game = "Mortal Kombat 11 в подписке нет — можем продать её отдельно, интересно?"
    assert brain.render_reply(game, PRICE, first=True, always=True).count("2 390₽") == 1
    # подписка действует, купить не просит — без прайса, как раньше
    assert "1 190₽" not in brain.render_reply(reply, PRICE, first=True, sell=False, always=True)
    # не первый ответ — always ни на что не влияет
    assert "1 190₽" not in brain.render_reply(reply, PRICE, always=True)


def test_price_always_exceptions():
    assert brain.price_always(None, "Подписка работает.", None, False)
    assert brain.price_always("console", "x", {"reason": "game"}, False)
    assert not brain.price_always("pc", "x", None, False)
    assert not brain.price_always("both", "x", None, False)
    assert not brain.price_always(None, brain.PC_TERMS_HEAD + " …", None, False)
    assert not brain.price_always(None, "x", {"reason": "problem"}, False)
    assert not brain.price_always(None, "x", {"reason": "payment"}, False)
    assert not brain.price_always(None, "x", None, True)                        # «подписка слетела»
    assert not brain.price_always(None, "2 мес — 1 190 ₽, 4 мес — 1 890 ₽, 6 мес — 2 390 ₽", None, False)


def test_list_price_ok():
    assert brain.list_price_ok("На 2 месяца", 1190)
    assert brain.list_price_ok("давайте за 1090", 1190)
    assert not brain.list_price_ok("2 месяца за 495 рублей", 1190)               # торг — счёт не выставляем


def make(monkeypatch, new=True):
    made = []

    async def load(db):
        return [], {"console": {2: 1190, 6: 2390}}

    async def create(db, chat_id, account_id, client_id, product, months, amount, tz, discount=0, ip=None, gate="alfa"):
        made.append((product, months, amount, discount))
        return dict(id=700, method="card", bank="Т-Банк", amount=amount, discount=discount, product=product,
                    months=months, status="awaiting", pay_url=None, pay_gate="alfa"), 1, 8

    async def ret(v):
        return v
    monkeypatch.setattr(catalog, "load", load)
    monkeypatch.setattr(sales, "pay_ready", lambda: True)
    monkeypatch.setattr(sales, "create_order", create)
    monkeypatch.setitem(sales.BANK_REQ, "Т-Банк", ("89990000000", "Иван И."))
    d = worker.Dialog.__new__(worker.Dialog)
    d.db, d.alfa, d.platega = None, None, None
    d.history, d.link_failed, d.pay_mode = (lambda c: ret([])), (lambda c: ret(False)), (lambda: ret("card"))
    return d, made


def order_reply(d, price, said, new=True):
    dec = brain.Decision(reply="Отлично!", handoff=None, stage=None, order={"product": "console", "months": 2,
                                                                         "price": price})
    return asyncio.run(d.make_order("c1", 1, 2, dec, "Отлично!", said, new, None, said))


def test_wrong_llm_price_gets_list_price_invoice(monkeypatch):
    d, made = make(monkeypatch)
    text, order = order_reply(d, 990, "Да")
    assert order and made == [("console", 2, 1090, 100)] and "1090" in text.replace(" ", "")
    d, made = make(monkeypatch)
    text, order = order_reply(d, 990, "2 месяца за 990")                         # своя сумма клиента — как раньше
    assert order is None and not made and "Уточню" in text
