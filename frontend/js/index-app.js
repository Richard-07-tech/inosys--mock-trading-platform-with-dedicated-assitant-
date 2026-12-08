import { VoiceClient } from '/static/js/ws-client.js';
import { V1VoiceClient } from '/static/js/v1-voice-client.js?v=20261201d';
import { AuthAPI, TicketAPI, setMockMode, isMockMode } from '/static/js/api-client.js?v=20261201b';
import {
  createSpeechQueue,
  speak as speakTTS,
  stop as stopTTS,
} from '/static/js/ttsClient.js';
import { initTerminal } from '/static/js/terminal-ui.js';
import { classifyQuery, TEAM_META } from '/static/js/ticket-classifier.js';
import { initFloatingAssistant } from '/static/js/floating-assistant.js?v=20261202a';
import { ElevenLabsCallClient } from '/static/js/elevenlabs-call-client.js?v=20261208a';
import { VoiceOrb } from '/static/js/voice-orb.js?v=20261208a';
import { VapiCallClient } from '/static/js/vapi-call-client.js?v=20261202d';

// ── Config ───────────────────────────────────────────────────
const urlMock = new URLSearchParams(location.search).get('mock') === '1';
setMockMode(Boolean(window.USE_MOCK_API || urlMock || sessionStorage.getItem('vault_demo') === '1'));

window.enterDemoMode = async function() {
  sessionStorage.setItem('vault_demo', '1');
  setMockMode(true);
  currentUser = await AuthAPI.login('demo_trader', 'demo');
  onAuthSuccess();
};

// ── Globals ──────────────────────────────────────────────────
let currentUser = null;
let authMode    = 'login';
let voiceClient = null;
let v1Voice     = null;
let pendingLangCode = null;
let v1PendingTicket = null;
let v1PendingSources = [];
let v1StreamStarted = false;

