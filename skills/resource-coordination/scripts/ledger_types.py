"""Registered resource types: validating definitions, and matching commands to their words.

A definition is inert data that any session may register. Its ``guard`` and ``starts``
patterns are literal words, never regular expressions, so matching a command takes time in
proportion to its length. ``tools`` patterns are the same for calls to MCP tools, and
``via`` lists the patterns of commands that another command carries to a target. The engine
uses this module to accept definitions and to find types that claim the same words; the
guard uses it to read them back and match commands.
"""
from __future__ import annotations

import functools
import json
import re
from itertools import product
from typing import Any, Callable, Iterable, Mapping, NamedTuple

import ledger_keys
import ledger_shell

MAX_DEFINITION = 4096  # bytes of JSON
MAX_NAME = 1000        # characters of one name; a longer one counts as unreadable
MAX_VALUES = 10_000    # values read of one argument
MAX_NAMES = 64         # instances one command may name before it counts as naming them all
FIELDS = {"type", "about", "parts", "pool", "guard", "starts", "tools", "via", "listing", "shared"}
PART_FIELDS = {"name", "kind", "about", "aliases"}
VIA_FIELDS = {"command", "shell", "after", "before", "guard"}
PART_NAME = re.compile(r"[a-z][a-z0-9_-]*")
POOL_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")
PART = re.compile(r"([^<>]*)<([a-z_][a-z0-9_-]*)(?:=([^<>]+))?>")
ARGUMENT = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")
IGNORED = "_"  # `<_>` is a word that names nothing
NOT_LITERAL = re.compile(r"""[*?$^+()\[\]{}"'`;&!\\]""")
UNREADABLE = re.compile(r"""[$`*?\[\]{}%"']""")
JOINED = re.compile(r"-[A-Za-z]{2,4}")  # one-letter flags in one word, as in `-af`
EVERYTHING = re.compile(r"-a|--?all(?:-.*)?", re.I)
# Never a command of their own: the reader looks through them or handles them itself.
TRANSPARENT = (set(ledger_shell.WRAPPERS) | ledger_shell.SHELLS | ledger_shell.POWERSHELLS | {"cmd"}
               | ledger_shell.KEYWORDS | ledger_shell.CD_NAMES | ledger_shell.POPD_NAMES)


class DefinitionError(ValueError):
    pass


class Slot(NamedTuple):
    """Where a command names a part: ``k3d-<name=dev>`` has a prefix and a default."""
    prefix: str
    part: str
    default: str | None


class Need(NamedTuple):
    """What one command or tool call needs from the ledger for one type."""
    type: str
    keys: list[str]  # the type root alone when the command does not spell the name
    spelled: bool
    starts: bool     # each key must also be recorded with `start`
    pattern: str


def flag_name(word: str) -> str:
    """One-letter flags are case-sensitive (`-c` is not `-C`); longer ones are not."""
    return word if len(word) == 2 else word.casefold()


