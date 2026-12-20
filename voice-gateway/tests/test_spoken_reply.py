from __future__ import annotations

from voice_gateway.spoken_reply import (
    VOICE_DETAIL_MARKER,
    ContinuationPoint,
    SpokenReplyStream,
    WrittenAnswerPlayback,
    is_stop_phrase,
    segment_written_answer,
)
from voice_gateway.text_sanitizer import CODE_BLOCK_PHRASE


def test_stream_speaks_sanitized_gist_and_stores_detail_silently() -> None:
    raw = (
        "I fixed the parser. The tests now pass.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "I changed `/workspace/parser.py` and added a regression test. "
        "See https://example.com/build for logs."
    )
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()

    assert [item.text for item in spoken] == [
        "I fixed the parser.",
        "The tests now pass.",
    ]
    assert all(item.section == "gist" for item in spoken)
    assert stream.raw_text == raw
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset == raw.index("I changed")
    assert "regression test" not in " ".join(item.text for item in spoken)
    assert VOICE_DETAIL_MARKER not in " ".join(item.text for item in spoken)
    assert ContinuationPoint(offset=raw.index("I changed"), section="detail").offset == raw.index("I changed")


def test_marker_split_across_deltas_is_held_and_never_spoken() -> None:
    parts = [
        "The fix is in.\n[[voice-",
        "detail",
        "]]\n",
        "The detail sentence starts here. More detail follows.",
    ]
    stream = SpokenReplyStream()
    spoken = []
    for part in parts:
        spoken.extend(stream.feed(part))
    spoken.extend(stream.flush())
    raw = "".join(parts)

    assert [item.text for item in spoken] == ["The fix is in."]
    assert stream.marker_seen is True
    assert stream.raw_text == raw
    assert stream.detail_continuation_offset == raw.index("The detail sentence")
    assert VOICE_DETAIL_MARKER not in " ".join(item.text for item in spoken)
    assert "More detail" not in " ".join(item.text for item in spoken)


def test_marker_inside_fenced_code_is_not_a_boundary() -> None:
    raw = (
        "Before the code.\n"
        "```markdown\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "still code\n"
        "```\n"
        "After the code.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail text."
    )
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()

    assert [item.text for item in spoken] == ["Before the code.", CODE_BLOCK_PHRASE, "After the code."]
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset == raw.index("Detail text.")
    assert all(item.section == "gist" for item in spoken)


def test_stray_voice_tag_line_is_hidden_without_being_a_boundary() -> None:
    parts = ["[[voice", "]]\nGist here.\n", f"{VOICE_DETAIL_MARKER}\n", "[[voice]]\nDetail here."]
    raw = "".join(parts)
    stream = SpokenReplyStream()
    spoken = []
    for part in parts:
        spoken.extend(stream.feed(part))
    spoken.extend(stream.flush())
    assert [s.text for s in spoken] == ["Gist here."]
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset == raw.index("Detail here.")
    assert all("[[voice" not in s.text for s in stream.sentences)
    assert all("[[voice" not in raw[s.raw_start : s.raw_end] for s in stream.sentences)
    assert [s.text for s in segment_written_answer(raw)] == ["Gist here.", "Detail here."]


def test_written_answer_playback_hides_stray_voice_tag_lines() -> None:
    raw = f"[[voice]]\nGist here.\n{VOICE_DETAIL_MARKER}\n[[voice]]\nDetail here."
    start = raw.index("Detail here.")
    playback = WrittenAnswerPlayback(raw, start=start, section="detail")
    spoken = playback.start() + playback.flush()
    assert [s.text for s in spoken] == ["Detail here."]
    assert all("[[voice" not in s.text for s in spoken)


