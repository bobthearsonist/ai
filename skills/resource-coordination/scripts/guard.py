#!/usr/bin/env python3
"""Registry-driven hook that checks tool calls against the resource ledger.

A per-machine registry (scripts/ledger_registry.py) lists shared resources and the command
patterns that act on them. Before a matching tool call runs, the guard reads the ledger and
checks the access each matched rule requires from the calling harness session:

  claim   an exclusive claim (held or attention, never orphaned) covering every key the command names
  use     any claim covering every key the command names
  ask     the user's approval: Claude Code shows a prompt; unattended sessions are denied instead
  deny    never; the command is not for agents to run

A rule's `instance` condition derives the keys from the command (flags, captures, positional
words, the working directory), so one rule covers every instance of a resource type. Each key
must be covered by one of the session's claims; a name the command does not spell needs a claim
on the type root. `started: true` also requires the instance to be recorded running.

Without that access the guard denies the call, naming every key the command needs. A rule
without `instance` lets the identical command through once when it is retried soon after a
denial and nobody else holds the resource, so a false match costs one retry.

Subcommands:
  pre-tool     PreToolUse hook: JSON on stdin, decision JSON on stdout.
  session-end  SessionEnd hook: leave every ledger session of the client session.
  check        Show which registry rules a command would trigger, and the keys it names.
  validate     Check the registry and exit non-zero on errors.
  status       Show live sessions, claims, instances and pools, and how to adopt (read-only).
  report       Summarise the guard log, including shadow-mode agreement with a reference guard.

Shadow mode ("shadow" in the registry, or RESOURCE_GUARD_SHADOW=1) evaluates every call
and logs the decision, optionally next to a reference guard's decision, but enforces
nothing.

Design rules:
  - No registry file means no rules and no effect.
  - Never create the ledger root: the ledger is read only when state.json exists.
  - Fail open: when the guard, the registry or the ledger read fails, allow the call and say so.
  - Never acquire access on the session's behalf: nothing could guarantee the release.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:  # `python -I` leaves the script's folder off the path
    sys.path.insert(0, str(HERE))

import ledger_keys  # noqa: E402
import ledger_registry  # noqa: E402
from ledger_registry import MatchTimeout, RegistryError  # noqa: E402,F401

COORDINATOR = HERE / "resource_room.py"
DEFAULT_LOG = Path.home() / ".local" / "state" / "resource-coordination" / "guard.log"
OWN_PLUGIN = "resource-coordination"
LEDGER_TIMEOUT = 6
RETRY_WINDOW = 600          # seconds a denied command may be retried
MARKER_MAX_AGE = 86400      # markers older than this are deleted
LOG_MAX_BYTES = 5 * 1024 * 1024
MATCH_BUDGET = 4  # seconds for all pattern matching in one call; then fail open
FLAGS = ledger_registry.FLAGS
HELD_STATES = ("held", "attention")  # an orphaned claim is not access
UNATTENDED_MODES = ("bypassPermissions", "dontAsk")
UNSPELLED = re.compile(r"[$`*?\[\]{}%]")
COORDINATOR_CALL = re.compile(
    r"""^\s*["']?(?:[^"'\s]*[/\\])?(?:python[\d.]*|py)(?:\.exe)?["']?(?:\s+-\S+)*\s+["']?[^"'\s]*resource_room\.py\b""",
    FLAGS)
CD_NAMES = {"cd", "chdir", "sl", "set-location", "pushd", "push-location"}
POPD_NAMES = {"popd", "pop-location"}
HEREDOC = re.compile(r"""<<-?\s*(?P<q>['"]?)(?P<tag>[A-Za-z_]\w*)(?P=q)""")
COMMAND_WORD = re.compile(r"""^(\s*(?:&\s*)?)(?:"([^"]*)"|'([^']*)'|([^\s"']+))""")


class Rule:
    def __init__(self, resource: dict, rule: dict):
        self.resource = resource
        self.rule = rule
        self.id = rule["id"]
        self.mode = rule.get("mode", "claim")
        self.strict = bool(rule.get("strict", False))
        self.key = resource["key"]
        self.instance = rule.get("instance")
        self.unreadable = rule.get("unreadable", "allow")
        self.requires_ledger = rule.get("requires_ledger", False)

    @property
    def label(self) -> str:
        return f"{self.instance['type']} instances" if self.instance else self.key


CWD_LINE = re.compile(r"^# cwd: (.*)$", re.M)


def with_cwd(context: str, cwd: str) -> str:
    lines = [line for line in context.split("\n") if line and not CWD_LINE.match(line)]
    return "\n".join([f"# cwd: {cwd}"] * bool(cwd) + lines)


class Match:
    def __init__(self, rule: Rule, text: str, context: str):
        self.rule, self.text, self.context = rule, text, context
        found = CWD_LINE.search(context)
        self.cwd = found.group(1) if found else ""


# Registry ------------------------------------------------------------------

def registry_path() -> Path:
    return ledger_registry.registry_path()


def load_registry() -> dict | None:
    """The normalised registry, or None when this machine has none."""
    path = registry_path()
    if not path.is_file():
        return None
    return ledger_registry.load(path)


def root_path(registry: dict) -> Path:
    override = os.environ.get("RESOURCE_LEDGER_ROOT")
    return Path(override or registry.get("root") or ledger_registry.DEFAULT_ROOT).expanduser()


