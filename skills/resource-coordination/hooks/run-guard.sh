#!/bin/sh
# Runs guard.py with the first Python 3.9+ found. `py` is tried only on Windows, where a bare
# `python3` can be the Microsoft Store stub. guard.py is looked up beside this script, in
# ../scripts (inside the skill) and in ../skills/resource-coordination/scripts (when a plugin
# promotes this hooks folder to its root). Without the guard or a usable interpreter it exits 0
# silently, so a missing piece never blocks a tool call.
case "$0" in
  */*) base=${0%/*} ;;
  *\\*) base=${0%\\*} ;;
  *) base=. ;;
esac
guard=
for candidate in "$base/guard.py" "$base/../scripts/guard.py" "$base/../skills/resource-coordination/scripts/guard.py"; do
  if [ -f "$candidate" ]; then
    guard=$candidate
    break
  fi
done
[ -n "$guard" ] || exit 0
# Probing starts an interpreter, so the choice is remembered. Only the three known names are
# accepted back, so the file cannot name anything else to run.
cache=${RESOURCE_GUARD_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/resource-guard}
cached=
[ ! -f "$cache/interpreter" ] || read -r cached < "$cache/interpreter"
case "$cached" in
  py|python3|python) ! command -v "$cached" >/dev/null 2>&1 || exec "$cached" "$guard" "$@" ;;
esac
for p in py python3 python; do
  if [ "$p" = py ]; then
    case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) ;; *) continue ;; esac
  fi
  if "$p" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    mkdir -p "$cache" 2>/dev/null && echo "$p" 2>/dev/null > "$cache/interpreter"
    exec "$p" "$guard" "$@"
  fi
done
exit 0
