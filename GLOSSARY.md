# Pi Durable Voice

A personal agent app (SvelteKit) with a Python voice gateway that carries
spoken turns between the browser and the agent runtime.

## Language

**Prompt assembly**:
The per-request preparation that turns workspace content (soul, skills,
scripts) and hot memory into the model-visible prompt sections, under one
shared size budget.
_Avoid_: render pipeline

**Voice contract**:
The values the browser app and the voice gateway must agree on for a voice
session to work: session cookie derivation, message size cap, audio frame
shape and sample rates, and wire frame types.
_Avoid_: lockstep pair

**Speech ownership**:
Which run and generation may speak in a voice session, and when barge-in
stops audio, aborts or steers the remote run, or cues the user that the
agent is still working.
_Avoid_: turn state

**Spoken gist**:
The opening section of a **Written answer**, written to be heard aloud
rather than read.
_Avoid_: spoken summary, summary

**Written answer**:
The full text of an assistant reply as stored in the shared transcript
and shown on screen, beginning with its **Spoken gist** when one is
present.
_Avoid_: full answer

**Continuation point**:
The place inside a **Written answer** where speech last stopped and can
resume.
_Avoid_: resume cursor, bookmark
