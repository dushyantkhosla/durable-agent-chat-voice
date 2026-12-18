"""Text-to-speech engines: MLX Kokoro (native macOS), ONNX Kokoro (Docker), fake (tests).

`synthesize` returns full little-endian PCM16 mono at the engine's sample rate
for one sanitized sentence/chunk. The session slices it into low-latency
streaming segments and can cancel between and during sends without depending on
an engine-specific streaming API.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from .audio_vad import float32_to_pcm16le
from .config import Settings
from .downloads import ensure_cached_file, revision_kwargs

log = logging.getLogger(__name__)

MLX_KOKORO_MODEL = "mlx-community/Kokoro-82M-bf16"
OUTPUT_SAMPLE_RATE = 24000


class TTSEngine(Protocol):
    name: str
    model: str
    sample_rate: int

    async def synthesize(self, text: str) -> bytes: ...

    def status(self) -> dict[str, Any]: ...


class _KokoroBase:
    name = "kokoro"

    def __init__(self, *, voice: str, speed: float) -> None:
        self.voice = voice
        self.speed = speed
        self._loaded = False
        self._impl: Any = None
        self._load_lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._sample_rate = OUTPUT_SAMPLE_RATE

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def loaded(self) -> bool:
        return self._loaded

    def status(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "model": self.model,
            "voice": self.voice,
            "loaded": self._loaded,
            "sample_rate": self.sample_rate,
        }

    def _synthesize_sync(self, text: str) -> bytes:
        text = text.strip()
        if not text:
            return b""
        with self._infer_lock:
            if not self._loaded:
                with self._load_lock:
                    if not self._loaded:
                        self._impl = self._load()
                        self._loaded = True
                        log.info("%s loaded model %s", self.name, self.model)
            return self._infer(text)

    async def synthesize(self, text: str) -> bytes:
        return await asyncio.to_thread(self._synthesize_sync, text)

    def _load(self) -> Any:  # pragma: no cover - optional dependency
        raise NotImplementedError

    def _infer(self, text: str) -> bytes:  # pragma: no cover - optional dependency
        raise NotImplementedError


class MLXKokoroTTS(_KokoroBase):
    name = "mlx-kokoro"

    def __init__(
        self,
        *,
        model: str = MLX_KOKORO_MODEL,
        voice: str = "af_heart",
        lang_code: str = "a",
        speed: float = 1.0,
        revision: str | None = None,
    ) -> None:
        super().__init__(voice=voice, speed=speed)
        self.model = model
        self.lang_code = lang_code
        self.revision = revision

    def _load(self) -> Any:  # pragma: no cover - Apple Silicon optional extra
        try:
            from mlx_audio.tts.utils import load_model
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "MLX Kokoro is not installed. Run `uv sync --extra mlx` on Apple Silicon, "
                "or set TTS_ENGINE=onnx/fake."
            ) from exc
        log.info("Loading MLX Kokoro model %s (first use may download weights)", self.model)
        return load_model(
            self.model, **revision_kwargs(self.model, MLX_KOKORO_MODEL, self.revision)
        )

    def _infer(self, text: str) -> bytes:  # pragma: no cover - optional dependency
        import mlx.core as mx

        chunks: list[np.ndarray] = []
        sr = OUTPUT_SAMPLE_RATE
        try:
            for result in self._impl.generate(
                text=text,
                voice=self.voice,
                speed=self.speed,
                lang_code=self.lang_code,
            ):
                audio = getattr(result, "audio", None)
                if audio is None:
                    continue
                sr = int(getattr(result, "sample_rate", sr) or sr)
                arr = np.asarray(audio, dtype=np.float32).reshape(-1)
                if arr.size:
                    chunks.append(arr)
        finally:
            mx.clear_cache()
        if not chunks:
            return b""
        self._sample_rate = sr
        return float32_to_pcm16le(np.concatenate(chunks))


class OnnxKokoroTTS(_KokoroBase):
    name = "onnx-kokoro"

    def __init__(
        self,
        settings: Settings,
        *,
        voice: str | None = None,
        speed: float | None = None,
    ) -> None:
        super().__init__(voice=voice or settings.tts_voice, speed=settings.tts_speed if speed is None else speed)
        self.model = "kokoro-v1.0.onnx"
        self.lang = settings.tts_onnx_lang
        self.cache_dir = settings.resolved_model_cache_dir
        self.model_url = settings.tts_onnx_model_url
        self.voices_url = settings.tts_onnx_voices_url
        self.model_sha256 = settings.tts_onnx_model_sha256
        self.voices_sha256 = settings.tts_onnx_voices_sha256
        self._voices_path: Path | None = None

    def _load(self) -> Any:  # pragma: no cover - optional dependency
        try:
            from kokoro_onnx import Kokoro
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "ONNX Kokoro is not installed. Run `uv sync --extra onnx`, "
                "or set TTS_ENGINE=mlx/fake."
            ) from exc
        model_path = ensure_cached_file(
            self.model_url,
            self.cache_dir / "kokoro-v1.0.onnx",
            sha256=self.model_sha256,
            label="Kokoro ONNX model",
        )
        voices_path = ensure_cached_file(
            self.voices_url,
            self.cache_dir / "voices-v1.0.bin",
            sha256=self.voices_sha256,
            label="Kokoro voices",
        )
        log.info("Loading ONNX Kokoro model from %s", model_path)
        self._voices_path = voices_path
        return Kokoro(str(model_path), str(voices_path))

    def _infer(self, text: str) -> bytes:  # pragma: no cover - optional dependency
        samples, sr = self._impl.create(
            text,
            voice=self.voice,
            speed=self.speed,
            lang=self.lang,
        )
        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return b""
        self._sample_rate = int(sr) or OUTPUT_SAMPLE_RATE
        return float32_to_pcm16le(arr)


class FakeTTSEngine:
    """Deterministic tone generator for fast, model-free tests."""

    name = "fake-tts"
    model = "fake"

    def __init__(self, sample_rate: int = OUTPUT_SAMPLE_RATE, delay: float = 0.0, seconds_per_word: float = 0.06) -> None:
        self.sample_rate = sample_rate
        self.delay = delay
        self.seconds_per_word = seconds_per_word
        self.calls: list[str] = []
        self.cancelled_after: int | None = None

    async def synthesize(self, text: str) -> bytes:
        self.calls.append(text)
        if self.delay:
            await asyncio.sleep(self.delay)
        words = max(1, len(text.split()))
        duration = min(1.2, max(0.12, words * self.seconds_per_word))
        count = int(self.sample_rate * duration)
        t = np.arange(count, dtype=np.float32) / self.sample_rate
        samples = 0.18 * np.sin(2 * math.pi * 220.0 * t)
        return float32_to_pcm16le(samples)

    def status(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "model": self.model,
            "loaded": True,
            "sample_rate": self.sample_rate,
        }


def create_tts_engine(settings: Settings) -> TTSEngine:
    engine = settings.resolved_tts_engine()
    if engine == "fake":
        return FakeTTSEngine(sample_rate=OUTPUT_SAMPLE_RATE)
    if engine == "mlx":
        return MLXKokoroTTS(
            model=settings.tts_model or MLX_KOKORO_MODEL,
            voice=settings.tts_voice,
            lang_code=settings.tts_lang_code,
            speed=settings.tts_speed,
            revision=settings.tts_mlx_revision,
        )
    if engine == "onnx":
        return OnnxKokoroTTS(settings)
    raise ValueError(f"Unsupported TTS_ENGINE={settings.tts_engine!r}; use auto, mlx, onnx, or fake")
