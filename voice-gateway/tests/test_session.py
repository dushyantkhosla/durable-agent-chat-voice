from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from voice_gateway.audio_vad import FRAME_BYTES, FRAME_SAMPLES, FakeVad, float32_to_pcm16le
from voice_gateway.config import Settings
from voice_gateway.mock_agent import MockAgentBridge
from voice_gateway.pi_bridge import (
    AgentEvent,
    AgentSnapshot,
    BridgeStatus,
    ChatMessage,
    ConversationSummary,
    GenerationStarted,
    RunEnded,
    RunStarted,
    SubmitResult,
    TextDelta,
)
from voice_gateway.protocol import MAX_AUDIO_FRAME_BYTES
from voice_gateway.session import VOICE_TURN_PREFIX, VoiceSession
from voice_gateway.spoken_reply import ContinuationPoint, VOICE_DETAIL_MARKER
from voice_gateway.stt import FakeSTTEngine
from voice_gateway.tts import FakeTTSEngine


# ---------------------------------------------------------------------------
# Session integration with fake engines and the mock agent
# ---------------------------------------------------------------------------


class MemoryTransport:
    """In-process SessionTransport with inspectable frames and injectable input."""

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

    def index_of(self, frame_type: str, *, where: Any = None, occurrence: int = 0) -> int:
        seen = 0
        for i, (kind, value) in enumerate(self.frames):
            if kind == "json" and value.get("type") == frame_type and (where is None or where(value)):
                if seen == occurrence:
                    return i
                seen += 1
        return -1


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
    assert len(frame) == FRAME_BYTES
    return frame * count


def silence_frames(count: int) -> bytes:
    return b"\x00\x00" * FRAME_SAMPLES * count


class CountingMockBridge(MockAgentBridge):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.aborts: list[int] = []
        self.submissions: list[dict[str, Any]] = []

    async def abort(self, conversation_id: int) -> None:
        self.aborts.append(conversation_id)
        await super().abort(conversation_id)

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
    transcripts: list[str] | None = None,
    bridge: CountingMockBridge | None = None,
    tts_delay: float = 0.0,
    tts: FakeTTSEngine | None = None,
    conversation_id: int | None = None,
    greet: bool = False,
) -> tuple[VoiceSession, MemoryTransport, asyncio.Task[None], CountingMockBridge, FakeSTTEngine, FakeTTSEngine]:
    bridge = bridge or CountingMockBridge(tool_delay=0.0, delta_delay=0.001)
    await bridge.start()
    if conversation_id is None:
        conversation_id = (await bridge.create_conversation()).id
    stt = FakeSTTEngine(transcripts=transcripts or [])
    tts = tts or FakeTTSEngine(delay=tts_delay)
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
    return session, transport, task, bridge, stt, tts


async def close_session(
    session: VoiceSession,
    transport: MemoryTransport,
    task: asyncio.Task[None],
    *,
    close_bridge: bool = True,
) -> None:
    transport.push(None)
    await asyncio.wait_for(task, timeout=3.0)
    await session.close()
    if close_bridge:
        await session.bridge.close()


async def speak(transport: MemoryTransport, *, loud: int = 2, silence: int = 4) -> None:
    transport.push({"type": "listen_start", "mode": "ptt"})
    transport.push(loud_frames(loud))
    transport.push(silence_frames(silence))
    transport.push({"type": "listen_stop"})


async def test_voice_turn_streams_text_and_audio_and_uses_conversation(monkeypatch: pytest.MonkeyPatch, base_settings: Settings) -> None:
    settings = replace(base_settings, slow_cue_seconds=10.0)
    session, transport, task, bridge, stt, tts = await start_session(settings, transcripts=["Hello there."])
    try:
        assert transport.json_frames("session")[0]["conversation_id"] == 1
        assert transport.json_frames("session")[0]["sample_rates"] == {"input": 16000, "output": 24000}
        sync = transport.json_frames("sync")[0]
        assert sync["messages"] == [] and sync["active"] is False

        await speak(transport)
        await wait_until(lambda: transport.json_frames("transcript") and transport.json_frames("transcript")[-1]["active"] is False and len(transport.json_frames("transcript")[-1]["messages"]) >= 2, label="final transcript")
        assert transport.json_frames("user_transcript")[-1] == {"type": "user_transcript", "modality": "voice", "text": "Hello there."}
        assert bridge.submissions[-1]["when_busy"] is None
        assert stt.calls and stt.calls[0] > 0

        starts = transport.json_frames("audio_start")
        assert starts and starts[0]["sample_rate"] == 24000 and starts[0]["generation"] == 0
        assert transport.json_frames("audio_end")
        assert len(transport.binary_frames()) >= 1
        assert len(transport.binary_frames()[0]) % 2 == 0

        final = transport.json_frames("transcript")[-1]["messages"]
        marked = f"{VOICE_TURN_PREFIX}Hello there."
        assert bridge.submissions[-1]["content"] == marked
        assert final[0]["role"] == "user" and final[0]["text"] == marked
        assert final[1]["role"] == "assistant" and final[1]["text"].startswith(f"I heard you say: {marked}")
        assert tts.calls and tts.calls[0] == f"I heard you say: {marked}"

        generation = starts[0]["generation"]
        transport.push({"type": "playback_drained", "generation": generation})
        await wait_until(lambda: transport.json_frames("state")[-1]["state"] == "idle", label="idle after playback")
    finally:
        await close_session(session, transport, task)


async def test_voice_reply_speaks_only_gist_and_stores_detail_silently(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain the fix."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "The fix is in. Tests pass.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "The full explanation is here. It has more detail."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: bool(transport.json_frames("assistant_final"))
            and len(tts.calls) >= 2,
            label="gist speech",
        )
        await asyncio.sleep(0.05)

        assert tts.calls == ["The fix is in.", "Tests pass."]
        assert transport.json_frames("assistant_final")[-1]["text"] == raw
        assert not any("full explanation" in call for call in tts.calls)
        assert not any(VOICE_DETAIL_MARKER in call for call in tts.calls)
        detail_offset = raw.index("The full explanation")
        assert session.continuation_point == ContinuationPoint(offset=detail_offset, section="detail")
    finally:
        await close_session(session, transport, task)


async def test_split_marker_across_session_deltas_never_reaches_tts(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        parts = ["The gist sentence here.\n[[voice-", "detail]]\n", "The detail sentence here."]
        raw = "".join(parts)
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        for part in parts:
            bridge.push(TextDelta(run_key="run-1", delta=part, generation="gen-1"))
            await asyncio.sleep(0.01)
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 1,
            label="split marker gist",
        )
        await asyncio.sleep(0.05)
        assert tts.calls == ["The gist sentence here."]
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("The detail sentence here."), section="detail"
        )
    finally:
        await close_session(session, transport, task)


async def test_trailing_partial_marker_split_across_deltas_is_dropped_at_run_end(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        parts = ["All done here.\n[[voice-", "det"]
        raw = "".join(parts)
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        for part in parts:
            bridge.push(TextDelta(run_key="run-1", delta=part, generation="gen-1"))
            await asyncio.sleep(0.01)
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 1,
            label="markerless gist spoken",
        )
        await asyncio.sleep(0.05)
        assert tts.calls == ["All done here."]
        assert not any("[[" in call or "voice-" in call for call in tts.calls)
        assert session.continuation_point is None
        frame = transport.json_frames("reply_sentences")[-1]
        assert frame["complete"] is True
        assert [s["section"] for s in frame["sentences"]] == ["gist"]
        assert session.answers["run-1"].raw_text == raw
    finally:
        await close_session(session, transport, task)


async def test_split_full_marker_at_run_end_marks_empty_detail_without_point(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        parts = ["Gist here.\n[[voice-", "detail]]"]
        raw = "".join(parts)
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        for part in parts:
            bridge.push(TextDelta(run_key="run-1", delta=part, generation="gen-1"))
            await asyncio.sleep(0.01)
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 1,
            label="gist spoken",
        )
        await asyncio.sleep(0.05)
        assert tts.calls == ["Gist here."]
        assert session.continuation_point is None
        frame = transport.json_frames("reply_sentences")[-1]
        assert frame["complete"] is True
        assert [s["section"] for s in frame["sentences"]] == ["gist"]
        assert session.answers["run-1"].raw_text == raw
    finally:
        await close_session(session, transport, task)


async def test_first_marker_wins_and_later_markers_are_hidden_across_deltas(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        parts = [
            "Gist one. Gist two.\n",
            f"{VOICE_DETAIL_MARKER}\n",
            "Detail one.\n[[voice-",
            "detail]]\nDetail two.",
        ]
        raw = "".join(parts)
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        for part in parts:
            bridge.push(TextDelta(run_key="run-1", delta=part, generation="gen-1"))
            await asyncio.sleep(0.01)
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 2,
            label="gist spoken",
        )
        await asyncio.sleep(0.05)
        assert tts.calls == ["Gist one.", "Gist two."]
        assert not any(VOICE_DETAIL_MARKER in call for call in tts.calls)
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Detail one."), section="detail"
        )
        frame = transport.json_frames("reply_sentences")[-1]
        assert frame["complete"] is True
        assert [(s["id"], s["section"]) for s in frame["sentences"]] == [
            (0, "gist"),
            (1, "gist"),
            (2, "detail"),
            (3, "detail"),
        ]
        assert [raw[s["raw_start"] : s["raw_end"]] for s in frame["sentences"]] == [
            "Gist one.",
            "Gist two.",
            "Detail one.",
            "Detail two.",
        ]
        assert session.answers["run-1"].raw_text == raw
    finally:
        await close_session(session, transport, task)


