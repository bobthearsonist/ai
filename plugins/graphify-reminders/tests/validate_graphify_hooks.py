import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
HOOKS = PLUGIN_ROOT / "hooks" / "hooks.json"
SCRIPT = PLUGIN_ROOT / "hooks" / "graphify-reminder.sh"
BASH = shutil.which("bash")
if BASH is None:
    raise SystemExit("Bash is required to validate the graphify hooks.")

CASES = [
    ("search-hit", "Bash", {"command": "rg needle source.py"}, True, True),
    ("search-miss", "Bash", {"command": "echo hello"}, True, False),
    ("search-no-graph", "Bash", {"command": "rg needle source.py"}, False, False),
    ("read-hit", "Read|Glob", {"file_path": r"C:\repo\source.py"}, True, True),
    ("glob-hit", "Read|Glob", {"pattern": "**/*.ts"}, True, True),
    ("read-graph", "Read|Glob", {"file_path": "graphify-out/report.md"}, True, False),
    ("read-image", "Read|Glob", {"file_path": "logo.png"}, True, False),
    ("read-no-graph", "Read|Glob", {"file_path": "source.py"}, False, False),
    ("unicode-path", "Read|Glob", {"file_path": "src/caf\u00e9.py"}, True, True),
    ("ancestor-search-hit", "Bash", {"command": "grep needle source.py"}, "ancestor", True),
    ("ancestor-read-hit", "Read|Glob", {"file_path": "nested/source.py"}, "ancestor", True),
]
SEARCH_CONTEXT = 'MANDATORY: graphify-out/graph.json exists. You MUST run `graphify query "<question>"` before grepping raw files. Only grep after graphify has oriented you, or to modify/debug specific lines.'
READ_CONTEXT = 'MANDATORY: graphify-out/graph.json exists. You MUST run graphify before reading source files. Use: `graphify query "<question>"` (scoped subgraph), `graphify explain "<concept>"`, or `graphify path "<A>" "<B>"`. Only read raw files after graphify has oriented you, or to modify/debug specific lines. This rule applies to subagents too \u2014 include it in every subagent prompt involving code exploration.'
EXPECTED_COMMANDS = {
    "Bash": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/graphify-reminder.sh" search',
    "Read|Glob": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/graphify-reminder.sh" read',
}


def run(command, cwd, payload, env):
    return subprocess.run(
        [BASH, "-c", command],
        cwd=cwd,
        input=payload if isinstance(payload, str) else json.dumps(payload),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=15,
        env=env,
    )


hook_document = json.loads(HOOKS.read_text(encoding="utf-8"))
hooks = {
    entry["matcher"]: entry["hooks"][0]
    for entry in hook_document["hooks"]["PreToolUse"]
}

