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
    alive = live(candidates, now)
    if not alive:
        return None
    best = max(alive, key=lambda c: (c[3], c[2]))
    return best[0], best[1]


def code_message(code: str) -> str:
    return f"Код подтверждения: {code}\nВведите его на консоли (или там, где его просят)."


# ---------- 13.12: клиентов учётки пишут сразу несколько — кто ждёт код, решает DeepSeek по переписке ----------
# Случай №3297: место 1 купили в 12:14, место 2 — в 13:01; код в 13:10 ушёл первому — он переписывался с Максом чаще,
# хотя свой код уже получил в 12:22. Леонид: «понимать, кто код ждёт, а кто нет; если оба ждут — Максу».
HISTORY = timedelta(hours=1)   # переписка каждого чата за этот час
WAIT_SYSTEM = (
    "Ты помогаешь магазину подписок Xbox Game Pass. Клиенту выдают общую учётку Microsoft (логин и пароль), на одной "
    "учётке бывает несколько клиентов. При входе Microsoft присылает код на почту учётки, и этот код нужно переслать "
    "в чат тому клиенту, который прямо сейчас входит в учётку и ждёт код.\n"
    "Тебе дают переписку нескольких клиентов ОДНОЙ учётки за последний час (бот и продавец — со стороны магазина) и "
    "факты по каждому. Определи, кто из них СЕЙЧАС ждёт код входа: только что получил логин и пароль и входит, написал "
    "«код», пишет, что консоль или сайт просит код, ввёл почту и пароль, спрашивает, куда придёт код, и т. п.\n"
    "НЕ ждёт: уже вошёл и пишет о другом (игры, интернет, профиль, настройки консоли), ещё не оплатил, уже получил код "
    "и после этого пишет не про вход, разговор давно затих.\n"
    'Ответь только JSON: {"waiting": ["A"], "why": "коротко по-русски, почему"}. В waiting — метки всех, кто ждёт '
    "код: может быть пусто, одна или несколько.")
LABELS = "ABCDEFGH"
WHO = {"client": "клиент", "bot": "бот", "owner": "продавец", "system": "система"}
SECRET = re.compile(r"(?i)(пароль|password)(\s*:?\s*)\S+")   # пароль учётки из выдачи в DeepSeek не шлём


def _ago(t: datetime | None, now: datetime) -> str:
    return f"{max(0, int((now - t).total_seconds() // 60))} мин назад" if t else ""


def wait_prompt(chats: list[dict], now: datetime) -> str:
    """chats — [{msgs: [(когда, origin, type, text)], got, code_sent, wait}] в порядке меток A, B, …
    got — когда клиент получил эту учётку, code_sent — когда ему уже пересылали код по ней, wait — когда бот
    пообещал прислать код («код придёт сюда» в ответ на «код»)."""
    parts = ["Пришёл код входа на учётку."]
    for label, c in zip(LABELS, chats):
        facts = []
        if c.get("got"):
            facts.append(f"получил эту учётку {_ago(c['got'], now)}")
        facts.append(f"код по этой учётке ему уже пересылали {_ago(c['code_sent'], now)}" if c.get("code_sent")
                     else "кода по этой учётке ему ещё не пересылали")
        if c.get("wait"):
            facts.append(f"{_ago(c['wait'], now)} написал «код», бот ответил, что код придёт в чат")
        lines = []
        for at, origin, kind, text in c["msgs"]:
            body = (" ".join(SECRET.sub(r"\1\2***", text or "").split())[:300]
                    or f"[{'фото' if kind == 'image' else kind or 'вложение'}]")
            lines.append(f"  {_ago(at, now)} · {WHO.get(origin, origin)}: {body}")
        parts.append(f"\nКлиент {label}: " + "; ".join(facts) + ".\nПереписка:\n"
                     + ("\n".join(lines) if lines else "  (за час сообщений нет)"))
    return "\n".join(parts)


def waiting_from(answer: dict, n: int) -> tuple[list[int], str]:
    """Ответ DeepSeek → номера ждущих (0 — A) и почему. Мусор в ответе — пропускаем."""
    labels = {x.strip().upper() for x in (answer.get("waiting") or []) if isinstance(x, str)}
    return [i for i, label in enumerate(LABELS[:n]) if label in labels], str(answer.get("why") or "")[:300]


def live(candidates: list[tuple], now: datetime) -> list[tuple]:
    """Кто писал за последние ACTIVE — (магазин, чат, когда писал последний раз, …)."""
    return [c for c in candidates if c[2] and now - c[2] <= ACTIVE]


# ---------- 14.12: письма Microsoft без кода, после которых учётку могут увести ----------
# Разбор почты 01–14.12: №2043 — клиент добавил свою почту в защитные данные, №3240 — запущена замена всех защитных
# данных на чужой gmail; бот такие письма только складывал. Леонид: «сначала алерт».
SECURITY = (   # (признак в теме или тексте, что сказать Максу, откуда взять подробность)
    (re.compile(r"(?i)replace all of the security info|заменить все сведения"),
     "запущена ЗАМЕНА всех защитных данных — Microsoft выждет около 30 дней, и учётка уйдёт",
     re.compile(r"(?i)with the following info:\s*(\S+?)\.?(?:\s|$)")),
    (re.compile(r"(?i)security info was (?:recently )?added|сведения для защиты\w* .*добавлен"),
     "в защитные данные добавили новую почту или телефон",
     re.compile(r"(?i)added to the Microsoft account \S+\s*\n\s*(\S+)")),
    (re.compile(r"(?i)password change|password for the Microsoft account .* was just changed|изменени\w* пароля|пароль .*изменен"),
     "сменили пароль", None),
    (re.compile(r"(?i)app\(s\) connected|connected to the Microsoft account|приложени\w* .*подключ"),
     "подключили приложение",
     re.compile(r"(?im)^\s*(.+?) connected to the Microsoft account")),
)
QUIET = re.compile(r"(?i)new sign-in detected|новый вход")   # входы с IP — пока только храним


def security_event(sender: str, subject: str, text: str) -> str | None:
    """Что случилось с учёткой — по-русски для Макса; None — письмо не про безопасность. Незнакомое письмо Microsoft без
    кода — тоже событие (вдруг новый вид: восстановление, необычная активность), только про входы молчим."""
    if "microsoft" not in (sender or "").lower():
        return None
    both = f"{subject}\n{text}"
    for sign, what, detail in SECURITY:
        if sign.search(both):
            m = detail.search(text or "") if detail else None
            return what + (f": {m.group(1).strip()}" if m else "")
    if QUIET.search(both):
        return None
    return f"письмо Microsoft «{(subject or '').strip()[:120]}»"
