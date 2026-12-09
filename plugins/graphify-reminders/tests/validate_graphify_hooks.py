"""Tests for the graphify-reminders hook (graphify_assist.py).

Run from the repository root:  python plugins/graphify-reminders/tests/validate_graphify_hooks.py

Unit tests cover which search patterns count as code identifiers and how a
pattern is read out of a shell command. End-to-end tests run the hook as a
subprocess against a fixture graph folder and a fake graph server.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PLUGIN_ROOT / "hooks" / "graphify_assist.py"
HOOKS = PLUGIN_ROOT / "hooks" / "hooks.json"

spec = importlib.util.spec_from_file_location("graphify_assist", SCRIPT)
assist = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assist)


class Identifier(unittest.TestCase):
    def test_code_names_are_symbols(self):
        for pattern, want in [
            ("IStrategyDisabler", "IStrategyDisabler"),
            (r"\bStrategyDisabler\b", "StrategyDisabler"),
            ("^getAddOn$", "getAddOn"),
            ("vault_path", "vault_path"),
            (r"StrategyDisabler\.DisableAsync", "DisableAsync"),
            ("Matching::RunJob", "RunJob"),
        ]:
            self.assertEqual(assist.identifier(pattern), want, pattern)

    def test_text_and_plain_words_are_not(self):
        for pattern in ["vault", "Server", "ANTHROPIC_BASE_URL", "fooBar|bazQux",
                        "165866", "credential (fill|approve)", "a b", "abc", "x.y",
                        '"timestamp":"[^"]*"', "__init__"]:
            self.assertIsNone(assist.identifier(pattern), pattern)


class ShellPattern(unittest.TestCase):
    def test_reads_the_pattern(self):
        for command, want in [
            ('rg -n "StrategyDisabler" src', "StrategyDisabler"),
            ("grep -rn --include=*.cs fooBar .", "fooBar"),
            ("git grep -n FooBar -- src", "FooBar"),
            ("cat x.log | grep -i fooBar", "fooBar"),
            ("grep -A 3 fooBar file.cs", "fooBar"),
            ("rg -e fooBar src", "fooBar"),
            ("grep -rn 'IStrategyDisabler' /c/Repositories/example-repo | head -20", "IStrategyDisabler"),
        ]:
            self.assertEqual(assist.shell_pattern(command), want, command)

    def test_no_search(self):
        for command in ["echo hello", "ls -la", "graphify query fooBar", "git log --grep=x"]:
            self.assertIsNone(assist.shell_pattern(command), command)


def affected_answer(symbol, *lines):
    """An `affected` reply in the graph server's format."""
    return "\n".join([f"Affected nodes for {symbol}", "Relations: calls, references, implements",
                      "Depth: 1", *lines])


ANSWER = affected_answer("IStrategyDisabler",
                         "- StrategyDisabler [implements] matching/Core/StrategyDisabler.cs:L12")
TWINS = ("Ambiguous: 'IStrategyDisabler' matches 2 nodes in different files.\n"
         "  matching/Core/IStrategyDisabler.cs\n    id: matching_core_istrategydisabler\n"
         "  matching-feature/Core/IStrategyDisabler.cs\n    id: matching_feature_core_istrategydisabler\n"
         "Retry with path::symbol using one of the paths above.")


