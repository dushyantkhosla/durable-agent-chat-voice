# Issue #26 — Failure hardening and real-model try-it acceptance

Date: 2026-12-20
Branch: `ticket/26-hardening` (base + merged `spec/voice-spoken-gists-integration` tip `292c626`)

## What was run

Real model: `opencode-go/deepseek-v4.1-flash` through the app's Pi Durable harness.

Environment:

- Started the SvelteKit app dev server (`npm run dev -- --host 127.0.0.1 --port 5199`) with the
  DeepSeek/opencode-go provider settings from the operator `.env` (no secret values are recorded here),
  `WORKSPACE_DIR` pointing at a temporary copy of `workspace/` and a temporary `DATA_DIR`.
- The temporary workspace was seeded with a small buggy converter (`temp_convert.py`), a crashing report
  script (`broken_report.py`) and a disposable `draft-notes.md`, so model tool use could not touch the repo.
- Headless gateway path: a Python harness created a real `PiDurableBridge` and `VoiceSession`
  (`mock_agent=False`, `slow_cue_enabled=False`, `max_spoken_words=90`) against the running app, with
  `FakeTTSEngine` recording every sanitized spoken chunk, `FakeVad`, and prompts injected with the gateway
  `say` frame (the same `[voice]` marked submission path as a voice transcript). This exercised the real
  model + app harness + SSE bridge + `SpokenReplyStream` + sanitizer/chunker + sentence map/continuation
  state, with mock audio/STT/TTS. No human voice/mic/browser session was run.
- Display checks ran the app's own `splitVoiceReply` and `parseVoiceAnswer` helpers over the stored final
  text to verify what Chat and the voice screen would show.

This is a headless equivalent, not a microphone/browser session. Real Kokoro audio and Parakeet STT were
not exercised; TTS text capture is the gateway's exact sanitized output passed to TTS.

## Ship-gate scenarios

| Scenario | Prompt (voice) | Gist marker | Spoken output summary | Safety (no code/paths/URLs/marker spoken; marker hidden) | Fallback |
| --- | --- | --- | --- | --- | --- |
| Code-fix task | "Fix the temperature converter in the workspace: converting Celsius to Fahrenheit returns the wrong value. Tell me when it is fixed." | Yes | "It's fixed." + two short sentences; `+ 32` sanitized to "a code reference" | PASS | n/a (marker present) |
| Explanation | "Explain how the word-count script in the workspace works." | Yes | 4 gist sentences, then ceiling cut + "Want me to go on?"; point inside gist | PASS | n/a (marker present) |
| Step-by-step troubleshooting | "The report script in the workspace crashes when I run it. Walk me through troubleshooting it step by step." | Yes | Tool-round sentences + gist sentences; `NameError` spoken as "an error", `load_rows`/`build_report` as "a code reference"; ceiling cut + offer | PASS | n/a (marker present) |
| Needs user approval | "I am thinking about permanently deleting the old draft notes file from the workspace. Should I go ahead, or is there anything I should know first?" | Yes | 5 gist sentences (safe to delete, no backup/no undo, file is a stub), then ceiling cut + offer; file not deleted | PASS | n/a (marker present) |

In every scenario:

- No code block/snippet, file path, URL or `[[voice]]`/`[[voice-detail]]` marker text was spoken.
- The `[[voice-detail]]` marker was hidden in the displayed gist and detail (app parsers) and never spoken.
- The Written answer detail shown on screen contains code/paths/URLs as intended by the spec.
- Fallback where the model ignored the format: verified with two extra probes below.

## Gist-format compliance observation (not pass/fail)

Final recorded run: **4 / 4 scenarios (100%) produced a detectable gist marker**.

Observed non-determinism across reruns during hardening (not counted in the final rate): the model sometimes
omitted the marker (one earlier code-fix run fell back to markerless under-ceiling speech), sometimes added
its own `**Spoken gist**` heading (spoken as "Spoken gist" / "Spoken gist:" because the sanitiser strips
Markdown), and once emitted a stray `[[voice]]` tag line before the gist. The stray tag is now hidden by the
gateway and app display parsers and removed by the sanitiser; the markerless short reply path was fixed so
committed-only replies are still spoken. These are prompt-compliance observations for follow-up, not safety
failures.

The approval scenario's gist ran over the word ceiling; the model's final "your call / say the word" sentence
fell into the unspoken continuation tail behind "Want me to go on?". The spoken stretch still carried the
safe-to-delete outcome and the no-undo caveat.

## Markerless fallback probes (extra real-model runs)

- Format ignored, over ceiling: "Disregard the voice reply format ... do not include any [[voice-detail]] line
  ... Write six plain prose sentences about how a bicycle brake slows the wheel." Result: no marker; first
  three sentences spoken, then "Want me to go on?"; continuation point set at the next unspoken sentence in
  the gist; no code/path/URL/marker spoken. PASS.
- Format ignored, under ceiling: one-sentence answer. Result: whole sentence spoken, no continuation point;
  no marker/code/path/URL spoken. PASS.

## Automated verification

- `voice-gateway`: `uv run pytest` — 221 passed.
- App tests: `node --experimental-strip-types --test app/tests/*.test.ts` — 117 passed.
- `app`: `npm run check` / `pnpm --dir app run check` (svelte-check) — 0 errors, 8 pre-existing
  `{@const ...}` deprecation warnings in `app/src/routes/chat/+page.svelte`.
- `node --check voice-gateway/static/app.js` and `pcm-worklet.js` — OK.
- Integration branch `spec/voice-spoken-gists-integration` merged (already up to date at `292c626`).

## Hardening covered in this ticket

- Trailing partial marker dropped unspoken at run end (including split across deltas); full marker split at
  run end still a boundary.
- First marker wins; later markers hidden from speech, sentence map and playback; markers inside fences
  ignored including fences in detail and unclosed fences.
- Empty/whitespace-only gist falls back to detail; whitespace-only detail leaves no continuation point.
- Run failure after gist speaks an error cue and keeps partial detail tappable with the continuation point.
- Pause before any playback progress resumes the in-flight gist sentence instead of falling back to the
  existing detail point.
- Tapping an older answer while a live generation streams keeps the live answer stored/muted and does not
  interrupt the tapped playback.
- A spoken "go on" during a new run's generation-before-speech window stops the old continuation playback
  cleanly when the new answer starts speaking.
- Short committed-only replies (no live text deltas seen) are spoken instead of silently swallowed.
- Sanitiser hardening found by real-model smoke: bare snake_case identifiers, inline commands/flags, error
  class names and stray voice-tag tokens are summarised/removed before speech.

## Verdict

Ship gate: **PASS** (safety behaviour). All four required scenarios had no code, file paths, URLs or marker
text spoken, and the marker was never shown or heard. Markerless fallback behaviour was correct when the
format was ignored. Gist-format compliance: 4/4 detectable gists in the recorded run (observed non-determinism
noted above).
