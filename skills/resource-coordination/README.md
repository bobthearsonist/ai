# Resource coordination

## Why it exists

Several AI agent sessions on one machine often use the same clusters, containers and checkouts.
Without coordination, one stops what another is testing, or rebuilds files another has loaded.
This gives them a shared record of who holds what, and a way to wait their turn.

## Core requirements

1. Sessions on one machine never trample each other's live work.
2. Registering a resource is enough to manage it: no skill, plugin, code or file changes.
3. Every session finds the same resource under the same name.
4. Each kind of resource has a limit on how many run at once, which sessions can agree to change.
5. Compatible work shares, and conflicting work waits in one fair queue.
6. A dead session never blocks the machine, and a live one is never taken over.
7. It works unattended, with no prompts for a person.
8. A guard catches sessions that forget, and a mistake in it cannot lock anyone out.
9. It only coordinates: agents run their own tools, on one machine.

## How it works

### The parts

```mermaid
flowchart LR
    S["Agent sessions"] -->|"JSON requests"| C["CLI: resource_room.py"]
    C -->|"reads and writes"| L[("Ledger state on disk")]
    S -->|"shell command or MCP call"| G["Guard hook"]
    G -->|"reads directly"| L
    G -->|"if allowed"| T["The agents' own tools"]
    T --> R["Clusters, containers, checkouts"]
```

Sessions talk to the ledger through a command-line tool, and there is no server to run.
The guard is a hook that runs before each shell command and MCP tool call and reads the ledger state itself.
If there is no ledger, or the guard cannot read it, the call is allowed.

There are two kinds of resource. Some are one always-on instance that everybody shares, such as a
gateway: many sessions rely on it, one changes it, and it is never stopped to make room.
Others can run as several instances, such as clusters, and a pool limits how many run at once.

### Claim and queue

```mermaid
sequenceDiagram
    participant A as Session A
    participant L as Ledger
    participant B as Session B
    participant C as Session C
    A->>L: claim sandbox demo, exclusive
    L-->>A: granted
    B->>L: claim sandbox demo, exclusive, wait
    C->>L: claim sandbox demo, shared, wait
    A->>L: release
    L-->>B: granted
    B->>L: release
    L-->>C: granted
```

A session claims a resource as `exclusive` to change it, or `shared` to rely on it.
Shared claims can be held together. Anything that conflicts waits in one first-come queue.

### Register, then guard

```mermaid
sequenceDiagram
    participant A as Session A
    participant L as Ledger and guard
    participant B as Session B
    A->>L: register type sandbox
    A->>L: claim sandbox demo
    B->>L: shell command "labctl stop demo"
    L-->>B: denied, with the requests to run
    B->>L: claim sandbox demo, wait
    A->>L: release
    L-->>B: granted
    B->>L: shell command "labctl stop demo"
    L-->>B: allowed
```

Any session can register a new type of resource, including which command words and MCP tool calls change it.
From then on every session sees it. A denied session is told what to request and who is in the way.

### Freeze, build, verify

```mermaid
sequenceDiagram
    participant A as Builder
    participant L as Ledger
    participant B as Editor
    A->>L: claim the stack
    A->>L: cohort listing Builder and Editor
    B->>L: ready, stops editing
    A->>L: ready
    A->>L: freeze
    A->>L: run the build script
    Note over A: verify against the stack
    A->>L: thaw
    A->>L: release
    Note over B: edits again
```

A barrier lets one session build from a checkout that others are editing.
Everyone listed promises to stop editing, the builder freezes the checkout, builds and checks, then thaws it.

## Quick start

You need Python 3.9 or later. `labctl` is a made-up tool that runs named sandboxes.
Run these from this folder, replacing each `<...>` with the value an earlier call returned.
On Windows PowerShell 5.1, put the JSON in a file and pass `--request-file` instead.

```sh
# join returns sessionId and roomId
python scripts/resource_room.py --action join --request-json '{"purpose": "try it", "roomKey": "demo"}'

# register the type once; every session then sees it
python scripts/resource_room.py --action register --request-json '{"sessionId": "<sessionId>", "newPool": true,
  "definition": {"type": "sandbox", "about": "labctl sandboxes, by name", "pool": "sandboxes",
    "guard": ["labctl stop|delete <name>"], "starts": ["labctl up <name>"]}}'

# claim returns claimId
python scripts/resource_room.py --action claim --request-json '{"sessionId": "<sessionId>", "roomId": "<roomId>",
  "resources": [{"kind": "key", "identity": "sandbox:demo", "mode": "exclusive"}],
  "wait": {"timeoutMs": 60000}}'

# record the instance before starting it
python scripts/resource_room.py --action start --request-json '{"sessionId": "<sessionId>", "roomId": "<roomId>",
  "instance": "sandbox:demo"}'
# now run: labctl up demo
# ... work ...
# then run: labctl stop demo, and check that it is gone

python scripts/resource_room.py --action stopped --request-json '{"sessionId": "<sessionId>",
  "instance": "sandbox:demo"}'
python scripts/resource_room.py --action release --request-json '{"sessionId": "<sessionId>",
  "claimIds": ["<claimId>"]}'
python scripts/resource_room.py --action leave --request-json '{"sessionId": "<sessionId>"}'
```

The CLI works without the guard. To get the guard hook, see
[how it is installed](https://github.com/bobthearsonist/ai/blob/main/docs/plugins.md#resource-coordination-guard-hooks).

## What it does not do

- It covers one machine. Sessions on other machines, or inside WSL, use their own ledgers.
- It is cooperative: it works when sessions claim what they use.
- The guard checks shell commands and MCP tool calls, not file edits.
- It is not a security boundary. A command hidden in a script or an alias gets past the guard.
- It never starts or stops anything on its own. Agents run their own tools, or hand `run` a script.

## Where to read more

- [Types](references/types.md): registering resources, command and tool patterns, pools and the host file.
- [Protocol](references/room-protocol.md): every request, result and error code.
- [Barriers](references/barriers.md): building from a shared checkout.
- [Guard](references/guard-mode.md): what the hook checks and how it reads a command or an MCP call.
- [Recovery](references/recovery.md): dead sessions, leftover claims and reboots.
- [Tests](tests/README.md): what is covered and how to run it.
