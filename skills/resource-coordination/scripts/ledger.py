#!/usr/bin/env python3
"""The resource ledger: which agent session holds, or waits for, what on this machine.

It only records. It never starts, stops or configures a resource. A session is its client's
session ID plus its client process: when no process of a session runs, its claims are dropped,
and the next session to claim the resource is told to check it first. A claim taken for one
command belongs to that command instead: it lasts while the command runs, whatever its session does.
"""
from __future__ import annotations

import argparse
import contextlib
import functools
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import procs  # noqa: E402
import words  # noqa: E402

VERSION = 4
DEFAULT_ROOT = "~/.resource-ledger-4"
SESSION_VARIABLES = ("CLAUDE_CODE_SESSION_ID", "COPILOT_AGENT_SESSION_ID")
LOCK_SECONDS = 5
POLL_SECONDS = 0.5
NOT_RUN = 75  # the exit code of `claim ... -- command` when the claim was refused
CHECK_LIMIT = 100
MESSAGE_LIMIT = 50
MESSAGE_HOURS = 12  # how long a claim repeats a message
EMPTY = {"version": VERSION, "types": {}, "pools": {}, "sessions": {}, "claims": [], "queue": [],
         "instances": {}, "check": [], "messages": []}


class Refused(Exception):
    """The request cannot be granted. ``code`` is for programs, ``data`` says what is in the way."""

    def __init__(self, code: str, message: str, **data) -> None:
        super().__init__(message)
        self.code, self.data = code, data


FAULTS = (Refused, OSError, ValueError, subprocess.SubprocessError)


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# Storage -------------------------------------------------------------------

def folder(root=None) -> pathlib.Path:
    return pathlib.Path(root or os.environ.get("RESOURCE_LEDGER_ROOT") or DEFAULT_ROOT).expanduser()


