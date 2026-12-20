from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voice_gateway.audio_vad import FRAME_SAMPLES, FakeVad, float32_to_pcm16le
from voice_gateway.config import Settings
from voice_gateway.mock_agent import MockAgentBridge
from voice_gateway.server import create_app
from voice_gateway.session import VOICE_TURN_PREFIX
from voice_gateway.stt import FakeSTTEngine
from voice_gateway.tts import FakeTTSEngine


_CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "voice-contract.json").read_text()
)
_GOLDEN_COOKIE = next(
    vector
    for vector in _CONTRACT["session_cookie"]["golden_vectors"]
    if vector["token"] == "test-token"
)
TEST_AUTH_TOKEN = _GOLDEN_COOKIE["token"]
TEST_AUTH_COOKIE = f"{_CONTRACT['session_cookie']['name']}={_GOLDEN_COOKIE['digest']}"
AUTH_HEADERS = {"cookie": TEST_AUTH_COOKIE}
_OTHER_GOLDEN = next(
    vector
    for vector in _CONTRACT["session_cookie"]["golden_vectors"]
    if vector["token"] == "test-token-123"
)
OTHER_AUTH_HEADERS = {
    "cookie": f"{_CONTRACT['session_cookie']['name']}={_OTHER_GOLDEN['digest']}"
}


def make_app(
    *,
    transcripts: list[str] | None = None,
    tool_delay: float = 0.0,
    auth_token: str = "",
    mock_agent: bool = True,
):
    settings = Settings(
        mock_agent=mock_agent,
        pi_durable_url="http://unused",
        pi_durable_token=auth_token,
        slow_cue_enabled=False,
        vad_min_speech_ms=64,
        vad_min_silence_ms=96,
        vad_pre_roll_ms=32,
    )
    bridge = MockAgentBridge(tool_delay=tool_delay, delta_delay=0.001)
    app = create_app(
        settings,
        bridge=bridge,
        stt=FakeSTTEngine(transcripts=transcripts or []),
        tts=FakeTTSEngine(),
        vad_factory=lambda: FakeVad(threshold=0.02),
    )
    return app, bridge


