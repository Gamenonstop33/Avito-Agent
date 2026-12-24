"""PlayStation Plus (ТЗ Макса 22.12.2026, Леонид 23.12: «подготовь пока доп кабинет для пс, таблицу в бд, правила и прочее,
пока Макс не ответил»): общий склад учёток PS двух магазинов, закупка в USDT, заказы, выдача мест, учёт.

Здесь — схема ps.* и правила учёта без базы (их проверяют тесты). Что ещё не решено с Максом, вынесено в ps.settings
и правится без кода: раскладка мест на учётке (Макс: «на 1 аккаунт 2 консоли пс5 и две консоли пс4», а Sony даёт
основную PS4 и общий доступ PS5 только одной консоли каждого вида), подсказки цен поставщика в USDT (сколько стоит сама
учётка — не подтверждено). Продажа ботом и выдача после оплаты — shared/ps_sale.py."""
import base64
import hashlib
import hmac
import re
import struct
import time
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

KOP = Decimal("0.01")
CONSOLES = ("ps4", "ps5")
TARIFFS = ("essential", "extra", "deluxe")          # по возрастанию: Deluxe включает Extra
TARIFF_CODE = {"extra": "X", "deluxe": "D", "essential": "E"}
TARIFF_NAME = {"extra": "PS Plus Extra", "deluxe": "PS Plus Deluxe", "essential": "PS Plus Essential"}
TAX, ACQ = Decimal("0.06"), Decimal("0.007")        # налог ИП и эквайринг — как у Xbox (analytics.TAX/ACQ)
ORDER_STATUS = ("created", "paid", "issued", "part_refunded", "refunded", "cancelled")

# раскладка мест новой учётки — Макс 23.12: «на 1 аккаунт 4 консоли … 2 пс5 и 2 пс4», каждой консоли свой резервный код.
# Макс (через Леонида, 23.12): «осн и допа нет» — инструкция одна на PS4 и одна на PS5, все места равные (kind primary).
# Леонид 24.12: на новой учётке всегда 2+2 — переключателя нет; kind extra остался только в схеме (pick_place его умеет)
DEFAULT_PLACES = [{"console": "ps4", "kind": "primary"}, {"console": "ps4", "kind": "primary"},
                  {"console": "ps5", "kind": "primary"}, {"console": "ps5", "kind": "primary"}]
# прайс поставщика (скрин Макса 23.12), USDT: регион → тариф → {месяцев: цена}. Учётка под подписку — 0,5 USDT,
# повышение тарифа — сумма апгрейда + upgrade_fee. Это подсказки формы, в учёт идёт то, что внесли по факту.
DEFAULT_SUPPLIER = {
    "account": 0.5,
    "regions": {
        "UA": {"essential": {"1": 6.8, "3": 14.5, "12": 32.0}, "extra": {"1": 9.5, "3": 23.0, "12": 52.5},
               "deluxe": {"1": 11.0, "3": 26.0, "12": 59.5}, "ea": {"1": 5.0, "12": 20.5}, "upgrade_fee": 2.5},
        "TR": {"essential": {"1": 10.5, "3": 24.0, "12": 62.0}, "extra": {"1": 15.0, "3": 38.0, "12": 102.0},
               "deluxe": {"1": 17.0, "3": 44.0, "12": 117.0}, "ea": {"1": 6.1, "12": 35.0}, "upgrade_fee": 1.5},
    },
}


def supplier_cost(sup: dict, region: str, item: str, months: int = 12) -> float | None:
    """Цена поставщика в USDT: item — тариф, «ea» или «account»; нет в прайсе — None."""
    if item == "account":
        return sup.get("account")
    return ((sup.get("regions") or {}).get(region) or {}).get(item, {}).get(str(months))


DEFAULT_PRICES = {("deluxe", False): (1490, 2890), ("deluxe", True): (2190, 3690),   # (PS4, PS5), ₽ за 12 мес
                  ("extra", False): (1390, 2590), ("extra", True): (2090, 3390)}
DEFAULT_SHOW = {("deluxe", False): "main", ("deluxe", True): "main", ("extra", False): "request", ("extra", True): "alt"}


def sku(console: str, tariff: str, ea: bool, months: int = 12, region: str = "UA", fmt: str = "P3") -> str:
    """UA-P3-PS5-D-EA-12 (ТЗ стр. 1)."""
    return "-".join([region, fmt, console.upper(), TARIFF_CODE[tariff]] + (["EA"] if ea else []) + [str(months)])


