"""One live voice/text session: VAD capture, TTS queue, and ownership adapter.

:class:`SpeechOwnershipController` owns all speech-ownership state and
decisions behind events-in/actions-out. :class:`VoiceSession` translates
transport/bridge/TTS happenings into controller events and executes the
returned actions as I/O against the WebSocket transport, the Pi Durable
bridge, VAD/STT/TTS engines, and the browser audio epochs.
"""

from __future__ import annotations

import asyncio
import logging
import time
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
from . import speech_ownership as ownership
from .protocol import MAX_MESSAGE_CHARS, PcmFramer, segment_pcm
from .spoken_reply import (
    ContinuationPoint,
    SpokenReplyStream,
    SpokenSentence,
    WrittenAnswerPlayback,
    is_continuation_phrase,
    is_stop_phrase,
    segment_written_answer,
)
from .stt import STTEngine
from .text_sanitizer import count_spoken_words
from .tts import TTSEngine

log = logging.getLogger(__name__)


GREETING_TEXT = "Hi, I'm your personal assistant. How can I help you?"
RUN_FAILED_SPEECH = "Sorry, something went wrong before I could finish."
# Voice-originated turns are marked so the agent can switch to spoken-style
# replies (see workspace/soul.md "Voice turns"). Chat rendering hides this tag.
VOICE_TURN_PREFIX = "[voice] "


# ---------------------------------------------------------------------------
# Runtime data
# ---------------------------------------------------------------------------


class SessionTransport(Protocol):
    async def receive(self) -> dict[str, Any] | bytes | None: ...

    async def send_json(self, frame: dict[str, Any]) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...


@dataclass
class _TTSJob:
    id: int
    text: str
    kind: Literal["answer", "cue", "greeting", "offer", "error"]
    generation: int
    sentence_id: int | None = None


@dataclass
class _SessionCounters:
    utterance: int = 0
    job: int = 0
    segment: int = 0


