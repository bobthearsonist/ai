"""Type, pool, instance and run actions for the resource ledger engine."""

from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import sys
import tempfile
from typing import Any

import ledger_keys
import ledger_proc
import ledger_types
from resource_room import (
    NOTE_LIMIT, Blocked, Ledger, LockBusy, RoomError, _canonical_path, add_event, add_history, assert_generation,
    assert_no_state_overlap, convert_resources, epoch_of, fail, get_room, new_id, require_map, required, text,
)

OUTCOME_PREFIX = "RESOURCE_LEDGER_OUTCOME "
# Each attempt already waits for the lock; the script's work is done, so recording it is worth minutes.
RECORD_ATTEMPTS = 60
TAIL_CHARS = 4000
# Two reports this far apart must both miss an instance to clear it, and a `stopped` outweighs a report this long.
REPORT_GAP_SECONDS = 60
REMOVED_LIMIT = 200
REASON_LIMIT = 500


def _flag(request: dict[str, Any], name: str) -> bool:
    value = request.get(name, False)
    if not isinstance(value, bool):
        fail("Invalid", f"{name} must be a boolean.")
    return value


def _pool_name(value: Any) -> str:
    try:
        return ledger_types.pool_name(value)
    except ledger_types.DefinitionError as error:
        fail("Invalid", str(error))


def _announce(state: dict[str, Any], session: dict[str, Any], at: str, body: str, data: dict[str, Any],
              reason: str) -> None:
    """A host message every session sees, naming who changed something and why."""
    state["messages"].append({
        "id": new_id(), "roomId": None, "owner": session["id"], "created": at,
        "text": f"{body} by session {session['purpose']!r}" + (f": {reason}" if reason else ""),
        "data": {**data, "reason": reason}})


# ---------------------------------------------------------------------- types

def _live_keys(state: dict[str, Any], name: str) -> list[str]:
    """The type's keys in claims, queued requests, barriers and recorded instances."""
    holders = [*state["claims"], *state["requests"], *(room["barrier"] for room in state["rooms"] if room["barrier"])]
    keys = [item["identity"] for holder in holders for item in holder["resources"] if item["kind"] == "key"]
    keys += [item["pool"]["instance"] for item in state["requests"] if item["pool"]]
    keys += [item["key"] for item in state["instances"]]
    return [key for key in keys if key.startswith(name + ":")]


def _fits(key: str, kind: ledger_types.Type) -> bool:
    try:
        ledger_keys.check_parts(key, kind.data)
        return ledger_keys.settle(key, kind.data) == key
    except ledger_keys.KeyFormatError:
        return False


def _refuse_in_use(ledger: Ledger, state: dict[str, Any], name: str, kind: ledger_types.Type | None,
                   what: str) -> None:
    if _live_keys(state, name):
        fail("Conflict", f"Type {name!r} is in use (a claim, queued request, barrier or recorded instance has a key "
             f"of it), so {what}.", data={"type": ledger.type_entry(state, kind) if kind else None})


def _naming(kind: ledger_types.Type) -> list[tuple[str, str, dict[str, str]]]:
    """What decides the keys of a type."""
    return [(part["name"], part["kind"], ledger_keys.alias_map(part)) for part in kind.parts]


def _distinct(record: Any) -> dict[str, str]:
    value = record.get("distinctFrom") if isinstance(record, dict) else None
    return dict(value) if isinstance(value, dict) else {}


