"""Definitions, literal patterns and overlap (scripts/ledger_types.py)."""
import json
import pathlib
import time
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import ledger_types  # noqa: E402
from ledger_types import DefinitionError, Type  # noqa: E402


def kind(*guard, name="k3s", starts=(), **fields):
    return Type({"type": name, "about": "test clusters", "guard": list(guard), "starts": list(starts), **fields})


def keys(definition, command, cwd="/w", powershell=False):
    """The keys the command needs, or None when no pattern matches."""
    found = ledger_types.needs({definition.name: definition}, command, cwd, powershell)
    return [key for need in found for key in need.keys] if found else None


class DefinitionTests(unittest.TestCase):
    def test_a_minimal_definition_gets_one_text_part_and_validates_to_itself(self):
        found = Type({"type": "Broker", "about": "brokers"})
        self.assertEqual(found.data, {"type": "broker", "about": "brokers", "parts": [{"name": "name", "kind": "text"}],
                                      "pool": None, "guard": [], "starts": [], "listing": None})
        full = kind("k3d  cluster stop|delete <name=dev>", pool="Local-Stack", listing="k3d cluster list")
        self.assertEqual(Type(full.data).data, full.data)

    def test_bad_definitions_are_refused_with_the_reason(self):
        base = {"type": "x", "about": "a"}
        for change, reason in (({"type": "a b"}, "type name"), ({"about": " "}, "about"), ({"deny": []}, "unknown"),
                               ({"parts": []}, "parts"), ({"parts": [{"name": "A"}]}, "lower-case"),
                               ({"parts": [{"name": "a"}, {"name": "a"}]}, "twice"),
                               ({"parts": [{"name": "a", "kind": "regex"}]}, "kind"), ({"pool": "a b"}, "pool name"),
                               ({"guard": "docker stop"}, "list"), ({"listing": ["x"]}, "listing"),
                               ({"about": "x" * 5000}, "at most 4096"), ({"about": {1, 2}}, "plain JSON")):
            with self.assertRaisesRegex(DefinitionError, reason, msg=str(change)):
                Type({**base, **change})
        with self.assertRaises(DefinitionError):
            Type([])

    def test_bad_patterns_are_refused_with_the_reason(self):
        for pattern, reason in (("docker", "one more word"), ("", "non-empty"), (r"docker\s+stop x", "literal"),
                                ("docker sto.* x", "literal"), ("docker (stop|rm) x", "literal"),
                                ("docker stop <other>", "undeclared"), ("docker stop <name", "is not <part>"),
                                ("docker a||b", "literal"), ("docker stop|--all", "mixes"), ("a|b stop", "program"),
                                ("sudo docker stop", "runs another"), ("bash x.sh", "runs another"),
                                ("cd <name>", "runs another"), ("python tools/app.py stop", "start with the script")):
            with self.assertRaisesRegex(DefinitionError, reason, msg=pattern):
                kind(pattern)
        with self.assertRaisesRegex(DefinitionError, "without <ns>"):
            kind("kubectl delete <name>", parts=[{"name": "ns"}, {"name": "name"}])

    def test_ssh_patterns_that_could_never_match_are_refused(self):
        for pattern in ("ssh root@nas reboot", "ssh ssh://nas reboot", "ssh -N nas", "ssh -O exit nas", "ssh nas -N",
                        "ssh nas sudo reboot", "ssh nas:22 reboot", "ssh nas ssh box reboot", "ssh nas bash -c", "ssh nas /sbin/reboot", "ssh nas reboot.exe"):
            with self.subTest(pattern), self.assertRaises(ledger_types.DefinitionError):
                ledger_types.Type({"type": "nas", "about": "x", "guard": [pattern]})
        nas = ledger_types.Type({"type": "nas", "about": "x", "guard": ["ssh nas reboot|halt", "ssh <_> uci commit"]})
        for text in ("ssh root@nas sudo /sbin/reboot", "ssh -t nas 'sync; halt'", "ssh router 'uci commit'"):
            self.assertEqual(1, len(ledger_types.needs({"nas": nas}, text)), text)

    def test_a_stored_type_keeps_its_other_patterns(self):
        stored = {"definition": {"type": "nas", "about": "x", "guard": ["docker stop web", "ssh nas sudo reboot"]}}
        types, problems = ledger_types.load({"types": {"nas": stored}})
        self.assertEqual(["docker stop web"], [pattern.source for pattern in types["nas"].guard])
        self.assertRegex(problems[0], "never matches.*sudo")

    def test_one_bad_stored_definition_does_not_hide_the_others(self):
        good = kind("k3d cluster stop <name>").data
        types, problems = ledger_types.load({"types": {
            "k3s": {"definition": good}, "bad": {"definition": {"type": "bad"}}, "odd": 5, "moved": {"definition": good}}})
        self.assertEqual(list(types), ["k3s"])
        self.assertEqual(len(problems), 3)
        self.assertEqual(ledger_types.load({}), ({}, []))
        self.assertEqual(ledger_types.load({"types": []}), ({}, []))


    def test_many_folder_changes_are_read_quickly(self):
        kind = ledger_types.Type({"type": "app", "about": "x", "parts": [{"name": "dir", "kind": "path"}],
                                  "guard": ["appctl down --project <dir=.>"]})
        base = pathlib.Path(__file__).resolve().parent.as_posix()
        began = time.monotonic()
        needs = ledger_types.needs({"app": kind}, "cd gone;appctl down;" * 2_000, base)
        self.assertLess(time.monotonic() - began, 8)
        self.assertTrue(needs[1].keys[0].replace("%2F", "\\").endswith("tests\\gone\\gone"), needs[1].keys)

    def test_a_shared_type_takes_no_pool_and_no_starts(self):
        raw = {"type": "gateway", "about": "The gateway", "guard": ["gwctl restart <name>"]}
        self.assertTrue(ledger_types.Type({**raw, "shared": True}).data["shared"])
        self.assertEqual(ledger_types.Type({**raw, "shared": False}).data, ledger_types.Type(raw).data)
        for extra in ({"shared": True, "pool": "p"}, {"shared": True, "starts": ["gwctl up <name>"]}, {"shared": "yes"}):
            with self.assertRaisesRegex(ledger_types.DefinitionError, "shared"):
                ledger_types.Type({**raw, **extra})

    def test_the_size_limit_counts_what_is_stored(self):
        raw = {"type": "big", "about": ""}
        raw["about"] = "x" * (ledger_types.MAX_DEFINITION - len(json.dumps(raw)))
        with self.assertRaises(ledger_types.DefinitionError):
            ledger_types.Type(raw)
        raw["about"] = raw["about"][:-200]
        ledger_types.Type(ledger_types.Type(raw).data)

    def test_a_start_names_every_part_or_none(self):
        parts = [{"name": "ns"}, {"name": "name"}]
        with self.assertRaises(ledger_types.DefinitionError):
            kind(parts=parts, starts=["podctl up <ns>"])
        kind(parts=parts, starts=["podctl up", "podctl up <ns> <name>"])


