/*
 * Reusable browser voice session for the minimal /voice screen.
 *
 * The protocol and audio pipeline are refactored from the previous
 * VoiceControls component: same-origin /voice WebSocket, PCM16 capture through
 * the AudioWorklet, epoch-protected playback, VAD/user state mirroring, and
 * reconnect handling. The UI only observes the reactive state (status, mic
 * level, playback level) and calls connect/retry.
 */

export type VoiceStatus =
  | 'idle'
  | 'connecting'
  | 'listening'
  | 'transcribing'
  | 'thinking'
  | 'working'
  | 'speaking'
  | 'error';

export type CaptureMode = 'ptt' | 'hands-free';

export type VoiceSentenceSection = 'gist' | 'detail';

export type VoiceSentenceSpan = {
  id: number;
  raw_start: number;
  raw_end: number;
  section: VoiceSentenceSection;
};

export type VoiceAnswer = {
  replyId: string;
  text: string;
  sentences: VoiceSentenceSpan[];
  activeSentenceId: number | null;
  complete: boolean;
};

type PlaybackSegment = {
  generation: number;
  segment_id: number;
  sample_rate: number;
  sentence_id: number | null;
  chunks: ArrayBuffer[];
};

type MicPreparation = 'ready' | 'needs-gesture' | 'error';

const MAX_RECONNECT_ATTEMPTS = 3;
const RECONNECT_DELAY_MS = 1200;

export class VoiceSession {
  // Reactive state observed by the voice screen.
  status = $state<VoiceStatus>('idle');
  connected = $state(false);
  listening = $state(false);
  starting = $state(false);
  needsGesture = $state(false);
  level = $state(0);
  agentLevel = $state(0);
  agentSpeaking = $state(false);
  userSpeechActive = $state(false);
  errorMessage = $state('');
  fatalError = $state(false);
  bridgeWarning = $state('');
  lastHeard = $state('');
  completedTurns = $state(0);
  greetingText = $state('');
  emptyConversation = $state(true);
  answers = $state<VoiceAnswer[]>([]);
  activeReplyId = $state<string | null>(null);
  continuationAvailable = $state(false);
  paused = $state(false);

  private autoStart = true;
  private destroyed = false;
  private wantConnected = false;
  private targetId: number | null = null;
  private pendingGreet = false;
  private ws: WebSocket | null = null;
  private wsSeq = 0;
  private noReconnect = false;
  private everOpened = false;
  private reconnectAttempts = 0;
  private reconnectTimer: number | null = null;
  private voiceTurnPending = false;
  // Push-to-talk: the mic is only open while the user holds the talk control.
  private pttHeld = false;

  // Capture graph (created on a user gesture or when allowed by the browser).
  private micStream: MediaStream | null = null;
  private micCtx: AudioContext | null = null;
  private micSource: MediaStreamAudioSourceNode | null = null;
  private micNode: AudioWorkletNode | null = null;
  private micOutBuf = new Float32Array(0);

  // Playback graph and audio epochs (the gateway starts each socket at gen 0).
  private playbackCtx: AudioContext | null = null;
  private playbackAnalyser: AnalyserNode | null = null;
  private playbackMeterData: Float32Array<ArrayBuffer> | null = null;
  private nextStartTime = 0;
  private playbackSources = new Set<AudioBufferSourceNode>();
  private openSegment: PlaybackSegment | null = null;
  private epoch = 0;
  private rafId: number | null = null;
  private sentenceSourceCounts = new Map<number, number>();
  private sentenceStarted = new Set<number>();
  private sourceTimers = new Map<AudioBufferSourceNode, number>();

  constructor(options: { autoStart?: boolean } = {}) {
    this.autoStart = options.autoStart ?? true;
  }

  /* ------------------------------ lifecycle ------------------------------ */

  connect(conversationId: number, options: { greet?: boolean } = {}): void {
    if (this.destroyed) return;
    this.targetId = conversationId;
    this.pendingGreet = options.greet === true;
    this.wantConnected = true;
    this.noReconnect = false;
    this.reconnectAttempts = 0;
    this.needsGesture = false;
    this.errorMessage = '';
    this.fatalError = false;
    this.greetingText = '';
    this.answers = [];
    this.activeReplyId = null;
    this.continuationAvailable = false;
    this.paused = false;
    this.startMeterLoop();
    this.openSocket(conversationId, false);
  }

  disconnect(): void {
    this.wantConnected = false;
    this.noReconnect = true;
    this.pendingGreet = false;
    this.closeSocket();
    this.status = 'idle';
    this.needsGesture = false;
  }

