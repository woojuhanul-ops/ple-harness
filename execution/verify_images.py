#!/usr/bin/env python3
"""PL-X01/X05 campaign gate: every task image must be present before a run.

For each task: expected tag (run.py's tree_sha256 rule) -> docker inspect.
Missing -> restore from the snapshot registry (pull + retag). Still missing
-> rebuild via run.py task_image (counted separately: a rebuild is a design
failure signal, a restore is the designed recovery path).
Writes /root/ple_jobs/prep/verify_report.json. Exit 1 if any image missing.
"""
import importlib.util
import json
import pathlib
import subprocess
import sys
import time

REG = "localhost:5500"


def load_run():
    spec = importlib.util.spec_from_file_location("ple_run", "/root/ple/eval/run.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ple_run"] = mod
    spec.loader.exec_module(mod)
    return mod


def present(tag):
    return subprocess.run(["docker", "image", "inspect", tag],
                          capture_output=True).returncode == 0


def main():
    run = load_run()
    vault = json.loads(pathlib.Path("/root/ple_jobs/prep/vault_manifest.json").read_text())
    rep = {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "images": {}}
    missing = []
    for t in sorted(vault["tasks"]):
        path = pathlib.Path(vault["tasks"][t]["path"])
        tag = f"plebench-task-{t}:{run.tree_sha256(path / 'environment')[:20]}"
        how = "present"
        if not present(tag):
            ref = f"{REG}/{tag}"
            p = subprocess.run(["docker", "pull", ref], capture_output=True, text=True)
            if p.returncode == 0:
                subprocess.run(["docker", "tag", ref, tag], capture_output=True)
                how = "restored"
            if not present(tag):
                try:
                    run.task_image(path)
                    how = "rebuilt"
                except Exception:
                    how = "missing"
        rep["images"][t] = {"tag": tag, "how": how}
        if how == "missing":
            missing.append(t)
        print(f"{t}: {how}", flush=True)
    counts = {}
    for v in rep["images"].values():
        counts[v["how"]] = counts.get(v["how"], 0) + 1
    rep["counts"] = counts
    pathlib.Path("/root/ple_jobs/prep/verify_report.json").write_text(
        json.dumps(rep, indent=1))
    print("counts:", counts)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
