"use strict";
/* Voice Gateway single-page client. Vanilla JS, no dependencies.
 * Wire contract: see voice_gateway/protocol.py + session.py.
 * Client -> server: listen_start/listen_stop, text, playback_drained, ping,
 *   binary PCM16LE 16 kHz mono mic frames.
 * Server -> client: session/sync/transcript/state/vad/user_transcript/
 *   assistant_delta/assistant_final/cue/audio_start/binary/audio_end/
 *   stop_audio/bridge/error/pong.
 */

const LS_CONVO = "voiceGateway.conversationId";
const LS_MODE = "voiceGateway.mode";
const LS_HANDS_FREE = "voiceGateway.handsFree";

const $ = (id) => document.getElementById(id);
const els = {
  agentName: $("agentName"),
  mockBadge: $("mockBadge"),
  connState: $("connState"),
  convosBtn: $("convosBtn"),
  banner: $("banner"),
  toast: $("toast"),
  pickerOverlay: $("pickerOverlay"),
  pickerList: $("pickerList"),
  pickerEmpty: $("pickerEmpty"),
  pickerError: $("pickerError"),
  pickerHint: $("pickerHint"),
  newConvoBtn: $("newConvoBtn"),
  pickerCloseBtn: $("pickerCloseBtn"),
  tabVoice: $("tabVoice"),
  tabText: $("tabText"),
  statePill: $("statePill"),
  statusLine: $("statusLine"),
  transcript: $("transcript"),
  voicePanel: $("voicePanel"),
  textPanel: $("textPanel"),
  talkBtn: $("talkBtn"),
  talkLabel: $("talkLabel"),
  talkHint: $("talkHint"),
  handsFree: $("handsFree"),
  meterFill: $("meterFill"),
  listenLabel: $("listenLabel"),
  micError: $("micError"),
  textInput: $("textInput"),
  sendBtn: $("sendBtn"),
  factConvo: $("factConvo"),
  factAgent: $("factAgent"),
  factMode: $("factMode"),
  factAudio: $("factAudio"),
};

const S = {
  conversationId: null,
  ws: null,
  wsSeq: 0, // increments per socket; stale handlers check this
  connected: false,
  reconnectAttempt: 0,
  reconnectTimer: null,
  wantConnection: false,
  mode: localStorage.getItem(LS_MODE) === "text" ? "text" : "voice",
  handsFree: localStorage.getItem(LS_HANDS_FREE) === "1",
  messages: [],
  liveAssistant: "",
  pendingUserText: null,
  serverState: "idle", // last state frame value
  serverSpeaking: false,
  capturePhase: "idle", // idle | listening | transcribing (local mirror)
  listening: false, // mic frames flowing (ptt held or hands-free on)
  pttHeld: false,
  startingListen: false, // awaiting mic permission / context resume
  epoch: 0, // audio generation epoch; stale generations ignored
  agent: "…",
  mockAgent: false,
  bargeFlashUntil: 0,
  toastTimer: null,
  pingTimer: null,
};

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// ---------------------------------------------------------------- toasts ---

function toast(msg, ms = 5000) {
  els.toast.textContent = msg;
  els.toast.hidden = false;
  clearTimeout(S.toastTimer);
  S.toastTimer = setTimeout(() => { els.toast.hidden = true; }, ms);
}

function setBanner(msg) {
  if (!msg) {
    els.banner.hidden = true;
    els.banner.textContent = "";
  } else {
    els.banner.hidden = false;
    els.banner.textContent = msg;
  }
}

function setConn(label, cls) {
  els.connState.textContent = label;
  els.connState.classList.remove("on", "bad");
  if (cls) els.connState.classList.add(cls);
}

// -------------------------------------------------------------- mode tabs ---

function setMode(mode) {
  S.mode = mode;
  localStorage.setItem(LS_MODE, mode);
  const voice = mode === "voice";
  els.tabVoice.classList.toggle("seg-active", voice);
  els.tabText.classList.toggle("seg-active", !voice);
  els.tabVoice.setAttribute("aria-selected", String(voice));
  els.tabText.setAttribute("aria-selected", String(!voice));
  els.voicePanel.hidden = !voice;
  els.textPanel.hidden = voice;
  updateFactMode();
  updateSendEnabled();
  updateTalkUI();
}

function updateFactMode() {
  els.factMode.textContent =
    (S.mode === "voice" ? "Voice" : "Text") +
    (S.mode === "voice" ? (S.handsFree ? " · hands-free" : " · push-to-talk") : "");
}

