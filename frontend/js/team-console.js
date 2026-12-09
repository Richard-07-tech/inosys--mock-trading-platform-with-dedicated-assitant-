/**
 * team-console.js — VAULT Team Console logic
 *
 * Design: Emil Kowalski × Taste × Impeccable
 * - All ticket text via textContent / esc() — never innerHTML
 * - CSRF header on all PATCH requests (via apiFetch in api-client)
 * - No sensitive data in console.log
 * - Keyboard: ↑↓ navigate inbox, Cmd/Ctrl+Enter saves answer
 * - Auto-refresh every 30s
 * - Concurrent-edit guard: stash answered_at+updated, compare before PATCH
 * - Unsaved-changes guard on row switch and beforeunload
 */

import { AuthAPI, TicketAPI } from './api-client.js?v=20261201b';
import { createDeleteControl } from './delete-control.js?v=20261201c';

// ── Helpers ───────────────────────────────────────────────────────────────────
/** Safely escape text for textContent assignment (belt-and-suspenders) */
function esc(str) {
  return str == null ? '' : String(str);
}

/** Relative time (e.g. "3h ago") */
function relTime(isoStr) {
  if (!isoStr) return '—';
  const diff = Date.now() - new Date(isoStr).getTime();
  const s = Math.floor(diff / 1000);
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  const d = Math.floor(h / 24);
  return `${d}d ago`;
}

