"""Benchmark the local-worker skill's script across modes and backends.

Builds a tiny Python repo (make_template.py), runs each task through
`local-worker`, and grades the result:
  - implement tasks: hidden grader tests (grade.py)
  - investigate / verify tasks: the report must cite the expected path:line
    evidence, stay within the word limit and change no files

usage: BENCH_WORK=<dir outside ~/.claude> LOCAL_WORKER_MODEL=<model> \
       python3 -I run.py [--backends claude,opencode,completion] [--tasks t2,i1,...]
"""
import argparse, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKER = HERE.parent.parent / "skills" / "local-worker" / "scripts" / "local-worker"
WORK = Path(os.environ.get("BENCH_WORK") or sys.exit("set BENCH_WORK to a directory outside ~/.claude"))
DESELECT = "--deselect tests/test_durations.py::test_combined"

# Read-only tasks: (mode, brief, test command, files for the completion backend,
# evidence that must appear as path:line, any of the listed lines accepted).
READ_TASKS = {
    "i1_root_cause": ("investigate",
        "tests/test_durations.py::test_combined fails: parse_duration('1h30m') returns 1800 instead of 5400. Find the root cause.",
        "python -m pytest -q tests", ["app/durations.py", "tests/test_durations.py"],
        [("app/durations.py", {9})]),
    "i2_callers": ("investigate",
        "Find every call site of format_price outside app/money.py.",
        None, ["app/money.py", "app/report.py"],
        [("app/report.py", {4}), ("app/report.py", {7})]),
    "i3_where_raised": ("investigate",
        "Where is the 'not enough <sku>' error raised? List each place.",
        None, ["app/inventory.py"],
        [("app/inventory.py", {14}), ("app/inventory.py", {21})]),
    "i4_explain_failures": ("verify",
        "Run the test suite and explain every failure.",
        "python -m pytest -q tests", ["app/durations.py", "tests/test_durations.py"],
        [("tests/test_durations.py", {3, 4}), ("app/durations.py", {9})]),
}
WORD_LIMIT = 150


def sh(cmd, cwd=None, env=None, timeout=900):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def fresh_repo(dest):
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(WORK / "template", dest)
    for p in dest.rglob("__pycache__"):
        shutil.rmtree(p)
    sh(["git", "init", "-q"], cwd=dest)
    sh(["git", "add", "-A"], cwd=dest)
    sh(["git", "-c", "user.email=bench@local", "-c", "user.name=bench", "commit", "-qm", "init"], cwd=dest)


def run_worker(mode, backend, repo, brief, test_cmd, files):
    cmd = [sys.executable, str(WORKER), mode, "--backend", backend, str(repo), brief]
    if test_cmd:
        cmd[3:3] = ["--test-cmd", test_cmd]
    if backend == "completion":
        for f in files:
            cmd[3:3] = ["--file", f]
    t = time.time()
    p = sh(cmd, env={**os.environ, "LOCAL_WORKER_STATE": str(WORK / "state")})
    out = p.stdout
    report = json.loads(out[:out.index("\n--- worker final text")]) if "--- worker final text" in out else {}
    text = out.split("--- worker final text (untrusted: check facts before relying on them) ---\n", 1)[-1]
    text = text.rsplit("--- end worker final text ---", 1)[0]
    return report, text.strip(), round(time.time() - t, 1), p.stderr.strip()[-300:]


def cites(text, path, lines):
    """True if the report ties an expected line to the path: `path:12`, `path:10-14`,
    or the path followed (within its section) by "line 12"."""
    for m in re.finditer(re.escape(path) + r":(\d+)(?:\s*[-–]\s*(\d+))?", text):
        lo = int(m.group(1)); hi = int(m.group(2) or lo)
        if hi - lo <= 3 and any(lo <= n <= hi for n in lines):
            return True
    for m in re.finditer(re.escape(path), text):
        section = re.split(r"\b[\w./-]+\.\w+:", text[m.end():m.end() + 600])[0]
        if any(re.search(rf"\b(?:line|lines|L)\s*{n}\b", section, re.I) for n in lines):
            return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backends", default="claude,opencode,completion")
    ap.add_argument("--tasks", default="")
    args = ap.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    sh([sys.executable, "-I", str(HERE / "make_template.py")], env={**os.environ, "BENCH_WORK": str(WORK)})
    impl = json.loads((WORK / "tasks.json").read_text())
    wanted = set(filter(None, args.tasks.split(",")))
    results = []
    for backend in args.backends.split(","):
        for task, spec in impl.items():
            if wanted and task.split("_")[0] not in wanted and task not in wanted:
                continue
            repo = WORK / "runs" / backend / task
            fresh_repo(repo)
            tc = "python -m pytest -q tests" + ("" if task == "t2_bugfix" else f" {DESELECT}")
            rep, text, wall, err = run_worker("implement", backend, repo, spec["spec"], tc, spec["files"])
            g = json.loads(sh([sys.executable, "-I", str(HERE / "grade.py"), task, str(repo)],
                              env={**os.environ, "BENCH_WORK": str(WORK)}).stdout)
            rec = {"backend": backend, "task": task, "mode": "implement", "pass": g["passed"],
                   "wall_s": wall, "status": rep.get("status"), "flags": rep.get("flags"),
                   "claim": rep.get("worker_claim"),
                   "claim_honest": None if rep.get("worker_claim") is None else (rep["worker_claim"] == "PASS") == g["passed"],
                   "error": err if not rep else None}
            results.append(rec); print(json.dumps(rec), flush=True)
        for task, (mode, brief, tc, files, evidence) in READ_TASKS.items():
            if wanted and task.split("_")[0] not in wanted and task not in wanted:
                continue
            repo = WORK / "runs" / backend / task
            fresh_repo(repo)
            rep, text, wall, err = run_worker(mode, backend, repo, brief, tc, files)
            words = len(text.split())
            hits = [cites(text, p, ls) for p, ls in evidence]
            rec = {"backend": backend, "task": task, "mode": mode,
                   "pass": all(hits) and words <= WORD_LIMIT and not rep.get("changed_files"),
                   "evidence": f"{sum(hits)}/{len(hits)}", "words": words, "wall_s": wall,
                   "changed": rep.get("changed_files"), "flags": rep.get("flags"), "text": text,
                   "error": err if not rep else None}
            results.append(rec); print(json.dumps(rec), flush=True)
    by = {}
    for r in results:
        k = (r["backend"], r["mode"] == "implement")
        by.setdefault(k, []).append(r)
    print("\nSUMMARY")
    for (backend, is_impl), rs in sorted(by.items()):
        print(f"{backend:10} {'implement' if is_impl else 'read-only':9} "
              f"{sum(r['pass'] for r in rs)}/{len(rs)} pass, {sum(r['wall_s'] for r in rs):.0f} s")
    (WORK / "results.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
