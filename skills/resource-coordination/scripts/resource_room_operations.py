"""Pool, instance, listing and run actions for the resource ledger engine."""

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
from resource_room import (
    NOTE_LIMIT, Blocked, Ledger, LockBusy, RoomError, _canonical_path, add_event, add_history, assert_no_state_overlap,
    convert_resources, epoch_of, fail, get_room, iso, key_identity, require_map, required, text,
)

OUTCOME_PREFIX = "RESOURCE_LEDGER_OUTCOME "
# Each attempt already waits for the lock; the script's work is done, so recording it is worth minutes.
RECORD_ATTEMPTS = 60
TAIL_CHARS = 4000


# ---------------------------------------------------------------------- listings

def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() not in ("", "0", "false", "no", "none", "null")
    return bool(value)


def parse_listing(type_def: dict[str, Any], output: str) -> list[dict[str, Any]]:
    """Turn a listing command's stdout into ``[{key, running}]`` using the type's mapping."""
    listing = type_def["listing"]
    names = [part["name"] for part in type_def["parts"]]
    form = listing.get("format", "json-array")
    try:
        if form == "lines":
            rows = [{names[0]: line.strip()} for line in output.splitlines() if line.strip()]
            mapping = {names[0]: names[0]}
        else:
            if form == "json-array":
                rows = json.loads(output)
            elif form == "json-lines":
                rows = [json.loads(line) for line in output.splitlines() if line.strip()]
            else:
                raise ledger_proc.ListingError(f"Unknown listing format {form!r}.")
            if not isinstance(rows, list):
                raise ledger_proc.ListingError("The listing did not produce a JSON array.")
            mapping = listing.get("parts") or {}
    except json.JSONDecodeError as error:
        raise ledger_proc.ListingError(f"Listing output is not valid JSON: {error}") from error
    if set(mapping) != set(names):
        raise ledger_proc.ListingError("listing.parts must map every part of the type.")
    running_field = listing.get("running")
    seen: dict[str, bool] = {}
    for row in rows:
        if not isinstance(row, dict) or any(row.get(field) is None for field in mapping.values()):
            continue
        try:
            key = ledger_keys.render(type_def, {part: str(row[field]) for part, field in mapping.items()})
        except ledger_keys.KeyFormatError:
            continue
        running = True if not running_field else _truthy(row.get(running_field))
        seen[key] = seen.get(key, False) or running
    return [{"key": key, "running": running} for key, running in seen.items()]


def run_type_listing(ledger: Ledger, type_def: dict[str, Any]) -> dict[str, Any]:
    """Run one type's listing outside the state lock; failures become a recorded, non-fatal result."""
    listing = type_def["listing"]
    at = ledger.clock()
    timeout = listing.get("timeoutSeconds", 20)
    timeout = float(timeout) if isinstance(timeout, (int, float)) and not isinstance(timeout, bool) else 20.0
    timeout = min(max(timeout, 1.0), 60.0)
    try:
        output = ledger.listing_runner(list(listing["command"]), timeout)
        return {"at": iso(at), "ok": True, "error": None, "seen": parse_listing(type_def, output)}
    except ledger_proc.ListingError as error:
        return {"at": iso(at), "ok": False, "error": str(error)[:500], "seen": []}


REMOVED_LIMIT = 200


def _stamp(state: dict[str, Any]) -> int:
    """The revision this transaction will commit."""
    return state["revision"] + 1


def _remove_instance(state: dict[str, Any], instance: dict[str, Any]) -> None:
    state["instances"].remove(instance)
    removed = state.setdefault("removed", {})
    removed.pop(instance["key"], None)
    removed[instance["key"]] = _stamp(state)
    for key in list(removed)[:-REMOVED_LIMIT]:
        del removed[key]