def plugin_name() -> str:
    """The name of the plugin this copy of the guard runs for (its own name outside a plugin)."""
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if root:
        try:
            data = json.loads((Path(root) / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
            if isinstance(data.get("name"), str) and data["name"]:
                return data["name"]
        except (OSError, ValueError, AttributeError):
            pass
    return OWN_PLUGIN


def installed_guards() -> set[str]:
    """Names of this plugin and of every installed plugin that ships a copy of the guard."""
    names = {plugin_name().casefold()}
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    for base in (claude / "plugins", Path.home() / ".copilot" / "installed-plugins"):
        for depth in range(1, 6):
            for manifest in base.glob("*/" * depth + ".claude-plugin/plugin.json"):
                root = manifest.parent.parent
                if not ((root / "scripts" / "guard.py").is_file() or any(root.glob("skills/*/scripts/guard.py"))):
                    continue
                try:
                    names.add(str(json.loads(manifest.read_text(encoding="utf-8"))["name"]).casefold())
                except (OSError, ValueError, KeyError, TypeError):
                    pass
    return names


def another_guard_enforces(registry: dict) -> bool:
    named = registry.get("guard")
    return bool(named) and str(named).casefold() != plugin_name().casefold()


def contains_map(registry: dict) -> dict[str, list[str]]:
    result = {}
    for resource in registry.get("resources", []):
        try:
            result[ledger_keys.canonical(resource["key"])] = list(resource.get("contains", []))
        except ledger_keys.KeyFormatError:
            pass
    return result


# Matching ------------------------------------------------------------------

def split_command(command: str, powershell: bool = False) -> list[str]:
    """Split a shell command on unquoted ; & | and newlines, so each part is judged alone.

    Line continuations are joined and comments dropped. A heredoc or here-string body is
    folded into every part of the line that opens it, as one quoted argument, so
    `ssh host <<EOF ... EOF` is judged as `ssh host '<body>'`.
    """
    parts, unterminated = _split(command, powershell, False)
    if unterminated and not powershell:
        # `"C:\dir\"` is a Windows path, not an escaped quote that swallows the rest.
        parts = _split(command, powershell, True)[0]
    return parts


def _split(command: str, powershell: bool, windows_paths: bool) -> tuple[list[str], bool]:
    parts, current, quote, i = [], [], None, 0
    line_start = 0  # index in parts where the current line began
    opened_at = 0   # where the current quoted string began
    heredocs, extra = [], []
    continuation = "`" if powershell else "\\"

    def flush():
        parts.append("".join(current))
        current.clear()

    def fold(body: str, first: int):
        folded = " '" + body.replace("'", '"') + "'"
        for index in range(first, len(parts)):
            parts[index] += folded

    while i < len(command):
        char = command[i]
        if quote:
            escapes = (quote == '"' and char == continuation) or (quote == "$'" and char == "\\")
            if escapes and windows_paths and command[i + 1:i + 2] == '"' \
                    and re.match(r"[A-Za-z]:\\|\\\\", command[opened_at:opened_at + 3]) \
                    and (i + 2 >= len(command) or command[i + 2] in " \t\r\n;&|)"):
                escapes = False
            if escapes and i + 1 < len(command):
                current.append(command[i:i + 2])
                i += 2
                continue
            if quote == '"' and command.startswith("$(", i):
                # Quotes and newlines inside a substitution do not end the outer string.
                end = closing(command, i + 2, powershell)
                current.append(command[i:end + 1])
                i = end + 1
                continue
            current.append(char)
            if char == quote[-1]:
                quote = None
        elif char == continuation and command.startswith(("\n", "\r\n"), i + 1):
            if powershell:
                current.append(" ")
            i += 2 if command[i + 1] == "\n" else 3
            continue
        elif powershell and command[i:i + 2] in ("@'", '@"') and command[i + 2:i + 4].lstrip("\r").startswith("\n"):
            mark = command[i + 1]
            end = command.find("\n" + mark + "@", i + 2)
            end = len(command) if end < 0 else end
            body = command[command.index("\n", i) + 1:end]
            if mark == '"':
                extra += [p for inner in substitutions(body, True, quoted=True) for p in split_command(inner, True)]
            current.append("'" + "; ".join(b.strip() for b in body.split("\n") if b.strip()).replace("'", '"') + "'")
            i = end + 3
            continue
        elif powershell and command.startswith("<#", i):
            end = command.find("#>", i + 2)
            i = len(command) if end < 0 else end + 2
            continue
        elif not powershell and char == "'" and current and current[-1] == "$":
            quote = "$'"
            current.append(char)
        elif char in "'\"":
            quote, opened_at = char, i + 1
            current.append(char)
        elif char == continuation and i + 1 < len(command):
            current.append(command[i:i + 2])
            i += 1
        elif char == "#" and (not current or current[-1][-1:].isspace()):
            end = command.find("\n", i)
            i = len(command) if end < 0 else end
            continue
        elif not powershell and command.startswith("<<", i) and command[i + 2:i + 3] != "<" \
                and command[i - 1:i] != "<" and "((" not in "".join(current) and HEREDOC.match(command, i):
            opener = HEREDOC.match(command, i)
            heredocs.append((opener.group("tag"), bool(opener.group("q"))))
            i = opener.end()
            continue
        elif char == "\n":
            flush()
            if heredocs:
                lines = command[i + 1:].split("\n")
                used, bodies, row = 0, [], 0
                for tag, quoted in heredocs:
                    body = []
                    while row < len(lines):
                        line = lines[row]
                        row += 1
                        used += len(line) + 1
                        if line.strip() == tag:
                            break
                        body.append(line.strip())
                    if not quoted:  # the shell runs substitutions in an unquoted heredoc
                        extra += [p for inner in substitutions("\n".join(body), False, quoted=True)
                                  for p in split_command(inner)]
                    bodies.append("; ".join(b for b in body if b))
                fold("; ".join(bodies), line_start)
                heredocs = []
                i += used
            line_start = len(parts)
        elif char in ";&|":
            flush()
        else:
            current.append(char)
        i += 1
    flush()
    cleaned = []
    for part in parts:
        part = part.strip()
        # Subshells, groups and negation do not change what the command does.
        part = part[len(re.match(r"^(?:[({!]\s*)*", part).group(0)):]
        part = trim_brackets(part)
        if part:
            cleaned.append(part)
    return cleaned + extra, quote is not None


QUOTED = re.compile(r""""(?:[^"\\]|\\.)*"|'[^']*'""")


def trim_brackets(part: str) -> str:
    """Drop closing brackets at the end that nothing in the part opened."""
    bare = QUOTED.sub("", part)
    for opening, shut in (("(", ")"), ("{", "}")):
        surplus = bare.count(shut) - bare.count(opening)
        while surplus > 0 and part.rstrip().endswith(shut):
            part = part.rstrip()[:-1]
            surplus -= 1
    return part.strip()


def closing(text: str, start: int, powershell: bool) -> int:
    """The index of the `)` that closes a substitution opened just before `start`."""
    depth, quote, i, heredocs = 1, None, start, []
    escape = "`" if powershell else "\\"
    while i < len(text):
        char = text[i]
        if quote:
            if char == escape and quote == '"':
                i += 1
            elif quote == '"' and text.startswith("$(", i):
                i = closing(text, i + 2, powershell)
            elif char == quote:
                quote = None
        elif char == escape:
            i += 1
        elif char in "'\"":
            quote = char
        elif not powershell and text.startswith("<<", i) and HEREDOC.match(text, i):
            opener = HEREDOC.match(text, i)
            heredocs.append(opener.group("tag"))
            i = opener.end()
            continue
        elif char == "\n" and heredocs:
            for tag in heredocs:
                end = re.compile(rf"^[ \t]*{tag}[ \t\r]*$", re.M).search(text, i + 1)
                i = end.end() if end else len(text)
            heredocs = []
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                return i
        i += 1
    return len(text)


def substitutions(text: str, powershell: bool, quoted: bool = False) -> list[str]:
    """The commands a part runs inside `$(...)`, backticks and `<(...)`. Single quotes make
    them plain text; `quoted` treats the whole text as inside double quotes."""
    found, double, i = [], False, 0
    escape = "`" if powershell else "\\"
    while i < len(text):
        char = text[i]
        if char == escape:
            i += 2
            continue
        if char == "'" and not double and not quoted:
            if not powershell and text[i - 1:i] == "$":
                i += 1
                while i < len(text) and text[i] != "'":
                    i += 2 if text[i] == "\\" else 1
            else:
                end = text.find("'", i + 1)
                i = len(text) if end < 0 else end
        elif char == '"' and not quoted:
            double = not double
        elif text.startswith("$(", i) or (not powershell and not double and not quoted
                                          and text[i:i + 2] in ("<(", ">(")):
            end = closing(text, i + 2, powershell)
            found.append(text[i + 2:end])
            i = end
        elif char == "`" and not powershell:
            end = i + 1
            while end < len(text) and text[end] != "`":
                end += 2 if text[end] == "\\" else 1
            found.append(text[i + 1:end])
            i = end
        i += 1
    return found


def dequote(text: str) -> str:
    """Drop the quotes around single plain words, so `--context "dev"` matches like `--context dev`."""
    return QUOTED.sub(lambda m: m.group(0)[1:-1] if PLAIN.fullmatch(m.group(0)[1:-1]) else m.group(0), text)


PLAIN = re.compile(r"""[^\s"';&|<>()$`#]+""")


# Command position ----------------------------------------------------------

WORD = re.compile(r"""\s*((?:"(?:[^"\\]|\\.)*"|'[^']*'|[^\s"']+)+)""")
KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "try", "finally", "exec", "builtin",
            "&", "!", "{", "(", "."}
ASSIGNMENT = re.compile(r"^(?:[A-Za-z_]\w*\+?=|\$[\w:]+=)")
# Programs that run the command that follows them, with their options that take a value.
WRAPPERS = {"sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-U", "-r", "-t"}, "gsudo": {"-u"},
            "env": {"-u", "-C", "--chdir"}, "time": {"-o", "-f"}, "nice": {"-n"}, "nohup": set(),
            "winpty": set(), "setsid": set(), "stdbuf": set(), "command": set(),
            "timeout": {"-s", "-k", "--signal", "--kill-after"},
            "xargs": {"-n", "-I", "-P", "-L", "-d", "-E", "-s"}}
