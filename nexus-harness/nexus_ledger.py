"""PL-C12 — unified event ledger (circuit design 2026-12-12).

Every harness organ (dispatch, gates A/B/C/D, rollback, governor-driven
endings, call watchdog, session restart) reports its events to ONE ledger so
a run can be reconstructed after the fact: which gate caught which defect,
how many rollback cycles were spent, why the run ended.

Two sinks, both best-effort (the ledger must never crash the harness):

  * a JSONL file — the path comes from env HARNESS_LEDGER_PATH and defaults
    to /tmp/nexus_cost_ledger.jsonl, the same file the cost governor already
    appends its charge records to (governor records carry their own event
    names: open/charge/close/...; ledger events are the ones listed below);
  * stdout — one line per event in the exact format

        NEXUS_EVENT {json}

    so the trial serve.log files carry the events even when the JSONL file
    is not collected.

Event names and their fields (run-scoped counters live on the Agent and are
summarised in run_end):

  run_start        {task}
  dispatch         {type, field}                       (PL-C03, see D4)
  gate_verdict     {gate: A|B|C|D, pass, failures: [...], skipped?}
  gate_catch       {gate, kind}   — emitted whenever a gate verdict FAILS,
                                    i.e. a defect was intercepted
  rollback         {cycle, gate, diagnosis_excerpt}    (PL-C08)
  rollback_exhausted {}
  session_restart  {n, reason}                         (PL-C14)
  call_watchdog    {action: cut|recall, n}             (PL-C11)
  run_end          {reason, turns, rollback_cycles, restarts, catches_total}

PL-C15 note (learning line): this ledger is the INPUT of the slow learning
line. Range-table (ranges.json) and clause-index updates derived from these
records happen BETWEEN campaigns, never mid-measurement — Law 113 REGR
separates the measurement mode from the learning mode, so nothing in this
module (or its consumers inside a run) may feed ledger data back into the
running task's ranges or index.
"""
from __future__ import annotations

import json
import os
import sys

DEFAULT_LEDGER_PATH = "/tmp/nexus_cost_ledger.jsonl"
STDOUT_PREFIX = "NEXUS_EVENT "


def ledger_path_from_env(env=None):
    env = os.environ if env is None else env
    return env.get("HARNESS_LEDGER_PATH") or DEFAULT_LEDGER_PATH


def format_event_line(record):
    """The exact stdout line for one event record."""
    return STDOUT_PREFIX + json.dumps(record, ensure_ascii=False)


class EventLedger:
    """Append-only event sink. Every method swallows its own errors."""

    def __init__(self, path=None, stream=None):
        self.path = path
        self.stream = stream  # None -> sys.stdout at emit time
        self.counts = {}

    def emit(self, event, **fields):
        """Record one event; returns the record dict (or None on failure)."""
        try:
            record = {"event": event, **fields}
            self.counts[event] = self.counts.get(event, 0) + 1
            if self.path:
                try:
                    os.makedirs(
                        os.path.dirname(os.path.abspath(self.path)),
                        exist_ok=True)
                    with open(self.path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(record, ensure_ascii=False) + "\n")
                except Exception:
                    pass  # file sink is best-effort; stdout still carries it
            try:
                out = self.stream if self.stream is not None else sys.stdout
                print(format_event_line(record), file=out, flush=True)
            except Exception:
                pass
            return record
        except Exception:
            return None
