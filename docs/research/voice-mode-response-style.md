# Voice-mode response style and continuation offers

> **Historical research (pre-implementation).** The implemented design supersedes the
> “1–3 short sentences” consensus discussed below: replies are now a Spoken gist plus a
> hidden `[[voice-detail]]` marker plus the full Written answer detail, with continuation
> resuming the stored text. See `docs/specs/voice-spoken-gists.md` and
> `docs/adr/0001-spoken-gist-dual-track.md`.

Research for the Pi Durable **Voice mode** (`/voice` + `voice-gateway/`) where voice and text share one
conversation transcript.

**Question:** How should a voice-mode assistant keep spoken replies short, precise, and conversational when
the agent's text replies can be long (e.g., 50+ lines of Markdown), and what is the best design for
"would you like me to elaborate?" / "shall I go on?" continuation offers?

**Date:** 2026-12-15. Sources are first-party vendor documentation, open-source voice framework docs, and
peer-reviewed HCI papers. All URLs below returned HTTP 200 on 2026-12-15 except the two ACM DOI links, which
return HTTP 403 to command-line requests (ACM bot protection); the author-hosted PDFs for both papers returned
HTTP 200 and were read in full. Quotes are verbatim (PDF ligature-extraction artifacts are normalized).

---

## 0. Repo baseline (what exists today)

Facts from this repository, used in §5:

- `workspace/soul.md` says only *"Be concise and concrete. Show the result, the command, or the file path."* and
  under **Style**: *"Use short headings and bullet lists when they improve scanability."* It has no voice-specific
  instructions.
- `app/src/routes/api/conversations/[id]/messages/+server.ts` accepts `{content, whenBusy, requestId}` and
  forwards `{ type: 'input', content, whenBusy, requestId }` to Pi Durable. **There is no modality field.**
- `voice-gateway/src/voice_gateway/session.py` submits the raw STT transcript as `content` (`_submit_voice` →
  `bridge.submit(conversation_id, text, …)`), with `requestId` prefixed `voice-`. Text turns typed on `/voice`
  go through `_handle_text` (`requestId` prefixed `text-`) and are never spoken.
- `voice-gateway/src/voice_gateway/text_sanitizer.py` converts fenced code blocks to
  *"I've written the code in the transcript."*, JSON to *"I've put the data in the transcript."*, and strips
  Markdown/URLs/paths. `SpeechTextChunker` emits **every** prose sentence as TTS chunks. `max_chunk_chars`
  (default 320, `config.py`) bounds one chunk, **not one turn** — there is no total speech-length budget.
- `app/src/routes/voice/+page.svelte` shows only the waveform/memory UI; the spoken transcript is not shown on
  `/voice`. The **Chat** page renders the same conversation as Markdown, and `workspace/artifacts` + the Artifacts
  drawer are the existing "companion text/file" surface.
- Barge-in: VAD speech onset stops audio; in default `BARGE_IN_MODE=interrupt` the gateway also aborts the active
  Pi run and later submits the transcript as a fresh turn (`steer` submits with `whenBusy="steer"` instead).
- `workspace/soul.md` is injected as a prompt section re-rendered before every request
  (`app/src/lib/server/agent/harness.ts`, `section('soul', …)`), so edits take effect on the next turn.

---

## 1. Guidance on voice-agent response style and prompting

### 1.1 "Be concise" is not enough — vendors all ask for explicit, per-case length rules

**OpenAI (Realtime API prompting guide, `gpt-realtime-2`)** is the clearest statement of the problem:

> "`gpt-realtime-2` follows length guidance best when the prompt specifies how much detail to give for each task
> type. Instead of telling the model to "be concise," define what concise means in context: direct answers, tool
> results, troubleshooting, comparisons, and escalations may each need different response lengths."
> — <https://developers.openai.com/api/docs/guides/voice-prompting>

Its recommended **Verbosity** block:

> "Direct answers: Use 1-2 short sentences."
> "Clarifying questions: Ask one question at a time."
> "Troubleshooting: Give one step at a time unless the user asks for the full procedure."
> — <https://developers.openai.com/api/docs/guides/voice-prompting>

The same page's Realtime 1.5 examples use `Length: 2–3 sentences per turn`, and preambles:
*"Use one short sentence. Do not exceed two short sentences unless the user needs an explanation before a
high-impact action."* It also warns:

> "Prompt precision matters more — Replace broad guidance like "be helpful" with clear trigger, action, and
> exception rules: when to act, what to do, and when not to do it."
> "Instruction conflicts are more costly — Remove overlapping `always`, `never`, `only`, and `must` rules unless
> they are truly required. Define priority when rules compete."
> — <https://developers.openai.com/api/docs/guides/voice-prompting>

For GPT-Live, OpenAI adds a *"use only when testing shows a need"* framing for length rules:

> "For routine questions, give one or two short sentences.
> For troubleshooting, give one step and wait for the user."
> — <https://developers.openai.com/api/docs/guides/live-prompting> (Appendix: Optional controls → Response length)

**LiveKit Agents (Prompting guide):**

> "Additionally, all voice agents, even those using a realtime native speech model, must be instructed to be
> concise as most users are not patient with long monologues."
> — <https://docs.livekit.io/agents/start/prompting/>

