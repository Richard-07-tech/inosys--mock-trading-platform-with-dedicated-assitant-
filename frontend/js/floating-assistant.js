/**
 * floating-assistant.js — Floating Chat Widget UI controller
 *
 * Manages open/close/minimize/expand transitions, Esc-to-close + focus return,
 * drag-to-snap (bottom-left / bottom-right), smart auto-scroll, unread/status dot,
 * and sessionStorage persistence (open state, side, draft text).
 */

const STORAGE_KEYS = {
  open: 'inocys_fw_open',
  side: 'inocys_fw_side',
  expanded: 'inocys_fw_expanded',
  draft: 'inocys_fw_draft',
};

function safeGet(key, fallback = null) {
  try {
    const val = sessionStorage.getItem(key);
    return val === null ? fallback : val;
  } catch {
    return fallback;
  }
}

function safeSet(key, value) {
  try {
    if (value === null || value === undefined || value === '') {
      sessionStorage.removeItem(key);
    } else {
      sessionStorage.setItem(key, String(value));
    }
  } catch {
    // Storage unavailable (private browsing / quota) — fail silently
  }
}

export function initFloatingAssistant({ onOpen, onClose, onLanguageSelect } = {}) {
  const panel = document.getElementById('assistant-dock');
  const launcher = document.getElementById('assistant-launcher');
  const minimizeBtn = document.getElementById('fw-minimize-btn');
  const expandBtn = document.getElementById('fw-expand-btn');
  const closeBtn = document.getElementById('close-assistant-btn');
  const input = document.getElementById('chat-input');
  const inputWrapper = input?.closest('.input-wrapper');
  const sendBtn = document.getElementById('send-btn');
  const headerDrag = panel?.querySelector('.assistant-dock-hdr');
  const sheetHandle = panel?.querySelector('.fw-sheet-handle');
  const connStatus = document.getElementById('fw-conn-status');
  const connLabel = document.getElementById('fw-conn-label');
  const langWrap = document.getElementById('fw-lang-wrap');
  const langBtn = document.getElementById('fw-lang-btn');
  const langCodeEl = document.getElementById('fw-lang-code');
  const langMenu = document.getElementById('fw-lang-menu');

  if (!panel || !launcher) {
    return {
      isOpen: () => false,
      toggle: () => {},
      setConnectionState: () => {},
      setLanguage: () => {},
      triggerSendPulse: () => {},
      markUnread: () => {},
      clearDraft: () => {},
      shouldAutoScroll: () => true,
    };
  }

  let isOpen = false;
  let isLangOpen = false;
  let isExpanded = safeGet(STORAGE_KEYS.expanded) === '1';
  let side = safeGet(STORAGE_KEYS.side) === 'left' ? 'left' : 'right';

  function setLangMenuOpen(next) {
    if (!langMenu || !langBtn) return;
    isLangOpen = Boolean(next);
    langMenu.dataset.open = isLangOpen ? 'true' : 'false';
    langMenu.setAttribute('aria-hidden', String(!isLangOpen));
    langBtn.setAttribute('aria-expanded', String(isLangOpen));
  }

  function applyLanguageUI(langCode) {
    if (!langMenu) return;
    const items = langMenu.querySelectorAll('.fw-lang-item');
    items.forEach((item) => {
      const match = item.dataset.lang === langCode;
      item.classList.toggle('is-selected', match);
      item.setAttribute('aria-checked', String(match));
      if (match && langCodeEl) {
        langCodeEl.textContent = item.dataset.short || 'EN';
      }
    });
  }

  langBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    setLangMenuOpen(!isLangOpen);
  });

  langMenu?.querySelectorAll('.fw-lang-item').forEach((item) => {
    item.addEventListener('click', (e) => {
      e.stopPropagation();
      const code = item.dataset.lang;
      if (code) {
        applyLanguageUI(code);
        onLanguageSelect?.(code);
      }
      setLangMenuOpen(false);
      langBtn?.focus();
    });
  });

  document.addEventListener('click', (e) => {
    if (isLangOpen && langWrap && !langWrap.contains(e.target)) {
      setLangMenuOpen(false);
    }
  });

  function applySide(nextSide) {
    side = nextSide === 'left' ? 'left' : 'right';
    panel.dataset.side = side;
    launcher.dataset.side = side;
    const callPill = document.getElementById('fw-call-pill');
    if (callPill) callPill.dataset.side = side;
    safeSet(STORAGE_KEYS.side, side);
  }

  function applyExpanded(nextExpanded) {
    isExpanded = Boolean(nextExpanded);
    panel.dataset.expanded = isExpanded ? 'true' : 'false';
    if (expandBtn) {
      expandBtn.setAttribute('aria-pressed', String(isExpanded));
      expandBtn.setAttribute('aria-label', isExpanded ? 'Restore panel size' : 'Expand panel');
      expandBtn.title = isExpanded ? 'Restore size' : 'Expand';
    }
    safeSet(STORAGE_KEYS.expanded, isExpanded ? '1' : '');
  }

  function setOpen(nextOpen, { focus = true, persist = true } = {}) {
    const target = Boolean(nextOpen);
    isOpen = target;

    panel.dataset.open = target ? 'true' : 'false';
    panel.classList.toggle('collapsed', !target);
    panel.setAttribute('aria-hidden', String(!target));
    if ('inert' in panel) {
      panel.inert = !target;
    }

    launcher.setAttribute('aria-expanded', String(target));

    if (target) {
      launcher.dataset.unread = 'false';
      if (persist) safeSet(STORAGE_KEYS.open, '1');
      onOpen?.();
      if (focus && input) {
        requestAnimationFrame(() => input.focus({ preventScroll: true }));
      }
    } else {
      setLangMenuOpen(false);
      if (persist) safeSet(STORAGE_KEYS.open, '0');
      onClose?.();
    }
  }

  function toggle(forceOpen, opts = {}) {
    const next = typeof forceOpen === 'boolean' ? forceOpen : !isOpen;
    setOpen(next, opts);
  }

  // Restore saved side, expanded state, and draft input
  applySide(side);
  applyExpanded(isExpanded);

  if (input) {
    const savedDraft = safeGet(STORAGE_KEYS.draft, '');
    if (savedDraft) {
      input.value = savedDraft;
    }
    const syncHasText = () => {
      inputWrapper?.classList.toggle('has-text', input.value.trim().length > 0);
    };
    syncHasText();
    input.addEventListener('input', () => {
      safeSet(STORAGE_KEYS.draft, input.value);
      syncHasText();
    });
  }

  // Sync disclaimer banner dismissed state -> adjusts --fw-bottom-offset cleanly
  const disclaimerBanner = document.getElementById('disclaimer-banner');
  const disclaimerClose = document.getElementById('disclaimer-close-btn');
  if (disclaimerBanner?.classList.contains('dismissed')) {
    document.body.classList.add('disclaimer-dismissed');
  }
  disclaimerClose?.addEventListener('click', () => {
    document.body.classList.add('disclaimer-dismissed');
  });

  // Launcher, Minimize, Expand, Close clicks
  launcher.addEventListener('click', () => toggle());
  minimizeBtn?.addEventListener('click', () => {
    setOpen(false, { focus: false });
    launcher.focus();
  });
  expandBtn?.addEventListener('click', () => applyExpanded(!isExpanded));
  closeBtn?.addEventListener('click', () => {
    setOpen(false, { focus: false });
    launcher.focus();
  });

  // Escape key closes language menu first, otherwise closes widget and returns focus to launcher
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (isLangOpen) {
        e.preventDefault();
        setLangMenuOpen(false);
        langBtn?.focus();
        return;
      }
      if (isOpen) {
        const openModal = document.querySelector('.sim-modal-backdrop.open, #auth-modal[style*="flex"]');
        if (openModal) return;
        e.preventDefault();
        setOpen(false, { focus: false });
        launcher.focus();
      }
    }
  });

  // Desktop drag-to-snap (bottom-left or bottom-right) from panel header
  if (headerDrag) {
    let dragging = false;
    let startX = 0;
    let deltaX = 0;

    headerDrag.addEventListener('pointerdown', (e) => {
      if (window.innerWidth <= 640) return;
      if (e.target.closest('button, select, input, a')) return;
      dragging = true;
      startX = e.clientX;
      deltaX = 0;
      panel.classList.add('is-dragging');
      headerDrag.setPointerCapture?.(e.pointerId);
    });

    headerDrag.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      deltaX = e.clientX - startX;
      panel.style.transform = `translate3d(${deltaX}px, 0, 0)`;
    });

    const finishDrag = (e) => {
      if (!dragging) return;
      dragging = false;
      panel.classList.remove('is-dragging');
      panel.style.transform = '';
      try {
        headerDrag.releasePointerCapture?.(e.pointerId);
      } catch {
        // ignore
      }
      const midpoint = window.innerWidth / 2;
      if (Math.abs(deltaX) > 100) {
        applySide(e.clientX < midpoint ? 'left' : 'right');
      }
    };

    headerDrag.addEventListener('pointerup', finishDrag);
    headerDrag.addEventListener('pointercancel', finishDrag);
  }

  // Mobile bottom-sheet handle: tap or swipe down to close
  if (sheetHandle) {
    let sheetStartY = 0;
    let sheetDeltaY = 0;
    let sheetDragging = false;

    sheetHandle.addEventListener('pointerdown', (e) => {
      if (window.innerWidth > 640) return;
      sheetDragging = true;
      sheetStartY = e.clientY;
      sheetDeltaY = 0;
      panel.classList.add('is-dragging');
      sheetHandle.setPointerCapture?.(e.pointerId);
    });

    sheetHandle.addEventListener('pointermove', (e) => {
      if (!sheetDragging) return;
      sheetDeltaY = Math.max(0, e.clientY - sheetStartY);
      panel.style.transform = `translate3d(0, ${sheetDeltaY}px, 0)`;
    });

    const finishSheet = (e) => {
      if (!sheetDragging) return;
      sheetDragging = false;
      panel.classList.remove('is-dragging');
      panel.style.transform = '';
      try {
        sheetHandle.releasePointerCapture?.(e.pointerId);
      } catch {
        // ignore
      }
      if (sheetDeltaY > 72) {
        setOpen(false, { focus: false });
        launcher.focus();
      }
    };

    sheetHandle.addEventListener('pointerup', finishSheet);
    sheetHandle.addEventListener('pointercancel', finishSheet);
    sheetHandle.addEventListener('click', () => {
      if (window.innerWidth <= 640 && sheetDeltaY < 8) {
        setOpen(false, { focus: false });
        launcher.focus();
      }
    });
  }

  // Initialize closed (or restore open state across navigation if previously open)
  const shouldRestoreOpen = safeGet(STORAGE_KEYS.open) === '1';
  setOpen(shouldRestoreOpen, { focus: false, persist: false });

  return {
    isOpen: () => isOpen,
    toggle,
    setConnectionState(online) {
      const state = online ? 'online' : 'offline';
      launcher.dataset.status = state;
      if (connStatus) connStatus.dataset.state = state;
      if (connLabel) connLabel.textContent = online ? 'Online' : 'Reconnecting…';
    },
    setLanguage(langCode) {
      applyLanguageUI(langCode);
    },
    triggerSendPulse() {
      if (!sendBtn) return;
      sendBtn.classList.remove('is-sending');
      void sendBtn.offsetWidth;
      sendBtn.classList.add('is-sending');
      setTimeout(() => sendBtn.classList.remove('is-sending'), 200);
      inputWrapper?.classList.remove('has-text');
    },
    markUnread(hasUnread) {
      if (!isOpen && hasUnread) {
        launcher.dataset.unread = 'true';
      } else if (!hasUnread) {
        launcher.dataset.unread = 'false';
      }
    },
    clearDraft() {
      safeSet(STORAGE_KEYS.draft, '');
    },
    shouldAutoScroll(chatEl) {
      if (!chatEl) return true;
      const distFromBottom = chatEl.scrollHeight - chatEl.scrollTop - chatEl.clientHeight;
      return distFromBottom <= 64;
    },
  };
}