SHELLS = {"bash", "sh", "zsh", "dash"}
BLOCK = re.compile(r"(?<=[\s)])\{(?=\s)")


def strip_wrappers(text: str) -> str:
    """`text` from the first word that is not a keyword, assignment or wrapper."""
    pos = 0
    while True:
        found = WORD.match(text, pos)
        if not found:
            return text[pos:].strip()
        word = found.group(1)
        variable = re.compile(r"\s*\$[\w:]+\s*=\s*").match(text, pos)
        if variable:
            pos = variable.end()
            continue
        name = bare_name(word.lstrip("({!&"))
        if word.startswith(("(", "{", "&", "!")) and len(word) > 1:
            pos = found.start(1) + 1
            continue
        substitution = word.find("$(") if ASSIGNMENT.match(word) else -1
        if substitution >= 0:  # its words are not the command that follows the assignment
            pos = closing(text, found.start(1) + substitution + 2, False) + 1
            continue
        if word in KEYWORDS or ASSIGNMENT.match(word):
            pos = found.end()
            continue
        if name not in WRAPPERS:
            return text[found.start(1):]
        pos, takes, duration = found.end(), WRAPPERS[name], name == "timeout"
        while (option := WORD.match(text, pos)):
            value = option.group(1)
            if value.startswith("-"):
                if name == "command" and value in ("-v", "-V"):
                    return ""  # a lookup runs nothing
                pos = option.end()
                if value in takes and (skipped := WORD.match(text, pos)):
                    pos = skipped.end()
            elif duration:
                pos, duration = option.end(), False
            else:
                break


def bare_name(word: str) -> str:
    name = re.split(r"[\\/]", word.strip("\"'"))[-1]
    return re.sub(r"\.(?:exe|cmd|ps1)$", "", name, flags=re.IGNORECASE).casefold()


def inner_script(head: str) -> tuple[str, bool] | None:
    """The script a shell is handed as an argument, and whether it is PowerShell."""
    words = WORD.findall(head)
    if len(words) < 2:
        return None
    name, args = bare_name(words[0]), words[1:]
    powershell = name in ("pwsh", "powershell")
    if name in SHELLS:
        flag = next((n for n, w in enumerate(args) if re.fullmatch(r"-[a-z]*c", w)), None)
        if flag is not None:
            rest = args[flag + 1:flag + 2]
        else:  # a folded heredoc
            rest = args if len(args) == 1 and args[0][:1] == "'" and " " in args[0] else []
    elif powershell:
        flag = next((n for n, w in enumerate(args) if w.casefold() in ("-c", "-command")), None)
        rest = [] if flag is None else args[flag + 1:]
    elif name == "cmd":
        flag = next((n for n, w in enumerate(args) if w.casefold() in ("/c", "/k", "//c")), None)
        rest = [] if flag is None else args[flag + 1:]
        powershell = True  # backslashes are literal there too
    else:
        return None
    if not rest:
        return None
    script = " ".join(rest)
    if len(rest) == 1 and len(script) > 1 and script[0] == script[-1] and script[0] in "'\"":
        script = script[1:-1].replace('\\"', '"') if script[0] == '"' else script[1:-1]
    return script, powershell


def command_heads(part: str, powershell: bool, cwd: str = "", depth: int = 0) -> list[tuple[str, str]]:
    """What a part runs, as (text from the command word, working directory): wrappers
    stripped, script blocks and `shell -c` scripts opened. Quoted arguments are never a
    command position."""
    heads = []
    masked = QUOTED.sub(lambda m: "_" * len(m.group(0)), part)
    for start in [0] + [m.end() for m in BLOCK.finditer(masked)]:
        head = trim_brackets(strip_wrappers(part[start:]))
        if not head:
            continue
        heads.append((normalize_command(head), cwd))
        script = inner_script(head) if depth < 3 else None
        if script:
            inner_cwd, stack = cwd, []
            for inner in split_command(*script):
                moved = change_directory(inner, inner_cwd, stack)
                if moved is None:
                    heads += command_heads(inner, script[1], inner_cwd, depth + 1)
                else:
                    inner_cwd = moved
    return heads


def absolute(path: str) -> bool:
    return path.startswith(("/", "~", "\\")) or re.match(r"^[A-Za-z]:", path) is not None


def script_context(part: str, cwd: str) -> list[str]:
    """Context lines that keep what normalising the command word drops: the part as typed
    and, for a command run by path, the resolved path."""
    head = strip_wrappers(part)
    found = COMMAND_WORD.match(head)
    if not found or normalize_command(head) == head:
        return []
    word = next(group for group in found.groups()[1:] if group is not None)
    lines = ["# raw: " + " ".join(part.split())]
    if "/" in word or "\\" in word:
        path = word.replace("\\", "/")
        if not absolute(word) and cwd:
            path = posixpath.normpath(f"{cwd.replace(chr(92), '/')}/{path}")
        lines.append(f"# script: {path}")
    return lines


COMPOSE_ENV = re.compile(r"^(?:export\s+)?(COMPOSE_(?:FILE|PROJECT_NAME|PROJECT_DIRECTORY))=(\S+)\s*$")
MAX_MATCH_TEXT = 8000  # cap the text a pattern scans, so a huge command cannot stall the hook


def change_directory(part: str, cwd: str, stack: list[str]) -> str | None:
    """The working directory after `part`, or None when the part does not change it."""
    first = part.split(None, 1)[:1]
    if not first or first[0].casefold() not in CD_NAMES | POPD_NAMES:
        return None  # spares every other part a full tokenise
    words = shell_words(part)
    if not words:
        return None
    name, args = words[0].casefold(), words[1:]
    for index, word in enumerate(args):
        if word and not word.strip("<>&"):
            args = args[:index]  # redirections
            break
    if name in POPD_NAMES:
        return stack.pop() if stack else ""
    if name not in CD_NAMES:
        return None
    paths, named = [], False
    for word in args:
        if word.casefold() in ("-path", "-literalpath", "-passthru", "--") \
                or re.fullmatch(r"-[LPe@]+|/d", word):
            named = True
        elif word == "-" or not word.startswith("-"):
            paths.append(word)
    if len(paths) != 1:
        return None
    path = paths[0]
    if name in ("pushd", "push-location"):
        stack.append(cwd)
    if path == "-" or "$" in path:
        return ""  # unknown
    if absolute(path) or not cwd:
        return path
    return posixpath.normpath(f"{cwd}/{path}")


