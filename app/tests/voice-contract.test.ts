// Conformance tests for the cross-runtime Voice contract artifact.
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/voice-contract.test.ts
// Requires Node >= 22.6 (type stripping); no npm packages needed.
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { SESSION_COOKIE, sessionCookieValue } from '../src/lib/server/auth.ts';
import { MAX_MESSAGE_CHARS, validateMessageContent } from '../src/lib/server/message-limit.ts';
import { VOICE_CONTINUATION_KIND } from '../src/lib/voice/continuation-entry.ts';
import { VOICE_DETAIL_MARKER } from '../src/lib/voice-reply.ts';

type GoldenVector = { token: string; digest: string };

type VoiceContract = {
  session_cookie: {
    name: string;
    derivation_suffix: string;
    golden_vectors: GoldenVector[];
  };
  message_max_chars: number;
  voice_detail_marker: string;
  audio: {
    input_sample_rate: number;
    output_sample_rate: number;
    frame_samples: number;
    frame_bytes: number;
    frame_duration_ms: number;
  };
  wire_frames: {
    client_to_gateway: string[];
    gateway_to_client: string[];
  };
  voice_continuation_entry_kind: string;
};

const contract = JSON.parse(
  readFileSync(new URL('../../contracts/voice-contract.json', import.meta.url), 'utf8')
) as VoiceContract;

const savedToken = process.env.PWA_AUTH_TOKEN;

function restoreToken(): void {
  if (savedToken === undefined) delete process.env.PWA_AUTH_TOKEN;
  else process.env.PWA_AUTH_TOKEN = savedToken;
}

describe('voice contract: session cookie', () => {
  it('uses the contract cookie name', () => {
    assert.equal(SESSION_COOKIE, contract.session_cookie.name);
  });

  it('pins derivation suffix with non-empty golden vectors', () => {
    assert.ok(contract.session_cookie.derivation_suffix.length > 0);
    assert.ok(contract.session_cookie.golden_vectors.length >= 2);
  });

  for (const vector of contract.session_cookie.golden_vectors) {
    it(`derives the expected digest for ${vector.token}`, () => {
      process.env.PWA_AUTH_TOKEN = vector.token;
      try {
        assert.equal(sessionCookieValue(), vector.digest);
      } finally {
        restoreToken();
      }
    });
  }
});

describe('voice contract: message character cap', () => {
  it('uses the contract character cap and enforces it at the boundary', () => {
    const cap = contract.message_max_chars;
    assert.equal(MAX_MESSAGE_CHARS, cap);
    const atCap = 'a'.repeat(cap);
    assert.deepEqual(validateMessageContent(atCap), { ok: true, content: atCap });
    const overCap = validateMessageContent('a'.repeat(cap + 1));
    assert.equal(overCap.ok, false);
    if (!overCap.ok) assert.match(overCap.error, new RegExp(String(cap)));
  });
});

describe('voice contract: reply marker', () => {
  it('uses the contract voice detail marker', () => {
    assert.equal(VOICE_DETAIL_MARKER, contract.voice_detail_marker);
  });
});

describe('voice contract: browser audio constants', () => {
  const inputRate = contract.audio.input_sample_rate;
  const outputRate = contract.audio.output_sample_rate;
  const frameSamples = contract.audio.frame_samples;

  it('matches the app voice session capture and playback constants', () => {
    const source = readFileSync(
      new URL('../src/lib/voice/voice-session.svelte.ts', import.meta.url),
      'utf8'
    );
    const sampleRateConfigs = [...source.matchAll(/sampleRate:\s*(\d+)/g)].map((match) =>
      Number(match[1])
    );
    assert.deepEqual(sampleRateConfigs, [inputRate, outputRate]);
    assert.ok(source.includes(`const sampleRate = this.micCtx?.sampleRate ?? ${inputRate};`));
    assert.ok(source.includes(`resampleLinear(samples, sampleRate, ${inputRate})`));
    assert.ok(
      source.includes(
        `const mono = sampleRate === ${inputRate} ? samples : this.resampleLinear(samples, sampleRate, ${inputRate});`
      )
    );
    assert.ok(source.includes(`sample_rate: Number(frame.sample_rate ?? ${outputRate})`));
  });

  it('batches browser capture into contract-sized PCM frames', () => {
    const source = readFileSync(
      new URL('../src/lib/voice/voice-session.svelte.ts', import.meta.url),
      'utf8'
    );
    assert.ok(source.includes(`while (joined.length - offset >= ${frameSamples})`));
    assert.ok(source.includes(`this.sendPcm(joined.subarray(offset, offset + ${frameSamples}))`));
    assert.ok(source.includes(`offset += ${frameSamples};`));
  });

  it('sizes the app audio worklet frame from the contract', () => {
    const source = readFileSync(
      new URL('../static/voice-pcm-worklet.js', import.meta.url),
      'utf8'
    );
    const frameBuffers = [...source.matchAll(/new Float32Array\((\d+)\)/g)].map((match) =>
      Number(match[1])
    );
    assert.deepEqual(frameBuffers, [frameSamples]);
  });
});

describe('voice contract: voice continuation entry', () => {
  it('uses the contract display-only entry kind', () => {
    assert.equal(VOICE_CONTINUATION_KIND, contract.voice_continuation_entry_kind);
  });
});

describe('voice contract: browser wire frames', () => {
  it('sends only contract client-to-gateway frame types', () => {
    const source = readFileSync(
      new URL('../src/lib/voice/voice-session.svelte.ts', import.meta.url),
      'utf8'
    );
    const sent = new Set(
      [...source.matchAll(/sendJson\(\{\s*type:\s*'([^']+)'/g)].map((match) => match[1]!)
    );
    assert.ok(sent.size > 0);
    const allowed = new Set(contract.wire_frames.client_to_gateway);
    for (const type of sent) {
      assert.ok(allowed.has(type), `browser sends unknown frame type: ${type}`);
    }
  });

  it('handles only contract gateway-to-client frame types', () => {
    const source = readFileSync(
      new URL('../src/lib/voice/voice-session.svelte.ts', import.meta.url),
      'utf8'
    );
    const handled = new Set(
      [...source.matchAll(/case\s+'([^']+)':/g)].map((match) => match[1]!)
    );
    assert.ok(handled.size > 0);
    const allowed = new Set(contract.wire_frames.gateway_to_client);
    for (const type of handled) {
      assert.ok(allowed.has(type), `browser handles unknown frame type: ${type}`);
    }
  });

  it('wires live reply text, sentence spans, playback highlight and progress', () => {
    const source = readFileSync(
      new URL('../src/lib/voice/voice-session.svelte.ts', import.meta.url),
      'utf8'
    );
    for (const type of ['assistant_delta', 'reply_sentences', 'sentence_active']) {
      assert.ok(source.includes(`case '${type}':`), `voice session does not handle ${type}`);
    }
    assert.match(source, /sendJson\(\{\s*type:\s*'playback_progress'/);
    const page = readFileSync(new URL('../src/routes/voice/+page.svelte', import.meta.url), 'utf8');
    assert.ok(page.includes('buildVoiceAnswerView'));
  });
});
