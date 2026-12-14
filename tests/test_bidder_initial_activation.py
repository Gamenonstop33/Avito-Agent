"""Pure initial-state validation; never imports or runs the activation job."""
import ast
import asyncio
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock


SOURCE = Path(__file__).parents[1] / "activate_missing_promotions.py"
if not SOURCE.exists():
    SOURCE = Path(__file__).parents[1] / "scripts" / "activate_missing_promotions.py"
tree = ast.parse(SOURCE.read_text(encoding="utf-8-sig"))
nodes = [node for node in tree.body
         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in {"initial_bid", "send_manual_once"}
         or isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "HARD_START_MAX" for target in node.targets)
         or isinstance(node, ast.Import) and all(alias.name == "math" for alias in node.names)]
namespace = {}
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), namespace)
initial_bid = namespace["initial_bid"]
send_manual_once = namespace["send_manual_once"]
TARGET, CONTROL = 101, 202


def detail():
    return {"selectedType": "manual", "actionTypeID": 5,
            "manual": {"minBidPenny": 240, "maxBidPenny": 192000, "recBidPenny": 3700},
            "auto": {"budgetPenny": None}}


def promotions():
    return {"items": [{"itemID": CONTROL, "manualPromotion": {"bidPenny": 800}}]}


def validate(d=None, p=None, cfg=None):
    return initial_bid(detail() if d is None else d, promotions() if p is None else p,
                       TARGET, CONTROL, {"min_bid": 3, "max_bid": None} if cfg is None else cfg)