async def test_short_committed_only_reply_is_spoken_under_ceiling(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["What is two plus two?"], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = "Two plus two equals four."
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="run-1:committed"))
        bridge.push(
            TextDelta(run_key="run-1", delta=raw, generation="run-1:committed")
        )
        bridge.push(
            AgentSnapshot(
                messages=[
                    ChatMessage(id="1", role="user", text=f"{VOICE_TURN_PREFIX}What is two plus two?", timestamp=1),
                    ChatMessage(id="2", role="assistant", text=raw, timestamp=2),
                ],
                active=False,
                phase="idle",
                partial_text="",
                run_key=None,
            )
        )
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 1,
            label="committed-only reply spoken",
        )
        await asyncio.sleep(0.05)
        assert tts.calls == [raw]
        assert session.continuation_point is None
        assert session.answers["run-1"].raw_text == raw
    finally:
        await close_session(session, transport, task)


async def test_markerless_reply_under_ceiling_speaks_all_without_continuation(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Short answer."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = "Short answer here. Second short sentence."
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 2, label="all speech")
        await asyncio.sleep(0.05)
        assert tts.calls == ["Short answer here.", "Second short sentence."]
        assert session.continuation_point is None
    finally:
        await close_session(session, transport, task)


async def test_markerless_reply_over_ceiling_sets_continuation_at_next_sentence(base_settings: Settings) -> None:
    settings = replace(base_settings, max_spoken_words=4, speech_budget_offer_text="Want me to go on?")
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        settings, transcripts=["Long answer."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = "First sentence here. Second sentence here. Third sentence here."
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 2, label="capped speech")
        await asyncio.sleep(0.05)
        assert tts.calls == ["First sentence here.", "Want me to go on?"]
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Second sentence here."), section="gist"
        )
    finally:
        await close_session(session, transport, task)


async def test_ceiling_cut_inside_gist_keeps_point_inside_gist_after_marker(base_settings: Settings) -> None:
    settings = replace(base_settings, max_spoken_words=4, speech_budget_offer_text="Want me to go on?")
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        settings, transcripts=["Long gist."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "First sentence here. Second sentence here. Third sentence here.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail starts here. More detail."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 2, label="capped gist")
        await asyncio.sleep(0.05)
        assert tts.calls == ["First sentence here.", "Want me to go on?"]
        assert not any("Detail starts" in call for call in tts.calls)
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Second sentence here."), section="gist"
        )
    finally:
        await close_session(session, transport, task)


async def test_empty_gist_falls_back_to_speaking_detail_under_ceiling(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Marker first."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = f"\n{VOICE_DETAIL_MARKER}\nDetail first sentence. Detail second sentence."
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 2, label="fallback speech")
        await asyncio.sleep(0.05)
        assert tts.calls == ["Detail first sentence.", "Detail second sentence."]
        assert not any(VOICE_DETAIL_MARKER in call for call in tts.calls)
        assert session.continuation_point is None
    finally:
        await close_session(session, transport, task)


async def test_empty_gist_fallback_detail_over_ceiling_sets_point_in_detail(base_settings: Settings) -> None:
    settings = replace(base_settings, max_spoken_words=3, speech_budget_offer_text="Want me to go on?")
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        settings, transcripts=["Marker first."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = f"{VOICE_DETAIL_MARKER}\nFirst detail sentence. Second detail sentence."
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 2, label="fallback cap")
        await asyncio.sleep(0.05)
        assert tts.calls == ["First detail sentence.", "Want me to go on?"]
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Second detail sentence."), section="detail"
        )
    finally:
        await close_session(session, transport, task)


async def test_empty_detail_after_marker_leaves_no_continuation_point(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Gist only."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = f"Gist sentence here.\n{VOICE_DETAIL_MARKER}\n"
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: bool(transport.json_frames("assistant_final")) and len(tts.calls) >= 1, label="gist speech")
        await asyncio.sleep(0.05)
        assert tts.calls == ["Gist sentence here."]
        assert not any(VOICE_DETAIL_MARKER in call for call in tts.calls)
        assert session.continuation_point is None
    finally:
        await close_session(session, transport, task)


async def test_text_turns_are_never_spoken_and_share_memory(base_settings: Settings) -> None:
    session, transport, task, bridge, stt, tts = await start_session(base_settings)
    try:
        transport.push({"type": "text", "text": "Hi, my name is Dara and I live in Lisbon."})
        await wait_until(lambda: transport.json_frames("transcript") and transport.json_frames("transcript")[-1]["active"] is False and len(transport.json_frames("transcript")[-1]["messages"]) == 2, label="first text turn")
        assert bridge._facts["profile.name"].value == "Dara"
        assert bridge._facts["profile.location"].value == "Lisbon"

        transport.push({"type": "text", "text": "Where do I live?"})
        await wait_until(lambda: transport.json_frames("transcript") and transport.json_frames("transcript")[-1]["active"] is False and len(transport.json_frames("transcript")[-1]["messages"]) == 4, label="second text turn")
        messages = transport.json_frames("transcript")[-1]["messages"]
        assert messages[2]["text"] == "Where do I live?"
        assert messages[3]["text"] == "You live in Lisbon."
        assert transport.json_frames("audio_start") == []
        assert transport.binary_frames() == []
        assert tts.calls == []
        assert all(s["when_busy"] is None for s in bridge.submissions)
    finally:
        await close_session(session, transport, task)


async def test_default_barge_in_flushes_audio_aborts_remote_and_submits_fresh_turn(base_settings: Settings) -> None:
    bridge = CountingMockBridge(tool_delay=0.0, delta_delay=0.08)
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Tell me a long story about a fox.", "What can you do?"],
        bridge=bridge,
    )
    try:
        # Long fallback answer streams slowly enough that audio is playing while
        # Pi Durable is still busy.
        transport.push({"type": "listen_start", "mode": "ptt"})
        transport.push(loud_frames(2) + silence_frames(4))
        transport.push({"type": "listen_stop"})
        await wait_until(lambda: bool(transport.json_frames("audio_start")), timeout=4.0, label="first audio while run active")
        first_run_audio_end = len(transport.frames)

        # Barge in while TTS is active and the mock agent is still streaming.
        transport.push({"type": "listen_start", "mode": "ptt"})
        transport.push(loud_frames(2) + silence_frames(4))
        transport.push({"type": "listen_stop"})

        await wait_until(lambda: bool(transport.json_frames("stop_audio")), label="stop_audio")
        stop_index = transport.index_of("stop_audio")
        assert stop_index >= 0
        stop_frame = transport.frames[stop_index][1]
        assert stop_frame["reason"] == "barge_in"
        assert bridge.aborts == [1]
        assert bridge.submissions[0]["content"] == f"{VOICE_TURN_PREFIX}Tell me a long story about a fox."
        # No binary frame may appear between stop_audio and its replacement.
        after_stop = transport.frames[stop_index + 1 :]
        first_after_json = next((f for f in after_stop if f[0] == "json"), None)
        assert first_after_json is not None
        # A new turn is transcribed and spoken under the next generation.
        await wait_until(
            lambda: any(f["generation"] >= stop_frame["generation"] for f in transport.json_frames("audio_start")),
            timeout=4.0,
            label="new generation audio",
        )
        assert bridge.submissions[-1]["content"] == f"{VOICE_TURN_PREFIX}What can you do?"
        assert bridge.submissions[-1]["when_busy"] is None
        assert len(stt.calls) >= 2
        # Stale generation 0 audio cannot be sent after stop_audio.
        new_gen = transport.json_frames("audio_start")[-1]["generation"]
        assert new_gen >= stop_frame["generation"]
        # Any audio_start after stop_audio must use the replacement generation;
        # old generation 0 frames cannot appear after the stop frame.
        starts_after_stop = [
            f for kind, f in transport.frames[stop_index + 1 :] if kind == "json" and f.get("type") == "audio_start"
        ]
        assert starts_after_stop and all(f["generation"] >= stop_frame["generation"] for f in starts_after_stop)
    finally:
        await close_session(session, transport, task)


async def test_steer_barge_in_stops_audio_but_does_not_abort(base_settings: Settings) -> None:
    settings = replace(base_settings, barge_in_mode="steer")
    bridge = CountingMockBridge(tool_delay=0.0, delta_delay=0.08)
    session, transport, task, bridge, stt, tts = await start_session(
        settings,
        transcripts=["Tell me a long story about a fox.", "Where do I live?"],
        bridge=bridge,
    )
    try:
        transport.push({"type": "listen_start", "mode": "ptt"})
        transport.push(loud_frames(2) + silence_frames(4))
        transport.push({"type": "listen_stop"})
        await wait_until(lambda: bool(transport.json_frames("audio_start")), timeout=4.0, label="first audio")

        transport.push({"type": "listen_start", "mode": "ptt"})
        transport.push(loud_frames(2) + silence_frames(4))
        transport.push({"type": "listen_stop"})
        await wait_until(lambda: bool(transport.json_frames("stop_audio")), label="stop_audio")
        assert bridge.aborts == []
        await wait_until(lambda: len(bridge.submissions) >= 2, label="steer submission")
        assert bridge.submissions[-1]["when_busy"] == "steer"
        assert bridge.submissions[-1]["content"] == f"{VOICE_TURN_PREFIX}Where do I live?"
        await wait_until(lambda: any(f["generation"] > 0 for f in transport.json_frames("audio_start")), timeout=4.0, label="steered audio")
        # The steered answer is spoken (mock knows no location yet, but replies).
        starts = [f for f in transport.json_frames("audio_start") if f["generation"] > 0]
        assert starts
        assert not bridge.aborts
    finally:
        await close_session(session, transport, task)


