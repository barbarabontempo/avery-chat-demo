# End-to-end RCA: "Avery said there was a technical issue"

The question from the health check: *a member gets a vague error in the Avery chat. Which service or agent caused it?*

Create the incident with `rca_story.py` (wait 1–2 minutes for data to arrive):

```
.venv/bin/python rca_story.py            # after mode: every fix applied
.venv/bin/python rca_story.py --before   # the same story, instrumented the way Avery is today
.venv/bin/python generate.py --sessions 16   # background members, so the story isn't the only session
```

Every run prints the member ID and the time. That's all a support ticket would contain.

**Fill in from the `rca_story.py` output** (rerun it right before presenting):

| | After | Before |
|---|---|---|
| Ticket: member | `usr.id` `<usr.id>` | `usr.name` "Test Member NNNN" (in prod this would be a real name, i.e. PHI) |
| Ticket: time | from the run | from the run |
| Found during the RCA: RUM session | `<rum session id>` | `<rum session id>` |
| Found during the RCA: conversation | `<conversation id>` | (from the run) |

The answer you'll reach: **the scheduling DB lookup in the provider agent waited 8.5s on a lock held by the nightly schedule sync. The orchestrator gives up after 6s, so it sent the fallback reply.**

---

## Step 1: Find the member's session (RUM)

**After**
- RUM Explorer → Sessions: `@usr.id:<usr.id>`.
- Alternative entry: Error Tracking → issue **"Avery fallback response shown to member"** → Sessions.
- The session timeline shows:
  - views `/benefits` and `/findcare`
  - "click on Chat"
  - `/askai/edge/userInfo` and `/conversations/history` resources, each with an APM trace
  - the WebSocket resource (`betaTrackWebSockets`)
  - the custom action `avery_fallback_response_shown` and the error, carrying `conversation_id`
- Copy the session ID from the side panel.
- *Talk track:* "We know which member, which page, and the exact moment they saw the fallback, without any PHI."

**Before**
- The only handle is `@usr.name`, a person's name. That's not acceptable in prod.
- No action or error marks the bad moment.
- The `/askai` resources have no trace. This is Gap 2.

## Step 2: Go from the session to the agent (RUM → Agent Observability)

**After**
- In the session side panel, click **LLM Traces**. This works because the orchestrator sends the RUM session ID as the LLM Obs `session_id` (Section 4).
- If the button isn't shown, LLM Observability → Traces, `@ml_app:avery-demo-after`, and search the session ID.
- Open the red **orchestrator** trace:
  - **Input:** "Can you find a doctor near me and book a visit?"
  - **Output:** the fallback reply the member saw. This is Gap 3b fixed.
  - **Tags:** `response_type:fallback` and `conversation_id`
  - **Error:** `AgentFallbackResponse`
- Expand the spans. `memory_retrieval`, `guardrail_input`, `intent_classify` and `skill_select` are green. **`agent_invocation` is red: `ReadTimeout` at ~6s.** This is Gap 3a fixed.
- *Talk track:* "The agent tells us which step failed. The orchestrator didn't break; its call to the provider sub-agent timed out."

**Before**
- No LLM Traces button. The agent's `session_id` is Avery's own ID, not the RUM session.
- In `@ml_app:avery-demo-before`:
  - every trace is green, including this one
  - the output reads `<starlette.responses.JSONResponse object…>`
  - you can only guess by timestamp which of dozens of turns belongs to this member

## Step 3: Find out why the sub-agent was slow (Agent Obs → APM)

**After**
- From the `agent_invocation` span, open the APM trace (same trace ID).
- Or search APM Traces: `@correlationId:<conversation id>`.
- The flame graph reads top to bottom:
  1. `avery-demo-edge-api` `websocket.message`
  2. `avery-demo-orchestrator` `POST /invocations`
  3. the httpx call to the provider: **error, `ReadTimeout`, 6.0s**
  4. `avery-demo-provider-agent` `POST /invocations`, which keeps running past the timeout
  5. `avery-demo-data-service` `GET /scheduling/availability`
  6. **`avery-demo-scheduling-db` `SELECT open_slots FROM provider_schedule`: 8.5s, `lock.wait:true`**
- *Talk track:* "The provider agent wasn't broken. It was waiting on the database, and that wait is longer than the orchestrator's 6s budget."

**Before**
- This trace exists and is just as detailed: backend tracing works today.
- But nothing leads here from the member's session or from the green agent trace.
- Someone has to know the time and search APM by service.

## Step 4: Confirm with logs (APM → Logs)

- On the APM trace, open the **Logs** tab. Trace IDs are injected (`DD_LOGS_INJECTION=true`).
- `avery-demo-data-service` WARN: *"provider_schedule lookup slow: waiting on lock held by nightly schedule sync"*.
- `avery-demo-orchestrator` WARN: *"sub-agent call failed, sending fallback"*.
- Or search Logs: `@conversation_id:<conversation id>`.

## Step 5: Root cause, fix, and catching it next time

| | |
|---|---|
| **What the member saw** | "There's a technical issue…" on `/findcare`, at the time the run printed |
| **Failing component** | Orchestrator → provider sub-agent call, `ReadTimeout` at 6s |
| **Root cause** | `provider_schedule` lookup blocked 8.5s by the nightly schedule-sync lock |
| **Fix options** | Move the sync off peak, or stop it holding the lock; give the scheduling lookup its own shorter timeout and a partial answer; align the timeout budgets (orchestrator > provider > DB) |
| **Catch it next time** | Agent Obs monitor on `@ml_app:avery-demo-after @status:error`; RUM monitor on the count of `avery_fallback_response_shown`; APM latency monitor on `avery-demo-scheduling-db` |

---

## Presenting it

1. Start in the **before** column, roughly 2 minutes: "Here's what you can do today." It dead-ends at Step 1 or Step 2.
2. Run **after** end to end, roughly 5 minutes. Each hop is one click, and each click matches a numbered fix in the health check:

| Hop | Health check fix |
|---|---|
| Session → resources with traces | 2a/2b |
| WebSocket resource | 2c |
| LLM Traces button | Section 4 |
| Red span and real output | 3a/3b |
| `usr.id` and fallback action | Section 5 |
| Logs tab | Section 6 |

**If a step comes up empty:**
- **Session not found:** check the sandbox RUM retention filters. The session has an error, so a filter for sessions with errors should keep it.
- **No trace on the `/askai` resources:** turn on **APM Trace** cross-product retention on that filter (Fix 2b). Only sessions after the change are affected.
- **No LLM Traces button:** search LLM Obs with the session ID directly; the data is the same.

## Optional finale: Bits AI does the same RCA by itself

- Open Error Tracking → issue **"Avery fallback response shown to member"** → **Bits Investigation**.
- In the sandbox, its conclusion matched the manual RCA: *"Nightly sync lock blocked availability query… ~8.5 seconds, exceeding the orchestrator's 6-second timeout."*
- Suggested next step: release the sync lock and reschedule the job.
- *Talk track:* "The manual path is the proof that the signals are wired up. Once they are, Bits can walk it for you."
- **Before you share it:** show the Conclusion card, not the whole hypothesis tree. In the 2026-12-03 run, two "verified" hypotheses were unrelated noise ("SDK integration missing", "Error Tracking service degraded"). One also called the app the "booking app", because the early runs shared the dd-rum-booking-demo RUM app.
- Before mode gives Bits no RUM error and green agent spans, so there's far less for it to work with.
