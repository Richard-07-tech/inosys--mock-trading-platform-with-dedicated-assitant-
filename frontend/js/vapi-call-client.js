/**
 * vapi-call-client.js — Passive Background Live Voice Call controller (Vapi Web SDK)
 *
 * Uses locally vendored @vapi-ai/web (/static/js/vendor/vapi-web.bundle.js) under strict CSP.
 * Mirrors final transcripts through POST /v1/vapi/call-event so every Inocys rule,
 * PII redaction, output sanitization, and user ticket escalation applies to live calls too.
 */

export class VapiCallClient {
  constructor({
    getCsrf,
    getLanguage,
    onStateChange,
    onVolume,
    onDuration,
    onTranscript,
    onTicketCreated,
    onError,
  } = {}) {
    this._getCsrf = getCsrf || (() => '');
    this._getLanguage = getLanguage || (() => 'en-IN');
    this._onStateChange = onStateChange;
    this._onVolume = onVolume;
    this._onDuration = onDuration;
    this._onTranscript = onTranscript;
    this._onTicketCreated = onTicketCreated;
    this._onError = onError;

    this._vapi = null;
    this._state = 'idle'; // 'idle' | 'connecting' | 'listening' | 'speaking'
    this._muted = false;
    this._startedAt = 0;
    this._timerId = null;
    this._lastUserText = '';
    this._escalatedInCall = new Set();
  }

  get state() {
    return this._state;
  }

  isActive() {
    return this._state !== 'idle';
  }

  isMuted() {
    return this._muted;
  }

  _setState(next) {
    this._state = next;
    this._onStateChange?.(next, { muted: this._muted });
  }

  _startTimer() {
    this._stopTimer();
    this._startedAt = Date.now();
    this._onDuration?.('00:00');
    this._timerId = setInterval(() => {
      const secs = Math.max(0, Math.floor((Date.now() - this._startedAt) / 1000));
      const mm = String(Math.floor(secs / 60)).padStart(2, '0');
      const ss = String(secs % 60).padStart(2, '0');
      this._onDuration?.(`${mm}:${ss}`);
    }, 1000);
  }

  _stopTimer() {
    if (this._timerId) {
      clearInterval(this._timerId);
      this._timerId = null;
    }
  }

  async _bridgeTranscript(role, text) {
    const clean = String(text || '').trim();
    if (!clean) return;
    if (role === 'user') this._lastUserText = clean;

    try {
      const res = await fetch('/v1/vapi/call-event', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': this._getCsrf(),
        },
        body: JSON.stringify({
          role,
          text: clean,
          last_user_text: this._lastUserText,
          language_code: this._getLanguage(),
        }),
      });
      if (!res.ok) {
        this._onTranscript?.({ role, text: clean });
        return;
      }
      const data = await res.json();
      this._onTranscript?.({ role, text: data.sanitized_text || clean });
      if (data.escalated && data.ticket_id && !this._escalatedInCall.has(data.ticket_id)) {
        this._escalatedInCall.add(data.ticket_id);
        this._onTicketCreated?.({
          ticketId: data.ticket_id,
          team: data.team || 'Trading Support',
          reason: data.reason || 'Live voice call escalation',
        });
      }
    } catch {
      this._onTranscript?.({ role, text: clean });
    }
  }

  async startCall() {
    if (this.isActive()) return true;
    this._setState('connecting');
    this._muted = false;
    this._lastUserText = '';
    this._escalatedInCall.clear();

    try {
      const sessionRes = await fetch('/v1/vapi/session', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': this._getCsrf(),
        },
        body: JSON.stringify({ language_code: this._getLanguage() }),
      });

      if (!sessionRes.ok) {
        const err = await sessionRes.json().catch(() => ({ detail: 'Could not start live call.' }));
        throw new Error(err.detail || 'Could not start live call.');
      }

      const cfg = await sessionRes.json();
      const mod = await import('/static/js/vendor/vapi-web.bundle.js?v=20261202c');
      const candidates = [mod.Vapi, mod.default?.default, mod.default?.Vapi, mod.default];
      const VapiCtor = candidates.find((c) => typeof c === 'function');
      if (typeof VapiCtor !== 'function') {
        throw new Error('Vapi Web SDK failed to initialize.');
      }

      const vapi = new VapiCtor(cfg.public_key);
      this._vapi = vapi;

      vapi.on('call-start', () => {
        this._startTimer();
        this._setState('listening');
      });

      vapi.on('call-end', () => {
        this._stopTimer();
        this._vapi = null;
        this._muted = false;
        this._onVolume?.(0);
        this._setState('idle');
      });

      vapi.on('speech-start', () => {
        if (this._state !== 'idle') this._setState('speaking');
      });

      vapi.on('speech-end', () => {
        if (this._state !== 'idle') this._setState('listening');
      });

      vapi.on('volume-level', (level) => {
        this._onVolume?.(typeof level === 'number' ? level : 0);
      });

      vapi.on('message', (msg) => {
        if (!msg || typeof msg !== 'object') return;
        if (msg.type === 'transcript' && msg.transcriptType === 'final' && msg.transcript) {
          const role = msg.role === 'assistant' ? 'assistant' : 'user';
          this._bridgeTranscript(role, msg.transcript);
        }
      });

      vapi.on('error', (err) => {
        const rawMsg =
          (typeof err === 'string' ? err : null) ||
          err?.error?.message ||
          err?.errorMsg ||
          err?.message ||
          (err?.error && typeof err.error === 'object' ? JSON.stringify(err.error) : null);
        const detail = rawMsg && rawMsg !== '{}' ? String(rawMsg) : 'Live voice call disconnected.';
        this._stopTimer();
        this._vapi = null;
        this._muted = false;
        this._onVolume?.(0);
        this._setState('idle');
        this._onError?.(detail);
      });

      if (cfg.assistant_id) {
        await vapi.start(cfg.assistant_id, cfg.assistant_overrides || undefined);
      } else {
        await vapi.start(cfg.assistant_config);
      }
      return true;
    } catch (err) {
      this._stopTimer();
      this._vapi = null;
      this._muted = false;
      this._setState('idle');
      this._onError?.(err?.message || 'Unable to start live voice call.');
      return false;
    }
  }

  toggleMute() {
    if (!this._vapi || !this.isActive()) return false;
    this._muted = !this._muted;
    try {
      this._vapi.setMuted(this._muted);
    } catch {
      // ignore
    }
    this._onStateChange?.(this._state, { muted: this._muted });
    return this._muted;
  }

  endCall() {
    this._stopTimer();
    if (this._vapi) {
      try {
        this._vapi.stop();
      } catch {
        // ignore
      }
      this._vapi = null;
    }
    this._muted = false;
    this._onVolume?.(0);
    this._setState('idle');
  }
}