def merge_listing(ledger: Ledger, state: dict[str, Any], name: str, record: dict[str, Any], *,
                  since: int, clear_now: tuple[str, ...] = ()) -> None:
    """Record a listing and reconcile instances against it.

    A failed listing is only recorded. A successful one flags unlisted-but-running
    instances as unmanaged and clears a recorded instance only after two listings
    at least one TTL apart both missed it. A key started or stopped after revision
    ``since``, when the listing began, is left alone: the listing is older.
    """
    state["listings"][name] = record
    if not record["ok"]:
        return
    ttl = ledger.registry["listingTtlSeconds"]
    at = record["at"]
    now = epoch_of(at)
    running = {item["key"] for item in record["seen"] if item["running"]}
    live = {item["id"] for item in state["sessions"] if not item["left"]}
    changed = {key for key, revision in state.get("removed", {}).items() if revision > since}
    changed.update(item["key"] for item in state["instances"] if item.get("since", 0) > since)
    for instance in list(state["instances"]):
        if instance["type"] != name or instance["key"] in changed:
            continue
        if instance["key"] in running:
            instance["absentSince"] = None
            continue
        claimed = any(claim["owner"] in live for claim in ledger.claims_covering_key(state, instance["key"]))
        if instance["key"] in clear_now:
            clear = not claimed and (instance["source"] != "managed" or now - epoch_of(instance["startedAt"]) >= ttl)
        elif instance["absentSince"] is None:
            instance["absentSince"] = at
            clear = False
        else:
            clear = (now - epoch_of(instance["absentSince"]) >= ttl and now - epoch_of(instance["startedAt"]) >= ttl
                     and not claimed)
        if clear:
            _remove_instance(state, instance)
            add_history(state, at, "instance-cleared", key=instance["key"])
    known = {item["key"] for item in state["instances"]} | changed
    pool = ledger.registry["types"][name].get("pool")
    for key in sorted(running - known):
        state["instances"].append({"key": key, "type": name, "pool": pool, "state": "running", "source": "unmanaged",
                                   "startedBy": None, "startedAt": at, "absentSince": None, "since": _stamp(state)})
        add_history(state, at, "instance-found", key=key)


def detect(ledger: Ledger, owner: str) -> Any:
    ttl = ledger.registry["listingTtlSeconds"]
    with ledger.txn("inspect", owner, write=False) as state:
        revision = state["revision"]
        cached = dict(state["listings"])
    results = {}
    for name, type_def in ledger.registry["types"].items():
        if not type_def.get("listing"):
            continue
        previous = cached.get(name)
        if previous and previous["ok"] and ledger.clock() - epoch_of(previous["at"]) < ttl:
            continue
        results[name] = run_type_listing(ledger, type_def)
    with ledger.txn("detect", owner) as state:
        for name, record in results.items():
            merge_listing(ledger, state, name, record, since=revision)
        return {**ledger.view(state), "detected": sorted(results)}


# ---------------------------------------------------------------------- instances and pools

def _instance_type(ledger: Ledger, identity: Any) -> tuple[str, dict[str, Any]]:
    key = key_identity(identity, ledger.registry["types"])
    kind, parts = ledger_keys.parse(key)
    type_def = ledger.registry["types"].get(kind)
    if type_def is None:
        fail("Invalid", f"Unknown resource type {kind!r}; types come from the host registry.")
    if len(parts) != len(type_def["parts"]):
        fail("Invalid", f"An instance of {kind} needs all {len(type_def['parts'])} parts, not a coarser key.")
    return key, type_def


def _owns_exclusive(ledger: Ledger, state: dict[str, Any], owner: str, key: str) -> bool:
    probe = {"kind": "key", "identity": key, "mode": "exclusive"}
    return any(claim["owner"] == owner and claim["state"] == "held" and claim["suspendedBy"] is None
               and ledger.covers(claim["resources"], probe) for claim in state["claims"])


