"""Sequence-replay tests for the speech ownership controller.

Events go in with a caller-supplied timestamp; exact action lists come out.
No transport, engines, or event loop are involved.
"""

from __future__ import annotations

from voice_gateway.speech_ownership import (
    CueTick,
    GenerationStarted,
    GreetingRequested,
    OutputFinished,
    RunEnded,
    RunStarted,
    SayRequested,
    SessionClosed,
    SessionStarted,
    SnapshotReceived,
    SpeechOnset,
    SpeechOwnershipController,
    TextDelta,
    TextRequested,
    TranscriptReady,
    VoiceSubmitAdmitted,
    VoiceSubmitCancelled,
    VoiceSubmitFailed,
)


def _start_owned(
    controller: SpeechOwnershipController,
    *,
    run_key: str = "run-1",
    generation: str = "gen-1",
    token: int = 1,
    now: float = 10.0,
) -> None:
    assert controller.handle(TranscriptReady(token=token), now=now) == ["submit_normal"]
    assert controller.handle(RunStarted(run_key=run_key), now=now) == ["claim_turn"]
    assert (
        controller.handle(
            GenerationStarted(run_key=run_key, generation=generation), now=now
        )
        == []
    )


def test_owned_run_and_armed_generation_control_what_speaks() -> None:
    controller = SpeechOwnershipController("interrupt")

    assert controller.handle(SessionStarted(), now=0.0) == []
    assert controller.handle(SnapshotReceived(active=False, run_key=None, initial=True), now=0.0) == []
    assert controller.handle(TranscriptReady(token=1), now=1.0) == ["submit_normal"]
    assert controller.handle(RunStarted(run_key="run-1"), now=2.0) == ["claim_turn"]
    assert controller.owned_run_key == "run-1"
    assert controller.speakable_generation is None
    assert controller.last_text_activity == 2.0

    assert controller.handle(GenerationStarted(run_key="run-1", generation="gen-1"), now=3.0) == []
    assert controller.speakable_generation == "gen-1"
    assert controller.last_text_activity == 3.0
    assert controller.handle(GenerationStarted(run_key="other", generation="gen-x"), now=3.5) == []
    assert controller.speakable_generation == "gen-1"

    assert controller.handle(TextDelta(run_key="run-1", generation="gen-1"), now=4.0) == ["speak"]
    assert controller.last_text_activity == 4.0
    assert controller.handle(TextDelta(run_key="run-1", generation="gen-9"), now=5.0) == []
    assert controller.last_text_activity == 4.0
    assert controller.handle(TextDelta(run_key="other", generation="gen-1"), now=6.0) == []
    assert controller.last_text_activity == 4.0

    assert controller.handle(GenerationStarted(run_key="run-1", generation="gen-2"), now=7.0) == [
        "flush_speech"
    ]
    assert controller.speakable_generation == "gen-2"
    assert controller.last_text_activity == 7.0
    assert controller.handle(GenerationStarted(run_key="run-1", generation="gen-2"), now=8.0) == []

    assert controller.handle(RunEnded(run_key="run-1"), now=9.0) == ["flush_speech", "remote_idle"]
    assert controller.owned_run_key is None
    assert controller.speakable_generation is None
    assert controller.continuation_run_key == "run-1"
    assert controller.remote_active is False
    assert controller.remote_run_key is None

    assert controller.handle(RunStarted(run_key="run-2", continuation=True), now=10.0) == ["claim_turn"]
    assert controller.owned_run_key == "run-2"
    assert controller.continuation_run_key is None
    assert controller.handle(GenerationStarted(run_key="run-2", generation="gen-2"), now=11.0) == []
    assert controller.speakable_generation == "gen-2"


def test_generation_arming_has_no_caller_supplied_run_guard() -> None:
    assert not hasattr(SpeechOwnershipController, "arm_generation")


