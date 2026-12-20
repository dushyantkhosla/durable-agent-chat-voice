"""Pi Durable boundary: REST + SSE over HTTP or a mounted Unix socket.

The gateway uses only Pi Durable's existing public API. A reducer turns full
``ConversationView`` snapshots/updates (the same payloads the PWA receives on
its SSE stream) into idempotent events:

* ``AgentSnapshot`` -- authoritative transcript + whether a run is active.
* ``RunStarted``    -- a new run was observed (``resumed`` for attach/reconnect).
* ``TextDelta``     -- append-only assistant text for one generation.
* ``RunEnded``      -- the run became idle, with the final transcript message.
* ``BridgeStatus``  -- the SSE transport is reconnecting.

Snapshots repeat the whole current state, so the reducer never emits text that
was already seen. A reconnect baselines whatever partial text is on screen and
does not replay it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal, Protocol, Union

import httpx

from .config import Settings

log = logging.getLogger(__name__)

# Display-only Pi Durable entry kind for spoken playback continuations. It has
# no model message, so it is shown in the transcript and never reaches the model.
VOICE_CONTINUATION_KIND = "app.voice-continuation"


class PiDurableError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ConversationSummary:
    id: int
    title: str
    updated_at: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "updatedAt": self.updated_at}


@dataclass(frozen=True)
class ChatMessage:
    id: str
    role: Literal["user", "assistant"]
    text: str
    timestamp: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "role": self.role, "text": self.text, "timestamp": self.timestamp}


@dataclass(frozen=True)
class AgentSnapshot:
    messages: list[ChatMessage]
    active: bool
    phase: Literal["idle", "thinking", "working"]
    partial_text: str
    run_key: str | None


@dataclass(frozen=True)
class RunStarted:
    run_key: str
    resumed: bool = False
    # True when this run continues the previous run for the same user input
    # (for example, after a tool round starts a fresh Pi Durable task).
    continuation: bool = False


@dataclass(frozen=True)
class GenerationStarted:
    run_key: str
    generation: str


@dataclass(frozen=True)
class TextDelta:
    run_key: str
    delta: str
    generation: str = ""


@dataclass(frozen=True)
class RunEnded:
    run_key: str
    final_text: str = ""
    failed: bool = False


@dataclass(frozen=True)
class BridgeStatus:
    status: Literal["connected", "reconnecting"]
    detail: str = ""


AgentEvent = Union[AgentSnapshot, RunStarted, GenerationStarted, TextDelta, RunEnded, BridgeStatus]


@dataclass(frozen=True)
class SubmitResult:
    submission_id: str = ""


class AgentSubscription(Protocol):
    def __aiter__(self) -> AsyncIterator[AgentEvent]: ...
    async def aclose(self) -> None: ...


class AgentBridge(Protocol):
    name: str

    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def health(self) -> dict[str, Any]: ...
    async def list_conversations(self) -> list[ConversationSummary]: ...
    async def create_conversation(self) -> ConversationSummary: ...
    async def submit(
        self,
        conversation_id: int,
        content: str,
        *,
        when_busy: str | None = None,
        request_id: str | None = None,
    ) -> SubmitResult: ...
    async def abort(self, conversation_id: int) -> None: ...
    async def record_user_turn(self, conversation_id: int, text: str) -> ChatMessage: ...
    def subscribe(self, conversation_id: int) -> AgentSubscription: ...


# ---------------------------------------------------------------------------
# View parsing
# ---------------------------------------------------------------------------


def _join_text_parts(content: Any) -> str:
    """Join only real assistant text; thinking/tool blocks are never spoken."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            parts.append(part["text"])
    return "".join(parts)


def _message_timestamp(message: dict[str, Any]) -> int:
    value = message.get("timestamp")
    return int(value) if isinstance(value, (int, float)) else 0


