# Registry

A host opts in with one registry file. It names the resource types the ledger
knows, the pools that limit how many run at once, and the guard rules that check
commands. Domain plugins ship their part as fragments; the host registry includes
them and sets the host's own values. Hostnames, user names and machine paths
belong in the host registry, never in a skill or a fragment.

- Path: `~/.config/agents-local/resource-coordination/registry.json`;
  `RESOURCE_COORDINATION_REGISTRY` overrides it.
- Check it with `python scripts/guard.py validate`. Unknown keys, wrong types and
  nested-quantifier patterns (`(a*)*`) are errors, so a typo never loads as a
  silently weaker rule.
- `version` is 2. A version 1 file still loads, without types or pools. Turn
  rules (`holder` or `route` modes, `target`, `registered`, or a `mode` on a
  resource) are refused with a message that names the migration.
- Without a registry the guard does nothing, and the ledger has no types or pools.

## Top-level keys

| Key | Meaning |
|---|---|
| `version` | `2` |
| `root` | Ledger root; default `~/.resource-ledger`. `--root` and `RESOURCE_LEDGER_ROOT` take precedence |
| `guard` | Name of the plugin whose installed copy of the guard enforces. Every other copy exits silently. Absent: any copy enforces |
| `interactive` | `false` turns every `ask` into `deny` (see Unattended calls); default `true` |
| `clients` | Agent client processes, for liveness: `{"exe": "<name>"}` with an optional `"cmdline": "<regex>"`. `join` records the nearest ancestor process that matches. An entry with `cmdline` matches only when the command line can be read and matches (never on macOS) |
| `listingTtlSeconds` | How long a listing result stays current; default 60 |
| `pools`, `types` | Below |
| `resources` | Guard rules, below |
| `include` | Globs of fragment files to load |
| `ignore` | Regexes for command parts the guard never judges, such as commit messages |
| `shadow` | `true`, or `{"compare": [command...]}`: evaluate and log, enforce nothing. `RESOURCE_GUARD_SHADOW=1` turns it on only when the registry has no `shadow` key |
| `log` | Guard log path; default `~/.local/state/resource-coordination/guard.log` |

## Keys

A key identity is `type:` followed by parts joined by `/`, such as
`broker:orders` or `image:registry.example%2Fapp/1.4`.

- The bare `type:` is the type root. It overlaps every key of that type, so a
  claim on it covers every instance.
- Two keys overlap when they have the same type and one part list is a prefix of
  the other. A claim on `held` covers `wanted` when `held`'s parts are a prefix of
  `wanted`'s.
- Part values are case-folded. `%`, `/` and control characters are
  percent-encoded, so a value may contain a slash without making a deeper key.
  Empty parts are invalid.
- A part declared `"kind": "path"` is made absolute and normalised first, so two
  spellings of one folder give one key. In a key you write by hand, spell the folder
  as an absolute path with backslashes on Windows, and with each `/` as `%2F`
  elsewhere; the ledger refuses any other spelling and names the right key.
- A resource's `contains` list (below) makes a claim on it also claim the keys it
  contains, transitively. The engine and the guard both apply it.
- `path` resources are separate from keys: an absolute local path covers its
  subtree and never overlaps a key.

## Types

| Field | Meaning |
|---|---|
| `type` | Name: lowercase letters, digits, `.`, `_` and `-`, starting with a letter or digit |
| `owner` | The domain that describes the type, as text |
| `parts` | Ordered list of `{"name", "about"?, "kind"?}`. `kind` is `text` (default) or `path`. A key may give a leading prefix of the parts for a coarser key, never a later part without the earlier ones |
| `pool` | Optional `instance` pool its running instances count against; without one, `start` takes no place |
| `listing` | Optional read-only command that lists instances, below |

## Pools

Pools count instances or slots, never bytes. Sessions judge what one instance
costs this host and agree a size together.

| Field | Meaning |
|---|---|
| `name` | Pool name |
| `kind` | `instance`: running instances of the types assigned to it. `slot`: concurrent `run` operations that name it |
| `size` | Places |
| `max` | Upper limit for `set-policy` raises |
| `locked` | `true`: agents cannot change the size |

`start` takes an instance place and `stopped` gives it back. A running instance
that no session started (`unmanaged`, found by a listing) also takes a place.
`set-policy` stores a new size, with its reason, in the ledger, where it
overrides `size`; it is refused for a `locked` pool or above `max`, and it writes
a host message every session sees. `inspect` reports each pool's `size`, `used`,
`free` and `over` (places in use beyond the size after a cut).

## Listings

A listing tells the ledger which instances are running, including ones no
session started.