class MatchTests(unittest.TestCase):
    def test_positional_names_defaults_and_alternatives(self):
        k3s = kind("k3d cluster stop|delete <name=dev>")
        for command, expected in (("k3d cluster stop a", ["k3s:a"]), ("K3D.exe cluster delete A", ["k3s:a"]),
                                  ("k3d cluster stop a b", ["k3s:a", "k3s:b"]), ("k3d cluster stop", ["k3s:dev"]),
                                  ("k3d cluster stop a --wait", ["k3s:a"]), ("k3d cluster stop --timeout=5 a", ["k3s:a"]),
                                  ("k3d --verbose cluster stop a", ["k3s:a"]), ("k3d --log debug cluster stop a", ["k3s:a"]),
                                  ("k3d cluster stop a > log", ["k3s:a"]), ("k3d cluster stop -- a", ["k3s:a"]),
                                  ("k3d cluster list", None), ("k3d node stop a", None), ("echo k3d cluster stop a", None)):
            self.assertEqual(keys(k3s, command), expected, command)

    def test_asking_for_help_changes_nothing(self):
        run = kind("appctl run <name=dev>")
        self.assertIsNone(keys(run, "appctl run --help"))
        self.assertIsNotNone(keys(run, "appctl run web -- --help"))

    def test_a_name_that_cannot_be_read_needs_the_type_root(self):
        k3s = kind("k3d cluster stop <name=dev>")
        for command in ("k3d cluster stop $NAME", "k3d cluster stop --all", "k3d cluster stop -a", "k3d cluster stop a*",
                        "k3d cluster stop $(k3d cluster list -q)", "k3d cluster list -q | xargs k3d cluster stop",
                        'k3d cluster stop "open', "k3d cluster stop a $B"):
            self.assertEqual(keys(k3s, command), ["k3s:"], command)
        self.assertEqual(keys(kind("k3d cluster stop <name>"), "k3d cluster stop"), ["k3s:"])
        self.assertEqual(keys(kind("k3d system prune"), "k3d system prune"), ["k3s:"], "no part names the whole type")

    def test_flags_name_parts_and_ignored_words_name_nothing(self):
        load = kind("k3d image import --cluster|-c <name=dev>")
        for command, expected in (("k3d image import x.tar -c a", ["k3s:a"]), ("k3d image import x.tar --cluster=a", ["k3s:a"]),
                                  ("k3d image import x.tar", ["k3s:dev"]), ("k3d image import -ca x.tar", ["k3s:a"]),
                                  ("k3d image import x -c a -c b", ["k3s:a", "k3s:b"]), ("k3d image import x -C a", ["k3s:dev"]),
                                  ("k3d image import x -c", ["k3s:"])):
            self.assertEqual(keys(load, command), expected, command)
        self.assertEqual(keys(kind("docker stop <name>"), "docker stop -t 5 web"), ["k3s:5", "k3s:web"])
        timed = kind("docker stop <name> --time|-t <_>")
        self.assertEqual(keys(timed, "docker stop -t 5 web"), ["k3s:web"])
        self.assertEqual(keys(timed, "docker stop web"), ["k3s:web"])
        self.assertEqual(keys(kind("appctl up <name> <_>"), "appctl up web conf.yml more"), ["k3s:web"])
        both = kind("appctl up <name=main> --name <name>")
        self.assertEqual(keys(both, "appctl up --name x"), ["k3s:x"])

    def test_required_flags_and_literal_prefixes(self):
        wipe = kind("appctl down --volumes|-v")
        self.assertIsNone(keys(wipe, "appctl down"))
        self.assertEqual(keys(wipe, "appctl down -v"), ["k3s:"])
        prune = kind("volctl prune --all|-a")
        self.assertEqual(keys(prune, "volctl prune -af"), ["k3s:"])
        self.assertIsNone(keys(prune, "volctl prune -f"))
        nodes = kind("docker stop k3d-<name>")
        self.assertEqual(keys(nodes, "docker stop web k3d-a"), ["k3s:a"])
        self.assertIsNone(keys(nodes, "docker stop web"))
        context = kind("kubectl delete --context k3d-<name>")
        self.assertEqual(keys(context, "kubectl --context k3d-a delete pod x"), ["k3s:a"])
        self.assertIsNone(keys(context, "kubectl --context prod delete pod x"))
        self.assertIsNone(keys(context, "kubectl delete pod x"))

    def test_several_parts_and_coarser_keys(self):
        parts = [{"name": "ns"}, {"name": "name"}]
        pods = kind("kubectl delete pod <name> --namespace|-n <ns=default>", parts=parts)
        self.assertEqual(keys(pods, "kubectl -n a delete pod x y"), ["k3s:a/x", "k3s:a/y"])
        self.assertEqual(keys(pods, "kubectl delete pod x"), ["k3s:default/x"])
        self.assertEqual(keys(kind("kubectl delete ns <ns>", parts=parts), "kubectl delete ns a"), ["k3s:a"])

    def test_path_parts_resolve_against_the_working_directory(self):
        app = kind("aspire run --project <dir=.>", parts=[{"name": "dir", "kind": "path"}])
        with tempfile.TemporaryDirectory() as folder:
            here = keys(app, "aspire run", folder)
            self.assertEqual(here, keys(app, f"cd {pathlib.Path(folder).as_posix()}/x && aspire run --project ..", "/"))
            self.assertNotEqual(here, keys(app, "aspire run --project ./sub", folder))
        self.assertEqual(keys(app, "aspire run", ""), ["k3s:"])

    def test_starts_and_two_types_on_one_command(self):
        a = kind("k3d cluster stop <name>", starts=["k3d cluster start <name>"])
        b = kind("k3d cluster start <name>", name="other")
        found = ledger_types.needs({"k3s": a, "other": b}, "k3d cluster start x; k3d cluster start $Y")
        self.assertEqual([(n.type, n.keys, n.starts) for n in found],
                         [("k3s", ["k3s:x"], True), ("other", ["other:x"], False),
                          ("k3s", ["k3s:"], False), ("other", ["other:"], False)])

    def test_matching_a_long_command_is_quick(self):
        parts = [{"name": "a"}, {"name": "b"}]
        slow = kind("app " + "a|b|c " * 200 + "<a> --x <b>", parts=parts)
        many = {f"t{n}": kind("app x <name>", "app y|z k-<name>", name=f"t{n}") for n in range(200)}
        for words in ("a " * 40_000, "--x " * 20_000, "-- " * 30_000, "'" * 9_999, "x " * 40_000):
            began = time.monotonic()
            ledger_types.needs({"k3s": slow}, "app " + words)
            self.assertLess(time.monotonic() - began, 3, words[:6])
        began = time.monotonic()
        self.assertEqual(len(ledger_types.needs(many, "app x " + "n " * 1000)), 200)
        self.assertLess(time.monotonic() - began, 3)


