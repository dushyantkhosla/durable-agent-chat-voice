from __future__ import annotations

import numpy as np

from voice_gateway.audio_vad import (
    FRAME_BYTES,
    FRAME_SAMPLES,
    FakeVad,
    VadConfig,
    VadSegmenter,
    float32_to_pcm16le,
    pcm16le_to_float32,
)


def frame(tag: int) -> bytes:
    return bytes([tag & 0xFF]) * FRAME_BYTES


def test_pcm_round_trip_preserves_waveform() -> None:
    samples = np.sin(np.linspace(0, 8 * np.pi, FRAME_SAMPLES, dtype=np.float32)) * 0.5
    pcm = float32_to_pcm16le(samples)
    assert len(pcm) == FRAME_BYTES
    restored = pcm16le_to_float32(pcm)
    assert np.max(np.abs(restored - samples)) < 1e-4


def test_onset_requires_confirmation_and_includes_pre_roll() -> None:
    vad = VadSegmenter()
    for _ in range(8):
        assert vad.process(0.0, frame(1)) == []
    events = []
    for i in range(4):
        events.extend(vad.process(0.9, frame(10 + i)))
    assert [e.kind for e in events] == ["speech_start"]
    assert vad.speaking is True
    # One pre-roll frame + four onset frames are retained.
    assert vad._utterance[:FRAME_BYTES] == frame(1)  # noqa: SLF001


def test_short_noise_does_not_trigger_speech() -> None:
    vad = VadSegmenter()
    assert vad.process(0.9, frame(1)) == []
    assert vad.process(0.9, frame(2)) == []
    assert vad.process(0.1, frame(3)) == []
    assert vad.speaking is False


def test_silence_hangover_ends_utterance_with_audio() -> None:
    vad = VadSegmenter(VadConfig(min_speech_ms=64, min_silence_ms=160, pre_roll_ms=64))
    events = []
    for i in range(2):
        events.extend(vad.process(0.9, frame(20 + i)))
    assert [e.kind for e in events] == ["speech_start"]
    for i in range(4):
        assert vad.process(0.1, frame(30 + i)) == []
    events = vad.process(0.1, frame(99))
    assert [e.kind for e in events] == ["speech_end"]
    audio = events[0].audio
    # 4 hangover frames + the 5th that fired the end, plus the two speech frames.
    assert audio is not None and len(audio) == 7 * FRAME_BYTES
    assert vad.speaking is False


def test_single_utterance_and_multiple_utterances() -> None:
    vad = VadSegmenter(VadConfig(min_speech_ms=64, min_silence_ms=96, pre_roll_ms=32))
    starts = 0
    ends = 0
    for value in ([0.9] * 2 + [0.1] * 4) * 2:
        for event in vad.process(value, frame(int(value * 10))):
            starts += event.kind == "speech_start"
            ends += event.kind == "speech_end"
    assert starts == 2
    assert ends == 2


def test_force_end_finishes_speaking_utterance() -> None:
    vad = VadSegmenter(VadConfig(min_speech_ms=64, min_silence_ms=1000, pre_roll_ms=32))
    for i in range(3):
        vad.process(0.9, frame(5 + i))
    events = vad.force_end()
    assert [e.kind for e in events] == ["speech_end"]
    assert events[0].audio == frame(5) + frame(6) + frame(7)
    assert vad.force_end() == []


def test_force_end_accepts_a_brief_word_captured_before_confirmation() -> None:
    vad = VadSegmenter(VadConfig(min_speech_ms=128, min_silence_ms=1000, pre_roll_ms=96))
    vad.process(0.9, frame(1))
    vad.process(0.9, frame(2))
    events = vad.force_end()
    assert [e.kind for e in events] == ["speech_start", "speech_end"]
    assert events[1].audio is not None
    assert events[1].audio.endswith(frame(1) + frame(2))


def test_maximum_utterance_length_forces_end() -> None:
    vad = VadSegmenter(VadConfig(min_speech_ms=32, min_silence_ms=1000, pre_roll_ms=32, max_speech_s=0.128))
    saw_end = False
    for _ in range(10):
        for event in vad.process(0.9, frame(7)):
            if event.kind == "speech_end":
                saw_end = True
                assert event.audio is not None
                assert len(event.audio) == 4 * FRAME_BYTES
    assert saw_end


def test_fake_vad_separates_loud_and_silent_frames() -> None:
    vad = FakeVad()
    silence = b"\x00\x00" * FRAME_SAMPLES
    loud = np.full(FRAME_SAMPLES, 0.25, dtype=np.float32)
    assert vad.probability(silence) < 0.1
    assert vad.probability(float32_to_pcm16le(loud)) > 0.9


def test_push_to_talk_ignores_silence_hangover_until_force_end() -> None:
    vad = VadSegmenter(
        VadConfig(min_speech_ms=64, min_silence_ms=96, pre_roll_ms=32), end_on_silence=False
    )
    events = []
    for i in range(2):
        events.extend(vad.process(0.9, frame(10 + i)))
    assert [e.kind for e in events] == ["speech_start"]
    for i in range(10):
        assert vad.process(0.1, frame(40 + i)) == []
    assert vad.speaking is True
    events = vad.force_end()
    assert [e.kind for e in events] == ["speech_end"]
    assert events[0].audio is not None
    assert len(events[0].audio) == 12 * FRAME_BYTES
    assert events[0].audio.endswith(frame(49))
