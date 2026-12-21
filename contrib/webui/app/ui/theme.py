"""Design system, Dark/Light CSS tokens, and reusable UI widgets for NiceGUI."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any, Callable

import redis.exceptions
from nicegui import ui

# Display all contextual help tooltips above the hovered field/pointer so they never cover UI controls below
ui.tooltip.default_props('anchor="top middle" self="bottom middle" offset=[0,10] delay=200')

GITHUB_OCTOCAT_SVG = (
    '<svg viewBox="0 0 16 16" width="15" height="15" fill="currentColor" aria-hidden="true">'
    '<path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 '
    '0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 '
    '1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 '
    '0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 '
    '2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 '
    '0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 '
    '8.013 0 0 0 16 8c0-4.42-3.58-8-8-8Z"/></svg>'
)

APP_CUSTOM_CSS = """
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');

:root {
  --nd-accent: #00a94f;
  --nd-accent-hover: #009142;
  --nd-accent-soft: rgba(0, 169, 79, 0.12);
  --nd-bg: #f4f6f9;
  --nd-surface: #ffffff;
  --nd-surface-alt: #f8fafc;
  --nd-border: #e2e8f0;
  --nd-text: #0f172a;
  --nd-muted: #64748b;
  --nd-header-bg: rgba(255, 255, 255, 0.92);
  --nd-sidebar-bg: #ffffff;
}

body.body--dark {
  --nd-accent: #10b981;
  --nd-accent-hover: #059669;
  --nd-accent-soft: rgba(16, 185, 129, 0.15);
  --nd-bg: #0b0f17;
  --nd-surface: #111827;
  --nd-surface-alt: #172033;
  --nd-border: rgba(148, 163, 184, 0.16);
  --nd-text: #f1f5f9;
  --nd-muted: #94a3b8;
  --nd-header-bg: rgba(15, 23, 42, 0.90);
  --nd-sidebar-bg: #0f172a;
}

html, body {
  height: 100%;
  overflow: hidden;
}

body {
  font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif !important;
  background-color: var(--nd-bg) !important;
  color: var(--nd-text) !important;
}

.font-mono, code, pre, .nicegui-codemirror {
  font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace !important;
}

.nd-header {
  background: var(--nd-header-bg) !important;
  backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--nd-border) !important;
  color: var(--nd-text) !important;
}

.nd-sidebar {
  background: var(--nd-sidebar-bg) !important;
  border-right: 1px solid var(--nd-border) !important;
}

.q-page {
  height: calc(100vh - 3.5rem) !important;
  min-height: 0 !important;
  max-height: calc(100vh - 3.5rem) !important;
  overflow: hidden !important;
}

.nicegui-content {
  padding: 0 !important;
  gap: 0 !important;
  width: 100% !important;
  height: 100% !important;
  overflow: hidden !important;
}

.nd-workspace-splitter {
  width: 100% !important;
  height: calc(100vh - 3.5rem) !important;
  background: var(--nd-bg) !important;
}

.nd-workspace-splitter > .q-splitter__before {
  height: 100% !important;
  overflow-y: auto !important;
  overflow-x: hidden !important;
  background: var(--nd-surface) !important;
}

.nd-workspace-splitter > .q-splitter__after {
  height: 100% !important;
  overflow-y: auto !important;
  overflow-x: hidden !important;
  background: var(--nd-bg) !important;
}

.nd-workspace-splitter > .q-splitter__separator {
  width: 5px !important;
  background-color: var(--nd-border) !important;
  cursor: col-resize !important;
  transition: background-color 0.14s ease;
}

.nd-workspace-splitter > .q-splitter__separator:hover,
.nd-workspace-splitter > .q-splitter__separator:active {
  background-color: var(--nd-accent) !important;
}

.nd-workspace-splitter.nd-saved-collapsed > .q-splitter__before,
.nd-workspace-splitter.nd-saved-collapsed > .q-splitter__separator {
  display: none !important;
}

.nd-workspace-splitter.nd-saved-collapsed > .q-splitter__after {
  flex: 1 1 100% !important;
  width: 100% !important;
}

.nd-saved-panel {
  width: 100%;
  min-height: 100%;
  background: var(--nd-surface) !important;
  display: flex;
  flex-direction: column;
}

.nd-saved-panel-header {
  position: sticky;
  top: 0;
  z-index: 5;
  background: var(--nd-surface) !important;
  border-bottom: 1px solid var(--nd-border) !important;
}

.nd-entries-search-group {
  border: 1px solid var(--nd-border) !important;
  border-radius: 6px !important;
  background: var(--nd-surface-alt) !important;
  height: 32px !important;
  min-height: 32px !important;
  padding: 0 6px 0 8px !important;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
}

.nd-entries-search-group:focus-within {
  border-color: var(--nd-accent) !important;
  box-shadow: 0 0 0 1px var(--nd-accent) !important;
}

.nd-entries-search .q-field__control,
.nd-entries-search .q-field__marginal {
  height: 30px !important;
  min-height: 30px !important;
}

.nd-entries-search .q-field__native {
  font-size: 0.78rem !important;
  padding-top: 0 !important;
  padding-bottom: 0 !important;
}

.nd-entries-filter-select .q-field__control,
.nd-entries-filter-select .q-field__marginal,
.nd-entries-filter-select .q-field__native {
  height: 30px !important;
  min-height: 30px !important;
  padding-top: 0 !important;
  padding-bottom: 0 !important;
}

.nd-entries-filter-select .q-field__native {
  font-size: 0.71rem !important;
  font-weight: 600 !important;
  line-height: 30px !important;
}

.nd-entries-filter-select .q-field__append {
  padding-left: 2px !important;
}

.nd-saved-item {
  background: var(--nd-surface-alt) !important;
  border: 1px solid var(--nd-border) !important;
  border-radius: 10px !important;
  transition: border-color 0.14s ease, box-shadow 0.14s ease, background-color 0.14s ease;
}

.nd-saved-item:hover {
  border-color: var(--nd-accent) !important;
}

.nd-saved-item-checked {
  border-color: rgba(14, 165, 233, 0.65) !important;
  background: rgba(14, 165, 233, 0.08) !important;
}

.nd-saved-item-active {
  background: var(--nd-accent-soft) !important;
  border: 1.5px solid var(--nd-accent) !important;
  box-shadow: 0 1px 4px rgba(0, 169, 79, 0.10) !important;
}

.nd-main-editor {
  width: 100%;
  min-width: 0;
  padding: 1.25rem 1.5rem;
  display: flex;
  flex-direction: column;
  gap: 1rem;
}

.nd-card {
  background: var(--nd-surface) !important;
  border: 1px solid var(--nd-border) !important;
  border-radius: 12px !important;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04) !important;
}

.nd-subcard {
  background: var(--nd-surface-alt) !important;
  border: 1px solid var(--nd-border) !important;
  border-radius: 10px !important;
}

.nd-muted {
  color: var(--nd-muted) !important;
}

.nd-section-label {
  font-size: 0.69rem;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--nd-muted);
  padding: 0.5rem 0.75rem 0.25rem 0.75rem;
}

.nd-nav-btn {
  width: 100%;
  border-radius: 8px !important;
  justify-content: flex-start !important;
  font-weight: 500 !important;
  font-size: 0.86rem !important;
  text-transform: none !important;
  padding: 6px 10px !important;
  color: var(--nd-muted) !important;
  transition: all 0.14s ease;
}

.nd-nav-btn .q-btn__content {
  width: 100% !important;
  display: flex !important;
  align-items: center !important;
  justify-content: flex-start !important;
}

.nd-nav-badges {
  margin-left: auto !important;
  display: inline-flex !important;
  align-items: center !important;
  gap: 4px !important;
  flex-shrink: 0 !important;
}

.nd-nav-badge,
.nd-nav-badge-pill {
  font-size: 0.68rem !important;
  font-weight: 700 !important;
  padding: 2px 7px !important;
  border-radius: 9999px !important;
}

.nd-nav-btn > .q-btn__content > .nd-nav-badge {
  margin-left: auto !important;
}

@layer theme {
  .nd-badge {
    font-weight: 600 !important;
    padding: 3px 8px !important;
    border-radius: 9999px !important;
    line-height: 1.25 !important;
    letter-spacing: 0.01em !important;
  }

  .nd-type-pill {
    font-size: 0.65rem !important;
    font-weight: 700 !important;
    padding: 2px 7px !important;
    border-radius: 9999px !important;
    line-height: 1.2 !important;
    white-space: nowrap !important;
  }

  /* Green badges: crisp white text on vibrant green in BOTH Light and Dark mode */
  .nd-badge-emerald,
  .q-badge.bg-primary,
  .q-badge.bg-positive {
    background-color: #008a40 !important;
    color: #ffffff !important;
    border: 1px solid #007535 !important;
  }

  body.body--dark .nd-badge-emerald,
  body.body--dark .q-badge.bg-primary,
  body.body--dark .q-badge.bg-positive {
    background-color: #059669 !important;
    color: #ffffff !important;
    border: 1px solid #10b981 !important;
  }

  /* Light Mode high-contrast non-green semantic badges */
  .nd-badge-sky {
    background-color: #e0f2fe !important;
    color: #075985 !important;
    border: 1px solid #7dd3fc !important;
  }

  .nd-badge-indigo {
    background-color: #e0e7ff !important;
    color: #3730a3 !important;
    border: 1px solid #818cf8 !important;
  }

  .nd-badge-amber {
    background-color: #fef3c7 !important;
    color: #92400e !important;
    border: 1px solid #fcd34d !important;
  }

  .nd-badge-red {
    background-color: #fee2e2 !important;
    color: #991b1b !important;
    border: 1px solid #fca5a5 !important;
  }

  .nd-badge-neutral {
    background-color: #e2e8f0 !important;
    color: #334155 !important;
    border: 1px solid #cbd5e1 !important;
  }

  /* Dark Mode high-contrast non-green semantic badges */
  body.body--dark .nd-badge-sky {
    background-color: rgba(14, 165, 233, 0.22) !important;
    color: #7dd3fc !important;
    border: 1px solid rgba(56, 189, 248, 0.45) !important;
  }

  body.body--dark .nd-badge-indigo {
    background-color: rgba(99, 102, 241, 0.26) !important;
    color: #c7d2fe !important;
    border: 1px solid rgba(129, 140, 248, 0.55) !important;
  }

  body.body--dark .nd-badge-amber {
    background-color: rgba(245, 158, 11, 0.22) !important;
    color: #fcd34d !important;
    border: 1px solid rgba(251, 191, 36, 0.45) !important;
  }

  body.body--dark .nd-badge-red {
    background-color: rgba(239, 68, 68, 0.22) !important;
    color: #fca5a5 !important;
    border: 1px solid rgba(248, 113, 113, 0.45) !important;
  }

  body.body--dark .nd-badge-neutral {
    background-color: rgba(148, 163, 184, 0.18) !important;
    color: #cbd5e1 !important;
    border: 1px solid rgba(148, 163, 184, 0.36) !important;
  }

  .q-tooltip {
    pointer-events: none !important;
    max-width: 350px !important;
    font-size: 0.75rem !important;
    line-height: 1.4 !important;
    padding: 7px 11px !important;
    border-radius: 8px !important;
    background-color: #0f172a !important;
    color: #f8fafc !important;
    border: 1px solid rgba(148, 163, 184, 0.28) !important;
    box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.35) !important;
  }

  body.body--dark .q-tooltip {
    background-color: #1e293b !important;
    color: #f1f5f9 !important;
    border: 1px solid rgba(148, 163, 184, 0.38) !important;
  }
}