/** Format absolute datetime */
function absTime(isoStr) {
  if (!isoStr) return '—';
  return new Date(isoStr).toLocaleString('en-US', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

/** Age of oldest open ticket in hours:minutes */
function oldestOpenAge(tickets) {
  const opens = tickets.filter(t => t.status === 'open' || t.status === 'in_progress');
  if (!opens.length) return null;
  const oldest = Math.min(...opens.map(t => new Date(t.created_at).getTime()));
  const diff = Date.now() - oldest;
  const h = Math.floor(diff / 3_600_000);
  const m = Math.floor((diff % 3_600_000) / 60_000);
  return h > 0 ? `${h}h ${m}m` : `${m}m`;
}

/** Badge DOM element (safe — textContent only, no innerHTML) */
function statusBadge(status) {
  const map = {
    open: ['badge-open', 'Open'],
    in_progress: ['badge-in_progress', 'In Progress'],
    answered: ['badge-answered', 'Answered'],
  };
  const [cls, label] = map[status] ?? ['badge-open', status ?? 'open'];
  const span = document.createElement('span');
  span.className = `badge ${cls}`;
  span.textContent = esc(label);
  return span;
}

/** Team pill DOM element (safe — textContent only, no innerHTML) */
function teamPill(team) {
  const map = {
    'Technical/Platform': 'tp',
    'Trading Support': 'ts',
    'Business/Sales': 'bs',
    'Compliance/Legal': 'cl',
  };
  const short = map[team] ?? '??';
  const span = document.createElement('span');
  span.className = `team-pill team-pill--${short}`;
  span.textContent = esc(team);
  return span;
}

// ── State ─────────────────────────────────────────────────────────────────────
let allTickets       = [];
let currentTicketId  = null;
let selectedIndex    = -1;    // inbox row index
let filters          = { status: '', team: '', search: '', sort: 'newest' };
let draftAnswer      = '';
let draftDirty       = false;
let openedAnsweredAt = null;  // for concurrent-edit guard
let openedUpdated    = null;
let refreshTimer     = null;

// ── DOM refs (populated after DOMContentLoaded) ───────────────────────────────
let elInboxList, elDetailPanel, elSearch, elFilterStatus, elFilterTeam;
let elSortToggle, elStatsStrip, elDetailContent, elToastContainer;

// ── Queue stats ───────────────────────────────────────────────────────────────
export function computeQueueStats(tickets) {
  const teams = ['Technical/Platform', 'Trading Support', 'Business/Sales', 'Compliance/Legal'];
  const stats = {};
  for (const team of teams) {
    stats[team] = {
      open: tickets.filter(t => t.team === team && t.status === 'open').length,
      in_progress: tickets.filter(t => t.team === team && t.status === 'in_progress').length,
      answered: tickets.filter(t => t.team === team && t.status === 'answered').length,
    };
  }
  stats._oldest = oldestOpenAge(tickets);
  stats._total  = tickets.length;
  stats._open   = tickets.filter(t => t.status === 'open').length;
  stats._inprog = tickets.filter(t => t.status === 'in_progress').length;
  return stats;
}

// ── Toast ─────────────────────────────────────────────────────────────────────
export function showToast(message, variant = 'success') {
  if (!elToastContainer) return;
  const toast = document.createElement('div');
  toast.className = `toast toast-${variant}`;
  // Safe: message is always a programmer-controlled string, not ticket data
  toast.textContent = message;
  elToastContainer.appendChild(toast);
  // Emil: CSS transitions, not keyframes — interruptible; ease-out for enter
  requestAnimationFrame(() => toast.classList.add('toast--visible'));
  setTimeout(() => {
    toast.classList.remove('toast--visible');
    toast.addEventListener('transitionend', () => toast.remove(), { once: true });
  }, 3500);
}

// ── Inbox render ──────────────────────────────────────────────────────────────
function getFilteredTickets() {
  let list = [...allTickets];
  if (filters.status) list = list.filter(t => t.status === filters.status);
  if (filters.team)   list = list.filter(t => t.team   === filters.team);
  if (filters.search) {
    const q = filters.search.toLowerCase();
    list = list.filter(t =>
      t.query_text.toLowerCase().includes(q) ||
      String(t.id).includes(q) ||
      (t.username ?? '').toLowerCase().includes(q)
    );
  }
  list.sort((a, b) => {
    const ta = new Date(a.created_at).getTime();
    const tb = new Date(b.created_at).getTime();
    return filters.sort === 'oldest' ? ta - tb : tb - ta;
  });
  return list;
}

export function renderInbox() {
  if (!elInboxList) return;
  const list = getFilteredTickets();

  if (list.length === 0) {
    elInboxList.innerHTML = '';
    const empty = document.createElement('div');
    empty.className = 'inbox-empty';
    empty.textContent = filters.search || filters.status || filters.team
      ? 'No tickets match the current filters.'
      : 'No tickets in the queue.';
    elInboxList.appendChild(empty);
    return;
  }

  elInboxList.innerHTML = '';
  list.forEach((ticket, i) => {
    const row = document.createElement('div');
    row.className = 'inbox-row' + (ticket.id === currentTicketId ? ' inbox-row--active' : '');
    row.dataset.id = ticket.id;
    row.setAttribute('role', 'button');
    row.setAttribute('tabindex', '0');
    row.setAttribute('aria-selected', ticket.id === currentTicketId ? 'true' : 'false');

    // Emil: stagger entry — 30ms apart, 8px translateY, ease-out
    row.style.animationDelay = `${Math.min(i * 30, 300)}ms`;
    row.classList.add('inbox-row--enter');

    // ── Row content built with textContent/esc — never innerHTML for user data
    const header = document.createElement('div');
    header.className = 'inbox-row-header';

    const idSpan = document.createElement('span');
    idSpan.className = 'inbox-row-id font-tabular';
    idSpan.textContent = `#${ticket.id}`;

    const ageSpan = document.createElement('span');
    ageSpan.className = 'inbox-row-age';
    ageSpan.textContent = relTime(ticket.created_at);

    header.appendChild(idSpan);

    // Status + team badges (safe DOM nodes via textContent)
    const badgesDiv = document.createElement('div');
    badgesDiv.className = 'inbox-row-badges';
    badgesDiv.append(statusBadge(ticket.status), teamPill(ticket.team));
    header.appendChild(badgesDiv);
    header.appendChild(ageSpan);

    const body = document.createElement('div');
    body.className = 'inbox-row-body';

    const q = document.createElement('p');
    q.className = 'inbox-row-query';
    q.textContent = esc(ticket.query_text);

    const user = document.createElement('span');
    user.className = 'inbox-row-user';
    user.textContent = esc(ticket.username ?? `User #${ticket.id}`);

    body.appendChild(q);
    body.appendChild(user);

    row.appendChild(header);
    row.appendChild(body);

    row.addEventListener('click', () => onSelectTicket(ticket.id));
    row.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        onSelectTicket(ticket.id);
      }
    });

    elInboxList.appendChild(row);
  });
}