def test_cue_requires_owned_active_matching_run_idle_output_and_elapsed_delay() -> None:
    controller = SpeechOwnershipController()
    assert controller.handle(CueTick(delay=2.0, output_active=False), now=20.0) == []

    _start_owned(controller, now=10.0)
    assert controller.owned_run_key == controller.remote_run_key == "run-1"
    assert controller.handle(CueTick(delay=2.0, output_active=False), now=11.5) == []
    assert controller.handle(CueTick(delay=2.0, output_active=True), now=12.5) == []
    assert controller.handle(CueTick(delay=2.0, output_active=False), now=12.5) == ["cue"]
    assert controller.handle(CueTick(delay=2.0, output_active=False), now=13.0) == []

    # Text activity restarts the cue delay.
    fresh = SpeechOwnershipController()
    _start_owned(fresh, now=10.0)
    assert fresh.handle(TextDelta(run_key="run-1", generation="gen-1"), now=11.0) == ["speak"]
    assert fresh.handle(CueTick(delay=2.0, output_active=False), now=12.5) == []
    assert fresh.handle(CueTick(delay=2.0, output_active=False), now=13.0) == ["cue"]

    # A new owned turn resets the once-per-turn cue.
    assert fresh.handle(RunEnded(run_key="run-1"), now=15.0) == ["flush_speech", "remote_idle"]
    assert fresh.handle(RunStarted(run_key="run-2", continuation=True), now=16.0) == ["claim_turn"]
    assert fresh.handle(GenerationStarted(run_key="run-2", generation="gen-2"), now=16.0) == []
    assert fresh.handle(CueTick(delay=2.0, output_active=False), now=17.5) == []
    assert fresh.handle(CueTick(delay=2.0, output_active=False), now=18.0) == ["cue"]

    # The owned run must still be the current remote run.
    mismatched = SpeechOwnershipController()
    _start_owned(mismatched, now=10.0)
    assert mismatched.handle(RunStarted(run_key="run-2"), now=11.0) == []
    assert mismatched.owned_run_key == "run-1"
    assert mismatched.remote_run_key == "run-2"
    assert mismatched.handle(CueTick(delay=2.0, output_active=False), now=20.0) == []

    # And the remote run must still be active.
    assert mismatched.handle(RunEnded(run_key="run-2"), now=12.0) == ["remote_idle"]
    assert mismatched.owned_run_key == "run-1"
    assert mismatched.remote_active is False
    assert mismatched.handle(CueTick(delay=2.0, output_active=False), now=20.0) == []


def test_greeting_suppresses_barge_in_until_it_finishes() -> None:
    controller = SpeechOwnershipController("interrupt")
    assert controller.handle(GreetingRequested(), now=1.0) == ["speak_greeting"]
    assert controller.greeting_active is True

    assert controller.handle(SpeechOnset(output_active=True), now=1.1) == []
    assert controller.greeting_active is True
    assert controller.owned_run_key is None
    assert controller.pending_voice is None
    assert controller.steer_claim is None

    assert controller.handle(OutputFinished(), now=2.0) == []
    assert controller.greeting_active is False
    assert controller.handle(SpeechOnset(output_active=True), now=2.1) == ["stop_audio"]


def test_greeting_is_cleared_by_claim_stop_and_session_close() -> None:
    flushed = SpeechOwnershipController()
    assert flushed.handle(GreetingRequested(), now=1.0) == ["speak_greeting"]
    assert flushed.handle(SayRequested(output_active=True), now=1.1) == ["stop_audio"]
    assert flushed.greeting_active is False

    claimed = SpeechOwnershipController()
    assert claimed.handle(GreetingRequested(), now=1.0) == ["speak_greeting"]
    assert claimed.handle(TranscriptReady(token=1), now=1.1) == ["submit_normal"]
    assert claimed.handle(RunStarted(run_key="run-1"), now=1.2) == ["claim_turn"]
    assert claimed.greeting_active is False

    closed = SpeechOwnershipController()
    assert closed.handle(GreetingRequested(), now=1.0) == ["speak_greeting"]
    assert closed.handle(SessionClosed(), now=1.1) == []
    assert closed.greeting_active is False


def test_interrupt_barge_in_stops_audio_and_aborts_once_per_onset() -> None:
    controller = SpeechOwnershipController("interrupt")
    _start_owned(controller, now=10.0)

    assert controller.handle(SpeechOnset(output_active=True), now=11.0) == [
        "stop_audio",
        "abort_remote",
    ]
    assert controller.owned_run_key is None
    assert controller.speakable_generation is None
    assert controller.remote_active is True
    assert controller.handle(SpeechOnset(output_active=True), now=12.0) == ["stop_audio"]
    assert controller.handle(RunEnded(run_key="run-1"), now=13.0) == ["remote_idle"]


