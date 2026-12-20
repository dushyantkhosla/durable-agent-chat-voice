"""Turn streamed Markdown-ish LLM output into speakable sentences.

Two layers are provided:

* :func:`sanitize_text` converts one completed piece of text into something a
  TTS voice should say (code blocks become a short phrase, paths/JSON/URLs and
  Markdown syntax are removed or summarized).
* :class:`SpeechTextChunker` consumes arbitrary text deltas, keeps fenced code
  out of the scanner, protects inline code/JSON/URLs from sentence splitting,
  and returns sanitized, bounded chunks at sentence boundaries.

The chunker never speaks partial unfinished sentences. Call :meth:`flush` when
the agent turn ends to emit any remaining prose or an unterminated code block.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field

CODE_BLOCK_PHRASE = "I've written the code in the transcript."
JSON_PHRASE = "I've put the data in the transcript."

_ABBREVIATIONS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "inc",
    "ltd", "co", "corp", "fig", "no", "vol", "dept", "approx", "est", "min",
    "max", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept",
    "oct", "nov", "dec", "mon", "tue", "tues", "wed", "thu", "thur", "thurs",
    "fri", "sat", "sun", "a.m", "p.m",
}

_PATH_EXTENSIONS = (
    "pdf|md|markdown|txt|json|jsonl|ya?ml|toml|ini|cfg|conf|log|csv|tsv|xlsx?|"
    "docx?|pptx?|py|pyi|ts|tsx|js|jsx|mjs|cjs|rs|go|java|kt|rb|php|c|h|cc|cpp|"
    "hpp|cs|swift|sh|bash|zsh|fish|sql|html?|css|scss|sass|less|vue|svelte|xml|"
    "svg|png|jpe?g|gif|webp|ico|bmp|mp3|wav|m4a|ogg|mp4|mov|mkv|webm|zip|tar|gz|"
    "tgz|bz2|xz|7z|onnx|bin|safetensors|lock|env"
)

_ABS_PATH_RE = re.compile(r"(?<![\w:/])/(?:[\w.@+\-]+/)+[\w.@+\-]*\.?[\w.@+\-]*")
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s]+\\)*[^\\\s]*")
_REL_PATH_RE = re.compile(r"(?<![\w:/])(?:\.{1,2}/|[\w.@+\-]+/)+[\w.@+\-]+(?:\.[\w.@+\-]+)?")
_BARE_FILE_RE = re.compile(rf"(?<![\w/])[\w.@+\-]+\.(?:{_PATH_EXTENSIONS})(?![\w])", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s<>\]\)\"']+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_HAS_WORD_RE = re.compile(r"[A-Za-z0-9]")
_BARE_SNAKE_CASE_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b")
_VOICE_TAG_TOKEN_RE = re.compile(r"\[\[voice(?:-detail)?\]\]")
_ERROR_NAME_RE = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:Error|Exception)\b")
_ARTICLE_ERROR_NAME_RE = re.compile(
    r"\b(?:a|an)\s+[A-Z][A-Za-z0-9]*(?:Error|Exception)\b"
)


# ---------------------------------------------------------------------------
# Completed-text sanitization
# ---------------------------------------------------------------------------


def _replace_inline_markdown(text: str) -> str:
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r" \1 ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<((?:https?|mailto):[^>]+)>", " a link ", text, flags=re.IGNORECASE)

    text = re.sub(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+", "", text)
    text = re.sub(r"(?m)^[ \t]{0,3}>[ \t]?", "", text)
    text = re.sub(r"(?m)^[ \t]*[-*+][ \t]+", "", text)
    text = re.sub(r"(?m)^[ \t]*\d{1,3}[.)][ \t]+", "", text)
    text = re.sub(r"(?m)^[ \t]*(?:[-*_][ \t]*){3,}$", "", text)

    text = re.sub(
        r"(?m)^[ \t]*\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)+\|?[ \t]*$", "", text
    )
    text = re.sub(r"(?m)^[ \t]*\|[ \t]*$", "", text)
    text = text.replace("|", ", ")

    for _ in range(3):
        text = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
        text = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"\1", text)
        text = re.sub(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])", r"\1", text)
        text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"\1", text)

    text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!>])", r"\1", text)
    text = re.sub(r"</?[A-Za-z][^>\n]{0,120}>", " ", text)
    return html.unescape(text)


def _inline_code_replacement(code: str) -> str:
    inner = code.strip()
    if not inner:
        return ""
    if "/" in inner or "\\" in inner or re.search(rf"\.(?:{_PATH_EXTENSIONS})$", inner, re.I):
        return "a file"
    if re.search(r"[(){}\[\]<>=;:|&$*#@`\\]|_{1,}|[a-z][A-Z]|\w+\(\)", inner):
        return "a code reference"
    if re.fullmatch(r"[A-Za-z][A-Za-z'’]*", inner):
        return inner
    return "a code reference"


def _replace_inline_code(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        return _inline_code_replacement(match.group(2))

    return re.sub(r"(`+)(.+?)\1", repl, text, flags=re.DOTALL)


def _json_span_end(text: str, start: int, *, final: bool = True) -> int:
    """Exclusive end of a balanced JSON-looking span, -1 if incomplete, 0 if not JSON."""
    opener = text[start]
    if opener not in "{[":
        return 0
    probe = start + 1
    while probe < len(text) and text[probe] in " \t\r\n":
        probe += 1
    if probe >= len(text):
        return -1
    nxt = text[probe]
    if opener == "{":
        if nxt not in '"}]0123456789-tfn':
            return 0
    elif nxt not in '"{[]0123456789-tfn-':
        return 0

    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return i + 1
    return -1


def _replace_json_spans(text: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in "{[":
            end = _json_span_end(text, i, final=True)
            if end > 0:
                candidate = text[i:end]
                try:
                    value = json.loads(candidate)
                except (ValueError, TypeError):
                    value = None
                if isinstance(value, (dict, list)):
                    whole = not text[:i].strip() and not text[end:].strip()
                    if whole:
                        out.append(JSON_PHRASE)
                    elif isinstance(value, dict):
                        out.append(" that data ")
                    else:
                        out.append(" that list ")
                    i = end
                    continue
        out.append(ch)
        i += 1
    return "".join(out)


def _replace_artifacts(text: str) -> str:
    text = _URL_RE.sub(" a link ", text)
    text = _EMAIL_RE.sub(" an email address ", text)
    text = _ABS_PATH_RE.sub(" a file ", text)
    text = _WIN_PATH_RE.sub(" a file ", text)
    text = _REL_PATH_RE.sub(" a file ", text)
    text = _BARE_FILE_RE.sub(" a file ", text)
    return text


def _tidy_spacing(text: str) -> str:
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" *\n *", " ", text)
    text = re.sub(r" +([,.;:!?])", r"\1", text)
    text = re.sub(r"([,;:])(?=[A-Za-z])", r"\1 ", text)
    text = re.sub(r"\.{2,}", ".", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\b(a|an|the)\s+\1\b", r"\1", text, flags=re.IGNORECASE)
    return text


def _sanitize_inline(text: str) -> str:
    text = _replace_inline_markdown(text)
    text = _replace_inline_code(text)
    text = _VOICE_TAG_TOKEN_RE.sub(" ", text)
    # Summarize JSON first and artifacts (URLs, paths, emails, files) before
    # code-identifier/error-name phrases so an artifact keeps its whole span
    # instead of being partially rewritten in the middle.
    text = _replace_json_spans(text)
    text = _replace_artifacts(text)
    text = _BARE_SNAKE_CASE_RE.sub("a code reference", text)
    text = _ARTICLE_ERROR_NAME_RE.sub("an error", text)
    text = _ERROR_NAME_RE.sub("error", text)
    text = text.replace("`", "")
    text = re.sub(r"\*\*|__|~~", "", text)
    text = re.sub(r"(?<!\w)\*(?=\w)|(?<=\w)\*(?!\w)", "", text)
    return _tidy_spacing(text)


def sanitize_text(text: str) -> str:
    """Return a single speakable version of a completed piece of Markdown text."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(
        r"(?ms)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]{0,3}\1[ \t]*$|\Z)",
        f" {CODE_BLOCK_PHRASE} ",
        text,
    )
    sanitized = _sanitize_inline(text)
    if not _HAS_WORD_RE.search(sanitized):
        return ""
    return sanitized