// ── Stats strip ───────────────────────────────────────────────────────────────
function renderStatsStrip(stats) {
  if (!elStatsStrip) return;
  const teams = ['Technical/Platform', 'Trading Support', 'Business/Sales', 'Compliance/Legal'];
  const shortNames = {
    'Technical/Platform': 'Technical',
    'Trading Support':    'Trading',
    'Business/Sales':     'Business',
    'Compliance/Legal':   'Compliance',
  };

  elStatsStrip.innerHTML = '';

  teams.forEach(team => {
    const s = stats[team];
    const chip = document.createElement('button');
    chip.className = 'stat-chip' + (filters.team === team ? ' stat-chip--active' : '');
    chip.setAttribute('aria-pressed', filters.team === team ? 'true' : 'false');

    const nameEl = document.createElement('span');
    nameEl.className = 'stat-chip-name';
    nameEl.textContent = shortNames[team];

    const countEl = document.createElement('span');
    countEl.className = 'stat-chip-count';
    countEl.textContent = s.open + s.in_progress;

    chip.appendChild(nameEl);
    chip.appendChild(countEl);

    chip.addEventListener('click', () => {
      if (filters.team === team) {
        filters.team = '';
      } else {
        filters.team = team;
      }
      // Update filter select to match
      if (elFilterTeam) elFilterTeam.value = filters.team;
      updateStatChipActive();
      renderInbox();
    });

    elStatsStrip.appendChild(chip);
  });

  // Oldest open ticket indicator
  if (stats._oldest) {
    const sep = document.createElement('div');
    sep.className = 'stat-sep';
    elStatsStrip.appendChild(sep);

    const oldest = document.createElement('div');
    oldest.className = 'stat-oldest';
    const label = document.createElement('span');
    label.className = 'stat-oldest-label';
    label.textContent = 'Oldest open';
    const val = document.createElement('span');
    val.className = 'stat-oldest-value';
    val.textContent = stats._oldest;
    oldest.appendChild(label);
    oldest.appendChild(val);
    elStatsStrip.appendChild(oldest);
  }
}