.nd-nav-btn:hover {
  background: var(--nd-accent-soft) !important;
  color: var(--nd-text) !important;
}

.nd-nav-btn-active {
  background: var(--nd-accent-soft) !important;
  color: var(--nd-accent) !important;
  font-weight: 600 !important;
  box-shadow: inset 3px 0 0 var(--nd-accent);
}

.nd-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 9999px;
  font-size: 0.76rem;
  font-weight: 500;
  background: var(--nd-surface-alt);
  border: 1px solid var(--nd-border);
  color: var(--nd-text);
}

.nd-github-commit-reminder-btn {
  background-color: #4f46e5 !important;
  color: #ffffff !important;
  border: 1px solid #4338ca !important;
  border-radius: 9999px !important;
  font-size: 0.74rem !important;
  font-weight: 600 !important;
  padding: 3px 11px !important;
  box-shadow: 0 1px 4px rgba(79, 70, 229, 0.28) !important;
}

.nd-github-commit-reminder-btn:hover {
  background-color: #4338ca !important;
}

body.body--dark .nd-github-commit-reminder-btn {
  background-color: #6366f1 !important;
  color: #ffffff !important;
  border: 1px solid #818cf8 !important;
  box-shadow: 0 1px 6px rgba(99, 102, 241, 0.35) !important;
}

body.body--dark .nd-github-commit-reminder-btn:hover {
  background-color: #4f46e5 !important;
}

.nd-github-logo-svg {
  order: -1;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
  margin-right: 6px !important;
  line-height: 1 !important;
}

.nd-nav-github-svg {
  order: -1;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
  width: 22px !important;
  height: 22px !important;
  margin-right: 12px !important;
  flex-shrink: 0 !important;
  line-height: 1 !important;
  color: currentColor !important;
}

.nd-code-box {
  border: 1px solid var(--nd-border);
  border-radius: 10px;
  overflow: hidden;
}

.nd-code-box-resizable {
  border: 1px solid var(--nd-border);
  border-radius: 10px;
  overflow: hidden;
  resize: vertical;
  height: 260px;
  min-height: 140px;
  max-height: 78vh;
  padding-bottom: 6px;
}

.nd-code-box-resizable > .nicegui-codemirror,
.nd-code-box-resizable .cm-editor {
  height: 100% !important;
}

.nd-code-box-resizable .cm-scroller {
  overflow: auto !important;
}

.nd-saved-action-btn {
  width: 24px !important;
  height: 24px !important;
  min-width: 24px !important;
  min-height: 24px !important;
}

.q-field__control {
  border-radius: 8px !important;
}

/* Interactive Mermaid-like Deployment Layout Graph */
.nd-graph-splitter {
  width: 100% !important;
  height: auto !important;
}

.nd-graph-splitter > .q-splitter__before {
  overflow: hidden !important;
  display: flex !important;
  flex-direction: column !important;
  padding-bottom: 4px !important;
}

.nd-graph-splitter > .q-splitter__separator {
  height: 10px !important;
  background: transparent !important;
  cursor: row-resize !important;
  display: flex !important;
  align-items: center !important;
  justify-content: center !important;
  transition: background-color 0.14s ease;
}

.nd-graph-splitter > .q-splitter__separator:hover .nd-graph-split-grip,
.nd-graph-splitter > .q-splitter__separator:active .nd-graph-split-grip {
  background-color: var(--nd-accent) !important;
}

.nd-graph-splitter > .q-splitter__after {
  overflow: visible !important;
  padding-top: 6px !important;
}

.nd-graph-card {
  height: 100% !important;
  display: flex !important;
  flex-direction: column !important;
}

.nd-graph-viewport {
  position: relative;
  width: 100%;
  flex: 1 1 auto;
  height: 100%;
  min-height: 180px;
  overflow: hidden;
  border-radius: 10px;
  border: 1px solid var(--nd-border);
  background-color: var(--nd-surface-alt);
  background-image: radial-gradient(rgba(148, 163, 184, 0.34) 1px, transparent 1px);
  background-size: 18px 18px;
  cursor: grab;
  user-select: none;
  touch-action: none;
}

body.body--dark .nd-graph-viewport {
  background-image: radial-gradient(rgba(148, 163, 184, 0.18) 1px, transparent 1px);
}

.nd-graph-viewport.nd-graph-panning {
  cursor: grabbing !important;
}

.nd-graph-stage {
  position: absolute;
  top: 0;
  left: 0;
  transform-origin: 0 0;
  will-change: transform;
}

.nd-graph-edges-layer {
  position: absolute;
  top: 0;
  left: 0;
  pointer-events: none;
  overflow: visible;
}

.nd-graph-node {
  position: absolute;
  border-radius: 10px;
  background: var(--nd-surface);
  border: 1.5px solid var(--nd-border);
  box-shadow: 0 3px 10px rgba(15, 23, 42, 0.08);
  padding: 8px 11px;
  cursor: pointer;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
  user-select: none;
}

body.body--dark .nd-graph-node {
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
}

.nd-graph-node:hover {
  border-color: var(--nd-accent);
  box-shadow: 0 6px 16px rgba(0, 169, 79, 0.16);
}

.nd-graph-node-root {
  border-width: 2px;
  border-color: var(--nd-accent);
  background: linear-gradient(135deg, var(--nd-surface) 0%, var(--nd-accent-soft) 100%);
}

.nd-graph-node-scope {
  border-color: rgba(14, 165, 233, 0.55);
}

.nd-graph-node-profile {
  border-color: rgba(16, 185, 129, 0.55);
}

.nd-graph-node-missing {
  border-style: dashed !important;
  border-width: 2px !important;
  border-color: #f59e0b !important;
  background: rgba(245, 158, 11, 0.08) !important;
}

