from __future__ import annotations

import pytest

from voice_gateway.downloads import ensure_cached_file

MODEL_BYTES = b"pinned model weights"
MODEL_SHA = "48021633a2dcbb67c7fa2a3bc1bd8476c2bb864a37b54bdf00411f3183884998"
VOICES_BYTES = b"pinned voices"
VOICES_SHA = "717d16bb624c9344e6d867290f726084af94fecd789e289093702d27d2f09cfa"


def source_file(tmp_path, name: str, content: bytes):
    path = tmp_path / name
    path.write_bytes(content)
    return path


def test_fresh_download_verifies_checksum_and_caches(tmp_path) -> None:
    source = source_file(tmp_path, "source.onnx", MODEL_BYTES)
    dest = tmp_path / "cache" / "model.onnx"

    result = ensure_cached_file(source.as_uri(), dest, sha256=MODEL_SHA)

    assert result == dest
    assert dest.read_bytes() == MODEL_BYTES


def test_valid_cached_file_is_reused_without_downloading(tmp_path) -> None:
    dest = tmp_path / "model.onnx"
    dest.write_bytes(MODEL_BYTES)

    result = ensure_cached_file((tmp_path / "missing.onnx").as_uri(), dest, sha256=MODEL_SHA)

    assert result == dest
    assert dest.read_bytes() == MODEL_BYTES


def test_tampered_cached_file_is_replaced(tmp_path) -> None:
    source = source_file(tmp_path, "source.bin", VOICES_BYTES)
    dest = tmp_path / "voices.bin"
    dest.write_bytes(b"tampered")

    result = ensure_cached_file(source.as_uri(), dest, sha256=VOICES_SHA)

    assert result == dest
    assert dest.read_bytes() == VOICES_BYTES


def test_bad_download_checksum_raises_and_leaves_no_destination(tmp_path) -> None:
    source = source_file(tmp_path, "source.onnx", b"wrong bytes")
    dest = tmp_path / "model.onnx"

    with pytest.raises(RuntimeError, match="checksum mismatch") as excinfo:
        ensure_cached_file(source.as_uri(), dest, sha256=MODEL_SHA, label="Kokoro ONNX model")

    assert "Kokoro ONNX model" in str(excinfo.value)
    assert not dest.exists()
    assert list(tmp_path.glob("*.part-*")) == []


def test_tampered_cache_with_bad_download_rejects_and_removes_file(tmp_path) -> None:
    source = source_file(tmp_path, "source.onnx", b"wrong bytes")
    dest = tmp_path / "model.onnx"
    dest.write_bytes(b"tampered")

    with pytest.raises(RuntimeError, match="checksum mismatch"):
        ensure_cached_file(source.as_uri(), dest, sha256=MODEL_SHA)

    assert not dest.exists()