function updateStatChipActive() {
  elStatsStrip?.querySelectorAll('.stat-chip').forEach(chip => {
    // The team name is the nameEl's textContent mapped back
    const nameEl = chip.querySelector('.stat-chip-name');
    const fullName = Object.keys({ 'Technical': 'Technical/Platform', 'Trading': 'Trading Support', 'Business': 'Business/Sales', 'Compliance': 'Compliance/Legal' }).find(k => nameEl?.textContent === k);
    // simpler: just compare chip aria-label
    const teamMap = {
      'Technical': 'Technical/Platform',
      'Trading':   'Trading Support',
      'Business':  'Business/Sales',
      'Compliance':'Compliance/Legal',
    };
    const team = teamMap[nameEl?.textContent ?? ''] ?? '';
    const active = filters.team === team;
    chip.classList.toggle('stat-chip--active', active);
    chip.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
}

// ── Detail panel ──────────────────────────────────────────────────────────────
export async function selectTicket(id) {
  currentTicketId = id;
  renderDetailSkeleton();

  let ticket, history;
  try {
    [ticket, history] = await Promise.all([
      TicketAPI.adminGet(id),
      TicketAPI.history(id),
    ]);
  } catch (err) {
    renderDetailError(err.message);
    return;
  }

  // Store for concurrent-edit guard
  openedAnsweredAt = ticket.answered_at;
  openedUpdated    = ticket.updated;

  // Update allTickets local cache
  const local = allTickets.find(t => t.id === id);
  if (local) Object.assign(local, ticket);

  draftAnswer = ticket.answer_text ?? '';
  draftDirty  = false;

  renderDetail(ticket, history);
  renderInbox(); // refresh active row highlight
}

function renderDetailSkeleton() {
  if (!elDetailContent) return;
  elDetailContent.innerHTML = '';

  for (let i = 0; i < 4; i++) {
    const skel = document.createElement('div');
    skel.className = 'skeleton';
    skel.style.height = i === 0 ? '24px' : i === 1 ? '60px' : '40px';
    skel.style.width  = i === 0 ? '60%'  : '100%';
    skel.style.marginBottom = '12px';
    elDetailContent.appendChild(skel);
  }
}

function renderDetailError(msg) {
  if (!elDetailContent) return;
  elDetailContent.innerHTML = '';
  const err = document.createElement('div');
  err.className = 'detail-error';
  err.textContent = `Failed to load ticket: ${msg}`;
  elDetailContent.appendChild(err);
}

function renderDetail(ticket, history) {
  if (!elDetailContent) return;
  elDetailContent.innerHTML = '';

  // ── Header ──────────────────────────────────────────────────
  const hdr = document.createElement('div');
  hdr.className = 'detail-header';

  const titleRow = document.createElement('div');
  titleRow.className = 'detail-title-row';

  const idEl = document.createElement('span');
  idEl.className = 'detail-ticket-id font-tabular';
  idEl.textContent = `Ticket #${ticket.id}`;

  titleRow.appendChild(idEl);
  titleRow.appendChild(statusBadge(ticket.status));
  if (ticket.updated) {
    const updSpan = document.createElement('span');
    updSpan.className = 'badge badge-updated';
    updSpan.textContent = 'Updated';
    titleRow.appendChild(updSpan);
  }

  const teamRow = document.createElement('div');
  teamRow.className = 'detail-team-row';
  teamRow.appendChild(teamPill(ticket.team));

  hdr.appendChild(titleRow);
  hdr.appendChild(teamRow);
  elDetailContent.appendChild(hdr);

  // ── Meta ──────────────────────────────────────────────────
  const meta = document.createElement('div');
  meta.className = 'detail-meta';

  function metaItem(label, value) {
    const item = document.createElement('div');
    item.className = 'detail-meta-item';
    const lbl = document.createElement('span');
    lbl.className = 'detail-meta-label';
    lbl.textContent = label;
    const val = document.createElement('span');
    val.className = 'detail-meta-value';
    val.textContent = esc(value);
    item.appendChild(lbl);
    item.appendChild(val);
    return item;
  }

  meta.appendChild(metaItem('Submitted by', ticket.username ?? `User #${ticket.user_id}`));
  meta.appendChild(metaItem('Created', absTime(ticket.created_at)));
  if (ticket.answered_at) meta.appendChild(metaItem('Answered', absTime(ticket.answered_at)));
  if (ticket.answered_by) meta.appendChild(metaItem('Answered by', ticket.answered_by));
  elDetailContent.appendChild(meta);

  // ── Query ──────────────────────────────────────────────────
  const qSection = document.createElement('div');
  qSection.className = 'detail-section';

  const qLabel = document.createElement('div');
  qLabel.className = 'detail-section-label';
  qLabel.textContent = 'User Query';
  qSection.appendChild(qLabel);

  const qText = document.createElement('div');
  qText.className = 'detail-query-text';
  qText.textContent = esc(ticket.query_text);
  qSection.appendChild(qText);

  if (ticket.reason) {
    const rLabel = document.createElement('div');
    rLabel.className = 'detail-section-label detail-section-label--sub';
    rLabel.textContent = 'Escalation reason';
    const rText = document.createElement('div');
    rText.className = 'detail-reason-text';
    rText.textContent = esc(ticket.reason);
    qSection.appendChild(rLabel);
    qSection.appendChild(rText);
  }
  elDetailContent.appendChild(qSection);

  // ── Answer form ────────────────────────────────────────────
  const form = document.createElement('div');
  form.className = 'detail-answer-form';
  form.id = 'answer-form';

  const aLabel = document.createElement('div');
  aLabel.className = 'detail-section-label';
  aLabel.textContent = 'Answer';
  form.appendChild(aLabel);

  const textarea = document.createElement('textarea');
  textarea.className = 'answer-textarea';
  textarea.id = 'answer-textarea';
  textarea.placeholder = 'Write a clear, complete answer for this user…';
  textarea.rows = 5;
  textarea.textContent = esc(ticket.answer_text ?? '');
  textarea.setAttribute('aria-label', 'Answer text');
  textarea.addEventListener('input', () => {
    draftAnswer = textarea.value;
    draftDirty  = textarea.value !== (ticket.answer_text ?? '');
    autoResizeTextarea(textarea);
  });
  form.appendChild(textarea);

  if (ticket.answer_text) {
    const editNotice = document.createElement('div');
    editNotice.className = 'answer-edit-notice';
    editNotice.textContent = 'Saving will update the answer and notify the user.';
    form.appendChild(editNotice);
  }

  // Status selector
  const statusRow = document.createElement('div');
  statusRow.className = 'answer-status-row';

  const statusLabel = document.createElement('label');
  statusLabel.className = 'answer-status-label';
  statusLabel.textContent = 'Status';
  statusLabel.setAttribute('for', 'answer-status');

  const select = document.createElement('select');
  select.className = 'status-select';
  select.id = 'answer-status';
  [
    ['open',        'Open'],
    ['in_progress', 'In Progress'],
    ['answered',    'Answered'],
  ].forEach(([v, l]) => {
    const opt = document.createElement('option');
    opt.value = v;
    opt.textContent = l;
    if (v === ticket.status) opt.selected = true;
    select.appendChild(opt);
  });

  statusRow.appendChild(statusLabel);
  statusRow.appendChild(select);
  form.appendChild(statusRow);

  // Error display
  const errEl = document.createElement('div');
  errEl.className = 'answer-error';
  errEl.id = 'answer-error';
  errEl.setAttribute('role', 'alert');
  errEl.setAttribute('aria-live', 'polite');
  form.appendChild(errEl);

  // Action bar: Save answer + Delete ticket (two-step inline confirmation)
  const actionsRow = document.createElement('div');
  actionsRow.style.display = 'flex';
  actionsRow.style.alignItems = 'center';
  actionsRow.style.justifyContent = 'space-between';
  actionsRow.style.gap = 'var(--space-2)';
  actionsRow.style.flexWrap = 'wrap';

  const saveBtn = document.createElement('button');
  saveBtn.className = 'btn btn-primary';
  saveBtn.id = 'save-btn';
  saveBtn.type = 'button';
  saveBtn.textContent = 'Save answer';
  const hint = document.createElement('span');
  hint.className = 'save-hint';
  hint.textContent = '⌘↵';
  saveBtn.appendChild(hint);
  saveBtn.addEventListener('click', () => saveAnswer(ticket.id));

  const deleteControl = createDeleteControl({
    idleLabel: 'Delete Ticket',
    confirmLabel: 'Confirm delete',
    deletingLabel: 'Deleting…',
    ariaLabel: `Delete ticket #${ticket.id}`,
    compact: false,
    showCancel: true,
    onConfirm: async () => {
      try {
        await TicketAPI.adminRemove(ticket.id);
        const inboxRow = elInboxList?.querySelector(`.inbox-row[data-id="${ticket.id}"]`);
        if (inboxRow) {
          inboxRow.classList.add('row-exiting');
          await new Promise(resolve => setTimeout(resolve, 200));
        }
        allTickets = allTickets.filter(t => t.id !== ticket.id);
        currentTicketId = null;
        draftAnswer = '';
        draftDirty = false;
        renderStatsStrip(computeQueueStats(allTickets));
        renderInbox();
        if (elDetailContent) {
          elDetailContent.innerHTML = '';
          const empty = document.createElement('div');
          empty.className = 'detail-empty';
          empty.textContent = 'Ticket deleted. Select another ticket from the inbox.';
          elDetailContent.appendChild(empty);
        }
        showToast(`Ticket #${ticket.id} deleted`, 'info');
      } catch (err) {
        showToast(err.message || 'Could not delete ticket', 'error');
        throw err;
      }
    },
  });

  actionsRow.append(saveBtn, deleteControl);
  form.appendChild(actionsRow);

  elDetailContent.appendChild(form);

  // ── History ────────────────────────────────────────────────
  if (history && history.length > 0) {
    const histSection = document.createElement('div');
    histSection.className = 'detail-section detail-history';

    const histLabel = document.createElement('div');
    histLabel.className = 'detail-section-label';
    histLabel.textContent = 'Edit History';
    histSection.appendChild(histLabel);

    history.forEach(entry => {
      const item = document.createElement('div');
      item.className = 'history-item';

      const histMeta = document.createElement('div');
      histMeta.className = 'history-meta';

      const editor = document.createElement('span');
      editor.className = 'history-editor';
      editor.textContent = esc(entry.editor_username ?? entry.edited_by ?? 'Unknown');

      const when = document.createElement('span');
      when.className = 'history-when';
      when.textContent = absTime(entry.changed_at);

      histMeta.appendChild(editor);
      histMeta.appendChild(when);

      const oldA = document.createElement('div');
      oldA.className = 'history-old';
      oldA.textContent = esc(entry.old_answer ?? '(none)');

      const arrow = document.createElement('div');
      arrow.className = 'history-arrow';
      arrow.textContent = '→';

      const newA = document.createElement('div');
      newA.className = 'history-new';
      newA.textContent = esc(entry.new_answer ?? '(none)');

      item.appendChild(histMeta);
      item.appendChild(oldA);
      item.appendChild(arrow);
      item.appendChild(newA);
      histSection.appendChild(item);
    });

    elDetailContent.appendChild(histSection);
  }

  // Auto-resize textarea on initial render
  setTimeout(() => autoResizeTextarea(textarea), 0);
}

function autoResizeTextarea(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 320) + 'px';
}

// ── Concurrent-edit guard ─────────────────────────────────────────────────────
async function concurrentEditGuard(id) {
  try {
    const fresh = await TicketAPI.adminGet(id);
    if (
      fresh.answered_at !== openedAnsweredAt ||
      fresh.updated !== openedUpdated
    ) {
      return { conflict: true, fresh };
    }
    return { conflict: false, fresh };
  } catch {
    return { conflict: false, fresh: null };
  }
}

// ── Save answer ───────────────────────────────────────────────────────────────
export async function saveAnswer(id) {
  const textarea = document.getElementById('answer-textarea');
  const statusEl = document.getElementById('answer-status');
  const errEl    = document.getElementById('answer-error');
  const saveBtn  = document.getElementById('save-btn');

  const text   = textarea?.value?.trim() ?? '';
  const status = statusEl?.value ?? 'open';

  if (errEl) { errEl.textContent = ''; errEl.style.display = 'none'; }
  if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = 'Saving…'; }

  // Concurrent-edit guard
  const { conflict, fresh } = await concurrentEditGuard(id);
  if (conflict) {
    if (errEl) {
      errEl.textContent = 'This ticket was updated by someone else. Reload to see the latest version.';
      errEl.style.display = 'block';
    }
    if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = 'Save answer'; }

    // Reload the ticket detail with fresh data
    if (fresh) {
      openedAnsweredAt = fresh.answered_at;
      openedUpdated    = fresh.updated;
      const local = allTickets.find(t => t.id === id);
      if (local) Object.assign(local, fresh);
      showToast('Ticket was updated externally — showing latest version.', 'warning');
    }
    return;
  }

  try {
    const updated = await TicketAPI.adminPatch(id, {
      answer_text: text || null,
      status,
    });

    // Update local cache
    const local = allTickets.find(t => t.id === id);
    if (local) Object.assign(local, updated);

    // Refresh guard values
    openedAnsweredAt = updated.answered_at;
    openedUpdated    = updated.updated;

    draftDirty = false;

    // Re-render stats strip
    const stats = computeQueueStats(allTickets);
    renderStatsStrip(stats);
    renderInbox();

    showToast('Ticket saved.', 'success');
  } catch (err) {
    if (errEl) {
      errEl.textContent = err.message ?? 'Failed to save. Please try again.';
      errEl.style.display = 'block';
    }
  } finally {
    if (saveBtn) {
      saveBtn.disabled = false;
      const hint = document.createElement('span');
      hint.className = 'save-hint';
      hint.textContent = '⌘↵';
      saveBtn.textContent = 'Save answer';
      saveBtn.appendChild(hint);
    }
  }
}

