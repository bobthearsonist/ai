#!/usr/bin/env python3
"""Registry-driven hook that checks tool calls against the resource coordinator.

A per-machine registry lists shared resources and the command patterns that
act on them. Before a matching tool call runs, the guard checks the coordinator
ledger for the access each matched rule requires from the calling harness session:

  claim   (Guard mode)  an exclusive claim on the resource and everything it contains
  holder  (Turn mode)   an active runtime use or the prepared turn on the target
  route   (Turn mode)   the prepared turn on the target (rebuild and deploy)
  deny    (Turn mode)   never; the coordinator's adapter performs this action
  ask     (any)         the user's approval: Claude Code shows a permission prompt

A rule can also depend on the ledger's registered targets: it applies when the
command names a registered target, and otherwise allows, asks or denies.

Without that access it denies the call once, naming every key or target the
command needs. A `claim` rule lets the identical command through when it is
retried soon after a denial and nobody else holds the resource, so a false match
costs one retry; `strict`, `holder`, `route` and `deny` rules deny until the
access is held.

Subcommands:
  pre-tool     PreToolUse hook: JSON on stdin, decision JSON on stdout.
  session-end  SessionEnd hook: cancel queued requests, release uses and manual claims, leave.
  check        Show which registry rules a command would trigger.
  validate     Check the registry and exit non-zero on errors.
  status       Show live sessions, claims, runtime and any recovery commands (read-only).
  report       Summarise the guard log, including shadow-mode agreement with a reference guard.

Shadow mode ("shadow" in the registry, or RESOURCE_GUARD_SHADOW=1) evaluates every call
and logs the decision, optionally next to a reference guard's decision, but enforces
nothing. Use it to compare this guard with another before switching over.

Design rules:
  - No registry file means no rules and no effect.
  - Never create the coordinator root: the ledger is read only when state.json exists.
  - Fail open: when the guard, the registry or the ledger read fails, allow the call and say so.
  - Never acquire access on the session's behalf: nothing could guarantee the release.
"""
from __future__ import annotations

import argparse
import glob
import shlex
import signal
import stat
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
COORDINATOR = HERE / "resource_room.py"
DEFAULT_REGISTRY = Path.home() / ".config" / "agents-local" / "resource-coordination" / "registry.json"
DEFAULT_ROOT = Path.home() / ".resource-rooms"
DEFAULT_LOG = Path.home() / ".local" / "state" / "resource-coordination" / "guard.log"
LEDGER_TIMEOUT = 6
RETRY_WINDOW = 600          # seconds a denied command may be retried
MARKER_MAX_AGE = 86400      # markers older than this are deleted
MODES = ("claim", "holder", "route", "deny", "ask")
SCHEMA_VERSION = 1
TOP_KEYS = {"version", "root", "log", "ignore", "include", "shadow", "resources"}
FRAGMENT_KEYS = {"version", "resources", "ignore"}
RESOURCE_KEYS = {"key", "mode", "target", "contains", "ambient", "why", "message", "rules"}
RULE_KEYS = {"id", "tool", "all", "none", "scope", "mode", "strict", "target", "message", "reason",
             "registered", "unreadable", "requires_ledger"}
REGISTERED_KEYS = {"provider", "fields", "capture", "capture_all", "default", "opaque", "opaque_always",
                   "otherwise", "any_target", "args_after"}
FIELD_KEYS = {"path", "match", "template", "strip"}
POLICIES = ("allow", "ask", "deny")
LOG_MAX_BYTES = 5 * 1024 * 1024
FRAGMENT_MAX_BYTES = 256 * 1024
MATCH_BUDGET = 4  # seconds for all pattern matching in one call; then fail open
# Inputs that make an exponentially backtracking pattern stall; a pattern that takes longer
# than PROBE_BUDGET on any of them is rejected. Safe patterns finish in microseconds.
PROBES = ("a " * 26 + "!", "ab" * 40 + "!", " -a" * 26 + " !", "-" * 60 + "!", "x" * 4000)
PROBE_BUDGET = 0.25
FLAGS = re.IGNORECASE | re.DOTALL
COORDINATOR_CALL = re.compile(
    r"""^\s*["']?(?:[^"'\s]*[/\\])?(?:python[\d.]*|py)(?:\.exe)?["']?(?:\s+-\S+)*\s+["']?[^"'\s]*resource_room\.py\b""",
    FLAGS)
CD = re.compile(r"""^\s*(?:cd|pushd)(?:\s+-[LPe@]+|\s+--)*\s+(?P<path>"[^"]*"|'[^']*'|[^\s<>]+)(?:\s+\d?[<>]{1,2}&?\s*\S+)*\s*$""")


class RegistryError(ValueError):
    pass


class MatchTimeout(Exception):
    pass


class Rule:
    def __init__(self, resource: dict, rule: dict):
        self.resource = resource
        self.rule = rule
        self.id = rule["id"]
        self.mode = rule.get("mode") or ("holder" if resource.get("mode") == "turn" else "claim")
        self.strict = rule.get("strict", self.mode != "claim")
        self.keys = [resource["key"], *resource.get("contains", [])]
        self.target = rule.get("target") or resource.get("target")
        self.registered = rule.get("registered")
        self.unreadable = rule.get("unreadable", "allow")
        self.requires_ledger = rule.get("requires_ledger", False)


# Registry ------------------------------------------------------------------

def registry_path() -> Path:
    override = os.environ.get("RESOURCE_COORDINATION_REGISTRY")
    return Path(override).expanduser() if override else DEFAULT_REGISTRY


def validate_registry(registry, allowed_top=TOP_KEYS) -> list[str]:
    try:
        return _validate(registry, allowed_top)
    except Exception as error:  # A malformed shape is an error, never a crash.
        return [f"malformed registry ({type(error).__name__}: {error})"]


