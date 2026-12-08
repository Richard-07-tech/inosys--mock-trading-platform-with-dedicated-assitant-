/**
 * voice-orb.js — Audio-reactive circular Voice Agent Orb (theme="circle")
 *
 * Inspired by orb-ui, built natively with Canvas 2D under strict CSP (zero React/CDN deps).
 * Spring-damped liquid circular core + breathing aura rings that react to live
 * microphone & agent audio levels in Inocys's Obsidian, Warm Brass & Emerald palette.
 */

const PALETTES = {
  idle: {
    coreA: '#3f3f46',
    coreB: '#18181b',
    ring: 'rgba(161, 161, 170, 0.35)',
    glow: 'rgba(161, 161, 170, 0.14)',
  },
  connecting: {
    coreA: '#e2b772',
    coreB: '#8a6224',
    ring: 'rgba(212, 162, 89, 0.55)',
    glow: 'rgba(212, 162, 89, 0.22)',
  },
  listening: {
    coreA: '#34d399',
    coreB: '#065f46',
    ring: 'rgba(16, 185, 129, 0.62)',
    glow: 'rgba(16, 185, 129, 0.24)',
  },
  speaking: {
    coreA: '#f0c987',
    coreB: '#b8873d',
    ring: 'rgba(212, 162, 89, 0.78)',
    glow: 'rgba(212, 162, 89, 0.32)',
  },
  muted: {
    coreA: '#52525b',
    coreB: '#27272a',
    ring: 'rgba(113, 113, 122, 0.42)',
    glow: 'rgba(113, 113, 122, 0.12)',
  },
};

export class VoiceOrb {
  constructor(canvas, { size = 60 } = {}) {
    this._canvas = canvas;
    this._ctx = canvas?.getContext('2d') || null;
    this._size = size;
    this._state = 'idle';
    this._muted = false;
    this._targetVolume = 0;
    this._smoothVolume = 0;
    this._phase = 0;
    this._rafId = null;
    this._running = false;
    this._reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches ?? false;

    this._resize();
    this._drawFrame(0);
  }

  _resize() {
    if (!this._canvas || !this._ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    this._canvas.width = Math.round(this._size * dpr);
    this._canvas.height = Math.round(this._size * dpr);
    this._canvas.style.width = `${this._size}px`;
    this._canvas.style.height = `${this._size}px`;
    this._ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  setState(state, { muted = false } = {}) {
    this._state = state || 'idle';
    this._muted = Boolean(muted);
    if (this._state === 'idle') {
      this._targetVolume = 0;
      this.stop();
      this._drawFrame(0);
    } else if (!this._reducedMotion) {
      this.start();
    } else {
      this._drawFrame(0);
    }
  }

  setVolume(level) {
    const v = Number.isFinite(level) ? Math.max(0, Math.min(1, level)) : 0;
    this._targetVolume = this._muted ? 0 : v;
  }

  start() {
    if (this._running || this._reducedMotion || !this._ctx) return;
    this._running = true;
    let lastTs = performance.now();
    const tick = (now) => {
      if (!this._running) return;
      const dt = Math.min(0.05, (now - lastTs) / 1000);
      lastTs = now;
      this._drawFrame(dt);
      this._rafId = requestAnimationFrame(tick);
    };
    this._rafId = requestAnimationFrame(tick);
  }

  stop() {
    this._running = false;
    if (this._rafId !== null) {
      cancelAnimationFrame(this._rafId);
      this._rafId = null;
    }
  }

  _drawFrame(dt) {
    const ctx = this._ctx;
    if (!ctx) return;

    const s = this._size;
    const cx = s / 2;
    const cy = s / 2;

    // Spring-damped smoothing toward live audio level
    const lerp = this._targetVolume > this._smoothVolume ? 0.24 : 0.12;
    this._smoothVolume += (this._targetVolume - this._smoothVolume) * lerp;
    const speed = this._state === 'speaking' ? 3.4 : (this._state === 'connecting' ? 2.2 : 1.5);
    this._phase += dt * speed;

    const key = this._muted && this._state !== 'idle' ? 'muted' : (PALETTES[this._state] ? this._state : 'idle');
    const pal = PALETTES[key];

    ctx.clearRect(0, 0, s, s);

    const breathe = this._reducedMotion ? 0 : Math.sin(this._phase) * 1.4;
    const volBoost = this._reducedMotion ? 0 : this._smoothVolume * 6.5;
    const coreR = Math.min(s * 0.31 + breathe * 0.45 + volBoost * 0.42, s * 0.39);

    // 1. Soft outer ambient glow
    const glowR = Math.min(s * 0.48, coreR + 8 + volBoost * 0.9);
    const glowGrad = ctx.createRadialGradient(cx, cy, coreR * 0.5, cx, cy, glowR);
    glowGrad.addColorStop(0, pal.glow);
    glowGrad.addColorStop(1, 'rgba(0, 0, 0, 0)');
    ctx.fillStyle = glowGrad;
    ctx.beginPath();
    ctx.arc(cx, cy, glowR, 0, Math.PI * 2);
    ctx.fill();

    // 2. Organic audio-reactive outer halo ring
    const ringR = coreR + 3.5 + volBoost * 0.65;
    ctx.strokeStyle = pal.ring;
    ctx.lineWidth = 1.4 + this._smoothVolume * 1.1;
    ctx.beginPath();
    const segments = 48;
    for (let i = 0; i <= segments; i++) {
      const a = (i / segments) * Math.PI * 2;
      const wobble = this._reducedMotion
        ? 0
        : (Math.sin(a * 3 + this._phase * 1.6) * 0.8 + Math.cos(a * 5 - this._phase * 1.1) * 0.5) *
          (0.6 + this._smoothVolume * 2.2);
      const r = ringR + wobble;
      const x = cx + Math.cos(a) * r;
      const y = cy + Math.sin(a) * r;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.closePath();
    ctx.stroke();

    // 3. Liquid radial gradient circular core (theme="circle")
    const offsetX = this._reducedMotion ? -coreR * 0.25 : Math.cos(this._phase * 0.7) * coreR * 0.22;
    const offsetY = this._reducedMotion ? -coreR * 0.25 : Math.sin(this._phase * 0.9) * coreR * 0.22;
    const coreGrad = ctx.createRadialGradient(
      cx + offsetX,
      cy + offsetY,
      coreR * 0.12,
      cx,
      cy,
      coreR,
    );
    coreGrad.addColorStop(0, pal.coreA);
    coreGrad.addColorStop(1, pal.coreB);

    ctx.fillStyle = coreGrad;
    ctx.beginPath();
    ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
    ctx.fill();

    // 4. Crisp specular highlight rim
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.18)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(cx, cy, coreR - 0.5, 0, Math.PI * 2);
    ctx.stroke();
  }
}
