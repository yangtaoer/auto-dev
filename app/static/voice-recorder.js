// Mix a continuous, single channel input down to 16 kHz, with no microphone monitoring.
class VoiceRecorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.phase = this.sum = this.count = this.used = 0;
    this.samples = new Int16Array(1600);
    this.port.onmessage = () => {
      this.ended = true;
      this.flush();
      this.port.postMessage(null);
    };
  }
  flush() {
    if (!this.used) return;
    const buffer = this.samples.slice(0, this.used).buffer;
    this.port.postMessage(buffer, [buffer]);
    this.used = 0;
  }
  process(inputs) {
    if (this.ended) return false;
    const input = inputs[0]?.[0];
    if (!input) return true;
    for (const sample of input) {
      this.sum += sample;
      this.count++;
      this.phase += 16000;
      if (this.phase < sampleRate) continue;
      this.phase -= sampleRate;
      this.samples[this.used++] = Math.round(Math.max(-1, Math.min(1, this.sum / this.count)) * 32767);
      this.sum = this.count = 0;
      if (this.used === this.samples.length) this.flush();
    }
    return true;
  }
}
registerProcessor('voice-recorder', VoiceRecorder);
