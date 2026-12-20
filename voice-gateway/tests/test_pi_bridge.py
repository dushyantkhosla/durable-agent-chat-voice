from __future__ import annotations

from typing import Any

from voice_gateway.pi_bridge import (
    AgentSnapshot,
    ConversationViewReducer,
    GenerationStarted,
    RunEnded,
    RunStarted,
    TextDelta,
    extract_messages,
)


def assistant_entry(entry_id: int, text: str, *, thinking: str = "") -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    if thinking:
        content.append({"type": "thinking", "thinking": thinking})
    content.append({"type": "text", "text": text})
    return {
        "id": entry_id,
        "kind": "pi.assistant",
        "model": [{"role": "assistant", "content": content, "timestamp": 1000 + entry_id}],
    }


def user_entry(entry_id: int, text: str) -> dict[str, Any]:
    return {
        "id": entry_id,
        "kind": "pi.user",
        "model": [{"role": "user", "content": text, "timestamp": 1000 + entry_id}],
    }


def tool_entry(entry_id: int) -> dict[str, Any]:
    return {
        "id": entry_id,
        "kind": "pi.tool-result",
        "model": [{"role": "toolResult", "content": [{"type": "text", "text": "secret tool output"}]}],
    }


def view(
    entries: list[dict[str, Any]],
    *,
    run: dict[str, Any] | None = None,
    generation: dict[str, Any] | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    live: dict[str, Any] = {}
    if run is not None:
        live["run"] = run
    if generation is not None:
        live["generation"] = generation
    if tools is not None:
        live["tools"] = tools
    return {"conversation": {"id": 7}, "entries": entries, "docs": {"pi.live": live} if live else {}}


def gen(attempt: int, parts: list[dict[str, Any]], *, timestamp: int = 1234) -> dict[str, Any]:
    return {
        "attempt": attempt,
        "message": {
            "role": "assistant",
            "content": parts,
            "timestamp": timestamp,
            "responseId": f"resp-{attempt}",
        },
    }


RUN = {"taskId": 41, "inputs": [40], "turns": 0, "first": 39}


def test_extract_messages_skips_thinking_tools_and_system() -> None:
    entries = [
        user_entry(1, "Hello"),
        {"id": 2, "kind": "pi.system", "model": [{"role": "system", "content": "prompt"}]},
        tool_entry(3),
        assistant_entry(4, "Final answer", thinking="hidden reasoning"),
    ]
    messages = extract_messages(view(entries))
    assert [(m.id, m.role, m.text) for m in messages] == [
        ("1", "user", "Hello"),
        ("4", "assistant", "Final answer"),
    ]


def test_extract_messages_includes_passive_voice_continuation_entry() -> None:
    entries = [
        user_entry(1, "Explain."),
        assistant_entry(2, "Gist\n[[voice-detail]]\nDetail."),
        {
            "id": 3,
            "kind": "app.voice-continuation",
            "data": {"text": "go on", "timestamp": 123456},
        },
    ]
    messages = extract_messages(view(entries))
    assert [(m.id, m.role, m.text, m.timestamp) for m in messages] == [
        ("1", "user", "Explain.", 1001),
        ("2", "assistant", "Gist\n[[voice-detail]]\nDetail.", 1002),
        ("3", "user", "go on", 123456),
    ]


def test_reducer_streams_deltas_and_reconciles_final_entry() -> None:
    reducer = ConversationViewReducer()
    entries = [user_entry(1, "Hi")]
    initial = reducer.apply(view(entries))
    assert isinstance(initial[0], AgentSnapshot) and initial[0].active is False

    started = reducer.apply(
        view(entries, run=RUN, generation=gen(1, [{"type": "thinking", "thinking": "hmm"}]))
    )
    kinds = [type(event) for event in started]
    assert RunStarted in kinds
    assert GenerationStarted in kinds
    assert not any(isinstance(e, TextDelta) for e in started)

    first = reducer.apply(
        view(
            entries,
            run=RUN,
            generation=gen(1, [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Hello"}]),
        )
    )
    deltas = [e for e in first if isinstance(e, TextDelta)]
    assert [d.delta for d in deltas] == ["Hello"]

    second = reducer.apply(
        view(
            entries,
            run=RUN,
            generation=gen(1, [{"type": "text", "text": "Hello there"}]),
        )
    )
    assert [e.delta for e in second if isinstance(e, TextDelta)] == [" there"]

    # Repeated identical snapshot emits no audio delta.
    repeated = reducer.apply(view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "Hello there"}])))
    assert not any(isinstance(e, TextDelta) for e in repeated)

    # The committed entry has a last token that never appeared in a live update.
    final_entries = [user_entry(1, "Hi"), assistant_entry(5, "Hello there!")]
    ended = reducer.apply(view(final_entries))
    # The reconciled final-token delta must precede the final transcript
    # snapshot (so the live bubble is not left behind), which precedes RunEnded.
    assert [type(e) for e in ended] == [TextDelta, AgentSnapshot, RunEnded]
    assert ended[0].delta == "!"
    snapshot = ended[1]
    assert isinstance(snapshot, AgentSnapshot) and snapshot.active is False
    assert snapshot.messages[-1].text == "Hello there!"
    run_end = ended[2]
    assert isinstance(run_end, RunEnded)
    assert run_end.run_key == "task-41"
    assert run_end.final_text == "Hello there!"


