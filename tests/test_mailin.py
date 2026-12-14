"""Коды с резервных почт учёток (01.12)."""
from datetime import datetime, timedelta, timezone

from services.mailin import logic

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

MS_RU = (b"From: Microsoft account team <account-security-noreply@accountprotection.microsoft.com>\r\n"
         b"To: acc1950@codes.podpiskatut.store\r\n"
         b"Subject: =?utf-8?b?0JrQvtC0INCx0LXQt9C+0L/QsNGB0L3QvtGB0YLQuA==?=\r\n"
         b"Content-Type: text/html; charset=utf-8\r\n\r\n" +
         ("<html><body><p>Используйте этот код безопасности для учетной записи Майкрософт ma***@outlook.com.</p>"
         "<p>Код безопасности: <b>4821736</b></p><p>Если вы не узнаете учетную запись…</p></body></html>").encode())


def test_code_from_microsoft_html():
    sender, subject, text = logic.text_of(MS_RU)
    assert "microsoft" in sender and subject == "Код безопасности"
    assert "<" not in text and logic.find_code(subject, text) == "4821736"


def test_code_variants():
    assert logic.find_code("Microsoft account security code", "Security code: 853021\nIf you didn't request") == "853021"
    assert logic.find_code("", "Your single-use code is: 1234567") == "1234567"
    assert logic.find_code("Xbox", "Ваш код подтверждения\n\n662190\n") == "662190"
    assert logic.find_code("Новый вход", "Мы заметили вход в учётную запись 15.11.2026") is None   # дата — не код


def test_stock_and_chat():
    assert logic.stock_id("ACC1950@codes.podpiskatut.store") == 1950
    assert logic.stock_id("ivan@codes.podpiskatut.store") is None
    assert logic.chat_id("https://www.avito.ru/profile/messenger/channel/u2i-ab~C_d-1") == "u2i-ab~C_d-1"
    assert logic.chat_id("u2u-XyZ") == "u2u-XyZ" and logic.chat_id("Иван 20.10") is None


def test_pick_chat_who_writes_now():
    """Леонид: код — «с кем ведётся диалог сейчас»: писал последним и не раньше 30 мин назад."""
    c = [("", "u2i-a", NOW - timedelta(minutes=50), 0), ("2", "u2i-b", NOW - timedelta(minutes=3), 1),
         ("", "u2i-c", NOW - timedelta(minutes=10), 1), ("", "u2i-d", None, 0)]
    assert logic.pick_chat(c, NOW) == ("2", "u2i-b")
    assert logic.pick_chat([("", "u2i-a", NOW - timedelta(hours=2), 0)], NOW) is None


def test_pick_chat_who_writes_more():
    """02.12, Леонид: «код приходит тому, кто писал последние полчаса, и чаще»."""
    c = [("", "u2i-a", NOW - timedelta(minutes=2), 1),      # написал последним, но одно сообщение
         ("2", "u2i-b", NOW - timedelta(minutes=6), 5),     # переписывается сейчас — ему код
         ("", "u2i-c", NOW - timedelta(minutes=40), 9)]     # писал много, но не в эти полчаса
    assert logic.pick_chat(c, NOW) == ("2", "u2i-b")
    assert "4821736" in logic.code_message("4821736")
