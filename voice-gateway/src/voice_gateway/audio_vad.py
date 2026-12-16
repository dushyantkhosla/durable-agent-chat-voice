"""PCM helpers, Silero VAD and the pure speech segmenter.

The segmenter is deliberately independent of ONNX and asyncio: it consumes one
probability + one 32 ms frame at a time, which makes onset, hangover, pre-roll,
and force-end behaviour deterministic and unit-testable.
"""

from __future__ import annotations

import logging
import math
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import numpy as np

from .config import Settings
from .downloads import ensure_cached_file

log = logging.getLogger(__name__)

INPUT_SAMPLE_RATE = 16000
FRAME_SAMPLES = 512
FRAME_BYTES = FRAME_SAMPLES * 2
FRAME_MS = 32


def pcm16le_to_float32(pcm: bytes) -> np.ndarray:
    """Convert little-endian signed 16-bit PCM to [-1, 1] float32."""
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    return samples / 32768.0


def float32_to_pcm16le(samples: np.ndarray) -> bytes:
    """Convert [-1, 1] float samples to little-endian signed 16-bit PCM."""
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


def rms(samples: np.ndarray) -> float:
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples.astype(np.float64)))))


class VadBackend(Protocol):
    """A stateful frame classifier; one backend instance belongs to one capture."""

    def probability(self, pcm_frame: bytes) -> float: ...

    def reset(self) -> None: ...


class FakeVad:
    """Energy VAD for tests and fully offline development (`VAD_ENGINE=fake`)."""

    def __init__(self, threshold: float = 0.02) -> None:
        self.threshold = threshold

    def probability(self, pcm_frame: bytes) -> float:
        level = rms(pcm16le_to_float32(pcm_frame))
        return 0.95 if level >= self.threshold else 0.01

    def reset(self) -> None:
        return None


_onnx_sessions: dict[str, object] = {}
_onnx_sessions_guard = threading.Lock()
_onnx_session_lock = threading.Lock()


class SileroOnnxVad:
    """Silero VAD v5 (opset 15/16) through ONNX Runtime.

    The underlying InferenceSession is shared between connections; the recurrent
    state is owned by this wrapper, so connections never contaminate each other.
    """

    def __init__(self, model_path: Path) -> None:
        self.model_path = model_path
        self._session = _load_session(model_path)
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        # Silero v5 consumes 64 context samples + 512 new samples (16 kHz).
        self._context = np.zeros((1, 64), dtype=np.float32)

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, 64), dtype=np.float32)

    def probability(self, pcm_frame: bytes) -> float:
        if len(pcm_frame) != FRAME_BYTES:
            raise ValueError(f"Silero expects {FRAME_BYTES} bytes (512 samples @16 kHz), got {len(pcm_frame)}")
        samples = pcm16le_to_float32(pcm_frame).reshape(1, FRAME_SAMPLES)
        sr = np.array(INPUT_SAMPLE_RATE, dtype=np.int64)
        model_input = np.concatenate([self._context, samples], axis=1)
        with _onnx_session_lock:
            output, state = self._session.run(
                None, {"input": model_input, "state": self._state, "sr": sr}
            )
        self._context = model_input[:, -64:]
        self._state = state
        return float(np.asarray(output).reshape(-1)[0])


def _load_session(model_path: Path):
    import onnxruntime as ort

    key = str(model_path)
    with _onnx_sessions_guard:
        session = _onnx_sessions.get(key)
        if session is None:
            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            options.log_severity_level = 3
            session = ort.InferenceSession(
                key, sess_options=options, providers=["CPUExecutionProvider"]
            )
            _onnx_sessions[key] = session
        return session


def create_vad_backend(settings: Settings) -> VadBackend:
    engine = settings.resolved_vad_engine()
    if engine == "fake":
        return FakeVad()
    if engine == "onnx":
        cache = settings.resolved_model_cache_dir
        path = ensure_cached_file(
            settings.silero_vad_url,
            cache / "silero_vad.onnx",
            sha256=settings.silero_vad_sha256,
            label="Silero VAD",
        )
        return SileroOnnxVad(path)
    raise ValueError(f"Unsupported VAD_ENGINE={settings.vad_engine!r}; use auto, onnx, or fake")


