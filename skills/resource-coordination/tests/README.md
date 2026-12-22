# Resource coordination tests

The suites need no external packages. From the skill directory:

```text
python -m unittest discover -s ./tests -p test_resource_room.py -v
python -m unittest discover -s ./tests -p test_guard.py -v
```

`test_resource_room.py` creates unique disposable state, uses fake adapters and scripts
rather than real services, and launches competing Python processes for claims and
wait-and-claim. It covers snapshot integrity, candidate prepare, freeze, run and thaw,
runtime activation and parking, partial-start recovery, stopped descriptor supersession,
adapter rebind and adopt inspection. Do not replace the fake fixtures with live runtime
adapters.

`test_guard.py` runs `scripts/guard.py` against the real coordinator on throwaway roots.
It imports `fcntl`, so it needs a POSIX Python (macOS, Linux or WSL).

The coordinator is standard-library Python. An adapter states its own platform and
dependency requirements, and ships and is tested with its owning skill.
