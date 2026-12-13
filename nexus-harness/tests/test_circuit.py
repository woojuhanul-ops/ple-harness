"""Tests for the circuit-design deltas D1-D6 (PL-C03/C07/C08/C11/C12/C14).

serve.py itself is not imported (it needs the runtime's openai/taskbridge
modules); the pure pieces it delegates to — gates.check_gate_c,
nexus_config.RollbackBudget / watchdog_cap_s / build_restart_messages,
spec_extract.classify_dispatch, nexus_ledger.EventLedger — are tested here.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gates  # noqa: E402
import nexus_config  # noqa: E402
import nexus_governor  # noqa: E402
import nexus_ledger  # noqa: E402
import spec_extract  # noqa: E402


class TestGovernorFromEnv(unittest.TestCase):
    def test_ledger_path_env_and_kwarg_do_not_collide(self):
        # Regression: from_env used to TypeError (duplicate ledger_path)
        # whenever HARNESS_LEDGER_PATH was set AND a kwarg was passed —
        # exactly the production combination (submission.yaml + serve.py),
        # which silently left the harness with no governor at all.
        path = os.path.join(tempfile.mkdtemp(prefix="gov_"), "led.jsonl")
        gov = nexus_governor.CostGovernor.from_env(
            "t", env={"HARNESS_LEDGER_PATH": path}, ledger_path="/tmp/other")
        self.assertEqual(gov.ledger_path, path)
        gov2 = nexus_governor.CostGovernor.from_env(
            "t", env={}, ledger_path=path)
        self.assertEqual(gov2.ledger_path, path)


class TestGateC(unittest.TestCase):
    def test_agree_across_units(self):
        v = gates.check_gate_c({"name": "power", "value_a": 100.0,
                                "unit_a": "W", "value_b": 0.1,
                                "unit_b": "kW"})
        self.assertTrue(v["pass"], v)
        self.assertEqual(v["gate"], "C")

    def test_agree_within_tolerance(self):
        v = gates.check_gate_c({"name": "x", "value_a": 1000.0, "unit_a": "m",
                                "value_b": 1000.05, "unit_b": "m"})
        self.assertTrue(v["pass"], v)  # rel err 5e-5 < 1e-4

    def test_disagree_fails(self):
        v = gates.check_gate_c({"name": "power", "value_a": 100.0,
                                "unit_a": "W", "value_b": 200.0,
                                "unit_b": "W"})
        self.assertFalse(v["pass"])
        self.assertIn("disagree", v["issues"][0])

    def test_unit_mismatch_fails(self):
        v = gates.check_gate_c({"name": "bad", "value_a": 1.0, "unit_a": "m",
                                "value_b": 1.0, "unit_b": "kg"})
        self.assertFalse(v["pass"])
        self.assertIn("mismatch", v["issues"][0])

    def test_explicit_tolerance_and_nonfinite(self):
        v = gates.check_gate_c({"name": "x", "value_a": 100.0, "unit_a": "W",
                                "value_b": 101.0, "unit_b": "W"},
                               rel_tol=0.02)
        self.assertTrue(v["pass"], v)
        bad = gates.check_gate_c({"name": "x", "value_a": float("nan"),
                                  "unit_a": "W", "value_b": 1.0,
                                  "unit_b": "W"})
        self.assertFalse(bad["pass"])

    def test_default_tolerance_from_ranges(self):
        self.assertAlmostEqual(gates.gate_c_rel_tol(), 1e-4)


class TestRollbackBudget(unittest.TestCase):
    def test_shared_cap_across_gates(self):
        budget = nexus_config.RollbackBudget()
        # failures from different gates draw from ONE budget of 3
        for gate in ("A", "B", "C"):
            r = budget.register_failure()
            self.assertTrue(r["allowed"], gate)
        self.assertTrue(budget.exhausted)
        self.assertEqual(budget.used, 3)
        r = budget.register_failure()  # 4th failure event: no cycle left
        self.assertFalse(r["allowed"])
        self.assertEqual(budget.used, 3)  # not consumed past the cap

    def test_just_exhausted_fires_once(self):
        budget = nexus_config.RollbackBudget()
        flags = [budget.register_failure()["just_exhausted"] for _ in range(5)]
        self.assertEqual(flags, [False, False, True, False, False])

    def test_directive_text(self):
        d = nexus_config.ROLLBACK_EXHAUSTED_DIRECTIVE
        self.assertIn("delivery", d)
        self.assertIn("assumptions stated explicitly", d)


class TestEventLedger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ledger_")
        self.path = os.path.join(self.dir, "events.jsonl")

    def test_stdout_line_format_roundtrip(self):
        buf = io.StringIO()
        ledger = nexus_ledger.EventLedger(self.path, stream=buf)
        ledger.emit("gate_verdict", gate="A", **{"pass": False},
                    failures=["x: bad unit"])
        line = buf.getvalue().strip()
        self.assertTrue(line.startswith("NEXUS_EVENT "))
        record = json.loads(line[len("NEXUS_EVENT "):])
        self.assertEqual(record["event"], "gate_verdict")
        self.assertEqual(record["gate"], "A")
        self.assertFalse(record["pass"])
        self.assertEqual(record["failures"], ["x: bad unit"])
        self.assertEqual(ledger.counts["gate_verdict"], 1)

    def test_file_sink_matches_stdout(self):
        buf = io.StringIO()
        ledger = nexus_ledger.EventLedger(self.path, stream=buf)
        ledger.emit("run_start", task="t1")
        ledger.emit("run_end", reason="completed", turns=3,
                    rollback_cycles=1, restarts=0, catches_total=2)
        with open(self.path, encoding="utf-8") as f:
            records = [json.loads(ln) for ln in f if ln.strip()]
        self.assertEqual([r["event"] for r in records],
                         ["run_start", "run_end"])
        self.assertEqual(records[1]["catches_total"], 2)

    def test_ledger_never_raises(self):
        ledger = nexus_ledger.EventLedger("/nonexistent-dir-xyz/deep/e.jsonl",
                                          stream=io.StringIO())
        with contextlib.redirect_stdout(io.StringIO()):
            rec = ledger.emit("dispatch", type="checks", field="other")
        self.assertEqual(rec["event"], "dispatch")
        broken = nexus_ledger.EventLedger(None, stream=object())
        self.assertIsNotNone(broken.emit("run_start", task="t"))


class TestWatchdogCap(unittest.TestCase):
    def test_no_time_known_uses_call_cap(self):
        self.assertEqual(nexus_config.watchdog_cap_s(600, None, 180), 600.0)

    def test_session_time_caps_below_call_cap(self):
        # 500s left, 180s finish margin -> 320s for the call
        self.assertEqual(nexus_config.watchdog_cap_s(600, 500, 180), 320.0)

    def test_call_cap_wins_when_session_is_long(self):
        self.assertEqual(nexus_config.watchdog_cap_s(600, 10000, 180), 600.0)

    def test_floor_30s(self):
        self.assertEqual(nexus_config.watchdog_cap_s(600, 100, 180), 30.0)

    def test_env_parsing(self):
        self.assertEqual(
            nexus_config.call_max_s_from_env({"NEXUS_CALL_MAX_S": "45"}), 45.0)
        self.assertEqual(nexus_config.call_max_s_from_env({}), 600.0)
        self.assertEqual(
            nexus_config.call_max_s_from_env({"NEXUS_CALL_MAX_S": "junk"}),
            600.0)


class TestRestartMessages(unittest.TestCase):
    def test_rebuild_shape(self):
        msgs = nexus_config.build_restart_messages("SYS", "DO THE TASK")
        self.assertEqual(len(msgs), 3)
        self.assertEqual(msgs[0], {"role": "system", "content": "SYS"})
        self.assertEqual(msgs[1], {"role": "user", "content": "DO THE TASK"})
        self.assertEqual(msgs[2]["role"], "user")
        self.assertIn("previous session was discarded", msgs[2]["content"])
        self.assertIn("Re-check what exists", msgs[2]["content"])


class TestDispatch(unittest.TestCase):
    def test_mechanical_checks(self):
        info = spec_extract.classify_dispatch(
            "Calculate the torque on the shaft and write results.csv with "
            "the bearing loads.", [{"path": "results.csv"}])
        self.assertEqual(info, {"type": "checks", "field": "mechanical"})

    def test_rubric_type(self):
        info = spec_extract.classify_dispatch(
            "Grade the submissions against the rubric and write scores.md.",
            [{"path": "scores.md"}])
        self.assertEqual(info["type"], "rubric")

    def test_checks_judge_type(self):
        info = spec_extract.classify_dispatch(
            "Evaluate whether the design complies with the code and write "
            "a verdict in report.md.", [{"path": "report.md"}])
        self.assertEqual(info["type"], "checks-judge")

    def test_world_type(self):
        info = spec_extract.classify_dispatch(
            "Simulate the drainage network under the design storm and "
            "write flows.csv.", [{"path": "flows.csv"}])
        self.assertEqual(info["type"], "world")
        self.assertEqual(info["field"], "civil")

    def test_memo_field_and_other_default(self):
        memo = spec_extract.classify_dispatch(
            "Write a memo summarising the meeting and save it as memo.md.",
            [{"path": "memo.md"}])
        self.assertEqual(memo["field"], "memo")
        other = spec_extract.classify_dispatch(
            "Summarise the attached article in summary.md.",
            [{"path": "summary.md"}])
        self.assertEqual(other, {"type": "checks", "field": "other"})

    def test_dispatch_budgets_ordering(self):
        b = nexus_config.DISPATCH_BUDGETS
        self.assertLess(b["checks-judge"]["token_budget"],
                        b["checks"]["token_budget"])
        self.assertLess(b["rubric"]["token_budget"],
                        b["world"]["token_budget"])


if __name__ == "__main__":
    unittest.main()
