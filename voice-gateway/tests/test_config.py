from __future__ import annotations

import logging

from voice_gateway.config import Settings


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


def test_valid_numeric_env_values_behave_as_before(monkeypatch, caplog):
    monkeypatch.setenv("VOICE_GATEWAY_PORT", "9001")
    monkeypatch.setenv("VAD_THRESHOLD", "0.7")
    with caplog.at_level(logging.WARNING, logger="voice_gateway.config"):
        settings = Settings.from_env()
    assert settings.port == 9001
    assert settings.vad_threshold == 0.7
    assert not caplog.records