@dataclass
class _AnswerRecord:
    reply_id: str
    raw_text: str
    sentences: list[SpokenSentence]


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
        self.controller = ownership.SpeechOwnershipController(settings.barge_in_mode)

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

        # Agent-side display state (synced, never replayed as speech).
        self.messages: list[ChatMessage] = []
        self.remote_phase: Literal["idle", "thinking", "working"] = "idle"
        self.remote_partial = ""
        self._last_transcript_signature: tuple[Any, ...] | None = None
        self._last_state = ""
        self.spoken_reply = SpokenReplyStream(max_chunk_chars=settings.max_chunk_chars)
        self.continuation_point: ContinuationPoint | None = None
        # Raw Written answer for the current/latest spoken reply; survives
        # chunker resets so a continuation can replay stored sentences.
        self.answer_text = ""
        self.resume_playback: WrittenAnswerPlayback | None = None
        self.continuation_playback_active = False
        self._deferred_onset = False
        # Authoritative Written answer sentence map for the current reply and
        # the sentence currently sounding (driven by browser playback progress).
        self.reply_id: str | None = None
        self.reply_sentences: list[SpokenSentence] = []
        self._stream_sentence_count = 0
        self._next_sentence_id = 0
        self.active_sentence_id: int | None = None
        self.last_completed_sentence_id: int | None = None
        # Every Written answer in this session (live and stored) keyed by reply
        # id, so tapping an older answer can reactivate it. Only the active
        # answer is voice-resumable and owns the Continuation point.
        self.answers: dict[str, _AnswerRecord] = {}
        self.active_answer_id: str | None = None
        self.playback_paused = False
        self._stretch_start_sentence_id: int | None = None
        self._stretch_complete_enqueued = False
        # True after the user taps an older answer while a newer live run is
        # still streaming: the live answer keeps being stored, not spoken.
        self._live_answer_muted = False
        # Default idle playback state is implicit on connect/sync; only changes
        # are sent as playback_state frames.
        self._last_playback_state: tuple[Any, ...] | None = (None, False, False)
        self._registered_message_ids: set[str] = set()

        # Audio output epochs and pipeline bookkeeping.
        self.generation = 0
        self.output_active = False
        self.tts_pending = 0
        self.browser_drained_generation: int | None = None
        self.tts_queue: deque[_TTSJob] = deque()
        self.tts_event = asyncio.Event()
        self.inflight_job: _TTSJob | None = None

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
        self.controller.handle(ownership.SessionStarted(), now=self._now())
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
            actions = self.controller.handle(ownership.GreetingRequested(), now=self._now())
            if "speak_greeting" in actions:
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
        self.controller.handle(ownership.SessionClosed(), now=self._now())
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
                "active": self.controller.remote_active,
                "speaking": self.output_active,
            }
        )

    def _compute_state(self) -> str:
        if self.capture_phase in {"listening", "transcribing"}:
            return self.capture_phase
        if self.output_active:
            return "speaking"
        if self.controller.remote_active:
            return "working" if self.remote_phase == "working" else "thinking"
        if self.controller.has_pending_turn:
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

    # -- answer registry and playback state --------------------------------

    def _active_sentences(self) -> list[SpokenSentence]:
        record = self.answers.get(self.active_answer_id or "")
        if record is not None:
            return record.sentences
        if self.reply_id is not None and self.active_answer_id == self.reply_id:
            return self.reply_sentences
        return []

    def _answer_is_live(self, reply_id: str | None) -> bool:
        return (
            reply_id is not None
            and reply_id == self.reply_id
            and self.controller.owned_run_key is not None
        )

    def _sync_live_answer_record(self) -> None:
        if not self.reply_id:
            return
        if not self.answer_text and not self.reply_sentences:
            return
        self.answers[self.reply_id] = _AnswerRecord(
            reply_id=self.reply_id,
            raw_text=self.answer_text,
            sentences=list(self.reply_sentences),
        )

    def _register_stored_answers(self) -> list[str]:
        changed: list[str] = []
        for message in self.messages:
            if message.role != "assistant" or not message.text:
                continue
            record = self.answers.get(message.id)
            if record is not None and record.raw_text == message.text:
                self._registered_message_ids.add(message.id)
                continue
            if message.id in self._registered_message_ids and record is None:
                continue
            sentences = segment_written_answer(
                message.text, max_chunk_chars=self.settings.max_chunk_chars
            )
            self.answers[message.id] = _AnswerRecord(
                reply_id=message.id,
                raw_text=message.text,
                sentences=sentences,
            )
            self._registered_message_ids.add(message.id)
            changed.append(message.id)
        return changed

    async def _publish_stored_answers(self) -> None:
        changed = self._register_stored_answers()
        for reply_id in changed:
            if reply_id == self.reply_id and self._answer_is_live(reply_id):
                continue
            record = self.answers.get(reply_id)
            if record is None or not record.sentences:
                continue
            if any(
                other.reply_id != reply_id
                and other.reply_id not in self._registered_message_ids
                and other.raw_text == record.raw_text
                for other in self.answers.values()
            ):
                # The live answer already published these sentence spans under
                # its run key; keep that identity for the active session.
                continue
            await self._send_reply_sentences_for(
                reply_id, record.sentences, complete=True
            )

    async def _send_reply_sentences_for(
        self,
        reply_id: str,
        sentences: list[SpokenSentence],
        *,
        complete: bool,
    ) -> None:
        await self._send_json(
            {
                "type": "reply_sentences",
                "reply_id": reply_id,
                "sentences": [
                    {
                        "id": sentence.id,
                        "raw_start": sentence.raw_start,
                        "raw_end": sentence.raw_end,
                        "section": sentence.section,
                    }
                    for sentence in sentences
                ],
                "complete": complete,
            }
        )

    def _resolve_answer(self, reply_id: str) -> _AnswerRecord | None:
        if not reply_id:
            return None
        record = self.answers.get(reply_id)
        if record is not None and record.raw_text:
            return record
        if reply_id == self.reply_id and self.answer_text:
            self._sync_live_answer_record()
            return self.answers.get(reply_id)
        for message in self.messages:
            if message.role == "assistant" and message.id == reply_id and message.text:
                sentences = segment_written_answer(
                    message.text, max_chunk_chars=self.settings.max_chunk_chars
                )
                record = _AnswerRecord(
                    reply_id=reply_id, raw_text=message.text, sentences=sentences
                )
                self.answers[reply_id] = record
                self._registered_message_ids.add(reply_id)
                return record
        return None

    def _activate_answer(self, reply_id: str) -> None:
        """Make ``reply_id`` the active resumable answer and replace the point."""
        if self.active_answer_id == reply_id:
            return
        self._sync_live_answer_record()
        self.active_answer_id = reply_id
        self.continuation_point = None
        self.playback_paused = False
        self._finish_continuation_stretch()
        self.active_sentence_id = None
        self.last_completed_sentence_id = None
        self._stretch_start_sentence_id = None
        self._stretch_complete_enqueued = False

    async def _emit_playback_state(self) -> None:
        payload = {
            "type": "playback_state",
            "active_reply_id": self.active_answer_id,
            "continuation_available": self.continuation_point is not None,
            "paused": self.playback_paused,
        }
        signature = (
            payload["active_reply_id"],
            payload["continuation_available"],
            payload["paused"],
        )
        if signature == self._last_playback_state:
            return
        self._last_playback_state = signature
        await self._send_json(payload)

    def _prime_stretch_acks(self, sentences: list[SpokenSentence], offset: int) -> None:
        index = next(
            (
                i
                for i, sentence in enumerate(sentences)
                if sentence.raw_end > offset
            ),
            None,
        )
        if index is None:
            self._stretch_start_sentence_id = None
            self.last_completed_sentence_id = None
        else:
            self._stretch_start_sentence_id = sentences[index].id
            self.last_completed_sentence_id = (
                sentences[index - 1].id if index > 0 else None
            )
        self.active_sentence_id = None

    def _next_unspoken_sentence(self) -> tuple[SpokenSentence | None, bool]:
        """Return (resume sentence, whether to override the existing point)."""
        sentences = self._active_sentences()
        if not sentences:
            return None, False
        if self.active_sentence_id is not None:
            for sentence in sentences:
                if sentence.id == self.active_sentence_id:
                    return sentence, True
        if self.last_completed_sentence_id is not None:
            index = next(
                (
                    i
                    for i, sentence in enumerate(sentences)
                    if sentence.id == self.last_completed_sentence_id
                ),
                None,
            )
            if index is not None:
                return (
                    sentences[index + 1] if index + 1 < len(sentences) else None,
                    True,
                )
        if self._stretch_start_sentence_id is not None:
            for sentence in sentences:
                if sentence.id >= self._stretch_start_sentence_id:
                    return sentence, True
            return None, True
        if self.continuation_point is not None:
            return None, False
        return None, False

    def _pin_point_to_unspoken(self) -> None:
        target, override = self._next_unspoken_sentence()
        if not override:
            return
        if target is None:
            self.continuation_point = None
        else:
            self.continuation_point = ContinuationPoint(
                offset=target.raw_start, section=target.section
            )

    def _advance_point_after_completed(self, sentence_id: int) -> None:
        sentences = self._active_sentences()
        index = next(
            (i for i, sentence in enumerate(sentences) if sentence.id == sentence_id),
            None,
        )
        if index is None:
            return
        if index + 1 < len(sentences):
            following = sentences[index + 1]
            self.continuation_point = ContinuationPoint(
                offset=following.raw_start, section=following.section
            )
            return
        completed = sentences[index]
        if self._answer_is_live(self.active_answer_id):
            self.continuation_point = ContinuationPoint(
                offset=completed.raw_end, section=completed.section
            )
        else:
            self.continuation_point = None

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
        now = self._now()
        first = not self.ready.is_set()
        self.controller.handle(
            ownership.SnapshotReceived(
                active=event.active,
                run_key=event.run_key,
                initial=first,
            ),
            now=now,
        )

        if first:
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
            await self._publish_stored_answers()
            await self._emit_playback_state()
            return

        if event.active:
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
        await self._publish_stored_answers()

    async def _on_run_started(self, event: RunStarted) -> None:
        self.remote_phase = "thinking"
        self.remote_partial = ""
        actions = self.controller.handle(
            ownership.RunStarted(
                run_key=event.run_key,
                resumed=event.resumed,
                continuation=event.continuation,
            ),
            now=self._now(),
        )
        await self._run_ownership_actions(actions, stop_reason="barge_in")
        await self._emit_state()

    async def _on_generation_started(self, event: GenerationStarted) -> None:
        actions = self.controller.handle(
            ownership.GenerationStarted(
                run_key=event.run_key,
                generation=event.generation,
            ),
            now=self._now(),
        )
        await self._run_ownership_actions(actions, stop_reason="barge_in")

    async def _on_text_delta(self, event: TextDelta) -> None:
        # UI live bubble always receives text, even for unowned/resumed runs.
        self.remote_partial = (self.remote_partial or "") + event.delta
        actions = self.controller.handle(
            ownership.TextDelta(run_key=event.run_key, generation=event.generation),
            now=self._now(),
        )
        await self._send_json(
            {"type": "assistant_delta", "delta": event.delta, "run_key": event.run_key}
        )
        if "speak" not in actions:
            return
        if self.reply_id != event.run_key:
            self.reply_id = event.run_key
        sentences = self.spoken_reply.feed(event.delta)
        self.answer_text = self.spoken_reply.raw_text
        collected = self._collect_reply_sentences()
        self._sync_live_answer_record()
        if collected:
            await self._send_reply_sentences(complete=False)
        if self._live_answer_muted:
            return
        if self.playback_paused:
            self._sync_detail_continuation()
            await self._emit_playback_state()
            return
        if self.resume_playback is not None:
            resumed = self.resume_playback.feed_delta(event.delta)
            if resumed:
                self._drop_pending_cues()
                self._speak_resumed_chunks(resumed, finished=False)
                await self._emit_state()
            await self._emit_playback_state()
            return
        if sentences:
            await self._flush_old_answer_playback_for_new_answer()
            self._drop_pending_cues()
            self._speak_answer_chunks(sentences)
            await self._emit_state()
        self._sync_detail_continuation()
        await self._emit_playback_state()

    async def _flush_chunker_to_tts(self) -> None:
        sentences = self.spoken_reply.flush()
        self._collect_reply_sentences()
        self._sync_live_answer_record()
        if self.reply_id is not None:
            await self._send_reply_sentences(complete=True)
        muted = self._live_answer_muted
        if (
            sentences
            and self.resume_playback is None
            and not self.playback_paused
            and not muted
        ):
            await self._flush_old_answer_playback_for_new_answer()
            self._speak_answer_chunks(sentences)
        if self.resume_playback is None and not muted:
            self._sync_detail_continuation()
        self._reset_chunker()
        if sentences:
            await self._emit_state()
        await self._emit_playback_state()

    def _collect_reply_sentences(self) -> bool:
        """Copy newly segmented sentences from the stream into the reply map."""
        total = len(self.spoken_reply.sentences)
        if total <= self._stream_sentence_count:
            return False
        new = self.spoken_reply.sentences[self._stream_sentence_count :]
        self.reply_sentences.extend(new)
        self._stream_sentence_count = total
        if new:
            self._next_sentence_id = max(self._next_sentence_id, max(s.id for s in new) + 1)
        return True

    async def _send_reply_sentences(self, *, complete: bool) -> None:
        await self._send_reply_sentences_for(
            self.reply_id or "", self.reply_sentences, complete=complete
        )

    def _sync_detail_continuation(self) -> None:
        offset = self.spoken_reply.detail_continuation_offset
        if offset is not None and self.continuation_point is None:
            self.continuation_point = ContinuationPoint(offset=offset, section="detail")

    def _speak_answer_chunks(self, chunks: list[SpokenSentence]) -> None:
        """Queue answer chunks under the per-turn spoken-word ceiling.

        Once the ceiling is crossed, remaining prose stays silent (it is still in
        the shared transcript), the Continuation point is pinned at the next
        unspoken sentence, and one short offer question is queued instead, so
        the user can ask the agent to go on.
        """
        budget = self.settings.max_spoken_words
        for chunk in chunks:
            if budget > 0:
                if self.speech_budget_capped:
                    continue
                words = count_spoken_words(chunk.text)
                if words and self.spoken_answer_words > 0 and self.spoken_answer_words + words > budget:
                    self.speech_budget_capped = True
                    if self.continuation_point is None:
                        self.continuation_point = ContinuationPoint(
                            offset=chunk.raw_start,
                            section=chunk.section,
                        )
                    offer = self.settings.speech_budget_offer_text.strip()
                    if offer:
                        self._enqueue_tts(offer, "offer")
                    continue
                self.spoken_answer_words += words
            if self.reply_id is not None:
                self._activate_answer(self.reply_id)
                if self._stretch_start_sentence_id is None:
                    self._stretch_start_sentence_id = chunk.id
                    self.last_completed_sentence_id = None
                    self.active_sentence_id = None
            self._enqueue_tts(chunk.text, "answer", sentence_id=chunk.id)

    async def _flush_old_answer_playback_for_new_answer(self) -> None:
        """Stop an active continuation of an older answer before a new reply speaks."""
        if (
            self.reply_id is not None
            and self.active_answer_id is not None
            and self.active_answer_id != self.reply_id
            and self.continuation_playback_active
        ):
            await self._flush_output("answer", reset_chunker=False)

    def _continuation_available(self) -> bool:
        return self.continuation_point is not None or self.continuation_playback_active

    def _answer_playback_active(self) -> bool:
        return (
            self.output_active
            and self.active_answer_id is not None
            and bool(self._active_sentences())
        )

    def _playback_active(self) -> bool:
        """True while answer audio is actually queued or sounding.

        A stored Continuation point alone is not active playback: a new run
        may be generating while the previous answer's point is preserved.
        """
        return self.output_active or self._answer_playback_active()

    def _finish_continuation_stretch(self) -> None:
        self.resume_playback = None
        self.continuation_playback_active = False

    def _sentence_id_for_resumed_chunk(self, chunk: SpokenSentence) -> int | None:
        """Map a resumed playback chunk to its stored reply sentence id.

        WrittenAnswerPlayback re-segments the stored Written answer from the
        continuation point; matching raw spans keeps the voice-screen
        highlight on the same gateway sentence while resumed text sounds.
        """
        sentences = self._active_sentences()
        for sentence in sentences:
            if (
                sentence.section == chunk.section
                and sentence.raw_start == chunk.raw_start
                and sentence.raw_end == chunk.raw_end
            ):
                return sentence.id
        for sentence in sentences:
            if sentence.raw_start < chunk.raw_end and chunk.raw_start < sentence.raw_end:
                return sentence.id
        return None

    def _speak_resumed_chunks(
        self, chunks: list[SpokenSentence], *, finished: bool
    ) -> None:
        """Queue resumed Written-answer sentences under a fresh stretch ceiling.

        Updates the Continuation point to the next unspoken sentence as it
        goes. On a ceiling cut, pins the point at the first unspoken sentence
        and queues one offer, ending the stretch; a later continuation starts
        a fresh stretch from that point.
        """
        budget = self.settings.max_spoken_words
        if chunks:
            self._drop_pending_cues()
        if not self.speech_budget_capped:
            for index, chunk in enumerate(chunks):
                if self._stretch_start_sentence_id is None:
                    sentence_id = self._sentence_id_for_resumed_chunk(chunk)
                    if sentence_id is not None:
                        self._stretch_start_sentence_id = sentence_id
                words = count_spoken_words(chunk.text) if budget > 0 else 0
                if (
                    budget > 0
                    and words
                    and self.spoken_answer_words > 0
                    and self.spoken_answer_words + words > budget
                ):
                    self.speech_budget_capped = True
                    self.continuation_point = ContinuationPoint(
                        offset=chunk.raw_start, section=chunk.section
                    )
                    offer = self.settings.speech_budget_offer_text.strip()
                    if offer:
                        self._enqueue_tts(offer, "offer")
                    self._finish_continuation_stretch()
                    return
                self.spoken_answer_words += words
                self._enqueue_tts(
                    chunk.text,
                    "answer",
                    sentence_id=self._sentence_id_for_resumed_chunk(chunk),
                )
                if index + 1 < len(chunks):
                    following = chunks[index + 1]
                    self.continuation_point = ContinuationPoint(
                        offset=following.raw_start, section=following.section
                    )
                elif not finished:
                    self.continuation_point = ContinuationPoint(
                        offset=chunk.raw_end, section=chunk.section
                    )
        if finished:
            self.continuation_point = None
            self.resume_playback = None
            self._stretch_complete_enqueued = True
            if not self.output_active and self.tts_pending == 0:
                self.continuation_playback_active = False

    def _reconcile_answer_text(self, final_text: str) -> None:
        if not final_text:
            return
        current = self.answer_text
        if not current:
            self.answer_text = final_text
            if self.resume_playback is not None:
                sentences = self.resume_playback.feed_delta(final_text)
                if sentences:
                    self._speak_resumed_chunks(sentences, finished=False)
            return
        if final_text == current:
            return
        if final_text.startswith(current):
            suffix = final_text[len(current) :]
            self.answer_text = final_text
            if self.resume_playback is not None and suffix:
                sentences = self.resume_playback.feed_delta(suffix)
                if sentences:
                    self._speak_resumed_chunks(sentences, finished=False)

    async def _record_continuation_turn(self, text: str) -> None:
        recorded: ChatMessage | None = None
        record = getattr(self.bridge, "record_user_turn", None)
        if callable(record):
            try:
                recorded = await record(self.conversation_id, text)
            except Exception as exc:
                log.warning("Could not record continuation turn: %s", exc)
        if recorded is None:
            recorded = ChatMessage(
                id=f"voice-continuation-{uuid.uuid4().hex[:8]}",
                role="user",
                text=text,
                timestamp=int(time.time() * 1000),
            )
        if not any(message.id == recorded.id for message in self.messages):
            self.messages = [*self.messages, recorded]
        await self._send_transcript(
            active=self.controller.remote_active,
            phase=self.remote_phase if self.controller.remote_active else "idle",
            partial=self.remote_partial if self.controller.remote_active else "",
            force=True,
        )

    async def _handle_continuation(self, text: str) -> None:
        await self._record_continuation_turn(text)
        await self._resume_from_point()

    async def _handle_continue_control(self) -> None:
        self._deferred_onset = False
        await self._resume_from_point()

    async def _resume_from_point(self) -> None:
        if self.resume_playback is not None or self.continuation_playback_active:
            # Duplicate/overlapping trigger while this stretch is still active.
            return
        point = self.continuation_point
        if point is None:
            return
        if self.active_answer_id is None:
            if not self.answer_text:
                self.answer_text = self.spoken_reply.raw_text
            self._sync_live_answer_record()
            if self.reply_id is not None:
                self.active_answer_id = self.reply_id
        record = self._resolve_answer(self.active_answer_id or "")
        if record is None or not record.raw_text:
            return
        self.spoken_answer_words = 0
        self.speech_budget_capped = False
        self.playback_paused = False
        self._stretch_complete_enqueued = False
        self._prime_stretch_acks(record.sentences, point.offset)
        playback = WrittenAnswerPlayback(
            record.raw_text,
            start=point.offset,
            section=point.section,
            max_chunk_chars=self.settings.max_chunk_chars,
        )
        self.resume_playback = playback
        self.continuation_playback_active = True
        live = self._answer_is_live(self.active_answer_id)
        sentences = playback.start()
        if not live:
            sentences.extend(playback.flush())
            self._speak_resumed_chunks(sentences, finished=True)
            self.resume_playback = None
        elif sentences:
            self._speak_resumed_chunks(sentences, finished=False)
        await self._emit_state()
        await self._emit_playback_state()

    async def _handle_pause_playback(self) -> None:
        if not self._playback_active():
            return
        self._pin_point_to_unspoken()
        await self._pause_output()
        await self._emit_playback_state()

    async def _pause_output(self) -> None:
        """Stop queued/in-flight speech at the current boundary without resetting
        the answer pipeline, so a paused reply can resume from its point."""
        self.generation += 1
        new_generation = self.generation
        was_active = self.output_active
        had_active_sentence = self.active_sentence_id is not None
        self.active_sentence_id = None
        self.output_active = False
        self.tts_pending = 0
        self.tts_queue.clear()
        self.tts_event.clear()
        self.browser_drained_generation = None
        self.inflight_job = None
        self._finish_continuation_stretch()
        self.playback_paused = True
        await self._send_json(
            {"type": "stop_audio", "generation": new_generation, "reason": "pause"}
        )
        if had_active_sentence:
            await self._send_json(
                {
                    "type": "sentence_active",
                    "reply_id": self.active_answer_id or self.reply_id or "",
                    "sentence_id": None,
                }
            )
        if was_active:
            await self._emit_state()

    async def _handle_tap_sentence(self, reply_id: str, sentence_id: int) -> None:
        record = self._resolve_answer(reply_id)
        if record is None:
            return
        sentence = next(
            (item for item in record.sentences if item.id == sentence_id), None
        )
        if sentence is None:
            return
        live = self._answer_is_live(reply_id)
        live_streaming = self.controller.owned_run_key is not None
        if (
            self.output_active
            or self.tts_pending
            or self.resume_playback is not None
            or self.continuation_playback_active
        ):
            await self._flush_output(
                "tap", reset_chunker=not live and not live_streaming
            )
        self._sync_live_answer_record()
        self.active_answer_id = reply_id
        self._live_answer_muted = live_streaming and not live
        self.playback_paused = False
        self.resume_playback = None
        self.continuation_playback_active = False
        self.spoken_answer_words = 0
        self.speech_budget_capped = False
        self._stretch_complete_enqueued = False
        self.continuation_point = ContinuationPoint(
            offset=sentence.raw_start, section=sentence.section
        )
        self._prime_stretch_acks(record.sentences, sentence.raw_start)
        playback = WrittenAnswerPlayback(
            record.raw_text,
            start=sentence.raw_start,
            section=sentence.section,
            max_chunk_chars=self.settings.max_chunk_chars,
        )
        chunks = playback.start()
        if live:
            self.resume_playback = playback
            self.continuation_playback_active = True
            if chunks:
                self._speak_resumed_chunks(chunks, finished=False)
        else:
            chunks.extend(playback.flush())
            self.continuation_playback_active = True
            if chunks:
                self._speak_resumed_chunks(chunks, finished=False)
            self.resume_playback = None
            self._stretch_complete_enqueued = True
            self.continuation_point = ContinuationPoint(
                offset=sentence.raw_start, section=sentence.section
            )
        await self._emit_state()
        await self._emit_playback_state()

    async def _resolve_deferred_onset(self) -> None:
        if not self._deferred_onset:
            return
        self._deferred_onset = False
        actions = self.controller.handle(
            ownership.SpeechOnset(output_active=self.output_active), now=self._now()
        )
        await self._run_ownership_actions(actions, stop_reason="barge_in")
        await self._emit_state()

    async def _on_run_ended(self, event: RunEnded) -> None:
        owned = event.run_key == self.controller.owned_run_key
        if owned:
            self.answer_text = self.spoken_reply.raw_text or self.answer_text
            self._reconcile_answer_text(event.final_text)
        actions = self.controller.handle(
            ownership.RunEnded(run_key=event.run_key), now=self._now()
        )
        await self._run_ownership_actions(actions, stop_reason="barge_in")
        if owned and self.resume_playback is not None:
            sentences = self.resume_playback.flush()
            self._speak_resumed_chunks(sentences, finished=True)
        if owned:
            self._sync_live_answer_record()
        await self._send_json(
            {"type": "assistant_final", "run_key": event.run_key, "text": event.final_text}
        )
        if event.failed:
            await self._send_error("The agent run failed before producing an answer.", recoverable=True)
            if owned:
                self._enqueue_tts(RUN_FAILED_SPEECH, "error")
        await self._emit_state()
        await self._emit_playback_state()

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
        elif kind == "playback_progress":
            await self._on_playback_progress(frame)
        elif kind == "continue":
            await self._handle_continue_control()
        elif kind == "pause_playback":
            await self._handle_pause_playback()
        elif kind == "tap_sentence":
            reply_id = frame.get("reply_id")
            sentence_id = frame.get("sentence_id")
            if isinstance(reply_id, str) and isinstance(sentence_id, int):
                await self._handle_tap_sentence(reply_id, sentence_id)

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

        continuation_pending = self._continuation_available() or self._answer_playback_active()
        if continuation_pending:
            self._deferred_onset = True
        actions = self.controller.handle(
            ownership.SpeechOnset(
                output_active=self.output_active,
                continuation_pending=continuation_pending,
            ),
            now=self._now(),
        )
        await self._run_ownership_actions(actions, stop_reason="barge_in")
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
            await self._resolve_deferred_onset()
            await self._send_error("I didn't catch any words. Please try again.", recoverable=True)
            await self._emit_state()
            return

        await self._send_json({"type": "user_transcript", "modality": "voice", "text": text})
        await self._emit_state()
        async with self._submit_lock:
            if serial != self._counters.utterance or self.closed:
                return
            if is_continuation_phrase(text) and self._continuation_available():
                self._deferred_onset = False
                await self._handle_continuation(text)
            elif is_stop_phrase(text) and self._playback_active():
                self._deferred_onset = False
                await self._record_continuation_turn(text)
                await self._handle_pause_playback()
            else:
                await self._resolve_deferred_onset()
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

        actions = self.controller.handle(
            ownership.TranscriptReady(token=serial), now=self._now()
        )
        request_id = f"voice-{uuid.uuid4().hex}"
        marked = f"{VOICE_TURN_PREFIX}{text}"
        try:
            if "submit_steer" in actions:
                await self.bridge.submit(
                    self.conversation_id, marked, when_busy="steer", request_id=request_id
                )
                if serial != self._counters.utterance or self.closed:
                    return
                self.controller.handle(
                    ownership.VoiceSubmitAdmitted(token=serial), now=self._now()
                )
            else:
                await self.bridge.submit(
                    self.conversation_id, marked, when_busy=None, request_id=request_id
                )
                self.controller.handle(
                    ownership.VoiceSubmitAdmitted(token=serial), now=self._now()
                )
        except asyncio.CancelledError:
            self.controller.handle(
                ownership.VoiceSubmitCancelled(token=serial), now=self._now()
            )
            raise
        except Exception as exc:
            self.controller.handle(
                ownership.VoiceSubmitFailed(token=serial), now=self._now()
            )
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
        actions = self.controller.handle(
            ownership.SayRequested(output_active=self.output_active), now=self._now()
        )
        await self._run_ownership_actions(actions, stop_reason="say")
        async with self._submit_lock:
            if self.closed:
                return
            await self._submit_voice(text, self._counters.utterance)
        await self._emit_state()

    async def _handle_text(self, text: str) -> None:
        # Typing stops local speech immediately but never aborts the agent run.
        actions = self.controller.handle(
            ownership.TextRequested(output_active=self.output_active), now=self._now()
        )
        await self._run_ownership_actions(actions, stop_reason="text")
        await self._emit_state()

        async with self._submit_lock:
            if self.closed:
                return
            when_busy = "followUp" if self.controller.remote_active else None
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

    def _reset_chunker(self) -> None:
        self.spoken_reply = SpokenReplyStream(
            max_chunk_chars=self.settings.max_chunk_chars,
            id_start=self._next_sentence_id,
        )
        self._stream_sentence_count = 0

    def _start_owned_turn(self) -> None:
        # Keep the previous answer and its Continuation point active until the
        # new answer actually starts speaking; only the live streaming pipeline
        # resets here.
        self._sync_live_answer_record()
        self._finish_continuation_stretch()
        self.answer_text = ""
        self.reply_id = None
        self.reply_sentences = []
        self._stream_sentence_count = 0
        self._next_sentence_id = 0
        self.active_sentence_id = None
        self.last_completed_sentence_id = None
        self._stretch_start_sentence_id = None
        self._stretch_complete_enqueued = False
        self.playback_paused = False
        self._live_answer_muted = False
        self._reset_chunker()
        self.spoken_answer_words = 0
        self.speech_budget_capped = False

    async def _run_ownership_actions(self, actions: list[str], *, stop_reason: str) -> None:
        for action in actions:
            if action == "stop_audio":
                await self._flush_output(stop_reason)
            elif action == "abort_remote":
                self._start_abort()
            elif action == "reset_chunker":
                self._reset_chunker()
            elif action == "claim_turn":
                self._start_owned_turn()
            elif action == "flush_speech":
                await self._flush_chunker_to_tts()
            elif action == "remote_idle":
                self.remote_phase = "idle"
                self.remote_partial = ""

    async def _flush_output(self, reason: str, *, reset_chunker: bool = True) -> None:
        """Invalidate all queued/in-flight speech and tell the browser to flush."""
        self._pin_point_to_unspoken()
        self.generation += 1
        new_generation = self.generation
        was_active = self.output_active
        had_active_sentence = self.active_sentence_id is not None
        self.active_sentence_id = None
        self.output_active = False
        self.tts_pending = 0
        self.tts_queue.clear()
        self.tts_event.clear()
        self.browser_drained_generation = None
        self.inflight_job = None
        self._finish_continuation_stretch()
        self._stretch_complete_enqueued = False
        self.playback_paused = False
        if reset_chunker:
            self._reset_chunker()
        await self._send_json({"type": "stop_audio", "generation": new_generation, "reason": reason})
        if had_active_sentence:
            await self._send_json(
                {
                    "type": "sentence_active",
                    "reply_id": self.active_answer_id or self.reply_id or "",
                    "sentence_id": None,
                }
            )
        if was_active:
            await self._emit_state()
        await self._emit_playback_state()

    def _enqueue_tts(
        self,
        text: str,
        kind: Literal["answer", "cue", "greeting", "offer", "error"],
        *,
        sentence_id: int | None = None,
    ) -> None:
        text = text.strip()
        if not text:
            return
        self._counters.job += 1
        job = _TTSJob(
            id=self._counters.job,
            text=text,
            kind=kind,
            generation=self.generation,
            sentence_id=sentence_id,
        )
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
                        if await self._send_audio_segment(
                            job.generation, job.kind, segment, job.sentence_id
                        ):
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

    async def _send_audio_segment(
        self,
        generation: int,
        kind: str,
        pcm: bytes,
        sentence_id: int | None = None,
    ) -> bool:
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
                audio_start: dict[str, Any] = {
                    "type": "audio_start",
                    "generation": generation,
                    "segment_id": segment_id,
                    "kind": kind,
                    "sample_rate": self.tts.sample_rate,
                }
                if sentence_id is not None:
                    audio_start["sentence_id"] = sentence_id
                await self.transport.send_json(audio_start)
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

    async def _on_playback_progress(self, frame: dict[str, Any]) -> None:
        generation = frame.get("generation")
        if not isinstance(generation, int) or generation != self.generation:
            return
        sentence_id = frame.get("sentence_id")
        state = frame.get("state")
        sentences = self._active_sentences()
        if not isinstance(sentence_id, int) or not any(
            sentence.id == sentence_id for sentence in sentences
        ):
            return
        if state == "started":
            await self._set_active_sentence(sentence_id)
            for sentence in sentences:
                if sentence.id == sentence_id:
                    self.continuation_point = ContinuationPoint(
                        offset=sentence.raw_start, section=sentence.section
                    )
                    break
        elif state == "finished":
            self.last_completed_sentence_id = sentence_id
            if self.active_sentence_id == sentence_id:
                await self._set_active_sentence(None)
            self._advance_point_after_completed(sentence_id)
        await self._emit_playback_state()

    async def _set_active_sentence(self, sentence_id: int | None) -> None:
        if sentence_id == self.active_sentence_id:
            return
        self.active_sentence_id = sentence_id
        await self._send_json(
            {
                "type": "sentence_active",
                "reply_id": self.active_answer_id or self.reply_id or "",
                "sentence_id": sentence_id,
            }
        )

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
                if self.resume_playback is None:
                    self.continuation_playback_active = False
                if self._stretch_complete_enqueued:
                    self._stretch_complete_enqueued = False
                    self.continuation_point = None
                self.controller.handle(ownership.OutputFinished(), now=self._now())
                await self._emit_state()
                await self._emit_playback_state()

    # -- slow-tool cue -----------------------------------------------------

    async def _cue_loop(self) -> None:
        try:
            while not self.closed:
                await asyncio.sleep(0.1)
                if not self.settings.slow_cue_enabled or not self.settings.slow_cue_text.strip():
                    continue
                actions = self.controller.handle(
                    ownership.CueTick(
                        delay=self.settings.slow_cue_seconds,
                        output_active=self.output_active,
                    ),
                    now=self._now(),
                )
                if "cue" in actions:
                    self._enqueue_tts(self.settings.slow_cue_text, "cue")
                    await self._send_json({"type": "cue", "text": self.settings.slow_cue_text})
                    await self._emit_state()
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive loop guard
            log.exception("Cue loop stopped unexpectedly")
