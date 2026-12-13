"""Deterministic tests for BM25 clause search and stage-1 spec extraction."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import spec_extract  # noqa: E402
from bm25 import BM25Index  # noqa: E402


class TestBM25(unittest.TestCase):
    DOCS = [
        {"id": "a", "text": "The cable shall be sized for a voltage drop of at most 3 percent."},
        {"id": "b", "text": "The beam deflection limit is span divided by 250."},
        {"id": "c", "text": "Voltage drop calculations use the conductor resistance at 75 degrees."},
    ]

    def test_relevant_first(self):
        idx = BM25Index(self.DOCS)
        hits = idx.search("voltage drop", k=2)
        # both voltage-drop clauses are retrieved, the beam clause is not;
        # the shorter clause (c) scores higher under BM25 length norm.
        self.assertEqual([h["id"] for h in hits], ["c", "a"])

    def test_deterministic_tiebreak(self):
        docs = [{"id": "z", "text": "same words here"},
                {"id": "y", "text": "same words here"}]
        hits = BM25Index(docs).search("same words")
        self.assertEqual([h["id"] for h in hits], ["y", "z"])

    def test_no_match_and_empty(self):
        self.assertEqual(BM25Index(self.DOCS).search("unrelated-zzz"), [])
        self.assertEqual(BM25Index([]).search("x"), [])


class TestSpec(unittest.TestCase):
    INSTR = ("Write the sizing results to results/report.md and the table "
             "to results/table.csv. The voltage drop must not exceed 3 %. "
             "The conductor temperature shall be 75 degC.")

    def test_deliverables(self):
        paths = [d["path"] for d in spec_extract.extract_deliverables(self.INSTR)]
        self.assertEqual(paths, ["results/report.md", "results/table.csv"])

    def test_requirements_carry_clause_and_value(self):
        reqs = spec_extract.extract_requirements(self.INSTR)
        kinds = [r["kind"] for r in reqs]
        self.assertEqual(kinds.count("deliverable"), 2)
        constraints = [r for r in reqs if r["kind"] == "constraint"]
        self.assertTrue(constraints)
        self.assertTrue(all(r["clause"] for r in constraints))
        valued = [r for r in constraints if r["value"] is not None]
        self.assertTrue(valued)
        self.assertEqual(valued[0]["value"], 3.0)

    def test_digest_and_conflicts(self):
        docs = {"spec_a.md": "# Spec\n\nCable length: 120 m\n",
                "spec_b.md": "# Spec v2\n\nCable length: 150 m\n"}
        digest = spec_extract.digest_documents(docs)
        self.assertEqual([d["name"] for d in digest], ["spec_a.md", "spec_b.md"])
        self.assertEqual(digest[0]["headings"], ["Spec"])
        conflicts = spec_extract.scan_conflicts(docs)
        self.assertTrue(any(c["key"] == "cable length" for c in conflicts))

    def test_render_artifact(self):
        reqs = spec_extract.extract_requirements(self.INSTR)
        md = spec_extract.render_requirements_md(
            reqs, spec_extract.digest_documents({"instruction": self.INSTR}), [])
        self.assertIn("## Requirements", md)
        self.assertIn("results/report.md", md)
        self.assertIn("source clause", md)


if __name__ == "__main__":
    unittest.main()
