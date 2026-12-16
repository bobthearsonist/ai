# Resource Coordination - Work machine cutover

> How the work machine moves from its own Turn guard to the shared guard from this skill, without a gap and without two guards fighting. Nothing here has run on the work machine yet.

## What each side has today

| | Home Mac | Work machine |
|---|---|---|
| Engine | `resource_room.py` | the same file, vendored in the work plugin (byte-identical; one release behind on the skill text only) |
| Guard | this skill's `guard.py`, from the `resource-coordination` plugin | the work plugin's own Node guard (`coordination-first.mjs`) |
| Rules | machine registry (`build_registry.py`) | hard-coded in the work guard |
| Use case | Guard mode (side effects) | Turn mode (one stack at a time) |

## What the work guard does, and how the shared guard expresses it

| Work guard behaviour | Shared guard |
|---|---|
| Lifecycle commands on a registered target: always denied, route to request/activate/park | `deny` rule with a `registered` condition |
| Lifecycle commands on an untracked target: ask the user | `registered.otherwise: "ask"` |
| Stop or delete of an untracked target: pass | a separate rule with `otherwise: "allow"` |
| A name the command does not spell literally (`--all`, `--config`, `$var`): treated as registered | `registered.opaque` plus `opaque_always` |
| Names derived from a registered cluster (`k3d-<cluster>-...`), and the claimed cluster key | object `fields` with `template`, `match: prefix` and `strip` |
| Every non-flag word is a name | `registered.args_after` (parsed like a shell) |
| Creating untracked infrastructure: ask | `ask` rule |
| Rebuilds and publishes: always denied | `deny` rule with a `reason` (not `route`, which would let a turn holder run them) |
| Data and live use: allowed only with a runtime use or turn on any target | `holder` rule with `target: "*"` |
| An unreadable ledger asks for lifecycle commands | `unreadable: "ask"` |
| No ledger on the machine: nothing applies | `requires_ledger: true` |
| Copilot: both output shapes, a retry where subagent IDs never match | built in, for `holder` and `route` rules |

Known differences that will show up in shadow mode: the work guard's once-per-session denial for Copilot against the shared guard's once-per-command retry, and the launch-script rule asking for an absolute script path that the work guard skips.

## Steps

1. **Fragment.** Write the work guard's rules as a registry fragment in the work plugin (it stays in the work repo; nothing employer-specific goes into the public skill). Update the vendored skill to the current release so the work plugin and this plugin run the same engine and guard.
2. **Offline parity.** Replay a corpus of real commands through both guards in the work repo's tests: registered, untracked, opaque, chained, Copilot, unreadable-ledger and no-ledger cases. Fix the fragment until they agree.
3. **Shadow.** On the work machine, install the `resource-coordination` plugin, list the fragment under `include` in the machine registry, and set `"shadow": {"compare": ["node", "<path to coordination-first.mjs>"]}`. The work guard keeps enforcing; the shared guard logs both decisions, the cwd, tool, client and both reasons. The reference runs alongside the evaluation with a 5 second budget. A crash, bad output or non-zero exit is logged as an error, never as an allow; exit code 2 and `"decision": "block"` count as denies. A reference that runs too long is killed with its whole process group.
4. **Measure.** Read `guard.py report` daily. Switch only when every rule has at least 20 samples (`--min-samples`, default 20), no disagreement is unexplained for a week, both Claude Code and Copilot appear, and the ask and unreadable paths have been exercised.
5. **Switch.** Turn shadow off (the shared guard now enforces), confirm a deny in a live session, then release the work plugin without its hook.
6. **Roll back** at any point by turning shadow back on and restoring the work plugin's hook.

## Open

- [ ] Confirm how Copilot loads the plugin's Claude-format hooks on the work machine
- [ ] Decide whether the work plugin keeps vendoring the skill or depends on the `resource-coordination` plugin
