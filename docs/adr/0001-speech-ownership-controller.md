# Speech ownership lives in one controller module

**Speech ownership** (which run/generation may speak, and when barge-in
stops, aborts, steers, or cues) was previously split between
`TurnStateMachine` and mirrored fields on `VoiceSession` in
`voice-gateway/src/voice_gateway/session.py`, with the load-bearing rules
at call sites outside the tested unit. We decided a single controller —
events in, actions out — owns all ownership state and decisions, and
`VoiceSession` becomes the adapter that executes actions against
transport/TTS/bridge I/O, replacing the machine and its mirrors in one
change rather than migrating incrementally.

## Considered Options

- Incremental migration (controller grows decision-by-decision behind the
  old machine): rejected — it keeps two holders of one truth alive for the
  whole transition, which is the defect being removed.
- Predicate-only extraction (`cue_due`, onset decisions): rejected — state
  stays mirrored, so locality does not improve.