# ---------------------------------------------------------------------------
# Streaming sentence chunker
# ---------------------------------------------------------------------------


_FENCE_OPEN_RE = re.compile(r"(?m)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*(?:\n|\Z)")
_CLOSER_QUOTES = "\"'”’»)]}"


@dataclass
class _Fence:
    char: str
    length: int


def _looks_like_json_start(text: str, index: int) -> bool:
    probe = index + 1
    while probe < len(text) and text[probe] in " \t\r\n":
        probe += 1
    if probe >= len(text):
        return True
    ch = text[probe]
    if text[index] == "{":
        return ch in '"}]0123456789-tfn'
    return ch in '"{[]0123456789-tfn-'


def _find_unprotected_boundary(text: str, *, final: bool) -> tuple[int, int] | None:
    """Find the first sentence boundary outside protected spans.

    Returns ``(cut_end, consume_to)`` where ``text[:cut_end]`` is the raw sentence
    and ``consume_to`` includes trailing whitespace, or ``None`` when more input
    is required before deciding.
    """
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]

        if ch == "`":
            run = 1
            while i + run < n and text[i + run] == "`":
                run += 1
            close = text.find("`" * run, i + run)
            if close == -1:
                if not final:
                    return None
                i = n
                break
            i = close + run
            continue

        if ch == "[" or (ch == "!" and i + 1 < n and text[i + 1] == "["):
            open_at = i + 1 if ch == "!" else i
            close_label = text.find("](", open_at)
            if close_label != -1:
                close_dest = text.find(")", close_label + 2)
                if close_dest == -1:
                    if not final:
                        return None
                    i = close_label + 2
                    continue
                i = close_dest + 1
                continue

        if text.startswith(("http://", "https://"), i):
            j = i
            while j < n and not text[j].isspace():
                j += 1
            end = j
            while end > i and text[end - 1] in ".,;:!?":
                end -= 1
            if j == n and not final:
                return None
            i = end
            continue

        if ch in "{[" and _looks_like_json_start(text, i):
            end = _json_span_end(text, i, final=final)
            if end == -1:
                if not final:
                    return None
                i = n
                break
            if end > 0:
                i = end
                continue

        if ch == "\n":
            cut = i
            consume = i + 1
            while consume < n and text[consume] in " \t\r\n":
                consume += 1
            return cut, consume

        if ch in ".?!":
            j = i
            while j + 1 < n and text[j + 1] in ".?!":
                j += 1
            k = j + 1
            while k < n and text[k] in _CLOSER_QUOTES:
                k += 1
            if k >= n:
                if not final:
                    return None
                if ch == "." and _is_abbreviation(text, j):
                    i = n
                    break
                return k, k
            if text[k] not in " \t\r\n":
                i = j + 1
                continue
            if ch == "." and _is_abbreviation(text, j):
                i = j + 1
                continue
            consume = k
            while consume < n and text[consume] in " \t\r\n":
                consume += 1
            return k, consume
        i += 1
    return None