async def test_reconnect_mid_run_syncs_without_replaying_audio(base_settings: Settings) -> None:
    settings = replace(base_settings, slow_cue_enabled=False)
    bridge = CountingMockBridge(tool_delay=0.0, delta_delay=0.06)
    first, transport1, task1, _, _, _ = await start_session(
        settings, transcripts=["Tell me a long story about a fox."], bridge=bridge
    )
    # Start a run and wait until some audio has been emitted.
    transport1.push({"type": "listen_start", "mode": "ptt"})
    transport1.push(loud_frames(2) + silence_frames(4))
    transport1.push({"type": "listen_stop"})
    await wait_until(lambda: bool(transport1.json_frames("audio_start")), timeout=4.0, label="first session audio")
    await close_session(first, transport1, task1, close_bridge=False)

    # The Pi Durable (mock) run continues while no browser is connected.
    second, transport2, task2, _, _, tts2 = await start_session(settings, bridge=bridge, conversation_id=1)
    try:
        sync = transport2.json_frames("sync")[0]
        assert sync["active"] is True
        assert sync["messages"][0]["text"] == f"{VOICE_TURN_PREFIX}Tell me a long story about a fox."
        await wait_until(lambda: transport2.json_frames("transcript") and transport2.json_frames("transcript")[-1]["active"] is False and len(transport2.json_frames("transcript")[-1]["messages"]) >= 2, timeout=4.0, label="run completion on reconnected client")
        # Text/status was synced, but not a single audio frame or TTS call is replayed.
        assert transport2.json_frames("audio_start") == []
        assert transport2.binary_frames() == []
        assert tts2.calls == []
        assert bridge.aborts == []
    finally:
        await close_session(second, transport2, task2)


async def test_slow_tool_cue_is_spoken_once_per_voice_turn(base_settings: Settings) -> None:
    settings = replace(base_settings, slow_cue_enabled=True, slow_cue_seconds=0.15, slow_cue_text="Working on that...")
    bridge = CountingMockBridge(tool_delay=0.5, delta_delay=0.001)
    session, transport, task, bridge, stt, tts = await start_session(
        settings, transcripts=["My name is Dara."], bridge=bridge
    )
    try:
        await speak(transport)
        await wait_until(lambda: bool(transport.json_frames("cue")), timeout=2.0, label="slow cue")
        assert transport.json_frames("cue") == [{"type": "cue", "text": "Working on that..."}]
        await wait_until(lambda: tts.calls.count("Working on that...") == 1, timeout=2.0, label="cue synthesized")
        # Wait for the real answer to arrive and be spoken; still only one cue.
        await wait_until(lambda: transport.json_frames("transcript") and transport.json_frames("transcript")[-1]["active"] is False and len(transport.json_frames("transcript")[-1]["messages"]) >= 2, timeout=3.0, label="answer after cue")
        assert tts.calls.count("Working on that...") == 1
        assert len(transport.json_frames("cue")) == 1
        assert any("Dara" in call for call in tts.calls if call != "Working on that...")
        # A text turn never receives a cue even when the mock delays.
        transport.push({"type": "text", "text": "My name is Dara and I live in Porto."})
        await asyncio.sleep(0.3)
        assert len(transport.json_frames("cue")) == 1
    finally:
        await close_session(session, transport, task)


async def test_typing_during_speech_flushes_audio_without_aborting(base_settings: Settings) -> None:
    bridge = CountingMockBridge(tool_delay=0.0, delta_delay=0.08)
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Tell me a long story about a fox."], bridge=bridge
    )
    try:
        transport.push({"type": "listen_start", "mode": "ptt"})
        transport.push(loud_frames(2) + silence_frames(4))
        transport.push({"type": "listen_stop"})
        await wait_until(lambda: bool(transport.json_frames("audio_start")), timeout=4.0, label="audio")
        transport.push({"type": "text", "text": "Actually, just say hi."})
        await wait_until(lambda: bool(transport.json_frames("stop_audio")), label="text flush")
        assert transport.json_frames("stop_audio")[-1]["reason"] == "text"
        assert bridge.aborts == []
        await wait_until(lambda: len(bridge.submissions) >= 2, label="queued text")
        assert bridge.submissions[-1]["when_busy"] == "followUp"
        # No audio is ever produced for the text turn.
        await asyncio.sleep(0.3)
        assert all("Actually, just say hi." != call for call in tts.calls)
    finally:
        await close_session(session, transport, task)


class ManualSubscription:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        while True:
            event = await self.queue.get()
            if event is None:
                return
            yield event

    async def aclose(self) -> None:
        await self.queue.put(None)


class ManualBridge:
    """Lets a test drive Pi Durable run/generation events explicitly."""

    name = "manual-pi"

    def __init__(self) -> None:
        self.submission: ManualSubscription | None = None
        self.submissions: list[dict[str, Any]] = []
        self.aborts: list[int] = []
        self.recorded_turns: list[ChatMessage] = []

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        if self.submission is not None:
            await self.submission.aclose()

    async def health(self) -> dict[str, Any]:
        return {"ok": True}

    async def list_conversations(self) -> list[ConversationSummary]:
        return [ConversationSummary(id=1, title="Manual")]

    async def create_conversation(self) -> ConversationSummary:
        return ConversationSummary(id=1, title="Manual")

    async def submit(self, conversation_id: int, content: str, *, when_busy: str | None = None, request_id: str | None = None) -> SubmitResult:
        self.submissions.append({"content": content, "when_busy": when_busy})
        return SubmitResult(submission_id=str(len(self.submissions)))

    async def abort(self, conversation_id: int) -> None:
        self.aborts.append(conversation_id)

    async def record_user_turn(self, conversation_id: int, text: str) -> ChatMessage:
        message = ChatMessage(
            id=f"manual-continuation-{len(self.recorded_turns) + 1}",
            role="user",
            text=text,
            timestamp=1 + len(self.recorded_turns),
        )
        self.recorded_turns.append(message)
        return message

    def subscribe(self, conversation_id: int) -> ManualSubscription:
        self.submission = ManualSubscription()
        self.submission.queue.put_nowait(
            AgentSnapshot(messages=[], active=False, phase="idle", partial_text="", run_key=None)
        )
        return self.submission

    def push(self, event: AgentEvent) -> None:
        assert self.submission is not None
        self.submission.queue.put_nowait(event)


async def test_steer_same_run_claims_only_the_post_steer_generation(base_settings: Settings) -> None:
    settings = replace(base_settings, barge_in_mode="steer")
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        settings, transcripts=["First question.", "Second question."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta="The first answer is long enough. ", generation="gen-1"))
        await wait_until(lambda: bool(transport.json_frames("audio_start")), label="first audio")

        # Barge in while audio is active. Steer mode flushes audio but does not abort.
        await speak(transport)
        await wait_until(lambda: bool(transport.json_frames("stop_audio")), label="stop_audio")
        await wait_until(lambda: len(bridge.submissions) == 2, label="steer submission")
        assert bridge.submissions[-1] == {"content": f"{VOICE_TURN_PREFIX}Second question.", "when_busy": "steer"}
        assert bridge.aborts == []

        # Text from the generation that was active at the interruption is muted.
        bridge.push(TextDelta(run_key="run-1", delta="OLD ANSWER MUST NOT SPEAK. ", generation="gen-1"))
        await asyncio.sleep(0.05)

        # Pi keeps the same run for a steered input: the next generation answers
        # the new voice turn and is spoken under the new output generation.
        stop_generation = transport.json_frames("stop_audio")[-1]["generation"]
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-2"))
        bridge.push(TextDelta(run_key="run-1", delta="Here is the fresh answer. ", generation="gen-2"))
        await wait_until(
            lambda: any(f["generation"] >= stop_generation for f in transport.json_frames("audio_start")),
            label="steered same-run audio",
        )
        assert not any("OLD ANSWER" in call for call in tts.calls)
        assert any("fresh answer" in call for call in tts.calls)

        bridge.push(RunEnded(run_key="run-1", final_text="Here is the fresh answer."))
        await wait_until(
            lambda: any(f["run_key"] == "run-1" for f in transport.json_frames("assistant_final")),
            label="fresh answer finalized",
        )
        bridge.push(
            TextDelta(run_key="run-1", delta="STALE AFTER END MUST NOT SPEAK. ", generation="gen-2")
        )
        await asyncio.sleep(0.05)
        assert not any("STALE AFTER END" in call for call in tts.calls)
    finally:
        await close_session(session, transport, task)


async def test_reconnect_resync_resends_unchanged_transcript(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, bridge=bridge  # type: ignore[arg-type]
    )
    try:
        active_snapshot = AgentSnapshot(
            messages=[],
            active=True,
            phase="thinking",
            partial_text="Working on it",
            run_key="run-1",
        )
        bridge.push(active_snapshot)
        await wait_until(lambda: len(transport.json_frames("transcript")) == 1, label="active transcript")
        assert transport.json_frames("transcript")[-1]["partial_text"] == "Working on it"

        # The SSE stream reconnects and sends the identical baseline snapshot.
        # The reconnect clears the last-sent transcript signature so the client
        # still receives a fresh transcript frame.
        bridge.push(BridgeStatus("connected"))
        bridge.push(active_snapshot)
        await wait_until(
            lambda: len(transport.json_frames("transcript")) == 2,
            timeout=1.0,
            label="forced transcript resync after reconnect",
        )
        resync = transport.json_frames("transcript")[-1]
        assert resync["partial_text"] == "Working on it"
        assert resync["phase"] == "thinking" and resync["active"] is True
    finally:
        await close_session(session, transport, task)


