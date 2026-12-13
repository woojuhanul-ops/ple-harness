"""PL-C16 — boot self-test (redesign 2026-12-13 §3.1).

Runs in Agent boot, right after the governor is created and before any
signal flows: every organ's survival is checked while there is still time
to do something about it. Batch 1 showed why — the cost governor died
silently (a TypeError inside from_env, swallowed by the boot try/except)
and whole runs executed with no governor at all (F-INFRA, device silent
death). The rules, from the redesign's death-judgement discipline:

  1. If the governor is missing, immediately substitute a FALLBACK
     governor built from plain defaults with NO environment parsing —
     pure code, so it effectively cannot fail the same way twice. The
     fallback also forces its ledger to the stdout-only sink: R0 measured
     that a fallback inheriting the configured ledger path dies of the
     very failure it substitutes for. The substitution is recorded:
     `degraded: [governor]` on the `boot_selftest` ledger event.
  2. Only if the fallback ALSO fails does boot abort (exception) — with
     the code itself broken a run cannot complete anyway, and dying at
     second 0 is cheaper and more honest than running blind for 1,425 s.
  3. No device ever runs dead in silence: every failed check lands in
     `dead_devices` on the report (kept on the Agent) and in the
     `boot_selftest` ledger event.

Checks: governor entity, ledger writable (one probe event is written),
gate module loads (gates import), turn cap configured. Endpoint
reachability (C11's share of C16) is NOT checked here — it needs the
runtime's client machinery; see the build notes.
"""
from __future__ import annotations

import os


def _fallback_governor(task_id, model_api, ledger_path):
    """Plain-default CostGovernor — no environment parsing at all.

    The ledger path is forced to None (stdout-only ledger) ON PURPOSE:
    the fallback exists for the case where the configured path is exactly
    what killed the primary governor, so it must never inherit it.
    Measured in inspection round R0 (2026-12-13): the env ledger path
    /root/ple_jobs/... is unwritable inside the task container, and the
    first fallback — which reused that path — died of the same Errno 13,
    aborting every boot. Independence, not convenience, is the point of
    a fallback.
    """
    import nexus_governor
    return nexus_governor.CostGovernor(
        task_id=task_id,
        model_api=model_api or nexus_governor.DEFAULT_MODEL,
        ledger_path=None)


def run_boot_selftest(*, governor, ledger, turn_cap=None, task_id="task",
                      model_api=None, ledger_path=None,
                      governor_factory=None):
    """Check the organs; substitute a fallback governor when needed.

    Returns (governor, report) where report is
    {"task", "checks": {governor, ledger_writable, gates_loaded,
    turn_cap}, "degraded": [...], "dead_devices": [...],
    "governor_source": "env"|"fallback"}.
    Raises RuntimeError only when the governor is missing AND the
    fallback factory also fails.
    """
    degraded = []
    dead = []
    checks = {}

    gov = governor
    source = "env"
    if gov is None:
        factory = governor_factory or _fallback_governor
        try:
            gov = factory(task_id=task_id, model_api=model_api,
                          ledger_path=ledger_path)
        except Exception as exc:
            raise RuntimeError(
                "boot self-test (PL-C16): governor creation failed and "
                f"the fallback governor also failed: {exc}") from exc
        source = "fallback"
        degraded.append("governor")
    checks["governor"] = gov is not None

    # Ledger writable: one probe event must actually land.
    ledger_ok = False
    if ledger is not None:
        try:
            rec = ledger.emit("boot_selftest_probe", task=task_id)
            ledger_ok = rec is not None
            path = getattr(ledger, "path", None)
            if ledger_ok and path:
                ledger_ok = os.path.isfile(path)
        except Exception:
            ledger_ok = False
    checks["ledger_writable"] = ledger_ok
    if not ledger_ok:
        dead.append("ledger")

    # Gate module loads.
    try:
        import gates  # noqa: F401
        gates_ok = True
    except Exception:
        gates_ok = False
    checks["gates_loaded"] = gates_ok
    if not gates_ok:
        dead.append("gates")

    # Turn cap configured (an independent survival item, nexus_config).
    cap_ok = False
    if turn_cap is not None:
        try:
            cap_ok = int(getattr(turn_cap, "max_turns", 0)) > 0
        except (TypeError, ValueError):
            cap_ok = False
    checks["turn_cap"] = cap_ok
    if not cap_ok:
        dead.append("turn_cap")

    report = {"task": task_id, "checks": checks, "degraded": degraded,
              "dead_devices": dead, "governor_source": source}
    if ledger is not None:
        try:
            ledger.emit("boot_selftest", **report)
        except Exception:
            pass  # the report still reaches the caller/Agent
    return gov, report
