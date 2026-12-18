"""Speech-to-text engines: MLX Parakeet (native macOS), ONNX Parakeet (Docker), fake (tests)."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections import deque
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from .audio_vad import pcm16le_to_float32
from .config import Settings

log = logging.getLogger(__name__)

MLX_PARAKEET_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
ONNX_PARAKEET_MODEL = "nemo-parakeet-tdt-0.6b-v3"


class STTEngine(Protocol):
    name: str
    model: str

    async def transcribe(self, pcm16: bytes, sample_rate: int = 16000) -> str: ...

    def status(self) -> dict[str, Any]: ...


class _ParakeetBase:
    name = "parakeet"

    def __init__(self, model: str) -> None:
        self.model = model
        self._loaded = False
        self._impl: Any = None
        self._load_lock = threading.Lock()
        self._infer_lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._loaded

    def status(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "model": self.model,
            "loaded": self._loaded,
            "sample_rate": 16000,
        }

    def _transcribe_sync(self, pcm16: bytes, sample_rate: int) -> str:
        if not pcm16:
            return ""
        if sample_rate != 16000:
            raise ValueError(f"Parakeet expects 16 kHz audio, got {sample_rate}")
        with self._infer_lock:
            if not self._loaded:
                with self._load_lock:
                    if not self._loaded:
                        self._impl = self._load()
                        self._loaded = True
                        log.info("%s loaded model %s", self.name, self.model)
            return self._infer(pcm16)

    async def transcribe(self, pcm16: bytes, sample_rate: int = 16000) -> str:
        return await asyncio.to_thread(self._transcribe_sync, pcm16, sample_rate)

    def _load(self) -> Any:  # pragma: no cover - optional dependency
        raise NotImplementedError

    def _infer(self, pcm16: bytes) -> str:  # pragma: no cover - optional dependency
        raise NotImplementedError


class MLXParakeetSTT(_ParakeetBase):
    name = "mlx-parakeet"

    def __init__(self, model: str = MLX_PARAKEET_MODEL, *, revision: str | None = None) -> None:
        super().__init__(model)
        self.revision = revision

    def _load(self) -> Any:  # pragma: no cover - Apple Silicon optional extra
        try:
            from mlx_audio.stt.utils import load
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "MLX Parakeet is not installed. Run `uv sync --extra mlx` on Apple Silicon, "
                "or set STT_ENGINE=onnx/fake."
            ) from exc
        log.info("Loading MLX Parakeet model %s (first use may download weights)", self.model)
        # mlx-audio resolves local paths and Hugging Face repos itself. Pin the
        # default repo to an immutable commit; user overrides stay untouched.
        kwargs: dict[str, Any] = {}
        if self.revision and self.model == MLX_PARAKEET_MODEL:
            kwargs["revision"] = self.revision
        return load(self.model, **kwargs)

    def _infer(self, pcm16: bytes) -> str:  # pragma: no cover - optional dependency
        import mlx.core as mx

        samples = pcm16le_to_float32(pcm16).astype(np.float32)
        audio = mx.array(samples)
        try:
            result = self._impl.generate(audio)
            text = getattr(result, "text", result)
            return str(text).strip()
        finally:
            mx.clear_cache()


class OnnxParakeetSTT(_ParakeetBase):
    name = "onnx-parakeet"

    def __init__(
        self,
        model: str = ONNX_PARAKEET_MODEL,
        *,
        cache_dir: Path | None = None,
        revision: str | None = None,
    ) -> None:
        super().__init__(model)
        self.revision = revision
        cache = cache_dir or (Path(os.environ["MODEL_CACHE_DIR"]).expanduser() if os.getenv("MODEL_CACHE_DIR") else None)
        if cache is not None:
            # huggingface_hub reads this at import time; set it before onnx_asr.
            os.environ.setdefault("HF_HOME", str(cache / "huggingface"))

    def _load(self) -> Any:  # pragma: no cover - optional dependency
        try:
            import onnx_asr
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "ONNX Parakeet is not installed. Run `uv sync --extra onnx`, "
                "or set STT_ENGINE=mlx/fake."
            ) from exc
        log.info("Loading ONNX Parakeet model %s (first use may download weights)", self.model)
        kwargs: dict[str, Any] = {"providers": ["CPUExecutionProvider"]}
        if self.revision and self.model == ONNX_PARAKEET_MODEL:
            kwargs["revision"] = self.revision
        return onnx_asr.load_model(self.model, **kwargs)

    def _infer(self, pcm16: bytes) -> str:  # pragma: no cover - optional dependency
        samples = pcm16le_to_float32(pcm16).astype(np.float32)
        result = self._impl.recognize(samples, sample_rate=16000)
        if isinstance(result, str):
            return result.strip()
        return str(getattr(result, "text", result)).strip()


class FakeSTTEngine:
    """Test double. Returns queued transcripts, then a configurable fallback."""

    name = "fake-stt"
    model = "fake"

    def __init__(self, transcripts: list[str] | None = None, fallback: str = "hello from fake speech") -> None:
        self._transcripts = deque(transcripts or [])
        self.fallback = fallback
        self.calls: list[int] = []

    async def transcribe(self, pcm16: bytes, sample_rate: int = 16000) -> str:
        self.calls.append(len(pcm16))
        if self._transcripts:
            return self._transcripts.popleft()
        return self.fallback

    def push(self, transcript: str) -> None:
        self._transcripts.append(transcript)

    def status(self) -> dict[str, Any]:
        return {"engine": self.name, "model": self.model, "loaded": True, "sample_rate": 16000}


def create_stt_engine(settings: Settings) -> STTEngine:
    engine = settings.resolved_stt_engine()
    if engine == "fake":
        return FakeSTTEngine()
    if engine == "mlx":
        return MLXParakeetSTT(
            settings.stt_model or MLX_PARAKEET_MODEL,
            revision=settings.stt_mlx_revision,
        )
    if engine == "onnx":
        return OnnxParakeetSTT(
            settings.stt_model or ONNX_PARAKEET_MODEL,
            cache_dir=settings.resolved_model_cache_dir,
            revision=settings.stt_revision,
        )
    raise ValueError(f"Unsupported STT_ENGINE={settings.stt_engine!r}; use auto, mlx, onnx, or fake")