async def test_voice_turn_keeps_speaking_after_tool_round_continuation(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Remember that I like tea."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")

        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta="Saving that. ", generation="gen-1"))
        await wait_until(lambda: any("Saving that" in call for call in tts.calls), label="first audio")
        bridge.push(RunEnded(run_key="run-1", final_text="Saving that."))
        await wait_until(
            lambda: any(f["run_key"] == "run-1" for f in transport.json_frames("assistant_final")),
            label="first run finalized",
        )

        # Pi Durable starts a fresh task for the continuation after the tool round.
        bridge.push(RunStarted(run_key="run-2", resumed=False, continuation=True))
        bridge.push(GenerationStarted(run_key="run-2", generation="gen-2"))
        bridge.push(TextDelta(run_key="run-2", delta="Saved. Tea it is.", generation="gen-2"))
        await wait_until(
            lambda: any("Tea it is." in call or "Saved." in call for call in tts.calls),
            label="continuation audio",
        )
        assert not transport.json_frames("stop_audio")

        bridge.push(RunEnded(run_key="run-2", final_text="Saved. Tea it is."))
        await wait_until(
            lambda: any(f["run_key"] == "run-2" for f in transport.json_frames("assistant_final")),
            label="continuation finalized",
        )

        # A later run for a new user input is not claimed by the old voice turn.
        bridge.push(RunStarted(run_key="run-3", resumed=False, continuation=False))
        bridge.push(GenerationStarted(run_key="run-3", generation="gen-3"))
        bridge.push(TextDelta(run_key="run-3", delta="Typed answer must stay silent.", generation="gen-3"))
        await wait_until(
            lambda: any(
                f["delta"] == "Typed answer must stay silent."
                for f in transport.json_frames("assistant_delta")
            ),
            label="unowned delta displayed",
        )
        await asyncio.sleep(0.05)
        assert not any("Typed answer must stay silent." in call for call in tts.calls)
    finally:
        await close_session(session, transport, task)


async def test_invalid_conversation_does_not_crash_session(base_settings: Settings) -> None:
    # Existing session tests cover the happy path; this asserts an empty VAD
    # utterance produces a recoverable error and returns to idle.
    session, transport, task, bridge, stt, tts = await start_session(base_settings, transcripts=[""])
    try:
        await speak(transport)
        await wait_until(lambda: bool(transport.json_frames("error")), label="empty transcript error")
        assert "didn't catch" in transport.json_frames("error")[-1]["message"].lower()
        await wait_until(lambda: transport.json_frames("state")[-1]["state"] == "idle", label="idle")
        assert bridge.submissions == []
    finally:
        await close_session(session, transport, task)


async def test_oversized_audio_frame_is_rejected_and_session_stays_usable(base_settings: Settings) -> None:
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Still works."]
    )
    try:
        transport.push({"type": "listen_start", "mode": "ptt"})
        transport.push(b"\x00" * (MAX_AUDIO_FRAME_BYTES + 2))
        await wait_until(
            lambda: bool(transport.json_frames("error")),
            timeout=1.0,
            label="oversized audio error",
        )
        error = transport.json_frames("error")[-1]
        assert error["recoverable"] is True
        assert "large" in error["message"].lower()
        assert session.closed is False and not task.done()

        # The session and framer remain usable for normal audio.
        normal_audio = loud_frames(2) + silence_frames(4)
        transport.push(normal_audio)
        transport.push({"type": "listen_stop"})
        await wait_until(lambda: len(bridge.submissions) == 1, label="audio after rejected frame")
        assert bridge.submissions[-1]["content"] == f"{VOICE_TURN_PREFIX}Still works."
        assert stt.calls == [len(normal_audio)]
    finally:
        await close_session(session, transport, task)


async def test_ptt_holds_audio_through_pauses_until_release(base_settings: Settings) -> None:
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Hold on, let me think."]
    )
    try:
        transport.push({"type": "listen_start", "mode": "ptt"})
        transport.push(loud_frames(2) + silence_frames(10))
        await asyncio.sleep(0.12)
        # A pause while the key is held must not end the turn or transcribe yet.
        assert bridge.submissions == []
        assert transport.json_frames("user_transcript") == []
        assert not transport.json_frames("vad") or all(f["event"] != "speech_end" for f in transport.json_frames("vad"))

        transport.push({"type": "listen_stop"})
        await wait_until(lambda: len(bridge.submissions) == 1, label="submission after release")
        assert bridge.submissions[0]["content"] == f"{VOICE_TURN_PREFIX}Hold on, let me think."
        assert stt.calls and stt.calls[0] == 12 * FRAME_BYTES  # full held audio
    finally:
        await close_session(session, transport, task)


async def test_speech_budget_caps_long_answer_and_offers_to_continue(base_settings: Settings) -> None:
    settings = replace(base_settings, max_spoken_words=8, speech_budget_offer_text="Want me to go on?")
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        settings, transcripts=["Tell me everything."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")

        full_answer = (
            "First short answer here. "
            "Second sentence adds detail. "
            "Third sentence should not be spoken. "
            "Fourth sentence is also withheld."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=full_answer, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=full_answer))
        await wait_until(lambda: len(tts.calls) >= 3, label="capped speech plus offer")
        await asyncio.sleep(0.05)

        assert tts.calls == [
            "First short answer here.",
            "Second sentence adds detail.",
            "Want me to go on?",
        ]
        assert transport.json_frames("assistant_final")[-1]["text"] == full_answer
        kinds = [f["kind"] for f in transport.json_frames("audio_start")]
        blocks = [kind for i, kind in enumerate(kinds) if i == 0 or kinds[i - 1] != kind]
        assert blocks == ["answer", "offer"]
    finally:
        await close_session(session, transport, task)


async def test_speech_budget_zero_speaks_every_sentence(base_settings: Settings) -> None:
    settings = replace(base_settings, max_spoken_words=0)
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        settings, transcripts=["Tell me everything."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        full_answer = "First sentence here. Second sentence here. Third sentence here."
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=full_answer, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=full_answer))
        await wait_until(lambda: len(tts.calls) >= 3, label="all sentences spoken")
        assert tts.calls == ["First sentence here.", "Second sentence here.", "Third sentence here."]
        assert all(f["kind"] == "answer" for f in transport.json_frames("audio_start"))
    finally:
        await close_session(session, transport, task)


async def test_mock_agent_voice_reply_uses_gist_marker_detail_and_speaks_only_gist(base_settings: Settings) -> None:
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["What can you do?"]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="mock voice submission")
        await wait_until(
            lambda: bool(transport.json_frames("transcript"))
            and transport.json_frames("transcript")[-1]["active"] is False
            and len(transport.json_frames("transcript")[-1]["messages"]) >= 2,
            timeout=4.0,
            label="mock voice reply committed",
        )
        await wait_until(lambda: len(tts.calls) >= 1, label="mock gist speech")
        await asyncio.sleep(0.05)

        stored = transport.json_frames("transcript")[-1]["messages"][1]["text"]
        marker_line = f"\n{VOICE_DETAIL_MARKER}\n"
        assert marker_line in stored
        gist, detail = stored.split(marker_line, 1)
        assert gist.strip() and detail.strip()
        assert not any(VOICE_DETAIL_MARKER in call for call in tts.calls)
        assert not any("Try telling me" in call for call in tts.calls)
        assert any("mock mode" in call for call in tts.calls)
        assert session.continuation_point == ContinuationPoint(
            offset=stored.index(detail.lstrip()), section="detail"
        )
    finally:
        await close_session(session, transport, task)


async def test_say_frame_submits_marked_voice_turn_and_speaks_reply(base_settings: Settings) -> None:
    session, transport, task, bridge, stt, tts = await start_session(base_settings, transcripts=[])
    try:
        transport.push({"type": "say", "text": "What can you do?"})
        await wait_until(lambda: len(bridge.submissions) == 1, label="say submission")
        assert bridge.submissions[0]["content"] == f"{VOICE_TURN_PREFIX}What can you do?"
        assert bridge.submissions[0]["when_busy"] is None
        assert stt.calls == []
        assert transport.json_frames("user_transcript")[-1] == {
            "type": "user_transcript",
            "modality": "voice",
            "text": "What can you do?",
        }
        await wait_until(lambda: bool(transport.json_frames("audio_start")), label="spoken reply")
        assert tts.calls and any("mock mode" in call for call in tts.calls)
    finally:
        await close_session(session, transport, task)


async def test_say_frame_flushes_greeting_audio_before_answering(base_settings: Settings) -> None:
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=[], greet=True
    )
    try:
        await wait_until(lambda: bool(transport.json_frames("greeting")), label="greeting frame")
        transport.push({"type": "say", "text": "Help me plan my day"})
        await wait_until(lambda: any(f.get("reason") == "say" for f in transport.json_frames("stop_audio")), label="greeting flushed")
        await wait_until(lambda: len(bridge.submissions) == 1, label="say submission")
        assert bridge.submissions[0]["content"] == f"{VOICE_TURN_PREFIX}Help me plan my day"
    finally:
        await close_session(session, transport, task)


