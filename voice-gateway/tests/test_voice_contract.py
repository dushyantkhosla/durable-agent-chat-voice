from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import re
from pathlib import Path
from typing import Any, get_args

from fastapi.testclient import TestClient

from voice_gateway import audio_vad, protocol, stt, tts
from voice_gateway import server as gateway_server
from voice_gateway.spoken_reply import VOICE_DETAIL_MARKER
from voice_gateway.audio_vad import FakeVad
from voice_gateway.config import Settings
from voice_gateway.mock_agent import MockAgentBridge
from voice_gateway.server import create_app
from voice_gateway.stt import FakeSTTEngine
from voice_gateway.tts import FakeTTSEngine, create_tts_engine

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


def _next_json_frame(ws: Any) -> dict[str, Any]:
    for _ in range(100):
        data = ws.receive()
        if data.get("text") is not None:
            return json.loads(data["text"])
    raise AssertionError("no JSON frame received")


def _await_session_ready(ws: Any) -> None:
    _read_until(ws, {"sync"})
    initial_state = _next_json_frame(ws)
    assert initial_state["type"] == "state"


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


def test_message_cap_constant_matches_contract() -> None:
    assert protocol.MAX_MESSAGE_CHARS == CONTRACT["message_max_chars"]


def test_message_cap_matches_gateway_text_and_say_frames() -> None:
    cap = CONTRACT["message_max_chars"]
    at_cap = "a" * cap
    over_cap = "a" * (cap + 1)
    with TestClient(_app()) as client:
        for kind in ("text", "say"):
            with client.websocket_connect("/voice") as ws:
                _await_session_ready(ws)
                ws.send_text(json.dumps({"type": kind, "text": at_cap}))
                accepted = _next_json_frame(ws)
                assert accepted["type"] == "user_transcript"
                assert accepted["text"] == at_cap

            with client.websocket_connect("/voice") as ws:
                _await_session_ready(ws)
                ws.send_text(json.dumps({"type": kind, "text": over_cap}))
                rejected = _next_json_frame(ws)
                assert rejected["type"] == "error"
                assert "too long" in rejected["message"].lower()


def test_voice_detail_marker_matches_contract() -> None:
    assert VOICE_DETAIL_MARKER == CONTRACT["voice_detail_marker"]


def test_audio_start_kinds_match_contract() -> None:
    expected = tuple(CONTRACT["audio_start_kinds"])
    assert protocol.AUDIO_START_KINDS == expected
    assert get_args(protocol.AudioKind) == expected
    assert "error" in expected


def test_audio_constants_match_gateway_modules() -> None:
    audio = CONTRACT["audio"]
    assert audio_vad.FRAME_SAMPLES == audio["frame_samples"]
    assert audio_vad.FRAME_BYTES == audio["frame_bytes"]
    assert audio_vad.FRAME_MS == audio["frame_duration_ms"]
    assert audio_vad.INPUT_SAMPLE_RATE == audio["input_sample_rate"]
    assert tts.OUTPUT_SAMPLE_RATE == audio["output_sample_rate"]
    assert protocol.INPUT_FRAME_SAMPLES == audio["frame_samples"]

    assert FakeTTSEngine().sample_rate == audio["output_sample_rate"]
    fake_tts = create_tts_engine(Settings(pi_durable_url="http://unused", tts_engine="fake"))
    assert fake_tts.sample_rate == audio["output_sample_rate"]


def test_stt_sample_rates_match_contract() -> None:
    rate = CONTRACT["audio"]["input_sample_rate"]
    for method in (
        stt.STTEngine.transcribe,
        stt._ParakeetBase.transcribe,
        stt.FakeSTTEngine.transcribe,
    ):
        assert inspect.signature(method).parameters["sample_rate"].default == rate

    assert stt.MLXParakeetSTT().status()["sample_rate"] == rate
    assert stt.OnnxParakeetSTT().status()["sample_rate"] == rate
    assert stt.FakeSTTEngine().status()["sample_rate"] == rate

    class StubParakeet(stt._ParakeetBase):
        def _load(self) -> Any:
            return object()

        def _infer(self, pcm16: bytes) -> str:
            return "ok"

    stub = StubParakeet("stub")
    assert asyncio.run(stub.transcribe(b"\x00\x00")) == "ok"
    try:
        asyncio.run(stub.transcribe(b"\x00\x00", sample_rate=rate + 1))
    except ValueError:
        pass
    else:
        raise AssertionError("non-contract sample rate was accepted")

    class RecordingRecognizer:
        def __init__(self) -> None:
            self.sample_rates: list[int] = []

        def recognize(self, samples: Any, *, sample_rate: int) -> str:
            self.sample_rates.append(sample_rate)
            return "ok"

    onnx = stt.OnnxParakeetSTT()
    recognizer = RecordingRecognizer()
    onnx._impl = recognizer
    assert onnx._infer(b"\x00\x00") == "ok"
    assert recognizer.sample_rates == [rate]