class FakeServer(BaseHTTPRequestHandler):
    calls: list = []
    reply = ANSWER
    replies: dict = {}

    def do_POST(self):  # noqa: N802 - http.server API
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeServer.calls.append(body["params"])
        text = FakeServer.replies.get(body["params"]["arguments"].get("target"), FakeServer.reply)
        out = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {
            "content": [{"type": "text", "text": text}], "isError": False}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeServer)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/mcp"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="graphify-assist-test-"))
        out = self.root / "graphify-out"
        out.mkdir()
        (out / "graph.json").write_text("{}", encoding="utf-8")
        self.record = out / ".server.json"
        self.record.write_text(json.dumps({"url": self.url, "pid": 1}), encoding="utf-8")
        self.nested = self.root / "repo-feature" / "src"
        self.nested.mkdir(parents=True)
        self.plain = Path(tempfile.mkdtemp(prefix="graphify-assist-plain-"))
        self.session = f"test-{uuid.uuid4().hex}"
        FakeServer.calls = []
        FakeServer.reply = ANSWER
        FakeServer.replies = {}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.plain, ignore_errors=True)

    def run_hook(self, tool, tool_input, cwd=None, session=None, raw=None):
        payload = raw if raw is not None else json.dumps({
            "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
            "cwd": str(cwd or self.nested), "session_id": session or self.session,
        })
        result = subprocess.run([sys.executable, str(SCRIPT)], input=payload, text=True,
                                capture_output=True, timeout=20, cwd=str(cwd or self.nested))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return result.stdout.strip()

    def context(self, output):
        parsed = json.loads(output)
        self.assertEqual(parsed["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        return parsed["hookSpecificOutput"]["additionalContext"]

    def test_symbol_grep_is_answered_from_an_ancestor_graph(self):
        ctx = self.context(self.run_hook("Grep", {"pattern": "IStrategyDisabler"}))
        self.assertIn("`IStrategyDisabler`", ctx)
        self.assertIn("- StrategyDisabler [implements] matching/Core/StrategyDisabler.cs:L12", ctx)
        self.assertEqual(FakeServer.calls, [{"name": "affected",
                                             "arguments": {"target": "IStrategyDisabler", "depth": 1}}])

    def test_shell_grep_is_answered(self):
        ctx = self.context(self.run_hook("Bash", {"command": "rg -n IStrategyDisabler ."}))
        self.assertIn("StrategyDisabler.cs", ctx)

    def test_search_path_outside_cwd_finds_its_graph(self):
        ctx = self.context(self.run_hook("Grep", {"pattern": "IStrategyDisabler",
                                                  "path": str(self.nested)}, cwd=self.plain))
        self.assertIn("StrategyDisabler.cs", ctx)

    def test_once_per_session(self):
        self.assertTrue(self.run_hook("Grep", {"pattern": "IStrategyDisabler"}))
        self.assertEqual(self.run_hook("Grep", {"pattern": "IStrategyDisabler"}), "")
        self.assertTrue(self.run_hook("Grep", {"pattern": "IStrategyDisabler"},
                                      session=self.session + "-other"))

    def test_silent_cases(self):
        self.assertEqual(self.run_hook("Grep", {"pattern": "connection refused"}), "")
        self.assertEqual(self.run_hook("Bash", {"command": "echo IStrategyDisabler"}), "")
        self.assertEqual(self.run_hook("Read", {"file_path": "x.cs"}), "")
        self.assertEqual(self.run_hook("Grep", {"pattern": "IStrategyDisabler"}, cwd=self.plain), "")
        self.assertEqual(FakeServer.calls, [])

    def test_no_live_server_is_silent(self):
        self.record.unlink()
        self.assertEqual(self.run_hook("Grep", {"pattern": "fooBarBaz"}), "")
        self.record.write_text(json.dumps({"url": f"http://127.0.0.1:{free_port()}/mcp"}),
                               encoding="utf-8")
        self.assertEqual(self.run_hook("Grep", {"pattern": "fooBarBaz"}), "")

    def test_graph_miss_is_silent(self):
        for reply in ["No unique node match for fooBarBaz",
                      affected_answer("fooBarBaz", "No affected nodes found.")]:
            FakeServer.reply = reply
            self.assertEqual(self.run_hook("Grep", {"pattern": "fooBarBaz"},
                                           session=f"{self.session}-{len(reply)}"), "")

    def twin_setup(self):
        FakeServer.reply = TWINS
        FakeServer.replies = {
            "matching/Core/IStrategyDisabler.cs::IStrategyDisabler": affected_answer(
                "IStrategyDisabler", "No affected nodes found."),
            # Edges from both checkouts landed on the worktree's copy.
            "matching-feature/Core/IStrategyDisabler.cs::IStrategyDisabler": affected_answer(
                "IStrategyDisabler",
                "- StrategyDisabler [implements] matching-feature/Infra/StrategyDisabler.cs:L18",
                "- StrategyDisabler [implements] matching/Infra/StrategyDisabler.cs:L18",
                "- Startup.Configure() [references] platform/Web/Startup.cs:L40"),
        }
        for checkout in ("matching", "matching-feature", "platform"):
            (self.root / checkout).mkdir(exist_ok=True)

    def test_twin_copies_answer_for_the_callers_checkout(self):
        self.twin_setup()
        ctx = self.context(self.run_hook("Grep", {"pattern": "IStrategyDisabler"},
                                         cwd=self.root / "matching"))
        self.assertIn("the copy in matching/", ctx)
        self.assertIn("matching/Infra/StrategyDisabler.cs:L18", ctx)
        self.assertIn("platform/Web/Startup.cs:L40", ctx)
        self.assertNotIn("matching-feature/Infra", ctx)
        self.assertNotIn("Relations:", ctx)

    def test_twin_copies_default_to_the_canonical_clone(self):
        self.twin_setup()
        ctx = self.context(self.run_hook("Grep", {"pattern": "IStrategyDisabler"},
                                         cwd=self.root / "platform"))
        self.assertIn("the copy in matching/", ctx)
        self.assertNotIn("matching-feature/Infra", ctx)

    def test_names_defined_in_different_files_are_left_alone(self):
        FakeServer.reply = ("Ambiguous: 'Options' matches 2 nodes in different files.\n"
                            "  matching/A/Options.cs\n    id: a\n"
                            "  matching/B/Options.cs\n    id: b\n")
        self.assertEqual(self.run_hook("Grep", {"pattern": "MatchOptions"}), "")

    def test_long_answers_are_trimmed(self):
        FakeServer.reply = affected_answer(
            "IStrategyDisabler", *(f"- Caller{i} [calls] repo/File{i}.cs:L{i}" for i in range(400)))
        ctx = self.context(self.run_hook("Grep", {"pattern": "IStrategyDisabler"}))
        self.assertLess(len(ctx), assist.MAX_CONTEXT + 800)
        self.assertIn("...", ctx)

    def test_bad_input_fails_open(self):
        for raw in ["", "{bad-json", json.dumps({"tool_input": None}), json.dumps([1, 2])]:
            self.assertEqual(self.run_hook("Grep", {}, raw=raw), "")


class HookConfig(unittest.TestCase):
    def test_runs_the_assist_script_for_searches_only(self):
        entries = json.loads(HOOKS.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        self.assertEqual(sorted(e["matcher"] for e in entries), ["Bash", "Grep"])
        for entry in entries:
            for hook in entry["hooks"]:
                self.assertIn("graphify_assist.py", hook["command"])
        bash = next(e for e in entries if e["matcher"] == "Bash")
        # A process launch per shell call is expensive on Windows; only searches start one.
        self.assertEqual(sorted(h.get("if") for h in bash["hooks"]),
                         ["Bash(git grep *)", "Bash(grep *)", "Bash(rg *)"])


if __name__ == "__main__":
    os.environ.pop("GRAPHIFY_ASSIST_TIMEOUT", None)
    unittest.main(verbosity=1)
