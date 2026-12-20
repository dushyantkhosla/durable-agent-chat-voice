from __future__ import annotations

import json

import pytest

from voice_gateway.text_sanitizer import (
    CODE_BLOCK_PHRASE,
    JSON_PHRASE,
    SpeechTextChunker,
    sanitize_text,
)


def test_code_block_is_summarized_not_spoken() -> None:
    raw = "Here is the fix.\n```python\ndef secret_name():\n    return 42\n```\nIt works now."
    assert sanitize_text(raw) == f"Here is the fix. {CODE_BLOCK_PHRASE} It works now."


def test_inline_code_paths_urls_and_markdown_are_sanitized() -> None:
    raw = (
        "## Result\n"
        "**Done!** I saved the report to `/workspace/artifacts/q4 report.pdf` and "
        "logged an example at https://example.com/a/b.html?x=1. "
        "Use `remember` to keep it; see [the docs](https://example.com/docs)."
    )
    spoken = sanitize_text(raw)
    assert "##" not in spoken
    assert "**" not in spoken
    assert "/workspace" not in spoken
    assert "https://" not in spoken
    assert "q4 report.pdf" not in spoken
    assert "a file" in spoken
    assert "a link" in spoken
    assert "the docs" in spoken
    assert "remember" in spoken
    assert "Done!" in spoken


def test_error_class_names_in_prose_are_summarized_as_errors() -> None:
    spoken = sanitize_text("Python stops with a NameError before any data is read.")
    assert "NameError" not in spoken
    assert spoken == "Python stops with an error before any data is read."
    standalone = sanitize_text("Python raises TypeError on malformed input.")
    assert "TypeError" not in standalone
    assert standalone == "Python raises error on malformed input."


def test_inline_voice_tag_tokens_are_not_spoken() -> None:
    spoken = sanitize_text("Start [[voice]] then [[voice-detail]] end.")
    assert "[[" not in spoken
    assert "voice" not in spoken
    assert spoken == "Start then end."


def test_inline_code_commands_flags_and_multi_word_snippets_are_summarized() -> None:
    raw = "It is a thin wrapper around `wc -w` and stops on `-e` failures."
    spoken = sanitize_text(raw)
    assert "wc -w" not in spoken
    assert "-e" not in spoken
    assert spoken == (
        "It is a thin wrapper around a code reference and stops on a code reference failures."
    )


def test_bare_snake_case_code_identifiers_in_prose_are_not_spoken() -> None:
    raw = "The script calls load_rows before printing, and c_to_f returns the value."
    spoken = sanitize_text(raw)
    assert "load_rows" not in spoken
    assert "c_to_f" not in spoken
    assert spoken == "The script calls a code reference before printing, and a code reference returns the value."
    # Ordinary inline code words are still kept, as before.
    assert sanitize_text("Use `remember` to keep it.") == "Use remember to keep it."


def test_snake_case_inside_urls_and_paths_stays_summarized_as_artifact() -> None:
    assert (
        sanitize_text("See https://example.com/load_rows/parse_file for details.")
        == "See a link for details."
    )
    assert (
        sanitize_text("Saved to /workspace/load_rows/parse_file.py already.")
        == "Saved to a file already."
    )
    assert (
        sanitize_text("The payload is {\"user_name\": \"Ada\", \"ok\": true}.")
        == "The payload is that data."
    )
    assert (
        sanitize_text("Open /workspace/ValueError.py now.") == "Open a file now."
    )


def test_raw_json_is_summarized() -> None:
    payload = {"name": "Ada", "city": "Lisbon", "scores": [1.5, 2]}
    assert sanitize_text(json.dumps(payload)) == JSON_PHRASE
    inline = 'The result is {"name": "Ada. Lovelace", "ok": true} for now.'
    spoken = sanitize_text(inline)
    assert "Ada. Lovelace" not in spoken
    assert '"name"' not in spoken
    assert "data" in spoken


def test_empty_or_markup_only_text_is_not_spoken() -> None:
    assert sanitize_text("---\n\n```\ncode\n```\n") == CODE_BLOCK_PHRASE
    assert sanitize_text("   \n---\n") == ""


def test_chunker_splits_at_sentence_boundaries_across_deltas() -> None:
    chunker = SpeechTextChunker()
    assert chunker.feed("Hello there") == []
    assert chunker.feed(", world. How are ") == ["Hello there, world."]
    assert chunker.feed("you? I am") == ["How are you?"]
    assert chunker.flush() == ["I am"]


