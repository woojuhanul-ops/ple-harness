"""Deterministic tests for the tool-call leak recovery parser."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from leak_parser import recover_tool_calls  # noqa: E402

KNOWN = ["bash", "read_file", "write_file", "nexus_spec"]


class TestLeakParser(unittest.TestCase):
    def test_tool_call_block(self):
        text = ('thinking...\n<tool_call>{"name": "bash", "arguments": '
                '{"command": "ls"}}</tool_call>\ndone')
        calls, cleaned = recover_tool_calls(text, KNOWN)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "bash")
        self.assertEqual(calls[0]["arguments"], {"command": "ls"})
        self.assertNotIn("tool_call", cleaned)

    def test_invoke_style(self):
        text = ('<invoke name="read_file"><parameter name="path">'
                '/app/a.txt</parameter></invoke>')
        calls, _ = recover_tool_calls(text, KNOWN)
        self.assertEqual(calls, [{"name": "read_file",
                                  "arguments": {"path": "/app/a.txt"}}])

    def test_fenced_json(self):
        text = '```json\n{"name": "nexus_spec", "arguments": {}}\n```'
        calls, _ = recover_tool_calls(text, KNOWN)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "nexus_spec")

    def test_function_style_json_and_kwargs(self):
        calls, _ = recover_tool_calls('bash({"command": "pwd"})', KNOWN)
        self.assertEqual(calls[0]["arguments"], {"command": "pwd"})
        calls, _ = recover_tool_calls("bash(command='ls -la')", KNOWN)
        self.assertEqual(calls[0]["arguments"], {"command": "ls -la"})

    def test_broken_json_repaired(self):
        text = ('<tool_call>{"name": "bash", "arguments": '
                '{"command": "ls",}}</tool_call>')  # trailing comma
        calls, _ = recover_tool_calls(text, KNOWN)
        self.assertEqual(len(calls), 1)
        text2 = "{'name': 'bash', 'arguments': {'command': 'ls'}}"  # single quotes in fence
        calls, _ = recover_tool_calls(f"```\n{text2}\n```", KNOWN)
        self.assertEqual(len(calls), 1)

    def test_unknown_tool_not_recovered(self):
        text = '<tool_call>{"name": "evil_tool", "arguments": {}}</tool_call>'
        calls, _ = recover_tool_calls(text, KNOWN)
        self.assertEqual(calls, [])

    def test_plain_text_no_calls(self):
        calls, cleaned = recover_tool_calls("The answer is 42.", KNOWN)
        self.assertEqual(calls, [])
        self.assertEqual(cleaned, "The answer is 42.")


if __name__ == "__main__":
    unittest.main()