def _patterns(value, where: str, errors: list) -> list[str]:
    """A pattern list: strings only, compiled, and free of nested quantifiers."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        errors.append(f"{where}: expected a list of pattern strings")
        return []
    for pattern in value:
        try:
            re.compile(pattern)
        except re.error as error:
            errors.append(f"{where} pattern {pattern!r}: {error}")
        if backtracks(pattern):
            errors.append(f"{where} pattern {pattern!r}: backtracks exponentially on long input")
    return value


def backtracks(pattern: str) -> bool:
    """Run the pattern against worst-case probes under a short timer (POSIX main thread)."""
    if not hasattr(signal, "setitimer"):
        return False
    try:
        compiled = re.compile(pattern, FLAGS)
    except re.error:
        return False

    def expired(*_):
        raise MatchTimeout()
    try:
        previous = signal.signal(signal.SIGALRM, expired)
    except ValueError:
        return False
    try:
        for probe in PROBES:
            signal.setitimer(signal.ITIMER_REAL, PROBE_BUDGET)
            try:
                compiled.search(probe)
            except MatchTimeout:
                return True
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
        return False
    finally:
        signal.signal(signal.SIGALRM, previous)


def _validate(registry, allowed_top) -> list[str]:
    errors = []
    if not isinstance(registry, dict) or not isinstance(registry.get("resources"), list):
        return ["expected an object with a 'resources' list"]
    if registry.get("version", SCHEMA_VERSION) != SCHEMA_VERSION:
        errors.append(f"version {registry.get('version')} is not supported (this guard reads {SCHEMA_VERSION})")
    errors += [f"unknown key {k!r}" for k in sorted(set(registry) - allowed_top)]
    keys, ids = set(), set()
    _patterns(registry.get("ignore", []), "ignore", errors)
    if not isinstance(registry.get("include", []), list) or not all(
            isinstance(p, str) for p in registry.get("include", [])):
        errors.append("include: expected a list of glob strings")
    for resource in registry["resources"]:
        if not isinstance(resource, dict):
            errors.append(f"resource is not an object: {resource!r}")
            continue
        key = resource.get("key")
        if not isinstance(resource.get("rules", []), list) or not isinstance(resource.get("contains", []), list):
            errors.append(f"{key}: rules and contains must be lists")
            continue
        if not key or not isinstance(key, str):
            errors.append(f"resource without a key: {resource}")
            continue
        if key.casefold() in keys:
            errors.append(f"{key}: duplicate key")
        keys.add(key.casefold())
        errors += [f"{key}: unknown key {k!r}" for k in sorted(set(resource) - RESOURCE_KEYS)]
        if resource.get("mode", "guard") not in ("guard", "turn"):
            errors.append(f"{key}: mode must be guard or turn")
        for rule in resource.get("rules", []):
            if not isinstance(rule, dict):
                errors.append(f"{key}: rule is not an object")
                continue
            rid = rule.get("id")
            if not rid or not isinstance(rid, str):
                errors.append(f"{key}: rule without an id")
                continue
            if rid in ids:
                errors.append(f"{rid}: duplicate rule id")
            ids.add(rid)
            errors += [f"{rid}: unknown key {k!r}" for k in sorted(set(rule) - RULE_KEYS)]
            mode = rule.get("mode") or ("holder" if resource.get("mode") == "turn" else "claim")
            if mode not in MODES:
                errors.append(f"{rid}: unknown mode {mode!r}")
            if mode in ("holder", "route") and not (rule.get("target") or resource.get("target")):  # "*" = any
                errors.append(f"{rid}: {mode} rules need a target")
            if rule.get("unreadable", "allow") not in POLICIES:
                errors.append(f"{rid}: unreadable must be one of {POLICIES}")
            condition = rule.get("registered")
            if condition is not None:
                if not isinstance(condition, dict) or not isinstance(condition.get("fields", []), list):
                    errors.append(f"{rid}: registered needs an object with a 'fields' list")
                else:
                    errors += [f"{rid}: registered: unknown key {k!r}" for k in sorted(set(condition) - REGISTERED_KEYS)]
                    for field in condition.get("fields", []):
                        if isinstance(field, dict):
                            errors += [f"{rid}: registered field: unknown key {k!r}"
                                       for k in sorted(set(field) - FIELD_KEYS)]
                            if field.get("match", "equals") not in ("equals", "prefix"):
                                errors.append(f"{rid}: registered field match must be equals or prefix")
                        elif not isinstance(field, str):
                            errors.append(f"{rid}: registered fields must be strings or objects")
                    if condition.get("otherwise", "ask") not in POLICIES:
                        errors.append(f"{rid}: registered.otherwise must be one of {POLICIES}")
                    for field in ("capture", "opaque", "args_after"):
                        if condition.get(field) is not None:
                            _patterns(condition[field], f"{rid}: registered.{field}", errors)
            if "tool" in rule and not isinstance(rule["tool"], str):
                errors.append(f"{rid}: tool must be a pattern string")
            elif "tool" in rule:
                _patterns(rule["tool"], f"{rid}: tool", errors)
            for field in ("all", "none"):
                if field in rule:
                    if isinstance(rule[field], str):
                        errors.append(f"{rid}: {field} must be a list of patterns, not a string")
                    else:
                        _patterns(rule[field], f"{rid}: {field}", errors)
    for resource in registry["resources"]:
        for child in resource.get("contains", []):
            if child.casefold() not in keys:
                errors.append(f"{resource.get('key')}: contains unknown key {child}")
    return errors


def load_registry() -> dict | None:
    path = registry_path()
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as handle:
        try:
            registry = json.load(handle)
        except json.JSONDecodeError as error:
            raise RegistryError(f"{path}: {error}") from error
    errors = validate_registry(registry)
    if errors:
        raise RegistryError(f"{path}: " + "; ".join(errors))
    registry["_skipped"] = []
    for candidates in fragment_paths(path, registry):
        for fragment in candidates:
            problem = merge_fragment(registry, fragment)
            if not problem:
                break
            registry["_skipped"].append(f"{fragment}: {problem}")
    return registry


def read_fragment(fragment: Path) -> dict:
    """Read a fragment only if it is a small regular file, so a FIFO, a device or a huge file
    cannot hang or exhaust the hook."""
    info = fragment.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular file")
    if info.st_size > FRAGMENT_MAX_BYTES:
        raise ValueError(f"larger than {FRAGMENT_MAX_BYTES} bytes")
    data = json.loads(fragment.read_bytes().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("expected an object")
    return data


def merge_fragment(registry: dict, fragment: Path) -> str | None:
    """Add one fragment's resources, or return why it was skipped. Never raises."""
    try:
        return _merge_fragment(registry, fragment)
    except Exception as error:
        return f"{type(error).__name__}: {error}"


def _merge_fragment(registry: dict, fragment: Path) -> str | None:
    """Its rule ids are prefixed with the fragment's name and its `ignore` patterns apply to
    its own rules only, so a broken fragment is skipped and the rest keeps working."""
    extra = read_fragment(fragment)
    errors = validate_registry(extra, FRAGMENT_KEYS)
    if errors:
        return "; ".join(errors)
    prefix = fragment.stem if fragment.parent.name == "registry.d" else fragment.parent.name
    local_ignore = list(extra.get("ignore", []))
    resources = json.loads(json.dumps(extra["resources"]))
    for resource in resources:
        for rule in resource.get("rules", []):
            rule["id"] = f"{prefix}/{rule['id']}"
            rule["none"] = list(rule.get("none", [])) + local_ignore
    candidate = dict(registry, resources=list(registry["resources"]) + resources)
    candidate.pop("_skipped", None)
    errors = validate_registry(candidate)
    if errors:
        return "; ".join(errors)
    registry["resources"] = candidate["resources"]
    return None


def natural_key(text: str) -> list:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


def fragment_paths(path: Path, registry: dict) -> list[list[Path]]:
    """Registry fragments as groups of candidates: each *.json in registry.d beside the
    registry is its own group; each "include" glob is one group, newest match first, so a
    versioned plugin cache resolves to one copy and falls back when the newest is invalid.
    A relative glob resolves against the registry's folder, never the session's."""
    groups = [[p] for p in sorted((path.parent / "registry.d").glob("*.json"))]
    for pattern in registry.get("include", []):
        pattern = os.path.expanduser(pattern)
        if not os.path.isabs(pattern):
            pattern = str(path.parent / pattern)
        matches = sorted(glob.glob(pattern), key=natural_key, reverse=True)
        if matches:
            groups.append([Path(m) for m in matches])
    return groups


def root_path(registry: dict) -> Path:
    override = os.environ.get("RESOURCE_ROOMS_ROOT")
    return Path(override or registry.get("root") or DEFAULT_ROOT).expanduser()


# Matching ------------------------------------------------------------------

# How a command string is read. POSIX shells (the default) and PowerShell disagree on what
# quotes and escapes mean, and so on which substitutions actually run:
#   POSIX       $(...), `...`, <(...) and >(...) run unquoted, inside "..." and in a heredoc
#               whose delimiter is unquoted; not inside '...' or $'...', after a backslash, or
#               in a heredoc with a quoted delimiter (<<'EOF', <<"EOF", <<\EOF).
#   PowerShell  $(...) runs unquoted, inside "..." and in @"..."@ here-strings; not inside '...'
#               or @'...'@. @(...) runs unquoted only. A backtick is its escape character, never
#               a substitution.
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash", "mksh"})
POWERSHELLS = frozenset({"pwsh", "powershell"})
HEREDOC = re.compile(r"""<<-?[ \t]*(?:(?P<q>['"])(?P<quoted>[A-Za-z_][\w-]*)(?P=q)"""
                     r"""|(?P<escaped>\\)?(?P<tag>[A-Za-z_][\w-]*))""")
HERE_STRING = re.compile(r"""@(["'])[ \t]*\r?\n""")
UNESCAPE = re.compile(r"\\([$`\\])")  # what a backslash still escapes in a heredoc body or backticks
# The quote-blind reading, kept for text whose quotes never close: judging too much there
# beats missing a command.
SUBSTITUTION = re.compile(r"[$<>]\(([^()]*)\)|`([^`]*)`")
MAX_NESTING = 32  # deeper substitutions are read quote-blind, which keeps the recursion bounded


