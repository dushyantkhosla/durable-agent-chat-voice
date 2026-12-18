from __future__ import annotations

import sys
import types

import pytest

from voice_gateway.config import Settings
from voice_gateway.stt import (
    MLX_PARAKEET_MODEL,
    ONNX_PARAKEET_MODEL,
    FakeSTTEngine,
    create_stt_engine,
)
from voice_gateway.tts import (
    MLX_KOKORO_MODEL,
    FakeTTSEngine,
    OnnxKokoroTTS,
    create_tts_engine,
)


def _fake_kokoro_module(loaded: list[tuple[str, str]]) -> types.ModuleType:
    module = types.ModuleType("kokoro_onnx")

    class Kokoro:
        def __init__(self, model_path: str, voices_path: str) -> None:
            loaded.append((model_path, voices_path))

    module.Kokoro = Kokoro
    return module


def test_onnx_kokoro_verifies_model_and_voices_checksums(tmp_path, monkeypatch) -> None:
    model_bytes = b"pinned model weights"
    model_sha = "48021633a2dcbb67c7fa2a3bc1bd8476c2bb864a37b54bdf00411f3183884998"
    voices_bytes = b"pinned voices"
    voices_sha = "717d16bb624c9344e6d867290f726084af94fecd789e289093702d27d2f09cfa"
    model_source = tmp_path / "kokoro-v1.0.onnx"
    model_source.write_bytes(model_bytes)
    voices_source = tmp_path / "voices-v1.0.bin"
    voices_source.write_bytes(voices_bytes)
    settings = Settings(
        model_cache_dir=tmp_path / "cache",
        tts_onnx_model_url=model_source.as_uri(),
        tts_onnx_voices_url=voices_source.as_uri(),
        tts_onnx_model_sha256=model_sha,
        tts_onnx_voices_sha256=voices_sha,
    )
    loaded: list[tuple[str, str]] = []
    monkeypatch.setitem(sys.modules, "kokoro_onnx", _fake_kokoro_module(loaded))

    engine = OnnxKokoroTTS(settings)
    engine._load()

    assert loaded == [
        (str(settings.resolved_model_cache_dir / "kokoro-v1.0.onnx"), str(settings.resolved_model_cache_dir / "voices-v1.0.bin"))
    ]
    assert (settings.resolved_model_cache_dir / "kokoro-v1.0.onnx").read_bytes() == model_bytes


def test_onnx_kokoro_rejects_tampered_cached_model(tmp_path, monkeypatch) -> None:
    model_source = tmp_path / "kokoro-v1.0.onnx"
    model_source.write_bytes(b"pinned model weights")
    voices_source = tmp_path / "voices-v1.0.bin"
    voices_source.write_bytes(b"pinned voices")
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "kokoro-v1.0.onnx").write_bytes(b"tampered")
    settings = Settings(
        model_cache_dir=cache,
        tts_onnx_model_url=model_source.as_uri(),
        tts_onnx_voices_url=voices_source.as_uri(),
        tts_onnx_model_sha256="48021633a2dcbb67c7fa2a3bc1bd8476c2bb864a37b54bdf00411f3183884998",
        tts_onnx_voices_sha256="717d16bb624c9344e6d867290f726084af94fecd789e289093702d27d2f09cfa",
    )
    loaded: list[tuple[str, str]] = []
    monkeypatch.setitem(sys.modules, "kokoro_onnx", _fake_kokoro_module(loaded))

    OnnxKokoroTTS(settings)._load()

    assert (cache / "kokoro-v1.0.onnx").read_bytes() == b"pinned model weights"
    assert loaded


@pytest.mark.parametrize("tamper", ["model", "voices"])
def test_onnx_kokoro_fails_on_bad_download_checksum(tmp_path, monkeypatch, tamper) -> None:
    model_source = tmp_path / "kokoro-v1.0.onnx"
    model_source.write_bytes(b"wrong model" if tamper == "model" else b"pinned model weights")
    voices_source = tmp_path / "voices-v1.0.bin"
    voices_source.write_bytes(b"wrong voices" if tamper == "voices" else b"pinned voices")
    settings = Settings(
        model_cache_dir=tmp_path / "cache",
        tts_onnx_model_url=model_source.as_uri(),
        tts_onnx_voices_url=voices_source.as_uri(),
        tts_onnx_model_sha256="48021633a2dcbb67c7fa2a3bc1bd8476c2bb864a37b54bdf00411f3183884998",
        tts_onnx_voices_sha256="717d16bb624c9344e6d867290f726084af94fecd789e289093702d27d2f09cfa",
    )
    loaded: list[tuple[str, str]] = []
    monkeypatch.setitem(sys.modules, "kokoro_onnx", _fake_kokoro_module(loaded))

    with pytest.raises(RuntimeError, match="checksum mismatch"):
        OnnxKokoroTTS(settings)._load()

    assert loaded == []