def test_marker_inside_fence_in_detail_is_code_content_not_boundary() -> None:
    raw = (
        "Gist here.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail before code.\n"
        "```text\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "code line\n"
        "```\n"
        "Detail after code."
    )
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [s.text for s in spoken] == ["Gist here."]
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset == raw.index("Detail before code.")
    detail = [s for s in stream.sentences if s.section == "detail"]
    assert [s.text for s in detail] == [
        "Detail before code.",
        CODE_BLOCK_PHRASE,
        "Detail after code.",
    ]


def test_marker_inside_unclosed_fence_in_gist_is_not_a_boundary() -> None:
    raw = "Before.\n```\n" f"{VOICE_DETAIL_MARKER}\n" "still code without closing fence"
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [s.text for s in spoken] == ["Before.", CODE_BLOCK_PHRASE]
    assert stream.marker_seen is False
    assert stream.detail_continuation_offset is None


def test_marker_inside_unclosed_fence_in_detail_is_ignored() -> None:
    raw = (
        "Gist here.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail intro.\n"
        "```\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "still code without closing fence"
    )
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [s.text for s in spoken] == ["Gist here."]
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset == raw.index("Detail intro.")
    detail = [s for s in stream.sentences if s.section == "detail"]
    assert [s.text for s in detail] == ["Detail intro.", CODE_BLOCK_PHRASE]


def test_whitespace_only_gist_falls_back_to_detail() -> None:
    raw = f"  \n\n\t\n  {VOICE_DETAIL_MARKER}  \nDetail one. Detail two."
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [s.text for s in spoken] == ["Detail one.", "Detail two."]
    assert all(s.section == "detail" for s in spoken)
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset is None
    assert all(VOICE_DETAIL_MARKER not in s.text for s in stream.sentences)


def test_whitespace_only_detail_after_marker_has_no_continuation_point() -> None:
    raw = f"Gist here.\n{VOICE_DETAIL_MARKER}\n   \n\t\n"
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [s.text for s in spoken] == ["Gist here."]
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset is None
    assert all(VOICE_DETAIL_MARKER not in s.text for s in stream.sentences)


def test_split_full_marker_at_end_of_run_is_still_a_boundary() -> None:
    parts = ["Gist here.\n[[voice-", "detail]]"]
    stream = SpokenReplyStream()
    spoken = []
    for part in parts:
        spoken.extend(stream.feed(part))
    spoken.extend(stream.flush())
    assert [s.text for s in spoken] == ["Gist here."]
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset is None
    assert all("[[voice" not in s.text for s in stream.sentences)


def test_later_split_marker_at_end_of_detail_is_dropped_hidden() -> None:
    parts = ["Gist.\n", f"{VOICE_DETAIL_MARKER}\n", "Detail one.\n[[voice-", "det"]
    raw = "".join(parts)
    stream = SpokenReplyStream()
    spoken = []
    for part in parts:
        spoken.extend(stream.feed(part))
    spoken.extend(stream.flush())
    assert [s.text for s in spoken] == ["Gist."]
    detail = [s for s in stream.sentences if s.section == "detail"]
    assert [s.text for s in detail] == ["Detail one."]
    assert all("[[voice" not in s.text for s in stream.sentences)
    assert all("[[voice" not in raw[s.raw_start : s.raw_end] for s in stream.sentences)


def test_first_marker_wins_and_later_marker_lines_are_hidden_from_sentence_map() -> None:
    raw = (
        "Gist one. Gist two.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail one.\n"
        f"  {VOICE_DETAIL_MARKER}  \n"
        "Detail two.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail three."
    )
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [s.text for s in spoken] == ["Gist one.", "Gist two."]
    assert all(s.section == "gist" for s in spoken)
    detail = [s for s in stream.sentences if s.section == "detail"]
    assert [s.text for s in detail] == ["Detail one.", "Detail two.", "Detail three."]
    assert all(VOICE_DETAIL_MARKER not in s.text for s in stream.sentences)
    assert stream.detail_continuation_offset == raw.index("Detail one.")


