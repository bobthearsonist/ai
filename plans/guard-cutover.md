# Resource Coordination - Guard cutover

> How a host moves from a domain plugin's own hard-coded guard hook to the shared guard from this skill, without a gap and without two guards fighting. Nothing here has run yet.

## What each side has

| | Shared guard | A domain plugin's own guard |
|---|---|---|
| Engine | `resource_room.py` | the same engine, vendored in the plugin |
| Guard | this skill's `guard.py`, from the `resource-coordination` plugin | the plugin's own hook script |
| Rules | the host registry (`build_registry.py`) plus fragments | hard-coded in the hook |

## What a hard-coded guard typically does, and how the shared guard expresses it

| Hard-coded guard behaviour | Shared guard |
|---|---|
| Lifecycle commands on a registered target: always denied, route to request/activate/park | `deny` rule with a `registered` condition |
| Lifecycle commands on an untracked target: ask the user | `registered.otherwise: "ask"` |
| Stop or delete of an untracked target: pass | a separate rule with `otherwise: "allow"` |
| A name the command does not spell literally (`--all`, `--config`, `$var`): treated as registered | `registered.opaque` plus `opaque_always` |
| Names derived from a registered target (prefixes, the claimed key) | object `fields` with `template`, `match: prefix` and `strip` |
| Every non-flag word is a name | `registered.args_after` (parsed like a shell) |
| Creating untracked infrastructure: ask | `ask` rule |
| Rebuilds and publishes: always denied | `deny` rule with a `reason` (not `route`, which would let a turn holder run them) |
| Data and live use: allowed only with a runtime use or turn on any target | `holder` rule with `target: "*"` |
| An unreadable ledger asks for lifecycle commands | `unreadable: "ask"` |
| No ledger on the host: nothing applies | `requires_ledger: true` |
| Copilot: both output shapes, a retry where subagent IDs never match | built in, for `holder` and `route` rules |

Expect shadow mode to show differences in client-specific retry semantics and in rules the old guard skipped. Explain each one before switching.

## Steps

1. **Fragment.** Write the plugin's rules as a registry fragment that ships in the plugin. Domain-specific rules stay in the plugin's own repo, never in this public skill. Update the vendored skill to the current release so both run the same engine and guard.
2. **Offline parity.** Replay a corpus of real commands through both guards in the plugin's tests: registered, untracked, opaque, chained, Copilot, unreadable-ledger and no-ledger cases. Fix the fragment until they agree.
3. **Shadow.** On the host, install the `resource-coordination` plugin, list the fragment under `include` in the host registry, and set `"shadow": {"compare": [<command that runs the old hook>]}`. The old guard keeps enforcing; the shared guard logs both decisions, the cwd, tool, client and both reasons. The reference runs alongside the evaluation with a 5 second budget. A crash, bad output or non-zero exit is logged as an error, never as an allow; exit code 2 and `"decision": "block"` count as denies. A reference that runs too long is killed with its whole process group.
4. **Measure.** Read `guard.py report` daily. Switch only when every rule has at least 20 samples (`--min-samples`, default 20), no disagreement is unexplained for a week, every client in use appears, and the ask and unreadable paths have been exercised.
5. **Switch.** Turn shadow off (the shared guard now enforces), confirm a deny in a live session, then release the plugin without its own hook.
6. **Roll back** at any point by turning shadow back on and restoring the plugin's hook.

## Open

- [ ] Confirm how each client loads the plugin's Claude-format hooks
- [ ] Decide whether a domain plugin vendors this skill or depends on the `resource-coordination` plugin
