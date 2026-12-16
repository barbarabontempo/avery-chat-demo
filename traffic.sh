#!/bin/zsh
# Continuous synthetic members (with the usual error mix) for live RCA demos. Stop with ./stop.sh
cd "$(dirname "$0")"
[ -f agent/run/edge.pid ] || { echo "Demo services aren't running. Run ./start.sh first."; exit 1; }
[ -f agent/run/traffic.pid ] && kill -0 $(cat agent/run/traffic.pid) 2>/dev/null && { echo "Traffic already running (pid $(cat agent/run/traffic.pid))."; exit 0; }
PYTHONUNBUFFERED=1 nohup .venv/bin/python generate.py --forever --sessions ${SESSIONS:-4} --pause ${PAUSE:-90} --mode ${MODE:-both} \
  > logs/traffic.stdout 2>&1 &
echo $! > agent/run/traffic.pid
echo "traffic started (pid $!): ${SESSIONS:-4} members every ~${PAUSE:-90}s, mode ${MODE:-both}. Log: logs/traffic.stdout"