class CommandReader:
    """Reads one command string into the parts the guard judges (see split_command)."""

    def __init__(self, text: str, powershell: bool = False, level: int = 0):
        self.text, self.powershell, self.level = text, powershell, level
        self.escape = "`" if powershell else "\\"
        self.openers = "$@" if powershell else "$<>"  # before "(": a command runs inside

    def nested(self, text: str | None = None, powershell: bool | None = None) -> "CommandReader":
        return CommandReader(self.text if text is None else text,
                             self.powershell if powershell is None else powershell, self.level + 1)

    def parts(self) -> list[str]:
        return self.read(0)[0]

    def read(self, i: int, closer: bool = False) -> tuple[list[str], int]:
        """Read commands from i to the end, or with `closer` to the unquoted `)` that ends a
        substitution. Returns the raw parts in judging order, each followed by the parts of the
        substitutions it contains, and the index after the closer."""
        text, n = self.text, len(self.text)
        if self.level > MAX_NESTING:
            # Too deep to read exactly: end at the closer without recursing, so the enclosing
            # levels resume in step, and judge that stretch quote-blind as one part plus its
            # fragments and its innermost substitutions.
            j = self.closing_paren(i) if closer else n
            chunk = text[i:j]
            parts = [chunk, *re.split(r"[;&|\n]", chunk), *self.blind(chunk)]
            return parts, (j + 1 if closer and j < n else j)
        out, line, heredocs, current, inner, depth = [], [], [], [], [], 0

        def flush():
            line.append(len(out))  # the line's own parts, which its heredoc bodies fold into
            out.append("".join(current))
            out.extend(inner)
            current.clear()
            inner.clear()

        while i < n:
            char, after = text[i], text[i + 1:i + 2]
            if char == self.escape:
                if after == "\n" or text[i + 1:i + 3] == "\r\n":
                    i += 2 if after == "\n" else 3  # line continuation
                    continue
                current.append(text[i:i + 2])
                i += 2
            elif char in "'\"" or (char == "@" and self.powershell and HERE_STRING.match(text, i)):
                end = self.quoted(i, current, inner)
                if end is None:  # never closes: judge the rest as the quote-blind reader did
                    current.append(text[i:])
                    inner.extend(self.blind(text[i:]))
                    i = n
                else:
                    current.append(text[i:end])
                    i = end
            elif char == "`" and not self.powershell:
                found, end = self.backtick(i)
                inner.extend(found)
                current.append(text[i:end])
                i = end
            elif after == "(" and char in self.openers:
                found, end = self.nested().read(i + 2, closer=True)
                inner.extend(found)
                current.append(text[i:end])
                i = end
            elif char == "#" and (not current or current[-1][-1:].isspace()):
                end = text.find("\n", i)
                i = n if end < 0 else end
            elif char == "<" and not self.powershell and text.startswith("<<<", i):
                current.append("<<<")
                i += 3
            elif char == "<" and not self.powershell and (opener := HEREDOC.match(text, i)):
                heredocs.append((opener.group("quoted") or opener.group("tag"),
                                 bool(opener.group("q") or opener.group("escaped"))))
                i = opener.end()
            elif char == ")" and closer and not depth:
                flush()
                return out, i + 1
            elif char == "\n":
                flush()
                i = self.heredoc_bodies(i + 1, heredocs, out, line) if heredocs else i + 1
                heredocs.clear()
                line.clear()
            elif char in ";&|" and not ((char != ";" and current and current[-1] in ("<", ">"))
                                        or (char == "&" and after == ">")):  # >& <& >| &> redirect
                flush()
                i += 1
            else:
                depth = depth + 1 if char == "(" else max(0, depth - 1) if char == ")" else depth
                current.append(char)
                i += 1
        flush()
        return out, n

    def quoted(self, i: int, current: list, inner: list) -> int | None:
        """Read the quoted string at i and return the index after it, or None when it never
        closes. The parts of substitutions that run inside it are added to inner."""
        text, quote = self.text, self.text[i]
        if quote == "@":  # a PowerShell here-string ends at a line that starts with "@ or '@
            opened = HERE_STRING.match(text, i)
            close = text.find("\n" + opened.group(1) + "@", opened.end() - 1)
            if close < 0:
                return None
            if opened.group(1) == '"':
                inner.extend(self.nested(text[opened.end():close]).expansions()[0])
            return close + 3
        if quote == "'":
            if not self.powershell and current and current[-1] == "$":  # $'...' takes escapes
                j = i + 1
                while j < len(text) and text[j] != "'":
                    j += 2 if text[j] == "\\" else 1
                return j + 1 if j < len(text) else None
            close = text.find("'", i + 1)
            return None if close < 0 else close + 1
        found, end = self.expansions(i + 1, '"')
        if end is not None:
            inner.extend(found)
        return end

    def expansions(self, i: int = 0, terminator: str | None = None) -> tuple[list[str], int | None]:
        """The parts of the substitutions that run in double-quoted text from i to the
        terminator, or in a heredoc body or here-string (no terminator) to the end. Returns
        them and the index after the terminator, None when it never comes."""
        text, n, found = self.text, len(self.text), []
        while i < n:
            char = text[i]
            if char == self.escape:
                i += 2
            elif char == terminator:
                return found, i + 1
            elif char == "$" and text[i + 1:i + 2] == "(":
                parts, i = self.nested().read(i + 2, closer=True)
                found.extend(parts)
            elif char == "`" and not self.powershell:
                parts, i = self.backtick(i)
                found.extend(parts)
            else:
                i += 1
        return found, None if terminator else n

    def backtick(self, i: int) -> tuple[list[str], int]:
        """A POSIX backtick substitution at i ends at the next unescaped backtick."""
        text, j = self.text, i + 1
        while j < len(text) and text[j] != "`":
            j += 2 if text[j] == "\\" else 1
        return self.nested(UNESCAPE.sub(r"\1", text[i + 1:j])).parts(), min(j + 1, len(text))

    def closing_paren(self, i: int) -> int:
        """The index of the `)` that ends the substitution whose text starts at i, or the end of
        the text when nothing does. Quotes, escapes, backticks, comments and nested substitutions
        are followed with an explicit stack instead of recursion, so any depth is safe; heredoc
        bodies are not recognised."""
        text, n = self.text, len(self.text)
        stack: list[int | None] = [0]  # per open substitution its bare-paren depth; None is "..."
        while i < n:
            char, after = text[i], text[i + 1:i + 2]
            if char == self.escape:
                i += 1
            elif char == "`" and not self.powershell:
                i += 1
                while i < n and text[i] != "`":
                    i += 2 if text[i] == "\\" else 1
            elif stack[-1] is None:  # inside "...": only its end or a $( counts
                if char == '"':
                    stack.pop()
                elif char == "$" and after == "(":
                    stack.append(0)
                    i += 1
            elif char in self.openers and after == "(":
                stack.append(0)
                i += 1
            elif char == '"':
                stack.append(None)
            elif char == "'":
                if not self.powershell and text[i - 1:i] == "$":  # $'...' takes escapes
                    i += 1
                    while i < n and text[i] != "'":
                        i += 2 if text[i] == "\\" else 1
                else:
                    close = text.find("'", i + 1)
                    i = n if close < 0 else close
            elif char == "#" and text[i - 1:i] in ("", "(", ";", "&", "|", " ", "\t", "\n"):
                close = text.find("\n", i)
                i = n if close < 0 else close
            elif char == "(":
                stack[-1] += 1
            elif char == ")":
                if stack[-1]:
                    stack[-1] -= 1
                else:
                    stack.pop()
                    if not stack:
                        return i
            i += 1
        return n

    def blind(self, text: str) -> list[str]:
        found = []
        for match in SUBSTITUTION.finditer(text):
            found.extend(self.nested(match.group(1) or match.group(2) or "").parts())
        return found

    def heredoc_bodies(self, i: int, heredocs: list, out: list, line: list) -> int:
        """Read the bodies of the heredocs opened on the line that just ended, from i, and
        return the index after them. A body is data, folded into every part of its line as
        one quoted argument, so `ssh host <<EOF ... EOF` reads as `ssh host '<body>'`. A shell
        that reads its script from stdin (`bash <<EOF`, `cat <<EOF | sh`) runs the body
        instead: then its commands are judged as parts of their own."""
        text, n = self.text, len(self.text)
        shells = {index: stdin_shell(out[index]) for index in line}
        for tag, quoted in heredocs:
            start = i
            while i < n:
                stop = text.find("\n", i)
                stop = n if stop < 0 else stop
                if text[i:stop].strip() == tag:
                    body, i = text[start:i], stop + 1
                    break
                i = stop + 1
            else:
                body, i = text[start:], n
            folded = " '" + "; ".join(row.strip() for row in body.split("\n") if row.strip()) + "'"
            for index in line:
                if not shells[index]:
                    out[index] += folded
            if not quoted:  # the outer shell expands these before anything reads the body
                out.extend(self.nested(body).expansions()[0])
            script = body if quoted else UNESCAPE.sub(r"\1", body.replace("\\\n", ""))
            for kind in dict.fromkeys(kind for kind in shells.values() if kind):
                out.extend(self.nested(script, kind == "powershell").parts())
        return min(i, n)


def split_command(command: str, powershell: bool = False) -> list[str]:
    """Split a command into the parts the guard judges, each on its own.

    Parts end at unquoted ; & | and newlines (not inside >& or &>); line continuations are
    joined and comments dropped. Each part is followed by the parts of the substitutions that
    would run inside it, read the way the shell reads them (see CommandReader), and heredoc
    bodies are folded into their line or, fed to a shell, judged as commands.
    """
    cleaned = []
    for part in CommandReader(command, powershell).parts():
        part = part.strip()
        # Subshells, groups and negation do not change what the command does. Strip only as
        # many closing brackets as opening ones were stripped, so a trailing $(...) survives.
        lead = re.match(r"^(?:[({!]\s*)*", part).group(0)
        opened = lead.count("(") + lead.count("{")
        part = part[len(lead):]
        for _ in range(opened):
            part = re.sub(r"\s*[)}]$", "", part)
        part = part.strip()
        if part:
            cleaned.append(part)
    return cleaned


REDIRECTION = re.compile(r"&>>?|>>|>&|>\||>|<<<|<<|<&|<>|<")
# Wrappers that run the next word as a command, with their options that take a value.
WRAPPERS = {"sudo": "ugCDhprtUT", "doas": "uC", "env": "uCS", "exec": "a", "nice": "n",
            "nohup": "", "time": "", "command": ""}
PWSH_VALUED = ("executionpolicy", "windowstyle", "inputformat", "outputformat", "workingdirectory",
               "configurationname", "settingsfile", "custompipename", "version")