def make_env_app(
    monkeypatch,
    *,
    canonical: str | None,
    legacy: str | None,
):
    for name, value in (("PWA_AUTH_TOKEN", canonical), ("PI_DURABLE_TOKEN", legacy)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.delenv("MOCK_AGENT", raising=False)
    settings = Settings.from_env()
    return create_app(
        settings,
        bridge=MockAgentBridge(tool_delay=0.0, delta_delay=0.001),
        stt=FakeSTTEngine(),
        tts=FakeTTSEngine(),
        vad_factory=lambda: FakeVad(threshold=0.02),
    )


def ws_receive_json(ws) -> dict:
    data = ws.receive()
    if data.get("text") is not None:
        return json.loads(data["text"])
    raise AssertionError(f"expected JSON frame, got {data}")


def collect_until(ws, predicate, *, limit: int = 300) -> list[dict]:
    frames: list[dict] = []
    for _ in range(limit):
        data = ws.receive()
        if data.get("type") == "websocket.close":
            break
        if data.get("bytes") is not None:
            frames.append({"type": "_binary", "size": len(data["bytes"])})
        elif data.get("text") is not None:
            frames.append(json.loads(data["text"]))
        if predicate(frames):
            return frames
    raise AssertionError(f"condition not reached; last frames: {frames[-8:]}")


def loud_frames(count: int) -> bytes:
    return float32_to_pcm16le(np.full(FRAME_SAMPLES, 0.3, dtype=np.float32)) * count


def silence_frames(count: int) -> bytes:
    return b"\x00\x00" * FRAME_SAMPLES * count


def test_health_config_and_conversation_endpoints() -> None:
    app, bridge = make_app()
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        body = health.json()
        assert body["status"] == "ok" and body["mock_agent"] is True and body["agent_ok"] is True
        assert body["engines"]["stt"]["engine"] == "fake-stt"
        config = client.get("/api/config").json()
        assert config["sample_rates"] == {
            "input": _CONTRACT["audio"]["input_sample_rate"],
            "output": _CONTRACT["audio"]["output_sample_rate"],
        }
        assert config["barge_in_mode"] == "interrupt"
        created = client.post("/api/conversations")
        assert created.status_code == 201 and created.json()["id"] == 1
        listed = client.get("/api/conversations").json()["conversations"]
        assert len(listed) == 1 and listed[0]["id"] == 1


def test_index_page_is_served() -> None:
    app, _ = make_app()
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "Voice Gateway" in page.text
        for asset in ("/static/app.js", "/static/styles.css", "/static/pcm-worklet.js"):
            assert client.get(asset).status_code == 200, asset


def test_unauthenticated_websocket_connect_is_rejected() -> None:
    app, _ = make_app(auth_token=TEST_AUTH_TOKEN)
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/voice"):
                pass
        assert exc.value.code == 4401
        conversations = client.get("/api/conversations", headers=AUTH_HEADERS).json()["conversations"]
        assert conversations == []


def test_conversation_routes_require_authentication() -> None:
    app, _ = make_app(auth_token=TEST_AUTH_TOKEN)
    with TestClient(app) as client:
        assert client.get("/api/conversations").status_code == 401
        assert client.post("/api/conversations").status_code == 401
        authed = client.get("/api/conversations", headers=AUTH_HEADERS)
        assert authed.status_code == 200 and authed.json()["conversations"] == []
        created = client.post("/api/conversations", headers=AUTH_HEADERS)
        assert created.status_code == 201 and created.json()["id"] == 1
        listed = client.get("/api/conversations", headers=AUTH_HEADERS).json()["conversations"]
        assert len(listed) == 1 and listed[0]["id"] == 1


def test_invalid_credentials_rejected_and_public_endpoints_stay_open() -> None:
    app, _ = make_app(auth_token=TEST_AUTH_TOKEN)
    with TestClient(app) as client:
        bad_headers = [
            {"cookie": f"agent_session={TEST_AUTH_TOKEN}"},
            {"cookie": "agent_session=" + "0" * 64},
        ]
        for headers in bad_headers:
            assert client.get("/api/conversations", headers=headers).status_code == 401
            assert client.post("/api/conversations", headers=headers).status_code == 401
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/voice", headers=headers):
                    pass
        # A valid session cookie still wins when other cookies share the header.
        mixed_valid = {"cookie": f"other=1; {TEST_AUTH_COOKIE}"}
        assert client.get("/api/conversations", headers=mixed_valid).status_code == 200
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/config").status_code == 200
        assert client.get("/").status_code == 200


def test_token_unset_outside_mock_mode_fails_closed() -> None:
    app, _ = make_app(auth_token="", mock_agent=False)
    with TestClient(app) as client:
        assert client.get("/api/conversations").status_code == 401
        assert client.post("/api/conversations").status_code == 401
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/voice"):
                pass
        assert exc.value.code == 4401
        # Public endpoints stay reachable so the misconfiguration can be diagnosed.
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/config").status_code == 200
        assert client.get("/").status_code == 200


def test_token_unset_outside_mock_mode_logs_startup_warning(caplog) -> None:
    app, _ = make_app(auth_token="", mock_agent=False)
    with caplog.at_level("WARNING", logger="voice_gateway"):
        with TestClient(app):
            pass
    assert "PWA_AUTH_TOKEN" in caplog.text
    assert "PI_DURABLE_TOKEN" in caplog.text


def test_canonical_env_token_accepts_contract_cookie(monkeypatch) -> None:
    app = make_env_app(monkeypatch, canonical=TEST_AUTH_TOKEN, legacy=None)
    with TestClient(app) as client:
        assert client.get("/api/conversations", headers=AUTH_HEADERS).status_code == 200
        assert client.get("/api/conversations", headers=OTHER_AUTH_HEADERS).status_code == 401


def test_legacy_env_token_still_authenticates(monkeypatch) -> None:
    app = make_env_app(monkeypatch, canonical=None, legacy=TEST_AUTH_TOKEN)
    with TestClient(app) as client:
        assert client.get("/api/conversations", headers=AUTH_HEADERS).status_code == 200


def test_canonical_env_token_wins_over_legacy_alias_when_both_set(monkeypatch) -> None:
    app = make_env_app(monkeypatch, canonical=TEST_AUTH_TOKEN, legacy=_OTHER_GOLDEN["token"])
    with TestClient(app) as client:
        assert client.get("/api/conversations", headers=AUTH_HEADERS).status_code == 200
        assert client.get("/api/conversations", headers=OTHER_AUTH_HEADERS).status_code == 401


def test_env_without_token_fails_closed_outside_mock_mode(monkeypatch) -> None:
    app = make_env_app(monkeypatch, canonical=None, legacy=None)
    with TestClient(app) as client:
        assert client.get("/api/conversations", headers=AUTH_HEADERS).status_code == 401
        assert client.get("/api/health").status_code == 200


def test_authenticated_websocket_accepts_voice_text_turn() -> None:
    app, _ = make_app(auth_token=TEST_AUTH_TOKEN)
    with TestClient(app) as client:
        with client.websocket_connect("/voice", headers=AUTH_HEADERS) as ws:
            session = ws_receive_json(ws)
            sync = ws_receive_json(ws)
            assert session["type"] == "session" and session["conversation_id"] == 1
            assert sync["type"] == "sync" and sync["messages"] == []
            ws.send_text(json.dumps({"type": "text", "text": "Hello from the owner."}))
            frames = collect_until(
                ws,
                lambda fs: any(
                    f.get("type") == "transcript" and not f.get("active") and len(f.get("messages", [])) == 2
                    for f in fs
                ),
            )
            final = [f for f in frames if f.get("type") == "transcript"][-1]
            assert final["messages"][0]["text"] == "Hello from the owner."
            assert final["messages"][1]["role"] == "assistant"


def test_websocket_voice_loop_round_trip() -> None:
    app, bridge = make_app(transcripts=["Hello from the browser."])
    with TestClient(app) as client:
        client.post("/api/conversations")
        with client.websocket_connect("/voice?conversation_id=1") as ws:
            session = ws_receive_json(ws)
            sync = ws_receive_json(ws)
            assert session["type"] == "session" and session["conversation_id"] == 1
            assert sync["type"] == "sync" and sync["messages"] == []

            ws.send_text(json.dumps({"type": "listen_start", "mode": "ptt"}))
            ws.send_bytes(loud_frames(2) + silence_frames(4))
            ws.send_text(json.dumps({"type": "listen_stop"}))

            frames = collect_until(
                ws,
                lambda fs: any(f.get("type") == "audio_end" for f in fs)
                and any(f.get("type") == "transcript" and not f.get("active") and len(f.get("messages", [])) == 2 for f in fs),
            )
            # A dual-section reply finishes its spoken gist before the detail
            # stream ends, so acknowledge any audio_end already collected.
            for frame in frames:
                if frame.get("type") == "audio_end":
                    ws.send_text(
                        json.dumps({"type": "playback_drained", "generation": frame["generation"]})
                    )
            types = [f.get("type") for f in frames]
            assert "vad" in types and "user_transcript" in types
            assert "audio_start" in types and "_binary" in types and "audio_end" in types
            final = [f for f in frames if f.get("type") == "transcript"][-1]
            assert final["messages"][0]["text"] == f"{VOICE_TURN_PREFIX}Hello from the browser."
            assert final["messages"][1]["role"] == "assistant"
            assert final["messages"][1]["text"].startswith("I heard you say:")
            # The browser reports playback drained whenever its queue empties.
            # While TTS is still streaming that can happen between segments, so
            # keep acknowledging each completed segment until the server goes idle.
            generation = next(f for f in frames if f.get("type") == "audio_start")["generation"]
            saw_idle = False
            for _ in range(500):
                data = ws.receive()
                if data.get("bytes") is not None:
                    continue
                frame = json.loads(data["text"])
                if frame.get("type") == "audio_end":
                    ws.send_text(json.dumps({"type": "playback_drained", "generation": frame["generation"]}))
                if frame.get("type") == "state" and frame.get("state") == "idle":
                    saw_idle = True
                    break
            assert saw_idle
            assert generation == 0


def test_websocket_text_loop_never_sends_audio() -> None:
    app, _ = make_app()
    with TestClient(app) as client:
        client.post("/api/conversations")
        with client.websocket_connect("/voice?conversation_id=1") as ws:
            assert ws_receive_json(ws)["type"] == "session"
            assert ws_receive_json(ws)["type"] == "sync"
            ws.send_text(json.dumps({"type": "text", "text": "My name is Dara and I live in Lisbon."}))
            collect_until(
                ws,
                lambda fs: any(f.get("type") == "transcript" and not f.get("active") and len(f.get("messages", [])) == 2 for f in fs),
            )
            ws.send_text(json.dumps({"type": "text", "text": "Where do I live?"}))
            frames = collect_until(
                ws,
                lambda fs: any(f.get("type") == "transcript" and not f.get("active") and len(f.get("messages", [])) == 4 for f in fs),
            )
            final = [f for f in frames if f.get("type") == "transcript"][-1]
            assert final["messages"][3]["text"] == "You live in Lisbon."
            assert not any(f.get("type") == "audio_start" for f in frames)


def test_second_connection_to_same_conversation_is_rejected() -> None:
    app, _ = make_app()
    with TestClient(app) as client:
        client.post("/api/conversations")
        with client.websocket_connect("/voice?conversation_id=1") as first:
            assert ws_receive_json(first)["type"] == "session"
            assert ws_receive_json(first)["type"] == "sync"
            with client.websocket_connect("/voice?conversation_id=1") as second:
                error = ws_receive_json(second)
                assert error["type"] == "error" and error["code"] == "conversation_in_use"
                try:
                    second.receive()
                except WebSocketDisconnect as exc:
                    assert exc.code == 4409


def test_unknown_conversation_is_rejected_cleanly() -> None:
    app, _ = make_app()
    with TestClient(app) as client:
        with client.websocket_connect("/voice?conversation_id=999") as ws:
            error = ws_receive_json(ws)
            assert error["type"] == "error" and error["code"] == "conversation_not_found"
            try:
                ws.receive()
            except WebSocketDisconnect as exc:
                assert exc.code == 4404


def test_websocket_without_conversation_id_creates_one() -> None:
    app, bridge = make_app()
    with TestClient(app) as client:
        with client.websocket_connect("/voice") as ws:
            session = ws_receive_json(ws)
            sync = ws_receive_json(ws)
            assert session["type"] == "session" and session["conversation_id"] == 1
            assert sync["messages"] == []
        assert len(client.get("/api/conversations").json()["conversations"]) == 1
