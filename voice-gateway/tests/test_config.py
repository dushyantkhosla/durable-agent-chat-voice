from __future__ import annotations

from voice_gateway.config import Settings


def test_tts_onnx_checksums_are_pinned_by_default() -> None:
    settings = Settings()
    assert (
        settings.tts_onnx_model_sha256
        == "beb0d1848dee9a49da392cc3df26958d46cfa35d321edf434f52949153f0df3a"
    )
    assert (
        settings.tts_onnx_voices_sha256
        == "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"
    )


def test_tts_onnx_checksums_can_be_overridden_from_env(monkeypatch) -> None:
    monkeypatch.setenv("TTS_ONNX_MODEL_SHA256", "a" * 64)
    monkeypatch.setenv("TTS_ONNX_VOICES_SHA256", "b" * 64)
    settings = Settings.from_env()
    assert settings.tts_onnx_model_sha256 == "a" * 64
    assert settings.tts_onnx_voices_sha256 == "b" * 64
