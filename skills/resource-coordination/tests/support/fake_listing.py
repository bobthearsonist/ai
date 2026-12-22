"""Prints the running instances of one type from a world file the test edits."""
import json
import pathlib
import sys

world = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(json.dumps([{"name": name} for name in world.get(sys.argv[2], [])]))
