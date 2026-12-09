/**
 * elevenlabs-call-client.js — Zero-CDN ElevenLabs Conversational AI Live Voice Client
 *
 * Uses native browser WebSocket + Web Audio API against a server-signed URL
 * (POST /v1/elevenlabs-agent/signed-url) so API keys stay 100% server-side and
 * strict CSP (script-src 'self') never blocks any external SDK.
 *
 * Mirrors user & agent transcripts through POST /v1/elevenlabs-agent/call-event so every Inocys
 * security rule, PII redaction, output sanitization, and user ticket escalation
 * applies identically during live calls.
 */

function parsePcmSampleRate(fmt) {
  if (typeof fmt === 'string') {
    const m = fmt.match(/pcm_(\d+)/i);
    if (m) return Number(m[1]) || 16000;
  }
  return 16000;
}

function downsampleToInt16(float32, inputRate, targetRate = 16000) {
  if (inputRate === targetRate) {
    const out = new Int16Array(float32.length);
    for (let i = 0; i < float32.length; i++) {
      const s = Math.max(-1, Math.min(1, float32[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out;
  }
  const ratio = inputRate / targetRate;
  const newLen = Math.max(1, Math.round(float32.length / ratio));
  const out = new Int16Array(newLen);
  let offsetResult = 0;
  let offsetBuffer = 0;
  while (offsetResult < out.length) {
    const nextOffsetBuffer = Math.round((offsetResult + 1) * ratio);
    let accum = 0;
    let count = 0;
    for (let i = offsetBuffer; i < nextOffsetBuffer && i < float32.length; i++) {
      accum += float32[i];
      count++;
    }
    const sample = count > 0 ? accum / count : 0;
    const clamped = Math.max(-1, Math.min(1, sample));
    out[offsetResult] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
    offsetResult++;
    offsetBuffer = nextOffsetBuffer;
  }
  return out;
}

function int16ToBase64(int16) {
  const bytes = new Uint8Array(int16.buffer, int16.byteOffset, int16.byteLength);
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

function base64Pcm16ToFloat32(b64) {
  const binary = atob(b64);
  const len = binary.length;
  const bytes = new Uint8Array(len);
  for (let i = 0; i < len; i++) bytes[i] = binary.charCodeAt(i);
  const view = new DataView(bytes.buffer);
  const samples = Math.floor(len / 2);
  const float32 = new Float32Array(samples);
  for (let i = 0; i < samples; i++) {
    float32[i] = view.getInt16(i * 2, true) / 32768;
  }
  return float32;
}

export class ElevenLabsCallClient {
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

    this._ws = null;
    this._mediaStream = null;
    this._captureCtx = null;
    this._captureNode = null;
    this._playbackCtx = null;
    this._activeSources = new Set();
    this._nextPlayTime = 0;
    this._outputSampleRate = 16000;

    this._state = 'idle'; // 'idle' | 'connecting' | 'listening' | 'speaking'
    this._muted = false;
    this._startedAt = 0;
    this._timerId = null;
    this._lastUserText = '';
    this._escalatedInCall = new Set();
    this._lastToolTicketAt = 0;
    this._manualStop = false;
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

  _stopPlayback() {
    for (const src of this._activeSources) {
      try {
        src.stop();
      } catch {
        // ignore
      }
    }
    this._activeSources.clear();
    if (this._playbackCtx) {
      this._nextPlayTime = this._playbackCtx.currentTime;
    }
    if (this._state === 'speaking') {
      this._setState('listening');
    }
  }

  _playPcmChunk(b64) {
    if (!b64 || !this._playbackCtx) return;
    try {
      if (this._playbackCtx.state === 'suspended') {
        this._playbackCtx.resume().catch(() => {});
      }
      const float32 = base64Pcm16ToFloat32(b64);
      if (!float32.length) return;
      // Compute normalized RMS volume for live Voice Orb animation
      let sumSq = 0;
      for (let i = 0; i < float32.length; i += 4) {
        sumSq += float32[i] * float32[i];
      }
      const rms = Math.sqrt(sumSq / Math.max(1, float32.length / 4));
      this._onVolume?.(Math.min(1, rms * 3.8));

      const buf = this._playbackCtx.createBuffer(1, float32.length, this._outputSampleRate);
      buf.copyToChannel(float32, 0);

      const src = this._playbackCtx.createBufferSource();
      src.buffer = buf;
      src.connect(this._playbackCtx.destination);

      const now = this._playbackCtx.currentTime;
      const startAt = Math.max(now + 0.015, this._nextPlayTime);
      this._nextPlayTime = startAt + buf.duration;

      this._activeSources.add(src);
      if (this._state !== 'speaking' && this._state !== 'idle') {
        this._setState('speaking');
      }
      src.onended = () => {
        this._activeSources.delete(src);
        if (this._activeSources.size === 0 && this._state === 'speaking') {
          this._onVolume?.(0);
          this._setState('listening');
        }
      };
      src.start(startAt);
    } catch {
      // Non-fatal audio decode glitch
    }
  }

  async _handleClientToolCall(ws, toolCall) {
    const callId = String(toolCall?.tool_call_id || '');
    const name = String(toolCall?.tool_name || '');
    const params = toolCall?.parameters && typeof toolCall.parameters === 'object' ? toolCall.parameters : {};

    const sendToolResult = (result, isError = false) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({
          type: 'client_tool_result',
          tool_call_id: callId,
          result: String(result),
          is_error: Boolean(isError),
        }));
      }
    };

    if (name !== 'create_ticket') {
      sendToolResult(`Unsupported tool '${name}'.`, true);
      return;
    }

    const queryText = String(params.query_text || params.question || this._lastUserText || '').trim();
    const reason = String(params.reason || 'Transferred from live voice call').trim();
    const team = String(params.team || '').trim();

    if (!queryText) {
      sendToolResult('Could not create ticket: missing query summary.', true);
      return;
    }

    try {
      const res = await fetch('/v1/elevenlabs-agent/create-ticket', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': this._getCsrf(),
        },
        body: JSON.stringify({ query_text: queryText, reason, team }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: 'Ticket creation failed.' }));
        sendToolResult(err.detail || 'Ticket creation failed.', true);
        return;
      }
      const data = await res.json();
      this._lastToolTicketAt = Date.now();
      if (data.ticket_id && !this._escalatedInCall.has(data.ticket_id)) {
        this._escalatedInCall.add(data.ticket_id);
        this._onTicketCreated?.({
          ticketId: data.ticket_id,
          team: data.team || 'Trading Support',
          reason: data.reason || reason,
        });
      }
      sendToolResult(
        data.tool_result || `Support ticket #${data.ticket_id} created for ${data.team}.`,
        false,
      );
    } catch {
      sendToolResult('Network error while creating support ticket.', true);
    }
  }

  async _bridgeTranscript(role, text) {
    const clean = String(text || '').trim();
    if (!clean) return;
    if (role === 'user') this._lastUserText = clean;

    // If the create_ticket client tool JUST created a ticket within the last 12s,
    // still display the transcript cleanly without creating a duplicate fallback ticket.
    const recentlyCreatedByTool = (Date.now() - this._lastToolTicketAt) < 12000;
    if (recentlyCreatedByTool) {
      this._onTranscript?.({ role, text: clean });
      return;
    }

    try {
      const res = await fetch('/v1/elevenlabs-agent/call-event', {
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

  _cleanup() {
    this._stopTimer();
    this._stopPlayback();

    if (this._captureNode) {
      try {
        this._captureNode.disconnect();
      } catch {
        // ignore
      }
      this._captureNode.onaudioprocess = null;
      this._captureNode = null;
    }
    if (this._captureCtx) {
      try {
        this._captureCtx.close();
      } catch {
        // ignore
      }
      this._captureCtx = null;
    }
    if (this._playbackCtx) {
      try {
        this._playbackCtx.close();
      } catch {
        // ignore
      }
      this._playbackCtx = null;
    }
    if (this._mediaStream) {
      this._mediaStream.getTracks().forEach((t) => t.stop());
      this._mediaStream = null;
    }
    if (this._ws) {
      try {
        if (this._ws.readyState === WebSocket.OPEN || this._ws.readyState === WebSocket.CONNECTING) {
          this._ws.close();
        }
      } catch {
        // ignore
      }
      this._ws = null;
    }
    this._muted = false;
    this._onVolume?.(0);
    this._setState('idle');
  }

  async startCall() {
    if (this.isActive()) return true;
    this._manualStop = false;
    this._setState('connecting');
    this._muted = false;
    this._lastUserText = '';
    this._escalatedInCall.clear();

    try {
      if (!navigator.mediaDevices?.getUserMedia) {
        throw new Error('Microphone access is not supported in this browser.');
      }

      const [signedRes, stream] = await Promise.all([
        fetch('/v1/elevenlabs-agent/signed-url', {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': this._getCsrf(),
          },
        }),
        navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
          },
        }),
      ]);

      if (!signedRes.ok) {
        stream.getTracks().forEach((t) => t.stop());
        const err = await signedRes.json().catch(() => ({ detail: 'Could not authorize live voice agent.' }));
        throw new Error(err.detail || 'Could not authorize live voice agent.');
      }

      const { signed_url: signedUrl } = await signedRes.json();
      if (!signedUrl) {
        stream.getTracks().forEach((t) => t.stop());
        throw new Error('Voice agent signed URL was empty.');
      }

      this._mediaStream = stream;
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      this._captureCtx = new AudioCtx();
      this._playbackCtx = new AudioCtx();
      await Promise.all([
        this._captureCtx.resume().catch(() => {}),
        this._playbackCtx.resume().catch(() => {}),
      ]);

      const ws = new WebSocket(signedUrl);
      this._ws = ws;

      ws.onopen = () => {
        if (this._ws !== ws) return;
        this._startTimer();
        this._setState('listening');

        // Start 16kHz PCM16 mic streaming
        const source = this._captureCtx.createMediaStreamSource(stream);
        const proc = this._captureCtx.createScriptProcessor(4096, 1, 1);
        this._captureNode = proc;
        const inputRate = this._captureCtx.sampleRate || 48000;

        proc.onaudioprocess = (ev) => {
          if (!this._ws || this._ws.readyState !== WebSocket.OPEN || this._muted) return;
          const float32 = ev.inputBuffer.getChannelData(0);
          if (this._state === 'listening') {
            let sumSq = 0;
            for (let i = 0; i < float32.length; i += 8) {
              sumSq += float32[i] * float32[i];
            }
            const micRms = Math.sqrt(sumSq / Math.max(1, float32.length / 8));
            this._onVolume?.(Math.min(1, micRms * 4.2));
          }
          const int16 = downsampleToInt16(float32, inputRate, 16000);
          try {
            this._ws.send(JSON.stringify({ user_audio_chunk: int16ToBase64(int16) }));
          } catch {
            // ignore transient socket error
          }
        };

        source.connect(proc);
        proc.connect(this._captureCtx.destination);
      };

      ws.onmessage = (ev) => {
        if (this._ws !== ws) return;
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (!msg || !msg.type) return;

        if (msg.type === 'conversation_initiation_metadata') {
          const meta = msg.conversation_initiation_metadata_event || {};
          this._outputSampleRate = parsePcmSampleRate(meta.agent_output_audio_format);
        } else if (msg.type === 'ping') {
          const eventId = msg.ping_event?.event_id;
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: 'pong', event_id: eventId }));
          }
        } else if (msg.type === 'audio') {
          const b64 = msg.audio_event?.audio_base_64;
          if (b64) this._playPcmChunk(b64);
        } else if (msg.type === 'interruption') {
          this._stopPlayback();
        } else if (msg.type === 'client_tool_call') {
          this._handleClientToolCall(ws, msg.client_tool_call || {});
        } else if (msg.type === 'user_transcript') {
          const text = msg.user_transcription_event?.user_transcript;
          if (text) this._bridgeTranscript('user', text);
        } else if (msg.type === 'agent_response') {
          const text = msg.agent_response_event?.agent_response;
          if (text) this._bridgeTranscript('assistant', text);
        }
      };

      ws.onerror = () => {
        if (this._ws !== ws) return;
        if (!this._manualStop) {
          this._onError?.('Live voice agent connection error.');
        }
        this._cleanup();
      };

      ws.onclose = () => {
        if (this._ws !== ws) return;
        this._cleanup();
      };

      return true;
    } catch (err) {
      this._cleanup();
      this._onError?.(err?.message || 'Unable to start live voice call.');
      return false;
    }
  }

  toggleMute() {
    if (!this.isActive()) return false;
    this._muted = !this._muted;
    this._onStateChange?.(this._state, { muted: this._muted });
    return this._muted;
  }

  endCall() {
    this._manualStop = true;
    this._cleanup();
  }
}
