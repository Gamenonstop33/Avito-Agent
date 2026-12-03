"""Учётные записи кабинета (не больше двух). Пароль вводится вслепую в терминале сервера или, с --temp, выдаётся
временный — его меняют при первом входе.

    docker compose -f docker-compose.prod.yml exec panel python -m services.panel.users add max "Максим" --temp
    docker compose -f docker-compose.prod.yml exec panel python -m services.panel.users add max "Максим"
    docker compose -f docker-compose.prod.yml exec panel python -m services.panel.users passwd max
    docker compose -f docker-compose.prod.yml exec panel python -m services.panel.users list
    docker compose -f docker-compose.prod.yml exec panel python -m services.panel.users remove max"""
import asyncio
import getpass
import sys

from services.panel.auth import MAX_USERS, MIN_LEN, SCHEMA, hash_password, temp_password
from shared.db import connect


def ask() -> str:
    while True:
        a = getpass.getpass(f"Пароль (не меньше {MIN_LEN} символов): ")
        if len(a) < MIN_LEN:
            print(f"короче {MIN_LEN} символов — ещё раз")
            continue
        if a != getpass.getpass("Ещё раз: "):
            print("не совпали — ещё раз")
            continue
        return a


async def main(args: list[str]) -> None:
    db = await connect(SCHEMA)
    try:
        temp = "--temp" in args
        args = [a for a in args if a != "--temp"]
        cmd = args[0] if args else "list"
        if cmd == "add":
            login, name = args[1], (args[2] if len(args) > 2 else args[1])
            if await db.fetchval("SELECT count(*) FROM panel.users") >= MAX_USERS:
                print(f"уже {MAX_USERS} учётки — больше нельзя (удалить: remove <логин>)")
                return
            pw = temp_password() if temp else ask()
            await db.execute("INSERT INTO panel.users (login, name, pw, must_change) VALUES ($1,$2,$3,$4)", login, name,
                             hash_password(pw), temp)
            print(f"добавлен: {login}" + (f", временный пароль {pw} — сменить при первом входе" if temp else ""))
        elif cmd == "passwd":
            pw = temp_password() if temp else ask()
            done = await db.execute("UPDATE panel.users SET pw=$2, must_change=$3 WHERE login=$1", args[1],
                                    hash_password(pw), temp)
            await db.execute("DELETE FROM panel.sessions WHERE user_id = (SELECT id FROM panel.users WHERE login=$1)",
                             args[1])
            print(("пароль сменён, старые входы сброшены" + (f"; временный {pw}" if temp else ""))
                  if done != "UPDATE 0" else "нет такого")
        elif cmd == "remove":
            print(await db.execute("DELETE FROM panel.users WHERE login=$1", args[1]))
        else:
            for r in await db.fetch("SELECT login, name, created_at, last_login, must_change FROM panel.users ORDER BY id"):
                print(f"{r['login']:16} {r['name'] or '':20} создан {r['created_at']:%d.%m.%Y}, "
                      f"последний вход {r['last_login'] and format(r['last_login'], '%d.%m.%Y %H:%M') or '—'}"
                      + (" (временный пароль)" if r["must_change"] else ""))
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
