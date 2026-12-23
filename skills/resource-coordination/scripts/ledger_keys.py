"""Canonical resource keys for the resource ledger.

A key identity is ``type:`` followed by parts joined by ``/``. The bare ``type:``
is the type root and covers every instance of the type. Parts are trimmed, case-folded, NFC and
percent-encode ``%``, ``/`` and control characters, so a part value may itself
contain slashes (an image repository, a folder path) without creating a deeper
key. Both the engine and the guard import this module so that conflicts and
coverage are judged identically.
"""
from __future__ import annotations

import functools
import os
import re
import unicodedata
from typing import Mapping

TYPE_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")
_MSYS_DRIVE = re.compile(r"^/([A-Za-z])(?:/|$)")
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")


class KeyFormatError(ValueError):
    """An identity or part value that cannot form a valid key."""


def _encode(value: str) -> str:
    out = []
    for char in value:
        if char in "%/" or ord(char) < 32 or ord(char) == 127:
            out.append("".join(f"%{byte:02X}" for byte in char.encode("utf-8")))
        else:
            out.append(char)
    return "".join(out)


def _decode(part: str) -> str:
    raw = bytearray()
    index = 0
    while index < len(part):
        match = _ESCAPE.match(part, index)
        if match:
            raw.append(int(match.group(1), 16))
            index = match.end()
        else:
            raw.extend(part[index].encode("utf-8"))
            index += 1
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise KeyFormatError(f"Invalid percent-encoding in key part {part!r}.") from error


def _real_path(path: str) -> str:
    """``os.path.realpath``, without a lookup for every folder below the first one that does not exist."""
    if os.path.lexists(path) or (os.name != "nt" and ".." in path.split("/")):
        return os.path.realpath(path)
    path = os.path.abspath(path)
    end = 0
    while (end := path.find(os.sep, end + 1)) > 0:
        if not os.path.lexists(path[:end + 1]):
            above = path.rfind(os.sep, 0, end) + 1
            return os.path.join(os.path.realpath(path[:above]), path[above:])
    return os.path.realpath(path)


def part_value(value: object, kind: str = "text") -> str:
    """Return the canonical, encoded form of one part value."""
    if not isinstance(value, str) or not value.strip():
        raise KeyFormatError("A key part must be a non-empty string.")
    if kind == "path":
        if os.name == "nt":
            # Git Bash spells C:\x as /c/x; both must give the same key.
            value = _MSYS_DRIVE.sub(r"\1:/", value.removeprefix("\\\\?\\"))
            if value.startswith("/"):
                raise KeyFormatError(f"{value!r} depends on the shell that reads it; use a path with a drive.")
        # One folder reached through a link or a short name must not get a second key.
        value = os.path.normcase(_real_path(os.path.expanduser(value)))
    elif kind != "text":
        raise KeyFormatError(f"Unknown key part kind {kind!r}.")
    return _encode(unicodedata.normalize("NFC", value.strip().casefold()))


def type_name(value: object) -> str:
    if not isinstance(value, str) or not TYPE_NAME.fullmatch(value.casefold()):
        raise KeyFormatError(f"Invalid resource type name {value!r}.")
    return value.casefold()


def parse(identity: object) -> tuple[str, list[str]]:
    """Split an identity into its type and encoded parts (no canonicalisation)."""
    if not isinstance(identity, str):
        raise KeyFormatError("A key identity must be a string.")
    kind, separator, rest = identity.partition(":")
    if not separator:
        raise KeyFormatError(f"Key {identity!r} has no type prefix.")
    parts = rest.split("/") if rest else []
    if any(part == "" for part in parts):
        raise KeyFormatError(f"Key {identity!r} has an empty part.")
    if any(ord(char) < 32 or ord(char) == 127 for char in rest):
        raise KeyFormatError(f"Key {identity!r} contains a control character.")
    return type_name(kind), parts


def canonical(identity: object) -> str:
    """Trim and case-fold an identity's parts and normalise their percent-escapes."""
    kind, parts = parse(identity)
    return kind + ":" + "/".join(part_value(_decode(part)) for part in parts)


