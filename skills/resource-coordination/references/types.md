# Types

A type says what kind of resource exists, how to name one, and which commands and
MCP tool calls change it. It outlives the session that registered it, and the
ledger never runs anything in it.

## Two kinds of resource

```sh
# one always-on instance that everybody shares
ledger.py register gateway --about "The API gateway container" --shared \
  --guard 'docker restart|stop|rm ... gateway'

# several instances, limited by a pool
ledger.py register sandbox --about "labctl sandboxes, as `labctl list` shows them" --pool sandboxes \
  --guard 'labctl stop|delete <name=default>' --start 'labctl up <name=default>'
```

| Option | Meaning |
|---|---|
| `--about` | Required. What it is, and where its names come from |
| `--shared` | One always-on instance. A deny then also asks to warn the other sessions |
| `--pool` | The pool that limits how many run. A new pool has size 1 |
| `--guard` | A command or tool call that changes an instance; it needs an exclusive claim. Repeat it for more |
| `--start` | A command that starts one; it also needs the instance recorded with `start` |
| `--parts` | The names in a key, from wide to narrow: `ns,pod`. Default `name` |
| `--path` | Instances are files or folders. A folder's key covers what is inside it |
| `--alias` | Other names of one instance: `files=192.0.2.10,files.example`. Keys use the first |

Take names from something every session can read, such as a tool's list. Leave
read-only commands out of `--guard` and `--start`.

## Patterns

A pattern is the words of a command: a program, and at least one more word. Quote
it. Words match ignoring case, and with a folder, `user@` or `.exe` around them.

| Pattern | Command | Key |
|---|---|---|
| `docker stop\|rm <name>` | `sudo docker rm -f a b` | `box:a`, `box:b` |
| `docker stop broker-<name>` | `docker stop web broker-a` | `broker:a` |
| `k3d cluster start <name=main>` | `k3d cluster start` | `k3d:main` |
| `docker stop <name> --time\|-t <_>` | `docker stop -t 5 web` | `box:web` |
| `kubectl delete pod <name> -n <ns=default>`, parts `ns,name` | `kubectl -n test delete pod web` | `pod:test/web` |
| `docker compose -f *stacks/web/* up\|down` | `docker compose -f ~/stacks/web/c.yml down` | `web:` |
| `docker restart ... gateway` | `docker restart proxy gateway` | `gateway:` |
| `ssh <host> ... docker stop\|rm` | `ssh me@files 'cd /srv && docker stop web'` | `server:files` |
| `hub__call domain=core service=stop\|restart` | the MCP tool `mcp__hub__call` with those arguments | `hub:` |

- Words must follow each other with only options between them. `...` lets anything
  stand there, and `*` stands for any text inside a word.
- `<name>` takes every further word. `<_>` names nothing: use it after an option
  that takes a value, or the value is read as a name.
- An option followed by `<part>` may stand anywhere in the command.
- A name that is missing or cannot be read (`$X`, a wildcard, `--all`, `xargs`) needs a
  claim on everything before it, up to the whole type.
- What `ssh` runs is matched only by patterns that begin with `ssh`, and never
  by a pattern for this machine.
- Programs that only handle text, such as `git`, `grep` or `cat`, match only patterns
  that begin with that program.
- An MCP pattern begins with the end of the tool's name, server included. Every
  argument it names must match; dots reach nested ones, and one matching list item
  is enough. Never put `<name>` on an argument that can hold a secret.

Test a pattern with `guard.py check '<command>'`.

## Change or remove a type

Send the whole new definition with `--replace <generation>` (from `inspect`) and
`--why`; every session sees the reason. While the type is in use, its parts,
aliases, path kind and pool cannot change, but its patterns can: that is the way out of a
bad one. `register <type> --remove` removes a type that is not in use.

`Overlap` means that another type matches the same commands. Use that type; or,
when they really differ, say how with `--distinct`. A command that matches two
types needs both claims.

## Pools

Change a size after agreeing it with the sessions that use the pool. The same call
makes a pool for `--slot`:

```sh
ledger.py register --pool builds --size 2 --why "agreed; memory allows two"
```