function _genSessionId() {
  if (window.crypto?.randomUUID) return window.crypto.randomUUID().replace(/-/g, '');
  return `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
}

let chatSessionId = sessionStorage.getItem('inocys_chat_session_id');
if (!chatSessionId) {
  chatSessionId = _genSessionId();
  sessionStorage.setItem('inocys_chat_session_id', chatSessionId);
}
let terminalCtrl = null;
let turnCount   = 0;
let streamBuffer = '';
let streamMsgEl  = null;
let currentPair  = 'BTC/USDT';
let currentTF    = '1D';
let currentType  = 'candlestick';
let isStreaming  = false;
let activeSpeakButton = null;
let speechSequence = 0;
let speechPlaybackActive = false;
let autoSpeechQueue = null;
let autoSpeechRawBuffer = '';
let autoSpeechCharacters = 0;
let autoSpeechLimitReached = false;
let pendingUserText = '';
let pendingUserBubble = null;
let pendingTerminalContext = null;
let firstTokenTimer = null;
let ignoreLLMUntilTerminal = false;
let soundPromptShown = false;
const MAX_SPOKEN_CHARS = 1200;
const MAX_MANUAL_SPEECH_CHARS = 5000;
const FIRST_TOKEN_TIMEOUT_MS = 10000;
const FILLER_WORDS = new Set(['ah', 'er', 'erm', 'hmm', 'hm', 'uh', 'um', 'uhh', 'umm']);

function readAutoSpeakPreference() {
  try {
    return localStorage.getItem('vault_auto_speak') !== 'false';
  } catch {
    return true;
  }
}

let autoSpeak = readAutoSpeakPreference();

function updateAutoSpeakToggle() {
  const btn = document.getElementById('auto-speak-toggle');
  if (!btn) return;
  btn.classList.toggle('active', autoSpeak);
  btn.setAttribute('aria-pressed', String(autoSpeak));
}
updateAutoSpeakToggle();

function setSpeakButtonState(button, state, message = '') {
  const label = button.querySelector('span');
  const status = button.nextElementSibling;
  const labels = {
    idle: button.dataset.idleLabel || 'Speak',
    loading: 'Stop',
    playing: 'Stop',
    error: 'Try again',
  };
  button.dataset.state = state;
  button.classList.toggle('speaking', state === 'playing');
  button.setAttribute('aria-label', state === 'loading' || state === 'playing'
    ? 'Stop speaking'
    : state === 'error'
      ? 'Try reading this answer aloud again'
      : button.dataset.idleAriaLabel || 'Read answer aloud');
  button.setAttribute('aria-pressed', String(state === 'loading' || state === 'playing'));
  if (label) label.textContent = labels[state];
  if (status) {
    status.dataset.state = state;
    status.textContent = message;
  }
}

window.toggleAutoSpeak = function() {
  autoSpeak = !autoSpeak;
  try {
    localStorage.setItem('vault_auto_speak', String(autoSpeak));
  } catch {
    showToast('This browser could not save the Auto-speak preference.', 'info');
  }
  updateAutoSpeakToggle();
  if (!autoSpeak) {
    stopActiveSpeech();
  } else if (isStreaming) {
    startAutoSpeechQueue();
    autoSpeechRawBuffer = streamBuffer;
    processAutoSpeechBuffer();
  }
};

window.addEventListener('vault:auth-error', (event) => {
  const { status, message } = event.detail || {};
  if (status === 401) {
    voiceClient?.stop();
    stopActiveSpeech();
    currentUser = null;
    document.getElementById('auth-modal').style.display = 'flex';
    document.getElementById('app').style.display = 'none';
    showToast('Session expired. Please sign in again.', 'error');
  } else if (status === 403) {
    showToast(message || 'Access denied (403). Please refresh and try again.', 'error');
  }
});

function stopActiveSpeech() {
  speechSequence += 1;
  if (autoSpeechQueue) {
    autoSpeechQueue.stop();
    autoSpeechQueue = null;
  } else {
    stopTTS();
  }
  if (activeSpeakButton) setSpeakButtonState(activeSpeakButton, 'idle');
  activeSpeakButton = null;
  setSpeechOutputActive(false);
}

window.stopAssistantSpeech = stopActiveSpeech;

function setSpeechOutputActive(active) {
  speechPlaybackActive = active;
  voiceClient?.setAudioPaused(active);
  const stopButton = document.getElementById('stop-speaking-btn');
  if (stopButton) {
    stopButton.hidden = !active;
    stopButton.style.display = active ? 'inline-flex' : 'none';
  }
  if (active) {
    setMicUI('speaking');
  } else if (micActive && voiceClient) {
    setMicUI(voiceClient.state === 'processing' ? 'processing' : 'listening');
  }
}

function clearFirstTokenTimer() {
  if (firstTokenTimer) {
    clearTimeout(firstTokenTimer);
    firstTokenTimer = null;
  }
}

function cleanAssistantText(text) {
  return String(text ?? '')
    .replace(/```[\s\S]*?(?:```|$)/g, ' ')
    .replace(/`[^`]*`/g, ' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/https?:\/\/\S+|www\.\S+/gi, ' ')
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/^\s*(?:[-*+]|\d+[.)])\s+/gm, '')
    .replace(/[*_~]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function isMeaningfulTranscript(text) {
  const words = String(text ?? '').toLowerCase().match(/[a-z0-9]+/g) || [];
  return words.some(word => word.length > 1 && !FILLER_WORDS.has(word));
}

function findSentenceEnd(text, final = false) {
  let inFence = false;
  let inInlineCode = false;
  for (let index = 0; index < text.length; index += 1) {
    if (text.startsWith('```', index)) {
      inFence = !inFence;
      index += 2;
      continue;
    }
    if (!inFence && text[index] === '`') {
      inInlineCode = !inInlineCode;
      continue;
    }
    if (inFence || inInlineCode || !'.!?'.includes(text[index])) continue;
    if (/\s/.test(text[index + 1] || '') || (final && index === text.length - 1)) {
      return index + 1;
    }
  }
  return final && text.trim() ? text.length : -1;
}

function enqueueAutoSpeech(text) {
  if (!autoSpeak || !autoSpeechQueue || autoSpeechLimitReached) return;
  const sentence = cleanAssistantText(text);
  if (!sentence) return;
  const remaining = MAX_SPOKEN_CHARS - autoSpeechCharacters;
  if (remaining <= 0) {
    autoSpeechLimitReached = true;
    return;
  }

  let spoken = sentence;
  if (spoken.length > remaining) {
    spoken = spoken.slice(0, remaining).replace(/\s+\S*$/, '').trim();
    autoSpeechLimitReached = true;
  }
  if (spoken) {
    if (autoSpeechCharacters === 0) setSpeechOutputActive(true);
    autoSpeechQueue.enqueue(spoken);
    autoSpeechCharacters += spoken.length;
  }
}

function processAutoSpeechBuffer(final = false) {
  if (!autoSpeak || !autoSpeechQueue) return;
  while (autoSpeechRawBuffer) {
    const end = findSentenceEnd(autoSpeechRawBuffer, final);
    if (end < 0) break;
    const sentence = autoSpeechRawBuffer.slice(0, end);
    autoSpeechRawBuffer = autoSpeechRawBuffer.slice(end).trimStart();
    enqueueAutoSpeech(sentence);
    if (autoSpeechLimitReached) {
      autoSpeechRawBuffer = '';
      break;
    }
  }
}

function startAutoSpeechQueue() {
  if (!autoSpeak || autoSpeechQueue) return;
  let queue;
  queue = createSpeechQueue({
    onPlaybackStart: () => setSpeechOutputActive(true),
    onPlaybackEnd: () => {
      setSpeechOutputActive(false);
      if (autoSpeechQueue === queue) autoSpeechQueue = null;
    },
    onRateLimit: () => showToast('Speech is busy; using browser voice for this sentence.', 'info', 3000),
    onAutoplayBlocked: () => showSoundPrompt(cleanAssistantText(streamBuffer).slice(0, MAX_SPOKEN_CHARS)),
  });
  autoSpeechQueue = queue;
  queue.done.catch((error) => {
    if (error?.name !== 'AbortError') setSpeechOutputActive(false);
  });
}

function showSoundPrompt(text, button = null) {
  if (soundPromptShown) return;
  soundPromptShown = true;
  const container = document.getElementById('toast-container');
  const toast = document.createElement('div');
  toast.className = 'toast toast-info';
  toast.setAttribute('role', 'status');
  const message = document.createElement('span');
  message.textContent = 'Sound is blocked by your browser.';
  const enable = document.createElement('button');
  enable.className = 'btn btn-ghost btn-sm';
  enable.type = 'button';
  enable.textContent = 'Tap to enable sound';
  enable.addEventListener('click', () => {
    toast.remove();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.onstart = () => {
      if (button) setSpeakButtonState(button, 'playing', 'Browser speech');
      setSpeechOutputActive(true);
    };
    utterance.onend = utterance.onerror = () => {
      activeUtterance = null;
      setSpeechOutputActive(false);
      if (button) setSpeakButtonState(button, 'idle');
    };
    window.speechSynthesis?.resume();
    window.speechSynthesis?.speak(utterance);
  }, { once: true });
  toast.append(message, enable);
  container.appendChild(toast);
}

async function toggleSpeech(button, assistantText, { allowLong = false } = {}) {
  if (
    activeSpeakButton === button
    && ['loading', 'playing'].includes(button.dataset.state)
  ) {
    stopActiveSpeech();
    return;
  }

  stopActiveSpeech();
  const currentSequence = ++speechSequence;
  const maxChars = allowLong ? MAX_MANUAL_SPEECH_CHARS : MAX_SPOKEN_CHARS;
  const speakableText = cleanAssistantText(assistantText).slice(0, maxChars);
  if (!speakableText) return;
  let usedFallback = false;
  activeSpeakButton = button;
  setSpeakButtonState(button, 'loading', 'Preparing audio…');
  setSpeechOutputActive(true);

  try {
    await speakTTS(speakableText, {
      onPlaybackStart: () => {
        if (currentSequence === speechSequence) {
          setSpeechOutputActive(true);
          setSpeakButtonState(
            button,
            'playing',
            usedFallback ? 'Browser speech fallback' : 'Playing',
          );
        }
      },
      onFallback: (error) => {
        usedFallback = true;
        if (currentSequence === speechSequence) {
          setSpeakButtonState(button, 'loading', 'Browser speech fallback');
          if (error?.status === 429) {
            showToast('Speech is busy; using browser voice.', 'info', 3000);
          }
        }
      },
      onRateLimit: () => {},
      onAutoplayBlocked: () => showSoundPrompt(speakableText, button),
      onPlaybackEnd: () => {
        if (currentSequence === speechSequence) setSpeechOutputActive(false);
      },
    });
    if (currentSequence === speechSequence) {
      setSpeechOutputActive(false);
      setSpeakButtonState(button, 'idle');
      activeSpeakButton = null;
    }
  } catch {
    if (currentSequence === speechSequence) {
      setSpeechOutputActive(false);
      setSpeakButtonState(button, 'error', 'Speech unavailable. Try again.');
      activeSpeakButton = null;
    }
  }
}

// ── XSS-safe text render ─────────────────────────────────────
function esc(text) {
  const d = document.createElement('div');
  d.textContent = text;
  return d.innerHTML;
}

// ── Toast ─────────────────────────────────────────────────────
window.showToast = function(msg, type = 'info', duration = 3500) {
  const c = document.getElementById('toast-container');
  const t = document.createElement('div');
  t.className = `toast toast-${type}`;
  t.setAttribute('role', 'alert');
  const dot = document.createElement('div');
  dot.className = 'toast-dot';
  const span = document.createElement('span');
  span.textContent = String(msg ?? '');
  t.append(dot, span);
  c.appendChild(t);
  setTimeout(() => {
    t.classList.add('toast-exit');
    t.addEventListener('animationend', () => t.remove(), { once: true });
  }, duration);
};

// ── Auth ──────────────────────────────────────────────────────
window.switchAuthTab = function(tab) {
  authMode = tab;
  document.querySelectorAll('.auth-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.getElementById('auth-btn-label').textContent = tab === 'login' ? 'Sign In' : 'Create Account';
  document.getElementById('auth-error').style.display = 'none';
};

window.handleAuth = async function(e) {
  e.preventDefault();
  const username = document.getElementById('auth-username').value.trim();
  const password = document.getElementById('auth-password').value;
  const errEl = document.getElementById('auth-error');
  errEl.style.display = 'none';

  try {
    if (authMode === 'login') {
      currentUser = await AuthAPI.login(username, password);
    } else {
      currentUser = await AuthAPI.register(username, password);
    }
    if (currentUser?.role === 'tech') {
      window.location.href = '/team';
      return;
    }
    onAuthSuccess();
  } catch (err) {
    errEl.textContent = err.message || 'Authentication failed';
    errEl.style.display = 'block';
  }
};

function onAuthSuccess() {
  document.getElementById('auth-modal').style.display = 'none';
  document.getElementById('app').style.display = 'flex';
  document.getElementById('user-name').textContent = currentUser.username;
  const initials = currentUser.username.slice(0, 2).toUpperCase();
  document.getElementById('user-avatar').textContent = initials;
  if (currentUser?.role === 'tech') {
    const navTeam = document.getElementById('nav-team');
    if (navTeam) navTeam.style.display = 'flex';
  }

  loadUnreadCount();
  if (!terminalCtrl) {
    terminalCtrl = initTerminal({
      onAskAssistant(prefill) {
        toggleAssistantDock(true);
        const inp = document.getElementById('chat-input');
        if (prefill && inp) {
          inp.value = prefill;
          autoResize(inp);
          inp.focus();
        }
      },
      onShowToast(msg, type) {
        showToast(msg, type);
      },
    });
  }
}

window.handleLogout = async function() {
  voiceClient?.stop();
  vapiCall?.endCall();
  sessionStorage.removeItem('vault_demo');
  await AuthAPI.logout();
  setMockMode(false);
  currentUser = null;
  document.getElementById('auth-modal').style.display = 'flex';
  document.getElementById('app').style.display = 'none';
  clearChat();
};

// ── Unread count ──────────────────────────────────────────────
async function loadUnreadCount() {
  try {
    const data = await TicketAPI.mine();
    const count = data.unread_count ?? 0;
    const badge = document.getElementById('nav-unread');
    if (count > 0) {
      badge.textContent = count > 9 ? '9+' : count;
      badge.style.display = 'inline-flex';
    } else {
      badge.style.display = 'none';
    }
  } catch {}
}

// ── Chat rendering ────────────────────────────────────────────
function clearChat() {
  clearFirstTokenTimer();
  stopActiveSpeech();
  isStreaming = false;
  streamMsgEl = null;
  pendingUserBubble = null;
  pendingUserText = '';
  ignoreLLMUntilTerminal = false;
  const h = document.getElementById('chat-history');
  h.innerHTML = '';
  const w = document.createElement('div');
  w.className = 'chat-welcome';
  w.id = 'chat-welcome';
  w.innerHTML = `
    <div class="chat-welcome-logo" aria-hidden="true">I</div>
    <h2>Inocys Assistant</h2>
    <p>Ask by voice or text about the chart, demo orders, or support.</p>
  `;
  h.appendChild(w);
  turnCount = 0;
  document.getElementById('turn-count').textContent = '';
}

function removeWelcome() {
  document.getElementById('chat-welcome')?.remove();
}

function appendUserMsg(text) {
  if (!isMeaningfulTranscript(text)) return null;
  removeWelcome();
  const h = document.getElementById('chat-history');
  const el = document.createElement('div');
  el.className = 'message user';
  const hdr = document.createElement('div');
  hdr.className = 'message-hdr';
  const lbl = document.createElement('div');
  lbl.className = 'message-label';
  lbl.textContent = 'You';
  const unsendBtn = document.createElement('button');
  unsendBtn.type = 'button';
  unsendBtn.className = 'msg-unsend-btn';
  unsendBtn.textContent = 'Unsend';
  unsendBtn.setAttribute('aria-label', 'Unsend this message');
  unsendBtn.addEventListener('click', () => {
    v1Voice?.stopAudio();
    stopActiveSpeech();
    const next = el.nextElementSibling;
    if (next && next.classList.contains('assistant')) {
      next.remove();
    }
    el.remove();
    if (!h.querySelector('.message')) {
      clearChat();
    }
  });
  hdr.append(lbl, unsendBtn);
  const bubble = document.createElement('div');
  bubble.className = 'message-bubble';
  bubble.textContent = String(text ?? '');
  el.append(hdr, bubble);
  h.appendChild(el);
  scrollChat();
  return el;
}

function appendThinking() {
  removeWelcome();
  const h = document.getElementById('chat-history');
  const el = document.createElement('div');
  el.className = 'message assistant';
  el.id = 'thinking-indicator';
  el.innerHTML = `
    <div class="message-label">Inocys</div>
    <div class="thinking-dots" aria-label="Thinking">
      <span></span><span></span><span></span>
    </div>
  `;
  h.appendChild(el);
  scrollChat();
  return el;
}

function startStreamMsg() {
  document.getElementById('thinking-indicator')?.remove();
  removeWelcome();
  const h = document.getElementById('chat-history');
  const el = document.createElement('div');
  el.className = 'message assistant';
  const bubbleId = 'stream-bubble-' + Date.now();
  el.innerHTML = `
    <div class="message-label">Inocys</div>
    <div class="message-bubble streaming" id="${bubbleId}"></div>
    <div class="message-actions" id="stream-actions-${bubbleId}" style="display:none;"></div>
  `;
  h.appendChild(el);
  streamMsgEl = document.getElementById(bubbleId);
  streamBuffer = '';
  autoSpeechRawBuffer = '';
  autoSpeechCharacters = 0;
  autoSpeechLimitReached = false;
  if (autoSpeak) startAutoSpeechQueue();
  scrollChat();
  return { el, bubbleId };
}

function appendStreamDelta(delta) {
  if (!streamMsgEl || ignoreLLMUntilTerminal) return;
  streamBuffer += delta;
  streamMsgEl.textContent = streamBuffer; // safe; no innerHTML
  if (delta.trim()) clearFirstTokenTimer();
  if (autoSpeak && autoSpeechQueue) {
    autoSpeechRawBuffer += delta;
    processAutoSpeechBuffer();
  }
  scrollChat();
}

function showAssistantError(message) {
  document.getElementById('thinking-indicator')?.remove();
  streamMsgEl?.closest('.message')?.remove();
  streamMsgEl = null;
  isStreaming = false;
  stopActiveSpeech();
  if (!pendingUserBubble || !pendingUserText) return;
  const row = document.createElement('div');
  row.className = 'message assistant';
  const label = document.createElement('div');
  label.className = 'message-label';
  label.textContent = 'Inocys';
  const bubble = document.createElement('div');
  bubble.className = 'message-bubble assistant-error';
  bubble.textContent = message;
  const actions = document.createElement('div');
  actions.className = 'message-actions';
  const retry = document.createElement('button');
  retry.className = 'btn btn-ghost btn-sm';
  retry.type = 'button';
  retry.textContent = 'Retry';
  retry.addEventListener('click', () => {
    const text = pendingUserText;
    pendingUserBubble?.remove();
    row.remove();
    pendingUserBubble = null;
    pendingUserText = '';
    const input = document.getElementById('chat-input');
    input.value = text;
    sendTextMessage();
  });
  actions.appendChild(retry);
  row.append(label, bubble, actions);
  document.getElementById('chat-history').appendChild(row);
  scrollChat();
}

function finalizeStreamMsg(escalated, ticketId, team = '') {
  clearFirstTokenTimer();
  processAutoSpeechBuffer(true);
  autoSpeechQueue?.close();
  if (!streamMsgEl) return;
  streamMsgEl.classList.remove('streaming');
  const actionsId = `stream-actions-${streamMsgEl.id}`;
  const actEl = document.getElementById(actionsId);
  const capturedText = streamBuffer;
  const speakableText = cleanAssistantText(capturedText);
  if (!capturedText.trim() || !pendingUserBubble || !pendingUserText) {
    if (pendingUserBubble && pendingUserText) {
      showAssistantError('Inocys could not complete that reply.');
    } else {
      streamMsgEl.closest('.message')?.remove();
      streamMsgEl = null;
      isStreaming = false;
    }
    return;
  }
  let speakBtn = null;
  if (actEl && speakableText) {
    speakBtn = document.createElement('button');
    speakBtn.className = 'speak-btn';
    speakBtn.dataset.state = 'idle';
    speakBtn.dataset.idleLabel = 'Speak';
    speakBtn.setAttribute('aria-label', 'Read answer aloud');
    speakBtn.setAttribute('aria-pressed', 'false');
    speakBtn.type = 'button';
    speakBtn.innerHTML = `
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/></svg>
      <span>Speak</span>
    `;
    const speakStatus = document.createElement('span');
    speakStatus.className = 'tts-status';
    speakStatus.setAttribute('role', 'status');
    speakStatus.setAttribute('aria-live', 'polite');
    speakBtn.onclick = () => toggleSpeech(speakBtn, speakableText.slice(0, MAX_SPOKEN_CHARS));
    speakBtn.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && activeSpeakButton === speakBtn) stopActiveSpeech();
    });
    actEl.style.display = 'flex';
    actEl.appendChild(speakBtn);
    actEl.appendChild(speakStatus);

    // Copy button
    const copyBtn = document.createElement('button');
    copyBtn.type = 'button';
    copyBtn.className = 'copy-btn';
    copyBtn.setAttribute('aria-label', 'Copy response');
    copyBtn.textContent = 'Copy';
    copyBtn.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(capturedText);
        copyBtn.textContent = 'Copied';
        copyBtn.classList.add('is-copied');
        setTimeout(() => {
          copyBtn.textContent = 'Copy';
          copyBtn.classList.remove('is-copied');
        }, 1800);
      } catch {
        showToast?.('Could not copy to clipboard', 'error');
      }
    });
    actEl.appendChild(copyBtn);

    // Subtle thumbs up / thumbs down feedback controls wired to POST /v1/feedback
    const msgIdx = turnCount;
    const fbGroup = document.createElement('div');
    fbGroup.className = 'fb-group';
    const makeFbBtn = (rating, label, icon) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'fb-btn';
      b.setAttribute('aria-label', label);
      b.setAttribute('aria-pressed', 'false');
      b.textContent = icon;
      b.addEventListener('click', async () => {
        if (b.disabled) return;
        fbGroup.querySelectorAll('.fb-btn').forEach((x) => {
          x.classList.remove('active');
          x.setAttribute('aria-pressed', 'false');
        });
        b.classList.add('active');
        b.setAttribute('aria-pressed', 'true');
        if (isMockMode()) {
          showToast?.('Feedback noted (demo mode)', 'info');
          return;
        }
        try {
          const r = await fetch('/v1/feedback', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() },
            body: JSON.stringify({
              session_id: chatSessionId,
              rating,
              message_index: msgIdx,
            }),
          });
          if (r.ok) showToast?.('Thanks for the feedback', 'success');
        } catch {
          // non-fatal
        }
      });
      return b;
    };
    fbGroup.append(
      makeFbBtn('up', 'Helpful response', '👍'),
      makeFbBtn('down', 'Unhelpful response', '👎'),
    );
    actEl.appendChild(fbGroup);
    if (speakableText.length > MAX_SPOKEN_CHARS) {
      const readRest = document.createElement('button');
      readRest.className = 'speak-btn';
      readRest.dataset.state = 'idle';
      readRest.dataset.idleLabel = 'Read the rest';
      readRest.dataset.idleAriaLabel = 'Read the rest of this answer aloud';
      readRest.type = 'button';
      readRest.innerHTML = '<span>Read the rest</span>';
      readRest.setAttribute('aria-label', 'Read the rest of this answer aloud');
      readRest.setAttribute('aria-pressed', 'false');
      readRest.onclick = () => toggleSpeech(
        readRest,
        speakableText.slice(MAX_SPOKEN_CHARS),
        { allowLong: true },
      );
      actEl.appendChild(readRest);
    }
  }
  if (actEl) {
    if (escalated && ticketId) {
      const resolvedTeam = team || classifyQuery(capturedText).team;
      const card = document.createElement('div');
      card.className = 'ticket-card';
      const hdr = document.createElement('div');
      hdr.className = 'ticket-card-header';
      const tidSpan = document.createElement('span');
      tidSpan.className = 'ticket-id';
      tidSpan.textContent = `Ticket #${ticketId}`;
      const teamSpan = document.createElement('span');
      teamSpan.className = 'ticket-team';
      teamSpan.textContent = `→ ${resolvedTeam}`;
      hdr.append(tidSpan, teamSpan);
      const body = document.createElement('div');
      body.className = 'ticket-card-body';
      body.textContent = `Your query has been forwarded to our ${resolvedTeam} team. You'll be notified when it's answered.`;
      const link = document.createElement('a');
      link.className = 'ticket-card-link';
      link.href = '/queries';
      link.textContent = 'View in My Queries →';
      card.append(hdr, body, link);
      streamMsgEl.closest('.message').appendChild(card);
      loadUnreadCount();
    }
  }

  if (pendingUserBubble && pendingUserText) {
    turnCount++;
    document.getElementById('turn-count').textContent = `${turnCount} turn${turnCount > 1 ? 's' : ''}`;
  }
  floatingCtrl?.markUnread(true);
  streamMsgEl = null;
  isStreaming = false;
  pendingUserBubble = null;
  pendingUserText = '';
  scrollChat();
}