def _is_abbreviation(text: str, dot_index: int) -> bool:
    """True when the period at dot_index belongs to an abbreviation/initialism."""
    before = text[:dot_index]
    match = re.search(r"([A-Za-z][A-Za-z.]*)$", before)
    if not match:
        return False
    token = match.group(1)
    lower = token.lower().rstrip(".")
    if lower in _ABBREVIATIONS:
        return True
    # Dotted initialisms: U.S, e.g, i.e, a.m, p.m.
    if "." in token and all(len(part) == 1 for part in token.split(".") if part):
        return True
    # Single-letter initials: "J. Smith".
    if len(token) == 1 and token.isalpha() and token.isupper():
        return True
    return False


def _split_long_sentence(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    pieces: list[str] = []
    remaining = text
    while len(remaining) > max_chars:
        window = remaining[: max_chars + 1]
        cut = -1
        for match in re.finditer(r"[,;:]\s+", window):
            if match.end() <= max_chars:
                cut = match.end()
        if cut < max_chars // 2:
            cut = window.rfind(" ", 0, max_chars + 1)
        if cut < max_chars // 3:
            cut = max_chars
        piece = remaining[:cut].strip()
        if piece:
            pieces.append(piece)
        remaining = remaining[cut:].lstrip()
    if remaining.strip():
        pieces.append(remaining.strip())
    return pieces


@dataclass(frozen=True)
class SpokenChunk:
    """One sanitized chunk plus its span in the chunker's raw input stream."""

    text: str
    start: int
    end: int


@dataclass
class SpeechTextChunker:
    """Incrementally convert raw agent text into speakable sentence chunks."""

    max_chunk_chars: int = 320
    _raw: str = field(default="", init=False, repr=False)
    _prose: str = field(default="", init=False, repr=False)
    _fence: _Fence | None = field(default=None, init=False, repr=False)
    _finished: bool = field(default=False, init=False, repr=False)
    _stream_offset: int = field(default=0, init=False, repr=False)
    _raw_offset: int = field(default=0, init=False, repr=False)
    _prose_offset: int = field(default=0, init=False, repr=False)
    _fence_offset: int = field(default=0, init=False, repr=False)

    def feed(self, delta: str) -> list[str]:
        return [chunk.text for chunk in self.feed_spans(delta)]

    def flush(self) -> list[str]:
        return [chunk.text for chunk in self.flush_spans()]

    def feed_spans(self, delta: str) -> list[SpokenChunk]:
        if self._finished:
            raise RuntimeError("chunker already flushed")
        if not delta:
            return []
        normalized = delta.replace("\r\n", "\n").replace("\r", "\n")
        if not self._raw:
            self._raw_offset = self._stream_offset
        self._raw += normalized
        self._stream_offset += len(normalized)
        return self._drain(final=False)

    def flush_spans(self) -> list[SpokenChunk]:
        if self._finished:
            return []
        self._finished = True
        return self._drain(final=True)

    def _consume_raw(self, count: int) -> str:
        consumed = self._raw[:count]
        self._raw = self._raw[count:]
        self._raw_offset += count
        return consumed

    def _move_raw_to_prose(self, count: int) -> None:
        if count <= 0:
            return
        offset = self._raw_offset
        moved = self._consume_raw(count)
        if not moved:
            return
        if not self._prose:
            self._prose_offset = offset
        self._prose += moved

    def _drain(self, *, final: bool) -> list[SpokenChunk]:
        emitted: list[SpokenChunk] = []
        while True:
            if self._fence is not None:
                if not self._consume_fence(final=final):
                    break
                continue

            match = _FENCE_OPEN_RE.search(self._raw)
            if match is not None:
                prefix_len = match.start()
                run = match.group(1)
                opener_len = match.end() - match.start()
                if prefix_len:
                    self._move_raw_to_prose(prefix_len)
                    emitted.extend(self._emit_prose(final=False))
                fence_offset = self._raw_offset
                self._consume_raw(opener_len)
                self._fence = _Fence(char=run[0], length=len(run))
                self._fence_offset = fence_offset
                emitted.append(
                    SpokenChunk(
                        CODE_BLOCK_PHRASE,
                        fence_offset,
                        fence_offset + opener_len,
                    )
                )
                continue

            if final:
                self._move_raw_to_prose(len(self._raw))
                emitted.extend(self._emit_prose(final=True))
                self._fence = None
                break

            hold = self._partial_fence_hold()
            safe_len = len(self._raw) - hold if hold else len(self._raw)
            if safe_len:
                self._move_raw_to_prose(safe_len)
                emitted.extend(self._emit_prose(final=False))
            break
        return emitted

    def _partial_fence_hold(self) -> int:
        """Length of a trailing incomplete line that could still become a fence."""
        raw = self._raw
        if not raw:
            return 0
        nl = raw.rfind("\n")
        line = raw[nl + 1 :]
        if not line or len(line) > 80:
            return 0
        stripped = line.lstrip(" \t")
        indent = len(line) - len(stripped)
        if indent > 3 or not stripped or not set(stripped) <= {"`", "~"}:
            return 0
        if len(stripped) < 3:
            return len(line)
        # Three or more markers are already handled by _FENCE_OPEN_RE.
        return 0

    def _consume_fence(self, *, final: bool) -> bool:
        assert self._fence is not None
        fence = self._fence
        char = re.escape(fence.char)
        close_re = re.compile(rf"(?m)^[ \t]{{0,3}}{char}{{{fence.length},}}[ \t]*(?:\n|\Z)")
        match = close_re.search(self._raw)
        ends_without_newline = self._raw.endswith("\n") is False
        if match is None or (match.end() == len(self._raw) and ends_without_newline and not final):
            if not final:
                return False
            self._consume_raw(len(self._raw))
            self._fence = None
            return True
        self._consume_raw(match.end())
        self._fence = None
        return True

    def _emit_prose(self, *, final: bool) -> list[SpokenChunk]:
        emitted: list[SpokenChunk] = []
        while True:
            decision = _find_unprotected_boundary(self._prose, final=final)
            if decision is None:
                if final and self._prose.strip():
                    segment = self._prose
                    raw = segment.strip()
                    lead = len(segment) - len(segment.lstrip())
                    start = self._prose_offset + lead
                    self._prose = ""
                    self._prose_offset += len(segment)
                    emitted.extend(self._sanitize_and_split(raw, start))
                break
            cut_end, consume_to = decision
            segment = self._prose[:cut_end]
            raw = segment.strip()
            start = self._prose_offset + (len(segment) - len(segment.lstrip()))
            self._prose = self._prose[consume_to:]
            self._prose_offset += consume_to
            if raw:
                emitted.extend(self._sanitize_and_split(raw, start))
        return emitted

    def _sanitize_and_split(self, raw: str, raw_start: int) -> list[SpokenChunk]:
        sanitized = _sanitize_inline(raw)
        if not _HAS_WORD_RE.search(sanitized):
            return []
        pieces = _split_long_sentence(sanitized, self.max_chunk_chars)
        if not pieces:
            return []
        raw_end = raw_start + len(raw)
        if len(pieces) == 1 or not sanitized:
            return [SpokenChunk(pieces[0], raw_start, raw_end)]
        # Long sentences are split on sanitized text; map sub-pieces across the
        # raw span proportionally so each chunk still carries a stable origin.
        chunks: list[SpokenChunk] = []
        consumed = 0
        for index, piece in enumerate(pieces):
            start = raw_start if index == 0 else raw_start + (len(raw) * consumed) // len(sanitized)
            consumed += len(piece)
            end = raw_end if index == len(pieces) - 1 else raw_start + (len(raw) * consumed) // len(sanitized)
            chunks.append(SpokenChunk(piece, min(start, raw_end), max(start, min(end, raw_end))))
        return chunks


def count_spoken_words(text: str) -> int:
    """Count words TTS will voice: whitespace tokens containing a letter or digit."""
    return sum(1 for token in text.split() if any(ch.isalnum() for ch in token))