def command_units(tool_input: dict, cwd: str, powershell: bool = False) -> list[tuple[str, str, str]]:
    """Return (text, context, part as typed): one per command part, or the whole JSON input.

    The context carries the working directory and compose variables that earlier parts set.
    """
    command = tool_input.get("command")
    if not isinstance(command, str):
        return [(json.dumps(tool_input, sort_keys=True), f"# cwd: {cwd}" if cwd else "", "")]
    units, env, stack = [], {}, []
    pending = split_command(command, powershell)
    while pending:
        part = pending.pop(0)
        for inner in reversed(substitutions(part, powershell)):
            pending[:0] = split_command(inner, powershell)
        moved = change_directory(part, cwd, stack)
        if moved is not None:
            cwd = moved
            continue
        setting = COMPOSE_ENV.match(part)
        if setting:
            env[setting.group(1)] = setting.group(2)
            continue
        context = "\n".join([f"# cwd: {cwd}"] * bool(cwd) + [f"# env: {k}={v}" for k, v in env.items()]
                            + script_context(part, cwd))
        units.append((normalize_command(part), context, part))
    return units


def normalize_command(text: str) -> str:
    """Reduce the command word to its bare name: path, quotes, a leading `&` and a
    .exe/.cmd/.ps1 suffix are dropped, so `& "C:\\tools\\k3d.exe" ...` reads as `k3d ...`."""
    found = COMMAND_WORD.match(text)
    if not found:
        return text
    word = next(group for group in found.groups()[1:] if group is not None)
    name = re.split(r"[\\/]", word)[-1]
    name = re.sub(r"\.(?:exe|cmd|ps1)$", "", name, flags=re.IGNORECASE)
    return (name or word) + text[found.end():]


# A regex search never yields the interpreter, so a deadline can only be checked between
# searches; where the platform has interval timers, matching_rules also interrupts a search.
_DEADLINE: list = [None]


def search(pattern: str, text: str) -> bool:
    if _DEADLINE[0] is not None and time.monotonic() > _DEADLINE[0]:
        raise MatchTimeout(f"pattern matching took longer than {MATCH_BUDGET} s")
    return re.search(pattern, text[:MAX_MATCH_TEXT], FLAGS) is not None


WRITES = re.compile(r"(?<![0-9&<])>{1,2}(?![&>])|\btee\b|\bdd\b[^|;&]*\bof=|\b(?:cp|mv|install|ln|sed\s+-i)\b")


def writes_files(text: str) -> bool:
    """Whether a part redirects into a file or copies over one (quoted text ignored)."""
    unquoted = re.sub(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"", "", text)
    return WRITES.search(unquoted) is not None


def exempt(registry: dict, text: str) -> bool:
    """Coordinator calls and ignored commands are not judged (their substitutions still are).
    An ignored command that writes a file is judged, so `echo ... > file` cannot hide."""
    if writes_files(text):
        return False
    if COORDINATOR_CALL.search(text) and ("resource-coordination/scripts/resource_room.py" in text.replace("\\", "/")
                                          or str(COORDINATOR) in text):
        return True
    return any(search(p, text) for p in registry.get("ignore", []))


def rule_matches(raw: dict, tool_name: str, text: str, context: str, heads=()) -> bool:
    if not re.fullmatch(raw.get("tool", "Bash|PowerShell|Monitor"), tool_name, FLAGS):
        return False
    forms = list(dict.fromkeys((text, dequote(text))))
    commands = as_list(raw.get("command"))
    if commands and not any(re.match(p, form[:MAX_MATCH_TEXT], FLAGS)
                            for p in commands for head in heads for form in dict.fromkeys((head, dequote(head)))):
        return False
    # Each pattern sees the text alone first, so an end anchor is not defeated by the context.
    scopes = forms + ([f"{form}\n{context}" for form in forms] if context else [])
    return (all(any(search(p, scope) for scope in scopes) for p in raw.get("all", []))
            and not any(search(p, form) for p in raw.get("none", []) for form in forms))


def matching_rules(registry: dict, tool_name: str, tool_input: dict, cwd: str = "") -> list[Match]:
    """Matching under a time budget; a pattern that takes too long raises MatchTimeout, which
    the caller turns into a fail-open."""
    _DEADLINE[0] = time.monotonic() + MATCH_BUDGET
    timer = hasattr(signal, "setitimer") and hasattr(signal, "SIGALRM")
    previous = None
    if timer:
        def expired(*_):
            raise MatchTimeout(f"pattern matching took longer than {MATCH_BUDGET} s")
        try:
            previous = signal.signal(signal.SIGALRM, expired)
            signal.setitimer(signal.ITIMER_REAL, MATCH_BUDGET)
        except ValueError:  # not the main thread
            timer = False
    try:
        return _matching_rules(registry, tool_name, tool_input, cwd)
    finally:
        _DEADLINE[0] = None
        if timer:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)


def _matching_rules(registry: dict, tool_name: str, tool_input: dict, cwd: str = "") -> list[Match]:
    """Return the rules this tool call triggers, with the text and context each one matched.

    Rules with "scope": "command" see the whole command at once, for actions split across
    parts (for example `pgrep -f x | xargs kill`); every other rule sees one part at a time.
    """
    matches, seen = [], set()
    powershell = tool_name.casefold() == "powershell"
    units = command_units(tool_input, cwd, powershell)
    whole = tool_input.get("command") if isinstance(tool_input.get("command"), str) else json.dumps(tool_input)
    whole_context = f"# cwd: {cwd}" if cwd else ""
    heads: dict[tuple[str, str], list[tuple[str, str]]] = {}

    def heads_of(part: str, at: str) -> list[tuple[str, str]]:
        if (part, at) not in heads:
            heads[part, at] = command_heads(part, powershell, at) if part else []
        return heads[part, at]

    def directory(context: str) -> str:
        found = CWD_LINE.search(context)
        return found.group(1) if found else ""

    for resource in registry["resources"]:
        for raw in resource.get("rules", []):
            if raw.get("scope") != "command":
                continue
            every = [h for _, context, part in units for h, _ in heads_of(part, directory(context))] \
                if raw.get("command") else []
            if rule_matches(raw, tool_name, whole, whole_context, every):
                seen.add(raw["id"])
                matches.append(Match(Rule(resource, raw), whole, whole_context))
    for text, context, part in units:
        if exempt(registry, text):
            continue
        for resource in registry["resources"]:
            for raw in resource.get("rules", []):
                if raw["id"] in seen or raw.get("scope") == "command":
                    continue
                if raw.get("command"):
                    # Names are read from the command that matched, not from what wraps it.
                    found = [(head, with_cwd(context, at)) for head, at in heads_of(part, directory(context))
                             if rule_matches(raw, tool_name, text, context, [head])]
                else:
                    found = [(text, context)] if rule_matches(raw, tool_name, text, context) else []
                for judged, where in found:
                    if (raw["id"], judged, where) not in seen:
                        seen.add((raw["id"], judged, where))
                        matches.append(Match(Rule(resource, raw), dequote(judged), where))
    return matches


# Instances -----------------------------------------------------------------

def as_list(value) -> list:
    return [] if value is None else value if isinstance(value, list) else [value]


def unquote(word: str) -> str:
    parts = shell_words(word)  # keeps the backslashes of Windows paths
    return parts[0] if parts and len(parts) == 1 else word