class Pattern:
    """Literal command words, such as ``k3d cluster stop|delete <name=dev> --config|-c <_>``."""

    def __init__(self, source: Any, parts: Iterable[str], carried: bool = False) -> None:
        """A ``carried`` pattern may be one word, and its carrier may name the parts before its own."""
        if not isinstance(source, str) or not source.strip():
            raise DefinitionError("a pattern must be a non-empty string")
        self.source = " ".join(source.split())
        words = self.source.split(" ")
        self.program = ledger_shell.bare_name(words[0])
        self.positional: list[frozenset[str] | Slot] = []
        self.values: dict[str, Slot] = {}         # flag -> the part its value names
        self.required: list[frozenset[str]] = []  # flags that must be present
        if self.program in TRANSPARENT:
            raise DefinitionError(f"{source!r}: {words[0]!r} runs another command; start with that command")
        if len(words) < 2 and not carried:
            raise DefinitionError(f"{source!r}: a pattern needs a program and at least one more word")
        if words[0].startswith("-") or NOT_LITERAL.search(words[0]) or re.search(r"[|<>]", words[0]):
            raise DefinitionError(f"{source!r}: a pattern starts with one literal program name")
        if len(words) > 1 and ledger_shell.INTERPRETER.fullmatch(self.program) and ledger_shell.SCRIPT.fullmatch(words[1]):
            raise DefinitionError(f"{source!r}: start with the script, as {words[1]!r}; its interpreter is looked through")
        index = 1
        while index < len(words):
            slot = self._slot(words[index], parts)
            names = [] if slot else self._literals(words[index])
            index += 1
            if slot:
                self.positional.append(slot)
            elif not names[0].startswith("-"):
                self.positional.append(frozenset(name.casefold() for name in names))
            else:
                value = self._slot(words[index], parts) if index < len(words) else None
                if value:
                    index += 1
                    self.values.update((flag_name(name), value) for name in names)
                else:
                    self.required.append(frozenset(flag_name(name) for name in names))
        self.slots = [s for s in [*self.positional, *self.values.values()] if isinstance(s, Slot)]
        if not carried:
            _no_gap(source, self.slots, parts)

    @staticmethod
    def _slot(word: str, parts: Iterable[str]) -> Slot | None:
        if "<" not in word and ">" not in word:
            return None
        found = PART.fullmatch(word)
        if not found or NOT_LITERAL.search(found.group(1)) or "|" in found.group(1) or word.startswith("-"):
            raise DefinitionError(f"{word!r} is not <part>, <part=default> or prefix<part>")
        prefix, part, default = found.groups()
        if part != IGNORED and part not in parts:
            raise DefinitionError(f"{word!r} names an undeclared part")
        return Slot(prefix.casefold(), part, default)

    @staticmethod
    def _literals(word: str) -> list[str]:
        names = word.split("|")
        if NOT_LITERAL.search(word) or not all(names):
            raise DefinitionError(f"{word!r} is not a literal word: patterns are plain words, with a|b for alternatives")
        if len({name.startswith("-") for name in names}) > 1:
            raise DefinitionError(f"{word!r} mixes flags and words")
        return names

    # Matching --------------------------------------------------------------

    def match(self, command: ledger_shell.Command) -> tuple[list[dict[str, str]], bool] | None:
        """The names a command gives each part, and whether it spells all of them.

        None when the pattern does not match. A pattern without parts names the whole type.
        """
        named = self.names(command)
        return None if named is None else _instances(named[0], self.slots, named[1])

    def names(self, command: ledger_shell.Command) -> tuple[dict[str, list[str]], bool] | None:
        """What the command gives each part, before defaults, and whether that can be all of it."""
        if command.program != self.program:
            return None
        found: dict[str, list[str]] = {slot.part: [] for slot in self.slots}
        words, seen, spelled = self._read(command.args, found)
        joined = {f"-{letter}" for word in command.args if JOINED.fullmatch(word) for letter in word[1:]}
        if words is None or not all((seen | joined) & flags for flags in self.required):
            return None
        at = 0
        for index, item in enumerate(self.positional):
            last = index == len(self.positional) - 1
            if not isinstance(item, Slot):
                # A word after a flag the pattern does not declare may be that flag's value.
                while at < len(words) and words[at][1] and not _is_word(words[at][0], item):
                    at += 1
                if at == len(words) or not _is_word(words[at][0], item):
                    return None
                at += 1
                continue
            given = [word for word, _ in (words[at:] if last else words[at:at + 1])]
            at += len(given)
            matching = [word for word in given if word.casefold().startswith(item.prefix)]
            if item.prefix and not matching and (given or item.default is None):
                return None
            found[item.part] += [word[len(item.prefix):] for word in matching]
        everything = any(EVERYTHING.fullmatch(flag) for flag in seen)
        return found, spelled and not everything

    def _read(self, args: list[str], found: dict[str, list[str]]) -> tuple[list[tuple[str, bool]] | None, set[str], bool]:
        """Positional words (each with "follows an undeclared flag"), the flags seen, and
        whether every declared flag has its value. Declared values go into ``found``."""
        words: list[tuple[str, bool]] = []
        seen: set[str] = set()
        spelled, loose, index, literal = True, False, 0, False
        while index < len(args):
            word = args[index]
            index += 1
            if literal or not word.startswith("-") or len(word) == 1:
                words.append((word, loose))
                loose = False
                continue
            if word == "--":
                literal, loose = True, False
                continue
            name, equals, value = word.partition("=")
            slot = self.values.get(flag_name(name))
            if slot is None and not word.startswith("--") and (slot := self.values.get(word[:2])):
                name, equals, value = word[:2], "=", word[2:].lstrip("=:")
            seen.add(flag_name(name))
            loose = slot is None and not equals
            if slot is None:
                continue
            if not equals:
                if index == len(args):
                    spelled = False
                    continue
                value = args[index]
                index += 1
            if not value.casefold().startswith(slot.prefix):
                return None, seen, False
            found[slot.part].append(value[len(slot.prefix):])
        prefixed = {slot.part for slot in self.values.values() if slot.prefix and slot.default is None}
        if any(not found[part] for part in prefixed):
            return None, seen, False
        return words, seen, spelled

    def shape(self) -> list[frozenset[str] | Slot]:
        """The words that tell this pattern from another: the program and the positional ones."""
        return [frozenset({self.program}), *self.positional]