def start(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    room_id = text(request, "roomId")
    key, type_def = _instance_type(ledger, text(request, "instance"))
    pool_name = type_def.get("pool")

    def attempt(state: dict[str, Any], queued: dict[str, Any] | None) -> Any:
        get_room(state, room_id, owner)
        if not _owns_exclusive(ledger, state, owner, key):
            fail("Owner", f"start needs your own exclusive held claim covering {key}.")
        at = ledger._now()
        existing = next((item for item in state["instances"] if item["key"] == key), None)
        if existing is not None:
            existing.update(absentSince=None, since=_stamp(state))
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
        instance = {"key": key, "type": type_def["type"], "pool": pool_name, "state": "running",
                    "source": "managed", "startedBy": owner, "startedAt": at, "absentSince": None,
                    "since": _stamp(state)}
        state["instances"].append(instance)
        add_history(state, at, "instance-started", key=key, by=owner)
        return {"instance": instance, "converted": False}

    template = {"roomId": room_id, "resources": [], "pool": {"name": pool_name, "instance": key}}
    return ledger.acquire("start", owner, request.get("wait"), attempt, template)


def stopped(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    key = key_identity(text(request, "instance"), ledger.registry["types"])
    with ledger.txn("stopped", owner) as state:
        ledger.session(state, owner)
        covering = ledger.claims_covering_key(state, key)
        if any(claim["owner"] != owner for claim in covering) or not _owns_exclusive(ledger, state, owner, key):
            fail("Owner", f"stopped needs your exclusive, unsuspended claim on {key} and no other session's claim "
                 "covering it.")
        at = ledger._now()
        recorded = next((item for item in state["instances"] if item["key"] == key), None)
        if recorded is not None:
            _remove_instance(state, recorded)
            add_history(state, at, "instance-stopped", key=key, by=owner)
        add_event(state, "stopped", owner, key, at)
        return {"instance": key, "wasRecorded": recorded is not None}


def note(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    key = key_identity(text(request, "key"), ledger.registry["types"])
    body = text(request, "text")
    with ledger.txn("note", owner) as state:
        ledger.session(state, owner)
        entries = state["notes"].setdefault(key, [])
        entries.append({"by": owner, "at": ledger._now(), "text": body})
        del entries[:-NOTE_LIMIT]
        return {"key": key, "notes": entries}


def set_policy(ledger: Ledger, request: dict[str, Any], owner: str) -> Any:
    name = text(request, "pool")
    size = required(request, "size")
    reason = text(request, "reason")
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        fail("Invalid", "size must be an integer of at least 1.")
    registered = ledger.registry["pools"].get(name)
    if registered is None:
        fail("Invalid", f"Unknown pool: {name}")
    if registered["locked"]:
        fail("Locked", f"Pool {name} is locked in the host registry; agents cannot change it.")
    if registered["max"] is not None and size > registered["max"]:
        fail("Locked", f"Pool {name} is capped at {registered['max']} by the host registry.")
    with ledger.txn("set-policy", owner) as state:
        session = ledger.session(state, owner)
        before = ledger.pool_info(state, name)["size"]
        at = ledger._now()
        previous = state["pools"].get(name)
        state["pools"][name] = {"size": size, "by": owner, "reason": reason,
                                "generation": (previous["generation"] + 1) if previous else 1, "at": at}
        state["messages"].append({
            "id": ledger_new_id(), "roomId": None, "owner": owner, "created": at,
            "text": f"Pool {name} resized from {before} to {size} by session {session['purpose']!r}: {reason}",
            "data": {"pool": name, "from": before, "to": size, "reason": reason}})
        add_event(state, "set-policy", owner, name, at)
        return ledger.pool_info(state, name)


def ledger_new_id() -> str:
    import uuid

    return str(uuid.uuid4())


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
    key, type_def = _instance_type(ledger, text(request, "instance"))
    unmanaged = request.get("unmanaged")
    if unmanaged is not None and not isinstance(unmanaged, bool):
        fail("Invalid", "unmanaged must be a boolean.")
    with ledger.txn("adopt", owner, write=False) as state:
        since = state["revision"]
    record = run_type_listing(ledger, type_def) if type_def.get("listing") else None
    with ledger.txn("adopt", owner) as state:
        ledger.session(state, owner)
        get_room(state, room_id, owner)
        existed = any(item["key"] == key for item in state["instances"])
        live = {item["id"] for item in state["sessions"] if not item["left"]}
        if any(claim["owner"] in live for claim in ledger.claims_covering_key(state, key)):
            fail("Conflict", f"A live session holds a claim covering {key}.")
        if record is not None:
            merge_listing(ledger, state, type_def["type"], record, since=since, clear_now=(key,))
        instance = next((item for item in state["instances"] if item["key"] == key), None)
        if instance is None:
            if not existed:
                fail("Invalid", f"{key} is not a recorded instance.")
            # The refreshed listing no longer shows it, so the stale record is gone and nothing needs adopting.
            add_event(state, "adopt", owner, key, ledger._now())
            return {"instance": key, "cleared": True}
        if instance["source"] == "unmanaged" and unmanaged is not True:
            fail("Invalid", f"{key} was not started through the ledger; pass unmanaged: true to take it over.")
        resources = [{"kind": "key", "identity": key, "mode": "exclusive"}]
        blockers = ledger.blockers(state, resources, owner=owner)
        if blockers:
            ledger.raise_blockers(state, blockers, "Adopting the instance")
        ledger.invalidate_readiness(state, resources)
        claim = ledger.new_claim(state, owner, room_id, "claim", resources, f"adopted {key}")
        instance.update(source="managed", startedBy=owner, since=_stamp(state))
        add_event(state, "adopt", owner, key, ledger._now())
        return {"claimId": claim["id"], "instance": instance, "cleared": False}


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
    resources = convert_resources(request.get("resources", []), allow_empty=True, types=ledger.registry["types"])
    pool = request.get("pool")
    if pool is not None and not isinstance(pool, str):
        fail("Invalid", "pool must be a pool name.")
    timeout = request.get("timeoutSeconds", 3600)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 86400:
        fail("Invalid", "timeoutSeconds must be an integer from 1 to 86400.")
    if pool is not None and ledger.registry["pools"].get(pool, {}).get("kind") != "slot":
        fail("Invalid", f"{pool!r} is not a slot pool.")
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
        claim_id = _begin_run(ledger, room_id, owner, resources, pool, runner)
        try:
            result = ledger_proc.run_process(
                # ASCII escapes survive whatever encoding the script's stdin decodes with.
                [sys.executable, str(copy)], stdin_text=json.dumps(parameters, separators=(",", ":")),
                timeout=timeout)
        except ledger_proc.ListingError as error:
            _finish_run(ledger, owner, claim_id, runner, resources, "release", str(error), room_id)
            fail("Command", f"Cannot invoke the run script: {error}")
        outcome, outcome_note = _parse_outcome(result.stdout, result.returncode, result.timed_out, timeout)
        unrecorded = _record_outcome(ledger, owner, claim_id, runner, resources, outcome, outcome_note, room_id)
        return {**unrecorded,"outcome": outcome, "note": outcome_note, "exitCode": result.returncode, "claimId": claim_id,
                "stdoutTail": _tail(result.stdout), "stderrTail": _tail(result.stderr)}
    finally:
        shutil.rmtree(private, ignore_errors=True)


def _begin_run(ledger: Ledger, room_id: str, owner: str, resources: list[dict[str, Any]], pool: str | None,
               runner: dict[str, Any]) -> str | None:
    with ledger.txn("run", owner) as state:
        ledger.session(state, owner)
        get_room(state, room_id, owner)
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
            return None
        ledger.invalidate_readiness(state, wanted)
        claim = ledger.new_claim(state, owner, room_id, "run", resources, "run", runner=runner, pool=pool)
        add_event(state, "run", owner, claim["id"], ledger._now())
        return claim["id"]


def _record_outcome(ledger: Ledger, *finished: Any) -> dict[str, Any]:
    """Record a finished run; a ledger that cannot be written must not hide what the script did."""
    for attempt in range(1, RECORD_ATTEMPTS + 1):
        try:
            _finish_run(ledger, *finished)
            return {"recorded": True}
        except LockBusy as error:
            if attempt == RECORD_ATTEMPTS:
                return {"recorded": False, "recordError": str(error)}
            ledger.sleep(1.0)
        except (RoomError, OSError) as error:
            return {"recorded": False, "recordError": str(error)}
    return {"recorded": False, "recordError": "No attempt was made."}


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
            state["messages"].append({"id": ledger_new_id(), "roomId": room, "owner": owner, "created": at,
                                      "text": f"run partial: {note_text}", "data": {}})
        ledger._prune_barriers(state)
