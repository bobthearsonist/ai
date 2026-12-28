"""Keys, and the word patterns that say which commands and tool calls act on them.

A command is read as words, not as shell: quotes, spaces and separators only split it. A pattern
matches when its words follow each other within one command, with only options between them;
`...` in a pattern lets anything stand there.
"""
from __future__ import annotations

import fnmatch
import functools
import itertools
import json
import os
import re
import shlex
import sys
import unicodedata

LIMIT = 100_000  # characters of a command that are read
VALUES = 1_000   # values of one tool argument that are read
PLACES = 100     # places in one command where a pattern is looked at; more need the whole type
END = ";"        # stands for a separator inside quotes, where names stop but matching goes on
OPEN, CLOSE = ["("], [")"]  # lines around what runs in a shell of its own, whose `cd` ends with it
SCRIPT = "\0"    # begins a heredoc that something runs
SUBSTITUTION = r"\$\((?:[^()]|\([^()]*\))*\)|`[^`]*`"
QUOTE = rf"""\$?"(?:\\.|{SUBSTITUTION}|\$(?!\((?:[^()]|\([^()]*\))*\))|[^"\\$`]|`(?![^`]*`))*"|\$?'[^']*'"""
READ = re.compile(rf"""
    (?P<comment>(?<!\S)\#[^\n]*)
  | (?P<redirect>[&*]?\d*>{{1,2}}\s*(?:&[\d-]|(?:{QUOTE}|[^\s;&|<>()'"`])+)|<\s*[^\s;&|<>()'"`]+)
  | (?P<brace>(?<!\S)[{{}}](?!\S)|(?<!\S)\{{(?=[a-z]+\s))
  | (?P<word>(?:{QUOTE}|{SUBSTITUTION}|\\.|[^\s;&|<>()'"`\\])+)
  | (?P<end>[;&|\n]+|[()`])
""", re.X | re.S)
PIECE = re.compile(rf"(?P<quote>{QUOTE})|(?P<script>{SUBSTITUTION})|(?:\\.|[^'\"`$\\])+|.", re.S)
HEREDOC = re.compile(r"""<<-?[ ]*(['"]?)([\w-]+)\1([^\n]*)\n(.*?)(?:\n[ \t]*\2(?=\s|$)|$)""", re.S)
SHELLS = ["sh", "bash", "zsh", "dash", "pwsh", "powershell", "cmd", "su"]  # what runs a quoted text here
PREFIXES = ["sudo", "env", "time", "timeout", "nohup", "nice", "exec", "command", "xargs", "do", "if", "then", "else",
            "elif", "while", "until", "!", "&"]  # what may stand before a program
TEXT = ["git", "gh", "echo", "printf", "grep", "rg", "ag", "sed", "awk", "jq", "cat", "tee", "curl",
        "[", "[[", "test", "sqlite3", "claude"]  # handles words
CHANGE = ["cd", "pushd", "chdir", "set-location"]
SECRET = re.compile(r"-.*(?:token|password|passwd|secret|key)", re.I)
SSH_VALUES = "BbcDEeFIiJLlmOopQRSWw"  # the options of ssh that take a value
SLOT = re.compile(r"([^<>]*)<(\w+)(?:=([^<>]*))?>")
UNREADABLE = re.compile(r"[$*?{}%`\x00-\x1f]")


class BadPattern(ValueError):
    pass


# Keys ----------------------------------------------------------------------

def key(kind: str, name: str, is_path: bool = False, cwd: str = "", aliases: dict | None = None) -> str:
    """The one key for a name, however it is spelled. ``aliases`` maps other names to the one keys use."""
    name = unicodedata.normalize("NFC", name.strip())
    if is_path and name:
        if os.name == "nt":  # Git Bash writes C:\\ as /c/
            name = re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:/", name)
        name = os.path.realpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(name))).replace("\\", "/")
        return f"{kind.casefold()}:{name if sys.platform.startswith('linux') else name.casefold()}"
    names = [part.strip() for part in name.split("/") if part.strip()]
    parts = [next((aliases[form] for form in forms(part) if form in aliases), part) if aliases else part
             for part in names]
    return f"{kind}:{'/'.join(parts)}".casefold()


def covers(wide: str, narrow: str) -> bool:
    return wide == narrow or narrow.startswith(wide if wide[-1] in ":/" else wide + "/")


def overlap(one: str, other: str) -> bool:
    return covers(one, other) or covers(other, one)