function appendInterim(text) {
  if (!String(text ?? '').trim()) {
    clearInterim();
    return;
  }
  let el = document.getElementById('interim-line');
  if (!el) {
    el = document.createElement('div');
    el.className = 'interim-line';
    el.id = 'interim-line';
    el.setAttribute('aria-live', 'polite');
    document.getElementById('chat-history').appendChild(el);
  }
  el.textContent = text;
  scrollChat();
}

function clearInterim() {
  document.getElementById('interim-line')?.remove();
}

function scrollChat(force = false) {
  const h = document.getElementById('chat-history');
  if (!h) return;
  if (force || !floatingCtrl || floatingCtrl.shouldAutoScroll(h)) {
    h.scrollTop = h.scrollHeight;
  }
}

// ── Mic ───────────────────────────────────────────────────────
let micActive = false;

window.toggleMic = async function() {
  const speechPending = speechPlaybackActive
    || Boolean(autoSpeechQueue)
    || ['loading', 'playing'].includes(activeSpeakButton?.dataset.state);
  if (speechPending) {
    stopActiveSpeech();
    if (micActive) {
      voiceClient?.setAudioPaused(false);
      setMicUI('listening');
      return;
    }
  }
  if (micActive) {
    if (v1Voice && v1Voice.isRecording()) {
      micActive = false;
      setMicUI('processing');
      await v1Voice.stopMicAndSend({ tts: autoSpeak });
      setMicUI('idle');
      return;
    }
    voiceClient?.stop();
    voiceClient = null;
    micActive = false;
    setMicUI('idle');
    return;
  }

  // Prefer v1 Sarvam STT + auto-language detection over /v1/voice/ws when connected
  if (!isMockMode() && v1Voice && v1Voice.isConnected() && navigator.mediaDevices?.getUserMedia) {
    try {
      v1Voice.stopAudio();
      await v1Voice.startMic();
      micActive = true;
      setMicUI('listening');
      return;
    } catch {
      // Fall through to legacy Deepgram VoiceClient if MediaRecorder fails
    }
  }

  micActive = true;
  setMicUI('connecting');

  voiceClient = new VoiceClient({
    onStateChange(state) {
      if (state === 'listening' && !speechPlaybackActive) setMicUI('listening');
      else if (state === 'processing') setMicUI('processing');
      else if (state === 'idle') setMicUI('idle');
    },
    onInterim(text) {
      if (speechPlaybackActive) return;
      if (isMeaningfulTranscript(text)) stopActiveSpeech();
      appendInterim(text);
    },
    onUtteranceEnd() {
      clearInterim();
    },
    onFinal(text) {
      clearInterim();
      if (!isMeaningfulTranscript(text)) return;
      pendingUserText = text.trim();
      pendingUserBubble = appendUserMsg(pendingUserText);
      appendThinking();
    },
    onLLMStart() {
      clearFirstTokenTimer();
      ignoreLLMUntilTerminal = false;
      isStreaming = true;
      startStreamMsg();
      firstTokenTimer = setTimeout(() => {
        if (!isStreaming || streamBuffer.trim()) return;
        firstTokenTimer = null;
        ignoreLLMUntilTerminal = true;
        showAssistantError('Inocys did not respond in time.');
      }, FIRST_TOKEN_TIMEOUT_MS);
    },
    onLLMDelta(delta) {
      appendStreamDelta(delta);
    },
    onLLMEnd(escalated, ticketId, provider, team) {
      clearFirstTokenTimer();
      if (ignoreLLMUntilTerminal) {
        ignoreLLMUntilTerminal = false;
        return;
      }
      finalizeStreamMsg(escalated, ticketId, team);
      if (provider) document.getElementById('provider-info').textContent = `LLM: ${esc(provider)}`;
    },
    onLLMCancelled() {
      clearFirstTokenTimer();
      ignoreLLMUntilTerminal = false;
      stopActiveSpeech();
      streamMsgEl?.closest('.message')?.remove();
      document.getElementById('thinking-indicator')?.remove();
      streamMsgEl = null;
      streamBuffer = '';
      isStreaming = false;
      pendingUserBubble = null;
      pendingUserText = '';
      clearInterim();
    },
    onLLMError() {
      clearFirstTokenTimer();
      if (ignoreLLMUntilTerminal) {
        ignoreLLMUntilTerminal = false;
        return;
      }
      showAssistantError('Inocys could not complete that reply.');
    },
    onError(msg) {
      micActive = false;
      clearInterim();
      setMicUI('error', msg);
      showToast(msg, 'error');
    },
  });

  try {
    await voiceClient.start();
  } catch (err) {
    micActive = false;
    const msg = err?.message || 'Microphone failed to start';
    setMicUI('error', msg);
    showToast(msg, 'error');
  }
};