.nd-graph-node-selected {
  border-color: var(--nd-accent) !important;
  box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.32), 0 8px 20px rgba(0, 169, 79, 0.20) !important;
}
"""

APP_GRAPH_INTERACTION_JS = r"""
(function() {
  if (window.__ndGraphInitialized) return;
  window.__ndGraphInitialized = true;

  function parseNum(val, fallback) {
    var v = parseFloat(val);
    return isNaN(v) ? fallback : v;
  }

  function syncDataset(vp, st) {
    vp.dataset.initScale = String(st.scale);
    vp.dataset.initTx = String(st.tx);
    vp.dataset.initTy = String(st.ty);
  }

  function emitViewportChanged(vp) {
    var st = ensureState(vp);
    syncDataset(vp, st);
    try {
      vp.dispatchEvent(new CustomEvent('nd_viewport_changed', {
        detail: {
          scale: Math.round(st.scale * 10000) / 10000,
          tx: Math.round(st.tx * 100) / 100,
          ty: Math.round(st.ty * 100) / 100
        }
      }));
    } catch (_err) {}
  }

  function ensureState(vp) {
    if (!vp._ndGraph) {
      vp._ndGraph = {
        scale: parseNum(vp.dataset.initScale, 1) || 1,
        tx: parseNum(vp.dataset.initTx, 24),
        ty: parseNum(vp.dataset.initTy, 20)
      };
    }
    return vp._ndGraph;
  }

  function applyTransform(vp) {
    var st = ensureState(vp);
    syncDataset(vp, st);
    var stage = vp.querySelector('.nd-graph-stage');
    if (stage) {
      stage.style.transform = 'translate(' + st.tx + 'px, ' + st.ty + 'px) scale(' + st.scale + ')';
    }
    var card = vp.closest('.nd-graph-card') || vp.parentElement;
    if (card) {
      var lbl = card.querySelector('.nd-graph-zoom-label');
      var zoomTxt = Math.round(st.scale * 100) + '%';
      if (lbl && lbl.textContent !== zoomTxt) {
        lbl.textContent = zoomTxt;
      }
    }
  }

  function recomputeEdges(vp, movedNodeId) {
    var dir = vp.dataset.layoutDir || 'lr';
    var paths = vp.querySelectorAll('path.nd-graph-edge-path');
    paths.forEach(function(p) {
      if (movedNodeId && p.dataset.from !== movedNodeId && p.dataset.to !== movedNodeId) return;
      var fromEl = vp.querySelector('[data-node-id="' + p.dataset.from + '"]');
      var toEl = vp.querySelector('[data-node-id="' + p.dataset.to + '"]');
      if (!fromEl || !toEl) return;
      var fx = parseNum(fromEl.dataset.x, 0);
      var fy = parseNum(fromEl.dataset.y, 0);
      var fw = parseNum(fromEl.dataset.w, fromEl.offsetWidth || 200);
      var fh = parseNum(fromEl.dataset.h, fromEl.offsetHeight || 64);
      var tx = parseNum(toEl.dataset.x, 0);
      var ty = parseNum(toEl.dataset.y, 0);
      var tw = parseNum(toEl.dataset.w, toEl.offsetWidth || 200);
      var th = parseNum(toEl.dataset.h, toEl.offsetHeight || 64);
      var x1, y1, x2, y2, d;
      if (dir === 'tb') {
        x1 = fx + fw / 2; y1 = fy + fh;
        x2 = tx + tw / 2; y2 = ty;
        var dy = Math.max(36, Math.abs(y2 - y1) * 0.48);
        d = 'M ' + x1 + ' ' + y1 + ' C ' + x1 + ' ' + (y1 + dy) + ', ' + x2 + ' ' + (y2 - dy) + ', ' + x2 + ' ' + y2;
      } else {
        x1 = fx + fw; y1 = fy + fh / 2;
        x2 = tx; y2 = ty + th / 2;
        var dx = Math.max(42, Math.abs(x2 - x1) * 0.48);
        d = 'M ' + x1 + ' ' + y1 + ' C ' + (x1 + dx) + ' ' + y1 + ', ' + (x2 - dx) + ' ' + y2 + ', ' + x2 + ' ' + y2;
      }
      p.setAttribute('d', d);
      var eid = p.dataset.edgeId;
      if (eid) {
        var pill = vp.querySelector('g.nd-graph-edge-pill[data-edge-id="' + eid + '"]');
        if (pill) {
          pill.setAttribute('transform', 'translate(' + (x1 + (x2 - x1) * 0.62) + ',' + (y1 + (y2 - y1) * 0.62) + ')');
        }
      }
    });
  }

  window.__ndGraphControl = function(vpId, action) {
    var vp = document.getElementById(vpId);
    if (!vp) return;
    var st = ensureState(vp);
    var rect = vp.getBoundingClientRect();
    var cx = rect.width / 2;
    var cy = rect.height / 2;
    if (action === 'zoom_in' || action === 'zoom_out') {
      var factor = action === 'zoom_in' ? 1.2 : (1 / 1.2);
      var ns = Math.min(2.8, Math.max(0.25, st.scale * factor));
      st.tx = cx - (cx - st.tx) * (ns / st.scale);
      st.ty = cy - (cy - st.ty) * (ns / st.scale);
      st.scale = ns;
    } else if (action === 'fit') {
      var gw = parseNum(vp.dataset.graphW, 800) || 800;
      var gh = parseNum(vp.dataset.graphH, 360) || 360;
      var pad = 32;
      var sx = (rect.width - pad * 2) / gw;
      var sy = (rect.height - pad * 2) / gh;
      var fitS = Math.min(1.15, Math.max(0.28, Math.min(sx, sy)));
      st.scale = fitS;
      st.tx = Math.max(18, (rect.width - gw * fitS) / 2);
      st.ty = Math.max(18, (rect.height - gh * fitS) / 2);
    }
    applyTransform(vp);
    emitViewportChanged(vp);
  };

  document.addEventListener('wheel', function(e) {
    var vp = e.target && e.target.closest ? e.target.closest('.nd-graph-viewport') : null;
    if (!vp) return;
    e.preventDefault();
    var st = ensureState(vp);
    var rect = vp.getBoundingClientRect();
    var mx = e.clientX - rect.left;
    var my = e.clientY - rect.top;
    var factor = e.deltaY < 0 ? 1.12 : (1 / 1.12);
    var ns = Math.min(2.8, Math.max(0.25, st.scale * factor));
    st.tx = mx - (mx - st.tx) * (ns / st.scale);
    st.ty = my - (my - st.ty) * (ns / st.scale);
    st.scale = ns;
    applyTransform(vp);
    if (vp._ndWheelTimer) clearTimeout(vp._ndWheelTimer);
    vp._ndWheelTimer = setTimeout(function() { emitViewportChanged(vp); }, 75);
  }, { passive: false });

  var activeDrag = null;

  document.addEventListener('pointerdown', function(e) {
    if (e.button !== 0) return;
    var vp = e.target && e.target.closest ? e.target.closest('.nd-graph-viewport') : null;
    if (!vp) return;
    var st = ensureState(vp);
    if (vp._ndWheelTimer) {
      clearTimeout(vp._ndWheelTimer);
      vp._ndWheelTimer = null;
      emitViewportChanged(vp);
    }
    var node = e.target.closest('.nd-graph-node');
    if (node && vp.contains(node)) {
      activeDrag = {
        kind: 'node',
        vp: vp,
        node: node,
        sx: e.clientX,
        sy: e.clientY,
        nx0: parseNum(node.dataset.x, 0),
        ny0: parseNum(node.dataset.y, 0),
        moved: false
      };
    } else {
      vp.classList.add('nd-graph-panning');
      activeDrag = {
        kind: 'pan',
        vp: vp,
        sx: e.clientX,
        sy: e.clientY,
        tx0: st.tx,
        ty0: st.ty,
        moved: false
      };
    }
  });

  document.addEventListener('pointermove', function(e) {
    if (!activeDrag) return;
    var dx = e.clientX - activeDrag.sx;
    var dy = e.clientY - activeDrag.sy;
    if (!activeDrag.moved && Math.hypot(dx, dy) > 4) {
      activeDrag.moved = true;
    }
    if (!activeDrag.moved) return;
    var st = ensureState(activeDrag.vp);
    if (activeDrag.kind === 'pan') {
      st.tx = activeDrag.tx0 + dx;
      st.ty = activeDrag.ty0 + dy;
      applyTransform(activeDrag.vp);
    } else if (activeDrag.kind === 'node') {
      var nx = Math.round(activeDrag.nx0 + dx / st.scale);
      var ny = Math.round(activeDrag.ny0 + dy / st.scale);
      activeDrag.node.dataset.x = String(nx);
      activeDrag.node.dataset.y = String(ny);
      activeDrag.node.style.left = nx + 'px';
      activeDrag.node.style.top = ny + 'px';
      recomputeEdges(activeDrag.vp, activeDrag.node.dataset.nodeId || '');
    }
  });

  function finishDrag() {
    if (!activeDrag) return;
    if (activeDrag.kind === 'pan') {
      activeDrag.vp.classList.remove('nd-graph-panning');
      if (activeDrag.moved) {
        emitViewportChanged(activeDrag.vp);
      }
    } else if (activeDrag.kind === 'node' && activeDrag.moved) {
      activeDrag.node.dataset.suppressClickUntil = String(Date.now() + 200);
      try {
        activeDrag.vp.dispatchEvent(new CustomEvent('nd_node_moved', {
          detail: {
            id: activeDrag.node.dataset.nodeId || '',
            x: parseNum(activeDrag.node.dataset.x, 0),
            y: parseNum(activeDrag.node.dataset.y, 0)
          }
        }));
      } catch (_err) {}
    }
    activeDrag = null;
  }

  document.addEventListener('pointerup', finishDrag);
  document.addEventListener('pointercancel', finishDrag);

  document.addEventListener('click', function(e) {
    var node = e.target && e.target.closest ? e.target.closest('.nd-graph-node') : null;
    if (node && Date.now() < Number(node.dataset.suppressClickUntil || '0')) {
      e.stopPropagation();
      e.preventDefault();
    }
  }, true);
})();
"""


APP_CLIPBOARD_JS = r"""
(function() {
  if (window.__ndClipboardControllerInstalled) return;
  window.__ndClipboardControllerInstalled = true;

  window.__ndFallbackCopyText = function(str) {
    var ta = document.createElement('textarea');
    ta.value = str;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '0';
    ta.style.left = '-9999px';
    ta.style.opacity = '0';
    var host = document.querySelector('.q-dialog__inner') || document.body;
    host.appendChild(ta);
    var prevFocus = document.activeElement;
    ta.focus({ preventScroll: true });
    ta.select();
    ta.setSelectionRange(0, str.length);
    var ok = false;
    try {
      ok = document.execCommand('copy');
    } catch (_err) {
      ok = false;
    }
    host.removeChild(ta);
    if (prevFocus && typeof prevFocus.focus === 'function') {
      try { prevFocus.focus({ preventScroll: true }); } catch (_e) {}
    }
    return ok;
  };

  window.__ndCopyText = function(text) {
    var str = String(text == null ? '' : text);
    var syncCopied = window.__ndFallbackCopyText(str);
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(str).catch(function() {
        if (!syncCopied) window.__ndFallbackCopyText(str);
      });
      return true;
    }
    return syncCopied;
  };

  document.addEventListener('click', function(e) {
    var target = e.target;
    if (!target || !target.closest) return;

    var directBtn = target.closest('[data-nd-copy]');
    if (directBtn) {
      var val = directBtn.getAttribute('data-nd-copy') || '';
      if (val) window.__ndCopyText(val);
      return;
    }

    var jsonBtn = target.closest('.nd-copy-json-btn');
    if (jsonBtn) {
      var card = jsonBtn.closest('.nd-live-json-card');
      var cmDom = card ? card.querySelector('.nicegui-codemirror') : null;
      var comp = (cmDom && typeof getElement === 'function') ? getElement(cmDom) : null;
      var txt = '';
      if (comp && comp.editor && comp.editor.state && comp.editor.state.doc) {
        txt = comp.editor.state.doc.toString();
      } else if (comp && typeof comp.value === 'string') {
        txt = comp.value;
      }
      if (txt) window.__ndCopyText(txt);
      return;
    }

    var epBtn = target.closest('.nd-copy-endpoint-btn');
    if (epBtn) {
      var epCard = epBtn.closest('.nd-live-json-card');
      var epLbl = epCard ? epCard.querySelector('.nd-endpoint-label') : null;
      if (epLbl && epLbl.textContent) {
        var epStr = epLbl.textContent.replace(/^GET\s+/i, '').trim();
        if (epStr) window.__ndCopyText(epStr);
      }
    }
  }, true);
})();
"""


def inject_theme() -> None:
    """Configure Quasar brand colors and inject Dark/Light CSS tokens, clipboard helper, and graph controller."""
    ui.colors(
        primary="#00a94f",
        secondary="#0ea5e9",
        accent="#10b981",
        positive="#10b981",
        negative="#ef4444",
        warning="#f59e0b",
        info="#3b82f6",
    )
    ui.add_head_html(f"<style>{APP_CUSTOM_CSS}</style>")
    ui.add_head_html(f"<script>{APP_CLIPBOARD_JS}</script>")
    ui.add_head_html(f"<script>{APP_GRAPH_INTERACTION_JS}</script>")


def cm_theme(is_dark: bool) -> str:
    """Return matching CodeMirror theme name for current dark/light mode."""
    return "githubDark" if is_dark else "githubLight"


def copy_to_clipboard(text: str, label: str = "Copied to clipboard") -> None:
    """Copy *text* to browser clipboard (supporting both HTTPS and HTTP origins) and display a sleek toast."""
    ui.run_javascript(f"window.__ndCopyText({json.dumps(str(text))})")
    ui.notify(label, type="positive", position="bottom-right", timeout=1800)


def download_json_file(filename: str, payload: dict[str, Any]) -> None:
    """Trigger browser download of formatted JSON."""
    raw = json.dumps(payload, indent=2).encode("utf-8")
    ui.download(raw, filename=filename, media_type="application/json")


def nd_badge(text: str, variant: str = "emerald", extra_classes: str = "text-xs") -> ui.badge:
    """Create a high-contrast semantic badge readable in both Light and Dark themes."""
    return ui.badge(text, color=None).classes(f"nd-badge nd-badge-{variant} {extra_classes}".strip())


def set_nd_badge_variant(badge: ui.badge, variant: str) -> None:
    """Switch semantic color variant on an existing ``nd_badge``."""
    for v in ("emerald", "sky", "indigo", "amber", "red", "neutral"):
        badge.classes(remove=f"nd-badge-{v}")
    badge.classes(add=f"nd-badge-{variant}")


def select_opts_with_value(options: list[str] | None, current_value: str | None) -> tuple[list[str], str | None]:
    """Ensure ``ui.select`` never raises ``ValueError`` when *current_value* is empty or custom-typed."""
    clean_opts = list(dict.fromkeys(str(o) for o in (options or []) if str(o)))
    val = str(current_value or "").strip()
    if not val:
        return clean_opts, None
    if val not in clean_opts:
        clean_opts.append(val)
    return clean_opts, val


def _coerce_uuid_map(source: Any) -> tuple[dict[str, str], dict[str, str]]:
    """Convert a ``{uuid: name}`` dict, list of profile records, or list of strings into ``(id_to_label, name_to_id)``."""
    id_to_label: dict[str, str] = {}
    name_to_id: dict[str, str] = {}
    if isinstance(source, dict):
        for k, v in source.items():
            ks = str(k or "").strip()
            vs = str(v or ks).strip()
            if ks:
                id_to_label[ks] = vs
                name_to_id[vs] = ks
    elif isinstance(source, Iterable) and not isinstance(source, (str, bytes)):
        for item in source:
            if isinstance(item, dict):
                rid = str(item.get("id") or "").strip()
                rname = str(item.get("name") or rid).strip()
                if rid:
                    id_to_label[rid] = rname
                    name_to_id[rname] = rid
            else:
                sval = str(item or "").strip()
                if sval:
                    id_to_label[sval] = sval
                    name_to_id[sval] = sval
    return id_to_label, name_to_id


def build_uuid_select_options(
    records: Any,
    current_value: str | None = "",
    empty_label: str | None = "(None)",
) -> tuple[dict[str, str], str | None]:
    """Build a ``{uuid: name}`` options mapping for ``ui.select`` and resolve *current_value* safely."""
    base_map, name_to_id = _coerce_uuid_map(records)
    opts: dict[str, str] = {}
    if empty_label is not None:
        opts[""] = empty_label
    opts.update(base_map)

    cur = str(current_value or "").strip()
    if not cur:
        return opts, ("" if empty_label is not None else None)
    if cur in opts:
        return opts, cur
    if cur in name_to_id:
        return opts, name_to_id[cur]
    short_missing = f"{cur[:8]}…" if len(cur) >= 32 else cur
    opts[cur] = f"(Missing: {short_missing})"
    return opts, cur


def build_uuid_multiselect_options(
    records: Any,
    current_values: Iterable[str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Build a ``{uuid: name}`` mapping and normalized UUID value list for ``ui.select(multiple=True)``."""
    opts, name_to_id = _coerce_uuid_map(records)
    resolved: list[str] = []
    for raw in current_values or []:
        val = str(raw or "").strip()
        if not val:
            continue
        if val in opts:
            resolved.append(val)
        elif val in name_to_id:
            resolved.append(name_to_id[val])
        else:
            short_missing = f"{val[:8]}…" if len(val) >= 32 else val
            opts[val] = f"(Missing: {short_missing})"
            resolved.append(val)
    return opts, list(dict.fromkeys(resolved))


