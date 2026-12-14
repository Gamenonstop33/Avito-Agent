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