def check_parts(identity: str, type_def: Mapping) -> None:
    """Refuse a hand-written key with an unencoded slash or a folder not spelled as ``render`` does.

    Two spellings of one name would otherwise be two keys, and both could be
    claimed exclusively. The error names the key to use.
    """
    kind, parts = parse(canonical(identity))
    declared = list(type_def.get("parts") or [])
    for index, spec in enumerate(declared[:len(parts)]):
        if spec.get("kind") != "path" or part_value(_decode(parts[index]), "path") == parts[index]:
            continue
        # In the last declared part, unescaped slashes split the folder into several parts.
        tail = parts[index:] if index == len(declared) - 1 else parts[index:index + 1]
        whole = part_value("/".join(_decode(part) for part in tail), "path")
        right = kind + ":" + "/".join([*parts[:index], whole])
        raise KeyFormatError(f"Part {spec['name']!r} of {identity!r} is not a canonical folder path; use {right!r}.")
    if len(parts) > len(declared):
        right = kind + ":" + "/".join(parts[:len(declared) - 1] + ["%2F".join(parts[len(declared) - 1:])])
        raise KeyFormatError(f"{identity!r} has more parts than type {kind} declares. A slash inside a name is "
                             f"written %2F; use {right!r}.")


def alias_map(spec: Mapping) -> dict[str, str]:
    """The name that keys use, by each other name of an instance, all encoded."""
    return {part_value(other): part_value(name)
            for name, others in (spec.get("aliases") or {}).items() for other in others}


def _main_name(value: str, spec: Mapping) -> str:
    return alias_map(spec).get(value, value) if spec.get("aliases") else value


def settle(identity: str, type_def: Mapping) -> str:
    """A canonical key with each part's alias replaced by the name it stands for."""
    kind, parts = parse(identity)
    declared = list(type_def.get("parts") or [])
    return kind + ":" + "/".join(_main_name(part, declared[index]) if index < len(declared) else part
                                 for index, part in enumerate(parts))


def split_by(old: Mapping, new: Mapping) -> list[str]:
    """What ``new``, with the same part kinds, needs so that each alias of ``old`` keeps sharing one key."""
    advice = []
    for mine, theirs in zip(old.get("parts") or [], new.get("parts") or []):
        known = alias_map(theirs)
        names = {*known, *known.values()}
        for name, others in (mine.get("aliases") or {}).items():
            for other in others:
                first, second = part_value(name), part_value(other)
                if known.get(first, first) == known.get(second, second):
                    continue
                if first in names and second in names:
                    advice.append(f"{name!r} and {other!r} are different instances there")
                elif second in names:
                    advice.append(f"add {name!r} under {_decode(known.get(second, second))!r}")
                else:
                    advice.append(f"add {other!r} under {_decode(known.get(first, first))!r}")
    return list(dict.fromkeys(advice))


def root(kind: str) -> str:
    return type_name(kind) + ":"


def render(type_def: Mapping, parts: Mapping[str, object]) -> str:
    """Build an identity from a type definition and part values by name.

    ``parts`` may name only the first declared parts (a coarser key), but never a later
    part without an earlier one.
    """
    declared = list(type_def.get("parts") or [])
    kind = type_name(type_def.get("type"))
    unknown = set(parts) - {item["name"] for item in declared}
    if unknown:
        raise KeyFormatError(f"Unknown parts for type {kind}: {', '.join(sorted(unknown))}.")
    encoded: list[str] = []
    missing = False
    for spec in declared:
        value = parts.get(spec["name"])
        if value is None:
            missing = True
            continue
        if missing:
            raise KeyFormatError(f"Type {kind} part {spec['name']!r} given without the parts before it.")
        encoded.append(_main_name(part_value(value, spec.get("kind", "text")), spec))
    return kind + ":" + "/".join(encoded)


@functools.lru_cache(maxsize=4096)
def _canonical_parts(identity: str) -> tuple[str, list[str]]:
    return parse(canonical(identity))


def overlaps(first: str, second: str) -> bool:
    """True when one key is the other or contains it (the root contains every key)."""
    type_a, parts_a = _canonical_parts(first)
    type_b, parts_b = _canonical_parts(second)
    if type_a != type_b:
        return False
    shared = min(len(parts_a), len(parts_b))
    return parts_a[:shared] == parts_b[:shared]


def covers(held: str, wanted: str) -> bool:
    """True when a claim on ``held`` includes ``wanted``."""
    type_h, parts_h = _canonical_parts(held)
    type_w, parts_w = _canonical_parts(wanted)
    return type_h == type_w and len(parts_h) <= len(parts_w) and parts_w[:len(parts_h)] == parts_h