| Field | Meaning |
|---|---|
| `command` | Argument array. `command[0]` resolves to an absolute path through `PATH`, never the working directory |
| `format` | `json-array`, `json-lines` or `lines` |
| `parts` | Map of key part to output field. With `lines`, the whole line is the single part |
| `running` | Field whose truthy or nonzero value means running. Absent: every listed instance runs |
| `timeoutSeconds` | 1 to 60; default 20 |

- Listings run only for types in the host registry or in fragments it includes.
  They run outside the ledger lock, in a kill-on-close job with a hard deadline.
- `inspect` with `detect: true` runs the listings, and `adopt` of an instance
  refreshes its type's listing first. Plain `inspect` never runs one.
- A failing listing is recorded in `listings` and never fails `claim` or `start`.
- An instance leaves the ledger through `stopped`, or when two listings at least
  one TTL apart both miss it; never while a live session's claim covers it, and
  never within one TTL of its `start`.

## Rules

`resources` lists the things the guard protects. Each entry has a `key`, rules,
and optional text for deny messages.

| Field | Meaning |
|---|---|
| `key` | The resource's key identity |
| `contains` | Keys a claim on `key` also claims |
| `ambient` | `true` for a dependency every session relies on without a claim, such as a gateway; the deny text then asks for a heads-up to other sessions before a change |
| `why`, `message` | Text for the deny message |
| `rules` | Below |

| Rule field | Meaning |
|---|---|
| `id` | Unique across the whole registry |
| `tool` | Regex over the tool name; default `Bash\|PowerShell\|Monitor`. Other tools match against their input as JSON |
| `command` | Regex, or list of which one must match, at the start of a command: after wrappers, path, quotes and suffix. Quoted or searched text never matches. Write it without `^` |
| `all`, `none` | Regexes that must all match, and that must not match, anywhere in the part |
| `scope` | `command` to match the whole command at once instead of each part |
| `mode` | `claim` (default), `use`, `ask` or `deny` (below) |
| `instance` | Derive the keys from the command (below) |
| `strict` | `true` turns off the one-time retry allowance (below); default `false` |
| `unreadable` | When the ledger cannot be read: `allow` (default), `ask` or `deny` |
| `requires_ledger` | Apply only when the ledger root exists |
| `reason` | Replaces the generated instructions in the deny or ask text |
| `message` | Text for the deny message |

### Modes

| Mode | Allows the call when the calling client session holds |
|---|---|
| `claim` | An exclusive claim, `held` or `attention`, covering every key the command names |
| `use` | Any claim, shared or exclusive, `held` or `attention`, covering them |
| `ask` | The user's approval in a permission prompt |
| `deny` | Nothing; the message says what to do instead |

An `orphaned` claim gives no access. A rule without `instance` checks its
resource's `key` and everything it `contains`.

A non-strict rule lets the identical command (same text and working directory)
through once when it is retried within 10 minutes and no other session holds or
waits for the resource. `deny` rules and `instance` rules never get the
allowance.

### The `instance` condition

```json
{"id": "cluster-lifecycle", "mode": "claim", "all": ["\\bcluster\\s+(?:start|stop)\\b"],
 "instance": {"type": "cluster", "args_after": "\\bcluster\\s+(?:start|stop)\\b",
              "default": {"name": "main"}, "opaque": "\\s(?:-a|--all)\\b",
              "otherwise": "ask", "started": true}}
```

| Field | Meaning |
|---|---|
| `type` | The type whose keys the command names; it must be declared. The rule's mode must be `claim` or `use` |
| `flags` | `{"<part>": ["-e", "--environment"]}`: the flag's value is that part, as `-e x` or `-e=x` |
| `capture` | Regex with named groups equal to part names; `capture_all: true` takes every match |
| `args_after` | Every positional word after this pattern, parsed like a shell (quotes removed, flags and redirections skipped), is a name |
| `cwd` | Regex over the working directory; named groups give parts |
| `default` | Parts used when no other source names them: `{"name": "main"}` |
| `fixed` | Parts that always take this value: `{"<part>": "<value>"}` |
| `strip` | Prefix removed from a part's value: `{"name": "k3d-"}` |
| `map` | Rewrites a part's value: `{"name": {"main": "default"}}` |
| `subkey` | A part, or a list of parts, appended to each key, such as `images` |
| `value_flags` | Flags whose next word is their value, such as `["--timeout"]`, so `args_after` does not read it as a name. Flags listed in `flags` are already skipped |
| `attached_values` | `true`: a one-letter flag in `flags` also takes an attached value, `-eamber` or `-e:amber` |
| `opaque` | Regex: when it matches, the command names instances it does not spell |
| `otherwise` | Decision for an unspelled name without a type-root claim: `ask` (default), `allow` or `deny` |
| `started` | `true` also requires the instance to be recorded running (`start` called), so lifecycle commands respect the pool |