def _install_fake_onnx_asr(monkeypatch) -> list[tuple[str, dict]]:
    calls: list[tuple[str, dict]] = []
    module = types.ModuleType("onnx_asr")

    def load_model(model: str, **kwargs) -> object:
        calls.append((model, kwargs))
        return object()

    module.load_model = load_model
    monkeypatch.setitem(sys.modules, "onnx_asr", module)
    return calls


def _install_fake_mlx_audio(monkeypatch) -> dict[str, list[tuple[str, dict]]]:
    calls: dict[str, list[tuple[str, dict]]] = {"stt": [], "tts": []}
    mlx_audio = types.ModuleType("mlx_audio")
    mlx_audio.__path__ = []  # type: ignore[attr-defined]
    stt_pkg = types.ModuleType("mlx_audio.stt")
    stt_pkg.__path__ = []  # type: ignore[attr-defined]
    stt_utils = types.ModuleType("mlx_audio.stt.utils")

    def load(model: str, **kwargs) -> object:
        calls["stt"].append((model, kwargs))
        return object()

    stt_utils.load = load
    tts_pkg = types.ModuleType("mlx_audio.tts")
    tts_pkg.__path__ = []  # type: ignore[attr-defined]
    tts_utils = types.ModuleType("mlx_audio.tts.utils")

    def load_model(model: str, **kwargs) -> object:
        calls["tts"].append((model, kwargs))
        return object()

    tts_utils.load_model = load_model
    for name, module in {
        "mlx_audio": mlx_audio,
        "mlx_audio.stt": stt_pkg,
        "mlx_audio.stt.utils": stt_utils,
        "mlx_audio.tts": tts_pkg,
        "mlx_audio.tts.utils": tts_utils,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return calls


def test_onnx_parakeet_pins_revision_for_default_model(tmp_path, monkeypatch) -> None:
    calls = _install_fake_onnx_asr(monkeypatch)
    engine = create_stt_engine(
        Settings(stt_engine="onnx", model_cache_dir=tmp_path, stt_revision="f" * 40)
    )

    engine._load()

    assert calls == [
        (
            ONNX_PARAKEET_MODEL,
            {
                "providers": ["CPUExecutionProvider"],
                "revision": "f" * 40,
            },
        )
    ]


@pytest.mark.parametrize("custom_model", ["/tmp/local-parakeet", "other/parakeet"])
def test_onnx_parakeet_leaves_custom_model_revision_alone(
    tmp_path, monkeypatch, custom_model
) -> None:
    calls = _install_fake_onnx_asr(monkeypatch)
    engine = create_stt_engine(
        Settings(
            stt_engine="onnx",
            model_cache_dir=tmp_path,
            stt_model=custom_model,
            stt_revision="f" * 40,
        )
    )

    engine._load()

    assert calls == [(custom_model, {"providers": ["CPUExecutionProvider"]})]


def test_mlx_parakeet_pins_revision_for_default_model(monkeypatch) -> None:
    calls = _install_fake_mlx_audio(monkeypatch)
    engine = create_stt_engine(Settings(stt_engine="mlx", stt_mlx_revision="0" * 40))

    engine._load()

    assert calls["stt"] == [(MLX_PARAKEET_MODEL, {"revision": "0" * 40})]


@pytest.mark.parametrize("custom_model", ["/tmp/local-parakeet", "other/parakeet"])
def test_mlx_parakeet_leaves_custom_model_revision_alone(monkeypatch, custom_model) -> None:
    calls = _install_fake_mlx_audio(monkeypatch)
    engine = create_stt_engine(
        Settings(
            stt_engine="mlx",
            stt_model=custom_model,
            stt_mlx_revision="0" * 40,
        )
    )

    engine._load()

    assert calls["stt"] == [(custom_model, {})]


def test_mlx_kokoro_pins_revision_for_default_model(monkeypatch) -> None:
    calls = _install_fake_mlx_audio(monkeypatch)
    engine = create_tts_engine(Settings(tts_engine="mlx", tts_mlx_revision="1" * 40))

    engine._load()

    assert calls["tts"] == [(MLX_KOKORO_MODEL, {"revision": "1" * 40})]


@pytest.mark.parametrize("custom_model", ["/tmp/local-kokoro", "other/kokoro"])
def test_mlx_kokoro_leaves_custom_model_revision_alone(monkeypatch, custom_model) -> None:
    calls = _install_fake_mlx_audio(monkeypatch)
    engine = create_tts_engine(
        Settings(
            tts_engine="mlx",
            tts_model=custom_model,
            tts_mlx_revision="1" * 40,
        )
    )

    engine._load()

    assert calls["tts"] == [(custom_model, {})]


def test_fake_engine_selection_is_unchanged_with_pinned_settings() -> None:
    settings = Settings(stt_engine="fake", tts_engine="fake")
    assert isinstance(create_stt_engine(settings), FakeSTTEngine)
    assert isinstance(create_tts_engine(settings), FakeTTSEngine)