def shell_words(text: str) -> list[str] | None:
    """Words as a shell reads them (quotes removed); None when the text does not parse.
    Backslashes stay literal so Windows paths survive; `2>file` loses its descriptor."""
    text = re.sub(r"(?<=\s)\d(?=[<>])", "", text)
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.escape = ""
        return list(lexer)
    except ValueError:
        return None


def positional_words(after: str, text: str, value_flags=()) -> list[str] | None:
    """Every positional word after the `after` match: flags and redirections (with their
    targets) are skipped. None when the text does not parse."""
    if _DEADLINE[0] is not None and time.monotonic() > _DEADLINE[0]:
        raise MatchTimeout(f"pattern matching took longer than {MATCH_BUDGET} s")
    match = re.search(after, text[:MAX_MATCH_TEXT], FLAGS)
    if not match:
        return []
    words = shell_words(text[match.end():])
    if words is None:
        return None
    names, skip = [], False
    for word in words:
        if skip:
            skip = False
            continue
        if word and not word.strip("();<>|&"):
            if "<" in word or ">" in word:
                skip = True
                continue
            break  # a control operator ends the command
        if word.startswith("-"):
            skip = word in value_flags
            continue
        names.append(word)
    return names


def flag_values(words: list[str], flags: list[str], attached: bool = False) -> list[str]:
    found = []
    for index, word in enumerate(words):
        for flag in flags:
            if word == flag and index + 1 < len(words):
                found.append(words[index + 1])
            elif attached and len(flag) == 2 and flag[0] == "-" and len(word) > 2 and word.startswith(flag):
                found.append(word[3 if word[2] in "=:" else 2:])
            elif flag.startswith("-") and word.startswith(flag + "="):
                found.append(word[len(flag) + 1:])
    return found


def resolve_instance(cond: dict, definition: dict, text: str, cwd: str) -> tuple[list[str], bool]:
    """Return (the keys the command names, whether it also names something it does not spell).

    Each part takes the first source that names it: flags, capture, args_after, cwd, default.
    The first source decides how many instances there are; later sources fill the parts it left.
    """
    if any(search(pattern, text) for pattern in as_list(cond.get("opaque"))):
        return [], True
    words = shell_words(text)
    if words is None:
        return [], True
    names = [part["name"] for part in definition["parts"]]
    sources: list[list[dict]] = []
    paths = {part["name"] for part in definition["parts"] if part.get("kind") == "path"}

    def anchored(partial: dict) -> dict:
        """Relative paths the command spells are relative to where it runs, not to the hook."""
        result = dict(partial)
        for part in paths & set(result):
            value = result[part]
            if value and not absolute(value) and not UNSPELLED.search(value):
                base = cwd.replace("\\", "/")
                result[part] = posixpath.normpath(f"{base}/" + value.replace("\\", "/")) if absolute(cwd) else "$unknown"
        return result

    flag_names = cond.get("flags") or {}
    flagged = {part: found for part, flags in flag_names.items()
               if (found := flag_values(words, flags, cond.get("attached_values", False)))}
    if flagged:
        count = max(len(found) for found in flagged.values())
        sources.append([anchored({part: found[min(index, len(found) - 1)] for part, found in flagged.items()})
                        for index in range(count)])
    if cond.get("capture"):
        scan = text[:MAX_MATCH_TEXT]
        found = list(re.finditer(cond["capture"], scan, FLAGS)) if cond.get("capture_all") else \
            [m for m in [re.search(cond["capture"], scan, FLAGS)] if m]
        partials = [{k: unquote(v) for k, v in m.groupdict().items() if v} for m in found]
        partials = [p for p in partials if p]
        if partials:
            sources.append([anchored(p) for p in partials])
    if cond.get("args_after"):
        takes_value = set(cond.get("value_flags") or []).union(*flag_names.values())
        positional = positional_words(cond["args_after"], text, takes_value)
        if positional is None:
            return [], True
        if positional:
            sources.append([anchored({names[0]: word}) for word in positional] if len(names) == 1
                           else [anchored(dict(zip(names, positional)))])
    if cond.get("cwd") and cwd:
        found = re.search(cond["cwd"], cwd, FLAGS)
        named = {k: v for k, v in found.groupdict().items() if v} if found else {}
        if named:
            sources.append([named])
    if cond.get("default"):
        sources.append([dict(cond["default"])])
    primary = sources[0] if sources else [{}]
    fillers = [source[0] for source in sources[1:]]
    keys, hidden = [], False
    for partial in primary:
        parts = dict(partial)
        for filler in fillers:
            for part, value in filler.items():
                parts.setdefault(part, value)
        parts.update(cond.get("fixed") or {})
        for part, value in list(parts.items()):
            prefix = (cond.get("strip") or {}).get(part)
            if prefix and value.casefold().startswith(prefix.casefold()):
                value = value[len(prefix):]
            rewrite = {a.casefold(): b for a, b in ((cond.get("map") or {}).get(part) or {}).items()}
            parts[part] = rewrite.get(value.casefold(), value)
        if names[0] not in parts or any(UNSPELLED.search(value) for value in parts.values()):
            hidden = True
            continue
        try:
            identity = ledger_keys.render(definition, parts)
            if cond.get("subkey"):
                identity = ledger_keys.with_subkey(identity, *as_list(cond["subkey"]))
        except ledger_keys.KeyFormatError:
            hidden = True
            continue
        keys.append(identity)
    return list(dict.fromkeys(keys)), hidden


def rule_needs(registry: dict, rule: Rule, group: list[Match]) -> tuple[list[str], list[str]]:
    """The keys a rule's matches name, and the type roots needed for names they do not spell."""
    if not rule.instance:
        return [rule.key], []
    definition = registry["types"][rule.instance["type"]]
    keys, roots = [], []
    for match in group:
        found, hidden = resolve_instance(rule.instance, definition, match.text, match.cwd)
        keys += found
        if hidden:
            roots.append(ledger_keys.root(definition["type"]))
    return list(dict.fromkeys(keys)), list(dict.fromkeys(roots))


# Ledger --------------------------------------------------------------------

EMPTY_STATE = {"sessions": [], "claims": [], "requests": [], "instances": []}


def inspect_ledger(root: Path, registry_file: Path | None = None) -> tuple[dict | None, dict, str | None]:
    """Return (state, info, problem). A missing ledger is an empty state, not a problem.

    `info` carries the inspect result's `alive`, `pools` and `bootChanged`, or `missing`.
    A busy ledger is retried once; a problem that starts with "busy" is transient.
    """
    state, info, problem = _inspect_once(root, registry_file)
    if problem and problem.startswith("busy"):
        time.sleep(0.3)
        state, info, problem = _inspect_once(root, registry_file)
    return state, info, problem


def coordinator_command(root: Path, registry_file: Path | None, action: str) -> list[str]:
    command = [sys.executable, str(COORDINATOR), "--root", str(root)]
    if registry_file:
        command += ["--registry", str(registry_file)]
    return command + ["--action", action]