def test_health_and_config_advertise_contract_audio_values(monkeypatch) -> None:
    audio = CONTRACT["audio"]
    expected_rates = {"input": audio["input_sample_rate"], "output": audio["output_sample_rate"]}
    monkeypatch.setenv("INPUT_SAMPLE_RATE", "8000")
    monkeypatch.setenv("OUTPUT_SAMPLE_RATE", "48000")
    settings = Settings.from_env().with_overrides(
        mock_agent=True,
        pi_durable_url="http://unused",
        slow_cue_enabled=False,
        vad_min_speech_ms=64,
        vad_min_silence_ms=96,
        vad_pre_roll_ms=32,
    )
    app = create_app(
        settings,
        bridge=MockAgentBridge(tool_delay=0.0, delta_delay=0.001),
        stt=FakeSTTEngine(),
        tts=FakeTTSEngine(),
        vad_factory=lambda: FakeVad(threshold=0.02),
    )
    with TestClient(app) as client:
        config = client.get("/api/config").json()
        assert config["sample_rates"] == expected_rates
        assert config["input_frame_ms"] == audio["frame_duration_ms"]
        health = client.get("/api/health").json()
        assert health["sample_rates"] == expected_rates


def test_voice_continuation_entry_kind_matches_contract() -> None:
    from voice_gateway.pi_bridge import VOICE_CONTINUATION_KIND

    assert CONTRACT["voice_continuation_entry_kind"] == VOICE_CONTINUATION_KIND


def test_gateway_wire_frame_types_match_contract() -> None:
    wire = CONTRACT["wire_frames"]
    source_root = Path(__file__).resolve().parents[1] / "src" / "voice_gateway"
    session_source = (source_root / "session.py").read_text()
    control_source = session_source.split("async def _on_control", 1)[1].split(
        "async def _start_listening", 1
    )[0]
    inbound = set(re.findall(r'kind == "([^"]+)"', control_source))
    assert inbound == set(wire["client_to_gateway"])

    outbound: set[str] = set()
    for filename in ("session.py", "server.py"):
        source = (source_root / filename).read_text()
        outbound.update(
            value
            for value in re.findall(r'"type":\s*"([^"]+)"', source)
            if not value.startswith("_")
        )
    assert outbound == set(wire["gateway_to_client"])


def test_compose_passes_canonical_token_and_legacy_alias_to_gateway() -> None:
    compose = (Path(__file__).resolve().parents[1] / "compose.yaml").read_text()
    assert "PWA_AUTH_TOKEN: ${PWA_AUTH_TOKEN:-}" in compose
    assert "PI_DURABLE_TOKEN: ${PI_DURABLE_TOKEN:-}" in compose


def test_env_example_names_canonical_token_and_legacy_alias() -> None:
    env_example = (Path(__file__).resolve().parents[1] / ".env.example").read_text()
    assert re.search(r"^PWA_AUTH_TOKEN=\S+", env_example, re.MULTILINE)
    assert "legacy alias" in env_example.lower()
    assert "PI_DURABLE_TOKEN" in env_example


def test_standalone_ui_wire_types_match_contract() -> None:
    wire = CONTRACT["wire_frames"]
    source = (Path(__file__).resolve().parents[1] / "static" / "app.js").read_text()
    sent = set(re.findall(r'type:\s*"([^"]+)"', source))
    handled = set(re.findall(r'case\s+"([^"]+)":', source))
    assert sent and sent <= set(wire["client_to_gateway"])
    assert handled and handled <= set(wire["gateway_to_client"])


def test_standalone_ui_audio_literals_match_contract() -> None:
    audio = CONTRACT["audio"]
    input_rate = audio["input_sample_rate"]
    output_rate = audio["output_sample_rate"]
    frame_samples = audio["frame_samples"]
    static_dir = Path(__file__).resolve().parents[1] / "static"
    source = (static_dir / "app.js").read_text()
    rate_configs = sorted(int(value) for value in re.findall(r"sampleRate:\s*(\d+)", source))
    assert rate_configs == sorted([input_rate, output_rate])
    assert f"sample_rate: frame.sample_rate || {output_rate}" in source
    assert f"this.ctx.sampleRate : {input_rate}" in source
    assert f"if (inputRate !== {input_rate}) mono = resampleLinear(float32, inputRate, {input_rate});" in source
    assert f"resampleLinear(float32, inputRate, {input_rate})" in source
    assert f"while (joined.length - off >= {frame_samples})" in source
    assert f"sendPcm16(joined.subarray(off, off + {frame_samples}))" in source
    assert f"off += {frame_samples};" in source

    worklet = (static_dir / "pcm-worklet.js").read_text()
    buffers = [int(value) for value in re.findall(r"new Float32Array\((\d+)\)", worklet)]
    assert buffers == [frame_samples]