class Via:
    """A command that carries another one to a target, such as ``ssh <host> -p|-i <_>``, and the
    patterns of what it must not run there without a claim."""

    def __init__(self, raw: Any, parts: list[str]) -> None:
        if not isinstance(raw, Mapping):
            raise DefinitionError(f"an entry must be an object with command and guard: {raw!r}")
        _known(raw, VIA_FIELDS, "via")
        self.carrier = Pattern(raw.get("command"), parts, carried=True)
        self.shell = raw.get("shell", False)
        if not isinstance(self.shell, bool):
            raise DefinitionError("shell must be true or false")
        self.after, self.before = (_separators(raw, field) for field in ("after", "before"))
        guard = raw.get("guard")
        if not isinstance(guard, list) or not guard:
            raise DefinitionError(f"{self.carrier.source!r}: guard must be a non-empty list of patterns")
        self.guard = [Pattern(item, parts, carried=True) for item in guard]
        for pattern in self.guard:
            _no_gap(pattern.source, self.carrier.slots + pattern.slots, parts)
        self.data = {"command": self.carrier.source, **({"shell": True} if self.shell else {}),
                     **({"after": self.after} if self.after else {}), **({"before": self.before} if self.before else {}),
                     "guard": [pattern.source for pattern in self.guard]}

    def source(self, pattern: Pattern) -> str:
        """The carrier without its options, then the pattern: `ssh <host>: docker stop <_>`."""
        return re.split(r" -", self.carrier.source)[0] + ": " + pattern.source

    def shapes(self) -> list[tuple[str, list[frozenset[str] | Slot]]]:
        return [(self.source(pattern), self.carrier.shape() + pattern.shape()) for pattern in self.guard]

    def match(self, command: ledger_shell.Command, read: Callable[..., list[ledger_shell.Command]]
              ) -> Iterable[tuple[str, tuple[list[dict[str, str]], bool], str]]:
        """(pattern, instances as in ``Pattern.match``, folder on the target) for each carried command.
        ``read`` is ``ledger_shell.carried_commands`` for the known carriers."""
        for target, carried in self._carried(command, read, 1):
            if "--help" in carried.args and "--" not in carried.args:
                continue
            for pattern in self.guard:
                named = pattern.names(carried)
                if named is None:
                    continue
                names, spelled = named
                names.pop(IGNORED, None)
                found = {part: list(values) for part, values in target.items()}
                for part, values in names.items():
                    found[part] = found.get(part, []) + values
                # `--all` widens the names on the target, not the target itself.
                yield (self.source(pattern), _instances(found, self.carrier.slots + pattern.slots, spelled or not names),
                       carried.cwd)

    def _carried(self, command: ledger_shell.Command, read: Callable[..., list[ledger_shell.Command]], depth: int
                 ) -> list[tuple[dict[str, list[str]], ledger_shell.Command]]:
        """Each command on the target with the names of that target. When the carrier runs
        itself, as in `ssh a ssh b`, the last target counts."""
        if command.program != self.carrier.program or command.given is None:
            return []
        words, body = command.given
        named = self._target(words)
        if named is None:
            return []
        target, rest = named
        found = []
        for inner in read(tuple(rest), body, self.shell, depth):
            found += self._carried(inner, read, depth + 1) or [(target, inner)]
        return found

    def _target(self, words: list[str]) -> tuple[dict[str, list[str]], list[str]] | None:
        """The names in the carrier's own words, and the words that follow them."""
        found: dict[str, list[str]] = {slot.part: [] for slot in self.carrier.slots}
        wanted, values, seen = list(self.carrier.positional), self.carrier.values, set()
        index, literal, loose = 0, False, False
        while index < len(words):
            word = words[index]
            if word == "--" and not literal:
                literal, index = True, index + 1
                if not wanted:
                    break
                continue
            if word.startswith("-") and len(word) > 1 and not literal:
                index += 1
                slot, value = self._option(word, seen)
                if slot is not None and value is None:
                    value, index = words[index] if index < len(words) else "", index + 1
                if slot is not None:
                    if not value.casefold().startswith(slot.prefix):
                        return None
                    found[slot.part].append(value[len(slot.prefix):])
                loose = slot is None and "=" not in word
                continue
            if not wanted:
                break
            item, name = wanted[0], self._name(word)
            index += 1
            if isinstance(item, Slot):
                if not name.casefold().startswith(item.prefix):
                    return None
                found[item.part].append(name[len(item.prefix):])
            elif not _is_word(word, item) and name.casefold() not in item:
                if loose:  # the value of an option the carrier does not declare
                    loose = False
                    continue
                return None
            loose = False
            wanted.pop(0)
        if any(not isinstance(item, Slot) or item.default is None for item in wanted) \
                or not all(seen & flags for flags in self.carrier.required):
            return None
        return found, words[index:]

    def _option(self, word: str, seen: set[str]) -> tuple[Slot | None, str | None]:
        """The slot an option fills, and its value when the same word holds it."""
        values = self.carrier.values
        if (slot := values.get(flag_name(word))) is not None:
            return slot, None
        name, equals, value = word.partition("=")
        if equals and (slot := values.get(flag_name(name))) is not None:
            return slot, value
        seen.add(flag_name(name))
        if not word.startswith("--"):
            for at, letter in enumerate(word[1:], 2):  # `-tp 22` is `-t -p 22`, and `-p22` is `-p 22`
                if (slot := values.get("-" + letter)) is not None:
                    return slot, word[at:].removeprefix("=") or None
                seen.add("-" + letter)
        return None, None

    def _name(self, word: str) -> str:
        """The target's name without what surrounds it, as in `me@box`."""
        for separator in self.after:
            word = word.rpartition(separator)[2]
        for separator in self.before:
            word = word.partition(separator)[0]
        return word


