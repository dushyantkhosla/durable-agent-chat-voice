from __future__ import annotations

import pytest

from voice_gateway.audio_vad import FRAME_BYTES
from voice_gateway.protocol import MAX_AUDIO_FRAME_BYTES, PcmFramer


def test_pcm_framer_preserves_odd_byte_split_across_chunks() -> None:
    pcm = bytes((i * 31 + 7) % 256 for i in range(FRAME_BYTES * 2 + 5))
    framer = PcmFramer()
    frames: list[bytes] = []
    frames.extend(framer.feed(pcm[:1]))
    frames.extend(framer.feed(pcm[1:2]))
    frames.extend(framer.feed(pcm[2 : FRAME_BYTES + 3]))
    frames.extend(framer.feed(pcm[FRAME_BYTES + 3 :]))

    expected = [pcm[i : i + FRAME_BYTES] for i in range(0, FRAME_BYTES * 2, FRAME_BYTES)]
    assert frames == expected

    # The dangling 5-byte odd remainder survives until the next chunk completes it.
    tail = b"\xaa" * (FRAME_BYTES - 5)
    assert framer.feed(tail) == [pcm[FRAME_BYTES * 2 :] + tail]


def test_pcm_framer_splits_multi_frame_chunk_and_retains_partial() -> None:
    pcm = bytes((i * 7 + 3) % 256 for i in range(FRAME_BYTES * 3 + 9))
    framer = PcmFramer()
    frames = framer.feed(pcm)

    assert frames == [
        pcm[0:FRAME_BYTES],
        pcm[FRAME_BYTES : 2 * FRAME_BYTES],
        pcm[2 * FRAME_BYTES : 3 * FRAME_BYTES],
    ]

    rest = b"\x55" * (FRAME_BYTES - 9)
    assert framer.feed(rest) == [pcm[3 * FRAME_BYTES :] + rest]


def test_pcm_framer_rejects_oversized_audio_frame() -> None:
    framer = PcmFramer()
    with pytest.raises(ValueError):
        framer.feed(b"\x00" * (MAX_AUDIO_FRAME_BYTES + 1))

    # The rejected frame is not buffered; the framer remains usable.
    frame = bytes([7]) * FRAME_BYTES
    assert framer.feed(frame) == [frame]
