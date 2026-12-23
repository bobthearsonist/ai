# Types

A type says what kind of resource exists, how to name one and which commands
and MCP tool calls change it. It is stored for the whole ledger root, outlives the session that
registered it, and is inert: the ledger never runs anything in it.

## Two kinds of resource

- **One always-on instance that everybody shares**, such as a gateway, a database
  server or the network. Register it with `"shared": true`. Many sessions rely on it
  at once, one changes it under an exclusive claim, and it is never stopped to make
  room, so it takes no `pool` and no `starts`:

  ```json
  {"type": "gateway", "about": "The API gateway container", "shared": true,
   "guard": ["docker restart|stop gateway-<name>"]}
  ```

- **Something that can run as several instances**, such as stacks or clusters. A
  `pool` limits how many run at once, and each is recorded with `start` and
  `stopped`, like the sandboxes below.

## Register

`labctl` is a made-up tool that runs named sandboxes:

```json
{"sessionId": "<sessionId>", "newPool": true,
 "definition": {
   "type": "sandbox",
   "about": "labctl sandboxes on this host",
   "parts": [{"name": "name", "about": "the name `labctl list` shows"}],
   "pool": "sandboxes",
   "guard": ["labctl stop|delete <name=default> --grace <_>"],
   "starts": ["labctl up <name=default> --grace <_>"],
   "listing": "labctl list --json"}}
```

Then claim `sandbox:demo`, `start` it and run `labctl up demo`; another session's
`labctl stop demo` is denied meanwhile. `register` also takes
`expectedGeneration`, `reason` and `distinctFrom`.