# Commands ------------------------------------------------------------------

def commands(text: str, depth: int = 0) -> list[list[str]]:
    """The words of each command in a line, in order. What a shell runs here is a command of its own; a
    quoted text that another program may run, such as `ssh`, belongs to that program's command."""
    text = text[:LIMIT].replace("\\\n", " ").replace("`\n", " ")
    text = re.sub(r"(?<![$@{])\{(?=[A-Za-z]+\s)", " { ", text)
    if not depth and text.count("<<") <= PLACES:
        text = HEREDOC.sub(heredoc, text)
    found: list[list[str]] = [[]]
    head = Head()
    for match in READ.finditer(text):
        if match.lastgroup in ("end", "brace"):
            found += [OPEN] if match[0] == "(" else [CLOSE] if match[0] == ")" else []
            found.append([])
            head = Head()
        if match.lastgroup != "word":
            continue
        line = found[-1]
        head.read(line)
        word, whole, scripts = "", "", []
        for piece in PIECE.finditer(match[0]):
            part = piece[0]
            if piece.lastgroup == "quote":
                part = part.lstrip("$")
                part = part[1:-1] if part[0] == "'" else re.sub(r'\\(["\\$`])', r"\1", part[1:-1])
            whole += part
            if piece.lastgroup == "script" or piece.lastgroup == "quote" and piece[0].lstrip("$")[0] == '"':
                scripts += re.findall(SUBSTITUTION, part)
                part = re.sub(SUBSTITUTION, "$", part)
            word += part
        if depth < 4 and re.search(r"[\s;&|]", word) and (word.startswith(SCRIPT) or head.runs(line, word, match[0])):
            inner = commands(whole.lstrip(SCRIPT), depth + 1)
            if head.shell and not head.ssh:
                own = line[:line.index("--") + 1] if is_ledger(line) and "--" in line else []
                found[-1:-1] = [OPEN, *(own + words if words not in (OPEN, CLOSE) else words for words in inner), CLOSE]
            if head.ssh or not is_word(head.program, SHELLS):  # `kubectl exec` runs it elsewhere: a pattern can say so
                line += [part for words in inner if words not in (OPEN, CLOSE) for part in (END, *words)][1:]
        elif word.startswith("--"):
            line += word.split("=", 1)
        elif word:
            line.append(word if "{" in word else word.rstrip("}") or word)
        for script in scripts if depth < 4 else ():
            found[-1:-1] = [OPEN, *commands(script.strip("$()`"), depth + 1), CLOSE]
    return [words for words in found if words]


class Head:
    """What the words of a line so far say about a quoted text that follows. Each word is looked at once."""

    def __init__(self) -> None:
        self.at, self.program, self.shell, self.ssh, self.target = 0, "", False, False, False

    def read(self, line: list[str]) -> None:
        for word in line[self.at:]:
            if not self.program and not is_prefix(word):
                self.program = word
            self.shell = self.shell or is_word(word, SHELLS)
            self.ssh = self.ssh or is_word(word, ["ssh"])
        self.at = len(line)

    def runs(self, line: list[str], word: str, typed: str) -> bool:
        """Whether the quoted text may be a script: not a program's path, a value, or what `git` or `cd` gets."""
        if not line or is_word(self.program, TEXT + CHANGE) or re.match(r"-*\w[\w-]*=", typed):
            return False
        if not self.shell and re.fullmatch(r"(?:/|~|[A-Za-z]:)[^;&|\n]*[\\/](?:ledger|guard)\.py", word):
            return False
        if line[-1].startswith("-"):
            self.target = self.target or self.ssh and bool(split_remote(line)[1])
            return self.target if self.ssh else self.shell
        return True


def is_prefix(word: str) -> bool:
    return is_word(word, PREFIXES) or bool(re.match(r"-|\w+=|\d+[smh]?$", word))


def program(line: list[str]) -> int:
    """Where a command's program stands: after assignments, `sudo` and the like, and their options."""
    return next((i for i, word in enumerate(line) if not is_prefix(word)), len(line))


def heredoc(match) -> str:
    """Move a heredoc to the command that runs it, as one quoted text, or drop it when nothing does."""
    _, _, after, body = match.groups()
    before = match.string[match.string.rfind("\n", 0, match.start()) + 1:match.start()]
    if before.count("((") > before.count("))"):
        return match[0]  # a shift, not a heredoc
    body = f" {shlex.quote(SCRIPT + body + chr(10))} "
    if runs_input(re.split(r"[;&|(]", before)[-1]):
        return f"{body}{after}\n"
    parts = re.split(r"([;&|]+)", after)
    for i, part in enumerate(parts):
        if runs_input(part):
            parts[i] += body
            break
    return "".join(parts) + "\n"