def title(console: str, tariff: str, ea: bool, months: int = 12) -> str:
    return f"{TARIFF_NAME[tariff]}{' + EA Play' if ea else ''} · {console.upper()} · {months} мес"


def money(x) -> Decimal:
    return Decimal(str(x or 0)).quantize(KOP, ROUND_HALF_UP)


def batch_rate(rub, usdt) -> Decimal:
    """Курс партии = списанные рубли / зачисленные USDT (комиссия обменника уже внутри, второй раз не прибавлять)."""
    rub, usdt = Decimal(str(rub)), Decimal(str(usdt))
    if usdt <= 0:
        raise ValueError("USDT должно быть больше нуля")
    return (rub / usdt).quantize(Decimal("0.00000001"), ROUND_HALF_UP)


# Курс USDT для закупки (24.12, Леонид: «нахуй тебе знать пополнение? у тебя есть прайс… расход по прайсу и курсу»):
# одно число в «Расходах» PS, рубли закупки = USDT × курс. По умолчанию — пример ТЗ (стр. 2): котировка 84,40, обменник
# удерживает 1,5% → 84,40 / 0,985 ≈ 85,69 ₽ за 1 USDT; комиссия уже внутри, 1,5% как у Xbox сверху не прибавляем.
DEFAULT_RATE = batch_rate(Decimal("84.40"), Decimal("0.985"))


@dataclass
class Wallet:
    """Кошелёк USDT по средневзвешенному курсу остатка: пополнение меняет курс, трата — нет."""
    usdt: Decimal = Decimal(0)
    rate: Decimal | None = None
    rub: Decimal = Decimal(0)          # во что обошёлся остаток

    def topup(self, rub, usdt) -> None:
        rub, usdt = Decimal(str(rub)), Decimal(str(usdt))
        new = self.usdt + usdt
        if self.usdt > 0 and self.rate is not None:
            self.rub += rub
            self.rate = (self.rub / new).quantize(Decimal("0.00000001"), ROUND_HALF_UP)
        else:   # остатка не было (или ушли в минус — тратили до пополнения): курс — этой партии
            self.rate = batch_rate(rub, usdt)
            self.rub = self.rate * max(new, Decimal(0))
        self.usdt = new

    def spend(self, usdt) -> Decimal | None:
        """Курс, по которому ушла трата (None — пополнений ещё не было)."""
        usdt = Decimal(str(usdt))
        rate = self.rate
        self.usdt -= usdt
        self.rub = self.rub - usdt * rate if rate is not None and self.usdt > 0 else Decimal(0)
        return rate


def wallet(events) -> Wallet:
    """events: [(at, 'topup', usdt, rub) | (at, 'spend', usdt, None)] — по времени."""
    w = Wallet()
    for _, kind, usdt, rub in sorted(events, key=lambda e: (e[0], e[1] != "topup")):
        w.topup(rub, usdt) if kind == "topup" else w.spend(usdt)
    return w


def add_months(d: date, n: int) -> date:
    """Через n календарных месяцев; в конце короткого месяца — последний день (31.01 + 1 = 28/29.02)."""
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(d.day, monthrange(y, m)[1]))


def tariff_covers(have: str | None, want: str) -> bool:
    """Deluxe закрывает заказ Extra; Extra на заказ Deluxe — нельзя (ТЗ: «выдачу Extra по заказу Deluxe блокировать»)."""
    return have in TARIFFS and TARIFFS.index(have) >= TARIFFS.index(want)


def covered_until(cycles, component: str, tariff: str | None = None, on: date | None = None) -> date | None:
    """До какого дня учётка непрерывно даёт компонент (PS Plus нужного тарифа или EA Play), начиная с on."""
    spans = sorted((c["starts_on"], c["ends_on"]) for c in cycles if c["component"] == component
                   and (component != "plus" or tariff_covers(c.get("tariff"), tariff)))
    end = None
    for s, e in spans:
        if on is not None and e <= on:
            continue
        if end is None:
            if on is not None and s > on:
                return None
            end = e
        elif s <= end:
            end = max(end, e)
        else:
            break
    return end