def shell_words(text: str, powershell: bool = False) -> list[str] | None:
    """The words of one command part with quotes removed. Redirections and their targets are
    dropped, so `>`, `>>`, `<`, `&>`, `2>&1`, `3>>` and, in PowerShell, `*>` never read as
    arguments; in a POSIX shell the `*` of `*>` is a glob word. None when a quote never closes."""
    words, word, start, skip, i, n = [], [], None, False, 0, len(text)

    def end_word():
        nonlocal start, skip
        if start is not None:
            if skip:
                skip = False
            else:
                words.append("".join(word))
        word.clear()
        start = None

    while i < n:
        char = text[i]
        redirection = REDIRECTION.match(text, i) if char in "<>&" else None
        if char.isspace():
            end_word()
            i += 1
            continue
        if redirection:
            prefix = text[start:i] if start is not None else ""
            if prefix.isdigit() or (powershell and prefix == "*"):  # the stream it redirects: 2> or *>
                word.clear()
                start = None
            else:
                end_word()
            skip, i = True, redirection.end()  # its target follows
            continue
        start = i if start is None else start
        if char == "\\":
            word.append(text[i + 1:i + 2])
            i += 2
        elif char == "'":
            close = text.find("'", i + 1)
            if close < 0:
                return None
            word.append(text[i + 1:close])
            i = close + 1
        elif char == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\$`':
                    i += 1
                word.append(text[i])
                i += 1
            if i >= n:
                return None
            i += 1
        else:
            word.append(char)
            i += 1
    end_word()
    return words


def stdin_shell(part: str) -> str | None:
    """"posix" or "powershell" when the part runs a shell that reads its script from stdin."""
    words = shell_words(part.lstrip("({! \t")) or []
    i = 0
    while i < len(words):
        name = re.split(r"[/\\]", words[i])[-1].casefold()
        name = name[:-4] if name.endswith(".exe") else name
        if re.match(r"^[A-Za-z_]\w*=", words[i]):  # an assignment before the command
            i += 1
        elif name in WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                valued = not words[i].startswith("--") and words[i][-1] in WRAPPERS[name]
                i += 2 if valued else 1
        elif name in SHELLS:
            return "posix" if posix_reads_stdin(words[i + 1:]) else None
        elif name in POWERSHELLS:
            return "powershell" if pwsh_reads_stdin(words[i + 1:]) else None
        else:
            return None
    return None


def posix_reads_stdin(args: list[str]) -> bool:
    """A POSIX shell reads its script from stdin unless it gets -c or a script file; -s forces stdin."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-":
            return True
        if arg == "--":
            return i + 1 == len(args)
        if arg.startswith("--"):
            i += 2 if arg in ("--rcfile", "--init-file") else 1
        elif arg[:1] in "-+":
            if "c" in arg[1:]:
                return False
            if "s" in arg[1:]:
                return True
            i += 2 if arg[-1] in "oO" else 1  # -o and -O take an option name
        else:
            return False
    return True


def pwsh_reads_stdin(args: list[str]) -> bool:
    """PowerShell reads its script from stdin with `-Command -` or `-File -`, or with neither."""
    i = 0
    while i < len(args):
        arg = args[i].casefold()
        if arg[:1] != "-" or arg == "-":
            return arg == "-"  # a script file or command text
        name, value = arg.lstrip("-"), args[i + 1] if i + 1 < len(args) else ""
        if name in ("c", "f", "fi") or (len(name) >= 3 and ("command".startswith(name) or "file".startswith(name))):
            return value == "-"
        if name in ("e", "ec") or (len(name) >= 2 and "encodedcommand".startswith(name)):
            return False
        valued = name in ("ep", "ex", "w", "wd", "if", "of", "o", "v") or any(
            len(name) >= 3 and full.startswith(name) for full in PWSH_VALUED)
        i += 2 if valued else 1
    return True


COMPOSE_ENV = re.compile(r"^(?:export\s+)?(COMPOSE_(?:FILE|PROJECT_NAME|PROJECT_DIRECTORY))=(\S+)\s*$")


def command_units(tool_input: dict, cwd: str, tool_name: str = "Bash") -> list[tuple[str, str]]:
    """Return (text, context) pairs to match: one per command part, or the whole JSON input.

    The context carries the working directory and compose variables that earlier parts set.
    A PowerShell tool's command is read with PowerShell's quoting rules.
    """
    command = tool_input.get("command")
    if not isinstance(command, str):
        return [(json.dumps(tool_input, sort_keys=True), f"# cwd: {cwd}" if cwd else "")]
    units, env = [], {}
    for part in split_command(command, tool_name.casefold() in POWERSHELLS):
        moved = CD.match(part)
        if moved:
            path = moved.group("path").strip("'\"")
            if path == "-" or "$" in path:
                cwd = ""  # unknown
            elif path.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", path) or not cwd:
                cwd = path
            else:
                cwd = posixpath.normpath(f"{cwd}/{path}")
            continue
        setting = COMPOSE_ENV.match(part)
        if setting:
            env[setting.group(1)] = setting.group(2)
            continue
        context = "\n".join([f"# cwd: {cwd}"] * bool(cwd) + [f"# env: {k}={v}" for k, v in env.items()])
        units.append((part, context))
    return units


# One search never scans more than MATCH_WINDOW characters: Python's re cannot be
# interrupted, and a pattern like `a.*b` costs quadratic time in the text it scans. A longer
# part is scanned in windows that start every MATCH_STEP characters, so every character is
# judged and any match of up to MATCH_WINDOW - MATCH_STEP characters lies inside one window;
# only a single match longer than that (two words of one pattern further apart) can be
# missed. Searching with pos and endpos keeps `^` and lookbehinds anchored to the real text.
# Windows cost time in proportion to the part's length, so past each part's first window
# they stop at a deadline (WINDOW_BUDGET per call, checked between windows, which works
# without SIGALRM). A huge part then degrades to its first window, never to a stall.
MATCH_WINDOW = 8000
MATCH_STEP = 4000
WINDOW_BUDGET = 2  # seconds; below MATCH_BUDGET, so the windows give up before the alarm


def search(pattern: str, text: str, deadline: float | None = None) -> bool:
    compiled = re.compile(pattern, FLAGS)
    start = 0
    while True:
        end = min(len(text), start + MATCH_WINDOW)
        if compiled.search(text, start, end):
            return True
        if end == len(text) or (deadline is not None and time.monotonic() > deadline):
            return False
        start += MATCH_STEP


WRITES = re.compile(r"(?<![0-9&<])>{1,2}(?![&>])|\btee\b|\bdd\b[^|;&]*\bof=|\b(?:cp|mv|install|ln|sed\s+-i)\b")


def writes_files(text: str) -> bool:
    """Whether a part redirects into a file or copies over one (quoted text ignored)."""
    unquoted = re.sub(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"", "", text)
    return WRITES.search(unquoted) is not None


def exempt(registry: dict, text: str, deadline: float | None = None) -> bool:
    """Coordinator calls and ignored commands are not judged (their substitutions still are).
    An ignored command that writes a file is judged, so `echo ... > file` cannot hide."""
    if writes_files(text):
        return False
    if COORDINATOR_CALL.search(text) and ("resource-coordination/scripts/resource_room.py" in text.replace("\\", "/")
                                          or str(COORDINATOR) in text):
        return True
    return any(search(p, text, deadline) for p in registry.get("ignore", []))


def rule_matches(raw: dict, tool_name: str, text: str, context: str, deadline: float | None = None) -> bool:
    if not re.fullmatch(raw.get("tool", "Bash|PowerShell|Monitor"), tool_name, FLAGS):
        return False
    scope = f"{text}\n{context}" if context else text
    return (all(search(p, scope, deadline) for p in raw.get("all", []))
            and not any(search(p, text, deadline) for p in raw.get("none", [])))


def matching_rules(registry: dict, tool_name: str, tool_input: dict, cwd: str = "") -> list[tuple[Rule, str]]:
    """Matching under a time budget where the platform allows it (SIGALRM); a pattern that
    backtracks for too long raises MatchTimeout, which the caller turns into a fail-open."""
    if not hasattr(signal, "setitimer") or not hasattr(signal, "SIGALRM"):
        return _matching_rules(registry, tool_name, tool_input, cwd)

    def expired(*_):
        raise MatchTimeout(f"pattern matching took longer than {MATCH_BUDGET} s")
    try:
        previous = signal.signal(signal.SIGALRM, expired)
    except ValueError:  # not the main thread
        return _matching_rules(registry, tool_name, tool_input, cwd)
    signal.setitimer(signal.ITIMER_REAL, MATCH_BUDGET)
    try:
        return _matching_rules(registry, tool_name, tool_input, cwd)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _matching_rules(registry: dict, tool_name: str, tool_input: dict, cwd: str = "") -> list[tuple[Rule, str]]:
    """Return (rule, matched text) pairs that this tool call triggers.

    Rules with "scope": "command" see the whole command at once, for actions split across
    parts (for example `pgrep -f x | xargs kill`); every other rule sees one part at a time.
    """
    matches, seen = [], set()
    deadline = time.monotonic() + WINDOW_BUDGET
    units = command_units(tool_input, cwd, tool_name)
    whole = tool_input.get("command") if isinstance(tool_input.get("command"), str) else json.dumps(tool_input)
    where = f"# cwd: {cwd}" if cwd else ""
    for resource in registry["resources"]:
        for raw in resource.get("rules", []):
            if raw.get("scope") == "command" and rule_matches(raw, tool_name, whole, where, deadline):
                seen.add(raw["id"])
                matches.append((Rule(resource, raw), whole))
    for text, context in units:
        if exempt(registry, text, deadline):
            continue
        for resource in registry["resources"]:
            for raw in resource.get("rules", []):
                if (raw["id"], text) in seen or raw["id"] in seen or raw.get("scope") == "command":
                    continue
                if rule_matches(raw, tool_name, text, context, deadline):
                    seen.add((raw["id"], text))
                    matches.append((Rule(resource, raw), text))
    return matches


# Ledger --------------------------------------------------------------------

def inspect_ledger(root: Path) -> tuple[dict | None, dict, str | None]:
    """Return (state, flags, problem). A missing ledger is an empty state, not a problem.

    A busy ledger (another process holds the state lock) is retried once; a problem that
    starts with "busy" is transient.
    """
    state, flags, problem = _inspect_once(root)
    if problem and problem.startswith("busy"):
        time.sleep(0.3)
        state, flags, problem = _inspect_once(root)
    return state, flags, problem


def _inspect_once(root: Path) -> tuple[dict | None, dict, str | None]:
    if not (root / "state.json").is_file():
        return {"sessions": [], "claims": [], "requests": [], "runtime": {}}, {"missing": True}, None
    try:
        completed = subprocess.run(
            [sys.executable, str(COORDINATOR), "--root", str(root), "--action", "inspect"],
            capture_output=True, text=True, timeout=LEDGER_TIMEOUT,
        )
        envelope = json.loads(completed.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as error:
        return None, {}, f"the coordinator ledger could not be read ({type(error).__name__})"
    if not envelope.get("ok"):
        code = envelope.get("code") or f"exit {completed.returncode}"
        if code == "Busy":
            return None, {}, "busy: another process holds the coordinator ledger"
        return None, {}, f"the coordinator refused inspect ({code}: {envelope.get('message', '')})"
    data = envelope["data"]
    flags = {k: data.get(k) for k in ("bootMismatch", "recoveryRequired") if data.get(k)}
    return data["state"], flags, None


def my_sessions(state: dict, client_session: str) -> set[str]:
    return {s["id"] for s in state.get("sessions", [])
            if s.get("clientSession") == client_session and not s.get("left")}


def claim_keys(claim: dict) -> dict[str, str]:
    return {r["identity"].casefold(): r["mode"] for r in claim.get("resources", []) if r.get("kind") == "key"}


def held_keys(state: dict, mine: set[str], mode: str) -> set[str]:
    held = set()
    for claim in state.get("claims", []):
        if claim.get("owner") in mine:
            held |= {key for key, m in claim_keys(claim).items() if m == mode}
    return held


def same_target(rule: Rule, item: dict) -> bool:
    if rule.target in (None, "*"):
        return True
    return str(item.get("targetId", "")).casefold() == rule.target.casefold()


def has_access(rule: Rule, state: dict, mine: set[str]) -> bool:
    runtime = state.get("runtime") or {}
    turn = runtime.get("turn") or {}
    holds_turn = turn.get("owner") in mine and same_target(rule, turn)
    if rule.mode == "deny":
        return False
    if rule.mode == "route":
        return holds_turn
    if rule.mode == "holder":
        return holds_turn or any(u.get("owner") in mine and same_target(rule, u) for u in runtime.get("uses") or [])
    exclusive = held_keys(state, mine, "exclusive")
    return all(key.casefold() in exclusive for key in rule.keys)


def others(rule: Rule, state: dict, mine: set[str]) -> list[str]:
    """Describe other sessions holding or queued for what the rule protects."""
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    lines = []
    if rule.mode == "claim":
        wanted = {key.casefold() for key in rule.keys}
        for claim in state.get("claims", []):
            overlap = {k: m for k, m in claim_keys(claim).items() if k in wanted}
            if overlap and claim.get("owner") not in mine:
                purpose = sessions.get(claim.get("owner"), {}).get("purpose", "?")
                held = ", ".join(f"{k} ({m})" for k, m in sorted(overlap.items()))
                lines.append(f"- {held}: \"{purpose}\" since {claim.get('created', '?')}")
    else:
        runtime = state.get("runtime") or {}
        for use in runtime.get("uses") or []:
            if use.get("owner") not in mine:
                lines.append(f"- use of {use.get('targetId')}: \"{use.get('purpose', '?')}\"")
        for request in state.get("requests") or []:
            lines.append(f"- queued for {request.get('targetId')}: \"{request.get('purpose', '?')}\"")
    return lines


# Deny text -----------------------------------------------------------------

def marker_path(session_id: str, rule_id: str, text: str, shadow: bool = False) -> Path:
    digest = hashlib.sha256(f"{session_id}\0{rule_id}\0{text}".encode("utf-8", "replace")).hexdigest()[:24]
    return Path(tempfile.gettempdir()) / ("resource-guard-shadow" if shadow else "resource-guard") / digest


def prune_markers() -> None:
    folder = Path(tempfile.gettempdir()) / "resource-guard"
    cutoff = time.time() - MARKER_MAX_AGE
    for marker in folder.glob("*") if folder.is_dir() else []:
        try:
            if marker.stat().st_mtime < cutoff:
                marker.unlink()
        except OSError:
            pass


def cli(root: Path) -> str:
    return f'"{sys.executable}" "{COORDINATOR}" --root "{root}"'


def recovery_lines(root: Path, state: dict) -> list[str]:
    """Exact commands to reconcile a ledger after a reboot, for a ledger with dead sessions."""
    live = [s for s in state.get("sessions", []) if not s.get("left")]
    generation = (state.get("runtime") or {}).get("generation", 0)
    lines = ["", "The ledger reports a reboot (boot mismatch): join and claim fail until it is reconciled. "
             "Show the user these steps and get their OK first; they use the recorded IDs of sessions "
             "that no longer run."]
    for claim in state.get("claims", []):
        if claim.get("kind") == "manual":
            lines.append(f"{cli(root)} --action release --request-json "
                         f"'{json.dumps({'sessionId': claim['owner'], 'claimId': claim['id']})}'")
    if live:
        lines.append(f"{cli(root)} --action recover --request-json '" + json.dumps(
            {"sessionId": live[0]["id"], "confirm": "RECONCILE", "mode": "verify-stopped",
             "runtimeGeneration": generation}) + "'")
        for session in live:
            lines.append(f"{cli(root)} --action leave --request-json '{json.dumps({'sessionId': session['id']})}'")
    else:
        lines.append("No session is live: join with \"recoverBoot\": true, then run recover (verify-stopped).")
    lines.append("If a target is registered, verify-stopped inspects it first; see the skill's recovery.md.")
    return lines


def deny_reason(rules: list[Rule], root: Path, session_id: str, state: dict, mine: set[str], flags: dict) -> str:
    claim_rules = [r for r in rules if r.mode == "claim"]
    turn_rules = [r for r in rules if r.mode != "claim"]
    names = ", ".join(f"`{r.resource['key']}`" for r in rules)
    lines = [f"Resource guard: this command acts on the shared resource(s) {names}."]
    for rule in rules:
        why = rule.resource.get("why")
        if why:
            lines.append(f"- `{rule.resource['key']}`: {why}")
        if rule.rule.get("message") or rule.resource.get("message"):
            lines.append(f"  {rule.rule.get('message') or rule.resource['message']}")
    first_key = rules[0].resource["key"]
    join = json.dumps({"client": "claude-code", "purpose": "<what you are about to do>",
                       "name": first_key, "roomKey": first_key, "clientSession": session_id})
    lines += ["", "Load the resource-coordination skill. Join once (reuse your session if you already joined):",
              f"{cli(root)} --action join --request-json '{join}'"]
    if claim_rules:
        keys = list(dict.fromkeys(k for r in claim_rules for k in r.keys))
        claim = json.dumps({"sessionId": "<sessionId>", "roomId": "<roomId>",
                            "resources": [{"kind": "key", "identity": k, "mode": "exclusive"} for k in keys]})
        lines += ["", "Guard mode: other sessions may rely on this. Take one exclusive claim on all of it before "
                  "running the command:", f"{cli(root)} --action claim --request-json '{claim}'",
                  "If it conflicts, retry with --action wait-claim plus \"timeoutMs\", or tell the user who "
                  "holds it. Release the claim and leave as soon as the change is done."]
        mine_exclusive = held_keys(state, mine, "exclusive")
        mine_shared = held_keys(state, mine, "shared")
        if any(k.casefold() in mine_shared for k in keys):
            lines.append("You hold a shared claim on part of this: release it first (your own shared claim "
                         "conflicts with your exclusive one).")
        if any(k.casefold() in mine_exclusive for k in keys):
            lines.append("You already hold an exclusive claim on part of this: release that partial claim, "
                         "then claim everything above in one call.")
        if any(r.resource.get("ambient") for r in claim_rules):
            lines.append("Every session depends on this without holding a claim: before the change, send the "
                         "other sessions a heads-up through your client's session messaging (in Claude Code, "
                         "ListAgents then SendMessage) and wait for 'ready' or 'hold'; send an all-clear after.")
    for rule in turn_rules:
        if rule.rule.get("reason"):
            lines += ["", f"`{rule.id}`: {rule.rule['reason']}"]
            continue
        target = rule.target or "<targetId>"
        if rule.mode == "deny":
            lines += ["", f"`{rule.id}`: do not run this yourself. The coordinator's adapter starts and stops "
                      f"`{target}`: queue with --action request, then --action activate (it starts the target "
                      "if needed); stopping happens through --action park."]
            continue
        request = {"sessionId": "<sessionId>", "roomId": "<roomId>", "targetId": target,
                   "fingerprint": "<from inspect>", "descriptorGeneration": "<from inspect>",
                   "purpose": "<what you are about to do>"}
        if rule.mode == "holder":
            lines += ["", f"Turn mode (`{rule.id}`): only one instance runs at a time. Queue for `{target}`, "
                      "then --action activate when first, keep the returned use for the whole test, and "
                      "--action release-use when finished:",
                      f"{cli(root)} --action request --request-json '{json.dumps(request)}'"]
        else:
            request.update({"barrierGeneration": "<from cohort>", "candidate": "<your candidate>"})
            lines += ["", f"Turn mode (`{rule.id}`): rebuilds and deploys of `{target}` run inside a prepared turn. "
                      "In order: --action cohort (define your candidate), a candidate-bound request, --action "
                      "prepare when first in the queue, then ready and freeze, run this command, activate the "
                      "turn and verify, release the use, park, thaw, release-turn. See SKILL.md step 4.",
                      f"{cli(root)} --action request --request-json '{json.dumps(request)}'"]
    held = [line for r in rules for line in others(r, state, mine)]
    if held:
        lines += ["", "Currently held or queued by:", *dict.fromkeys(held)]
    if flags.get("bootMismatch"):
        lines += recovery_lines(root, state)
    elif state.get("operation"):
        op = state["operation"]
        lines += ["", f"Note: an operation is in progress ({op.get('action', 'operation')} by session "
                      f"{op.get('owner', '?')}); claims still work, but runtime transitions wait for it."]
    if all(not r.strict for r in rules) and not held:
        lines += ["", "If you are sure this command does not change these resources, re-running the identical "
                      "command within 10 minutes passes once. Otherwise take the access first."]
    return "\n".join(lines)


# Hooks ---------------------------------------------------------------------

# Secrets after a key word, credentials in URLs, and long tokens. Paths are kept: a slash is
# not part of a token, so locations stay readable for tuning rules.
SECRET = re.compile(
    r"(?i)(authorization[\"']?\s*[=:]\s*(?:bearer|basic|token|digest)?\s*)\S+"
    r"|((?:token|secret|password|passwd|api[_-]?key|x-auth[\w-]*|bearer)[\"']?\s*[=:]?\s*)\S+"
    r"|((?:\s-u|--user)\s+[^\s:]+:)\S+"
    r"|((?:\s-a|--pass(?:word)?)[\s=]+)\S+"
    r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"
    r"|(?![0-9a-fA-F]{32,}\b)[A-Za-z0-9+_=-]{32,}")


def redact(text: str, limit: int = 400) -> str:
    def keep_prefix(match):
        prefix = next((g for g in match.groups() if g), "")
        return prefix + "<redacted>"
    return SECRET.sub(keep_prefix, text)[:limit]


def log_event(registry: dict, event: dict) -> None:
    path = Path(registry.get("log") or DEFAULT_LOG).expanduser()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}) + "\n")
    except OSError:
        pass


def normalize(payload: dict) -> dict:
    """Accept Claude Code (snake_case) and Copilot (camelCase, toolArgs as a JSON string) payloads."""
    args = payload.get("tool_input", payload.get("toolArgs"))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {"command": args}
    return {
        "session_id": payload.get("session_id") or payload.get("sessionId") or "",
        "tool_name": payload.get("tool_name") or payload.get("toolName") or "",
        "tool_input": args if isinstance(args, dict) else {},
        "cwd": payload.get("cwd") or "",
        # Claude Code's payload always carries transcript_path; Copilot's never does.
        "claude": isinstance(payload.get("transcript_path"), str) and payload["transcript_path"] != "",
        # Decided by the payload alone: the environment can leak between nested clients.
        "copilot": not payload.get("transcript_path") and (
            (payload.get("sessionId") is not None and not payload.get("session_id")) or "toolArgs" in payload),
    }


def shape(level: str, reason: str) -> dict:
    """Both shapes: Copilot reads the top-level fields, Claude Code reads hookSpecificOutput."""
    return {"permissionDecision": level, "permissionDecisionReason": reason,
            "hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": level,
                                   "permissionDecisionReason": reason}}


def field_values(target: dict, path: str) -> set[str]:
    """Values at a dotted path in a target record; `name[]` walks a list."""
    values = [target]
    for step in path.split("."):
        many, key = step.endswith("[]"), step[:-2] if step.endswith("[]") else step
        found = []
        for value in values:
            if isinstance(value, dict) and key in value:
                found.extend(value[key] if many and isinstance(value[key], list) else [value[key]])
        values = found
    return {str(v).casefold() for v in values if isinstance(v, (str, int))}


def registered_status(rule: Rule, text: str, state: dict, powershell: bool = False) -> str | None:
    """`registered` when the command names a target the ledger registers, `unregistered` when it
    names one it does not, None when the rule has no such condition. A name the command does not
    spell literally counts as registered whenever a target of that kind exists. `powershell`
    reads `args_after` words with PowerShell's redirections, where `*>` redirects every stream."""
    condition = rule.registered
    if not condition:
        return None
    targets = state.get("targets") or []
    if condition.get("provider"):
        targets = [t for t in targets if (t.get("config") or {}).get("provider") == condition["provider"]]
    if condition.get("any_target"):
        return "registered" if targets else "unregistered"
    if condition.get("opaque") and search(condition["opaque"], text):
        return "registered" if targets or condition.get("opaque_always") else "unregistered"
    if condition.get("args_after"):
        names = positional_names(condition["args_after"], text, powershell)
        if names is None:  # could not parse: treat as a name the command hides
            return "registered" if targets or condition.get("opaque_always") else "unregistered"
        names = names or ([condition["default"]] if condition.get("default") else [])
        if not names:
            return "registered" if targets else "unregistered"
        if any(re.search(r"[$`*?\[\]{}%]", n) for n in names):
            return "registered" if targets or condition.get("opaque_always") else "unregistered"
        return "registered" if any(name_registered(n, targets, condition) for n in names) else "unregistered"
    match = re.search(condition["capture"], text, FLAGS) if condition.get("capture") else None
    name = (match.groupdict().get("name") if match else None) or condition.get("default")
    name = unquote(name) if name else name
    if name is None or re.search(r"[$`*?\[\]{}%]", name):
        return "registered" if targets else "unregistered"
    names = [m.groupdict().get("name") for m in re.finditer(condition["capture"], text, FLAGS)] \
        if condition.get("capture_all") and condition.get("capture") else [name]
    names = [n for n in names if n] or [condition.get("default")]
    if any(n is None or re.search(r"[$`*?\[\]{}%]", n) for n in names):
        return "registered" if targets or condition.get("opaque_always") else "unregistered"
    return "registered" if any(name_registered(n, targets, condition) for n in names) else "unregistered"


