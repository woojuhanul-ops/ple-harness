"""Deterministic tests for the cost governor and the hard turn cap."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import nexus_config  # noqa: E402
import nexus_governor  # noqa: E402
from nexus_governor import BudgetExhausted, CostGovernor, RetryCapExceeded  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class TestGovernorAccounting(unittest.TestCase):
    def test_charge_math_and_ledger(self):
        tmp = tempfile.mkdtemp(prefix="gov_")
        ledger = os.path.join(tmp, "ledger.jsonl")
        gov = CostGovernor(task_id="t1", task_budget_usd=10.0, ledger_path=ledger)
        # Opus 5.5: 100k in + 10k out = 0.40 + 0.20 = $0.60
        cost = gov.charge("solve", input_tokens=100_000, output_tokens=10_000)
        self.assertAlmostEqual(cost, 0.60)
        st = gov.state()
        self.assertEqual(st["calls"], 1)
        self.assertEqual(st["tokens_used"], 110_000)
        self.assertFalse(st["degraded"])
        gov.close("submitted")
        events = [json.loads(x)["event"]
                  for x in open(ledger, encoding="utf-8").read().strip().split("\n")]
        self.assertEqual(events[0], "open")
        self.assertEqual(events[-1], "close")

    def test_degrade_plan_keeps_gates_d_and_ab(self):
        gov = CostGovernor(task_id="t", task_budget_usd=1.0)
        plan = gov.degrade_plan()
        self.assertFalse(plan["skip_gate_c"])
        gov.charge("solve", input_tokens=225_000)  # $0.90 >= 80% of $1
        plan = gov.degrade_plan()
        self.assertTrue(gov.degraded())
        self.assertTrue(plan["skip_gate_c"])       # Gate C cut first
        self.assertTrue(plan["keep_gate_d"])       # never degraded
        self.assertTrue(plan["keep_gates_ab"])     # never degraded

    def test_budget_exhausted_usd_and_tokens(self):
        gov = CostGovernor(task_id="t", task_budget_usd=0.50)
        with self.assertRaises(BudgetExhausted):
            gov.charge("solve", input_tokens=200_000)  # $0.80
        gov2 = CostGovernor(task_id="t", task_budget_usd=100.0, token_budget=1000)
        with self.assertRaises(BudgetExhausted):
            gov2.charge("solve", input_tokens=600, output_tokens=500)

    def test_retry_cap(self):
        gov = CostGovernor(task_id="t")
        for _ in range(3):  # verify cap 2 -> first + 2 retries
            gov.begin_attempt("verify")
        with self.assertRaises(RetryCapExceeded):
            gov.begin_attempt("verify")

    def test_time_budget_with_fake_clock(self):
        clock = FakeClock()
        gov = CostGovernor(task_id="t", time_budget_s=60, clock=clock)
        self.assertFalse(gov.time_exhausted())
        clock.t += 61
        self.assertTrue(gov.time_exhausted())

    def test_from_env(self):
        env = {"HARNESS_TASK_BUDGET_USD": "5.5", "HARNESS_TOKEN_BUDGET": "12345",
               "HARNESS_TIME_BUDGET_S": "600"}
        gov = CostGovernor.from_env("t", env=env)
        self.assertEqual(gov.task_budget, 5.5)
        self.assertEqual(gov.token_budget, 12345)
        self.assertEqual(gov.time_budget_s, 600.0)

    def test_unknown_model_rejected(self):
        with self.assertRaises(ValueError):
            CostGovernor(task_id="t", model_api="nope/model")


class TestTurnCap(unittest.TestCase):
    def test_default_and_env(self):
        self.assertEqual(nexus_config.max_turns_from_env({}), 60)
        self.assertEqual(nexus_config.max_turns_from_env(
            {"HARNESS_MAX_TURNS": "12"}), 12)
        self.assertEqual(nexus_config.max_turns_from_env(
            {"HARNESS_MAX_TURNS": "bogus"}), 60)
        self.assertEqual(nexus_config.max_turns_from_env(
            {"HARNESS_MAX_TURNS": "0"}), 60)

    def test_cap_counts(self):
        cap = nexus_config.TurnCap(3)
        self.assertFalse(cap.exhausted)
        cap.tick(); cap.tick()
        self.assertFalse(cap.exhausted)
        self.assertEqual(cap.remaining, 1)
        cap.tick()
        self.assertTrue(cap.exhausted)

    def test_turn_cap_is_not_governor_state(self):
        # design section 5: the turn cap is an independent item — the
        # governor module must not own it.
        self.assertFalse(hasattr(nexus_governor, "TurnCap"))


if __name__ == "__main__":
    unittest.main()
