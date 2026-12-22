"""Canonical resource keys for the resource ledger.

A key identity is ``type:`` followed by parts joined by ``/``. The bare ``type:``
is the type root and covers every instance of the type. Parts are case-folded and
percent-encode ``%``, ``/`` and control characters, so a part value may itself
contain slashes (an image repository, a folder path) without creating a deeper
key. Both the engine and the guard import this module so that conflicts and
coverage are judged identically.
"""
from __future__ import annotations

import os
import re
from typing import Iterable, Mapping, Sequence

TYPE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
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


def part_value(value: object, kind: str = "text") -> str:
    """Return the canonical, encoded form of one part value."""
    if not isinstance(value, str) or not value.strip():
        raise KeyFormatError("A key part must be a non-empty string.")
    if kind == "path":
        if os.name == "nt":
            # Git Bash spells C:\x as /c/x; both must give the same key.
            value = _MSYS_DRIVE.sub(r"\1:/", value)
        value = os.path.normcase(os.path.abspath(os.path.expanduser(value)))
    elif kind != "text":
        raise KeyFormatError(f"Unknown key part kind {kind!r}.")
    return _encode(value.casefold())


def type_name(value: object) -> str:
    if not isinstance(value, str) or not TYPE_NAME.match(value.casefold()):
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
    """Case-fold an identity and normalise its percent-escapes."""
    kind, parts = parse(identity)
    return kind + ":" + "/".join(_encode(_decode(part).casefold()) for part in parts)


def check_paths(identity: str, type_def: Mapping) -> None:
    """Refuse a hand-written key whose folder part is not the spelling ``render`` gives.

    Two spellings of one folder would otherwise be two keys, and both could be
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


def root(kind: str) -> str:
    return type_name(kind) + ":"


def render(type_def: Mapping, parts: Mapping[str, object] | Sequence[object] = ()) -> str:
    """Build an identity from a registry type definition and part values.

    ``parts`` may be a mapping by part name or a sequence in declared order. It may
    supply a leading prefix of the declared parts (a coarser key), but never a later
    part without an earlier one.
    """
    declared = list(type_def.get("parts") or [])
    kind = type_name(type_def.get("type"))
    if isinstance(parts, Mapping):
        unknown = set(parts) - {item["name"] for item in declared}
        if unknown:
            raise KeyFormatError(f"Unknown parts for type {kind}: {', '.join(sorted(unknown))}.")
        values = [parts.get(item["name"]) for item in declared]
    else:
        values = list(parts)
        if len(values) > len(declared):
            raise KeyFormatError(f"Type {kind} has only {len(declared)} parts.")
        values += [None] * (len(declared) - len(values))
    encoded: list[str] = []
    missing = False
    for spec, value in zip(declared, values):
        if value is None:
            missing = True
            continue
        if missing:
            raise KeyFormatError(f"Type {kind} part {spec['name']!r} given without the parts before it.")
        encoded.append(part_value(value, spec.get("kind", "text")))
    return kind + ":" + "/".join(encoded)


def with_subkey(identity: str, *parts: object) -> str:
    """Append further parts (a sub-resource such as ``images``) to an identity."""
    base = canonical(identity)
    extra = [part_value(part) for part in parts]
    if not extra:
        return base
    return base + ("/" if not base.endswith(":") else "") + "/".join(extra)


def overlaps(first: str, second: str) -> bool:
    """True when one key is the other or contains it (the root contains every key)."""
    type_a, parts_a = parse(canonical(first))
    type_b, parts_b = parse(canonical(second))
    if type_a != type_b:
        return False
    shared = min(len(parts_a), len(parts_b))
    return parts_a[:shared] == parts_b[:shared]


def covers(held: str, wanted: str) -> bool:
    """True when a claim on ``held`` includes ``wanted``."""
    type_h, parts_h = parse(canonical(held))
    type_w, parts_w = parse(canonical(wanted))
    return type_h == type_w and len(parts_h) <= len(parts_w) and parts_w[:len(parts_h)] == parts_h


def expand_contains(identities: Iterable[str], contains: Mapping[str, Iterable[str]]) -> list[str]:
    """Add every key reachable through registry ``contains`` links, transitively."""
    links = {canonical(key): [canonical(child) for child in children] for key, children in contains.items()}
    seen: list[str] = []
    pending = [canonical(identity) for identity in identities]
    while pending:
        identity = pending.pop(0)
        if identity in seen:
            continue
        seen.append(identity)
        # A claim on a key also claims everything below it, so links of covered keys apply too.
        for linked, children in links.items():
            if covers(identity, linked):
                pending.extend(children)
    return seen