Its recommended output rules:

> "Respond in plain text only. Never use JSON, markdown, lists, tables, code, emojis, or other complex formatting."
> "Keep replies brief by default: one to three sentences. Ask one question at a time."
> — <https://docs.livekit.io/agents/start/prompting/>

LiveKit also explains why the middle LLM needs this explicitly: in an STT–LLM–TTS pipeline *"the LLM in the
middle has no built-in understanding of its own position in a voice pipeline. From its perspective, it's operating
in a traditional text-based environment."* (<https://docs.livekit.io/agents/start/prompting/>)

**Deepgram (Prompting Voice Agents):**

> "**Turns are short.** One or two sentences per turn. Long responses increase time-to-first-word and get
> interrupted."
> "Keep responses to one or two short sentences. Never use markdown, bullet points, or brackets in your output."
> — <https://developers.deepgram.com/docs/prompting-voice-agents>

Deepgram's full example prompt tightens this further: *"Keep responses concise: 1-2 sentences (under 120
characters typically, max 300 for complex information)"*
(<https://developers.deepgram.com/docs/prompting-voice-agents>).

**Vapi (Voice AI Prompting Guide):**

> "**Spoken responses must be concise.** LLMs trained on text are verbose by default. A multi-paragraph response
> that works in chat becomes a monologue the caller forgets."
> "**Turn-taking replaces scrolling.** Information is fleeting."
> — <https://docs.vapi.ai/prompting-guide>

> "Keep responses to one or two sentences maximum"
> "Never list more than three options at a time."
> — <https://docs.vapi.ai/prompting-guide>

**ElevenLabs (Agents prompting guide):**

> "Keep responses concise (under 3 sentences) unless the user requests detailed explanations."
> — <https://elevenlabs.io/docs/eleven-agents/best-practices/prompting-guide>

**Amazon Alexa (Alexa Design Guide — "Be brief"):**

> "Write responses that can be read out by a human in one or two breaths"
> "Give only one to a few options at a time, depending on the length or complexity of the options"
> — <https://developer.amazon.com/en-US/alexa/alexa-haus/design-principles/be-brief>

**Google (Gemini Live API best practices)** puts progressive disclosure directly in its reference career-coach
system instruction:

> "Keep your responses short and progressively disclose more information if the client requests it. Don't repeat
> back what the client says back to them. Each response you give should be a net new addition to the
> conversation, not a recap of what the client said."
> — <https://ai.google.dev/gemini-api/docs/live-api/best-practices>

It also recommends structuring system instructions as **persona → conversational rules → tool calls → guardrails**
and *"Put these rules in the order you expect the model to follow."*
(<https://ai.google.dev/gemini-api/docs/live-api/best-practices>).

**Anthropic:** The public Claude Help Center describes Claude voice mode's mechanics (hands-free/push-to-talk,
interrupting by speaking, switching between text and voice, transcripts saved in chat history) but publishes **no
first-party style or brevity prompt guidance** for voice mode. The page does confirm the shared-transcript pattern:

> "Seamlessly switch between text and voice within the same conversation."
> "You can switch between text and voice within the same conversation. Your previous context carries over, so you
> don't lose anything when you switch."
> "Your speech is converted to text, the recording is deleted, and the transcript is saved in your chat history."
> — <https://support.claude.com/en/articles/11101966-use-voice-mode>

Third-party "leaked prompt" repos describing Claude voice mode were not treated as primary sources and are not
relied on here.

### 1.2 Spoken register vs. written register

- **No Markdown, lists, tables, code, URLs, or bracket tags** — TTS reads symbols literally. Deepgram: *"TTS reads
  characters literally — `**important**` becomes "star star important star star." No markdown, bullet lists,
  headers, or code blocks."* (<https://developers.deepgram.com/docs/prompting-voice-agents>) Vapi: *"no numbered or
  bulleted lists (use natural connectors like "first... then... finally..."); and no links or URLs unless
  explicitly spoken character by character."* (<https://docs.vapi.ai/prompting-guide>) LiveKit forbids JSON,
  Markdown, lists, tables, code, emojis (<https://docs.livekit.io/agents/start/prompting/>).
- **Write for the ear:** spoken forms for dates, money, phone numbers, IDs (Vapi; Deepgram; ElevenLabs
  text normalization; LiveKit output rules). OpenAI recommends understandable phrasing and separating language
  from accent in realtime prompts (<https://developers.openai.com/api/docs/guides/voice-prompting>).
- **Register:** GPT-Live recipes show register set by explicit wording — e.g. casual: *"Use contractions, familiar
  words, and natural everyday phrases"* (<https://developers.openai.com/api/docs/guides/live-prompting>,
  Formality → Casual). LiveKit warns that *"By default, LLMs produce clean, grammatically polished text… Read aloud,
  written-style text sounds flat or robotic."* (<https://docs.livekit.io/agents/start/prompting/>)
- **Avoid stalling narration:** Deepgram recommends writing *"as if the information is already in front of it"*
  rather than "let me check"; model-generated preambles should be reserved for genuinely slow tool work
  (OpenAI: one short sentence when a preamble is warranted) (<https://developers.deepgram.com/docs/prompting-voice-agents>,
  <https://developers.openai.com/api/docs/guides/voice-prompting>).

### 1.3 Handling long answers: summarize + offer, don't monologue

- Gemini's example instruction above is the canonical **progressive disclosure** instruction in a first-party
  Live API doc ("progressively disclose more information if the client requests it").
- Vapi names the anti-pattern and the fix:

  > "**Long monologues.** Listing five plan features back-to-back is a chat pattern. In voice, offer two and ask
  > if they want to hear more."
  > — <https://docs.vapi.ai/prompting-guide>

- ElevenLabs conditions brevity on the user asking for detail ("unless the user requests detailed explanations").
- OpenAI distinguishes **material worth saying now vs. later**: the "Chatty" coding-assistant recipe says *"Answer
  the question actually asked; save additional comparisons or conversions for a follow-up. On a follow-up, answer
  directly and add one useful explanation. Avoid repeated acknowledgments, generic thanks-for-waiting lines, and
  closing offers."* The "Concise" recipe is stricter: *"For a follow-up, answer only what was asked and stop. No
  recap, optional explanation, or offer."* (<https://developers.openai.com/api/docs/guides/live-prompting>,
  Personality during tool calls). The lesson: make offers **conditional** on there being more, not a ritual at the
  end of every turn.
- Alexa's "Be brief" and "Be multimodal" both route long-lived detail away from speech:

  > "Avoid reading out lengthy data that can be sent to the customer's Alexa app for reference such as phone numbers
  > and email addresses."
  > "Send a card to the customer's Alexa app when it needs to share information that's easy to forget if it's only
  > read out verbally"
  > — <https://developer.amazon.com/en-US/alexa/alexa-haus/design-principles/be-brief>

  > "Leverage touch interactions where voice may not be ideal (such as displaying long lists to scroll)"
  > "when your customer has a screen, there may be instances where you can shorten the VUI response because they
  > customer can see the additional detail on screen"
  > — <https://developer.amazon.com/en-US/alexa/alexa-haus/design-principles/be-multimodal>

- OpenAI's GPT-Live architecture guidance separates speaking behaviour from backend work: *"Keep speaking behavior
  in the live model's prompt and business rules in the backend prompt."*
  (<https://developers.openai.com/api/docs/guides/voice-agents>) and *"Use `session.instructions` for the
  assistant's role, speaking style, and when to ask the backend for help. Give the backend model or agent the
  procedures and tools…"* (<https://developers.openai.com/api/docs/guides/live-prompting>).

---

## 2. Concrete patterns for long content and continuation offers

| Pattern | What it looks like | Primary sources |
| --- | --- | --- |
| **Summarize, then offer** | 1–3 sentence answer; if more exists, one short question ("Want the details?"); only continue after user assent | Gemini best practices ("progressively disclose more information if the client requests it"); Vapi ("offer two and ask if they want to hear more"); ElevenLabs ("unless the user requests detailed explanations") |
| **Chunked delivery, user-driven** | Next chunk continues where the last stopped; one idea per turn; no recap | Gemini: "net new addition to the conversation, not a recap"; OpenAI Realtime truncation: model knows where it was interrupted so "it can continue the conversation naturally" |
| **Accept natural continuation intents** | "yes", "go on", "more", "continue", "next", "go back", "repeat"; synonyms/partial phrases accepted | Alexa Lists: "Support common commands like "next" "more" "go back" and "repeat""; "Allow customers to select options using natural language, including synonyms and partial titles" |
| **Paginate lists** | State there is more, read a few items, ask; offer next page | Alexa Lists: "Paginate long lists. Indicate the pagination to the customer in some way verbally & visually"; "Prompt customers for their choice *after* reading their options" |
| **Companion transcript / screen** | Full detail in chat transcript, card, artifact, or file; voice points to it | Alexa Be Brief / Be Multimodal; Claude voice mode saves transcript in chat; Pi Durable's shared Chat view + `workspace/artifacts` |
| **Barge-in stops the answer; don't auto-resume a replaced answer** | Stop speaking immediately; respond to the new request; do not resume an answer the user replaced | GPT-Live: "Interruption policy: Stop speaking when the user interrupts…"; "Respond to the user's latest request. Don't resume an answer they've replaced."; Gemini Live: discard client audio buffer on `interrupted` |
| **Context reflects what was actually heard** | Remove unplayed output from the model's context after an interruption | OpenAI Realtime: "removing the unplayed portion of the model's last response from the conversation" |

### 2.1 Continuation offers: what good looks like

1. **Placement:** at the end of a turn, after the useful content, as one short question (Alexa: prompt *after*
   reading options; Vapi: "offer two and ask if they want to hear more"). Never lead with "Would you like me to…"
   before giving the answer.
2. **Conditional:** only when material remains that the user might plausibly want. ChatGPT-style closing offers on
   every answer are explicitly discouraged by OpenAI's GPT-Live "Chatty" recipe ("Avoid… closing offers") when the
   answer is already complete. If you have nothing more, stop.
3. **Specific:** name what would come next ("Want the two-line version of the setup steps?") beats a generic
   "Would you like me to elaborate?". OpenAI's precision guidance ("clear trigger, action, and exception rules")
   applies to offers too.
4. **Cheap to answer:** a yes/no question is ideal in voice; "yes / sure / go ahead / go on / tell me more" all
   mean continue; "no / that's all / enough" ends the thread. Alexa's list guidance is to accept natural-language
   synonyms rather than force a magic phrase, and to support "repeat" and "go back"
   (<https://developer.amazon.com/en-US/alexa/alexa-haus/patterns-and-components/patterns-lists>).
5. **One level at a time:** each continuation is another bounded chunk with its own optional offer. Gemini's
   "progressively disclose" and "net new addition… not a recap" are the design rule. Alexa also notes that after a
   list is read, *"customers only have about 8 seconds to understand their options, make a decision, and state it
   clearly back to Alexa"* — do not stack multiple choices in the spoken offer.
6. **Declining is graceful:** a short acknowledgment, no re-selling ("No problem."). Alexa's list examples show
   *"No problem. Want to play a trivia question about Earth?"* only when that is a genuinely useful next step, not a
   loop.

### 2.2 Barge-in interplay and transcript truth

OpenAI Realtime documents why interruption and model context must be reconciled:

> "However in this scenario you will want the model to know where it was interrupted, so it can continue the
> conversation naturally (for example if the user says "what was that last thing?"). We call this **truncating** the
> model's last response, that is, removing the unplayed portion of the model's last response from the conversation."
> "This solves the problem of removing unplayed audio but doesn't provide a truncated transcript."
> — <https://developers.openai.com/api/docs/guides/realtime-conversations>

Two implications for continuation offers:

- If the user **answers after the offer finishes**, there is no ambiguity: "yes" / "go on" is a normal new turn and
  the model can see its own offer in context.
- If the user **interrupts mid-answer** with "go on", "wait", "stop", or a new question, the system must stop audio
  and not blindly resume. GPT-Live's interruption recipe: *"When the user interrupts, stop speaking right away, even
  in the middle of a sentence. Listen until they finish, then respond to what they said."* and *"Respond to the
  user's latest request. Don't resume an answer they've replaced."*
  (<https://developers.openai.com/api/docs/guides/live-prompting>) Gemini Live likewise requires the client to
  discard queued audio when `interrupted` is reported
  (<https://ai.google.dev/gemini-api/docs/live-api/best-practices>, Streaming → Interruption Handling).

---

## 3. Spoken-length budgets: evidence and enforcement

### 3.1 Vendor budgets in one table

| Source | Default budget |
| --- | --- |
| OpenAI Realtime `gpt-realtime-2` | Direct answers 1–2 short sentences; troubleshooting one step unless the user asks for the full procedure; preambles one short sentence, max two ([link](https://developers.openai.com/api/docs/guides/voice-prompting)) |
| OpenAI Realtime 1.5 examples | 2–3 sentences per turn ([link](https://developers.openai.com/api/docs/guides/voice-prompting)) |
| OpenAI GPT-Live appendix | Routine questions 1–2 short sentences; troubleshooting one step then wait ([link](https://developers.openai.com/api/docs/guides/live-prompting)) |
| LiveKit Agents | "one to three sentences" ([link](https://docs.livekit.io/agents/start/prompting/)) |
| Deepgram | "One or two sentences per turn"; example: under 120 chars typical, max 300 for complex info ([link](https://developers.deepgram.com/docs/prompting-voice-agents)) |
| Vapi | "one or two sentences maximum"; never more than three options at once ([link](https://docs.vapi.ai/prompting-guide)) |
| ElevenLabs | under 3 sentences unless the user asks for detail ([link](https://elevenlabs.io/docs/eleven-agents/best-practices/prompting-guide)) |
| Amazon Alexa | "one or two breaths"; one to a few options at a time ([link](https://developer.amazon.com/en-US/alexa/alexa-haus/design-principles/be-brief)) |

Consensus converges on **roughly 1–3 short sentences per turn**, with *one* question/offer and a separate budget
for options/lists. For an estimate only (not from a cited source): 2–3 short sentences is about 25–50 words, or
roughly **10–20 seconds** of speech at typical conversational TTS rates. Alexa's "one or two breaths" points at
the same order of magnitude.

### 3.2 Research evidence: shorter is often better, but not always

**Haas, Rietzler, Jones, Rukzio (CHI 2022), "Keep it Short: A Comparison of Voice Assistants' Response
Behavior"** — 72 participants, 8 requests, three response styles (full sentence, keyword, minimal/confirmation):

> "Results show that the short responses were perceived similarly useful and likable while being perceived as more
> efficient, especially for commands, and sometimes better to comprehend than the baseline."
> "Whole sentences took a median of 4.03 seconds for the speech output, keyword responses took a median of 2.38
> seconds, and minimal/confirmation responses took a median of 1.13 seconds."
> "We found a weak positive statistically significant correlation between participants preferences for response
> length and age (R = 0.25, p < 0.05), implying that younger participants prefer shorter answers and older
> participants prefer longer answers."
> "In essence, our results show that the more straightforward and well-defined the task is, the simpler and shorter
> the response should be."
> — <https://www.uni-ulm.de/fileadmin/website_uni_ulm/iui.inst.100/1-hci/hci-paper/2022/CHI2022_Keep_it_short.pdf>
> (DOI: <https://doi.org/10.1145/3491102.3517684>)

Nuance from the same paper: there was *"no clear trend… as to which response style was most preferred"*; full
sentences were most preferred for **news** and **timer**, while short keyword/minimal replies won for weather,
calendar, general knowledge, music, reminder, and home commands. So "short" is a default, not a universal rule;
difficulty/complexity should modulate it.

**Rey, Sakamoto, Sin, Irani (CUI 2024), "Understanding User Preferences of Voice Assistant Answer Structures for
Personal Health Data Queries"** — 82 participants, three styles (minimal, keyword, full sentence):

> "Our results show a strong preference for full sentence responses throughout. We find that even though full
> sentence answers have the longest mean response time, they are still found to provide high quality and optimal
> behaviour, while also being comprehensible and efficient."
> "Answers took an average of 1.8, 3.0, and 4.0 seconds for Minimal, Keyword, and Full Sentence answer structures
> respectively."
> Minimal answers were *"rated as significantly more simple while being ambiguous."*
> — <https://reyb.github.io/files/PHD_Query_Response.pdf>
> (DOI: <https://doi.org/10.1145/3640794.3665552>)

This is the counterweight: for complex, information-dense, or personal queries, a clipped 1.8-second answer is
ambiguous and users prefer a complete 4-second sentence (still very short in absolute terms). **Implication:** the
budget should be a few *complete, well-formed* sentences (2–3), not telegraphic keywords; and "offer to elaborate"
is the right reflex for answers that would otherwise need to be 10–50× longer.

### 3.3 Prompt vs. runtime enforcement

- **Deepgram** is explicit that prompts are policy, not enforcement:

  > "Think of the prompt as policy and your server code as enforcement. For anything reliability-critical —
  > suppressing output when the agent should be silent, gating audio during function calls, enforcing turn-taking —
  > you need server-side controls (like output gates that drop `ConversationText` and audio bytes), not just prompt
  > instructions."
  > "Rule of thumb: if you're writing increasingly emphatic rules ("ABSOLUTELY NEVER," "UNDER NO CIRCUMSTANCES")
  > and the model still violates them, move the enforcement to server code."
  > — <https://developers.deepgram.com/docs/prompting-voice-agents>

- **LiveKit** reaches the same conclusion for actions that must happen: *"Prompt instructions alone can't guarantee
  that an agent takes an action… For steps that must happen, enforce them in your tools so that mistakes like this
  surface before the order goes through"*
  (<https://docs.livekit.io/agents/start/prompting/>, "Enforce critical steps in code"). The same logic applies to
  a hard ceiling on spoken seconds.

- **OpenAI** advises starting simple and adding rules only where evaluations show failures: *"Start with a short
  prompt… Run evaluations and add instructions for the behaviors that fail."* and for GPT-Live length: *"Use this
  only if answers are too long or too short for your product."*
  (<https://developers.openai.com/api/docs/guides/voice-prompting>,
  <https://developers.openai.com/api/docs/guides/live-prompting>).

- **Vapi** adds a latency reason to keep prompts tight: *"Every token costs latency. The system prompt loads into the
  model's context on every turn."* (<https://docs.vapi.ai/prompting-guide>)

---

## 4. Passing modality / voice context when voice and text share a conversation

There are four patterns in first-party systems:

1. **Per-modality prompt variants applied per turn (LiveKit).** This is the closest analogue to Pi Durable's
   shared-transcript setup:

   > "A single agent can serve both voice and text users in the same session, but the two input types can benefit
   > from different instructions… Typed input, on the other hand, is usually more precise and literal, so these
   > same instructions can degrade text responses by adding spoken-style confirmations or stripping useful
   > formatting."
   > "The `Instructions` class holds two variants of your system prompt, one for `audio` and one for `text`. The
   > framework applies the variant that matches each turn's input modality before calling the LLM, so voice turns
   > get the audio prompt and text turns get the text prompt automatically."
   > — <https://docs.livekit.io/agents/multimodality/instructions/>
   > (also referenced from <https://docs.livekit.io/agents/start/prompting/>, "Modality-aware prompts")

   LiveKit also supports explicit selection (`input_modality="audio"`, `as_modality("text")`) for manually
   generated replies.

2. **Split voice-front prompt vs. backend agent prompt (OpenAI GPT-Live).** *"Keep speaking behavior in the live
   model's prompt and business rules in the backend prompt."* and *"Use `session.instructions` for the assistant's
   role, speaking style, and when to ask the backend for help. Give the backend model or agent the procedures and
   tools…"* (<https://developers.openai.com/api/docs/guides/voice-agents>,
   <https://developers.openai.com/api/docs/guides/live-prompting>). Speaking style lives on the voice surface; the
   text-capable backend keeps task logic.

3. **Mid-conversation prompt/context updates (Deepgram, Gemini).** Deepgram: *"You can also update the prompt
   mid-conversation using the Update Prompt message, so you don't have to cram every phase of a long call into a
   single static prompt."* and *"Update Prompt adds to the prompt; to replace it, use Update Think."*
   (<https://developers.deepgram.com/docs/prompting-voice-agents>). Gemini Live: *"Update system instructions
   (`system_instruction`): Overrides the initial `system_instruction` from session setup"* via
   `session.send_context_update(...)`, and `send_client_content` can append user/model turns to context
   (<https://aistudio.google.com/docs/live-api/session-management>,
   <https://ai.google.dev/gemini-api/docs/live-guide>).

4. **Session-level configuration + shared history (ElevenLabs, Claude).** ElevenLabs: *"The system prompt controls
   conversational behavior and response style, but does not control conversation flow mechanics like turn-taking,
   or agent settings like which languages an agent can speak. These aspects are handled at the platform level."*
   (<https://elevenlabs.io/docs/eleven-agents/best-practices/prompting-guide>). Claude voice mode keeps one
   conversation and transcript across text and voice, with no modality field visible to the user
   (<https://support.claude.com/en/articles/11101966-use-voice-mode>).

**Gap in this repo:** none of the patterns above can be used directly because the Pi Durable REST submission is
content-only (`{content, whenBusy, requestId}` in `app/src/routes/api/conversations/[id]/messages/+server.ts`).
There is no `input_modality` field, no system-instruction channel, and no side-channel metadata the model sees.
The only per-turn channel the agent sees is the message `content` itself (plus shared conversation history).
`requestId` prefixed `voice-` is not part of the model-visible transcript as far as this repo's code shows.

---

## 5. What this means for this repo

### 5.1 Constraints that shape the decision

1. **One transcript, two registers.** Text Chat renders Markdown with headings, bullets, code, and artifacts; Voice
   needs plain spoken prose. The current `soul.md` Style section (*"Use short headings and bullet lists when they
   improve scanability"*) is good for Chat and bad for Voice. Per OpenAI, conflicting instructions degrade
   behaviour, so the voice rules must explicitly override the written register for voice turns.
2. **The gateway speaks every prose sentence.** Sanitization makes Markdown *tolerable* to hear, not *short*.
   A 50-line answer still yields dozens of spoken sentences; `MAX_CHUNK_CHARS=320` only splits long sentences.
3. **Transcript truth matters.** Voice and text share one transcript and the agent will see it on later turns.
   If the gateway silently stops speaking mid-answer, the transcript claims you said more than the user heard
   (the mismatch OpenAI's truncation machinery exists to avoid). If the gateway speaks everything, the user gets a
   monologue. If the agent writes short replies and offers, transcript and audio stay aligned.
4. **Continuation is a conversation, not a UI control.** Only the LLM can decide *whether* there is more worth
   saying, *what* to say next, and *how* to phrase the offer; and only the LLM can naturally interpret "yes",
   "go on", "more", "never mind", "go back", or "repeat" without brittle keyword matching. The gateway knows audio
   state, not meaning.
5. **Voice page has no transcript; Chat does.** That is already the Alexa "companion screen" pattern: the user can
   open the shared conversation in Chat, and long artifacts can live in `/workspace/artifacts`.

### 5.2 Option A — Prompt-only voice contract (plus a minimal voice-turn marker)

**What changes**

- Add a *Voice turns* section to `workspace/soul.md` that applies only when the turn is marked as spoken.
  Because the Pi API has no modality field, the gateway prefixes submitted voice transcripts with a tiny marker
  (e.g., `[voice] <transcript>`) in `_submit_voice`, and `soul.md` keys off it. Typed turns on `/voice` and Chat
  keep the normal written style.
- Nothing changes in the speech pipeline: the gateway still speaks every sanitized prose sentence.

Example `soul.md` addition (draft, adjust wording after listening tests):

```markdown
## Voice turns

A user message that begins with `[voice]` was spoken aloud and your reply will be read aloud. Override the
written Style rules for these turns:

- Reply in plain spoken prose: no Markdown, headings, bullets, numbered lists, tables, code, URLs, or file paths.
  Say numbers, dates, and names the way a person would.
- Lead with the answer in 1–3 short sentences (about 40 words). If the user asks for detail, give 2–3 more
  sentences, then stop.
- If there is clearly more useful detail, say so in one short question and end the turn there, for example:
  "Want me to go on?", "Should I walk through the steps?". Do not put the extra detail in the same reply.
  Ask at most one question per turn. If there is nothing more worth saying, do not offer anything.
- When the user says yes, sure, go on, more, or continue, give the next piece of the answer without repeating what
  you already said or recapping. When they say no or enough, acknowledge briefly and stop.
- Long outputs (code, reports, full logs, lists) go to files in /workspace/artifacts or /workspace as usual;
  mention briefly what you wrote and let the user ask for details.
```

**Tradeoffs**

- ✅ Zero speech-pipeline logic; the audio, the transcript, and the agent's memory of what it said stay identical.
- ✅ Text Chat is untouched (rich Markdown preserved).
- ✅ Continuation ("yes"/"go on"/"repeat"/"no") is handled by the agent's normal language understanding.
- ✅ Matches vendor guidance: explicit per-case length rules, progressive disclosure, conditional offers,
  speaking style split from backend task rules.
- ❌ Soft guarantee only. A stubborn model, a tool result, or a long question can still produce a monologue.
- ❌ The `[voice]` marker appears in stored user messages and unless hidden in Chat rendering, users will see it
  in the shared transcript. (It is honest — the message *was* spoken — but it is a visible artifact.)
- ❌ With the marker, voice turns answered later in text still follow voice rules for that reply; that is arguably
  desirable, but worth deciding.
- ❌ No code-path protection if the marker convention is forgotten by a second voice client.

### 5.3 Option B — Gateway speech budget (hard cap)

**What changes**

- Agent prompt/soul unchanged (or mostly unchanged).
- Gateway counts spoken prose per answer turn (words or estimated seconds, or sentence count) after
  sanitization; when the budget is hit it stops enqueuing further answer chunks and speaks a fixed closing
  offer, e.g. "There's more in the chat. Want me to go on?". The full agent reply still lands in the transcript.
- `MAX_SPOKEN_WORDS` / `MAX_SPOKEN_SECONDS` alongside `MAX_CHUNK_CHARS` in `config.py`.

**Tradeoffs**

- ✅ Hard, model-independent guarantee that no turn monologues past the cap.
- ✅ No marker in content; no prompt edits; text chat gets full detail.
- ❌ **Transcript divergence:** the transcript includes the full 50-line answer while the user heard the first
  30 seconds. The agent's next-turn context differs from what was actually heard. When the user says "yes" or
  "go on", the agent thinks it already told them everything, so it tends to say "as I mentioned…" or ask what they
  want rather than continuing.
- ❌ Making "yes/go on" resume the *unspoken remainder* requires the gateway to keep per-conversation state,
  detect continuation intent on raw STT text (brittle: "no, go on to the next section" etc.), bypass Pi for the
  audio (transcript then misses the spoken continuation), or submit a synthetic instruction that shows up in the
  shared chat as user text. This cuts against "voice and text share one truthful transcript".
- ❌ Cutting at a budget boundary can truncate mid-explanation, leaving an incomplete/misleading answer; the
  synthesized "want more?" offer is not grounded in the actual content.
- ❌ Duplicates intent/semantic logic that the agent already has.

On its own, Option B is a poor fit for a shared-transcript assistant. It is, however, a useful **backstop** if
combined with A (see C).

### 5.4 Option C — Hybrid (recommended)

**What changes**

1. **Agent owns the spoken reply and the offer (Option A).** Add the *Voice turns* section to `soul.md` and a
   minimal voice marker on gateway-submitted transcripts.
2. **Gateway owns a defensive ceiling (Option B as a backstop).** Add a per-turn spoken budget (default generous
   enough not to hit compliant answers, e.g. ~90 words / ~35 seconds, or a `MAX_SPOKEN_SENTENCES` equivalent) that
   only fires when the agent ignores the prompt. When it fires: stop speaking further prose, leave the rest in the
   transcript, and append a single short fallback question ("Want me to go on?"). Keep the budget configurable and
   off-able.
3. **Continuation is agent-handled.** No keyword command grammar or gateway intent classifier. The agent's prompt
   contract covers accept/decline/repeat. The gateway's only job is to pass the user's words through.
4. **Barge-in stays as is** (stop audio immediately; interrupt/steer as configured) — but add one test: saying
   "yes, go on" **while the offer is still playing or right as it ends** should either be ignored until the offer
   completes, or treated as a valid continuation. With `interrupt` mode, speech during playback aborts the run at
   onset and submits the transcript as a fresh turn; the transcript then contains whatever Pi committed of the
   aborted answer. Verify that case before relying on mid-playback barge-in as the way to accept an offer.

**Why hybrid over prompt-only:** Deepgram's "prompt as policy, server code as enforcement" and LiveKit's "enforce
critical steps in code" are about exactly this failure mode: a 50-line tool result or a model that decides this
question "needs detail" will blow past prompt rules. A ceiling is cheap insurance. The reason it is a *backstop*
and not the primary mechanism is that a gateway cap creates the transcript/audio mismatch and cannot ground
continuation offers. Keeping the budget generous enough that the prompt normally wins means the mismatch is an
edge case rather than the everyday path.

**Why hybrid over gateway-only:** the continuation offer is a language act. The agent already knows whether more
detail exists, what it is, and how to say it; the gateway knows none of that. Making the agent write short spoken
replies also keeps the transcript equal to what was said, which is the property that makes shared voice/text
memory work.

### 5.5 Minimal implementation shape (when someone builds it)

- **Gateway (`pi_bridge.submit` / `session._submit_voice`)**: prefix voice-originated transcripts with a short tag
  (and document/hide it in Chat if desired). One line; easy to remove if Pi Durable later accepts modality
  metadata.
- **Gateway (`session.py` / `text_sanitizer.py`)**: track spoken units (words or estimated seconds) per owned
  answer turn; once the budget is crossed, stop enqueuing `"answer"` chunks, mark the turn capped, and enqueue one
  fallback offer as a `"cue"`-like frame if any prose was withheld. Do not count the fixed code/JSON phrases
  verbatim — count sanitized spoken text. Reset per turn, like `SpeechTextChunker`.
- **soul.md**: the *Voice turns* section above, placed next to Style with an explicit override sentence so it
  takes priority over the Markdown/bullets guidance (OpenAI: define priority when rules compete).
- **Tests / evaluation**: extend `voice-gateway/tests/test_text_sanitizer.py` and `test_session.py` for budget
  counting and fallback; run a handful of representative agent prompts (simple Q&A, "explain X", a tool result
  with a 50-line table, a request for code) and listen, per OpenAI's evals advice; check "yes", "go on", "more",
  "no", "that's enough", "repeat" as follow-ups.

### 5.6 Optional variant (A+): spoken part + transcript-only detail

If the product wants full detail visible in the shared Chat immediately while still speaking only a summary, the
agent could emit a spoken summary, a one-line offer, and then the full detail after an agreed delimiter (or in an
artifact), with the gateway speaking only text before the delimiter. This is not a documented vendor pattern — it
is a custom convention — and it reintroduces transcript/audio divergence (the transcript contains text that was
not spoken). It is only worth it if users frequently open Chat after a voice answer and expect the full detail
already written there. Otherwise progressive disclosure (detail arrives in subsequent voice turns and therefore
in the transcript) is simpler and keeps truth aligned.

---

## 6. Open questions / uncertainty

- **Exact Pi Durable abort semantics.** In `interrupt` mode the gateway aborts the run at speech onset; whether
  Pi commits a partial assistant message to the transcript and exactly how much is not verified here. This affects
  "go on" spoken mid-answer and should be tested against the live runtime.
- **Marker visibility.** Whether `[voice]` in user content is acceptable in Chat or needs stripping in rendering
  is a product decision; Pi Durable may also offer a metadata mechanism not present in the current API route.
- **Kokoro speaking rate** determines where the word ceiling lands in seconds; set the backstop by measurement
  (`tts_speed=1.0`, voice `af_heart`) rather than assuming.
- **Anthropic** publishes no first-party voice style prompt; conclusions about Claude voice mode are limited to
  its documented UX behaviour (shared context/transcript, interrupt by speaking).
- Vendor docs are updated frequently (OpenAI's model names and guides, Gemini Live capabilities); quotes reflect
  the pages as fetched on 2026-12-15.

---

## References

Primary sources (all fetched and read 2026-12-15; HTTP 200 unless noted):

1. OpenAI — Prompting Realtime models: <https://developers.openai.com/api/docs/guides/voice-prompting>
2. OpenAI — Prompting GPT-Live: <https://developers.openai.com/api/docs/guides/live-prompting>
3. OpenAI — Voice agents: <https://developers.openai.com/api/docs/guides/voice-agents>
4. OpenAI — Realtime conversations (Interruption and truncation):
   <https://developers.openai.com/api/docs/guides/realtime-conversations>
5. Google — Gemini Live API best practices:
   <https://ai.google.dev/gemini-api/docs/live-api/best-practices>
6. Google — Gemini Live API capabilities guide: <https://ai.google.dev/gemini-api/docs/live-guide>
7. Google — Live API session management:
   <https://aistudio.google.com/docs/live-api/session-management>
8. Anthropic — Use voice mode (Claude Help Center):
   <https://support.claude.com/en/articles/11101966-use-voice-mode>
9. Amazon — Alexa Design Guide, "Be brief":
   <https://developer.amazon.com/en-US/alexa/alexa-haus/design-principles/be-brief>
10. Amazon — Alexa Design Guide, "Be multimodal":
    <https://developer.amazon.com/en-US/alexa/alexa-haus/design-principles/be-multimodal>
11. Amazon — Alexa Design Guide, "Be contextual":
    <https://developer.amazon.com/en-US/alexa/alexa-haus/design-principles/be-contextual>
12. Amazon — Alexa Design Guide, Lists:
    <https://developer.amazon.com/en-US/alexa/alexa-haus/patterns-and-components/patterns-lists>
13. Deepgram — Prompting Voice Agents: <https://developers.deepgram.com/docs/prompting-voice-agents>
14. LiveKit — Prompting guide: <https://docs.livekit.io/agents/start/prompting/>
15. LiveKit — Modality-aware instructions:
    <https://docs.livekit.io/agents/multimodality/instructions/>
16. ElevenLabs — Agents prompting guide:
    <https://elevenlabs.io/docs/eleven-agents/best-practices/prompting-guide>
17. Vapi — Voice AI Prompting Guide: <https://docs.vapi.ai/prompting-guide>
18. Haas, Rietzler, Jones, Rukzio (CHI 2022), *Keep it Short: A Comparison of Voice Assistants' Response
    Behavior*: <https://www.uni-ulm.de/fileadmin/website_uni_ulm/iui.inst.100/1-hci/hci-paper/2022/CHI2022_Keep_it_short.pdf>
    (DOI <https://doi.org/10.1145/3491102.3517684> — returned 403 to command-line requests)
19. Rey, Sakamoto, Sin, Irani (CUI 2024), *Understanding User Preferences of Voice Assistant Answer Structures
    for Personal Health Data Queries*: <https://reyb.github.io/files/PHD_Query_Response.pdf>
    (DOI <https://doi.org/10.1145/3640794.3665552> — returned 403 to command-line requests)

Repo files referenced: `workspace/soul.md`, `voice-gateway/src/voice_gateway/session.py`,
`voice-gateway/src/voice_gateway/text_sanitizer.py`, `voice-gateway/src/voice_gateway/config.py`,
`voice-gateway/src/voice_gateway/pi_bridge.py`, `app/src/routes/api/conversations/[id]/messages/+server.ts`,
`app/src/routes/voice/+page.svelte`, `app/src/lib/voice/voice-session.svelte.ts`,
`app/src/lib/server/agent/harness.ts`, `voice-gateway/README.md`.
