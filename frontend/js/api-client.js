/**
 * api-client.js — Typed HTTP client + mock adapter
 * All mutating requests include the CSRF double-submit token.
 */

// ── CSRF helper ──────────────────────────────────────────
function getCsrf() {
  return document.cookie.split('; ')
    .find(r => r.startsWith('csrf_token='))
    ?.split('=')[1] ?? '';
}

// Single-flight refresh promise so concurrent 401s never race and trigger reuse detection
let _refreshInFlight = null;

async function _trySilentRefresh() {
  if (!_refreshInFlight) {
    _refreshInFlight = fetch('/api/auth/refresh', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() },
      body: '{}',
    })
      .then(r => r.ok)
      .catch(() => false)
      .finally(() => { _refreshInFlight = null; });
  }
  return _refreshInFlight;
}

export async function apiFetch(url, opts = {}) {
  const isJson = !opts.formData;
  const doFetch = () => {
    const headers = {
      ...(isJson ? { 'Content-Type': 'application/json' } : {}),
      'X-CSRF-Token': getCsrf(),
      ...opts.headers,
    };
    return fetch(url, {
      credentials: 'same-origin',
      ...opts,
      headers,
      body: opts.formData ? opts.formData : (opts.body ? JSON.stringify(opts.body) : undefined),
    });
  };

  let res = await doFetch();
  if (res.status === 401 && !String(url).startsWith('/api/auth/') && !opts._retried) {
    const refreshed = await _trySilentRefresh();
    if (refreshed) {
      res = await doFetch();
    }
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    if ((res.status === 401 || res.status === 403) && !String(url).startsWith('/api/auth/')) {
      window.dispatchEvent(new CustomEvent('vault:auth-error', {
        detail: { status: res.status, message: err.detail || res.statusText },
      }));
    }
    throw Object.assign(new Error(err.detail || res.statusText), { status: res.status, data: err });
  }
  const ct = res.headers.get('Content-Type') || '';
  if (ct.includes('application/json')) return res.json();
  return res;
}

// ── Mock data (import inline) ─────────────────────────────
let _mockMode = false;
export function setMockMode(v) { _mockMode = v; }
export function isMockMode()   { return _mockMode; }

// ── Auth API ──────────────────────────────────────────────
export const AuthAPI = {
  async me() {
    if (_mockMode) return _mockMe;
    return apiFetch('/api/auth/me');
  },
  async login(username, password) {
    if (_mockMode) {
      _mockMe = { id: 1, username, role: username === 'tech' ? 'tech' : 'user' };
      return _mockMe;
    }
    return apiFetch('/api/auth/login', { method: 'POST', body: { username, password } });
  },
  async register(username, password) {
    if (_mockMode) {
      _mockMe = { id: Date.now(), username, role: 'user' };
      return _mockMe;
    }
    return apiFetch('/api/auth/register', { method: 'POST', body: { username, password } });
  },
  async logout() {
    _mockMe = null;
    if (!_mockMode) return apiFetch('/api/auth/logout', { method: 'POST' });
  },
  async refresh() {
    if (_mockMode) return _mockMe;
    return apiFetch('/api/auth/refresh', { method: 'POST', body: {} });
  },
  async changePassword(current_password, new_password) {
    if (_mockMode) return _mockMe;
    return apiFetch('/api/auth/change-password', {
      method: 'POST',
      body: { current_password, new_password },
    });
  },
};

let _mockMe = null;

// ── Ticket API ────────────────────────────────────────────
export const TicketAPI = {
  async mine() {
    if (_mockMode) {
      const tickets = getMockTickets().filter(t => t.user_id === 1);
      const unread = tickets.filter(t => !t.user_seen && t.status === 'answered').length;
      return { unread_count: unread, tickets };
    }
    return apiFetch('/api/tickets/mine');
  },
  async get(id) {
    if (_mockMode) {
      const t = getMockTickets().find(t => t.id === id);
      if (t) t.user_seen = true;
      return t;
    }
    return apiFetch(`/api/tickets/${id}`);
  },
  async create(query_text, reason = '') {
    if (_mockMode) {
      const t = makeMockTicket({ query_text, reason, status: 'open', user_id: 1 });
      _extraTickets.push(t);
      return t;
    }
    return apiFetch('/api/tickets', { method: 'POST', body: { query_text, reason } });
  },
  async remove(id) {
    if (_mockMode) {
      const idx = _extraTickets.findIndex(t => t.id === id);
      if (idx >= 0) _extraTickets.splice(idx, 1);
      const mIdx = MOCK_TICKETS.findIndex(t => t.id === id);
      if (mIdx >= 0) MOCK_TICKETS.splice(mIdx, 1);
      return { deleted: true, ticket_id: id };
    }
    return apiFetch(`/api/tickets/${id}`, { method: 'DELETE' });
  },

  // Admin
  async adminAll(status = '') {
    if (_mockMode) {
      const all = getMockTickets();
      return status ? all.filter(t => t.status === status) : all;
    }
    const qs = status ? `?status=${status}` : '';
    return apiFetch(`/api/admin/tickets${qs}`);
  },
  async adminGet(id) {
    if (_mockMode) return getMockTickets().find(t => t.id === id);
    return apiFetch(`/api/admin/tickets/${id}`);
  },
  async adminPatch(id, data) {
    if (_mockMode) {
      const t = getMockTickets().find(t => t.id === id);
      if (t) Object.assign(t, data, { answered_at: data.status === 'answered' ? new Date().toISOString() : t.answered_at });
      return t;
    }
    return apiFetch(`/api/admin/tickets/${id}`, { method: 'PATCH', body: data });
  },
  async adminRemove(id) {
    if (_mockMode) {
      const idx = _extraTickets.findIndex(t => t.id === id);
      if (idx >= 0) _extraTickets.splice(idx, 1);
      const mIdx = MOCK_TICKETS.findIndex(t => t.id === id);
      if (mIdx >= 0) MOCK_TICKETS.splice(mIdx, 1);
      return { deleted: true, ticket_id: id };
    }
    return apiFetch(`/api/admin/tickets/${id}`, { method: 'DELETE' });
  },
  async history(id) {
    if (_mockMode) return [];
    return apiFetch(`/api/admin/tickets/${id}/history`);
  },
};