def format_ui_error(exc: Exception) -> str:
    """Format validation vs. Redis connectivity errors clearly without misleading prefixes."""
    if isinstance(exc, redis.exceptions.RedisError):
        return f"Redis connectivity error: {exc}"
    raw = str(exc).strip()
    for prefix in ("Declaration validation errors: ", "Validation error: "):
        if raw.startswith(prefix):
            raw = raw[len(prefix) :]
    return f"Validation error: {raw}"


def render_tls_listener_fields(
    listen_dict: dict[str, Any],
    cert_names: Any,
    key_names: Any,
    mtls_names: Any,
    on_change: Callable[[], None],
) -> None:
    """Render a crash-proof TLS termination sub-panel bound to TLS & mTLS Profile UUIDs."""
    cur_ciphers = str(listen_dict.get("ciphers") or "")
    raw_protos = listen_dict.get("protocols")
    cur_protos = list(raw_protos) if isinstance(raw_protos, list) else ["TLSv1.2", "TLSv1.3"]
    listen_dict["protocols"] = cur_protos

    cert_opts, cur_cert = build_uuid_select_options(
        cert_names, listen_dict.get("certificate"), empty_label="(Select TLS Certificate *)"
    )
    listen_dict["certificate"] = cur_cert or ""

    key_opts, cur_key = build_uuid_select_options(
        key_names, listen_dict.get("key"), empty_label="(Select TLS Private Key *)"
    )
    listen_dict["key"] = cur_key or ""

    mtls_opts, cur_mtls = build_uuid_select_options(
        mtls_names, listen_dict.get("mtls_profile"), empty_label="(None)"
    )
    listen_dict["mtls_profile"] = cur_mtls or ""

    has_certs = len([k for k in cert_opts if k and not cert_opts[k].startswith("(Missing:")]) > 0
    has_keys = len([k for k in key_opts if k and not key_opts[k].startswith("(Missing:")]) > 0
    proto_choices = list(dict.fromkeys(["TLSv1", "TLSv1.1", "TLSv1.2", "TLSv1.3", *cur_protos]))

    with ui.column().classes("w-full nd-subcard p-3.5 gap-3"):
        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
            ui.label("TLS Termination Settings (Certificate, Key, Protocols & Ciphers)").classes(
                "text-xs font-bold uppercase tracking-wider text-emerald-500"
            )
            if not has_certs or not has_keys:
                ui.label("Create certificates & private keys under Profiles → TLS to select them below").classes(
                    "text-[11px] nd-muted"
                )

        with ui.row().classes("w-full gap-3 flex-wrap"):
            ui.select(
                options=cert_opts,
                label="TLS Certificate Name *",
                value=cur_cert or "",
                on_change=lambda e: (listen_dict.update({"certificate": e.value or ""}), on_change()),
            ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                "Select a TLS Certificate profile configured under Profiles -> TLS (referenced by UUID)."
            )
            ui.select(
                options=key_opts,
                label="TLS Private Key Name *",
                value=cur_key or "",
                on_change=lambda e: (listen_dict.update({"key": e.value or ""}), on_change()),
            ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                "Select the matching TLS Private Key profile configured under Profiles -> TLS (referenced by UUID)."
            )

        with ui.row().classes("w-full gap-3 flex-wrap items-center"):
            ui.select(
                options=proto_choices,
                label="TLS Protocols",
                multiple=True,
                value=cur_protos,
                on_change=lambda e: (listen_dict.update({"protocols": list(e.value or [])}), on_change()),
            ).props("outlined dense use-chips").classes("w-64").tooltip(
                "Enabled SSL/TLS protocol versions (`ssl_protocols`, e.g. TLSv1.2, TLSv1.3)."
            )
            ui.input(
                "SSL Ciphers (optional)",
                placeholder="HIGH:!aNULL:!MD5",
                value=cur_ciphers,
                on_change=lambda e: (listen_dict.update({"ciphers": e.value}), on_change()),
            ).props("outlined dense").classes("flex-1 min-w-[180px]").tooltip(
                "Optional OpenSSL cipher suite string (`ssl_ciphers`, e.g. HIGH:!aNULL:!MD5 or ECDHE-ECDSA-AES128-GCM-SHA256)."
            )
            ui.select(
                options=mtls_opts,
                label="Client mTLS Profile (optional)",
                value=cur_mtls or "",
                on_change=lambda e: (listen_dict.update({"mtls_profile": e.value or ""}), on_change()),
            ).props("outlined dense").classes("w-56").tooltip(
                "Optional Client mTLS Authentication profile from Redis verifying client certificates on TLS handshake."
            )


