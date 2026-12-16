// Captures microphone audio and posts ~32 ms mono Float32 chunks.
// Loaded as an AudioWorklet module (see /static/pcm-worklet.js usage in app.js).
// Accumulates render quanta (128 samples each) into 512-sample frames so the
// main thread can batch/resample them to 16 kHz Int16 PCM.
class PcmCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._buf = new Float32Array(512);
    this._len = 0;
  }

  process(inputs) {
    const input = inputs && inputs[0];
    const channel = input && input[0];
    if (channel && channel.length > 0) {
      let offset = 0;
      while (offset < channel.length) {
        const space = this._buf.length - this._len;
        const n = Math.min(space, channel.length - offset);
        this._buf.set(channel.subarray(offset, offset + n), this._len);
        this._len += n;
        offset += n;
        if (this._len === this._buf.length) {
          this.port.postMessage(this._buf.slice());
          this._len = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("pcm-capture", PcmCaptureProcessor);
