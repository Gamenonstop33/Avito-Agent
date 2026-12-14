"""Сортировка таблиц кабинета щелчком по заголовку (03.12)."""
import re
from pathlib import Path

import pytest
from fastapi import HTTPException

from services.panel import accounts

STATIC = Path("services/panel/static")


def test_every_account_column_is_sortable():
    js = (STATIC / "accounts.js").read_text(encoding="utf-8")
    cols = re.findall(r'\["(\w+)", "[^"]+", (?:null|"\w+"), "', js)
    assert len(cols) == 28 and set(cols) == set(accounts.SORT)   # 06.12: + «основание» трёх мест


def test_order_by():
    assert accounts.order_by("", "asc") == "id DESC"
    assert accounts.order_by("until", "desc") == "expires_at DESC NULLS LAST, id DESC"
    for bad in (("id; DROP TABLE x", "asc"), ("id", "asc; --"), ("login", "asc")):
        with pytest.raises(HTTPException):
            accounts.order_by(*bad)


def test_tables_go_through_the_shared_sorting():
    # новая таблица с заголовками мимо flatTable / treeTable / sortHead осталась бы без сортировки
    for f in STATIC.glob("*.js"):
        s = f.read_text(encoding="utf-8")
        if f.name != "charts.js":
            assert 'h("th"' not in s.replace('h("th", { colspan: x.n', "").replace('h("th", {}))', ""), f.name