def read(root: pathlib.Path) -> dict | None:
    """The state, or None when there is no ledger. ValueError when it is damaged or another version's."""
    for attempt in range(10):
        try:
            state = json.loads((root / "state.json").read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            return None
        except PermissionError:  # Windows refuses a read while the file is being replaced
            if attempt == 9:
                raise
            time.sleep(0.02)
    if not isinstance(state, dict) or state.get("version") != VERSION:
        raise ValueError(f"{root} does not hold a version {VERSION} ledger")
    if any(type(state.get(name)) is not type(empty) for name, empty in EMPTY.items()):
        raise ValueError(f"the ledger in {root} is damaged")
    return state


def write(root: pathlib.Path, state: dict) -> None:
    pending = root / "state.json.pending"
    with open(pending, "w", encoding="utf-8") as stream:
        json.dump(state, stream, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    for attempt in range(50):
        try:
            return os.replace(pending, root / "state.json")
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.02)


@contextlib.contextmanager
def locked(root: pathlib.Path):
    if os.name != "nt" and os.geteuid() == 0 and (
            root.exists() and root.stat().st_uid or os.environ.get("SUDO_UID")):
        raise Refused("Elevated", "Run this without sudo: files it makes would lock the other sessions out.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    deadline = time.monotonic() + LOCK_SECONDS
    with open(root / "lock", "a+b") as stream:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise Refused("Busy", f"The ledger's lock is held: {root}. Try again.") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


# Engine --------------------------------------------------------------------

class Ledger:
    def __init__(self, root=None, session: str | None = None, client: dict | None = None) -> None:
        self.root, self.session, self.client = folder(root), session, client

    @contextlib.contextmanager
    def change(self):
        """The state under the lock, without dead sessions; saved when the block ends without an error."""
        with locked(self.root):
            state = read(self.root) or json.loads(json.dumps(EMPTY))
            before = json.dumps(state)
            self.sweep(state)
            yield state
            if json.dumps(state) != before:
                write(self.root, state)

    def usable(self) -> str:
        """Why a claim could not work here, or nothing. The guard asks before it denies."""
        for path in (self.root, self.root / "lock", self.root / "state.json"):
            if path.exists() and not os.access(path, os.W_OK):
                return f"{path} is read-only"
        try:
            state = read(self.root)
            self.sweep(state)
            self.blockers(state, {"id": "", "session": "", "keys": [], "mode": "", "pool": None, "run": ""})
        except (OSError, ValueError, LookupError, TypeError, AttributeError) as error:
            return f"damaged: {type(error).__name__}: {error}"
        return ""

    @staticmethod
    def sweep(state: dict) -> None:
        records = [p for processes in state["sessions"].values() for p in processes] + state["queue"] \
            + [p for claim in state["claims"] for p in claim.get("processes", [])]
        alive = procs.running(records)
        state["sessions"] = {name: kept for name, processes in state["sessions"].items()
                             if (kept := [p for p in processes if p in alive])}
        state["queue"] = [w for w in state["queue"] if w in alive and w["session"] in state["sessions"]]
        kept = [c for c in state["claims"] if (any(p in alive for p in c["processes"]) if "run" in c
                                               else c["session"] in state["sessions"])]
        for claim in state["claims"]:
            if claim not in kept:
                Ledger.mark(state, claim, "its command was killed" if "run" in claim else "its session died")
        state["claims"] = kept
        Ledger.forget(state)

    @staticmethod
    def mark(state: dict, claim: dict, why: str) -> None:
        """Ask the next holder to check what an exclusive claim may have left half done."""
        if claim["mode"] == "exclusive":
            state["check"].append({"key": claim["key"], "why": why, "purpose": claim["purpose"], "noticed": now()})
            del state["check"][:-CHECK_LIMIT]

    @staticmethod
    def forget(state: dict) -> None:
        """Keep a session only while it holds or waits for something."""
        busy = {item["session"] for item in state["claims"] + state["queue"]}
        state["sessions"] = {name: kept for name, kept in state["sessions"].items() if name in busy}

    def me(self) -> str:
        if not self.session:
            raise Refused("NoSession", f"Pass --session: none of {', '.join(SESSION_VARIABLES)} is set.")
        return self.session

    @staticmethod
    def resolve(state: dict, name: str) -> str:
        """The key for `type:name`, refused when the type is not registered."""
        kind, colon, rest = name.strip().partition(":")
        kind = kind.casefold()
        if not colon or any(ord(char) < 32 for char in name):
            raise Refused("Invalid", f"{name!r} is not a key. Write type:name, or type: for every instance.")
        if kind not in state["types"]:
            raise Refused("Unregistered", f"No type {kind!r}. Use one that fits, or register it.",
                          types={name: item["about"] for name, item in state["types"].items()})
        definition = state["types"][kind]
        return words.key(kind, rest, definition["path"], aliases=definition["aliases"])

    def holds(self, state: dict, key: str, mode: str = "exclusive", runs: bool = True) -> bool:
        return any(c["session"] == self.me() and words.covers(c["key"], key) and c["mode"] in ("exclusive", mode)
                   and (runs or "run" not in c) for c in state["claims"])

    # Claims and the queue

    @staticmethod
    def blockers(state: dict, want: dict) -> list[dict]:
        """What a request waits for: others' claims, others' earlier requests, and a full pool."""
        def clash(key, mode, other_key, other_mode):
            return words.overlap(key, other_key) and "exclusive" in (mode, other_mode)

        # Claims of one session never conflict, except that two of its commands are two workers.
        others = [c for c in state["claims"] if (c["session"] != want["session"] or want["run"] and "run" in c)
                  and any(clash(key, want["mode"], c["key"], c["mode"]) for key in want["keys"])]
        ahead = list(ahead_of(state["queue"], want))
        # Who waits for a key of mine cannot be ahead of me on it.
        behind = [key for key in want["keys"] if not any(
            c["session"] == want["session"] and "run" not in c and words.covers(c["key"], key) and c["mode"] in ("exclusive", want["mode"])
            for c in state["claims"])]
        others += [w for w in ahead if (w["session"] != want["session"] or want["run"] and w["run"])
                   and any(clash(key, want["mode"], other, w["mode"]) for key in behind for other in w["keys"])]
        if pool := want["pool"]:
            members = [{"instance": key, **item} for key, item in state["instances"].items() if item["pool"] == pool]
            members += [c for c in state["claims"] if c.get("slot") == pool]
            rivals = [w for w in ahead if w["pool"] == pool]
            if len(members) + len(rivals) >= state["pools"][pool]["size"]:
                others += members + rivals
        return others

    def deadlock(self, state: dict, want: dict) -> bool:
        """Whether something this request waits for waits, in turn, for this session."""
        def waited_for(request):  # nobody waits for a running command: it ends by itself
            found, places = set(), []
            for blocker in self.blockers(state, request):
                if "instance" in blocker:
                    places.append({c["session"] for c in state["claims"] if "run" not in c
                                   and words.overlap(c["key"], blocker["instance"])})
                elif "processes" in blocker and blocker["slot"] and blocker["slot"] == request["pool"]:
                    places.append(set())
                elif "processes" not in blocker and (blocker["session"], request["id"]) != (self.me(), want["id"]):
                    found.add(blocker["session"])
            return found | (set.intersection(*places) if places else set())  # any one place is enough
        seen, pending = set(), waited_for(want)
        while pending:
            session = pending.pop()
            if session == self.me():
                return True
            seen.add(session)
            for waiter in state["queue"]:
                if waiter["session"] == session:
                    pending |= waited_for(waiter) - seen
        return False

    def acquire(self, names: list[str], mode: str, purpose: str, wait: float, grant, start: bool = False,
                run: str = "", slot: str | None = None) -> dict:
        """Queue a request, and ``grant`` it once nothing is in its way.

        ``start`` asks only for a place in the pool of the key's type, ``run`` and ``slot`` for a command."""
        want = {"id": uuid.uuid4().hex, "session": self.me(), "mode": mode, "purpose": purpose, "since": now(),
                "run": run, **procs.identify(os.getpid())}
        if self.client["started"] is None:  # such as `docker exec CONTAINER python ledger.py`
            raise Refused("NoClient", "No lasting process stands for this session, so its claim would vanish at once. Set "
                          "RESOURCE_LEDGER_CLIENT_PID to the PID of your agent.")
        deadline, queued = time.monotonic() + wait, False
        while True:
            late = time.monotonic() >= deadline
            try:
                with self.change() as state:
                    if queued and all(w["id"] != want["id"] for w in state["queue"]):
                        raise Refused("Cancelled", "This session released its place in the queue, or ended.")
                    processes = state["sessions"].setdefault(self.me(), [])
                    if self.client not in processes:
                        processes.append(self.client)
                    keys = [self.resolve(state, name) for name in names]
                    want["keys"] = [] if start else [
                        key for key in keys if run or not self.holds(state, key, mode, runs=False)]
                    want["pool"] = state["types"][keys[0].partition(":")[0]]["pool"] if start else slot
                    if slot and slot not in state["pools"]:
                        raise Refused("Invalid", f"No pool {slot!r}. Make it with `register --pool {slot} --size N`.",
                                      pools=state["pools"])
                    blockers = self.blockers(state, want)
                    if not blockers:
                        state["queue"] = [w for w in state["queue"] if w["id"] != want["id"]]
                        return grant(state, keys)
                    refusal = self.refusal(state, want, blockers)
                    if refusal or late:
                        state["queue"] = [w for w in state["queue"] if w["id"] != want["id"]]
                    elif not queued:
                        state["queue"].append(dict(want))
                        queued = True
                    self.forget(state)
            except Refused as error:
                if error.code != "Busy" or late:
                    raise
                refusal = None
            if refusal or late:
                raise refusal or Refused("Held", "Wait for them with --wait SECONDS, or ask their sessions.",
                                         blockers=brief(blockers))
            time.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))

    def refusal(self, state: dict, want: dict, blockers: list[dict]) -> Refused | None:
        """Why waiting would not help, if it would not."""
        if self.deadlock(state, want):
            return Refused("Deadlock", "This waits for something you hold yourself, or for a session that waits for "
                           "you. Release what you hold, then claim everything together.", blockers=brief(blockers))
        unheld = {b["instance"]: state["instances"][b["instance"]] for b in blockers if "instance" in b
                  and not any(words.overlap(c["key"], b["instance"]) for c in state["claims"])}
        if unheld:
            return Refused("Unheld", "The pool is full, but nobody holds these instances, so no wait would end. "
                           "Claim one, check it, and call `stopped` once it is gone. Ask the user before you stop "
                           "one that was found running.", instances=unheld)
        return None

    def claim(self, names: list[str], shared: bool = False, purpose: str = "", wait: float = 0, run: str = "",
              slot: str | None = None) -> dict:
        mode = "shared" if shared else "exclusive"

        def grant(state, keys):
            check = [d for d in state["check"] if any(words.overlap(d["key"], key) for key in keys)]
            for index, key in enumerate(keys):
                claim = {"key": key, "mode": mode, "session": self.me(), "purpose": purpose, "since": now()}
                if run:
                    claim.update(run=run, processes=[procs.identify(os.getpid())], slot=None if index else slot)
                elif self.holds(state, key, mode, runs=False):
                    continue
                else:
                    state["claims"] = [c for c in state["claims"]
                                       if "run" in c or (c["session"], c["key"]) != (self.me(), key)]
                state["claims"].append(claim)
            result = {"claimed": keys, "mode": mode}
            since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - MESSAGE_HOURS * 3600))
            if heard := [m for m in state["messages"] if m["session"] != self.me() and m["at"] > since]:
                result["messages"] = heard
            if check:
                result["check"] = {"do": "Work on these stopped half way. Check their state before you go on.",
                                   "left": check}
                if not shared:
                    state["check"] = [d for d in state["check"] if not any(words.covers(k, d["key"]) for k in keys)]
            return result
        return self.acquire(names, mode, purpose, wait, grant, run=run, slot=slot)

    def run(self, command: list[str], names: list[str], **options) -> int:
        """Run a command under claims of its own, which end with it. Returns the command's exit code.

        The claims last while this process or the command runs, so neither a dead client, nor a session
        that releases or ends, nor a killed wrapper frees what the command still changes."""
        run = uuid.uuid4().hex
        result = self.claim(names, run=run, **options)
        if notes := {name: result[name] for name in ("check", "messages") if name in result}:
            print(json.dumps(notes, indent=1), file=sys.stderr, flush=True)

        def settle(why: str = "") -> None:
            with self.change() as state:
                for claim in [c for c in state["claims"] if c.get("run") == run]:
                    state["claims"].remove(claim)
                    if why:
                        self.mark(state, claim, why)
        try:
            process = subprocess.Popen([shutil.which(command[0]) or command[0], *command[1:]])
        except OSError as error:
            settle()
            raise Refused("NotRun", f"Cannot start {command[0]}: {error}") from None
        code, recorded = None, False
        while code is None:
            with contextlib.suppress(KeyboardInterrupt):  # the command got it too, and decides
                if not recorded:  # until then, only this process stands for the command
                    with contextlib.suppress(*FAULTS):
                        with self.change() as state:
                            for claim in state["claims"]:
                                if claim.get("run") == run:
                                    claim["processes"].append(procs.identify(process.pid))
                        recorded = True  # only once it is saved
                with contextlib.suppress(subprocess.TimeoutExpired):
                    code = process.wait(None if recorded else POLL_SECONDS)
        with contextlib.suppress(*FAULTS):  # when this process ends, the claims do too, with a mark
            settle(f"its command failed with exit code {code}" if code else "")
        return code

    def release(self, names: list[str] = ()) -> dict:
        """Give up claims and queued requests: those on the named keys, or all of them."""
        with self.change() as state:
            keys = [self.resolve(state, name) for name in names]

            def mine(item, held):
                return item["session"] == self.me() and (not names or any(key in held for key in keys))
            held = [c for c in state["claims"] if mine(c, [c["key"]])]
            gone = [c["key"] for c in held if "run" not in c]
            state["claims"] = [c for c in state["claims"] if "run" in c or c not in held]
            state["queue"] = [w for w in state["queue"] if not mine(w, w["keys"])]
            self.forget(state)
            running = [c["key"] for c in held if "run" in c]
            return {"released": gone, **({"kept while their command runs": running} if running else {})}

    def message(self, text: str) -> dict:
        """Tell every session, in any client: `inspect` shows it, and so does each claim for a while."""
        with self.change() as state:
            self.post(state, text)
            return {"sent": text}

    def post(self, state: dict, text: str) -> None:
        state["messages"].append({"at": now(), "session": self.session, "text": text})
        del state["messages"][:-MESSAGE_LIMIT]

    # Instances

    def start(self, name: str, wait: float = 0, running: bool = False) -> dict:
        """Take a place in the pool. An instance found ``running`` takes one even when the pool is full."""
        def check(state):
            key = self.resolve(state, name)
            if not state["types"][key.partition(":")[0]]["pool"]:
                raise Refused("Invalid", f"The type of {key} has no pool, so there is no place to take.")
            if key.endswith(":"):
                raise Refused("Invalid", "Name the instance to start.")
            if not self.holds(state, key):
                raise Refused("NotHeld", f"Claim {key} exclusively first.")
            return key

        def grant(state, keys):
            key = check(state)
            pool = state["types"][key.partition(":")[0]]["pool"]
            state["instances"].setdefault(key, {"pool": pool, "session": self.me(), "since": now(),
                                                 "found running": running})
            return {"started": key, "pool": pool}

        with self.change() as state:
            if check(state) in state["instances"] or running:
                return grant(state, None)
        return self.acquire([name], "exclusive", f"start {name}", wait, grant, start=True)

    def stopped(self, name: str) -> dict:
        with self.change() as state:
            key = self.resolve(state, name)
            if key not in state["instances"]:
                raise Refused("Invalid", f"{key} is not recorded as started.", instances=list(state["instances"]))
            if not self.holds(state, key):
                raise Refused("NotHeld", f"Claim {key} exclusively, and check that it is gone, first.")
            del state["instances"][key]
            return {"stopped": key}

    # Types

    def register(self, name: str, *, about: str = "", shared: bool = False, path: bool = False, parts: str = "name",
                 pool: str | None = None, guard: list[str] = (), start: list[str] = (), distinct: str = "",
                 aliases: dict | None = None, replace: int | None = None, why: str = "") -> dict:
        name = name.casefold()
        new = {"about": about, "shared": shared, "path": path, "parts": parts.split(","), "pool": pool,
               "guard": list(guard), "start": list(start), "distinct": distinct,
               "aliases": {other.casefold(): one.casefold() for other, one in (aliases or {}).items()}}
        if not name.replace("-", "").replace("_", "").replace(".", "").isalnum() or not about:
            raise Refused("Invalid", "A type needs a name of letters, digits, `.`, `_` and `-`, and --about.")
        if (shared or start) and bool(pool) == shared:
            raise Refused("Invalid", "Only a type with a pool has --start patterns, and a --shared one has no pool.")
        for pattern in [*guard, *start]:
            try:
                slots = {slot[2] for slot in words.SLOT.finditer(pattern)}
                if not words.is_tool(pattern):
                    words.parse(pattern)
            except (ValueError, IndexError) as error:
                raise Refused("Invalid", f"Pattern {pattern!r}: {error}") from None
            if unknown := slots - set(new["parts"]) - {"_"}:
                raise Refused("Invalid", f"Pattern {pattern!r}: {', '.join(unknown)} is not in --parts.")
        with self.change() as state:
            old = state["types"].get(name)
            new["generation"] = old.get("generation", 0) if old else 1
            if old == new:
                return {"registered": name, "changed": False}
            if old and (replace != new["generation"] or not why):
                raise Refused("Registered", f"{name} exists. Use it, or change it with --replace {new['generation']} and "
                              "--why, giving the whole new definition.", definition=old)
            if old and self.in_use(state, name) and any(old.get(f) != new[f] for f in ("path", "parts", "pool", "aliases")):
                raise Refused("InUse", f"{name} is in use: only its text and patterns can change now.")
            twins = [] if distinct else [other for other, item in state["types"].items()
                                         if other != name and self.same_commands(new, item)]
            if twins:
                raise Refused("Overlap", "These types match the same commands. Use one of them, or say with "
                              "--distinct how yours differs.", types={t: state["types"][t]["about"] for t in twins})
            if old:
                new["generation"] += 1
                self.post(state, f"Type {name} changed: {why}")
            state["types"][name] = new
            if pool:
                state["pools"].setdefault(pool, {"size": 1, "why": "new", "by": self.session, "since": now()})
            return {"registered": name, "changed": True}

    @staticmethod
    def in_use(state: dict, name: str) -> bool:
        used = [c["key"] for c in state["claims"]] + list(state["instances"])
        return any(key.startswith(name + ":") for key in used + [k for w in state["queue"] for k in w["keys"]])

    @staticmethod
    def same_commands(one: dict, other: dict) -> bool:
        def hits(left, right):  # a pattern for `ssh` and one for this machine never match one command
            for source in left:
                for sample in words.samples(source):
                    here, there = words.split_remote(sample.split())
                    if any(words.matches(pattern, line) for pattern in right
                           for line in (there if pattern.casefold().startswith("ssh ") else [here])):
                        return True
            return False
        if not all(isinstance(other.get(field), list) for field in ("guard", "start")):
            return False  # it cannot be read, and guards nothing
        mine, theirs = ([p for p in item["guard"] + item["start"] if not words.is_tool(p)] for item in (one, other))
        tools = {p.casefold() for p in one["guard"] if words.is_tool(p)}
        return hits(mine, theirs) or hits(theirs, mine) or any(p.casefold() in tools for p in other["guard"])

    def remove(self, name: str) -> dict:
        with self.change() as state:
            if self.in_use(state, name.casefold()):
                raise Refused("InUse", f"{name} is in use.")
            return {"removed": name, "definition": state["types"].pop(name.casefold(), None)}

    def resize(self, pool: str, size: int, why: str) -> dict:
        with self.change() as state:
            if not pool or size < 1 or not why:
                raise Refused("Invalid", "Give --pool, a --size of 1 or more, and --why.", pools=state["pools"])
            state["pools"][pool] = {"size": size, "why": why, "by": self.session, "since": now()}
            self.post(state, f"Pool {pool} now has {size}: {why}")
            return {"pool": pool, "size": size}

    def inspect(self) -> dict:
        with self.change() as state:
            return state