def test_reply_with_only_a_fenced_marker_is_markerless() -> None:
    raw = (
        "Before.\n"
        "```\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "```\n"
        "After."
    )
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [item.text for item in spoken] == ["Before.", CODE_BLOCK_PHRASE, "After."]
    assert stream.marker_seen is False
    assert stream.detail_continuation_offset is None


def test_trailing_partial_marker_is_dropped_never_spoken() -> None:
    stream = SpokenReplyStream()
    spoken = stream.feed("All done here.\n[[voice-det") + stream.flush()
    assert [item.text for item in spoken] == ["All done here."]
    assert stream.marker_seen is False
    assert all("[[" not in item.text for item in spoken)


def test_trailing_full_marker_line_at_end_of_run_is_boundary() -> None:
    raw = f"All done here.\n{VOICE_DETAIL_MARKER}"
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [item.text for item in spoken] == ["All done here."]
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset is None
    assert all("[[" not in item.text for item in spoken)


def test_marker_at_start_falls_back_to_detail_across_deltas() -> None:
    parts = [
        f"{VOICE_DETAIL_MARKER}\nFirst detail ",
        "sentence. Second ",
        "detail sentence.",
    ]
    stream = SpokenReplyStream()
    spoken = []
    for part in parts:
        spoken.extend(stream.feed(part))
    spoken.extend(stream.flush())
    assert [item.text for item in spoken] == ["First detail sentence.", "Second detail sentence."]
    assert all(item.section == "detail" for item in spoken)
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset is None


def test_marker_split_inside_split_fence_is_still_code_content() -> None:
    parts = ["Before.\n``", "`\n[[voice-", "detail]]\ncode\n```\nAfter."]
    raw = "".join(parts)
    stream = SpokenReplyStream()
    spoken = []
    for part in parts:
        spoken.extend(stream.feed(part))
    spoken.extend(stream.flush())
    assert [item.text for item in spoken] == ["Before.", CODE_BLOCK_PHRASE, "After."]
    assert stream.marker_seen is False
    assert stream.raw_text == raw


def test_crlf_marker_line_is_a_boundary() -> None:
    raw = f"Spoken gist here.\r\n  {VOICE_DETAIL_MARKER}  \r\nDetail sentence here."
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [item.text for item in spoken] == ["Spoken gist here."]
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset == raw.index("Detail sentence")


def test_later_marker_lines_hidden_in_empty_gist_fallback() -> None:
    raw = (
        f"{VOICE_DETAIL_MARKER}\n"
        "First detail sentence.\n"
        f"  {VOICE_DETAIL_MARKER}  \n"
        "Second detail sentence."
    )
    stream = SpokenReplyStream()
    spoken = stream.feed(raw) + stream.flush()
    assert [item.text for item in spoken] == ["First detail sentence.", "Second detail sentence."]
    assert all(item.section == "detail" for item in spoken)
    assert stream.marker_seen is True
    assert stream.detail_continuation_offset is None
    assert all(VOICE_DETAIL_MARKER not in item.text for item in spoken)


def test_continuation_phrase_recognises_short_resume_triggers() -> None:
    from voice_gateway.spoken_reply import is_continuation_phrase

    for phrase in [
        "go on",
        "Go on.",
        "  please go on  ",
        "go on please",
        "continue",
        "continue please",
        "Keep reading!",
        "what else",
        "what else?",
        "keep going",
        "carry on",
        "go ahead",
    ]:
        assert is_continuation_phrase(phrase), phrase

    for phrase in [
        "",
        "go on to the next section",
        "explain that term",
        "what else does the parser do?",
        "continue explaining the bug",
        "yes",
        "stop",
    ]:
        assert not is_continuation_phrase(phrase), phrase


def test_written_answer_playback_resumes_exact_stored_detail_sentence() -> None:
    from voice_gateway.spoken_reply import WrittenAnswerPlayback

    raw = (
        "The fix is in. Tests pass.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "First detail sentence. Second detail sentence with `code`."
    )
    start = raw.index("Second detail sentence")
    playback = WrittenAnswerPlayback(raw, start=start, section="detail")
    spoken = playback.start() + playback.flush()

    assert [item.text for item in spoken] == ["Second detail sentence with code."]
    assert spoken[0].raw_start == start
    assert spoken[0].section == "detail"
    assert all(VOICE_DETAIL_MARKER not in item.text for item in spoken)


def test_written_answer_playback_finishes_gist_before_reading_detail() -> None:
    from voice_gateway.spoken_reply import WrittenAnswerPlayback

    raw = (
        "First gist sentence. Second gist sentence.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail sentence."
    )
    start = raw.index("Second gist sentence")
    playback = WrittenAnswerPlayback(raw, start=start, section="gist")
    spoken = playback.start() + playback.flush()

    assert [item.text for item in spoken] == ["Second gist sentence.", "Detail sentence."]
    assert [item.section for item in spoken] == ["gist", "detail"]
    assert spoken[0].raw_start == start
    assert spoken[1].raw_start == raw.index("Detail sentence")


def test_written_answer_playback_hides_later_markers_and_ignores_fenced_ones() -> None:
    from voice_gateway.spoken_reply import WrittenAnswerPlayback

    raw = (
        "Gist.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail before code.\n"
        "```text\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "```\n"
        "Detail after code.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Hidden repeat."
    )
    start = raw.index("Detail before code")
    playback = WrittenAnswerPlayback(raw, start=start, section="detail")
    spoken = playback.start() + playback.flush()

    joined = " ".join(item.text for item in spoken)
    assert [item.text for item in spoken] == [
        "Detail before code.",
        CODE_BLOCK_PHRASE,
        "Detail after code.",
        "Hidden repeat.",
    ]
    assert VOICE_DETAIL_MARKER not in joined
    assert all(item.section == "detail" for item in spoken)


