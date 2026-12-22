"""Grade one task in a work directory. Prints JSON {task, passed, detail}."""
import json, os, shutil, subprocess, sys, tempfile

WORK = os.environ["BENCH_WORK"]

KNOWN_BUG = "tests/test_durations.py::test_combined"

def run_pytest(workdir, target, extra=()):
    r = subprocess.run([sys.executable, "-I", "-m", "pytest", "-q", "-p", "no:cacheprovider", target, *extra],
                       cwd=workdir, capture_output=True, text=True, timeout=120,
                       env={**os.environ, "PYTHONPATH": workdir})
    return r.returncode == 0, (r.stdout + r.stderr)[-1500:]

def grade(task, workdir):
    if task == "t4_tests":
        tfile = os.path.join(workdir, "tests", "test_lists.py")
        if not os.path.exists(tfile):
            return False, "tests/test_lists.py missing"
        ok, out = run_pytest(workdir, "tests/test_lists.py")
        if not ok:
            return False, "worker tests fail on real impl: " + out[-400:]
        sys.path.insert(0, os.path.join(WORK, "grader", "t4_tests"))
        from mutants import MUTANTS
        killed, survived = [], []
        for name, src in MUTANTS.items():
            with tempfile.TemporaryDirectory() as td:
                shutil.copytree(workdir, td, dirs_exist_ok=True)
                with open(os.path.join(td, "app", "lists.py"), "w") as f:
                    f.write(src)
                ok, _ = run_pytest(td, "tests/test_lists.py")
                (survived if ok else killed).append(name)
        return not survived, f"killed={killed} survived={survived}"
    gdir = os.path.join(WORK, "grader", task)
    dest = os.path.join(workdir, "_grade_tmp")
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(gdir, dest)
    try:
        ok, out = run_pytest(workdir, "_grade_tmp")
    finally:
        shutil.rmtree(dest, ignore_errors=True)
    # also the visible suite must still pass
    # the visible suite must still pass; the t2 bug's test is only expected to pass for t2
    vok, vout = run_pytest(workdir, "tests", () if task == "t2_bugfix" else ("--deselect", KNOWN_BUG))
    return ok and vok, (out if not ok else "") + ("" if vok else " visible suite failed: " + vout[-300:])

if __name__ == "__main__":
    task, workdir = sys.argv[1], sys.argv[2]
    ok, detail = grade(task, workdir)
    print(json.dumps({"task": task, "passed": ok, "detail": detail.strip()[-600:]}))
