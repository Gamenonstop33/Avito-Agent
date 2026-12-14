"""Номер объявления, магазин, сумма и способ оплаты у покупок (30.11, для авитологов)."""
from datetime import datetime, timedelta, timezone

from shared import sales
from shared.avito import item_id

T = datetime(2026, 11, 12, 15, 0, tzinfo=timezone.utc)


def at(minutes: int) -> datetime:
    return T + timedelta(minutes=minutes)


def test_item_id():
    assert item_id({"id": 4567890123, "title": "x"}) == 4567890123
    assert item_id({"id": "123"}) == 123
    assert item_id({}) is None and item_id(None) is None and item_id("") is None and item_id("abc") is None


def test_pay_types():
    """Леонид 30.11: столбцы — «переводы, ИП, крипта (платега)»."""
    assert sales.PAY_TYPES[:3] == ("Перевод", "ИП", "Крипта (Platega)")
    for label in sales.PAY_FOUND:
        assert f"'{label}'" in sales.PAY_CASE
    assert sales.order_pay({"method": "ip", "pay_gate": "platega"}) == "Крипта (Platega)"
    assert sales.order_pay({"method": "ip", "pay_gate": "alfa"}) == "ИП"
    assert sales.order_pay({"method": "card", "pay_gate": None}) == "Перевод"


def test_money_from_requisites():
    assert sales.money("89995172739\n Максим И.\n7600 отп банк") == 7600
    assert sales.money("9995172739 |  Максим И.  | 2290 альфа - банк") == 2290   # номер без 8 — не сумма
    assert sales.money("+7 999 517-27-39 Максим И. 13 840") == 13840
    assert sales.money("8 999 517 27 39\nМаксим И.\n2100Т - банк") == 2100
    assert sales.money("Максим И.") is None and sales.money("Номер тот же но банк другой ОТП") is None


def test_pay_from_chat():
    order = {"id": 7, "amount": 2190, "method": "ip", "pay_gate": "alfa", "bank": "СБП (ИП)", "created_at": at(0)}
    owner = ("owner", "89995172739\n Максим И.\n1690 т банк", at(20))
    # последние реквизиты — заказа бота
    assert sales.pay_from_chat([("client", "6 мес", at(-1))], [order]) == (2190, "ИП", "заказ бота №7")
    # после заказа владелец прислал свои — по ним
    amount, pay, src = sales.pay_from_chat([owner], [order])
    assert (amount, pay) == (1690, "Перевод") and src.startswith("реквизиты владельца")
    # «Максим И.» ещё раз без суммы — сумма из его реквизитов рядом
    again = [("owner", "89995172739 Максим И. 13 840", at(0)), ("owner", "Максим И.", at(1))]
    assert sales.pay_from_chat(again, [])[:2] == (13840, "Перевод")
    # реквизиты без суммы, сумма — его сообщением рядом
    split = [("owner", "Номер тот же но банк другой ОТП", at(0)), ("owner", "1 090 ₽", at(2))]
    amount, pay, src = sales.pay_from_chat(split, [])
    assert (amount, pay) == (1090, "Перевод") and "соседнее" in src
    assert sales.pay_from_chat([("owner", "USDT TRC20 кошелёк, 4190", at(0))], [])[:2] == (4190, "Крипта (Platega)")
    assert sales.pay_from_chat([("client", "привет", at(0))], []) == (None, "Не найдено", "")
    # учётку выдали кнопкой VK («вручную»): сумма — из реквизитов, нет суммы — из заказа (по прайсу)
    hand = {"id": 9, "amount": 3590, "method": "card", "pay_gate": None, "bank": "вручную", "created_at": at(30)}
    amount, pay, src = sales.pay_from_chat([("owner", "89995172739 Максим И.", at(0))], [hand])
    assert (amount, pay) == (3590, "Перевод") and "из заказа №9" in src
    # реквизиты без суммы и без заказа — по прайсу срока
    amount, pay, src = sales.pay_from_chat([("owner", "89995172739 Максим И.", at(0))], [], 2390)
    assert (amount, pay) == (2390, "Перевод") and "по прайсу" in src
    # заказа в окне нет, а реквизиты бота в переписке есть
    bot = ("bot", "Оплата по СБП — откройте ссылку:\nhttps://qr.nspk.ru/AD1\nСумма: 4190 ₽ (со скидкой за отзыв)", at(0))
    assert sales.pay_from_chat([bot], [])[:2] == (4190, "ИП")


def test_owner_sbp_link():
    """19.11: владелец прислал ссылку СБП сообщением-ссылкой, сумма — его фразой рядом («14 мес за 4990»)."""
    msgs = [("owner", "14 мес за 4990", at(0)), ("owner", "https://qr.nspk.ru/AS200012BEUN8NBI97F9C1JA9PCADTJ1", at(2))]
    amount, pay, src = sales.pay_from_chat(msgs, [])
    assert (amount, pay) == (4990, "ИП") and "соседнее" in src
    assert sales.money("https://qr.nspk.ru/AS20005JBRMMF8TF8OTOKPTSHOOGB4CQ") is None   # цифры ссылки — не сумма
