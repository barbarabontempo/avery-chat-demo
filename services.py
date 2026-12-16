"""
Avery-style chat demo backend. One file, four services, chosen by ROLE:

  ROLE=edge          avery-demo-edge-api        :9000  portal page, REST, WebSocket chat
  ROLE=orchestrator  avery-demo-orchestrator    :9002  Agent Observability orchestrator
  ROLE=provider      avery-demo-provider-agent  :9003  sub-agent (can be slow -> timeout)
  ROLE=data          avery-demo-data-service    :9004  profile / memory / conversation store

Every request carries x-demo-mode: before | after.
  before = how Avery is instrumented today (the gaps in the health check)
  after  = every fix from the health check applied
All data is synthetic. No real member data, no real LLM calls (LLM spans are simulated).
"""
import asyncio, json, logging, os, random, sqlite3, sys, time, uuid

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from ddtrace import tracer
from ddtrace.llmobs import LLMObs

ROLE = os.environ["ROLE"]
HERE = os.path.dirname(os.path.abspath(__file__))
ORCH_URL = "http://localhost:9002"
PROV_URL = "http://localhost:9003"
DATA_URL = "http://localhost:9004"
ORCH_TIMEOUT_S = 6.0          # scaled down from Avery's 60s so the demo runs quickly
SLOW_PROVIDER_S = 8.5         # longer than the orchestrator timeout -> "technical issue"
MODEL = "gpt-4o-2024-11-20"
FALLBACK = "There's a technical issue and I'm unable to pull up that information right now. Please try again in a few minutes."


# ---------------------------------------------------------------- logging (trace-id injected)
class JsonFmt(logging.Formatter):
    def format(self, r):
        d = {"timestamp": int(r.created * 1000), "level": r.levelname, "message": r.getMessage(),
             "logger": r.name, "service": os.environ.get("DD_SERVICE"), "env": os.environ.get("DD_ENV")}
        for k in ("dd.trace_id", "dd.span_id"):
            v = getattr(r, k, None)
            if v not in (None, "0", 0): d[k] = str(v)
        for k in ("conversation_id", "demo_mode", "scenario"):
            if hasattr(r, k): d[k] = getattr(r, k)
        return json.dumps(d)

log = logging.getLogger(ROLE)
log.setLevel(logging.INFO)
_h = logging.FileHandler(os.path.join(HERE, "logs", f"avery-demo-{ROLE}.log"))
_h.setFormatter(JsonFmt()); log.addHandler(_h)

app = FastAPI()
client = httpx.AsyncClient(timeout=30)


def mode_of(req_headers) -> str:
    m = req_headers.get("x-demo-mode", "after")
    return m if m in ("before", "after") else "after"


def tag_root(mode, conversation_id=None):
    s = tracer.current_root_span() or tracer.current_span()
    if s:
        s.set_tag("demo_mode", mode)
        if conversation_id: s.set_tag("correlationId", conversation_id)


async def fake_llm(name, system, user, answer, in_tok, out_tok, latency):
    """A simulated model call that shows up in Agent Observability as an LLM span."""
    with LLMObs.llm(model_name=MODEL, model_provider="openai", name=name) as sp:
        await asyncio.sleep(latency)
        LLMObs.annotate(span=sp,
                        input_data=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                        output_data=[{"role": "assistant", "content": answer}],
                        metrics={"input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": in_tok + out_tok})


def mark_error(span, mode):
    """Gap 3a fix: only the 'after' mode marks caught exceptions on the agent span."""
    if mode == "after":
        span.set_exc_info(*sys.exc_info())