@dataclass(frozen=True)
class VadConfig:
    threshold: float = 0.5
    negative_threshold: float = 0.35
    min_speech_ms: int = 128
    min_silence_ms: int = 550
    pre_roll_ms: int = 160
    max_speech_s: float = 30.0

    @classmethod
    def from_settings(cls, settings: Settings) -> "VadConfig":
        return cls(
            threshold=settings.vad_threshold,
            negative_threshold=settings.vad_negative_threshold,
            min_speech_ms=settings.vad_min_speech_ms,
            min_silence_ms=settings.vad_min_silence_ms,
            pre_roll_ms=settings.vad_pre_roll_ms,
            max_speech_s=settings.vad_max_speech_s,
        )

    @property
    def min_speech_frames(self) -> int:
        return max(1, math.ceil(self.min_speech_ms / FRAME_MS))

    @property
    def min_silence_frames(self) -> int:
        return max(1, math.ceil(self.min_silence_ms / FRAME_MS))

    @property
    def pre_roll_frames(self) -> int:
        return max(0, math.ceil(self.pre_roll_ms / FRAME_MS))

    @property
    def max_speech_frames(self) -> int:
        return max(self.min_speech_frames, int(self.max_speech_s * 1000 / FRAME_MS))


@dataclass(frozen=True)
class VadEvent:
    kind: Literal["speech_start", "speech_end"]
    audio: bytes | None = None


class VadSegmenter:
    """Idle -> candidate speech -> speaking -> idle state machine.

    * ``speech_start`` fires once, after ``min_speech_ms`` of frames above the
      onset threshold. Earlier frames (pre-roll) are retained for the utterance.
    * While speaking, probabilities below ``negative_threshold`` count as
      silence. ``min_silence_ms`` of such frames ends the utterance when
      ``end_on_silence`` is true (hands-free). Push-to-talk disables that so a
      mid-sentence pause never submits before the key is released.
    * ``force_end()`` handles push-to-talk release without waiting for hangover.
    * A long monologue is cut at ``max_speech_s``.
    """

    def __init__(self, config: VadConfig | None = None, *, end_on_silence: bool = True) -> None:
        self.config = config or VadConfig()
        self.end_on_silence = end_on_silence
        self._pre_roll: deque[bytes] = deque(
            maxlen=max(self.config.pre_roll_frames, self.config.min_speech_frames)
        )
        self._onset_frames: list[bytes] = []
        self._utterance = bytearray()
        self._speaking = False
        self._silence_frames = 0
        self._total_frames = 0
        self._last_probability = 0.0

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def last_probability(self) -> float:
        return self._last_probability

    def reset(self) -> None:
        self._pre_roll.clear()
        self._onset_frames.clear()
        self._utterance.clear()
        self._speaking = False
        self._silence_frames = 0
        self._total_frames = 0

    def process(self, probability: float, frame: bytes) -> list[VadEvent]:
        if len(frame) != FRAME_BYTES:
            raise ValueError(f"VAD frame must be {FRAME_BYTES} bytes, got {len(frame)}")
        self._last_probability = probability
        cfg = self.config

        if not self._speaking:
            self._pre_roll.append(frame)
            if probability >= cfg.threshold:
                self._onset_frames.append(frame)
                if len(self._onset_frames) >= cfg.min_speech_frames:
                    self._speaking = True
                    # Pre-roll already contains the onset frames. It spans at
                    # least min_speech_frames because that is when we trigger.
                    self._utterance = bytearray(b"".join(self._pre_roll))
                    self._pre_roll.clear()
                    self._onset_frames.clear()
                    self._silence_frames = 0
                    self._total_frames = len(self._utterance) // FRAME_BYTES
                    return [VadEvent("speech_start")]
            else:
                self._onset_frames.clear()
            return []

        self._utterance.extend(frame)
        self._total_frames += 1
        if probability >= cfg.negative_threshold:
            self._silence_frames = 0
        else:
            self._silence_frames += 1

        if self.end_on_silence and self._silence_frames >= cfg.min_silence_frames:
            return [self._finish()]
        if self._total_frames >= cfg.max_speech_frames:
            return [self._finish()]
        return []

    def force_end(self) -> list[VadEvent]:
        """Finalize immediately (PTT release, hands-free stop, or disconnect)."""
        if self._speaking:
            return [self._finish()]

        # A quick word may be shorter than min_speech_ms. Once at least two
        # voiced frames were captured, releasing the key still submits it.
        tail = self._pre_roll
        if len(self._onset_frames) >= 2 and tail:
            audio = b"".join(tail)
            self.reset()
            return [VadEvent("speech_start"), VadEvent("speech_end", audio=audio)]

        self.reset()
        return []

    def _finish(self) -> VadEvent:
        audio = bytes(self._utterance)
        self.reset()
        return VadEvent("speech_end", audio=audio)