def brief(blockers: list[dict]) -> list[dict]:
    shown = ("instance", "key", "keys", "mode", "session", "purpose", "since")
    return [{name: blocker[name] for name in shown if name in blocker} for blocker in blockers]


def ahead_of(queue: list[dict], want: dict):
    """The requests ahead of this one; all of them when it is not queued yet."""
    for waiter in queue:
        if waiter["id"] == want["id"]:
            return
        yield waiter


# Command line --------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    top.add_argument("--root", help=f"the ledger's folder (default {DEFAULT_ROOT})")
    top.add_argument("--session", help="your client's session ID, when the environment does not hold it")
    sub = top.add_subparsers(dest="action", required=True, parser_class=functools.partial(
        argparse.ArgumentParser, allow_abbrev=False))
    action = sub.add_parser("claim", help="take keys, all or none; with `-- command`, only while it runs")
    action.add_argument("keys", nargs="+", metavar="type:name")
    action.add_argument("--shared", action="store_true", help="rely on it, instead of changing it")
    action.add_argument("--for", dest="purpose", required=True, help="what you will do; others see it")
    action.add_argument("--wait", type=float, default=0, metavar="SECONDS")
    action.add_argument("--slot", metavar="POOL", help="with a command: also take a place in this pool")
    action = sub.add_parser("release", help="give up claims and places in the queue; all of them without a key")
    action.add_argument("keys", nargs="*", metavar="type:name")
    action = sub.add_parser("start", help="take an instance's place in its pool, before you start it")
    action.add_argument("key", metavar="type:name")
    action.add_argument("--wait", type=float, default=0, metavar="SECONDS")
    action.add_argument("--running", action="store_true", help="it already runs: record it, even in a full pool")
    sub.add_parser("stopped", help="free the place, once the instance is gone").add_argument("key", metavar="type:name")
    sub.add_parser("message", help="tell every session, such as before and after a restart").add_argument("text")
    sub.add_parser("inspect", help="show types, pools, holders, waiters and instances")
    action = sub.add_parser("register", help="add or change a type, or a pool's size")
    action.add_argument("type", nargs="?")
    action.add_argument("--about", default="", help="what it is, and where its names come from")
    action.add_argument("--shared", action="store_true", help="one always-on instance that everybody relies on")
    action.add_argument("--path", action="store_true", help="instances are folders")
    action.add_argument("--parts", default="name", help="the names in a key, wide to narrow: ns,pod")
    action.add_argument("--pool", help="the pool that limits how many run")
    action.add_argument("--size", type=int, help="with --pool and no type: the pool's new size")
    action.add_argument("--why", default="", help="with --size or --replace: the reason; every session sees it")
    action.add_argument("--alias", action="append", default=[], metavar="NAME=OTHER,OTHER",
                        help="other names of one instance; keys use NAME")
    action.add_argument("--guard", action="append", default=[], metavar="PATTERN", help="a command that changes one")
    action.add_argument("--start", action="append", default=[], metavar="PATTERN", help="a command that starts one")
    action.add_argument("--distinct", default="", metavar="WHY", help="how it differs from a type it overlaps")
    action.add_argument("--replace", type=int, metavar="GENERATION", help="change the type, if it is still at this one")
    action.add_argument("--remove", action="store_true", help="remove the type")
    return top


