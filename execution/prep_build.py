#!/usr/bin/env python3
"""PL-X04 prep step 2: pre-build task images for one shard (3 parallel slots).

Usage: uv run python prep_build.py <shard> <nshards>
For each task in the shard, calls run.py's task_image() (identical tag and
build command to what run.py itself uses) and records per-task build seconds
to /root/ple_jobs/prep/build_shard<k>.jsonl — this replaces the redesign's
model build-time distribution with measured values.
"""
import importlib.util
import json
import pathlib
import subprocess
import sys
import time

REV = "cff3e546812e6528c2671ee3a513136254361d78"


def load_run():
    spec = importlib.util.spec_from_file_location("ple_run", "/root/ple/eval/run.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ple_run"] = mod
    spec.loader.exec_module(mod)
    return mod


def image_size(tag):
    r = subprocess.run(["docker", "image", "inspect", tag, "--format", "{{.Size}}"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None
    return int(r.stdout.strip())


def main():
    shard, nsh = int(sys.argv[1]), int(sys.argv[2])
    run = load_run()
    vault = json.loads(pathlib.Path("/root/ple_jobs/prep/vault_manifest.json").read_text())
    ids = sorted(vault["tasks"].keys())
    mine = [t for i, t in enumerate(ids) if i % nsh == shard]
    out = pathlib.Path(f"/root/ple_jobs/prep/build_shard{shard}.jsonl")
    done = set()
    if out.exists():
        for line in out.read_text().splitlines():
            if line.strip():
                done.add(json.loads(line)["task"])
    with out.open("a") as fh:
        for t in mine:
            if t in done:
                print(f"[{t}] already recorded, skip", flush=True)
                continue
            path = pathlib.Path(vault["tasks"][t]["path"])
            expected = (f"plebench-task-{t}:"
                        f"{run.tree_sha256(path / 'environment')[:20]}")
            existed = subprocess.run(["docker", "image", "inspect", expected],
                                     capture_output=True).returncode == 0
            t0 = time.time()
            status, tag, err = "ok", None, None
            try:
                tag = run.task_image(path)
            except Exception as exc:  # ImageNotBuilt or docker failure
                status, err = "failed", str(exc)[-500:]
            sec = round(time.time() - t0, 1)
            rec = {"task": t, "tag": tag, "build_sec": sec, "status": status,
                   "preexisting": existed, "size_bytes": image_size(tag) if tag else None,
                   "error": err}
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
            print(f"[{t}] {status} {sec}s tag={tag}", flush=True)
    print(f"shard {shard} complete")


if __name__ == "__main__":
    main()
