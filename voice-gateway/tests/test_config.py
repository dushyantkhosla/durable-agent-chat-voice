from __future__ import annotations

import logging

import pytest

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


def test_stt_and_mlx_revisions_are_pinned_by_default() -> None:
    settings = Settings()
    assert settings.stt_revision == "12905fe4f1766394867ef901b8ef4673a1f4fe2b"
    assert settings.stt_mlx_revision == "ed2b7e8c15f9aaa0b5772e2efb986255eaef7e15"
    assert settings.tts_mlx_revision == "a71e4d38b236d968966a2002c4c895dbd12b1c3c"


def test_stt_and_mlx_revisions_can_be_overridden_from_env(monkeypatch) -> None:
    monkeypatch.setenv("STT_REVISION", "c" * 40)
    monkeypatch.setenv("STT_MLX_REVISION", "d" * 40)
    monkeypatch.setenv("TTS_MLX_REVISION", "e" * 40)
    settings = Settings.from_env()
    assert settings.stt_revision == "c" * 40
    assert settings.stt_mlx_revision == "d" * 40
    assert settings.tts_mlx_revision == "e" * 40


def test_token_is_read_from_canonical_pwa_auth_token(monkeypatch) -> None:
    monkeypatch.setenv("PWA_AUTH_TOKEN", "canonical-token")
    monkeypatch.delenv("PI_DURABLE_TOKEN", raising=False)
    assert Settings.from_env().pi_durable_token == "canonical-token"


def test_token_keeps_legacy_pi_durable_token_as_fallback_alias(monkeypatch) -> None:
    monkeypatch.delenv("PWA_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("PI_DURABLE_TOKEN", "legacy-token")
    assert Settings.from_env().pi_durable_token == "legacy-token"


def test_canonical_token_wins_when_both_variables_differ(monkeypatch) -> None:
    monkeypatch.setenv("PWA_AUTH_TOKEN", "canonical-token")
    monkeypatch.setenv("PI_DURABLE_TOKEN", "legacy-token")
    assert Settings.from_env().pi_durable_token == "canonical-token"


def test_empty_canonical_token_falls_back_to_legacy_alias(monkeypatch) -> None:
    monkeypatch.setenv("PWA_AUTH_TOKEN", "")
    monkeypatch.setenv("PI_DURABLE_TOKEN", "legacy-token")
    assert Settings.from_env().pi_durable_token == "legacy-token"


def test_token_is_empty_when_neither_variable_is_set(monkeypatch) -> None:
    monkeypatch.delenv("PWA_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("PI_DURABLE_TOKEN", raising=False)
    assert Settings.from_env().pi_durable_token == ""


def test_invalid_int_env_logs_warning_naming_variable(monkeypatch, caplog):
    monkeypatch.setenv("VOICE_GATEWAY_PORT", "not-a-port")
    with caplog.at_level(logging.WARNING, logger="voice_gateway.config"):
        settings = Settings.from_env()
    assert settings.port == 8000
    assert any(
        "VOICE_GATEWAY_PORT" in record.getMessage()
        and "not-a-port" in record.getMessage()
        and "8000" in record.getMessage()
        for record in caplog.records
    )


def test_invalid_float_env_logs_warning_naming_variable(monkeypatch, caplog):
    monkeypatch.setenv("VAD_THRESHOLD", "banana")
    with caplog.at_level(logging.WARNING, logger="voice_gateway.config"):
        settings = Settings.from_env()
    assert settings.vad_threshold == 0.5
    assert any(
        "VAD_THRESHOLD" in record.getMessage()
        and "banana" in record.getMessage()
        and "0.5" in record.getMessage()
        for record in caplog.records
    )


def test_rate_settings_are_not_configurable(monkeypatch) -> None:
    monkeypatch.setenv("INPUT_SAMPLE_RATE", "8000")
    monkeypatch.setenv("OUTPUT_SAMPLE_RATE", "48000")
    settings = Settings.from_env()
    assert not hasattr(settings, "input_sample_rate")
    assert not hasattr(settings, "output_sample_rate")
    with pytest.raises(TypeError):
        Settings(input_sample_rate=16000)
    with pytest.raises(TypeError):
        Settings(output_sample_rate=24000)


def test_out_of_range_sample_rate_env_is_ignored(monkeypatch) -> None:
    monkeypatch.setenv("INPUT_SAMPLE_RATE", "1")
    monkeypatch.setenv("OUTPUT_SAMPLE_RATE", "not-a-number")
    settings = Settings.from_env()
    assert settings.port == 8000


def test_valid_numeric_env_values_behave_as_before(monkeypatch, caplog):
    monkeypatch.setenv("VOICE_GATEWAY_PORT", "9001")
    monkeypatch.setenv("VAD_THRESHOLD", "0.7")
    with caplog.at_level(logging.WARNING, logger="voice_gateway.config"):
        settings = Settings.from_env()
    assert settings.port == 9001
    assert settings.vad_threshold == 0.7
    assert not caplog.records
