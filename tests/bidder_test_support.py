"""Exercise the real integration definitions without importing app secrets/deps.

Only definitions and constants are AST-loaded from the staged bidder.py;
application imports, startup, routes, DB connections and API clients never run.
Rules themselves are loaded unchanged. DB/API boundaries use explicit fakes.
"""
import ast
import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).parents[1] / "services" / "panel"
MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 12, 9, 21, tzinfo=MSK)


class HTTPException(Exception):
    def __init__(self, status_code, detail):
        self.status_code, self.detail = status_code, detail


def load_integration():
    defs = {
        "config", "Item", "Ctx", "Decision", "limit_bid", "_rub", "decide",
        "limits", "serp_lost", "lost_position", "phase", "in_hours", "is_peak", "kind_of",
        "context", "bids_at", "clean_config", "_num", "apply", "is_managed", "busy", "live", "set_bid", "_set_market_bid", "_market_provider_error", "_refresh_market_bounds", "_process_market_shop", "process_market_round", "_store_round_plan", "public_actor", "demand_index",
    }
    constants = {
        "DEFAULTS", "SHOP_DEFAULTS", "ANCHOR_DAYS", "RAMP_RULES", "PEAKS",
        "GAME_RX", "SUB_RX", "POS_DAYS", "POS_BASE_DAYS", "POS_MIN_VIEWS",
        "BID_AT", "SET_PAUSE", "MAX_FAILS", "ACTION_VIEW", "SCHEMA",
    }
    source = ast.parse((ROOT / "bidder.py").read_text(encoding="utf-8-sig"))
    body = []
    for node in source.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in defs:
            body.append(node)
        elif isinstance(node, ast.Assign):
            assigned = {n.id for target in node.targets for n in ast.walk(target) if isinstance(n, ast.Name)}
            if assigned & constants:
                body.append(node)
        elif isinstance(node, ast.Import):
            if all(alias.name in {"asyncio", "json", "logging", "os", "re"} for alias in node.names):
                body.append(node)
        elif isinstance(node, ast.ImportFrom) and node.module in {"dataclasses", "datetime"}:
            body.append(node)
    module = ModuleType("bidder_market_integration_under_test")
    module.__dict__.update(MSK=MSK, HTTPException=HTTPException, _busy={}, TAX_PAY=(), TAX_RATE=0)
    sys.modules[module.__name__] = module
    spec = importlib.util.spec_from_file_location("bidder_market_integration_rules", ROOT / "bidder_market_rules.py")
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    module.market_decision = rules.market_decision
    exec(compile(ast.Module(body=body, type_ignores=[]), str(ROOT / "bidder.py"), "exec"), module.__dict__)
    return module


bidder = load_integration()


def config(**values):
    return bidder.config("GameNonStop", {"strategy": "market_test", "mode": "auto", "scope": "all"} | values)


def item(**values):
    return bidder.Item(**(dict(item_id=1, title="Game Pass", mode="manual", bid=8., avito_min=2.4,
                              avito_max=100., rec=10., bounds_at=NOW, views=500, sales=10, margin=10000., day_base=8.,
                              protection_ready=True, market=dict(ready=True, position_lost=True,
                              position_top=False, position_stable=False, demand_ratio=1.1,
                              cohort_size=8, demand_confirmed=False)) | values))


def context(**values):
    return bidder.Ctx(**(dict(now=NOW, demand=1., shop_conv=.02, shop_margin=900., alive=0, dead=0,
                             spent_today=100., peak=False, cash=500.) | values))