function setMicUI(state, detailMsg = '') {
  const btn    = document.getElementById('mic-btn');
  const status = document.getElementById('mic-status');
  const text   = document.getElementById('mic-status-text');
  const iconOn  = document.getElementById('mic-icon-on');
  const iconOff = document.getElementById('mic-icon-off');

  btn.classList.remove('listening', 'processing');
  status.classList.remove('active', 'processing', 'speaking');

  switch (state) {
    case 'connecting':
      text.textContent = 'Connecting…';
      iconOn.style.display  = '';
      iconOff.style.display = 'none';
      break;
    case 'listening':
      btn.classList.add('listening');
      status.classList.add('active');
      text.textContent = 'Listening — speak now';
      iconOn.style.display  = '';
      iconOff.style.display = 'none';
      break;
    case 'processing':
      btn.classList.add('processing');
      status.classList.add('processing');
      text.textContent = 'Processing…';
      break;
    case 'speaking':
      status.classList.add('speaking');
      text.textContent = 'Speaking…';
      break;
    case 'error':
      text.textContent = detailMsg || 'Microphone error';
      iconOn.style.display  = '';
      iconOff.style.display = 'none';
      break;
    default: // idle
      text.textContent = 'Microphone idle';
      iconOn.style.display  = '';
      iconOff.style.display = 'none';
  }
}

