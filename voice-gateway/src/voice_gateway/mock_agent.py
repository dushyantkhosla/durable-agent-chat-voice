"""Deterministic in-process mock of Pi Durable for `--mock-agent`.

It follows the same bridge contract as the real service: conversations,
streaming assistant text, abort, steer/follow-up, and automatic profile memory.
Mock memory is process-local by design; the real service's memory is durable.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal

from .pi_bridge import (
    AgentEvent,
    AgentSnapshot,
    BridgeStatus,
    ChatMessage,
    ConversationSummary,
    GenerationStarted,
    RunEnded,
    RunStarted,
    SubmitResult,
    TextDelta,
)
from .spoken_reply import VOICE_DETAIL_MARKER

_STOPWORDS = {
    "a", "an", "and", "are", "about", "am", "as", "at", "be", "but", "by", "can",
    "do", "does", "for", "from", "have", "hello", "hey", "hi", "i", "in", "is",
    "it", "know", "me", "my", "of", "on", "or", "please", "remember", "tell",
    "that", "the", "this", "to", "was", "we", "what", "when", "where", "who",
    "you", "your",
}


@dataclass
class _Fact:
    id: str
    key: str
    value: str
    text: str
    category: str

    def spoken(self) -> str:
        return self.text[0].lower() + self.text[1:] if self.text else self.text


@dataclass
class _MockConversation:
    id: int
    title: str = "New conversation"
    updated_at: int = 0
    messages: list[ChatMessage] = field(default_factory=list)
    next_message_id: int = 1
    next_run_id: int = 1
    run_key: str | None = None
    active_task: asyncio.Task[None] | None = None
    pending: deque[tuple[ChatMessage, str | None]] = field(default_factory=deque)
    partial_text: str = ""
    subscribers: set[asyncio.Queue[AgentEvent | None]] = field(default_factory=set)

    def add_message(self, role: Literal["user", "assistant"], text: str) -> ChatMessage:
        message = ChatMessage(
            id=str(self.next_message_id),
            role=role,
            text=text,
            timestamp=int(time.time() * 1000),
        )
        self.next_message_id += 1
        self.messages.append(message)
        self.updated_at = message.timestamp
        if role == "user" and (self.title == "New conversation" or not self.title):
            clean = " ".join(text.split())
            self.title = clean[:77] + "…" if len(clean) > 80 else clean
        return message

    def snapshot(self) -> AgentSnapshot:
        active = self.active_task is not None and not self.active_task.done()
        return AgentSnapshot(
            messages=list(self.messages),
            active=active,
            phase="thinking" if active else "idle",
            partial_text=self.partial_text if active else "",
            run_key=self.run_key if active else None,
        )

    def broadcast(self, event: AgentEvent | None) -> None:
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass


class _MockSubscription:
    def __init__(self, bridge: "MockAgentBridge", conversation: _MockConversation) -> None:
        self.bridge = bridge
        self.conversation = conversation
        self.queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        self._started = False
        self._closed = False

    def __aiter__(self) -> AsyncIterator[AgentEvent]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[AgentEvent]:
        if not self._started:
            self._started = True
            self.conversation.subscribers.add(self.queue)
            await self.queue.put(self.conversation.snapshot())
        while True:
            event = await self.queue.get()
            if event is None:
                return
            yield event

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.conversation.subscribers.discard(self.queue)
        await self.queue.put(None)


class MockAgentBridge:
    """Implements the same interface as PiDurableBridge without any network."""

    name = "mock-agent"

    def __init__(self, *, tool_delay: float = 2.2, delta_delay: float = 0.025) -> None:
        self.tool_delay = tool_delay
        self.delta_delay = delta_delay
        self._conversations: dict[int, _MockConversation] = {}
        self._next_conversation_id = 1
        self._facts: dict[str, _Fact] = {}
        self._started = False

    async def start(self) -> None:
        self._started = True

    async def close(self) -> None:
        for conversation in self._conversations.values():
            if conversation.active_task and not conversation.active_task.done():
                conversation.active_task.cancel()
            conversation.broadcast(None)
        self._started = False

    async def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "status": "ok",
            "agent": "Mock Agent",
            "mock": True,
            "model": "deterministic-mock",
        }

    async def list_conversations(self) -> list[ConversationSummary]:
        items = [
            ConversationSummary(id=c.id, title=c.title, updated_at=c.updated_at)
            for c in self._conversations.values()
        ]
        return sorted(items, key=lambda c: (-c.updated_at, -c.id))

    async def create_conversation(self) -> ConversationSummary:
        conversation = _MockConversation(id=self._next_conversation_id)
        self._next_conversation_id += 1
        self._conversations[conversation.id] = conversation
        return ConversationSummary(id=conversation.id, title=conversation.title, updated_at=0)

    def _conversation(self, conversation_id: int) -> _MockConversation:
        conversation = self._conversations.get(conversation_id)
        if conversation is None:
            raise LookupError(f"Conversation {conversation_id} not found")
        return conversation

    async def submit(
        self,
        conversation_id: int,
        content: str,
        *,
        when_busy: str | None = None,
        request_id: str | None = None,
    ) -> SubmitResult:
        conversation = self._conversation(conversation_id)
        message = conversation.add_message("user", content)
        busy = conversation.active_task is not None and not conversation.active_task.done()

        if busy and when_busy == "steer":
            # Cooperative steer: abandon the rest of the current answer, keep
            # its already emitted prefix, then run the new input immediately.
            conversation.pending.clear()
            conversation.pending.append((message, when_busy))
            conversation.active_task.cancel()  # type: ignore[union-attr]
        else:
            conversation.pending.append((message, when_busy))
            if not busy:
                self._start_next(conversation)
        return SubmitResult(submission_id=f"mock-{uuid.uuid4().hex[:10]}")

    async def abort(self, conversation_id: int) -> None:
        conversation = self._conversation(conversation_id)
        conversation.pending.clear()
        if conversation.active_task and not conversation.active_task.done():
            conversation.active_task.cancel()

    async def record_user_turn(self, conversation_id: int, text: str) -> ChatMessage:
        """Append a display-only user turn without starting an assistant run."""
        conversation = self._conversation(conversation_id)
        message = conversation.add_message("user", text)
        conversation.broadcast(conversation.snapshot())
        return message

    def subscribe(self, conversation_id: int) -> _MockSubscription:
        return _MockSubscription(self, self._conversation(conversation_id))

    # -- mock agent loop ---------------------------------------------------

    def _start_next(self, conversation: _MockConversation) -> None:
        if not conversation.pending:
            return
        if conversation.active_task and not conversation.active_task.done():
            return
        message, _ = conversation.pending.popleft()
        conversation.active_task = asyncio.create_task(
            self._run_turn(conversation, message), name=f"mock-run-{conversation.id}"
        )

    async def _run_turn(self, conversation: _MockConversation, user_message: ChatMessage) -> None:
        run_number = conversation.next_run_id
        conversation.next_run_id += 1
        run_key = f"mock-task-{conversation.id}-{run_number}"
        conversation.run_key = run_key
        conversation.partial_text = ""
        generation = f"{run_key}:gen-1"
        conversation.broadcast(RunStarted(run_key=run_key, resumed=False))
        conversation.broadcast(GenerationStarted(run_key=run_key, generation=generation))
        chunks: list[str] = []
        try:
            reply, new_facts, delay = self._compose_reply(user_message.text)
            if delay > 0:
                await asyncio.sleep(delay)
            # Stream in word-sized deltas, preserving whitespace.
            for piece in re.findall(r"\S+\s*", reply):
                await asyncio.sleep(self.delta_delay)
                chunks.append(piece)
                conversation.partial_text += piece
                conversation.broadcast(TextDelta(run_key=run_key, delta=piece, generation=generation))
            final = "".join(chunks).strip()
            if final:
                conversation.add_message("assistant", final)
        except asyncio.CancelledError:
            final = "".join(chunks).strip()
            if final:
                conversation.add_message("assistant", final)
            self._finish_turn(conversation, run_key=run_key, final_text=final)
            raise
        self._finish_turn(conversation, run_key=run_key, final_text=final)

    def _finish_turn(self, conversation: _MockConversation, *, run_key: str, final_text: str) -> None:
        # Clear the active marker before broadcasting the idle snapshot so the
        # snapshot really says active=False, then start any queued next turn.
        conversation.active_task = None
        conversation.partial_text = ""
        conversation.run_key = None
        conversation.broadcast(conversation.snapshot())
        conversation.broadcast(RunEnded(run_key=run_key, final_text=final_text))
        if conversation.pending:
            self._start_next(conversation)

    # -- deterministic automatic memory -----------------------------------

    def _extract_facts(self, text: str) -> list[_Fact]:
        found: list[_Fact] = []

        def add(fid: str, key: str, value: str, sentence: str, category: str) -> None:
            value = " ".join(value.strip(" \t\n.,;:!?").split())
            if not value:
                return
            fact = _Fact(id=fid, key=key, value=value, text=sentence.format(value=value), category=category)
            self._facts[fid] = fact
            found.append(fact)

        def clean(value: str) -> str:
            # Stop before a conjunction that starts another fact.
            value = re.split(r"\s+(?:and|but)\s+(?:i|my|i'm|i’m|i've|i’ve)\b", value, maxsplit=1, flags=re.I)[0]
            return value.strip(" \t\n.,;:!?")

        m = re.search(
            r"\b(?i:my name is|call me|i go by)\s+([A-Za-z][\w'’.-]*(?:\s+[A-Z][\w'’.-]*)?)",
            text,
        )
        if m:
            value = clean(m.group(1))
            if value.lower() not in {"allergic", "based", "from", "working", "vegetarian", "vegan"}:
                add("profile.name", "name", value, "Your name is {value}.", "name")

        m = re.search(
            r"\b(?:i live in|i'm based in|i am based in|i've moved to|i moved to|i'm from|i am from)\s+(.+?)(?=\s+(?:and|but)\s+|[,.;!?]|$)",
            text,
            re.I,
        )
        if m:
            value = clean(m.group(1))
            add("profile.location", "location", value, "You live in {value}.", "location")

        for m in re.finditer(
            r"\b(?:i'm|i am|i’m)\s+allergic to\s+(.+?)(?=\s+(?:and|but)\s+(?:i|my)\b|[,.;!?]|$)",
            text,
            re.I,
        ):
            value = clean(m.group(1))
            slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
            add(f"profile.allergy.{slug}", "allergy", value, "You're allergic to {value}.", "allergy")

        m = re.search(
            r"\b(?:i work as|i'm working as|i am working as)\s+(.+?)(?=\s+(?:and|but)\s+|[,.;!?]|$)",
            text,
            re.I,
        )
        if m:
            add("profile.work", "work", clean(m.group(1)), "You work as {value}.", "work")

        for m in re.finditer(
            r"\bi (?:really )?(?:like|love|enjoy)\s+(.+?)(?=\s+(?:and|but)\s+(?:i|my)\b|[,.;!?]|$)",
            text,
            re.I,
        ):
            value = clean(m.group(1))
            slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
            add(f"profile.like.{slug}", "like", value, "You like {value}.", "preference")

        m = re.search(
            r"\bi prefer\s+(.+?)(?=\s+(?:and|but)\s+(?:i|my)\b|[,.;!?]|$)", text, re.I
        )
        if m:
            value = clean(m.group(1))
            slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
            add(f"profile.prefer.{slug}", "prefer", value, "You prefer {value}.", "preference")

        m = re.search(
            r"\bmy favou?rite\s+([\w ]+?)\s+is\s+(.+?)(?=\s+(?:and|but)\s+|[,.;!?]|$)", text, re.I
        )
        if m:
            topic = clean(m.group(1))
            value = clean(m.group(2))
            slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")
            add(f"profile.favorite.{slug}", f"favorite {topic}", value, f"Your favorite {topic} is {{value}}.", "preference")

        m = re.search(r"\bi(?:'m| am|’m)\s+(vegetarian|vegan|pescatarian)\b", text, re.I)
        if m:
            value = m.group(1).lower()
            add("profile.diet", "diet", value, "You are {value}.", "preference")

        m = re.search(r"\bremember that\s+(.+?)(?=\s+(?:and|but)\s+(?:i|my)\b|[,.;!?]|$)", text, re.I)
        if m:
            value = clean(m.group(1))
            slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:40]
            add(f"profile.note.{slug}", "note", value, "You told me: {value}.", "note")

        return found

    @staticmethod
    def _with_voice_sections(voice: bool, plain: str, gist: str, detail: str) -> str:
        if not voice:
            return plain
        return f"{gist}\n{VOICE_DETAIL_MARKER}\n{detail}"

    def _voice_sections(self, voice: bool, gist: str, detail: str) -> str:
        return self._with_voice_sections(voice, f"{gist} {detail}".strip(), gist, detail)

    def _compose_reply(self, user_text: str) -> tuple[str, list[_Fact], float]:
        text = user_text.strip()
        lower = text.lower()
        voice = text.startswith("[voice] ")
        new_facts = self._extract_facts(text)

        ask_slow = bool(re.search(r"\b(slow(?:ly)?|take your time|simulate (?:a )?tool|think hard)\b", lower))
        if new_facts:
            facts = list(self._facts.values())
            name = self._facts.get("profile.name")
            details = "; ".join(fact.spoken().rstrip(".") for fact in new_facts[:3])
            if name and any(f.key == "name" for f in new_facts):
                gist = f"Nice to meet you, {name.value}."
            else:
                gist = "Got it."
            detail = f"I'll remember that {details}."
            return self._voice_sections(voice, gist, detail), new_facts, self.tool_delay

        if ask_slow:
            return (
                self._voice_sections(
                    voice,
                    "I've finished the simulated slow tool.",
                    "That pause is where the status cue plays.",
                ),
                new_facts,
                max(self.tool_delay, 2.2),
            )

        all_facts = list(self._facts.values())
        personal_markers = (
            "my name", "who am i", "about me", "do you remember", "do you know me",
            "where do i live", "where am i", "my location", "allergic", "allergy",
            "what do i like", "what do you know", "my favorite", "my favourite", "remember about me",
        )
        asks_profile = any(marker in lower for marker in personal_markers)

        if re.search(r"\b(my name|who am i)\b", lower):
            name = self._facts.get("profile.name")
            if name:
                reply = f"Your name is {name.value}."
                detail = "I'm using the name you told me in this mock session."
            else:
                reply = "I don't know your name yet."
                detail = "Tell me your name and I'll remember it automatically."
            return self._with_voice_sections(voice, reply, reply, detail), [], 0

        if re.search(r"\b(where do i live|where am i|my location|where i live|where do you think i live)\b", lower):
            location = self._facts.get("profile.location")
            if location:
                reply = f"You live in {location.value}."
                detail = "That location came from this mock session's profile."
            else:
                reply = "I don't know where you live yet."
                detail = "Tell me where you live and I'll remember it automatically."
            return self._with_voice_sections(voice, reply, reply, detail), [], 0

        if "allerg" in lower:
            allergies = [f for f in all_facts if f.category == "allergy"]
            if allergies:
                reply = "You're allergic to " + " and ".join(f.value for f in allergies) + "."
                detail = "I keep that allergy in this mock session's profile."
            else:
                reply = "I don't know of any allergies yet."
                detail = "Tell me about any allergies and I'll remember them automatically."
            return self._with_voice_sections(voice, reply, reply, detail), [], 0

        if re.search(r"\b(what do i like|what do you know about me|what do you remember|about me|my profile|remember about me)\b", lower):
            if not all_facts:
                return (
                    self._voice_sections(
                        voice,
                        "I don't know anything about you yet.",
                        "Tell me something and I'll remember it automatically.",
                    ),
                    [],
                    0,
                )
            plain = "Here is what I know about you: " + " ".join(f.text for f in all_facts)
            return (
                self._with_voice_sections(
                    voice,
                    plain,
                    "Here is what I know about you.",
                    " ".join(f.text for f in all_facts),
                ),
                [],
                0,
            )

        # Generic retrieval: answer with a stored fact when the question shares
        # meaningful words with one of its values (or mentions its category).
        tokens = {w for w in re.findall(r"[a-z0-9']+", lower) if w not in _STOPWORDS and len(w) > 2}
        for fact in all_facts:
            value_tokens = set(re.findall(r"[a-z0-9']+", f"{fact.key} {fact.value}".lower()))
            if tokens & value_tokens:
                return (
                    self._voice_sections(
                        voice,
                        fact.text,
                        "You mentioned that earlier.",
                    ),
                    [],
                    0,
                )

        if asks_profile:
            return (
                self._voice_sections(
                    voice,
                    "I don't know that about you yet.",
                    "If you tell me, I'll remember it automatically.",
                ),
                [],
                0,
            )

        if re.fullmatch(r"(hi|hello|hey|good (morning|afternoon|evening))[\s!,.?]*", lower):
            reply = "Hi! You can hold Space to talk to me, type a message, or tell me something about yourself."
            return (
                self._with_voice_sections(
                    voice,
                    reply,
                    reply,
                    "You can also ask me to remember something about you.",
                ),
                [],
                0,
            )

        if re.search(r"\b(help|what can you do|how does this work)\b", lower):
            return (
                self._voice_sections(
                    voice,
                    "In mock mode I stream replies, remember facts about you automatically, and let you interrupt me by talking.",
                    "Try telling me your name, where you live, or something you like. Then ask me about it later.",
                ),
                [],
                0,
            )

        return (
            self._voice_sections(
                voice,
                f"I heard you say: {text} In mock mode I mainly demonstrate memory and streaming audio.",
                "Tell me something about yourself or ask what I remember.",
            ),
            [],
            0,
        )
