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
    S["Agent sessions"] -->|"calls"| C["CLI: ledger.py"]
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

### A claim for one command

```mermaid
sequenceDiagram
    participant A as Builder
    participant L as Ledger
    participant B as Editor
    B->>L: claim repo/src
    A->>L: claim repo, wait, then run the build
    B->>L: release
    L-->>A: granted, and the build starts
    B->>L: claim repo/src, wait
    Note over A: the build ends
    L-->>B: granted
```

`claim ... -- command` holds the claim exactly as long as the command runs, even when the session
or its client ends first. If the command fails or is killed, the next session to claim the resource is told to
check it. The same claim builds safely from a checkout that others are editing.

## Quick start

You need Python 3.9 or later. `labctl` is a made-up tool that runs named sandboxes.
Run these from this folder.

```sh
# register the type once; every session then sees it
python scripts/ledger.py register sandbox --about "labctl sandboxes, by name" --pool sandboxes \
  --guard 'labctl stop|delete <name>' --start 'labctl up <name>'

python scripts/ledger.py claim sandbox:demo --for "try it" --wait 60
python scripts/ledger.py start sandbox:demo
# now run: labctl up demo
# ... work ...
# then run: labctl stop demo, and check that it is gone
python scripts/ledger.py stopped sandbox:demo
python scripts/ledger.py release

# or hold a claim only while one command runs
python scripts/ledger.py claim sandbox:demo --for "test it" -- labctl test demo
```

A session is recognised by the ID that Claude Code and Copilot CLI give their shells. Elsewhere, pass
`--session` with any name of your own.

The CLI works without the guard. To get the guard hook, see
[how it is installed](https://github.com/bobthearsonist/ai/blob/main/docs/plugins.md#resource-coordination-guard-hooks).

## What it does not do

- It covers one machine. Sessions on other machines, in containers or inside WSL use their own ledgers. If
  containers do share a ledger's folder, claims hold between them, but the claim of a container that died
  stays until a person clears it, because no other container can see that it is gone.
- It is cooperative: it works when sessions claim what they use.
- The guard checks shell commands and MCP tool calls, not file edits.
- It is not a security boundary. A command hidden in a script or an alias gets past the guard.
- It never starts or stops anything on its own. Agents run their own tools, or hand it a command to run under a claim.

## Where to read more

- [Types](references/types.md): registering resources, patterns and pools.
- [Guard](references/guard.md): what the hook checks, and where it can miss.
- [Tests](tests/README.md): what is covered and how to run it.
