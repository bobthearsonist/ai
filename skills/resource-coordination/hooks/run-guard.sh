#!/bin/sh
# Runs scripts/guard.py with the first Python 3.9+ found. `py` is tried only on
# Windows, where a bare `python3` can be the Microsoft Store stub. With no usable
# interpreter it exits 0 without output, so a missing Python never blocks a tool call.
here=$(cd "$(dirname "$0")/.." && pwd)
for p in py python3 python; do
  if [ "$p" = py ]; then
    case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) ;; *) continue ;; esac
  fi
  if "$p" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    exec "$p" "$here/scripts/guard.py" "$@"
  fi
done
exit 0
