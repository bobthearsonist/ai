# Resource coordination tests

Standard library only, Python 3.9+. From the skill directory, on Windows (`python`) and on Linux and macOS (`python3`):

```text
python -m unittest discover -s tests -p "test_*.py"
```

| Suite | Covers |
|---|---|
| `test_requirements.py` | The core requirements in the README, one class each, with real processes as clients |
| `test_run.py` | `claim ... -- command`, with clients, wrappers and commands that are killed |
| `test_words.py` | Reading commands, patterns and tool calls |

Every test works in a temporary directory. None reads or writes a real ledger or host file, and none
runs a real domain tool. Keep it that way, and wait for a state rather than a time.

To check a change to how commands are read, also replay the commands in your past session logs through the old and
the new version, and read the differences.