def test_written_answer_playback_streams_new_detail_sentences_as_they_arrive() -> None:
    from voice_gateway.spoken_reply import WrittenAnswerPlayback

    raw = f"Gist.\n{VOICE_DETAIL_MARKER}\nFirst detail sentence. Sec"
    start = raw.index("First detail sentence")
    playback = WrittenAnswerPlayback(raw, start=start, section="detail")
    spoken = playback.start()
    assert [item.text for item in spoken] == ["First detail sentence."]

    spoken.extend(playback.feed_delta("ond detail sentence arrives. Third "))
    assert [item.text for item in spoken] == [
        "First detail sentence.",
        "Second detail sentence arrives.",
    ]

    spoken.extend(playback.feed_delta("detail sentence completes."))
    spoken.extend(playback.flush())
    assert [item.text for item in spoken] == [
        "First detail sentence.",
        "Second detail sentence arrives.",
        "Third detail sentence completes.",
    ]
    assert all(item.section == "detail" for item in spoken)


def test_sentence_map_covers_gist_and_silent_detail_with_stable_ids() -> None:
    raw = (
        "The fix is in. Tests pass.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "I changed `/workspace/parser.py`. "
        "The detail mentions https://example.com/build and ends here."
    )
    stream = SpokenReplyStream()
    spoken = []
    for part in [
        "The fix is in. Tests ",
        "pass.\n",
        f"{VOICE_DETAIL_MARKER}\n",
        "I changed `/workspace/parser.py`. ",
        "The detail mentions https://example.com/build and ends here.",
    ]:
        spoken.extend(stream.feed(part))
        if "I changed" in part:
            first_ids = {s.text: s.id for s in stream.sentences}
    spoken.extend(stream.flush())

    assert [s.text for s in spoken] == ["The fix is in.", "Tests pass."]
    assert [s.id for s in stream.sentences] == list(range(len(stream.sentences)))
    assert [s.section for s in stream.sentences] == ["gist", "gist", "detail", "detail"]
    assert [s.text for s in stream.sentences[:2]] == ["The fix is in.", "Tests pass."]
    detail = stream.sentences[2:]
    assert raw[detail[0].raw_start : detail[0].raw_end] == "I changed `/workspace/parser.py`."
    assert raw[detail[1].raw_start : detail[1].raw_end] == (
        "The detail mentions https://example.com/build and ends here."
    )
    assert "/workspace/parser.py" not in detail[0].text
    assert "https://" not in detail[1].text
    assert all(VOICE_DETAIL_MARKER not in s.text for s in stream.sentences)
    assert all(
        stream.sentences[i].id == first_ids[s.text]
        for i, s in enumerate(stream.sentences)
        if s.text in first_ids
    )


