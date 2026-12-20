# Overcoming the limits of spoken replies — product findings

> **Historical research (pre-implementation).** Findings below informed the implemented
> design in `docs/specs/voice-spoken-gists.md` (Spoken gist + `[[voice-detail]]` marker +
> Written answer detail, Continuation point resume); see also
> `docs/adr/0001-spoken-gist-dual-track.md`.

**Question:** Voice mode currently depends on the model keeping replies short, a cleanup
step deleting code/paths/links, and a hard word cutoff. How do mature voice products
avoid unusable spoken answers (filenames, code, tables, runaway detail read aloud)?

## Headline finding

Nobody with a serious voice product reads the written answer aloud and deletes the bad
parts. They **write two versions of every answer**: a short spoken version and a full
written version, produced together. Cleanup rules become a safety net, not the strategy.

## What the research shows

1. **Spoken and screen content are authored separately.**
   Alexa responses carry distinct speech, card, and screen fields in one reply, and its
   design guidance is explicit: screen extras are "bonus" content, while anything the
   user *needs* (they may not be looking) must be spoken. ChatGPT Voice likewise lets you
   listen while following/reviewing the text in the same chat. Screen-reader research
   (Nielsen Norman Group) gives the principle: eyes scan and skim; ears must hold
   everything in memory, so spoken output should be gist-first.
   ([Alexa response format](https://developer.amazon.com/en-US/docs/alexa/custom-skills/request-and-response-json-reference.html),
   [Alexa APL guidance](https://developer.amazon.com/en-US/alexa/alexa-haus/intro-to-apl),
   [ChatGPT Voice FAQ](https://help.openai.com/en/articles/8400625-voice-mode-faq),
   [NN/g on voice interaction](https://www.nngroup.com/articles/voice-interaction-ux/))

2. **A dedicated "voice editor" pass rewrites for the ear.**
   OpenAI's documented pattern pairs a strong reasoning model ("thinker") with a voice
   responder that must *rephrase* — its template is opener + one-sentence gist + up to
   three key points + a question. Length rules vary by task (status updates, explanations,
   step-by-step troubleshooting) instead of one global cap. This is what fixes plain-prose
   jargon, tables, and odd filenames that pattern-matching misses: a person-like editor
   decides, not a delete list.
   ([OpenAI voice prompting](https://developers.openai.com/api/docs/guides/voice-prompting),
   [OpenAI voice agents](https://developers.openai.com/api/docs/guides/voice-agents))

3. **"Go on" resumes from a bookmark — it never regenerates.**
   Voice guidelines prompt continuation ("Tell me if you'd like me to read more") and
   append the next chunk of the *same stored answer*. Applied to us: if the full written
   answer already exists on screen, "go on" should simply keep reading from where speech
   stopped. No new model call, no repetition, no drift between what was heard and what is
   shown. (If a new generation ever is needed, seed it with the exact shown text plus the
   stopping point — the recovery pattern Anthropic documents for interrupted streams.)
   ([Alexa APL guidance](https://developer.amazon.com/en-US/alexa/alexa-haus/intro-to-apl),
   [Anthropic streaming recovery](https://docs.claude.com/en/docs/build-with-claude/streaming))

4. **Users control detail level per content type.**
   Screen readers (NVDA's guide is the detailed primary source) don't have one
   read-everything setting: users choose how symbols, links, tables, and code are treated;
   link destinations are announced only on demand; tables can be skimmed by row/column or
   summarised. Transferable product idea: a simple verbosity choice (Brief / Standard /
   Verbose), or per-type rules such as "never read links or code aloud; summarise tables
   in one line."
   ([NVDA User Guide](https://download.nvaccess.org/releases/2026.3.2/documentation/userGuide.html))

5. **Numbers, dates, and pronunciation need a cleanup toolkit — but it won't decide
   what's worth saying.** The W3C speech standard defines converting written forms to
   spoken ones ("$200" → "two hundred dollars"; "1/2" is genuinely ambiguous) and warns
   processors may err. Mature open-source text normalizers (NVIDIA NeMo, WeTextProcessing)
   handle dates, money, units, ranges, and URLs contextually, with a custom-word list for
   names/jargon. That fixes *how* things are pronounced; skipping or summarising code and
   tables remains a product decision in every source. Note: the standard pronunciation
   markup (SSML) is only a hint, vendor support varies, and our Kokoro engine does not
   consume it directly — treat pronunciation control as polish, not the core fix.
   ([W3C SSML 1.1](https://www.w3.org/TR/speech-synthesis11/),
   [NeMo Text Processing](https://github.com/NVIDIA/NeMo-text-processing),
   [WeTextProcessing](https://github.com/wenet-e2e/WeTextProcessing))

6. **Filling waits matters.** Alexa's Progressive Response and Gemini Live's background
   reasoning both speak a short progress line ("Checking that now") while the real answer
   is prepared, so latency feels responsive. We already do a simple version of this.
   ([Alexa progressive responses](https://developer.amazon.com/en-US/docs/alexa/custom-skills/send-the-user-a-progressive-response.html),
   [Gemini Live thinking](https://ai.google.dev/gemini-api/docs/live-api/thinking))

## Options and trade-offs

| Approach | Fixes | Costs / risks |
|---|---|---|
| **A. One generation, two versions** (spoken gist + full answer in a single reply) | Jargon/tables/filenames never enter speech; "go on" resumes the shown text; no extra model call or delay | Model must reliably produce both versions; needs testing |
| **B. Extra "voice editor" pass** after the full answer | Best-quality spoken gist; per-task length rules | Extra wait and model cost on every voice turn |
| **C. Cloud realtime voice services** (OpenAI/Google live voice) | Vendor-polished spoken behaviour; progress narration built in | Per-second billing, loses our local/offline advantage, spoken text is a transcript — still no fuller written answer |

No vendor documents a ready-made "spoken summary + full answer" feature; A and B are
assembled from documented building blocks (structured replies, streaming, a rephrase
stage). Consumer-app internals (e.g. exactly how ChatGPT Voice shortens speech) are not
confirmed in primary sources — help pages confirm text-alongside-voice only. Apple's
patterns could not be verified from accessible primary docs and are not claimed here.

## Recommended path (product terms)

1. **Ship dual-track answers:** every voice reply carries a short spoken gist (what the
   user hears) and the full written answer (what they see), generated together.
2. **Bookmark continuation:** "go on" resumes reading the stored written answer from the
   exact stopping point; highlight the sentence being spoken so voice and screen stay in
   sync, and let users tap ahead to read instead of listen.
3. **Speak by task, not by word count:** status update = one line; explanation = gist +
   three points; troubleshooting = one step at a time. Keep the word ceiling only as a
   safety net.
4. **Content rules users can recognise:** never read code, links, or file paths aloud;
   summarise tables/code blocks in one line ("I've put the details on screen").
5. **Later polish:** verbosity setting, custom pronunciation word list, and a mature
   number/date cleanup toolkit — quality refinements, not the core fix.
