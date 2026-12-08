/**
 * assistant-widget.js — Standalone, embeddable Voice & Chat Assistant Widget.
 *
 * Mount into any web application container:
 *   import { mountAssistantWidget } from '/static/assistant/assistant-widget.js';
 *   const widget = mountAssistantWidget(el, { brandName: 'MyApp', autoSpeak: true });
 */

import { V1VoiceClient } from '../js/v1-voice-client.js?v=20261201d';

function makeSessionId() {
  if (globalThis.crypto?.randomUUID) {
    return globalThis.crypto.randomUUID().replace(/-/g, '');
  }
  return 'sess_' + Math.random().toString(36).slice(2) + Date.now().toString(36);
}

export class AssistantWidget {
  constructor(container, options = {}) {
    if (!container) throw new Error('AssistantWidget requires a container element.');
    this._container = container;
    this._opts = {
      brandName: options.brandName || 'Inocys Assistant',
      placeholder: options.placeholder || 'Ask anything by voice or text…',
      autoSpeak: options.autoSpeak ?? true,
      sessionId: options.sessionId || makeSessionId(),
      onTicketCreated: options.onTicketCreated || null,
      onLanguageChanged: options.onLanguageChanged || null,
    };

    this._activeBubble = null;
    this._activeMsgEl = null;
    this._pendingTicket = null;
    this._pendingSources = [];
    this._buffer = '';

    this._renderShell();
    this._connectVoice();
  }

  _renderShell() {
    this._container.textContent = '';

    const root = document.createElement('div');
    root.className = 'aw-root';

    const hdr = document.createElement('div');
    hdr.className = 'aw-header';

    const brand = document.createElement('div');
    brand.className = 'aw-brand';
    const dot = document.createElement('span');
    dot.className = 'aw-brand-dot';
    const title = document.createElement('span');
    title.textContent = this._opts.brandName;
    brand.append(dot, title);

    const actions = document.createElement('div');
    actions.className = 'aw-header-actions';
    const newBtn = document.createElement('button');
    newBtn.type = 'button';
    newBtn.className = 'aw-btn';
    newBtn.textContent = 'New chat';
    newBtn.addEventListener('click', () => this.resetSession());
    actions.appendChild(newBtn);

    hdr.append(brand, actions);

    const messages = document.createElement('div');
    messages.className = 'aw-messages';
    this._messagesEl = messages;
    this._renderEmptyState();

    const composer = document.createElement('form');
    composer.className = 'aw-composer';

    const micBtn = document.createElement('button');
    micBtn.type = 'button';
    micBtn.className = 'aw-btn aw-btn-mic';
    micBtn.textContent = 'Mic';
    micBtn.setAttribute('aria-label', 'Toggle microphone');
    micBtn.addEventListener('click', () => this._toggleMic());
    this._micBtn = micBtn;

    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'aw-input';
    input.placeholder = this._opts.placeholder;
    this._inputEl = input;

    const sendBtn = document.createElement('button');
    sendBtn.type = 'submit';
    sendBtn.className = 'aw-btn aw-btn-primary';
    sendBtn.textContent = 'Send';

    composer.addEventListener('submit', (e) => {
      e.preventDefault();
      const text = input.value.trim();
      if (!text) return;
      input.value = '';
      this.sendMessage(text);
    });

    composer.append(micBtn, input, sendBtn);
    root.append(hdr, messages, composer);
    this._container.appendChild(root);
  }

  _renderEmptyState() {
    this._messagesEl.textContent = '';
    const empty = document.createElement('div');
    empty.className = 'aw-empty';
    empty.textContent = `Ask ${this._opts.brandName} a question by voice or text.`;
    this._messagesEl.appendChild(empty);
  }

  _appendMsg(role, text = '') {
    this._messagesEl.querySelector('.aw-empty')?.remove();
    const wrap = document.createElement('div');
    wrap.className = `aw-msg ${role}`;
    const bubble = document.createElement('div');
    bubble.className = 'aw-bubble';
    bubble.textContent = text;
    wrap.appendChild(bubble);
    this._messagesEl.appendChild(wrap);
    this._messagesEl.scrollTop = this._messagesEl.scrollHeight;
    return { wrap, bubble };
  }

  _connectVoice() {
    this._client = new V1VoiceClient({
      sessionId: this._opts.sessionId,
      onTranscript: (msg) => {
        if (msg?.transcript) this._appendMsg('user', msg.transcript);
      },
      onTicketCreated: (msg) => {
        this._pendingTicket = msg;
        this._opts.onTicketCreated?.(msg);
      },
      onSources: (sources) => {
        this._pendingSources = Array.isArray(sources) ? sources : [];
      },
      onLanguageChanged: (msg) => {
        this._opts.onLanguageChanged?.(msg);
      },
      onDelta: (delta) => {
        if (!this._activeBubble) {
          const { wrap, bubble } = this._appendMsg('assistant', '');
          this._activeMsgEl = wrap;
          this._activeBubble = bubble;
          this._buffer = '';
        }
        this._buffer += delta;
        this._activeBubble.textContent = this._buffer;
        this._messagesEl.scrollTop = this._messagesEl.scrollHeight;
      },
      onError: (message) => {
        this._appendMsg('assistant', message || 'Unable to generate a response.');
        this._activeBubble = null;
        this._activeMsgEl = null;
      },
      onDone: () => {
        if (this._activeMsgEl && this._pendingTicket?.ticket_id) {
          const card = document.createElement('div');
          card.className = 'aw-ticket';
          card.textContent = `Ticket #${this._pendingTicket.ticket_id} → ${this._pendingTicket.team || 'Support'}`;
          this._activeMsgEl.appendChild(card);
        }
        if (this._activeMsgEl && this._pendingSources.length) {
          const srcRow = document.createElement('div');
          srcRow.className = 'aw-sources';
          for (const s of this._pendingSources) {
            const pill = document.createElement('span');
            pill.className = 'aw-source-pill';
            pill.textContent = s;
            srcRow.appendChild(pill);
          }
          this._activeMsgEl.appendChild(srcRow);
        }
        this._activeBubble = null;
        this._activeMsgEl = null;
        this._pendingTicket = null;
        this._pendingSources = [];
      },
    });
    this._client.connect();
  }

  async sendMessage(text) {
    this._appendMsg('user', text);
    this._pendingTicket = null;
    this._pendingSources = [];
    this._activeBubble = null;
    this._activeMsgEl = null;
    await this._client.sendTurn(text, { tts: this._opts.autoSpeak });
  }

  async _toggleMic() {
    if (this._client.isRecording()) {
      this._micBtn.classList.remove('is-recording');
      this._micBtn.textContent = 'Mic';
      await this._client.stopMicAndSend({ tts: this._opts.autoSpeak });
      return;
    }
    try {
      await this._client.startMic();
      this._micBtn.classList.add('is-recording');
      this._micBtn.textContent = 'Stop';
    } catch {
      this._appendMsg('assistant', 'Microphone permission is required for voice input.');
    }
  }

  resetSession() {
    this._opts.sessionId = makeSessionId();
    this._client.resetSession(this._opts.sessionId);
    this._renderEmptyState();
  }

  destroy() {
    this._client?.close();
    this._container.textContent = '';
  }
}

export function mountAssistantWidget(container, options = {}) {
  return new AssistantWidget(container, options);
}