// ── Text send ─────────────────────────────────────────────────
window.sendTextMessage = async function() {
  stopActiveSpeech();
  const inp = document.getElementById('chat-input');
  const text = inp.value.trim();
  if (!isMeaningfulTranscript(text)) return;
  inp.value = '';
  autoResize(inp);
  floatingCtrl?.clearDraft();
  floatingCtrl?.triggerSendPulse();

  pendingUserText = text;
  pendingUserBubble = appendUserMsg(text);
  if (!pendingUserBubble) return;
  scrollChat(true);
  appendThinking();

  try {
    // Use overlapping /v1/voice/ws stream for general queries when connected (preserves /api/chat for chart context & mock)
    if (!isMockMode() && !pendingTerminalContext && v1Voice && v1Voice.isConnected()) {
      v1PendingTicket = null;
      v1StreamStarted = false;
      const ok = await v1Voice.sendTurn(text, { tts: autoSpeak });
      if (ok) return;
    }

    const { AuthAPI: A, TicketAPI: T } = await import('/static/js/api-client.js');
    // Try real endpoint first, fall back to mock
    let reply, escalated, ticketId, provider, serverTeam;
    if (isMockMode()) {
      await new Promise(r => setTimeout(r, 600));
      reply = `I understand you asked: "${text}". As VAULT's voice assistant, I can help with trading queries, account information, and market insights. For account-specific actions, please contact our support team.`;
      escalated = false; ticketId = null; provider = 'mock'; serverTeam = '';
    } else {
      const chatBody = { text, session_id: chatSessionId };
      if (pendingTerminalContext) {
        chatBody.terminal_context = pendingTerminalContext;
        pendingTerminalContext = null;
      }
      const res = await fetch('/api/chat', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() },
        body: JSON.stringify(chatBody),
      });
      if (res.status === 401 || res.status === 403) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        window.dispatchEvent(new CustomEvent('vault:auth-error', {
          detail: { status: res.status, message: err.detail || res.statusText },
        }));
        document.getElementById('thinking-indicator')?.remove();
        return;
      }
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(err.detail || res.statusText);
      }
      const data = await res.json();
      ({ reply, escalated, ticket_id: ticketId, provider, team: serverTeam } = data);
    }

    document.getElementById('thinking-indicator')?.remove();
    const { el, bubbleId } = startStreamMsg();

    // Render completed /api/chat response immediately (no artificial setTimeout delay)
    appendStreamDelta(reply);

    finalizeStreamMsg(escalated, ticketId, serverTeam || '');
    if (provider) document.getElementById('provider-info').textContent = `LLM: ${esc(provider)}`;
  } catch (err) {
    document.getElementById('thinking-indicator')?.remove();
    showToast('Error: ' + err.message, 'error');
  }
};

