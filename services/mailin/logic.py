"""Разбор писем на резервные почты учёток (01.12): код из письма Microsoft, учётка по адресу, кому отдать код.
Чистые функции — без базы и сети (тесты tests/test_mailin.py)."""
import html
import re
from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser

# «Код безопасности: 1234567», «Security code: 123456», «Используйте этот код … 123456»
CODE_NEAR = re.compile(r"(?i)(?:код\w*|code)[^\d\n]{0,80}?(?<!\d)(\d{4,8})(?!\d)")
CODE_LINE = re.compile(r"(?m)^\s*(\d{6,8})\s*$")   # код отдельной строкой
ACC = re.compile(r"(?i)^acc(\d+)$")
CHAT_ID = re.compile(r"(u2[iu]-[\w~-]+)")
ACTIVE = timedelta(minutes=30)   # «с кем ведётся диалог сейчас»: клиент писал не раньше 30 мин назад


def text_of(raw: bytes) -> tuple[str, str, str]:
    """(отправитель, тема, текст) письма; html без тегов, если нет text/plain."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    body = msg.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body else ""
    if body is not None and body.get_content_type() == "text/html":
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
        text = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d|table)>", "\n", text)   # блоки — с новой строки,
        text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", text))                     # <b>код</b> — в той же
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return str(msg.get("From", "")), str(msg.get("Subject", "")), text


def find_code(subject: str, text: str) -> str | None:
    for src in (text, subject):
        m = CODE_NEAR.search(src or "")
        if m:
            return m.group(1)
    m = CODE_LINE.search(text or "")
    return m.group(1) if m else None


def stock_id(address: str) -> int | None:
    """acc1950@codes… → 1950."""
    m = ACC.match((address or "").split("@")[0])
    return int(m.group(1)) if m else None


def chat_id(value: str | None) -> str | None:
    """Чат из ссылки места в таблице («…/messenger/channel/u2i-…») или сам id."""
    m = CHAT_ID.search(value or "")
    return m.group(1) if m else None


def pick_chat(candidates: list[tuple[str, str, datetime | None, int]], now: datetime) -> tuple[str, str] | None:
    """candidates — (магазин, чат, когда клиент писал последний раз, сколько сообщений написал за ACTIVE).
    Код — клиенту, который писал за последние ACTIVE, а из таких — тому, кто писал чаще; поровну — кто последним
    (02.12, Леонид: «код приходит тому, кто писал последние полчаса, и чаще»)."""
    live = [c for c in candidates if c[2] and now - c[2] <= ACTIVE]
    if not live:
        return None
    best = max(live, key=lambda c: (c[3], c[2]))
    return best[0], best[1]


def code_message(code: str) -> str:
    return f"Код подтверждения: {code}\nВведите его на консоли (или там, где его просят)."
