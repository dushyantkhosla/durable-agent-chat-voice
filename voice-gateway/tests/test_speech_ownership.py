"""Sequence-replay tests for the speech ownership controller.

Events go in with a caller-supplied timestamp; exact action lists come out.
No transport, engines, or event loop are involved.
"""

from __future__ import annotations

from voice_gateway.speech_ownership import (
    CueTick,
    GenerationStarted,
    RunEnded,
    RunStarted,
    SessionStarted,
    SnapshotReceived,
    SpeechOwnershipController,
    TextDelta,
    TranscriptReady,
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