@pytest.mark.parametrize(
    "text",
    [
        "Dr. Smith went home. He slept.",
        "The value is 3.14 today! Really?",
        "Use e.g. this example. Then stop.",
        "Meet at 5 p.m. tomorrow. Bring tea.",
        "The U.S. team won. Everyone cheered.",
        "Read config.json before running. It matters.",
        "Is it ready?! Yes... absolutely.",
    ],
)
def test_chunker_handles_abbreviations_decimals_and_punctuation(text: str) -> None:
    chunker = SpeechTextChunker()
    out: list[str] = []
    for char in text:
        out.extend(chunker.feed(char))
    out.extend(chunker.flush())
    joined = " ".join(out)
    assert joined == sanitize_text(text)
    assert all(len(piece) > 3 for piece in out), out


def test_chunker_streams_code_fence_and_hides_code_content() -> None:
    chunker = SpeechTextChunker()
    pieces: list[str] = []
    parts = [
        "I can do that.\n```python\n",
        "def dangerous():\n    return 'Do not read this. Ever!'\n",
        "```\n",
        "The script is ready. Want me to run it?",
    ]
    for part in parts:
        pieces.extend(chunker.feed(part))
    pieces.extend(chunker.flush())
    assert pieces == [
        "I can do that.",
        CODE_BLOCK_PHRASE,
        "The script is ready.",
        "Want me to run it?",
    ]
    assert "dangerous" not in " ".join(pieces)


def test_chunker_handles_unterminated_code_fence_on_flush() -> None:
    chunker = SpeechTextChunker()
    pieces = chunker.feed("Look:\n```js\nconst x = 1. Never spoken.\n")
    pieces += chunker.flush()
    assert pieces == ["Look:", CODE_BLOCK_PHRASE]


def test_chunker_does_not_split_inside_inline_code_json_or_urls() -> None:
    chunker = SpeechTextChunker()
    pieces: list[str] = []
    for delta in [
        "The value is `a.b. c` and the payload ",
        '{"msg": "Hello. World!", "n": 1.5} ',
        "from https://example.com/a.b?x=1. ",
        "That is all.",
    ]:
        pieces.extend(chunker.feed(delta))
    pieces.extend(chunker.flush())
    assert all("a.b" not in p and "example.com" not in p and "World!" not in p for p in pieces)
    assert pieces[-1] == "That is all."
    assert any("a code reference" in p for p in pieces)
    assert any("data" in p for p in pieces)


def test_chunker_output_is_invariant_to_delta_splitting() -> None:
    raw = (
        "I've updated the file `/workspace/notes/plan.md`. "
        "First, check the **summary** at https://example.com/plan.v2. "
        "Then run `pytest`.\n"
        "```bash\npytest -q\n```\n"
        "Would you like me to continue?"
    )
    baseline_chunker = SpeechTextChunker()
    expected = baseline_chunker.feed(raw) + baseline_chunker.flush()

    for step in (1, 2, 3, 7, 13):
        chunker = SpeechTextChunker()
        got: list[str] = []
        for i in range(0, len(raw), step):
            got.extend(chunker.feed(raw[i : i + step]))
        got.extend(chunker.flush())
        assert got == expected, f"delta step {step}"


def test_long_sentence_is_bounded_and_prefers_clause_breaks() -> None:
    chunker = SpeechTextChunker(max_chunk_chars=60)
    raw = "one two three four five, six seven eight nine ten eleven twelve thirteen fourteen fifteen."
    pieces = chunker.feed(raw) + chunker.flush()
    assert len(pieces) >= 2
    assert all(len(p) <= 60 for p in pieces)
    assert " ".join(pieces) == sanitize_text(raw)


def test_chunker_spans_point_into_raw_input() -> None:
    chunker = SpeechTextChunker()
    raw = (
        " First sentence here. Second sentence.\n"
        "```python\nsecret()\n```\n"
        "After code."
    )
    chunks = []
    for index in range(0, len(raw), 5):
        chunks.extend(chunker.feed_spans(raw[index : index + 5]))
    chunks.extend(chunker.flush_spans())
    assert [chunk.text for chunk in chunks] == [
        "First sentence here.",
        "Second sentence.",
        CODE_BLOCK_PHRASE,
        "After code.",
    ]
    assert raw[chunks[0].start : chunks[0].end] == "First sentence here."
    assert raw[chunks[1].start : chunks[1].end] == "Second sentence."
    assert chunks[2].start == raw.index("```python")
    assert raw[chunks[3].start : chunks[3].end] == "After code."
    for chunk in chunks:
        assert 0 <= chunk.start <= chunk.end <= len(raw)


def test_count_spoken_words_ignores_punctuation_only_tokens() -> None:
    from voice_gateway.text_sanitizer import count_spoken_words

    assert count_spoken_words("") == 0
    assert count_spoken_words("Hello there.") == 2
    assert count_spoken_words("Want me to go on?") == 5
    assert count_spoken_words("Hi — there ...") == 2