def deficit(until: date, cycles, tariff: str, ea: bool, on: date) -> dict:
    """Сколько дней не хватает до обещанного клиенту срока: {'plus': дни, 'ea': дни} (0 — хватает)."""
    out = {}
    for comp in ("plus", "ea") if ea else ("plus",):
        end = covered_until(cycles, comp, tariff if comp == "plus" else None, on)
        out[comp] = (until - on).days if end is None else max(0, (until - end).days)
    return out


def tariff_on(cycles, on: date) -> str | None:
    """Тариф PS Plus учётки в этот день."""
    cur = [c for c in cycles if c["component"] == "plus" and c["starts_on"] <= on < c["ends_on"]]
    return max((c["tariff"] for c in cur), key=TARIFFS.index, default=None)


@dataclass
class Place:
    account_id: int
    n: int
    console: str
    kind: str
    account_created: datetime
    busy: bool = False
    cycles: list = field(default_factory=list)
    sold: int = 0                  # сколько мест учётки уже продано (первичные выдачи)


def pick_place(places: list[Place], console: str, tariff: str, ea: bool, until: date, on: date,
               allow_extra: bool = True) -> tuple[Place | None, dict]:
    """Свободное место под заказ: нужная консоль и тариф, хватает срока; сначала учётки ровно под товар (Deluxe без EA
    не занимает учётку с EA Play, Extra — учётку Deluxe, пока есть подходящая), затем учётки, где уже есть продажи
    (одна продажа с учётки — убыток, ТЗ стр. 6), затем основные места, затем дольше всех действующие, затем старые.
    Не хватает срока ни на одной — место с наименьшей нехваткой и сама нехватка (кабинет предупреждает)."""
    best, best_key, best_def = None, None, {}
    for p in places:
        if p.busy or p.console != console or (p.kind == "extra" and not allow_extra):
            continue
        d = deficit(until, p.cycles, tariff, ea, on)
        if covered_until(p.cycles, "plus", tariff, on) is None or (ea and covered_until(p.cycles, "ea", None, on) is None):
            continue   # нет действующей подписки нужного тарифа (или EA Play) — не выдаём
        short = sum(d.values())
        have = tariff_on(p.cycles, on)
        extra_goods = (not ea and covered_until(p.cycles, "ea", None, on) is not None) + (have != tariff)
        key = (short > 0, short, extra_goods, -min(p.sold, 99), p.kind != "primary",
               -(covered_until(p.cycles, "plus", tariff, on) - on).days, p.account_created, p.account_id, p.n)
        if best_key is None or key < best_key:
            best, best_key, best_def = p, key, d
    return best, best_def


def split(total, n: int) -> list[Decimal]:
    """Поровну на n долей до копейки, остаток округления — на последнюю (ТЗ стр. 4)."""
    total = money(total)
    if n <= 0:
        return []
    part = (total / n).quantize(KOP, ROUND_HALF_UP)
    return [part] * (n - 1) + [total - part * (n - 1)]


def order_money(payments) -> Decimal:
    """Выручка заказа: оплаты минус возвраты."""
    return money(sum((Decimal(str(p["amount"])) * (1 if p["kind"] == "in" else -1) for p in payments), Decimal(0)))


def account_shares(purchases_rub, first_issues: list[int]) -> dict[int, Decimal]:
    """Себестоимость учётки на заказы: поровну между первичными выдачами (order_id по порядку выдачи)."""
    return dict(zip(first_issues, split(purchases_rub, len(first_issues))))


def recognized_on(paid_on: date, first_issue_on: date | None, expired_on: date | None) -> date | None:
    """Когда закупка ложится в расходы периода: при первой продаже с учётки (или в день закупки, если продажи уже были);
    учётка без продаж — списывается целиком в день окончания подписки; до того — «нераспределённая» (None).
    Так сумма по месяцам равна закупке, а следующие продажи с той же учётки идут без себестоимости — это и есть
    пересчёт долей «корректировкой текущей датой» (ТЗ стр. 4). Доля на заказ для сравнения — account_shares."""
    if first_issue_on is not None:
        return max(paid_on, first_issue_on)
    return expired_on


def period_result(revenue, cost, ads, other=0) -> dict:
    """Результат продаж за период (ТЗ стр. 4): выручка → валовая → операционный итог → маржа."""
    revenue, cost, ads, other = money(revenue), money(cost), money(ads), money(other)
    tax, acq = money(revenue * TAX), money(revenue * ACQ)
    gross = revenue - cost
    op = gross - ads - tax - acq - other
    return {"revenue": revenue, "cost": cost, "gross": gross, "ads": ads, "tax": tax, "acq": acq, "other": other,
            "result": op, "margin": None if revenue <= 0 else (op / revenue * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)}