def _entry_to_chat(entry: dict[str, Any]) -> ChatMessage | None:
    if entry.get("kind") == VOICE_CONTINUATION_KIND:
        data = entry.get("data")
        if not isinstance(data, dict):
            return None
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            return None
        timestamp = data.get("timestamp")
        return ChatMessage(
            id=str(entry.get("id", "")),
            role="user",
            text=text,
            timestamp=int(timestamp) if isinstance(timestamp, (int, float)) else 0,
        )
    model = entry.get("model")
    if not isinstance(model, list) or not model:
        return None
    message = model[0]
    if not isinstance(message, dict):
        return None
    role = message.get("role")
    if role not in {"user", "assistant"}:
        return None
    text = _join_text_parts(message.get("content"))
    if not text.strip():
        return None
    return ChatMessage(
        id=str(entry.get("id", "")),
        role=role,  # type: ignore[arg-type]
        text=text,
        timestamp=_message_timestamp(message),
    )


def extract_messages(view: dict[str, Any]) -> list[ChatMessage]:
    messages: list[ChatMessage] = []
    seen: set[str] = set()
    for entry in view.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        chat = _entry_to_chat(entry)
        if chat is None or chat.id in seen:
            continue
        seen.add(chat.id)
        messages.append(chat)
    return messages


def _live(view: dict[str, Any]) -> dict[str, Any]:
    docs = view.get("docs")
    if not isinstance(docs, dict):
        return {}
    live = docs.get("pi.live")
    return live if isinstance(live, dict) else {}


def _run_key(run: Any) -> str | None:
    if not isinstance(run, dict):
        return None
    task_id = run.get("taskId")
    if task_id is None:
        return None
    return f"task-{task_id}"


def _run_inputs(run: Any) -> tuple[Any, ...] | None:
    if not isinstance(run, dict):
        return None
    inputs = run.get("inputs")
    if not isinstance(inputs, list):
        return None
    return tuple(inputs)


def _run_turns(run: Any) -> int:
    if not isinstance(run, dict):
        return 0
    turns = run.get("turns", 0)
    return turns if isinstance(turns, int) else 0


def _generation_key(run_key: str, generation: dict[str, Any]) -> tuple[str, str | None]:
    message = generation.get("message") if isinstance(generation.get("message"), dict) else None
    if not message:
        return f"{run_key}:empty", None
    timestamp = message.get("timestamp", 0)
    return (
        f"{run_key}:{generation.get('attempt', 0)}:{timestamp}:{message.get('responseId', '')}",
        message,  # type: ignore[return-value]
    )


def _has_tool_calls(message: dict[str, Any]) -> bool:
    content = message.get("content")
    return isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "toolCall" for part in content
    )


def _failed(live: dict[str, Any]) -> bool:
    return bool(live.get("runFailure"))


@dataclass
class _ReducerState:
    run_key: str | None = None
    generation_key: str | None = None
    live_text: str = ""
    last_inputs: tuple[Any, ...] | None = None


