"""Keys, and the word patterns that say which commands and tool calls act on them.

A command is read as words, not as shell: quotes, spaces and separators only split it. A pattern
matches when its words follow each other within one command, with only options between them;
`...` in a pattern lets anything stand there.
"""
from __future__ import annotations

import fnmatch
import functools
import itertools
import os
import re
import shlex

LIMIT = 100_000  # characters of a command that are read
VALUES = 1_000   # values of one tool argument that are read
END = ";"        # stands for a separator inside quotes, where names stop but matching goes on
READ = re.compile(r"""
    (?P<quote>"(?:\\.|[^"\\])*"|'[^']*')
  | (?P<comment>(?<!\S)\#[^\n]*)
  | (?P<redirect>[&*]?\d*>{1,2}\s*(?:&[\d-]|[^\s;&|<>()'"`]+)|<\s*[^\s;&|<>()'"`]+)
  | (?P<end>[;&|\n]+|\$\(|[()`]|(?<!\S)[{}](?!\S))
  | (?P<word>(?:\\.|(?<=/)\$\([^()\n]*\)|[^\s;&|<>()'"`\\])+)
""", re.X | re.S)
HEREDOC = re.compile(r"""<<-?[ ]*(['"]?)([\w-]+)\1([^\n]*)\n(.*?)(?:\n[ \t]*\2(?=\s|$)|$)""", re.S)
SHELLS = ["ssh", "sh", "bash", "zsh"]  # what runs its input
TEXT = ["git", "gh", "echo", "printf", "grep", "rg"]  # what only handles words
SLOT = re.compile(r"([^<>]*)<(\w+)(?:=([^<>]*))?>")
UNREADABLE = re.compile(r"[$*?{}%]")


class BadPattern(ValueError):
    pass


# Keys ----------------------------------------------------------------------

def key(kind: str, name: str, is_path: bool = False, cwd: str = "", aliases: dict | None = None) -> str:
    """The one key for a name, however it is spelled. ``aliases`` maps other names to the one keys use."""
    if is_path and name:
        name = os.path.realpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(name))).replace("\\", "/")
    parts = [next((aliases[form] for form in forms(part) if form in aliases), part) if aliases else part
             for part in name.split("/") if part]
    return f"{kind}:{'/'.join(parts)}".casefold()


def covers(wide: str, narrow: str) -> bool:
    return wide == narrow or narrow.startswith(wide if wide.endswith(":") else wide + "/")


def overlap(one: str, other: str) -> bool:
    return covers(one, other) or covers(other, one)


# Commands ------------------------------------------------------------------

def commands(text: str, depth: int = 0) -> list[list[str]]:
    """The words of each command in a line. A quoted text belongs to the command around it."""
    text = text[:LIMIT].replace("\\\n", " ").replace("`\n", " ")
    if not depth:
        text = HEREDOC.sub(heredoc, text)
    found: list[list[str]] = [[]]
    inside: list[list[str]] = []  # a "$(...)" runs, whatever the command around it does with its output
    for match in READ.finditer(text):
        word = match[0]
        if match.lastgroup == "quote":
            inner = re.sub(r'\\(["\\$`])', r"\1", word[1:-1]) if word[0] == '"' else word[1:-1]
            for script in re.findall(r"\$\(([^()]*)\)", inner) if word[0] == '"' else ():
                inside += commands(script, 4)
            for index, words in enumerate(commands(inner, depth + 1) if depth < 4 else [inner.split()]):
                found[-1] += [END, *words] if index else words
        elif match.lastgroup == "end":
            found.append([])
        elif match.lastgroup == "word":
            found[-1] += word.split("=", 1) if word.startswith("-") else [word]
            if re.fullmatch("-[A-Za-z]{2,4}", word):
                found[-1] += [f"-{letter}" for letter in word[1:]]  # `-af` is also `-a -f`
    return [words for words in found if words and (depth or not is_word(words[0], TEXT))] + inside


def heredoc(match) -> str:
    """A heredoc as one quoted text when a shell reads it; otherwise its text is dropped."""
    _, _, after, body = match.groups()
    before = match.string[match.string.rfind("\n", 0, match.start()) + 1:match.start()]
    runs = any(is_word(word, SHELLS) for word in re.split(r"[\s;&|()]+", before + " " + after))
    return f" {after} {shlex.quote(body) if runs else ''}\n"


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


def split_remote(line: list[str]) -> tuple[list[str], list[str]]:
    """``(here, there)``: what a line runs on this machine, and its `ssh` call with the target's bare name."""
    start = next((i for i, word in enumerate(line) if is_word(word, ["ssh"])), len(line))
    there = line[start:]
    for i, word in enumerate(there):
        if target := re.fullmatch(r"(?:ssh://)?(?:[\w.$-]+@)?([\w.$-]+)(?::\d+)?/?", word):
            if "@" in word or "://" in word:
                there[i] = target[1]
                break
    return line[:start], there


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


