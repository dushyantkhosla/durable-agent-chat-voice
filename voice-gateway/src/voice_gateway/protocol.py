"""WebSocket wire contract and PCM framing helpers.

Client -> gateway
  binary  PCM16LE mono, 16 kHz microphone audio at arbitrary chunk sizes
  {"type":"listen_start","mode":"ptt"|"hands-free"}
  {"type":"listen_stop"}
  {"type":"text","text":"...","request_id":"optional"}
  {"type":"say","text":"..."}            typed prompt spoken like a voice turn (starter chips)
  {"type":"playback_drained","generation":3}
  {"type":"playback_progress","generation":3,"sentence_id":2,"state":"started"|"finished"}
  {"type":"continue"}                     resume from the Continuation point
  {"type":"pause_playback"}               stop at the last completed sentence, keep point
  {"type":"tap_sentence","reply_id":"...","sentence_id":2}
  {"type":"ping"}

Gateway -> client
  {"type":"session", ...}
  {"type":"sync", "messages":[...], "run":{...}, ...}
  {"type":"state", "state":"idle"|"listening"|"transcribing"|"thinking"|"working"|"speaking"}
  {"type":"greeting", "text":"Hi, I'm your personal assistant. How can I help you?"}
  {"type":"vad", "event":"speech_start"|"speech_end"}
  {"type":"user_transcript", "text":..., "modality":"voice"|"text", "message_id":...}
  {"type":"assistant_delta", "delta":"..."}
  {"type":"assistant_final", "message_id":"...", "text":"..."}
  {"type":"reply_sentences", "reply_id":"...", "sentences":[{"id":0,"raw_start":0,"raw_end":12,"section":"gist"|"detail"}], "complete":bool}
  {"type":"sentence_active", "reply_id":"...", "sentence_id":0|null}
  {"type":"playback_state", "active_reply_id":"..."|null, "continuation_available":bool, "paused":bool}
  {"type":"transcript", "messages":[...]}        full authoritative transcript
  {"type":"run", "active":true, "phase":"thinking"|"working"|"speaking"}
  {"type":"cue", "text":"Working on that..."}
  {"type":"audio_start", "generation":N, "segment_id":N, "kind":"answer"|"cue"|"greeting"|"offer"|"error", "sample_rate":24000, "sentence_id":N}
  binary  PCM16LE mono, 24 kHz TTS audio segments
  {"type":"audio_end", "generation":N, "segment_id":N, "final":bool}
  {"type":"stop_audio", "generation":N, "reason":"barge_in"|"text"|"say"|"pause"|"tap"|"shutdown"}
  {"type":"error", "message":"...", "recoverable":true}
  {"type":"pong"}

JSON and binary frames share one ordered WebSocket. The gateway serializes all
outbound sends and tags audio with a generation; a stop_audio frame carries the
new generation, so no audio from an old generation can be accepted after it.

Push-to-talk ("ptt"): capture runs from listen_start until listen_stop; a
mid-sentence pause does not end the utterance (no silence hangover), and the
release force-ends it for transcription. The integrated /voice page only uses
ptt and closes the microphone whenever the talk control is not held.

Voice-originated transcripts are submitted to Pi Durable with a leading
"[voice] " marker so the agent can apply its spoken-reply rules; the marker is
not included in user_transcript frames and is hidden in the Chat UI.

Entry greeting (landing -> Voice only): when the client opens /voice with
?greet=1, the gateway sends one {"type":"greeting","text":...} frame right
after the session is ready and speaks the exact sentence through the normal
TTS/audio epoch pipeline with kind "greeting". The greeting is never
submitted to Pi Durable and never written to memory or the conversation.
Speech captured while the greeting is active is submitted as a normal turn,
but the introduction itself is allowed to finish instead of being flushed
before playback; normal barge-in applies to later answers.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal

from .audio_vad import FRAME_BYTES

# Kinds carried by audio_start frames. "error" speaks a run failure notice.
AudioKind = Literal["answer", "cue", "greeting", "offer", "error"]
AUDIO_START_KINDS: tuple[AudioKind, ...] = (
    "answer",
    "cue",
    "greeting",
    "offer",
    "error",
)

INPUT_FRAME_SAMPLES = FRAME_BYTES // 2
OUTPUT_SEGMENT_MS = 100
# Shared Voice contract cap (contracts/voice-contract.json message_max_chars).
MAX_MESSAGE_CHARS = 12_000
# One client binary frame is a small worklet-sized audio chunk; anything
# larger is rejected instead of being buffered.
MAX_AUDIO_FRAME_BYTES = 1024 * 1024


@dataclass
class PcmFramer:
    """Re-frame arbitrary microphone chunks into exact 32 ms VAD frames."""

    buffer: bytearray = field(default_factory=bytearray)

    def feed(self, data: bytes) -> list[bytes]:
        if len(data) > MAX_AUDIO_FRAME_BYTES:
            raise ValueError(
                f"Audio frame of {len(data)} bytes exceeds the {MAX_AUDIO_FRAME_BYTES} byte limit"
            )
        self.buffer.extend(data)
        frames: list[bytes] = []
        start = 0
        end = len(self.buffer)
        while end - start >= FRAME_BYTES:
            frames.append(bytes(self.buffer[start : start + FRAME_BYTES]))
            start += FRAME_BYTES
        if start:
            del self.buffer[:start]
        # Any remainder (< FRAME_BYTES), including a dangling odd byte, stays
        # buffered for the next chunk.
        return frames

    def clear(self) -> None:
        self.buffer.clear()


def segment_pcm(pcm: bytes, sample_rate: int, *, segment_ms: int = OUTPUT_SEGMENT_MS) -> list[bytes]:
    """Split synthesized PCM into browser-friendly segments of roughly 100 ms."""
    bytes_per_sample = 2
    segment_bytes = max(bytes_per_sample, int(sample_rate * segment_ms / 1000) * bytes_per_sample)
    return [pcm[i : i + segment_bytes] for i in range(0, len(pcm), segment_bytes)]


def dumps(frame: dict) -> str:
    return json.dumps(frame, separators=(",", ":"), ensure_ascii=False)
