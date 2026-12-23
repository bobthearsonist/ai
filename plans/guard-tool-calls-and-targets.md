# Guard tool calls and commands on other targets

Goal: the resource-coordination guard judges MCP tool calls, and commands carried
to another machine or container, while the plugin knows no particular tool or
target. Registering a type stays enough.

## Decisions

- A definition declares both in literal words, never regular expressions:
  - `tools`: an MCP tool's name and the arguments that must match.
  - `via`: a command that carries another one to a target (`ssh <host>`,
    `kubectl exec <pod>`), and what to guard there.
- A carried command belongs to its target and never matches a type of this
  machine. A program that no type declares as a carrier is not looked into. When
  a carrier runs itself (`ssh a ssh b`), the last target counts.
- A part's `aliases` give one instance's other names the same key, in claims as
  well as in the guard.
- The ssh-only code goes. `sshpass` stays in the general wrapper list: like
  `sudo`, it runs what follows it and names no target.
- Both fields ship in one PR, because older versions skip a type that uses an
  unknown field: sessions then need one restart, not two.
- Left out: installs of updates other than Home Assistant's own, and shell calls
  to its web API.

## Steps

1. [x] **PR #72**: `tools`, the faster launcher, `via` and `aliases`, with tests and docs.
2. [ ] **Update and re-register `nas`, in one sitting**, with the user's OK. From the first
   restart until 2c is done, most commands sent to the NAS are unguarded.
   a. Update every installed copy of the plugin, Copilot CLI's included, and restart every
      session and client.
   b. Check that nothing older still runs. An older copy ignores a type in the new format,
      and can replace it. Nothing reports a session's version, so compare start times
      (`ps -axo pid,lstart,command`) with the time of the update, and restart every client
      that is older.
   c. Register `nas` with `via` and no `aliases`. This works while a `nas:` key is held.
   d. Run `guard.py validate`, then `guard.py check` with a restart that must match and a
      listing that must not.
3. [ ] **Register `home-assistant`** and check it the same way, including
   `guard.py check --tool`.
4. [ ] **Add the `aliases` to `nas`** once no `nas:` key is held. The user supplies the
   addresses for the private file. A placeholder registers without an error, so check first
   that no `FILL-IN` is left. Then check a command that uses another address of the host.
5. [ ] **Copilot CLI**: add the MCP entry to its hook file (`docs/plugins.md`) and check that a deny appears.
6. [ ] **Machine-local instructions**: the resource-coordination file still says the guard misses MCP tools.
7. [ ] **Old ledger**: with the user, delete `~/.resource-rooms` and
   `~/.config/agents-local/resource-coordination/registry.json.old` once no live session is
   joined to the old ledger.
8. [ ] Delete this plan and the private file below.

The full definitions, new and old, are in
`~/.config/agents-local/resource-coordination/planned-types.json` on the user's machine.
They hold private names, so they never go into this repository.

**Rollback:** older versions skip both types. To go back, register the old `nas` definition
from that file and unregister `home-assistant` before downgrading. After step 4, the old
`nas` definition is refused while a `nas:` key is held, because it removes the aliases.