def _separators(raw: Mapping, field: str) -> list[str]:
    value = raw.get(field, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise DefinitionError(f"{field} must be a list of non-empty strings")
    return list(value)


class ToolPattern:
    """A tool's name and the arguments that must match, such as
    ``box-mcp__control action=stop|delete options.name=<name>``."""

    def __init__(self, source: Any, parts: Iterable[str]) -> None:
        if not isinstance(source, str) or not source.strip():
            raise DefinitionError("a pattern must be a non-empty string")
        self.source = " ".join(source.split())
        tool, *arguments = self.source.split(" ")
        if "=" in tool or "<" in tool or ">" in tool:
            raise DefinitionError(f"{source!r}: a tool pattern starts with the tool's name")
        self.tools = _folded(tool)
        self.arguments: list[tuple[list[str], frozenset[str] | Slot]] = []
        for word in arguments:
            name, equals, value = word.partition("=")
            if not equals or not ARGUMENT.fullmatch(name):
                raise DefinitionError(f"{word!r} is not argument=value: write each argument of the tool as name=a|b "
                                      "or name=<part>, with dots for nested names")
            self.arguments.append((name.split("."), Pattern._slot(value, parts) or _folded(value)))
        self.slots = [wanted for _, wanted in self.arguments if isinstance(wanted, Slot)]
        _no_gap(source, self.slots, parts)

    def match(self, tool: str, arguments: "Arguments") -> tuple[list[dict[str, str]], bool] | None:
        """As ``Pattern.match``, for one tool call."""
        if not any(_same_tool(tool.casefold(), name) for name in self.tools):
            return None
        found: dict[str, list[str]] = {slot.part: [] for slot in self.slots}
        for path, wanted in self.arguments:
            given = arguments.values(path)
            if not isinstance(wanted, Slot):
                if not any(value.casefold() in wanted for value in given):
                    return None
                continue
            matching = [value for value in given if value.casefold().startswith(wanted.prefix)]
            if given and not matching:
                return None
            found[wanted.part] += [value[len(wanted.prefix):] for value in matching]
        return _instances(found, self.slots, True)

    def overlaps(self, other: "ToolPattern") -> bool:
        """Whether one call could match both: no argument they share rules it out."""
        return (any(_same_tool(a, b) or _same_tool(b, a) for a in self.tools for b in other.tools)
                and all(_compatible(mine, theirs) for path, mine in self.arguments
                        for other_path, theirs in other.arguments if path == other_path))


def _folded(word: str) -> frozenset[str]:
    return frozenset(name.casefold() for name in Pattern._literals(word))


def _same_tool(tool: str, name: str) -> bool:
    """Clients put the server's name, and a gateway its backend's, before the tool's own.

    Plugins and connectors join their prefix to the server's name with one underscore. That
    counts only when ``name`` has a server's name too: `restart` is not `never_restart`.
    """
    return tool == name or tool.endswith(("__" + name, "-" + name)) or ("__" in name and tool.endswith("_" + name))


class Arguments:
    """The arguments of one tool call. What they hold is read once, however many patterns ask."""

    def __init__(self, given: Mapping) -> None:
        self.given = given
        self.found: dict[tuple[str, ...], list[str]] = {}
        self.parsed: dict[str, Any] = {}

    def values(self, path: list[str]) -> list[str]:
        key = tuple(path)
        if key not in self.found:
            self.found[key] = _values(self.given, path, self._parse)[:MAX_VALUES]
        return self.found[key]

    def _parse(self, text: str) -> Any:
        if text not in self.parsed:
            try:
                self.parsed[text] = json.loads(text)
            except (ValueError, RecursionError):
                self.parsed[text] = text
        return self.parsed[text]


def _values(arguments: Any, path: list[str], parse: Callable[[str], Any]) -> list[str]:
    """The text values at a dotted path. Lists count item by item, as does text with commas.

    Servers also accept an object or a list written as JSON text, so that is read too.
    """
    level = [arguments]
    for name in [*path, None]:
        flat, following = level[::-1], []
        while flat:
            item = flat.pop()
            if isinstance(item, str) and item.lstrip()[:1] in ("{", "["):
                item = parse(item)
            if isinstance(item, list):
                flat += item[::-1]
            elif name is None:
                following.append(item)
            elif isinstance(item, Mapping) and name in item:
                following.append(item[name])
        level = following
    found = []
    for item in level:
        if isinstance(item, bool):
            found.append(str(item).lower())
        elif isinstance(item, float) and item.is_integer():
            found.append(str(int(item)))
        elif isinstance(item, (str, int, float)):
            found += [word.strip() for word in str(item).split(",")]
    return found


def _no_gap(source: str, slots: list[Slot], parts: Iterable[str]) -> None:
    named = {slot.part for slot in slots} - {IGNORED}
    gap = [part for part in list(parts)[:len(named)] if part not in named]
    if gap:
        raise DefinitionError(f"{source!r}: names a later part without <{gap[0]}>")


def _instances(found: dict[str, list[str]], slots: list[Slot], spelled: bool) -> tuple[list[dict[str, str]], bool]:
    """Every combination of the names found for each part, and whether all of them could be read."""
    found.pop(IGNORED, None)
    for slot in slots:
        if slot.part in found and not found[slot.part] and slot.default is not None:
            found[slot.part] = [slot.default]
    given = list(found.values())
    if not (spelled and given and all(names and not any(not name or len(name) > MAX_NAME or UNREADABLE.search(name) for name in names)
                                      for names in given)):
        return [], False
    count = 1
    for names in given:
        count *= len(names)
    if count > MAX_NAMES:
        return [], False
    return [dict(zip(found, names)) for names in product(*given)], True


def _is_word(word: str, names: frozenset[str]) -> bool:
    return word.casefold() in names or re.split(r"[\\/]", word)[-1].casefold() in names


def _compatible(first: frozenset[str] | Slot, second: frozenset[str] | Slot) -> bool:
    if isinstance(first, Slot) and isinstance(second, Slot):
        return first.prefix.startswith(second.prefix) or second.prefix.startswith(first.prefix)
    if isinstance(first, Slot):
        return any(name.startswith(first.prefix) for name in second)
    if isinstance(second, Slot):
        return _compatible(second, first)
    return bool(first & second)


# Definitions ---------------------------------------------------------------

class Type:
    """One validated definition. ``data`` is its normalised form, which validates to itself."""

    def __init__(self, raw: Any) -> None:
        if not isinstance(raw, Mapping):
            raise DefinitionError("a definition must be a JSON object")
        _limit(raw)
        _known(raw, FIELDS, "definition")
        try:
            self.name = ledger_keys.type_name(raw.get("type"))
        except ledger_keys.KeyFormatError as error:
            raise DefinitionError(str(error)) from error
        self.about = _text(raw, "about", required=True)
        self.listing = _text(raw, "listing")
        self.pool = _text(raw, "pool")
        if self.pool is not None:
            self.pool = pool_name(self.pool)
        self.parts = _parts(raw.get("parts"))
        names = [part["name"] for part in self.parts]
        self.guard = _patterns(raw, "guard", names)
        self.starts = _patterns(raw, "starts", names)
        self.tools = _patterns(raw, "tools", names, ToolPattern)
        self.via = _patterns(raw, "via", names, Via)
        for pattern in self.starts:
            named = {slot.part for slot in pattern.slots} - {IGNORED}
            if named and named != set(names):
                raise DefinitionError(f"starts: {pattern.source!r} must name every part: `start` records one instance")
        self.shared = raw.get("shared", False)
        if not isinstance(self.shared, bool):
            raise DefinitionError("shared must be true or false")
        if self.shared and (self.pool or self.starts):
            raise DefinitionError("a shared type is one always-on instance, so it takes no pool and no starts")
        # `tools` and `via` are stored only when used: versions without them refuse a definition that has them.
        self.data = {"type": self.name, "about": self.about, "parts": self.parts, "pool": self.pool,
                     "guard": [p.source for p in self.guard], "starts": [p.source for p in self.starts],
                     "listing": self.listing, **({"shared": True} if self.shared else {}),
                     **({"tools": [p.source for p in self.tools]} if self.tools else {}),
                     **({"via": [via.data for via in self.via]} if self.via else {})}
        _limit(self.data)

    def overlap(self, other: "Type") -> tuple[str, str] | None:
        """The first pair of patterns one command or tool call could match in both types."""
        for source, words in self._shapes():
            for other_source, others in other._shapes():
                if all(_compatible(a, b) for a, b in zip(words, others)):
                    return source, other_source
        for mine in self.tools:
            for theirs in other.tools:
                if mine.overlaps(theirs):
                    return mine.source, theirs.source
        return None

    def _shapes(self) -> list[tuple[str, list[frozenset[str] | Slot]]]:
        """Each command pattern with its words. Flags are left out."""
        return ([(pattern.source, pattern.shape()) for pattern in self.guard + self.starts]
                + [shape for via in self.via for shape in via.shapes()])

    def sources(self) -> list[str]:
        return ([pattern.source for pattern in [*self.guard, *self.starts, *self.tools]]
                + [via.source(pattern) for via in self.via for pattern in via.guard])

    def need(self, matched: tuple[list[dict[str, str]], bool], cwd: str, starts: bool, source: str) -> Need:
        names, spelled = matched
        keys = self.keys(names, cwd) if spelled else None
        return Need(self.name, keys or [ledger_keys.root(self.name)], keys is not None,
                    starts and keys is not None, source)

    def keys(self, names: list[dict[str, str]], cwd: str) -> list[str] | None:
        """The key of each instance, or None when one cannot be read."""
        paths = {part["name"] for part in self.parts if part["kind"] == "path"}
        found = []
        for values in names:
            values = {part: ledger_shell.resolve(value, cwd) if part in paths else value
                      for part, value in values.items()}
            try:
                found.append(ledger_keys.render(self.data, values))
            except ledger_keys.KeyFormatError:
                return None
        return list(dict.fromkeys(found))


def _limit(definition: Mapping) -> None:
    try:
        size = len(json.dumps(definition, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as error:
        raise DefinitionError(f"a definition must be plain JSON: {error}") from error
    if size > MAX_DEFINITION:
        raise DefinitionError(f"a definition is at most {MAX_DEFINITION} bytes; this one has {size}")


def pool_name(value: Any) -> str:
    if not isinstance(value, str) or not POOL_NAME.fullmatch(value.casefold()):
        raise DefinitionError(f"{value!r} is not a pool name: use letters, digits, '.', '_' and '-'")
    return value.casefold()


def _known(raw: Mapping, allowed: set[str], where: str) -> None:
    unknown = sorted(str(key) for key in set(raw) - allowed)
    if unknown:
        raise DefinitionError(f"unknown {where} field(s) {', '.join(unknown)}; the fields are {', '.join(sorted(allowed))}")


def _text(raw: Mapping, field: str, required: bool = False) -> str | None:
    value = raw.get(field)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DefinitionError(f"{field} must be a non-empty string")
    return value


def _parts(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return [{"name": "name", "kind": "text"}]
    if not isinstance(raw, list) or not raw:
        raise DefinitionError("parts must be a non-empty list")
    parts: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping) or not isinstance(item.get("name"), str) or not PART_NAME.fullmatch(item["name"]):
            raise DefinitionError(f"a part needs a lower-case name: {item!r}")
        _known(item, PART_FIELDS, "part")
        if any(part["name"] == item["name"] for part in parts):
            raise DefinitionError(f"part {item['name']!r} is declared twice")
        if item.get("kind", "text") not in ("text", "path"):
            raise DefinitionError(f"part {item['name']!r}: kind must be text or path")
        about, aliases = _text(item, "about"), _aliases(item)
        parts.append({"name": item["name"], "kind": item.get("kind", "text"), **({"about": about} if about else {}),
                      **({"aliases": aliases} if aliases else {})})
    return parts


def _aliases(part: Mapping) -> dict[str, list[str]]:
    """The other names of an instance, by the name that its keys use."""
    value = part.get("aliases", {})
    where = f"part {part['name']!r}: aliases"
    if not isinstance(value, Mapping) or not all(isinstance(others, list) and others for others in value.values()):
        raise DefinitionError(f"{where} must map a name to a list of its other names")
    if value and part.get("kind", "text") != "text":
        raise DefinitionError(f"{where} are for text parts")
    try:
        names = [ledger_keys.part_value(name) for main, others in value.items() for name in (main, *others)]
    except ledger_keys.KeyFormatError as error:
        raise DefinitionError(f"{where}: {error}") from error
    escaped = next((name for main, others in value.items() for name in (main, *others) if re.search("%[0-9a-f]{2}", name, re.I)), None)
    if escaped is not None:
        raise DefinitionError(f"{where}: {escaped!r} is written as in a key; write the plain name, such as org/app")
    twice = next((name for name in names if names.count(name) > 1), None)
    if twice is not None:
        raise DefinitionError(f"{where} give {twice!r} twice")
    return {main: list(others) for main, others in value.items()}


def _patterns(raw: Mapping, field: str, parts: list[str], make: type = Pattern) -> list:
    value = raw.get(field)
    if value is None:
        return []
    if not isinstance(value, list):
        raise DefinitionError(f"{field} must be a list of patterns")
    try:
        return [make(item, parts) for item in value]
    except DefinitionError as error:
        raise DefinitionError(f"{field}: {error}") from error


# The ledger's types --------------------------------------------------------

def load(state: Mapping) -> tuple[dict[str, Type], list[str]]:
    """The usable types of a ledger state, and a warning for each stored one that is not."""
    types: dict[str, Type] = {}
    problems = []
    stored = state.get("types")
    for name, record in stored.items() if isinstance(stored, Mapping) else ():
        try:
            found = Type(record["definition"])
            if found.name != name:
                raise DefinitionError(f"is stored under the name {name!r}")
            types[name] = found
        except (DefinitionError, KeyError, TypeError) as error:
            problems.append(f"registered type {name!r} is unusable and was skipped: {error}")
    return types, problems


def needs(types: Mapping[str, Type], text: str, cwd: str = "", powershell: bool = False) -> list[Need]:
    """What the commands in ``text`` need, one entry per command and type."""
    patterns: dict[str, list[tuple[Type, Pattern, bool]]] = {}
    for kind in types.values():
        for starts, group in ((True, kind.starts), (False, kind.guard)):
            for pattern in group:
                patterns.setdefault(pattern.program, []).append((kind, pattern, starts))
    vias = [(kind, via) for kind in types.values() for via in kind.via]
    carriers: dict[str, bool] = {}
    for _, via in vias:
        carriers[via.carrier.program] = carriers.get(via.carrier.program, False) or via.shell
    # Types often share a carrier, so what it carries is read once.
    read = functools.lru_cache(maxsize=None)(
        lambda words, body, shell, depth: ledger_shell.carried_commands(list(words), body, shell, carriers, depth))
    found = {}
    for command in ledger_shell.commands(text, cwd, powershell, patterns.keys() | carriers.keys(), carriers):
        for kind, via in vias:
            for source, matched, folder in via.match(command, read):
                need = kind.need(matched, folder, False, source)
                found.setdefault((need.type, tuple(need.keys), need.spelled, need.starts, need.pattern), need)
        if "--help" in command.args and "--" not in command.args:  # after `--` it is another program's
            continue
        for kind, pattern, starts in patterns.get(command.program, ()):
            matched = pattern.match(command)
            if matched is None:
                continue
            need = kind.need(matched, command.cwd, starts, pattern.source)
            found.setdefault((need.type, tuple(need.keys), need.spelled, need.starts, need.pattern), need)
    return list(found.values())


def tool_needs(types: Mapping[str, Type], tool: str, arguments: Mapping, cwd: str = "") -> list[Need]:
    """What one call to a tool that is not a shell needs, one entry per matching pattern."""
    given = Arguments(arguments)
    return [kind.need(matched, cwd, False, pattern.source) for kind in types.values() for pattern in kind.tools
            if (matched := pattern.match(tool, given)) is not None]
