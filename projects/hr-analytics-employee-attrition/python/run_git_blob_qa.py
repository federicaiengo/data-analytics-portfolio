#!/usr/bin/env python3
"""Run the historical HR gate on exact Git object bytes in a private temp tree.

Avoid Windows working-tree text conversions entirely. No changes to Git config,
tracked sources, original XLSX, or historical regression assertions.
"""
import hashlib
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

PREFIX = "projects/hr-analytics-employee-attrition/"
INPUTS = {
    "data/raw/WA_Fn-UseC_-HR-Employee-Attrition.csv": "b8531237e39eccb4f3c87ee840c3dfbb6cdbce3b",
    "data/clean/employee_attrition_clean.csv": "3a499d85fcfdd6dd85f50cb2661c988bacf5c848",
    "excel/hr_dashboard_group_metrics.csv": "9df294be1e774dddfea8fbf530bde855ebc5f6e3",
    "excel/HR_Attrition_Evidence_Dashboard.xlsx": "2db1b794d86792fb2b12bac1d72b394eb6807d7b",
}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def blob_sha(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


def stage(repo, head, target):
    entries = git(repo, "ls-tree", "-r", "-z", head, "--", PREFIX).split(b"\0")
    selected = {}
    for entry in entries:
        if not entry:
            continue
        metadata, name = entry.split(b"\t", 1)
        mode, kind, oid = metadata.decode("ascii").split()
        full = name.decode("utf-8")
        if not full.startswith(PREFIX):
            raise ValueError("Unexpected Git tree prefix")
        rel = full[len(PREFIX):]
        if rel not in INPUTS and not rel.startswith(("python/", "tests/")):
            continue
        parts = PurePosixPath(rel).parts
        if not parts or any(part in (".", "..") or "\\" in part or ":" in part for part in parts):
            raise ValueError("Unsafe staged path")
        if mode not in ("100644", "100755") or kind != "blob":
            raise ValueError("Nonregular tracked QA input: " + rel)
        if rel in selected or (rel in INPUTS and oid != INPUTS[rel]):
            raise ValueError("Duplicate or unexpected pinned input: " + rel)
        data = git(repo, "cat-file", "blob", oid)
        if blob_sha(data) != oid:
            raise ValueError("Git object byte verification failed: " + rel)
        dest = target.joinpath(*parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)
        selected[rel] = oid
    if not set(INPUTS).issubset(selected):
        raise ValueError("Missing canonical input(s)")
    for rel, oid in INPUTS.items():
        data = (target / rel).read_bytes()
        print(f"PASS: exact canonical blob {rel} {oid}, bytes={len(data)}, SHA256={hashlib.sha256(data).hexdigest()}", flush=True)
    print(f"PASS: staged {len(selected)} regular tracked files from {head}", flush=True)
    return selected


def main():
    repo = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
    head = git(repo, "rev-parse", "HEAD").decode("ascii").strip()
    if os.environ.get("GITHUB_SHA") and os.environ["GITHUB_SHA"] != head:
        raise ValueError("Runner commit does not match workflow trigger")
    with tempfile.TemporaryDirectory(prefix="hr-git-objects-") as directory:
        root = Path(directory)
        project = root / "project"
        project.mkdir()
        selected = stage(repo, head, project)
        env = dict(os.environ, PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
        def run(*args):
            subprocess.run([sys.executable, *args], cwd=project, env=env, check=True)
        run("-m", "unittest", "discover", "-s", "tests", "-v")
        run("python/regenerate_pinned_snapshot.py", "--self-test")
        a, b = root / "candidate.xlsx", root / "repeat.xlsx"
        for output in (a, b):
            run("python/regenerate_pinned_snapshot.py", "--output", str(output))
        if a.read_bytes() != b.read_bytes():
            raise ValueError("Repeated candidate bytes differ")
        print("PASS: two independent regenerated XLSX files byte-identical; SHA256", hashlib.sha256(a.read_bytes()).hexdigest(), flush=True)
        for rel, oid in selected.items():
            if blob_sha((project / rel).read_bytes()) != oid:
                raise ValueError("Staged source changed: " + rel)
        print("PASS: every staged canonical source byte unchanged", flush=True)
    subprocess.run(["git", "-C", str(repo), "diff", "--exit-code", "--", PREFIX], check=True)
    print("PASS: original tracked project unchanged; temporary outputs removed", flush=True)
    print("LIMIT: no independent desktop Excel rendering verified", flush=True)


if __name__ == "__main__":
    main()