function getCsrf() {
  return document.cookie.split('; ').find(r => r.startsWith('csrf_token='))?.split('=')[1] ?? '';
}

window.handleInputKey = function(e) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    sendTextMessage();
  }
};

window.autoResize = function(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 120) + 'px';
};

// ── Floating Assistant Widget Controller ─────────────────────
let floatingCtrl = null;

let activeAssistantLang = 'en-IN';
let vapiCall = null;
let voiceOrb = null;

function ensureVoiceOrb() {
  if (voiceOrb) return voiceOrb;
  const canvas = document.getElementById('fw-voice-orb');
  if (canvas) {
    voiceOrb = new VoiceOrb(canvas, { size: 60 });
  }
  return voiceOrb;
}

function ensureFloatingCtrl() {
  if (floatingCtrl) return floatingCtrl;
  floatingCtrl = initFloatingAssistant({
    onOpen() {
      if (!isMockMode() && currentUser) {
        ensureV1Voice();
      }
    },
    onLanguageSelect(langCode) {
      activeAssistantLang = langCode || 'en-IN';
      if (!isMockMode() && currentUser) {
        ensureV1Voice();
        v1Voice?.confirmLanguage(langCode);
      }
    },
  });
  return floatingCtrl;
}

function appendCallTranscriptMsg(role, text) {
  if (!text || !text.trim()) return null;
  if (role === 'user') {
    return appendUserMsg(text);
  }
  removeWelcome();
  const h = document.getElementById('chat-history');
  const el = document.createElement('div');
  el.className = 'message assistant';
  const lbl = document.createElement('div');
  lbl.className = 'message-label';
  lbl.textContent = 'Inocys · Live Call';
  const bubble = document.createElement('div');
  bubble.className = 'message-bubble';
  bubble.textContent = text;
  el.append(lbl, bubble);
  h.appendChild(el);
  scrollChat();
  floatingCtrl?.markUnread(true);
  return el;
}

