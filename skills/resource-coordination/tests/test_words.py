import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import support  # noqa: E402,F401
import words  # noqa: E402

SSH = "ssh files|192.0.2.10|files.example ... docker restart|stop|rm"


def named(pattern, command, parts=("name",), path=False, tool="Bash", cwd="/work"):
    types = {"t": {"parts": list(parts), "path": path, "aliases": {}, "guard": [pattern], "start": []}}
    arguments = command if isinstance(command, dict) else {"command": command}
    return sorted(key for key, _, _ in words.needs(types, tool, arguments, cwd))


class CommandTests(unittest.TestCase):
    def check(self, cases):
        for pattern, command, expected in cases:
            with self.subTest(command, pattern=pattern):
                self.assertEqual(expected, named(pattern, command))

    def test_names(self):
        self.check([
            ("docker stop|rm <name>", "docker stop a b", ["t:a", "t:b"]),
            ("docker stop|rm <name>", "sudo /usr/bin/docker rm -f a > log 2>&1; echo done", ["t:a"]),
            ("docker stop <name>", "docker ps | grep stop", []),
            ("docker stop <name>", "docker stop a && docker stop b", ["t:a", "t:b"]),
            ("docker stop <name> -t <_>", "docker stop -t 5 a", ["t:a"]),
            ("docker stop broker-<name>", "docker stop web broker-a", ["t:a"]),
            ("docker stop broker-<name>", "docker stop web", []),
            ("k3d cluster start <name=main>", "k3d cluster start", ["t:main"]),
            ("k3d image import --cluster|-c <name=main>", "k3d image import app.tar --cluster=dev", ["t:dev"]),
        ])

    def test_a_name_that_cannot_be_read_needs_the_whole_type(self):
        self.check([("docker stop <name>", command, ["t:"]) for command in (
            "docker stop $BOX", "docker ps -q | xargs docker stop", "docker stop $(docker ps -q)", "docker stop web-*")])

    def test_quoted_and_remote_commands(self):
        self.check([(SSH, command, ["t:"]) for command in (
            "ssh files docker stop web", "ssh -p 22 me@192.0.2.10 'cd /srv && sudo docker restart web'",
            "ssh files <<'EOF'\ncd /srv\ndocker rm web\nEOF", "ssh files.example \"sh -c 'docker stop web'\"")])
        self.check([(SSH, "ssh other docker stop web", []), (SSH, "ssh files docker ps", []),
                    ("docker stop <name>", "bash -c \"docker stop a; docker stop b; echo c\"", ["t:a", "t:b"])])

    def test_words_that_only_look_alike(self):
        self.check([("docker stop|rename <name>", command, []) for command in (
            "docker exec web app rename x", "git commit -m 'docker stop web'", "grep -r 'docker stop web' .",
            "cat > notes.md <<EOF\nrun docker stop web\nEOF", "docker stop --help")])
        self.check([("docker stop <name>", "cat > a <<E\ntext\nE\ndocker stop web", ["t:web"]),
                    ("docker stop <name>", "docker --context far stop web", ["t:web"]),
                    ("docker stop <name>", "bash -c 'docker stop web; docker rm --help'", ["t:web"]),
                    ("launchctl kickstart app.web", "launchctl kickstart -k gui/$(id -u)/app.web", ["t:"]),
                    ("docker stop <name>", "out=$(docker stop web)", ["t:web"]),
                    ("docker stop ... gateway", "docker stop web gateway", ["t:"])])

    def test_forms_that_were_missed_or_misread_before(self):
        self.check([("docker stop <name>", command, ["t:a"]) for command in (
            "(cd /x; docker stop a)", "{ docker stop a; }", "docker \\\n stop a", "docker stop a # b, don't",
            "echo \"$(docker stop a)\"", "2>&1 docker stop a", "docker stop a *> $null", "if ($x) { docker stop a }",
            "echo ledger.py; docker stop a", "echo $((1<<2)); docker stop a")])
        self.check([("docker stop <name>", "ls # docker stop a", []),
                    ("docker image prune -a -f", "docker image prune -af", ["t:"])])

    def test_a_remote_command_is_not_one_of_this_machine(self):
        for command in ("ssh h 'docker stop a'", "ssh me@h docker stop a", "ssh ssh://me@h:22 docker stop a",
                        "ssh h <<< 'docker stop a'", "cat <<E | ssh h\ndocker stop a\nE"):
            with self.subTest(command):
                self.assertEqual([], named("docker stop <name>", command))
                self.assertEqual(["t:h"], named("ssh <name> ... docker stop", command))

    def test_folders(self):
        self.check([("docker compose -f *mcps/web/* up|down", command, ["t:"]) for command in (
            "docker compose -f mcps/web/compose.yml up -d", 'docker compose -f "$HOME/x/mcps/web/c.yml" down')])
        root = words.key("t", "/work", True)
        self.assertEqual([root], named("appctl run --project <dir=.>", "appctl run", ["dir"], True))
        self.assertEqual([root + "/a"], named("appctl run --project <dir=.>", "appctl run --project a", ["dir"], True))
        self.assertEqual(["t:"], named("appctl run --project <dir=.>", "cd a && appctl run", ["dir"], True))

    def test_several_parts(self):
        pattern, parts = "kubectl delete pod <name> -n <ns=default>", ("ns", "name")
        self.assertEqual(["t:test/web"], named(pattern, "kubectl -n test delete pod web", parts))
        self.assertEqual(["t:default/a", "t:default/b"], named(pattern, "kubectl delete pod a b", parts))
        self.assertEqual(["t:"], named(pattern, "kubectl -n $NS delete pod web", parts))

    def test_tool_calls(self):
        pattern = "hub__call domain=core|host data.id=<name>"
        for tool in ("mcp__hub__call", "mcp__gateway__hub__call", "mcp__plugin_home_hub__call"):
            self.assertEqual(["t:a", "t:b"], named(
                pattern, {"domain": "core", "data": {"id": ["a", "b"]}}, tool=tool))
        self.assertEqual([], named(pattern, {"domain": "light", "data": {"id": "a"}}, tool="mcp__hub__call"))
        self.assertEqual(["t:"], named(pattern, {"domain": "core"}, tool="mcp__hub__call"))
        self.assertEqual([], named(pattern, {"command": "x"}, tool="mcp__other__call"))

    def test_hostile_lines_do_not_raise(self):
        for command in ("docker stop " + "$(" * 50000, "docker stop " + "\"'" * 50000, "bash -c \"" * 10000,
                        "docker stop " + " ".join(f"b{i}" for i in range(20000)), ";".join(["docker stop a"] * 7000)):
            named("docker stop <name>", command)


if __name__ == "__main__":
    unittest.main()
