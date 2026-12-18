from __future__ import annotations

import sys
import types

import pytest

from voice_gateway.config import Settings
from voice_gateway.tts import OnnxKokoroTTS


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
