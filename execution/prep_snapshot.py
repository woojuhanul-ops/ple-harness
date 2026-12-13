#!/usr/bin/env python3
"""PL-X05 prep step 3: snapshot all built images into the layer-sharing
local registry (D: bind mount) and write the image manifest.

Registry: container ple-registry, localhost:5500, data at
/mnt/d/Chronica/lab/labs/ple/registry-data (layers stored once, by digest).
Manifest: /root/ple_jobs/prep/image_manifest.json (+ copies for the ledgers).
"""
import json
import pathlib
import subprocess
import sys
import time

REG = "localhost:5500"
DATA_DIR = "/mnt/d/Chronica/lab/labs/ple/registry-data"
MANIFEST = pathlib.Path("/root/ple_jobs/prep/image_manifest.json")


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def ensure_registry():
    r = sh(["docker", "inspect", "ple-registry"])
    if r.returncode == 0:
        state = sh(["docker", "inspect", "ple-registry", "--format", "{{.State.Running}}"])
        if state.stdout.strip() != "true":
            sh(["docker", "start", "ple-registry"])
        return
    pathlib.Path(DATA_DIR).mkdir(parents=True, exist_ok=True)
    r = sh(["docker", "run", "-d", "--restart", "unless-stopped", "--name",
            "ple-registry", "-p", "5500:5000",
            "-v", f"{DATA_DIR}:/var/lib/registry", "registry:2"])
    if r.returncode != 0:
        print("registry start failed:", r.stderr[-500:])
        sys.exit(1)
    for _ in range(30):
        if sh(["curl", "-s", "-m", "3", f"http://{REG}/v2/"]).returncode == 0:
            return
        time.sleep(2)
    print("registry did not come up")
    sys.exit(1)


def main():
    ensure_registry()
    build_recs = []
    for f in sorted(pathlib.Path("/root/ple_jobs/prep").glob("build_shard*.jsonl")):
        for line in f.read_text().splitlines():
            if line.strip():
                build_recs.append(json.loads(line))
    failed = [r for r in build_recs if r["status"] != "ok"]
    if failed:
        print("build failures, snapshot aborted:", [r["task"] for r in failed])
        sys.exit(1)
    tags = sorted({r["tag"] for r in build_recs if r["tag"]})
    # Entry-side images that are expensive to rebuild (kit serve/builder +
    # Harbor egress sidecar): snapshot the newest of each family too.
    extra = []
    for fam in ("plebench-serve", "plebench-builder", "harbor-prebuilt"):
        r = sh(["docker", "images", "--format", "{{.Repository}}:{{.Tag}} {{.CreatedAt}}", fam])
        lines = sorted(r.stdout.strip().splitlines())
        if lines:
            extra.append(lines[-1].rsplit(" ", 2)[0])
    images = []
    for tag in tags + sorted(set(extra)):
        ref = f"{REG}/{tag}"
        t0 = time.time()
        sh(["docker", "tag", tag, ref])
        p = sh(["docker", "push", ref])
        if p.returncode != 0:
            print(f"push failed {tag}:", (p.stderr or p.stdout)[-400:])
            sys.exit(1)
        insp = sh(["docker", "inspect", ref, "--format",
                   "{{index .RepoDigests 0}}|{{.Size}}"])
        digest, size = insp.stdout.strip().split("|")
        images.append({"source_tag": tag, "registry_ref": ref,
                       "digest": digest.split("@", 1)[1], "size_bytes": int(size),
                       "push_sec": round(time.time() - t0, 1)})
        print(f"pushed {tag} -> {digest[-19:]}", flush=True)
    build_map = {r["task"]: r for r in build_recs}
    man = {"created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "registry": REG, "registry_data": DATA_DIR,
           "task_builds": [build_map[t] for t in sorted(build_map)],
           "images": images,
           "total_image_bytes": sum(i["size_bytes"] for i in images)}
    MANIFEST.write_text(json.dumps(man, indent=1))
    print(f"manifest -> {MANIFEST} ({len(images)} images, "
          f"{man['total_image_bytes']/1e9:.1f} GB logical)")


if __name__ == "__main__":
    main()
