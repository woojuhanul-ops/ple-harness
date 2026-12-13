#!/usr/bin/env python3
"""Nexus harness cost governor — transplanted from the standalone
`cost_governor.py` (same price table, ledger and retry caps) and extended
per design §5:

  * per-task budgets come from the environment: HARNESS_TASK_BUDGET_USD,
    HARNESS_TIME_BUDGET_S, HARNESS_TOKEN_BUDGET (total tokens, 0 = unset);
  * PL-C09 session-deadline linkage (redesign 2026-12-13 §3.2): when the
    runner supplies HARNESS_SESSION_LIMIT_S, the effective time budget is
    min(configured budget, session limit − filing reserve), where the
    filing reserve is max(180 s, 5 % of the session limit) — the run must
    stop solving early enough to still file a (partial) answer instead of
    being cancelled by the evaluator (batch-1 failure F-TIME);
  * degrade plan: when spend crosses the degrade fraction, verification
    passes are cut first — `degrade_plan()` says Gate C (independent
    re-derivation) is skipped, while Gate D and the G gates (A/B) are
    NEVER degraded (G=0 kills 0.6 of the score: s = 0.4p + 0.6*G*O');
  * on exhaustion the harness must still leave a partial answer with its
    assumptions stated — the governor only signals, it never deletes work.

The hard turn cap is NOT here: it is an independent survival item in
nexus_config.py (design §3/§5).

Prices: competition-fixed USD per 1M tokens (organiser table, 2026-12-09).
Budget defaults ($11/task, degrade 0.8) are provisional model values from
the design doc — to be re-fixed by measurement on the public 29 tasks.
"""
from __future__ import annotations

import json
import os
import time

PRICES = {
    "google-cloud/gemini-4-carbon": (4.00, 20.00, 0.20),
    "google-cloud/gemini-4-neon": (3.00, 15.00, 0.15),
    "google-cloud/gemini-4-hydrogen": (1.50, 7.50, 0.075),
    "google-cloud/gemini-4-argon": (4.00, 20.00, 0.20),
    "google-cloud/gemini-3.8-flash": (1.50, 7.50, 0.15),
    "google-cloud/gemini-3.1-pro-preview": (2.00, 12.00, 0.20),
    "google-cloud/gemma-4-26b": (0.15, 0.60, 0.015),
    "google-cloud/claude-opus-5-5": (4.00, 20.00, 0.20),
    "google-cloud/gpt-oss-120b": (0.09, 0.36, None),
    "google-cloud/glm-5.2": (1.40, 4.40, 0.14),
    "google-cloud/llama-4-maverick": (0.35, 1.15, None),
    # dev entry (make_dev_entry.sh): same model, OpenAI-compatible route
    "openai-compatible/gpt-oss-120b": (0.09, 0.36, None),
}

DEFAULT_MODEL = "google-cloud/claude-opus-5-5"
DEFAULT_TASK_BUDGET_USD = 11.00      # provisional — re-fix by measurement
DEFAULT_DEGRADE_FRACTION = 0.80
DEFAULT_TIME_BUDGET_S = 360 * 60
DEFAULT_STAGE_RETRY_CAPS = {"extract": 2, "spec": 2, "solve": 3, "verify": 2, "submit": 1}

# PL-C09 filing reserve: the tail of the session kept free for filing the
# (possibly partial) answer — 5 % of the session limit, at least 180 s.
FILING_RESERVE_FRACTION = 0.05
MIN_FILING_RESERVE_S = 180.0

# Degrade order (design §5): cut verification passes first, Gate C first of
# all; Gate D and Gates A/B (the G gates) are excluded from degrade.
DEGRADE_PLAN = {
    "skip_gate_c": True,        # independent re-derivation pass is cut first
    "skip_extra_verify": True,  # additional verify retries beyond the first
    "keep_gate_d": True,        # NEVER degraded
    "keep_gates_ab": True,      # NEVER degraded
}


class BudgetExhausted(Exception):
    """Task budget (USD, tokens or time) reached — switch to partial answer."""


class RetryCapExceeded(Exception):
    """Per-stage retry cap reached."""


