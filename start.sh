#!/bin/zsh
# Starts the dedicated sandbox Agent + the four demo services. Stop with ./stop.sh
cd "$(dirname "$0")"
KEYFILE=~/.avery-demo/api_key
[ -s "$KEYFILE" ] || { echo "Missing $KEYFILE (sandbox API key)"; exit 1; }
mkdir -p logs agent/run

# Safety: refuse to run if our APM port is owned by anything else (e.g. the IT-managed Agent)
if nc -z localhost 28126 2>/dev/null && [ ! -f agent/run/trace-agent.pid ]; then
  echo "Port 28126 is already in use by another process. Not starting, to avoid sending demo data elsewhere."; exit 1
fi
if [ ! -f agent/run/agent.pid ]; then
  DD_API_KEY=$(cat "$KEYFILE") nohup /opt/datadog-agent/bin/agent/agent run -c ./agent/datadog.yaml > logs/agent.stdout 2>&1 &
  echo $! > agent/run/agent.pid
fi
if [ ! -f agent/run/trace-agent.pid ]; then
  DD_API_KEY=$(cat "$KEYFILE") nohup /opt/datadog-agent/embedded/bin/trace-agent -config=./agent/datadog.yaml > logs/trace-agent.stdout 2>&1 &
  echo $! > agent/run/trace-agent.pid
fi
echo "agents starting…"; for i in {1..40}; do nc -z localhost 28126 2>/dev/null && break; sleep 1; done
# Verify the listener on 28126 is OUR trace-agent
lsof -nP -a -p $(cat agent/run/trace-agent.pid) -iTCP:28126 -sTCP:LISTEN >/dev/null 2>&1 || { echo "28126 is not owned by the demo trace-agent. Aborting."; ./stop.sh; exit 1; }

common=(DD_ENV=demo DD_VERSION=1.0.0 DD_TRACE_AGENT_URL=http://localhost:28126 DD_DOGSTATSD_URL=udp://localhost:28125
        DD_LLMOBS_ENABLED=1 DD_LLMOBS_ML_APP=avery-demo-after DD_LOGS_INJECTION=true DD_TRACE_SAMPLE_RATE=1 DD_RUNTIME_METRICS_ENABLED=true
        DD_REMOTE_CONFIGURATION_ENABLED=false DD_INSTRUMENTATION_TELEMETRY_ENABLED=false)
start() {  # role service port
  env $common ROLE=$1 DD_SERVICE=$2 nohup .venv/bin/ddtrace-run .venv/bin/uvicorn services:app --port $3 --log-level warning \
    > logs/$1.stdout 2>&1 &
  echo $! > agent/run/$1.pid; echo "started $2 on :$3"
}
start data         avery-demo-data-service   9004
start provider     avery-demo-provider-agent 9003
start orchestrator avery-demo-orchestrator   9002
start edge         avery-demo-edge-api       9000
sleep 4
echo "Portal (before): http://localhost:9000/?mode=before"
echo "Portal (after):  http://localhost:9000/?mode=after"