| Field | Meaning |
|---|---|
| `type` | Required. Letters, digits, `.`, `_` and `-` |
| `about` | Required. What the resource is and where its name comes from |
| `parts` | `[{"name", "kind"?, "about"?, "aliases"?}]`; `kind` is `text` (default) or `path`. Default: one text part, `name`. [Aliases](#aliases) are an instance's other names |
| `pool` | The pool that limits how many run at once |
| `guard` | Patterns of commands that change an instance |
| `starts` | Patterns of commands that start one |
| `tools` | [Patterns of MCP tool calls](#tools) that change an instance |
| `via` | [Commands that carry another one](#via) to a machine or container, and what to guard there |
| `shared` | `true` for one always-on instance that everybody shares. A deny then also asks to warn the other sessions. Default `false` |
| `listing` | Text telling agents how to see what is running |

A definition is at most 4 KB, counted with its defaults filled in; a `distinctFrom`
reason at most 500 characters.

## Keys

A key is `type:part/part`, such as `sandbox:demo`, and is case-insensitive.
A key covers every longer key that begins with its parts, and `type:` covers
every instance: claims on `pod:test` and `pod:test/web` conflict, claims on
`pod:test` and `pod:prod` do not.

A `path` part is one folder or file, resolved against the working directory, and
does not cover what is inside it; to claim a subtree, use a `path` resource.

Between parts `/` separates; inside a name it is written `%2F`: the image `org/app` is
`image:org%2Fapp`, and a folder on Linux is `app:%2Fsrv%2Fapp`. A key with more parts
than the type declares is refused, with the key to use.

### Choose parts

- Take each part from something every session can read: a name the tool lists, a
  folder, a namespace. Say which in `about`.
- Use a part, not a literal name: one type `broker` with `<name>`, not a type
  per broker.
- Order parts from wide to narrow (`ns`, then `name`), so that a shorter key
  covers the longer ones. A pattern that names a later part must name the
  earlier ones.
- Use `"kind": "path"` when a folder identifies the instance, as with a stack run
  from a checkout.

### Aliases

When one instance has several names, such as a host with an address and a short name, give
its text part `aliases`: the name that keys use, then the others.

```json
{"name": "host", "aliases": {"files": ["files.example", "192.0.2.10"]}}
```

`server:192.0.2.10` is then the same key as `server:files`, in claims and in commands. Write
the plain names, not the `%2F` form that keys use.

## Patterns

A pattern is the words of a command: a program and at least one more word.
Words match ignoring case, and the program may be typed with a folder or `.exe`.
Words are literal: no wildcards, and no quotes. A command matches when it has the
pattern's words in order.

| Pattern | Command | Key named |
|---|---|---|
| `k3d cluster stop\|delete <name>` | `k3d cluster delete dev` | `k3s:dev` |
| `k3d cluster start <name=k3s-default>` | `k3d cluster start` | `k3s:k3s-default` |
| `k3d image import --cluster\|-c <name=k3s-default>` | `k3d image import app.tar -c dev` | `k3s:dev` |
| `docker stop broker-<name>` | `docker stop web broker-a` | `broker:a` |
| `docker stop <name> --time\|-t <_>` | `docker stop -t 5 web` | `box:web` |
| `appctl down --volumes\|-v` | `appctl down -v` | `app:` |
| `appctl down --volumes\|-v` | `appctl down` | no match |
| `aspire run --project <dir=.>` with a `path` part | `aspire run` | `aspire:` + the working folder |
| `kubectl delete pod <name> -n <ns=default>` with parts `ns`, `name` | `kubectl -n test delete pod web` | `pod:test/web` |
| `labctl.py stop <name>` | `python3 tools/labctl.py stop a` | `lab:a` |

- `a|b`: alternatives. `<part=default>`: the default applies when the command
  leaves the part out. `prefix-<name>`: only words with the prefix count, and the
  key drops it.
- `<_>`: a word, or a flag's value, that names nothing. Declare each flag of the
  tool that takes a value and is not a name, or the value can be read as one
  (`docker stop -t 5 web` would also name `5`).
- A flag with no `<part>` after it must be present for the pattern to match; `-af`
  counts as `-a` and `-f`.
- The last positional part takes every further word: `docker stop a b` names two.
- A script is written by its file name (`labctl.py`); the pattern also matches it
  run through `python`, `node` or a shell. A pattern cannot start with the
  interpreter, or with a wrapper such as `sudo`, `bash` or `cd`.
- A pattern sees only the words of this machine's command. For one that runs on another
  machine or in a container, use [`via`](#via). A `guard` pattern such as `ssh <host> reboot`
  misses quoted commands and options, and reads `me@box` as another name than `box`: move it
  to `via`.

The name cannot be read when the command spells it with `$`, a wildcard or a
substitution, uses `-a` or `--all`, takes it from `xargs`, or the pattern has no
part for it. The command then needs a claim on `type:`.

## `guard` and `starts`

`guard` commands need an exclusive claim on the key they name: stop, delete,
rebuild, deploy. `starts` commands also need the instance recorded with `start`,
which takes its pool place (not checked when the name cannot be read). A `starts`
pattern names every part, or none. Leave
read-only commands out of both.

## `via`

A `via` entry names a command that carries another one to a target, and guards what it
carries. The guard knows no such command by itself: `ssh`, `kubectl exec`, `docker exec` or
`wsl` count once a type declares them.

```json
{"type": "server", "about": "Servers, by host name",
 "parts": [{"name": "host", "aliases": {"files": ["192.0.2.10"]}}, {"name": "area"}],
 "via": [{"command": "ssh <host> -B|-b|-c|-D|-E|-e|-F|-I|-i|-J|-L|-l|-m|-O|-o|-P|-p|-Q|-R|-S|-W|-w <_>",
          "shell": true,
          "after": ["://", "@"], "before": [":", "/"],
          "guard": ["docker restart|stop <_>", "reboot"]}]}
```

`ssh -p 22 me@192.0.2.10 'cd /srv && sudo docker stop web'` then needs `server:files`.

| Field | Meaning |
|---|---|
| `command` | Required. A pattern of the carrier up to its target. The carried command starts at the next word that is not an option |
| `guard` | Required. Patterns of the carried commands that need the claim. One word, such as `reboot`, is enough |
| `shell` | `true` when a shell on the target reads the words again, as with `ssh`. A heredoc is then a script too. Default `false`: the words run as given, as with `kubectl exec` |
| `after` | Texts that end what comes before the target's name: `@` turns `me@box` into `box` |
| `before` | Texts that begin what comes after it: `:` turns `box:22` into `box` |

- **Declare every option of the carrier that takes a value**, as `--long|-s <_>`. Otherwise
  its value is read as the target. Attached and grouped letters (`-p22`, `-tp 22`) are understood.
- `guard` patterns follow the [rules above](#patterns), and can name the parts that `command`
  does not. Wrappers and an inner `sh -c '...'` are read through on the target as well.
- A carried command matches only the `via` entries of its carrier, never a pattern for this
  machine: `docker stop <name>` in another type does not see it.
- When a carrier runs itself, as in `ssh a ssh b reboot`, the last target counts. A
  carrier inside a different one is not followed.
- The separators are plain texts, so an IPv6 address as the target is not read correctly.

A container example, with parts `ns` and `pod`:

```json
{"command": "kubectl exec <pod> --namespace|-n <ns=default> --container|-c <_>",
 "after": ["/"], "guard": ["nginx -s reload"]}
```

## `tools`

A `tools` pattern names an MCP tool, then the arguments that must match. Like a
`guard` command, a matching call needs an exclusive claim on the key it names.

```json
{"type": "home-hub", "about": "The home automation hub", "shared": true,
 "guard": ["hubctl core restart|stop"],
 "tools": ["hub-mcp__restart",
           "hub-mcp__call_service domain=core|host service=restart|stop",
           "hub-mcp__call_service domain=update service=install data.entity_id=all|update.core"]}
```

- The name matches the whole tool name, or its end after `__` or `-`, because clients put
  the server's name first: `hub-mcp__restart` is `mcp__hub-mcp__restart` in Claude Code, or
  `mcp__gateway__hub-mcp__restart` behind a gateway. A pattern with a server's name also matches
  after one `_`, as in `mcp__plugin_home_hub-mcp__restart` from a plugin. Keep enough of the
  name to tell it from other servers' tools.
- Every `argument=value` must match, in any order; arguments the pattern does not name are
  ignored. Values are literal words with `a|b` for alternatives, and ignore case. Argument
  names do not ignore case.
- Dots reach nested arguments: `data.entity_id`. In a list, or a text with commas, one
  matching item is enough.
- `<part>`, `<part=default>` and `prefix-<part>` name the instance as in commands:
  `box-mcp__stop name=<name>`. When the name is missing or cannot be read, the call needs
  `type:`.
- Never bind a part to an argument that can hold a password, a token or a message: its value
  becomes the key, which a deny shows and the ledger stores.
- There is no pattern for "any call without this argument".

## Fields that older versions refuse

Versions of this skill from before `tools`, `via` and `aliases` skip a type that uses one of
them, with a warning. They then guard none of its commands and refuse claims on it. They also
let a session register a plain type over it without being asked for a generation, and two
sessions can then hold one resource. **Update every session and client on the host before
registering a type with these fields.** Types without them are stored exactly as before.

This version refuses to replace a definition that it cannot read unless the request gives
`expectedGeneration` and a `reason`.

## Overlap

Two types may not own words that one command could match unless the registrar
says why they differ; otherwise one resource gets two names. The comparison uses
the positional words, not flags; for `via`, the carrier's words and then the carried ones; for `tools`, the tool's name and the arguments
both patterns name. `Overlap` shows the existing type in
`data.type`. Use that type; or, when the two really differ, add the reason:

```json
{"sessionId": "<sessionId>",
 "distinctFrom": {"broker": "any other container; brokers are the ones named broker-*"},
 "definition": {"type": "container", "about": "Local containers, named as `docker ps` shows them",
                "guard": ["docker stop|rm|restart <name> --time|-t <_>"]}}
```

A command that matches both types, such as `docker stop broker-a`, needs both claims (here with a
`broker` type guarding `docker stop|rm broker-<name>`).

## Change a definition

Send the whole new definition with `expectedGeneration` (the type's `generation`
from `inspect`) and a `reason`, which other sessions get as a host message.
Registering an identical definition succeeds with `changed: false`; with a new
`distinctFrom`, it adds that reason.

While the type is in use (a claim, a queued request, a barrier or a recorded
instance has one of its keys), `parts`, their `aliases` and `pool` cannot change and the type
cannot be removed. `guard`, `starts`, `tools` and `via` can always change: that is the way out of
a bad pattern.

## Remove or merge

```json
{"sessionId": "<sessionId>", "type": "mq", "into": "broker", "reason": "same containers as broker"}
```

Sessions still on version 0.5.0 of this skill see neither types nor aliases: until
they end, they can claim `mq:orders` beside your `broker:orders`.

`unregister` removes a type that is not in use. With `into`, which needs the same
part kinds, the old name becomes an alias: its keys resolve to the new type, its
notes move there, and older aliases follow. `dropped` in the result lists the old
type's patterns that the new one does not have: add them to it, or nothing guards
those commands. The merge is refused while the old type's parts have `aliases` that the new
one lacks, because one instance would get two keys: add them to the new type first.
`unregister` on an alias removes the alias.

## `listing` and `report`

`listing` is text for agents, such as the command that shows what is running. You
run it, then tell the ledger every instance of the type that is running:

```json
{"sessionId": "<sessionId>", "type": "sandbox", "running": ["sandbox:demo"]}
```

`report` returns `{unmanaged, absent, cleared}`. A running instance that nobody
started is flagged `unmanaged` and takes a pool place. A recorded instance that is
missing is cleared only when two reports at least 60 seconds apart both miss it,
never while a live session's claim covers it, and never within 60 seconds of its
`start`. Report only a complete answer from the tool: after an error, do not
report.

## Pools

An **instance** pool limits the running instances of the types that name it; a
**slot** pool limits `run` scripts. Types can share a pool. An unknown pool is refused (`UnknownPool`, with
`data.pools`) unless the request says `newPool: true`, which creates it with
size 1. Change a size with `set-policy`, after agreeing it with the sessions that
use the pool:

```json
{"sessionId": "<sessionId>", "pool": "sandboxes", "size": 2, "reason": "agreed with the other sessions; RAM allows two"}
```

## The host file

Optional, and edited only by a person: never create or change it. It is
`~/.config/agents-local/resource-coordination/registry.json`
(`RESOURCE_COORDINATION_REGISTRY` or `--registry` names another).

```json
{"root": "~/.resource-ledger",
 "pools": [{"name": "sandboxes", "max": 3}, {"name": "builds", "kind": "slot", "size": 1, "locked": true}]}
```

| Key | Meaning |
|---|---|
| `root` | The ledger's folder |
| `log` | The guard's log file |
| `guard` | The plugin whose copy of the guard enforces |
| `clients` | How client processes are recognised for liveness |
| `shadow` | The guard logs decisions and enforces nothing |
| `pools` | `name`, `kind`, `size`, `max`, `locked`: `set-policy` cannot change a locked pool or exceed `max` |

A pool without `kind` keeps the kind it has in the ledger, else `instance`. Other
keys are ignored, with one warning that names them (`version` without one).