# ================================================================== EDGE API (:9000)
if ROLE == "edge":
    @app.get("/")
    async def portal():
        return FileResponse(os.path.join(HERE, "static", "portal.html"))

    @app.get("/static/{name}")
    async def static(name: str):
        return FileResponse(os.path.join(HERE, "static", name))

    @app.get("/askai/edge/userInfo")
    async def user_info(request: Request):
        tag_root(mode_of(request.headers))
        await asyncio.sleep(random.uniform(0.03, 0.12))
        return {"plan": "PPO Gold", "lob": "commercial", "chat_enabled": True}

    @app.post("/askai/edge/conversations/history")
    async def history(request: Request):
        body = await request.json()
        mode = mode_of(request.headers); tag_root(mode, body.get("conversation_id"))
        r = await client.post(f"{DATA_URL}/conversation/history", json=body, headers={"x-demo-mode": mode})
        return r.json()

    @app.websocket("/askai/edge/ws/conversations")
    async def ws_conversations(ws: WebSocket):
        await ws.accept()
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                mode = msg.get("mode", "after")
                # One trace per chat turn (WebSocket messages carry no trace headers).
                span = tracer.start_span("websocket.message", service=os.environ["DD_SERVICE"],
                                         resource="WS /askai/edge/ws/conversations", span_type="web",
                                         child_of=None, activate=True)
                span.set_tag("demo_mode", mode)
                span.set_tag("correlationId", msg.get("conversation_id"))
                try:
                    payload = {"message": msg["message"], "conversation_id": msg.get("conversation_id"),
                               "sessionId": msg.get("avery_session_id"), "scenario": msg.get("scenario", "normal")}
                    if mode == "after":
                        payload["rum_session_id"] = msg.get("session_id")   # Section 4 fix, hop 2
                        # WebSocket turns can't carry RUM trace headers, so tag the turn with the
                        # RUM session ID: APM search @rum_session_id:<id> finds every turn in a session.
                        span.set_tag("rum_session_id", msg.get("session_id"))
                    log.info("chat turn received", extra={"conversation_id": msg.get("conversation_id"), "demo_mode": mode})
                    r = await client.post(f"{ORCH_URL}/invocations", json=payload, headers={"x-demo-mode": mode})
                    await ws.send_text(json.dumps(r.json()))
                finally:
                    span.finish()
        except WebSocketDisconnect:
            pass


