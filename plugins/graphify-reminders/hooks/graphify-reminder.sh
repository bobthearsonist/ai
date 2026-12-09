#!/usr/bin/env bash
set -euo pipefail
# Advisory hooks must never make an otherwise valid tool call fail.
trap 'trap - EXIT; exit 0' EXIT

case "${1:-}" in
  search|read) mode=$1 ;;
  *) exit 0 ;;
esac

current=$(pwd -P)
scan_root=${GRAPHIFY_REMINDER_SCAN_ROOT:-}
if [ -n "$scan_root" ]; then
  scan_root=$(cd -- "$scan_root" 2>/dev/null && pwd -P) || exit 0
  case "$current/" in
    "$scan_root/"*) ;;
    *) exit 0 ;;
  esac
fi

graph=${current%/}/graphify-out/graph.json
while [ ! -f "$graph" ]; do
  if [ -n "$scan_root" ] && [ "$current" = "$scan_root" ]; then
    exit 0
  fi
  case "$current" in
    /|/[A-Za-z]) exit 0 ;;
  esac
  parent=${current%/*}
  [ -n "$parent" ] || parent=/
  current=$parent
  graph=${current%/}/graphify-out/graph.json
done

# Windows can expose a python3 Store alias even when Python is installed.
if command -v python >/dev/null 2>&1 &&
   python -c 'import sys; sys.exit(sys.version_info.major != 3)' >/dev/null 2>&1; then
  interpreter=python
elif command -v python3 >/dev/null 2>&1 &&
     python3 -c 'import sys; sys.exit(sys.version_info.major != 3)' >/dev/null 2>&1; then
  interpreter=python3
else
  exit 0
fi

case "$mode" in
  search)
    HIT=$("$interpreter" -c "import json,re,sys
try:
 d=json.load(sys.stdin)
 t=d.get('tool_input',d)
 if not isinstance(t,dict): raise ValueError
except (AttributeError,TypeError,ValueError):
 raise SystemExit
command=str(t.get('command') or '').lower()
command_hit=bool(re.search(r'grep|ripgrep|(?:^|[^a-z])(?:rg|find|fd|ack|ag)\s',command))
structured=any(k in t for k in ('pattern','path','glob'))
path=str(t.get('path') or '').replace(chr(92),'/').lower()
path_is_graph='graphify-out' in path.split('/')
sys.stdout.write('1' if command_hit or (structured and not path_is_graph) else '')" 2>/dev/null) || exit 0
    if [ "$HIT" = 1 ]; then
      printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"MANDATORY: graphify-out/graph.json exists. You MUST run `graphify query \"<question>\"` before grepping raw files. Only grep after graphify has oriented you, or to modify/debug specific lines."}}'
    fi
    ;;
  read)
    HIT=$("$interpreter" -c "import json,re,sys
try:
 d=json.load(sys.stdin)
 t=d.get('tool_input',d)
 if not isinstance(t,dict): raise ValueError
except (AttributeError,TypeError,ValueError):
 raise SystemExit
exts={'py','js','ts','tsx','jsx','astro','vue','svelte','go','rs','java','rb','c','h','cpp','hpp','cc','cs','kt','swift','php','scala','lua','sh','md','rst','txt','mdx'}
vals=[str(t.get('file_path') or ''),str(t.get('pattern') or ''),str(t.get('path') or '')]
joined=' '.join(vals).lower().replace(chr(92),'/')
found=set()
for value in vals:
 name=value.lower().replace(chr(92),'/').rsplit('/',1)[-1]
 found.update(re.findall(r'\.([a-z0-9]+)',name))
 for group in re.findall(r'\{([^{}]+)\}',name):
  found.update(item.strip().lstrip('.') for item in group.split(','))
sys.stdout.write('1' if 'graphify-out/' not in joined and found.intersection(exts) else '')" 2>/dev/null) || exit 0
    if [ "$HIT" = 1 ]; then
      printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"MANDATORY: graphify-out/graph.json exists. You MUST run graphify before reading source files. Use: `graphify query \"<question>\"` (scoped subgraph), `graphify explain \"<concept>\"`, or `graphify path \"<A>\" \"<B>\"`. Only read raw files after graphify has oriented you, or to modify/debug specific lines. This rule applies to subagents too \u2014 include it in every subagent prompt involving code exploration."}}'
    fi
    ;;
esac
