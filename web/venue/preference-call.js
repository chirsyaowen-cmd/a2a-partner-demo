const ASR = "conversation.item.input_audio_transcription.";
const MIC = {echoCancellation: true, noiseSuppression: true, channelCount: 1};

export class PreferenceCall {
  constructor(live, handlers) {
    this.live = live;
    this.handlers = handlers;
    this.playing = new Set();
    this.playAt = 0;
    this.ready = false;
    this.closed = false;
    this.finishing = false;
    this.userTurns = [];
    this.userRow = null;
    this.agentRow = null;
  }
  async start() {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error("请在 localhost 或 HTTPS 页面打开，并使用支持麦克风的浏览器。");
    }
    this.context = new AudioContext(this.live ? {sampleRate: 16000} : {});
    // Resume while the button's user gesture is still active.
    const running = this.context.resume();
    running.catch(() => {});
    const stream = await navigator.mediaDevices.getUserMedia({audio: MIC});
    if (this.closed) { stream.getTracks().forEach(track => track.stop()); return; }
    this.stream = stream;
    this.stream.getAudioTracks()[0].onended = () => this.handlers.error("麦克风已断开。");
    await running;
    if (this.closed) return;
    const source = this.context.createMediaStreamSource(stream);
    this.analyser = this.context.createAnalyser();
    this.analyser.fftSize = 256;
    source.connect(this.analyser);
    if (!this.live) {
      if (!window.MediaRecorder) throw new Error("这个浏览器无法试听录音，可以用文字叮嘱。");
      const recorder = this.recorder = new MediaRecorder(stream);
      const chunks = [];
      this.recording = new Promise(resolve => {
        recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
        recorder.onstop = () => resolve(new Blob(chunks, {type: recorder.mimeType}));
      });
      recorder.onerror = () => this.handlers.error("本地录音中断，请检查麦克风。");
      recorder.start();
      this.handlers.ready();
      return;
    }
    await this.context.audioWorklet.addModule("/assets/venue/preference-mic.js");
    if (this.closed) return;
    const mic = new AudioWorkletNode(this.context, "preference-mic");
    source.connect(mic);
    mic.connect(this.context.destination); // The processor's output is silent.
    const url = new URL("/workspace/preference-voice", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = this.ws = new WebSocket(url);
    mic.port.onmessage = ({data}) => {
      if (!this.ready || this.finishing || ws.readyState !== WebSocket.OPEN) return;
      if (ws.bufferedAmount > 64000) { this.handlers.error("网络跟不上语音，请重新连接。"); return; }
      ws.send(data);
    };
    this.connectTimer = setTimeout(() => this.handlers.error("豆包连接超时，请稍后重试。"), 15000);
    ws.onmessage = ({data}) => {
      try { this.receive(JSON.parse(data)); }
      catch { this.handlers.error("暂时无法读取本轮语音，请重新连接。"); }
    };
    ws.onerror = () => this.handlers.error("语音连接失败，请检查网络和工作台登录状态。");
    ws.onclose = () => {
      if (!this.closed && !this.finishing) this.handlers.error("语音连接已断开。");
    };
  }
  receive(event) {
    const type = event.type;
    if (type === "error") { this.handlers.error(event.message); return; }
    if (type === "session.created") {
      clearTimeout(this.connectTimer);
      this.ready = true;
      this.handlers.ready();
    } else if (type === ASR + "started") {
      if (this.playing.size) {
        this.ws.send("response.cancel");
        this.interrupted = true;
        this.silence();
      }
      this.userRow = null;
    } else if (type === ASR + "delta" || type === ASR + "completed") {
      const result = event.results?.[0];
      if (!this.userRow) {
        this.userRow = {text: ""};
        this.userTurns.push(this.userRow);
      }
      // Seeduplex revises the whole partial utterance, including words heard earlier.
      this.userRow.text = event.transcript ?? event.text ?? result?.text ?? event.delta ?? this.userRow.text;
      this.handlers.line(this.userRow, true);
      if (type === ASR + "completed") {
        this.userRow = null;
        this.finishTurn?.();
      }
    } else if (type === "response.output_text.delta" || type === "response.output_text.done") {
      this.agentRow ||= {text: ""};
      this.agentRow.text = event.text || (this.agentRow.text + (event.delta || ""));
      this.handlers.line(this.agentRow, false);
      if (type.endsWith(".done")) this.agentRow = null;
    } else if (type === "response.canceled") {
      this.silence();
      this.agentRow = null;
    } else if (type === "response.output_audio.started") {
      this.interrupted = false;
    } else if (type === "response.output_audio.delta" && !this.finishing && !this.interrupted) {
      this.play(event.delta);
    }
  }
  play(delta) {
    const bytes = Uint8Array.from(atob(delta), c => c.charCodeAt(0));
    const pcm = new DataView(bytes.buffer);
    const buffer = this.context.createBuffer(1, bytes.length / 2, 24000);
    const samples = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) samples[i] = pcm.getInt16(i * 2, true) / 32768;
    const player = this.context.createBufferSource();
    player.buffer = buffer;
    player.connect(this.context.destination);
    this.playAt = Math.max(this.playAt, this.context.currentTime);
    player.start(this.playAt);
    this.playAt += buffer.duration;
    this.playing.add(player);
    player.onended = () => { this.playing.delete(player); player.disconnect(); };
  }
  silence() {
    for (const player of this.playing) player.stop();
    this.playing.clear();
    this.playAt = 0;
  }
  async finish() {
    this.finishing = true;
    this.stream?.getTracks().forEach(track => track.stop());
    this.silence();
    if (this.ready && this.ws.readyState === WebSocket.OPEN) {
      await new Promise(resolve => {
        const timer = setTimeout(resolve, 1600);
        this.finishTurn = () => { clearTimeout(timer); resolve(); };
        this.ws.send("input_audio_buffer.commit");
      });
    }
    this.close();
    return this.recording;
  }
  close() {
    this.closed = true;
    this.ready = false;
    clearTimeout(this.connectTimer);
    this.finishTurn?.();
    if (this.recorder?.state === "recording") this.recorder.stop();
    this.stream?.getTracks().forEach(track => track.stop());
    this.silence();
    this.ws?.close();
    if (this.context && this.context.state !== "closed") this.context.close().catch(() => {});
  }
}
