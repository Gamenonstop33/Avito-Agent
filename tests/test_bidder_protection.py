"""Protection uses only fresh active inventory and complete, known view data."""
import asyncio
from datetime import date, datetime, timedelta, timezone
import importlib.util
from pathlib import Path

import pytest


path = Path(__file__).resolve().parents[1] / "services/panel/bidder_protection.py"
spec = importlib.util.spec_from_file_location("bidder_protection_tested", path)
protection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protection)
NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


class DB:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self.rows


def rows(values=(80, 120), **changes):
    meta = {"active_count": len(values), "ads_updated_at": NOW - timedelta(hours=2),
            "oldest_ad_updated_at": NOW - timedelta(hours=2), "item_days": 7,
            "invalid_item_views": 0, "shop_days": 7, "invalid_shop_views": 0,
            "last_today_at": NOW - timedelta(minutes=30)} | changes
    return [dict(meta, item_id=i + 10, views=value) for i, value in enumerate(values)]


def run(data=None, period="7d", now=NOW):
    db = DB(rows() if data is None else data)
    return asyncio.run(protection.protected_leader(db, "GameNonStop", now, period)), db


def test_seven_complete_days_and_single_snapshot_read_only_sql():
    result, db = run()
    assert result["ready"] and result["ids"] == [11] and result["views"] == 120
    assert result["period"] == "7d"
    assert len(db.calls) == 1
    sql, args = db.calls[0]
    assert args[:3] == ("GameNonStop", date(2026, 12, 2), date(2026, 12, 9))
    assert "status='active'" in sql and "day >= $2::date AND day < $3::date" in sql
    assert all(name in sql for name in ("panel.avito_items_daily", "panel.avito_daily", "panel.avito_ads"))
    assert all(word not in sql.upper() for word in ("INSERT", "UPDATE ", "DELETE", "LIMIT 1"))
    assert "views IS NULL" in sql   # coalesce cannot turn an explicit unknown into a zero.


def test_all_ties_protected_including_higher_id():
    result, _ = run(rows((200, 200, 10, 200)))
    assert result["ready"] and result["ids"] == [10, 11, 13]
    assert result["views"] == 200 and "защищены все" in result["reason"]


@pytest.mark.parametrize("change", [
    {"shop_days": 6}, {"item_days": 6}, {"invalid_shop_views": 1}, {"invalid_item_views": 1},
    {"ads_updated_at": NOW - timedelta(hours=6, seconds=1)},
    {"oldest_ad_updated_at": NOW - timedelta(hours=6, seconds=1)},
    {"ads_updated_at": None}, {"ads_updated_at": NOW + timedelta(seconds=1)},
    {"oldest_ad_updated_at": NOW + timedelta(seconds=1)}, {"active_count": 3},
])
def test_incomplete_or_stale_input_blocks_all_changes(change):
    result, _ = run(rows(**change))
    assert result["ready"] is False and result["ids"] == [] and result["reason"]


@pytest.mark.parametrize("values", [(0, 0), (None, 200), (-1, 200), (True, 2)])
def test_no_positive_known_leader_is_not_an_empty_exclusion_list(values):
    result, _ = run(rows(values))
    assert result["ready"] is False and result["ids"] == []


def test_no_inventory_or_no_rows_fails_closed():
    assert run([])[0]["ready"] is False
    assert run(rows(active_count=0))[0]["ready"] is False


def test_today_uses_current_moscow_day_and_recent_successful_run():
    now = datetime(2026, 12, 9, 22, 30, tzinfo=timezone.utc)  # 10 December in Moscow.
    data = rows((20, 90), item_days=1, shop_days=0, ads_updated_at=now - timedelta(hours=1),
                oldest_ad_updated_at=now - timedelta(hours=1), last_today_at=now - timedelta(minutes=20))
    result, db = run(data, "today", now)
    assert result["ready"] and result["ids"] == [11] and result["views"] == 90
    sql, args = db.calls[0]
    assert args[1:3] == (date(2026, 12, 10), date(2026, 12, 11))
    assert args[4] == datetime(2026, 12, 9, 21, tzinfo=timezone.utc)
    assert "panel.avito_intraday_runs" in sql and "at >= $5::timestamptz AND at <= $4::timestamptz" in sql


@pytest.mark.parametrize("last", [None, NOW - timedelta(hours=3, seconds=1),
                                   NOW + timedelta(seconds=1), NOW - timedelta(days=1)])
def test_today_rejects_stale_unknown_or_future_run(last):
    result, _ = run(rows(item_days=1, last_today_at=last), "today")
    assert not result["ready"] and result["ids"] == []


def test_midnight_rejects_yesterday_even_if_only_two_minutes_old():
    now = datetime(2026, 12, 9, 21, 1, tzinfo=timezone.utc)
    data = rows(item_days=1, ads_updated_at=now - timedelta(hours=1),
                oldest_ad_updated_at=now - timedelta(hours=1), last_today_at=now - timedelta(minutes=2))
    result, _ = run(data, "today", now)
    assert not result["ready"]


def test_freshness_boundaries_are_inclusive():
    data = rows(item_days=1, ads_updated_at=NOW - timedelta(hours=6),
                oldest_ad_updated_at=NOW - timedelta(hours=6), last_today_at=NOW - timedelta(hours=3))
    assert run(data, "today")[0]["ready"]


def test_database_failure_does_not_expose_details_or_allow_changes():
    class BrokenDB(DB):
        async def fetch(self, *_):
            raise RuntimeError("credential-must-not-leak")

    result = asyncio.run(protection.protected_leader(BrokenDB([]), "GameNonStop", NOW, "7d"))
    assert not result["ready"] and result["ids"] == [] and "credential" not in result["reason"]


def test_invalid_period_or_naive_time_makes_no_query():
    result, db = run(period="30d")
    assert not result["ready"] and db.calls == []
    result, db = run(now=datetime(2026, 12, 9, 12))
    assert not result["ready"] and db.calls == []


def test_duplicate_candidate_id_fails_closed():
    data = rows()
    data[1]["item_id"] = data[0]["item_id"]
    assert run(data)[0]["ready"] is False
