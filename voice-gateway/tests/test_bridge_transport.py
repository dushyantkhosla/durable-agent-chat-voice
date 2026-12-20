"""Exercise the real Pi Durable bridge protocol over HTTP and Unix sockets."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from voice_gateway.config import Settings
from voice_gateway.pi_bridge import (
    AgentSnapshot,
    BridgeStatus,
    GenerationStarted,
    PiDurableBridge,
    PiDurableSubscription,
    RunEnded,
    RunStarted,
    TextDelta,
)

TOKEN = "test-secret"


class FakePi:
    def __init__(self) -> None:
        self.view: dict[str, Any] = {
            "conversation": {"id": 1},
            "entries": [],
            "docs": {"pi.live": {}},
        }
        self.subscribers: set[asyncio.Queue[str | None]] = set()
        self.submissions: list[dict[str, Any]] = []
        self.aborts: list[int] = []
        self.continuations: list[dict[str, Any]] = []
        self.conversations = [{"id": 1, "title": "Build check", "updatedAt": 123}]

    def app(self) -> FastAPI:
        fake = self
        app = FastAPI()

        def authorized(authorization: str | None) -> bool:
            return authorization == f"Bearer {TOKEN}"

        @app.get("/api/health")
        async def health(authorization: str | None = Header(default=None)):
            if not authorized(authorization):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return {"status": "ok", "agent": "Fake Pi"}

        @app.get("/api/conversations")
        async def list_conversations(authorization: str | None = Header(default=None)):
            if not authorized(authorization):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return {"conversations": fake.conversations}

        @app.post("/api/conversations", status_code=201)
        async def create_conversation(authorization: str | None = Header(default=None)):
            if not authorized(authorization):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            new = {"id": 2, "title": "New conversation", "updatedAt": 0}
            fake.conversations.insert(0, new)
            return {"id": 2}

        @app.post("/api/conversations/{cid}/messages")
        async def submit(cid: int, request: Request, authorization: str | None = Header(default=None)):
            if not authorized(authorization):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            body = await request.json()
            fake.submissions.append({"cid": cid, **body})
            return JSONResponse({"id": f"sub-{len(fake.submissions)}"}, status_code=202)

        @app.post("/api/conversations/{cid}/abort")
        async def abort(cid: int, authorization: str | None = Header(default=None)):
            if not authorized(authorization):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            fake.aborts.append(cid)
            return {"ok": True}

        @app.post("/api/conversations/{cid}/voice-continuation")
        async def voice_continuation(
            cid: int, request: Request, authorization: str | None = Header(default=None)
        ):
            if not authorized(authorization):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            body = await request.json()
            fake.continuations.append({"cid": cid, **body})
            return JSONResponse(
                {"id": "9", "entryId": 9, "text": body.get("text"), "timestamp": 777},
                status_code=202,
            )

        @app.get("/api/conversations/{cid}/stream")
        async def stream(cid: int, authorization: str | None = Header(default=None)):
            if not authorized(authorization):
                return JSONResponse({"error": "unauthorized"}, status_code=401)

            async def events() -> AsyncIterator[str]:
                queue: asyncio.Queue[str | None] = asyncio.Queue()
                fake.subscribers.add(queue)
                try:
                    yield "event: snapshot\ndata: " + json.dumps({"value": fake.view}) + "\n\n"
                    while True:
                        message = await queue.get()
                        if message is None:
                            break
                        yield message
                finally:
                    fake.subscribers.discard(queue)

            return StreamingResponse(
                events(),
                media_type="text/event-stream",
                headers={"cache-control": "no-cache", "connection": "keep-alive"},
            )

        @app.post("/_test/publish")
        async def publish(request: Request):
            fake.view = (await request.json())["view"]
            for queue in list(fake.subscribers):
                queue.put_nowait(
                    "event: update\ndata: " + json.dumps({"value": fake.view}) + "\n\n"
                )
            return {"ok": True}

        return app


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@asynccontextmanager
async def run_fake_pi(kind: str) -> AsyncIterator[Any]:
    fake = FakePi()
    port = free_port()
    uds = None
    if kind == "http":
        config = uvicorn.Config(fake.app(), host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    else:
        uds = os.path.join(tempfile.gettempdir(), f"vg-test-{os.getpid()}-{port}.sock")
        Path(uds).unlink(missing_ok=True)
        config = uvicorn.Config(fake.app(), uds=uds, log_level="warning", lifespan="off")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.02)
    assert server.started, "fake Pi Durable server did not start"
    try:
        yield (f"http://127.0.0.1:{port}" if kind == "http" else "http://pi-durable", uds, fake)  # type: ignore[misc]
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=5.0)
        if uds:
            Path(uds).unlink(missing_ok=True)


async def next_matching(iterator: AsyncIterator[Any], wanted: type, *, timeout: float = 3.0):
    async def scan():
        while True:
            event = await iterator.__anext__()
            if isinstance(event, wanted):
                return event

    return await asyncio.wait_for(scan(), timeout=timeout)


@pytest.mark.parametrize("kind", ["http", "unix"])
async def test_bridge_rest_sse_and_auth_over_transport(kind: str) -> None:
    async with run_fake_pi(kind) as (url, uds, fake):
        settings = Settings(
            pi_durable_url=url,
            pi_durable_socket=uds,
            pi_durable_token=TOKEN,
            pi_durable_timeout=5.0,
            sse_reconnect_min=0.05,
            sse_reconnect_max=0.2,
        )
        bridge = PiDurableBridge(settings)
        await bridge.start()
        sub = None
        try:
            health = await bridge.health()
            assert health["ok"] is True
            conversations = await bridge.list_conversations()
            assert conversations[0].id == 1 and conversations[0].title == "Build check"
            created = await bridge.create_conversation()
            assert created.id == 2

            sub = bridge.subscribe(1)
            events = sub.__aiter__()
            snapshot = await next_matching(events, AgentSnapshot)
            assert snapshot.active is False and snapshot.messages == []

            # Start a run via the bridge, then publish Pi view updates.
            result = await bridge.submit(1, "Hello", when_busy="steer", request_id="req-1")
            assert result.submission_id == "sub-1"
            assert fake.submissions[-1] == {
                "cid": 1,
                "content": "Hello",
                "whenBusy": "steer",
                "requestId": "req-1",
            }

            run = {"taskId": 99, "inputs": [1], "turns": 0, "first": 1}
            entries = [{"id": 1, "kind": "pi.user", "model": [{"role": "user", "content": "Hello"}]}]

            def gen(attempt: int, text: str | None, ts: int = 5000) -> dict[str, Any]:
                content = [{"type": "text", "text": text}] if text is not None else []
                return {
                    "attempt": attempt,
                    "message": {"role": "assistant", "content": content, "timestamp": ts, "responseId": "r"},
                }

            async with asyncio.timeout(4.0):
                async def publish(view: dict[str, Any]) -> None:
                    transport = httpx.AsyncHTTPTransport(uds=uds) if uds else None
                    async with httpx.AsyncClient(transport=transport, base_url=url) as client:
                        response = await client.post("/_test/publish", json={"view": view})
                        assert response.status_code == 200

                await publish({"conversation": {"id": 1}, "entries": entries, "docs": {"pi.live": {"run": run, "generation": gen(1, "Hel")}}})
                started = await next_matching(events, RunStarted)
                assert started.run_key == "task-99" and started.resumed is False
                await next_matching(events, GenerationStarted)
                delta = await next_matching(events, TextDelta)
                assert delta.delta == "Hel"

                await publish({"conversation": {"id": 1}, "entries": entries, "docs": {"pi.live": {"run": run, "generation": gen(1, "Hello")}}})
                delta2 = await next_matching(events, TextDelta)
                assert delta2.delta == "lo"

                final_entries = entries + [
                    {"id": 2, "kind": "pi.assistant", "model": [{"role": "assistant", "content": [{"type": "text", "text": "Hello!"}], "timestamp": 5001}]}
                ]
                await publish({"conversation": {"id": 1}, "entries": final_entries, "docs": {"pi.live": {}}})
                ended = await next_matching(events, RunEnded)
                assert ended.run_key == "task-99" and ended.failed is False

            await bridge.abort(1)
            assert fake.aborts == [1]
        finally:
            if sub is not None:
                await sub.aclose()
            await bridge.close()


async def test_subscription_reconnect_baselines_once_and_reports_connected() -> None:
    async with run_fake_pi("http") as (url, _uds, fake):
        settings = Settings(
            pi_durable_url=url,
            pi_durable_token=TOKEN,
            pi_durable_timeout=5.0,
            sse_reconnect_min=0.05,
            sse_reconnect_max=0.2,
        )
        bridge = PiDurableBridge(settings)
        await bridge.start()
        sub = bridge.subscribe(1)
        events = sub.__aiter__()

        entries = [{"id": 1, "kind": "pi.user", "model": [{"role": "user", "content": "Hello"}]}]
        run = {"taskId": 99, "inputs": [1], "turns": 0, "first": 1}

        def active_view(text: str) -> dict[str, Any]:
            generation = {
                "attempt": 1,
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": text}],
                    "timestamp": 5000,
                    "responseId": "r",
                },
            }
            return {
                "conversation": {"id": 1},
                "entries": entries,
                "docs": {"pi.live": {"run": run, "generation": generation}},
            }

        def enqueue(event_name: str, value: dict[str, Any]) -> None:
            fake.view = value
            for queue in list(fake.subscribers):
                queue.put_nowait(f"event: {event_name}\ndata: " + json.dumps({"value": value}) + "\n\n")

        try:
            initial = await next_matching(events, AgentSnapshot)
            assert initial.active is False

            enqueue("update", active_view("Hel"))
            started = await next_matching(events, RunStarted)
            assert started.run_key == "task-99"
            await next_matching(events, GenerationStarted)
            assert (await next_matching(events, TextDelta)).delta == "Hel"
            live_snapshot = await next_matching(events, AgentSnapshot)
            assert live_snapshot.partial_text == "Hel"

            # End the live SSE stream and let the server text advance while the
            # subscription is disconnected.
            for queue in list(fake.subscribers):
                queue.put_nowait(None)
            for _ in range(200):
                if not fake.subscribers:
                    break
                await asyncio.sleep(0.01)
            fake.view = active_view("Hello there")

            post_reconnect: list[Any] = []
            async with asyncio.timeout(3.0):
                while True:
                    event = await events.__anext__()
                    post_reconnect.append(event)
                    if isinstance(event, AgentSnapshot) and event.active:
                        break
            statuses = [e.status for e in post_reconnect if isinstance(e, BridgeStatus)]
            assert statuses == ["connected"]
            # Baseline suppresses the text produced while disconnected.
            assert not any(isinstance(e, TextDelta) for e in post_reconnect)
            baseline_snapshot = post_reconnect[-1]
            assert isinstance(baseline_snapshot, AgentSnapshot)
            assert baseline_snapshot.partial_text == "Hello there"

            # The baseline is consumed by that first snapshot: a later snapshot
            # event on the same connection streams new text normally.
            enqueue("snapshot", active_view("Hello there!"))
            delta = await next_matching(events, TextDelta)
            assert delta.delta == "!"
        finally:
            await sub.aclose()
            await bridge.close()


async def test_bridge_without_token_gets_clear_error() -> None:
    async with run_fake_pi("http") as (url, _uds, _fake):
        bridge = PiDurableBridge(Settings(pi_durable_url=url, pi_durable_token="wrong", pi_durable_timeout=3.0))
        await bridge.start()
        try:
            with pytest.raises(Exception) as exc_info:
                await bridge.list_conversations()
            assert "unauthorized" in str(exc_info.value).lower()
        finally:
            await bridge.close()


async def test_bridge_records_voice_continuation_entry() -> None:
    async with run_fake_pi("http") as (url, _uds, fake):
        bridge = PiDurableBridge(
            Settings(pi_durable_url=url, pi_durable_token=TOKEN, pi_durable_timeout=3.0)
        )
        await bridge.start()
        try:
            message = await bridge.record_user_turn(1, "Go on.")
            assert fake.continuations == [{"cid": 1, "text": "Go on."}]
            assert (message.id, message.role, message.text, message.timestamp) == (
                "9",
                "user",
                "Go on.",
                777,
            )
        finally:
            await bridge.close()