def _inspect_once(root: Path, registry_file: Path | None) -> tuple[dict | None, dict, str | None]:
    if not (root / "state.json").is_file():
        return dict(EMPTY_STATE), {"missing": True}, None
    try:
        completed = subprocess.run(coordinator_command(root, registry_file, "inspect"),
                                   capture_output=True, text=True, timeout=LEDGER_TIMEOUT)
        envelope = json.loads(completed.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as error:
        return None, {}, f"the resource ledger could not be read ({type(error).__name__})"
    if not envelope.get("ok"):
        code = envelope.get("code") or f"exit {completed.returncode}"
        if code == "Busy":
            return None, {}, "busy: another process holds the resource ledger"
        return None, {}, f"the resource ledger refused inspect ({code}: {envelope.get('message', '')})"
    data = envelope["data"]
    info = {k: data.get(k) for k in ("alive", "pools", "bootChanged") if data.get(k) is not None}
    return data["state"], info, None


def my_sessions(state: dict, client_session: str) -> set[str]:
    return {s["id"] for s in state.get("sessions", [])
            if s.get("clientSession") == client_session and not s.get("left")}


def claim_identities(claim: dict, exclusive_only: bool = False) -> list[str]:
    return [r["identity"] for r in claim.get("resources", [])
            if r.get("kind") == "key" and (not exclusive_only or r.get("mode") == "exclusive")]


def expanded(identities: list[str], contains: dict) -> list[str]:
    try:
        return ledger_keys.expand_contains(identities, contains)
    except ledger_keys.KeyFormatError:
        return list(identities)


def access(state: dict, mine: set[str], contains: dict, exclusive_only: bool) -> list[str]:
    """Keys the session may act on: its held and attention claims, with `contains` expanded.
    A claim suspended by a frozen barrier gives no access until the thaw."""
    held: list[str] = []
    for claim in state.get("claims", []):
        if claim.get("owner") in mine and claim.get("state", "held") in HELD_STATES and not claim.get("suspendedBy"):
            held += expanded(claim_identities(claim, exclusive_only), contains)
    return held


def covered(held: list[str], wanted: str) -> bool:
    try:
        return any(ledger_keys.covers(key, wanted) for key in held)
    except ledger_keys.KeyFormatError:
        return False


def recorded_instances(state: dict) -> set[str]:
    raw = state.get("instances") or []
    items = list(raw.items()) if isinstance(raw, dict) else [(None, item) for item in raw]
    found = set()
    for name, item in items:
        key = item.get("key") if isinstance(item, dict) else item
        key = key or name
        if isinstance(item, dict) and item.get("state", "running") != "running":
            continue
        try:
            found.add(ledger_keys.canonical(key))
        except (ledger_keys.KeyFormatError, TypeError):
            pass
    return found


def others(keys: list[str], state: dict, mine: set[str], info: dict, contains: dict) -> list[str]:
    """Describe other sessions' claims on, or orphaned claims over, what the keys name."""
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    alive = info.get("alive") or {}
    lines = []
    for claim in state.get("claims", []):
        if claim.get("owner") in mine:
            continue
        theirs = expanded(claim_identities(claim), contains)
        overlap = [t for t in theirs if any(_overlaps(t, key) for key in keys)]
        if not overlap:
            continue
        owner = sessions.get(claim.get("owner"), {})
        shown = ", ".join(sorted(set(claim_identities(claim))))
        status = claim.get("state", "held") + (", busy" if claim.get("busy") else "")
        line = f"- {shown} ({status}): \"{owner.get('purpose', '?')}\" since {claim.get('created', '?')}"
        if alive.get(claim.get("owner")) is False:
            line += " [its session is gone]"
        if claim.get("state") == "attention":
            line += " -> its owner repairs what its note says, then `release`s it with `resolved`"
        if claim.get("state") == "orphaned":
            line += f" -> adoptable, claim {claim.get('id')}" if not claim.get("busy") else " -> its processes still run"
        lines.append(line)
    return lines


def _overlaps(first: str, second: str) -> bool:
    try:
        return ledger_keys.overlaps(first, second)
    except ledger_keys.KeyFormatError:
        return False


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



class Unmet:
    """A rule whose access is missing: keys with no covering claim, instances not yet
    recorded, names the command hides, or a rule that never passes."""

    def __init__(self, rule: Rule, marker: Path, missing=(), unstarted=(), hidden=(), never=False):
        self.rule, self.marker = rule, marker
        self.missing, self.unstarted, self.hidden, self.never = list(missing), list(unstarted), list(hidden), never
        # Instance rules never get the retry allowance: the keys differ from one command to the next.
        self.strict = never or rule.strict or rule.instance is not None


def cli(root: Path) -> str:
    return f'"{sys.executable}" "{COORDINATOR}" --root "{root}" --registry "{registry_path()}"'


def request_json(**fields) -> str:
    return "'" + json.dumps(fields) + "'"


def coordinator_call(root: Path, action: str, powershell: bool, **request) -> list[str]:
    """The lines an agent runs for one coordinator action, in the shell that was denied."""
    if not powershell:
        return [f"{cli(root)} --action {action} --request-json {request_json(**request)}"]
    # Windows PowerShell strips the quotes inside a JSON argument, so it goes through a file.
    text = json.dumps(request).replace("'", "''")
    return ["$request = [IO.Path]::GetTempFileName()",
            f"[IO.File]::WriteAllText($request, '{text}')",
            f"& {cli(root)} --action {action} --request-file $request"]


def deny_reason(unmet: list[Unmet], root: Path, session_id: str, state: dict, mine: set[str], info: dict,
                contains: dict, powershell: bool = False) -> str:
    rules = [u.rule for u in unmet]
    lines = [f"Resource guard: this command acts on the shared resource(s) "
             f"{', '.join('`' + r.label + '`' for r in dict.fromkeys(rules))}."]
    for item in unmet:
        rule = item.rule
        why = rule.resource.get("why")
        if why:
            lines.append(f"- `{rule.label}`: {why}")
        if rule.rule.get("message") or rule.resource.get("message"):
            lines.append(f"  {rule.rule.get('message') or rule.resource['message']}")
        if rule.rule.get("reason"):
            lines.append(f"  `{rule.id}`: {rule.rule['reason']}")
    for item in unmet:
        if item.never and not item.rule.rule.get("reason"):
            lines.append(f"`{item.rule.id}`: do not run this command yourself.")
    wanting = [u for u in unmet if not u.never]
    keys = list(dict.fromkeys(k for u in wanting for k in u.missing))
    hidden = list(dict.fromkeys(k for u in wanting for k in u.hidden))
    unstarted = list(dict.fromkeys(k for u in wanting for k in u.unstarted))
    exclusive = any(u.rule.mode == "claim" for u in wanting)
    if keys or hidden or unstarted:
        first = (keys or hidden or unstarted)[0]
        lines += ["", "Load the resource-coordination skill. Join once (reuse your session if you already joined):",
                  *coordinator_call(root, "join", powershell, purpose="<what you are about to do>", roomKey=first,
                                    name=first, clientSession=session_id)]
    if keys or hidden:
        wanted = keys + hidden
        mode = "exclusive" if exclusive else "shared"
        lines += ["", f"Take one {mode} claim covering all of it before running the command "
                  "(add \"wait\": {\"timeoutMs\": 60000} to queue behind other sessions):",
                  *coordinator_call(root, "claim", powershell, sessionId="<sessionId>", roomId="<roomId>",
                                    purpose="<what you are about to do>",
                                    resources=[{"kind": "key", "identity": k, "mode": mode} for k in wanted])]
    if hidden:
        lines.append("The command names instances it does not spell out (a pattern, a variable or --all), so "
                     f"the claim must cover the whole type: {', '.join('`' + h + '`' for h in hidden)}. "
                     "Naming each instance in the command avoids that.")
    if unstarted or any(u.rule.instance and u.rule.instance.get("started") for u in wanting):
        shown = unstarted or ["<instance key>"]
        lines += ["", "This is a lifecycle command: record the instance with `start` (it takes a place in the "
                  "type's pool, or fails with Capacity) before running it, and call `stopped` once it is gone:",
                  *coordinator_call(root, "start", powershell, sessionId="<sessionId>", roomId="<roomId>",
                                    instance=shown[0])]
    held_shared = [k for k in keys if exclusive and covered(access(state, mine, contains, False), k)
                   and not covered(access(state, mine, contains, True), k)]
    if held_shared:
        lines.append("You hold only a shared claim on "
                     f"{', '.join('`' + k + '`' for k in held_shared)}; changing it needs an exclusive one: "
                     "release the shared claim and claim exclusively.")
    if any(u.rule.resource.get("ambient") for u in wanting):
        lines.append("Every session depends on this without holding a claim: before the change, send the "
                     "other sessions a heads-up through your client's session messaging and wait for "
                     "'ready' or 'hold'; send an all-clear after. Where the client has no session "
                     "messaging, tell the user instead.")
    suspended = [k for claim in state.get("claims", []) if claim.get("owner") in mine and claim.get("suspendedBy")
                 for k in expanded(claim_identities(claim), contains)]
    frozen = [k for k in keys + hidden if covered(suspended, k)]
    if frozen:
        lines.append(f"Your claim on {', '.join('`' + k + '`' for k in frozen)} is suspended by a frozen barrier: "
                     "only the session that froze it may act until it thaws.")
    held = others(keys + hidden + unstarted, state, mine, info, contains)
    if held:
        lines += ["", "Currently held or queued by:", *dict.fromkeys(held)]
        if any("adoptable" in line for line in held):
            lines += ["An orphaned claim is not access. If its session is really gone, adopt it:",
                      *coordinator_call(root, "adopt", powershell, sessionId="<sessionId>", roomId="<roomId>",
                                        claimId="<claim above>")]
    if info.get("bootChanged"):
        lines += ["", "The ledger reports a reboot since it was last written: sessions from before it are gone and "
                      "their exclusive claims are orphaned (adopt them as above); nothing needs a recovery step."]
    if wanting and all(not u.strict for u in wanting) and not held:
        lines += ["", "If you are sure this command does not change these resources, re-running the identical "
                      "command within 10 minutes passes once. Otherwise take the access first."]
    return "\n".join(lines)


def unattended(registry: dict, event: dict) -> bool:
    """Whether nobody can answer an approval prompt for this call."""
    return (registry.get("interactive") is False or os.environ.get("RESOURCE_LEDGER_INTERACTIVE") == "0"
            or event["permission_mode"] in UNATTENDED_MODES or not event["claude"])


def ask_or_deny(registry: dict, event: dict, reason: str) -> dict:
    if unattended(registry, event):
        return shape("deny", reason + " This session is unattended or cannot show an approval prompt from a "
                                      "hook, so this is denied instead: ask the user to run the command in "
                                      "their own terminal, or take the access the rule names.")
    return shape("ask", reason)


def ask_reason(asks: list[tuple[Rule, list[str]]]) -> str:
    lines = [f"Resource guard: this command acts on {', '.join('`' + r.label + '`' for r, _ in asks)}, "
             "which needs your approval."]
    for rule, hidden in asks:
        text = (rule.rule.get("reason") or rule.rule.get("message") or rule.resource.get("message")
                or rule.resource.get("why"))
        if text:
            lines.append(f"- `{rule.label}`: {text}")
        if hidden:
            lines.append(f"- `{rule.id}`: the command names instances it does not spell out; a claim on "
                         f"{', '.join('`' + h + '`' for h in hidden)} would cover it.")
    lines.append("Approving here applies to this exact command only.")
    return "\n".join(lines)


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
        "permission_mode": payload.get("permission_mode") or payload.get("permissionMode") or "",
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



def evaluate(registry: dict, payload: dict, shadow: bool = False) -> tuple[dict | None, dict | None]:
    """Return (hook output or None, log event or None) for one tool call."""
    event = normalize(payload)
    session_id = event["session_id"]
    matches = matching_rules(registry, event["tool_name"], event["tool_input"], event["cwd"])
    if not matches:
        return None, None
    ids = list(dict.fromkeys(m.rule.id for m in matches))
    command = redact(str(event["tool_input"].get("command") or json.dumps(event["tool_input"])))
    record = {"session": session_id, "rules": ids, "text": command, "cwd": event["cwd"],
              "tool": event["tool_name"], "client": "copilot" if event["copilot"] else "claude" if event["claude"] else "other"}
    if not session_id:
        return ({"systemMessage": f"Resource guard allowed {', '.join(ids)} unchecked: the hook got no session id."},
                {**record, "decision": "allow-no-session"})
    root = root_path(registry)
    state, info, problem = inspect_ledger(root, registry_path())
    if problem and problem.startswith("busy"):
        return (shape("deny", "Resource guard: the resource ledger is busy (another session is writing it), so "
                              "this change to a shared resource could not be checked. Retry in a few seconds."),
                {**record, "decision": "deny-busy"})
    if state is None:
        policies = {m.rule.unreadable for m in matches}
        reason = f"Resource guard: {problem}, so this command on a shared resource cannot be checked."
        if "deny" in policies:
            return shape("deny", reason + " Fix the ledger, or ask the user."), {**record, "decision": "deny-unreadable"}
        if "ask" in policies:
            return ask_or_deny(registry, event, reason), {**record, "decision": "ask-unreadable"}
        return ({"systemMessage": f"Resource guard allowed {', '.join(ids)} unchecked: {problem}."},
                {**record, "decision": "allow-unreadable", "problem": problem})
    if not shadow:
        prune_markers()
    mine = my_sessions(state, session_id)
    contains = contains_map(registry)
    held_any = access(state, mine, contains, False)
    held_exclusive = access(state, mine, contains, True)
    running = recorded_instances(state)
    whole = json.dumps([event["tool_input"], event["cwd"]], sort_keys=True)
    grouped: dict[str, list] = {}
    for match in matches:
        grouped.setdefault(match.rule.id, [match.rule, []])[1].append(match)
    unmet: list[Unmet] = []
    asks: list[tuple[Rule, list[str]]] = []
    for rule, group in grouped.values():
        if rule.requires_ledger and info.get("missing"):
            continue
        if rule.mode == "ask":
            asks.append((rule, []))
            continue
        marker = marker_path(session_id, rule.id, whole, shadow)
        if rule.mode == "deny":
            unmet.append(Unmet(rule, marker, never=True))
            continue
        keys, roots = rule_needs(registry, rule, group)
        held = held_exclusive if rule.mode == "claim" else held_any
        missing = [k for k in keys if not covered(held, k)]
        hidden = [r for r in roots if not covered(held, r)]
        unstarted = []
        if rule.instance and rule.instance.get("started"):
            unstarted = [k for k in keys if k not in missing and ledger_keys.canonical(k) not in running]
        if hidden:
            policy = rule.instance.get("otherwise", "ask")
            if policy == "ask":
                asks.append((rule, hidden))
                hidden = []
            elif policy == "allow":
                hidden = []
        if missing or unstarted or hidden:
            unmet.append(Unmet(rule, marker, missing, unstarted, hidden))
        elif not shadow:
            marker.unlink(missing_ok=True)
    if unmet:
        retryable = all(not u.strict and not others(u.missing, state, mine, info, contains) and u.marker.exists()
                        and time.time() - u.marker.stat().st_mtime < RETRY_WINDOW for u in unmet)
        if retryable:
            for item in unmet:
                item.marker.unlink(missing_ok=True)
            return None, {**record, "rules": [u.rule.id for u in unmet], "decision": "allow-retry"}
        for item in unmet:
            if not item.strict:
                item.marker.parent.mkdir(parents=True, exist_ok=True)
                item.marker.touch()
        reason = deny_reason(unmet, root, session_id, state, mine, info, contains,
                             event["tool_name"].casefold() == "powershell")
        return (shape("deny", reason),
                {**record, "rules": [u.rule.id for u in unmet], "decision": "deny"})
    if asks:
        return (ask_or_deny(registry, event, ask_reason(asks)),
                {**record, "rules": [r.id for r, _ in asks], "decision": "ask"})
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
                                   text=True, encoding="utf-8", errors="replace", env={**os.environ, "TMPDIR": str(folder), "TEMP": str(folder),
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


def registry_problems(registry: dict) -> list[str]:
    """What the registry names but the guard could not load."""
    return registry["errors"] + [f"include {pattern!r} matches no file"
                                 for pattern in ledger_registry.unmatched_includes(registry_path(), registry)]


def first_notice(session_id: str, problems: list[str]) -> bool:
    """True once per session for the same registry problems."""
    if not session_id:
        return False
    marker = marker_path(session_id, "registry-problems", "\n".join(problems))
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=False)
    except OSError:
        return False
    return True


def pre_tool(payload: dict, raw: str = "") -> dict | None:
    registry = load_registry()
    if registry is None or another_guard_enforces(registry):
        return None
    problems = registry_problems(registry)
    for problem in problems:
        log_event(registry, {"event": "fragment-skipped", "problem": problem})
    notice = (f"Resource guard skipped {len(problems)} registry problem(s); run guard.py validate."
              if problems else None)
    unseen = notice is not None and first_notice(normalize(payload)["session_id"], problems)
    shadow = shadow_settings(registry)
    started = start_reference(shadow["compare"], raw or json.dumps(payload)) if shadow and shadow.get("compare") \
        else None
    output, record = evaluate(registry, payload, shadow is not None)
    if shadow is None:
        if record:
            log_event(registry, record)
        if notice and (record or unseen):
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
        completed = subprocess.run(coordinator_command(root, registry_path(), action)
                                   + ["--request-json", json.dumps(request)],
                                   capture_output=True, text=True, timeout=LEDGER_TIMEOUT)
        envelope = json.loads(completed.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as error:
        return type(error).__name__
    return "ok" if envelope.get("ok") else str(envelope.get("code"))


def session_end(payload: dict) -> list[str]:
    """Leave every ledger session of this client session; the engine settles what they held."""
    registry = load_registry()
    session_id = normalize(payload)["session_id"]
    if registry is None or not session_id or another_guard_enforces(registry):
        return []
    # In shadow mode, record what would happen without touching the ledger.
    act = (lambda *_: "shadow") if shadow_settings(registry) is not None else coordinator
    root = root_path(registry)
    state, _, problem = inspect_ledger(root, registry_path())
    if state is None:
        log_event(registry, {"session": session_id, "event": "session-end", "skipped": problem})
        return [f"skipped: {problem}"]
    done = [f"leave {sid}: " + act(root, "leave", {"sessionId": sid}) for sid in sorted(my_sessions(state, session_id))]
    log_event(registry, {"session": session_id, "event": "session-end", "actions": done})
    return done


def status() -> int:
    registry = load_registry()
    if registry is None:
        print(f"no registry at {registry_path()}")
        return 0
    root = root_path(registry)
    state, info, problem = inspect_ledger(root, registry_path())
    if state is None:
        print(f"ledger {root}: {problem}")
        return 1
    print(f"ledger {root}" + (" (boot changed since it was written)" if info.get("bootChanged") else ""))
    sessions = {s["id"]: s for s in state.get("sessions", [])}
    alive = info.get("alive") or {}
    live = [s for s in sessions.values() if not s.get("left")]
    print(f"live sessions: {len(live)}")
    for session in live:
        gone = " [client gone]" if alive.get(session["id"]) is False else ""
        print(f"  {session['id']}  client={session.get('clientSession', '-')}  \"{session.get('purpose', '')}\"{gone}")
    claims = state.get("claims", [])
    print(f"claims: {len(claims)}")
    for claim in claims:
        keys = ", ".join(f"{r['identity']} ({r['mode']})" for r in claim.get("resources", []))
        purpose = sessions.get(claim.get("owner"), {}).get("purpose", "?")
        flags = claim.get("state", "held") + (", busy" if claim.get("busy") else "")
        note = f" - {claim['note']}" if claim.get("note") else ""
        print(f"  {claim['id']}  {claim.get('kind')}  {keys}  [{flags}]  by \"{purpose}\"{note}")
    adoptable = [c for c in claims if c.get("state") == "orphaned" and not c.get("busy")]
    if adoptable:
        adopt = request_json(sessionId="<sessionId>", roomId="<roomId>", claimId="<claim id>")
        print("Orphaned claims are not access. A live session takes one over with:")
        print(f"  {cli(root)} --action adopt --request-json {adopt}")
    attention = [c for c in claims if c.get("state") == "attention"]
    if attention:
        print("Claims needing attention (a run was interrupted or failed partway): the owner inspects what "
              "changed, repairs it, then runs `release` with `resolved` saying what was checked or repaired.")
    if state.get("requests"):
        print(f"queued requests: {len(state['requests'])}")
    for instance in (state.get("instances") or []) if isinstance(state.get("instances"), list) else []:
        print(f"  instance {instance.get('key')}  {instance.get('source', '?')}  pool={instance.get('pool')}")
    for pool in info.get("pools") or []:
        print(f"  pool {pool.get('name')}: {pool.get('used')}/{pool.get('size')} used"
              + (" (over capacity)" if pool.get("over") else ""))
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


def check_keys(registry: dict, match: Match) -> str:
    rule = match.rule
    if not rule.instance:
        return rule.key
    found, hidden = resolve_instance(rule.instance, registry["types"][rule.instance["type"]], match.text, match.cwd)
    return ", ".join(found + [ledger_keys.root(rule.instance["type"]) + " (unspelled)"] * hidden) or "(none)"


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
        problems = registry_problems(registry)
        for problem in problems:
            print(f"problem: {problem}")
        named = registry.get("guard")
        if named and str(named).casefold() not in installed_guards():
            print(f"warning: no installed copy of the guard belongs to a plugin named {named!r}, so no copy "
                  "may be enforcing")
        print(f"{'failed' if problems else 'ok'}: {registry_path()}")
        return 1 if problems else 0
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
        for match in matching_rules(registry, args.tool, tool_input, args.cwd):
            print(f"{match.rule.id}: {match.rule.mode} {check_keys(registry, match)}"
                  + (" (strict)" if match.rule.strict else ""))
        return 0

    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", "replace")  # not the console code page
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
