// The audio context resamples the microphone to 16 kHz. Send one 20 ms PCM frame at a time.
class PreferenceMic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.packet = new Int16Array(320);
    this.offset = 0;
  }
  process(inputs) {
    const channel = inputs[0][0];
    if (!channel) return true;
    for (const value of channel) {
      this.packet[this.offset++] = Math.round(Math.max(-1, Math.min(1, value)) * (value < 0 ? 32768 : 32767));
      if (this.offset === this.packet.length) {
        this.port.postMessage(this.packet.buffer, [this.packet.buffer]);
        this.packet = new Int16Array(320);
        this.offset = 0;
      }
    }
    return true;
  }
}
registerProcessor("preference-mic", PreferenceMic);
