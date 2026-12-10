import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from jarvis_brain.server import create_app


@pytest.fixture
def client(make_brain, approve_all, monkeypatch):
    monkeypatch.setenv("JARVIS_DEMO_TOOLS", "1")
    brain = make_brain(approve_all)
    app = create_app(brain, allowed_hosts={"testserver"})
    with TestClient(app) as c:
        c.brain = brain  # type: ignore[attr-defined]
        yield c


def test_health_has_no_secrets(client):
    j = client.get("/health").json()
    assert set(j) == {"status", "state", "kill_active", "kill_configured"}


def test_ws_rejects_missing_or_bad_token(client):
    for url in ["/ws", "/ws?token=wrong"]:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(url):
                pass


def test_ws_rejects_wrong_host_even_with_valid_token(make_brain, approve_all):
    brain = make_brain(approve_all)
    app = create_app(brain, allowed_hosts={"127.0.0.1:8765"})  # TestClient's Host is "testserver"
    with TestClient(app) as c, pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(f"/ws?token={brain.token}"):
            pass


def test_ws_hello_and_tool_tiers(client):
    with client.websocket_connect(f"/ws?token={client.brain.token}") as ws:
        hello = json.loads(ws.receive_text())
        assert hello["type"] == "hello" and hello["state"] == "STANDBY"
        ws.send_text(json.dumps({"type": "tool", "id": 1, "name": "demo_free"}))
        assert json.loads(ws.receive_text())["ok"] is True
        ws.send_text(json.dumps({"type": "tool", "id": 2, "name": "demo_never"}))
        assert json.loads(ws.receive_text())["ok"] is False


def test_ws_confirm_flow(client):
    with client.websocket_connect(f"/ws?token={client.brain.token}") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "tool", "id": 3, "name": "demo_confirm", "args": {"note": "hi"}}))
        req = json.loads(ws.receive_text())
        assert req["type"] == "confirm_request" and "hi" in req["summary"]
        ws.send_text(json.dumps({"type": "confirm", "id": req["id"], "approve": True}))
        seen = {json.loads(ws.receive_text())["type"] for _ in range(2)}
        assert seen == {"confirm_resolved", "tool_result"}


def test_kill_endpoint_needs_token(client):
    assert client.post("/kill").status_code == 403
    assert client.post("/kill", headers={"x-token": "bad"}).status_code == 403
    assert not client.brain.kill.active
    assert client.post("/kill", headers={"x-token": client.brain.token}).status_code == 200
    assert client.brain.kill.active and client.brain.egress.severed


def test_ping_pong_and_hello_metadata(client):
    with client.websocket_connect(f"/ws?token={client.brain.token}") as ws:
        hello = json.loads(ws.receive_text())
        assert hello["started"] <= __import__("time").time() and "provider" in hello
        ws.send_text(json.dumps({"type": "ping", "t": 123.5}))
        assert json.loads(ws.receive_text()) == {"type": "pong", "t": 123.5}
