/**
 * v1-voice-client.js – Overlapping VoiceTurnPipeline client over /v1/voice/ws.
 *
 * Streams live LLM deltas and plays sentence-chunked Sarvam/Deepgram WAV audio
 * sequentially while the LLM is still generating, plus handles 6-language
 * switch confirmations.
 */

export class V1VoiceClient {
  constructor({
    sessionId,
    onDelta,
    onDone,
    onError,
    onSources,
    onTranscript,
    onTicketCreated,
    onLanguagePrompt,
    onLanguageChanged,
    onAudioState,
    onConnectionChange,
  } = {}) {
    this._sessionId = sessionId || '';
    this._onDelta = onDelta;
    this._onDone = onDone;
    this._onError = onError;
    this._onSources = onSources;
    this._onTranscript = onTranscript;
    this._onTicketCreated = onTicketCreated;
    this._onLanguagePrompt = onLanguagePrompt;
    this._onLanguageChanged = onLanguageChanged;
    this._onAudioState = onAudioState;
    this._onConnectionChange = onConnectionChange;

    this._ws = null;
    this._reconnectTimer = null;
    this._pingTimer = null;
    this._turnTimer = null;
    this._turnReceivedDelta = false;
    this._turnHadError = false;
    this._attempt = 0;
    this._audioQueue = [];
    this._playing = false;
    this._activeAudio = null;
    this._turnResolve = null;
    this._closed = false;

    this._mediaStream = null;
    this._recorder = null;
    this._recChunks = [];
    this._recMime = 'audio/webm';
  }

  connect() {
    this._closed = false;
    if (this._ws && (this._ws.readyState === WebSocket.OPEN || this._ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const qs = this._sessionId ? `?session_id=${encodeURIComponent(this._sessionId)}` : '';
    const ws = new WebSocket(`${proto}//${window.location.host}/v1/voice/ws${qs}`);
    this._ws = ws;

    ws.onopen = () => {
      this._attempt = 0;
      this._onConnectionChange?.(true);
      if (this._pingTimer) clearInterval(this._pingTimer);
      this._pingTimer = setInterval(() => {
        if (this.isConnected()) {
          try {
            this._ws.send(JSON.stringify({ action: 'ping' }));
          } catch {
            // ignore
          }
        }
      }, 20000);
    };

    const finishTurn = (ok) => {
      if (this._turnTimer) {
        clearTimeout(this._turnTimer);
        this._turnTimer = null;
      }
      if (this._turnResolve) {
        const res = this._turnResolve;
        this._turnResolve = null;
        res(ok);
      }
    };

    ws.onmessage = (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (!msg || !msg.type || msg.type === 'pong') return;

      if (msg.type === 'llm_delta' && msg.delta) {
        this._turnReceivedDelta = true;
        this._onDelta?.(msg.delta);
      } else if (msg.type === 'transcript') {
        this._onTranscript?.(msg);
      } else if (msg.type === 'ticket_created') {
        this._onTicketCreated?.(msg);
      } else if (msg.type === 'tts_audio' && msg.audio_b64) {
        this._enqueueAudio(msg.audio_b64, msg.mime_type || 'audio/wav');
      } else if (msg.type === 'language_switch_prompt') {
        this._onLanguagePrompt?.(msg);
      } else if (msg.type === 'language_changed') {
        this._onLanguageChanged?.(msg);
      } else if (msg.type === 'sources' && Array.isArray(msg.sources)) {
        this._onSources?.(msg.sources);
      } else if (msg.type === 'error') {
        this._turnHadError = true;
        this._onError?.(msg.message || 'Voice request failed.');
        finishTurn(true);
      } else if (msg.type === 'cancelled') {
        finishTurn(false);
      } else if (msg.type === 'done') {
        const hadContent = this._turnReceivedDelta;
        const hadError = this._turnHadError;
        this._onDone?.({ hadContent, hadError });
        finishTurn(hadContent || hadError);
      }
    };

    ws.onclose = () => {
      this._onConnectionChange?.(false);
      if (this._pingTimer) {
        clearInterval(this._pingTimer);
        this._pingTimer = null;
      }
      if (this._ws === ws) this._ws = null;
      finishTurn(false);
      if (this._closed) return;
      const delay = Math.min(12000, 1000 * (2 ** Math.min(this._attempt, 3)));
      this._attempt += 1;
      this._reconnectTimer = setTimeout(() => this.connect(), delay);
    };
  }

  isConnected() {
    return Boolean(this._ws && this._ws.readyState === WebSocket.OPEN);
  }

  sendTurn(text, { tts = true } = {}) {
    if (!this.isConnected()) return Promise.resolve(false);
    this.stopAudio();
    this._turnReceivedDelta = false;
    this._turnHadError = false;
    if (this._turnTimer) clearTimeout(this._turnTimer);
    return new Promise((resolve) => {
      this._turnResolve = resolve;
      this._turnTimer = setTimeout(() => {
        if (this._turnResolve) {
          this.cancelTurn();
          const res = this._turnResolve;
          this._turnResolve = null;
          this._turnTimer = null;
          res(false);
        }
      }, 25000);
      this._ws.send(JSON.stringify({ action: 'turn', text, tts }));
    });
  }

  confirmLanguage(languageCode) {
    if (!this.isConnected()) return;
    this._ws.send(JSON.stringify({ action: 'confirm_language', language_code: languageCode }));
  }

  resetSession(newSessionId) {
    if (this.isConnected()) {
      try {
        this._ws.send(JSON.stringify({ action: 'reset' }));
      } catch {
        // ignore
      }
    }
    this._sessionId = newSessionId || '';
    this.close();
    this.connect();
  }

  isRecording() {
    return Boolean(this._recorder && this._recorder.state === 'recording');
  }

  async startMic() {
    this.stopAudio();
    this._mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const mime = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
      ? 'audio/webm;codecs=opus'
      : (MediaRecorder.isTypeSupported('audio/webm') ? 'audio/webm' : '');
    this._recMime = mime || 'audio/webm';
    this._recChunks = [];
    this._recorder = mime
      ? new MediaRecorder(this._mediaStream, { mimeType: mime })
      : new MediaRecorder(this._mediaStream);
    this._recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) this._recChunks.push(ev.data);
    };
    this._recorder.start(250);
  }

