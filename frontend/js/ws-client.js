/**
 * ws-client.js — WebSocket + AudioWorklet mic client
 * Rebuilt from scratch against docs/frontend-contract.md
 */

const PCM_PROCESSOR_SRC = `
class PCMProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const ch = inputs[0]?.[0];
    if (ch) {
      const i16 = new Int16Array(ch.length);
      for (let i = 0; i < ch.length; i++) {
        const s = Math.max(-1, Math.min(1, ch[i]));
        i16[i] = s < 0 ? s * 32768 : s * 32767;
      }
      this.port.postMessage(i16.buffer, [i16.buffer]);
    }
    return true;
  }
}
registerProcessor('pcm-processor', PCMProcessor);
`;

export class VoiceClient {
  constructor(callbacks) {
    this.cb = callbacks;         // { onInterim, onFinal, onLLMStart, onLLMDelta, onLLMEnd, onLLMCancelled, onLLMError, onError, onStateChange }
    this.ws = null;
    this.ctx = null;
    this.worklet = null;
    this.stream = null;
    this.state = 'idle';         // idle | connecting | listening | processing | error
    this._reconnectTimer = null;
  }

  // ── State ───────────────────────────────────────────────
  _setState(s) {
    this.state = s;
    this.cb.onStateChange?.(s);
  }

  // ── Connect ─────────────────────────────────────────────
  async start({ language = 'en', smartFormat = true, interimResults = true, assistant = true } = {}) {
    if (this.state !== 'idle' && this.state !== 'error') return;
    this._setState('connecting');

    // Microphone
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, sampleRate: 16000 } });
    } catch (e) {
      this._setState('error');
      this.cb.onError?.('Microphone access denied: ' + e.message);
      return;
    }

    // AudioContext + Worklet
    this.ctx = new AudioContext({ sampleRate: 16000 });
    const blob = new Blob([PCM_PROCESSOR_SRC], { type: 'application/javascript' });
    const url  = URL.createObjectURL(blob);
    await this.ctx.audioWorklet.addModule(url);
    URL.revokeObjectURL(url);

    const source = this.ctx.createMediaStreamSource(this.stream);
    this.worklet = new AudioWorkletNode(this.ctx, 'pcm-processor');

    // WebSocket
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const params = new URLSearchParams({ language, smart_format: smartFormat, interim_results: interimResults, assistant });
    this.ws = new WebSocket(`${proto}://${location.host}/ws/live?${params}`);
    this.ws.binaryType = 'arraybuffer';

    this.ws.onopen = () => {
      this.worklet.port.onmessage = (e) => {
        if (this.ws?.readyState === WebSocket.OPEN) {
          this.ws.send(e.data);
        }
      };
      source.connect(this.worklet);
      this.worklet.connect(this.ctx.destination);
      this._setState('listening');
    };

    this.ws.onmessage = (e) => this._handleMessage(e);

    this.ws.onerror = () => {
      this._setState('error');
      this.cb.onError?.('WebSocket connection error');
    };

    this.ws.onclose = (e) => {
      if (this.state !== 'idle') {
        this._setState('idle');
        this.cb.onError?.(`Connection closed (${e.code})`);
      }
    };
  }

  // ── Stop ────────────────────────────────────────────────
  stop() {
    this.worklet?.disconnect();
    this.worklet?.port.onmessage && (this.worklet.port.onmessage = null);
    this.worklet = null;

    this.stream?.getTracks().forEach(t => t.stop());
    this.stream = null;

    this.ctx?.close();
    this.ctx = null;

    if (this.ws) {
      this.ws.onclose = null;
      this.ws.close();
      this.ws = null;
    }

    this._setState('idle');
  }

  // ── Handle server messages ───────────────────────────────
  _handleMessage(e) {
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }

    switch (msg.type) {
      case 'interim':
        this._setState('listening');
        this.cb.onInterim?.(msg.transcript, msg.confidence);
        break;
      case 'final':
        this.cb.onFinal?.(msg.transcript, msg.confidence, msg.words ?? []);
        break;
      case 'utterance_end':
        break;
      case 'llm_start':
        this._setState('processing');
        this.cb.onLLMStart?.();
        break;
      case 'llm_delta':
        this.cb.onLLMDelta?.(msg.delta);
        break;
      case 'llm_end':
        this._setState('listening');
        this.cb.onLLMEnd?.(msg.escalated, msg.ticket_id, msg.provider, msg.team ?? '');
        break;
      case 'llm_cancelled':
        this._setState('listening');
        this.cb.onLLMCancelled?.();
        break;
      case 'llm_error':
        this._setState('listening');
        this.cb.onLLMError?.(msg.message);
        break;
      case 'error':
        this.cb.onError?.(msg.message);
        break;
    }
  }

  get isConnected() { return this.ws?.readyState === WebSocket.OPEN; }
}