class InitialActivationTests(unittest.TestCase):
    def assert_rejected(self, d=None, p=None, cfg=None):
        with self.assertRaises(ValueError):
            validate(d, p, cfg)

    def test_omitted_unpromoted_target_needs_detailed_state_and_active_control(self):
        self.assertEqual(validate(), 3)
        self.assert_rejected(p={"items": []})
        self.assert_rejected(d={})

    def test_explicit_none_and_nullable_current_state_are_accepted(self):
        d, p = detail(), promotions()
        d["manual"]["bidPenny"] = None
        p["items"].append({"itemID": TARGET, "manualPromotion": None, "autoPromotion": None})
        self.assertEqual(validate(d, p), 3)
        d.pop("auto")
        self.assertEqual(validate(d, p), 3)

    def test_existing_or_ambiguous_manual_bid_is_not_overwritten(self):
        for value in (300, 800, 0, "300", False, ""):
            d = detail()
            d["manual"]["bidPenny"] = value
            self.assert_rejected(d=d)

    def test_existing_or_ambiguous_auto_budget_is_not_overwritten(self):
        for value in (300, 0, "300", False, ""):
            d = detail()
            d["auto"]["budgetPenny"] = value
            self.assert_rejected(d=d)

    def test_target_promotion_in_batch_overrides_nullable_detail(self):
        for promotion in ({"manualPromotion": {"bidPenny": 300}},
                          {"autoPromotion": {"budgetPenny": 10000}},
                          {"manualPromotion": {}}, {"autoPromotion": {}}):
            p = promotions()
            p["items"].append({"itemID": TARGET} | promotion)
            self.assert_rejected(p=p)

    def test_selected_type_and_action_must_match_supported_view_promotion(self):
        for changes in ({"selectedType": "auto"}, {"selectedType": None},
                        {"actionTypeID": 1}, {"actionTypeID": "5"}, {"actionTypeID": None}):
            self.assert_rejected(d=detail() | changes)

    def test_invalid_manual_or_auto_shapes_rejected(self):
        for shape in (None, [], "manual", 1):
            self.assert_rejected(d=detail() | {"manual": shape})
        for shape in ([], "auto", 1):
            self.assert_rejected(d=detail() | {"auto": shape})

    def test_provider_bounds_must_be_positive_ordered_integer_kopeks(self):
        for lo, hi in ((None, 1000), (240, None), (0, 1000), (-1, 1000), (500, 300),
                       (True, 1000), (240, True), (240.0, 1000), ("240", 1000),
                       (float("nan"), 1000), (240, float("inf"))):
            d = detail()
            d["manual"].update(minBidPenny=lo, maxBidPenny=hi)
            self.assert_rejected(d=d)

    def test_entirely_missing_or_malformed_batch_never_means_unpromoted(self):
        for p in ({}, {"items": None}, {"items": {}}, {"items": [None]},
                  {"items": [{"itemID": str(CONTROL), "manualPromotion": {"bidPenny": 800}}]}):
            self.assert_rejected(p=p)

    def test_duplicate_rows_are_rejected_even_when_one_looks_valid(self):
        p = promotions()
        p["items"].append(deepcopy(p["items"][0]))
        self.assert_rejected(p=p)
        p = promotions()
        p["items"].extend([{"itemID": TARGET}, {"itemID": TARGET, "manualPromotion": {"bidPenny": 300}}])
        self.assert_rejected(p=p)

    def test_control_must_report_a_known_positive_manual_bid(self):
        for control in ({"itemID": CONTROL}, {"itemID": CONTROL, "autoPromotion": {"budgetPenny": 1000}},
                        {"itemID": CONTROL, "manualPromotion": {"bidPenny": 0}},
                        {"itemID": CONTROL, "manualPromotion": {"bidPenny": "800"}},
                        {"itemID": CONTROL, "manualPromotion": {"bidPenny": True}}):
            self.assert_rejected(p={"items": [control]})

    def test_minimum_rounds_up_but_never_beyond_hard_three_ruble_cap(self):
        d = detail()
        d["manual"]["minBidPenny"] = 301
        self.assert_rejected(d=d)
        d["manual"].update(minBidPenny=240, maxBidPenny=299)
        self.assert_rejected(d=d)
        d["manual"]["maxBidPenny"] = 300
        self.assertEqual(validate(d=d), 3)

    def test_config_minimum_and_maximum_must_both_fit(self):
        self.assert_rejected(cfg={"min_bid": 4, "max_bid": None})
        self.assert_rejected(cfg={"min_bid": 3, "max_bid": 2.9})
        self.assertEqual(validate(cfg={"min_bid": None, "max_bid": 500}), 3)
        self.assertEqual(validate(cfg={"min_bid": 3, "max_bid": 3}), 3)

    def test_nonfinite_config_is_rejected_before_min_max_can_hide_it(self):
        for key in ("min_bid", "max_bid"):
            for value in (float("nan"), float("inf"), -float("inf")):
                with self.subTest(key=key, value=value):
                    self.assert_rejected(cfg={"min_bid": 3, "max_bid": None} | {key: value})

    def test_recommended_bid_never_changes_starter(self):
        for recommended in (None, 1, 300, 90000):
            d = detail()
            d["manual"]["recBidPenny"] = recommended
            self.assertEqual(validate(d=d), 3)

    def test_bad_or_zero_config_cannot_disable_the_initial_cap(self):
        for values in ({"min_bid": True}, {"max_bid": True}, {"min_bid": -1},
                       {"max_bid": -1}, {"max_bid": 0}):
            self.assert_rejected(cfg={"min_bid": 3, "max_bid": None} | values)

    def test_write_500_or_429_is_single_attempt_not_automatic_retry(self):
        for status in (200, 202, 401, 429, 500, 503):
            request = AsyncMock(return_value=SimpleNamespace(status_code=status))
            av = SimpleNamespace(_get_token=AsyncMock(return_value="unit-test-token"),
                                 _http=SimpleNamespace(request=request),
                                 _req=AsyncMock(side_effect=AssertionError("retrying client must not be used")))
            returned = asyncio.run(send_manual_once(av, TARGET, 3))
            self.assertEqual(returned, status)
            request.assert_awaited_once_with('POST', '/cpxpromo/1/setManual',
                headers={'Authorization': 'Bearer unit-test-token'},
                json={'itemID': TARGET, 'actionTypeID': 5, 'bidPenny': 300})
            av._req.assert_not_awaited()

    def test_uncertain_transport_failure_is_not_retried(self):
        request = AsyncMock(side_effect=TimeoutError("response lost"))
        av = SimpleNamespace(_get_token=AsyncMock(return_value="unit-test-token"),
                             _http=SimpleNamespace(request=request))
        with self.assertRaises(TimeoutError):
            asyncio.run(send_manual_once(av, TARGET, 3))
        self.assertEqual(request.await_count, 1)


if __name__ == "__main__":
    unittest.main()
