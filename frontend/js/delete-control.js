/**
 * delete-control.js — Tactile two-stage morphing delete button
 * Emil Kowalski × Impeccable (Operate mode)
 *
 * - Drawn SVG trash-can icon whose lid lifts on pointer-fine hover
 * - First click arms confirmation with a 4s linear clip-path countdown sweep
 * - Second click swaps to a fast 550ms spinner while deleting
 * - Optional animated Cancel chip (for drawers/panels)
 * - Pure DOM/SVG — zero innerHTML on user data, strict CSP safe
 */

const SVG_NS = 'http://www.w3.org/2000/svg';

function makeTrashSvg() {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('del-icon');

  // Lid group that lifts smoothly on hover / confirm
  const lid = document.createElementNS(SVG_NS, 'g');
  lid.classList.add('trash-lid');
  const lidBar = document.createElementNS(SVG_NS, 'path');
  lidBar.setAttribute('d', 'M3 6h18');
  const lidHandle = document.createElementNS(SVG_NS, 'path');
  lidHandle.setAttribute('d', 'M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2');
  lid.append(lidBar, lidHandle);

  // Can body
  const body = document.createElementNS(SVG_NS, 'path');
  body.setAttribute('d', 'M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6');
  const line1 = document.createElementNS(SVG_NS, 'line');
  line1.setAttribute('x1', '10'); line1.setAttribute('y1', '11');
  line1.setAttribute('x2', '10'); line1.setAttribute('y2', '17');
  const line2 = document.createElementNS(SVG_NS, 'line');
  line2.setAttribute('x1', '14'); line2.setAttribute('y1', '11');
  line2.setAttribute('x2', '14'); line2.setAttribute('y2', '17');

  svg.append(lid, body, line1, line2);
  return svg;
}

function makeSpinnerSvg() {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2.4');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('del-spinner');

  const track = document.createElementNS(SVG_NS, 'circle');
  track.setAttribute('cx', '12');
  track.setAttribute('cy', '12');
  track.setAttribute('r', '9');
  track.setAttribute('stroke-opacity', '0.25');

  const arc = document.createElementNS(SVG_NS, 'path');
  arc.setAttribute('d', 'M21 12a9 9 0 0 0-9-9');

  svg.append(track, arc);
  return svg;
}

/**
 * Create an interactive morphing delete control.
 * @param {object} opts
 * @param {string} [opts.idleLabel='Delete']
 * @param {string} [opts.confirmLabel='Confirm delete']
 * @param {string} [opts.deletingLabel='Deleting…']
 * @param {string} [opts.ariaLabel='Delete item']
 * @param {boolean} [opts.compact=false]
 * @param {boolean} [opts.showCancel=false]
 * @param {number} [opts.timeoutMs=4000]
 * @param {() => Promise<void>} opts.onConfirm
 * @returns {HTMLDivElement}
 */
export function createDeleteControl({
  idleLabel = 'Delete',
  confirmLabel = 'Confirm delete',
  deletingLabel = 'Deleting…',
  ariaLabel = 'Delete item',
  compact = false,
  showCancel = false,
  timeoutMs = 4000,
  onConfirm,
}) {
  const wrap = document.createElement('div');
  wrap.className = 'delete-action-group';

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = compact ? 'btn-delete-pill btn-delete-compact' : 'btn-delete-pill';
  btn.dataset.state = 'idle';
  btn.setAttribute('aria-label', ariaLabel);

  const sweep = document.createElement('span');
  sweep.className = 'del-sweep';
  sweep.setAttribute('aria-hidden', 'true');

  let iconEl = makeTrashSvg();
  const labelEl = document.createElement('span');
  labelEl.className = 'del-label';
  labelEl.textContent = idleLabel;

  btn.append(sweep, iconEl, labelEl);

  let cancelBtn = null;
  if (showCancel) {
    cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'btn-delete-cancel';
    cancelBtn.textContent = 'Cancel';
    cancelBtn.setAttribute('aria-hidden', 'true');
    cancelBtn.tabIndex = -1;
  }

  let state = 'idle'; // 'idle' | 'confirm' | 'deleting'
  let timerId = null;

  function clearTimer() {
    if (timerId !== null) {
      clearTimeout(timerId);
      timerId = null;
    }
  }

  function setIdle() {
    clearTimer();
    state = 'idle';
    btn.disabled = false;
    btn.dataset.state = 'idle';
    if (!iconEl.classList.contains('del-icon')) {
      const fresh = makeTrashSvg();
      iconEl.replaceWith(fresh);
      iconEl = fresh;
    }
    labelEl.textContent = idleLabel;
    if (cancelBtn) {
      cancelBtn.classList.remove('is-visible');
      cancelBtn.setAttribute('aria-hidden', 'true');
      cancelBtn.tabIndex = -1;
    }
  }

  function setConfirm() {
    clearTimer();
    state = 'confirm';
    btn.dataset.state = 'confirm';
    labelEl.textContent = confirmLabel;
    if (cancelBtn) {
      cancelBtn.classList.add('is-visible');
      cancelBtn.removeAttribute('aria-hidden');
      cancelBtn.tabIndex = 0;
    }
    timerId = setTimeout(() => {
      if (state === 'confirm') setIdle();
    }, timeoutMs);
  }

  function setDeleting() {
    clearTimer();
    state = 'deleting';
    btn.disabled = true;
    btn.dataset.state = 'deleting';
    const spin = makeSpinnerSvg();
    iconEl.replaceWith(spin);
    iconEl = spin;
    labelEl.textContent = deletingLabel;
    if (cancelBtn) {
      cancelBtn.classList.remove('is-visible');
      cancelBtn.setAttribute('aria-hidden', 'true');
      cancelBtn.tabIndex = -1;
    }
  }

  if (cancelBtn) {
    cancelBtn.addEventListener('click', e => {
      e.stopPropagation();
      setIdle();
    });
  }

  btn.addEventListener('click', async e => {
    e.stopPropagation();
    if (state === 'idle') {
      setConfirm();
      return;
    }
    if (state === 'confirm') {
      setDeleting();
      try {
        await onConfirm();
      } catch {
        setIdle();
      }
    }
  });

  // Escape key disarms an armed delete button
  btn.addEventListener('keydown', e => {
    if (e.key === 'Escape' && state === 'confirm') {
      e.stopPropagation();
      setIdle();
    }
  });

  wrap.appendChild(btn);
  if (cancelBtn) wrap.appendChild(cancelBtn);
  return wrap;
}
