"""Live demo for the showcase page. Off unless DEMO=1."""

import logging
import time
from datetime import timedelta
from typing import Any

from anyio.to_thread import run_sync
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from . import agent, auth, changes, config, db
from .pages import open_demo, visitor
from .server import record, server

log = logging.getLogger("connector")
asked: dict[str, list[float]] = {}
busy = {"now": 0}
BUSY = "The live demo is resting. The recorded examples still work."


def cors(r: Response, request: Request) -> Response:
    if request.headers.get("origin") == config.DEMO_ORIGIN:
        r.headers.update({"Access-Control-Allow-Origin": config.DEMO_ORIGIN, "Access-Control-Allow-Headers": "content-type", "Access-Control-Max-Age": "600", "Vary": "Origin"})
    return r


def route(path: str) -> Any:
    def wrap(fn: Any) -> Any:
        async def run(request: Request) -> Response:
            if request.method == "OPTIONS":
                return cors(Response(status_code=204), request)
            if request.headers.get("origin") != config.DEMO_ORIGIN:
                return JSONResponse({"error": "Please use the demo page."}, 403)
            if int(request.headers.get("content-length") or 10**9) > 20_000:
                return cors(JSONResponse({"error": "That is too long."}, 413), request)
            try:
                data = await request.json()
            except ValueError:
                data = None
            if not isinstance(data, dict):
                return cors(JSONResponse({"error": "That did not work."}, 400), request)
            return cors(await fn(request, data), request)

        if config.DEMO:
            server.custom_route(path, ["POST", "OPTIONS"])(run)
        return fn

    return wrap


async def person_of(data: dict[str, Any]) -> dict[str, Any] | None:
    t = await auth.Provider().load_access_token(str(data.get("token", "")))
    return {**(t.claims or {}), "scopes": t.scopes} if t else None


def state(person: dict[str, Any]) -> dict[str, Any]:
    log_rows = db.rows("""select at, who, role, action, details, outcome, message, ms from app.activity
        where workspace = %s order by id desc limit 12""", (person["workspace"],))
    return {"changes": changes.visible(person, None, 10), "activity": log_rows}


def send(body: Any, status: int = 200) -> Response:
    return Response(agent.line(body), status, media_type="application/json")


@route("/demo/start")
async def start(request: Request, data: dict[str, Any]) -> Response:
    u = await run_sync(open_demo, request, str(data.get("role", "")))
    if not u:
        return send({"error": BUSY}, 429)
    scopes = ["read"] if u["role"] == "viewer" else ["read", "write"]
    token = await run_sync(lambda: auth.issue("access", timedelta(hours=3), user_id=u["user_id"], scopes=scopes, resource=auth.RESOURCE))
    return send({"token": token, "name": u["name"], "role": u["role"]})


def refusal(ip: str) -> str:
    """Counts this question. Returns why it can not be answered, or nothing."""
    now = time.time()
    for k in [k for k, v in asked.items() if v[-1] < now - 3600]:
        del asked[k]
    mine = [t for t in asked.get(ip, []) if t > now - 3600]
    if len(mine) >= config.DEMO_ASKS_PER_HOUR:
        return "That was the last free question for this hour. The recorded examples still work."
    spent = db.row("select usd from app.demo_spend where day = current_date")
    if (spent and spent["usd"] >= config.DEMO_BUDGET_USD) or busy["now"] >= 3:
        return BUSY
    asked[ip] = [*mine, now]
    return ""


@route("/demo/ask")
async def ask(request: Request, data: dict[str, Any]) -> Response:
    person, question, ip = await person_of(data), str(data.get("question", "")).strip()[:500], visitor(request)
    if not person or not question:
        return send({"error": "Please choose a role and write a question."}, 400)
    if why := await run_sync(refusal, ip):
        return send({"error": why}, 429)
    talk: list[dict[str, Any]] = []
    history = data.get("history")
    for h in (history if isinstance(history, list) else [])[-3:]:
        if isinstance(h, dict) and h.get("q") and h.get("a"):
            talk += [{"role": "user", "content": str(h["q"])[:500]}, {"role": "assistant", "content": str(h["a"])[:2000]}]
    talk.append({"role": "user", "content": question})

    async def run() -> Any:
        cost = 0.0
        busy["now"] += 1
        try:
            async for e in agent.ask(f"http://127.0.0.1:{config.PORT}/mcp", str(data["token"]), talk):
                cost = e.pop("usd")
                yield agent.line(e)
            yield agent.line({"type": "state", **await run_sync(state, person), "left": config.DEMO_ASKS_PER_HOUR - len(asked.get(ip, []))})
        except Exception as e:
            log.error("demo question failed: %s", type(e).__name__)
            yield agent.line({"type": "error", "text": BUSY})
        finally:
            busy["now"] -= 1
            await run_sync(db.rows, "insert into app.demo_spend values (current_date, %s) on conflict (day) do update set usd = app.demo_spend.usd + excluded.usd", (cost,))

    return StreamingResponse(run(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@route("/demo/decide")
async def decide(request: Request, data: dict[str, Any]) -> Response:
    person = await person_of(data)
    if not person:
        return send({"error": "Please start again."}, 400)
    yes = data.get("approve") is True
    try:
        done = await run_sync(changes.decide, person, str(data.get("change", "")), yes)
    except changes.Refused as e:
        return send({"error": str(e), **await run_sync(state, person)}, 409)
    await run_sync(record, person, "approve change" if yes else "reject change", {"change": done["id"], "title": done["title"]}, "ok", done["result"])
    return send(await run_sync(state, person))
