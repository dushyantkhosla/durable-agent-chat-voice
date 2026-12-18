"""Single owner of speech ownership state and decisions for one voice session.

The controller is pure: callers feed it events (with the current time supplied
explicitly) and execute the action strings it returns. It never touches the
transport, TTS, bridge, or event loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Union


@dataclass(frozen=True)
class PendingVoice:
    token: int
    target_run_key: str | None = None
    steer: bool = False


@dataclass(frozen=True)
class SteerClaim:
    token: int
    target_run_key: str | None


@dataclass(frozen=True)
class SessionStarted:
    pass


@dataclass(frozen=True)
class SnapshotReceived:
    active: bool
    run_key: str | None
    initial: bool


@dataclass(frozen=True)
class RunStarted:
    run_key: str
    resumed: bool = False
    continuation: bool = False


@dataclass(frozen=True)
class GenerationStarted:
    run_key: str
    generation: str


@dataclass(frozen=True)
class TextDelta:
    run_key: str
    generation: str


@dataclass(frozen=True)
class RunEnded:
    run_key: str


@dataclass(frozen=True)
class TranscriptReady:
    token: int


@dataclass(frozen=True)
class VoiceSubmitAdmitted:
    token: int


@dataclass(frozen=True)
class VoiceSubmitFailed:
    token: int


@dataclass(frozen=True)
class VoiceSubmitCancelled:
    token: int


@dataclass(frozen=True)
class SpeechOnset:
    output_active: bool


@dataclass(frozen=True)
class GreetingRequested:
    pass


@dataclass(frozen=True)
class OutputFinished:
    pass


@dataclass(frozen=True)
class SayRequested:
    output_active: bool


@dataclass(frozen=True)
class TextRequested:
    output_active: bool


@dataclass(frozen=True)
class SessionClosed:
    pass


@dataclass(frozen=True)
class CueTick:
    delay: float
    output_active: bool


Event = Union[
    SessionStarted,
    SnapshotReceived,
    RunStarted,
    GenerationStarted,
    TextDelta,
    RunEnded,
    TranscriptReady,
    VoiceSubmitAdmitted,
    VoiceSubmitFailed,
    VoiceSubmitCancelled,
    SpeechOnset,
    GreetingRequested,
    OutputFinished,
    SayRequested,
    TextRequested,
    SessionClosed,
    CueTick,
]


class SpeechOwnershipController:
    """Owns turn ownership, speech generation, barge-in, and cue decisions."""

    def __init__(self, mode: str = "interrupt") -> None:
        if mode not in {"interrupt", "steer"}:
            raise ValueError("mode must be 'interrupt' or 'steer'")
        self.mode = mode
        self.remote_active = False
        self.remote_run_key: str | None = None
        self.owned_run_key: str | None = None
        self.speakable_generation: str | None = None
        self.continuation_run_key: str | None = None
        self.pending_voice: PendingVoice | None = None
        self.steer_claim: SteerClaim | None = None
        self.greeting_active = False
        self.cue_spoken = False
        self.last_text_activity = 0.0
        self._abort_sent = False
        self._steer_requested = False

    @property
    def has_pending_turn(self) -> bool:
        return self.pending_voice is not None or self.steer_claim is not None

    def _set_remote(self, active: bool) -> None:
        self.remote_active = active
        if not active:
            self._abort_sent = False
            self._steer_requested = False

    def _claim_owned_run(self, run_key: str, now: float) -> None:
        self.owned_run_key = run_key
        self.continuation_run_key = None
        self.greeting_active = False
        self.speakable_generation = None
        self.cue_spoken = False
        self.last_text_activity = now
        self.steer_claim = None

    def _detach_speech_ownership(self) -> None:
        self.owned_run_key = None
        self.speakable_generation = None
        self.continuation_run_key = None
        self.steer_claim = None

    def handle(self, event: Event, *, now: float) -> list[str]:
        if isinstance(event, SessionStarted):
            self.last_text_activity = now
            return []

        if isinstance(event, SnapshotReceived):
            if event.run_key is not None:
                self.remote_run_key = event.run_key
            if event.initial:
                self._set_remote(event.active)
                if event.active:
                    self.last_text_activity = now
            elif event.active:
                self._set_remote(True)
            return []

        if isinstance(event, RunStarted):
            self._set_remote(True)
            self.remote_run_key = event.run_key
            if event.resumed:
                detached = False
                if self.owned_run_key is not None and self.owned_run_key != event.run_key:
                    self._detach_speech_ownership()
                    detached = True
                self.continuation_run_key = None
                return ["reset_chunker"] if detached else []
            if self.pending_voice is not None and self.owned_run_key is None:
                self.pending_voice = None
                self.steer_claim = None
                self._claim_owned_run(event.run_key, now)
                return ["claim_turn"]
            if (
                event.continuation
                and self.owned_run_key is None
                and self.continuation_run_key is not None
            ):
                self.pending_voice = None
                self.steer_claim = None
                self._claim_owned_run(event.run_key, now)
                return ["claim_turn"]
            self.continuation_run_key = None
            return []

        if isinstance(event, GenerationStarted):
            if event.run_key == self.owned_run_key:
                if self.speakable_generation is None:
                    self.speakable_generation = event.generation
                    self.last_text_activity = now
                    return []
                if self.speakable_generation != event.generation:
                    self.speakable_generation = event.generation
                    self.last_text_activity = now
                    return ["flush_speech"]
                return []
            if self.steer_claim is not None:
                self.pending_voice = None
                self._claim_owned_run(event.run_key, now)
                self.speakable_generation = event.generation
                return ["claim_turn"]
            return []

        if isinstance(event, TextDelta):
            self.remote_active = True
            if (
                event.run_key != self.owned_run_key
                or self.speakable_generation is None
                or event.generation != self.speakable_generation
            ):
                return []
            self.last_text_activity = now
            return ["speak"]

        if isinstance(event, RunEnded):
            actions: list[str] = []
            if event.run_key == self.owned_run_key:
                actions.append("flush_speech")
                self._detach_speech_ownership()
                self.continuation_run_key = event.run_key
            if event.run_key == self.remote_run_key:
                self.remote_active = False
                self.remote_run_key = None
                self._abort_sent = False
                self._steer_requested = False
                actions.append("remote_idle")
            if (
                self.steer_claim is not None
                and self.owned_run_key is None
                and event.run_key == self.steer_claim.target_run_key
            ):
                self.steer_claim = None
            return actions

        if isinstance(event, TranscriptReady):
            steer = self.mode == "steer" and self._steer_requested and self.remote_active
            self._abort_sent = False
            self._steer_requested = False
            self.pending_voice = PendingVoice(
                token=event.token,
                target_run_key=self.remote_run_key,
                steer=steer,
            )
            return ["submit_steer"] if steer else ["submit_normal"]

        if isinstance(event, VoiceSubmitAdmitted):
            pending = self.pending_voice
            if (
                pending is not None
                and pending.token == event.token
                and pending.steer
                and self.owned_run_key is None
            ):
                self.steer_claim = SteerClaim(
                    token=pending.token,
                    target_run_key=pending.target_run_key,
                )
            return []

        if isinstance(event, VoiceSubmitFailed):
            if self.pending_voice is not None and self.pending_voice.token == event.token:
                self.pending_voice = None
            self.steer_claim = None
            return []

        if isinstance(event, VoiceSubmitCancelled):
            self.pending_voice = None
            return []

        if isinstance(event, SpeechOnset):
            if (
                self.greeting_active
                and not self.remote_active
                and self.owned_run_key is None
                and self.pending_voice is None
                and self.steer_claim is None
            ):
                return []
            if not self.remote_active and not event.output_active:
                return []
            abort_action = False
            if self.remote_active:
                if self.mode == "interrupt":
                    if not self._abort_sent:
                        self._abort_sent = True
                        abort_action = True
                else:
                    self._steer_requested = True
            self.pending_voice = None
            self.steer_claim = None
            actions = ["stop_audio"] if event.output_active else []
            if event.output_active:
                self.greeting_active = False
                self._detach_speech_ownership()
            else:
                self._detach_speech_ownership()
                actions.append("reset_chunker")
            if abort_action:
                actions.append("abort_remote")
            return actions

        if isinstance(event, GreetingRequested):
            self.greeting_active = True
            return ["speak_greeting"]

        if isinstance(event, OutputFinished):
            self.greeting_active = False
            return []

        if isinstance(event, SayRequested):
            actions = []
            if event.output_active:
                actions.append("stop_audio")
                self.greeting_active = False
                self._detach_speech_ownership()
            if self.remote_active and self.mode == "interrupt":
                actions.append("abort_remote")
            return actions

        if isinstance(event, TextRequested):
            self.pending_voice = None
            self.steer_claim = None
            actions = []
            if event.output_active:
                actions.append("stop_audio")
                self.greeting_active = False
                self._detach_speech_ownership()
            else:
                self._detach_speech_ownership()
                actions.append("reset_chunker")
            return actions

        if isinstance(event, SessionClosed):
            self.greeting_active = False
            return []

        if isinstance(event, CueTick):
            if (
                self.cue_spoken
                or self.owned_run_key is None
                or not self.remote_active
                or self.owned_run_key != self.remote_run_key
                or event.output_active
                or (now - self.last_text_activity) < event.delay
            ):
                return []
            self.cue_spoken = True
            return ["cue"]

        raise TypeError(f"Unsupported speech ownership event: {event!r}")