def _env_float(env, key, default):
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return float(default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(default)


def _env_int(env, key, default):
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return int(default)


class CostGovernor:
    def __init__(self, task_id, model_api=DEFAULT_MODEL,
                 task_budget_usd=DEFAULT_TASK_BUDGET_USD,
                 time_budget_s=DEFAULT_TIME_BUDGET_S,
                 token_budget=0,
                 degrade_fraction=DEFAULT_DEGRADE_FRACTION,
                 stage_retry_caps=None, ledger_path=None, run_id=None,
                 clock=None, session_limit_s=None):
        if model_api not in PRICES:
            raise ValueError(f"unknown model_api: {model_api}")
        self.task_id = task_id
        self.model_api = model_api
        self.task_budget = float(task_budget_usd)
        # PL-C09: the configured budget is kept apart from the effective
        # one; with a session limit the effective budget is cut so the
        # filing reserve at the tail of the session stays free.
        self.configured_time_budget_s = float(time_budget_s)
        self.session_limit_s = (float(session_limit_s)
                                if session_limit_s else None)
        self.time_budget_s = self._effective_time_budget_s()
        self.token_budget = int(token_budget)
        self.degrade_fraction = float(degrade_fraction)
        self.retry_caps = dict(stage_retry_caps or DEFAULT_STAGE_RETRY_CAPS)
        self.ledger_path = ledger_path
        self._clock = clock or time.time
        self.run_id = run_id or time.strftime("%Y%m%dT%H%M%S")
        self.started = self._clock()
        self.spent = 0.0
        self.tokens_used = 0
        self.calls = 0
        self.retries = {}
        self._closed = False
        self._log({"event": "open", "task_id": task_id, "model_api": model_api,
                   "task_budget_usd": self.task_budget,
                   "time_budget_s": self.time_budget_s,
                   "configured_time_budget_s": self.configured_time_budget_s,
                   "session_limit_s": self.session_limit_s,
                   "filing_reserve_s": self.filing_reserve_s,
                   "token_budget": self.token_budget,
                   "degrade_fraction": self.degrade_fraction})

    @classmethod
    def from_env(cls, task_id, model_api=DEFAULT_MODEL, env=None, **kw):
        env = os.environ if env is None else env
        # Pop ledger_path unconditionally: `env.get(...) or kw.pop(...)`
        # short-circuits when the env var is set, leaving a duplicate
        # ledger_path in **kw and TypeError-ing the constructor.
        kw_ledger_path = kw.pop("ledger_path", None)
        # PL-C09: a positive HARNESS_SESSION_LIMIT_S wins over a caller
        # kwarg; unset/invalid/non-positive leaves any kwarg untouched.
        session_limit = _env_float(env, "HARNESS_SESSION_LIMIT_S", 0)
        if session_limit > 0:
            kw["session_limit_s"] = session_limit
        return cls(
            task_id,
            model_api=model_api,
            task_budget_usd=_env_float(env, "HARNESS_TASK_BUDGET_USD",
                                       DEFAULT_TASK_BUDGET_USD),
            time_budget_s=_env_float(env, "HARNESS_TIME_BUDGET_S",
                                     DEFAULT_TIME_BUDGET_S),
            token_budget=_env_int(env, "HARNESS_TOKEN_BUDGET", 0),
            degrade_fraction=_env_float(env, "HARNESS_DEGRADE_FRACTION",
                                        DEFAULT_DEGRADE_FRACTION),
            ledger_path=env.get("HARNESS_LEDGER_PATH") or kw_ledger_path,
            **kw)

    # --- PL-C09 session-deadline linkage ------------------------------------
    @property
    def filing_reserve_s(self):
        """Seconds at the tail of the session reserved for filing the
        answer: max(180, 5 % of the session limit); 0 without a limit."""
        if self.session_limit_s is None:
            return 0.0
        return max(MIN_FILING_RESERVE_S,
                   FILING_RESERVE_FRACTION * self.session_limit_s)

    def _effective_time_budget_s(self):
        if self.session_limit_s is None:
            return self.configured_time_budget_s
        return max(0.0, min(self.configured_time_budget_s,
                            self.session_limit_s - self.filing_reserve_s))

    def effective_time_budget_s(self):
        """The time budget time_exhausted() actually enforces."""
        return self.time_budget_s

    def filing_reserve_remaining_s(self):
        """How much of the filing reserve is still unconsumed: the full
        reserve while the run is ahead of the reserve window, counting
        down to 0 at the session limit. 0 without a session limit."""
        if self.session_limit_s is None:
            return 0.0
        remaining = self.session_limit_s - self.elapsed_s()
        return max(0.0, min(self.filing_reserve_s, remaining))

    def in_filing_reserve(self):
        """True once the run has entered the reserve window at the tail
        of the session (the point where filing must take over)."""
        return (self.session_limit_s is not None
                and self.elapsed_s()
                >= self.session_limit_s - self.filing_reserve_s)

    def _log(self, rec):
        rec = {"ts": round(self._clock(), 3), "run_id": self.run_id, **rec}
        if self.ledger_path:
            os.makedirs(os.path.dirname(os.path.abspath(self.ledger_path)),
                        exist_ok=True)
            with open(self.ledger_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def charge(self, stage, input_tokens=0, output_tokens=0, cache_tokens=0,
               model_api=None):
        """Book one model call; returns its USD cost. Raises BudgetExhausted
        when the USD or token budget is reached (the charge is still booked)."""
        if self._closed:
            raise RuntimeError("governor already closed")
        model = model_api or self.model_api
        if model not in PRICES:
            raise ValueError(f"unknown model_api: {model}")
        pin, pout, pcache = PRICES[model]
        cost = (input_tokens * pin + output_tokens * pout +
                (cache_tokens * (pcache or 0.0))) / 1_000_000.0
        self.spent += cost
        self.tokens_used += int(input_tokens) + int(output_tokens) + int(cache_tokens)
        self.calls += 1
        self._log({"event": "charge", "task_id": self.task_id, "stage": stage,
                   "model_api": model, "input_tokens": input_tokens,
                   "output_tokens": output_tokens, "cache_tokens": cache_tokens,
                   "cost_usd": round(cost, 6), "spent_usd": round(self.spent, 6),
                   "tokens_used": self.tokens_used})
        if self.spent >= self.task_budget:
            self._log({"event": "budget_exhausted", "task_id": self.task_id,
                       "spent_usd": round(self.spent, 6)})
            raise BudgetExhausted(
                f"task {self.task_id}: spent ${self.spent:.4f} >= "
                f"budget ${self.task_budget:.2f}")
        if self.token_budget and self.tokens_used >= self.token_budget:
            self._log({"event": "token_budget_exhausted", "task_id": self.task_id,
                       "tokens_used": self.tokens_used})
            raise BudgetExhausted(
                f"task {self.task_id}: tokens {self.tokens_used} >= "
                f"token budget {self.token_budget}")
        return cost

    def begin_attempt(self, stage):
        n = self.retries.get(stage, 0) + 1
        self.retries[stage] = n
        cap = self.retry_caps.get(stage)
        if cap is not None and n > cap + 1:  # first try + `cap` retries
            self._log({"event": "retry_cap", "task_id": self.task_id,
                       "stage": stage, "attempts": n})
            raise RetryCapExceeded(f"stage {stage}: attempt {n} exceeds 1+{cap}")
        return n

    def elapsed_s(self):
        return self._clock() - self.started

    def time_exhausted(self):
        return self.elapsed_s() >= self.time_budget_s

    def degraded(self):
        return self.spent >= self.task_budget * self.degrade_fraction or (
            bool(self.token_budget)
            and self.tokens_used >= self.token_budget * self.degrade_fraction)

    def degrade_plan(self):
        """What to cut at the current state. Gates D and A/B are never cut."""
        if not self.degraded():
            return {"skip_gate_c": False, "skip_extra_verify": False,
                    "keep_gate_d": True, "keep_gates_ab": True}
        return dict(DEGRADE_PLAN)

    def state(self):
        return {"task_id": self.task_id, "model_api": self.model_api,
                "spent_usd": round(self.spent, 6), "budget_usd": self.task_budget,
                "remaining_usd": round(self.task_budget - self.spent, 6),
                "tokens_used": self.tokens_used, "token_budget": self.token_budget,
                "degraded": self.degraded(),
                "exhausted": self.spent >= self.task_budget or bool(
                    self.token_budget and self.tokens_used >= self.token_budget),
                "elapsed_s": round(self.elapsed_s(), 2),
                "time_exhausted": self.time_exhausted(),
                "session_limit_s": self.session_limit_s,
                "configured_time_budget_s": self.configured_time_budget_s,
                "effective_time_budget_s": self.effective_time_budget_s(),
                "filing_reserve_s": self.filing_reserve_s,
                "filing_reserve_remaining_s": round(
                    self.filing_reserve_remaining_s(), 2),
                "in_filing_reserve": self.in_filing_reserve(),
                "calls": self.calls, "retries": dict(self.retries)}

    def close(self, status):
        if self._closed:
            return self.state()
        self._closed = True
        st = self.state()
        self._log({"event": "close", "status": status, **st})
        return st