def runs_input(text: str) -> bool:
    """Whether a command runs what it reads: a shell without a script, here or through `ssh`."""
    line = (commands(text, 1) or [[]])[-1]
    there = split_remote(line)[1]
    line = there[-1][2:] if there else line
    shell = next((i for i, word in enumerate(line) if is_word(word, SHELLS)), None)
    if shell is None:
        return bool(there) and not line
    after = line[shell + 1:]
    return not is_word(line[program(line)], TEXT) and "-c" not in after and (
        "-s" in after or all("-" in (word[0], before[0]) for before, word in zip(["-", *after], after)))


@functools.lru_cache(10_000)
def forms(word: str) -> frozenset[str]:
    """The names a typed word may stand for: also without its folder, `user@`, port or `.exe`."""
    word = word.casefold()
    name = re.split(r"[\\/]", word)[-1]
    return frozenset((word, name, name[:-4] if name.endswith(".exe") else name,
                      word.rpartition("@")[2].partition(":")[0]))


def is_word(word: str, choices: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(form, choice) if "*" in choice else form == choice
               for form in forms(word) for choice in choices)


def split_remote(line: list[str], depth: int = 0) -> tuple[list[str], list[list[str]]]:
    """``(here, there)``: what a line runs on this machine, and for each `ssh` in it: `ssh`, the target's bare
    name, and what runs there."""
    for start, word in enumerate(line):
        if not is_word(word, ["ssh"]):
            continue
        skip = False
        for i in range(start + 1, len(line)):
            option = re.fullmatch(r"-([A-Za-z]+)", line[i])
            if skip or line[i].startswith("-"):
                skip = not skip and bool(option) and option[1][-1] in SSH_VALUES and (
                    not set(option[1][:-1]) & set(SSH_VALUES))
                continue
            target = re.sub(r"^ssh://|[^/@]*@|(?<=[\w.]):\d+/?$|/$", "", line[i])
            there, deeper = split_remote(line[i + 1:], depth + 1) if depth < 4 else (line[i + 1:], [])
            if deeper and END in line[i + 1 + len(there):]:  # after the inner `ssh`, it may run here again
                there = there + line[line.index(END, i + 1 + len(there)):]
            return line[:start], [["ssh", target, *there], *deeper]
    return line, []


def spread(line: list[str]) -> list[str]:
    """The line with joined options taken apart too: `-af` is also `-a -f`."""
    return [part for word in line for part in (
        word, *(f"-{letter}" for letter in word[1:] if re.fullmatch("-[A-Za-z]{2,4}", word)))]


# Patterns ------------------------------------------------------------------

@functools.lru_cache(None)
def parse(pattern: str) -> tuple[list, list]:
    """``(steps, flags)``: words and slots in order, and `-flag <slot>` pairs, which may stand anywhere.

    A step is ``(choices or None, slot or None, whether anything may stand before it)``."""
    steps, flags, loose = [], [], True
    for word in pattern.split():
        slot = SLOT.fullmatch(word)
        if slot is None and re.search("[<>]", word):
            raise BadPattern(f"{word!r} is not a word, <part>, <part=default> or prefix-<part>")
        if word == "...":
            loose = True
        elif slot and steps and steps[-1][0] and steps[-1][0][0].startswith("-"):
            flags.append((steps.pop()[0], slot.groups()))
        else:
            steps.append((None, slot.groups(), loose) if slot else (word.casefold().split("|"), None, loose))
            loose = False
    if sum(bool(step[0]) for step in steps) < 2 or not steps[0][0]:
        raise BadPattern(f"{pattern!r} needs a program and at least one more word")
    return steps, flags


def reach(words: list[str], at: int):
    """The words that may follow the one at ``at``: options, their values, and the next one."""
    for i in range(at + 1, len(words)):
        if words[i] == END:
            return
        yield i
        if not words[i].startswith("-") and (i == at + 1 or not words[i - 1].startswith("-")):
            return


