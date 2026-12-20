"""Streaming voice reply sections: Spoken gist, marker, Written answer detail.

This module is the gateway's raw-text pipeline for voice replies. It owns the
``[[voice-detail]]`` boundary line, fence-aware marker detection, partial
marker holds, sentence segmentation for the whole Written answer (spoken gist
and silently stored detail), and the mapping from sanitized sentence chunks
back to their exact offset in the stored Written answer. The session speaks the
returned gist sentences and keeps the detail silent while publishing every
sentence record for the voice screen and later continuation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from .text_sanitizer import SpeechTextChunker, SpokenChunk

VOICE_DETAIL_MARKER = "[[voice-detail]]"
# A stray voice-tag line is hidden like a later marker line but is not a
# boundary (the real model occasionally echoes this tag before the gist).
VOICE_TAG_LINE = "[[voice]]"

Section = Literal["gist", "detail"]

_CONTINUATION_CORES = {
    "go on",
    "go ahead",
    "continue",
    "keep reading",
    "keep going",
    "carry on",
    "what else",
    "what else is there",
    "read more",
}


def is_continuation_phrase(text: str) -> bool:
    """True for a complete short spoken playback-continuation trigger."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    while words and words[0] == "please":
        words.pop(0)
    while words and words[-1] == "please":
        words.pop()
    return " ".join(words) in _CONTINUATION_CORES


_STOP_CORES = {
    "stop",
    "wait",
    "hold on",
    "pause",
    "stop reading",
    "stop talking",
    "be quiet",
}