def unquote(word: str) -> str:
    try:
        parts = shlex.split(word)
    except ValueError:
        return word
    return parts[0] if len(parts) == 1 else word


def positional_names(after: str, text: str, powershell: bool = False) -> list[str] | None:
    """Every positional word after the `after` match, parsed like a shell: quotes removed,
    flags and redirections (with their targets) skipped. None when the text does not parse."""
    match = re.search(after, text, FLAGS)
    if not match:
        return []
    words = shell_words(text[match.end():], powershell)
    return None if words is None else [word for word in words if not word.startswith("-")]


def name_registered(name: str, targets: list, condition: dict) -> bool:
    name = name.casefold()
    for field in condition.get("fields", []):
        spec = {"path": field} if isinstance(field, str) else field
        for target in targets:
            for value in field_values(target, spec["path"]):
                strip = spec.get("strip", "").casefold()
                if strip:
                    if not value.startswith(strip):
                        continue
                    value = value[len(strip):]
                expected = spec.get("template", "{value}").format(value=value).casefold()
                if (name.startswith(expected) if spec.get("match") == "prefix" else name == expected):
                    return True
    return False


def ask_or_deny(event: dict, reason: str) -> dict:
    if event["claude"]:
        return shape("ask", reason)
    return shape("deny", reason + " This client cannot show an approval prompt from a hook, so this is denied "
                                  "instead: ask the user to run the command in their own terminal.")


