"""One live voice/text session: VAD capture, turn ownership, barge-in, TTS queue.

The pure :class:`TurnStateMachine` owns the barge-in decisions and is tested
without audio. :class:`VoiceSession` wires it to the WebSocket transport, the
Pi Durable bridge, VAD/STT/TTS engines, and the browser audio epochs.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from .audio_vad import (
    FRAME_BYTES,
    INPUT_SAMPLE_RATE,
    VadBackend,
    VadConfig,
    VadEvent,
    VadSegmenter,
)
from .config import Settings
from .pi_bridge import (
    AgentEvent,
    AgentSnapshot,
    AgentSubscription,
    BridgeStatus,
    ChatMessage,
    GenerationStarted,
    RunEnded,
    RunStarted,
    TextDelta,
)
from .protocol import MAX_MESSAGE_CHARS, PcmFramer, segment_pcm
from .stt import STTEngine
from .text_sanitizer import SpeechTextChunker, count_spoken_words
from .tts import TTSEngine

log = logging.getLogger(__name__)


GREETING_TEXT = "Hi, I'm your personal assistant. How can I help you?"
# Voice-originated turns are marked so the agent can switch to spoken-style
# replies (see workspace/soul.md "Voice turns"). Chat rendering hides this tag.
VOICE_TURN_PREFIX = "[voice] "


# ---------------------------------------------------------------------------
# Pure turn/barge-in state machine
# ---------------------------------------------------------------------------


class TurnStateMachine:
    """Tracks speech ownership and barge-in decisions for one session.

    Actions are plain strings so the state machine stays independent of I/O:

    * ``"stop_audio"``   -- flush browser audio, cancel queued/in-flight TTS.
    * ``"abort_remote"`` -- send Pi Durable's abort request at speech onset.
    """

    def __init__(self, mode: str = "interrupt") -> None:
        if mode not in {"interrupt", "steer"}:
            raise ValueError("mode must be 'interrupt' or 'steer'")
        self.mode = mode
        self.remote_active = False
        self.owned_run_key: str | None = None
        self.speakable_generation: str | None = None
        self._abort_sent = False
        self._steer_requested = False

    def set_remote(self, active: bool) -> None:
        self.remote_active = active
        if not active:
            self._abort_sent = False
            self._steer_requested = False

    def claim_owned_run(self, run_key: str) -> None:
        self.owned_run_key = run_key
        self.speakable_generation = None

    def release_owned_run(self) -> None:
        self.owned_run_key = None
        self.speakable_generation = None

    def arm_generation(self, generation: str, *, run_key: str | None = None) -> bool:
        """Mark a generation as speakable for the owned run."""
        if run_key is not None and run_key != self.owned_run_key:
            return False
        self.speakable_generation = generation
        return True

    def on_speech_onset(self, *, remote_active: bool, output_active: bool) -> list[str]:
        """Return the actions for a confirmed VAD onset.

        Repeated onsets during one barge-in do not send a second abort. In
        steer mode the transcript is submitted cooperatively later instead.
        """
        actions: list[str] = []
        if output_active:
            actions.append("stop_audio")
        if remote_active:
            if self.mode == "interrupt":
                if not self._abort_sent:
                    actions.append("abort_remote")
                    self._abort_sent = True
            else:
                self._steer_requested = True
        return actions

    def on_transcript_ready(self, *, remote_active: bool) -> Literal["normal", "steer"]:
        """Choose how a finalized voice transcript is submitted."""
        steer = self.mode == "steer" and self._steer_requested and remote_active
        self._abort_sent = False
        self._steer_requested = False
        return "steer" if steer else "normal"

    def on_remote_run_ended(self) -> None:
        self.remote_active = False
        self._abort_sent = False
        self._steer_requested = False

    def cue_due(
        self,
        *,
        now: float,
        last_text_activity: float,
        delay: float,
        owned: bool,
        remote_active: bool,
        output_active: bool,
        cue_spoken: bool,
    ) -> bool:
        """Whether the one-per-turn slow-tool status cue should be voiced."""
        return (
            not cue_spoken
            and owned
            and remote_active
            and not output_active
            and (now - last_text_activity) >= delay
        )


# ---------------------------------------------------------------------------
# Runtime data
# ---------------------------------------------------------------------------


class SessionTransport(Protocol):
    async def receive(self) -> dict[str, Any] | bytes | None: ...

    async def send_json(self, frame: dict[str, Any]) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...


@dataclass
class _PendingVoice:
    token: int
    text: str
    request_id: str


@dataclass
class _SteerClaim:
    token: int
    target_run_key: str | None


@dataclass
class _TTSJob:
    id: int
    text: str
    kind: Literal["answer", "cue", "greeting", "offer"]
    generation: int


@dataclass
class _SessionCounters:
    utterance: int = 0
    turn: int = 0
    job: int = 0
    segment: int = 0


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------


class VoiceSession:
    def __init__(
        self,
        *,
        transport: SessionTransport,
        conversation_id: int,
        settings: Settings,
        bridge: Any,
        stt: STTEngine,
        tts: TTSEngine,
        vad_factory: Any,
        greet: bool = False,
    ) -> None:
        self.transport = transport
        self.conversation_id = conversation_id
        self.settings = settings
        self.bridge = bridge
        self.stt = stt
        self.tts = tts
        self.vad_factory = vad_factory
        self.greet = greet
        self.machine = TurnStateMachine(settings.barge_in_mode)

        self.subscription: AgentSubscription | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._agent_task: asyncio.Task[None] | None = None
        self._tts_task: asyncio.Task[None] | None = None
        self._cue_task: asyncio.Task[None] | None = None
        self._abort_task: asyncio.Task[None] | None = None
        self._transcribe_task: asyncio.Task[None] | None = None
        self._text_tasks: set[asyncio.Task[None]] = set()

        self.ready = asyncio.Event()
        self.closed = False
        self._send_lock = asyncio.Lock()
        self._submit_lock = asyncio.Lock()
        self._counters = _SessionCounters()

        # Agent-side state (synced display, never replayed as speech).
        self.messages: list[ChatMessage] = []
        self.remote_active = False
        self.remote_run_key: str | None = None
        self.remote_phase: Literal["idle", "thinking", "working"] = "idle"
        self.remote_partial = ""
        self._last_transcript_signature: tuple[Any, ...] | None = None
        self._last_state = ""

        # Speech ownership. A run only speaks when this connection's voice
        # submission claimed it and a generation was armed after that claim.
        self.owned_run_key: str | None = None
        self.speakable_generation: str | None = None
        # The run key of a just-ended owned run, so an immediate tool-round
        # continuation run (a new Pi task for the same input) keeps speaking.
        self.continuation_run_key: str | None = None
        self.current_generation_key: str | None = None
        self.current_generation_run: str | None = None
        self.pending_voice: _PendingVoice | None = None
        self.steer_claim: _SteerClaim | None = None
        self.chunker = SpeechTextChunker(max_chunk_chars=settings.max_chunk_chars)

        # Audio output epochs and pipeline bookkeeping.
        self.generation = 0
        self.output_active = False
        self.greeting_active = False
        self.tts_pending = 0
        self.browser_drained_generation: int | None = None
        self.tts_queue: deque[_TTSJob] = deque()
        self.tts_event = asyncio.Event()
        self.inflight_job: _TTSJob | None = None
        self.cue_spoken_turn = -1
        self.last_text_activity = 0.0

        # Spoken-answer word budget for the current owned voice turn: a defensive
        # backstop when the agent ignores the short-spoken-reply prompt contract.
        self.spoken_answer_words = 0
        self.speech_budget_capped = False

        # Capture state.
        self.listen_mode: Literal["ptt", "hands-free"] | None = None
        self.ptt_done = False
        self.capture_phase: Literal["idle", "listening", "transcribing"] = "idle"
        self.vad: VadBackend | None = None
        self.segmenter: VadSegmenter | None = None
        self.framer = PcmFramer()

    # -- lifecycle ---------------------------------------------------------

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.last_text_activity = self._loop.time()
        await self._send_json(
            {
                "type": "session",
                "conversation_id": self.conversation_id,
                "agent": getattr(self.bridge, "name", "agent"),
                "mock_agent": self.settings.mock_agent,
                "barge_in_mode": self.settings.barge_in_mode,
                "sample_rates": {"input": INPUT_SAMPLE_RATE, "output": self.tts.sample_rate},
                "slow_cue_seconds": self.settings.slow_cue_seconds if self.settings.slow_cue_enabled else None,
            }
        )
        self.subscription = self.bridge.subscribe(self.conversation_id)
        self._agent_task = asyncio.create_task(self._agent_loop(), name="voice-agent-events")
        self._tts_task = asyncio.create_task(self._tts_loop(), name="voice-tts")
        self._cue_task = asyncio.create_task(self._cue_loop(), name="voice-cue")
        try:
            await asyncio.wait_for(self.ready.wait(), timeout=max(10.0, self.settings.pi_durable_timeout))
        except asyncio.TimeoutError:
            await self._send_error("Could not reach the agent to load this conversation.", recoverable=False)
            await self.close()
            return
        if self.greet and not self.closed:
            # Landing -> Voice entry greeting. Real TTS through the normal
            # audio epoch pipeline; never submitted to Pi Durable and never
            # written to memory/conversation. Speech during the greeting is
            # captured as a normal turn without cutting the introduction off.
            self.greet = False
            self.greeting_active = True
            await self._send_json({"type": "greeting", "text": GREETING_TEXT})
            self._enqueue_tts(GREETING_TEXT, "greeting")
            await self._emit_state()
        try:
            while not self.closed:
                item = await self.transport.receive()
                if item is None:
                    break
                if isinstance(item, (bytes, bytearray)):
                    await self._on_audio(bytes(item))
                elif isinstance(item, dict):
                    await self._on_control(item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # transport closed / malformed frame
            log.debug("Session %s receive loop ended: %s", self.conversation_id, exc)
        finally:
            await self.close()

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.greeting_active = False
        self.tts_event.set()
        tasks = [self._agent_task, self._tts_task, self._cue_task, self._abort_task, self._transcribe_task, *self._text_tasks]
        for task in tasks:
            if task is not None and not task.done():
                task.cancel()
        if self.subscription is not None:
            try:
                await self.subscription.aclose()
            except Exception:
                pass
        current = asyncio.current_task()
        pending = [t for t in tasks if t is not None and t is not asyncio.current_task()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self.tts_queue.clear()

    # -- outbound frames ---------------------------------------------------

    async def _send_json(self, frame: dict[str, Any]) -> None:
        async with self._send_lock:
            if self.closed:
                return
            try:
                await self.transport.send_json(frame)
            except Exception as exc:
                log.debug("send_json failed: %s", exc)
                self.closed = True

    async def _send_bytes(self, data: bytes) -> None:
        async with self._send_lock:
            if self.closed:
                return
            try:
                await self.transport.send_bytes(data)
            except Exception as exc:
                log.debug("send_bytes failed: %s", exc)
                self.closed = True

    async def _send_error(self, message: str, *, recoverable: bool = True) -> None:
        await self._send_json({"type": "error", "message": message, "recoverable": recoverable})

    async def _emit_state(self) -> None:
        state = self._compute_state()
        if state == self._last_state:
            return
        self._last_state = state
        await self._send_json(
            {
                "type": "state",
                "state": state,
                "active": self.remote_active,
                "speaking": self.output_active,
            }
        )

    def _compute_state(self) -> str:
        if self.capture_phase in {"listening", "transcribing"}:
            return self.capture_phase
        if self.output_active:
            return "speaking"
        if self.remote_active:
            return "working" if self.remote_phase == "working" else "thinking"
        if self.pending_voice is not None or self.steer_claim is not None:
            return "thinking"
        return "idle"

    async def _send_transcript(self, *, active: bool, phase: str, partial: str, force: bool = False) -> None:
        signature = (
            tuple((m.id, m.role, m.text) for m in self.messages),
            bool(active),
            phase,
            partial,
        )
        if not force and signature == self._last_transcript_signature:
            return
        self._last_transcript_signature = signature
        await self._send_json(
            {
                "type": "transcript",
                "messages": [m.as_dict() for m in self.messages],
                "active": bool(active),
                "phase": phase,
                "partial_text": partial,
            }
        )

    # -- agent event consumer ---------------------------------------------

    async def _agent_loop(self) -> None:
        assert self.subscription is not None
        try:
            async for event in self.subscription:
                if self.closed:
                    break
                await self._on_agent_event(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("Agent event consumer failed: %s", exc)
            if not self.closed:
                await self._send_error("Lost connection to the agent stream.", recoverable=True)

    async def _on_agent_event(self, event: AgentEvent) -> None:
        if isinstance(event, AgentSnapshot):
            await self._on_snapshot(event)
        elif isinstance(event, RunStarted):
            await self._on_run_started(event)
        elif isinstance(event, GenerationStarted):
            await self._on_generation_started(event)
        elif isinstance(event, TextDelta):
            await self._on_text_delta(event)
        elif isinstance(event, RunEnded):
            await self._on_run_ended(event)
        elif isinstance(event, BridgeStatus):
            await self._on_bridge_status(event)

    async def _on_snapshot(self, event: AgentSnapshot) -> None:
        self.messages = list(event.messages)
        self.remote_phase = event.phase
        if event.run_key is not None:
            self.remote_run_key = event.run_key
        now = self._now()
        first = not self.ready.is_set()

        if first:
            self.remote_active = event.active
            self.machine.set_remote(event.active)
            if event.active:
                self.last_text_activity = now
            self._last_transcript_signature = (
                tuple((m.id, m.role, m.text) for m in self.messages),
                bool(event.active),
                event.phase,
                event.partial_text,
            )
            self.remote_partial = event.partial_text
            await self._send_json(
                {
                    "type": "sync",
                    "conversation_id": self.conversation_id,
                    "messages": [m.as_dict() for m in self.messages],
                    "active": bool(event.active),
                    "phase": event.phase,
                    "partial_text": event.partial_text,
                    "speaking": self.output_active,
                }
            )
            self.ready.set()
            await self._emit_state()
            return

        if event.active:
            self.remote_active = True
            self.machine.set_remote(True)
            # Send committed transcript changes or a baseline partial that the
            # delta stream did not produce (attach/reconnect).
            previous_partial = self.remote_partial
            self.remote_partial = event.partial_text
            await self._send_transcript(
                active=True,
                phase=event.phase,
                partial=event.partial_text,
                force=event.partial_text != previous_partial,
            )
        else:
            self.remote_partial = ""
            await self._send_transcript(active=False, phase="idle", partial="", force=True)
        await self._emit_state()

    async def _on_run_started(self, event: RunStarted) -> None:
        self.remote_active = True
        self.remote_phase = "thinking"
        self.remote_run_key = event.run_key
        self.remote_partial = ""
        self.machine.set_remote(True)
        if event.resumed:
            # Attach/reconnect: never claim or replay an existing run.
            if self.owned_run_key is not None and self.owned_run_key != event.run_key:
                self._detach_speech_ownership()
            self.continuation_run_key = None
            await self._emit_state()
            return

        if self.pending_voice is not None and self.owned_run_key is None:
            pending = self.pending_voice
            self.pending_voice = None
            self.steer_claim = None
            self._claim_owned_run(event.run_key, pending.token)
        elif (
            event.continuation
            and self.owned_run_key is None
            and self.continuation_run_key is not None
        ):
            self.pending_voice = None
            self.steer_claim = None
            self._claim_owned_run(event.run_key, self._counters.utterance)
        else:
            self.continuation_run_key = None
        await self._emit_state()

    def _claim_owned_run(self, run_key: str, token: int) -> None:
        self.owned_run_key = run_key
        self.continuation_run_key = None
        self.greeting_active = False
        self.speakable_generation = None
        self.machine.claim_owned_run(run_key)
        self.chunker = SpeechTextChunker(max_chunk_chars=self.settings.max_chunk_chars)
        self.spoken_answer_words = 0
        self.speech_budget_capped = False
        self._counters.turn += 1
        self.last_text_activity = self._now()
        self.steer_claim = None

    async def _on_generation_started(self, event: GenerationStarted) -> None:
        self.current_generation_key = event.generation
        self.current_generation_run = event.run_key

        if event.run_key == self.owned_run_key:
            if self.speakable_generation is None:
                self.speakable_generation = event.generation
                self.machine.arm_generation(event.generation)
                self.last_text_activity = self._now()
            elif self.speakable_generation != event.generation:
                # A new model round within the same owned run (e.g. after a
                # tool). Speak any unfinished previous fragment first.
                await self._flush_chunker_to_tts()
                self.speakable_generation = event.generation
                self.machine.arm_generation(event.generation)
                self.last_text_activity = self._now()
            return

        if self.steer_claim is not None:
            # Cooperative steer was admitted; this is the first new generation
            # after admission. It answers the new voice turn.
            self.pending_voice = None
            self._claim_owned_run(event.run_key, self.steer_claim.token)
            self.speakable_generation = event.generation
            self.machine.arm_generation(event.generation)

    async def _on_text_delta(self, event: TextDelta) -> None:
        # UI live bubble always receives text, even for unowned/resumed runs.
        self.remote_partial = (self.remote_partial or "") + event.delta
        self.remote_active = True
        await self._send_json(
            {"type": "assistant_delta", "delta": event.delta, "run_key": event.run_key}
        )

        if (
            event.run_key != self.owned_run_key
            or self.speakable_generation is None
            or event.generation != self.speakable_generation
        ):
            return

        self.last_text_activity = self._now()
        chunks = self.chunker.feed(event.delta)
        if chunks:
            self._drop_pending_cues()
            self._speak_answer_chunks(chunks)
            await self._emit_state()

    async def _flush_chunker_to_tts(self) -> None:
        chunks = self.chunker.flush()
        self.chunker = SpeechTextChunker(max_chunk_chars=self.settings.max_chunk_chars)
        if chunks:
            self._speak_answer_chunks(chunks)
            await self._emit_state()

    def _speak_answer_chunks(self, chunks: list[str]) -> None:
        """Queue answer chunks under the per-turn spoken-word ceiling.

        Once the ceiling is crossed, remaining prose stays silent (it is still in
        the shared transcript) and one short offer question is queued instead, so
        the user can ask the agent to go on.
        """
        budget = self.settings.max_spoken_words
        for chunk in chunks:
            if budget > 0:
                if self.speech_budget_capped:
                    continue
                words = count_spoken_words(chunk)
                if words and self.spoken_answer_words > 0 and self.spoken_answer_words + words > budget:
                    self.speech_budget_capped = True
                    offer = self.settings.speech_budget_offer_text.strip()
                    if offer:
                        self._enqueue_tts(offer, "offer")
                    continue
                self.spoken_answer_words += words
            self._enqueue_tts(chunk, "answer")

    async def _on_run_ended(self, event: RunEnded) -> None:
        if event.run_key == self.owned_run_key:
            await self._flush_chunker_to_tts()
            self._detach_speech_ownership()
            # A tool round may start a fresh Pi Durable task for the same input.
            self.continuation_run_key = event.run_key
        if event.run_key == self.remote_run_key:
            self.remote_active = False
            self.remote_run_key = None
            self.remote_phase = "idle"
            self.remote_partial = ""
            self.machine.on_remote_run_ended()
        if self.steer_claim is not None and self.owned_run_key is None and event.run_key == self.steer_claim.target_run_key:
            # The target ended without a new generation. A fresh run may still
            # arrive for the steer input (and be claimed via pending_voice).
            self.steer_claim = None
        await self._send_json(
            {"type": "assistant_final", "run_key": event.run_key, "text": event.final_text}
        )
        if event.failed:
            await self._send_error("The agent run failed before producing an answer.", recoverable=True)
        await self._emit_state()

    async def _on_bridge_status(self, event: BridgeStatus) -> None:
        await self._send_json({"type": "bridge", "status": event.status, "detail": event.detail})
        if event.status == "connected":
            self._last_transcript_signature = None
        await self._emit_state()

    # -- browser control frames -------------------------------------------

    async def _on_control(self, frame: dict[str, Any]) -> None:
        kind = frame.get("type")
        if kind == "ping":
            await self._send_json({"type": "pong"})
        elif kind == "listen_start":
            mode = frame.get("mode", "ptt")
            await self._start_listening("hands-free" if mode == "hands-free" else "ptt")
        elif kind == "listen_stop":
            await self._stop_listening()
        elif kind == "text":
            text = str(frame.get("text") or "").strip()
            if not text:
                return
            if len(text) > MAX_MESSAGE_CHARS:
                await self._send_error("Text message is too long.", recoverable=True)
                return
            await self._send_json(
                {"type": "user_transcript", "modality": "text", "text": text}
            )
            task = asyncio.create_task(self._handle_text(text), name="voice-text-submit")
            self._text_tasks.add(task)
            task.add_done_callback(self._text_tasks.discard)
        elif kind == "say":
            text = str(frame.get("text") or "").strip()
            if not text:
                return
            if len(text) > MAX_MESSAGE_CHARS:
                await self._send_error("Text message is too long.", recoverable=True)
                return
            task = asyncio.create_task(self._handle_say(text), name="voice-say-submit")
            self._text_tasks.add(task)
            task.add_done_callback(self._text_tasks.discard)
        elif kind == "playback_drained":
            generation = frame.get("generation")
            if isinstance(generation, int):
                await self._on_playback_drained(generation)

    # -- capture and VAD ---------------------------------------------------

    async def _start_listening(self, mode: Literal["ptt", "hands-free"]) -> None:
        self.listen_mode = None
        try:
            vad = self.vad_factory() if callable(self.vad_factory) else self.vad_factory
            if vad is None:
                vad = self._make_vad()
            vad.reset()
        except Exception as exc:
            log.exception("Could not initialise VAD: %s", exc)
            self.capture_phase = "idle"
            await self._send_error(
                f"Speech detection could not start (check VAD model/cache): {exc}", recoverable=True
            )
            await self._emit_state()
            return
        self.vad = vad
        self.listen_mode = mode
        self.ptt_done = False
        self.framer.clear()
        # Push-to-talk submits on release; a mid-sentence pause must not end the turn.
        self.segmenter = VadSegmenter(
            VadConfig.from_settings(self.settings), end_on_silence=(mode != "ptt")
        )
        # A fresh press is a fresh capture. A confirmed speech onset from the
        # new utterance increments the serial and discards any older STT result.
        self.capture_phase = "listening"
        await self._emit_state()

    def _make_vad(self) -> VadBackend:
        # Default used only when no factory was injected (production constructs
        # the factory once at startup so model download happens there).
        from .audio_vad import create_vad_backend

        return create_vad_backend(self.settings)

    async def _stop_listening(self) -> None:
        if self.listen_mode is None:
            return
        events: list[VadEvent] = []
        if self.segmenter is not None and not self.ptt_done:
            events = self.segmenter.force_end()
        for event in events:
            await self._handle_vad_event(event)
        self.listen_mode = None
        self.ptt_done = False
        self.framer.clear()
        self.segmenter = None
        if self.vad is not None:
            self.vad.reset()
        if self.capture_phase == "listening":
            self.capture_phase = "idle"
        await self._emit_state()

    async def _on_audio(self, data: bytes) -> None:
        if self.listen_mode is None or self.segmenter is None or self.vad is None:
            return
        try:
            frames = self.framer.feed(data)
        except ValueError as exc:
            log.warning("Rejected audio frame for session %s: %s", self.conversation_id, exc)
            self.framer.clear()
            await self._send_error("Audio frame is too large.", recoverable=True)
            return
        for frame in frames:
            if self.listen_mode is None:
                break
            if self.ptt_done:
                continue
            probability = self.vad.probability(frame)
            events = self.segmenter.process(probability, frame)
            for event in events:
                await self._handle_vad_event(event)

    async def _handle_vad_event(self, event: VadEvent) -> None:
        if event.kind == "speech_start":
            await self._on_speech_start()
        elif event.kind == "speech_end":
            await self._on_speech_end(event.audio or b"")

    async def _on_speech_start(self) -> None:
        self.capture_phase = "listening"
        self._counters.utterance += 1
        await self._send_json({"type": "vad", "event": "speech_start"})

        remote = self.remote_active
        output = self.output_active
        if (
            self.greeting_active
            and not remote
            and self.owned_run_key is None
            and self.pending_voice is None
            and self.steer_claim is None
        ):
            # Let the entry greeting finish. This utterance is still captured
            # and submitted as a normal user turn; only the greeting is not
            # flushed before it has had a chance to play.
            await self._emit_state()
            return
        if not remote and not output:
            await self._emit_state()
            return

        actions = self.machine.on_speech_onset(remote_active=remote, output_active=output)
        # From this moment the old run may not speak through this connection.
        self.pending_voice = None
        self.steer_claim = None
        if "stop_audio" in actions and self.output_active:
            await self._flush_output("barge_in")
        else:
            self._detach_speech_ownership()
        if "abort_remote" in actions:
            self._start_abort()
        await self._emit_state()

    async def _on_speech_end(self, audio: bytes) -> None:
        if self.listen_mode == "ptt":
            self.ptt_done = True
        await self._send_json({"type": "vad", "event": "speech_end"})
        if self.vad is not None:
            self.vad.reset()
        self.capture_phase = "transcribing"
        serial = self._counters.utterance
        if self._transcribe_task is not None and not self._transcribe_task.done():
            self._transcribe_task.cancel()
        self._transcribe_task = asyncio.create_task(
            self._transcribe_and_submit(audio, serial), name="voice-transcribe"
        )
        await self._emit_state()

    async def _transcribe_and_submit(self, audio: bytes, serial: int) -> None:
        try:
            transcript = await self.stt.transcribe(audio, INPUT_SAMPLE_RATE)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("STT failed: %s", exc)
            if serial == self._counters.utterance:
                self.capture_phase = "idle"
                await self._send_error("Speech recognition failed. Please try again.", recoverable=True)
                await self._emit_state()
            return

        if serial != self._counters.utterance or self.closed:
            return
        text = " ".join(str(transcript).split())
        self.capture_phase = "idle"
        if not text:
            await self._send_error("I didn't catch any words. Please try again.", recoverable=True)
            await self._emit_state()
            return

        await self._send_json({"type": "user_transcript", "modality": "voice", "text": text})
        await self._emit_state()
        async with self._submit_lock:
            if serial != self._counters.utterance or self.closed:
                return
            await self._submit_voice(text, serial)

    def _start_abort(self) -> None:
        if self._abort_task is not None and not self._abort_task.done():
            return
        self._abort_task = asyncio.create_task(self._do_abort(), name="voice-abort")

    async def _do_abort(self) -> None:
        try:
            await self.bridge.abort(self.conversation_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.info("Abort request was not applied (run may already be idle): %s", exc)

    async def _submit_voice(self, text: str, serial: int) -> None:
        # In interrupt mode, wait for Pi Durable's abort to make the run idle
        # before submitting the new transcript as a fresh turn.
        if self._abort_task is not None:
            try:
                await asyncio.shield(self._abort_task)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            self._abort_task = None
        if serial != self._counters.utterance or self.closed:
            return

        mode = self.machine.on_transcript_ready(remote_active=self.remote_active)
        request_id = f"voice-{uuid.uuid4().hex}"
        pending = _PendingVoice(token=serial, text=text, request_id=request_id)
        self.pending_voice = pending
        marked = f"{VOICE_TURN_PREFIX}{text}"
        try:
            if mode == "steer":
                target_run_key = self.remote_run_key
                await self.bridge.submit(
                    self.conversation_id, marked, when_busy="steer", request_id=request_id
                )
                if serial != self._counters.utterance or self.closed:
                    return
                if self.owned_run_key is None and self.pending_voice is not None:
                    # If Pi keeps the same run for a steered turn, no new
                    # RunStarted will arrive. The first new generation after
                    # admission will arm and claim it.
                    self.steer_claim = _SteerClaim(token=serial, target_run_key=target_run_key)
            else:
                await self.bridge.submit(
                    self.conversation_id, marked, when_busy=None, request_id=request_id
                )
        except asyncio.CancelledError:
            self.pending_voice = None
            raise
        except Exception as exc:
            if self.pending_voice is pending:
                self.pending_voice = None
            self.steer_claim = None
            log.warning("Voice submit failed: %s", exc)
            await self._send_error(f"Could not send your message to the agent: {exc}", recoverable=True)
        await self._emit_state()

    # -- text submission ---------------------------------------------------

    async def _handle_say(self, text: str) -> None:
        """Submit a typed voice prompt (starter chip) as a spoken-style turn.

        It is marked like a voice transcript and speaks its reply through the
        normal owned-run pipeline; any current audio is flushed first and a busy
        run is interrupted in the default mode.
        """
        await self._send_json({"type": "user_transcript", "modality": "voice", "text": text})
        if self.output_active:
            await self._flush_output("say")
        if self.remote_active and self.machine.mode == "interrupt":
            self._start_abort()
        async with self._submit_lock:
            if self.closed:
                return
            await self._submit_voice(text, self._counters.utterance)
        await self._emit_state()

    async def _handle_text(self, text: str) -> None:
        # Typing stops local speech immediately but never aborts the agent run.
        self.pending_voice = None
        self.steer_claim = None
        if self.output_active:
            await self._flush_output("text")
        else:
            self._detach_speech_ownership()
        await self._emit_state()

        async with self._submit_lock:
            if self.closed:
                return
            when_busy = "followUp" if self.remote_active else None
            try:
                await self.bridge.submit(
                    self.conversation_id,
                    text,
                    when_busy=when_busy,
                    request_id=f"text-{uuid.uuid4().hex}",
                )
            except Exception as exc:
                log.warning("Text submit failed: %s", exc)
                await self._send_error(f"Could not send your message to the agent: {exc}", recoverable=True)
        await self._emit_state()

    # -- output pipeline ---------------------------------------------------

    def _now(self) -> float:
        return asyncio.get_running_loop().time()

    def _detach_speech_ownership(self) -> None:
        self.owned_run_key = None
        self.speakable_generation = None
        self.continuation_run_key = None
        self.steer_claim = None
        self.machine.release_owned_run()
        self.chunker = SpeechTextChunker(max_chunk_chars=self.settings.max_chunk_chars)

    async def _flush_output(self, reason: str) -> None:
        """Invalidate all queued/in-flight speech and tell the browser to flush."""
        self.generation += 1
        new_generation = self.generation
        was_active = self.output_active
        self.output_active = False
        self.greeting_active = False
        self.tts_pending = 0
        self.tts_queue.clear()
        self.tts_event.clear()
        self.browser_drained_generation = None
        self.inflight_job = None
        self._detach_speech_ownership()
        await self._send_json({"type": "stop_audio", "generation": new_generation, "reason": reason})
        if was_active:
            await self._emit_state()

    def _enqueue_tts(self, text: str, kind: Literal["answer", "cue", "greeting", "offer"]) -> None:
        text = text.strip()
        if not text:
            return
        self._counters.job += 1
        job = _TTSJob(id=self._counters.job, text=text, kind=kind, generation=self.generation)
        self.tts_queue.append(job)
        self.tts_pending += 1
        self.browser_drained_generation = None
        self.output_active = True
        self.tts_event.set()

    def _drop_pending_cues(self) -> None:
        if not self.tts_queue:
            return
        kept: deque[_TTSJob] = deque()
        removed = 0
        for job in self.tts_queue:
            if job.kind == "cue" and job.generation == self.generation:
                removed += 1
            else:
                kept.append(job)
        if removed:
            self.tts_queue = kept
            self.tts_pending = max(0, self.tts_pending - removed)

    async def _tts_loop(self) -> None:
        try:
            while not self.closed:
                if not self.tts_queue:
                    self.tts_event.clear()
                    await self.tts_event.wait()
                    continue
                job = self.tts_queue.popleft()
                if job.generation != self.generation:
                    continue
                self.inflight_job = job
                pcm = b""
                error: Exception | None = None
                try:
                    pcm = await self.tts.synthesize(job.text)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    error = exc
                self.inflight_job = None
                if job.generation != self.generation:
                    continue
                if error is not None:
                    log.exception("TTS failed for %s chunk: %s", job.kind, error)
                    await self._send_error("Speech synthesis failed for part of the reply.", recoverable=True)
                sent_any = False
                if pcm:
                    for segment in segment_pcm(pcm, self.tts.sample_rate):
                        if job.generation != self.generation:
                            break
                        if await self._send_audio_segment(job.generation, job.kind, segment):
                            sent_any = True
                if job.generation != self.generation:
                    continue
                if not sent_any:
                    # Nothing reached the browser for this job (empty/error), so
                    # no playback_drained report will arrive for it.
                    self.browser_drained_generation = job.generation
                self.tts_pending = max(0, self.tts_pending - 1)
                await self._maybe_finish_output(job.generation)
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive loop guard
            log.exception("TTS worker stopped unexpectedly")

    async def _send_audio_segment(self, generation: int, kind: str, pcm: bytes) -> bool:
        """Send one PCM segment atomically with respect to stop_audio.

        The send lock is shared with _send_json. If a barge-in increments the
        generation before we acquire the lock, the segment is dropped. If it
        happens while a segment is in flight, stop_audio is serialized after
        that segment and the browser flushes it. No old audio can follow stop.
        """
        async with self._send_lock:
            if self.closed or generation != self.generation:
                return False
            self._counters.segment += 1
            segment_id = self._counters.segment
            try:
                await self.transport.send_json(
                    {
                        "type": "audio_start",
                        "generation": generation,
                        "segment_id": segment_id,
                        "kind": kind,
                        "sample_rate": self.tts.sample_rate,
                    }
                )
                # ~100 ms per segment already; send in <=20 ms transport chunks.
                chunk_size = max(640, int(self.tts.sample_rate * 0.02) * 2)
                for offset in range(0, len(pcm), chunk_size):
                    if self.closed or generation != self.generation:
                        return False
                    await self.transport.send_bytes(pcm[offset : offset + chunk_size])
                if self.closed or generation != self.generation:
                    return False
                await self.transport.send_json(
                    {
                        "type": "audio_end",
                        "generation": generation,
                        "segment_id": segment_id,
                        "final": True,
                    }
                )
            except Exception as exc:
                log.debug("Audio send failed: %s", exc)
                self.closed = True
                return False
            self.browser_drained_generation = None
            self.output_active = True
            return True

    async def _on_playback_drained(self, generation: int) -> None:
        if generation != self.generation:
            return
        self.browser_drained_generation = generation
        await self._maybe_finish_output(generation)

    async def _maybe_finish_output(self, generation: int) -> None:
        if generation != self.generation or self.closed:
            return
        if self.tts_pending == 0 and self.browser_drained_generation == generation:
            if self.output_active:
                self.output_active = False
                self.greeting_active = False
                await self._emit_state()

    # -- slow-tool cue -----------------------------------------------------

    async def _cue_loop(self) -> None:
        try:
            while not self.closed:
                await asyncio.sleep(0.1)
                if not self.settings.slow_cue_enabled or not self.settings.slow_cue_text.strip():
                    continue
                if not self.remote_active or self.owned_run_key is None:
                    continue
                if self.owned_run_key != self.remote_run_key:
                    continue
                if self.machine.cue_due(
                    now=self._now(),
                    last_text_activity=self.last_text_activity,
                    delay=self.settings.slow_cue_seconds,
                    owned=True,
                    remote_active=self.remote_active,
                    output_active=self.output_active,
                    cue_spoken=self.cue_spoken_turn == self._counters.turn,
                ):
                    self.cue_spoken_turn = self._counters.turn
                    self._enqueue_tts(self.settings.slow_cue_text, "cue")
                    await self._send_json({"type": "cue", "text": self.settings.slow_cue_text})
                    await self._emit_state()
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive loop guard
            log.exception("Cue loop stopped unexpectedly")