def tool_keys(definition, tool, arguments, cwd="/w"):
    found = ledger_types.tool_needs({definition.name: definition}, tool, arguments, cwd)
    return [key for need in found for key in need.keys] if found else None


class ToolTests(unittest.TestCase):
    def test_a_definition_without_tools_is_stored_as_before(self):
        plain = {"type": "x", "about": "a", "guard": ["labctl stop <name>"]}
        self.assertNotIn("tools", Type(plain).data)
        self.assertEqual(json.dumps(Type({**plain, "tools": []}).data), json.dumps(Type(plain).data))
        full = kind(tools=["lab-mcp__stop   name=<name>"])
        self.assertEqual(full.data["tools"], ["lab-mcp__stop name=<name>"])
        self.assertEqual(Type(full.data).data, full.data)

    def test_bad_patterns_are_refused_with_the_reason(self):
        for pattern, reason in (("", "non-empty"), ("name=x", "tool's name"), ("<name> a=b", "tool's name"),
                                ("mcp__.*", "literal"), ("stop now", "argument=value"), ("stop name=", "literal"),
                                ("stop na$me=x", "argument=value"), ("stop a..b=x", "argument=value"),
                                ("stop name=x.*", "literal"), ("stop name=<other>", "undeclared"),
                                ("stop name=<name", "is not <part>")):
            with self.assertRaisesRegex(DefinitionError, reason, msg=pattern):
                kind(tools=[pattern])
        with self.assertRaisesRegex(DefinitionError, "list"):
            kind(tools="stop")
        with self.assertRaisesRegex(DefinitionError, "without <ns>"):
            kind(tools=["stop name=<name>"], parts=[{"name": "ns"}, {"name": "name"}])

    def test_the_name_matches_whole_or_after_a_server_prefix(self):
        stop = kind(tools=["lab-mcp__stop_all"])
        for tool in ("lab-mcp__stop_all", "mcp__lab-mcp__stop_all", "mcp__gateway__lab-mcp__stop_all",
                     "gateway-lab-mcp__stop_all", "MCP__Lab-MCP__Stop_All"):
            self.assertEqual(tool_keys(stop, tool, {}), ["k3s:"], tool)
        for tool in ("mcp__lab-mcp__stop", "mcp__other__stop_all", "mcp__mylab-mcp__stop_all", "lab-mcp__stop_all_now", ""):
            self.assertIsNone(tool_keys(stop, tool, {}), tool)

    def test_every_argument_must_match(self):
        call = kind(tools=["call domain=core|host service=restart|stop"])
        self.assertEqual(tool_keys(call, "call", {"domain": "Core", "service": "RESTART", "data": None}), ["k3s:"])
        for arguments in ({"domain": "light", "service": "restart"}, {"domain": "core"}, {}, {"domain": None, "service": "stop"},
                          {"domain": "core", "service": {"stop": 1}}):
            self.assertIsNone(tool_keys(call, "call", arguments), arguments)
        force = kind(tools=["drop force=true size=5"])
        self.assertEqual(tool_keys(force, "drop", {"force": True, "size": 5}), ["k3s:"])
        self.assertIsNone(tool_keys(force, "drop", {"force": False, "size": 5}))

    def test_nested_values_lists_and_json_text(self):
        install = kind(tools=["call data.entity_id=update.core|all"])
        for data in ({"entity_id": "update.core"}, {"entity_id": ["update.x", "update.core"]}, '{"entity_id": "update.core"}',
                     {"entity_id": "update.x, update.core"}, [{"entity_id": "all"}], {"entity_id": '["update.core"]'}):
            self.assertEqual(tool_keys(install, "call", {"data": data}), ["k3s:"], data)
        for data in ({"entity_id": "update.x"}, {}, None, "update.core", "{broken", {"entity_id": None}, "[" * 100_000):
            self.assertIsNone(tool_keys(install, "call", {"data": data}), str(data)[:40])

    def test_parts_name_the_instance(self):
        stop = kind(tools=["stop box.name=lab-<name=main> force=<_>"])
        self.assertEqual(tool_keys(stop, "stop", {"box": {"name": "lab-a"}}), ["k3s:a"])
        self.assertEqual(tool_keys(stop, "stop", {"box": {"name": ["lab-a", "web", "lab-b"]}}), ["k3s:a", "k3s:b"])
        self.assertEqual(tool_keys(stop, "stop", {}), ["k3s:main"])
        self.assertIsNone(tool_keys(stop, "stop", {"box": {"name": "web"}}))
        plain = kind(tools=["stop name=<name>"])
        for arguments in ({}, {"name": ""}, {"name": "$X"}, {"name": [str(n) for n in range(65)]}):
            self.assertEqual(tool_keys(plain, "stop", arguments), ["k3s:"], str(arguments)[:40])

    def test_overlap(self):
        for first, second, expected in (
                ("lab__stop", "stop", True), ("lab__stop", "web__stop", False), ("stop", "start", False),
                ("call domain=a", "call domain=b", False), ("call domain=a|b", "call domain=b service=x", True),
                ("call domain=a", "call service=x", True), ("stop name=lab-<name>", "stop name=web", False)):
            a, b = kind(tools=[first]), kind(name="b", tools=[second])
            self.assertEqual((a.overlap(b) is not None, b.overlap(a) is not None), (expected, expected), (first, second))
        self.assertIsNone(kind("stop now").overlap(kind(name="b", tools=["stop"])))


class OverlapTests(unittest.TestCase):
    def test_overlap_compares_word_prefixes(self):
        for first, second, expected in (
                ("k3d cluster stop <name>", "k3d cluster stop|start <name>", True),
                ("k3d cluster stop", "k3d cluster stop <name>", True), ("k3d cluster stop", "k3d cluster start", False),
                ("k3d <name>", "k3d cluster stop", True), ("k3d.exe Cluster stop", "K3D cluster STOP", True),
                ("docker stop web", "docker stop db", False), ("docker stop k3d-<name>", "docker stop web", False),
                ("docker stop k3d-<name>", "docker stop k3d-main", True), ("docker stop a-<name>", "docker stop b-<name>", False),
                ("docker stop a-<name>", "docker stop <name>", True), ("docker stop x", "podman stop x", False)):
            self.assertEqual(kind(first).overlap(kind(second, name="b")) is not None, expected, (first, second))
            self.assertEqual(kind(second).overlap(kind(first, name="b")) is not None, expected, (second, first))
        self.assertIsNotNone(kind(starts=["k3d cluster start"]).overlap(kind("k3d cluster start")))


if __name__ == "__main__":
    unittest.main()
