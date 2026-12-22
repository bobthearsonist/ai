"""Host registry loading, fragment merging and validation (registry versions 1 and 2).

The registry is data: resource rules for the guard, plus (version 2) resource types,
pools, client descriptors and the ledger root. ``load()`` returns one normalised
dict that both the engine and the guard consume, so neither re-reads the files.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import ledger_keys

DEFAULT_PATH = Path.home() / ".config" / "agents-local" / "resource-coordination" / "registry.json"
DEFAULT_ROOT = "~/.resource-ledger"
SUPPORTED_VERSIONS = (1, 2)
RULE_MODES = ("claim", "use", "ask", "deny")
POLICIES = ("allow", "ask", "deny")
FRAGMENT_MAX_BYTES = 256 * 1024
FLAGS = re.IGNORECASE | re.DOTALL

TOP_KEYS_V1 = {"version", "root", "log", "ignore", "include", "shadow", "resources"}
TOP_KEYS_V2 = TOP_KEYS_V1 | {"guard", "interactive", "clients", "listingTtlSeconds", "pools", "types"}
FRAGMENT_KEYS_V1 = {"version", "resources", "ignore"}
FRAGMENT_KEYS_V2 = FRAGMENT_KEYS_V1 | {"types", "pools"}
RESOURCE_KEYS = {"key", "contains", "ambient", "why", "message", "rules"}
RULE_KEYS = {"id", "tool", "command", "all", "none", "scope", "mode", "strict", "message", "reason", "unreadable",
             "requires_ledger", "instance"}
INSTANCE_KEYS = {"type", "flags", "capture", "capture_all", "args_after", "cwd", "default", "map", "strip",
                 "fixed", "subkey", "opaque", "otherwise", "started", "value_flags", "attached_values"}
TURN_KEYS = ("target", "registered")
TURN_MODES = ("holder", "route")
MIGRATION = ("Turn rules (holder, route, target, registered, mode: turn) are not supported by schema 3: "
             "use mode claim or use with an `instance` condition, or deny or ask, and see "
             "references/registry.md")
POOL_KEYS = {"name", "kind", "size", "max", "locked"}
TYPE_KEYS = {"type", "owner", "parts", "pool", "listing"}
PART_KEYS = {"name", "about", "kind"}
LISTING_KEYS = {"command", "format", "parts", "running", "timeoutSeconds"}
LISTING_FORMATS = ("json-array", "json-lines", "lines")
CLIENT_KEYS = {"exe", "cmdline"}

# Inputs that make an exponentially backtracking pattern stall; a pattern that takes longer
# than PROBE_BUDGET on any of them is rejected. Safe patterns finish in microseconds.
PROBES = ("a " * 26 + "!", "ab" * 40 + "!", " -a" * 26 + " !", "-" * 60 + "!", "x" * 4000)
PROBE_BUDGET = 0.25
PROBE_CHILD_TIMEOUT = 3


class RegistryError(ValueError):
    pass


class MatchTimeout(Exception):
    pass


def registry_path() -> Path:
    override = os.environ.get("RESOURCE_COORDINATION_REGISTRY")
    return Path(override).expanduser() if override else DEFAULT_PATH


# Pattern safety --------------------------------------------------------------

_PROBE_CHILD = (
    "import json, re, sys, time\n"
    "probes, patterns = json.load(sys.stdin)\n"
    "print('ready', flush=True)\n"
    "for pattern in patterns:\n"
    "    compiled = re.compile(pattern, re.IGNORECASE | re.DOTALL)\n"
    "    top = 0.0\n"
    "    for probe in probes:\n"
    "        began = time.perf_counter()\n"
    "        compiled.search(probe)\n"
    "        top = max(top, time.perf_counter() - began)\n"
    "    print(top, flush=True)\n"
)


def _probe_cache() -> Path:
    override = os.environ.get("RESOURCE_GUARD_CACHE")
    return Path(override) if override else Path(tempfile.gettempdir()) / "resource-guard-probe"


def _in_child(patterns: list[str]) -> tuple[list[float], bool]:
    """Return (worst probe time of each pattern measured, whether the next one hung).

    A regex search never yields the interpreter, so on platforms without interval timers
    the only way to bound a pathological pattern is to run it somewhere killable. A child
    that never reports ready says nothing about any pattern.
    """
    hung = False
    try:
        done = subprocess.run([sys.executable, "-I", "-c", _PROBE_CHILD], input=json.dumps([list(PROBES), patterns]),
                              capture_output=True, text=True, timeout=PROBE_CHILD_TIMEOUT)
        output = done.stdout
    except subprocess.TimeoutExpired as expired:
        output, hung = expired.stdout or "", True
    except OSError:
        return [], False
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    lines = output.split()
    if lines[:1] != ["ready"]:
        return [], False
    try:
        return [float(line) for line in lines[1:]], hung
    except ValueError:
        return [], False


def _probe_with_timer(pattern: str) -> bool:
    try:
        compiled = re.compile(pattern, FLAGS)
        previous = signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(MatchTimeout()))
    except (re.error, ValueError):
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


def backtracking(patterns) -> set[str]:
    """The patterns that backtrack exponentially on worst-case probes."""
    unique = list(dict.fromkeys(p for p in patterns if isinstance(p, str)))
    valid = []
    for pattern in unique:
        try:
            re.compile(pattern)
            valid.append(pattern)
        except re.error:
            pass
    if hasattr(signal, "setitimer"):
        try:
            return {p for p in valid if _probe_with_timer(p)}
        except ValueError:  # not the main thread
            pass
    cache = _probe_cache()
    digest = {p: hashlib.sha256(p.encode("utf-8", "replace")).hexdigest()[:32] for p in valid}
    pending = []
    for pattern in valid:
        try:
            if (cache / digest[pattern]).read_text() == "ok":
                continue
        except OSError:
            pass
        pending.append(pattern)
    bad = set()
    # Only passing verdicts are kept: a timeout or a slow run may be the machine, not the pattern.
    while pending:
        worst, hung = _in_child(pending)
        for pattern, top in zip(pending, worst):
            if top > PROBE_BUDGET:
                bad.add(pattern)
                continue
            try:
                cache.mkdir(parents=True, exist_ok=True)
                (cache / digest[pattern]).write_text("ok")
            except OSError:
                pass
        done = len(worst)
        if hung and not done:
            bad.add(pending[0])  # it had the whole time limit to itself
            done = 1
        if not done:
            break  # the probe cannot run here, which says nothing about the patterns
        pending = pending[done:]
    return bad


# Validation ------------------------------------------------------------------

class _Check:
    """Collects errors and every pattern that needs the backtracking probe."""

    def __init__(self):
        self.errors: list[str] = []
        self.patterns: list[str] = []

    def error(self, text: str) -> None:
        self.errors.append(text)

    def patterns_in(self, value, where: str) -> list[str]:
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
            self.error(f"{where}: expected a list of pattern strings")
            return []
        for pattern in value:
            try:
                re.compile(pattern)
            except re.error as error:
                self.error(f"{where} pattern {pattern!r}: {error}")
                continue
            self.patterns.append(pattern)
        return value

    def unknown(self, data: dict, allowed, where: str) -> None:
        for key in sorted(set(data) - set(allowed)):
            self.error(f"{where}: unknown key {key!r}")

    def finish(self) -> list[str]:
        bad = backtracking(self.patterns)
        if bad:
            self.errors.extend(f"pattern {p!r}: backtracks exponentially on long input" for p in sorted(bad))
        return self.errors


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _pools(raw, check: _Check, source: str) -> dict:
    pools: dict = {}
    if raw is None:
        return pools
    if not isinstance(raw, list):
        check.error("pools: expected a list")
        return pools
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
            check.error(f"pool without a name: {item!r}")
            continue
        name = item["name"]
        check.unknown(item, POOL_KEYS, f"pool {name}")
        if name in pools:
            check.error(f"pool {name}: duplicate name")
        kind = item.get("kind", "instance")
        size, maximum, locked = item.get("size", 1), item.get("max"), item.get("locked", False)
        if kind not in ("instance", "slot"):
            check.error(f"pool {name}: kind must be instance or slot")
        if not _is_int(size) or size < 1:
            check.error(f"pool {name}: size must be a positive integer")
        if maximum is not None and (not _is_int(maximum) or not _is_int(size) or maximum < size):
            check.error(f"pool {name}: max must be an integer of at least size")
        if not isinstance(locked, bool):
            check.error(f"pool {name}: locked must be true or false")
        pools[name] = {"kind": kind, "size": size, "max": maximum, "locked": locked, "source": source}
    return pools


def _listing(raw, parts: list[dict], where: str, check: _Check) -> dict | None:
    if not isinstance(raw, dict):
        check.error(f"{where}: listing must be an object")
        return None
    check.unknown(raw, LISTING_KEYS, f"{where} listing")
    command = raw.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(c, str) and c for c in command):
        check.error(f"{where}: listing command must be a non-empty list of strings")
    form = raw.get("format")
    if form not in LISTING_FORMATS:
        check.error(f"{where}: listing format must be one of {', '.join(LISTING_FORMATS)}")
    names = [p["name"] for p in parts]
    mapping = raw.get("parts")
    if form == "lines":
        if len(names) != 1:
            check.error(f"{where}: a lines listing needs a type with exactly one part")
        if mapping is not None and (not isinstance(mapping, dict) or set(mapping) - set(names)):
            check.error(f"{where}: listing parts must name declared parts")
    elif form in ("json-array", "json-lines"):
        if not isinstance(mapping, dict) or not mapping:
            check.error(f"{where}: listing parts must map each part to an output field")
        else:
            undeclared = sorted(set(mapping) - set(names))
            missing = sorted(set(names) - set(mapping))
            if undeclared:
                check.error(f"{where}: listing maps undeclared part(s) {', '.join(undeclared)}")
            if missing:
                check.error(f"{where}: listing does not map part(s) {', '.join(missing)}")
            if not all(isinstance(v, str) and v for v in mapping.values()):
                check.error(f"{where}: listing part fields must be non-empty strings")
    running = raw.get("running")
    if running is not None and not isinstance(running, str):
        check.error(f"{where}: listing running must name a field")
    timeout = raw.get("timeoutSeconds", 20)
    if not _is_int(timeout) or not 1 <= timeout <= 60:
        check.error(f"{where}: listing timeoutSeconds must be 1 to 60")
    return {"command": command, "format": form, "parts": dict(mapping) if isinstance(mapping, dict) else None,
            "running": running, "timeoutSeconds": timeout}


def _types(raw, check: _Check, source: str) -> dict:
    types: dict = {}
    if raw is None:
        return types
    if not isinstance(raw, list):
        check.error("types: expected a list")
        return types
    for item in raw:
        name = item.get("type") if isinstance(item, dict) else None
        try:
            name = ledger_keys.type_name(name)
        except ledger_keys.KeyFormatError as error:
            check.error(f"type {name!r}: {error}")
            continue
        where = f"type {name}"
        check.unknown(item, TYPE_KEYS, where)
        if name in types:
            check.error(f"{where}: duplicate type")
        parts, seen = [], set()
        raw_parts = item.get("parts")
        if not isinstance(raw_parts, list) or not raw_parts:
            check.error(f"{where}: parts must be a non-empty list")
            raw_parts = []
        for part in raw_parts:
            if not isinstance(part, dict) or not isinstance(part.get("name"), str) or not part["name"]:
                check.error(f"{where}: a part needs a name")
                continue
            check.unknown(part, PART_KEYS, f"{where} part {part['name']}")
            if part["name"] in seen:
                check.error(f"{where}: duplicate part name {part['name']!r}")
            seen.add(part["name"])
            kind = part.get("kind", "text")
            if kind not in ("text", "path"):
                check.error(f"{where}: part {part['name']!r} kind must be text or path")
            parts.append({"name": part["name"], "kind": kind,
                          **({"about": part["about"]} if isinstance(part.get("about"), str) else {})})
        pool = item.get("pool")
        if pool is not None and not isinstance(pool, str):
            check.error(f"{where}: pool must be a pool name")
        owner = item.get("owner")
        if owner is not None and not isinstance(owner, str):
            check.error(f"{where}: owner must be a string")
        listing = _listing(item["listing"], parts, where, check) if item.get("listing") is not None else None
        types[name] = {"type": name, "owner": owner, "parts": parts, "pool": pool, "listing": listing,
                       "source": source}
    return types


def _check_pool_refs(types: dict, pools: dict, check: _Check) -> None:
    for name, definition in types.items():
        if definition["pool"] is not None and definition["pool"] not in pools:
            check.error(f"type {name}: unknown pool {definition['pool']!r}")


def _clients(raw, check: _Check) -> list[dict]:
    clients: list[dict] = []
    if raw is None:
        return clients
    if not isinstance(raw, list):
        check.error("clients: expected a list")
        return clients
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("exe"), str) or not item["exe"]:
            check.error(f"client without an exe: {item!r}")
            continue
        check.unknown(item, CLIENT_KEYS, f"client {item['exe']}")
        cmdline = item.get("cmdline")
        if cmdline is not None:
            check.patterns_in(cmdline, f"client {item['exe']} cmdline")
        clients.append({"exe": item["exe"].casefold(), "cmdline": cmdline})
    return clients


def _str_map(value, where: str, check: _Check, parts: set, nested: bool = False) -> None:
    if not isinstance(value, dict):
        check.error(f"{where}: expected an object keyed by part name")
        return
    for part, inner in value.items():
        if part not in parts:
            check.error(f"{where}: undeclared part {part!r}")
        if nested:
            if not isinstance(inner, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                      for k, v in inner.items()):
                check.error(f"{where}: {part!r} must map strings to strings")
        elif not isinstance(inner, str):
            check.error(f"{where}: {part!r} must be a string")


def _instance(rid: str, raw, mode: str, types: dict, check: _Check) -> None:
    where = f"{rid}: instance"
    if not isinstance(raw, dict):
        check.error(f"{where}: expected an object")
        return
    check.unknown(raw, INSTANCE_KEYS, where)
    if mode not in ("claim", "use"):
        check.error(f"{where}: needs mode claim or use")
    definition = types.get(raw.get("type")) if isinstance(raw.get("type"), str) else None
    if definition is None:
        check.error(f"{where}: unknown type {raw.get('type')!r}")
        return
    parts = {p["name"] for p in definition["parts"]}
    flags = raw.get("flags")
    if flags is not None:
        if not isinstance(flags, dict):
            check.error(f"{where}: flags must map part names to flag lists")
        else:
            for part, names in flags.items():
                if part not in parts:
                    check.error(f"{where}: flags name undeclared part {part!r}")
                if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
                    check.error(f"{where}: flags for {part!r} must be a non-empty list of strings")
    value_flags = raw.get("value_flags")
    if value_flags is not None and not (isinstance(value_flags, list)
                                        and all(isinstance(n, str) and n.startswith("-") for n in value_flags)):
        check.error(f"{where}: value_flags must be a list of flags")
    if raw.get("attached_values") is not None and not isinstance(raw["attached_values"], bool):
        check.error(f"{where}: attached_values must be true or false")
    for field in ("capture", "args_after", "cwd"):
        if raw.get(field) is not None:
            check.patterns_in(raw[field], f"{where}.{field}")
    if raw.get("opaque") is not None:
        check.patterns_in(raw["opaque"], f"{where}.opaque")
    if isinstance(raw.get("capture"), str):
        try:
            groups = set(re.compile(raw["capture"]).groupindex)
            if groups - parts:
                check.error(f"{where}: capture names undeclared part(s) {', '.join(sorted(groups - parts))}")
            if not groups:
                check.error(f"{where}: capture needs named groups equal to part names")
        except re.error:
            pass
    if raw.get("capture_all") is not None and not isinstance(raw["capture_all"], bool):
        check.error(f"{where}: capture_all must be true or false")
    if raw.get("capture_all") and not raw.get("capture"):
        check.error(f"{where}: capture_all needs capture")
    if isinstance(raw.get("cwd"), str):
        try:
            if set(re.compile(raw["cwd"]).groupindex) - parts:
                check.error(f"{where}: cwd names undeclared part(s)")
        except re.error:
            pass
    for field in ("default", "strip", "fixed"):
        if raw.get(field) is not None:
            _str_map(raw[field], f"{where}.{field}", check, parts)
    if raw.get("map") is not None:
        _str_map(raw["map"], f"{where}.map", check, parts, nested=True)
    subkey = raw.get("subkey")
    if subkey is not None and not (isinstance(subkey, str) and subkey or isinstance(subkey, list)
                                   and subkey and all(isinstance(s, str) and s for s in subkey)):
        check.error(f"{where}: subkey must be a string or a list of strings")
    if raw.get("otherwise", "ask") not in POLICIES:
        check.error(f"{where}: otherwise must be one of {', '.join(POLICIES)}")
    if raw.get("started") is not None and not isinstance(raw["started"], bool):
        check.error(f"{where}: started must be true or false")
    sources = ("flags", "capture", "args_after", "cwd", "default", "fixed", "opaque")
    if not any(raw.get(s) for s in sources):
        check.error(f"{where}: needs at least one name source (flags, capture, args_after, cwd, default, fixed)")


def _resources(raw, version: int, types: dict, check: _Check) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        check.error("resources: expected a list")
        return []
    out, keys, ids = [], set(), set()
    for resource in raw:
        if not isinstance(resource, dict):
            check.error(f"resource is not an object: {resource!r}")
            continue
        key = resource.get("key")
        if not key or not isinstance(key, str):
            check.error(f"resource without a key: {resource}")
            continue
        if "mode" in resource or "target" in resource:
            check.error(f"{key}: {MIGRATION}")
        check.unknown({k: v for k, v in resource.items() if k not in ("mode", "target")}, RESOURCE_KEYS, key)
        try:
            canonical = ledger_keys.canonical(key)
        except ledger_keys.KeyFormatError as error:
            check.error(f"{key}: {error}")
            continue
        if canonical in keys:
            check.error(f"{key}: duplicate key")
        keys.add(canonical)
        if not isinstance(resource.get("rules", []), list) or not isinstance(resource.get("contains", []), list):
            check.error(f"{key}: rules and contains must be lists")
            continue
        if not all(isinstance(c, str) for c in resource.get("contains", [])):
            check.error(f"{key}: contains must be a list of keys")
            continue
        for rule in resource.get("rules", []):
            _rule(key, rule, version, types, ids, check)
        out.append(resource)
    return out


def _rule(key: str, rule, version: int, types: dict, ids: set, check: _Check) -> None:
    if not isinstance(rule, dict):
        check.error(f"{key}: rule is not an object")
        return
    rid = rule.get("id")
    if not rid or not isinstance(rid, str):
        check.error(f"{key}: rule without an id")
        return
    if rid in ids:
        check.error(f"{rid}: duplicate rule id")
    ids.add(rid)
    mode = rule.get("mode", "claim")
    if mode in TURN_MODES or any(k in rule for k in TURN_KEYS):
        check.error(f"{rid}: {MIGRATION}")
    else:
        check.unknown(rule, RULE_KEYS, rid)
        if mode not in RULE_MODES:
            check.error(f"{rid}: unknown mode {mode!r}")
    if rule.get("unreadable", "allow") not in POLICIES:
        check.error(f"{rid}: unreadable must be one of {', '.join(POLICIES)}")
    if "instance" in rule:
        if version < 2:
            check.error(f"{rid}: instance needs registry version 2")
        else:
            _instance(rid, rule["instance"], mode, types, check)
    if "tool" in rule:
        if not isinstance(rule["tool"], str):
            check.error(f"{rid}: tool must be a pattern string")
        else:
            check.patterns_in(rule["tool"], f"{rid}: tool")
    if "command" in rule:
        check.patterns_in(rule["command"], f"{rid}: command")
    for field in ("all", "none"):
        if field in rule:
            if isinstance(rule[field], str):
                check.error(f"{rid}: {field} must be a list of patterns, not a string")
            else:
                check.patterns_in(rule[field], f"{rid}: {field}")


def _contains_check(resources: list[dict], check: _Check) -> None:
    known = set()
    for resource in resources:
        try:
            known.add(ledger_keys.canonical(resource["key"]))
        except ledger_keys.KeyFormatError:
            pass
    for resource in resources:
        for child in resource.get("contains", []):
            try:
                found = ledger_keys.canonical(child) in known
            except ledger_keys.KeyFormatError:
                found = False
            if not found:
                check.error(f"{resource.get('key')}: contains unknown key {child}")


def _version(data: dict, check: _Check, default: int = 1) -> int:
    version = data.get("version", default)
    if version not in SUPPORTED_VERSIONS or isinstance(version, bool):
        check.error(f"version {version} is not supported (this loader reads {', '.join(map(str, SUPPORTED_VERSIONS))})")
        return 1
    return version


# Loading ---------------------------------------------------------------------

def _normalise_host(data: dict, source: str) -> tuple[dict, list[str]]:
    check = _Check()
    if not isinstance(data, dict):
        return {}, ["expected an object"]
    version = _version(data, check)
    allowed = TOP_KEYS_V2 if version >= 2 else TOP_KEYS_V1
    for key in sorted(set(data) - allowed):
        hint = " (needs registry version 2)" if key in TOP_KEYS_V2 else ""
        check.error(f"unknown key {key!r}{hint}")
    ignore = data.get("ignore", [])
    ignore = check.patterns_in(ignore, "ignore")
    include = data.get("include", [])
    if not isinstance(include, list) or not all(isinstance(p, str) for p in include):
        check.error("include: expected a list of glob strings")
    pools = _pools(data.get("pools"), check, "host")
    types = _types(data.get("types"), check, "host")
    _check_pool_refs(types, pools, check)
    interactive = data.get("interactive", True)
    if not isinstance(interactive, bool):
        check.error("interactive must be true or false")
    guard = data.get("guard")
    if guard is not None and not (isinstance(guard, str) and guard):
        check.error("guard must be a plugin name")
    ttl = data.get("listingTtlSeconds", 60)
    if not _is_int(ttl) or ttl < 1:
        check.error("listingTtlSeconds must be a positive integer")
    clients = _clients(data.get("clients"), check)
    root = data.get("root", DEFAULT_ROOT)
    if not isinstance(root, str) or not root:
        check.error("root must be a path string")
        root = DEFAULT_ROOT
    resources = _resources(data.get("resources"), version, types, check)
    _contains_check(resources, check)
    registry = {
        "root": os.path.expanduser(root), "guard": guard, "interactive": interactive, "clients": clients,
        "listingTtlSeconds": ttl, "pools": pools, "types": types,
        "resources": json.loads(json.dumps(resources)), "ignore": list(ignore), "errors": [],
        # Guard-only settings, carried so the guard needs no second read of the file.
        "version": version, "log": data.get("log"),
        "include": list(include) if isinstance(include, list) else [],
    }
    if "shadow" in data:  # the guard tells "absent" from "false"
        registry["shadow"] = data["shadow"]
    return registry, check.finish()


def empty() -> dict:
    return {"root": os.path.expanduser(DEFAULT_ROOT), "guard": None, "interactive": True, "clients": [],
            "listingTtlSeconds": 60, "pools": {}, "types": {}, "resources": [], "ignore": [], "errors": [],
            "version": 2, "log": None, "include": []}


def load(path=None) -> dict:
    """The normalised registry with fragments merged; ``errors`` lists what was skipped.

    A missing file is an empty registry. A host file that does not validate raises
    RegistryError; a broken fragment is skipped and reported, never fatal.
    """
    path = Path(path).expanduser() if path else registry_path()
    if not path.is_file():
        return empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise RegistryError(f"{path}: {error}") from error
    registry, errors = _normalise_host(data, "host")
    if errors:
        raise RegistryError(f"{path}: " + "; ".join(errors))
    for candidates in fragment_paths(path, registry):
        for fragment in candidates:
            problem = merge_fragment(registry, fragment)
            if not problem:
                break
            registry["errors"].append(f"{fragment}: {problem}")
    registry["errors"] = list(registry["errors"])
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
    """Merge one fragment into ``registry``; return why it was skipped. Never raises."""
    try:
        return _merge_fragment(registry, fragment)
    except Exception as error:
        return f"{type(error).__name__}: {error}"


def _same(first: dict, second: dict) -> bool:
    return {k: v for k, v in first.items() if k != "source"} == {k: v for k, v in second.items() if k != "source"}


def _merge_fragment(registry: dict, fragment: Path) -> str | None:
    data = read_fragment(fragment)
    check = _Check()
    version = _version(data, check, SUPPORTED_VERSIONS[-1])
    allowed = FRAGMENT_KEYS_V2 if version >= 2 else FRAGMENT_KEYS_V1
    for key in sorted(set(data) - allowed):
        check.error(f"unknown key {key!r}")
    local_ignore = check.patterns_in(data.get("ignore", []), "ignore")
    source = fragment.name
    pools = _pools(data.get("pools"), check, source)
    types = _types(data.get("types"), check, source)
    if check.errors:
        check.finish()
        return "; ".join(check.errors)
    notes: list[str] = []
    merged_pools = dict(registry["pools"])
    for name, pool in pools.items():
        existing = merged_pools.get(name)
        if existing is None:
            merged_pools[name] = pool
        elif existing["source"] != "host" and not _same(existing, pool):
            notes.append(f"{fragment}: pool {name} differs from the one in {existing['source']}; skipped")
    merged_types = dict(registry["types"])
    added_types = {}
    for name, definition in types.items():
        existing = merged_types.get(name)
        if existing is not None:
            if not _same(existing, definition):
                notes.append(f"{fragment}: type {name} differs from the one in {existing['source']}; skipped")
            continue
        if definition["pool"] is not None and definition["pool"] not in merged_pools:
            notes.append(f"{fragment}: type {name} has unknown pool {definition['pool']!r}; skipped")
            continue
        added_types[name] = definition
    merged_types.update(added_types)
    prefix = fragment.stem
    resources = _resources(data.get("resources"), version, merged_types, check)
    for resource in resources:
        for rule in resource.get("rules", []):
            rule["id"] = f"{prefix}/{rule['id']}"
            rule["none"] = list(rule.get("none", [])) + list(local_ignore)
    combined = registry["resources"] + resources
    keys = [ledger_keys.canonical(r["key"]) for r in combined]
    ids = [rule["id"] for r in combined for rule in r.get("rules", [])]
    if len(set(keys)) != len(keys) or len(set(ids)) != len(ids):
        check.error("duplicate resource key or rule id")
    _contains_check(combined, check)
    errors = check.finish()
    if errors:
        return "; ".join(errors)
    registry["pools"], registry["types"], registry["resources"] = merged_pools, merged_types, combined
    registry["errors"].extend(notes)
    return None


def natural_key(text: str) -> list:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


def include_matches(path: Path, pattern: str) -> list[str]:
    """Files an "include" glob names; a relative glob resolves against the registry's folder."""
    pattern = os.path.expanduser(pattern)
    if not os.path.isabs(pattern):
        pattern = str(path.parent / pattern)
    return glob.glob(pattern)


def unmatched_includes(path: Path, registry: dict) -> list[str]:
    return [p for p in registry.get("include", []) if not include_matches(path, p)]


def fragment_paths(path: Path, registry: dict) -> list[list[Path]]:
    """Registry fragments as groups of candidates: each *.json in registry.d beside the
    registry is its own group; each "include" glob is one group, newest match first, so a
    versioned plugin cache resolves to one copy and falls back when the newest is invalid.
    A relative glob resolves against the registry's folder, never the session's."""
    groups = [[p] for p in sorted((path.parent / "registry.d").glob("*.json"))]
    for pattern in registry.get("include", []):
        matches = sorted(include_matches(path, pattern), key=natural_key, reverse=True)
        if matches:
            groups.append([Path(m) for m in matches])
    return groups