async def _drain_audio(session: VoiceSession, transport: MemoryTransport) -> None:
    starts = transport.json_frames("audio_start")
    assert starts, "expected audio before draining"
    generation = starts[-1]["generation"]
    transport.push({"type": "playback_drained", "generation": generation})
    await wait_until(
        lambda: not session.output_active and session.tts_pending == 0,
        label="audio drained",
    )


async def test_spoken_continuation_resumes_stored_detail_without_model_call(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "go on"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "The fix is in.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail sentence. Second detail sentence."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="gist spoken")
        assert tts.calls == ["The fix is in."]
        await _drain_audio(session, transport)

        await speak(transport)
        await wait_until(lambda: len(tts.calls) >= 3, label="detail resumed")
        await asyncio.sleep(0.05)

        assert tts.calls == [
            "The fix is in.",
            "First detail sentence.",
            "Second detail sentence.",
        ]
        # Resumed playback audio keeps the stored detail sentences' gateway ids
        # so the voice-screen highlight follows the resumed text (#23/#24).
        resumed_ids = list(
            dict.fromkeys(
                f["sentence_id"]
                for f in transport.json_frames("audio_start")
                if f["kind"] == "answer" and f.get("sentence_id") in (1, 2)
            )
        )
        assert resumed_ids == [1, 2]
        assert len(bridge.submissions) == 1
        assert bridge.aborts == []
        assert len(bridge.recorded_turns) == 1
        assert bridge.recorded_turns[0].text == "go on"
        assert session.continuation_point is None
        assert len(transport.json_frames("assistant_final")) == 1
        messages = transport.json_frames("transcript")[-1]["messages"]
        assert any(m["role"] == "user" and m["text"] == "go on" for m in messages)
        assert not any(VOICE_DETAIL_MARKER in call for call in tts.calls)
    finally:
        await close_session(session, transport, task)


async def test_spoken_continuation_resets_word_ceiling_per_stretch(base_settings: Settings) -> None:
    settings = replace(base_settings, max_spoken_words=4, speech_budget_offer_text="Want me to go on?")
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        settings,
        transcripts=["Explain.", "go on", "go on"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "Gist here.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "One two three. Four five six. Seven eight nine."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="gist spoken")
        await _drain_audio(session, transport)

        await speak(transport)
        await wait_until(lambda: len(tts.calls) >= 3, label="first resumed stretch")
        await asyncio.sleep(0.05)
        assert tts.calls == ["Gist here.", "One two three.", "Want me to go on?"]
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Four five six."), section="detail"
        )
        await _drain_audio(session, transport)

        await speak(transport)
        await wait_until(lambda: len(tts.calls) >= 5, label="second resumed stretch")
        await asyncio.sleep(0.05)
        assert tts.calls == [
            "Gist here.",
            "One two three.",
            "Want me to go on?",
            "Four five six.",
            "Want me to go on?",
        ]
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Seven eight nine."), section="detail"
        )
    finally:
        await close_session(session, transport, task)


async def test_go_on_without_continuation_point_falls_through_to_model(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["go on"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="model fallthrough")
        assert bridge.submissions[0]["content"] == f"{VOICE_TURN_PREFIX}go on"
        assert bridge.recorded_turns == []
    finally:
        await close_session(session, transport, task)


async def test_duplicate_continuation_trigger_during_playback_is_coalesced(base_settings: Settings) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain.", "go on", "go on"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "Gist here.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail one. Detail two. Detail three."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="gist spoken")
        await _drain_audio(session, transport)

        await speak(transport)
        await wait_until(lambda: len(tts.calls) >= 4, label="detail resumed")
        assert tts.calls == ["Gist here.", "Detail one.", "Detail two.", "Detail three."]
        assert session.output_active is True

        # A second trigger while that resumed playback is still sounding must
        # not queue the detail again or start a model run.
        await speak(transport)
        await wait_until(lambda: len(bridge.recorded_turns) == 2, label="duplicate recorded")
        await asyncio.sleep(0.05)
        assert tts.calls == ["Gist here.", "Detail one.", "Detail two.", "Detail three."]
        assert len(bridge.submissions) == 1
        assert bridge.aborts == []
        assert session.continuation_point is None
    finally:
        await close_session(session, transport, task)


async def test_continuation_during_live_detail_streaming_speaks_as_sentences_arrive(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain.", "go on"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        prefix = f"Gist here.\n{VOICE_DETAIL_MARKER}\nFirst detail"
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=prefix, generation="gen-1"))
        await wait_until(lambda: len(tts.calls) >= 1, label="gist spoken")
        assert tts.calls == ["Gist here."]
        assert session.continuation_point == ContinuationPoint(
            offset=prefix.index("First detail"), section="detail"
        )
        await _drain_audio(session, transport)

        await speak(transport)
        await wait_until(lambda: len(bridge.recorded_turns) == 1, label="continuation accepted")
        await asyncio.sleep(0.05)
        assert tts.calls == ["Gist here."]
        assert bridge.aborts == []

        bridge.push(
            TextDelta(
                run_key="run-1",
                delta=" sentence arrives. Second detail sentence",
                generation="gen-1",
            )
        )
        await wait_until(
            lambda: "First detail sentence arrives." in tts.calls,
            label="live detail sentence spoken",
        )

        tail = " completes. Third detail sentence."
        bridge.push(TextDelta(run_key="run-1", delta=tail, generation="gen-1"))
        await wait_until(
            lambda: "Second detail sentence completes." in tts.calls,
            label="next live detail sentence spoken",
        )
        assert tts.calls == [
            "Gist here.",
            "First detail sentence arrives.",
            "Second detail sentence completes.",
        ]
        assert len(bridge.submissions) == 1
        assert bridge.aborts == []
        assert session.continuation_point is not None

        full = prefix + " sentence arrives. Second detail sentence" + tail
        bridge.push(RunEnded(run_key="run-1", final_text=full))
        await wait_until(
            lambda: "Third detail sentence." in tts.calls,
            label="final live detail sentence flushed",
        )
        await wait_until(
            lambda: bool(transport.json_frames("assistant_final")),
            label="run ended",
        )
        assert tts.calls == [
            "Gist here.",
            "First detail sentence arrives.",
            "Second detail sentence completes.",
            "Third detail sentence.",
        ]
        assert session.continuation_point is None
        assert session.resume_playback is None
    finally:
        await close_session(session, transport, task)


async def test_mock_agent_records_spoken_continuation_as_user_turn_without_reply(
    base_settings: Settings,
) -> None:
    bridge = CountingMockBridge(tool_delay=0.0, delta_delay=0.001)
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["What can you do?", "go on"],
        bridge=bridge,
    )
    try:
        await speak(transport)
        await wait_until(
            lambda: bool(transport.json_frames("transcript"))
            and transport.json_frames("transcript")[-1]["active"] is False
            and len(transport.json_frames("transcript")[-1]["messages"]) >= 2,
            timeout=4.0,
            label="first mock reply",
        )
        await asyncio.sleep(0.05)
        await _drain_audio(session, transport)
        assert len(bridge.submissions) == 1

        await speak(transport)
        await wait_until(
            lambda: any("Try telling me" in call for call in tts.calls),
            timeout=4.0,
            label="stored mock detail resumed",
        )
        await wait_until(
            lambda: any(
                message["role"] == "user" and message["text"] == "go on"
                for message in transport.json_frames("transcript")[-1]["messages"]
            ),
            label="continuation turn recorded in transcript",
        )
        await asyncio.sleep(0.05)
        assert len(bridge.submissions) == 1
        assert bridge.aborts == []
        messages = transport.json_frames("transcript")[-1]["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant", "user"]
        assert messages[-1]["text"] == "go on"
        assert tts.calls.count("Try telling me your name, where you live, or something you like.") == 1
    finally:
        await close_session(session, transport, task)


async def test_reply_sentences_frame_publishes_gateway_spans_and_audio_sentence_ids(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain the fix."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "The fix is in. Tests pass.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail one. Detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: bool(transport.json_frames("reply_sentences"))
            and transport.json_frames("reply_sentences")[-1]["complete"] is True
            and len(tts.calls) >= 2,
            label="sentence map published",
        )
        await asyncio.sleep(0.05)

        frame = transport.json_frames("reply_sentences")[-1]
        assert frame["reply_id"] == "run-1"
        sentences = frame["sentences"]
        assert [(s["id"], s["section"]) for s in sentences] == [
            (0, "gist"),
            (1, "gist"),
            (2, "detail"),
            (3, "detail"),
        ]
        assert [raw[s["raw_start"] : s["raw_end"]] for s in sentences] == [
            "The fix is in.",
            "Tests pass.",
            "Detail one.",
            "Detail two.",
        ]
        assert all(VOICE_DETAIL_MARKER not in raw[s["raw_start"] : s["raw_end"]] for s in sentences)

        answer_starts = [f for f in transport.json_frames("audio_start") if f["kind"] == "answer"]
        assert answer_starts
        assert all(isinstance(f.get("sentence_id"), int) for f in answer_starts)
        assert list(dict.fromkeys(f["sentence_id"] for f in answer_starts)) == [0, 1]
        assert not any(f.get("sentence_id") in (2, 3) for f in answer_starts)
    finally:
        await close_session(session, transport, task)