def ask_reason(rules: list[Rule]) -> str:
    lines = [f"Resource guard: this command acts on {', '.join('`' + r.resource['key'] + '`' for r in rules)}, "
             "which needs your approval."]
    for rule in rules:
        text = (rule.rule.get("reason") or rule.rule.get("message") or rule.resource.get("message")
                or rule.resource.get("why"))
        if text:
            lines.append(f"- `{rule.resource['key']}`: {text}")
    lines.append("Approving here applies to this exact command only.")
    return "\n".join(lines)


def evaluate(registry: dict, payload: dict, shadow: bool = False) -> tuple[dict | None, dict | None]:
    """Return (hook output or None, log event or None) for one tool call."""
    event = normalize(payload)
    session_id = event["session_id"]
    matches = matching_rules(registry, event["tool_name"], event["tool_input"], event["cwd"])
    if not matches:
        return None, None
    ids = [rule.id for rule, _ in matches]
    command = redact(str(event["tool_input"].get("command") or json.dumps(event["tool_input"])))
    record = {"session": session_id, "rules": ids, "text": command, "cwd": event["cwd"],
              "tool": event["tool_name"], "client": "copilot" if event["copilot"] else "claude" if event["claude"] else "other"}
    if not session_id:
        return ({"systemMessage": f"Resource guard allowed {', '.join(ids)} unchecked: the hook got no session id."},
                {**record, "decision": "allow-no-session"})
    root = root_path(registry)
    state, flags, problem = inspect_ledger(root)
    if problem and problem.startswith("busy"):
        return (shape("deny", "Resource guard: the coordinator ledger is busy (another session is writing it), so "
                              "this change to a shared resource could not be checked. Retry in a few seconds."),
                {**record, "decision": "deny-busy"})
    if state is None:
        policies = {rule.unreadable for rule, _ in matches}
        reason = f"Resource guard: {problem}, so this command on a shared resource cannot be checked."
        if "deny" in policies:
            return shape("deny", reason + " Fix the ledger, or ask the user."), {**record, "decision": "deny-unreadable"}
        if "ask" in policies:
            return ask_or_deny(event, reason), {**record, "decision": "ask-unreadable"}
        return ({"systemMessage": f"Resource guard allowed {', '.join(ids)} unchecked: {problem}."},
                {**record, "decision": "allow-unreadable", "problem": problem})
    if not shadow:
        prune_markers()
    mine = my_sessions(state, session_id)
    whole = json.dumps([event["tool_input"], event["cwd"]], sort_keys=True)
    grouped: dict[str, list] = {}
    for rule, text in matches:
        grouped.setdefault(rule.id, [rule, []])[1].append(text)
    unmet, asks = [], []
    powershell = event["tool_name"].casefold() in POWERSHELLS
    for rule, texts in grouped.values():
        if rule.requires_ledger and flags.get("missing"):
            continue
        # A rule tied to registered targets applies when any part names one.
        statuses = {registered_status(rule, text, state, powershell) for text in texts}
        status = "registered" if "registered" in statuses else statuses.pop() if len(statuses) == 1 else None
        if status == "unregistered":
            otherwise = rule.registered.get("otherwise", "ask")
            if otherwise == "allow":
                continue
            if otherwise == "ask":
                asks.append(rule)
                continue
        elif rule.mode == "ask":
            asks.append(rule)
            continue
        marker = marker_path(session_id, rule.id, whole, shadow)
        if status != "unregistered" and has_access(rule, state, mine):
            if not shadow:
                marker.unlink(missing_ok=True)
            continue
        # A Copilot subagent's runtime use is recorded under its own session id, which never
        # matches, so Turn rules give it a retry. Claims are pinned by the printed join, so
        # Guard rules stay strict.
        relaxed = event["copilot"] and rule.mode in ("holder", "route")
        strict = (rule.strict or status == "unregistered") and not relaxed
        unmet.append((rule, marker, strict))
    if unmet:
        retryable = all(not strict and not others(rule, state, mine) and marker.exists()
                        and time.time() - marker.stat().st_mtime < RETRY_WINDOW for rule, marker, strict in unmet)
        if retryable:
            for _, marker, _ in unmet:
                marker.unlink(missing_ok=True)
            return None, {**record, "rules": [r.id for r, _, _ in unmet], "decision": "allow-retry"}
        for rule, marker, strict in unmet:
            if not strict:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
        rules = [rule for rule, _, _ in unmet]
        return (shape("deny", deny_reason(rules, root, session_id, state, mine, flags)),
                {**record, "rules": [r.id for r in rules], "decision": "deny"})
    if asks:
        return ask_or_deny(event, ask_reason(asks)), {**record, "rules": [r.id for r in asks], "decision": "ask"}
    return None, {**record, "decision": "allow-held"}