def is_stop_phrase(text: str) -> bool:
    """True for a complete short spoken stop/pause trigger."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    while words and words[0] == "please":
        words.pop(0)
    while words and words[-1] == "please":
        words.pop()
    return " ".join(words) in _STOP_CORES


def segment_written_answer(raw_text: str, *, max_chunk_chars: int = 320) -> list[SpokenSentence]:
    """Deterministically segment a stored Written answer into sentence records."""
    stream = SpokenReplyStream(max_chunk_chars=max_chunk_chars)
    stream.feed(raw_text)
    stream.flush()
    return list(stream.sentences)


@dataclass(frozen=True)
class ContinuationPoint:
    """Where speech stopped and can resume inside the stored Written answer."""

    offset: int
    section: Section


@dataclass(frozen=True)
class SpokenSentence:
    """One sanitized TTS sentence and its span in the raw Written answer."""

    text: str
    raw_start: int
    raw_end: int
    section: Section
    id: int = 0


@dataclass(frozen=True)
class _FenceMark:
    char: str
    length: int


def _candidate_status(line: str) -> Literal["prefix", "exact", "hidden", "no"]:
    """Classify a potentially-marker or stray-tag line without newline."""
    index = 0
    while index < len(line) and line[index] in " \t":
        index += 1
    rest = line[index:]
    if rest == "":
        return "prefix"
    if rest == VOICE_DETAIL_MARKER:
        return "exact"
    if rest == VOICE_TAG_LINE:
        return "hidden"
    if len(rest) < len(VOICE_DETAIL_MARKER) and VOICE_DETAIL_MARKER.startswith(rest):
        return "prefix"
    if len(rest) < len(VOICE_TAG_LINE) and VOICE_TAG_LINE.startswith(rest):
        return "prefix"
    if rest.startswith(VOICE_DETAIL_MARKER) and all(
        ch in " \t\r" for ch in rest[len(VOICE_DETAIL_MARKER) :]
    ):
        return "exact"
    if rest.startswith(VOICE_TAG_LINE) and all(
        ch in " \t\r" for ch in rest[len(VOICE_TAG_LINE) :]
    ):
        return "hidden"
    return "no"


def _mask_hidden_line(line: str) -> str:
    """Blank a hidden marker line while preserving offsets and line breaks."""
    return "".join(ch if ch in "\r\n" else " " for ch in line)


class SpokenReplyStream:
    """Turn raw assistant deltas into speakable gist sentences plus detail state."""

    def __init__(self, *, max_chunk_chars: int = 320, id_start: int = 0) -> None:
        self.max_chunk_chars = max_chunk_chars
        self.raw_text = ""
        self.marker_seen = False
        # Set only when a marker with a non-empty gist precedes real detail.
        self.detail_continuation_offset: int | None = None
        # Every sentence in the Written answer, gist first then silent detail,
        # with stable ids for highlight and continuation.
        self.sentences: list[SpokenSentence] = []
        self._next_sentence_id = id_start
        self._detail_start: int | None = None
        self._mode: Literal["gist", "fallback_detail", "silent_detail"] = "gist"
        self._section: Section = "gist"
        self._sink_base = 0
        self._chunker = SpeechTextChunker(max_chunk_chars=max_chunk_chars)
        self._gist_has_content = False
        self._finished = False

        # Marker candidate hold at the start of a raw line outside fences.
        self._cand: str | None = None
        self._at_line_start = True
        self._in_fence: _FenceMark | None = None

        # Per-line fence tracker (opening outside a fence, closing inside one).
        self._fs_stage = "leading"
        self._fs_char: str | None = None
        self._fs_count = 0
        self._fs_indent = 0
        self._fs_open: _FenceMark | None = None

    # -- public streaming API ---------------------------------------------

    def feed(self, delta: str) -> list[SpokenSentence]:
        if self._finished:
            raise RuntimeError("reply stream already flushed")
        if not delta:
            return []
        start = len(self.raw_text)
        self.raw_text += delta

        spoken: list[SpokenSentence] = []
        forward: list[str] = []
        index = 0
        length = len(delta)
        while index < length:
            ch = delta[index]
            abs_pos = start + index
            if ch == "\n":
                if self._in_fence is None and self._cand is not None:
                    status = _candidate_status(self._cand)
                    if status == "exact":
                        self._on_marker_line(
                            detail_start=abs_pos + 1,
                            marker_text=self._cand + "\n",
                            forward=forward,
                            spoken=spoken,
                        )
                        self._cand = None
                        self._reset_line_fence_state()
                        self._at_line_start = True
                        index += 1
                        continue
                    if status == "hidden":
                        self._append_forward(
                            forward, _mask_hidden_line(self._cand + "\n")
                        )
                        self._cand = None
                        self._reset_line_fence_state()
                        self._at_line_start = True
                        index += 1
                        continue
                    self._append_forward(forward, self._cand + "\n")
                    self._cand = None
                else:
                    self._append_forward(forward, "\n")
                self._on_newline()
                self._at_line_start = True
                index += 1
                continue

            if self._in_fence is None:
                if self._at_line_start or self._cand is not None:
                    self._track_fence_char(ch)
                    if self._cand is None:
                        self._cand = ""
                    self._cand += ch
                    self._at_line_start = False
                    if _candidate_status(self._cand) == "no":
                        held = self._cand
                        self._cand = None
                        self._append_forward(forward, held)
                else:
                    self._track_fence_char(ch)
                    self._append_forward(forward, ch)
            else:
                self._track_fence_char(ch)
                self._append_forward(forward, ch)
                self._at_line_start = False
            index += 1

        if forward:
            produced = self._feed_chunker("".join(forward))
            if self._mode != "silent_detail":
                spoken.extend(produced)
        if self._mode == "silent_detail":
            self._update_detail_continuation()
        return spoken

    def flush(self) -> list[SpokenSentence]:
        if self._finished:
            return []
        self._finished = True
        spoken: list[SpokenSentence] = []
        forward: list[str] = []
        if self._cand is not None:
            status = _candidate_status(self._cand)
            if status == "exact":
                self._on_marker_line(
                    detail_start=len(self.raw_text),
                    marker_text=self._cand,
                    forward=forward,
                    spoken=spoken,
                )
            elif status == "hidden":
                forward.append(_mask_hidden_line(self._cand))
            # A partial marker (or whitespace-only candidate) at end of run is
            # dropped, never spoken.
            self._cand = None
        if forward:
            produced = self._feed_chunker("".join(forward))
            if self._mode != "silent_detail":
                spoken.extend(produced)
        produced = self._flush_chunker()
        if self._mode != "silent_detail":
            spoken.extend(produced)
        if self._mode == "silent_detail":
            self._update_detail_continuation()
        return spoken

    # -- marker and section handling --------------------------------------

    def _on_marker_line(
        self,
        *,
        detail_start: int,
        marker_text: str,
        forward: list[str],
        spoken: list[SpokenSentence],
    ) -> None:
        """Handle a confirmed marker line outside a fence."""
        if self._mode == "gist":
            if self._gist_has_content:
                # Flush any gist prose queued in this delta before switching the
                # sink to silent detail.
                if forward:
                    spoken.extend(self._feed_chunker("".join(forward)))
                    forward.clear()
                self.marker_seen = True
                self._detail_start = detail_start
                self._mode = "silent_detail"
                self._section = "detail"
                self._sink_base = detail_start
                self._chunker = SpeechTextChunker(max_chunk_chars=self.max_chunk_chars)
                return
            # Marker first / whitespace-only gist: fall back to speaking the
            # detail as the body under the normal ceiling.
            self.marker_seen = True
            self._detail_start = detail_start
            forward.clear()
            self._mode = "fallback_detail"
            self._section = "detail"
            self._sink_base = detail_start
            self._chunker = SpeechTextChunker(max_chunk_chars=self.max_chunk_chars)
            self._gist_has_content = False
            return

        # Later marker lines are hidden, not a new boundary. Preserve raw length
        # so sentence offsets still address the stored Written answer.
        forward.append(_mask_hidden_line(marker_text))

    def _update_detail_continuation(self) -> None:
        if self._detail_start is None or self.detail_continuation_offset is not None:
            return
        raw = self.raw_text
        pos = self._detail_start
        while pos < len(raw):
            newline = raw.find("\n", pos)
            line_end = len(raw) if newline == -1 else newline
            line = raw[pos:line_end].rstrip("\r")
            if not line.strip():
                if newline == -1:
                    return
                pos = newline + 1
                continue
            status = _candidate_status(line)
            if status in {"exact", "hidden"}:
                if newline == -1:
                    return
                pos = newline + 1
                continue
            if status == "prefix" and newline == -1:
                return
            for index in range(pos, line_end):
                if not raw[index].isspace():
                    self.detail_continuation_offset = index
                    return
            if newline == -1:
                return
            pos = newline + 1

    # -- chunker bridge ----------------------------------------------------

    def _record_chunk(self, chunk: SpokenChunk) -> SpokenSentence:
        sentence = SpokenSentence(
            text=chunk.text,
            raw_start=self._sink_base + chunk.start,
            raw_end=self._sink_base + chunk.end,
            section=self._section,
            id=self._next_sentence_id,
        )
        self._next_sentence_id += 1
        self.sentences.append(sentence)
        return sentence

    def _feed_chunker(self, text: str) -> list[SpokenSentence]:
        return [self._record_chunk(chunk) for chunk in self._chunker.feed_spans(text)]

    def _flush_chunker(self) -> list[SpokenSentence]:
        return [self._record_chunk(chunk) for chunk in self._chunker.flush_spans()]

    def _append_forward(self, forward: list[str], text: str) -> None:
        if not text:
            return
        forward.append(text)
        if self._mode == "gist" and any(not ch.isspace() for ch in text):
            self._gist_has_content = True

    # -- fence-aware line tracking ----------------------------------------

    def _reset_line_fence_state(self) -> None:
        self._fs_stage = "leading"
        self._fs_char = None
        self._fs_count = 0
        self._fs_indent = 0
        self._fs_open = None

    def _track_fence_char(self, ch: str) -> None:
        if self._in_fence is None:
            if self._fs_stage == "leading":
                if ch in " \t" and self._fs_indent < 3:
                    self._fs_indent += 1
                elif ch in "`~":
                    self._fs_stage = "chars"
                    self._fs_char = ch
                    self._fs_count = 1
                else:
                    self._fs_stage = "prose"
            elif self._fs_stage == "chars":
                if ch == self._fs_char:
                    self._fs_count += 1
                elif self._fs_count >= 3 and self._fs_char is not None:
                    self._fs_open = _FenceMark(self._fs_char, self._fs_count)
                    self._fs_stage = "info"
                else:
                    self._fs_stage = "prose"
            return

        fence = self._in_fence
        if self._fs_stage == "leading":
            if ch in " \t" and self._fs_indent < 3:
                self._fs_indent += 1
            elif ch == fence.char:
                self._fs_stage = "chars"
                self._fs_char = fence.char
                self._fs_count = 1
            else:
                self._fs_stage = "invalid"
        elif self._fs_stage == "chars":
            if ch == fence.char:
                self._fs_count += 1
            elif ch in " \t":
                if self._fs_count >= fence.length:
                    self._fs_stage = "trailing"
                else:
                    self._fs_stage = "invalid"
            else:
                self._fs_stage = "invalid"
        elif self._fs_stage == "trailing":
            if ch not in " \t":
                self._fs_stage = "invalid"

    def _on_newline(self) -> None:
        if self._in_fence is None:
            if self._fs_stage == "chars" and self._fs_char is not None and self._fs_count >= 3:
                self._in_fence = _FenceMark(self._fs_char, self._fs_count)
            elif self._fs_open is not None:
                self._in_fence = self._fs_open
        else:
            if self._fs_stage in {"chars", "trailing"} and self._fs_count >= self._in_fence.length:
                self._in_fence = None
        self._reset_line_fence_state()


class WrittenAnswerPlayback:
    """Replay a stored Written answer from a Continuation point, live or complete.

    Raw offsets stay absolute in the stored answer. Marker lines are hidden
    with same-length blanks (so offsets never move) and fence-aware, matching
    :class:`SpokenReplyStream`. New answer text can be appended while a run is
    still streaming its detail.
    """

    def __init__(
        self,
        raw_text: str,
        *,
        start: int,
        section: Section,
        max_chunk_chars: int = 320,
    ) -> None:
        self.raw_text = raw_text
        self.start_offset = start
        self.default_section: Section = section
        self.max_chunk_chars = max_chunk_chars
        self.detail_start: int | None = None
        self._chunker = SpeechTextChunker(max_chunk_chars=max_chunk_chars)
        self._started = False
        self._finished = False

        self._cand: str | None = None
        self._at_line_start = True
        self._in_fence: _FenceMark | None = None
        self._fs_stage = "leading"
        self._fs_char: str | None = None
        self._fs_count = 0
        self._fs_indent = 0
        self._fs_open: _FenceMark | None = None

    # -- public API --------------------------------------------------------

    def start(self) -> list[SpokenSentence]:
        if self._started:
            return []
        self._started = True
        return self._scan(self.raw_text, 0)

    def feed_delta(self, delta: str) -> list[SpokenSentence]:
        if self._finished:
            raise RuntimeError("playback already flushed")
        if not delta:
            return []
        if not self._started:
            spoken = self.start()
            offset = len(self.raw_text) if self.raw_text else 0
        else:
            spoken = []
            offset = len(self.raw_text)
        self.raw_text += delta
        spoken.extend(self._scan(delta, offset))
        return spoken

    def flush(self) -> list[SpokenSentence]:
        if self._finished:
            return []
        if not self._started:
            self._started = True
            pending = self._scan(self.raw_text, 0)
        else:
            pending = []
        self._finished = True
        forward: list[str] = []
        if self._cand is not None:
            status = _candidate_status(self._cand)
            if status == "exact":
                if self.detail_start is None:
                    self.detail_start = len(self.raw_text)
                forward.append(_mask_hidden_line(self._cand))
            elif status == "hidden":
                forward.append(_mask_hidden_line(self._cand))
            # Partial or whitespace-only trailing marker candidates are dropped.
            self._cand = None
        if forward:
            pending.extend(self._feed_chunker("".join(forward)))
        chunks = self._chunker.flush_spans()
        pending.extend(self._wrap(chunks))
        return pending

    # -- scanning ----------------------------------------------------------

    def _scan(self, delta: str, start_offset: int) -> list[SpokenSentence]:
        forward: list[str] = []
        index = 0
        length = len(delta)
        while index < length:
            ch = delta[index]
            abs_pos = start_offset + index
            if ch == "\n":
                if self._in_fence is None and self._cand is not None:
                    status = _candidate_status(self._cand)
                    if status == "exact":
                        if self.detail_start is None:
                            self.detail_start = abs_pos + 1
                        forward.append(_mask_hidden_line(self._cand))
                        forward.append("\n")
                        self._cand = None
                        self._reset_line_fence_state()
                        self._at_line_start = True
                        index += 1
                        continue
                    if status == "hidden":
                        forward.append(_mask_hidden_line(self._cand))
                        forward.append("\n")
                        self._cand = None
                        self._reset_line_fence_state()
                        self._at_line_start = True
                        index += 1
                        continue
                    forward.append(self._cand)
                    self._cand = None
                forward.append("\n")
                self._on_newline()
                self._at_line_start = True
                index += 1
                continue

            if self._in_fence is None:
                if self._at_line_start or self._cand is not None:
                    self._track_fence_char(ch)
                    if self._cand is None:
                        self._cand = ""
                    self._cand += ch
                    self._at_line_start = False
                    if _candidate_status(self._cand) == "no":
                        forward.append(self._cand)
                        self._cand = None
                else:
                    self._track_fence_char(ch)
                    forward.append(ch)
            else:
                self._track_fence_char(ch)
                forward.append(ch)
                self._at_line_start = False
            index += 1
        if not forward:
            return []
        return self._feed_chunker("".join(forward))

    def _feed_chunker(self, text: str) -> list[SpokenSentence]:
        return self._wrap(self._chunker.feed_spans(text))

    def _wrap(self, chunks: list[SpokenChunk]) -> list[SpokenSentence]:
        spoken: list[SpokenSentence] = []
        for chunk in chunks:
            if chunk.start < self.start_offset:
                continue
            if self.detail_start is not None:
                section: Section = "detail" if chunk.start >= self.detail_start else "gist"
            else:
                section = self.default_section
            spoken.append(SpokenSentence(chunk.text, chunk.start, chunk.end, section))
        return spoken

    # -- fence tracking (same rules as SpokenReplyStream) ------------------

    def _reset_line_fence_state(self) -> None:
        self._fs_stage = "leading"
        self._fs_char = None
        self._fs_count = 0
        self._fs_indent = 0
        self._fs_open = None

    def _track_fence_char(self, ch: str) -> None:
        if self._in_fence is None:
            if self._fs_stage == "leading":
                if ch in " \t" and self._fs_indent < 3:
                    self._fs_indent += 1
                elif ch in "`~":
                    self._fs_stage = "chars"
                    self._fs_char = ch
                    self._fs_count = 1
                else:
                    self._fs_stage = "prose"
            elif self._fs_stage == "chars":
                if ch == self._fs_char:
                    self._fs_count += 1
                elif self._fs_count >= 3 and self._fs_char is not None:
                    self._fs_open = _FenceMark(self._fs_char, self._fs_count)
                    self._fs_stage = "info"
                else:
                    self._fs_stage = "prose"
            return

        fence = self._in_fence
        if self._fs_stage == "leading":
            if ch in " \t" and self._fs_indent < 3:
                self._fs_indent += 1
            elif ch == fence.char:
                self._fs_stage = "chars"
                self._fs_char = fence.char
                self._fs_count = 1
            else:
                self._fs_stage = "invalid"
        elif self._fs_stage == "chars":
            if ch == fence.char:
                self._fs_count += 1
            elif ch in " \t":
                if self._fs_count >= fence.length:
                    self._fs_stage = "trailing"
                else:
                    self._fs_stage = "invalid"
            else:
                self._fs_stage = "invalid"
        elif self._fs_stage == "trailing":
            if ch not in " \t":
                self._fs_stage = "invalid"

    def _on_newline(self) -> None:
        if self._in_fence is None:
            if self._fs_stage == "chars" and self._fs_char is not None and self._fs_count >= 3:
                self._in_fence = _FenceMark(self._fs_char, self._fs_count)
            elif self._fs_open is not None:
                self._in_fence = self._fs_open
        else:
            if self._fs_stage in {"chars", "trailing"} and self._fs_count >= self._in_fence.length:
                self._in_fence = None
        self._reset_line_fence_state()