async def test_playback_progress_highlights_sentences_including_detail_and_stop_clears(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain the fix."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "The fix is in. Tests pass.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail one. Detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: bool(transport.json_frames("reply_sentences"))
            and transport.json_frames("reply_sentences")[-1]["complete"] is True,
            label="sentence map published",
        )
        generation = transport.json_frames("audio_start")[0]["generation"]

        def progress(sentence_id: int, state: str, *, gen: int | None = None) -> None:
            transport.push(
                {
                    "type": "playback_progress",
                    "generation": generation if gen is None else gen,
                    "sentence_id": sentence_id,
                    "state": state,
                }
            )

        progress(0, "started")
        await wait_until(
            lambda: transport.json_frames("sentence_active")
            and transport.json_frames("sentence_active")[-1]["sentence_id"] == 0,
            label="first sentence active",
        )
        assert transport.json_frames("sentence_active")[-1]["reply_id"] == "run-1"

        progress(1, "started")
        await wait_until(
            lambda: transport.json_frames("sentence_active")[-1]["sentence_id"] == 1,
            label="second sentence active",
        )
        progress(1, "finished")
        await wait_until(
            lambda: transport.json_frames("sentence_active")[-1]["sentence_id"] is None,
            label="highlight cleared after sentence",
        )

        # Resumed detail playback uses the stored detail sentence's gateway id.
        progress(2, "started")
        await wait_until(
            lambda: transport.json_frames("sentence_active")[-1]["sentence_id"] == 2,
            label="detail sentence active",
        )

        # Stale generations and unknown sentence ids are ignored.
        before = len(transport.json_frames("sentence_active"))
        progress(0, "started", gen=generation - 1)
        transport.push(
            {
                "type": "playback_progress",
                "generation": generation,
                "sentence_id": 999,
                "state": "started",
            }
        )
        await asyncio.sleep(0.05)
        assert len(transport.json_frames("sentence_active")) == before

        # A stop flushes audio and clears the highlight.
        transport.push({"type": "text", "text": "Never mind."})
        await wait_until(lambda: bool(transport.json_frames("stop_audio")), label="stop audio")
        await wait_until(
            lambda: transport.json_frames("sentence_active")[-1]["sentence_id"] is None,
            label="highlight cleared on stop",
        )
        assert transport.json_frames("sentence_active")[-1]["reply_id"] == "run-1"
    finally:
        await close_session(session, transport, task)


async def test_empty_gist_fallback_detail_audio_carries_detail_sentence_ids(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Detail only."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = f"{VOICE_DETAIL_MARKER}\nDetail one. Detail two."
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(
            lambda: transport.json_frames("reply_sentences")
            and transport.json_frames("reply_sentences")[-1]["complete"] is True
            and len(tts.calls) >= 2,
            label="fallback detail spoken",
        )
        sentences = transport.json_frames("reply_sentences")[-1]["sentences"]
        assert [(s["id"], s["section"]) for s in sentences] == [(0, "detail"), (1, "detail")]
        answer_starts = [f for f in transport.json_frames("audio_start") if f["kind"] == "answer"]
        assert list(dict.fromkeys(f["sentence_id"] for f in answer_starts)) == [0, 1]
    finally:
        await close_session(session, transport, task)


async def test_continue_control_resumes_from_continuation_point_without_model_call(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain the fix."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "The fix is in.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail sentence. Second detail sentence."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="gist spoken")
        await _drain_audio(session, transport)
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("First detail"), section="detail"
        )
        await wait_until(
            lambda: bool(transport.json_frames("playback_state"))
            and transport.json_frames("playback_state")[-1]["continuation_available"] is True,
            label="continuation advertised",
        )
        assert transport.json_frames("playback_state")[-1]["active_reply_id"] == "run-1"

        transport.push({"type": "continue"})
        await wait_until(lambda: len(tts.calls) >= 3, label="detail resumed by control")
        await asyncio.sleep(0.05)

        assert tts.calls == [
            "The fix is in.",
            "First detail sentence.",
            "Second detail sentence.",
        ]
        assert len(bridge.submissions) == 1
        assert bridge.recorded_turns == []
        assert bridge.aborts == []
        assert session.continuation_point is None
        await wait_until(
            lambda: transport.json_frames("playback_state")[-1]["continuation_available"] is False,
            label="continuation cleared after control playback",
        )
    finally:
        await close_session(session, transport, task)


async def test_pause_during_playback_keeps_point_at_last_completed_and_resume_continues_next(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain the fix."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "Gist one. Gist two.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail one. Detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 2, label="gist spoken")
        generation = transport.json_frames("audio_start")[0]["generation"]

        def progress(sentence_id: int, state: str) -> None:
            transport.push(
                {
                    "type": "playback_progress",
                    "generation": generation,
                    "sentence_id": sentence_id,
                    "state": state,
                }
            )

        progress(0, "started")
        progress(0, "finished")
        progress(1, "started")
        await wait_until(
            lambda: session.active_sentence_id == 1, label="second gist sentence active"
        )

        transport.push({"type": "pause_playback"})
        await wait_until(
            lambda: any(f.get("reason") == "pause" for f in transport.json_frames("stop_audio")),
            label="pause stop_audio",
        )
        await wait_until(lambda: session.playback_paused is True, label="paused state")
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Gist two."), section="gist"
        )
        await wait_until(
            lambda: transport.json_frames("playback_state")[-1]["paused"] is True,
            label="paused advertised",
        )
        assert transport.json_frames("playback_state")[-1]["continuation_available"] is True
        assert session.output_active is False
        assert len(bridge.submissions) == 1
        assert bridge.recorded_turns == []

        transport.push({"type": "continue"})
        await wait_until(lambda: len(tts.calls) >= 5, label="resumed from next unspoken")
        await asyncio.sleep(0.05)
        assert tts.calls == [
            "Gist one.",
            "Gist two.",
            "Gist two.",
            "Detail one.",
            "Detail two.",
        ]
        assert session.continuation_point is None
        assert session.playback_paused is False
        assert len(bridge.submissions) == 1
    finally:
        await close_session(session, transport, task)


async def test_pause_before_any_playback_progress_replays_in_flight_gist_sentence(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain the fix."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "Gist one. Gist two.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail one. Detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 2, label="gist spoken")
        # The detail marker arrived while the gist was still sounding, so the
        # stored point sits at the detail start before any playback ack.
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Detail one."), section="detail"
        )
        assert session.active_sentence_id is None
        assert session.last_completed_sentence_id is None

        transport.push({"type": "pause_playback"})
        await wait_until(lambda: session.playback_paused is True, label="paused")
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Gist one."), section="gist"
        )

        transport.push({"type": "continue"})
        await wait_until(lambda: len(tts.calls) >= 6, label="resumed from in-flight gist")
        await asyncio.sleep(0.05)
        assert tts.calls == [
            "Gist one.",
            "Gist two.",
            "Gist one.",
            "Gist two.",
            "Detail one.",
            "Detail two.",
        ]
        assert session.continuation_point is None
    finally:
        await close_session(session, transport, task)


async def test_spoken_stop_phrase_pauses_playback_without_abort_or_model_turn(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "wait"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "The fix is in.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail sentence. Second detail sentence."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="gist spoken")
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("First detail"), section="detail"
        )
        generation = transport.json_frames("audio_start")[0]["generation"]
        for state in ("started", "finished"):
            transport.push(
                {
                    "type": "playback_progress",
                    "generation": generation,
                    "sentence_id": 0,
                    "state": state,
                }
            )
        await wait_until(
            lambda: session.last_completed_sentence_id == 0, label="gist sentence completed"
        )

        await speak(transport)
        await wait_until(
            lambda: any(f.get("reason") == "pause" for f in transport.json_frames("stop_audio")),
            label="stop phrase paused playback",
        )
        await wait_until(lambda: len(bridge.recorded_turns) == 1, label="stop recorded")
        await asyncio.sleep(0.05)

        assert bridge.recorded_turns[0].text == "wait"
        assert len(bridge.submissions) == 1
        assert bridge.aborts == []
        assert session.playback_paused is True
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("First detail"), section="detail"
        )
        messages = transport.json_frames("transcript")[-1]["messages"]
        assert any(m["role"] == "user" and m["text"] == "wait" for m in messages)
    finally:
        await close_session(session, transport, task)


async def test_spoken_stop_during_generation_with_preserved_point_aborts_and_submits(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "Another question.", "stop"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        first_raw = (
            "First gist.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail one. First detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=first_raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=first_raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="first gist spoken")
        await _drain_audio(session, transport)
        old_point = ContinuationPoint(
            offset=first_raw.index("First detail one."), section="detail"
        )
        assert session.continuation_point == old_point

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 2, label="second submission")
        bridge.push(RunStarted(run_key="run-2", resumed=False))
        bridge.push(GenerationStarted(run_key="run-2", generation="gen-1"))
        await asyncio.sleep(0.05)
        # The new run is generating before any speech: the old point is kept.
        assert session.continuation_point == old_point
        assert session.active_answer_id == "run-1"
        assert session.output_active is False

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 3, label="stop turn submitted")
        await asyncio.sleep(0.05)

        assert bridge.aborts == [1]
        assert bridge.submissions[-1] == {
            "content": f"{VOICE_TURN_PREFIX}stop",
            "when_busy": None,
        }
        assert bridge.recorded_turns == []
        assert not any(
            f.get("reason") == "pause" for f in transport.json_frames("stop_audio")
        )
        assert session.playback_paused is False
        assert session.continuation_point == old_point
    finally:
        await close_session(session, transport, task)


