"""Tests for scripts/ledger_registry.py: loading, validation and fragment merging."""
import subprocess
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

K3D = {
    "type": "k3d-cluster",
    "owner": "stack-tools",
    "parts": [{"name": "name", "about": "Cluster name as k3d prints it"}],
    "pool": "local-stack",
    "listing": {"command": ["k3d", "cluster", "list", "-o", "json"], "format": "json-array",
                "parts": {"name": "name"}, "running": "serversRunning", "timeoutSeconds": 20},
}
HOST = {
    "version": 2,
    "root": "~/ledger-under-test",
    "guard": "acme-resources",
    "interactive": False,
    "clients": [{"exe": "Claude.EXE"}, {"exe": "node.exe", "cmdline": "copilot"}],
    "listingTtlSeconds": 30,
    "pools": [{"name": "local-stack", "kind": "instance", "size": 1, "max": 4, "locked": True},
              {"name": "heavy-build", "kind": "slot", "size": 1}],
    "types": [K3D],
    "ignore": [r"^\s*git\s+commit\b"],
    "resources": [{"key": "docker:gateway", "rules": [{"id": "gateway", "all": [r"\bdocker\s+restart\b"]}]}],
}


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="registry-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = self.tmp / "registry.json"

    def write(self, data, path=None):
        (path or self.path).write_text(json.dumps(data), encoding="utf-8")

    def fragment(self, name, data):
        folder = self.tmp / "registry.d"
        folder.mkdir(exist_ok=True)
        self.write(data, folder / name)

    def invalid(self, data):
        self.write(data)
        with self.assertRaises(ledger_registry.RegistryError) as raised:
            ledger_registry.load(self.path)
        return str(raised.exception)

    # Shape ---------------------------------------------------------------

    def test_normalised_shape(self):
        self.write(HOST)
        registry = ledger_registry.load(self.path)
        self.assertEqual(registry["root"], os.path.expanduser("~/ledger-under-test"))
        self.assertEqual(registry["guard"], "acme-resources")
        self.assertIs(registry["interactive"], False)
        self.assertEqual(registry["clients"], [{"exe": "claude.exe", "cmdline": None},
                                               {"exe": "node.exe", "cmdline": "copilot"}])
        self.assertEqual(registry["listingTtlSeconds"], 30)
        self.assertEqual(registry["pools"]["local-stack"],
                         {"kind": "instance", "size": 1, "max": 4, "locked": True, "source": "host"})
        self.assertIsNone(registry["pools"]["heavy-build"]["max"])
        definition = registry["types"]["k3d-cluster"]
        self.assertEqual(definition["parts"], [{"name": "name", "kind": "text", "about": "Cluster name as k3d prints it"}])
        self.assertEqual(definition["pool"], "local-stack")
        self.assertEqual(definition["listing"]["timeoutSeconds"], 20)
        self.assertEqual(registry["ignore"], [r"^\s*git\s+commit\b"])
        self.assertEqual(registry["resources"][0]["key"], "docker:gateway")
        self.assertEqual(registry["errors"], [])

    def test_missing_file_is_an_empty_registry(self):
        registry = ledger_registry.load(self.tmp / "absent.json")
        self.assertEqual((registry["resources"], registry["types"], registry["pools"], registry["errors"]),
                         ([], {}, {}, []))
        self.assertTrue(registry["interactive"])
        self.assertEqual(registry["listingTtlSeconds"], 60)

    # Validation ----------------------------------------------------------

    def test_v1_still_loads(self):
        self.write({"version": 1, "resources": [{"key": "docker:gateway",
                                                  "rules": [{"id": "g", "all": [r"\bx\b"]}]}]})
        registry = ledger_registry.load(self.path)
        self.assertEqual((registry["types"], registry["pools"]), ({}, {}))
        self.assertEqual(registry["resources"][0]["rules"][0]["id"], "g")

    def test_v1_turn_rules_are_refused_with_the_migration(self):
        for turn in ({"id": "t", "mode": "holder", "all": ["x"]}, {"id": "t", "mode": "route", "all": ["x"]},
                     {"id": "t", "target": "app", "all": ["x"]},
                     {"id": "t", "registered": {"any_target": True}, "all": ["x"]}):
            message = self.invalid({"version": 1, "resources": [{"key": "stack:app", "rules": [turn]}]})
            self.assertIn("Turn rules", message)
            self.assertIn("references/registry.md", message)
        message = self.invalid({"version": 1, "resources": [{"key": "stack:app", "mode": "turn", "target": "app",
                                                              "rules": []}]})
        self.assertIn("Turn rules", message)

    def test_v2_keys_need_version_2(self):
        self.assertIn("unknown key 'types'", self.invalid({"version": 1, "types": [], "resources": []}))

    def test_unknown_keys_and_versions(self):
        self.assertIn("unknown key 'registerd'", self.invalid(
            {"version": 2, "resources": [{"key": "a:b", "rules": [{"id": "x", "registerd": {}}]}]}))
        self.assertIn("version 9 is not supported", self.invalid({"version": 9, "resources": []}))

    def test_type_validation(self):
        broken = dict(HOST, types=[dict(K3D, pool="nowhere")])
        self.assertIn("unknown pool 'nowhere'", self.invalid(broken))
        listing = dict(K3D["listing"], parts={"nope": "name"})
        message = self.invalid(dict(HOST, types=[dict(K3D, listing=listing)]))
        self.assertIn("undeclared part(s) nope", message)
        self.assertIn("does not map part(s) name", message)
        self.assertIn("listing format", self.invalid(dict(HOST, types=[dict(K3D, listing=dict(K3D["listing"],
                                                                                              format="xml"))])))
        for seconds in (0, 61, "5"):
            self.assertIn("timeoutSeconds", self.invalid(dict(HOST, types=[dict(K3D, listing=dict(
                K3D["listing"], timeoutSeconds=seconds))])))
        self.assertIn("command must be a non-empty list of strings", self.invalid(dict(HOST, types=[dict(
            K3D, listing=dict(K3D["listing"], command=["k3d", 5]))])))
        parts = [{"name": "a"}, {"name": "a"}]
        self.assertIn("duplicate part name", self.invalid(dict(HOST, types=[dict(K3D, parts=parts, listing=None)])))
        self.assertIn("kind must be text or path", self.invalid(dict(HOST, types=[dict(
            K3D, parts=[{"name": "a", "kind": "number"}], listing=None)])))
        self.assertIn("duplicate type", self.invalid(dict(HOST, types=[K3D, K3D])))

    def test_lines_listing_needs_a_single_part(self):
        two = [{"name": "a"}, {"name": "b"}]
        lines = {"command": ["x"], "format": "lines"}
        self.assertIn("exactly one part", self.invalid(dict(HOST, types=[dict(K3D, parts=two, listing=lines)])))
        self.write(dict(HOST, types=[dict(K3D, listing=lines)]))
        self.assertEqual(ledger_registry.load(self.path)["types"]["k3d-cluster"]["listing"]["format"], "lines")

    def test_pool_validation(self):
        self.assertIn("kind must be instance or slot", self.invalid(dict(HOST, pools=[{"name": "p", "kind": "bytes"}])))
        self.assertIn("size must be a positive integer", self.invalid(dict(HOST, pools=[{"name": "p", "size": 0}])))
        self.assertIn("max must be an integer of at least size", self.invalid(
            dict(HOST, pools=[{"name": "p", "size": 3, "max": 2}])))
        self.assertIn("unknown key 'quota'", self.invalid(dict(HOST, pools=[{"name": "p", "quota": 1}])))

    def test_instance_condition_is_checked_against_the_type(self):
        def rule(**instance):
            return dict(HOST, resources=[{"key": "k3d-cluster:", "rules": [
                {"id": "r", "all": ["x"], "instance": dict({"type": "k3d-cluster", "default": {"name": "d"}},
                                                           **instance)}]}])
        self.write(rule())
        self.assertEqual(ledger_registry.load(self.path)["errors"], [])
        self.assertIn("unknown type 'ghost'", self.invalid(rule(type="ghost")))
        self.assertIn("undeclared part 'cluster'", self.invalid(rule(default={"cluster": "d"})))
        self.assertIn("capture names undeclared part", self.invalid(rule(capture=r"(?P<cluster>\S+)")))
        self.assertIn("otherwise must be one of", self.invalid(rule(otherwise="maybe")))
        self.assertIn("unknown key 'startd'", self.invalid(rule(startd=True)))
        self.assertIn("value_flags must be", self.invalid(rule(value_flags=["x"])))
        self.assertIn("attached_values must be", self.invalid(rule(attached_values=1)))
        broken = rule()
        broken["resources"][0]["rules"][0]["mode"] = "ask"
        self.assertIn("needs mode claim or use", self.invalid(broken))

    def test_backtracking_pattern_is_rejected(self):
        message = self.invalid(dict(HOST, resources=[{"key": "a:b", "rules": [
            {"id": "r", "all": [r"^(\s*\S*)*$Z"]}]}]))
        self.assertIn("backtracks exponentially", message)

    # Pattern probe -------------------------------------------------------

    def probe(self, run):
        cache = self.tmp / "probe"
        with mock.patch.dict(os.environ, {"RESOURCE_GUARD_CACHE": str(cache)}), \
                mock.patch.object(ledger_registry, "signal", object()), \
                mock.patch.object(ledger_registry.subprocess, "run", side_effect=run):
            bad = ledger_registry.backtracking(["abc"])
        return bad, list(cache.glob("*")) if cache.exists() else []

    def test_a_probe_that_cannot_run_rejects_and_caches_nothing(self):
        for failure in (OSError("no spawn"), subprocess.TimeoutExpired("python", 3)):
            self.assertEqual(self.probe(failure), (set(), []), failure)

    def test_a_hung_pattern_is_rejected_but_not_cached(self):
        hang = subprocess.TimeoutExpired("python", 3, output="ready\n")
        self.assertEqual(self.probe(hang), ({"abc"}, []))

    # Fragments -----------------------------------------------------------

    def test_fragment_carries_types_pools_resources_and_ignore(self):
        self.write({"version": 2, "resources": []})
        self.fragment("broker.json", {"version": 2,
                                      "pools": [{"name": "brokers", "kind": "instance", "size": 2}],
                                      "types": [{"type": "message-broker", "parts": [{"name": "name"}],
                                                 "pool": "brokers"}],
                                      "ignore": [r"^\s*cat\b"],
                                      "resources": [{"key": "message-broker:", "rules": [
                                          {"id": "stop", "all": ["x"], "instance": {
                                              "type": "message-broker", "default": {"name": "main"}}}]}]})
        registry = ledger_registry.load(self.path)
        self.assertEqual(registry["errors"], [])
        self.assertEqual(registry["types"]["message-broker"]["source"], "broker.json")
        self.assertEqual(registry["pools"]["brokers"]["size"], 2)
        rule = registry["resources"][0]["rules"][0]
        self.assertEqual(rule["id"], "broker/stop", "the prefix is the file stem")
        self.assertIn(r"^\s*cat\b", rule["none"], "a fragment's ignore applies to its own rules")
        self.assertEqual(registry["ignore"], [], "and never to the host's")

    def test_identical_duplicate_type_dedupes_and_a_different_one_is_skipped(self):
        self.write(dict(HOST, resources=[]))
        self.fragment("same.json", {"types": [K3D]})
        self.fragment("diff.json", {
            "types": [dict(K3D, parts=[{"name": "cluster"}], listing=None),
                      {"type": "extra", "parts": [{"name": "name"}]}],
            "resources": [{"key": "extra:", "rules": [{"id": "r", "all": ["x"]}]}]})
        registry = ledger_registry.load(self.path)
        self.assertEqual([p["name"] for p in registry["types"]["k3d-cluster"]["parts"]], ["name"])
        self.assertEqual(registry["types"]["k3d-cluster"]["source"], "host")
        self.assertIn("extra", registry["types"], "the rest of the fragment still loads")
        self.assertEqual(registry["resources"][0]["rules"][0]["id"], "diff/r")
        self.assertEqual(len(registry["errors"]), 1)
        self.assertIn("type k3d-cluster differs", registry["errors"][0])

    def test_host_pool_settings_win(self):
        self.write(HOST)
        self.fragment("big.json", {"pools": [{"name": "local-stack", "kind": "instance", "size": 9, "max": 9}]})
        registry = ledger_registry.load(self.path)
        self.assertEqual((registry["pools"]["local-stack"]["size"], registry["pools"]["local-stack"]["source"]),
                         (1, "host"))
        self.assertEqual(registry["errors"], [])

    def test_fragment_type_with_unknown_pool_is_skipped(self):
        self.write({"version": 2, "resources": []})
        self.fragment("x.json", {"types": [{"type": "thing", "parts": [{"name": "n"}], "pool": "missing"}]})
        registry = ledger_registry.load(self.path)
        self.assertNotIn("thing", registry["types"])
        self.assertIn("unknown pool", registry["errors"][0])

    def test_broken_fragment_is_skipped_and_the_rest_loads(self):
        self.write(HOST)
        (self.tmp / "registry.d").mkdir()
        (self.tmp / "registry.d" / "broken.json").write_text("{nope")
        self.fragment("bad-type.json", {"types": [{"type": "Bad Name", "parts": [{"name": "n"}]}]})
        self.fragment("good.json", {"resources": [{"key": "a:b", "rules": [{"id": "r", "all": ["x"]}]}]})
        registry = ledger_registry.load(self.path)
        keys = [r["key"] for r in registry["resources"]]
        self.assertEqual(keys, ["docker:gateway", "a:b"])
        self.assertEqual(len(registry["errors"]), 2)

    def test_same_file_stem_collides_and_the_second_is_skipped(self):
        self.write({"version": 2, "resources": []})
        for folder in ("one", "two"):
            (self.tmp / folder).mkdir()
            self.write({"resources": [{"key": f"a:{folder}", "rules": [{"id": "r", "all": ["x"]}]}]},
                       self.tmp / folder / "registry.json")
        self.write({"version": 2, "resources": [], "include": ["one/registry.json", "two/registry.json"]})
        registry = ledger_registry.load(self.path)
        self.assertEqual([r["key"] for r in registry["resources"]], ["a:one"])
        self.assertIn("duplicate", registry["errors"][0])

    def test_include_prefers_the_newest_valid_copy(self):
        cache = self.tmp / "cache"
        for version, body in (("1.0.0", {"resources": [{"key": "p:x", "rules": [{"id": "p-x", "all": ["x"]}]}]}),
                              ("2.0.0", {"resources": [{"key": "p:x", "rules": [{"id": "p-x", "newfield": 1}]}]})):
            (cache / version).mkdir(parents=True)
            self.write(body, cache / version / "registry.json")
        self.write({"version": 2, "include": [str(cache / "*" / "registry.json")], "resources": []})
        registry = ledger_registry.load(self.path)
        self.assertEqual(registry["resources"][0]["rules"][0]["id"], "registry/p-x")
        self.assertEqual(len(registry["errors"]), 1)

    def test_oversized_and_non_regular_fragments_are_skipped(self):
        self.write({"version": 2, "resources": []})
        folder = self.tmp / "registry.d"
        folder.mkdir()
        (folder / "huge.json").write_text(" " * (ledger_registry.FRAGMENT_MAX_BYTES + 1))
        (folder / "list.json").write_text("[1]")
        registry = ledger_registry.load(self.path)
        self.assertEqual(len(registry["errors"]), 2)
        self.assertTrue(any("larger than" in e for e in registry["errors"]))


if __name__ == "__main__":
    unittest.main()
