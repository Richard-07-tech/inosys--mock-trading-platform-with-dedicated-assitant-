/**
 * ws-client.js — WebSocket + AudioWorklet mic client
 * Rebuilt from scratch against docs/frontend-contract.md
 */

const CONNECT_TIMEOUT_MS = 10000;

export class VoiceClient {
  constructor(callbacks) {
    this.cb = callbacks;         // { onInterim, onFinal, onLLMStart, onLLMDelta, onLLMEnd, onLLMCancelled, onLLMError, onError, onStatusMessage, onStateChange }
    this.ws = null;
    this.ctx = null;
    this.worklet = null;
    this.stream = null;
    this.state = 'idle';         // idle | connecting | listening | processing | error
    this._connectTimer = null;
    this._stopped = false;
    this.audioPaused = false;
  }

  // ── State ───────────────────────────────────────────────
  _setState(s) {
    this.state = s;
    this.cb.onStateChange?.(s);
  }

  _clearConnectTimer() {
    if (this._connectTimer) {
      clearTimeout(this._connectTimer);
      this._connectTimer = null;
    }
  }

  _cleanupMedia() {
    this._clearConnectTimer();
    try {
      this.worklet?.disconnect();
      if (this.worklet?.port) this.worklet.port.onmessage = null;
    } catch { /* ignore */ }
    this.worklet = null;

    try {
      this.stream?.getTracks().forEach(t => t.stop());
    } catch { /* ignore */ }
    this.stream = null;

    try {
      this.ctx?.close();
    } catch { /* ignore */ }
    this.ctx = null;
  }

  // ── Connect ─────────────────────────────────────────────
  async start({ language = 'en', smartFormat = true, interimResults = true, assistant = true } = {}) {
    if (this.state !== 'idle' && this.state !== 'error') return;
    this._stopped = false;
    this.audioPaused = false;
    this._setState('connecting');

    // 1. Microphone permission & capture
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      this._setState('error');
      this.cb.onError?.('Microphone requires a secure context (HTTPS or localhost)');
      return;
    }
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          sampleRate: 16000,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (e) {
      this._setState('error');
      const name = e?.name || '';
      if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
        this.cb.onError?.('Microphone blocked, allow it in the browser');
      } else if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
        this.cb.onError?.('No microphone found on this device');
      } else {
        this.cb.onError?.('Microphone error: ' + (e?.message || name || 'unknown'));
      }
      return;
    }

    // 2. AudioContext + same-origin AudioWorklet (CSP-safe)
    let source;
    try {
      this.ctx = new AudioContext({ sampleRate: 16000 });
      await this.ctx.audioWorklet.addModule('/static/js/pcm-processor.js');
      source = this.ctx.createMediaStreamSource(this.stream);
      this.worklet = new AudioWorkletNode(this.ctx, 'pcm-processor');
    } catch (e) {
      this._cleanupMedia();
      this._setState('error');
      this.cb.onError?.('Audio setup failed: ' + (e?.message || 'AudioWorklet error'));
      return;
    }

    // 3. WebSocket with connection timeout
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const params = new URLSearchParams({ language, smart_format: smartFormat, interim_results: interimResults, assistant });
    try {
      this.ws = new WebSocket(`${proto}://${location.host}/ws/live?${params}`);
    } catch (e) {
      this._cleanupMedia();
      this._setState('error');
      this.cb.onError?.("Can't reach the server, retrying");
      return;
    }
    this.ws.binaryType = 'arraybuffer';

    this._connectTimer = setTimeout(() => {
      if (this.state === 'connecting' && this.ws?.readyState !== WebSocket.OPEN) {
        try { this.ws.onclose = null; this.ws.close(); } catch { /* ignore */ }
        this.ws = null;
        this._cleanupMedia();
        this._setState('error');
        this.cb.onError?.("Can't reach the server, retrying");
      }
    }, CONNECT_TIMEOUT_MS);

    this.ws.onopen = () => {
      this._clearConnectTimer();
      if (this._stopped) {
        this.stop();
        return;
      }
      this.worklet.port.onmessage = (e) => {
        if (!this.audioPaused && this.ws?.readyState === WebSocket.OPEN) {
          this.ws.send(e.data);
        }
      };
      source.connect(this.worklet);
      this.worklet.connect(this.ctx.destination);
      this._setState('listening');
    };

    this.ws.onmessage = (e) => this._handleMessage(e);

    this.ws.onerror = () => {
      this._clearConnectTimer();
      if (this.state === 'connecting') {
        this._cleanupMedia();
        this._setState('error');
        this.cb.onError?.("Can't reach the server, retrying");
      }
    };

    this.ws.onclose = (e) => {
      this._clearConnectTimer();
      if (this._stopped || this.state === 'idle') return;
      this._cleanupMedia();
      if (e.code === 1008 || e.code === 4401 || e.code === 4403) {
        this._setState('error');
        this.cb.onError?.('Session expired, log in again');
      } else if (e.code !== 1000) {
        this._setState('error');
        this.cb.onError?.("Can't reach the server, retrying");
      } else {
        this._setState('idle');
      }
    };
  }

  // ── Stop ────────────────────────────────────────────────
  stop() {
    this._stopped = true;
    this._cleanupMedia();

    if (this.ws) {
      this.ws.onclose = null;
      this.ws.onerror = null;
      try { this.ws.close(1000); } catch { /* ignore */ }
      this.ws = null;
    }

    this._setState('idle');
  }

  setAudioPaused(paused) {
    this.audioPaused = Boolean(paused);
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
        this.cb.onUtteranceEnd?.();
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