def shadow_settings(registry: dict) -> dict | None:
    """The registry decides; the environment can only turn shadow on when the registry does
    not mention it at all, so `"shadow": false` always enforces."""
    setting = registry.get("shadow")
    if "shadow" not in registry and os.environ.get("RESOURCE_GUARD_SHADOW") == "1":
        setting = True
    if not setting:
        return None
    return setting if isinstance(setting, dict) else {}


REFERENCE_BUDGET = 5  # seconds; the hook's own timeout is 15


def start_reference(command: list[str], raw: str):
    """Start another guard on the same payload. It gets its own temp directory, so its
    once-per-session markers do not affect the copy that enforces."""
    folder = Path(tempfile.gettempdir()) / "resource-guard-reference"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        extra = {"start_new_session": True} if os.name == "posix" else {}
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env={**os.environ, "TMPDIR": str(folder), "TEMP": str(folder),
                                                   "TMP": str(folder)}, **extra)
    except OSError as error:
        return error
    return process, raw, time.time()


def finish_reference(started) -> tuple[str, str]:
    """Return (decision, reason). A crash, a non-zero exit or output on stderr is an error,
    never an allow, so a broken reference cannot look like agreement."""
    if isinstance(started, OSError):
        return f"error:{type(started).__name__}", ""
    process, raw, began = started
    try:
        out, err = process.communicate(raw, timeout=max(0.1, REFERENCE_BUDGET - (time.time() - began)))
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL) if os.name == "posix" else process.kill()
        except OSError:
            process.kill()
        process.communicate()
        return "error:timeout", ""
    if process.returncode == 2:  # the standard hook way to block
        return "deny", redact(err.strip(), 200)
    if process.returncode:
        return f"error:exit {process.returncode}", redact(err.strip(), 200)
    try:
        data = json.loads(out) if out.strip() else {}
    except json.JSONDecodeError:
        return "error:output", redact(out.strip(), 200)
    if not isinstance(data, dict):
        return "error:output", redact(out.strip(), 200)
    specific = data.get("hookSpecificOutput") if isinstance(data.get("hookSpecificOutput"), dict) else {}
    decision = specific.get("permissionDecision") or data.get("permissionDecision")
    if not decision and data.get("decision") == "block":
        decision = "deny"
    reason = specific.get("permissionDecisionReason") or data.get("permissionDecisionReason") or data.get("reason")
    return (str(decision) if decision else "allow"), redact(str(reason or ""), 200)


def pre_tool(payload: dict, raw: str = "") -> dict | None:
    registry = load_registry()
    if registry is None:
        return None
    for skipped in registry.get("_skipped", []):
        log_event(registry, {"event": "fragment-skipped", "problem": skipped})
    notice = (f"Resource guard skipped {len(registry['_skipped'])} registry fragment(s); run guard.py validate."
              if registry.get("_skipped") else None)
    shadow = shadow_settings(registry)
    started = start_reference(shadow["compare"], raw or json.dumps(payload)) if shadow and shadow.get("compare") \
        else None
    output, record = evaluate(registry, payload, shadow is not None)
    if shadow is None:
        if record:
            log_event(registry, record)
        if notice and record:
            output = dict(output or {})
            output["systemMessage"] = (output.get("systemMessage", "") + " " + notice).strip()
        return output
    ours, our_reason = "allow", ""
    if output and "hookSpecificOutput" in output:
        ours = output["hookSpecificOutput"]["permissionDecision"]
        our_reason = redact(output["hookSpecificOutput"]["permissionDecisionReason"], 200)
    reference, reference_reason = finish_reference(started) if started is not None else (None, "")
    if record or reference in ("deny", "ask"):
        event = normalize(payload)
        base = record or {"session": event["session_id"], "rules": [], "cwd": event["cwd"], "tool": event["tool_name"],
                          "client": "copilot" if event["copilot"] else "claude" if event["claude"] else "other",
                          "text": redact(str(event["tool_input"].get("command", "")))}
        log_event(registry, {**base, "shadow": True, "ours": ours, "our_reason": our_reason,
                             **({"reference": reference, "reference_reason": reference_reason} if reference else {})})
    return None