def render_njs_hooks_editor(
    hooks_list: list[dict[str, Any]],
    scope: str,
    njs_profile_names: Any,
    on_change: Callable[[], None],
    heading: str | None = None,
    add_label: str = "Add njs Hook",
) -> None:
    """Render an inline, non-flickering NGINX JavaScript (njs) hooks editor bound to njs Profile UUIDs."""
    is_loc = scope == "location"
    hook_type_opts: dict[str, str] = (
        {
            "js_content": "js_content (Response Handler)",
            "js_header_filter": "js_header_filter (Header Filter)",
            "js_body_filter": "js_body_filter (Body Filter)",
            "js_periodic": "js_periodic (Periodic Task)",
            "js_set": "js_set (Compute Variable)",
            "js_preload_object": "js_preload_object (Preload Object)",
        }
        if is_loc
        else {
            "js_set": "js_set (Compute Variable)",
            "js_preload_object": "js_preload_object (Preload Object)",
        }
    )
    default_type = "js_content" if is_loc else "js_set"
    default_fn = "njsSetContent" if is_loc else "njsSetVariable"
    default_var = "$locVarSetByNjs" if is_loc else f"${scope}VarSetByNjs"
    resolved_heading = heading or f"NGINX JavaScript (njs) Hooks ({scope.upper()} Scope)"
    njs_id_map, _ = _coerce_uuid_map(njs_profile_names)
    first_njs_id = next(iter(njs_id_map.keys()), "")

    outer = ui.column().classes("w-full gap-2")

    def _default_hook_entry() -> dict[str, Any]:
        return {
            "type": default_type,
            "profile": first_njs_id,
            "function": default_fn,
            "variable": default_var,
            "preload_file": "",
            "buffer_type": "",
            "interval": "5s",
            "jitter": 0,
            "worker_affinity": "",
        }

    def _normalize_hook(h: dict[str, Any]) -> None:
        nested = h.get("hook") if isinstance(h.get("hook"), dict) else {}
        if "type" not in h:
            h["type"] = str(nested.get("type") or default_type)
        if h["type"] not in hook_type_opts:
            h["type"] = default_type
        h.setdefault("profile", "")
        h.setdefault("function", default_fn)
        h.setdefault("variable", str((nested.get("js_set") or {}).get("variable") or default_var))
        h.setdefault("preload_file", str((nested.get("js_preload_object") or {}).get("file") or ""))
        h.setdefault("buffer_type", str((nested.get("js_body_filter") or {}).get("buffer_type") or ""))
        h.setdefault("interval", str((nested.get("js_periodic") or {}).get("interval") or "5s"))
        h.setdefault("jitter", int((nested.get("js_periodic") or {}).get("jitter") or 0))
        h.setdefault("worker_affinity", str((nested.get("js_periodic") or {}).get("worker_affinity") or ""))

    def _render_inner() -> None:
        outer.clear()
        with outer:
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                ui.label(resolved_heading).classes("text-xs font-semibold")
                with ui.row().classes("items-center gap-2"):
                    if not njs_id_map:
                        ui.label("Create an njs module under Profiles → NGINX JavaScript first").classes(
                            "text-[11px] nd-muted"
                        )
                    ui.button(
                        add_label,
                        icon="add",
                        on_click=lambda: (
                            hooks_list.append(_default_hook_entry()),
                            _render_inner(),
                            on_change(),
                        ),
                    ).props("outline dense no-caps size=xs").tooltip(
                        f"Attach an NGINX JavaScript (njs) hook at {scope} scope."
                    )

            for idx, hook_item in enumerate(hooks_list):
                _normalize_hook(hook_item)
                htype = str(hook_item.get("type") or default_type)
                prof_opts, prof_val = build_uuid_select_options(
                    njs_id_map, hook_item.get("profile", ""), empty_label="(Select njs Profile *)"
                )
                hook_item["profile"] = prof_val or ""

                with ui.column().classes("w-full border border-slate-500/20 rounded-lg p-2.5 gap-2"):
                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                        ui.select(
                            options=hook_type_opts,
                            label="njs Hook Type *",
                            value=htype,
                            on_change=lambda e, h=hook_item: (
                                h.pop("hook", None),
                                h.update({"type": e.value or default_type}),
                                _render_inner(),
                                on_change(),
                            ),
                        ).props("outlined dense").classes("w-56").tooltip(
                            "NGINX ngx_http_js_module directive bound at this configuration scope."
                        )
                        ui.select(
                            options=prof_opts,
                            label="njs Profile (Redis) *",
                            value=prof_val or "",
                            on_change=lambda e, h=hook_item: (
                                h.update({"profile": e.value or ""}),
                                on_change(),
                            ),
                        ).props("outlined dense").classes("flex-1 min-w-[170px]").tooltip(
                            "Reusable NGINX JavaScript profile stored in Redis under Profiles -> NGINX JavaScript."
                        )
                        ui.input(
                            "Exported JS Function *",
                            placeholder=default_fn,
                            value=hook_item.get("function", ""),
                            on_change=lambda e, h=hook_item: (
                                h.update({"function": e.value}),
                                on_change(),
                            ),
                        ).props("outlined dense").classes("w-48").tooltip(
                            "Exported function or object identifier from 'export default { ... }' in the selected njs module."
                        )
                        ui.button(
                            icon="delete_outline",
                            on_click=lambda _, i=idx: (
                                hooks_list.pop(i),
                                _render_inner(),
                                on_change(),
                            ),
                        ).props("flat dense round size=sm color=negative").tooltip("Remove njs hook")

                    if htype == "js_set":
                        ui.input(
                            "NGINX Variable Name * (js_set)",
                            placeholder="$serverVarSetByNjs",
                            value=hook_item.get("variable", ""),
                            on_change=lambda e, h=hook_item: (
                                h.pop("hook", None),
                                h.update({"variable": e.value}),
                                on_change(),
                            ),
                        ).props("outlined dense").classes("w-full").tooltip(
                            "NGINX variable computed dynamically by this JavaScript function (e.g. $httpVarSetByNjs, $serverVarSetByNjs)."
                        )
                    elif htype == "js_preload_object":
                        ui.input(
                            "Preload JSON File Path (js_preload_object)",
                            placeholder="/etc/nginx/conf.d/preload_data.json",
                            value=hook_item.get("preload_file", ""),
                            on_change=lambda e, h=hook_item: (
                                h.pop("hook", None),
                                h.update({"preload_file": e.value}),
                                on_change(),
                            ),
                        ).props("outlined dense").classes("w-full").tooltip(
                            "Path to an immutable JSON file preloaded into njs memory at configuration load time."
                        )
                    elif htype == "js_body_filter":
                        ui.select(
                            options={"": "(Default)", "string": "string", "buffer": "buffer"},
                            label="Body Filter Buffer Type",
                            value=hook_item.get("buffer_type", "") if hook_item.get("buffer_type", "") in ("", "string", "buffer") else "",
                            on_change=lambda e, h=hook_item: (
                                h.pop("hook", None),
                                h.update({"buffer_type": e.value or ""}),
                                on_change(),
                            ),
                        ).props("outlined dense").classes("w-56").tooltip(
                            "Optional chunk data type passed to the js_body_filter function ('string' or 'buffer')."
                        )
                    elif htype == "js_periodic":
                        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                            ui.input(
                                "Interval (e.g. 5s, 1m)",
                                placeholder="5s",
                                value=hook_item.get("interval", ""),
                                on_change=lambda e, h=hook_item: (
                                    h.pop("hook", None),
                                    h.update({"interval": e.value}),
                                    on_change(),
                                ),
                            ).props("outlined dense").classes("w-40").tooltip(
                                "Execution interval between periodic JavaScript invocations (e.g. 5s, 30s, 1m)."
                            )
                            ui.number(
                                "Jitter",
                                min=0,
                                value=int(hook_item.get("jitter") or 0),
                                on_change=lambda e, h=hook_item: (
                                    h.pop("hook", None),
                                    h.update({"jitter": int(e.value or 0)}),
                                    on_change(),
                                ),
                            ).props("outlined dense").classes("w-28").tooltip(
                                "Maximum random delay added to periodic runs to avoid thundering-herd spikes (0 disables jitter)."
                            )
                            ui.input(
                                "Worker Affinity Mask (optional)",
                                placeholder="0101",
                                value=hook_item.get("worker_affinity", ""),
                                on_change=lambda e, h=hook_item: (
                                    h.pop("hook", None),
                                    h.update({"worker_affinity": e.value}),
                                    on_change(),
                                ),
                            ).props("outlined dense").classes("flex-1 min-w-[160px]").tooltip(
                                "Optional binary worker mask restricting which NGINX worker processes execute js_periodic (e.g. 0101)."
                            )

    _render_inner()


def confirm_delete_dialog(
    kind_label: str,
    item_name: str,
    on_confirm: Callable[[], Any],
) -> None:
    """Open a modal confirmation popup before deleting a persisted object from Redis."""
    with ui.dialog() as dialog, ui.card().classes("nd-card w-[420px] max-w-[92vw] p-5 gap-3"):
        with ui.row().classes("w-full items-center gap-2.5"):
            with ui.element("div").classes(
                "w-9 h-9 rounded-lg flex items-center justify-center bg-red-500/15 text-red-500"
            ):
                ui.icon("warning_amber", size="20px")
            with ui.column().classes("gap-0"):
                ui.label("Confirm Deletion").classes("text-base font-bold")
                ui.label("This permanently removes the saved object from Redis.").classes("text-xs nd-muted")

        ui.label(f"Are you sure you want to delete {kind_label} '{item_name}'?").classes(
            "text-sm py-1 break-words"
        )

        def _confirm() -> None:
            dialog.close()
            on_confirm()

        with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
            ui.button("Cancel", on_click=dialog.close).props("outline dense no-caps").classes("px-3")
            ui.button(
                "Delete",
                icon="delete_forever",
                on_click=_confirm,
            ).props("unelevated dense no-caps color=negative").classes("px-3")

    dialog.open()