// ── Ticket selection with unsaved guard ───────────────────────────────────────
async function onSelectTicket(id) {
  if (id === currentTicketId) return;

  if (draftDirty) {
    const ok = window.confirm(
      'You have unsaved changes to the current answer. Discard them and open this ticket?'
    );
    if (!ok) return;
    draftDirty = false;
  }

  await selectTicket(id);
}

// ── Load inbox ────────────────────────────────────────────────────────────────
export async function loadInbox() {
  try {
    const params = new URLSearchParams();
    if (filters.status) params.set('status', filters.status);
    if (filters.team)   params.set('team',   filters.team);
    // Always fetch all for stat computation — filter client-side
    const data = await TicketAPI.adminAll('');
    allTickets = Array.isArray(data) ? data : (data.tickets ?? []);

    const stats = computeQueueStats(allTickets);
    renderStatsStrip(stats);
    renderInbox();

    // If a ticket is open, quietly refresh its local data
    if (currentTicketId) {
      const local = allTickets.find(t => t.id === currentTicketId);
      if (local) {
        const idEl = document.querySelector('.detail-ticket-id');
        if (idEl) {
          // Just update the status badge in the title row without full re-render
          // (avoid disrupting user's draft)
        }
      }
    }
  } catch (err) {
    showToast(`Failed to refresh tickets: ${err.message}`, 'error');
  }
}

