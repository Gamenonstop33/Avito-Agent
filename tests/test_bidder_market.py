"""Offline signal tests: realistic complete group topology, no app/config imports."""
import asyncio
import copy
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / "services/panel/bidder_market.py"
SPEC = importlib.util.spec_from_file_location("market_features_under_test", PATH)
market = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(market)
QUERIES = [f"query_{n}" for n in range(10)]
CITIES = ["moskva", "petersburg", "ekaterinburg", "kazan", "krasnodar", "voronezh"]
OURS, RIVALS = {"/brands/ours"}, {"/brands/rival"}


def history(round_count=3, positions=None, totals=None, rival_count=5):
    now = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
    positions = positions or [2] * round_count
    totals = totals or [100 + 10 * n for n in range(round_count)]
    snapshots, items, views = [], [], []
    for ordinal in range(round_count):
        start = now - timedelta(minutes=10 + 15 * (round_count - ordinal - 1))
        for index, (city, query) in enumerate((c, q) for c in CITIES for q in QUERIES):
            identifier = ordinal * 60 + index + 1
            snapshots.append({"id": identifier, "at": start + timedelta(seconds=index * 3),
                "city": city, "query": query, "pages": 1, "total": 2000})
            for position in range(1, 31):
                item_id, seller, title = 10000 + position, "/brands/other", "Xbox Game Pass Ultimate"
                if 20 <= position < 20 + rival_count:
                    item_id, seller = 100 + position - 20, next(iter(RIVALS))
                if position == positions[ordinal]:
                    item_id, seller = 1, next(iter(OURS))
                items.append({"serp_id": identifier, "pos": position, "item_id": item_id,
                              "seller_url": seller, "title": title})
        observed = start + timedelta(seconds=59 * 3 + 60)
        for index in range(rival_count):
            views.append({"item_id": 100 + index, "at": observed + timedelta(seconds=index),
                          "total": totals[ordinal], "today": 20, "closed": False})
        views.append({"item_id": 1, "at": observed, "total": 200, "today": 0, "closed": False})
    return {"now": now, "item_ids": [1], "snapshots": snapshots, "items": items,
            "counter_rows": views, "ad_rows": [{"item_id": 1, "title": "Подписка Xbox Game Pass Ultimate"}]}


def analyze(data):
    return market.analyze_market_history(**data, queries=QUERIES, cities=CITIES, rivals=RIVALS, ours=OURS)


def test_complete_scope_same_unique_cohort_and_zero_today():
    signals, summary = analyze(history())
    feature = signals[1]
    assert summary["scope_ready"] and summary["complete_rounds"] == 3
    assert feature["ready"] and feature["position_top"] and feature["position_stable"]
    assert feature["cohort_size"] == 5  # same five rivals repeated in 60 groups, not 300
    assert feature["demand_ratio"] == pytest.approx(1)
    assert feature["today"] == 0
    assert feature["audit"]["demand"]["intervals"][0]["total_delta"] == 50
    assert feature["demand_confirmed"] is False
    json.dumps([signals, summary], allow_nan=False)  # usable directly in bidder Decision.extra


def test_duplicate_appearances_do_not_multiply_views_or_change_ranks():
    data = history()
    original, _ = analyze(data)
    data["items"].extend(copy.deepcopy(data["items"]))
    data["item_ids"] = [1, 1]
    duplicated, _ = analyze(data)
    assert duplicated == original


def test_loss_persists_twice_against_the_same_baseline():
    feature = analyze(history(positions=[5, 8, 9]))[0][1]
    assert feature["ready"] and feature["position_lost"]
    assert not feature["position_top"] and not feature["position_stable"]
    transient = analyze(history(positions=[5, 8, 5]))[0][1]
    assert not transient["ready"] and not transient["position_lost"]


def test_conflicting_segments_do_not_choose_the_best_query():
    data = history(positions=[5, 8, 9])
    # One city/query stayed at 5, while all other segments lost rank.
    for ordinal in (1, 2):
        rows = [r for r in data["items"] if r["serp_id"] == ordinal * 60 + 1]
        old = next(r for r in rows if r["item_id"] == 1)
        other = next(r for r in rows if r["pos"] == 5)
        old["pos"], other["pos"] = other["pos"], old["pos"]
    feature = analyze(data)[0][1]
    assert feature["ready"] and feature["position_lost"]
    assert feature["audit"]["position_quality"]["comparable_segments"] == 60


def test_missing_rank_is_unknown_not_51():
    data = history()
    missing = next(r for r in data["items"] if r["serp_id"] == 121 and r["item_id"] == 1)
    missing.update(item_id=99999, seller_url="/brands/other")
    feature = analyze(data)[0][1]
    # One censored segment does not invalidate 59 still-observed top positions.
    assert feature["ready"] and feature["position_top"]
    assert feature["audit"]["position_segments"][0]["ranks"] == [2, 2, None]
    assert feature["position_lost"] is False