def confirm_mass_delete_dialog(
    entries_to_delete: list[dict[str, Any]],
    on_confirm: Callable[[], Any],
) -> None:
    """Open a modal confirmation popup before deleting multiple selected entries from Redis."""
    count = len(entries_to_delete)
    noun = "entry" if count == 1 else "entries"
    with ui.dialog().classes("nd-mass-delete-modal") as dialog, ui.card().classes(
        "nd-card w-[460px] max-w-[92vw] p-5 gap-3"
    ):
        with ui.row().classes("w-full items-center gap-2.5"):
            with ui.element("div").classes(
                "w-9 h-9 rounded-lg flex items-center justify-center bg-red-500/15 text-red-500"
            ):
                ui.icon("delete_sweep", size="20px")
            with ui.column().classes("gap-0"):
                ui.label("Confirm Mass Deletion").classes("text-base font-bold")
                ui.label("This permanently removes the selected objects from Redis.").classes("text-xs nd-muted")

        ui.label(f"Are you sure you want to delete {count} selected {noun}?").classes(
            "text-sm py-0.5 break-words"
        )

        with ui.column().classes("w-full max-h-48 overflow-y-auto nd-subcard px-3 py-2 gap-1"):
            for entry in entries_to_delete:
                badge_txt = str(entry.get("type_badge") or "").strip()
                badge_var = str(entry.get("type_variant") or "sky")
                title_txt = str(entry.get("title") or "").strip()
                with ui.row().classes("w-full items-center gap-2 no-wrap py-0.5"):
                    if badge_txt:
                        nd_badge(badge_txt, variant=badge_var, extra_classes="nd-type-pill shrink-0")
                    ui.label(title_txt).classes("text-xs font-semibold truncate")

        def _confirm_bulk() -> None:
            dialog.close()
            on_confirm()

        with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
            ui.button("Cancel", on_click=dialog.close).props("outline dense no-caps").classes(
                "px-3 nd-cancel-mass-delete-btn"
            )
            ui.button(
                f"Delete Selected ({count})",
                icon="delete_forever",
                on_click=_confirm_bulk,
            ).props("unelevated dense no-caps color=negative").classes("px-3 nd-confirm-mass-delete-btn")

    dialog.open()


def confirm_resync_dialog(
    kind_label: str,
    item_name: str,
    repo_label: str,
    on_confirm: Callable[[], Any],
) -> None:
    """Open a modal confirmation popup before overwriting a local Redis copy with the version on GitHub."""
    with ui.dialog() as dialog, ui.card().classes("nd-card w-[440px] max-w-[92vw] p-5 gap-3"):
        with ui.row().classes("w-full items-center gap-2.5"):
            with ui.element("div").classes(
                "w-9 h-9 rounded-lg flex items-center justify-center bg-indigo-500/15 text-indigo-500"
            ):
                ui.icon("sync", size="20px")
            with ui.column().classes("gap-0"):
                ui.label("Resync from GitHub").classes("text-base font-bold")
                ui.label(f"Restore '{item_name}' from {repo_label or 'GitHub'}").classes("text-xs nd-muted")

        ui.label(
            f"Discard local Redis changes on {kind_label} '{item_name}' and overwrite it with the authoritative "
            f"copy from GitHub ({repo_label or 'source repository'})?"
        ).classes("text-xs leading-relaxed")

        def _confirm_resync() -> None:
            dialog.close()
            on_confirm()

        with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
            ui.button("Cancel", on_click=dialog.close).props("outline dense no-caps").classes("px-3")
            ui.button(
                "Confirm Resync",
                icon="sync",
                on_click=_confirm_resync,
            ).props("unelevated dense no-caps color=info").classes("px-3 nd-confirm-resync-btn")

    dialog.open()


def render_git_origin_banner(
    git_sync: dict[str, Any] | None,
    github_configured: bool,
    kind_label: str,
    item_name: str,
    on_resync: Callable[[], Any] | None = None,
    can_resync: bool = True,
) -> None:
    """Render a compact GitHub Source-of-Truth status & Resync bar inside an entity's Edit Panel."""
    if not github_configured or not isinstance(git_sync, dict):
        return
    is_pending_push = bool(git_sync.get("pending_push"))
    if is_pending_push:
        with ui.row().classes(
            "w-full items-center justify-between gap-2 flex-wrap rounded-xl border "
            "border-indigo-500/45 bg-indigo-500/10 px-3.5 py-2 nd-git-origin-banner nd-git-pending-push-banner"
        ):
            with ui.row().classes("items-center gap-2 flex-wrap min-w-0"):
                ui.icon("cloud_upload", size="17px").classes("text-indigo-500 shrink-0")
                nd_badge(
                    "Needs Push to GitHub",
                    variant="indigo",
                    extra_classes="text-[11px] font-semibold",
                )
                ui.label(
                    "Created locally in Redis while GitHub Source of Truth is configured — commit & push from Source of Truth → GitHub."
                ).classes("text-xs nd-muted")
        return

    repo_lbl = f"{git_sync.get('repo_full_name', 'GitHub')}@{git_sync.get('branch', 'main')}"
    is_upd = bool(git_sync.get("updated"))
    border_cls = (
        "border-indigo-500/45 bg-indigo-500/10"
        if is_upd
        else "border-emerald-500/35 bg-emerald-500/5"
    )
    with ui.row().classes(
        f"w-full items-center justify-between gap-2 flex-wrap rounded-xl border px-3.5 py-2 {border_cls} nd-git-origin-banner"
    ):
        with ui.row().classes("items-center gap-2 flex-wrap min-w-0"):
            ui.icon(
                "edit_note" if is_upd else "cloud_done",
                size="17px",
            ).classes("text-indigo-500 shrink-0" if is_upd else "text-emerald-500 shrink-0")
            nd_badge(
                "Updated Locally" if is_upd else "Synced with GitHub",
                variant="indigo" if is_upd else "emerald",
                extra_classes="text-[11px] font-semibold",
            )
            ui.label(f"{repo_lbl} · {git_sync.get('path', '')}").classes("text-xs font-mono nd-muted truncate")
        if can_resync and callable(on_resync):
            ui.button(
                "Resync from GitHub",
                icon="sync",
                on_click=lambda: confirm_resync_dialog(kind_label, item_name, repo_lbl, on_resync),
            ).props("outline dense no-caps size=sm color=info").classes("px-2.5 shrink-0").tooltip(
                "Discard local Redis changes and restore the authoritative copy from GitHub."
            )


def next_clone_name(
    source_name: str,
    existing_names: Iterable[str] = (),
    counters: dict[str, int] | None = None,
    counter_key: str = "",
) -> str:
    """Return ``'<source_name> (clone #)'``, incrementing ``#`` across repeated clone clicks
    and skipping past any already-saved clone names."""
    base = (source_name or "").strip()
    key = counter_key or base
    prev_num = (counters or {}).get(key, 0)
    pattern = re.compile(rf"^{re.escape(base)}\s+\(clone\s+(\d+)\)$", re.IGNORECASE)
    existing_lower = {str(n).strip().lower() for n in existing_names if str(n).strip()}
    max_existing = 0
    for existing in existing_names:
        m = pattern.match(str(existing).strip())
        if m:
            max_existing = max(max_existing, int(m.group(1)))
    num = max(prev_num + 1, max_existing + 1)
    while f"{base} (clone {num})".lower() in existing_lower:
        num += 1
    if counters is not None:
        counters[key] = num
    return f"{base} (clone {num})"


def get_clone_counters(container: Any) -> dict[str, int]:
    """Return a per-sidebar mutable dictionary tracking repeated clone clicks per entry."""
    counters = getattr(container, "_nd_clone_counters", None)
    if not isinstance(counters, dict):
        counters = {}
        container._nd_clone_counters = counters
    return counters


