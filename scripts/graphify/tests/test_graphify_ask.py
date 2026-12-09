"""Tests for graphify-ask, the shell client of the Graphify graph server.

Run:  python scripts/graphify/tests/test_graphify_ask.py

Each test runs the client as a subprocess from a folder below a fixture scan
root whose graphify-out/.server.json points at a fake graph server.
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "graphify-ask.py"

TWINS = ("Ambiguous: '{name}' matches 2 nodes in different files.\n"
         "  app/Core/{name}.cs\n    id: app_core_{low}\n"
         "  app-feature/Core/{name}.cs\n    id: app_feature_core_{low}\n"
         "Retry with path::symbol using one of the paths above.")


def twins(name: str) -> str:
    return TWINS.format(name=name, low=name.lower())


class FakeServer(BaseHTTPRequestHandler):
    calls: list = []
    replies: dict = {}

    def do_POST(self):  # noqa: N802 - http.server API
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        params = body["params"]
        FakeServer.calls.append(params)
        args = params["arguments"]
        if params["name"] == "shortest_path":
            key = (params["name"], f"{args['source']}|{args['target']}")
        else:
            key = (params["name"], args.get("target") or args.get("label"))
        text = FakeServer.replies.get(key, "No unique node match")
        out = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": {
            "content": [{"type": "text", "text": text}], "isError": False}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class GraphifyAsk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeServer)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/mcp"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="graphify-ask-test-"))
        out = self.root / "graphify-out"
        out.mkdir()
        (out / "graph.json").write_text("{}", encoding="utf-8")
        self.record = out / ".server.json"
        self.record.write_text(json.dumps({"url": self.url}), encoding="utf-8")
        for checkout in ("app", "app-feature", "other"):
            (self.root / checkout / "src").mkdir(parents=True)
        FakeServer.calls = []
        FakeServer.replies = {}

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def ask(self, *args, cwd="app/src"):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                                text=True, encoding="utf-8", timeout=30,
                                cwd=str(self.root / cwd))
        return result.returncode, result.stdout, result.stderr

    def test_unambiguous_answers_pass_through(self):
        FakeServer.replies[("get_node", "Thing")] = "Node: Thing\n  Source: app/Core/Thing.cs L3"
        rc, out, _ = self.ask("node", "Thing")
        self.assertEqual(rc, 0)
        self.assertIn("app/Core/Thing.cs", out)
        self.assertEqual(len(FakeServer.calls), 1)

    def test_affected_merges_twins_for_the_callers_checkout(self):
        FakeServer.replies.update({
            ("affected", "IThing"): twins("IThing"),
            ("affected", "app/Core/IThing.cs::IThing"):
                "Affected nodes for IThing\nRelations: calls\nDepth: 1\nNo affected nodes found.",
            ("affected", "app-feature/Core/IThing.cs::IThing"):
                "Affected nodes for IThing\nRelations: calls\nDepth: 1\n"
                "- Thing [implements] app-feature/Infra/Thing.cs:L5\n"
                "- Thing [implements] app/Infra/Thing.cs:L5\n"
                "- Startup.Configure() [references] other/Web/Startup.cs:L9",
        })
        rc, out, _ = self.ask("affected", "IThing")
        self.assertEqual(rc, 0)
        self.assertIn("the copy in app/", out)
        self.assertIn("app/Infra/Thing.cs:L5", out)
        self.assertIn("other/Web/Startup.cs:L9", out)
        self.assertNotIn("app-feature/Infra", out)
        self.assertNotIn("Relations:", out)

    def test_outside_every_copy_the_canonical_clone_wins(self):
        FakeServer.replies.update({
            ("get_node", "IThing"): twins("IThing"),
            ("get_node", "app/Core/IThing.cs::IThing"): "Node: IThing\n  Source: app/Core/IThing.cs L1",
        })
        rc, out, _ = self.ask("node", "IThing", cwd="other/src")
        self.assertIn("Source: app/Core/IThing.cs", out)

    def test_path_qualifies_each_ambiguous_end(self):
        a, b = "app/Core/Alpha.cs::Alpha", "app/Core/Beta.cs::Beta"
        FakeServer.replies.update({
            ("shortest_path", "Alpha|Beta"): twins("Alpha"),
            ("shortest_path", f"{a}|Beta"): twins("Beta"),
            ("shortest_path", f"{a}|{b}"): "Shortest path (1 hops):\n  Alpha --calls--> Beta",
        })
        rc, out, _ = self.ask("path", "Alpha", "Beta")
        self.assertIn("Alpha --calls--> Beta", out)
        self.assertTrue(all(c["arguments"].get("undirected") for c in FakeServer.calls))

    def test_names_in_different_files_stay_ambiguous(self):
        text = ("Ambiguous: 'Options' matches 2 nodes in different files.\n"
                "  app/A/Options.cs\n    id: a\n  app/B/Options.cs\n    id: b\n")
        FakeServer.replies[("get_node", "Options")] = text
        rc, out, _ = self.ask("node", "Options")
        self.assertIn("Ambiguous", out)
        self.assertEqual(len(FakeServer.calls), 1)

    def test_no_server_exits_3(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.record.write_text(json.dumps({"url": f"http://127.0.0.1:{port}/mcp"}),
                               encoding="utf-8")
        rc, _, err = self.ask("stats")
        self.assertEqual(rc, 3)
        self.assertIn("no running graph server", err)
        self.record.unlink()
        self.assertEqual(self.ask("stats")[0], 3)

    def test_usage_errors_exit_2(self):
        self.assertEqual(self.ask("path", "OnlyOne")[0], 2)
        self.assertEqual(self.ask("bogus")[0], 2)


if __name__ == "__main__":
    unittest.main()
