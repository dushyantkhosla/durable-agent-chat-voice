"""Environment-driven configuration for the voice gateway."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

log = logging.getLogger(__name__)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        log.warning("Invalid %s=%r; using default %s", name, raw.strip(), default)
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        log.warning("Invalid %s=%r; using default %s", name, raw.strip(), default)
        return default


@dataclass(frozen=True)
class Settings:
    """All knobs are environment variables so the service stays stateless."""

    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "info"
    static_dir: Path | None = None

    mock_agent: bool = False
    mock_tool_delay: float = 2.2
    agent_name: str = "Assistant"

    # Pi Durable boundary. URL and socket are mutually exclusive; a socket wins when set.
    pi_durable_url: str = "http://127.0.0.1:3000"
    pi_durable_socket: str | None = None
    pi_durable_token: str = ""
    pi_durable_timeout: float = 15.0
    sse_reconnect_min: float = 0.5
    sse_reconnect_max: float = 8.0

    # Engine selection. "auto" picks MLX on Apple Silicon, ONNX elsewhere, and fails
    # with a clear message if the selected runtime extra is not installed.
    stt_engine: str = "auto"
    tts_engine: str = "auto"
    vad_engine: str = "auto"

    model_cache_dir: Path = field(default_factory=lambda: Path.home() / ".cache" / "voice-gateway")
    stt_model: str | None = None
    tts_model: str | None = None
    # Immutable Hugging Face commit revisions for the default model repos.
    # Overrides to STT_MODEL/TTS_MODEL (local paths or other repos) are left alone.
    stt_revision: str = "12905fe4f1766394867ef901b8ef4673a1f4fe2b"
    stt_mlx_revision: str = "ed2b7e8c15f9aaa0b5772e2efb986255eaef7e15"
    tts_mlx_revision: str = "a71e4d38b236d968966a2002c4c895dbd12b1c3c"
    tts_voice: str = "af_heart"
    tts_lang_code: str = "a"
    tts_onnx_lang: str = "en-us"
    tts_speed: float = 1.0
    tts_onnx_model_url: str = (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx"
    )
    tts_onnx_voices_url: str = (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin"
    )
    tts_onnx_model_sha256: str = "beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a"
    tts_onnx_voices_sha256: str = "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"
    silero_vad_url: str = (
        "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx"
    )
    silero_vad_sha256: str = "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"

    # Audio contract.
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000

    # Silero VAD + segmentation.
    vad_threshold: float = 0.5
    vad_negative_threshold: float = 0.35
    vad_min_speech_ms: int = 128
    vad_min_silence_ms: int = 550
    vad_pre_roll_ms: int = 160
    vad_max_speech_s: float = 30.0

    # Turn taking.
    barge_in_mode: str = "interrupt"  # interrupt | steer
    slow_cue_enabled: bool = True
    slow_cue_seconds: float = 2.0
    slow_cue_text: str = "Working on that..."
    max_chunk_chars: int = 320
    # Defensive spoken-answer ceiling in words per voice turn (0 disables).
    # The agent owns the short spoken reply; this only stops a runaway monologue.
    max_spoken_words: int = 90
    speech_budget_offer_text: str = "Want me to go on?"

    def __post_init__(self) -> None:
        if self.barge_in_mode not in {"interrupt", "steer"}:
            raise ValueError("BARGE_IN_MODE must be 'interrupt' or 'steer'")
        if self.max_spoken_words < 0:
            raise ValueError("MAX_SPOKEN_WORDS must be zero or greater")
        if not 8000 <= self.input_sample_rate <= 48000:
            raise ValueError("INPUT_SAMPLE_RATE is out of range")
        if self.vad_min_silence_ms < 64:
            raise ValueError("VAD_MIN_SILENCE_MS must be at least 64")
        if self.vad_threshold <= 0 or self.vad_threshold >= 1:
            raise ValueError("VAD_THRESHOLD must be between 0 and 1")
        if self.max_chunk_chars < 40:
            raise ValueError("MAX_CHUNK_CHARS must be at least 40")
        if not self.pi_durable_socket and not self.pi_durable_url:
            raise ValueError("Set PI_DURABLE_URL or PI_DURABLE_SOCKET")

    @property
    def resolved_model_cache_dir(self) -> Path:
        return self.model_cache_dir.expanduser().resolve()

    @property
    def transport(self) -> str:
        return "unix" if self.pi_durable_socket else "http"

    @property
    def model_backend(self) -> str:
        """Default non-fake engine family for this host."""
        import platform
        import sys

        if sys.platform == "darwin" and platform.machine() == "arm64":
            return "mlx"
        return "onnx"

    def resolved_vad_engine(self) -> str:
        # Silero's ONNX model is the VAD on every platform; only STT/TTS differ.
        if self.vad_engine in {"auto", "silero", "silero-onnx"}:
            return "onnx"
        return self.vad_engine.lower()

    def resolved_stt_engine(self) -> str:
        return self.model_backend if self.stt_engine == "auto" else self.stt_engine.lower()

    def resolved_tts_engine(self) -> str:
        return self.model_backend if self.tts_engine == "auto" else self.tts_engine.lower()

    @classmethod
    def from_env(cls) -> "Settings":
        cache = os.getenv("MODEL_CACHE_DIR")
        static = os.getenv("VOICE_GATEWAY_STATIC_DIR")
        # PWA_AUTH_TOKEN is canonical; PI_DURABLE_TOKEN stays as a legacy alias.
        token = os.getenv("PWA_AUTH_TOKEN") or os.getenv("PI_DURABLE_TOKEN") or ""
        return cls(
            host=os.getenv("VOICE_GATEWAY_HOST", "127.0.0.1"),
            port=_env_int("VOICE_GATEWAY_PORT", 8000),
            log_level=os.getenv("LOG_LEVEL", "info").lower(),
            static_dir=Path(static).expanduser() if static else None,
            mock_agent=_env_bool("MOCK_AGENT", False),
            mock_tool_delay=_env_float("MOCK_TOOL_DELAY", 2.2),
            agent_name=os.getenv("AGENT_NAME", "Assistant"),
            pi_durable_url=os.getenv("PI_DURABLE_URL", "http://127.0.0.1:3000").rstrip("/"),
            pi_durable_socket=os.getenv("PI_DURABLE_SOCKET") or None,
            pi_durable_token=token,
            pi_durable_timeout=_env_float("PI_DURABLE_TIMEOUT", 15.0),
            sse_reconnect_min=_env_float("SSE_RECONNECT_MIN", 0.5),
            sse_reconnect_max=_env_float("SSE_RECONNECT_MAX", 8.0),
            stt_engine=os.getenv("STT_ENGINE", "auto").lower(),
            tts_engine=os.getenv("TTS_ENGINE", "auto").lower(),
            vad_engine=os.getenv("VAD_ENGINE", "auto").lower(),
            model_cache_dir=Path(cache).expanduser() if cache else Path.home() / ".cache" / "voice-gateway",
            stt_model=os.getenv("STT_MODEL") or None,
            tts_model=os.getenv("TTS_MODEL") or None,
            stt_revision=os.getenv("STT_REVISION", cls.stt_revision),
            stt_mlx_revision=os.getenv("STT_MLX_REVISION", cls.stt_mlx_revision),
            tts_mlx_revision=os.getenv("TTS_MLX_REVISION", cls.tts_mlx_revision),
            tts_voice=os.getenv("TTS_VOICE", "af_heart"),
            tts_lang_code=os.getenv("TTS_LANG_CODE", "a"),
            tts_onnx_lang=os.getenv("TTS_ONNX_LANG", "en-us"),
            tts_speed=_env_float("TTS_SPEED", 1.0),
            tts_onnx_model_url=os.getenv("TTS_ONNX_MODEL_URL", cls.tts_onnx_model_url),
            tts_onnx_voices_url=os.getenv("TTS_ONNX_VOICES_URL", cls.tts_onnx_voices_url),
            tts_onnx_model_sha256=os.getenv("TTS_ONNX_MODEL_SHA256", cls.tts_onnx_model_sha256),
            tts_onnx_voices_sha256=os.getenv("TTS_ONNX_VOICES_SHA256", cls.tts_onnx_voices_sha256),
            silero_vad_url=os.getenv("SILERO_VAD_URL", cls.silero_vad_url),
            silero_vad_sha256=os.getenv("SILERO_VAD_SHA256", cls.silero_vad_sha256),
            input_sample_rate=_env_int("INPUT_SAMPLE_RATE", 16000),
            output_sample_rate=_env_int("OUTPUT_SAMPLE_RATE", 24000),
            vad_threshold=_env_float("VAD_THRESHOLD", 0.5),
            vad_negative_threshold=_env_float("VAD_NEGATIVE_THRESHOLD", 0.35),
            vad_min_speech_ms=_env_int("VAD_MIN_SPEECH_MS", 128),
            vad_min_silence_ms=_env_int("VAD_MIN_SILENCE_MS", 550),
            vad_pre_roll_ms=_env_int("VAD_PRE_ROLL_MS", 160),
            vad_max_speech_s=_env_float("VAD_MAX_SPEECH_S", 30.0),
            barge_in_mode=os.getenv("BARGE_IN_MODE", "interrupt").lower(),
            slow_cue_enabled=_env_bool("SLOW_CUE_ENABLED", True),
            slow_cue_seconds=_env_float("SLOW_CUE_SECONDS", 2.0),
            slow_cue_text=os.getenv("SLOW_CUE_TEXT", "Working on that..."),
            max_chunk_chars=_env_int("MAX_CHUNK_CHARS", 320),
            max_spoken_words=_env_int("MAX_SPOKEN_WORDS", 90),
            speech_budget_offer_text=os.getenv("SPEECH_BUDGET_OFFER_TEXT", "Want me to go on?"),
        )

    def with_overrides(self, **kwargs: object) -> "Settings":
        return replace(self, **kwargs)  # type: ignore[arg-type]
