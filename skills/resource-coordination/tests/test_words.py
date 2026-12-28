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
        for command in ("cd a && appctl run", "bash -c 'cd a && appctl run'", "if x; then cd a; appctl run; fi"):
            self.assertEqual([root + "/a"], named("appctl run --project <dir=.>", command, ["dir"], True), command)
        self.assertEqual(["t:"], named("appctl run --project <dir=.>", "cd $X && appctl run", ["dir"], True))
        for spelling in ("/work/a", "/work/a/", " /work/b/../a"):
            self.assertEqual(root + "/a", words.key("t", spelling, True))
        self.assertTrue(words.covers(words.key("t", "/", True), root))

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
        for data in ('{"id": "a"}', [{"id": "a"}]):
            self.assertEqual(["t:a"], named(pattern, {"domain": "core", "data": data}, tool="mcp__hub__call"))
        self.assertEqual(["t:"], named(pattern, {"domain": "core", "data": {"id": "a\nb"}}, tool="mcp__hub__call"))

    def test_quoted_values_and_substitutions_stay_one_word(self):
        self.check([("docker stop <name>", command, ["t:"]) for command in (
            'docker stop "$(docker ps -q)"', "docker stop `docker ps -q`")])
        self.check([("docker compose up|down", command, ["t:"]) for command in (
            'docker compose -f "/a b/My Stuff/c.yml" up -d', "docker compose -f $(pwd)/c.yml up",
            'docker compose -f "$(git rev-parse --show-toplevel)/c.yml" up')])
        self.check([("docker stop <name>", "x=$((1 << b))\ndocker stop a", ["t:a"]),
                    ("docker stop <name>", "if ($x) {docker stop a}", ["t:a"])])

    def test_a_default_is_not_used_when_the_command_means_more(self):
        self.check([("k3d cluster stop|delete <name=dev>", command, ["t:"]) for command in (
            "k3d cluster delete --all", "k3d cluster stop -a", "k3d cluster list | xargs k3d cluster stop",
            "k3d cluster stop $(k3d cluster list)")])
        self.check([("box up <name=main> --name <name>", "box up --name a", ["t:a"]),
                    ("k3d stop -c k3d-<name>", "k3d stop -c k3d-a", ["t:a"]),
                    ("k3d stop -c k3d-<name>", "k3d stop -c prod", [])])

    def test_the_target_of_ssh_is_found_among_its_options(self):
        for options in ("", "-t ", "-tt -p 22 ", "-tp 22 ", "-p22 ", "-o BatchMode=yes ", "-oBatchMode=yes ", "-i k -J j "):
            for remote in ("sudo docker stop a", "'cd /srv && docker stop a'"):
                with self.subTest(options + remote):
                    self.assertEqual(["t:h"], named("ssh <name> ... docker stop", f"ssh {options}h {remote}"))
        self.check([("ssh <name> ... docker stop", f"ssh h <<'EOF' {rest}\ndocker stop a\nEOF", ["t:h"])
                    for rest in ("2>&1 | tail", "| tail", "&& echo ok")])
        self.check([("docker stop <name>", "ssh h <<EOF | tail\ndocker stop a\nEOF", []),
                    ("docker stop <name>", 'bash -c "ssh h uptime; docker stop a"', ["t:a"]),
                    ("systemctl restart <name>", "systemctl restart ssh", ["t:ssh"])])

    def test_programs_that_handle_text(self):
        self.check([("docker stop <name>", command, []) for command in (
            "GIT_EDITOR=true git commit -m 'docker stop a'", "time git log --grep 'docker stop a'",
            "for f in *; do grep 'docker stop a' $f; done", "sudo grep -r 'docker stop a' /", "jq '.x | docker stop a'",
            "ssh h \"grep -r 'docker stop a' /srv\"", "curl -d 'docker stop a' http://x",
            "ssh h 'cat > n.md' <<EOF\ndocker stop a\nEOF", "guard.py check 'docker stop a'")])
        self.check([("git push origin <name>", "git push origin main", ["t:main"]),
                    ("git worktree remove <name>", "sudo git worktree remove a", ["t:a"])])

    def test_only_the_ledgers_own_call_is_exempt(self):
        self.check([("docker stop <name>", command, ["t:a"]) for command in (
            'bash -c "docker stop a && python3 /x/ledger.py release"', "docker stop a ledger.py".replace(" ledger.py", ""),
            "bash <<E\ndocker stop a\nledger.py release\nE", "ledger.py release; docker stop a",
            "ledger.py claim t:b --for 'fix t:a' -- docker stop a", "ledger.py claim t:a --shared --for x -- docker stop a")])
        self.check([("docker stop <name>", "python3 ledger.py claim T:A --for x -- docker stop a", [])])

    def test_a_quoted_script_is_read_wherever_its_shell_stands(self):
        self.check([("docker stop <name>", command, ["t:a"]) for command in (
            "sudo -u root bash -c 'docker stop a'", "uv run bash -c 'docker stop a'", "caffeinate -i sh -c 'docker stop a'",
            "timeout --signal KILL 30 bash -c 'docker stop a'", "sudo -u root bash <<E\ndocker stop a\nE",
            "bash -c $'docker stop a'", "ledger.py claim t:b --for x -- bash -c 'docker stop a'",
            "bash -s x <<E\ndocker stop a\nE", "bash -euo pipefail <<'E'\ndocker stop a\nE",
            'ssh h "echo $(docker stop a)"')])
        self.check([("kubectl exec <name> ... nginx -s reload", command, ["t:a"]) for command in (
            "kubectl exec a -- sh -c 'cd / && nginx -s reload'", "kubectl exec -it a -- nginx -s reload")])
        self.check([("docker stop <name>", command, []) for command in (
            "ledger.py claim t:a --for x -- bash -c 'docker stop a'", "py -3 ledger.py claim t:a --for x -- docker stop a",
            "uv run python3 -u ledger.py claim t:a --for x -- docker stop a",
            "'/my apps/python3' '/x y/ledger.py' message 'docker stop a'", "[[ $x == 'docker stop a' ]]",
            "sqlite3 db 'docker stop a'", "claude 'docker stop a'", 'CMD="docker stop a"')])
        self.check([("ssh <name> ... docker stop", command, ["t:h"]) for command in (
            "ssh h 'X=1; docker stop a'", "ssh h 'X=1 docker stop a'", "ssh h -t 'sudo docker stop a'", "ssh h sudo sh -c 'docker stop a'")])
        self.check([("ssh <name> ... docker stop", "ssh jump \"ssh me@h 'docker stop a'\"", ["t:h"]),
                    ("ssh <name> ... docker stop", "ssh jump 'ssh h uptime; docker stop a'", ["t:h", "t:jump"])])

    def test_a_folder_change_ends_with_its_shell(self):
        pattern, here = "appctl run --project <dir=.>", words.key("t", "/work", True)
        for command in ("(cd /x && ls); appctl run", "D=$(cd /x && pwd); appctl run", "bash -c 'cd /x'; appctl run",
                        "ssh h 'cd /x'; appctl run"):
            self.assertEqual([here], named(pattern, command, ["dir"], True), command)
        for command in ("pushd /x; popd; appctl run", "cd -; appctl run"):
            self.assertEqual(["t:"], named(pattern, command, ["dir"], True), command)
        self.assertEqual([words.key("t", "/My Stuff", True)], named(pattern, 'cd "/My Stuff" && appctl run', ["dir"], True))
        self.assertEqual([words.key("t", "/my app", True)], named(pattern, 'appctl run --project="/my app"', ["dir"], True))

    def test_more_quoting(self):
        self.check([("docker stop <name>", 'docker stop "$(docker ps -qf "name=web")"', ["t:"]),
                    ("docker compose up|down", 'docker compose --file="/a b/c.yml" up', ["t:"]),
                    ("docker stop <name>", "try{docker stop a }catch{}", ["t:", "t:a"]),
                    ("docker stop <name>", "docker stop a --token hunter2", ["t:a"])])

    def test_hostile_lines_do_not_raise(self):
        for command in ("x=(" + "1 2 3 " * 16000 + ")", "docker " + "-x " * 30000, "sudo " * 20000, "ssh " * 20000,
                        "docker stop docker " + "-x " * 30000, '"$(' * 30000, '"$(a)' * 20000, "ssh -t 'a b' " * 7000,
                        "( " * 50000, "docker stop " * 9000, "<<A " * 25000, "docker stop " + "$(" * 50000, "docker stop " + "\"'" * 50000, "bash -c \"" * 10000,
                        "docker stop " + " ".join(f"b{i}" for i in range(20000)), ";".join(["docker stop a"] * 7000)):
            named("docker stop <name>", command)


if __name__ == "__main__":
    unittest.main()