function appendCallTicketCard(ticketId, team) {
  removeWelcome();
  const h = document.getElementById('chat-history');
  const wrap = document.createElement('div');
  wrap.className = 'message assistant';
  const card = document.createElement('div');
  card.className = 'ticket-card';
  const hdr = document.createElement('div');
  hdr.className = 'ticket-card-header';
  const tidSpan = document.createElement('span');
  tidSpan.className = 'ticket-id';
  tidSpan.textContent = `Ticket #${ticketId}`;
  const teamSpan = document.createElement('span');
  teamSpan.className = 'ticket-team';
  teamSpan.textContent = `→ ${team || 'Trading Support'}`;
  hdr.append(tidSpan, teamSpan);
  const body = document.createElement('div');
  body.className = 'ticket-card-body';
  body.textContent = `Logged from your live call to ${team || 'Trading Support'}. You'll be notified when it's answered.`;
  const link = document.createElement('a');
  link.className = 'ticket-card-link';
  link.href = '/queries';
  link.textContent = 'View in My Queries →';
  card.append(hdr, body, link);
  wrap.appendChild(card);
  h.appendChild(wrap);
  scrollChat();
  loadUnreadCount();
  showToast?.(`Ticket #${ticketId} created for ${team || 'Trading Support'}`, 'info');
}

function syncCallUI(state, { muted = false } = {}) {
  const active = state !== 'idle';
  const launcher = document.getElementById('assistant-launcher');
  const callPill = document.getElementById('fw-call-pill');
  const liveBar = document.getElementById('fw-live-call-bar');
  const chatModeBtn = document.getElementById('fw-mode-chat');
  const callModeBtn = document.getElementById('fw-mode-call');
  const pillStatus = document.getElementById('fw-pill-status');
  const panelStatus = document.getElementById('fw-panel-call-status');
  const pillMuteBtn = document.getElementById('fw-pill-mute-btn');
  const panelMuteBtn = document.getElementById('fw-panel-mute-btn');
  const micOn = document.getElementById('fw-pill-mic-on');
  const micOff = document.getElementById('fw-pill-mic-off');

  if (launcher) launcher.dataset.callActive = active ? 'true' : 'false';
  if (callPill) {
    callPill.dataset.active = active ? 'true' : 'false';
    callPill.dataset.state = state;
    callPill.setAttribute('aria-hidden', String(!active));
  }
  if (liveBar) liveBar.hidden = !active;

  chatModeBtn?.classList.toggle('is-active', !active);
  chatModeBtn?.setAttribute('aria-selected', String(!active));
  callModeBtn?.classList.toggle('is-active', false);
  callModeBtn?.classList.toggle('is-live-calling', active);
  callModeBtn?.setAttribute('aria-selected', String(active));

  const labelMap = {
    connecting: 'Connecting…',
    listening: muted ? 'Muted' : 'Listening…',
    speaking: 'Inocys speaking',
    idle: 'Live Call',
  };
  const label = labelMap[state] || 'Live Call';
  if (pillStatus) pillStatus.textContent = label;
  if (panelStatus) panelStatus.textContent = label;

  if (pillMuteBtn) pillMuteBtn.setAttribute('aria-pressed', String(muted));
  const pillMuteLabel = document.getElementById('fw-pill-mute-label');
  if (pillMuteLabel) pillMuteLabel.textContent = muted ? 'Unmute' : 'Mute';
  if (panelMuteBtn) {
    panelMuteBtn.setAttribute('aria-pressed', String(muted));
    panelMuteBtn.textContent = muted ? 'Unmute' : 'Mute';
  }
  if (micOn) micOn.style.display = muted ? 'none' : '';
  if (micOff) micOff.style.display = muted ? '' : 'none';
  if (!active) {
    const cap = document.getElementById('fw-pill-caption');
    if (cap) cap.textContent = 'Speak naturally — running in background';
  }
  ensureVoiceOrb()?.setState(state, { muted });
}

function ensureVapiCall() {
  if (vapiCall) return vapiCall;
  // Prefer zero-CDN ElevenLabs Conversational AI Live Voice Agent
  vapiCall = new ElevenLabsCallClient({
    getCsrf,
    getLanguage: () => activeAssistantLang,
    onStateChange(state, meta) {
      syncCallUI(state, meta);
    },
    onVolume(level) {
      ensureVoiceOrb()?.setVolume(level);
    },
    onDuration(formatted) {
      const t1 = document.getElementById('fw-pill-timer');
      const t2 = document.getElementById('fw-panel-call-timer');
      if (t1) t1.textContent = formatted;
      if (t2) t2.textContent = formatted;
    },
    onTranscript({ role, text }) {
      appendCallTranscriptMsg(role, text);
      const cap = document.getElementById('fw-pill-caption');
      if (cap && text) {
        cap.textContent = `${role === 'assistant' ? 'Ina' : 'You'}: ${text}`;
      }
    },
    onTicketCreated({ ticketId, team }) {
      appendCallTicketCard(ticketId, team);
    },
    onError(msg) {
      showToast?.(msg || 'Live call ended.', 'error');
    },
  });
  return vapiCall;
}

async function startPassiveLiveCall() {
  if (isMockMode()) {
    showToast?.('Sign in to start a live voice call.', 'info');
    return;
  }
  v1Voice?.stopAudio();
  stopActiveSpeech();
  const client = ensureVapiCall();
  if (client.isActive()) {
    ensureFloatingCtrl().toggle(false);
    return;
  }
  // Immediately minimize panel so call runs passively in background while user works
  ensureFloatingCtrl().toggle(false, { focus: false });
  showToast?.('Starting passive live voice call…', 'info');
  await client.startCall();
}

window.toggleAssistantDock = function(forceOpen) {
  ensureFloatingCtrl().toggle(forceOpen);
};