failures = []
checks = 0
fixture_root = Path(__file__).resolve().parent / ".graphify-hook-fixtures"
shutil.rmtree(fixture_root, ignore_errors=True)
try:
    graph_root = fixture_root / "with-graph"
    plain_root = fixture_root / "without-graph"
    scan_root = fixture_root / "shared-scan-root"
    nested_worktree = scan_root / "repo-worktree" / "src" / "nested"

    (graph_root / "graphify-out").mkdir(parents=True)
    (graph_root / "graphify-out" / "graph.json").write_text("{}", encoding="utf-8")
    plain_root.mkdir(parents=True)
    (scan_root / "graphify-out").mkdir(parents=True)
    (scan_root / "graphify-out" / "graph.json").write_text("{}", encoding="utf-8")
    nested_worktree.mkdir(parents=True)

    for matcher, expected_command in EXPECTED_COMMANDS.items():
        checks += 1
        hook = hooks.get(matcher)
        if hook is None:
            reason = "missing matcher"
        elif hook.get("command") != expected_command:
            reason = f"unexpected command: {hook.get('command')!r}"
        elif "powershell" in hook or set(hook) - {"type", "command", "timeout"}:
            reason = f"hook must contain one portable command: {hook!r}"
        else:
            reason = None
        if reason:
            failures.append(("schema", matcher, reason))
            print(f"FAIL schema {matcher}: {reason}")
        else:
            print(f"PASS schema {matcher}")

    base_env = os.environ.copy()
    base_env["CLAUDE_PLUGIN_ROOT"] = PLUGIN_ROOT.as_posix()

    for name, matcher, args, graph, expected in CASES:
        checks += 1
        if graph == "ancestor":
            cwd = nested_worktree
            env_root = scan_root
        elif graph:
            cwd = graph_root
            env_root = graph_root
        else:
            cwd = plain_root
            env_root = plain_root
        env = base_env.copy()
        env["GRAPHIFY_REMINDER_SCAN_ROOT"] = env_root.as_posix()
        result = run(
            hooks[matcher]["command"],
            cwd,
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash" if matcher == "Bash" else "Read",
                "tool_input": args,
            },
            env,
        )
        reason = None
        output = result.stdout.strip()
        if result.returncode != 0:
            reason = f"exit {result.returncode}: {result.stderr.strip()[:240]}"
        elif expected:
            try:
                parsed = json.loads(output)
                context = parsed["hookSpecificOutput"]["additionalContext"]
                expected_context = SEARCH_CONTEXT if matcher == "Bash" else READ_CONTEXT
                if context != expected_context or parsed["hookSpecificOutput"]["hookEventName"] != "PreToolUse":
                    reason = f"unexpected context: {context!r}"
            except (ValueError, KeyError) as error:
                reason = f"missing/invalid reminder output: {output!r} ({error})"
        elif output:
            reason = f"unexpected output: {output!r}"
        if reason:
            failures.append(("Bash", name, reason))
            print(f"FAIL {name}: {reason}")
        else:
            print(f"PASS {name}")

    error_env = base_env.copy()
    error_env["GRAPHIFY_REMINDER_SCAN_ROOT"] = graph_root.as_posix()
    for name, command, payload in (
        ("malformed-input", hooks["Bash"]["command"], "{bad-json"),
        ("invalid-mode", hooks["Bash"]["command"].replace(" search", " invalid"), {}),
    ):
        checks += 1
        result = run(command, graph_root, payload, error_env)
        if result.returncode == 0 or not result.stderr.strip() or result.stdout.strip():
            failures.append(("Bash", name, "error must be visible and non-zero"))
            print(f"FAIL {name}: exit={result.returncode}, stderr={result.stderr!r}")
        else:
            print(f"PASS {name}")

    bin_dir = fixture_root / "bin"
    bin_dir.mkdir()
    python_stub = bin_dir / "python"
    python_stub.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    python_stub.chmod(0o755)
    python3_shim = bin_dir / "python3"
    python_path = sys.executable.replace("\\", "/").replace("'", "'\\''")
    python3_shim.write_text(f"#!/bin/bash\nexec '{python_path}' \"$@\"\n", encoding="utf-8")
    python3_shim.chmod(0o755)
    fallback_env = base_env.copy()
    fallback_env["CLAUDE_PLUGIN_ROOT"] = PLUGIN_ROOT.as_posix()
    fallback_env["GRAPHIFY_REMINDER_SCAN_ROOT"] = graph_root.as_posix()
    fallback_env["PATH"] = str(bin_dir) + os.pathsep + str(Path(BASH).parent)
    for name, missing in (("python3-fallback", False), ("missing-python", True)):
        if missing:
            python3_shim.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
        checks += 1
        result = run(
            hooks["Bash"]["command"],
            graph_root,
            {"tool_input": {"command": "grep needle source.py"}},
            fallback_env,
        )
        if missing:
            passed = result.returncode != 0 and "Python 3 interpreter is required" in result.stderr
        else:
            passed = result.returncode == 0 and "before grepping raw files" in result.stdout
        if passed:
            print(f"PASS {name}")
        else:
            failures.append(("Bash", name, result.stderr))
            print(f"FAIL {name}: exit={result.returncode}, stdout={result.stdout!r}, stderr={result.stderr!r}")
finally:
    shutil.rmtree(fixture_root, ignore_errors=True)

print(f"{checks - len(failures)}/{checks} passed")
raise SystemExit(bool(failures))
