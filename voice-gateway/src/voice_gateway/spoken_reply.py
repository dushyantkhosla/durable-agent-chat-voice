"""Streaming voice reply sections: Spoken gist, marker, Written answer detail.

This module is the gateway's raw-text pipeline for voice replies. It owns the
``[[voice-detail]]`` boundary line, fence-aware marker detection, partial
marker holds, and the mapping from sanitized sentence chunks back to their
exact offset in the stored Written answer. The session speaks the returned
sentence records and keeps the stored remainder silent.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .text_sanitizer import SpeechTextChunker, SpokenChunk

VOICE_DETAIL_MARKER = "[[voice-detail]]"

Section = Literal["gist", "detail"]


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


@dataclass(frozen=True)
class _FenceMark:
    char: str
    length: int


def _candidate_status(line: str) -> Literal["prefix", "exact", "no"]:
    """Classify a potentially-marker line without newline."""
    index = 0
    while index < len(line) and line[index] in " \t":
        index += 1
    rest = line[index:]
    if rest == "":
        return "prefix"
    if rest == VOICE_DETAIL_MARKER:
        return "exact"
    if len(rest) < len(VOICE_DETAIL_MARKER) and VOICE_DETAIL_MARKER.startswith(rest):
        return "prefix"
    if rest.startswith(VOICE_DETAIL_MARKER) and all(
        ch in " \t\r" for ch in rest[len(VOICE_DETAIL_MARKER) :]
    ):
        return "exact"
    return "no"


def _mask_hidden_line(line: str) -> str:
    """Blank a hidden marker line while preserving offsets and line breaks."""
    return "".join(ch if ch in "\r\n" else " " for ch in line)


class SpokenReplyStream:
    """Turn raw assistant deltas into speakable gist sentences plus detail state."""

    def __init__(self, *, max_chunk_chars: int = 320) -> None:
        self.max_chunk_chars = max_chunk_chars
        self.raw_text = ""
        self.marker_seen = False
        # Set only when a marker with a non-empty gist precedes real detail.
        self.detail_continuation_offset: int | None = None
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
        if self._mode == "silent_detail":
            self._update_detail_continuation()
            return []

        forward: list[str] = []
        index = 0
        length = len(delta)
        while index < length:
            ch = delta[index]
            abs_pos = start + index
            if ch == "\n":
                if self._in_fence is None and self._cand is not None:
                    if _candidate_status(self._cand) == "exact":
                        keep_going = self._on_marker_line(
                            detail_start=abs_pos + 1,
                            marker_text=self._cand + "\n",
                            forward=forward,
                        )
                        self._cand = None
                        self._reset_line_fence_state()
                        self._at_line_start = True
                        if not keep_going:
                            self._update_detail_continuation()
                            break
                        index += 1
                        continue
                    self._forward_text(self._cand + "\n", forward)
                    self._cand = None
                else:
                    self._forward_text("\n", forward)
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
                        self._forward_text(held, forward)
                else:
                    self._track_fence_char(ch)
                    self._forward_text(ch, forward)
            else:
                self._track_fence_char(ch)
                self._forward_text(ch, forward)
                self._at_line_start = False
            index += 1

        sentences: list[SpokenSentence] = []
        if forward:
            sentences.extend(self._feed_chunker("".join(forward)))
        if self._mode == "silent_detail":
            self._update_detail_continuation()
        return sentences

    def flush(self) -> list[SpokenSentence]:
        if self._finished:
            return []
        self._finished = True
        forward: list[str] = []
        if self._mode != "silent_detail" and self._cand is not None:
            status = _candidate_status(self._cand)
            if status == "exact":
                if self._mode == "fallback_detail":
                    forward.append(_mask_hidden_line(self._cand))
                else:
                    self._on_marker_line(
                        detail_start=len(self.raw_text),
                        marker_text=self._cand,
                        forward=forward,
                    )
            # A partial marker (or whitespace-only candidate) at end of run is
            # dropped, never spoken.
            self._cand = None
        sentences: list[SpokenSentence] = []
        if forward:
            sentences.extend(self._feed_chunker("".join(forward)))
        sentences.extend(
            SpokenSentence(
                chunk.text,
                self._sink_base + chunk.start,
                self._sink_base + chunk.end,
                self._section,
            )
            for chunk in self._chunker.flush_spans()
        )
        if self._mode == "silent_detail":
            self._update_detail_continuation()
        return sentences

    # -- marker and section handling --------------------------------------

    def _on_marker_line(
        self,
        *,
        detail_start: int,
        marker_text: str,
        forward: list[str],
    ) -> bool:
        """Handle a confirmed marker line; return True to keep scanning."""
        if self._mode == "fallback_detail":
            # Later marker lines are hidden, not a new boundary. Preserve raw
            # length so sentence offsets still address the stored answer.
            forward.append(_mask_hidden_line(marker_text))
            return True

        self.marker_seen = True
        self._detail_start = detail_start
        if self._gist_has_content:
            self._mode = "silent_detail"
            return False

        # Marker first / whitespace-only gist: fall back to speaking the detail
        # as the body under the normal ceiling.
        forward.clear()
        self._chunker = SpeechTextChunker(max_chunk_chars=self.max_chunk_chars)
        self._sink_base = detail_start
        self._section = "detail"
        self._mode = "fallback_detail"
        self._gist_has_content = False
        return True

    def _update_detail_continuation(self) -> None:
        if self._detail_start is None or self.detail_continuation_offset is not None:
            return
        for index, ch in enumerate(self.raw_text[self._detail_start :]):
            if not ch.isspace():
                self.detail_continuation_offset = self._detail_start + index
                break

    # -- chunker bridge ----------------------------------------------------

    def _feed_chunker(self, text: str) -> list[SpokenSentence]:
        chunks: list[SpokenChunk] = self._chunker.feed_spans(text)
        return [
            SpokenSentence(
                chunk.text,
                self._sink_base + chunk.start,
                self._sink_base + chunk.end,
                self._section,
            )
            for chunk in chunks
        ]

    def _forward_text(self, text: str, forward: list[str]) -> None:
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