def named(typed: list[str], prefix: str | None) -> list[str | None]:
    """The names among typed words: those with the prefix, without it, and None for one that cannot be read."""
    prefix = (prefix or "").casefold()
    return [None if UNREADABLE.search(word) else word[len(prefix):] for word in typed
            if UNREADABLE.search(word) or word.casefold().startswith(prefix)]


def matches(pattern: str, words: list[str]) -> list[dict]:
    """Every place the pattern matches, as ``{part: names}``; None stands for a name that is missing."""
    steps, flags = parse(pattern)
    used: set[int] = set()
    fixed: dict = {}
    # With these, a command without a name acts on more than its default.
    many = any(word in ("--all", "-a", "xargs") for word in words)
    for choices, (prefix, part, default) in flags:
        spots = [i for i, word in enumerate(words[:-1]) if word.startswith("-") and is_word(word, choices)]
        used.update(spots, (i + 1 for i in spots))
        given = named([words[i + 1] for i in spots], prefix)
        if spots and not given:
            return []
        fixed[part] = given or fixed.get(part) or [default]
    flagged = {slot[1] for choices, slot in flags if any(is_word(word, choices) for word in words)}
    last = max(i for i, step in enumerate(steps) if step[0])
    ends: dict[int, dict] = {-1: fixed}  # where the steps so far can end, with the parts they named
    for choices, slot, loose in steps[:last + 1]:
        def fits(i):
            return is_word(words[i], choices) if choices else i not in used and not words[i].startswith("-")
        following: dict[int, dict] = {}
        if loose:
            parts = None
            for i in range(-1, len(words)):  # each place continues the nearest one before it
                if i >= 0 and parts is not None and words[i] != END and fits(i):
                    following[i] = parts
                parts = ends.get(i, parts)
        else:
            for end, parts in ends.items():
                following.update((i, parts) for i in reach(words, end) if fits(i))
        ends = {i: {**parts, slot[1]: [words[i]]} if slot else parts for i, parts in following.items()}
        if not ends:
            return []
    slots, found = [step[1] for step in steps[last + 1:]], []
    if len(ends) > PLACES:
        return [{}]
    for end, parts in ends.items():
        stop = next((i for i in range(end + 1, len(words)) if words[i] == END), len(words))
        if "--help" in words[end + 1:stop]:
            continue
        typed = [words[i] for i in range(end + 1, stop) if i not in used and not words[i].startswith("-")
                 and not SECRET.match(words[i - 1])]
        parts = dict(parts)
        for index, (prefix, part, default) in enumerate(slots):
            mine = typed[index:] if index == len(slots) - 1 else typed[index:index + 1]
            given = named(mine, prefix)
            if mine and not given:
                break  # it names only things without the prefix
            given += [name for name in parts.get(part, []) if name is not None and part in flagged]
            parts[part] = given or [None if many else default]
        else:
            found.append(parts)
    return found


def tool_matches(pattern: str, tool: str, arguments: dict) -> list[dict]:
    """The same for an MCP call: `server__tool argument=a|b other.nested=<part>`, arguments in any order."""
    name, *conditions = pattern.split()
    if not re.search(rf"(?:^|_|-){re.escape(name.casefold())}$", tool.casefold()):
        return []
    parts = {}
    for condition in conditions:
        path, _, wanted = condition.partition("=")
        values = dig(arguments, path.split("."))
        if slot := SLOT.fullmatch(wanted):
            parts[slot[2]] = named(values, slot[1]) or [None if values else slot[3]]
            if values and slot[1] and parts[slot[2]] == [None]:
                return []
        elif not any(is_word(value, wanted.casefold().split("|")) for value in values):
            return []
    return [parts]


def dig(value, path: list[str]) -> list[str]:
    """The texts at a dotted path, through lists and JSON kept as text."""
    if isinstance(value, str) and (path or value.lstrip()[:1] == "[") and value.lstrip()[:1] in ("{", "["):
        try:
            value = json.loads(value[:LIMIT])
        except ValueError:
            return [] if path else [value]
    if isinstance(value, list):
        return [text for item in value[:VALUES] for text in dig(item, path)]
    if path:
        return dig(value.get(path[0]), path[1:]) if isinstance(value, dict) else []
    return [] if value is None else [text.strip() for text in str(value)[:LIMIT].split(",")[:VALUES]]


def is_tool(pattern: str) -> bool:
    return "__" in pattern.split()[0]