  destroy(): void {
    if (this.destroyed) return;
    this.destroyed = true;
    this.wantConnected = false;
    this.noReconnect = true;
    this.closeSocket();
    this.stopMeterLoop();
    if (this.playbackCtx) {
      const ctx = this.playbackCtx;
      this.playbackCtx = null;
      void ctx.close().catch(() => {});
    }
    this.playbackAnalyser = null;
    this.playbackMeterData = null;
    this.status = 'idle';
    this.voiceTurnPending = false;
  }

  /** Retry after a gateway outage or microphone denial. */
  retry(): void {
    if (this.destroyed || !this.wantConnected || this.targetId === null) return;
    this.errorMessage = '';
    this.fatalError = false;
    this.needsGesture = false;
    if (!this.connected) {
      this.noReconnect = false;
      this.reconnectAttempts = 0;
      this.openSocket(this.targetId, false);
      return;
    }
    // Push-to-talk: never start listening on retry; wait for the next hold.
    this.status = 'idle';
  }

  /* ------------------------------ connection ----------------------------- */

  private wsUrl(id: number, greet: boolean): string {
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const base = `${proto}://${window.location.host}/voice?conversation_id=${encodeURIComponent(id)}`;
    return greet ? `${base}&greet=1` : base;
  }

  private clearReconnect(): void {
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private closeSocket(): void {
    this.clearReconnect();
    this.wsSeq++;
    if (this.ws) {
      const old = this.ws;
      this.ws = null;
      old.onopen = null;
      old.onmessage = null;
      old.onclose = null;
      old.onerror = null;
      try {
        old.close();
      } catch {
        // noop
      }
    }
    this.connected = false;
    this.starting = false;
    this.listening = false;
    this.pttHeld = false;
    this.userSpeechActive = false;
    this.stopCaptureSilently();
    this.playbackReset();
    this.releaseMic();
  }

  private openSocket(id: number, preserveError: boolean): void {
    this.closeSocket();
    // The landing -> Voice greeting is sent at most once per entry: the
    // first successful socket open consumes the flag so reconnects stay
    // silent, while a retry after an unreachable gateway can still greet.
    const greet = this.pendingGreet && !this.everOpened;
    const seq = ++this.wsSeq;
    this.noReconnect = false;
    this.fatalError = false;
    this.status = 'connecting';
    if (!preserveError) this.errorMessage = '';
    this.bridgeWarning = '';
    let socket: WebSocket;
    try {
      socket = new WebSocket(this.wsUrl(id, greet));
    } catch {
      this.setFatalError('Could not open the voice connection. Retry to reconnect.');
      return;
    }
    this.ws = socket;
    socket.binaryType = 'arraybuffer';

    socket.onopen = () => {
      if (seq !== this.wsSeq) return;
      this.connected = true;
      this.everOpened = true;
      this.pendingGreet = false;
      this.reconnectAttempts = 0;
      this.epoch = 0;
      this.playbackReset();
      this.errorMessage = '';
      this.status = 'idle';
      if (this.autoStart && this.wantConnected && !this.destroyed) {
        void this.startHandsFree();
      }
    };

    socket.onmessage = (event) => {
      if (seq !== this.wsSeq) return;
      if (typeof event.data === 'string') {
        let frame: Record<string, unknown>;
        try {
          frame = JSON.parse(event.data) as Record<string, unknown>;
        } catch {
          return;
        }
        this.handleFrame(frame);
      } else if (event.data instanceof ArrayBuffer) {
        this.playbackOnBinary(event.data);
      } else if (event.data instanceof Blob) {
        void event.data.arrayBuffer().then((buffer) => {
          if (seq === this.wsSeq) this.playbackOnBinary(buffer);
        });
      }
    };

    socket.onerror = () => {
      // onclose follows and handles reconnect.
    };

    socket.onclose = () => {
      if (seq !== this.wsSeq) return;
      this.ws = null;
      this.connected = false;
      this.starting = false;
      this.listening = false;
      this.userSpeechActive = false;
      this.stopCaptureSilently();
      this.playbackReset();
      this.releaseMic();
      if (this.destroyed || !this.wantConnected) return;
      if (this.noReconnect) {
        if (this.status !== 'error') this.status = 'error';
        return;
      }
      this.reconnectAttempts += 1;
      if (this.reconnectAttempts > MAX_RECONNECT_ATTEMPTS) {
        this.noReconnect = true;
        this.fatalError = true;
        this.status = 'error';
        this.errorMessage = this.everOpened
          ? 'Voice connection was lost. Retry to reconnect.'
          : 'Voice gateway is unavailable. Check that the voice service is running, then retry.';
        return;
      }
      this.status = 'connecting';
      if (!this.everOpened) this.errorMessage = 'Voice gateway is unavailable — retrying…';
      this.scheduleReconnect(id, seq);
    };
  }

  private scheduleReconnect(id: number, seq: number): void {
    this.clearReconnect();
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      if (seq !== this.wsSeq || this.destroyed || !this.wantConnected || this.targetId !== id) return;
      this.openSocket(id, true);
    }, RECONNECT_DELAY_MS);
  }

  private handleFrame(frame: Record<string, unknown>): void {
    const type = String(frame.type ?? '');
    switch (type) {
      case 'session':
        break;
      case 'greeting':
        // Landing -> Voice entry greeting. Shown subtly under the Assistant
        // caption only while it is being spoken; never a transcript entry.
        if (!this.fatalError && typeof frame.text === 'string' && frame.text) {
          this.greetingText = frame.text;
        }
        break;
      case 'sync':
        if (this.fatalError) break;
        this.answers = [];
        this.activeReplyId = null;
        this.continuationAvailable = false;
        this.paused = false;
        if (Array.isArray(frame.messages)) {
          this.emptyConversation = frame.messages.length === 0;
        }
        this.hydrateAnswers(frame.messages, frame.partial_text);
        if (frame.speaking) this.status = 'speaking';
        else if (frame.active) this.status = frame.phase === 'working' ? 'working' : 'thinking';
        else this.status = 'idle';
        break;
      case 'transcript':
        if (this.fatalError) break;
        if (Array.isArray(frame.messages)) {
          this.emptyConversation = frame.messages.length === 0;
          this.reconcileAnswers(frame.messages, frame.partial_text);
        }
        break;
      case 'state': {
        if (this.fatalError) break;
        const next = String(frame.state ?? 'idle') as VoiceStatus;
        this.status = next;
        if (next !== 'listening') this.userSpeechActive = false;
        break;
      }
      case 'vad':
        if (this.fatalError) break;
        if (frame.event === 'speech_start') {
          this.status = 'listening';
          this.userSpeechActive = true;
        } else if (frame.event === 'speech_end') {
          this.status = 'transcribing';
          this.userSpeechActive = false;
        }
        break;
      case 'user_transcript':
        if (frame.modality === 'voice' && typeof frame.text === 'string') {
          this.lastHeard = frame.text;
          this.errorMessage = '';
          this.voiceTurnPending = true;
        }
        break;
      case 'assistant_delta': {
        if (typeof frame.delta !== 'string' || !frame.delta) break;
        const replyId =
          typeof frame.run_key === 'string' && frame.run_key
            ? frame.run_key
            : (this.activeReplyId ?? this.answers[this.answers.length - 1]?.replyId ?? 'live');
        const existing = this.answers.find((item) => item.replyId === replyId);
        if (!existing) {
          this.answers = [
            ...this.answers,
            {
              replyId,
              text: frame.delta,
              sentences: [],
              activeSentenceId: null,
              complete: false
            }
          ];
        } else {
          this.answers = this.answers.map((item) =>
            item.replyId === replyId
              ? { ...item, text: item.text + frame.delta, complete: false }
              : item
          );
        }
        break;
      }
      case 'assistant_final': {
        if (this.voiceTurnPending) {
          this.voiceTurnPending = false;
          this.completedTurns += 1;
        }
        const replyId =
          typeof frame.run_key === 'string'
            ? frame.run_key
            : (this.activeReplyId ?? this.answers[this.answers.length - 1]?.replyId ?? '');
        this.answers = this.answers.map((item) => {
          if (item.replyId !== replyId) return item;
          const text =
            typeof frame.text === 'string' && frame.text ? frame.text : item.text;
          return { ...item, text, complete: true };
        });
        break;
      }
      case 'reply_sentences': {
        const sentences: VoiceSentenceSpan[] = [];
        if (Array.isArray(frame.sentences)) {
          for (const item of frame.sentences) {
            if (!item || typeof item !== 'object') continue;
            const raw = item as Record<string, unknown>;
            const id = Number(raw.id);
            const rawStart = Number(raw.raw_start);
            const rawEnd = Number(raw.raw_end);
            const section =
              raw.section === 'detail' ? 'detail' : raw.section === 'gist' ? 'gist' : null;
            if (
              !Number.isInteger(id) ||
              !Number.isInteger(rawStart) ||
              !Number.isInteger(rawEnd) ||
              !section
            ) {
              continue;
            }
            sentences.push({ id, raw_start: rawStart, raw_end: rawEnd, section });
          }
        }
        const replyId = typeof frame.reply_id === 'string' ? frame.reply_id : '';
        const complete = frame.complete === true;
        if (!replyId) break;
        const existing = this.answers.find((item) => item.replyId === replyId);
        if (!existing) {
          this.answers = [
            ...this.answers,
            {
              replyId,
              text: '',
              sentences,
              activeSentenceId: null,
              complete
            }
          ];
        } else {
          this.answers = this.answers.map((item) =>
            item.replyId === replyId
              ? { ...item, sentences, complete: item.complete || complete }
              : item
          );
        }
        break;
      }
      case 'sentence_active': {
        const sentenceId =
          typeof frame.sentence_id === 'number' && Number.isInteger(frame.sentence_id)
            ? frame.sentence_id
            : null;
        const replyId = typeof frame.reply_id === 'string' ? frame.reply_id : '';
        const targetId =
          replyId || this.activeReplyId || this.answers[this.answers.length - 1]?.replyId || '';
        this.answers = this.answers.map((item) =>
          item.replyId === targetId
            ? { ...item, activeSentenceId: sentenceId }
            : item.activeSentenceId === null
              ? item
              : { ...item, activeSentenceId: null }
        );
        break;
      }
      case 'playback_state': {
        this.activeReplyId =
          typeof frame.active_reply_id === 'string' && frame.active_reply_id
            ? frame.active_reply_id
            : null;
        this.continuationAvailable = frame.continuation_available === true;
        this.paused = frame.paused === true;
        break;
      }
      case 'audio_start':
        this.playbackOnStart(frame);
        break;
      case 'audio_end':
        this.playbackOnEnd(frame);
        break;
      case 'stop_audio':
        this.playbackOnStop(frame);
        if (this.answers.some((item) => item.activeSentenceId !== null)) {
          this.answers = this.answers.map((item) =>
            item.activeSentenceId === null ? item : { ...item, activeSentenceId: null }
          );
        }
        if (this.listening) this.status = 'listening';
        else if (this.status === 'speaking') this.status = 'idle';
        break;
      case 'bridge':
        this.bridgeWarning =
          frame.status === 'connected'
            ? ''
            : 'The agent event stream is reconnecting. A run already in progress will sync without replaying audio.';
        break;
      case 'error': {
        const message = typeof frame.message === 'string' ? frame.message : 'Voice request failed.';
        this.errorMessage = message;
        if (
          frame.code === 'conversation_in_use' ||
          frame.code === 'conversation_not_found' ||
          frame.recoverable === false
        ) {
          this.noReconnect = true;
          this.fatalError = true;
          this.status = 'error';
          try {
            this.ws?.close();
          } catch {
            // noop
          }
        }
        break;
      }
      default:
        break;
    }
  }

  private sendJson(payload: Record<string, unknown>): boolean {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
    try {
      this.ws.send(JSON.stringify(payload));
      return true;
    } catch {
      return false;
    }
  }

  /** Submit a starter-chip prompt as a spoken-style voice turn. */
  say(text: string): boolean {
    const trimmed = text.trim();
    if (!trimmed || !this.connected) return false;
    const sent = this.sendJson({ type: 'say', text: trimmed });
    if (sent) {
      this.lastHeard = trimmed;
      this.voiceTurnPending = true;
      this.errorMessage = '';
    }
    return sent;
  }

  /** Resume playback from the gateway's Continuation point. */
  continuePlayback(): boolean {
    if (!this.connected) return false;
    this.ensurePlaybackCtx();
    return this.sendJson({ type: 'continue' });
  }

  /** Pause/stop playback at the last completed sentence, keeping the point. */
  pausePlayback(): boolean {
    if (!this.connected) return false;
    return this.sendJson({ type: 'pause_playback' });
  }

  /** Speak an answer from a specific gateway sentence and move the point. */
  tapSentence(replyId: string, sentenceId: number): boolean {
    if (!this.connected || !replyId || !Number.isInteger(sentenceId)) return false;
    this.ensurePlaybackCtx();
    return this.sendJson({ type: 'tap_sentence', reply_id: replyId, sentence_id: sentenceId });
  }

  private hydrateAnswers(messages: unknown, partial: unknown): void {
    const next: VoiceAnswer[] = [];
    if (Array.isArray(messages)) {
      for (const item of messages) {
        if (!item || typeof item !== 'object') continue;
        const message = item as { id?: unknown; role?: unknown; text?: unknown };
        if (
          message.role !== 'assistant' ||
          typeof message.text !== 'string' ||
          !message.text
        ) {
          continue;
        }
        const replyId = typeof message.id === 'string' && message.id ? message.id : 'stored';
        next.push({
          replyId,
          text: message.text,
          sentences: [],
          activeSentenceId: null,
          complete: true
        });
      }
    }
    if (next.length === 0 && typeof partial === 'string' && partial) {
      next.push({
        replyId: 'live',
        text: partial,
        sentences: [],
        activeSentenceId: null,
        complete: false
      });
    }
    this.answers = next;
  }

  private reconcileAnswers(messages: unknown, partial: unknown): void {
    if (!Array.isArray(messages)) return;
    const existing = [...this.answers];
    const next: VoiceAnswer[] = [];
    for (const item of messages) {
      if (!item || typeof item !== 'object') continue;
      const message = item as { id?: unknown; role?: unknown; text?: unknown };
      if (
        message.role !== 'assistant' ||
        typeof message.text !== 'string' ||
        !message.text
      ) {
        continue;
      }
      const text = message.text;
      const replyId = typeof message.id === 'string' && message.id ? message.id : 'stored';
      let found = existing.find((answer) => answer.replyId === replyId);
      if (!found) {
        found = existing.find(
          (answer) =>
            answer.text === text ||
            (answer.text.length > 0 && text.startsWith(answer.text)) ||
            (text.length > 0 && answer.text.startsWith(text))
        );
      }
      if (found) {
        // Keep the existing reply identity (e.g. a live run key) so the
        // gateway's active-answer frames and tap targets stay aligned.
        next.push({ ...found, text, complete: true });
      } else {
        next.push({
          replyId,
          text,
          sentences: [],
          activeSentenceId: null,
          complete: true
        });
      }
    }
    // Keep any still-live answer not yet committed to the transcript.
    for (const answer of existing) {
      if (!answer.complete && !next.some((item) => item.replyId === answer.replyId)) {
        next.push(answer);
      }
    }
    if (next.length > 0) {
      this.answers = next;
    } else if (typeof partial === 'string' && partial && this.answers.length === 0) {
      this.answers = [
        {
          replyId: 'live',
          text: partial,
          sentences: [],
          activeSentenceId: null,
          complete: false
        }
      ];
    }
  }

  private setFatalError(message: string): void {
    this.errorMessage = message;
    this.fatalError = true;
    this.status = 'error';
    this.needsGesture = false;
  }

  /* ------------------------------ capture -------------------------------- */

  private async resumeIfNeeded(ctx: AudioContext): Promise<boolean> {
    if (ctx.state === 'running') return true;
    try {
      await Promise.race([
        ctx.resume().catch(() => {}),
        new Promise<void>((resolve) => window.setTimeout(resolve, 250))
      ]);
    } catch {
      // noop
    }
    // TypeScript keeps the pre-await narrowing of the mutable context state.
    return (ctx.state as AudioContextState) === 'running';
  }

  private async ensureMic(): Promise<MicPreparation> {
    if (this.micStream && this.micCtx) {
      const running = await this.resumeIfNeeded(this.micCtx);
      return running ? 'ready' : 'needs-gesture';
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      this.setFatalError('Microphone access is not available in this browser.');
      return 'error';
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
      });
    } catch (error) {
      const name = (error as { name?: string } | null)?.name;
      if (name === 'NotAllowedError' || name === 'SecurityError' || name === 'PermissionDeniedError') {
        this.setFatalError('Microphone access was denied. Allow the microphone and try again.');
      } else {
        this.setFatalError('Microphone access was denied or unavailable. Allow the microphone and try again.');
      }
      return 'error';
    }
    if (this.destroyed || !this.wantConnected || !this.connected || this.fatalError) {
      for (const track of stream.getTracks()) track.stop();
      return 'error';
    }
    this.micStream = stream;
    const AC =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AC) {
      this.releaseMic();
      this.setFatalError('Web Audio is not available in this browser.');
      return 'error';
    }
    try {
      try {
        this.micCtx = new AC({ sampleRate: 16000 });
      } catch {
        this.micCtx = new AC();
      }
      const running = await this.resumeIfNeeded(this.micCtx);
      if (!running) {
        this.releaseMic();
        return 'needs-gesture';
      }
      await this.micCtx.audioWorklet.addModule('/voice-pcm-worklet.js');
      if (this.destroyed || !this.wantConnected || !this.connected || this.fatalError) {
        this.releaseMic();
        return 'error';
      }
      this.micSource = this.micCtx.createMediaStreamSource(this.micStream);
      this.micNode = new AudioWorkletNode(this.micCtx, 'pcm-capture');
      this.micNode.port.onmessage = (event: MessageEvent<Float32Array>) => this.onWorkletChunk(event.data);
      this.micSource.connect(this.micNode);
      return 'ready';
    } catch {
      this.releaseMic();
      if (this.destroyed || !this.wantConnected || !this.connected || this.fatalError) return 'error';
      this.setFatalError('Could not start audio capture. Check that /voice-pcm-worklet.js loads.');
      return 'error';
    }
  }

  private releaseMic(): void {
    if (this.micNode) {
      this.micNode.port.onmessage = null;
      try {
        this.micNode.disconnect();
      } catch {
        // noop
      }
      this.micNode = null;
    }
    if (this.micSource) {
      try {
        this.micSource.disconnect();
      } catch {
        // noop
      }
      this.micSource = null;
    }
    if (this.micStream) {
      for (const track of this.micStream.getTracks()) track.stop();
      this.micStream = null;
    }
    if (this.micCtx) {
      void this.micCtx.close().catch(() => {});
      this.micCtx = null;
    }
    this.micOutBuf = new Float32Array(0);
    this.level = 0;
  }

  private stopCaptureSilently(): void {
    this.micOutBuf = new Float32Array(0);
    this.level = 0;
  }

  private flushCapture(): void {
    this.micOutBuf = new Float32Array(0);
    this.level = 0;
  }

  private onWorkletChunk(samples: Float32Array): void {
    if (!this.listening || !this.connected || !this.wantConnected) return;
    const sampleRate = this.micCtx?.sampleRate ?? 16000;
    const mono = sampleRate === 16000 ? samples : this.resampleLinear(samples, sampleRate, 16000);
    let sum = 0;
    for (let i = 0; i < mono.length; i++) sum += mono[i]! * mono[i]!;
    const rms = Math.sqrt(sum / Math.max(1, mono.length));
    this.level = Math.min(100, Math.round(rms * 300));

    const joined = new Float32Array(this.micOutBuf.length + mono.length);
    joined.set(this.micOutBuf, 0);
    joined.set(mono, this.micOutBuf.length);
    let offset = 0;
    while (joined.length - offset >= 512) {
      this.sendPcm(joined.subarray(offset, offset + 512));
      offset += 512;
    }
    this.micOutBuf = joined.slice(offset);
  }

  private sendPcm(samples: Float32Array): void {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
    const buffer = new ArrayBuffer(samples.length * 2);
    const view = new DataView(buffer);
    for (let i = 0; i < samples.length; i++) {
      const value = Math.max(-1, Math.min(1, samples[i] ?? 0));
      view.setInt16(i * 2, Math.round(value * 32767), true);
    }
    try {
      this.ws.send(buffer);
    } catch {
      // socket is closing; reconnect logic will handle it
    }
  }

  private resampleLinear(input: Float32Array, fromRate: number, toRate: number): Float32Array {
    if (fromRate === toRate) return input;
    const ratio = fromRate / toRate;
    const outLength = Math.max(1, Math.floor(input.length / ratio));
    const out = new Float32Array(outLength);
    for (let i = 0; i < outLength; i++) {
      const position = i * ratio;
      const left = Math.floor(position);
      const right = Math.min(input.length - 1, left + 1);
      const fraction = position - left;
      out[i] = (input[left] ?? 0) * (1 - fraction) + (input[right] ?? 0) * fraction;
    }
    return out;
  }

  async startHandsFree(): Promise<boolean> {
    return this.beginCapture('hands-free');
  }

  /**
   * Push-to-talk: call on press/hold. Opens the mic and streams audio only
   * after the socket is ready; releasing early cancels the pending start.
   */
  async startPushToTalk(): Promise<boolean> {
    if (this.destroyed) return false;
    if (this.pttHeld) return this.listening;
    this.pttHeld = true;
    const started = await this.beginCapture('ptt');
    if (!started) {
      this.pttHeld = false;
      return false;
    }
    if (!this.pttHeld) {
      this.endPushToTalk();
      return false;
    }
    return true;
  }

  /**
   * Push-to-talk: call on release. Stops streaming immediately, tells the
   * gateway to transcribe what was captured, and closes the microphone so it
   * is not hot while idle.
   */
  endPushToTalk(): void {
    this.pttHeld = false;
    if (!this.listening) return;
    this.listening = false;
    this.userSpeechActive = false;
    this.flushCapture();
    this.sendJson({ type: 'listen_stop' });
    this.releaseMic();
    if (this.status === 'listening') this.status = 'transcribing';
  }

  async beginCapture(mode: CaptureMode = 'hands-free'): Promise<boolean> {
    if (this.destroyed) return false;
    if (!this.connected) {
      if (this.status !== 'connecting' && this.status !== 'error') {
        this.errorMessage = 'Voice is offline. Retry to reconnect.';
      }
      return false;
    }
    if (this.starting || this.listening) return false;
    this.starting = true;
    this.needsGesture = false;
    try {
      this.ensurePlaybackCtx();
      const mic = await this.ensureMic();
      if (mic === 'needs-gesture') {
        this.needsGesture = true;
        this.errorMessage = '';
        this.status = 'idle';
        return false;
      }
      if (mic !== 'ready') return false;
      if (this.fatalError) return false;
      if (mode === 'ptt' && !this.pttHeld) {
        this.releaseMic();
        return false;
      }
      if (this.playbackCtx && !(await this.resumeIfNeeded(this.playbackCtx))) {
        if (this.fatalError || !this.connected) return false;
        this.releaseMic();
        this.needsGesture = true;
        this.errorMessage = '';
        this.status = 'idle';
        return false;
      }
      if (!this.connected || !this.wantConnected || this.destroyed || this.fatalError) return false;
      if (mode === 'ptt' && !this.pttHeld) {
        this.releaseMic();
        return false;
      }
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
      this.flushCapture();
      this.listening = true;
      this.userSpeechActive = false;
      this.status = 'listening';
      this.errorMessage = '';
      this.fatalError = false;
      this.sendJson({ type: 'listen_start', mode });
      return true;
    } finally {
      this.starting = false;
    }
  }

  /* ------------------------------ playback ------------------------------- */

  private ensurePlaybackCtx(): AudioContext | null {
    if (this.playbackCtx) {
      if (this.playbackCtx.state === 'suspended') {
        void this.playbackCtx.resume().catch(() => {});
      }
      return this.playbackCtx;
    }
    const AC =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AC) return null;
    try {
      this.playbackCtx = new AC({ sampleRate: 24000 });
    } catch {
      try {
        this.playbackCtx = new AC();
      } catch {
        return null;
      }
    }
    try {
      const analyser = this.playbackCtx.createAnalyser();
      analyser.fftSize = 1024;
      analyser.smoothingTimeConstant = 0.6;
      analyser.connect(this.playbackCtx.destination);
      this.playbackAnalyser = analyser;
      this.playbackMeterData = new Float32Array(analyser.fftSize);
    } catch {
      this.playbackAnalyser = null;
      this.playbackMeterData = null;
    }
    if (this.playbackCtx.state === 'suspended') {
      void this.playbackCtx.resume().catch(() => {});
    }
    this.nextStartTime = this.playbackCtx.currentTime;
    return this.playbackCtx;
  }

  private startMeterLoop(): void {
    if (typeof window === 'undefined' || this.rafId !== null) return;
    const tick = () => {
      if (this.destroyed) {
        this.rafId = null;
        return;
      }
      this.rafId = window.requestAnimationFrame(tick);
      if (!this.playbackAnalyser || !this.playbackMeterData) return;
      if (this.playbackSources.size === 0) {
        if (this.agentLevel !== 0) this.agentLevel = 0;
        return;
      }
      this.playbackAnalyser.getFloatTimeDomainData(this.playbackMeterData);
      let sum = 0;
      for (let i = 0; i < this.playbackMeterData.length; i++) {
        const value = this.playbackMeterData[i] ?? 0;
        sum += value * value;
      }
      const rms = Math.sqrt(sum / Math.max(1, this.playbackMeterData.length));
      this.agentLevel = Math.min(100, Math.round(rms * 300));
    };
    this.rafId = window.requestAnimationFrame(tick);
  }

  private stopMeterLoop(): void {
    if (this.rafId !== null) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    this.agentLevel = 0;
  }

  private clearSentenceProgress(): void {
    for (const timer of this.sourceTimers.values()) window.clearTimeout(timer);
    this.sourceTimers.clear();
    this.sentenceSourceCounts.clear();
    this.sentenceStarted.clear();
  }

  private stopSources(): void {
    this.clearSentenceProgress();
    for (const source of this.playbackSources) {
      try {
        source.stop();
      } catch {
        // already ended
      }
      try {
        source.disconnect();
      } catch {
        // noop
      }
    }
    this.playbackSources.clear();
  }

  private playbackReset(): void {
    this.stopSources();
    this.openSegment = null;
    this.agentSpeaking = false;
    this.agentLevel = 0;
    this.greetingText = '';
    if (this.answers.some((item) => item.activeSentenceId !== null)) {
      this.answers = this.answers.map((item) =>
        item.activeSentenceId === null ? item : { ...item, activeSentenceId: null }
      );
    }
    if (this.playbackCtx) this.nextStartTime = this.playbackCtx.currentTime;
  }

  private playbackOnStart(frame: Record<string, unknown>): void {
    const generation = Number(frame.generation ?? 0);
    if (generation < this.epoch) return;
    this.ensurePlaybackCtx();
    const sentenceId = frame.sentence_id;
    this.openSegment = {
      generation,
      segment_id: Number(frame.segment_id ?? 0),
      sample_rate: Number(frame.sample_rate ?? 24000),
      sentence_id:
        typeof sentenceId === 'number' && Number.isInteger(sentenceId) ? sentenceId : null,
      chunks: []
    };
  }

  private playbackOnBinary(data: ArrayBuffer): void {
    if (!this.openSegment || this.openSegment.generation < this.epoch) return;
    this.openSegment.chunks.push(data);
  }

  private playbackOnEnd(frame: Record<string, unknown>): void {
    const segment = this.openSegment;
    this.openSegment = null;
    if (!segment) return;
    if (segment.generation < this.epoch || segment.segment_id !== Number(frame.segment_id ?? 0)) return;
    const total = segment.chunks.reduce((sum, chunk) => sum + chunk.byteLength, 0);
    if (total === 0 || total % 2 !== 0) return;
    const ctx = this.ensurePlaybackCtx();
    if (!ctx) return;
    const merged = new Uint8Array(total);
    let offset = 0;
    for (const chunk of segment.chunks) {
      merged.set(new Uint8Array(chunk), offset);
      offset += chunk.byteLength;
    }
    const frames = total / 2;
    let buffer: AudioBuffer;
    try {
      buffer = ctx.createBuffer(1, frames, segment.sample_rate);
    } catch {
      return;
    }
    const channel = buffer.getChannelData(0);
    const view = new DataView(merged.buffer, merged.byteOffset, merged.byteLength);
    for (let i = 0; i < frames; i++) channel[i] = view.getInt16(i * 2, true) / 32768;

    const source = ctx.createBufferSource();
    source.buffer = buffer;
    if (this.playbackAnalyser) source.connect(this.playbackAnalyser);
    else source.connect(ctx.destination);
    const startAt = Math.max(ctx.currentTime + 0.05, this.nextStartTime);
    try {
      source.start(startAt);
    } catch {
      return;
    }
    this.nextStartTime = startAt + buffer.duration;
    this.playbackSources.add(source);
    this.agentSpeaking = true;
    const sentenceId = segment.sentence_id;
    if (sentenceId !== null) {
      this.sentenceSourceCounts.set(sentenceId, (this.sentenceSourceCounts.get(sentenceId) ?? 0) + 1);
      const delayMs = Math.max(0, Math.round((startAt - ctx.currentTime) * 1000));
      const timer = window.setTimeout(() => {
        this.sourceTimers.delete(source);
        if (segment.generation < this.epoch) return;
        if (!this.playbackSources.has(source)) return;
        if (this.sentenceStarted.has(sentenceId)) return;
        this.sentenceStarted.add(sentenceId);
        this.sendJson({
          type: 'playback_progress',
          generation: segment.generation,
          sentence_id: sentenceId,
          state: 'started'
        });
      }, delayMs);
      this.sourceTimers.set(source, timer);
    }
    source.onended = () => {
      const pendingTimer = this.sourceTimers.get(source);
      if (pendingTimer !== undefined) {
        window.clearTimeout(pendingTimer);
        this.sourceTimers.delete(source);
      }
      if (sentenceId !== null) {
        const remaining = (this.sentenceSourceCounts.get(sentenceId) ?? 0) - 1;
        if (remaining > 0) {
          this.sentenceSourceCounts.set(sentenceId, remaining);
        } else {
          this.sentenceSourceCounts.delete(sentenceId);
          if (this.sentenceStarted.delete(sentenceId)) {
            this.sendJson({
              type: 'playback_progress',
              generation: segment.generation,
              sentence_id: sentenceId,
              state: 'finished'
            });
          }
        }
      }
      this.playbackSources.delete(source);
      try {
        source.disconnect();
      } catch {
        // noop
      }
      if (this.playbackSources.size === 0 && !this.openSegment) {
        this.agentSpeaking = false;
        this.agentLevel = 0;
        this.greetingText = '';
        this.sendJson({ type: 'playback_drained', generation: this.epoch });
      }
    };
  }

  private playbackOnStop(frame: Record<string, unknown>): void {
    this.epoch = Number(frame.generation ?? 0);
    this.stopSources();
    this.openSegment = null;
    this.agentSpeaking = false;
    this.agentLevel = 0;
    this.greetingText = '';
    if (this.playbackCtx) this.nextStartTime = this.playbackCtx.currentTime;
  }
}