class ConversationViewReducer:
    """Incrementally reduce complete ConversationView payloads into events."""

    def __init__(self) -> None:
        self.state = _ReducerState()
        self._last_messages: list[ChatMessage] = []

    def apply(self, view: dict[str, Any], *, baseline: bool = False) -> list[AgentEvent]:
        previous_ids = {message.id for message in self._last_messages}
        previous_live_text = self.state.live_text
        messages = extract_messages(view)
        self._last_messages = messages
        live = _live(view)
        run = live.get("run")
        run_key = _run_key(run)
        generation = live.get("generation")
        generation = generation if isinstance(generation, dict) else {}

        if run_key is None:
            events: list[AgentEvent] = []
            idle_snapshot = AgentSnapshot(
                messages=messages,
                active=False,
                phase="idle",
                partial_text="",
                run_key=None,
            )
            if self.state.run_key is None:
                return [idle_snapshot]

            previous = self.state.run_key
            final_text = self._final_text_for(previous, messages)
            # Reconcile a final token that arrived only in the committed entry,
            # including a fast answer that committed with no live text at all.
            # Never do this on a reconnect baseline.
            if not baseline:
                new_assistant = [
                    message
                    for message in messages
                    if message.role == "assistant" and message.id not in previous_ids
                ]
                if new_assistant:
                    committed = new_assistant[-1].text
                    if committed.startswith(previous_live_text) and len(committed) > len(previous_live_text):
                        generation = self.state.generation_key
                        if generation is None:
                            generation = f"{previous}:committed"
                            events.append(
                                GenerationStarted(run_key=previous, generation=generation)
                            )
                        events.append(
                            TextDelta(
                                run_key=previous,
                                delta=committed[len(previous_live_text) :],
                                generation=generation,
                            )
                        )
                        final_text = committed
            # Order matters for clients: a reconciled final-token delta must be
            # applied before the final transcript snapshot clears the live
            # bubble, and both must precede RunEnded.
            events.append(idle_snapshot)
            events.append(RunEnded(run_key=previous, final_text=final_text, failed=_failed(live)))
            self.state.run_key = None
            self.state.generation_key = None
            self.state.live_text = ""
            return events

        events = []
        new_run = run_key != self.state.run_key
        inputs = _run_inputs(run)
        if new_run:
            # A different task while one was active should end the old one first.
            if self.state.run_key is not None:
                events.append(
                    RunEnded(
                        run_key=self.state.run_key,
                        final_text=self._final_text_for(self.state.run_key, messages),
                        failed=False,
                    )
                )
            continuation = (
                _run_turns(run) > 0
                and inputs is not None
                and self.state.last_inputs == inputs
            )
            self.state.run_key = run_key
            self.state.generation_key = None
            self.state.live_text = ""
            if inputs is not None:
                self.state.last_inputs = inputs
            events.append(
                RunStarted(run_key=run_key, resumed=baseline, continuation=continuation)
            )
        else:
            if inputs is not None:
                self.state.last_inputs = inputs
            if baseline:
                events.append(RunStarted(run_key=run_key, resumed=True))

        gen_key, message = _generation_key(run_key, generation)
        if message is None:
            events.append(
                AgentSnapshot(
                    messages=messages,
                    active=True,
                    phase="working",
                    partial_text=self.state.live_text,
                    run_key=run_key,
                )
            )
            return events

        current_text = _join_text_parts(message.get("content"))
        if baseline:
            # Never replay text that existed when attaching or reconnecting,
            # even if it is the same generation we were watching before.
            self.state.generation_key = gen_key
            self.state.live_text = current_text
            events.append(
                AgentSnapshot(
                    messages=messages,
                    active=True,
                    phase="thinking",
                    partial_text=current_text,
                    run_key=run_key,
                )
            )
            return events

        if gen_key != self.state.generation_key:
            self.state.generation_key = gen_key
            self.state.live_text = ""
            events.append(GenerationStarted(run_key=run_key, generation=gen_key))

        delta = self._diff_text(current_text)
        if delta:
            events.append(TextDelta(run_key=run_key, delta=delta, generation=gen_key))

        phase: Literal["thinking", "working"] = (
            "working" if _has_tool_calls(message) or not current_text else "thinking"
        )
        events.append(
            AgentSnapshot(
                messages=messages,
                active=True,
                phase=phase,
                partial_text=self.state.live_text,
                run_key=run_key,
            )
        )
        return events

    def _diff_text(self, current: str) -> str:
        old = self.state.live_text
        if current == old:
            return ""
        if current.startswith(old):
            self.state.live_text = current
            return current[len(old) :]
        if old.startswith(current):
            # Stream re-sent a shorter prefix (rare). Do not speak reversed text.
            self.state.live_text = current
            return ""
        # Non-prefix revision: keep the common prefix, only speak a true suffix
        # when the old cursor is fully contained at the start of the new text.
        common = 0
        for a, b in zip(old, current):
            if a != b:
                break
            common += 1
        if common < len(old):
            # Avoid repeating earlier speech on a revision. Adopt the new
            # version; subsequent append-only deltas continue from its length.
            self.state.live_text = current
            return ""
        suffix = current[common:]
        self.state.live_text = current
        return suffix

    def _final_text_for(self, run_key: str, messages: list[ChatMessage]) -> str:
        # The last live text is the most reliable per-run answer fragment. The
        # committed entry is available in the transcript snapshot for display.
        return self.state.live_text if self.state.run_key == run_key else ""


# ---------------------------------------------------------------------------
# SSE subscription
# ---------------------------------------------------------------------------