def render_saved_redis_sidebar(
    container: Any,
    section_subtitle: str,
    entries: list[dict[str, Any]] | None = None,
    empty_message: str = "No available entries yet.",
    error_message: str | None = None,
    on_add: Callable[[], Any] | None = None,
    add_tooltip: str = "Add new entry",
    filter_options: dict[str, str] | None = None,
    filter_tooltip: str = "",
    on_bulk_delete: Callable[[list[str]], Any] | None = None,
) -> None:
    """Populate the compact vertical 'Available Entries' column immediately right of the navigation menu."""
    items = entries or []
    resolved_filter_options: dict[str, str] | None = filter_options
    resolved_filter_tooltip = filter_tooltip or "Filter available entries by type."
    allowed_filters = set(resolved_filter_options.keys()) if resolved_filter_options else {"all"}

    def _entry_key(entry: dict[str, Any], idx: int) -> str:
        return str(entry.get("id") or entry.get("copy_endpoint") or entry.get("title") or idx)

    all_key_list = [_entry_key(e, idx) for idx, e in enumerate(items)]
    valid_key_set = set(all_key_list)

    has_existing_children = bool(getattr(container, "default_slot", None) and container.default_slot.children)
    prev_section = getattr(container, "_nd_search_section", None)
    same_section = has_existing_children and prev_section == section_subtitle
    initial_query = str(getattr(container, "_nd_search_query", "") or "") if same_section else ""
    initial_filter = (
        str(getattr(container, "_nd_search_filter", "all") or "all")
        if (same_section and resolved_filter_options is not None)
        else "all"
    )
    if initial_filter not in allowed_filters:
        initial_filter = "all"
    selected_ids: set[str] = (
        {k for k in (getattr(container, "_nd_selected_ids", set()) or set()) if k in valid_key_set}
        if same_section
        else set()
    )
    container._nd_search_section = section_subtitle
    container._nd_search_query = initial_query
    container._nd_search_filter = initial_filter
    container._nd_selected_ids = selected_ids

    container.clear()
    count_badge: ui.badge | None = None
    clear_btn: ui.button | None = None
    current_matched_holder: dict[str, list[tuple[str, dict[str, Any]]]] = {"items": []}

    def _on_search_change(e: Any) -> None:
        raw_query = str(e.value if e.value is not None else "")
        container._nd_search_query = raw_query
        if clear_btn is not None:
            clear_btn.set_visibility(bool(raw_query))
        _render_entries(raw_query, container._nd_search_filter)

    def _on_filter_change(e: Any) -> None:
        mode = str(e.value or "all")
        if mode not in allowed_filters:
            mode = "all"
        container._nd_search_filter = mode
        _render_entries(container._nd_search_query, mode)

    def _clear_search() -> None:
        if search_input.value:
            search_input.set_value("")
        else:
            container._nd_search_query = ""
            if clear_btn is not None:
                clear_btn.set_visibility(False)
            _render_entries("", container._nd_search_filter)

    with container:
        with ui.column().classes("w-full nd-saved-panel-header px-3.5 py-2.5 gap-1.5"):
            with ui.row().classes("w-full items-center justify-between no-wrap gap-2"):
                with ui.row().classes("items-center gap-1.5 no-wrap min-w-0"):
                    ui.icon("storage", size="15px").classes("text-emerald-500 shrink-0")
                    count_label = ui.label(f"Available Entries ({len(items)})").classes(
                        "text-xs font-bold tracking-tight truncate"
                    )
                if callable(on_add):
                    ui.button(
                        "Add",
                        icon="add",
                        on_click=on_add,
                    ).props("unelevated dense no-caps size=sm color=primary").classes("px-2.5 shrink-0").tooltip(
                        add_tooltip
                    )
                else:
                    count_badge = nd_badge(
                        str(len(items)),
                        variant="emerald" if len(items) > 0 else "neutral",
                        extra_classes="text-[10px] font-mono",
                    )
            ui.label(section_subtitle).classes("text-[11px] nd-muted leading-snug")

            with ui.row().classes("w-full items-center no-wrap gap-1.5 nd-entries-search-group"):
                search_input = (
                    ui.input(
                        placeholder="Search entries...",
                        value=initial_query,
                        on_change=_on_search_change,
                    )
                    .props("borderless dense")
                    .classes("flex-1 min-w-0 nd-entries-search")
                    .tooltip("Filter available entries by name (case-insensitive) in real time.")
                )
                with search_input.add_slot("prepend"):
                    ui.icon("search", size="15px").classes("nd-muted")
                with search_input.add_slot("append"):
                    clear_btn = (
                        ui.button(
                            icon="close",
                            on_click=_clear_search,
                        )
                        .props("flat dense round size=xs")
                        .classes("nd-saved-action-btn nd-muted")
                        .tooltip("Clear search")
                    )
                    clear_btn.set_visibility(bool(initial_query))

                if resolved_filter_options is not None:
                    ui.element("div").classes("h-4 w-px bg-slate-400/30 shrink-0")
                    ui.select(
                        options=resolved_filter_options,
                        value=initial_filter,
                        on_change=_on_filter_change,
                    ).props("borderless dense options-dense").classes(
                        "shrink-0 nd-entries-filter-select"
                    ).tooltip(resolved_filter_tooltip)

            mass_bar_container = ui.row().classes(
                "w-full items-center justify-between no-wrap gap-1.5 pt-0.5 nd-mass-select-bar"
            )

        entries_list_col = ui.column().classes("w-full p-2.5 gap-1.5 flex-1")

    def _open_mass_delete() -> None:
        chosen = [entry for idx, entry in enumerate(items) if _entry_key(entry, idx) in selected_ids]
        if not chosen:
            return

        def _execute_mass_delete() -> None:
            ids_to_del = [str(e.get("id") or "") for e in chosen if str(e.get("id") or "")]
            selected_ids.clear()
            container._nd_selected_ids = set()
            if callable(on_bulk_delete) and len(ids_to_del) == len(chosen):
                on_bulk_delete(ids_to_del)
            else:
                for e in chosen:
                    cb = e.get("on_delete")
                    if callable(cb):
                        cb()

        confirm_mass_delete_dialog(chosen, _execute_mass_delete)

    def _clear_selection() -> None:
        selected_ids.clear()
        container._nd_selected_ids = set()
        _render_entries(container._nd_search_query, container._nd_search_filter)

    def _on_toggle_select_all(e: Any) -> None:
        matched_keys = [ek for ek, _ in current_matched_holder["items"]]
        if bool(e.value):
            selected_ids.update(matched_keys)
        else:
            selected_ids.difference_update(matched_keys)
        container._nd_selected_ids = set(selected_ids)
        _render_entries(container._nd_search_query, container._nd_search_filter)

    def _render_mass_bar() -> None:
        matched_pairs = current_matched_holder["items"]
        mass_bar_container.clear()
        if error_message or not items or (not matched_pairs and not selected_ids):
            mass_bar_container.set_visibility(False)
            return
        mass_bar_container.set_visibility(True)
        matched_keys = [ek for ek, _ in matched_pairs]
        all_matched_selected = bool(matched_keys) and all(ek in selected_ids for ek in matched_keys)
        sel_cnt = len(selected_ids)
        with mass_bar_container:
            with ui.row().classes("items-center gap-1.5 no-wrap min-w-0"):
                if matched_keys:
                    ui.checkbox(
                        value=all_matched_selected,
                        on_change=_on_toggle_select_all,
                    ).props("dense size=xs").classes("shrink-0 nd-select-all-checkbox").tooltip(
                        "Select or deselect all visible entries"
                    )
                if sel_cnt > 0:
                    ui.label(f"{sel_cnt} selected").classes(
                        "text-[11px] font-semibold text-sky-600 dark:text-sky-400 truncate"
                    )
                else:
                    ui.label("Select entries").classes("text-[11px] nd-muted truncate")

            if sel_cnt > 0:
                with ui.row().classes("items-center gap-1 no-wrap shrink-0"):
                    ui.button(
                        icon="close",
                        on_click=_clear_selection,
                    ).props("flat dense round size=xs").classes(
                        "nd-saved-action-btn nd-muted nd-clear-selection-btn"
                    ).tooltip("Clear selection")
                    ui.button(
                        f"Delete Selected ({sel_cnt})",
                        icon="delete_sweep",
                        on_click=_open_mass_delete,
                    ).props("unelevated dense no-caps size=xs color=negative").classes(
                        "px-2 shrink-0 nd-mass-delete-btn"
                    ).tooltip(
                        f"Delete {sel_cnt} selected {'entry' if sel_cnt == 1 else 'entries'} from Redis"
                    )

    def _on_toggle_entry(ekey: str, checked: bool, row_el: Any) -> None:
        if checked:
            selected_ids.add(ekey)
            row_el.classes(add="nd-saved-item-checked")
        else:
            selected_ids.discard(ekey)
            row_el.classes(remove="nd-saved-item-checked")
        container._nd_selected_ids = set(selected_ids)
        _render_mass_bar()

    def _render_entries(raw_query: str, filter_mode: str = "all") -> None:
        needle = raw_query.lower()
        matched_pairs: list[tuple[str, dict[str, Any]]] = []
        for idx, entry in enumerate(items):
            if filter_mode != "all" and str(entry.get("filter_tag") or "") != filter_mode:
                continue
            if needle and needle not in str(entry.get("title") or "").lower():
                continue
            matched_pairs.append((_entry_key(entry, idx), entry))

        current_matched_holder["items"] = matched_pairs
        _render_mass_bar()

        if needle or filter_mode != "all":
            count_label.set_text(f"Available Entries ({len(matched_pairs)}/{len(items)})")
            if count_badge is not None:
                count_badge.set_text(f"{len(matched_pairs)}/{len(items)}")
                set_nd_badge_variant(count_badge, "emerald" if len(matched_pairs) > 0 else "neutral")
        else:
            count_label.set_text(f"Available Entries ({len(items)})")
            if count_badge is not None:
                count_badge.set_text(str(len(items)))
                set_nd_badge_variant(count_badge, "emerald" if len(items) > 0 else "neutral")

        entries_list_col.clear()
        with entries_list_col:
            if error_message:
                ui.label(f"Redis unavailable: {error_message}").classes(
                    "w-full text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-lg px-3 py-2"
                )
                return

            if not items:
                with ui.column().classes("w-full nd-subcard p-4 items-center text-center gap-1.5 my-1"):
                    ui.icon("inventory_2", size="20px").classes("nd-muted opacity-70")
                    ui.label(empty_message).classes("text-xs nd-muted leading-relaxed")
                return

            if not matched_pairs:
                if filter_mode != "all" and needle:
                    no_match_msg = f"No {filter_mode} entries matching '{raw_query}'."
                elif filter_mode != "all":
                    no_match_msg = f"No {filter_mode} entries found."
                else:
                    no_match_msg = f"No entries matching '{raw_query}'."
                with ui.column().classes("w-full nd-subcard p-4 items-center text-center gap-1.5 my-1"):
                    ui.icon("search_off", size="20px").classes("nd-muted opacity-70")
                    ui.label(no_match_msg).classes("text-xs nd-muted leading-relaxed break-all")
                return

            for ekey, entry in matched_pairs:
                is_sel = bool(entry.get("is_selected"))
                is_checked = ekey in selected_ids
                card_cls = "nd-saved-item nd-saved-item-active" if is_sel else "nd-saved-item"
                if is_checked:
                    card_cls = f"{card_cls} nd-saved-item-checked"
                title = str(entry.get("title") or "")
                subtitle = str(entry.get("subtitle") or "")
                badges: list[tuple[str, str]] = list(entry.get("badges") or [])
                type_badge = str(entry.get("type_badge") or (badges[0][0] if badges else "")).strip()
                type_variant = str(entry.get("type_variant") or "sky")
                on_select = entry.get("on_select")
                on_edit = entry.get("on_edit") or on_select
                edit_tooltip = str(entry.get("edit_tooltip") or "Load into editor")
                on_graph = entry.get("on_graph")
                graph_tooltip = str(entry.get("graph_tooltip") or "View deployment layout graph")
                on_clone = entry.get("on_clone")
                clone_tooltip = str(entry.get("clone_tooltip") or "Clone entry")
                copy_ep = str(entry.get("copy_endpoint") or "")
                on_delete = entry.get("on_delete")
                del_kind = str(entry.get("delete_kind_label") or "item")
                status_icon = entry.get("status_icon") if isinstance(entry.get("status_icon"), dict) else None
                icon_svg = str(entry.get("icon_svg") or "")
                is_git_updated = bool(entry.get("is_git_updated"))
                is_git_pending_push = bool(entry.get("is_git_pending_push"))
                git_repo_label = str(entry.get("git_repo_label") or "GitHub")
                on_resync = entry.get("on_resync")
                resync_tooltip = str(
                    entry.get("resync_tooltip")
                    or f"Resync from GitHub ({git_repo_label}) — discard local changes and restore Git copy"
                )

                with ui.row().classes(
                    f"w-full items-center justify-between no-wrap px-2.5 py-1.5 gap-1.5 {card_cls}"
                ) as item_row_el:
                    ui.checkbox(
                        value=is_checked,
                        on_change=lambda e, k=ekey, r_el=item_row_el: _on_toggle_entry(k, bool(e.value), r_el),
                    ).props("dense size=xs").classes("shrink-0 nd-entry-select-checkbox").tooltip(
                        f"Select '{title}' for mass deletion"
                    )

                    click_row = ui.row().classes("items-center gap-1.5 no-wrap flex-1 min-w-0 cursor-pointer")
                    if callable(on_select):
                        click_row.on("click", lambda _, cb=on_select: cb())
                    with click_row:
                        if icon_svg:
                            ui.html(icon_svg, sanitize=False).classes(
                                "inline-flex items-center justify-center shrink-0 nd-entry-github-svg"
                            )
                        if type_badge:
                            nd_badge(type_badge, variant=type_variant, extra_classes="nd-type-pill shrink-0")
                        if status_icon and status_icon.get("icon"):
                            s_ic = ui.icon(str(status_icon["icon"]), size="15px").classes(
                                str(status_icon.get("classes") or "shrink-0")
                            )
                            if status_icon.get("tooltip"):
                                s_ic.tooltip(str(status_icon["tooltip"]))
                        if is_git_pending_push:
                            ui.icon("cloud_upload", size="15px").classes(
                                "text-indigo-500 dark:text-indigo-400 shrink-0 nd-entry-git-updated-icon nd-entry-git-pending-icon"
                            ).tooltip("New local entry — needs to be pushed to GitHub")
                        elif is_git_updated:
                            ui.icon("edit_note", size="16px").classes(
                                "text-indigo-500 dark:text-indigo-400 shrink-0 nd-entry-git-updated-icon"
                            ).tooltip(
                                f"Updated locally in Redis since pulled from GitHub ({git_repo_label})"
                            )
                        name_lbl = ui.label(title).classes("text-xs font-semibold truncate flex-1 min-w-0")
                        tip_text = f"{title} — {subtitle}" if subtitle else title
                        if tip_text:
                            name_lbl.tooltip(tip_text)

                    with ui.row().classes("items-center gap-0.5 no-wrap shrink-0"):
                        if copy_ep:
                            ui.button(
                                icon="content_copy",
                                on_click=lambda _, p=copy_ep: copy_to_clipboard(p, f"Copied {p}"),
                            ).props(f'flat dense round size=xs data-nd-copy="{copy_ep}"').classes(
                                "nd-saved-action-btn"
                            ).tooltip(
                                f"Copy REST endpoint: {copy_ep}"
                            )
                        if callable(on_resync):
                            ui.button(
                                icon="sync",
                                on_click=lambda _, dk=del_kind, nm=title, rl=git_repo_label, cb=on_resync: confirm_resync_dialog(
                                    dk,
                                    nm,
                                    rl,
                                    cb,
                                ),
                            ).props("flat dense round size=xs color=info").classes(
                                "nd-saved-action-btn nd-entry-resync-btn"
                            ).tooltip(resync_tooltip)
                        if callable(on_graph):
                            ui.button(
                                icon="account_tree",
                                on_click=lambda _, cb=on_graph: cb(),
                            ).props("flat dense round size=xs color=secondary").classes("nd-saved-action-btn").tooltip(
                                graph_tooltip
                            )
                        if callable(on_edit):
                            ui.button(
                                icon="edit",
                                on_click=lambda _, cb=on_edit: cb(),
                            ).props("flat dense round size=xs color=primary").classes("nd-saved-action-btn").tooltip(
                                edit_tooltip
                            )
                        if callable(on_clone):
                            ui.button(
                                icon="control_point_duplicate",
                                on_click=lambda _, cb=on_clone: cb(),
                            ).props("flat dense round size=xs").classes("nd-saved-action-btn").tooltip(
                                clone_tooltip
                            )
                        if callable(on_delete):
                            ui.button(
                                icon="delete_outline",
                                on_click=lambda _, dk=del_kind, nm=title, cb=on_delete: confirm_delete_dialog(
                                    dk,
                                    nm,
                                    cb,
                                ),
                            ).props("flat dense round size=xs color=negative").classes("nd-saved-action-btn").tooltip(
                                "Delete from Redis"
                            )

    _render_entries(initial_query, initial_filter)


