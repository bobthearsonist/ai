"""Reading shell text into commands (scripts/ledger_shell.py)."""
import pathlib
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

import ledger_shell  # noqa: E402
import ledger_types  # noqa: E402


def read(text, powershell=False, cwd="", programs=("docker",)):
    return [" ".join([c.program, *c.args]) for c in ledger_shell.commands(text, cwd, powershell, programs)]


class CommandPositionTests(unittest.TestCase):
    def test_wrappers_blocks_and_inner_scripts_are_looked_through(self):
        for text in ("docker restart web", "sudo -u root docker restart web", "gsudo docker.exe restart web",
                     "env A=1 B='x y' docker restart web", "A=1 time nohup winpty docker restart web",
                     "timeout 30 docker restart web", "bash -lc 'docker restart web'",
                     "/usr/local/bin/docker restart web", "if true; then docker restart web; fi",
                     "(cd /srv && docker restart web)", 'echo "$(docker restart web)"', "echo `docker restart web`",
                     "cat <<EOF\n$(docker restart web)\nEOF", "bash <<'EOF'\ndocker restart web\nEOF",
                     "docker \\\nrestart web", "grep x f # it's fine\ndocker restart web",
                     'git commit -m "$(docker restart web)"', "cat <(docker restart web)", "watch -n 5 docker restart web",
                     'docker "restart" \'web\'',
                     "docker restart web 2>/dev/null", "docker restart web>out.txt", "docker restart 2>err web",
                     "x=$(date) docker restart web", 'X="$(date +"%F %T")" docker restart web',
                     "X='a b' Y=\"c $(d e)\" docker restart web", "uv run docker restart web",
                     "sudo --user root docker restart web", "cat <<A | bash\ndocker restart web\nA",
                     "cat <<A; bash <<B\nx\nA\ndocker restart web\nB",
                     "bash <<'EOF'\nset -e  # it's strict\necho \"don't\"\ndocker \\\n  restart web\nEOF",
                     "bash -x <<EOF > out.log\ndocker restart web\nEOF", "bash <<<'docker restart web'",
                     "bash -euo pipefail <<'EOF'\ndocker restart web\nEOF", "bash -c $'docker restart web'",
                     "bash <<< 'docker restart web' &>log", "sudo bash -s <<<'docker restart web' >log 2>&1",
                     "bash <<<'docker restart web' 2>&1 | tail", "cat <<'E' | grep -v ssh | sudo bash\ndocker restart web\nE",
                     "(cd /srv && bash <<'E')\ndocker restart web\nE",
                     "sed 's/ssh/x/' <<'E' | bash\ndocker restart web\nE", "tee /etc/ssh/x <<'E' | bash\ndocker restart web\nE",
                     "bash <<'EOF' 2>&1 | tail -5\ndocker restart web\nEOF",
                     "X=`date +%F` docker restart web", "echo $(( $(docker restart web) / 2 ))",
                     "(( mask = 1 << bits ))\ndocker restart web", "echo $(( (1+(2<<x)) ))\ndocker restart web",
                     "y=$(( ((a+b)*(c+1)) << s ))\ndocker restart web", "for ((i=0;i<3;i++)) { docker restart web; }",
                     "(($(docker restart web)))",
                     "function f { docker restart web; }; f", "arr=(a $(docker restart web))",
                     "((ls; echo \\)); docker restart web)", "cat <<A\n${x:-'$(docker restart web)'}\nA",
                     *(f'echo "{x}"' for x in ("${x:-'$(docker restart web)'}", "${x:='`docker restart web`'}",
                                               "${x:-user's $(docker restart web) it's}")),
                     *(f"echo {x}; docker restart web" for x in (
                         "${x//'\"'/}", "${x//'`'/}", "${x%%'${'*}", "${x:-'$('}", "${x:-'}'}", "${x#$'\\''}",
                         "${x//'}\"'/}", "${x//'\n\"'/}", '"${x//\'}"\'/}"', '"${x:-it\'s} and it\'s"',
                         '"${x//\'"\'/}"', '"${x:-\'"\'}"', '"${x:-it\'s}"')), ': "${ID:=$(docker restart web)}"',
                     'echo "${a:-"}"}"; docker restart web',
                     "uv run --group dev docker restart web",
                     "sudo -nu root docker restart web", 'cmd /c "docker restart web"'):
            self.assertEqual(read(text), ["docker restart web"], text)

    def test_powershell_reading(self):
        for text in ("& 'C:\\Program Files\\docker.exe' restart web", 'pwsh -Command "docker restart web"',
                     "if ($x) { docker restart web }", "docker restart `\n  web",
                     'cd "C:\\repo\\"; docker restart web', "$x = @'\nit's\n'@\ndocker restart web",
                     "try { docker restart web } catch {}", "if ($x) { docker restart web } else { git status }",
                     "try{docker restart web}catch{}", "if($x){ls}else{docker restart web}",
                     "$x = @(docker restart web)", "[void](docker restart web)",
                     "if (-not (docker restart web)) {1}", "try {docker restart web} catch { exit }",
                     "'a' | %{docker restart web}", "'a' | ForEach-Object {docker restart web}",
                     "if ($x) {docker restart web}", 'if (Test-Path "C:\\data\\") { docker restart web }',
                     "return docker restart web", "$r += docker restart web", "[string]$o = docker restart web",
                     "$h.out = docker restart web", "docker restart web *> $null", "docker restart web *>&1",
                     "$((docker restart web))", "$out = docker restart web", "[string] $x = docker restart web",
                     "$x = @'\n'@\ndocker restart web", '$x = @"\n$(docker restart web)\n"@'):
            self.assertEqual(read(text, True), ["docker restart web"], text)
        for text in ('echo "`$(docker restart web)"', "$x = @'\n$(docker restart web)\n'@", "<# docker restart web #>"):
            self.assertEqual(read(text, True), [], text)

    def test_text_that_is_only_mentioned_is_no_command(self):
        for text in ("echo 'use `docker restart web`'", 'grep -r "docker restart" .', "echo docker restart web",
                     "cat <<'EOF'\ndocker restart web $(docker restart web)\nEOF", "command -v docker restart",
                     'gh pr create --body "$(cat <<\'EOF\'\nit\'s "`docker restart web`"\n\ndocker restart web\nEOF\n)"',
                     "cat <<\\EOF > n.md\ndocker restart web\nEOF",
                     "bash <<'EOF'\necho \"it's done; docker restart web\"\nEOF",
                     "git commit -F - <<'A' && bash scripts/check.sh\nfix: x\n\ndocker restart web\nA",
                     "bash deploy.sh <<'A'\ndocker restart web\nA",
                     "bash <<'A'\ncat <<'B' > f\ndocker restart web\nB\nA", "cat <<'END-DOC' > n.md\ndocker restart web\nEND-DOC",
                     "ssh box <<'EOF'\ndocker restart web\nEOF", "ssh box 'docker restart web'",
                     'echo "say \\"hi; docker restart web\\""', "x=$(echo docker restart web)", "# docker restart web",
                     "arr=(docker restart web)", "echo ${x:-'$(docker restart web)'}"):
            self.assertEqual(read(text), [], text)

    def test_parts_are_read_alone_and_xargs_hides_its_arguments(self):
        self.assertEqual(read("docker ps; docker stop a && docker rm b"), ["docker ps", "docker stop a", "docker rm b"])
        self.assertEqual(read("docker ps -q | xargs docker stop"), ["docker ps -q", "docker stop $xargs"])

    def test_scripts_are_read_with_and_without_their_interpreter(self):
        for text in ("./tools/app.py stop a", "python3 -u tools/app.py stop a", "py C:\\tools\\app.py stop a"):
            self.assertEqual(read(text, programs=("app.py",)), ["app.py stop a"], text)
        self.assertEqual(read("bash ./deploy.sh up", programs=("deploy.sh",)), ["deploy.sh up"])
        self.assertEqual(read("python -c 'x' app.py stop", programs=("app.py",)), [])

    def test_coordinator_calls_are_never_commands(self):
        for text in ("python3 /x/scripts/resource_room.py --action claim", '& "C:\\Python\\python.exe" "C:\\s\\resource_room.py" --x',
                     "timeout 9 python guard.py check 'docker restart web'", "/x/resource_room.py --action inspect"):
            self.assertEqual(ledger_shell.commands(text), [], text)
        self.assertEqual(read("python resource_room.py --action inspect; docker restart web"), ["docker restart web"])