def _parse_sse_block(block: str) -> tuple[str | None, str]:
    event: str | None = None
    data_lines: list[str] = []
    for line in block.splitlines():
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    return event, "\n".join(data_lines)


class PiDurableSubscription:
    """One auto-reconnecting SSE watch, exposed as an async event iterator."""

    def __init__(self, bridge: "PiDurableBridge", conversation_id: int) -> None:
        self.bridge = bridge
        self.conversation_id = conversation_id
        self._queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._reducer = ConversationViewReducer()

    def __aiter__(self) -> AsyncIterator[AgentEvent]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[AgentEvent]:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name=f"sse-{self.conversation_id}")
        while True:
            event = await self._queue.get()
            if event is None:
                return
            yield event

    async def aclose(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        await self._queue.put(None)

    async def _run(self) -> None:
        delay = self.bridge.settings.sse_reconnect_min
        has_connected = False
        while not self._closed:
            # Each connection baselines on its first snapshot so partial text
            # produced while disconnected is never replayed as speech.
            baseline = True
            try:
                async with self.bridge.stream_client() as client:
                    async with client.stream(
                        "GET", f"/api/conversations/{self.conversation_id}/stream"
                    ) as response:
                        if response.status_code == 404:
                            await self._queue.put(
                                BridgeStatus("reconnecting", "conversation not found")
                            )
                            await self._queue.put(None)
                            return
                        if response.status_code >= 400:
                            raise PiDurableError(
                                f"SSE stream failed with HTTP {response.status_code}",
                                status=response.status_code,
                            )
                        delay = self.bridge.settings.sse_reconnect_min
                        if has_connected:
                            await self._queue.put(BridgeStatus("connected"))
                        has_connected = True
                        buffer: list[str] = []
                        async for line in response.aiter_lines():
                            if self._closed:
                                return
                            if line == "":
                                if buffer:
                                    block = "\n".join(buffer)
                                    buffer.clear()
                                    if self._apply_sse_block(block, baseline=baseline):
                                        # Baseline snapshot consumed; later updates stream normally.
                                        baseline = False
                                continue
                            buffer.append(line)
                        if buffer:
                            if self._apply_sse_block("\n".join(buffer), baseline=baseline):
                                baseline = False
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # network error, malformed stream, timeout
                log.warning("Pi Durable SSE for conversation %s: %s", self.conversation_id, exc)
                await self._queue.put(BridgeStatus("reconnecting", str(exc)))
            # The server closes the stream (`end` event) or the connection failed.
            if self._closed:
                return
            await asyncio.sleep(delay)
            delay = min(self.bridge.settings.sse_reconnect_max, delay * 2)

    def _apply_sse_block(self, block: str, *, baseline: bool) -> bool:
        """Apply one SSE block; returns True when the baseline snapshot was consumed."""
        event, data = _parse_sse_block(block)
        if not data:
            return False
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            log.warning("Ignoring malformed SSE JSON for conversation %s", self.conversation_id)
            return False
        if event in {"snapshot", "update"}:
            value = payload.get("value") if isinstance(payload, dict) else None
            if isinstance(value, dict):
                use_baseline = baseline and event == "snapshot"
                events = self._reducer.apply(value, baseline=use_baseline)
                for item in events:
                    self._queue.put_nowait(item)
                return use_baseline
        return False


# ---------------------------------------------------------------------------
# Bridge
# ---------------------------------------------------------------------------


class PiDurableBridge:
    name = "pi-durable"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._auth = {"Authorization": f"Bearer {settings.pi_durable_token}"} if settings.pi_durable_token else {}

    def _client_kwargs(self) -> dict[str, Any]:
        timeout = httpx.Timeout(self.settings.pi_durable_timeout, connect=self.settings.pi_durable_timeout)
        headers = {"Accept": "application/json", **self._auth}
        if self.settings.pi_durable_socket:
            transport = httpx.AsyncHTTPTransport(uds=self.settings.pi_durable_socket)
            return {
                "transport": transport,
                "base_url": "http://pi-durable",
                "headers": headers,
                "timeout": timeout,
            }
        return {
            "base_url": self.settings.pi_durable_url.rstrip("/"),
            "headers": headers,
            "timeout": timeout,
        }

    async def start(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(**self._client_kwargs())

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def stream_client(self) -> httpx.AsyncClient:
        """A fresh client with no read timeout; SSE responses stay open."""
        headers = {"Accept": "text/event-stream", **self._auth}
        if self.settings.pi_durable_socket:
            transport = httpx.AsyncHTTPTransport(uds=self.settings.pi_durable_socket)
            return httpx.AsyncClient(
                transport=transport,
                base_url="http://pi-durable",
                headers=headers,
                timeout=httpx.Timeout(self.settings.pi_durable_timeout, read=None),
            )
        return httpx.AsyncClient(
            base_url=self.settings.pi_durable_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(self.settings.pi_durable_timeout, read=None),
        )

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            await self.start()
        assert self._client is not None
        return self._client

    async def _request(self, method: str, path: str, *, json_body: Any = None) -> Any:
        client = await self._ensure_client()
        try:
            response = await client.request(method, path, json=json_body)
        except httpx.HTTPError as exc:
            raise PiDurableError(f"Pi Durable request failed: {exc}") from exc
        if response.status_code >= 400:
            detail = ""
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    detail = str(payload.get("error") or payload.get("message") or "")
            except ValueError:
                detail = response.text[:200]
            raise PiDurableError(
                detail or f"Pi Durable returned HTTP {response.status_code}",
                status=response.status_code,
            )
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise PiDurableError("Pi Durable returned a non-JSON response") from exc

    async def health(self) -> dict[str, Any]:
        try:
            payload = await self._request("GET", "/api/health")
        except PiDurableError as exc:
            return {"ok": False, "error": str(exc)}
        if isinstance(payload, dict):
            return {"ok": payload.get("status") == "ok", **payload}
        return {"ok": False}

    async def list_conversations(self) -> list[ConversationSummary]:
        payload = await self._request("GET", "/api/conversations")
        raw = payload.get("conversations") if isinstance(payload, dict) else None
        result: list[ConversationSummary] = []
        for item in raw or []:
            if isinstance(item, dict) and isinstance(item.get("id"), (int, float)):
                result.append(
                    ConversationSummary(
                        id=int(item["id"]),
                        title=str(item.get("title") or "New conversation"),
                        updated_at=int(item.get("updatedAt") or 0),
                    )
                )
        return result

    async def create_conversation(self) -> ConversationSummary:
        payload = await self._request("POST", "/api/conversations")
        if not isinstance(payload, dict) or payload.get("id") is None:
            raise PiDurableError("Pi Durable did not return a conversation id")
        new_id = int(payload["id"])
        for conversation in await self.list_conversations():
            if conversation.id == new_id:
                return conversation
        return ConversationSummary(id=new_id, title="New conversation")

    async def submit(
        self,
        conversation_id: int,
        content: str,
        *,
        when_busy: str | None = None,
        request_id: str | None = None,
    ) -> SubmitResult:
        body: dict[str, Any] = {"content": content}
        if when_busy:
            body["whenBusy"] = when_busy
        if request_id:
            body["requestId"] = request_id
        payload = await self._request(
            "POST", f"/api/conversations/{conversation_id}/messages", json_body=body
        )
        submission_id = payload.get("id") if isinstance(payload, dict) else ""
        return SubmitResult(submission_id=str(submission_id or ""))

    async def abort(self, conversation_id: int) -> None:
        await self._request("POST", f"/api/conversations/{conversation_id}/abort")

    async def record_user_turn(self, conversation_id: int, text: str) -> ChatMessage:
        payload = await self._request(
            "POST",
            f"/api/conversations/{conversation_id}/voice-continuation",
            json_body={"text": text},
        )
        entry_id = ""
        timestamp = 0
        if isinstance(payload, dict):
            entry_id = str(payload.get("id") or payload.get("entryId") or "")
            raw_ts = payload.get("timestamp")
            if isinstance(raw_ts, (int, float)):
                timestamp = int(raw_ts)
        return ChatMessage(id=entry_id, role="user", text=text, timestamp=timestamp)

    def subscribe(self, conversation_id: int) -> PiDurableSubscription:
        return PiDurableSubscription(self, conversation_id)
