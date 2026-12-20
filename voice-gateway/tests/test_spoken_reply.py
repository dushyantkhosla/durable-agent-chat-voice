from __future__ import annotations

from voice_gateway.spoken_reply import (
    VOICE_DETAIL_MARKER,
    ContinuationPoint,
    SpokenReplyStream,
)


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