function ensureV1Voice() {
  if (v1Voice) {
    v1Voice.connect();
    return;
  }
  v1Voice = new V1VoiceClient({
    sessionId: chatSessionId,
    onTranscript(msg) {
      const txt = (msg.transcript || '').trim();
      if (!isMeaningfulTranscript(txt)) return;
      pendingUserText = txt;
      pendingUserBubble = appendUserMsg(txt);
      appendThinking();
      v1PendingTicket = null;
      v1StreamStarted = false;
    },
    onTicketCreated(msg) {
      v1PendingTicket = { ticketId: msg.ticket_id, team: msg.team };
    },
    onDelta(delta) {
      if (!v1StreamStarted) {
        document.getElementById('thinking-indicator')?.remove();
        startStreamMsg();
        v1StreamStarted = true;
      }
      appendStreamDelta(delta);
    },
    onSources(sources) {
      v1PendingSources = Array.isArray(sources) ? sources : [];
    },
    onError(msg) {
      document.getElementById('thinking-indicator')?.remove();
      showAssistantError(msg);
      v1PendingTicket = null;
      v1PendingSources = [];
      v1StreamStarted = false;
    },
    onDone(info = {}) {
      if (v1StreamStarted) {
        const msgContainer = streamMsgEl?.closest('.message');
        const srcs = v1PendingSources.slice();
        finalizeStreamMsg(
          Boolean(v1PendingTicket?.ticketId),
          v1PendingTicket?.ticketId ?? null,
          v1PendingTicket?.team || '',
        );
        if (msgContainer && srcs.length) {
          const row = document.createElement('div');
          row.className = 'msg-sources';
          const lbl = document.createElement('span');
          lbl.textContent = 'Sources:';
          row.appendChild(lbl);
          for (const s of srcs) {
            const pill = document.createElement('span');
            pill.className = 'msg-source-pill';
            pill.textContent = s;
            row.appendChild(pill);
          }
          msgContainer.appendChild(row);
        }
      } else if (!info.hadError) {
        // Leave thinking indicator intact if sendTextMessage is about to fall back to /api/chat;
        // otherwise clear any stale indicator from voice-only turns.
        if (!pendingUserText) {
          document.getElementById('thinking-indicator')?.remove();
        }
      }
      v1PendingTicket = null;
      v1PendingSources = [];
      v1StreamStarted = false;
    },
    onAudioState(playing) {
      const stopBtn = document.getElementById('stop-speaking-btn');
      if (stopBtn) {
        stopBtn.hidden = !playing;
        stopBtn.style.display = playing ? '' : 'none';
      }
    },
    onLanguagePrompt(msg) {
      pendingLangCode = msg.proposed;
      const bar = document.getElementById('lang-switch-bar');
      const txt = document.getElementById('lang-switch-text');
      if (txt) txt.textContent = `Switch assistant language to ${msg.proposed_name}?`;
      if (bar) bar.hidden = false;
    },
    onLanguageChanged(msg) {
      if (msg.language_code) floatingCtrl?.setLanguage(msg.language_code);
      const bar = document.getElementById('lang-switch-bar');
      if (bar) bar.hidden = true;
      pendingLangCode = null;
    },
    onConnectionChange(online) {
      floatingCtrl?.setConnectionState(online);
    },
  });
  v1Voice.connect();
}

window.askQuickChip = function(question, includeContext) {
  toggleAssistantDock(true);
  const inp = document.getElementById('chat-input');
  if (!inp) return;
  pendingTerminalContext = (includeContext && terminalCtrl) ? terminalCtrl.getContext() : null;
  inp.value = question;
  sendTextMessage();
};

// ── Event bindings (CSP-safe, no inline handlers) ─────────────
document.querySelectorAll('#auth-tabs .auth-tab').forEach(btn => {
  btn.addEventListener('click', () => window.switchAuthTab(btn.dataset.tab));
});
document.getElementById('auth-form')?.addEventListener('submit', window.handleAuth);
document.getElementById('demo-mode-btn')?.addEventListener('click', window.enterDemoMode);
document.getElementById('logout-btn')?.addEventListener('click', window.handleLogout);
ensureFloatingCtrl();

// ── Mode switcher & passive live call controls ────────────────
document.getElementById('fw-mode-chat')?.addEventListener('click', () => {
  // Keep chat panel open; does not drop an active background call
  document.getElementById('fw-mode-chat')?.classList.add('is-active');
  document.getElementById('chat-input')?.focus();
});
document.getElementById('fw-mode-call')?.addEventListener('click', () => {
  startPassiveLiveCall();
});
document.getElementById('fw-call-pill-open')?.addEventListener('click', () => {
  ensureFloatingCtrl().toggle();
});
document.getElementById('fw-pill-chat-btn')?.addEventListener('click', () => {
  ensureFloatingCtrl().toggle(true);
});
document.getElementById('fw-pill-mute-btn')?.addEventListener('click', () => {
  vapiCall?.toggleMute();
});
document.getElementById('fw-panel-mute-btn')?.addEventListener('click', () => {
  vapiCall?.toggleMute();
});
document.getElementById('fw-pill-end-btn')?.addEventListener('click', () => {
  vapiCall?.endCall();
  showToast?.('Live voice call ended', 'info');
});
document.getElementById('fw-panel-end-btn')?.addEventListener('click', () => {
  vapiCall?.endCall();
  showToast?.('Live voice call ended', 'info');
});
document.getElementById('new-chat-btn')?.addEventListener('click', () => {
  v1Voice?.stopAudio();
  chatSessionId = _genSessionId();
  sessionStorage.setItem('inocys_chat_session_id', chatSessionId);
  v1Voice?.resetSession(chatSessionId);
  clearChat();
  turnCount = 0;
  const tc = document.getElementById('turn-count');
  if (tc) tc.textContent = '0 turns';
  showToast?.('New isolated chat session started', 'info');
});
document.querySelectorAll('.quick-chip').forEach(btn => {
  btn.addEventListener('click', () => {
    window.askQuickChip(btn.dataset.question || btn.textContent, btn.dataset.ctx === 'true');
  });
});
const chatInputEl = document.getElementById('chat-input');
chatInputEl?.addEventListener('keydown', window.handleInputKey);
chatInputEl?.addEventListener('input', () => window.autoResize(chatInputEl));
document.getElementById('send-btn')?.addEventListener('click', window.sendTextMessage);
document.getElementById('stop-speaking-btn')?.addEventListener('click', () => {
  v1Voice?.stopAudio();
  window.stopAssistantSpeech();
});
document.getElementById('lang-switch-confirm')?.addEventListener('click', () => {
  if (pendingLangCode) v1Voice?.confirmLanguage(pendingLangCode);
  const bar = document.getElementById('lang-switch-bar');
  if (bar) bar.hidden = true;
});
document.getElementById('lang-switch-dismiss')?.addEventListener('click', () => {
  pendingLangCode = null;
  const bar = document.getElementById('lang-switch-bar');
  if (bar) bar.hidden = true;
});
document.getElementById('auto-speak-toggle')?.addEventListener('click', window.toggleAutoSpeak);
document.getElementById('mic-btn')?.addEventListener('click', window.toggleMic);
document.getElementById('disclaimer-close-btn')?.addEventListener('click', () => {
  document.getElementById('disclaimer-banner')?.classList.add('dismissed');
});

// ── Boot ──────────────────────────────────────────────────────
(async () => {
  try {
    currentUser = await AuthAPI.me();
    if (currentUser) {
      // Tech users belong in the Team Console — redirect immediately
      if (currentUser.role === 'tech') {
        window.location.href = '/team';
        return;
      }
      onAuthSuccess();
    } else {
      document.getElementById('auth-modal').style.display = 'flex';
    }
  } catch {
    document.getElementById('auth-modal').style.display = 'flex';
  }
})();
