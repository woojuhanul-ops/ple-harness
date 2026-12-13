"""Nexus harness configuration — deterministic, env-driven, no task-specific values.

Hard turn cap lives here (design §3/§5): it is an *independent* survival item,
separate from the cost governor. Default 60 turns (participant-measured start
value from the design doc), overridable with HARNESS_MAX_TURNS.
"""
from __future__ import annotations

import os

DEFAULT_MAX_TURNS = 60
DEFAULT_SEED = 0


def max_turns_from_env(env=None) -> int:
    env = os.environ if env is None else env
    raw = env.get("HARNESS_MAX_TURNS")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_MAX_TURNS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_TURNS
    return value if value > 0 else DEFAULT_MAX_TURNS


def seed_from_env(env=None) -> int:
    env = os.environ if env is None else env
    raw = env.get("HARNESS_SEED")
    if raw is None or str(raw).strip() == "":
        return DEFAULT_SEED
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_SEED


class TurnCap:
    """Counts agent turns and enforces the hard cap. Pure and testable."""

    def __init__(self, max_turns: int = DEFAULT_MAX_TURNS):
        if max_turns <= 0:
            raise ValueError("max_turns must be positive")
        self.max_turns = int(max_turns)
        self.turns = 0

    def tick(self) -> int:
        self.turns += 1
        return self.turns

    @property
    def exhausted(self) -> bool:
        return self.turns >= self.max_turns

    @property
    def remaining(self) -> int:
        return max(0, self.max_turns - self.turns)


# --- PL-C08 rollback organ: ONE shared budget of 3 cycles per run -----------
# Every gate A/B/C verdict failure and every Gate D final-check failure draws
# from this single budget (circuit invariant). While budget remains, failures
# feed back for rework as usual; once exhausted, the run proceeds to delivery
# with stated assumptions instead of reworking further.
DEFAULT_ROLLBACK_CYCLES = 3

ROLLBACK_EXHAUSTED_DIRECTIVE = (
    "Rollback budget exhausted (3 shared cycles across gates A/B/C/D): do "
    "not rework this further. Proceed to delivery now; write any incomplete "
    "deliverable as a partial answer with its assumptions stated explicitly."
)


class RollbackBudget:
    """Shared rollback-cycle accounting. Pure and testable.

    register_failure() is called once per failure *event* (not per retry
    message) and returns a dict:
      {"allowed": bool,   # a cycle was available and has been consumed
       "cycle": int,      # cycles consumed so far (after this call)
       "just_exhausted": bool}  # True only on the call that spends the last
                                # cycle, so callers can log exhaustion once
    """

    def __init__(self, cap: int = DEFAULT_ROLLBACK_CYCLES):
        if cap <= 0:
            raise ValueError("rollback cap must be positive")
        self.cap = int(cap)
        self.used = 0

    @property
    def exhausted(self) -> bool:
        return self.used >= self.cap

    @property
    def remaining(self) -> int:
        return max(0, self.cap - self.used)

    def register_failure(self) -> dict:
        if self.exhausted:
            return {"allowed": False, "cycle": self.used,
                    "just_exhausted": False}
        self.used += 1
        return {"allowed": True, "cycle": self.used,
                "just_exhausted": self.exhausted}


# --- PL-C11 call watchdog ----------------------------------------------------
DEFAULT_CALL_MAX_S = 600


def call_max_s_from_env(env=None) -> float:
    env = os.environ if env is None else env
    raw = env.get("NEXUS_CALL_MAX_S")
    if raw is None or str(raw).strip() == "":
        return float(DEFAULT_CALL_MAX_S)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(DEFAULT_CALL_MAX_S)
    return value if value > 0 else float(DEFAULT_CALL_MAX_S)


def watchdog_cap_s(call_max_s, time_left, finish_margin) -> float:
    """Effective per-call watchdog cap in seconds.

    The per-call cap (env NEXUS_CALL_MAX_S, default 600) applies, but the
    watchdog must never outlive the session: when the remaining session time
    is known, the cap is cut to time_left - finish_margin (floored at 30s so
    a nearly-expired session still gets one short chance; the run loop's own
    finish-margin check governs the ending in that regime).
    """
    cap = float(call_max_s)
    if time_left is not None:
        cap = min(cap, max(30.0, float(time_left) - float(finish_margin)))
    return cap


# --- PL-C14 session restart --------------------------------------------------
RESTART_NOTE = (
    "The previous session was discarded after repeated malformed tool "
    "calls. Deliverables already written to the workdir remain. Re-check "
    "what exists, then continue and finish the task."
)
MAX_SESSION_RESTARTS = 2


def build_restart_messages(system_content, instruction):
    """The fresh conversation for a restarted session (PL-C14): the original
    system message, the original user instruction, and the restart note."""
    return [
        {"role": "system", "content": system_content},
        {"role": "user", "content": instruction},
        {"role": "user", "content": RESTART_NOTE},
    ]


# --- PL-C03 dispatch: type-based initial budgets -----------------------------
# Provisional model values (like the governor's $11 / degrade 0.8): judgement
# and rubric tasks get lower budgets, open-ended world tasks higher. Applied
# in nexus_prepare only where the governor leaves the value unset (tokens)
# or as a tightening cap (time).
DISPATCH_BUDGETS = {
    "checks": {"token_budget": 300_000, "time_budget_s": 5400.0},
    "checks-judge": {"token_budget": 200_000, "time_budget_s": 3600.0},
    "rubric": {"token_budget": 250_000, "time_budget_s": 4500.0},
    "world": {"token_budget": 600_000, "time_budget_s": 7200.0},
}