def page_title_bar(
    title: str,
    subtitle: str,
    icon: str,
    badge_text: str = "API v5.7",
    actions: Callable[[], None] | None = None,
    icon_svg: str = "",
) -> None:
    """Render a consistent top-of-section title banner."""
    with ui.row().classes("w-full items-center justify-between gap-4 mb-4"):
        with ui.row().classes("items-center gap-3"):
            with ui.element("div").classes(
                "w-10 h-10 rounded-xl flex items-center justify-center bg-emerald-500/15 text-emerald-600 dark:text-emerald-400"
            ):
                if icon_svg:
                    ui.html(icon_svg, sanitize=False).classes("inline-flex items-center justify-center scale-125")
                else:
                    ui.icon(icon, size="22px")
            with ui.column().classes("gap-0"):
                with ui.row().classes("items-center gap-2"):
                    ui.label(title).classes("text-xl font-bold tracking-tight")
                    nd_badge(badge_text, variant="emerald", extra_classes="text-xs font-mono")
                ui.label(subtitle).classes("text-xs nd-muted")
        if actions:
            with ui.row().classes("items-center gap-2"):
                actions()


class LiveJsonPanel:
    """Sticky side card with CodeMirror JSON preview, validation badge, copy/download, and REST URL."""

    def __init__(
        self,
        title: str,
        is_dark_getter: Callable[[], bool],
        register_editor: Callable[[Any], None],
        height_class: str = "h-[520px]",
    ) -> None:
        self._title = title
        self._is_dark_getter = is_dark_getter
        self._current_json_str = "{}"
        self._endpoint_url = ""

        with ui.card().classes("nd-card nd-live-json-card w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("data_object", size="18px").classes("text-emerald-600 dark:text-emerald-400")
                    ui.label(title).classes("text-sm font-semibold")
                self.status_badge = nd_badge("v5.7 Valid", variant="emerald", extra_classes="text-xs")

            self.endpoint_row = ui.row().classes(
                "w-full items-center justify-between nd-subcard px-3 py-1.5 gap-2"
            )
            with self.endpoint_row:
                self.endpoint_label = ui.label("").classes("text-xs font-mono truncate flex-1 nd-endpoint-label")
                ui.button(
                    icon="content_copy",
                    on_click=lambda: copy_to_clipboard(self._endpoint_url, "REST API endpoint copied"),
                ).props("flat dense round size=xs").classes("nd-copy-endpoint-btn").tooltip("Copy REST API path")
            self.endpoint_row.set_visibility(False)

            self.error_banner = ui.label("").classes(
                "w-full text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-lg px-3 py-2"
            )
            self.error_banner.set_visibility(False)

            with ui.element("div").classes(f"w-full {height_class} nd-code-box"):
                self.editor = ui.codemirror(
                    value="{}",
                    language="JSON",
                    theme=cm_theme(is_dark_getter()),
                    line_wrapping=True,
                ).classes("w-full h-full text-xs")
                self.editor.disable()
                register_editor(self.editor)

            with ui.row().classes("w-full items-center justify-end gap-2"):
                ui.button(
                    "Copy JSON",
                    icon="content_copy",
                    on_click=lambda: copy_to_clipboard(self._current_json_str, "Declarative JSON copied"),
                ).props("outline dense no-caps size=sm").classes("nd-copy-json-btn")
                ui.button(
                    "Download",
                    icon="download",
                    on_click=self._download,
                ).props("unelevated dense no-caps size=sm color=primary")

    def _download(self) -> None:
        try:
            parsed = json.loads(self._current_json_str)
        except Exception:
            parsed = {"raw": self._current_json_str}
        slug = self._title.lower().replace(" ", "_").replace(".", "")
        download_json_file(f"{slug}.json", parsed)

    def update_preview(
        self,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
        endpoint_url: str = "",
    ) -> None:
        self._endpoint_url = endpoint_url
        if endpoint_url:
            self.endpoint_label.set_text(f"GET {endpoint_url}")
            self.endpoint_row.set_visibility(True)
        else:
            self.endpoint_row.set_visibility(False)

        if error:
            self.status_badge.set_text("Validation Issue")
            set_nd_badge_variant(self.status_badge, "red")
            self.error_banner.set_text(error)
            self.error_banner.set_visibility(True)
            if payload is not None:
                self._current_json_str = json.dumps(payload, indent=2)
                self.editor.set_value(self._current_json_str)
        else:
            self.status_badge.set_text("v5.7 Schema Valid")
            set_nd_badge_variant(self.status_badge, "emerald")
            self.error_banner.set_visibility(False)
            self._current_json_str = json.dumps(payload or {}, indent=2)
            self.editor.set_value(self._current_json_str)
