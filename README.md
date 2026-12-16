# Avery-style chat demo (sandbox)

A stand-in for Avery Chat, built to show the health check's fixes on real traffic in
Barbara's Datadog sandbox (US1). All data is synthetic, and LLM calls are simulated (no model
provider key, no cost).

| Avery | Demo service | Port |
|---|---|---|
| Chat widget on portal pages (RUM) | `avery-demo-web-ui` (its own RUM app `a3acd8be…`) | 9000 |
| `avery-app-askai-edge-api` | `avery-demo-edge-api`: REST + WebSocket `/askai/edge/ws/conversations` | 9000 |
| Orchestrator on AgentCore | `avery-demo-orchestrator` (Agent Observability, ddtrace) | 9002 |
| Provider / scheduling agents | `avery-demo-provider-agent` (can be slow → timeout) | 9003 |
| DB service | `avery-demo-data-service` (SQLite) | 9004 |

**Two modes, side by side.** Every request carries a mode:
- `?mode=before` reproduces Avery today: no `allowedTracingUrls`, caught errors leave spans OK,
  the agent output is the response object, the session ID is Avery's own, and the user name looks like a real person's (synthetic).
- `?mode=after` applies every fix in the doc: RUM→APM links, WebSocket tracking, RUM session ID passed to the
  agent (LLM Traces / RUM Session buttons), errored agent spans, the real reply as output, a non-PHI `setUser`,
  and fallback and escalation actions.

Filter by mode: Agent Observability `@ml_app:avery-demo-before` vs `avery-demo-after`; APM / RUM `@demo_mode:before|after`
(RUM: `@context.demo_mode`).

Timeouts are scaled down: the orchestrator gives up at **6s** (Avery: 60s) and the slow provider takes **8.5s**.

## Setup on another machine
1. `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` (`rca_story.py` also needs Chrome for Playwright).
2. Install the Datadog Agent binaries at `/opt/datadog-agent` (start.sh runs them with this folder's own config).
3. Put your own sandbox API key in `~/.avery-demo/api_key` (chmod 600).
4. In `agent/datadog.yaml` and `agent/conf.d/avery-demo.d/conf.yaml`, replace `/Users/barbara.bontempo/Downloads/avery-chat-demo` with your path.
5. In `static/portal.html`, set `applicationId` / `clientToken` to a RUM app in your own sandbox.

## Run
```
cd ~/Downloads/avery-chat-demo
./start.sh                                   # own Agent + trace-agent on 28125/28126, then 4 services
.venv/bin/python generate.py --sessions 40   # traffic: both modes, about 4 minutes
./traffic.sh                                 # continuous traffic: 4 members every ~90s (SESSIONS=, PAUSE=, MODE= to change)
open "http://localhost:9000/?mode=after"     # drive it by hand
.venv/bin/python rca_story.py [--before]    # one scripted member for the RCA walkthrough (RCA_WALKTHROUGH.md)
./stop.sh                                    # stops services, agent, and continuous traffic
```
The sandbox API key is read from `~/.avery-demo/api_key` (chmod 600). It is never written into this folder.
**Never change the ports to 8125/8126/8135/8136.** Those belong to the IT-managed Agent on this Mac, which
reports to Datadog's corporate org. `start.sh` refuses to start if 28126 is owned by anything else.

Scenario mix per chat turn: normal 60% · slow_provider 15% (scheduling DB lock wait 8.5s > 6s orchestrator timeout → "technical issue") · memory_403 12% · db_ssl 8% · escalate 5%.

## Before/after screenshots

| Health check section | Before (`mode=before`) | After (`mode=after`) |
|---|---|---|
| 2 · RUM → APM | APM Spans `operation_name:browser.request service:avery-demo-web-ui` → none from before sessions | Same query → traced `/askai/edge/*` calls; RUM resource panel shows the trace |
| 2c · WebSocket | No WebSocket resources | RUM Resources `@resource.type:websocket @context.demo_mode:after` |
| 3a · Hidden errors | Agent Obs `@ml_app:avery-demo-before`: 0% errors, all OK | `@ml_app:avery-demo-after @status:error`: timeouts, 403s, SSL marked |
| 3b · Output | Output = `<starlette.responses.JSONResponse object…>` | Output = the reply the member saw |
| 4 · RUM ↔ Agent Obs | No RUM Session link / no LLM Traces button | Agent trace header: **RUM Session**; RUM session panel: **LLM Traces** |
| 5 · Finding a member | `@usr.name` = "Test Member 1234" | `@usr.id` = UUID; actions `avery_fallback_response_shown`, `avery_escalated_to_advocate` |
| 6 · Logs ↔ traces | (both) Logs tab on APM traces shows the service logs | |
| Browser logs ↔ RUM | No browser logs | Logs `service:avery-demo-web-ui @demo_mode:after` ("chat websocket open", "Avery fallback response shown to member"); each carries the RUM session, so they show in the session's Logs tab |
| 2c · WebSocket turn → session | Chat-turn traces have no link to the RUM session | APM `@rum_session_id:<RUM session id>` finds every chat turn in that session |
| 8 · The use case | "technical issue" turn, status OK | Same turn: red `agent_invocation` with `ReadTimeout`, fallback tag, one click to the RUM session |