class RemoteTests(unittest.TestCase):
    """What a declared carrier runs on its target, with ssh as the example."""
    SSH = ledger_types.Via({"command": "ssh <host> -B|-b|-c|-D|-E|-e|-F|-I|-i|-J|-L|-l|-m|-O|-o|-P|-p|-Q|-R|-S|-W|-w <_>",
                            "shell": True, "after": ["://", "@"], "before": [":", "/"], "guard": ["x"]}, ["host"])

    def carried(self, text, powershell=False):
        def read(words, body, shell, depth):
            return ledger_shell.carried_commands(list(words), body, shell, depth)
        return [(target["host"][0], inner) for command in ledger_shell.commands(text, "/work", powershell, {"ssh"})
                for target, inner in self.SSH._carried(command, read, 1)]

    def remote(self, text, powershell=False):
        return [" ".join([host, inner.program, *inner.args]) for host, inner in self.carried(text, powershell)]

    def test_the_commands_ssh_runs_are_read_with_their_host(self):
        for text in ("ssh box docker restart web", "ssh box 'docker restart web'", 'ssh box "sudo docker restart web"',
                     "ssh -t -p 22 me@box 'docker restart web'", "ssh -tp 22 box -i key docker restart web",
                     "ssh -oBatchMode=yes box '/usr/local/bin/docker restart web' 2>&1", "sudo ssh box 'docker restart web'",
                     'ssh box "bash -c \'docker restart web\'"', "ssh box bash -c \"'docker restart web'\"",
                     'ssh box "echo \\"hi\\"; docker restart web"', 'ssh box "cd \\"/srv/my app\\" && docker restart web"',
                     'ssh box "bash -lc \\"cd /srv && docker restart web\\""', 'ssh box sudo "docker restart web"',
                     "ssh box cd /srv '&&' docker restart web", "ssh box cd /srv \\; docker restart web",
                     "ssh box sudo sh -c '\"docker restart web\"'", "ssh box $'docker restart web'",
                     "ssh box docker restart web > log 2>&1", "ssh box docker restart web &> log",
                     "ssh box <<'EOF' 2>&1 | tail\ndocker restart web\nEOF", "ssh box bash -s <<'EOF' > log 2>&1\ndocker restart web\nEOF",
                     "ssh box <<< 'docker restart web'", "ssh box bash <<< 'docker restart web'",
                     "cat <<'EOF' | ssh box bash\ndocker restart web\nEOF",
                     "(ssh box <<'EOF')\ndocker restart web\nEOF", "x=$(ssh box <<'EOF'\ndocker restart web\nEOF\n)", "ssh box 'bash;' <<'EOF'\ndocker restart web\nEOF", "ssh $(cat user)@box docker restart web",
                     "ssh ssh://me@box:2222 docker restart web", "ssh ssh://box docker restart web",
                     "ssh jump ssh box docker restart web", "ssh jump \"ssh me@box 'docker restart web'\"",
                     "sshpass -f pw ssh box docker restart web", "ssh box 'cd /srv && docker restart web'",
                     "ssh box <<'EOF'\ndocker restart web\nEOF", "ssh box bash <<'EOF'\ndocker restart web\nEOF"):
            with self.subTest(text):
                self.assertIn("box docker restart web", self.remote(text))
        self.assertEqual(["box uci commit", "box wifi reload"], self.remote("ssh box 'uci commit; wifi reload'"))
        self.assertEqual([], self.remote("ssh box"))

    def test_remote_text_that_is_only_mentioned_is_no_command(self):
        self.assertEqual(["box echo docker restart web"], self.remote("ssh box 'echo \"docker restart web\"'"))
        self.assertEqual([], self.remote("echo ssh box docker restart web"))
        # The shell on the host gets `bash -c docker restart web`, which runs `docker` alone.
        self.assertNotIn("box docker restart web", self.remote("ssh box bash -c 'docker restart web'"))
        self.assertEqual(["box cat"], self.remote("ssh box 'cat > .env' <<'EOF'\ndocker restart web\nEOF"))

    def test_local_substitutions_are_not_remote_commands(self):
        for text in ('ssh box "echo $(docker stop web)"', "ssh box <<EOF\necho $(docker stop web)\nEOF",
                     'ssh box "echo `docker stop web`"'):
            self.assertEqual(["box echo $_"], self.remote(text), text)
            self.assertEqual(["docker stop web"], read(text), text)
        self.assertIn("box docker stop web", self.remote("ssh box 'echo $(docker stop web)'"))
        self.assertIn("box docker stop web", self.remote("ssh box <<EOF\necho \\$(docker stop web)\nEOF"))

    def test_a_heredoc_body_is_never_an_argument(self):
        self.assertEqual(["box docker restart web"],
                         self.remote("ssh box 'cat > .env && docker restart web' <<'EOF'\nPORT=1\nEOF")[1:])
        self.assertEqual(["docker cp ~/.ssh/id web"], read("docker cp ~/.ssh/id web <<'EOF'\nhello\nEOF"))
        self.assertEqual(["docker restart web"], read("cat ~/.ssh/x - <<'EOF' | bash\ndocker restart web\nEOF"))

    def test_a_remote_command_has_the_folder_on_its_host(self):
        def folder(text):
            return self.carried(text)[-1][1].cwd
        self.assertEqual("/srv/a", folder("ssh box 'cd /srv/a && docker compose up'"))
        self.assertEqual("", folder("ssh box docker compose up"))
        self.assertEqual("", folder("ssh box 'cd ~/a; docker compose up'"))
        self.assertEqual(["box docker build $HOME/a"], self.remote("ssh box 'docker build ~/a'"))

    def test_powershell_quoting_is_followed(self):
        for text in ('ssh box "echo `"hi`"; docker restart web"', "ssh.exe box 'docker restart web' 2>&1",
                     'ssh -i "C:\\keys\\id" box "docker restart web"'):
            self.assertIn("box docker restart web", self.remote(text, True), text)

    def test_scripts_on_the_host_are_read_without_their_interpreter(self):
        self.assertIn("box app.py stop a", self.remote("ssh box python3 /opt/app.py stop a"))

    def test_a_remote_command_is_never_a_local_one(self):
        for text in ("ssh box 'docker restart web'", "ssh box docker restart web", "ssh box <<'EOF'\ndocker restart web\nEOF"):
            self.assertEqual([], ledger_shell.commands(text, "/work", False, {"docker"}), text)


