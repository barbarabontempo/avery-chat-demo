#!/bin/zsh
cd "$(dirname "$0")"
for f in agent/run/*.pid; do [ -f "$f" ] && kill $(cat "$f") 2>/dev/null; rm -f "$f"; done
echo "stopped demo services and the demo agent"
