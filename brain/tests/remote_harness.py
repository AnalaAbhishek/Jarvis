"""Test harness only: a small HTTP front end over the task engine, used to drive it like a remote client in tests.
The public app has no phone web app; Telegram is the remote channel."""


from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from jarvis_brain.remote.devices import Device, PairingError

if TYPE_CHECKING:
    from jarvis_brain.brain import Brain

REMOTE_PORT = 8766
_CSP = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


class PairIn(BaseModel):
    code: str = Field(min_length=4, max_length=16)
    name: str = Field(default="Phone", max_length=40)


class TokenIn(BaseModel):
    device_id: str = Field(min_length=4, max_length=40)
    secret: str = Field(min_length=20, max_length=100)


class TaskIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    request_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")


class ApproveIn(BaseModel):
    approve: bool


class _Window:
    """Global sliding-window limiter (requests arrive through the Tailscale proxy, so per-IP limits mean nothing)."""

    def __init__(self, n: int, seconds: float) -> None:
        self.n, self.s, self.hits = n, seconds, []  # type: ignore[var-annotated]

    def allow(self) -> bool:
        now = time.monotonic()
        self.hits = [h for h in self.hits if now - h < self.s]
        if len(self.hits) >= self.n:
            return False
        self.hits.append(now)
        return True


def create_remote_app(brain: Brain) -> FastAPI:
    app = FastAPI(title="FRIDAY remote", docs_url=None, redoc_url=None, openapi_url=None)
    devices, tasks, hub = brain.devices, brain.tasks, brain.hub
    pair_limit, token_limit = _Window(10, 60), _Window(30, 60)

    @app.middleware("http")
    async def headers(request: Request, call_next: Any) -> Response:
        resp: Response = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = _CSP
        resp.headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"
        if request.url.path.startswith("/api"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    def device(authorization: str | None = Header(default=None)) -> Device:
        tok = authorization[7:] if authorization and authorization.lower().startswith("bearer ") else None
        d = devices.verify(tok)
        if d is None:
            raise HTTPException(status_code=401, detail="not authorised: pair this phone or refresh its token")
        return d

    def task_or_404(tid: str) -> Any:
        t = tasks.get(tid)
        if t is None:
            raise HTTPException(status_code=404, detail="no such task")
        return t

    # ------------------------------------------------------------------ pairing + auth

    @app.get("/api/ping")
    async def ping() -> dict[str, Any]:
        return {"ok": True}

    @app.post("/api/pair")
    async def pair(body: PairIn) -> dict[str, Any]:
        if not pair_limit.allow():
            raise HTTPException(status_code=429, detail="too many pairing attempts; wait a minute")
        try:
            d, secret = devices.pair(body.code, body.name)
        except PairingError as e:
            raise HTTPException(status_code=403, detail=str(e)) from None
        return {"device_id": d.id, "name": d.name, "secret": secret}

    @app.post("/api/token")
    async def token(body: TokenIn) -> dict[str, Any]:
        if not token_limit.allow():
            raise HTTPException(status_code=429, detail="too many requests")
        try:
            tok, exp = devices.issue_token(body.device_id, body.secret)
        except PermissionError:
            raise HTTPException(status_code=401, detail="this phone is not paired (or was revoked); pair it again") from None
        return {"token": tok, "expires": exp}

    # ------------------------------------------------------------------ status + tasks

    @app.get("/api/status")
    async def status(d: Device = Depends(device)) -> dict[str, Any]:
        prov = brain.agent.provider
        return {
            "device": d.public(),
            "laptop": {
                "model": prov.name if prov else None,
                "kill_switch": brain.kill.active,
                "remote_suspended": devices.suspended,
                "telegram": brain.telegram.status(),
            },
            "time": time.time(),
        }

    @app.post("/api/tasks")
    async def submit(body: TaskIn, d: Device = Depends(device)) -> JSONResponse:
        try:
            t, created = tasks.submit(d.id, body.text.strip(), body.request_id)
        except PermissionError as e:
            raise HTTPException(status_code=423, detail=str(e)) from None
        except OverflowError as e:
            raise HTTPException(status_code=429, detail=str(e)) from None
        return JSONResponse({"task": t.public(), "created": created}, status_code=201 if created else 200)

    @app.get("/api/tasks")
    async def list_tasks(_: Device = Depends(device)) -> dict[str, Any]:
        return {"tasks": [t.public() for t in tasks.list()]}

    @app.get("/api/tasks/{tid}")
    async def get_task(tid: str, _: Device = Depends(device)) -> dict[str, Any]:
        return {"task": task_or_404(tid).public()}

    @app.post("/api/tasks/{tid}/cancel")
    async def cancel(tid: str, d: Device = Depends(device)) -> dict[str, Any]:
        task_or_404(tid)
        ok = await tasks.cancel(tid)
        brain.log.record("remote.cancel", task=tid, device=d.id, ok=ok)
        return {"cancelled": ok}

    @app.get("/api/approvals")
    async def approvals(_: Device = Depends(device)) -> dict[str, Any]:
        return {"approvals": tasks.pending_approvals()}

    @app.post("/api/approvals/{pid}")
    async def answer(pid: str, body: ApproveIn, d: Device = Depends(device)) -> dict[str, Any]:
        res = await tasks.resolve_approval(pid, body.approve)
        brain.log.record("remote.approval", approval=pid, device=d.id, approve=body.approve, result=res)
        if res == "unknown":
            raise HTTPException(status_code=404, detail="that approval is no longer pending (answered, expired or cancelled)")
        if res == "needs_laptop":
            raise HTTPException(status_code=409, detail="this action needs Touch ID on the laptop; a phone tap is not enough")
        return {"result": res}

    @app.post("/api/stop")
    async def stop(d: Device = Depends(device)) -> dict[str, Any]:
        tasks.stop_all(f"emergency stop from {d.name}")
        return {"stopped": True, "note": "Remote control is suspended. Resume it on the laptop: npm run brain:remote -- resume"}

    @app.get("/api/events")
    async def events(token: str | None = None) -> StreamingResponse:
        # EventSource cannot send headers, so the short-lived token comes in the query (access logs are off).
        d = devices.verify(token)
        if d is None:
            raise HTTPException(status_code=401, detail="not authorised")
        q = hub.subscribe()

        async def stream() -> AsyncIterator[str]:
            try:
                yield f"event: hello\ndata: {json.dumps({'device': d.id})}\n\n"
                while True:
                    if devices.verify(token) is None:
                        yield "event: expired\ndata: {}\n\n"
                        return
                    try:
                        ev = await asyncio.wait_for(q.get(), 15)
                        yield f"event: {ev['type']}\ndata: {json.dumps(ev, default=str)}\n\n"
                    except TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                hub.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return app