@pytest.mark.parametrize("mutation,reason", [
    (lambda d: d.update(now=d["now"] + timedelta(hours=1)), "stale_scope"),
    (lambda d: d["snapshots"].pop(), "insufficient_complete_rounds"),
    (lambda d: d["items"].pop(), "insufficient_complete_rounds"),
])
def test_stale_and_partial_are_never_positive(mutation, reason):
    data = history()
    mutation(data)
    features, summary = analyze(data)
    assert not summary["scope_ready"]
    assert features[1]["reason"] == reason and not features[1]["ready"]


def test_partial_latest_uses_fresh_coherent_completed_history():
    data = history(4)
    data["snapshots"] = data["snapshots"][:183]
    feature = analyze(data)[0][1]
    assert feature["ready"]


def test_leading_window_fragment_does_not_form_a_fake_full_round():
    data = history(3)
    data["snapshots"] = data["snapshots"][10:]
    signals, summary = analyze(data)
    assert summary["complete_rounds"] == 2
    assert signals[1]["reason"] == "insufficient_complete_rounds"


@pytest.mark.parametrize("mode", ["reset", "missing", "bool", "closed"])
def test_bad_counter_excludes_id_from_both_intervals(mode):
    data = history()
    rows = [r for r in data["counter_rows"] if r["item_id"] == 100]
    if mode == "reset":
        rows[1]["total"] = 50
    elif mode == "missing":
        rows[1]["total"] = None
    elif mode == "bool":
        rows[1]["total"] = True
    else:
        rows[1]["closed"] = True
    feature = analyze(data)[0][1]
    assert not feature["ready"] and feature["cohort_size"] == 4
    assert feature["reason"] == "insufficient_counter_cohort"


def test_four_observations_required_to_confirm_decline():
    three = analyze(history(totals=[100, 120, 130]))[0][1]
    assert three["ready"] and three["demand_ratio"] == pytest.approx(.5)
    assert not three["demand_confirmed"]
    four = analyze(history(4, totals=[100, 120, 130, 135]))[0][1]
    assert four["ready"] and four["demand_ratio"] == pytest.approx(.5)
    assert four["demand_confirmed"]
    assert four["audit"]["demand"]["ratios"] == pytest.approx([.5, .5])


def test_no_activity_is_unknown_not_infinite_growth_or_zero_demand():
    feature = analyze(history(totals=[100, 100, 110]))[0][1]
    assert not feature["ready"] and feature["demand_ratio"] is None
    assert feature["reason"] == "insufficient_baseline_activity"


def test_lifetime_counter_history_remains_comparable_across_midnight():
    data = history()
    shift = timedelta(hours=9, minutes=10)
    data["now"] += shift
    for row in data["snapshots"]:
        row["at"] += shift
    for row in data["counter_rows"]:
        row["at"] += shift
    feature = analyze(data)[0][1]
    assert feature["ready"] and feature["demand_ratio"] == pytest.approx(1)
    assert "cross_moscow_day" not in feature["audit"]["demand"]["excluded"]


def test_ps_pc_games_and_unobserved_items_hold():
    data = history()
    data["item_ids"] = [1, 2, 3, 4, 5]
    data["ad_rows"] += [{"item_id": 2, "title": "Подписка PlayStation Plus"},
                        {"item_id": 3, "title": "GTA 6 Ultimate Xbox"},
                        {"item_id": 4, "title": "Game Pass Ultimate (только ПК)"},
                        {"item_id": 5, "title": "Xbox Game Pass Ultimate"}]
    result, _ = analyze(data)
    assert result[1]["ready"]
    assert all(result[i]["reason"] == "out_of_scope" for i in (2, 3, 4))
    assert result[5]["reason"] == "outside_observed_depth" and result[5]["position_missing"]
    assert all(not result[i]["ready"] for i in (2, 3, 4))


def test_async_loader_uses_recent_id_bounded_reads_and_returns_same_evidence(monkeypatch):
    data = history()
    monkeypatch.setattr(market, "_scope", lambda: (QUERIES, CITIES, RIVALS, OURS))
    class DB:
        calls = []
        async def fetch(self, sql, *args):
            self.calls.append((sql, args))
            if "FROM market.full_rounds" in sql:
                return []
            if "FROM market.serp\n" in sql:
                return data["snapshots"]
            if "FROM market.serp_items" in sql:
                return data["items"]
            if "FROM market.views" in sql:
                assert "item_id = ANY($1::bigint[])" in sql
                assert set(args[0]) == {1, 100, 101, 102, 103, 104}
                assert args[1] == data["now"] - timedelta(hours=4)
                assert "LIMIT 50001" in sql
                return data["counter_rows"]
            if "FROM panel.avito_ads" in sql:
                return data["ad_rows"]
            raise AssertionError(sql)
    db = DB()
    actual = asyncio.run(market.market_features(db, data["now"], [1]))
    assert actual == analyze(data)
    assert len(db.calls) == 5


def test_database_failure_returns_hold_without_error_message(monkeypatch):
    monkeypatch.setattr(market, "_scope", lambda: (QUERIES, CITIES, RIVALS, OURS))
    class DB:
        async def fetch(self, *args):
            raise RuntimeError("credential must never be logged")
    result, summary = asyncio.run(market.market_features(DB(), history()["now"], [1]))
    assert not result[1]["ready"] and summary["error_type"] == "RuntimeError"
    assert "credential" not in json.dumps([result, summary])