def test_reducer_speaks_committed_answer_when_no_live_text_was_seen() -> None:
    reducer = ConversationViewReducer()
    entries = [user_entry(1, "Hi")]
    reducer.apply(view(entries))
    started = reducer.apply(view(entries, run=RUN))
    assert isinstance(started[0], RunStarted)
    assert not any(isinstance(e, GenerationStarted) for e in started)
    assert not any(isinstance(e, TextDelta) for e in started)

    final_entries = [user_entry(1, "Hi"), assistant_entry(5, "Six.")]
    ended = reducer.apply(view(final_entries))
    assert [type(e) for e in ended] == [
        GenerationStarted,
        TextDelta,
        AgentSnapshot,
        RunEnded,
    ]
    assert isinstance(ended[0], GenerationStarted)
    assert isinstance(ended[1], TextDelta)
    assert ended[1].delta == "Six."
    assert ended[1].generation == ended[0].generation
    assert ended[1].run_key == "task-41"
    run_end = ended[3]
    assert isinstance(run_end, RunEnded)
    assert run_end.final_text == "Six."


def test_new_generation_within_same_run_starts_from_zero() -> None:
    reducer = ConversationViewReducer()
    entries = [user_entry(1, "Check it")]
    reducer.apply(view(entries, run=RUN, generation=gen(1, [])))
    reducer.apply(view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "I'll check the file."}])))
    events = reducer.apply(
        view(entries, run=RUN, generation=gen(2, [{"type": "text", "text": "It is ready."}], timestamp=2222))
    )
    assert isinstance(events[0], GenerationStarted)
    deltas = [e for e in events if isinstance(e, TextDelta)]
    assert [d.delta for d in deltas] == ["It is ready."]


def test_baseline_never_replays_existing_partial_text() -> None:
    reducer = ConversationViewReducer()
    entries = [user_entry(1, "Tell me a story")]
    active_view = view(
        entries,
        run=RUN,
        generation=gen(3, [{"type": "text", "text": "Once upon a time"}]),
    )
    baseline_events = reducer.apply(active_view, baseline=True)
    assert any(isinstance(e, RunStarted) and e.resumed for e in baseline_events)
    assert not any(isinstance(e, TextDelta) for e in baseline_events)
    snap = [e for e in baseline_events if isinstance(e, AgentSnapshot)][-1]
    assert snap.partial_text == "Once upon a time"
    assert snap.active is True

    # Future append-only text is emitted incrementally.
    more = reducer.apply(
        view(entries, run=RUN, generation=gen(3, [{"type": "text", "text": "Once upon a time there was a cat."}]))
    )
    assert [e.delta for e in more if isinstance(e, TextDelta)] == [" there was a cat."]