async def test_spoken_stop_during_generation_with_preserved_point_steers_in_steer_mode(
    base_settings: Settings,
) -> None:
    settings = replace(base_settings, barge_in_mode="steer")
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        settings,
        transcripts=["Explain the fix.", "Another question.", "wait"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        first_raw = (
            "First gist.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail one."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=first_raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=first_raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="first gist spoken")
        await _drain_audio(session, transport)
        old_point = ContinuationPoint(
            offset=first_raw.index("First detail one."), section="detail"
        )
        assert session.continuation_point == old_point

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 2, label="second submission")
        bridge.push(RunStarted(run_key="run-2", resumed=False))
        bridge.push(GenerationStarted(run_key="run-2", generation="gen-1"))
        await asyncio.sleep(0.05)
        assert session.continuation_point == old_point

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 3, label="stop steered")
        await asyncio.sleep(0.05)

        assert bridge.aborts == []
        assert bridge.submissions[-1] == {
            "content": f"{VOICE_TURN_PREFIX}wait",
            "when_busy": "steer",
        }
        assert bridge.recorded_turns == []
        assert not any(
            f.get("reason") == "pause" for f in transport.json_frames("stop_audio")
        )
        assert session.playback_paused is False
        assert session.continuation_point == old_point
    finally:
        await close_session(session, transport, task)


async def test_substantive_barge_in_during_generation_with_preserved_point_aborts_and_submits(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "Another question.", "Actually answer this instead."],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        first_raw = (
            "First gist.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail one."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=first_raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=first_raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="first gist spoken")
        await _drain_audio(session, transport)
        old_point = ContinuationPoint(
            offset=first_raw.index("First detail one."), section="detail"
        )
        assert session.continuation_point == old_point

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 2, label="second submission")
        bridge.push(RunStarted(run_key="run-2", resumed=False))
        bridge.push(GenerationStarted(run_key="run-2", generation="gen-1"))
        await asyncio.sleep(0.05)

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 3, label="barge-in submitted")
        await asyncio.sleep(0.05)

        assert bridge.aborts == [1]
        assert bridge.submissions[-1] == {
            "content": f"{VOICE_TURN_PREFIX}Actually answer this instead.",
            "when_busy": None,
        }
        assert bridge.recorded_turns == []
        assert session.continuation_point == old_point
    finally:
        await close_session(session, transport, task)


