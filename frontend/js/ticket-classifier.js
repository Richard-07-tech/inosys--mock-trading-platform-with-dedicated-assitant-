/**
 * ticket-classifier.js — Keyword-based team router (swappable interface)
 * Interface: classifyQuery(text: string) → { team: string, confidence: 'high'|'medium'|'low' }
 */

const RULES = [
  { team: 'Technical / Platform',  keywords: ['bug', 'error', 'login', 'api', 'crash', '404', 'down', 'broken', 'websocket', 'connection', 'blank', 'failed', 'timeout', 'issue'] },
  { team: 'Trading Support',       keywords: ['order', 'deposit', 'withdraw', 'trade', 'position', 'balance', 'fill', 'slippage', 'liquidat', 'margin', 'execution', 'fee', 'fund'] },
  { team: 'Business / Sales',      keywords: ['pricing', 'plan', 'partner', 'onboard', 'enterprise', 'contract', 'invoice', 'billing', 'tier', 'upgrade', 'sales', 'quote'] },
  { team: 'Compliance / Legal',    keywords: ['kyc', 'verify', 'regulation', 'legal', 'compliance', 'security', 'suspicious', 'aml', 'hack', 'gdpr', 'mica', 'jurisdict', 'audit'] },
];

/**
 * @param {string} text
 * @returns {{ team: string, confidence: 'high'|'medium'|'low' }}
 */
export function classifyQuery(text) {
  const lower = text.toLowerCase();
  const scores = RULES.map(rule => ({
    team: rule.team,
    score: rule.keywords.reduce((acc, kw) => acc + (lower.includes(kw) ? 1 : 0), 0),
  }));
  scores.sort((a, b) => b.score - a.score);
  const top = scores[0];
  if (top.score === 0) return { team: 'Technical / Platform', confidence: 'low' };
  const confidence = top.score >= 2 ? 'high' : 'medium';
  return { team: top.team, confidence };
}

// Team display colours (CSS var names from design-system)
export const TEAM_META = {
  'Technical / Platform': { short: 'Tech', icon: '⚙' },
  'Trading Support':      { short: 'Trade', icon: '📊' },
  'Business / Sales':     { short: 'Sales', icon: '💼' },
  'Compliance / Legal':   { short: 'Legal', icon: '⚖' },
};
