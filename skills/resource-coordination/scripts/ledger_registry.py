"""The optional host file: what a person fixes for this machine.

It holds the ledger root, the guard owner, how to recognise client processes, shadow mode and
capped or locked pools. Resource types and their guard words are registered in the ledger.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path.home() / ".config" / "agents-local" / "resource-coordination" / "registry.json"
DEFAULT_ROOT = "~/.resource-ledger"
KNOWN = {"root", "log", "guard", "clients", "shadow", "pools"}


class RegistryError(ValueError):
    pass


def registry_path() -> Path:
    override = os.environ.get("RESOURCE_COORDINATION_REGISTRY")
    return Path(override).expanduser() if override else DEFAULT_PATH


def load(path: Any = None) -> dict[str, Any]:
    """The host file's settings; the defaults when there is none. ``shadow`` is present only
    when the file sets it, and ``warnings`` says what was ignored."""
    path = Path(path).expanduser() if path else registry_path()
    host = {"root": os.path.expanduser(DEFAULT_ROOT), "log": None, "guard": None, "clients": [], "pools": {},
            "warnings": []}
    if not path.is_file():
        return host
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        _need(isinstance(data, dict), "expected an object")
        for key in ("root", "log", "guard"):
            if data.get(key) is not None:
                _need(isinstance(data[key], str) and data[key], f"{key} must be a non-empty string")
                host[key] = data[key]
        host["root"] = os.path.expanduser(host["root"])
        host["clients"] = [_client(item) for item in _list(data, "clients")]
        for item in _list(data, "pools"):
            name, pool = _pool(item)
            _need(name not in host["pools"], f"pool {name} is listed twice")
            host["pools"][name] = pool
        if "shadow" in data:
            host["shadow"] = _shadow(data["shadow"])
    except (OSError, ValueError, re.error) as error:
        raise RegistryError(f"{path}: {error}") from error
    ignored = sorted(set(data) - KNOWN - {"version"})
    if ignored:
        host["warnings"].append(f"{path}: ignored {', '.join(ignored)}. Resource types and guard words are now "
                                "registered in the ledger.")
    return host


def _need(condition: Any, problem: str) -> None:
    if not condition:
        raise RegistryError(problem)


def _list(data: dict, key: str) -> list:
    value = data.get(key)
    _need(value is None or isinstance(value, list), f"{key} must be a list")
    return value or []


def _client(item: Any) -> dict[str, Any]:
    _need(isinstance(item, dict) and isinstance(item.get("exe"), str) and item["exe"]
          and not set(item) - {"exe", "cmdline"}, f"a client is an exe and an optional cmdline: {item!r}")
    cmdline = item.get("cmdline")
    if cmdline is not None:
        _need(isinstance(cmdline, str), f"client {item['exe']}: cmdline must be a pattern string")
        re.compile(cmdline)
    return {"exe": item["exe"].casefold(), "cmdline": cmdline}


def _pool(item: Any) -> tuple[str, dict[str, Any]]:
    _need(isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]
          and not set(item) - {"name", "kind", "size", "max", "locked"},
          f"a pool is a name with optional kind, size, max and locked: {item!r}")
    name = item["name"].casefold()
    pool = {"kind": item.get("kind", "instance"), "size": item.get("size"), "max": item.get("max"),
            "locked": item.get("locked", False)}
    _need(pool["kind"] in ("instance", "slot"), f"pool {name}: kind must be instance or slot")
    for key in ("size", "max"):
        _need(pool[key] is None or type(pool[key]) is int and pool[key] > 0, f"pool {name}: {key} must be 1 or more")
    _need(pool["max"] is None or pool["size"] is None or pool["max"] >= pool["size"],
          f"pool {name}: max must be at least size")
    _need(isinstance(pool["locked"], bool), f"pool {name}: locked must be true or false")
    return name, pool


def _shadow(value: Any) -> bool | dict:
    """true, false, or an object that may name a reference guard to compare with."""
    _need(isinstance(value, (bool, dict)), "shadow must be true, false or an object")
    compare = value.get("compare") if isinstance(value, dict) else None
    _need(compare is None or isinstance(compare, list) and compare and all(isinstance(c, str) for c in compare),
          "shadow.compare must be a command: a list of strings")
    return value
