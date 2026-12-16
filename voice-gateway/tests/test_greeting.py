"""Entry-greeting coverage: landing -> Voice says one spoken line via real TTS.

A session constructed with ``greet=True`` (wired by the server from the
``?greet=1`` query param) must send exactly one ``greeting`` frame with the
exact sentence, speak it through the normal TTS/audio epoch pipeline, and
never submit anything to the agent bridge. A default session stays silent.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from voice_gateway.audio_vad import FRAME_SAMPLES, FakeVad, float32_to_pcm16le
from voice_gateway.config import Settings
from voice_gateway.mock_agent import MockAgentBridge
from voice_gateway.server import create_app
from voice_gateway.session import GREETING_TEXT, VOICE_TURN_PREFIX, VoiceSession
from voice_gateway.stt import FakeSTTEngine
from voice_gateway.tts import FakeTTSEngine


EXPECTED_GREETING = "Hi, I'm your personal assistant. How can I help you?"


def test_greeting_text_is_exact() -> None:
    assert GREETING_TEXT == EXPECTED_GREETING


class MemoryTransport:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue[dict[str, Any] | bytes | None] = asyncio.Queue()
        self.frames: list[tuple[str, Any]] = []

    async def receive(self) -> dict[str, Any] | bytes | None:
        return await self.incoming.get()

    async def send_json(self, frame: dict[str, Any]) -> None:
        self.frames.append(("json", frame))

    async def send_bytes(self, data: bytes) -> None:
        self.frames.append(("bytes", data))

    def push(self, item: dict[str, Any] | bytes | None) -> None:
        self.incoming.put_nowait(item)

    def json_frames(self, frame_type: str) -> list[dict[str, Any]]:
        return [value for kind, value in self.frames if kind == "json" and value.get("type") == frame_type]

    def binary_frames(self) -> list[bytes]:
        return [value for kind, value in self.frames if kind == "bytes"]


async def wait_until(predicate: Any, *, timeout: float = 3.0, label: str = "condition") -> None:
    async def poll() -> None:
        while not predicate():
            await asyncio.sleep(0.005)

    try:
        await asyncio.wait_for(poll(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise AssertionError(f"Timed out waiting for {label}") from exc


def loud_frames(count: int) -> bytes:
    frame = float32_to_pcm16le(np.full(FRAME_SAMPLES, 0.3, dtype=np.float32))
    return frame * count


def silence_frames(count: int) -> bytes:
    return b"\x00\x00" * FRAME_SAMPLES * count


class CountingMockBridge(MockAgentBridge):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.submissions: list[dict[str, Any]] = []

    async def submit(self, conversation_id: int, content: str, *, when_busy: str | None = None, request_id: str | None = None):
        self.submissions.append({"conversation_id": conversation_id, "content": content, "when_busy": when_busy})
        return await super().submit(conversation_id, content, when_busy=when_busy, request_id=request_id)


@pytest.fixture
def base_settings() -> Settings:
    return Settings(
        mock_agent=True,
        pi_durable_url="http://unused",
        slow_cue_enabled=False,
        vad_min_speech_ms=64,
        vad_min_silence_ms=96,
        vad_pre_roll_ms=32,
        vad_threshold=0.5,
        vad_negative_threshold=0.35,
    )


async def start_session(
    settings: Settings,
    *,
    greet: bool = False,
    transcripts: list[str] | None = None,
    bridge: CountingMockBridge | None = None,
) -> tuple[VoiceSession, MemoryTransport, asyncio.Task[None], CountingMockBridge, FakeTTSEngine]:
    bridge = bridge or CountingMockBridge(tool_delay=0.0, delta_delay=0.001)
    await bridge.start()
    conversation_id = (await bridge.create_conversation()).id
    stt = FakeSTTEngine(transcripts=transcripts or [])
    tts = FakeTTSEngine()
    transport = MemoryTransport()
    session = VoiceSession(
        transport=transport,
        conversation_id=conversation_id,
        settings=settings,
        bridge=bridge,
        stt=stt,
        tts=tts,
        vad_factory=lambda: FakeVad(threshold=0.02),
        greet=greet,
    )
    task = asyncio.create_task(session.run())
    await wait_until(lambda: bool(transport.json_frames("sync")), label="initial sync")
    return session, transport, task, bridge, tts


async def close_session(session: VoiceSession, transport: MemoryTransport, task: asyncio.Task[None]) -> None:
    transport.push(None)
    await asyncio.wait_for(task, timeout=3.0)
    await session.close()
    await session.bridge.close()


async def test_greet_session_speaks_exact_sentence_without_bridge_submit(base_settings: Settings) -> None:
    settings = replace(base_settings)
    session, transport, task, bridge, tts = await start_session(
        settings, greet=True, transcripts=["Hello."]
    )
    try:
        await wait_until(lambda: bool(transport.json_frames("greeting")), label="greeting frame")
        greetings = transport.json_frames("greeting")
        assert len(greetings) == 1
        assert greetings[0] == {"type": "greeting", "text": EXPECTED_GREETING}

        await wait_until(lambda: bool(transport.json_frames("audio_start")), label="greeting audio")
        starts = transport.json_frames("audio_start")
        assert starts[0]["kind"] == "greeting"
        assert starts[0]["generation"] == 0
        assert transport.json_frames("audio_end")
        assert transport.binary_frames()
        assert tts.calls and tts.calls[0] == EXPECTED_GREETING
        assert bridge.submissions == []

        # The greeting completes cleanly through the playback_drained handshake.
        transport.push({"type": "playback_drained", "generation": starts[0]["generation"]})
        await wait_until(
            lambda: transport.json_frames("state") and transport.json_frames("state")[-1]["state"] == "idle",
            label="idle after greeting",
        )

        # Hands-free listening still works for the first real voice turn.
        transport.push({"type": "listen_start", "mode": "hands-free"})
        transport.push(loud_frames(2) + silence_frames(4))
        transport.push({"type": "listen_stop"})
        await wait_until(
            lambda: transport.json_frames("transcript")
            and transport.json_frames("transcript")[-1]["active"] is False
            and len(transport.json_frames("transcript")[-1]["messages"]) >= 2,
            timeout=4.0,
            label="first voice turn after greeting",
        )
        assert bridge.submissions and bridge.submissions[0]["content"] == f"{VOICE_TURN_PREFIX}Hello."
    finally:
        await close_session(session, transport, task)


async def test_speech_during_greeting_is_captured_without_flushing_greeting(base_settings: Settings) -> None:
    settings = replace(base_settings)
    session, transport, task, bridge, tts = await start_session(
        settings, greet=True, transcripts=["Hello right away."]
    )
    try:
        await wait_until(lambda: bool(transport.json_frames("greeting")), label="greeting frame")

        # Speak immediately, before the greeting TTS has necessarily finished.
        transport.push({"type": "listen_start", "mode": "hands-free"})
        transport.push(loud_frames(2) + silence_frames(4))
        transport.push({"type": "listen_stop"})

        await wait_until(lambda: bool(bridge.submissions), label="voice turn submitted")
        assert bridge.submissions[0]["content"] == f"{VOICE_TURN_PREFIX}Hello right away."
        assert not transport.json_frames("stop_audio")
        assert tts.calls and tts.calls[0] == EXPECTED_GREETING

        await wait_until(lambda: bool(transport.json_frames("audio_start")), label="greeting audio")
        starts = transport.json_frames("audio_start")
        assert starts[0]["kind"] == "greeting"
        assert transport.binary_frames()

        # Greeting plays out, then the answer audio can follow in the same stream.
        transport.push({"type": "playback_drained", "generation": starts[0]["generation"]})
        await wait_until(
            lambda: any("Hello right away" in call or "Hello" in call for call in tts.calls[1:]),
            timeout=4.0,
            label="answer speech",
        )
    finally:
        await close_session(session, transport, task)


async def test_default_session_does_not_greet(base_settings: Settings) -> None:
    session, transport, task, bridge, tts = await start_session(replace(base_settings))
    try:
        await asyncio.sleep(0.3)
        assert transport.json_frames("greeting") == []
        assert tts.calls == []
        assert transport.json_frames("audio_start") == []
        assert transport.binary_frames() == []
        assert bridge.submissions == []
    finally:
        await close_session(session, transport, task)


def make_server_app():
    settings = Settings(
        mock_agent=True,
        pi_durable_url="http://unused",
        slow_cue_enabled=False,
        vad_min_speech_ms=64,
        vad_min_silence_ms=96,
        vad_pre_roll_ms=32,
    )
    bridge = MockAgentBridge(tool_delay=0.0, delta_delay=0.001)
    app = create_app(
        settings,
        bridge=bridge,
        stt=FakeSTTEngine(transcripts=[]),
        tts=FakeTTSEngine(),
        vad_factory=lambda: FakeVad(threshold=0.02),
    )
    return app


def test_server_passes_greet_query_param() -> None:
    app = make_server_app()
    with TestClient(app) as client:
        client.post("/api/conversations")
        # greet=1 -> one exact greeting frame right after sync.
        # greet=1 -> one exact greeting frame right after sync (a state frame
        # from the initial sync may interleave first).
        with client.websocket_connect("/voice?conversation_id=1&greet=1") as ws:
            assert json.loads(ws.receive()["text"])["type"] == "session"
            assert json.loads(ws.receive()["text"])["type"] == "sync"
            greeting: dict | None = None
            for _ in range(10):
                frame = json.loads(ws.receive()["text"])
                if frame.get("type") == "greeting":
                    greeting = frame
                    break
            assert greeting == {"type": "greeting", "text": EXPECTED_GREETING}


def test_server_without_greet_stays_silent() -> None:
    app = make_server_app()
    with TestClient(app) as client:
        client.post("/api/conversations")
        with client.websocket_connect("/voice?conversation_id=1") as ws:
            assert json.loads(ws.receive()["text"])["type"] == "session"
            assert json.loads(ws.receive()["text"])["type"] == "sync"
            ws.send_text(json.dumps({"type": "ping"}))
            # The greeting (if any) is sent before the loop reads input, so
            # reaching the pong without seeing one proves no greeting emitted.
            saw_pong = False
            for _ in range(10):
                frame = json.loads(ws.receive()["text"])
                assert frame.get("type") != "greeting"
                if frame.get("type") == "pong":
                    saw_pong = True
                    break
            assert saw_pong