els.tabVoice.addEventListener("click", () => setMode("voice"));
els.tabText.addEventListener("click", () => setMode("text"));

// ------------------------------------------------------------ transcript ---

function renderTranscript() {
  const list = els.transcript;
  list.innerHTML = "";
  if (S.messages.length === 0 && !S.liveAssistant && !S.pendingUserText) {
    const li = document.createElement("li");
    li.className = "empty-note";
    li.textContent = S.mode === "voice"
      ? "No messages yet. Hold Space (or the talk button) and speak — release to send. Your words and the agent's reply appear here."
      : "No messages yet. Type below and press Enter — the reply appears here. Text replies are silent.";
    list.appendChild(li);
    return;
  }
  for (const m of S.messages) {
    list.appendChild(bubble(m.role, m.text, null, false));
  }
  if (S.pendingUserText && !lastMessageMatches("user", S.pendingUserText)) {
    list.appendChild(bubble("user", S.pendingUserText, null, true));
  }
  if (S.liveAssistant) {
    list.appendChild(bubble("assistant", S.liveAssistant, null, false, true));
  }
  list.scrollTop = list.scrollHeight;
}

function bubble(role, text, modality, pending, live = false) {
  const li = document.createElement("li");
  li.className = "msg " + (role === "user" ? "msg-user" : "msg-assistant") +
    (pending ? " msg-pending" : "") + (live ? " msg-live" : "");
  const who = document.createElement("span");
  who.className = "who";
  who.textContent = role === "user" ? (pending ? "You · sending…" : "You") : "Assistant";
  li.appendChild(who);
  const body = document.createElement("span");
  if (role === "assistant") appendRichText(body, text);
  else body.textContent = text;
  li.appendChild(body);
  if (modality === "voice" || modality === "text") {
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = modality;
    li.appendChild(tag);
  }
  if (live) {
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = "live";
    li.appendChild(tag);
  }
  return li;
}

