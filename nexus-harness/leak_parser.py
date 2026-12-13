"""Tool-call leak recovery parser (design §3, survival device 1 of K-02).

Some models emit raw tool-call text into the assistant message instead of a
structured tool call — the run then dies immediately in a naive harness. This
parser recovers calls from the common leaked shapes:

  1. <tool_call>{"name": ..., "arguments": {...}}</tool_call>
  2. Anthropic-style <invoke name="bash"><parameter name="command">..</parameter></invoke>
  3. fenced ```json blocks holding {"name": ..., "arguments"|"parameters": ...}
  4. bare function style: bash({"command": "..."}) or bash(command="...")
  5. slightly broken JSON (trailing commas, single quotes, unclosed braces)

Only names in `known_tools` are recovered. Returns (calls, cleaned_text);
each call is {"name": str, "arguments": dict}. Pure and deterministic.
"""
from __future__ import annotations

import ast
import json
import re

_TOOL_CALL_BLOCK = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)
_INVOKE_BLOCK = re.compile(
    r"<invoke\s+name=\"([^\"]+)\"\s*>(.*?)</invoke>", re.S)
_PARAM = re.compile(
    r"<parameter\s+name=\"([^\"]+)\"\s*>(.*?)</parameter>", re.S)
_FENCE = re.compile(r"```(?:json|tool_call|tool)?\s*\n?(.*?)```", re.S)
_FUNC_STYLE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")


def _repair_json(text: str):
    """Best-effort parse of possibly-broken JSON; returns object or None."""
    text = text.strip()
    if not text:
        return None
    candidates = [text]
    # balance unclosed braces/brackets by appending closers in reverse order
    stack = []
    for ch in text:
        if ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack and stack[-1] == ch:
            stack.pop()
    if stack:
        candidates.append(text + "".join(reversed(stack)))
    for cand in list(candidates):
        candidates.append(re.sub(r",\s*([}\]])", r"\1", cand))  # trailing commas
    for cand in candidates:
        try:
            return json.loads(cand)
        except ValueError:
            pass
        try:
            value = ast.literal_eval(cand)  # single-quoted python-ish dicts
            if isinstance(value, dict):
                return value
        except (ValueError, SyntaxError):
            pass
    return None


def _coerce_call(obj, known_tools):
    if not isinstance(obj, dict):
        return None
    name = obj.get("name") or obj.get("tool") or obj.get("function")
    if not isinstance(name, str) or name not in known_tools:
        return None
    args = obj.get("arguments")
    if args is None:
        args = obj.get("parameters")
    if args is None:
        args = obj.get("args")
    if isinstance(args, str):
        parsed = _repair_json(args)
        args = parsed if isinstance(parsed, dict) else {"value": args}
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return None
    return {"name": name, "arguments": args}


def _from_invoke(match, known_tools):
    name, body = match.group(1), match.group(2)
    if name not in known_tools:
        return None
    args = {}
    for param in _PARAM.finditer(body):
        raw = param.group(2).strip()
        parsed = _repair_json(raw)
        args[param.group(1)] = parsed if parsed is not None else raw
    return {"name": name, "arguments": args}


def _from_function_style(text, known_tools):
    calls = []
    for match in _FUNC_STYLE.finditer(text):
        name = match.group(1)
        if name not in known_tools:
            continue
        start = match.end() - 1  # at '('
        depth, end = 0, None
        in_str, quote, esc = False, "", False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == quote:
                    in_str = False
                continue
            if ch in "\"'":
                in_str, quote = True, ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end is None:
            continue
        inner = text[start + 1:end].strip()
        if not inner:
            calls.append({"name": name, "arguments": {}})
            continue
        parsed = _repair_json(inner)
        if isinstance(parsed, dict):
            calls.append({"name": name, "arguments": parsed})
            continue
        # keyword style: name(command="ls", timeout_sec=30) via python syntax
        try:
            tree = ast.parse(f"f({inner})", mode="eval")
            kwargs = {}
            ok = True
            for kw in tree.body.keywords:
                if kw.arg is None:
                    ok = False
                    break
                kwargs[kw.arg] = ast.literal_eval(kw.value)
            if ok and kwargs:
                calls.append({"name": name, "arguments": kwargs})
        except (SyntaxError, ValueError):
            pass
    return calls


def recover_tool_calls(text, known_tools):
    """Recover leaked tool calls from assistant `text`.

    Returns (calls, cleaned_text) where cleaned_text has the recovered raw
    blocks removed. Order of shapes tried is fixed (deterministic).
    """
    if not text:
        return [], text or ""
    known = set(known_tools)
    calls, cleaned = [], text

    for match in _TOOL_CALL_BLOCK.finditer(text):
        call = _coerce_call(_repair_json(match.group(1)), known)
        if call:
            calls.append(call)
    if calls:
        cleaned = _TOOL_CALL_BLOCK.sub("", cleaned)

    invoke_calls = [c for c in (_from_invoke(m, known)
                                for m in _INVOKE_BLOCK.finditer(text)) if c]
    if invoke_calls:
        calls.extend(invoke_calls)
        cleaned = _INVOKE_BLOCK.sub("", cleaned)

    if not calls:
        for match in _FENCE.finditer(text):
            call = _coerce_call(_repair_json(match.group(1)), known)
            if call:
                calls.append(call)
                cleaned = cleaned.replace(match.group(0), "", 1)

    if not calls:
        func_calls = _from_function_style(text, known)
        if func_calls:
            calls.extend(func_calls)

    return calls, cleaned.strip()
