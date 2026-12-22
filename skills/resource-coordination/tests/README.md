# Resource coordination tests

The suites need only the Python standard library and run on Windows as well as
POSIX systems. From the skill directory:

```text
python -m unittest discover -s ./tests -p "test_*.py" -v
python -m unittest discover -s ./tests -p test_keys.py -v
python -m unittest discover -s ./tests -p test_resource_room.py -v
python -m unittest discover -s ./tests -p test_registry.py -v
python -m unittest discover -s ./tests -p test_guard.py -v
python -m unittest discover -s ./tests -p test_integration.py -v
```

| Suite | Covers |
|---|---|
| `test_keys.py` | `scripts/ledger_keys.py`: rendering, parsing, case folding, percent-encoding, path parts, `overlaps`, `covers` and `contains` expansion |
| `test_resource_room.py` | The engine through the `Ledger` class with fake processes, listings, clock and boot: every action, FIFO grants, pools, liveness and the sweep, barriers, `run` outcomes, and the CLI envelope and exit codes |
| `test_registry.py` | `scripts/ledger_registry.py`: loading the host registry, fragments, type deduplication, pool precedence, listing validation, and refusal of Turn rules |
| `test_guard.py` | `scripts/guard.py` against canned ledger states: rule modes, the `instance` condition, command reading, unattended denies, fail-open, Claude and Copilot payloads, and `session-end` |
| `test_integration.py` | The CLI and the guard together, run by stand-in client processes |

`test_integration.py` starts stand-in client processes (on Windows,
`pythonw.exe` from the running interpreter's folder, registered as
`clients: [{"exe": "pythonw.exe"}]`) that run the CLI and the guard as their
children. It covers two sessions in a FIFO wait; a pool of one raised to two
with `set-policy`; a killed client's claims adopted while a live session's
claims stay; an unmanaged instance found by a fake listing; a barrier build
through `run` inside the caller's own claim and freeze; an unattended guard deny
for Claude and Copilot payloads; and a new message-broker type coordinated
through registry data alone. It takes about 75 seconds.

Every test works in temporary directories. None reads or writes
`~/.resource-ledger` or a real registry, and none runs a real domain tool:
listings and scripts are fakes. Keep it that way.