async def test_spoken_stop_during_resumed_playback_pauses_and_keeps_point(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "go on", "wait"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        raw = (
            "Gist here.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail one. Detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="gist spoken")
        await _drain_audio(session, transport)
        detail_point = ContinuationPoint(
            offset=raw.index("Detail one."), section="detail"
        )
        assert session.continuation_point == detail_point

        await speak(transport)
        await wait_until(lambda: len(tts.calls) >= 3, label="resumed detail playback")
        assert session.output_active is True

        await speak(transport)
        await wait_until(
            lambda: any(
                f.get("reason") == "pause" for f in transport.json_frames("stop_audio")
            ),
            label="resumed playback paused",
        )
        await wait_until(lambda: len(bridge.recorded_turns) == 2, label="stop recorded")
        await asyncio.sleep(0.05)

        assert [turn.text for turn in bridge.recorded_turns] == ["go on", "wait"]
        assert session.playback_paused is True
        assert session.continuation_point == detail_point
        assert bridge.aborts == []
        assert len(bridge.submissions) == 1
    finally:
        await close_session(session, transport, task)


async def test_tap_sentence_speaks_from_sentence_and_moves_continuation_point(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain the fix."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "Gist one. Gist two.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail one. Detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 2, label="gist spoken")
        await _drain_audio(session, transport)

        transport.push(
            {"type": "tap_sentence", "reply_id": "run-1", "sentence_id": 2}
        )
        await wait_until(lambda: len(tts.calls) >= 4, label="tapped sentence spoken")
        await asyncio.sleep(0.05)
        assert tts.calls == [
            "Gist one.",
            "Gist two.",
            "Detail one.",
            "Detail two.",
        ]
        assert session.active_answer_id == "run-1"
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Detail one."), section="detail"
        )
        generation = transport.json_frames("audio_start")[-1]["generation"]
        transport.push(
            {
                "type": "playback_progress",
                "generation": generation,
                "sentence_id": 2,
                "state": "started",
            }
        )
        await wait_until(
            lambda: session.active_sentence_id == 2, label="tapped sentence active"
        )
        assert transport.json_frames("sentence_active")[-1]["reply_id"] == "run-1"
        transport.push(
            {
                "type": "playback_progress",
                "generation": generation,
                "sentence_id": 2,
                "state": "finished",
            }
        )
        await wait_until(
            lambda: session.continuation_point
            == ContinuationPoint(offset=raw.index("Detail two."), section="detail"),
            label="point advanced to next unspoken",
        )
        assert len(bridge.submissions) == 1
        assert bridge.recorded_turns == []
    finally:
        await close_session(session, transport, task)


async def test_tap_older_answer_reactivates_it_as_active_resumable(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "What else happened?", "go on"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        first_raw = (
            "First gist.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail one. First detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=first_raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=first_raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="first gist spoken")
        await _drain_audio(session, transport)
        first_point = ContinuationPoint(
            offset=first_raw.index("First detail one."), section="detail"
        )
        assert session.continuation_point == first_point

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 2, label="second submission")
        bridge.push(RunStarted(run_key="run-2", resumed=False))
        bridge.push(GenerationStarted(run_key="run-2", generation="gen-1"))
        await asyncio.sleep(0.05)
        # The old point survives until the new answer actually starts speaking.
        assert session.active_answer_id == "run-1"
        assert session.continuation_point == first_point

        second_raw = (
            "Second gist.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Second detail one. Second detail two."
        )
        bridge.push(TextDelta(run_key="run-2", delta=second_raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-2", final_text=second_raw))
        await wait_until(lambda: len(tts.calls) >= 2, label="second gist spoken")
        await _drain_audio(session, transport)
        assert session.active_answer_id == "run-2"
        assert session.continuation_point == ContinuationPoint(
            offset=second_raw.index("Second detail one."), section="detail"
        )

        # Tapping the older answer reactivates it and speaks from that sentence.
        transport.push(
            {"type": "tap_sentence", "reply_id": "run-1", "sentence_id": 1}
        )
        await wait_until(
            lambda: tts.calls.count("First detail one.") == 1,
            label="older answer tapped",
        )
        await asyncio.sleep(0.05)
        assert session.active_answer_id == "run-1"
        assert session.continuation_point == ContinuationPoint(
            offset=first_raw.index("First detail one."), section="detail"
        )

        generation = transport.json_frames("audio_start")[-1]["generation"]
        transport.push(
            {
                "type": "playback_progress",
                "generation": generation,
                "sentence_id": 1,
                "state": "started",
            }
        )
        await wait_until(lambda: session.active_sentence_id == 1, label="tap active")
        transport.push({"type": "pause_playback"})
        await wait_until(lambda: session.playback_paused is True, label="paused old answer")
        await wait_until(
            lambda: any(f.get("reason") == "pause" for f in transport.json_frames("stop_audio")),
            label="pause audio",
        )

        # A spoken continuation now resumes the reactivated older answer.
        await speak(transport)
        await wait_until(lambda: len(bridge.recorded_turns) == 1, label="go on recorded")
        await asyncio.sleep(0.05)
        assert len(bridge.submissions) == 2
        assert bridge.aborts == []
        assert session.active_answer_id == "run-1"
        assert tts.calls[-2:] == ["First detail one.", "First detail two."]
        assert session.continuation_point is None
    finally:
        await close_session(session, transport, task)


async def test_tap_older_answer_during_live_generation_is_not_interrupted_by_new_deltas(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "What else happened?"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        first_raw = (
            "First gist.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail one. First detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=first_raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=first_raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="first gist spoken")
        await _drain_audio(session, transport)
        first_point = ContinuationPoint(
            offset=first_raw.index("First detail one."), section="detail"
        )
        assert session.continuation_point == first_point

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 2, label="second submission")
        bridge.push(RunStarted(run_key="run-2", resumed=False))
        bridge.push(GenerationStarted(run_key="run-2", generation="gen-1"))
        second_prefix = "Second gist one. "
        bridge.push(TextDelta(run_key="run-2", delta=second_prefix, generation="gen-1"))
        await wait_until(lambda: "Second gist one." in tts.calls, label="second gist speaking")
        assert session.active_answer_id == "run-2"

        # The user taps the older answer while run-2 is still streaming.
        transport.push(
            {"type": "tap_sentence", "reply_id": "run-1", "sentence_id": 1}
        )
        await wait_until(
            lambda: tts.calls.count("First detail one.") == 1, label="older answer tapped"
        )
        tapped_calls = list(tts.calls)
        assert tapped_calls[-2:] == ["First detail one.", "First detail two."]
        assert session.active_answer_id == "run-1"
        assert session.continuation_point == first_point

        second_rest = (
            "Second gist two.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Second detail one."
        )
        second_raw = second_prefix + second_rest
        bridge.push(TextDelta(run_key="run-2", delta=second_rest, generation="gen-1"))
        await asyncio.sleep(0.05)

        # Live deltas keep updating run-2's stored answer, but must not speak,
        # reactivate run-2, or interrupt the tapped playback.
        assert tts.calls == tapped_calls
        assert session.active_answer_id == "run-1"
        assert session.continuation_point == first_point
        assert session.answer_text == second_raw
        assert [
            f["reason"] for f in transport.json_frames("stop_audio")
        ] == ["tap"]

        bridge.push(RunEnded(run_key="run-2", final_text=second_raw))
        await wait_until(
            lambda: any(
                f["run_key"] == "run-2" for f in transport.json_frames("assistant_final")
            ),
            label="second answer finalized",
        )
        await asyncio.sleep(0.05)
        assert session.active_answer_id == "run-1"
        assert session.continuation_point == first_point
        stored = session.answers["run-2"]
        assert stored.raw_text == second_raw
        assert [s.text for s in stored.sentences] == [
            "Second gist one.",
            "Second gist two.",
            "Second detail one.",
        ]
        assert [second_raw[s.raw_start : s.raw_end] for s in stored.sentences] == [
            "Second gist one.",
            "Second gist two.",
            "Second detail one.",
        ]
        assert session.answers["run-1"].raw_text == first_raw

        # The still-stored live answer remains tappable afterwards.
        transport.push(
            {"type": "tap_sentence", "reply_id": "run-2", "sentence_id": 2}
        )
        await wait_until(
            lambda: "Second detail one." in tts.calls, label="newer answer tapped"
        )
        assert session.active_answer_id == "run-2"
    finally:
        await close_session(session, transport, task)


async def test_go_on_during_new_run_generation_replaces_old_playback_when_new_answer_speaks(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "Another question.", "go on"],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        first_raw = (
            "First gist.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "First detail one. First detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=first_raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=first_raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="first gist spoken")
        await _drain_audio(session, transport)
        old_point = ContinuationPoint(
            offset=first_raw.index("First detail one."), section="detail"
        )
        assert session.continuation_point == old_point

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 2, label="second submission")
        bridge.push(RunStarted(run_key="run-2", resumed=False))
        bridge.push(GenerationStarted(run_key="run-2", generation="gen-1"))
        await asyncio.sleep(0.05)
        # Generation has started, but run-2 has not spoken yet: the old point
        # is preserved and remains resumable.
        assert session.continuation_point == old_point

        await speak(transport)
        await wait_until(
            lambda: len(bridge.recorded_turns) == 1, label="go on accepted"
        )
        await wait_until(
            lambda: "First detail one." in tts.calls, label="old detail resumed"
        )
        assert len(bridge.submissions) == 2
        assert bridge.aborts == []
        assert session.active_answer_id == "run-1"

        second_raw = (
            "Second gist.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Second detail one."
        )
        bridge.push(TextDelta(run_key="run-2", delta=second_raw, generation="gen-1"))
        await wait_until(
            lambda: "Second gist." in tts.calls, label="new answer speaking"
        )
        await wait_until(
            lambda: any(
                f.get("reason") == "answer" for f in transport.json_frames("stop_audio")
            ),
            label="old playback flushed for new answer",
        )
        stop = next(
            f
            for f in transport.json_frames("stop_audio")
            if f.get("reason") == "answer"
        )
        assert session.active_answer_id == "run-2"
        assert session.continuation_point == ContinuationPoint(
            offset=second_raw.index("Second detail one."), section="detail"
        )
        stop_index = transport.index_of(
            "stop_audio", where=lambda f: f.get("reason") == "answer"
        )
        starts_after_stop = [
            value
            for kind, value in transport.frames[stop_index + 1 :]
            if kind == "json" and value.get("type") == "audio_start"
        ]
        assert starts_after_stop
        assert all(f["generation"] >= stop["generation"] for f in starts_after_stop)
        assert session.answers["run-1"].raw_text == first_raw
    finally:
        await close_session(session, transport, task)


async def test_run_failure_after_gist_speaks_error_and_keeps_partial_detail_tappable(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=["Explain the fix."], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="voice submission")
        raw = (
            "Gist sentence.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Partial detail sentence. Unfinished detail"
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw, failed=True))
        await wait_until(
            lambda: bool(transport.json_frames("error"))
            and bool(transport.json_frames("assistant_final")),
            label="failed run reported",
        )
        await wait_until(
            lambda: any("something went wrong" in call for call in tts.calls),
            label="spoken run failure error",
        )
        await asyncio.sleep(0.05)

        assert tts.calls == [
            "Gist sentence.",
            "Sorry, something went wrong before I could finish.",
        ]
        assert not any("Partial detail" in call for call in tts.calls)
        assert not any("Unfinished detail" in call for call in tts.calls)
        detail_offset = raw.index("Partial detail sentence.")
        assert session.continuation_point == ContinuationPoint(
            offset=detail_offset, section="detail"
        )
        assert session.active_answer_id == "run-1"
        frame = transport.json_frames("reply_sentences")[-1]
        assert frame["complete"] is True
        detail_sentences = [
            s for s in frame["sentences"] if s["section"] == "detail"
        ]
        assert [s["id"] for s in detail_sentences] == [1, 2]
        assert raw[detail_sentences[0]["raw_start"] : detail_sentences[0]["raw_end"]] == (
            "Partial detail sentence."
        )

        # The partial detail already stored is tappable and replayable.
        transport.push(
            {"type": "tap_sentence", "reply_id": "run-1", "sentence_id": 1}
        )
        await wait_until(
            lambda: "Unfinished detail" in tts.calls, label="partial detail tapped"
        )
        assert tts.calls[-2:] == ["Partial detail sentence.", "Unfinished detail"]
    finally:
        await close_session(session, transport, task)


async def test_new_run_failure_before_speaking_preserves_previous_continuation_point(
    base_settings: Settings,
) -> None:
    bridge = ManualBridge()
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings,
        transcripts=["Explain the fix.", "Another question."],
        bridge=bridge,  # type: ignore[arg-type]
    )
    try:
        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 1, label="first submission")
        raw = (
            "Gist here.\n"
            f"{VOICE_DETAIL_MARKER}\n"
            "Detail one. Detail two."
        )
        bridge.push(RunStarted(run_key="run-1", resumed=False))
        bridge.push(GenerationStarted(run_key="run-1", generation="gen-1"))
        bridge.push(TextDelta(run_key="run-1", delta=raw, generation="gen-1"))
        bridge.push(RunEnded(run_key="run-1", final_text=raw))
        await wait_until(lambda: len(tts.calls) >= 1, label="first answer")
        await _drain_audio(session, transport)
        old_point = ContinuationPoint(offset=raw.index("Detail one."), section="detail")
        assert session.continuation_point == old_point

        await speak(transport)
        await wait_until(lambda: len(bridge.submissions) == 2, label="second submission")
        bridge.push(RunStarted(run_key="run-2", resumed=False))
        bridge.push(GenerationStarted(run_key="run-2", generation="gen-1"))
        bridge.push(RunEnded(run_key="run-2", final_text="", failed=True))
        await wait_until(
            lambda: bool(transport.json_frames("error")), label="failed run reported"
        )
        await asyncio.sleep(0.05)

        assert session.active_answer_id == "run-1"
        assert session.continuation_point == old_point
        assert session.answers["run-1"].raw_text == raw
    finally:
        await close_session(session, transport, task)


class SeededSnapshotBridge(ManualBridge):
    def __init__(self, messages: list[ChatMessage]) -> None:
        super().__init__()
        self.seed_messages = messages

    def subscribe(self, conversation_id: int) -> ManualSubscription:
        self.submission = ManualSubscription()
        self.submission.queue.put_nowait(
            AgentSnapshot(
                messages=list(self.seed_messages),
                active=False,
                phase="idle",
                partial_text="",
                run_key=None,
            )
        )
        return self.submission


async def test_reconnect_has_no_active_point_and_tapping_stored_answer_recovers(
    base_settings: Settings,
) -> None:
    raw = (
        "Stored gist.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Stored detail one. Stored detail two."
    )
    bridge = SeededSnapshotBridge(
        [
            ChatMessage(id="msg-1", role="assistant", text=raw, timestamp=1),
        ]
    )
    session, transport, task, bridge, stt, tts = await start_session(
        base_settings, transcripts=[], bridge=bridge  # type: ignore[arg-type]
    )
    try:
        await wait_until(
            lambda: bool(transport.json_frames("reply_sentences")),
            label="stored sentence map hydrated",
        )
        await asyncio.sleep(0.05)
        frame = transport.json_frames("reply_sentences")[-1]
        assert frame["reply_id"] == "msg-1"
        assert frame["complete"] is True
        assert [(s["id"], s["section"]) for s in frame["sentences"]] == [
            (0, "gist"),
            (1, "detail"),
            (2, "detail"),
        ]
        assert session.continuation_point is None
        assert session.active_answer_id is None
        assert not any(
            f["continuation_available"] for f in transport.json_frames("playback_state")
        )

        transport.push(
            {"type": "tap_sentence", "reply_id": "msg-1", "sentence_id": 1}
        )
        await wait_until(lambda: len(tts.calls) >= 2, label="stored answer resumed")
        await asyncio.sleep(0.05)
        assert tts.calls == ["Stored detail one.", "Stored detail two."]
        assert session.active_answer_id == "msg-1"
        assert session.continuation_point == ContinuationPoint(
            offset=raw.index("Stored detail one."), section="detail"
        )
        answer_starts = [
            f for f in transport.json_frames("audio_start") if f["kind"] == "answer"
        ]
        assert list(dict.fromkeys(f["sentence_id"] for f in answer_starts)) == [1, 2]
    finally:
        await close_session(session, transport, task)
