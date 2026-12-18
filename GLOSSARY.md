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
