"""Tests for the 2026-12-13 full-redesign devices:
PL-C16 boot self-test (selftest.py), PL-C09 governor session-deadline
linkage + filing reserve (nexus_governor.py), PL-C10 format mirror check
(spec_extract schema extraction + gates Gate D, local and container).
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gates  # noqa: E402
import nexus_config  # noqa: E402
import nexus_governor  # noqa: E402
import nexus_ledger  # noqa: E402
import selftest  # noqa: E402
import spec_extract  # noqa: E402
from nexus_governor import CostGovernor  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _quiet_ledger(path):
    return nexus_ledger.EventLedger(path, stream=io.StringIO())


def _events(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


class TestBootSelftest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="selftest_")
        self.path = os.path.join(self.dir, "events.jsonl")

    def test_healthy_governor_passes_unchanged(self):
        gov = CostGovernor(task_id="t")
        out, report = selftest.run_boot_selftest(
            governor=gov, ledger=_quiet_ledger(self.path),
            turn_cap=nexus_config.TurnCap(60), task_id="t")
        self.assertIs(out, gov)
        self.assertEqual(report["governor_source"], "env")
        self.assertEqual(report["degraded"], [])
        self.assertEqual(report["dead_devices"], [])
        self.assertTrue(all(report["checks"].values()))
        events = _events(self.path)
        self.assertIn("boot_selftest", [e["event"] for e in events])
        boot = [e for e in events if e["event"] == "boot_selftest"][0]
        self.assertEqual(boot["degraded"], [])
        self.assertTrue(boot["checks"]["ledger_writable"])

    def test_missing_governor_falls_back_and_records_degraded(self):
        out, report = selftest.run_boot_selftest(
            governor=None, ledger=_quiet_ledger(self.path),
            turn_cap=nexus_config.TurnCap(60), task_id="t")
        self.assertIsInstance(out, CostGovernor)  # plain-default fallback
        self.assertEqual(report["governor_source"], "fallback")
        self.assertEqual(report["degraded"], ["governor"])
        self.assertTrue(report["checks"]["governor"])
        boot = [e for e in _events(self.path)
                if e["event"] == "boot_selftest"][0]
        self.assertEqual(boot["degraded"], ["governor"])

    def test_injected_factory_is_used(self):
        sentinel = object()
        out, report = selftest.run_boot_selftest(
            governor=None, ledger=_quiet_ledger(self.path),
            turn_cap=nexus_config.TurnCap(60), task_id="t",
            governor_factory=lambda **kw: sentinel)
        self.assertIs(out, sentinel)
        self.assertEqual(report["degraded"], ["governor"])

    def test_fallback_does_not_inherit_configured_ledger_path(self):
        # R0 measured (2026-12-13): the env ledger path /root/ple_jobs/...
        # is unwritable inside the task container; a fallback reusing it
        # died of the same Errno 13 and aborted every boot. The fallback
        # must be independent: stdout-only ledger (ledger_path None).
        out, report = selftest.run_boot_selftest(
            governor=None, ledger=_quiet_ledger(self.path),
            turn_cap=nexus_config.TurnCap(60), task_id="t",
            ledger_path="/root/ple_jobs/inspect_R0/ledger.jsonl")
        self.assertEqual(report["governor_source"], "fallback")
        self.assertIsNone(out.ledger_path)

    def test_fallback_failure_aborts_boot(self):
        def boom(**kw):
            raise TypeError("constructor is broken")
        with self.assertRaises(RuntimeError):
            selftest.run_boot_selftest(
                governor=None, ledger=_quiet_ledger(self.path),
                turn_cap=nexus_config.TurnCap(60), task_id="t",
                governor_factory=boom)

    def test_dead_devices_are_named_not_silent(self):
        gov = CostGovernor(task_id="t")
        _, report = selftest.run_boot_selftest(
            governor=gov, ledger=None, turn_cap=None, task_id="t")
        self.assertIn("ledger", report["dead_devices"])
        self.assertIn("turn_cap", report["dead_devices"])
        self.assertFalse(report["checks"]["ledger_writable"])
        self.assertFalse(report["checks"]["turn_cap"])
        self.assertTrue(report["checks"]["gates_loaded"])


class TestGovernorSessionLinkage(unittest.TestCase):
    def test_no_session_limit_keeps_legacy_behaviour(self):
        gov = CostGovernor(task_id="t", time_budget_s=600)
        self.assertIsNone(gov.session_limit_s)
        self.assertEqual(gov.time_budget_s, 600.0)
        self.assertEqual(gov.filing_reserve_s, 0.0)
        self.assertEqual(gov.filing_reserve_remaining_s(), 0.0)
        self.assertFalse(gov.in_filing_reserve())

    def test_reserve_is_five_percent_with_180_floor(self):
        gov = CostGovernor(task_id="t", session_limit_s=9000)
        self.assertEqual(gov.filing_reserve_s, 450.0)   # 5% of 9000
        gov = CostGovernor(task_id="t", session_limit_s=1000)
        self.assertEqual(gov.filing_reserve_s, 180.0)   # floor wins over 50

    def test_effective_budget_is_min_of_configured_and_session_minus_reserve(self):
        gov = CostGovernor(task_id="t", time_budget_s=21600,
                           session_limit_s=9000)
        self.assertEqual(gov.time_budget_s, 8550.0)     # 9000 - 450
        self.assertEqual(gov.effective_time_budget_s(), 8550.0)
        gov = CostGovernor(task_id="t", time_budget_s=600,
                           session_limit_s=9000)
        self.assertEqual(gov.time_budget_s, 600.0)      # configured is tighter

    def test_session_shorter_than_reserve_exhausts_immediately(self):
        gov = CostGovernor(task_id="t", session_limit_s=100)
        self.assertEqual(gov.time_budget_s, 0.0)
        self.assertTrue(gov.time_exhausted())

    def test_time_exhausted_uses_effective_budget(self):
        clock = FakeClock()
        gov = CostGovernor(task_id="t", time_budget_s=10000,
                           session_limit_s=3600, clock=clock)
        self.assertEqual(gov.time_budget_s, 3420.0)     # 3600 - 180
        clock.t += 3419
        self.assertFalse(gov.time_exhausted())
        self.assertFalse(gov.in_filing_reserve())
        clock.t += 1                                    # exactly at reserve edge
        self.assertTrue(gov.time_exhausted())
        self.assertTrue(gov.in_filing_reserve())

    def test_filing_reserve_remaining_counts_down(self):
        clock = FakeClock()
        gov = CostGovernor(task_id="t", session_limit_s=3600, clock=clock)
        self.assertEqual(gov.filing_reserve_remaining_s(), 180.0)
        clock.t += 3500                                 # 100 s of session left
        self.assertEqual(gov.filing_reserve_remaining_s(), 100.0)
        clock.t += 200                                  # past the limit
        self.assertEqual(gov.filing_reserve_remaining_s(), 0.0)

    def test_from_env_reads_session_limit(self):
        gov = CostGovernor.from_env(
            "t", env={"HARNESS_SESSION_LIMIT_S": "9000",
                      "HARNESS_TIME_BUDGET_S": "21600"})
        self.assertEqual(gov.session_limit_s, 9000.0)
        self.assertEqual(gov.time_budget_s, 8550.0)
        st = gov.state()
        self.assertEqual(st["session_limit_s"], 9000.0)
        self.assertEqual(st["filing_reserve_s"], 450.0)
        self.assertEqual(st["effective_time_budget_s"], 8550.0)

    def test_from_env_ignores_invalid_or_nonpositive_session_limit(self):
        for raw in ("junk", "0", "-30", ""):
            gov = CostGovernor.from_env(
                "t", env={"HARNESS_SESSION_LIMIT_S": raw})
            self.assertIsNone(gov.session_limit_s, raw)
            self.assertEqual(gov.time_budget_s,
                             nexus_governor.DEFAULT_TIME_BUDGET_S, raw)


class TestSchemaExtraction(unittest.TestCase):
    def _deliverable(self, instruction, path):
        for d in spec_extract.extract_deliverables(instruction):
            if d["path"] == path:
                return d
        self.fail(f"{path} not extracted from {instruction!r}")

    def test_csv_columns_colon_list(self):
        d = self._deliverable(
            "Write the results to results.csv with columns: station, "
            "wind_speed, shear_stress.", "results.csv")
        self.assertEqual(d["schema"],
                         {"csv_columns": ["station", "wind_speed",
                                          "shear_stress"]})

    def test_csv_columns_with_phrase(self):
        d = self._deliverable(
            "Save the table as table.csv with columns id, load, "
            "deflection.", "table.csv")
        self.assertEqual(d["schema"]["csv_columns"],
                         ["id", "load", "deflection"])

    def test_json_keys_list(self):
        d = self._deliverable(
            "Save the summary as output.json with keys: total, count, "
            "mean.", "output.json")
        self.assertEqual(d["schema"],
                         {"json_keys": ["total", "count", "mean"]})

    def test_json_example_object(self):
        d = self._deliverable(
            'Write result.json containing {"score": 0.5, "grade": "A"} '
            "for the design.", "result.json")
        self.assertEqual(d["schema"], {"json_keys": ["score", "grade"]})

    def test_no_schema_when_not_declared(self):
        for d in spec_extract.extract_deliverables(
                "Write results.csv and a short report.md."):
            self.assertNotIn("schema", d)

    def test_no_schema_from_vague_mention(self):
        d = self._deliverable(
            "Write results.csv. The columns of the table are discussed "
            "in the appendix.", "results.csv")
        self.assertNotIn("schema", d)

    def test_schema_only_for_csv_and_json(self):
        d = self._deliverable(
            "Write report.md with columns: alpha, beta, gamma.",
            "report.md")
        self.assertNotIn("schema", d)


class TestGateDSchemaMirror(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gate_d_schema_")

    def _write(self, rel, content):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def test_csv_superset_header_passes(self):
        self._write("out.csv", "station,wind_speed,shear_stress,extra\n"
                               "A,10,20,x\n")
        v = gates.check_gate_d(self.root, [{
            "path": "out.csv",
            "schema": {"csv_columns": ["station", "wind_speed",
                                       "shear_stress"]}}])
        self.assertTrue(v["pass"], v)
        self.assertTrue(v["details"][0]["schema_ok"])

    def test_csv_missing_column_fails(self):
        self._write("out.csv", "station,wind_speed\nA,10\n")
        v = gates.check_gate_d(self.root, [{
            "path": "out.csv",
            "schema": {"csv_columns": ["station", "shear_stress"]}}])
        self.assertFalse(v["pass"])
        self.assertIn("missing CSV columns", v["issues"][0])
        self.assertIn("shear_stress", v["issues"][0])

    def test_csv_strict_parse_failure_is_an_issue(self):
        self._write("out.csv", 'a,b\n"unclosed,2\n')
        v = gates.check_gate_d(self.root, [{
            "path": "out.csv", "schema": {"csv_columns": ["a", "b"]}}])
        self.assertFalse(v["pass"])
        self.assertIn("strict CSV parse", v["issues"][0])

    def test_json_keys_pass_and_fail(self):
        self._write("out.json", json.dumps({"total": 3, "count": 2,
                                            "mean": 1.5, "extra": 0}))
        ok = gates.check_gate_d(self.root, [{
            "path": "out.json",
            "schema": {"json_keys": ["total", "count", "mean"]}}])
        self.assertTrue(ok["pass"], ok)
        self._write("out.json", json.dumps({"total": 3}))
        bad = gates.check_gate_d(self.root, [{
            "path": "out.json",
            "schema": {"json_keys": ["total", "count"]}}])
        self.assertFalse(bad["pass"])
        self.assertIn("missing JSON keys", bad["issues"][0])

    def test_json_top_level_not_object_fails(self):
        self._write("out.json", json.dumps([1, 2, 3]))
        v = gates.check_gate_d(self.root, [{
            "path": "out.json", "schema": {"json_keys": ["total"]}}])
        self.assertFalse(v["pass"])
        self.assertIn("not an object", v["issues"][0])

    def test_no_schema_keeps_existing_behaviour(self):
        self._write("any.csv", "whatever,header\n1,2\n")
        v = gates.check_gate_d(self.root, [{"path": "any.csv"}])
        self.assertTrue(v["pass"], v)
        self.assertNotIn("schema_ok", v["details"][0])


class TestContainerGateDScript(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gate_d_container_")

    def _write(self, rel, content):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def _run(self, deliverables):
        script = gates.container_check_script(deliverables)
        # the script is embedded in a double-quoted shell string by serve.py
        self.assertNotIn('"', script)
        self.assertNotIn("$", script)
        self.assertNotIn("`", script)
        proc = subprocess.run([sys.executable, "-c", script],
                              cwd=self.root, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_schema_pass_and_fail_in_container(self):
        self._write("out.csv", "station,shear_stress\nA,20\n")
        self._write("requirements.md", "# requirements\n")
        deliverables = [{"path": "out.csv",
                         "schema": {"csv_columns": ["station",
                                                    "shear_stress"]}},
                        {"path": "requirements.md"}]
        v = self._run(deliverables)
        self.assertTrue(v["pass"], v)
        self._write("out.csv", "station\nA\n")
        v = self._run(deliverables)
        self.assertFalse(v["pass"])
        self.assertTrue(any("missing CSV columns" in i for i in v["issues"]))

    def test_json_schema_and_plain_behaviour_in_container(self):
        self._write("out.json", json.dumps({"total": 1, "count": 2}))
        self._write("requirements.md", "# requirements\n")
        v = self._run([{"path": "out.json",
                        "schema": {"json_keys": ["total", "count"]}},
                       {"path": "requirements.md"}])
        self.assertTrue(v["pass"], v)
        self._write("out.json", "{not json")
        v = self._run([{"path": "out.json"}, {"path": "requirements.md"}])
        self.assertFalse(v["pass"])  # pre-existing JSON validity behaviour


class TestServeWiring(unittest.TestCase):
    def test_serve_uses_selftest_and_shared_container_script(self):
        src = Path(__file__).with_name("..").joinpath(
            "serve.py").resolve().read_text(encoding="utf-8")
        self.assertIn("selftest.run_boot_selftest", src)
        self.assertIn("self.dead_devices", src)
        self.assertIn("nexus_gates.container_check_script", src)
        # the silent governor death path must be gone
        self.assertNotIn("the governor must never stop the harness booting",
                         src)


if __name__ == "__main__":
    unittest.main()
