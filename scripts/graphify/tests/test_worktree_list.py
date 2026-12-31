"""Tests for graphify-worktree-list.py against scratch repositories.

Run from anywhere:  python scripts/graphify/tests/test_worktree_list.py
Each test builds its own scan root under a temp directory with an isolated git
configuration whose hooksPath is an empty folder, so no installed git hook
(and therefore no graph rebuild) can fire while the fixtures are created.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "graphify-worktree-list.py"
EXAMPLE = Path(__file__).resolve().parents[1] / "workspace.graphifyignore.example"
IGNORE_TEMPLATE = EXAMPLE.read_text(encoding="utf-8").replace(
    "# --- END managed worktrees ---",
    "!stale-entry/\n# --- END managed worktrees ---",
    1,
)

DAY = 86400


class Fixture:
    def __init__(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="gwl-test-"))
        self.root = self.tmp / "ws"
        self.root.mkdir()
        hooks = self.tmp / "nohooks"
        hooks.mkdir()
        cfg = self.tmp / "gitconfig"
        cfg.write_text(
            "[core]\n\thooksPath = %s\n[user]\n\tname = t\n\temail = t@t\n"
            "[init]\n\tdefaultBranch = main\n" % hooks.as_posix(),
            encoding="utf-8",
        )
        # A home of its own, so the user's ~/ai/local.yaml cannot change the scope.
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1",
                        GRAPHIFY_SKIP_HOOK="1", HOME=str(self.home), USERPROFILE=str(self.home))
        self.env.pop("GRAPHIFY_WORKTREE_MAX_AGE_DAYS", None)
        self.env.pop("GRAPHIFY_WORKTREE_SWITCH_MARGIN_MIN", None)
        (self.root / ".graphifyignore").write_text(IGNORE_TEMPLATE, encoding="utf-8", newline="\n")

    def git(self, *args: str, days_ago: float = 0, cwd: Path | None = None) -> str:
        env = dict(self.env)
        if days_ago:
            stamp = int(time.time() - days_ago * DAY)
            env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"@{stamp} +0000"
        proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
        if proc.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr}")
        return proc.stdout

    def repo(self, name: str) -> Path:
        path = self.root / name
        self.git("init", "-q", str(path))
        self.git("-C", str(path), "commit", "-q", "--allow-empty", "-m", "init")
        return path

    def worktree(self, repo: Path, path: Path, *, days_ago: float = 0, detach: bool = False) -> Path:
        args = ["-C", str(repo), "worktree", "add", "-q"]
        args += ["--detach", str(path)] if detach else ["-b", path.name, str(path)]
        self.git(*args, days_ago=days_ago)
        return path

    def run(self, *args: str, scan_root: Path | None = None) -> subprocess.CompletedProcess:
        cmd = [sys.executable, "-I", str(SCRIPT), "--scan-root", str(scan_root or self.root), *args]
        return subprocess.run(cmd, env=self.env, capture_output=True, text=True)

    def commit(self, checkout: Path, files: dict[str, str], message: str = "change") -> None:
        for rel, content in files.items():
            path = checkout / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.git("-C", str(checkout), "add", "-A")
        self.git("-C", str(checkout), "commit", "-q", "-m", message)

    def rules(self, text: str) -> list[str]:
        """Every rule line of the managed block, comments left out."""
        inside, out = False, []
        for line in text.splitlines():
            if line.startswith("# --- BEGIN managed"):
                inside = True
            elif line.startswith("# --- END managed"):
                inside = False
            elif inside and line and not line.startswith("#"):
                out.append(line)
        return out

    def entries(self, text: str) -> list[str]:
        inside, out = False, []
        for line in text.splitlines():
            if line.startswith("# --- BEGIN managed"):
                inside = True
            elif line.startswith("# --- END managed"):
                inside = False
            elif inside and line.startswith("!"):
                out.append(line[1:].rstrip("/"))
        return out

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


class SelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        f = cls.f = Fixture()
        app_a = f.repo("app-a")
        f.worktree(app_a, f.root / "app-a-old", days_ago=5)
        f.worktree(app_a, f.root / "app-a-new", days_ago=1)
        # Newer than app-a-new, but each is excluded for its own reason.
        f.worktree(app_a, f.root / "app-a-detached", detach=True)
        (app_a / ".claude" / "worktrees").mkdir(parents=True)
        f.worktree(app_a, app_a / ".claude" / "worktrees" / "nested")
        (f.root / "fleet").mkdir()
        f.worktree(app_a, f.root / "fleet" / "app-a-boxed")
        gone = f.worktree(app_a, f.root / "app-a-gone")
        shutil.rmtree(gone)

        app_b = f.repo("app-b")
        f.worktree(app_b, f.root / "app-b-idle", days_ago=30)

        shared_lib = f.repo("shared-lib")
        # Different name: only git can tie this worktree to shared-lib.
        f.worktree(shared_lib, f.root / "zz-library-work", days_ago=2)

        delta = f.repo("delta")  # not re-included, so never consulted
        f.worktree(delta, f.root / "delta-work")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.f.cleanup()

    def test_dry_run_picks_one_active_flat_worktree_per_canonical(self) -> None:
        r = self.f.run("--dry-run", "--explain")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.f.entries(r.stdout), ["app-a-new", "zz-library-work"])
        for reason in ("detached", "nested", "missing", "idle"):
            self.assertIn(reason, r.stderr)
        self.assertNotIn("delta", r.stdout + r.stderr)

    def test_dry_run_writes_nothing(self) -> None:
        before = (self.f.root / ".graphifyignore").read_bytes()
        self.f.run("--dry-run")
        self.assertEqual((self.f.root / ".graphifyignore").read_bytes(), before)

    def test_max_age_admits_older_worktrees(self) -> None:
        r = self.f.run("--dry-run", "--max-age-days", "60")
        self.assertEqual(self.f.entries(r.stdout), ["app-a-new", "app-b-idle", "zz-library-work"])

    def test_commit_makes_a_worktree_the_most_recent(self) -> None:
        f = Fixture()
        try:
            repo = f.repo("app-a")
            f.worktree(repo, f.root / "app-a-a", days_ago=3)
            b = f.worktree(repo, f.root / "app-a-b", days_ago=2)
            self.assertEqual(f.entries(f.run("--dry-run").stdout), ["app-a-b"])
            # A commit appends to the reflog without rewriting the HEAD file.
            f.git("-C", str(f.root / "app-a-a"), "commit", "-q", "--allow-empty", "-m", "work")
            self.assertEqual(f.entries(f.run("--dry-run").stdout), ["app-a-a"])
            self.assertTrue(b.exists())
        finally:
            f.cleanup()


HOUR = 1 / 24  # in days, for days_ago


class HysteresisTests(unittest.TestCase):
    """The listed worktree keeps its place until a rival is clearly more recent."""

    def setUp(self) -> None:
        f = self.f = Fixture()
        self.app_a = f.repo("app-a")
        f.repo("app-b")
        f.repo("shared-lib")

    def tearDown(self) -> None:
        self.f.cleanup()

    def list_(self, *names: str) -> None:
        block = "".join(f"!{n}/\n" for n in names)
        text = IGNORE_TEMPLATE.replace("!stale-entry/\n", block)
        (self.f.root / ".graphifyignore").write_text(text, encoding="utf-8", newline="\n")

    def pick(self, *args: str) -> list[str]:
        r = self.f.run("--dry-run", "--explain", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.stderr = r.stderr
        return self.f.entries(r.stdout)

    def test_rival_within_the_margin_does_not_displace_the_listed_worktree(self) -> None:
        self.f.worktree(self.app_a, self.f.root / "app-a-a", days_ago=2 * HOUR)
        self.f.worktree(self.app_a, self.f.root / "app-a-b", days_ago=1.5 * HOUR)
        self.list_("app-a-a")
        self.assertEqual(self.pick(), ["app-a-a"])
        self.assertIn("kept: app-a-b", self.stderr)
        # Without an incumbent the most recent one wins as before.
        self.list_()
        self.assertEqual(self.pick(), ["app-a-b"])

    def test_rival_beyond_the_margin_takes_over(self) -> None:
        self.f.worktree(self.app_a, self.f.root / "app-a-a", days_ago=3 * HOUR)
        self.f.worktree(self.app_a, self.f.root / "app-a-b", days_ago=1 * HOUR)
        self.list_("app-a-a")
        self.assertEqual(self.pick(), ["app-a-b"])

    def test_margin_can_be_set_by_environment_or_option(self) -> None:
        self.f.worktree(self.app_a, self.f.root / "app-a-a", days_ago=2 * HOUR)
        self.f.worktree(self.app_a, self.f.root / "app-a-b", days_ago=1.5 * HOUR)
        self.list_("app-a-a")
        self.assertEqual(self.pick("--switch-margin-min", "10"), ["app-a-b"])
        self.f.env["GRAPHIFY_WORKTREE_SWITCH_MARGIN_MIN"] = "10"
        try:
            self.assertEqual(self.pick(), ["app-a-b"])
        finally:
            del self.f.env["GRAPHIFY_WORKTREE_SWITCH_MARGIN_MIN"]

    def test_ineligible_listed_worktree_is_replaced_at_once(self) -> None:
        a = self.f.worktree(self.app_a, self.f.root / "app-a-a", days_ago=2 * HOUR)
        self.f.worktree(self.app_a, self.f.root / "app-a-b", days_ago=1.9 * HOUR)
        self.list_("app-a-a")
        self.assertEqual(self.pick(), ["app-a-a"])
        # Detaching is fresh activity, but a detached worktree is not eligible.
        self.f.git("-C", str(a), "checkout", "-q", "--detach")
        self.assertEqual(self.pick(), ["app-a-b"])
        # Nor is one that is gone, however recently it was listed.
        self.f.git("-C", str(a), "checkout", "-q", "app-a-a")
        self.assertEqual(self.pick(), ["app-a-a"])
        shutil.rmtree(a)
        self.assertEqual(self.pick(), ["app-a-b"])


class WriteTests(unittest.TestCase):
    def setUp(self) -> None:
        f = self.f = Fixture()
        app_a = f.repo("app-a")
        f.worktree(app_a, f.root / "app-a-work", days_ago=1)
        f.repo("app-b")
        f.repo("shared-lib")
        self.ignore = f.root / ".graphifyignore"

    def tearDown(self) -> None:
        self.f.cleanup()

    def test_write_replaces_only_the_block_and_is_idempotent(self) -> None:
        r = self.f.run("--write")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+app-a-work -stale-entry", r.stdout)
        first = self.ignore.read_bytes()
        text = first.decode()
        self.assertEqual(self.f.entries(text), ["app-a-work"])
        self.assertTrue(text.startswith(IGNORE_TEMPLATE.split("# --- BEGIN")[0]))
        r = self.f.run("--write")
        self.assertIn("unchanged", r.stdout)
        self.assertEqual(self.ignore.read_bytes(), first)

    def test_marker_written_only_on_change(self) -> None:
        out = self.f.root / "graphify-out"
        out.mkdir()
        marker = out / ".worktree_list_changed"
        self.f.run("--write")
        self.assertIn("+app-a-work", marker.read_text())
        marker.unlink()
        self.f.run("--write")
        self.assertFalse(marker.exists())

    def test_removed_worktree_drops_out(self) -> None:
        self.f.run("--write")
        shutil.rmtree(self.f.root / "app-a-work")
        r = self.f.run("--write")
        self.assertIn("-app-a-work", r.stdout)
        self.assertEqual(self.f.entries(self.ignore.read_text()), [])

    def test_output_leaves_the_live_file_alone(self) -> None:
        before = self.ignore.read_bytes()
        out = self.f.tmp / "copy.graphifyignore"
        r = self.f.run("--write", "--output", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ignore.read_bytes(), before)
        self.assertEqual(self.f.entries(out.read_text()), ["app-a-work"])
        self.assertFalse((self.f.root / "graphify-out").exists())

    def test_crlf_file_keeps_crlf(self) -> None:
        self.ignore.write_bytes(IGNORE_TEMPLATE.replace("\n", "\r\n").encode())
        self.f.run("--write")
        data = self.ignore.read_bytes()
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))
        self.assertEqual(self.f.entries(data.decode()), ["app-a-work"])

    def test_missing_block_is_appended(self) -> None:
        self.ignore.write_text(IGNORE_TEMPLATE.split("# --- BEGIN")[0].rstrip("\n"), encoding="utf-8")
        self.f.run("--write")
        text = self.ignore.read_text()
        self.assertEqual(self.f.entries(text), ["app-a-work"])
        self.assertIn("**/*.g.i.cs\n\n# --- BEGIN managed", text)

    def test_malformed_markers_refuse_to_write(self) -> None:
        broken = IGNORE_TEMPLATE.replace("# --- END managed worktrees ---\n", "")
        self.ignore.write_text(broken, encoding="utf-8")
        before = self.ignore.read_bytes()
        r = self.f.run("--write")
        self.assertEqual(r.returncode, 1)
        self.assertIn("malformed", r.stderr)
        self.assertEqual(self.ignore.read_bytes(), before)

    def test_template_supplies_the_hand_written_part(self) -> None:
        template = self.f.tmp / "template"
        template.write_text(IGNORE_TEMPLATE.replace("**/.git/", "**/.git/\n**/new-rule/"), encoding="utf-8")
        self.f.run("--write", "--template", str(template))
        text = self.ignore.read_text()
        self.assertIn("**/new-rule/", text)
        self.assertEqual(self.f.entries(text), ["app-a-work"])

    def test_explicit_template_replaces_a_malformed_live_block(self) -> None:
        self.ignore.write_text(
            IGNORE_TEMPLATE.replace("# --- END managed worktrees ---\n", ""),
            encoding="utf-8",
        )
        template = self.f.tmp / "template"
        template.write_text(IGNORE_TEMPLATE, encoding="utf-8")
        r = self.f.run("--write", "--template", str(template))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("live managed block is malformed", r.stderr)
        text = self.ignore.read_text()
        self.assertEqual(self.f.entries(text), ["app-a-work"])
        self.assertIn("# --- END managed worktrees ---", text)

    def test_hook_environment_does_not_redirect_git(self) -> None:
        # Hooks run with GIT_DIR set for the repo that fired them.
        self.f.env["GIT_DIR"] = str(self.f.root / "app-b" / ".git")
        try:
            r = self.f.run("--dry-run")
        finally:
            del self.f.env["GIT_DIR"]
        self.assertEqual(self.f.entries(r.stdout), ["app-a-work"])


class ScopeTests(unittest.TestCase):
    """--scope changed narrows a listed worktree to what its branch changed."""

    BASE = {
        "README.md": "readme\n",
        "app-a.sln": "sln\n",
        "src/app/app.csproj": "<Project/>\n",
        "src/app/Program.cs": "class Program {}\n",
        "src/app/Deep/Util.cs": "class Util {}\n",
        "src/lib/lib.csproj": "<Project/>\n",
        "src/lib/Lib.cs": "class Lib {}\n",
        "docs/guide/intro.md": "intro\n",
        "old/legacy.py": "x = 0\n",
        "build/ci.ps1": "echo ci\n",
    }

    def setUp(self) -> None:
        f = self.f = Fixture()
        self.repo = f.repo("app-a")
        f.commit(self.repo, self.BASE, "base")
        self.wt = f.worktree(self.repo, f.root / "app-a-work")
        f.repo("app-b")
        f.repo("shared-lib")

    def tearDown(self) -> None:
        self.f.cleanup()

    def scoped(self, *args: str) -> list[str]:
        r = self.f.run("--dry-run", "--explain", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.stderr = r.stderr
        return self.f.rules(r.stdout)

    def test_default_and_full_scope_list_the_whole_worktree(self) -> None:
        self.f.commit(self.wt, {"src/app/Program.cs": "class Program { }\n"})
        self.assertEqual(self.scoped(), ["!app-a-work/"])
        self.assertEqual(self.scoped("--scope", "full"), ["!app-a-work/"])

    def test_changed_entries_are_opened_level_by_level(self) -> None:
        shutil.rmtree(self.wt / "old")  # a deleted folder leaves nothing to index
        self.f.commit(self.wt, {"src/app/Deep/Util.cs": "class Util { int x; }\n",
                                "docs/guide/intro.md": "new intro\n",
                                "README.md": "new readme\n"})
        # Uncommitted work counts too: an edit and an untracked file.
        (self.wt / "src" / "lib" / "Lib.cs").write_text("class Lib { int y; }\n", encoding="utf-8")
        (self.wt / "tools").mkdir()
        (self.wt / "tools" / "new.py").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(self.scoped("--scope", "changed"), [
            "!app-a-work/",
            "/app-a-work/*",
            "!/app-a-work/README.md",
            "!/app-a-work/docs/",
            "!/app-a-work/src/",
            "/app-a-work/src/*",
            "!/app-a-work/src/app/",
            "!/app-a-work/src/lib/",
            "!/app-a-work/tools/",
        ])
        self.assertIn("scope: changed, 5 changed entries", self.stderr)

    def test_falls_back_to_the_whole_worktree(self) -> None:
        start = self.f.git("-C", str(self.wt), "rev-parse", "HEAD").strip()
        cases = [
            ("no changes", {}),
            # The hand-written **/build/ rule excludes the canonical's copy too.
            ("no indexable changes", {"build/ci.ps1": "echo changed\n"}),
            ("root build file app-a.sln changed", {"app-a.sln": "sln 2\n", "src/app/Program.cs": "//\n"}),
            ("51 changed entries, over 50", {f"area{i:02d}/f.py": "x = 1\n" for i in range(51)}),
        ]
        for reason, files in cases:
            with self.subTest(reason):
                self.f.git("-C", str(self.wt), "reset", "-q", "--hard", start)
                if files:
                    self.f.commit(self.wt, files)
                self.assertEqual(self.scoped("--scope", "changed"), ["!app-a-work/"])
                self.assertIn(f"scope: full, {reason}", self.stderr)

    def test_base_is_the_default_branch_as_origin_names_it(self) -> None:
        # The canonical clone lags origin, which has moved on in upstream/.
        f = self.f
        f.git("-C", str(self.repo), "checkout", "-q", "-b", "upstream")
        f.commit(self.repo, {"upstream/u.py": "u = 1\n"}, "upstream work")
        f.git("-C", str(self.repo), "update-ref", "refs/remotes/origin/main", "HEAD")
        f.git("-C", str(self.repo), "checkout", "-q", "main")
        f.git("-C", str(self.wt), "reset", "-q", "--hard", "refs/remotes/origin/main")
        f.commit(self.wt, {"src/app/Program.cs": "class Program { }\n"})
        # Without origin/HEAD the canonical's own HEAD is the base.
        self.assertIn("!/app-a-work/upstream/", self.scoped("--scope", "changed"))
        f.git("-C", str(self.repo), "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        rules = self.scoped("--scope", "changed")
        self.assertNotIn("!/app-a-work/upstream/", rules)
        self.assertIn("!/app-a-work/src/app/", rules)

    def test_local_yaml_sets_the_scope_and_the_option_overrides_it(self) -> None:
        self.f.commit(self.wt, {"src/app/Program.cs": "class Program { }\n"})
        yaml = self.f.home / "ai" / "local.yaml"
        yaml.parent.mkdir()
        yaml.write_text("graphify:\n  scan_root: /elsewhere\n  worktree_scope: changed  # narrow\n",
                        encoding="utf-8")
        self.assertIn("!/app-a-work/src/app/", self.scoped())
        self.assertEqual(self.scoped("--scope", "full"), ["!app-a-work/"])
        yaml.write_text("graphify:\n  worktree_scope: partial\n", encoding="utf-8")
        r = self.f.run("--dry-run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("worktree_scope is 'partial'", r.stderr)

    def test_write_is_idempotent_and_follows_the_scope(self) -> None:
        ignore = self.f.root / ".graphifyignore"
        self.f.commit(self.wt, {"src/app/Program.cs": "class Program { }\n"})
        self.assertIn("+app-a-work", self.f.run("--write", "--scope", "changed").stdout)
        first = ignore.read_bytes()
        self.assertIn("unchanged", self.f.run("--write", "--scope", "changed").stdout)
        self.assertEqual(ignore.read_bytes(), first)
        # Work in another project widens the scope; the listed worktree stays.
        self.f.commit(self.wt, {"src/lib/Lib.cs": "class Lib { }\n"})
        r = self.f.run("--write", "--scope", "changed")
        self.assertIn("worktree scope or block format changed", r.stdout)
        self.assertIn("!/app-a-work/src/lib/", self.f.rules(ignore.read_text()))

    @unittest.skipUnless(importlib.util.find_spec("graphify"), "graphify is not importable here")
    def test_graphify_indexes_only_the_scope(self) -> None:
        from graphify.detect import detect

        self.f.commit(self.wt, {"src/app/Program.cs": "class Program { void M() {} }\n"})
        self.assertEqual(self.f.run("--write", "--scope", "changed").returncode, 0)
        root = self.f.root.resolve()
        found = sorted(Path(p).resolve().relative_to(root).as_posix()
                       for files in detect(root)["files"].values() for p in files)
        in_worktree = [p for p in found if p.startswith("app-a-work/")]
        self.assertIn("app-a-work/src/app/Program.cs", in_worktree)
        self.assertTrue(all(p.startswith("app-a-work/src/app/") for p in in_worktree), in_worktree)
        self.assertIn("app-a/src/lib/Lib.cs", found)


if __name__ == "__main__":
    unittest.main(verbosity=2)
