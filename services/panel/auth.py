"""Вход в кабинет: пароли — scrypt с солью, сессия — случайный токен в cookie, в базе только его sha256."""
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS panel;
CREATE TABLE IF NOT EXISTS panel.users (
    id         serial PRIMARY KEY,
    login      text NOT NULL UNIQUE,
    name       text,
    pw         text NOT NULL,                 -- scrypt$<соль hex>$<хеш hex>
    created_at timestamptz NOT NULL DEFAULT now(),
    last_login timestamptz
);
CREATE TABLE IF NOT EXISTS panel.sessions (
    id         text PRIMARY KEY,              -- sha256 токена из cookie
    user_id    int NOT NULL REFERENCES panel.users ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
-- временный пароль (выдан при создании) — до смены кабинет ничего, кроме смены пароля, не показывает (01.12)
ALTER TABLE panel.users ADD COLUMN IF NOT EXISTS must_change boolean NOT NULL DEFAULT false;
"""
MAX_USERS = 2      # Леонид 01.12: «больше двух учёток нельзя сделать будет»
MIN_LEN = 10
COOKIE = "panel"
TTL = timedelta(days=30)
N, R, P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, salt, want = stored.split("$")
    except ValueError:
        return False
    if kind != "scrypt":
        return False
    h = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=N, r=R, p=P, dklen=32)
    return hmac.compare_digest(h.hex(), want)


def temp_password() -> str:
    """Временный пароль: 4 группы по 4 знака без похожих букв — легко перепечатать."""
    abc = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(abc) for _ in range(4)) for _ in range(4))


def token_id(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def new_session(db, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    await db.execute("INSERT INTO panel.sessions (id, user_id, expires_at) VALUES ($1,$2,$3)",
                     token_id(token), user_id, datetime.now(timezone.utc) + TTL)
    await db.execute("UPDATE panel.users SET last_login=now() WHERE id=$1", user_id)
    return token


async def session_user(db, token: str | None):
    if not token:
        return None
    return await db.fetchrow("SELECT u.id, u.login, u.name, u.must_change FROM panel.sessions s JOIN panel.users u ON u.id = s.user_id "
                             "WHERE s.id=$1 AND s.expires_at > now()", token_id(token))


class Throttle:
    """Не больше LIMIT неудачных входов с одного адреса за WINDOW секунд — подбор пароля."""
    LIMIT, WINDOW = 10, 900

    def __init__(self):
        self.fails: dict[str, list[float]] = {}

    def blocked(self, ip: str) -> bool:
        now = time.monotonic()
        self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < self.WINDOW]
        return len(self.fails[ip]) >= self.LIMIT

    def fail(self, ip: str) -> None:
        self.fails.setdefault(ip, []).append(time.monotonic())