def perform(args, command: list[str]) -> dict | int:
    for option in ("pool", "slot"):
        if getattr(args, option, None):
            setattr(args, option, getattr(args, option).strip().casefold())
    session = args.session or next(filter(None, map(os.environ.get, SESSION_VARIABLES)), None)
    ledger = Ledger(args.root, session, procs.client() if args.action in ("claim", "start") else None)
    if command and args.action != "claim":
        raise Refused("Invalid", "Only `claim` runs a command.")
    if command:
        return ledger.run(command, args.keys, shared=args.shared, purpose=args.purpose, wait=args.wait, slot=args.slot)
    if args.action == "claim" and args.slot:
        raise Refused("Invalid", "--slot needs `-- command`.")
    if args.action == "claim":
        return ledger.claim(args.keys, args.shared, args.purpose, args.wait)
    if args.action == "release":
        return ledger.release(args.keys)
    if args.action == "start":
        return ledger.start(args.key, args.wait, args.running)
    if args.action == "stopped":
        return ledger.stopped(args.key)
    if args.action == "message":
        return ledger.message(args.text)
    if args.action == "inspect":
        return ledger.inspect()
    if args.size is not None and not args.type:
        return ledger.resize(args.pool, args.size, args.why)
    if not args.type:
        raise Refused("Invalid", "Name the type, or give --pool and --size.")
    if args.remove:
        return ledger.remove(args.type)
    aliases = {other: name for name, _, others in (item.partition("=") for item in args.alias)
               for other in others.split(",")}
    return ledger.register(args.type, aliases=aliases, about=args.about, shared=args.shared, path=args.path, parts=args.parts,
                           pool=args.pool, guard=args.guard, start=args.start, distinct=args.distinct,
                           replace=args.replace, why=args.why)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    words_typed = sys.argv[1:]
    split = words_typed.index("--") if "--" in words_typed else len(words_typed)
    command = words_typed[split + 1:]
    try:
        result = perform(parser().parse_args(words_typed[:split]), command)
        if command:
            return result
        print(json.dumps({"ok": True, **result}, indent=1))
        return 0
    except Refused as error:
        print(json.dumps({"ok": False, "code": error.code, "message": str(error), **error.data}, indent=1))
    except (OSError, ValueError, LookupError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print(json.dumps({"ok": False, "code": "Failed", "message": f"{type(error).__name__}: {error}"}, indent=1))
    return NOT_RUN if command else 1


if __name__ == "__main__":
    sys.exit(main())