def matches(pattern: str, words: list[str]) -> list[dict]:
    """Every place the pattern matches, as ``{part: names}``; None stands for a name that is missing."""
    steps, flags = parse(pattern)
    used: set[int] = set()
    fixed: dict = {}
    for choices, (_, part, default) in flags:
        spots = [i for i, word in enumerate(words[:-1]) if word.startswith("-") and is_word(word, choices)]
        used.update(spots, (i + 1 for i in spots))
        fixed[part] = [words[i + 1] for i in spots] or [default]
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
    for end, parts in ends.items():
        stop = next((i for i in range(end + 1, len(words)) if words[i] == END), len(words))
        if "--help" in words[end + 1:stop]:
            continue
        typed = [words[i] for i in range(end + 1, stop) if i not in used and not words[i].startswith("-")]
        parts = dict(parts)
        for index, (prefix, part, default) in enumerate(slots):
            mine = typed[index:] if index == len(slots) - 1 else typed[index:index + 1]
            kept = [w[len(prefix):] for w in mine if w.casefold().startswith(prefix.casefold())]
            unread = [None for w in mine if UNREADABLE.search(w)]
            if mine and not kept and not unread:
                break  # it names only things without the prefix
            parts[part] = kept + unread or [default]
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
        value = arguments
        for step in path.split("."):
            value = value.get(step) if isinstance(value, dict) else None
        values = value[:VALUES] if isinstance(value, list) else str(value)[:LIMIT].split(",")[:VALUES]
        values = [str(v).strip() for v in values]
        slot = SLOT.fullmatch(wanted)
        if slot:
            parts[slot[2]] = [slot[3]] if value is None else values
        elif value is None or not any(is_word(v, wanted.casefold().split("|")) for v in values):
            return []
    return [parts]


def is_tool(pattern: str) -> bool:
    return "__" in pattern.split()[0]


def keys(kind: str, definition: dict, found: dict, cwd: str, moved: bool) -> list[str]:
    """The keys a match names. A part that cannot be read widens the key to everything before it."""
    result = []
    for values in itertools.product(*(found.get(part, [None]) for part in definition["parts"])):
        readable = list(itertools.takewhile(lambda v: v is not None and not UNREADABLE.search(v), values))
        name = "/".join(readable)
        if definition["path"] and moved and not os.path.isabs(os.path.expanduser(name)):
            name = ""  # a `cd` earlier in the line decides which folder this is
        result.append(key(kind, name, definition["path"], cwd, definition["aliases"]))
    return result


def needs(types: dict, tool: str, arguments: dict, cwd: str, problems: list | None = None
          ) -> list[tuple[str, str, bool]]:
    """``(key, pattern, starts)`` for everything a shell command or tool call acts on.

    A definition that cannot be read is skipped and named in ``problems``, so it never disables the rest."""
    text = arguments.get("command")
    shell = tool.casefold() in ("bash", "powershell", "monitor")
    lines = commands(text) if shell and isinstance(text, str) else []
    own = {}  # the keys a line claims for the command it runs, by the line's index
    for index, line in enumerate(lines):
        if any(is_word(word, ["ledger.py"]) for word in line):
            split = line.index("--") if "--" in line and "claim" in line else len(line)
            own[index] = [] if "--shared" in line[:split] else [
                key(kind, name, types[kind]["path"], cwd, types[kind]["aliases"]) for kind, colon, name in
                (word.partition(":") for word in line[:split]) if colon and kind in types]
            lines[index] = line[split + 1:]
    moved = any(is_word(line[0], ["cd", "pushd", "set-location"]) for line in lines if line)
    split = [split_remote(line) for line in lines]
    result = {}

    def look(kind, definition):
        for field in ("guard", "start"):
            for pattern in definition[field]:
                if is_tool(pattern):
                    found = [] if shell else [(match, []) for match in tool_matches(pattern, tool, arguments)]
                else:
                    remote = is_word("ssh", parse(pattern)[0][0][0])
                    found = [(match, own.get(i, [])) for i, sides in enumerate(split)
                             for match in matches(pattern, sides[remote])]
                for match, claimed in found:
                    for name in keys(kind, definition, match, cwd, moved):
                        if field == "start" or not any(covers(held, name) for held in claimed):
                            result[name, field == "start"] = pattern
    for kind, definition in types.items():
        try:
            look(kind, definition)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
            if problems is not None:
                problems.append(f"type {kind} cannot be read and guards nothing ({error})")
    return [(name, pattern, starts) for (name, starts), pattern in result.items()]


def samples(pattern: str) -> list[str]:
    """Commands the pattern matches, enough to show whether another pattern matches them too."""
    words = [[SLOT.sub(r"\1x", word)] if "<" in word else word.replace("*", "x").split("|")
             for word in pattern.split() if word != "..."]
    return [" ".join(word[i % len(word)] for word in words) for i in range(max(map(len, words)))]
