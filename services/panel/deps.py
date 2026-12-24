"""Общие зависимости запросов кабинета: база и вошедший пользователь."""
from fastapi import Depends, HTTPException, Request

from services.panel import auth


def db(request: Request):
    """База запроса. ?plat=ps — разделы Xbox на данных PlayStation (psdb: те же экраны, таблицы подменяются видами PS)."""
    if request.query_params.get("plat") == "ps":
        from services.panel import psdb   # psdb → ps → deps: импорт здесь, а не наверху
        return psdb.PsDB(request.app.state.db)
    return request.app.state.db


async def any_user(request: Request):
    """Вошедший — в том числе с временным паролем (ему доступны только /api/me и смена пароля)."""
    u = await auth.session_user(request.app.state.db, request.cookies.get(auth.COOKIE))
    if not u:
        raise HTTPException(401, "нужен вход")
    # изменения — только запросами самой страницы: чужой сайт не пошлёт свой заголовок без разрешения (CORS)
    if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "panel":
        raise HTTPException(403, "запрос не со страницы кабинета")
    return u


async def user(u=Depends(any_user)):
    if u["must_change"]:
        raise HTTPException(403, "Сначала смените временный пароль")
    return u
