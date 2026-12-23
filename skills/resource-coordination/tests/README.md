# Resource coordination tests

Standard library only, Python 3.9+. From the skill directory, on Windows (`python`) and Linux (`python3`):

```text
python -m unittest discover -s ./tests -p "test_*.py"
python -m unittest discover -s ./tests -p test_integration.py -v
```

Run one suite at a time: parallel runs make the timing-sensitive tests time out.

| Suite | Covers |
|---|---|
| `test_keys.py` | Resource keys: rendering, parsing, case folding, path parts, overlap and coverage |
| `test_types.py` | Validating type definitions, command and tool patterns, overlap between types |
| `test_shell.py` | Reading commands out of Bash and PowerShell lines |
| `test_resource_room.py` | The engine in process, with fake processes, clock and boot: every action and the CLI envelope |
| `test_registry.py` | Loading the optional host file |
| `test_guard.py` | The hook against canned ledger states: decisions, deny text, fail-open, `session-end` |
| `test_integration.py` | CLI, hook and real processes together |

`test_integration.py` runs each command as a child of a stand-in client process
and registers its types for a made-up tool, so it needs no host file. It runs
the calls a deny prints in the platform's own shell: PowerShell on Windows, `sh`
elsewhere. It takes about two minutes.

Every test works in temporary directories. None reads or writes a real ledger
or host file, and none runs a real domain tool. Keep it that way.
