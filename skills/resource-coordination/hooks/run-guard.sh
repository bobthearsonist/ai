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
  if [ -f "$candidate" ] && [ -r "$candidate" ]; then
    guard=$candidate
    break
  fi
done
[ -n "$guard" ] || exit 0
# A version manager's shim (pyenv, asdf) takes several times longer to start than the guard takes
# to run, so interpreters outside `shims` folders are tried first.
direct=
rest=$PATH:
while [ -n "$rest" ]; do
  folder=${rest%%:*}
  rest=${rest#*:}
  case "$folder" in ''|*/shims|*/shims/) ;; *) direct=$direct${direct:+:}$folder ;; esac
done
locate() { # direct|any, name
  if [ "$1" = direct ]; then # an empty PATH would search the current folder
    [ -n "$direct" ] && (PATH=$direct; command -v "$2")
  else command -v "$2"; fi
}
# Probing starts an interpreter, so the choice is remembered, with the path it led to. A different
# PATH can lead to another interpreter, which is probed again. Only the known words are accepted back
# and the path is only compared, so the file cannot name anything else to run. A shim can lead to
# another interpreter in every folder, so it is asked each time.
cache=${RESOURCE_GUARD_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/resource-guard}
where= name= known=
[ ! -f "$cache/python" ] || read -r where name known < "$cache/python"
case "$where $name" in
  "direct py"|"direct python3"|"direct python")
    python=$(locate "$where" "$name") && [ "$python" = "$known" ] && exec "$python" "$guard" "$@" ;;
esac
for where in direct any; do
  for name in py python3 python; do
    if [ "$name" = py ]; then
      case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) ;; *) continue ;; esac
    fi
    python=$(locate "$where" "$name") || continue
    # Without the Command Line Tools, Apple's python3 only opens a dialog that offers to install them.
    case "$python" in
      /usr/bin/python3|/usr/bin//python3)
        if command -v xcode-select >/dev/null 2>&1; then xcode-select -p >/dev/null 2>&1 || continue; fi ;;
    esac
    real=$("$python" -c 'import sys; sys.version_info < (3, 9) and sys.exit(1); print(sys.executable)' 2>/dev/null) || continue
    if [ "$where" = direct ]; then
      mkdir -p "$cache" 2>/dev/null && printf '%s\n' "$where $name $python" 2>/dev/null > "$cache/python"
    elif [ -x "$real" ]; then
      python=$real # starting the shim a second time would be slow
    fi
    exec "$python" "$guard" "$@"
  done
done
exit 0