# ================================================================== ORCHESTRATOR (:9002)
if ROLE == "orchestrator":
    INTENTS = {
        "find a doctor": ("provider_search", "I found 3 in-network providers near you. The closest is Dr. Rivera at Lakeside Family Medicine."),
        "claim": ("claims", "Your most recent claim from Nov 18 was processed. You owe $25."),
        "benefit": ("benefits", "Your plan covers preventive visits at 100% in network."),
        "card": ("ucard", "Your benefits card has $112.40 available."),
        "advocate": ("escalation", "I'm connecting you with an advocate now."),
    }

    def classify(text):
        for k, v in INTENTS.items():
            if k in text.lower(): return v
        return ("general", "Here's what I found for you.")

    @app.post("/invocations")
    async def invocations(request: Request):
        body = await request.json()
        mode = mode_of(request.headers)
        scenario = body.get("scenario", "normal")
        conv = body.get("conversation_id")
        tag_root(mode, conv)
        user_msg = body["message"]
        # before: Avery's own session id. after: the RUM session id (Section 4 fix, hop 3)
        sid = body.get("rum_session_id") if mode == "after" else body.get("sessionId")
        ml_app = f"avery-demo-{mode}"
        reply, fallback = None, False

        with LLMObs.agent(name="orchestrator", session_id=sid, ml_app=ml_app) as agent_span:
            # memory_retrieval -- the 403 Avery hit with AgentCore Memory
            with LLMObs.tool(name="memory_retrieval") as t:
                try:
                    r = await client.get(f"{DATA_URL}/memory", params={"scenario": scenario}, headers={"x-demo-mode": mode})
                    r.raise_for_status()
                    memories = r.json()["items"]
                except Exception:
                    mark_error(t, mode); memories = []
                LLMObs.annotate(span=t, input_data={"conversation_id": conv}, output_data=memories)

            with LLMObs.tool(name="escalation_preflight") as t:
                await asyncio.sleep(0.02)
                LLMObs.annotate(span=t, output_data={"escalated": False})

            with LLMObs.workflow(name="guardrail_input") as w:
                await fake_llm("guardrail_check", "Classify the message as safe or unsafe.", user_msg, "safe", 420, 3, random.uniform(0.3, 0.6))
                LLMObs.annotate(span=w, input_data=user_msg, output_data="safe")

            intent, answer = classify(user_msg)
            with LLMObs.workflow(name="intent_classify") as w:
                await fake_llm("intent_classify", "Return the member's intent.", user_msg, json.dumps({"intent": intent}), 1850, 40, random.uniform(0.6, 1.4))
                LLMObs.annotate(span=w, input_data=user_msg, output_data={"intent": intent})

            with LLMObs.tool(name="skill_select") as t:
                await fake_llm("skill_select", "Pick the agent skill for this intent.", intent, json.dumps({"skill": intent}), 2400, 25, random.uniform(0.5, 1.1))
                LLMObs.annotate(span=t, input_data={"intent": intent}, output_data={"skill": intent})

            if intent == "escalation" or scenario == "escalate":
                reply = "I'm connecting you with an advocate now. Please hold for the next available person."
                if mode == "after":
                    LLMObs.annotate(span=agent_span, tags={"response_type": "escalation"})
            else:
                # agent_invocation -- the 60s timeout Avery hit, scaled to 6s here
                with LLMObs.tool(name="agent_invocation") as t:
                    try:
                        r = await client.post(f"{PROV_URL}/invocations", timeout=ORCH_TIMEOUT_S,
                                              json={"message": user_msg, "intent": intent, "scenario": scenario,
                                                    "conversation_id": conv}, headers={"x-demo-mode": mode})
                        r.raise_for_status()
                        reply = r.json().get("answer") or answer
                    except Exception:
                        mark_error(t, mode)
                        reply, fallback = FALLBACK, True
                        log.warning("sub-agent call failed, sending fallback", extra={"conversation_id": conv, "demo_mode": mode, "scenario": scenario})

            with LLMObs.workflow(name="text_rewrite") as w:
                await fake_llm("text_rewrite", "Rewrite in a friendly tone.", reply, reply, 600, 60, random.uniform(0.3, 0.7))
                LLMObs.annotate(span=w, input_data=reply, output_data=reply)

            with LLMObs.workflow(name="save_conversation") as w:
                try:
                    r = await client.post(f"{DATA_URL}/conversation", json={"conversation_id": conv, "message": user_msg, "reply": reply,
                                                                            "scenario": scenario}, headers={"x-demo-mode": mode})
                    r.raise_for_status()
                except Exception:
                    mark_error(w, mode)

            resp = JSONResponse({"reply": reply, "fallback": fallback, "intent": intent})
            if mode == "after":
                # Gap 3b fix: the member's question and Avery's actual reply, plus the session link
                tags = {"conversation_id": conv, "avery_session_id": body.get("sessionId")}
                if fallback:
                    tags["response_type"] = "fallback"
                    # The member got the "technical issue" reply: count the whole turn as failed,
                    # so trace status, the app error rate, and monitors reflect it.
                    agent_span.error = 1
                    agent_span.set_tag("error.type", "AgentFallbackResponse")
                    agent_span.set_tag("error.message", "Sub-agent call failed; member received the fallback reply")
                LLMObs.annotate(span=agent_span, input_data=user_msg, output_data=reply, tags=tags)
            else:
                # How Avery looks today: the response object, not the reply text
                LLMObs.annotate(span=agent_span, input_data={"conversation_id": conv, "deps": "PipelineDeps(...)"}, output_data=str(resp))
            log.info("turn complete", extra={"conversation_id": conv, "demo_mode": mode, "scenario": scenario})
            return resp


