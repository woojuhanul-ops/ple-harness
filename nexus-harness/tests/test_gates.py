"""Deterministic tests for gates A, B, D — no model involved."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gates  # noqa: E402


class TestUnits(unittest.TestCase):
    def test_parse_and_convert(self):
        self.assertAlmostEqual(gates.convert(1, "km", "m"), 1000.0)
        self.assertAlmostEqual(gates.convert(1, "MPa", "Pa"), 1e6)
        self.assertAlmostEqual(gates.convert(2, "kW", "W"), 2000.0)
        self.assertAlmostEqual(gates.convert(1, "L", "m^3"), 1e-3)
        self.assertAlmostEqual(gates.convert(0, "degC", "K"), 273.15)
        dims, scale = gates.parse_unit("kg/m^3")
        self.assertEqual(dims, (-3, 1, 0, 0, 0, 0, 0))
        self.assertAlmostEqual(scale, 1.0)
        dims, _ = gates.parse_unit("W/(m*K)")
        self.assertEqual(dims, (1, 1, -3, 0, -1, 0, 0))

    def test_dimension_mismatch_raises(self):
        with self.assertRaises(ValueError):
            gates.convert(1, "m", "kg")
        with self.assertRaises(ValueError):
            gates.parse_unit("furlong")


class TestGateA(unittest.TestCase):
    def test_pass_with_expected_unit(self):
        v = gates.check_gate_a([
            {"name": "force", "value": 3.0, "unit": "kN", "expected_unit": "N"},
            {"name": "length", "value": 2.0, "unit": "m", "expected_unit": "m"},
        ])
        self.assertTrue(v["pass"], v)
        self.assertAlmostEqual(v["details"][0]["si_value"], 3000.0)

    def test_fail_on_dimension_mismatch(self):
        v = gates.check_gate_a([
            {"name": "bad", "value": 1.0, "unit": "kg", "expected_unit": "m"}])
        self.assertFalse(v["pass"])
        self.assertIn("dimension mismatch", v["issues"][0])

    def test_fail_on_unknown_unit_and_nonfinite(self):
        v = gates.check_gate_a([
            {"name": "x", "value": 1.0, "unit": "zzz"},
            {"name": "y", "value": float("inf"), "unit": "m"},
        ])
        self.assertFalse(v["pass"])
        self.assertEqual(len(v["issues"]), 2)


class TestGateB(unittest.TestCase):
    RANGES = {"mechanical": {"power": {"min": 0.0, "max": 1000.0,
                                       "unit": "W", "sign": "nonnegative"}}}

    def test_pass_in_range(self):
        v = gates.check_gate_b(
            {"name": "s1", "domain": "mechanical", "quantity": "power",
             "value": 0.5, "unit": "kW"}, ranges=self.RANGES)
        self.assertTrue(v["pass"], v)  # 0.5 kW = 500 W, unit algebra applied

    def test_fail_out_of_range(self):
        v = gates.check_gate_b(
            {"name": "s1", "domain": "mechanical", "quantity": "power",
             "value": 2.0, "unit": "kW"}, ranges=self.RANGES)
        self.assertFalse(v["pass"])
        self.assertIn("outside range", v["issues"][0])

    def test_sign_check(self):
        v = gates.check_gate_b(
            {"name": "s", "value": -3.0, "unit": "m", "expected_sign": "positive"})
        self.assertFalse(v["pass"])

    def test_conservation(self):
        ok = gates.check_gate_b({"name": "bal", "value": 1.0, "unit": "J",
                                 "conservation": {"inputs": 100.0,
                                                  "outputs": 99.5,
                                                  "tol_rel": 0.01}})
        self.assertTrue(ok["pass"], ok)
        bad = gates.check_gate_b({"name": "bal", "value": 1.0, "unit": "J",
                                  "conservation": {"inputs": 100.0,
                                                   "outputs": 80.0,
                                                   "tol_rel": 0.01}})
        self.assertFalse(bad["pass"])

    def test_default_ranges_load(self):
        ranges = gates.load_ranges()
        self.assertIn("mechanical", ranges)
        v = gates.check_gate_b(
            {"name": "t", "domain": "general", "quantity": "efficiency_ratio",
             "value": 1.4, "unit": "1"})
        self.assertFalse(v["pass"])  # efficiency > 1 must be caught


class TestGateD(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="gate_d_")

    def _write(self, rel, content):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def test_pass(self):
        self._write("out/report.md", "# report\n")
        self._write("out/data.json", json.dumps({"a": 1}))
        v = gates.check_gate_d(self.root, [{"path": "out/report.md"},
                                           {"path": "out/data.json"}])
        self.assertTrue(v["pass"], v)

    def test_missing_and_empty_and_bad_json(self):
        self._write("empty.txt", "")
        self._write("bad.json", "{not json")
        v = gates.check_gate_d(self.root, [{"path": "nope.md"},
                                           {"path": "empty.txt"},
                                           {"path": "bad.json"}])
        self.assertFalse(v["pass"])
        self.assertEqual(len(v["issues"]), 3)

    def test_partial_writer(self):
        written = gates.write_partial_deliverables(
            self.root, [{"path": "answer.json"}, {"path": "notes.md"}],
            assumptions=["load assumed uniform"], reason="budget exhausted")
        self.assertEqual(sorted(written), ["answer.json", "notes.md"])
        data = json.load(open(os.path.join(self.root, "answer.json")))
        self.assertTrue(data["partial"])
        self.assertEqual(data["assumptions"], ["load assumed uniform"])
        v = gates.check_gate_d(self.root, [{"path": "answer.json"},
                                           {"path": "notes.md"}])
        self.assertTrue(v["pass"], v)
        # existing non-empty files are not overwritten
        again = gates.write_partial_deliverables(
            self.root, [{"path": "answer.json"}], [], "again")
        self.assertEqual(again, [])


if __name__ == "__main__":
    unittest.main()
