# Spoken gist is a separate section of the reply, not a slice of it

In a voice turn's reply, the model writes a short **Spoken gist**, then a
hidden boundary marker, then the full written detail — all in the one stored
assistant message. Only the gist is spoken, and continuing speech resumes
the exact stored detail from a **Continuation point** instead of asking the
model to regenerate it. This deliberately makes what is heard differ from
what is shown (the gist is text written for ears, stored as the reply's
opening section), because the previous approach — one written reply,
sanitised and cut off at a word ceiling — made speech a mangled excerpt that
could neither be followed nor reliably continued.

Considered options:

- **Aligned single text (status quo):** prompt for short plain prose, speak
  a sanitised prefix up to a ceiling. Transcript and audio stay word-for-word
  aligned, but the ear gets written-register text, detail is lost rather
  than deferred, and continuation depends on the model regenerating.
- **Separate editor pass:** generate the full answer, then have a second
  model call rewrite a spoken version. Guarantees a gist, but adds a model
  call (and latency, and credentials in the gateway) to every voice turn;
  the current harness exposes no structured reply format and no hook to
  rewrite a reply, so this is a follow-up only if prompt compliance proves
  poor.