def keys(kind: str, definition: dict, found: dict, cwd: str | None) -> list[str]:
    """The keys a match names. A part that cannot be read widens the key to everything before it."""
    result = []
    for values in itertools.product(*(found.get(part, [None]) for part in definition["parts"])):
        readable = list(itertools.takewhile(lambda v: v is not None and not UNREADABLE.search(v), values))
        name = "/".join(readable)
        if definition["path"] and cwd is None and not os.path.isabs(os.path.expanduser(name)):
            name = ""  # an earlier `cd` went to a folder that cannot be read
        result.append(key(kind, name, definition["path"], cwd or "", definition["aliases"]))
    return result


def needs(types: dict, tool: str, arguments: dict, cwd: str, problems: list | None = None
          ) -> list[tuple[str, str, bool]]:
    """``(key, pattern, starts)`` for everything a shell command or tool call acts on.

    A definition that cannot be read is skipped and named in ``problems``, so it never disables the rest."""
    text = arguments.get("command")
    shell = tool.casefold() in ("bash", "powershell", "monitor")
    calls = []  # (words, whether `ssh` runs them, their program, the folder, the keys the line claims for them)
    folder: str | None = cwd
    outer: list[str | None] = []
    for line in commands(text) if shell and isinstance(text, str) else []:
        if line == OPEN:
            outer.append(folder)
        elif line == CLOSE:
            folder = outer.pop() if outer else folder
        else:
            line, own = unwrap(types, line, cwd)
            here, there = split_remote(line)
            head = here[program(here):]
            if head and is_word(head[0], [*CHANGE, "popd"]):
                to = next((word for word in head[1:] if not word.startswith("-") or word == "-"), "~")
                lost = folder is None or UNREADABLE.search(to) or to == "-" or is_word(head[0], ["popd"])
                folder = None if lost else os.path.join(folder, os.path.expanduser(to))
            calls += [(spread(here), False, head[0] if head else "", folder, own)]
            calls += [(spread(remote), True, "", None, own) for remote in there]
    result = {}

    def look(kind, definition):
        for field in ("guard", "start"):
            for pattern in definition[field]:
                if is_tool(pattern):
                    found = [] if shell else [(m, cwd, []) for m in tool_matches(pattern, tool, arguments)]
                else:
                    first = parse(pattern)[0][0][0]
                    remote = is_word("ssh", first)
                    found = [(match, at, own) for line, there, head, at, own in calls
                             if there == remote and (not is_word(head, TEXT) or is_word(head, first))
                             for match in matches(pattern, line)]
                for match, at, own in found:
                    for name in keys(kind, definition, match, at):
                        if field == "start" or not any(covers(held, name) for held in own):
                            result[name, field == "start"] = pattern
    for kind, definition in types.items():
        try:
            look(kind, definition)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
            if problems is not None:
                problems.append(f"type {kind} cannot be read and guards nothing ({error})")
    return [(name, pattern, starts) for (name, starts), pattern in result.items()]


def is_ledger(line: list[str]) -> bool:
    """Whether a line calls the ledger or the guard itself."""
    start = program(line)
    plain = [word for word in line[start:start + 6] if not word.startswith("-")][:4]
    place = next((i for i, word in enumerate(plain) if is_word(word, ["ledger.py", "guard.py"])), None)
    return place == 0 or place is not None and all(is_word(word, ["py", "python*", "uv", "run"]) for word in plain[:place])


def unwrap(types: dict, line: list[str], cwd: str) -> tuple[list[str], list[str]]:
    """What a call of the ledger itself runs, with the keys it claims for that; any other line as it is."""
    if not is_ledger(line):
        return line, []
    if "--" not in line or "claim" not in line[:line.index("--")]:
        return [], []
    split = line.index("--")
    call = line[line.index("claim") + 1:split]
    named_keys = itertools.takewhile(lambda word: not word.startswith("-"), call)
    own = [key(kind, name, types[kind.casefold()]["path"], cwd, types[kind.casefold()]["aliases"])
           for kind, colon, name in (word.partition(":") for word in named_keys) if colon and kind.casefold() in types]
    return line[split + 1:], [] if "--shared" in call else own


def samples(pattern: str) -> list[str]:
    """Commands the pattern matches, enough to show whether another pattern matches them too."""
    words = [[SLOT.sub(r"\1x", word)] if "<" in word else word.replace("*", "x").split("|")
             for word in pattern.split() if word != "..."]
    return [" ".join(word[i % len(word)] for word in words) for i in range(max(map(len, words)))]
