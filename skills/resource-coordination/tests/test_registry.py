"""Tests for scripts/ledger_registry.py: the optional host file."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import ledger_registry  # noqa: E402

HOST = {
    "root": "~/ledger-under-test",
    "log": "~/guard-under-test.log",
    "guard": "acme-resources",
    "clients": [{"exe": "Claude.EXE"}, {"exe": "node.exe", "cmdline": "copilot"}],
    "shadow": {"compare": ["python3", "other.py"]},
    "pools": [{"name": "Local-Stack", "size": 1, "max": 4, "locked": True},
              {"name": "heavy-build", "kind": "slot"}],
}


class HostFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="registry-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = self.tmp / "registry.json"

    def load(self, data):
        self.path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return ledger_registry.load(self.path)

    def test_no_file_gives_the_defaults(self):
        self.assertEqual(ledger_registry.load(self.path),
                         {"root": os.path.expanduser("~/.resource-ledger"), "log": None, "guard": None,
                          "clients": [], "pools": {}, "warnings": []})

    def test_every_setting(self):
        host = self.load(HOST)
        self.assertEqual(host["root"], os.path.expanduser("~/ledger-under-test"))
        self.assertEqual((host["log"], host["guard"]), ("~/guard-under-test.log", "acme-resources"))
        self.assertEqual(host["clients"], [{"exe": "claude.exe", "cmdline": None},
                                           {"exe": "node.exe", "cmdline": "copilot"}])
        self.assertEqual(host["pools"], {
            "local-stack": {"kind": "instance", "size": 1, "max": 4, "locked": True},
            "heavy-build": {"kind": "slot", "size": None, "max": None, "locked": False}})
        self.assertEqual(host["shadow"], {"compare": ["python3", "other.py"]})
        self.assertEqual(host["warnings"], [])

    def test_shadow_is_present_only_when_the_file_sets_it(self):
        self.assertNotIn("shadow", self.load({}))
        self.assertIs(self.load({"shadow": False})["shadow"], False)

    def test_a_byte_order_mark_is_accepted(self):
        self.path.write_bytes(b"\xef\xbb\xbf{\"guard\": \"x\"}")
        self.assertEqual(ledger_registry.load(self.path)["guard"], "x")

    def test_other_keys_are_ignored_with_one_warning(self):
        leftover = {"version": 2, "include": ["x/*.json"], "types": [{"type": "a"}], "resources": [{"key": "a:b"}],
                    "ignore": ["("], "listingTtlSeconds": 60, "interactive": False,
                    "pools": [{"name": "local-stack", "kind": "instance", "size": 1, "max": 4}]}
        host = self.load(leftover)
        self.assertEqual(len(host["warnings"]), 1)
        for name in ("include", "types", "resources", "ignore", "listingTtlSeconds", "interactive", "ledger"):
            self.assertIn(name, host["warnings"][0])
        self.assertNotIn("version", host["warnings"][0])
        self.assertEqual(host["pools"]["local-stack"]["max"], 4)
        self.assertEqual(self.load({"version": 2})["warnings"], [])

    def test_bad_values_and_bad_json_are_refused(self):
        for data in ("{", "[]", {"root": 1}, {"log": ""}, {"guard": []}, {"clients": {}}, {"clients": [{}]},
                     {"clients": [{"exe": "a", "cmdline": "("}]}, {"clients": [{"exe": "a", "extra": 1}]},
                     {"pools": [{"size": 1}]}, {"pools": [{"name": "a", "kind": "x"}]},
                     {"pools": [{"name": "a", "size": 0}]}, {"pools": [{"name": "a", "size": True}]},
                     {"pools": [{"name": "a", "size": 2, "max": 1}]}, {"pools": [{"name": "a", "locked": 1}]},
                     {"pools": [{"name": "a"}, {"name": "A"}]}, {"shadow": "yes"},
                     {"shadow": {"compare": "cmd"}}):
            with self.subTest(data=data), self.assertRaises(ledger_registry.RegistryError):
                self.load(data)

    def test_environment_names_the_file(self):
        self.path.write_text(json.dumps({"guard": "x"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"RESOURCE_COORDINATION_REGISTRY": str(self.path)}):
            self.assertEqual(ledger_registry.registry_path(), self.path)
            self.assertEqual(ledger_registry.load()["guard"], "x")


if __name__ == "__main__":
    unittest.main()