# ================================================================== PROVIDER AGENT (:9003)
if ROLE == "provider":
    @app.post("/invocations")
    async def invocations(request: Request):
        body = await request.json()
        mode = mode_of(request.headers); tag_root(mode, body.get("conversation_id"))
        scenario = body.get("scenario", "normal")
        with LLMObs.workflow(name="provider_agent") as wf:
            with LLMObs.workflow(name="skill_dispatch"):
                await client.post(f"{DATA_URL}/profile", json={}, headers={"x-demo-mode": mode})
                await client.post(f"{DATA_URL}/plan-summary", json={}, headers={"x-demo-mode": mode})
                await fake_llm("provider_search", "Find in-network providers.", body["message"], "3 providers found", 3100, 220, random.uniform(0.8, 1.6))
                if scenario == "slow_provider":
                    # The real root cause: the scheduling lookup waits on a slow downstream call
                    # that outlives the orchestrator's timeout. It shows up as its own APM span.
                    with LLMObs.tool(name="scheduling_agent") as t:
                        r = await client.get(f"{DATA_URL}/scheduling/availability", params={"scenario": scenario},
                                             headers={"x-demo-mode": mode})
                        LLMObs.annotate(span=t, input_data={"intent": body.get("intent")}, output_data=r.json())
            answer = {"provider_search": "I found 3 in-network providers near you. The closest is Dr. Rivera at Lakeside Family Medicine.",
                      "claims": "Your most recent claim from Nov 18 was processed. You owe $25.",
                      "benefits": "Your plan covers preventive visits at 100% in network.",
                      "ucard": "Your benefits card has $112.40 available."}.get(body.get("intent"), "Here's what I found for you.")
            LLMObs.annotate(span=wf, input_data=body["message"], output_data=answer)
        return {"answer": answer}


# ================================================================== DATA SERVICE (:9004)
if ROLE == "data":
    db = sqlite3.connect(os.path.join(HERE, "logs", "demo.db"), check_same_thread=False)
    db.execute("create table if not exists conv (cid text, msg text, reply text, ts real)")

    @app.get("/memory")
    async def memory(request: Request, scenario: str = "normal"):
        tag_root(mode_of(request.headers))
        if scenario == "memory_403":
            return JSONResponse({"error": "AccessDeniedException: not authorized to read memory"}, status_code=403)
        return {"items": [{"role": "user", "content": "(earlier turn)"}]}

    @app.post("/profile")
    async def profile(request: Request):
        tag_root(mode_of(request.headers)); await asyncio.sleep(random.uniform(0.01, 0.05))
        return {"member": "synthetic-member", "plan": "PPO Gold"}

    @app.post("/plan-summary")
    async def plan_summary(request: Request):
        tag_root(mode_of(request.headers)); await asyncio.sleep(random.uniform(0.01, 0.05))
        return {"deductible_remaining": 450}

    @app.get("/scheduling/availability")
    async def availability(request: Request, scenario: str = "normal"):
        tag_root(mode_of(request.headers))
        with tracer.trace("scheduling.lookup", service="avery-demo-scheduling-db", resource="SELECT open_slots FROM provider_schedule",
                          span_type="sql") as sp:
            sp.set_tag("db.system", "postgresql"); sp.set_tag("db.statement.table", "provider_schedule")
            if scenario == "slow_provider":
                log.warning("provider_schedule lookup slow: waiting on lock held by nightly schedule sync",
                            extra={"scenario": scenario})
                sp.set_tag("lock.wait", True)
                await asyncio.sleep(SLOW_PROVIDER_S)
            else:
                await asyncio.sleep(random.uniform(0.05, 0.2))
        return {"open_slots": 3}

    @app.post("/conversation/history")
    async def conv_history(request: Request):
        body = await request.json(); tag_root(mode_of(request.headers), body.get("conversation_id"))
        rows = db.execute("select msg, reply from conv where cid=? order by ts desc limit 5", (body.get("conversation_id"),)).fetchall()
        return {"turns": [{"message": m, "reply": r} for m, r in rows]}

    @app.post("/conversation")
    async def save(request: Request):
        body = await request.json(); tag_root(mode_of(request.headers), body.get("conversation_id"))
        if body.get("scenario") == "db_ssl":
            log.error("SSL: UNEXPECTED_EOF_WHILE_READING saving conversation", extra={"conversation_id": body.get("conversation_id")})
            return JSONResponse({"error": "SSLEOFError: EOF occurred in violation of protocol"}, status_code=503)
        db.execute("insert into conv values (?,?,?,?)", (body.get("conversation_id"), body.get("message"), body.get("reply"), time.time()))
        db.commit()
        return {"saved": True}
