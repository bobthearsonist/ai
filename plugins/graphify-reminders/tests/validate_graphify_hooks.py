import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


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
    ("grep-hit", "Grep", {"pattern": "needle"}, True, True),
    ("grep-path-hit", "Grep", {"pattern": "needle", "path": "src"}, True, True),
    (
        "grep-graph-miss",
        "Grep",
        {"pattern": "needle", "path": "graphify-out", "glob": "*.json"},
        True,
        False,
    ),
    ("read-hit", "Read", {"file_path": r"C:\repo\source.py"}, True, True),
    ("glob-hit", "Glob", {"pattern": "**/*.ts"}, True, True),
    ("glob-brace-js-ts", "Glob", {"pattern": "**/*.{js,ts}"}, True, True),
    ("glob-brace-cs-py", "Glob", {"pattern": "src/*.{cs,py}"}, True, True),
    ("read-graph", "Read", {"file_path": "graphify-out/report.md"}, True, False),
    ("read-image", "Read", {"file_path": "logo.png"}, True, False),
    ("read-no-graph", "Read", {"file_path": "source.py"}, False, False),
    ("unicode-path", "Read", {"file_path": "src/caf\u00e9.py"}, True, True),
    ("ancestor-search-hit", "Bash", {"command": "grep needle source.py"}, "ancestor", True),
    ("ancestor-read-hit", "Read", {"file_path": "nested/source.py"}, "ancestor", True),
]
SEARCH_CONTEXT = 'MANDATORY: graphify-out/graph.json exists. You MUST run `graphify query "<question>"` before grepping raw files. Only grep after graphify has oriented you, or to modify/debug specific lines.'
READ_CONTEXT = 'MANDATORY: graphify-out/graph.json exists. You MUST run graphify before reading source files. Use: `graphify query "<question>"` (scoped subgraph), `graphify explain "<concept>"`, or `graphify path "<A>" "<B>"`. Only read raw files after graphify has oriented you, or to modify/debug specific lines. This rule applies to subagents too \u2014 include it in every subagent prompt involving code exploration.'
EXPECTED_DISPATCH = {
    "Bash": ('bash "${CLAUDE_PLUGIN_ROOT}/hooks/graphify-reminder.sh" search', "search"),
    "Grep": ('bash "${CLAUDE_PLUGIN_ROOT}/hooks/graphify-reminder.sh" search', "search"),
    "Glob": ('bash "${CLAUDE_PLUGIN_ROOT}/hooks/graphify-reminder.sh" read', "read"),
    "Read": ('bash "${CLAUDE_PLUGIN_ROOT}/hooks/graphify-reminder.sh" read', "read"),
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


def portable_bash_command(command):
    bash_path = BASH.replace("\\", "/").replace("'", "'\\''")
    return command.replace("bash ", f"'{bash_path}' ", 1)


hook_document = json.loads(HOOKS.read_text(encoding="utf-8"))
hook_entries = hook_document["hooks"]["PreToolUse"]


def dispatch(tool_name):
    return [
        (entry["matcher"], entry["hooks"][0])
        for entry in hook_entries
        if re.fullmatch(entry["matcher"], tool_name)
    ]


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

    for tool_name, (expected_command, mode) in EXPECTED_DISPATCH.items():
        checks += 1
        matches = dispatch(tool_name)
        if len(matches) != 1:
            reason = f"expected one matcher, found {matches!r}"
        else:
            matcher, hook = matches[0]
            if hook.get("command") != expected_command:
                reason = f"unexpected {matcher} command: {hook.get('command')!r}"
            elif "powershell" in hook or set(hook) - {"type", "command", "timeout"}:
                reason = f"hook must contain one portable command: {hook!r}"
            elif not expected_command.endswith(f" {mode}"):
                reason = f"unexpected mode for {tool_name}: {mode!r}"
            else:
                reason = None
        if reason:
            failures.append(("schema", tool_name, reason))
            print(f"FAIL schema {tool_name}: {reason}")
        else:
            print(f"PASS schema {tool_name}")

    base_env = os.environ.copy()
    base_env["CLAUDE_PLUGIN_ROOT"] = PLUGIN_ROOT.as_posix()

    for name, tool_name, args, graph, expected in CASES:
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
        matches = dispatch(tool_name)
        if len(matches) != 1:
            failures.append((tool_name, name, f"dispatch matched {len(matches)} hooks"))
            print(f"FAIL {name}: dispatch matched {len(matches)} hooks")
            continue
        command = matches[0][1]["command"]
        mode = EXPECTED_DISPATCH[tool_name][1]
        result = run(
            command,
            cwd,
            {
                "hook_event_name": "PreToolUse",
                "tool_name": tool_name,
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
                expected_context = SEARCH_CONTEXT if mode == "search" else READ_CONTEXT
                if context != expected_context or parsed["hookSpecificOutput"]["hookEventName"] != "PreToolUse":
                    reason = f"unexpected context: {context!r}"
            except (ValueError, KeyError) as error:
                reason = f"missing/invalid reminder output: {output!r} ({error})"
        elif output:
            reason = f"unexpected output: {output!r}"
        if reason:
            failures.append((tool_name, name, reason))
            print(f"FAIL {name}: {reason}")
        else:
            print(f"PASS {name}")

    error_env = base_env.copy()
    error_env["GRAPHIFY_REMINDER_SCAN_ROOT"] = graph_root.as_posix()
    search_command = dispatch("Bash")[0][1]["command"]
    for name, command, payload in (
        ("empty-input", search_command, ""),
        ("malformed-input", search_command, "{bad-json"),
        ("null-tool-input", search_command, {"tool_input": None}),
        ("invalid-mode", search_command.replace(" search", " invalid"), {}),
    ):
        checks += 1
        result = run(command, graph_root, payload, error_env)
        if result.returncode != 0 or result.stdout or result.stderr:
            reason = (
                f"exit={result.returncode}, stdout={result.stdout!r}, "
                f"stderr={result.stderr!r}"
            )
            failures.append(("fail-open", name, reason))
            print(f"FAIL {name}: {reason}")
        else:
            print(f"PASS {name}")

    checks += 1
    unbounded_env = base_env.copy()
    unbounded_env.pop("GRAPHIFY_REMINDER_SCAN_ROOT", None)
    started = time.monotonic()
    root_result = run(
        search_command,
        plain_root,
        {"tool_input": {"command": "rg needle source.py"}},
        unbounded_env,
    )
    elapsed = time.monotonic() - started
    script_text = SCRIPT.read_text(encoding="utf-8")
    valid_root_output = not root_result.stdout
    if root_result.stdout:
        try:
            parsed = json.loads(root_result.stdout)
            valid_root_output = (
                parsed["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
                and parsed["hookSpecificOutput"]["additionalContext"] == SEARCH_CONTEXT
            )
        except (ValueError, KeyError):
            valid_root_output = False
    if (
        root_result.returncode != 0
        or root_result.stderr
        or not valid_root_output
        or elapsed >= 2.0
        or "graph=${current%/}/graphify-out/graph.json" not in script_text
        or "$current/graphify-out/graph.json" in script_text
    ):
        reason = (
            f"exit={root_result.returncode}, elapsed={elapsed:.3f}s, "
            f"stdout={root_result.stdout!r}, stderr={root_result.stderr!r}"
        )
        failures.append(("root-termination", "unbounded-root", reason))
        print(f"FAIL unbounded-root: {reason}")
    else:
        print(f"PASS unbounded-root ({elapsed:.3f}s)")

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
    fallback_env["GRAPHIFY_REMINDER_SCAN_ROOT"] = graph_root.as_posix()
    fallback_env["PATH"] = str(bin_dir)
    portable_search_command = portable_bash_command(search_command)

    for name, expected_output, python3_command in (
        ("python3-fallback", True, f"#!/bin/bash\nexec '{python_path}' \"$@\"\n"),
        ("failing-python-aliases", False, "#!/bin/bash\nexit 1\n"),
    ):
        checks += 1
        python3_shim.write_text(python3_command, encoding="utf-8")
        python3_shim.chmod(0o755)
        result = run(
            portable_search_command,
            graph_root,
            {"tool_input": {"command": "grep needle source.py"}},
            fallback_env,
        )
        passed = result.returncode == 0 and result.stderr == ""
        passed = passed and (
            "before grepping raw files" in result.stdout if expected_output else not result.stdout
        )
        if passed:
            print(f"PASS {name}")
        else:
            failures.append(
                (
                    "python",
                    name,
                    f"exit={result.returncode}, stdout={result.stdout!r}, stderr={result.stderr!r}",
                )
            )
            print(
                f"FAIL {name}: exit={result.returncode}, "
                f"stdout={result.stdout!r}, stderr={result.stderr!r}"
            )

    checks += 1
    missing_bin = fixture_root / "missing-bin"
    missing_bin.mkdir()
    missing_env = fallback_env.copy()
    missing_env["PATH"] = str(missing_bin)
    result = run(
        portable_search_command,
        graph_root,
        {"tool_input": {"command": "grep needle source.py"}},
        missing_env,
    )
    if result.returncode != 0 or result.stdout or result.stderr:
        reason = (
            f"exit={result.returncode}, stdout={result.stdout!r}, "
            f"stderr={result.stderr!r}"
        )
        failures.append(("python", "missing-python", reason))
        print(f"FAIL missing-python: {reason}")
    else:
        print("PASS missing-python")
finally:
    shutil.rmtree(fixture_root, ignore_errors=True)

print(f"{checks - len(failures)}/{checks} passed")
raise SystemExit(bool(failures))
