import { AuthAPI, TicketAPI, setMockMode } from '/static/js/api-client.js?v=20261201b';
import { classifyQuery, TEAM_META } from '/static/js/ticket-classifier.js';
import { createDeleteControl } from '/static/js/delete-control.js?v=20261201c';

const urlMock = new URLSearchParams(location.search).get('mock') === '1';
setMockMode(Boolean(window.USE_MOCK_API || urlMock || sessionStorage.getItem('vault_demo') === '1'));

let currentUser = null;
let authMode = 'login';
let allTickets = [];
let isAdmin = false;

const VALID_STATUSES = new Set(['open', 'in_progress', 'answered']);

function showToast(msg, type = 'info', duration = 3500) {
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
}

function switchAuthTab(tab) {
  authMode = tab;
  document.querySelectorAll('.auth-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.getElementById('auth-btn-label').textContent = tab === 'login' ? 'Sign In' : 'Create Account';
  document.getElementById('auth-error').style.display = 'none';
}

async function handleAuth(e) {
  e.preventDefault();
  const username = document.getElementById('auth-username').value.trim();
  const password = document.getElementById('auth-password').value;
  const errEl = document.getElementById('auth-error');
  errEl.style.display = 'none';
  try {
    currentUser = authMode === 'login'
      ? await AuthAPI.login(username, password)
      : await AuthAPI.register(username, password);
    if (currentUser?.role === 'tech') {
      window.location.href = '/team';
      return;
    }
    onAuthSuccess();
  } catch (err) {
    errEl.textContent = err.message || 'Authentication failed';
    errEl.style.display = 'block';
  }
}

async function enterDemoMode() {
  sessionStorage.setItem('vault_demo', '1');
  setMockMode(true);
  currentUser = await AuthAPI.login('tech', 'demo');
  onAuthSuccess();
}

function onAuthSuccess() {
  document.getElementById('auth-modal').style.display = 'none';
  document.getElementById('app').style.display = 'flex';

  const initials = currentUser.username.slice(0, 2).toUpperCase();
  document.getElementById('user-avatar').textContent = initials;
  document.getElementById('user-name').textContent = currentUser.username;

  isAdmin = currentUser.role === 'tech';

  const roleBadge = document.getElementById('role-badge');
  const navTeam = document.getElementById('nav-team');
  if (isAdmin) {
    roleBadge.textContent = 'Tech';
    roleBadge.className = 'badge badge-in_progress';
    if (navTeam) navTeam.style.display = 'flex';
  } else {
    roleBadge.style.display = 'none';
  }

  if (isAdmin) {
    document.getElementById('page-heading').textContent = 'All Tickets';
    document.getElementById('page-subheading').textContent = 'Technical team escalation dashboard';
    document.getElementById('team-filter-wrap').style.display = 'flex';
  } else {
    document.getElementById('team-filter-wrap').style.display = 'none';
  }

  loadTickets();
}

async function handleLogout() {
  sessionStorage.removeItem('vault_demo');
  await AuthAPI.logout();
  setMockMode(false);
  currentUser = null;
  document.getElementById('auth-modal').style.display = 'flex';
  document.getElementById('app').style.display = 'none';
}

window.addEventListener('vault:auth-error', (event) => {
  const { status, message } = event.detail || {};
  if (status === 401) {
    currentUser = null;
    document.getElementById('auth-modal').style.display = 'flex';
    document.getElementById('app').style.display = 'none';
    showToast('Session expired. Please sign in again.', 'error');
  } else if (status === 403) {
    showToast(message || 'Access denied (403). Please refresh and try again.', 'error');
  }
});

async function loadTickets() {
  try {
    if (isAdmin) {
      allTickets = await TicketAPI.adminAll();
    } else {
      const res = await TicketAPI.mine();
      allTickets = res.tickets ?? res;
      const unread = res.unread_count ?? 0;
      const badge = document.getElementById('nav-unread');
      if (unread > 0) {
        badge.textContent = unread > 9 ? '9+' : String(unread);
        badge.style.display = 'inline-flex';
      } else {
        badge.style.display = 'none';
      }
    }
    renderStats();
    renderTable();
  } catch (err) {
    showToast('Failed to load tickets: ' + err.message, 'error');
  }
}

function setStatValue(elId, value) {
  const el = document.getElementById(elId);
  if (!el) return;
  const next = String(value);
  if (el.textContent !== next && el.textContent !== '—') {
    el.classList.remove('is-popping');
    void el.offsetWidth;
    el.classList.add('is-popping');
    setTimeout(() => el.classList.remove('is-popping'), 180);
  }
  el.textContent = next;
}

function syncStatCardActive() {
  const activeStatus = document.getElementById('filter-status')?.value ?? '';
  document.querySelectorAll('#stats-row .stat-card').forEach(card => {
    const isMatch = (card.dataset.statusFilter ?? '') === activeStatus;
    card.classList.toggle('is-active', isMatch);
    card.setAttribute('aria-pressed', isMatch ? 'true' : 'false');
  });
}

function renderStats() {
  const total = allTickets.length;
  const open = allTickets.filter(t => t.status === 'open').length;
  const prog = allTickets.filter(t => t.status === 'in_progress').length;
  const ans = allTickets.filter(t => t.status === 'answered').length;
  setStatValue('stat-total', total);
  setStatValue('stat-open', open);
  setStatValue('stat-inprog', prog);
  setStatValue('stat-answered', ans);
  syncStatCardActive();
}

function makeBadge(status) {
  const safeStatus = VALID_STATUSES.has(status) ? status : 'open';
  const span = document.createElement('span');
  span.className = `badge badge-${safeStatus}`;
  span.textContent = safeStatus.replace('_', ' ');
  return span;
}

function renderTable() {
  const search = document.getElementById('search-input').value.toLowerCase();
  const status = document.getElementById('filter-status').value;
  const teamF = document.getElementById('filter-team')?.value ?? '';

  let rows = [...allTickets].sort((a, b) => new Date(b.created_at) - new Date(a.created_at));

  if (search) {
    rows = rows.filter(
      t => t.query_text.toLowerCase().includes(search) || (t.reason || '').toLowerCase().includes(search)
    );
  }
  if (status) rows = rows.filter(t => t.status === status);
  if (teamF) rows = rows.filter(t => (t.team || classifyQuery(t.query_text).team) === teamF);

  const head = document.getElementById('table-head');
  const body = document.getElementById('table-body');
  const empty = document.getElementById('empty-state');
  const table = document.getElementById('tickets-table');

  head.textContent = '';
  const trHead = document.createElement('tr');
  const cols = ['#', 'Query'];
  if (isAdmin) cols.push('Team');
  cols.push('Status', 'Created', isAdmin ? 'Assigned To' : 'Answer', 'Actions');
  cols.forEach((label, idx) => {
    const th = document.createElement('th');
    th.textContent = label;
    if (idx >= 2 && label !== 'Status' && label !== 'Actions') th.className = 'hide-mobile';
    if (label === 'Actions') th.style.textAlign = 'right';
    trHead.appendChild(th);
  });
  head.appendChild(trHead);

  if (rows.length === 0) {
    table.style.display = 'none';
    empty.style.display = 'flex';
    document.getElementById('empty-state-body').textContent = search || status || teamF
      ? 'No tickets match your filters.'
      : isAdmin ? 'No tickets in the system yet.' : 'Your escalated queries will appear here.';
    return;
  }

  table.style.display = '';
  empty.style.display = 'none';
  body.textContent = '';

  rows.forEach((t, idx) => {
    const team = t.team || classifyQuery(t.query_text).team;
    const teamMeta = TEAM_META[team] ?? { icon: '•', short: team };
    const isNew = !t.user_seen && t.status === 'answered';
    const created = new Date(t.created_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
    const shortQuery = t.query_text.length > 70 ? t.query_text.slice(0, 70) + '…' : t.query_text;
    const answerPreview = t.answer_text
      ? (t.answer_text.length > 60 ? t.answer_text.slice(0, 60) + '…' : t.answer_text)
      : '—';

    const tr = document.createElement('tr');
    tr.className = (isNew ? 'row-updated ' : '') + 'q-row-enter';
    tr.style.animationDelay = `${Math.min(idx * 30, 240)}ms`;
    tr.dataset.ticketId = String(t.id);
    tr.style.cursor = 'pointer';
    tr.setAttribute('role', 'button');
    tr.setAttribute('tabindex', '0');
    tr.setAttribute('aria-label', `Open ticket ${t.id}: ${shortQuery}`);
    tr.addEventListener('click', () => openTicket(t.id));
    tr.addEventListener('keydown', e => {
      if (e.key === 'Enter') openTicket(t.id);
    });

    const tdId = document.createElement('td');
    tdId.className = 'text-primary font-tabular';
    tdId.textContent = `#${t.id}`;

    const tdQuery = document.createElement('td');
    tdQuery.className = 'text-primary';
    const qSpan = document.createElement('span');
    qSpan.style.display = 'block';
    qSpan.textContent = shortQuery;
    tdQuery.appendChild(qSpan);
    if (isNew) {
      const nb = document.createElement('span');
      nb.className = 'badge badge-answered';
      nb.style.marginTop = '4px';
      nb.textContent = 'New answer';
      tdQuery.appendChild(nb);
    }

    tr.append(tdId, tdQuery);

    if (isAdmin) {
      const tdTeam = document.createElement('td');
      tdTeam.className = 'hide-mobile text-secondary';
      tdTeam.style.whiteSpace = 'nowrap';
      tdTeam.textContent = `${teamMeta.icon} ${team}`;
      tr.appendChild(tdTeam);
    }

    const tdStatus = document.createElement('td');
    tdStatus.appendChild(makeBadge(t.status));

    const tdCreated = document.createElement('td');
    tdCreated.className = 'hide-mobile text-secondary';
    tdCreated.textContent = created;

    const tdLast = document.createElement('td');
    tdLast.className = 'hide-mobile text-secondary';
    tdLast.textContent = isAdmin ? String(t.answered_by || '—') : answerPreview;

    const tdAct = document.createElement('td');
    tdAct.style.textAlign = 'right';
    tdAct.style.whiteSpace = 'nowrap';
    const delControl = createDeleteControl({
      idleLabel: 'Delete',
      confirmLabel: 'Confirm',
      deletingLabel: 'Deleting…',
      ariaLabel: `Delete query #${t.id}`,
      compact: true,
      showCancel: false,
      onConfirm: async () => {
        try {
          await (isAdmin ? TicketAPI.adminRemove(t.id) : TicketAPI.remove(t.id));
          tr.classList.add('row-exiting');
          await new Promise(resolve => setTimeout(resolve, 200));
          allTickets = allTickets.filter(item => item.id !== t.id);
          renderStats();
          renderTable();
          showToast(`Query #${t.id} deleted`, 'info');
        } catch (err) {
          showToast(err.message || 'Could not delete query', 'error');
          throw err;
        }
      },
    });
    tdAct.appendChild(delControl);

    tr.append(tdStatus, tdCreated, tdLast, tdAct);
    body.appendChild(tr);
  });
}

function makeDetailRow(label, valueNodeOrText, preWrap = false) {
  const row = document.createElement('div');
  row.className = 'detail-row';
  const lbl = document.createElement('div');
  lbl.className = 'detail-label';
  lbl.textContent = label;
  const val = document.createElement('div');
  val.className = 'detail-value';
  if (preWrap) val.style.whiteSpace = 'pre-wrap';
  if (valueNodeOrText instanceof Node) {
    val.appendChild(valueNodeOrText);
  } else {
    val.textContent = String(valueNodeOrText ?? '');
  }
  row.append(lbl, val);
  return row;
}

async function openTicket(id) {
  const ticket = isAdmin
    ? await TicketAPI.adminGet(id).catch(() => allTickets.find(t => t.id === id))
    : await TicketAPI.get(id).catch(() => allTickets.find(t => t.id === id));
  if (!ticket) return;

  const local = allTickets.find(t => t.id === id);
  if (local) local.user_seen = true;
  renderTable();

  const team = ticket.team || classifyQuery(ticket.query_text).team;
  const created = new Date(ticket.created_at).toLocaleString('en-US', {
    month: 'short', day: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit',
  });
  const answered = ticket.answered_at
    ? new Date(ticket.answered_at).toLocaleString('en-US', {
        month: 'short', day: 'numeric', year: 'numeric', hour: '2-digit', minute: '2-digit',
      })
    : null;

  document.getElementById('drawer-title').textContent = `Ticket #${ticket.id}`;

  const body = document.getElementById('drawer-body');
  body.textContent = '';
  body.append(
    makeDetailRow('Status', makeBadge(ticket.status)),
    makeDetailRow('Routing Team', team),
    makeDetailRow('Query', ticket.query_text, true),
    makeDetailRow('Reason', ticket.reason || '—'),
    makeDetailRow('Submitted', created),
  );

  if (ticket.answer_text) {
    const ansBlock = document.createElement('div');
    ansBlock.className = 'answer-block';
    const ansHdr = document.createElement('div');
    ansHdr.className = 'detail-label';
    ansHdr.style.marginBottom = 'var(--space-2)';
    ansHdr.textContent = `Answer from ${ticket.answered_by || 'Support'}`;
    const ansVal = document.createElement('div');
    ansVal.className = 'detail-value';
    ansVal.style.whiteSpace = 'pre-wrap';
    ansVal.textContent = ticket.answer_text;
    ansBlock.append(ansHdr, ansVal);
    if (answered) {
      const ansDate = document.createElement('div');
      ansDate.className = 'detail-label';
      ansDate.style.marginTop = 'var(--space-2)';
      ansDate.textContent = answered;
      ansBlock.appendChild(ansDate);
    }
    body.appendChild(ansBlock);
  }

  if (isAdmin) {
    renderAdminAnswerSection(body, ticket);
  }

  // Delete option available for both users (own tickets) and admins (any ticket)
  const actionsWrap = document.createElement('div');
  actionsWrap.style.borderTop = '1px solid var(--border)';
  actionsWrap.style.paddingTop = 'var(--space-4)';
  actionsWrap.style.display = 'flex';
  actionsWrap.style.alignItems = 'center';
  actionsWrap.style.justifyContent = 'space-between';
  actionsWrap.style.gap = 'var(--space-2)';

  const drawerDelete = createDeleteControl({
    idleLabel: 'Delete Query',
    confirmLabel: 'Confirm delete',
    deletingLabel: 'Deleting…',
    ariaLabel: `Delete query #${ticket.id}`,
    compact: false,
    showCancel: true,
    onConfirm: async () => {
      try {
        await (isAdmin ? TicketAPI.adminRemove(ticket.id) : TicketAPI.remove(ticket.id));
        closeDrawer();
        const rowEl = document.querySelector(`tr[data-ticket-id="${ticket.id}"]`);
        if (rowEl) {
          rowEl.classList.add('row-exiting');
          await new Promise(resolve => setTimeout(resolve, 200));
        }
        allTickets = allTickets.filter(t => t.id !== ticket.id);
        renderStats();
        renderTable();
        showToast(`Query #${ticket.id} deleted`, 'info');
      } catch (err) {
        showToast(err.message || 'Could not delete query', 'error');
        throw err;
      }
    },
  });

  actionsWrap.appendChild(drawerDelete);
  body.appendChild(actionsWrap);

  openDrawer();
}

function renderAdminAnswerSection(container, ticket) {
  const wrap = document.createElement('div');
  wrap.style.borderTop = '1px solid var(--border)';
  wrap.style.paddingTop = 'var(--space-4)';

  const heading = document.createElement('div');
  heading.className = 'detail-label';
  heading.style.marginBottom = 'var(--space-3)';
  heading.textContent = 'Update Ticket';

  const form = document.createElement('div');
  form.className = 'answer-form';
  form.id = `admin-form-${ticket.id}`;

  const textField = document.createElement('div');
  textField.className = 'form-field';
  const textLbl = document.createElement('label');
  textLbl.className = 'form-label';
  textLbl.setAttribute('for', `answer-text-${ticket.id}`);
  textLbl.textContent = 'Answer / Note';
  const textarea = document.createElement('textarea');
  textarea.id = `answer-text-${ticket.id}`;
  textarea.className = 'input answer-textarea';
  textarea.placeholder = 'Provide an answer or update note…';
  textarea.value = ticket.answer_text || '';
  textField.append(textLbl, textarea);

  const row = document.createElement('div');
  row.className = 'form-row';

  const statusField = document.createElement('div');
  statusField.className = 'form-field';
  statusField.style.flex = '1';
  const statusLbl = document.createElement('label');
  statusLbl.className = 'form-label';
  statusLbl.setAttribute('for', `answer-status-${ticket.id}`);
  statusLbl.textContent = 'Set Status';
  const select = document.createElement('select');
  select.id = `answer-status-${ticket.id}`;
  select.className = 'input filter-select';
  [
    ['open', 'Open'],
    ['in_progress', 'In Progress'],
    ['answered', 'Answered'],
  ].forEach(([val, lbl]) => {
    const opt = document.createElement('option');
    opt.value = val;
    opt.textContent = lbl;
    if (ticket.status === val) opt.selected = true;
    select.appendChild(opt);
  });
  statusField.append(statusLbl, select);

  const btnWrap = document.createElement('div');
  btnWrap.style.display = 'flex';
  btnWrap.style.alignItems = 'flex-end';
  const saveBtn = document.createElement('button');
  saveBtn.type = 'button';
  saveBtn.className = 'btn btn-primary';
  saveBtn.textContent = 'Save';
  saveBtn.addEventListener('click', () => submitAnswer(ticket.id));
  btnWrap.appendChild(saveBtn);

  row.append(statusField, btnWrap);

  const errEl = document.createElement('div');
  errEl.id = `admin-form-error-${ticket.id}`;
  errEl.className = 'form-error';
  errEl.style.display = 'none';

  form.append(textField, row, errEl);
  wrap.append(heading, form);
  container.appendChild(wrap);
}

async function submitAnswer(id) {
  const answerText = document.getElementById(`answer-text-${id}`)?.value?.trim() ?? '';
  const status = document.getElementById(`answer-status-${id}`)?.value ?? 'open';
  const errEl = document.getElementById(`admin-form-error-${id}`);

  try {
    const updated = await TicketAPI.adminPatch(id, { answer_text: answerText || null, status });
    const local = allTickets.find(t => t.id === id);
    if (local) Object.assign(local, updated);
    renderStats();
    renderTable();
    closeDrawer();
    showToast('Ticket updated', 'success');
  } catch (err) {
    if (errEl) {
      errEl.textContent = err.message;
      errEl.style.display = 'block';
    }
  }
}

function openDrawer() {
  document.getElementById('drawer-backdrop').classList.add('open');
  document.getElementById('detail-drawer').classList.add('open');
  document.getElementById('detail-drawer').focus();
}

function closeDrawer() {
  document.getElementById('drawer-backdrop').classList.remove('open');
  document.getElementById('detail-drawer').classList.remove('open');
}

document.querySelectorAll('.auth-tab').forEach(btn => {
  btn.addEventListener('click', () => switchAuthTab(btn.dataset.tab));
});
document.getElementById('auth-form')?.addEventListener('submit', handleAuth);
document.getElementById('demo-mode-btn')?.addEventListener('click', enterDemoMode);
document.getElementById('logout-btn')?.addEventListener('click', handleLogout);
document.getElementById('refresh-tickets-btn')?.addEventListener('click', async () => {
  const btn = document.getElementById('refresh-tickets-btn');
  btn?.classList.remove('is-spinning');
  void btn?.offsetWidth;
  btn?.classList.add('is-spinning');
  await loadTickets();
  setTimeout(() => btn?.classList.remove('is-spinning'), 340);
});
document.querySelectorAll('#stats-row .stat-card').forEach(card => {
  card.addEventListener('click', () => {
    const statusSelect = document.getElementById('filter-status');
    const targetStatus = card.dataset.statusFilter ?? '';
    if (statusSelect) {
      statusSelect.value = statusSelect.value === targetStatus ? '' : targetStatus;
    }
    syncStatCardActive();
    renderTable();
  });
});
document.getElementById('search-input')?.addEventListener('input', renderTable);
document.getElementById('filter-status')?.addEventListener('change', () => {
  syncStatCardActive();
  renderTable();
});
document.getElementById('filter-team')?.addEventListener('change', renderTable);
document.getElementById('drawer-backdrop')?.addEventListener('click', closeDrawer);
document.getElementById('drawer-close-btn')?.addEventListener('click', closeDrawer);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeDrawer();
});

(async () => {
  try {
    currentUser = await AuthAPI.me();
    if (currentUser) {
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