// Safe, tiny subset of Markdown for assistant bubbles: **bold**, `code`, and
// newlines. Built with text nodes so model output can never inject HTML.
function appendRichText(container, text) {
  const tokenRe = /(\*\*[^*\n]+\*\*|`[^`\n]+`|\n)/g;
  let last = 0;
  for (const match of text.matchAll(tokenRe)) {
    if (match.index > last) container.appendChild(document.createTextNode(text.slice(last, match.index)));
    const token = match[0];
    if (token === "\n") {
      container.appendChild(document.createElement("br"));
    } else if (token.startsWith("**")) {
      const strong = document.createElement("strong");
      strong.textContent = token.slice(2, -2);
      container.appendChild(strong);
    } else {
      const code = document.createElement("code");
      code.textContent = token.slice(1, -1);
      container.appendChild(code);
    }
    last = match.index + token.length;
  }
  if (last < text.length) container.appendChild(document.createTextNode(text.slice(last)));
}

function lastMessageMatches(role, text) {
  if (S.messages.length === 0) return false;
  const last = S.messages[S.messages.length - 1];
  return last.role === role && last.text === text;
}

function maybeClearPending(userText) {
  if (S.pendingUserText && userText === S.pendingUserText) S.pendingUserText = null;
}

// ------------------------------------------------------------ status pill ---

function currentDisplayState() {
  if (S.capturePhase === "listening") return "listening";
  if (S.capturePhase === "transcribing") return "transcribing";
  if (Playback.speaking) return "speaking";
  if (Date.now() < S.bargeFlashUntil) return "interrupted";
  return S.serverState || "idle";
}

const STATE_LABEL = {
  idle: "Idle",
  listening: "Listening…",
  transcribing: "Transcribing…",
  thinking: "Thinking…",
  working: "Working…",
  speaking: "Speaking",
  interrupted: "Interrupted",
};

function refreshStateUI(statusText) {
  const st = currentDisplayState();
  els.statePill.textContent = STATE_LABEL[st] || st;
  els.statePill.classList.toggle("hot", st !== "idle");
  if (typeof statusText === "string") els.statusLine.textContent = statusText;
}

// --------------------------------------------------------------- playback ---

const Playback = {
  ctx: null,
  nextStartTime: 0,
  sources: new Set(),
  open: null, // {generation, segment_id, sample_rate, chunks:[]}
  speaking: false,

  ensureCtx() {
    if (this.ctx) {
      if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {});
      return this.ctx;
    }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    try {
      this.ctx = new AC({ sampleRate: 24000 });
    } catch (e) {
      try {
        this.ctx = new AC();
      } catch (e2) {
        return null;
      }
    }
    if (this.ctx.state === "suspended") this.ctx.resume().catch(() => {});
    this.nextStartTime = this.ctx.currentTime;
    return this.ctx;
  },

  reset() {
    this.stopSources();
    this.open = null;
    this.speaking = false;
    if (this.ctx) this.nextStartTime = this.ctx.currentTime;
    refreshStateUI();
  },

  stopSources() {
    for (const src of this.sources) {
      try { src.stop(); } catch (e) { /* already stopped */ }
      try { src.disconnect(); } catch (e) { /* noop */ }
    }
    this.sources.clear();
  },

  onStart(frame) {
    if (frame.generation < S.epoch) return;
    this.ensureCtx();
    // A new segment replaces any unclosed one (server sends serially).
    this.open = {
      generation: frame.generation,
      segment_id: frame.segment_id,
      sample_rate: frame.sample_rate || 24000,
      chunks: [],
    };
  },

  onBinary(data) {
    if (!this.open || this.open.generation < S.epoch) return;
    this.open.chunks.push(data);
  },

  onEnd(frame) {
    const seg = this.open;
    if (!seg || seg.segment_id !== frame.segment_id || seg.generation !== frame.generation) return;
    if (frame.generation < S.epoch) {
      this.open = null;
      return;
    }
    this.open = null;
    const total = seg.chunks.reduce((n, c) => n + c.byteLength, 0);
    if (total === 0 || total % 2 !== 0) return;
    const ctx = this.ensureCtx();
    if (!ctx) return;
    const merged = new Uint8Array(total);
    let off = 0;
    for (const c of seg.chunks) {
      merged.set(new Uint8Array(c), off);
      off += c.byteLength;
    }
    const frames = total / 2;
    let buffer;
    try {
      buffer = ctx.createBuffer(1, frames, seg.sample_rate);
    } catch (e) {
      return;
    }
    const out = buffer.getChannelData(0);
    const view = new DataView(merged.buffer, merged.byteOffset, merged.byteLength);
    for (let i = 0; i < frames; i++) {
      out[i] = view.getInt16(i * 2, true) / 32768;
    }
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(ctx.destination);
    const t = Math.max(ctx.currentTime + 0.05, this.nextStartTime);
    try {
      src.start(t);
    } catch (e) {
      return;
    }
    this.nextStartTime = t + buffer.duration;
    this.sources.add(src);
    this.speaking = true;
    refreshStateUI("Speaking");
    src.onended = () => {
      this.sources.delete(src);
      try { src.disconnect(); } catch (e) { /* noop */ }
      if (this.sources.size === 0 && !this.open) {
        this.speaking = false;
        refreshStateUI();
        sendJson({ type: "playback_drained", generation: S.epoch });
      }
    };
  },

  onStopAudio(frame) {
    // New epoch: nothing older may play.
    S.epoch = frame.generation;
    this.stopSources();
    this.open = null;
    this.speaking = false;
    if (this.ctx) this.nextStartTime = this.ctx.currentTime;
    S.bargeFlashUntil = frame.reason === "barge_in" ? Date.now() + 1500 : 0;
    refreshStateUI(frame.reason === "barge_in" ? "Interrupted — listening to you now" : "Playback stopped");
  },
};

// ---------------------------------------------------------------- capture ---

const Capture = {
  stream: null,
  ctx: null,
  node: null,
  source: null,
  leftover: new Float32Array(0), // pre-resample spill
  outBuf: new Float32Array(0), // 16 kHz spill batched into 512-sample frames
  error: null,

  async ensureMic() {
    if (this.stream) return true;
    els.micError.hidden = true;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      this.fail("Microphone is not available in this browser.");
      return false;
    }
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch (e) {
      this.fail("Microphone access was denied. Allow mic access and try again.");
      return false;
    }
    const AC = window.AudioContext || window.webkitAudioContext;
    try {
      // Ask for 16 kHz directly; fall back to resampling if not honoured.
      this.ctx = new AC({ sampleRate: 16000 });
    } catch (e) {
      try {
        this.ctx = new AC();
      } catch (e2) {
        this.fail("Web Audio is not available in this browser.");
        return false;
      }
    }
    try {
      await this.ctx.audioWorklet.addModule("/static/pcm-worklet.js");
    } catch (e) {
      this.fail("Could not load the audio capture module.");
      return false;
    }
    this.source = this.ctx.createMediaStreamSource(this.stream);
    this.node = new AudioWorkletNode(this.ctx, "pcm-capture");
    this.node.port.onmessage = (ev) => this.onChunk(ev.data);
    this.source.connect(this.node);
    // Not connected to destination: we only analyse, never play back mic.
    return true;
  },

  fail(msg) {
    this.error = msg;
    els.micError.textContent = msg;
    els.micError.hidden = false;
  },

  onChunk(float32) {
    if (!S.listening || !wsOpen()) return;
    const inputRate = this.ctx ? this.ctx.sampleRate : 16000;
    let mono = float32;
    if (inputRate !== 16000) mono = resampleLinear(float32, inputRate, 16000);
    // Level meter (RMS of this chunk).
    let sum = 0;
    for (let i = 0; i < mono.length; i++) sum += mono[i] * mono[i];
    const rms = Math.sqrt(sum / Math.max(1, mono.length));
    els.meterFill.style.width = Math.min(100, Math.round(rms * 300)) + "%";
    // Batch into ~512-sample (32 ms) frames.
    const joined = new Float32Array(this.outBuf.length + mono.length);
    joined.set(this.outBuf, 0);
    joined.set(mono, this.outBuf.length);
    let off = 0;
    while (joined.length - off >= 512) {
      sendPcm16(joined.subarray(off, off + 512));
      off += 512;
    }
    this.outBuf = joined.slice(off);
  },

  flush() {
    this.outBuf = new Float32Array(0);
    els.meterFill.style.width = "0%";
  },
};

function resampleLinear(input, fromRate, toRate) {
  if (fromRate === toRate) return input;
  const ratio = fromRate / toRate;
  const outLen = Math.max(1, Math.floor(input.length / ratio));
  const out = new Float32Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const i1 = Math.min(input.length - 1, i0 + 1);
    const frac = pos - i0;
    out[i] = input[i0] * (1 - frac) + input[i1] * frac;
  }
  return out;
}

function sendPcm16(samples) {
  const ws = S.ws;
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  const buf = new ArrayBuffer(samples.length * 2);
  const view = new DataView(buf);
  for (let i = 0; i < samples.length; i++) {
    const v = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(i * 2, Math.round(v * 32767), true);
  }
  try {
    ws.send(buf);
  } catch (e) { /* socket closing; will reconnect */ }
}

// ------------------------------------------------------------- talk button ---

function wsOpen() {
  return S.ws && S.ws.readyState === WebSocket.OPEN;
}

function sendJson(obj) {
  if (!wsOpen()) return false;
  try {
    S.ws.send(JSON.stringify(obj));
    return true;
  } catch (e) {
    return false;
  }
}

async function startListening(mode) {
  Playback.ensureCtx();
  if (Capture.ctx && Capture.ctx.state === "suspended") {
    try { await Capture.ctx.resume(); } catch (e) { /* noop */ }
  }
  const ok = await Capture.ensureMic();
  if (!ok) {
    S.listening = false;
    S.pttHeld = false;
    updateTalkUI();
    return;
  }
  if (Capture.ctx && Capture.ctx.state === "suspended") {
    try { await Capture.ctx.resume(); } catch (e) { /* noop */ }
  }
  // The key/button may have been released (or hands-free switched off) while
  // microphone permission was resolving. Do not start a ghost capture.
  if (mode === "ptt" && !S.pttHeld) {
    updateTalkUI();
    return;
  }
  if (mode === "hands-free" && !S.handsFree) {
    updateTalkUI();
    return;
  }
  if (!S.connected) {
    S.pttHeld = false;
    updateTalkUI();
    return;
  }
  Capture.flush();
  S.listening = true;
  S.capturePhase = "listening";
  sendJson({ type: "listen_start", mode });
  refreshStateUI(mode === "hands-free" ? "Listening (hands-free) — tap again to stop" : "Listening…");
  updateTalkUI();
}

function stopListening() {
  if (!S.listening && !S.pttHeld) return;
  S.listening = false;
  S.pttHeld = false;
  Capture.flush();
  sendJson({ type: "listen_stop" });
  // Local phase returns to idle; server confirms via state/vad frames.
  if (S.capturePhase === "listening") S.capturePhase = "idle";
  refreshStateUI();
  updateTalkUI();
}

function updateTalkUI() {
  const active = S.listening;
  els.talkBtn.classList.toggle("active", active);
  els.talkBtn.setAttribute("aria-pressed", String(active));
  if (S.handsFree) {
    els.talkLabel.textContent = active ? "Listening — tap to stop" : "Tap to talk (hands-free)";
    els.talkHint.textContent = "Hands-free is on: Space or this button toggles listening";
  } else {
    els.talkLabel.textContent = active ? "Listening — release to send" : "Hold Space to talk";
    els.talkHint.textContent = "Hold Space or press & hold this button";
  }
  els.listenLabel.textContent = active ? "● capturing" : "";
}

// Push-to-talk press / hands-free toggle shared by button + Space.
async function pressTalk() {
  if (!S.connected) {
    toast("Not connected yet — wait for the conversation to connect.");
    return;
  }
  if (S.handsFree) {
    if (S.listening) {
      stopListening();
    } else if (!S.startingListen) {
      S.startingListen = true;
      try { await startListening("hands-free"); } finally { S.startingListen = false; }
    }
  } else {
    if (S.listening || S.startingListen) return;
    S.pttHeld = true;
    S.startingListen = true;
    try { await startListening("ptt"); } finally { S.startingListen = false; }
  }
}

function releaseTalk() {
  if (S.handsFree) return; // hands-free toggles; release is a no-op
  if (S.pttHeld || S.listening) stopListening();
}

els.talkBtn.addEventListener("pointerdown", (e) => {
  e.preventDefault();
  try { els.talkBtn.setPointerCapture(e.pointerId); } catch (err) { /* noop */ }
  pressTalk();
});
els.talkBtn.addEventListener("pointerup", (e) => {
  e.preventDefault();
  releaseTalk();
});
els.talkBtn.addEventListener("pointercancel", () => releaseTalk());

document.addEventListener("keydown", (e) => {
  if (e.code !== "Space" || e.repeat) return;
  if (S.mode !== "voice") return;
  if (!els.pickerOverlay.hidden) return;
  const t = e.target;
  if (isTypingTarget(t)) return;
  if (t && t !== els.talkBtn && (t.tagName === "BUTTON" || t.tagName === "A" || t.tagName === "SELECT")) return;
  e.preventDefault(); // prevent page scroll / button activation
  pressTalk();
});
document.addEventListener("keyup", (e) => {
  if (e.code !== "Space" || e.repeat) return;
  if (S.handsFree) return; // hands-free uses keydown toggle only
  if (S.mode !== "voice") return;
  const t = e.target;
  if (isTypingTarget(t)) return;
  if (t && t !== els.talkBtn && (t.tagName === "BUTTON" || t.tagName === "A" || t.tagName === "SELECT")) return;
  e.preventDefault();
  releaseTalk();
});

function isTypingTarget(t) {
  return !!(t && (t.tagName === "TEXTAREA" || t.tagName === "INPUT" || t.tagName === "SELECT" || t.isContentEditable));
}

els.handsFree.addEventListener("change", () => {
  S.handsFree = els.handsFree.checked;
  localStorage.setItem(LS_HANDS_FREE, S.handsFree ? "1" : "0");
  if (S.listening) stopListening(); // mode switch ends any active capture
  updateTalkUI();
  updateFactMode();
});

// ------------------------------------------------------------------ text ---

function updateSendEnabled() {
  const hasText = els.textInput.value.trim().length > 0;
  els.sendBtn.disabled = !(S.connected && hasText);
}

els.textInput.addEventListener("input", updateSendEnabled);
els.textInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendText();
  }
});
els.sendBtn.addEventListener("click", sendText);

function sendText() {
  const text = els.textInput.value.trim();
  if (!text || !S.connected) return;
  Playback.ensureCtx();
  S.pendingUserText = text;
  renderTranscript();
  sendJson({ type: "text", text });
  els.textInput.value = "";
  updateSendEnabled();
  refreshStateUI("Sent — waiting for reply…");
}

// ------------------------------------------------------------ ws lifecycle ---

function wsUrl(conversationId) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return proto + "://" + location.host + "/voice?conversation_id=" + encodeURIComponent(conversationId);
}

function connect(conversationId) {
  // Tear down any previous socket so handlers can't interleave.
  const seq = ++S.wsSeq;
  if (S.ws) {
    try { S.ws.onclose = null; S.ws.onerror = null; S.ws.onmessage = null; S.ws.close(); } catch (e) { /* noop */ }
    S.ws = null;
  }
  clearTimeout(S.reconnectTimer);
  S.reconnectTimer = null;
  S.connected = false;
  S.wantConnection = true;
  // Fresh socket = fresh server generation counter.
  S.epoch = 0;
  Playback.reset();
  S.liveAssistant = "";
  S.capturePhase = "idle";
  S.listening = false;
  S.pttHeld = false;
  Capture.flush();

  setConn("Connecting…");
  setBanner("");
  let ws;
  try {
    ws = new WebSocket(wsUrl(conversationId));
  } catch (e) {
    scheduleReconnect(conversationId);
    return;
  }
  ws.binaryType = "arraybuffer";
  S.ws = ws;

  ws.onopen = () => {
    if (seq !== S.wsSeq) return;
    S.connected = true;
    S.reconnectAttempt = 0;
    setConn("Connected", "on");
    setBanner("");
    updateSendEnabled();
    updateTalkUI();
    startPing();
  };

  ws.onmessage = (ev) => {
    if (seq !== S.wsSeq) return;
    if (typeof ev.data === "string") {
      let frame;
      try {
        frame = JSON.parse(ev.data);
      } catch (e) {
        return;
      }
      handleFrame(frame);
    } else if (ev.data instanceof ArrayBuffer) {
      Playback.onBinary(ev.data);
    } else if (ev.data instanceof Blob) {
      ev.data.arrayBuffer().then((buf) => {
        if (seq === S.wsSeq) Playback.onBinary(buf);
      }).catch(() => {});
    }
  };

  ws.onerror = () => {
    if (seq !== S.wsSeq) return;
    // onclose follows; reconnect is handled there.
  };

  ws.onclose = (ev) => {
    if (seq !== S.wsSeq) return;
    S.ws = null;
    S.connected = false;
    stopPing();
    stopCaptureSilently();
    Playback.reset();
    setConn("Reconnecting…", "bad");
    updateSendEnabled();
    if (!S.wantConnection) return;
    // Nonrecoverable closes (e.g. conversation gone) are routed to the
    // picker by handleFrame; unexpected closes reconnect with backoff.
    if (ev.code === 1000) {
      scheduleReconnect(conversationId);
    } else {
      setBanner("Connection lost — reconnecting…");
      scheduleReconnect(conversationId);
    }
  };
}

function stopCaptureSilently() {
  S.listening = false;
  S.pttHeld = false;
  if (S.capturePhase === "listening") S.capturePhase = "idle";
  Capture.flush();
  updateTalkUI();
}

function scheduleReconnect(conversationId) {
  if (!S.wantConnection || S.conversationId !== conversationId) return;
  clearTimeout(S.reconnectTimer);
  const delay = Math.min(5000, 500 * Math.pow(2, S.reconnectAttempt)) + Math.random() * 200;
  S.reconnectAttempt++;
  setConn("Reconnecting…", "bad");
  S.reconnectTimer = setTimeout(() => {
    if (S.wantConnection && S.conversationId === conversationId) connect(conversationId);
  }, delay);
}

function disconnect() {
  S.wantConnection = false;
  clearTimeout(S.reconnectTimer);
  S.reconnectTimer = null;
  stopPing();
  stopCaptureSilently();
  S.wsSeq++; // invalidate stale socket handlers
  if (S.ws) {
    try { S.ws.onclose = null; S.ws.close(); } catch (e) { /* noop */ }
    S.ws = null;
  }
  S.connected = false;
  Playback.reset();
  setConn("Disconnected");
  updateSendEnabled();
}

function startPing() {
  stopPing();
  S.pingTimer = setInterval(() => {
    if (wsOpen()) sendJson({ type: "ping" });
  }, 25000);
}

function stopPing() {
  if (S.pingTimer) clearInterval(S.pingTimer);
  S.pingTimer = null;
}

// --------------------------------------------------------------- frames ---

function handleFrame(f) {
  if (!f || typeof f.type !== "string") return;
  switch (f.type) {
    case "session":
      S.agent = f.agent || "Agent";
      S.mockAgent = !!f.mock_agent;
      els.agentName.textContent = S.agent;
      els.factAgent.textContent = S.agent;
      els.mockBadge.hidden = !S.mockAgent;
      if (f.sample_rates && f.sample_rates.output) {
        els.factAudio.textContent = "mic " + (f.sample_rates.input || 16) / 1000 + " kHz · out " +
          (f.sample_rates.output / 1000) + " kHz";
      }
      break;

    case "sync":
      S.messages = Array.isArray(f.messages) ? f.messages : [];
      S.serverState = f.speaking ? "speaking" : (f.active ? (f.phase === "working" ? "working" : "thinking") : "idle");
      S.serverSpeaking = !!f.speaking;
      if (f.conversation_id) {
        S.conversationId = f.conversation_id;
        localStorage.setItem(LS_CONVO, String(f.conversation_id));
        els.factConvo.textContent = "#" + f.conversation_id;
      }
      S.liveAssistant = (f.active && f.partial_text) ? f.partial_text : "";
      if (!f.active) S.liveAssistant = "";
      renderTranscript();
      refreshStateUI(f.active && f.partial_text ? "Catching up on an active reply…" : "");
      break;

    case "transcript":
      S.messages = Array.isArray(f.messages) ? f.messages : [];
      S.serverState = f.active
        ? (Playback.speaking ? "speaking" : (f.phase === "working" ? "working" : "thinking"))
        : (Playback.speaking ? "speaking" : "idle");
      S.liveAssistant = "";
      if (f.active && f.partial_text) S.liveAssistant = f.partial_text;
      if (S.messages.length > 0) {
        const last = S.messages[S.messages.length - 1];
        if (last.role === "user") maybeClearPending(last.text);
      }
      renderTranscript();
      refreshStateUI();
      break;

    case "state":
      S.serverState = f.state || "idle";
      S.serverSpeaking = !!f.speaking;
      if (f.state === "idle" && !f.active && !f.speaking && !Playback.speaking) {
        refreshStateUI("");
      } else {
        refreshStateUI();
      }
      break;

    case "vad":
      if (f.event === "speech_start") {
        S.capturePhase = "listening";
        refreshStateUI("Listening…");
      } else if (f.event === "speech_end") {
        S.capturePhase = "transcribing";
        refreshStateUI("Transcribing…");
      }
      break;

    case "user_transcript":
      maybeClearPending(f.text);
      if (f.text && !lastMessageMatches("user", f.text)) {
        // Not yet in the authoritative list: show it now; the next
        // transcript snapshot replaces the list wholesale.
        S.messages = S.messages.concat([{ id: "local-" + Date.now(), role: "user", text: f.text, timestamp: Date.now() }]);
        renderTranscript();
      } else {
        renderTranscript();
      }
      if (f.modality === "voice") {
        S.capturePhase = "idle";
        refreshStateUI("Heard you — thinking…");
      }
      break;

    case "assistant_delta":
      if (typeof f.delta === "string" && f.delta) {
        S.liveAssistant += f.delta;
        renderTranscript();
        if (!Playback.speaking) refreshStateUI();
      }
      break;

    case "assistant_final":
      // Authoritative text lands via transcript snapshots; keep the live
      // bubble until then so nothing flashes away early.
      break;

    case "cue":
      if (f.text) refreshStateUI("Working on that…");
      break;

    case "audio_start":
      Playback.onStart(f);
      break;

    case "audio_end":
      Playback.onEnd(f);
      break;

    case "stop_audio":
      Playback.onStopAudio({ generation: f.generation || 0, reason: f.reason || "" });
      S.liveAssistant = "";
      break;

    case "bridge":
      if (f.status === "connected") {
        if (!S.connected || els.banner.textContent.indexOf("agent") === 0) setBanner("");
        refreshStateUI();
      } else {
        setBanner("Agent connection " + (f.status || "changing") + (f.detail ? " — " + f.detail : "") + ". Retrying…");
      }
      break;

    case "error": {
      const msg = f.message || "Something went wrong.";
      if (f.code === "conversation_not_found") {
        localStorage.removeItem(LS_CONVO);
        S.conversationId = null;
        disconnect();
        openPicker("That conversation no longer exists. Pick another or start a new one.");
      } else if (f.code === "conversation_in_use") {
        disconnect();
        openPicker(msg);
      } else if (f.recoverable === false) {
        toast(msg + " Returning to conversations.");
        disconnect();
        openPicker(msg);
      } else {
        toast(msg);
      }
      break;
    }

    case "pong":
      break;

    default:
      break; // ignore unknown frames
  }
}

// ------------------------------------------------------ conversation picker ---

async function apiList() {
  const res = await fetch("/api/conversations");
  if (!res.ok) throw new Error("Could not load conversations (HTTP " + res.status + ").");
  const data = await res.json();
  return Array.isArray(data.conversations) ? data.conversations : [];
}

async function apiCreate() {
  const res = await fetch("/api/conversations", { method: "POST" });
  if (!res.ok) {
    let detail = "";
    try {
      const body = await res.json();
      detail = body && body.error ? ": " + body.error : "";
    } catch (e) { /* noop */ }
    throw new Error("Could not create a conversation (HTTP " + res.status + ")" + detail + ".");
  }
  const data = await res.json();
  // POST returns the conversation object directly ({id, title, updatedAt}).
  if (data && typeof data.id !== "undefined") return data;
  if (data && data.conversation && typeof data.conversation.id !== "undefined") return data.conversation;
  throw new Error("Unexpected response when creating a conversation.");
}

function fmtDate(ts) {
  if (!ts) return "untitled";
  const d = new Date(typeof ts === "number" && ts < 1e12 ? ts * 1000 : ts);
  if (isNaN(d.getTime())) return "";
  return d.toLocaleString();
}

async function openPicker(notice) {
  els.pickerOverlay.hidden = false;
  els.pickerError.hidden = true;
  if (notice) {
    els.pickerError.textContent = notice;
    els.pickerError.hidden = false;
  }
  els.pickerCloseBtn.hidden = !S.conversationId;
  renderPickerLoading();
  try {
    const convos = await apiList();
    // Drop a stale stored id that no longer exists.
    const stored = localStorage.getItem(LS_CONVO);
    if (stored && !convos.some((c) => String(c.id) === stored)) {
      localStorage.removeItem(LS_CONVO);
    }
    renderPickerList(convos);
  } catch (e) {
    els.pickerList.innerHTML = "";
    els.pickerEmpty.hidden = true;
    els.pickerError.textContent = e.message || "Could not load conversations.";
    els.pickerError.hidden = false;
  }
}

function renderPickerLoading() {
  els.pickerList.innerHTML = "";
  const li = document.createElement("li");
  li.innerHTML = '<span class="muted">Loading…</span>';
  els.pickerList.appendChild(li);
  els.pickerEmpty.hidden = true;
}

function renderPickerList(convos) {
  els.pickerList.innerHTML = "";
  els.pickerEmpty.hidden = convos.length > 0;
  for (const c of convos) {
    const li = document.createElement("li");
    const label = document.createElement("span");
    label.className = "picker-title";
    label.textContent = c.title || ("Conversation " + c.id);
    const date = document.createElement("span");
    date.className = "picker-date";
    const when = fmtDate(c.updatedAt);
    if (when) date.textContent = when;
    label.appendChild(date);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-primary";
    btn.textContent = "Resume";
    btn.addEventListener("click", () => selectConversation(c.id));
    li.appendChild(label);
    li.appendChild(btn);
    els.pickerList.appendChild(li);
  }
  if (convos.length === 0) {
    els.newConvoBtn.focus();
  }
}

function closePicker() {
  els.pickerOverlay.hidden = true;
}

async function selectConversation(id) {
  S.conversationId = id;
  localStorage.setItem(LS_CONVO, String(id));
  els.factConvo.textContent = "#" + id;
  closePicker();
  connect(id);
}

els.newConvoBtn.addEventListener("click", async () => {
  els.newConvoBtn.disabled = true;
  els.pickerError.hidden = true;
  try {
    const convo = await apiCreate();
    await selectConversation(convo.id);
  } catch (e) {
    els.pickerError.textContent = e.message || "Could not create a conversation.";
    els.pickerError.hidden = false;
  } finally {
    els.newConvoBtn.disabled = false;
  }
});

els.pickerCloseBtn.addEventListener("click", closePicker);
els.convosBtn.addEventListener("click", () => openPicker(""));

window.addEventListener("beforeunload", () => {
  S.wantConnection = false;
  if (S.ws) {
    try { S.ws.close(); } catch (e) { /* noop */ }
  }
});

// ------------------------------------------------------------------ init ---

async function init() {
  els.handsFree.checked = S.handsFree;
  setMode(S.mode);
  S.messages = [];
  renderTranscript();
  refreshStateUI();
  updateSendEnabled();

  let convos = [];
  try {
    convos = await apiList();
  } catch (e) {
    openPicker(e.message || "Could not reach the gateway. Is the service running?");
    return;
  }
  const stored = localStorage.getItem(LS_CONVO);
  if (stored && convos.some((c) => String(c.id) === stored)) {
    await selectConversation(Number(stored));
  } else {
    if (stored) localStorage.removeItem(LS_CONVO);
    openPicker("");
  }
}

init();