// ── Mock ticket store ─────────────────────────────────────
let _extraTickets = [];

function getMockTickets() { return [...MOCK_TICKETS, ..._extraTickets]; }

function makeMockTicket(overrides) {
  const id = 100 + _extraTickets.length + 1;
  return {
    id,
    user_id: 1,
    query_text: 'Sample query text',
    reason: 'User submitted query',
    status: 'open',
    answer_text: null,
    answered_by: null,
    created_at: new Date().toISOString(),
    answered_at: null,
    user_seen: false,
    ...overrides,
  };
}

const MOCK_TICKETS = [
  { id:1,  user_id:1, query_text:'My API key stopped working after the last platform update', reason:'Platform API key authentication failing after update', status:'open',        answer_text:null, answered_by:null, created_at:'2026-11-28T09:14:00Z', answered_at:null,                  user_seen:false },
  { id:2,  user_id:1, query_text:'I cannot withdraw my USDT — it says pending for 3 days',   reason:'Withdrawal processing delay exceeding 72 hours',      status:'in_progress', answer_text:null, answered_by:'TradingSupport-01', created_at:'2026-11-27T14:22:00Z', answered_at:null,                  user_seen:false },
  { id:3,  user_id:1, query_text:'What enterprise pricing tiers are available for the pro plan?', reason:'Enterprise plan pricing inquiry',                  status:'answered',    answer_text:'We offer three enterprise tiers: Starter (up to 10 seats), Growth (up to 50 seats), and Enterprise (unlimited). Please contact our sales team at sales@vault.io for a custom quote tailored to your volume.', answered_by:'BusinessTeam-02', created_at:'2026-11-26T11:05:00Z', answered_at:'2026-11-26T16:40:00Z', user_seen:false },
  { id:4,  user_id:2, query_text:'KYC verification stuck — uploaded documents 5 days ago',    reason:'KYC verification processing delay',                    status:'in_progress', answer_text:null, answered_by:'Compliance-01', created_at:'2026-11-25T08:30:00Z', answered_at:null,                  user_seen:true  },
  { id:5,  user_id:2, query_text:'404 error on the trading dashboard — markets tab is broken', reason:'Trading dashboard 404 error on markets tab',          status:'open',        answer_text:null, answered_by:null, created_at:'2026-11-28T16:48:00Z', answered_at:null,                  user_seen:false },
  { id:6,  user_id:3, query_text:'BTC/USDT order filled at wrong price — slippage over 2%',   reason:'Order execution price deviation beyond tolerance',    status:'answered',    answer_text:'We investigated your BTC/USDT order #8821344. The fill price of $96,241 was within market conditions at the time of execution (spread was 0.18%). A slippage protection feature is available in Account Settings — we recommend enabling it.', answered_by:'TradingSupport-03', created_at:'2026-11-24T10:15:00Z', answered_at:'2026-11-25T09:05:00Z', user_seen:true  },
  { id:7,  user_id:3, query_text:'Login page shows blank white screen on Firefox 128',         reason:'Login page rendering failure on Firefox',             status:'open',        answer_text:null, answered_by:null, created_at:'2026-11-28T07:12:00Z', answered_at:null,                  user_seen:false },
  { id:8,  user_id:4, query_text:'Need regulatory compliance documents for my jurisdiction',   reason:'Regulatory documentation request',                    status:'answered',    answer_text:'Compliance documentation for your jurisdiction (EU MiCA) is available in the Compliance Center under Account → Documents. If you require additional certifications, please email legal@vault.io with your specific request.', answered_by:'Compliance-02', created_at:'2026-11-23T13:00:00Z', answered_at:'2026-11-24T10:30:00Z', user_seen:true  },
  { id:9,  user_id:4, query_text:'ETH deposit not credited after 25 confirmations',            reason:'ETH deposit confirmation delay',                      status:'in_progress', answer_text:null, answered_by:'TradingSupport-01', created_at:'2026-11-27T19:30:00Z', answered_at:null,                  user_seen:true  },
  { id:10, user_id:5, query_text:'Partnership inquiry for institutional liquidity provision',  reason:'Institutional partnership and liquidity inquiry',      status:'open',        answer_text:null, answered_by:null, created_at:'2026-11-28T12:00:00Z', answered_at:null,                  user_seen:false },
  { id:11, user_id:5, query_text:'Suspicious login from unknown IP — account security concern','reason':'Suspicious account access security alert',          status:'answered',    answer_text:'We detected and blocked a login attempt from IP 185.220.101.X (Tor exit node) on Nov 27 at 03:14 UTC. Your account was not compromised. We recommend enabling 2FA immediately in Security Settings. All active sessions have been invalidated.', answered_by:'Compliance-01', created_at:'2026-11-27T05:00:00Z', answered_at:'2026-11-27T06:15:00Z', user_seen:true  },
  { id:12, user_id:1, query_text:'WebSocket connection drops every 5 minutes in live trading',  reason:'WebSocket connection stability issue in live trading', status:'open',        answer_text:null, answered_by:null, created_at:'2026-11-29T10:22:00Z', answered_at:null,                  user_seen:false },
];

export { MOCK_TICKETS, getMockTickets };
