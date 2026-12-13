"""Regression: the SYSTEM prompt must survive .format() (kit smoke died on
unescaped braces in the Gate C instructions, 2026-12-12)."""
import re
import unittest
from pathlib import Path


class TestPromptFormat(unittest.TestCase):
    def test_system_prompt_formats(self):
        src = Path(__file__).with_name("..").joinpath("serve.py").resolve()
        text = src.read_text(encoding="utf-8")
        blocks = re.findall(r'SYSTEM \+?= """(.*?)"""', text, re.S)
        self.assertTrue(blocks, "SYSTEM prompt blocks not found")
        for block in blocks:
            rendered = block.format(workdir="/w", mcp="", minutes=60)
            self.assertTrue(rendered)


if __name__ == "__main__":
    unittest.main()