class DirectoryTests(unittest.TestCase):
    def where(self, text, cwd="/work/a", powershell=False):
        return ledger_shell.commands(text, cwd, powershell, ("up",))[0].cwd

    def test_directory_changes_are_followed(self):
        for text in ("cd /srv/web; up", "cd ../../srv/web && up", "pushd /srv/web; up", "cd /srv/web; pushd /tmp; popd; up",
                     'bash -c "cd /srv/web && up"', "(cd /tmp); cd /srv/web; up"):
            self.assertEqual(self.where(text), "/srv/web", text)
        for text in ("Set-Location /srv/web; up", "sl -Path '/srv/web'; up", "Push-Location -LiteralPath /srv/web; up"):
            self.assertEqual(self.where(text, powershell=True), "/srv/web", text)

    def test_a_subshell_keeps_its_directory_to_itself(self):
        for text in ("(cd /srv && ls); up", "(cd /srv; (cd /tmp; ls); ls) && up", "x=$(cd /srv; ls); up", "(cd /srv); up"):
            self.assertEqual(self.where(text), "/work/a", text)
        self.assertEqual(self.where("(cd /srv && up)"), "/srv")
        self.assertEqual(self.where("cd $(dirname f) && up"), "")

    def test_directory_changes_inside_blocks_are_followed(self):
        for text in ("for d in x; do cd /srv; up; done", "if true; then cd /srv; fi; up", "{ cd /srv; up; }"):
            self.assertEqual(self.where(text), "/srv", text)
        for text in ("if ($x) { Set-Location /srv; up }", "try { Push-Location /srv; up } finally { Pop-Location }"):
            self.assertEqual(self.where(text, powershell=True), "/srv", text)

    def test_unknown_directories_are_unknown(self):
        for text in ("cd $HOME; up", "cd -; up", "cd; up", "popd; up"):
            self.assertEqual(self.where(text), "", text)

    def test_windows_directories_resolve(self):
        self.assertEqual(ledger_shell.resolve("..\\b", "C:\\work\\a"), "C:/work/b")
        self.assertEqual(ledger_shell.resolve("x", ""), "")


