"""02.12: ссылка СБП не открывается («подключение не защищено… может имитировать qr.nspk.ru») — спросить через 5 минут,
прислать ещё раз, снова нет — реквизиты карты; владельца не дёргаем, пока клиент не написал, что перевёл."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from services.dialog import brain, worker
from shared import sales

URL = "https://qr.nspk.ru/BD20103R8J9BDJQC83HRO4MORV5UPLT5"


def order(**kw):
    now = datetime.now(timezone.utc)
    return dict(id=588, chat_id="c1", account_id=1, client_id=2, product="console", months=2, amount=1090, bank="ИП", discount=100,
                method="ip", status="awaiting", pay_id="p", pay_url=URL, pay_gate="alfa", asked_at=None, relinked_at=None,
                asked2_at=None, card_at=None, created_at=now - timedelta(minutes=6), last_origin="bot", last_at=now) | kw


def test_trouble_phrases_from_real_chats():
    for t in ("Не открывается", "Не открывается ссылка", "Пишет подключение не защищено пишет", "Не переходит по ссылке", "Ошибка",
              "Не открывается, в Крыму с этим тяжко, может переводом?", "Не получается перейти по ссылке", "Там ошибку пишет",
              "У меня qr не открывается", "Скиньте еще раз ссылку", "Эту ссылку не могу открыть", "Яблоко, не открывается", "Браузер не пропускает", "Не нажимается на ссылку", "Не открылась", "Не получилось",
              "Я переведу а то по ссылке не открывается", "Не получается оплатить, qr не загружается, выдаёт ошибку"):
        assert brain.pay_trouble(t), t
    for t in ("Завтра уже оплачу, ссылка будет активна?", "Оплатил", "А если не получится подключить?", "Хорошо", "Понял, срок действия ссылки?",
              "А игры не работают без подписки?", "Ссылку на оплату я могу переслать?", "Не получил доступ", "Нет", "Я ещё ссылку не открывал",
              "Я уже оплатил на полгода, до сих пор ничего не получил у другого магазина", "Не какие ссылки переходить не нужно?"):
        assert not brain.pay_trouble(t), t
    assert brain.pay_trouble("Нет", asked=True) and not brain.pay_trouble("Да", asked=True)
    assert brain.PAY_WAIT.search("Завтра уже оплачу") and brain.PAY_FINE.search("Всё, открылось")
    assert not brain.PAY_FINE.search("так и не открылась")


def test_relink_text_keeps_link_and_amount():
    t = sales.relink_text(order())
    assert sales.pay_text(order()) in t and "Яндекс Браузере" in t and t.count(URL) == 1


class DB:
    """Заказ в памяти: UPDATE ... RETURNING меняет его так же, как в базе, отправленное — в out."""
    def __init__(self, o, said=()):
        self.o, self.said, self.out = o, said, []

    async def fetch(self, sql, *a):
        return [self.o] if "FROM sales.orders" in sql else [{"text": t} for t in self.said]

    async def fetchval(self, sql, *a):
        for col in ("relinked_at", "asked2_at", "card_at", "asked_at"):
            if f"SET {col}=now()" in sql:
                if self.o[col] or self.o["status"] != "awaiting":
                    return None
                self.o[col] = datetime.now(timezone.utc)
                return True
        if "SET status='awaiting'" in sql:
            self.o["status"] = "awaiting"
            return True
        return None

    async def execute(self, sql, *a):
        if "INSERT INTO gateway.outbox" in sql:
            self.out.append(a[2])


def dialog(o, said=(), paid=False, dark=False):
    d = worker.Dialog.__new__(worker.Dialog)
    d.db, d.busy, d.alerts = DB(o, said), set(), []

    async def ret(v):
        return v

    async def handoff(chat_id, account_id, reason, summary, client_text, draft, history, **kw):
        d.alerts.append((reason, kw["head"]))
    d.gate_paid, d.pay_shown, d.history = lambda o: ret(paid), lambda c, o: ret(True), lambda c: ret([])
    d.dark, d.handoff = lambda now: ret(dark), handoff
    return d


@pytest.fixture(autouse=True)
def card(monkeypatch):
    """Счёт на карту — без базы: реквизиты есть, банк один."""
    made = []

    async def banks(db):
        return [{"name": "Т-Банк"}]

    async def create(db, chat_id, account_id, client_id, product, months, amount, tz, discount=0, ip=None, gate="alfa"):
        made.append((product, months, amount, discount, ip))
        db.o["status"] = "cancelled"
        return order(id=600, method="card", bank="Т-Банк", amount=amount, discount=discount), 1, 8
    monkeypatch.setattr(sales, "load_banks", banks)
    monkeypatch.setattr(sales, "pay_ready", lambda: True)
    monkeypatch.setattr(sales, "create_order", create)
    monkeypatch.setitem(sales.BANK_REQ, "Т-Банк", ("89990000000", "Иван И."))
    return made


def test_ask_relink_ask_then_card(card):
    """02.12, Леонид: «вторую ссылку, после уточняет, если опять нет, то реквизиты карты, не пингуем макса просто так»."""
    o = order()
    d = dialog(o)
    asyncio.run(d.pay_follow())
    assert d.db.out == [sales.PAY_ASK] and o["asked_at"]
    assert asyncio.run(d.pay_trouble(o, "Нет", [("seller", sales.PAY_ASK), ("client", "Нет")], "t"))
    assert d.db.out[-1] == sales.relink_text(o) and o["relinked_at"]
    # дописал о первой ссылке, пока вторая в пути, — карту ещё не даём
    assert asyncio.run(d.pay_trouble(o, "ошибка", [], "t")) and len(d.db.out) == 2 and not card
    o["relinked_at"] -= timedelta(minutes=6)
    asyncio.run(d.pay_follow())
    assert d.db.out[-1] == sales.PAY_ASK2 and o["asked2_at"] and not card      # сначала уточняем
    assert asyncio.run(d.pay_trouble(o, "Нет", [("seller", sales.PAY_ASK2), ("client", "Нет")], "t"))
    assert card == [("console", 2, 1090, 100, None)] and "89990000000" in d.db.out[-1] and "1090 ₽" in d.db.out[-1]
    assert "скрин" in d.db.out[-1] and URL not in d.db.out[-1] and not d.alerts    # Макса не дёргали ни разу
    n = len(d.db.out)
    assert not asyncio.run(d.pay_trouble(o, "не открывается", [], "t")) and len(d.db.out) == n


def test_second_failure_or_asks_transfer_gets_card_at_once(card):
    for said in ("Опять не открывается", "Может переводом?", "Давайте", "Пришлите реквизиты"):
        o = order(relinked_at=datetime.now(timezone.utc) - timedelta(minutes=2))
        d = dialog(o)
        assert asyncio.run(d.pay_trouble(o, said, [], "t")) and "Т-Банк" in d.db.out[-1] and not d.alerts, said
    assert len(card) == 4
    # просит перевод, не попробовав ссылку, — как раньше, отвечает нейросеть
    d = dialog(order())
    assert not asyncio.run(d.pay_trouble(d.db.o, "Может переводом?", [], "t")) and not d.db.out


def test_silent_after_second_question_is_left_alone(card):
    o = order(relinked_at=datetime.now(timezone.utc) - timedelta(minutes=6))
    d = dialog(o)
    asyncio.run(d.pay_follow())
    assert d.db.out == [sales.PAY_ASK2]
    d.db.o["asked2_at"] = datetime.now(timezone.utc)
    asyncio.run(d.pay_follow())
    assert len(d.db.out) == 1 and not card and not d.alerts


def test_no_card_requisites_only_then_owner(monkeypatch):
    monkeypatch.setattr(sales, "pay_ready", lambda: False)
    o = order(relinked_at=datetime.now(timezone.utc) - timedelta(minutes=2))
    d = dialog(o)
    assert asyncio.run(d.pay_trouble(o, "не открывается", [], "t")) and d.alerts and d.alerts[0][0] == "payment"


def test_screenshot_of_error_is_not_payment():
    """Прод 01.12: скрин ошибки → «Проверяю поступление», «Ошибка» → «Уточню», ссылку второй раз не прислали."""
    o = order(status="checking")
    d = dialog(o)
    assert asyncio.run(d.pay_trouble(o, "Ошибка", [], "t")) and o["status"] == "awaiting" and d.db.out == [sales.relink_text(o)]


def test_paid_later_or_card_not_bothered():
    for o, kw, said in ((order(), {"paid": True}, ()), (order(), {"paid": None}, ()), (order(), {}, ("Завтра оплачу",)),
                        (order(), {}, ("Сейчас оплачу",)),
                        (order(relinked_at=datetime.now(timezone.utc) - timedelta(minutes=6)), {}, ("Открылось, спасибо",))):
        d = dialog(o, said, **kw)
        asyncio.run(d.pay_follow())
        assert not d.db.out and not d.alerts
    assert not asyncio.run(dialog(order(method="card")).pay_trouble(order(method="card"), "не открывается", [], "t"))
    assert not asyncio.run(dialog(order(), paid=True).pay_trouble(order(), "не открывается", [], "t"))