def register(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    try:
        new = ledger_types.Type(required(request, "definition"))
    except ledger_types.DefinitionError as error:
        fail("Invalid", str(error))
    given = require_map(request.get("distinctFrom", {}), "distinctFrom")
    create = _flag(request, "newPool")
    name = new.name
    with ledger.txn("register", owner) as state:
        session = ledger.session(state, owner)
        types, _ = ledger_types.load(state)
        if name in state["aliases"]:
            target = state["aliases"][name]
            fail("Registered", f"{name!r} is an alias of {target!r}; use that type.",
                 data={"type": ledger.type_entry(state, types[target]) if target in types else None})
        record, current = state["types"].get(name), types.get(name)
        distinct = {**_distinct(record), **given}
        lost_pool = create and new.pool is not None and new.pool not in ledger.pool_names(state)
        if current is not None and current.data == new.data and distinct == _distinct(record) and not lost_pool:
            return {"type": ledger.type_entry(state, current), "changed": False}
        generation = record.get("generation") if isinstance(record, dict) else None
        if "expectedGeneration" in request:
            if record is None:
                fail("Generation", f"Type {name!r} is not registered; register it without expectedGeneration.")
            assert_generation(generation, request["expectedGeneration"])
        elif current is not None and current.data != new.data:
            fail("Registered", f"Type {name!r} is already registered differently. Use it as it is, or change it with "
                 f"expectedGeneration {generation} and a reason.", data={"type": ledger.type_entry(state, current)})
        elif current is None and isinstance(generation, int):
            # It can be a newer version's definition, which must not be replaced unawares.
            fail("Registered", f"Type {name!r} is registered with a definition that this version cannot read. Update "
                 f"this session, or replace it with expectedGeneration {generation} and a reason.", data={"type": None})
        changes = isinstance(generation, int) if current is None else current.data != new.data
        reason = text(request, "reason") if changes or "reason" in request else ""
        for other, why in given.items():
            if (other == name or other not in types or not isinstance(why, str) or not why.strip()
                    or len(why) > REASON_LIMIT):
                fail("Invalid", "distinctFrom must map other registered type names to non-empty reasons of at most "
                     f"{REASON_LIMIT} characters.")
        create_pool = False
        if new.pool is not None:
            create_pool = create and new.pool not in ledger.pool_names(state)
            if not create_pool:
                ledger.require_pool(state, new.pool, "instance", owner, False)
        for other, kind in sorted(types.items()):
            if other == name or other in distinct or name in _distinct(state["types"][other]):
                continue
            pair = new.overlap(kind)
            if pair:
                fail("Overlap", f"{name!r} pattern {pair[0]!r} and type {other!r} pattern {pair[1]!r} can match one "
                     f'command. Use type {other!r}, or pass distinctFrom: {{"{other}": "<why they differ>"}}.',
                     data={"type": ledger.type_entry(state, kind)})
        if current is not None and (current.pool != new.pool or _naming(current) != _naming(new)):
            _refuse_in_use(ledger, state, name, current, "its parts and pool cannot change")
        if current is None:  # version 0.5.0 lets sessions use keys of a type before it is registered
            unfit = next((key for key in _live_keys(state, name) if not _fits(key, new)), None)
            if unfit:
                fail("Conflict", f"{unfit!r} is in use and does not fit these parts. Register the parts it has, or "
                     "wait until it is released (and `stopped`, if it is a recorded instance).", data={"type": None})
        at = ledger._now()
        if create_pool:
            ledger.require_pool(state, new.pool, "instance", owner, True)
        state["types"][name] = {"definition": new.data, "generation": generation + 1 if isinstance(generation, int)
                                else 1, "by": owner, "at": at, "reason": reason, "distinctFrom": distinct}
        _move_keys(state, name, name, new)
        for instance in state["instances"]:
            if instance["type"] == name:  # recorded before the type was registered here
                instance["pool"] = new.pool
        if record is not None:
            _announce(state, session, at, f"Type {name} changed", {"type": name}, reason)
        add_event(state, "register", owner, name, at)
        return {"type": ledger.type_entry(state, new), "changed": True}


def unregister(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    name = ledger_keys.type_name(text(request, "type"))
    reason = text(request, "reason")
    into = ledger_keys.type_name(text(request, "into")) if "into" in request else None
    with ledger.txn("unregister", owner) as state:
        session = ledger.session(state, owner)
        types, _ = ledger_types.load(state)
        aliases, at, dropped = state["aliases"], ledger._now(), []
        if name in aliases:
            if into:
                fail("Invalid", f"{name!r} is an alias; unregister it without into.")
            target = aliases.pop(name)
            _announce(state, session, at, f"Alias {name} of type {target} removed", {"type": name}, reason)
        elif name not in state["types"]:
            ledger.unregistered(types, name)
        else:
            _refuse_in_use(ledger, state, name, types.get(name), "it cannot be removed")
            if into:
                into = aliases.get(into, into)
                if into not in types:
                    ledger.unregistered(types, into)
                if into == name or name not in types or ([p["kind"] for p in types[name].parts]
                                                         != [p["kind"] for p in types[into].parts]):
                    fail("Invalid", f"into needs another type with the same part kinds as {name!r}.")
                split = ledger_keys.split_by(types[name].data, types[into].data)
                if split:
                    fail("Conflict", f"{', '.join(map(repr, split))} would no longer be another name of the same "
                         f"instance. Add these `aliases` of {name!r} to the parts of {into!r} first.",
                         data={"type": ledger.type_entry(state, types[into])})
                for old, target in list(aliases.items()):
                    if target == name:
                        aliases[old] = into
                aliases[name] = into
                _move_keys(state, name, into, types[into])
                kept = set(types[into].sources())
                dropped = [source for source in types[name].sources() if source not in kept]
            else:
                state["aliases"] = {old: target for old, target in aliases.items() if target != name}
            del state["types"][name]
            for other, record in state["types"].items():
                distinct = _distinct(record)
                if name in distinct:
                    why = distinct.pop(name)
                    if into and other != into:
                        distinct.setdefault(into, why)
                    record["distinctFrom"] = distinct
            _announce(state, session, at, f"Type {name} " + (f"merged into {into}" if into else "removed"),
                      {"type": name, "into": into, "dropped": dropped}, reason)
        add_event(state, "unregister", owner, name, at)
        return {"removed": name, "into": into, "dropped": dropped}


def _move_keys(state: dict[str, Any], old: str, new: str, kind: ledger_types.Type) -> None:
    """Keep notes and recent stops under the keys that type ``new`` uses, which its aliases can change."""
    notes, stops = state["notes"], state.get("removed", {})
    for key in [item for item in dict.fromkeys([*notes, *stops]) if item.startswith(old + ":")]:
        target = ledger_keys.settle(new + key[len(old):], kind.data)
        if target == key:
            continue
        if key in notes:
            merged = sorted(notes.get(target, []) + notes.pop(key), key=lambda item: item["at"])
            notes[target] = merged[-NOTE_LIMIT:]
        if key in stops:
            stops[target] = max(stops.pop(key), stops.get(target, 0))


# ---------------------------------------------------------------------- instances and pools

def _instance_key(ledger: Ledger, state: dict[str, Any], identity: Any) -> tuple[str, ledger_types.Type]:
    """The key of one instance, which needs every part of its type."""
    types = ledger_types.load(state)[0]
    key = ledger.resolve_key(state, identity, types)
    kind, parts = ledger_keys.parse(key)
    if len(parts) != len(types[kind].parts):
        fail("Invalid", f"An instance of {kind} needs all {len(types[kind].parts)} parts, not a coarser key.")
    return key, types[kind]


def _owns_exclusive(ledger: Ledger, state: dict[str, Any], owner: str, key: str) -> bool:
    probe = {"kind": "key", "identity": key, "mode": "exclusive"}
    return any(claim["owner"] == owner and claim["state"] == "held" and claim["suspendedBy"] is None
               and ledger.covers(claim["resources"], probe) for claim in state["claims"])


def start(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    room_id = text(request, "roomId")
    identity = text(request, "instance")
    template = {"roomId": room_id, "resources": [], "pool": None}

    def attempt(state: dict[str, Any], queued: dict[str, Any] | None) -> Any:
        get_room(state, room_id, owner)
        key, kind = _instance_key(ledger, state, identity)
        pool_name = kind.pool
        template["pool"] = {"name": pool_name, "instance": key}
        if not _owns_exclusive(ledger, state, owner, key):
            fail("Owner", f"start needs your own exclusive held claim covering {key}.")
        at = ledger._now()
        existing = next((item for item in state["instances"] if item["key"] == key), None)
        if existing is not None:
            existing.update(startedAt=at, absentSince=None)
            converted = existing["source"] == "unmanaged"
            if converted:
                existing.update(source="managed", startedBy=owner)
            return {"instance": existing, "converted": converted}
        if pool_name:
            info = ledger.pool_info(state, pool_name)
            if info["free"] < 1:
                idle = [item["key"] for item in state["instances"]
                        if item["pool"] == pool_name and not ledger.claims_covering_key(state, item["key"])]
                if idle:
                    fail("Capacity", f"Pool {pool_name} is full and {', '.join(idle)} runs without a claim; stop one "
                         "of them or raise the pool size.", data={"idle": idle, "pool": info})
                # Nobody is left to release a dead session's claim, so waiting on it cannot succeed.
                orphans = [claim for item in state["instances"] if item["pool"] == pool_name
                           for claim in ledger.claims_covering_key(state, item["key"])
                           if ledger.abandoned(state, claim) and not claim["busy"]]
                if orphans:
                    fail("Orphaned", f"Pool {pool_name} is full and abandoned claim {orphans[0]['id']} holds one of "
                         "its instances; adopt it, stop the instance and record it with stopped.",
                         data={"claimId": orphans[0]["id"], "busy": False, "pool": info})
                return Blocked("Busy", f"Pool {pool_name} is full ({info['used']}/{info['size']}).")
            if any(item["pool"] and item["pool"]["name"] == pool_name
                   for item in ledger.earlier_requests(state, owner, queued)):
                return Blocked("Busy", f"An earlier request is queued for pool {pool_name}.")
        instance = {"key": key, "type": kind.name, "pool": pool_name, "state": "running", "source": "managed",
                    "startedBy": owner, "startedAt": at, "absentSince": None}
        state["instances"].append(instance)
        add_history(state, at, "instance-started", key=key, by=owner)
        return {"instance": instance, "converted": False}

    return ledger.acquire("start", owner, request.get("wait"), attempt, template)


def stopped(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    identity = text(request, "instance")
    with ledger.txn("stopped", owner) as state:
        ledger.session(state, owner)
        # A recorded instance can always be stopped, also one whose type nobody has registered here.
        canonical = ledger_keys.canonical(identity)
        key = next((item["key"] for item in state["instances"] if item["key"] in (identity, canonical)), None) \
            or ledger.resolve_key(state, identity)
        covering = ledger.claims_covering_key(state, key)
        if any(claim["owner"] != owner for claim in covering) or not _owns_exclusive(ledger, state, owner, key):
            fail("Owner", f"stopped needs your exclusive, unsuspended claim on {key} and no other session's claim "
                 "covering it.")
        at = ledger._now()
        recorded = next((item for item in state["instances"] if item["key"] == key), None)
        if recorded is not None:
            state["instances"].remove(recorded)
            removed = state.setdefault("removed", {})
            removed.pop(key, None)
            removed[key] = ledger.clock()
            for old in list(removed)[:-REMOVED_LIMIT]:
                del removed[old]
            add_history(state, at, "instance-stopped", key=key, by=owner)
        add_event(state, "stopped", owner, key, at)
        return {"instance": key, "wasRecorded": recorded is not None}


def note(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    identity = text(request, "key")
    body = text(request, "text")
    with ledger.txn("note", owner) as state:
        ledger.session(state, owner)
        key = ledger.resolve_key(state, identity)
        entries = state["notes"].setdefault(key, [])
        entries.append({"by": owner, "at": ledger._now(), "text": body})
        del entries[:-NOTE_LIMIT]
        return {"key": key, "notes": entries}


def set_policy(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    name = _pool_name(text(request, "pool"))
    size = required(request, "size")
    reason = text(request, "reason")
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        fail("Invalid", "size must be an integer of at least 1.")
    with ledger.txn("set-policy", owner) as state:
        session = ledger.session(state, owner)
        before = ledger.pool_info(state, name)
        if before["locked"]:
            fail("Locked", f"Pool {name} is locked in the host registry; agents cannot change it.")
        if before["max"] is not None and size > before["max"]:
            fail("Locked", f"Pool {name} is capped at {before['max']} by the host registry.")
        at = ledger._now()
        previous = state["pools"].get(name)
        state["pools"][name] = {"kind": before["kind"], "size": size, "by": owner, "reason": reason,
                                "generation": (previous["generation"] + 1) if previous else 1, "at": at}
        _announce(state, session, at, f"Pool {name} resized from {before['size']} to {size}",
                  {"pool": name, "from": before["size"], "to": size}, reason)
        add_event(state, "set-policy", owner, name, at)
        return ledger.pool_info(state, name)


def report(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    name = ledger_keys.type_name(text(request, "type"))
    listed = required(request, "running")
    if not isinstance(listed, list):
        fail("Invalid", "running must be an array of keys.")
    with ledger.txn("report", owner) as state:
        ledger.session(state, owner)
        types = ledger_types.load(state)[0]
        name = state["aliases"].get(name, name)
        if name not in types:
            ledger.unregistered(types, name)
        running = [_instance_key(ledger, state, identity)[0] for identity in listed]
        if any(not key.startswith(name + ":") for key in running):
            fail("Invalid", f"Every running key must be of type {name}.")
        now, at = ledger.clock(), ledger._now()
        live = {item["id"] for item in state["sessions"] if not item["left"]}
        unmanaged, absent, cleared = [], [], []
        for instance in [item for item in state["instances"] if item["type"] == name]:
            key = instance["key"]
            if key in running:
                instance["absentSince"] = None
            elif (instance["absentSince"] is not None
                    and now - epoch_of(instance["absentSince"]) >= REPORT_GAP_SECONDS
                    and now - epoch_of(instance["startedAt"]) >= REPORT_GAP_SECONDS
                    and not any(claim["owner"] in live for claim in ledger.claims_covering_key(state, key))):
                state["instances"].remove(instance)
                add_history(state, at, "instance-cleared", key=key)
                cleared.append(key)
            else:
                instance["absentSince"] = instance["absentSince"] or at
                absent.append(key)
        known = {item["key"]: item for item in state["instances"]}
        removed = state.get("removed", {})
        for key in dict.fromkeys(running):
            if key not in known:
                if key in removed and now - removed[key] < REPORT_GAP_SECONDS:
                    continue
                known[key] = {"key": key, "type": name, "pool": types[name].pool, "state": "running",
                              "source": "unmanaged", "startedBy": None, "startedAt": at, "absentSince": None}
                state["instances"].append(known[key])
                add_history(state, at, "instance-found", key=key)
            if known[key]["source"] == "unmanaged":
                unmanaged.append(key)
        add_event(state, "report", owner, name, at)
        return {"unmanaged": unmanaged, "absent": absent, "cleared": cleared}


def adopt(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    room_id = text(request, "roomId")
    if "claimId" in request:
        return _adopt_claim(ledger, room_id, text(request, "claimId"), owner)
    if "instance" in request:
        return _adopt_instance(ledger, request, room_id, owner)
    fail("Invalid", "adopt needs a claimId or an instance.")


def _adopt_claim(ledger: Ledger, room_id: str, claim_id: str, owner: str) -> Any:
    with ledger.txn("adopt", owner) as state:
        ledger.session(state, owner)
        room = get_room(state, room_id, owner)
        claim = next((item for item in state["claims"] if item["id"] == claim_id), None)
        if claim is None:
            fail("Invalid", "Unknown claim.")
        holder = next((item for item in state["sessions"] if item["id"] == claim["owner"]), None)
        if claim["state"] not in ("orphaned", "attention") or (holder is not None and not holder["left"]):
            fail("Conflict", "Only a claim whose owner is gone can be adopted; this one has a live holder.")
        dead = claim["owner"]
        taken = _with_overlapping(ledger, state, claim)
        # A claim left behind can still be running processes without being one that is adopted, such as a shared run.
        running = [item for item in state["claims"]
                   if item["owner"] == dead and (item["busy"] or ledger._runner_alive(item))]
        if any(item is busy or ledger.conflicts(item["resources"], busy["resources"])
               for item in taken for busy in running):
            fail("Busy", "Processes of the dead client still run; wait for them to finish before adopting.")
        _assert_no_live_holder(ledger, state, taken, (owner, dead))
        was = {"owner": dead, "state": claim["state"]}
        at = ledger._now()
        for item in taken:
            before = item["state"]
            # A repair that was still owed stays owed, with the note that says what it is.
            if before == "attention":
                item["owner"] = owner
            elif item.pop("needsRepair", False):
                item.update(owner=owner, roomId=room["id"], state="attention", busy=False, pool=None)
            else:
                item.update(owner=owner, roomId=room["id"], state="held", busy=False, runner=None, pool=None,
                            note=f"adopted from {dead} ({before})")
            add_history(state, at, "claim-adopted", claimId=item["id"], by=owner,
                        **{"from": {"owner": dead, "state": before}})
        ids = [item["id"] for item in taken]
        for item in state["rooms"]:
            if item["barrier"] is not None and item["barrier"]["claimId"] in ids:
                item["barrier"]["owner"] = owner
                item["owner"] = owner
                if owner not in item["members"]:
                    item["members"].append(owner)  # thaw is a member's action
        add_event(state, "adopt", owner, claim_id, at)
        return {"claimId": claim_id, "adopted": was, "also": ids[1:]}


def _with_overlapping(ledger: Ledger, state: dict[str, Any], claim: dict[str, Any]) -> list[dict[str, Any]]:
    """``claim`` and every abandoned claim of the same session that overlaps it, directly or through another.

    Adopting them one at a time would let two sessions each take an exclusive claim on one resource.
    """
    taken = [claim]
    rest = [item for item in state["claims"] if item is not claim and item["owner"] == claim["owner"]
            and item["state"] in ("orphaned", "attention")]
    for found in taken:
        overlapping = [item for item in rest if ledger.conflicts(found["resources"], item["resources"])]
        taken.extend(overlapping)
        rest = [item for item in rest if item not in overlapping]
    return taken


def _assert_no_live_holder(ledger: Ledger, state: dict[str, Any], taken: list[dict[str, Any]],
                           parties: tuple[str, str]) -> None:
    ids = {item["id"] for item in taken}
    gone = {item["id"] for item in state["sessions"] if item["left"]}
    for other in state["claims"]:
        if other["owner"] in parties or other["state"] not in ("held", "attention"):
            continue
        if other["state"] == "attention" and other["owner"] in gone:
            continue
        if other["suspendedBy"] is not None and other["suspendedBy"]["freezeClaimId"] in ids:
            continue
        if any(ledger.conflicts(item["resources"], other["resources"]) for item in taken):
            fail("Conflict", f"Claim {other['id']} of session {other['owner']} overlaps what you would adopt; "
                 "wait until it is released.")


def _adopt_instance(ledger: Ledger, request: dict[str, Any], room_id: str, owner: str) -> Any:
    identity = text(request, "instance")
    unmanaged = _flag(request, "unmanaged")
    with ledger.txn("adopt", owner) as state:
        ledger.session(state, owner)
        get_room(state, room_id, owner)
        key, _ = _instance_key(ledger, state, identity)
        live = {item["id"] for item in state["sessions"] if not item["left"]}
        if any(claim["owner"] in live for claim in ledger.claims_covering_key(state, key)):
            fail("Conflict", f"A live session holds a claim covering {key}.")
        instance = next((item for item in state["instances"] if item["key"] == key), None)
        if instance is None:
            fail("Invalid", f"{key} is not a recorded instance.")
        if instance["source"] == "unmanaged" and not unmanaged:
            fail("Invalid", f"{key} was not started through the ledger; pass unmanaged: true to take it over.")
        resources = [{"kind": "key", "identity": key, "mode": "exclusive"}]
        blockers = ledger.blockers(state, resources, owner=owner)
        if blockers:
            ledger.raise_blockers(state, blockers, "Adopting the instance")
        ledger.invalidate_readiness(state, resources)
        claim = ledger.new_claim(state, owner, room_id, "claim", resources, f"adopted {key}")
        instance.update(source="managed", startedBy=owner)
        add_event(state, "adopt", owner, key, ledger._now())
        return {"claimId": claim["id"], "instance": instance}


# ---------------------------------------------------------------------- run

def _tail(value: str) -> str:
    return value[-TAIL_CHARS:]


def _parse_outcome(stdout: str, returncode: int | None, timed_out: bool, timeout: int) -> tuple[str, str]:
    if timed_out:
        return "partial", f"The script timed out after {timeout}s and was killed."
    for line in reversed(stdout.splitlines()):
        if line.startswith(OUTCOME_PREFIX):
            try:
                body = json.loads(line[len(OUTCOME_PREFIX):])
                if isinstance(body, dict) and body.get("outcome") in ("no-effect", "applied", "partial"):
                    return body["outcome"], str(body.get("note") or "")
            except json.JSONDecodeError:
                pass
            return "partial", "The script printed an unreadable outcome line."
    if returncode == 0:
        return "applied", "Exit code 0 without an outcome line."
    return "partial", f"The script exited with code {returncode} without an outcome line."


def run(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    room_id = text(request, "roomId")
    script = _canonical_path(text(request, "scriptPath"), must_exist=True, file=True)
    if script.suffix.casefold() != ".py":
        fail("Invalid", "run requires a Python .py script.")
    sha = text(request, "sha256").upper()
    parameters = request.get("parameters", {})
    if not isinstance(parameters, dict):
        fail("Invalid", "parameters must be an object.")
    wanted = convert_resources(request.get("resources", []), allow_empty=True)
    pool = None if request.get("pool") is None else _pool_name(request["pool"])
    create = _flag(request, "newPool")
    timeout = request.get("timeoutSeconds", 3600)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 86400:
        fail("Invalid", "timeoutSeconds must be an integer from 1 to 86400.")
    try:
        content = script.read_bytes()
    except OSError as error:
        fail("Invalid", f"Cannot read run script: {error}")
    if hashlib.sha256(content).hexdigest().upper() != sha:
        fail("Invalid", "Run script SHA256 mismatch.")
    # The private copy is what runs, so later edits to the original cannot change what was approved.
    private = pathlib.Path(tempfile.mkdtemp(prefix="ledger-run-"))
    try:
        copy = private / "script.py"
        copy.write_bytes(content)
        if hashlib.sha256(copy.read_bytes()).hexdigest().upper() != sha:
            fail("Invalid", "Run script changed while it was copied.")
        runner = ledger.caller_identity()
        claim_id, resources = _begin_run(ledger, room_id, owner, wanted, pool, create, runner)
        try:
            result = ledger_proc.run_process(
                # ASCII escapes survive whatever encoding the script's stdin decodes with.
                [sys.executable, str(copy)], stdin_text=json.dumps(parameters, separators=(",", ":")),
                timeout=timeout)
        except (OSError, ValueError) as error:
            _finish_run(ledger, owner, claim_id, runner, resources, "release", str(error), room_id)
            fail("Command", f"Cannot invoke the run script: {error}")
        outcome, outcome_note = _parse_outcome(result.stdout, result.returncode, result.timed_out, timeout)
        unrecorded = _record_outcome(ledger, owner, claim_id, runner, resources, outcome, outcome_note, room_id)
        return {**unrecorded, "outcome": outcome, "note": outcome_note, "exitCode": result.returncode,
                "claimId": claim_id, "stdoutTail": _tail(result.stdout), "stderrTail": _tail(result.stderr)}
    finally:
        shutil.rmtree(private, ignore_errors=True)


def _begin_run(ledger: Ledger, room_id: str, owner: str, requested: list[dict[str, Any]], pool: str | None,
               create: bool, runner: dict[str, Any]) -> tuple[str | None, list[dict[str, Any]]]:
    with ledger.txn("run", owner) as state:
        ledger.session(state, owner)
        get_room(state, room_id, owner)
        resources = ledger.resolve(state, requested)
        if pool is not None:
            ledger.require_pool(state, pool, "slot", owner, create)
        assert_no_state_overlap(state, resources)
        mine = [item for claim in state["claims"] if claim["owner"] == owner and claim["state"] in ("held", "attention")
                and claim["suspendedBy"] is None for item in claim["resources"]]
        wanted = [item for item in resources if not ledger.covers(mine, item)]
        blockers = ledger.blockers(state, wanted, owner=owner)
        if blockers:
            ledger.raise_blockers(state, blockers, "The run's resources")
        if any(ledger.conflicts(item["resources"], wanted) for item in ledger.earlier_requests(state, owner, None)):
            fail("Busy", "An earlier queued request overlaps the run's resources.")
        if pool is not None:
            info = ledger.pool_info(state, pool)
            if info["free"] < 1 or any(item["pool"] and item["pool"]["name"] == pool
                                       for item in ledger.earlier_requests(state, owner, None)):
                fail("Busy", f"Slot pool {pool} has no free place ({info['used']}/{info['size']}).")
        if not resources and pool is None:
            return None, resources
        ledger.invalidate_readiness(state, wanted)
        claim = ledger.new_claim(state, owner, room_id, "run", resources, "run", runner=runner, pool=pool)
        add_event(state, "run", owner, claim["id"], ledger._now())
        return claim["id"], resources


def _record_outcome(ledger: Ledger, *finished: Any) -> dict[str, Any]:
    """Record a finished run; a ledger that cannot be written must not hide what the script did."""
    problem = ""
    for _ in range(RECORD_ATTEMPTS):
        try:
            _finish_run(ledger, *finished)
            return {"recorded": True}
        except LockBusy as error:
            problem = str(error)
            ledger.sleep(1.0)
        except (RoomError, OSError) as error:
            problem = str(error)
            break
    return {"recorded": False, "recordError": problem}


def _finish_run(ledger: Ledger, owner: str, claim_id: str | None, runner: dict[str, Any],
                resources: list[dict[str, Any]], outcome: str, note_text: str, room_id: str) -> None:
    with ledger.txn("run", owner) as state:
        at = ledger._now()
        claim = next((item for item in state["claims"] if item["id"] == claim_id and item["owner"] == owner
                      and item["kind"] == "run" and item["runner"] == runner), None) if claim_id else None
        if outcome in ("applied", "no-effect", "release"):
            if claim is not None:
                ledger._drop_claims(state, [claim["id"]], at, outcome)
            if outcome != "release" and note_text:
                ledger.add_note(state, resources, owner, f"run {outcome}: {note_text}", at)
        elif claim is not None:
            ledger._to_attention(state, claim, note_text, at)
        else:
            room = room_id if any(item["id"] == room_id for item in state["rooms"]) else None
            state["messages"].append({"id": new_id(), "roomId": room, "owner": owner, "created": at,
                                      "text": f"run partial: {note_text}", "data": {}})
        ledger._prune_barriers(state)
