#!/usr/bin/env python3
"""PL-X02 prep step 1: seal all 29 dev tasks into the run.py cache vault.

Uses eval/run.py's own resolve_tasks with the pinned revision
(cff3e546812e6528c2671ee3a513136254361d78, per 진행장부 §4-7 manifest).
Token comes from ~/ple/local_local.env values; never printed or recorded.
Run from ~/ple with: uv run python /root/ple_jobs/prep/prep_tasks.py
"""
import importlib.util
import json
import pathlib
import sys
import time

IDS = [
    "backfeed-energization-reply", "cooling-water-flush-plan",
    "data-center-site-model", "data-hall-device-takeoff",
    "data-hall-mep-routing", "data-hall-mep-routing-offset",
    "division-26-specifications", "emergency-spillway-check",
    "engineers-estimate-check", "eor-review-corrections",
    "fill-compaction-acceptance", "fire-solve-convergence",
    "fire-test-validation-memo", "footing-settlement-verification",
    "foundation-strategy", "frame-extension-method",
    "heat-rejection-life-cycle-cost", "landscape-sheet-revision",
    "les-mesh-resolution", "lv-cable-sizing", "mv-conveyance-study",
    "permission-to-operate-memo", "pre-application-capacity-response",
    "roof-deck-design", "seismic-diaphragm-shear",
    "shoring-design-verification", "solar-supplemental-review",
    "solar-witness-test-package", "wind-diaphragm-shear",
]
REPO = "google/physical-engineerings-last-exam"
REV = "cff3e546812e6528c2671ee3a513136254361d78"
OUT = pathlib.Path("/root/ple_jobs/prep/vault_manifest.json")


def load_run():
    spec = importlib.util.spec_from_file_location("ple_run", "/root/ple/eval/run.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ple_run"] = mod
    spec.loader.exec_module(mod)
    return mod


def env_values():
    values = {}
    for line in pathlib.Path("/root/ple/local_local.env").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip()
    return values


def main():
    run = load_run()
    t0 = time.time()
    found = run.resolve_tasks(IDS, None, env_values(), pin=(REPO, REV))
    rec = {"repo": REPO, "revision": REV, "download_sec": round(time.time() - t0, 1),
           "tasks": {}}
    bad = []
    for t in IDS:
        p = found[t]
        ok = (p / "task.toml").is_file() and (p / "environment" / "Dockerfile").is_file()
        nfiles = sum(1 for _ in p.rglob("*") if _.is_file())
        rec["tasks"][t] = {"path": str(p), "task_toml": (p / "task.toml").is_file(),
                           "env_dockerfile": (p / "environment" / "Dockerfile").is_file(),
                           "files": nfiles}
        if not ok:
            bad.append(t)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rec, indent=1))
    print(f"resolved {len(found)} tasks in {rec['download_sec']}s; bad={bad}")
    print(f"vault manifest -> {OUT}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