// ── Keyboard navigation ───────────────────────────────────────────────────────
function getVisibleRows() {
  return Array.from(elInboxList?.querySelectorAll('.inbox-row') ?? []);
}

function handleKeyboard(e) {
  // Cmd/Ctrl + Enter → save
  if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
    if (currentTicketId) {
      e.preventDefault();
      saveAnswer(currentTicketId);
    }
    return;
  }

  // Arrow key navigation — only when focus is NOT in textarea
  if (document.activeElement?.tagName === 'TEXTAREA') return;
  if (document.activeElement?.tagName === 'SELECT') return;

  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    const rows = getVisibleRows();
    if (!rows.length) return;
    e.preventDefault();

    const currentIdx = rows.findIndex(r => Number(r.dataset.id) === currentTicketId);
    let next = currentIdx + (e.key === 'ArrowDown' ? 1 : -1);
    next = Math.max(0, Math.min(rows.length - 1, next));

    const nextId = Number(rows[next].dataset.id);
    rows[next].focus();
    onSelectTicket(nextId);
  }
}

// ── Unsaved-changes beforeunload ──────────────────────────────────────────────
function handleBeforeUnload(e) {
  if (draftDirty) {
    e.preventDefault();
    e.returnValue = '';
  }
}

// ── Init ──────────────────────────────────────────────────────────────────────
export async function initTeamConsole() {
  elInboxList     = document.getElementById('inbox-list');
  elDetailContent = document.getElementById('detail-content');
  elSearch        = document.getElementById('search-input');
  elFilterStatus  = document.getElementById('filter-status');
  elFilterTeam    = document.getElementById('filter-team');
  elSortToggle    = document.getElementById('sort-toggle');
  elStatsStrip    = document.getElementById('stats-strip');
  elToastContainer= document.getElementById('toast-container');

  // ── Check auth
  let user;
  try {
    user = await AuthAPI.me();
  } catch {
    window.location.href = '/?redirect=/team';
    return;
  }

  if (!user) {
    window.location.href = '/?redirect=/team';
    return;
  }

  if (user.role !== 'tech') {
    // Show access-restricted inline — not a redirect
    const shell = document.getElementById('app-shell');
    if (shell) {
      shell.style.display = 'flex';
      shell.innerHTML = '';
      const fence = document.createElement('div');
      fence.className = 'access-fence';

      const icon = document.createElement('div');
      icon.className = 'access-fence-icon';
      icon.textContent = '🔒';

      const title = document.createElement('h2');
      title.textContent = 'Access restricted';

      const body = document.createElement('p');
      body.textContent = 'The Team Console is only accessible to VAULT team members. If you believe this is an error, contact your administrator.';

      const link = document.createElement('a');
      link.href = '/';
      link.className = 'btn btn-ghost';
      link.textContent = '← Back to assistant';

      fence.appendChild(icon);
      fence.appendChild(title);
      fence.appendChild(body);
      fence.appendChild(link);
      shell.appendChild(fence);
    }
    return;
  }

  // Show console for tech users
  const appShell = document.getElementById('app-shell');
  if (appShell) appShell.style.display = 'flex';

  // Set user chip
  const userChip = document.getElementById('user-chip-name');
  if (userChip) userChip.textContent = user.username;

  const userAvatar = document.getElementById('user-avatar');
  if (userAvatar) userAvatar.textContent = (user.username ?? 'T')[0].toUpperCase();

  // ── Logout
  document.getElementById('logout-btn')?.addEventListener('click', async () => {
    await AuthAPI.logout();
    window.location.href = '/';
  });

  // ── Filters
  elSearch?.addEventListener('input', () => {
    filters.search = elSearch.value;
    renderInbox();
  });

  elFilterStatus?.addEventListener('change', () => {
    filters.status = elFilterStatus.value;
    renderInbox();
  });

  elFilterTeam?.addEventListener('change', () => {
    filters.team = elFilterTeam.value;
    updateStatChipActive();
    renderInbox();
  });

  elSortToggle?.addEventListener('click', () => {
    filters.sort = filters.sort === 'newest' ? 'oldest' : 'newest';
    elSortToggle.textContent = filters.sort === 'newest' ? 'Newest first' : 'Oldest first';
    renderInbox();
  });

  // ── Show empty detail placeholder
  renderDetailPlaceholder();

  // ── Keyboard
  document.addEventListener('keydown', handleKeyboard);
  window.addEventListener('beforeunload', handleBeforeUnload);

  // ── Initial load
  await loadInbox();

  // ── Auto-refresh every 30s (Emil: polling, not animation — no animate)
  refreshTimer = setInterval(loadInbox, 30_000);
}

function renderDetailPlaceholder() {
  if (!elDetailContent) return;
  elDetailContent.innerHTML = '';
  const ph = document.createElement('div');
  ph.className = 'detail-placeholder';
  const icon = document.createElement('div');
  icon.className = 'detail-placeholder-icon';
  icon.textContent = '📋';
  const msg = document.createElement('p');
  msg.textContent = 'Select a ticket from the inbox to view details.';
  ph.appendChild(icon);
  ph.appendChild(msg);
  elDetailContent.appendChild(ph);
}