def test_interrupt_onset_without_output_detaches_and_aborts() -> None:
    controller = SpeechOwnershipController("interrupt")
    _start_owned(controller, now=10.0)
    assert controller.handle(SpeechOnset(output_active=False), now=11.0) == [
        "reset_chunker",
        "abort_remote",
    ]
    assert controller.owned_run_key is None
    assert controller.remote_active is True


def test_tail_audio_barge_in_stops_without_abort_or_remote_activity() -> None:
    controller = SpeechOwnershipController("interrupt")
    assert controller.handle(SessionStarted(), now=0.0) == []
    assert controller.handle(SpeechOnset(output_active=True), now=1.0) == ["stop_audio"]
    assert controller.handle(SpeechOnset(output_active=False), now=2.0) == []
    assert controller.remote_active is False


def test_steer_onset_requests_steer_once_while_remote_run_is_active() -> None:
    controller = SpeechOwnershipController("steer")
    _start_owned(controller, now=10.0)
    assert controller.handle(SpeechOnset(output_active=False), now=11.0) == ["reset_chunker"]
    assert controller.owned_run_key is None
    assert controller.handle(TranscriptReady(token=2), now=12.0) == ["submit_steer"]
    assert controller.handle(TranscriptReady(token=3), now=13.0) == ["submit_normal"]

    ended = SpeechOwnershipController("steer")
    _start_owned(ended, now=10.0)
    assert ended.handle(SpeechOnset(output_active=False), now=11.0) == ["reset_chunker"]
    assert ended.handle(RunEnded(run_key="run-1"), now=12.0) == ["remote_idle"]
    assert ended.handle(TranscriptReady(token=2), now=13.0) == ["submit_normal"]


def test_say_and_text_prompts_apply_their_distinct_flush_and_abort_rules() -> None:
    text_loud = SpeechOwnershipController("interrupt")
    _start_owned(text_loud, now=10.0)
    assert text_loud.handle(TextRequested(output_active=True), now=11.0) == ["stop_audio"]
    assert text_loud.owned_run_key is None
    assert text_loud.remote_active is True

    text_quiet = SpeechOwnershipController("interrupt")
    _start_owned(text_quiet, now=10.0)
    assert text_quiet.handle(TextRequested(output_active=False), now=11.0) == ["reset_chunker"]
    assert text_quiet.owned_run_key is None
    assert text_quiet.pending_voice is None

    say_interrupt = SpeechOwnershipController("interrupt")
    _start_owned(say_interrupt, now=10.0)
    assert say_interrupt.handle(SayRequested(output_active=True), now=11.0) == [
        "stop_audio",
        "abort_remote",
    ]
    assert say_interrupt.owned_run_key is None

    say_quiet = SpeechOwnershipController("interrupt")
    _start_owned(say_quiet, now=10.0)
    assert say_quiet.handle(SayRequested(output_active=False), now=11.0) == ["abort_remote"]
    assert say_quiet.owned_run_key == "run-1"

    say_steer = SpeechOwnershipController("steer")
    _start_owned(say_steer, now=10.0)
    assert say_steer.handle(SayRequested(output_active=False), now=11.0) == []
    assert say_steer.owned_run_key == "run-1"

    text_clears_pending = SpeechOwnershipController("steer")
    _start_owned(text_clears_pending, run_key="run-1", now=10.0)
    text_clears_pending.handle(SpeechOnset(output_active=False), now=11.0)
    text_clears_pending.handle(TranscriptReady(token=2), now=12.0)
    assert text_clears_pending.pending_voice is not None
    assert text_clears_pending.handle(TextRequested(output_active=False), now=13.0) == [
        "reset_chunker"
    ]
    assert text_clears_pending.pending_voice is None
    assert text_clears_pending.steer_claim is None