# ---------- тексты клиенту (Макс в Telegram 22.12, «это для авто выдачи для плейстейшн») ----------

# ---------- данные учётки от поставщика (Макс 21.12: «тут вот так информация в базу», клиенту — логин, пароль PSN
# и один резервный код) ----------

_FIELDS = (  # подпись в сообщении поставщика → поле; «пароль от почты» раньше просто «пароля»
    ("mail_password", r"пароль\s*(?:от\s*)?(?:почты|e-?mail|outlook|ящика)"),
    ("password", r"пароль(?:\s*(?:от\s*)?(?:psn|аккаунта|учётки|учетки|ps))?|password"),
    ("login", r"почта|логин|e-?mail|login"),
    ("birthday", r"дата\s*рождения|д\.?\s*р\.?|birthday|date\s*of\s*birth"),
    ("totp", r"2\s*fa|2\s*фа|ключ\s*2fa|authenticator|аутентификатор"),
    ("codes", r"резервн\w*\s*код\w*|backup\s*codes?|коды"),
)
_LINE = re.compile(r"^\s*(" + "|".join(f"(?P<{k}>{rx})" for k, rx in _FIELDS) + r")\s*[-:–—=]?\s*(?P<v>.*?)\s*$", re.I)


def clean_codes(text) -> list[str]:
    """Резервные коды PSN — 6 знаков, буквы с регистром (hsp9bw, 4jFBbu): регистр не трогаем, дубли убираем."""
    out = []
    for c in text if isinstance(text, (list, tuple)) else [text]:
        for x in re.split(r"[\s,;]+", c or ""):
            if x and x not in out:
                out.append(x)
    return out


def clean_totp(secret: str | None) -> str | None:
    """Ключ 2FA (base32) без пробелов; не base32 — ValueError."""
    s = re.sub(r"[\s-]+", "", secret or "").upper().rstrip("=")
    if not s:
        return None
    if not re.fullmatch(r"[A-Z2-7]+", s):
        raise ValueError("ключ 2FA — латиница A–Z и цифры 2–7")
    base64.b32decode(s + "=" * (-len(s) % 8))
    return s


