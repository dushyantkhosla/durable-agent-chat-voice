# Voice replies: spoken gist + written answer

Status: implemented (#21–#26, merged to `main` 2026-12-20). Real-model smoke
report: `docs/reports/issue-26-voice-spoken-gists-smoke.md`.
Terms used here are defined in `GLOSSARY.md`: **Spoken gist**,
**Written answer**, **Continuation point**, **Speech ownership**,
**Voice contract**.

## Problem

Voice answers are currently produced by prompting the model for short plain
prose, then deleting code/paths/links at speech time and cutting speech off
at a word ceiling. The result: spoken text is a mangled slice of the written
reply, detail is lost to the ear, and "go on" makes the model regenerate a
continuation that may repeat or drift from what is on screen.

## Decision summary

A voice turn's reply is written as two sections in the one stored assistant
message:

1. a **Spoken gist** — short text written to be heard, length shaped by task
   type (see Behaviour), then
2. a boundary marker line, then
3. the **Written answer** detail — the full reply as it would be written in
   Chat.

Only the gist is spoken. The detail is stored silently and shown on screen.
When speech stops before the detail is fully read, a **Continuation point**
records where it stopped, and any continuation trigger resumes reading the
stored detail from exactly that place.

The marker is the line `[[voice-detail]]` on its own. It is an internal
convention between the prompt and the gateway: it is never spoken and never
shown in Chat or on the voice screen. The first marker in a reply is the
boundary; a marker inside a fenced code block is code content, not a
boundary. Later marker lines are likewise hidden.

## Behaviour

### Producing a reply

- The `[voice]` turn rules in `workspace/soul.md` require: gist first
  (task-shaped length, see below), marker, then detail. The gist always
  carries: the outcome, anything needing the user's decision or approval,
  failures that affect the user, actions with external effect ("I've sent
  it"), and questions back to the user. Explanations, code, paths, logs and
  secondary detail belong in the detail section.
- Gist length is by task type, not one global shape: a status update is one
  line; an explanation is gist plus up to three points; troubleshooting is
  one step at a time.
- This is a prompt-level, soft guarantee. No structured-output format is
  available through the current model harness, and the voice gateway has no
  model access; neither is added by this spec.

### Speaking under normal flow

- The gateway speaks the gist incrementally as it streams, applying the
  existing text sanitiser to everything spoken (code fences, paths, URLs,
  JSON, Markdown). When the marker arrives, speech of that reply stops and
  the detail is silently stored; the **Continuation point** is set to the
  start of the detail.
- If a reply has no marker and finishes under the word ceiling, the whole
  reply is spoken as today and there is no continuation point.
- If a reply has no marker and reaches the ceiling first (the model ignored
  the format), speech stops as today and the continuation point is set to
  the next unspoken sentence of the stored reply. The markerless case is a
  first-class fallback, not an error.
- An empty gist (marker first) is malformed and falls back to the markerless
  behaviour over the detail text, so a reply is never silently swallowed.
- A gist that itself runs past the word ceiling is cut there; the
  continuation point sits inside the gist, and continuing reads the rest of
  the gist and then the detail, because the user explicitly asked to
  continue.
- The word ceiling applies per uninterrupted listening stretch. Each
  explicit continuation earns a fresh stretch; the existing fallback offer
  ("Want me to go on?") still fires when a stretch is cut.

### Continuation

Continuation is playback control, not a new question. Triggers, all
equivalent:

- short spoken continuations while a continuation point exists ("go on",
  "continue", "keep reading", "what else"),
- an on-screen Continue control,
- tapping a sentence in the **Written answer** on the voice screen
  (speaks from that sentence and moves the continuation point),
- resuming after an explicit stop/pause.

Resuming reads the stored **Written answer** from the continuation point,
sentence by sentence through the same sanitiser, advancing the point as it
goes. It never calls the model. If the detail is still streaming, playback
resumes into the live detail and speaks sentences as they are generated
until the run ends.

Routing rules:

- A spoken continuation with no active continuation point (reply fully
  read, or none pending) falls through to the model as a normal `[voice]`
  turn.
- Substantive speech ("explain that term") is a normal voice turn. When its
  reply starts speaking, it replaces the active continuation point. The
  previous answer remains tappable on the voice screen, which reactivates
  it.
- A spoken continuation utterance is recorded in the transcript as the
  user's voice turn, but generates no new assistant reply. (Recording a
  non-generating user entry may require a small app-side addition; that is
  implementation work for the tickets, not a reason to drop the behaviour.)
- Duplicate/overlapping continuation triggers while playback is already
  running are coalesced, not queued twice.

### Interruption and ownership

- Existing **Speech ownership** and barge-in behaviour govern who may speak
  and when audio stops; this spec does not change abort/steer modes.
- "Stop"/pause during playback pauses at the last completed sentence and
  keeps the continuation point. Stop during generation (before any gist)
  keeps today's behaviour.
- Barge-in with a new question replaces the active continuation point as
  described above; a plain stop/wait does not.
- Only the most recent spoken answer is voice-resumable. Older answers are
  resumable by tapping them on the voice screen.
- The continuation point is session state only. Reconnecting loses it;
  tapping the answer on the voice screen is the recovery path. Persisting
  it per conversation is a follow-up, not part of this spec.

### Screens

- Chat: the marker line is hidden; when a marker is present, the gist
  renders as a visually distinct lead paragraph and the detail follows in
  the same message. Markerless replies render exactly as today. The stored
  text (and model-visible history) retains the marker.
- Voice screen: shows the **Written answer** (marker hidden, gist as lead)
  while a reply is speaking, with the sentence currently being spoken
  highlighted. The gateway is the authority for sentence segmentation and
  tells the client which sentence is sounding, so highlight, tap targets
  and the continuation point cannot disagree. Chat remains the full record;
  tapping-to-hear is a voice-screen feature for v1.

### Failure cases

- Run fails after the gist was spoken: the existing spoken error applies;
  any partial detail already stored keeps its continuation point and can be
  tapped to hear.
- Marker split across streamed deltas: the partial marker is held, not
  spoken, mirroring the existing partial-fence hold; a trailing partial
  marker at end of run is dropped, never spoken.
- Marker never arrives and the run ends under the ceiling: whole reply was
  spoken; no continuation point.
- Detail empty after the marker: gist spoken, no continuation point.

## Out of scope

- Typed Chat replies (unchanged style and rendering, apart from marker
  hiding if a marker ever appears), typed text on the voice page, starter
  chips keep working as marked voice turns.
- Any change to speech recognition, the TTS engine, or barge-in modes.
- A second model/editor pass, provider-native structured reply formats, or
  giving the gateway model credentials.
- Persisting the continuation point across sessions; verbosity settings;
  pronunciation/dictionary tooling and number/date normalisation polish.

## Acceptance

Automated (mock agent, deterministic):

- Gist-only speech: TTS receives the gist sentences and nothing from the
  detail; the stored reply contains marker + detail.
- Marker never reaches TTS or either screen, including split across deltas
  and fake markers inside code fences.
- Continuation by voice phrase and by control resumes at the exact stored
  sentence, including live-edge resume while the detail is still streaming;
  ceiling resets per stretch.
- Barge-in with a new question replaces the active point; stop/pause keeps
  it; tapping an older answer reactivates it.
- Fallbacks: no marker under ceiling (all spoken, no point), no marker over
  ceiling (point set), empty gist, empty detail, run failure after gist.

Real-model smoke (DeepSeek configuration, by voice):

- Scenarios: a code-fix task, an explanation, step-by-step troubleshooting,
  and a case needing the user's approval.
- Ship gate is safety behaviour, not model compliance: in every scenario no
  code, file paths or URLs are spoken; the marker is never heard or seen;
  fallback behaviour is correct when the format is ignored. The rate at
  which the real model produces a detectable gist is recorded as an
  observation to inform follow-ups, not as a pass/fail.
