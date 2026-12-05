import { TOOLTIP_TEXT_BY_ID, TOOLTIP_TEXT_BY_SELECTOR } from './ui_help.js';

// One tooltip for static and dynamically rendered controls, including dialogs.
export function initializeTooltips() {
  if (document.getElementById('ui-tooltip')) return;
  for (const [id, text] of Object.entries(TOOLTIP_TEXT_BY_ID)) {
    document.getElementById(id)?.setAttribute('data-tooltip', text);
  }
  // Replace native title bubbles so they do not compete with the shared tooltip.
  for (const element of document.querySelectorAll('[title]')) {
    const labelledControl = element.matches('label') && element.querySelector('[data-tooltip]');
    if (!labelledControl && !element.hasAttribute('data-tooltip')) element.dataset.tooltip = element.title;
    element.removeAttribute('title');
  }
  const tooltip = document.createElement('div');
  tooltip.id = 'ui-tooltip';
  tooltip.className = 'ui-tooltip';
  tooltip.setAttribute('role', 'tooltip');
  tooltip.hidden = true;
  const usesPopover = typeof tooltip.showPopover === 'function';
  if (usesPopover) tooltip.setAttribute('popover', 'manual');
  document.body.append(tooltip);

  let hoverTarget = null, focusTarget = null, activeTarget = null;
  let dismissedTarget = null, pointerOverTooltip = false, timer = null;
  let keyboardNavigation = false;

  function resolveTarget(node) {
    if (!(node instanceof Element) || tooltip.contains(node)) return null;
    const annotated = node.closest('[data-tooltip]');
    if (annotated) return annotated;
    const labelled = node.closest('label')?.querySelector('[data-tooltip]');
    if (labelled) return labelled;
    for (const [selector, text] of TOOLTIP_TEXT_BY_SELECTOR) {
      const element = node.closest(selector);
      if (element) {
        element.dataset.tooltip = text;
        return element;
      }
    }
    return null;
  }

  function setDescription(element, add) {
    const ids = new Set((element.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean));
    if (add) ids.add(tooltip.id); else ids.delete(tooltip.id);
    if (ids.size) element.setAttribute('aria-describedby', [...ids].join(' '));
    else element.removeAttribute('aria-describedby');
  }

  function hide() {
    clearTimeout(timer);
    if (activeTarget) setDescription(activeTarget, false);
    if (usesPopover && tooltip.matches(':popover-open')) tooltip.hidePopover();
    tooltip.hidden = true;
    activeTarget = null;
    pointerOverTooltip = false;
  }

  function position() {
    if (!activeTarget?.isConnected) return hide();
    const anchor = activeTarget.getBoundingClientRect();
    const bounds = tooltip.getBoundingClientRect();
    const margin = 12, gap = 9;
    let left = anchor.left + (anchor.width - bounds.width) / 2;
    let top = anchor.top - bounds.height - gap;
    if (top < margin) top = anchor.bottom + gap;
    left = Math.max(margin, Math.min(left, innerWidth - bounds.width - margin));
    top = Math.max(margin, Math.min(top, innerHeight - bounds.height - margin));
    tooltip.style.left = `${Math.round(left)}px`;
    tooltip.style.top = `${Math.round(top)}px`;
  }

  function show(target) {
    if (!target.isConnected || !target.getClientRects().length) return;
    hide();
    activeTarget = target;
    // Keep the description inside the active modal's accessible subtree.
    (target.closest('dialog[open]') || document.body).append(tooltip);
    tooltip.textContent = target.dataset.tooltip;
    tooltip.hidden = false;
    if (usesPopover) tooltip.showPopover();
    setDescription(target, true);
    position();
  }

  function update(immediate = false) {
    clearTimeout(timer);
    if (pointerOverTooltip && activeTarget) return;
    const target = hoverTarget || focusTarget;
    if (dismissedTarget && target !== dismissedTarget) dismissedTarget = null;
    if (!target || target === dismissedTarget) {
      timer = setTimeout(hide, 100);
    } else if (target !== activeTarget) {
      hide();
      timer = setTimeout(() => show(target), immediate ? 0 : 400);
    }
  }

  document.addEventListener('pointerover', event => {
    if (tooltip.contains(event.target)) { pointerOverTooltip = true; clearTimeout(timer); return; }
    hoverTarget = resolveTarget(event.target);
    update();
  }, true);
  document.addEventListener('pointerout', event => {
    if (tooltip.contains(event.relatedTarget)) return;
    if (tooltip.contains(event.target)) pointerOverTooltip = false;
    hoverTarget = resolveTarget(event.relatedTarget);
    update();
  }, true);
  document.addEventListener('focusin', event => {
    hoverTarget = null;
    focusTarget = keyboardNavigation ? resolveTarget(event.target) : null;
    update(true);
  });
  document.addEventListener('focusout', event => { focusTarget = resolveTarget(event.relatedTarget); update(true); });
  document.addEventListener('keydown', event => {
    if (event.key === 'Tab') keyboardNavigation = true;
    if (event.key === 'Escape' && activeTarget) {
      dismissedTarget = activeTarget;
      hide();
      event.preventDefault();
      event.stopPropagation();
    }
  }, true);
  document.addEventListener('pointerdown', () => {
    keyboardNavigation = false;
    dismissedTarget = activeTarget || hoverTarget;
    hide();
  }, true);
  const clearTargets = () => { hoverTarget = null; focusTarget = null; hide(); };
  window.addEventListener('blur', clearTargets);
  window.addEventListener('resize', clearTargets);
  document.addEventListener('scroll', clearTargets, true);
  document.addEventListener('close', clearTargets, true);
}

initializeTooltips();