def test_reconnect_baseline_suppresses_text_that_arrived_while_disconnected() -> None:
    reducer = ConversationViewReducer()
    entries = [user_entry(1, "Hi")]
    reducer.apply(view(entries, run=RUN, generation=gen(1, [])))
    reducer.apply(view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "One"}])))

    # While disconnected: " two three" was generated. Reconnect baselines it.
    reconnect = reducer.apply(
        view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "One two three"}])),
        baseline=True,
    )
    assert not any(isinstance(e, TextDelta) for e in reconnect)
    snap = [e for e in reconnect if isinstance(e, AgentSnapshot)][-1]
    assert snap.partial_text == "One two three"

    # Only text after the baseline is spoken.
    later = reducer.apply(view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "One two three four"}])))
    assert [e.delta for e in later if isinstance(e, TextDelta)] == [" four"]


def test_non_prefix_revision_is_not_replayed() -> None:
    reducer = ConversationViewReducer()
    entries = [user_entry(1, "Hi")]
    reducer.apply(view(entries, run=RUN, generation=gen(1, [])))
    reducer.apply(view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "Hello wor"}])))
    revised = reducer.apply(view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "Hello world"}])))
    # "Hello world" has "Hello wor" as prefix, so only "ld" is new.
    assert [e.delta for e in revised if isinstance(e, TextDelta)] == ["ld"]
    weird = reducer.apply(view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "Different text"}])))
    assert not any(isinstance(e, TextDelta) for e in weird)
    after = reducer.apply(view(entries, run=RUN, generation=gen(1, [{"type": "text", "text": "Different text!"}])))
    assert [e.delta for e in after if isinstance(e, TextDelta)] == ["!"]


def test_tool_round_handoff_marks_continuation_across_idle_gap() -> None:
    reducer = ConversationViewReducer()
    entries = [user_entry(1, "Remember this")]
    reducer.apply(view(entries))
    first_run = {"taskId": 41, "inputs": [1], "turns": 0, "first": 0}
    started = reducer.apply(view(entries, run=first_run, generation=gen(1, [])))
    assert [e.continuation for e in started if isinstance(e, RunStarted)] == [False]

    # Pi Durable can commit an idle snapshot momentarily between tasks.
    ended = reducer.apply(view(entries))
    assert isinstance(ended[-1], RunEnded)

    continuation_run = {"taskId": 42, "inputs": [1], "turns": 1, "first": 0}
    events = reducer.apply(
        view(entries, run=continuation_run, generation=gen(1, [{"type": "text", "text": "Saved."}], timestamp=2345))
    )
    starts = [e for e in events if isinstance(e, RunStarted)]
    assert len(starts) == 1 and starts[0].continuation is True

    # A new user input starts with turns=0 and different inputs: not a continuation.
    reducer.apply(view(entries, run=continuation_run, generation=gen(1, [{"type": "text", "text": "Saved."}], timestamp=2345)))
    new_entries = [*entries, user_entry(9, "Next question")]
    new_run = {"taskId": 50, "inputs": [9], "turns": 0, "first": 0}
    events = reducer.apply(view(new_entries, run=new_run, generation=gen(1, [])))
    starts = [e for e in events if isinstance(e, RunStarted)]
    assert len(starts) == 1 and starts[0].continuation is False


def test_direct_run_handoff_marks_continuation() -> None:
    reducer = ConversationViewReducer()
    entries = [user_entry(1, "Remember this")]
    first_run = {"taskId": 41, "inputs": [1], "turns": 0, "first": 0}
    reducer.apply(view(entries, run=first_run))
    continuation_run = {"taskId": 42, "inputs": [1], "turns": 1, "first": 0}
    events = reducer.apply(view(entries, run=continuation_run))
    kinds = [type(e) for e in events]
    assert kinds[:2] == [RunEnded, RunStarted]
    assert isinstance(events[1], RunStarted) and events[1].continuation is True


def test_idle_without_prior_run_emits_no_run_ended() -> None:
    reducer = ConversationViewReducer()
    events = reducer.apply(view([user_entry(1, "Hi"), assistant_entry(2, "Hello")]), baseline=True)
    assert not any(isinstance(e, RunEnded) for e in events)
    assert isinstance(events[0], AgentSnapshot)