def test_detail_sentence_map_hides_split_later_markers() -> None:
    parts = [
        "Gist here.\n[[voice-",
        "detail]]\nFirst detail sentence.\n[[voice-det",
        "ail]]\nSecond detail sentence.",
    ]
    raw = "".join(parts)
    stream = SpokenReplyStream()
    spoken = []
    for part in parts:
        spoken.extend(stream.feed(part))
    spoken.extend(stream.flush())

    assert [s.text for s in spoken] == ["Gist here."]
    detail = [s for s in stream.sentences if s.section == "detail"]
    assert [s.text for s in detail] == ["First detail sentence.", "Second detail sentence."]
    assert raw[detail[0].raw_start : detail[0].raw_end] == "First detail sentence."
    assert raw[detail[1].raw_start : detail[1].raw_end] == "Second detail sentence."
    assert all(VOICE_DETAIL_MARKER not in s.text for s in stream.sentences)


def test_empty_gist_fallback_detail_sentences_are_recorded_with_ids() -> None:
    stream = SpokenReplyStream()
    spoken = stream.feed(f"{VOICE_DETAIL_MARKER}\nDetail one. Detail two.") + stream.flush()
    assert [s.text for s in spoken] == ["Detail one.", "Detail two."]
    assert [(s.id, s.section, s.text) for s in stream.sentences] == [
        (0, "detail", "Detail one."),
        (1, "detail", "Detail two."),
    ]


def test_stop_phrase_classifier_matches_short_pause_triggers_only() -> None:
    for phrase in ("stop", "Stop.", "please stop", "wait", "hold on", "pause", "pause please"):
        assert is_stop_phrase(phrase), phrase
    for phrase in (
        "stop the build",
        "wait what happened to the tests",
        "go on",
        "continue",
        "",
    ):
        assert not is_stop_phrase(phrase), phrase


def test_segment_written_answer_matches_live_stream_sentence_map() -> None:
    raw = (
        "First gist sentence. Second gist sentence.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail one. Detail two."
    )
    stream = SpokenReplyStream()
    stream.feed(raw)
    stream.flush()

    sentences = segment_written_answer(raw)

    assert [(s.id, s.section, s.text, s.raw_start, s.raw_end) for s in sentences] == [
        (s.id, s.section, s.text, s.raw_start, s.raw_end) for s in stream.sentences
    ]


def test_segment_written_answer_marker_first_matches_fallback_sentence_map() -> None:
    raw = f"{VOICE_DETAIL_MARKER}\nDetail one. Detail two."
    sentences = segment_written_answer(raw)
    assert [(s.id, s.section, s.text) for s in sentences] == [
        (0, "detail", "Detail one."),
        (1, "detail", "Detail two."),
    ]


def test_written_answer_playback_from_sentence_offset_replays_remaining() -> None:
    raw = (
        "Gist here.\n"
        f"{VOICE_DETAIL_MARKER}\n"
        "Detail one. Detail two. Detail three."
    )
    sentences = segment_written_answer(raw)
    start = sentences[2]  # Detail two.
    playback = WrittenAnswerPlayback(
        raw, start=start.raw_start, section=start.section
    )
    spoken = playback.start() + playback.flush()
    assert [s.text for s in spoken] == ["Detail two.", "Detail three."]
    assert spoken[0].raw_start == start.raw_start
    assert spoken[0].section == "detail"