  stopMicAndSend({ tts = true } = {}) {
    if (!this._recorder) return Promise.resolve(false);
    return new Promise((resolve) => {
      const rec = this._recorder;
      rec.onstop = async () => {
        this._recorder = null;
        this._mediaStream?.getTracks().forEach((t) => t.stop());
        this._mediaStream = null;
        const blob = new Blob(this._recChunks, { type: this._recMime });
        this._recChunks = [];
        if (!this.isConnected() || blob.size === 0) {
          resolve(false);
          return;
        }
        const buf = await blob.arrayBuffer();
        this._turnResolve = resolve;
        this._ws.send(buf);
        this._ws.send(JSON.stringify({
          action: 'flush_audio',
          mime_type: this._recMime.split(';')[0],
          language_code: 'unknown',
          tts,
        }));
      };
      rec.stop();
    });
  }

  _enqueueAudio(b64, mime = 'audio/wav') {
    this._audioQueue.push({ b64, mime });
    if (!this._playing) this._playNext();
  }

  _playNext() {
    if (this._audioQueue.length === 0) {
      this._playing = false;
      this._onAudioState?.(false);
      return;
    }
    this._playing = true;
    this._onAudioState?.(true);
    const { b64, mime } = this._audioQueue.shift();
    const audio = new Audio(`data:${mime};base64,${b64}`);
    this._activeAudio = audio;
    audio.onended = () => {
      this._activeAudio = null;
      this._playNext();
    };
    audio.onerror = () => {
      this._activeAudio = null;
      this._playNext();
    };
    audio.play().catch(() => {
      this._activeAudio = null;
      this._playNext();
    });
  }

  cancelTurn() {
    if (this.isConnected()) {
      try {
        this._ws.send(JSON.stringify({ action: 'cancel' }));
      } catch {
        // ignore
      }
    }
  }

  stopAudio() {
    const wasActive = this._playing || Boolean(this._turnResolve);
    this._audioQueue = [];
    if (this._activeAudio) {
      try {
        this._activeAudio.pause();
      } catch {
        // ignore
      }
      this._activeAudio = null;
    }
    this._playing = false;
    this._onAudioState?.(false);
    if (wasActive) this.cancelTurn();
  }

  close() {
    this._closed = true;
    if (this._pingTimer) {
      clearInterval(this._pingTimer);
      this._pingTimer = null;
    }
    if (this._turnTimer) {
      clearTimeout(this._turnTimer);
      this._turnTimer = null;
    }
    this.stopAudio();
    if (this._reconnectTimer) clearTimeout(this._reconnectTimer);
    if (this._ws) this._ws.close();
    this._ws = null;
  }
}