def coordinator(root: Path, action: str, request: dict) -> str:
    try:
        completed = subprocess.run(
            [sys.executable, str(COORDINATOR), "--root", str(root), "--action", action,
             "--request-json", json.dumps(request)],
            capture_output=True, text=True, timeout=LEDGER_TIMEOUT,
        )
        envelope = json.loads(completed.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as error:
        return type(error).__name__
    return "ok" if envelope.get("ok") else str(envelope.get("code"))


def session_end(payload: dict) -> list[str]:
    """Cancel this harness session's requests, release its uses and manual claims, then leave."""
    registry = load_registry()
    session_id = normalize(payload)["session_id"]
    if registry is None or not session_id:
        return []
    # In shadow mode, record what would happen without touching the ledger.
    act = (lambda *_: "shadow") if shadow_settings(registry) is not None else coordinator
    root = root_path(registry)
    state, _, problem = inspect_ledger(root)
    if state is None:
        log_event(registry, {"session": session_id, "event": "session-end", "skipped": problem})
        return [f"skipped: {problem}"]
    mine = my_sessions(state, session_id)
    runtime = state.get("runtime") or {}
    busy = set(runtime.get("participants") or [])
    if runtime.get("turn"):
        busy.add(runtime["turn"].get("owner"))
    operation = state.get("operation") or {}
    done = []
    for request in state.get("requests") or []:
        if request.get("owner") in mine and request.get("id") != operation.get("requestId"):
            done.append(f"cancel {request['id']}: "
                        + act(root, "cancel", {"sessionId": request["owner"], "requestId": request["id"]}))
    for use in runtime.get("uses") or []:
        if use.get("owner") in mine:
            # Releasing a use keeps the target warm; only leave can park it.
            done.append(f"release-use {use['id']}: "
                        + act(root, "release-use", {"sessionId": use["owner"], "useId": use["id"]}))
    for claim in state.get("claims", []):
        if claim.get("owner") in mine and claim.get("kind") == "manual":
            done.append(f"release {claim['id']}: "
                        + act(root, "release", {"sessionId": claim["owner"], "claimId": claim["id"]}))
    for sid in sorted(mine):
        # The last runtime participant's leave parks (stops) the target; leave that to the session.
        if sid in busy:
            done.append(f"leave {sid}: skipped (runtime participant)")
        else:
            done.append(f"leave {sid}: " + act(root, "leave", {"sessionId": sid}))
    log_event(registry, {"session": session_id, "event": "session-end", "actions": done})
    return done


def status() -> int:
    registry = load_registry()
    if registry is None:
        print(f"no registry at {registry_path()}")
        return 0
    root = root_path(registry)
    state, flags, problem = inspect_ledger(root)
    if state is None:
        print(f"ledger {root}: {problem}")
        return 1
    print(f"ledger {root}" + (f" ({', '.join(sorted(flags))})" if flags else ""))
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    live = [s for s in sessions.values() if not s.get("left")]
    print(f"live sessions: {len(live)}")
    for session in live:
        print(f"  {session['id']}  client={session.get('clientSession', '-')}  \"{session.get('purpose', '')}\"")
    print(f"claims: {len(state.get('claims', []))}")
    for claim in state.get("claims", []):
        keys = ", ".join(f"{r['identity']} ({r['mode']})" for r in claim.get("resources", []))
        purpose = sessions.get(claim.get("owner"), {}).get("purpose", "?")
        print(f"  {claim['id']}  {claim.get('kind')}  {keys}  by \"{purpose}\"")
    runtime = state.get("runtime") or {}
    if runtime.get("targetId"):
        print(f"runtime: {runtime.get('targetId')} {runtime.get('status')} uses={len(runtime.get('uses') or [])}")
    if flags.get("bootMismatch"):
        print("\n".join(recovery_lines(root, state)))
    return 0


def report(since_hours: float, min_samples: int = 20) -> int:
    """Summarise the guard log: decisions per rule and shadow agreement with a reference guard."""
    registry = load_registry() or {}
    path = Path(registry.get("log") or DEFAULT_LOG).expanduser()
    cutoff = time.time() - since_hours * 3600
    entries = []
    for file in (path.with_name(path.name + ".1"), path):
        if not file.exists():
            continue
        for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                entry = json.loads(line)
                when = time.mktime(time.strptime(entry["at"][:19], "%Y-%m-%dT%H:%M:%S"))
            except (ValueError, KeyError, json.JSONDecodeError):
                continue
            if when >= cutoff:
                entries.append(entry)
    print(f"{len(entries)} log entries in the last {since_hours:g} h ({path})")
    counts: dict[tuple[str, str], int] = {}
    for entry in entries:
        decision = entry.get("decision") or entry.get("event", "?")
        for rule in entry.get("rules") or ["-"]:
            counts[(rule, decision)] = counts.get((rule, decision), 0) + 1
    for (rule, decision), count in sorted(counts.items()):
        print(f"  {count:5d}  {decision:<18} {rule}")
    shadow = [e for e in entries if e.get("shadow") and "reference" in e]
    if shadow:
        errors = [e for e in shadow if str(e.get("reference", "")).startswith("error")]
        compared = [e for e in shadow if e not in errors]
        agree = [e for e in compared if e.get("ours") == e.get("reference")]
        print(f"shadow comparison: {len(agree)}/{len(compared)} agree, {len(errors)} reference errors")
        pairs: dict[tuple[str, str], int] = {}
        for entry in compared:
            key = (str(entry.get("ours")), str(entry.get("reference")))
            pairs[key] = pairs.get(key, 0) + 1
        for (ours, reference), count in sorted(pairs.items()):
            print(f"  {count:5d}  ours={ours:<6} reference={reference}")
        per_rule: dict[str, list[int]] = {}
        for entry in compared:
            for rule in entry.get("rules") or ["(none)"]:
                per_rule.setdefault(rule, [0, 0])[entry.get("ours") == entry.get("reference")] += 1
        print(f"per rule (disagree/agree; fewer than {min_samples} samples is not yet proven):")
        for rule, (bad, good) in sorted(per_rule.items()):
            flag = "" if bad + good >= min_samples else "  not yet proven"
            print(f"  {bad:4d}/{good:<4d} {rule}{flag}")
        clients: dict[str, int] = {}
        for entry in compared:
            clients[str(entry.get("client"))] = clients.get(str(entry.get("client")), 0) + 1
        print("clients: " + ", ".join(f"{k}={v}" for k, v in sorted(clients.items())))
        for entry in [e for e in compared if e not in agree][:20]:
            print(f"  ours={entry.get('ours')} reference={entry.get('reference')} "
                  f"{','.join(entry.get('rules') or ['-'])} cwd={entry.get('cwd', '')}  {entry.get('text', '')[:120]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pre-tool")
    sub.add_parser("session-end")
    sub.add_parser("validate")
    sub.add_parser("status")
    reporter = sub.add_parser("report")
    reporter.add_argument("--since", type=float, default=24, help="hours of log to read")
    reporter.add_argument("--min-samples", type=int, default=20, help="samples a rule needs to count as proven")
    check = sub.add_parser("check")
    check.add_argument("--tool", default="Bash")
    check.add_argument("--cwd", default="")
    check.add_argument("text", help="the shell command, or a JSON tool input for other tools")
    raw = sys.argv[1:] if argv is None else argv
    if raw[:1] in (["pre-tool"], ["session-end"]):
        args, _ = parser.parse_known_args(raw[:1])
    else:
        args = parser.parse_args(raw)

    if args.command == "validate":
        try:
            registry = load_registry()
        except RegistryError as error:
            print(error)
            return 1
        if registry is None:
            print(f"no registry at {registry_path()}")
            return 0
        for skipped in registry.get("_skipped", []):
            print(f"skipped fragment {skipped}")
        print(f"ok: {registry_path()}")
        return 1 if registry.get("_skipped") else 0
    if args.command == "status":
        return status()
    if args.command == "report":
        return report(args.since, args.min_samples)
    if args.command == "check":
        registry = load_registry()
        if registry is None:
            print(f"no registry at {registry_path()}")
            return 0
        try:
            tool_input = json.loads(args.text) if args.tool not in ("Bash", "PowerShell", "Monitor") else None
        except json.JSONDecodeError:
            tool_input = None
        tool_input = tool_input if isinstance(tool_input, dict) else {"command": args.text}
        for rule, text in matching_rules(registry, args.tool, tool_input, args.cwd):
            print(f"{rule.id}: {rule.mode} {', '.join(rule.keys if rule.mode == 'claim' else [str(rule.target)])}"
                  + (" (strict)" if rule.strict else ""))
        return 0

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw or "{}")
        if args.command == "pre-tool":
            decision = pre_tool(payload if isinstance(payload, dict) else {}, raw)
            if decision:
                print(json.dumps(decision))
        else:
            session_end(payload if isinstance(payload, dict) else {})
    except Exception as error:  # Fail open: a broken guard must never block work.
        print(json.dumps({"systemMessage": f"Resource guard skipped: {type(error).__name__}: {error}"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