def totp(secret: str, at: float | None = None, digits: int = 6, step: int = 30) -> tuple[str, int]:
    """Текущий код приложения-аутентификатора (RFC 6238, SHA-1) и сколько секунд он ещё действует."""
    s = clean_totp(secret)
    key = base64.b32decode(s + "=" * (-len(s) % 8))
    now = time.time() if at is None else at
    h = hmac.new(key, struct.pack(">Q", int(now // step)), hashlib.sha1).digest()
    o = h[-1] & 15
    n = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** digits
    return str(n).zfill(digits), step - int(now % step)


def _header(low: str) -> dict:
    t = next((t for t in ("deluxe", "extra", "essential") if t in low), None) or \
        ("deluxe" if re.search(r"делюкс|люкс", low) else "extra" if "экстра" in low else None)
    if not t:
        return {}
    out = {"tariff": t, "ea": bool(re.search(r"\bea\b|ea\s*play", low))}
    mm = re.search(r"(\d{1,2})\s*(?:m\b|мес|month)", low)
    if mm:
        out["months"] = int(mm.group(1))
    if re.search(r"\bua\b|укр", low):
        out["region"] = "UA"
    elif re.search(r"\btr\b|тур", low):
        out["region"] = "TR"
    return out


_CODE_LINE = re.compile(r"[A-Za-z0-9]{4,12}(?:[\s,;]+[A-Za-z0-9]{4,12})*[\s,;]*")


def parse_supplier(text: str) -> dict:
    """Сообщение поставщика → поля учётки. Первая строка вида «Deluxe 12m UA» — тариф, срок, регион; дальше «Почта -»,
    «Пароль от PSN -», «Пароль от Почты -», «Дата рождения:», «2FA :», «Резервные коды -» (значение может быть и на
    следующей строке, коды — на нескольких). Дату рождения не переводим в дату: 1/6/1980 — то ли 1 июня, то ли 6 января."""
    out: dict = {"codes": []}
    want = None
    for ln in (x.strip() for x in (text or "").splitlines()):
        if not ln:
            continue
        m = _LINE.match(ln)
        key = next((k for k, _ in _FIELDS if m.group(k)), None) if m else None
        if want == "codes" and not key and _CODE_LINE.fullmatch(ln):
            key, v = "codes", ln                      # коды столбиком — до первой строки не из кодов
        elif want and want != "codes":
            key, v, want = want, ln, None             # «Логин:» и значение строкой ниже
        elif key:
            v, want = m.group("v"), None
            if not v:
                want = key
                continue
            if key == "codes":
                want = "codes"
        else:
            want = None
            if "tariff" not in out:
                out.update(_header(ln.lower()))
            continue
        if key == "codes":
            out["codes"] += [c for c in clean_codes(v) if c not in out["codes"]]
        elif key == "totp":
            out["totp"] = re.sub(r"\s+", "", v)
        elif key not in out:
            out[key] = v
    return out


INSTR_PS4 = """🎮 Инструкция для PlayStation 4

1️⃣ Добавление пользователя
Включите консоль и выберите:
«Новый пользователь» → «Создать пользователя» → «Принять» → «Далее».
❗ Не выбирайте гостевой вход.

2️⃣ Вход в аккаунт
Введите полученные логин и пароль.
Нажмите «Войти в сеть».
Если потребуется двухэтапная проверка, выберите «Проблемы с получением кода?» → «Войти с помощью резервного кода».
Введите полученный резервный код.
Пропустите необязательные вступительные окна.

3️⃣ Активация основной консоли
При появлении предложения активировать консоль как основную обязательно нажмите «Активировать».
Если предложение не появилось, проверьте вручную:
⚙️ Настройки → Управление учётной записью → Активировать как основную PS4.
«Активировать» — нажимаем.
«Деактивировать» — если доступна только эта кнопка, всё уже активировано.

4️⃣ Скачивание игр
На добавленном аккаунте откройте PlayStation Plus → Каталог игр → Выберите игру → Загрузить.
Переключитесь на свой личный аккаунт и после установки запускайте игру.

✅ Готово! Приятной игры!"""

INSTR_PS5 = """🎮 Инструкция для PlayStation 5

1️⃣ Добавление пользователя
Включите консоль и выберите:
«Добавить пользователя» → «Начать» → «Принимаю» → «Подтвердить».
❗ Не выбирайте гостевой вход.

2️⃣ Вход в аккаунт
Введите полученные логин и пароль.
Нажмите «Войти в сеть».
Если потребуется двухэтапная проверка, выберите «Проблемы с получением кода?» → «Войти с помощью резервного кода».
Введите полученный резервный код.
Пропустите необязательные вступительные окна.

3️⃣ Включение общего доступа
При появлении предложения включить общий доступ обязательно нажмите «Включить».
Если предложение не появилось, проверьте вручную:
⚙️ Настройки → Пользователи и учётные записи → Другое → Общий доступ к консоли и автономная игра.
«Включить» — нажимаем.
«Отключить» — уже включено, ничего не нажимаем.

4️⃣ Скачивание игр
На добавленном аккаунте откройте PlayStation Plus → Каталог игр → Выберите игру → Загрузить.
Переключитесь на свой личный аккаунт и после установки запускайте игру.

✅ Готово! Приятной игры!"""

RULES = """📌 Важная информация для клиента
• Игры скачиваем с предоставленного аккаунта.
• Играем исключительно со своего личного аккаунта.
• Не удаляем предоставленный аккаунт с консоли.
• Не изменяем данные и настройки безопасности аккаунта.
• Не отключаем основной доступ.
• При появлении замка на играх или других сложностей обращаемся к нам в чат.
💚 Приятной игры!"""

CREDS = """Ваша подписка: {title}, до {until}.

Логин: {login}
Пароль: {password}
Резервный код: {code}"""

TEMPLATES = {"instr_ps4": INSTR_PS4, "instr_ps5": INSTR_PS5, "rules": RULES, "creds": CREDS}


def issue_text(templates: dict, console: str, **creds) -> list[str]:
    """Сообщения клиенту при выдаче: данные, инструкция по консоли, правила."""
    t = {**TEMPLATES, **{k: v for k, v in (templates or {}).items() if v}}
    return [t["creds"].format(**creds), t[f"instr_{console}"], t["rules"]]


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _seed() -> str:
    skus, prices = [], []
    sort = 0
    for (tariff, ea), pair in DEFAULT_PRICES.items():
        for console, price in zip(CONSOLES, pair):
            sort += 1
            code = sku(console, tariff, ea)
            skus.append(f"({_q(code)}, {_q(console)}, {_q(tariff)}, {str(ea).lower()}, {_q(DEFAULT_SHOW[(tariff, ea)])}, {sort})")
            prices.append(f"({_q(code)}, {price})")
    tpl = ", ".join(f"({_q(k)}, {_q(v)}, 'seed')" for k, v in TEMPLATES.items())
    return (f"INSERT INTO ps.skus (sku, console, tariff, ea, show, sort) VALUES {', '.join(skus)} ON CONFLICT DO NOTHING;\n"
            f"INSERT INTO ps.prices (sku, price_rub, created_by, note) SELECT v.sku, v.price, 'seed', 'ТЗ PS Plus 22.12' "
            f"FROM (VALUES {', '.join(prices)}) v(sku, price) WHERE NOT EXISTS (SELECT 1 FROM ps.prices p WHERE p.sku = v.sku);\n"
            f"INSERT INTO ps.templates (code, text, updated_by) VALUES {tpl} ON CONFLICT DO NOTHING;\n")


SCHEMA = """
CREATE SCHEMA IF NOT EXISTS ps;
-- позиции продажи (ТЗ стр. 1): тариф × консоль, Украина, П3, 12 мес
CREATE TABLE IF NOT EXISTS ps.skus (
  sku text PRIMARY KEY, region text NOT NULL DEFAULT 'UA', format text NOT NULL DEFAULT 'P3',
  console text NOT NULL CHECK (console IN ('ps4', 'ps5')),
  tariff text NOT NULL CHECK (tariff IN ('essential', 'extra', 'deluxe')),
  ea boolean NOT NULL DEFAULT false, months int NOT NULL DEFAULT 12,
  show text NOT NULL DEFAULT 'main' CHECK (show IN ('main', 'alt', 'request', 'off')), sort int NOT NULL DEFAULT 0);
-- цены версиями: новая цена — новая строка; заказ хранит свою price_id, новые цены — только новым заказам
CREATE TABLE IF NOT EXISTS ps.prices (
  id serial PRIMARY KEY, sku text NOT NULL REFERENCES ps.skus, price_rub numeric(12,2) NOT NULL CHECK (price_rub > 0),
  valid_from timestamptz NOT NULL DEFAULT now(), created_by text, note text);
CREATE INDEX IF NOT EXISTS prices_sku ON ps.prices (sku, valid_from DESC);
-- пополнения USDT: курс партии = rub / usdt
CREATE TABLE IF NOT EXISTS ps.topups (
  id serial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), rub numeric(12,2) NOT NULL CHECK (rub > 0),
  usdt numeric(14,4) NOT NULL CHECK (usdt > 0), source text, note text, created_by text);
-- учётки PlayStation: общий склад двух магазинов
-- login — почта учётки; клиенту уходят login, password (PSN) и один резервный код; пароль почты, дата рождения и ключ
-- 2FA — только для Макса (восстановление, вход), в списки кабинета не попадают
CREATE TABLE IF NOT EXISTS ps.accounts (
  id serial PRIMARY KEY, region text NOT NULL DEFAULT 'UA', supplier text, login text NOT NULL UNIQUE, password text,
  mail_password text, birthday text, totp text, status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'off')),
  created_at timestamptz NOT NULL DEFAULT now(), off_at timestamptz, note text, created_by text);
-- резервные коды двухэтапной проверки: одноразовые, код — одному клиенту
CREATE TABLE IF NOT EXISTS ps.codes (
  id serial PRIMARY KEY, account_id int NOT NULL REFERENCES ps.accounts ON DELETE CASCADE, code text NOT NULL,
  added_at timestamptz NOT NULL DEFAULT now(), used_at timestamptz, issue_id int, UNIQUE (account_id, code));
-- периоды подписок: PS Plus (тариф) и EA Play — отдельно, у каждого свои даты
CREATE TABLE IF NOT EXISTS ps.cycles (
  id serial PRIMARY KEY, account_id int NOT NULL REFERENCES ps.accounts ON DELETE CASCADE,
  component text NOT NULL CHECK (component IN ('plus', 'ea')),
  tariff text CHECK (tariff IN ('essential', 'extra', 'deluxe')), starts_on date NOT NULL, ends_on date NOT NULL,
  note text, CHECK (ends_on > starts_on), CHECK ((component = 'plus') = (tariff IS NOT NULL)));
-- места: консоль и вид (primary — основная PS4 / общий доступ PS5, extra — второе того же вида)
CREATE TABLE IF NOT EXISTS ps.places (
  account_id int NOT NULL REFERENCES ps.accounts ON DELETE CASCADE, n int NOT NULL,
  console text NOT NULL CHECK (console IN ('ps4', 'ps5')),
  kind text NOT NULL DEFAULT 'primary' CHECK (kind IN ('primary', 'extra')), PRIMARY KEY (account_id, n));
-- закупки: к учётке (и к периоду, если это подписка); рубли — по курсу кошелька на момент оплаты
CREATE TABLE IF NOT EXISTS ps.purchases (
  id serial PRIMARY KEY, account_id int NOT NULL REFERENCES ps.accounts ON DELETE CASCADE,
  cycle_id int REFERENCES ps.cycles ON DELETE SET NULL,
  kind text NOT NULL CHECK (kind IN ('account', 'plus', 'ea', 'upgrade', 'fee', 'other')),
  usdt numeric(14,4), rate numeric(18,8), rub numeric(12,2) NOT NULL CHECK (rub >= 0),
  paid_at timestamptz NOT NULL DEFAULT now(), doc text, note text, created_by text);
CREATE TABLE IF NOT EXISTS ps.orders (
  id serial PRIMARY KEY, shop text NOT NULL, chat_id text, client_id bigint, client text,
  sku text NOT NULL REFERENCES ps.skus, price_id int REFERENCES ps.prices, price_rub numeric(12,2) NOT NULL,
  discount numeric(12,2) NOT NULL DEFAULT 0, amount numeric(12,2) NOT NULL CHECK (amount >= 0),
  months int NOT NULL DEFAULT 12,
  status text NOT NULL DEFAULT 'created'
    CHECK (status IN ('created', 'paid', 'issued', 'part_refunded', 'refunded', 'cancelled')),
  created_at timestamptz NOT NULL DEFAULT now(), paid_at timestamptz, issued_at timestamptz, until date,
  created_by text, note text);
-- выдачи: первичная и замены (замена — затраты без новой выручки); место занято, пока ended_at пусто
CREATE TABLE IF NOT EXISTS ps.issues (
  id serial PRIMARY KEY, order_id int NOT NULL REFERENCES ps.orders ON DELETE CASCADE,
  account_id int NOT NULL, n int NOT NULL, kind text NOT NULL DEFAULT 'first' CHECK (kind IN ('first', 'replacement')),
  issued_at timestamptz NOT NULL DEFAULT now(), until date NOT NULL, ended_at timestamptz, checked_at timestamptz,
  extra_cost numeric(12,2) NOT NULL DEFAULT 0, created_by text,
  FOREIGN KEY (account_id, n) REFERENCES ps.places);
CREATE UNIQUE INDEX IF NOT EXISTS issues_place_busy ON ps.issues (account_id, n) WHERE ended_at IS NULL;
-- основание места, как в таблице Xbox (24.12): пусто — продажа, «замена», «без оплаты»
ALTER TABLE ps.issues ADD COLUMN IF NOT EXISTS basis text;
-- деньги по заказу: оплата и возвраты отдельными строками; повторный импорт той же оплаты — по external_id
CREATE TABLE IF NOT EXISTS ps.payments (
  id serial PRIMARY KEY, order_id int NOT NULL REFERENCES ps.orders ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('in', 'refund')), amount numeric(12,2) NOT NULL CHECK (amount > 0),
  fee numeric(12,2) NOT NULL DEFAULT 0, channel text, at timestamptz NOT NULL DEFAULT now(), external_id text UNIQUE,
  created_by text);
CREATE TABLE IF NOT EXISTS ps.templates (
  code text PRIMARY KEY, text text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(), updated_by text);
CREATE TABLE IF NOT EXISTS ps.settings (
  key text PRIMARY KEY, value jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(), updated_by text);
-- кто что менял в кабинете PS (цены, закупки, выдачи, возвраты)
CREATE TABLE IF NOT EXISTS ps.log (
  id serial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), who text, what text NOT NULL, ref text, detail jsonb);
""" + _seed()