def test_steer_admission_claims_only_the_post_steer_generation_on_same_run() -> None:
    controller = SpeechOwnershipController("steer")
    _start_owned(controller, now=10.0)
    assert controller.handle(TextDelta(run_key="run-1", generation="gen-1"), now=10.5) == ["speak"]

    assert controller.handle(SpeechOnset(output_active=True), now=11.0) == ["stop_audio"]
    assert controller.owned_run_key is None
    assert controller.remote_active is True
    assert controller.handle(TranscriptReady(token=2), now=12.0) == ["submit_steer"]
    assert controller.pending_voice is not None
    assert controller.pending_voice.token == 2
    assert controller.steer_claim is None
    assert controller.handle(VoiceSubmitAdmitted(token=2), now=12.1) == []
    assert controller.steer_claim is not None
    assert controller.steer_claim.target_run_key == "run-1"

    assert controller.handle(TextDelta(run_key="run-1", generation="gen-1"), now=12.2) == []
    assert controller.handle(GenerationStarted(run_key="run-1", generation="gen-2"), now=13.0) == [
        "claim_turn"
    ]
    assert controller.owned_run_key == "run-1"
    assert controller.speakable_generation == "gen-2"
    assert controller.pending_voice is None
    assert controller.steer_claim is None
    assert controller.handle(TextDelta(run_key="run-1", generation="gen-2"), now=13.1) == ["speak"]
    assert controller.handle(RunEnded(run_key="run-1"), now=14.0) == ["flush_speech", "remote_idle"]
    assert controller.owned_run_key is None


def test_steer_claim_clears_when_target_run_ends_without_a_new_generation() -> None:
    controller = SpeechOwnershipController("steer")
    _start_owned(controller, now=10.0)
    assert controller.handle(SpeechOnset(output_active=False), now=11.0) == ["reset_chunker"]
    assert controller.handle(TranscriptReady(token=2), now=12.0) == ["submit_steer"]
    assert controller.handle(VoiceSubmitAdmitted(token=2), now=12.1) == []
    assert controller.steer_claim is not None

    assert controller.handle(RunEnded(run_key="run-1"), now=13.0) == ["remote_idle"]
    assert controller.steer_claim is None
    assert controller.owned_run_key is None
    assert controller.handle(TranscriptReady(token=3), now=14.0) == ["submit_normal"]


def test_voice_submit_failure_and_cancellation_clear_pending_state() -> None:
    failed = SpeechOwnershipController("steer")
    _start_owned(failed, now=10.0)
    assert failed.handle(SpeechOnset(output_active=False), now=11.0) == ["reset_chunker"]
    assert failed.handle(TranscriptReady(token=2), now=12.0) == ["submit_steer"]
    assert failed.pending_voice is not None
    assert failed.handle(VoiceSubmitFailed(token=2), now=12.1) == []
    assert failed.pending_voice is None
    assert failed.steer_claim is None

    cancelled = SpeechOwnershipController("steer")
    _start_owned(cancelled, now=10.0)
    assert cancelled.handle(SpeechOnset(output_active=False), now=11.0) == ["reset_chunker"]
    assert cancelled.handle(TranscriptReady(token=2), now=12.0) == ["submit_steer"]
    assert cancelled.pending_voice is not None
    assert cancelled.handle(VoiceSubmitCancelled(token=2), now=12.1) == []
    assert cancelled.pending_voice is None
    assert cancelled.steer_claim is None


def test_resumed_run_never_claims_and_detaches_foreign_ownership() -> None:
    controller = SpeechOwnershipController()
    _start_owned(controller, now=10.0)
    assert controller.handle(RunStarted(run_key="run-1", resumed=True), now=11.0) == []
    assert controller.owned_run_key == "run-1"
    assert controller.continuation_run_key is None

    assert controller.handle(RunStarted(run_key="run-2", resumed=True), now=12.0) == [
        "reset_chunker"
    ]
    assert controller.owned_run_key is None
    assert controller.speakable_generation is None
    assert controller.remote_run_key == "run-2"
    assert controller.remote_active is True


def test_non_continuation_run_is_not_claimed_after_owned_run_ends() -> None:
    controller = SpeechOwnershipController()
    _start_owned(controller, now=10.0)
    assert controller.handle(RunEnded(run_key="run-1"), now=11.0) == ["flush_speech", "remote_idle"]
    assert controller.continuation_run_key == "run-1"

    assert controller.handle(RunStarted(run_key="run-2", continuation=False), now=12.0) == []
    assert controller.continuation_run_key is None
    assert controller.owned_run_key is None
    assert controller.handle(GenerationStarted(run_key="run-2", generation="gen-2"), now=12.5) == []
    assert controller.handle(TextDelta(run_key="run-2", generation="gen-2"), now=13.0) == []
