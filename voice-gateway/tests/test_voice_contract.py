from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from voice_gateway import server as gateway_server
from voice_gateway.audio_vad import FakeVad
from voice_gateway.config import Settings
from voice_gateway.mock_agent import MockAgentBridge
from voice_gateway.server import create_app
from voice_gateway.stt import FakeSTTEngine
from voice_gateway.tts import FakeTTSEngine

CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "voice-contract.json").read_text()
)


def _app() -> Any:
    settings = Settings(
        mock_agent=True,
        pi_durable_url="http://unused",
        slow_cue_enabled=False,
        vad_min_speech_ms=64,
        vad_min_silence_ms=96,
        vad_pre_roll_ms=32,
    )
    return create_app(
        settings,
        bridge=MockAgentBridge(tool_delay=0.0, delta_delay=0.001),
        stt=FakeSTTEngine(),
        tts=FakeTTSEngine(),
        vad_factory=lambda: FakeVad(threshold=0.02),
    )


def _read_until(ws: Any, frame_types: set[str]) -> dict[str, Any]:
    for _ in range(100):
        data = ws.receive()
        if data.get("text") is None:
            continue
        frame = json.loads(data["text"])
        if frame.get("type") in frame_types:
            return frame
    raise AssertionError(f"none of {frame_types} received")


def test_session_cookie_name_matches_contract() -> None:
    assert gateway_server.SESSION_COOKIE == CONTRACT["session_cookie"]["name"]


def test_session_cookie_suffix_matches_contract() -> None:
    assert gateway_server._SESSION_COOKIE_SUFFIX == CONTRACT["session_cookie"]["derivation_suffix"]


def test_golden_cookie_vectors_match_gateway_derivation() -> None:
    cookie = CONTRACT["session_cookie"]
    suffix = cookie["derivation_suffix"]
    vectors = cookie["golden_vectors"]
    assert len(vectors) >= 2
    for vector in vectors:
        token = vector["token"]
        expected = vector["digest"]
        assert hashlib.sha256(f"{token}:{suffix}".encode()).hexdigest() == expected
        assert gateway_server.session_cookie_value(token) == expected


def test_message_cap_matches_gateway_text_and_say_frames() -> None:
    cap = CONTRACT["message_max_chars"]
    at_cap = "a" * cap
    over_cap = "a" * (cap + 1)
    with TestClient(_app()) as client:
        with client.websocket_connect("/voice") as ws:
            _read_until(ws, {"sync"})

            ws.send_text(json.dumps({"type": "text", "text": at_cap}))
            accepted = _read_until(ws, {"user_transcript", "error"})
            assert accepted["type"] == "user_transcript"
            assert accepted["text"] == at_cap

            ws.send_text(json.dumps({"type": "text", "text": over_cap}))
            rejected = _read_until(ws, {"error"})
            assert "too long" in rejected["message"].lower()

            ws.send_text(json.dumps({"type": "say", "text": at_cap}))
            accepted_say = _read_until(ws, {"user_transcript", "error"})
            assert accepted_say["type"] == "user_transcript"
            assert accepted_say["text"] == at_cap

            ws.send_text(json.dumps({"type": "say", "text": over_cap}))
            rejected_say = _read_until(ws, {"error"})
            assert "too long" in rejected_say["message"].lower()