A condition needs at least one name source. Each part takes its value from the
first source that names it, in this order: `flags`, `capture`, `args_after`,
`cwd`, `default`. The first source that names anything decides how many
instances the command names; later sources fill the parts it left out. Then
`fixed` sets its parts, and `strip` and `map` rewrite values.

A relative value from `flags`, `capture` or `args_after` for a `path` part is
resolved against the command's working directory; when that is unknown the name
counts as unspelled.

Every key the command names must be covered. A name the command does not spell
(an `opaque` match, or a value with `$` or `*`) needs a claim on the type root;
without one, `otherwise` applies.

### Unattended calls

`ask` needs a person to answer. It becomes `deny` when any of these holds:

- the registry says `"interactive": false`;
- `RESOURCE_LEDGER_INTERACTIVE=0` is set;
- the hook payload's `permission_mode` is `bypassPermissions` or `dontAsk`;
- the payload has no `transcript_path`: it is not Claude Code's, and a client
  such as Copilot cannot answer a prompt from a hook.

The deny text tells the agent to ask the user to run the command in their own
terminal.

A rule that should fire only when the command is run, not mentioned, uses
`command`:

```json
{"id": "broker-restart", "command": "docker\\s+restart\\b", "all": ["\\bbroker-"]}
```

This matches `sudo docker restart broker-a`, and not `grep "docker restart broker-a" notes`.

## Fragments

A fragment is a registry file a domain plugin ships. It may carry `version`,
`types`, `pools`, `resources` and `ignore`.

- The host registry loads fragments listed under `include`, and every `*.json` in
  a `registry.d` folder beside it. Each `include` glob uses its newest valid match
  (natural version order of the path); a relative glob resolves against the
  registry's folder.
- A fragment's rule IDs are prefixed with its file stem (`<stem>/<id>`), and its
  `ignore` patterns apply to its own rules only.
- A type defined identically twice loads once. A different second definition is
  skipped and reported, and the rest of that fragment still loads.
- The host registry's pool settings win over a fragment's.
- A fragment that fails to parse or validate is skipped and logged; the rest of
  the registry keeps working, and the next guarded call carries a notice.

## Example

One message-broker type whose instances are containers named `broker-*`, a pool
that lets two run at once, and two rules: starting one needs an exclusive claim
and a recorded `start`; stopping or removing one needs an exclusive claim.

```json
{
  "version": 2,
  "root": "~/.resource-ledger",
  "interactive": true,
  "clients": [{"exe": "claude.exe"}, {"exe": "node.exe", "cmdline": "copilot"}],
  "listingTtlSeconds": 60,
  "pools": [
    {"name": "brokers", "kind": "instance", "size": 2, "max": 4, "locked": false}
  ],
  "types": [
    {
      "type": "broker",
      "owner": "messaging",
      "parts": [{"name": "name", "about": "Container name as docker ps prints it"}],
      "pool": "brokers",
      "listing": {
        "command": ["docker", "ps", "--filter", "name=broker-", "--format", "{{json .}}"],
        "format": "json-lines",
        "parts": {"name": "Names"},
        "timeoutSeconds": 20
      }
    }
  ],
  "ignore": ["^\\s*git\\s+commit\\b"],
  "resources": [
    {
      "key": "broker:",
      "why": "other sessions publish to and consume from these brokers",
      "rules": [
        {"id": "broker-start", "mode": "claim",
         "all": ["\\bdocker\\s+(?:start|restart)\\b", "\\bbroker-"],
         "instance": {"type": "broker", "capture": "\\b(?P<name>broker-[\\w.-]+)",
                      "capture_all": true, "started": true}},
        {"id": "broker-stop", "mode": "claim",
         "all": ["\\bdocker\\s+(?:stop|kill|rm)\\b", "\\bbroker-"],
         "instance": {"type": "broker", "capture": "\\b(?P<name>broker-[\\w.-]+)",
                      "capture_all": true}}
      ]
    }
  ]
}
```

With this registry, `docker start broker-orders` passes only for a session that
holds an exclusive claim on `broker:broker-orders` (or `broker:`) and has called
`start` for it, which needs a free place in `brokers`. `docker stop broker-orders`
needs the claim; afterwards the session calls `stopped` to free the place.
`docker ps` and `docker logs` match no rule. The listing finds a broker someone
started by hand, and it counts against the pool as `unmanaged` until a session
adopts it.