class LinearTimeTests(unittest.TestCase):
    def test_many_heredocs_are_read_quickly(self):
        text = "docker ps;" + "sh;" * 3000 + "sh <<a\n" + "x\n" * 3000 + "a\n"
        began = time.monotonic()
        self.assertEqual(len(ledger_shell.commands(text, "/w", False, ("docker",))), 1)
        self.assertLess(time.monotonic() - began, 5)
        for line, body in (("bash <<A;", "x\nA\n"), ("cat <<A;", "x\nA\n"), ("bash <<A\n", ""), ("bash;", "")):
            count = 90_000 // len(line + body)
            text = line * count + " docker <<A\n" + body * count
            began = time.monotonic()
            ledger_shell.commands(text, "/w", False, ("docker",))
            self.assertLess(time.monotonic() - began, 5, line)

    def test_deep_nesting_does_not_hide_the_rest(self):
        text = "ls"
        for n in range(200):
            text = f"echo $(cat <<t{n}\n{text}\nt{n}\n)"
        self.assertIn("docker restart web", read(text + "\ndocker restart web"))

    def test_only_so_much_is_read(self):
        self.assertEqual(["docker restart web"], read("a" * 99_000 + "; docker restart web"))
        self.assertEqual([], read("a" * ledger_shell.MAX_COMMAND + "; docker restart web"))

    def test_carriers_inside_carriers_are_capped(self):
        words = ["kubectl", "exec", "p", "--"] * 3000
        self.assertEqual([], ledger_shell.carried_commands(words, None, False, ledger_shell.MAX_NESTING + 1))

    def test_long_hostile_lines_are_read_quickly(self):
        n = 100_000
        for piece in ('\\"', '"', "'", "$(", '"$(', "<<", "<<A ", "{ ", ")", "(", "`", "a ", ";", "a=", "bash <<A;", "\n",
                      "bash -c '", "sudo ", "| xargs ", "cd x;", "} ", "\\", "(cd x;", "[a]$b=", "{", "a|", "${", '"${a:-', "((", "!", "@(", "[void]"):
            for powershell in (False, True):
                began = time.monotonic()
                try:
                    ledger_shell.commands("docker " + piece * (n // len(piece)), "/w", powershell, ("docker",))
                    ledger_shell.commands(piece * (n // len(piece)) + "docker ps", "/w", powershell, ("docker",))
                except RecursionError:
                    pass  # the guard allows what it cannot read
                self.assertLess(time.monotonic() - began, 5, f"{piece!r} powershell={powershell}")

    def test_long_ssh_calls_are_read_quickly(self):
        n = 100_000
        for piece in ("a ", "'", '\\"', "ssh a ", "$(", "`", "<<<a ", "2>&1 ", "bash -c 'b';", "ssh a <<A;", "(", "{ ", "{", "!", "@(",
                      "[void]"):
            for opening in ("ssh box ", 'ssh box "'):
                began = time.monotonic()
                try:
                    ledger_shell.commands(opening + piece * (n // len(piece)), "/w", False, ("ssh",))
                except RecursionError:
                    pass
                self.assertLess(time.monotonic() - began, 5, f"{opening}{piece!r}")


if __name__ == "__main__":
    unittest.main()
