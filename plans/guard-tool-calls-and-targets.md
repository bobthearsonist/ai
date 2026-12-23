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

1. [ ] **PR #72**: `tools`, the faster launcher, `via` and `aliases`, with tests and docs.
2. [ ] **Restart every open session** once the PR is merged and the plugin updated.
3. [ ] **Register the types**, with the user's OK and only after step 2:
   - `home-assistant`, from the definition in PR #72.
   - `nas`, with its `ssh <host> ...` patterns moved into one `via` entry and the
     host's other addresses as `aliases`. Nothing may hold a `nas:` key then.
4. [ ] **Copilot CLI**: add the MCP entry to its hook file (`docs/plugins.md`) and check that a deny appears.
5. [ ] **Machine-local instructions**: the resource-coordination file still says the guard misses MCP tools.
6. [ ] **Old ledger**: with the user, delete `~/.resource-rooms` and `registry.json.old`
   once no live session is joined to the old ledger.
7. [ ] Delete this plan.
