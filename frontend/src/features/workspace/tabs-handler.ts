import { lgmdm } from '../../core/lgmdm';
// tabs-handler.ts — sidebar tab navigation

import { bindOnce } from '../../core/ui';
import { storage } from '../../core/storage';
import { ensureCadenaFragment } from './cadena-fragment';

interface TabState {
  activeTab: string;
}



// lgmdm() desde el accesor único core/lgmdm (antes: definición local).

const PANE_MAP: Record<string, string> = {
  'pane-mastering-ref': 'archivo',
  'pane-archivo': 'archivo',
  'pane-cadena': 'cadena',
  'pane-salida': 'salida',
  'pane-mixer': 'mixer',
  'pane-proyectos': 'proyectos',
};

const DETAILS_MAP: Record<string, string> = {
  'pane-mastering-ref': 'pasoArchivo',
  'pane-archivo': 'pasoArchivo',
  'pane-cadena': 'pasoCadena',
  'pane-salida': 'pasoSalida',
  'pane-mixer': 'pasoMixer',
};

const VALID_TABS = ['pane-mastering-ref', 'pane-archivo', 'pane-cadena', 'pane-salida', 'pane-mixer', 'pane-proyectos'];

const TAB_STATE: TabState = { activeTab: 'pane-mastering-ref' };

// Mixer lazy: engine+UI se importan recién al entrar a la pestaña (o en
// preload por hover/focus). Orden estricto: mixer-ui necesita que
// LGMDM.mixerEngine ya exista (engine primero, ui después).
let mixerLoadPromise: Promise<void> | null = null;
function loadMixerTab(): Promise<void> {
  mixerLoadPromise ??= (async () => {
    await import('../audio/mixer-engine');
    await import('../audio/mixer-ui');
    const activate = lgmdm().mixerUI?.activate;
    if (typeof activate === 'function') {
      try { activate(); } catch { /* ignore */ }
    }
  })().catch((err) => { mixerLoadPromise = null; throw err; });
  return mixerLoadPromise;
}

function selectTabInternal(tabName: string): void {
  const normalized = VALID_TABS.includes(tabName) ? tabName : 'pane-mastering-ref';
  if (normalized === 'pane-cadena' || normalized === 'pane-salida') {
    void ensureCadenaFragment().catch(() => {});
  }
  // No teardown of the preview when going to the Mixer: activateMixerMode
  // manages its own previewEngine. Calling teardown here would destroy the
  // mixer's engine before it can use it (race Mixer ↔ preview).
  if (normalized !== 'pane-mixer') {
    const teardown = lgmdm().previewController?.teardown;
    if (typeof teardown === 'function') {
      try { teardown(); } catch { /* ignore */ }
    }
  }
  const tabs = document.querySelectorAll<HTMLElement>('#sidebarTabs .sidebar-tab');
  TAB_STATE.activeTab = normalized;
  tabs.forEach((btn) => {
    const active = btn.dataset.pane === normalized;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', String(active));
    btn.tabIndex = active ? 0 : -1;
  });

  if (normalized === 'pane-proyectos') {
    document.querySelector('.content-shell')?.classList.add('is-tab-hidden');
    return;
  }

  const container = document.getElementById('sidebarPaneContainer');
  if (container && PANE_MAP[normalized]) {
    container.className = container.className.replace(/sidebar-showing-\w+/g, '').trim();
    container.classList.add(`sidebar-showing-${PANE_MAP[normalized]}`);
  }

  Object.values(DETAILS_MAP)
    .map((id) => document.getElementById(id))
    .filter((el): el is HTMLElement => el !== null)
    .forEach((details) => {
      if (typeof details.removeAttribute === 'function' && details.tagName === 'DETAILS') {
        details.removeAttribute('open');
      }
    });

  const detailsId = DETAILS_MAP[normalized];
  const activeDetails = detailsId ? document.getElementById(detailsId) : null;
  if (activeDetails && activeDetails.tagName === 'DETAILS') {
    activeDetails.setAttribute('open', '');
  }

  if (normalized === 'pane-mixer') {
    void loadMixerTab().catch((err) => console.error('[tabs] mixer load failed:', err));
    const activate = lgmdm().mixerUI?.activate;
    if (typeof activate === 'function') {
      try { activate(); } catch { /* ignore */ }
    } else {
      document.body.classList.add('mode-mixer');
      document.querySelector('.content')?.classList.add('content--mixer');
    }
  } else {
    const deactivate = lgmdm().mixerUI?.deactivate;
    if (typeof deactivate === 'function') {
      try { deactivate(); } catch { /* ignore */ }
    } else {
      document.body.classList.remove('mode-mixer');
      document.querySelector('.content')?.classList.remove('content--mixer');
    }
  }

  document.querySelector('.content-shell')?.classList.remove('is-tab-hidden');
}

export function selectTab(tabName: string): void {
  selectTabInternal(tabName);
  try { storage.set('active-tab', TAB_STATE.activeTab); } catch { /* ignore */ }
  try {
    const u = new URL(window.location.href);
    u.searchParams.set('tab', TAB_STATE.activeTab);
    window.history.replaceState(null, '', u.pathname + u.search);
  } catch { /* ignore */ }
}

export function getActiveTab(): string {
  return TAB_STATE.activeTab;
}

// FIX M3: AbortController so teardown can remove all listeners at once.
let controller: AbortController | null = null;

let boundTabs: HTMLElement[] = [];
function initTabs(): void {
  // FIX M1/M3: idempotency flag on window.LGMDM (survives HMR).
  const lg = lgmdm();
  if (lg.tabsHandlerBound) return;
  lg.tabsHandlerBound = true;
  if (controller) controller.abort();
  controller = new AbortController();
  const signal = controller.signal;
  const tabs = Array.from(document.querySelectorAll<HTMLElement>('#sidebarTabs .sidebar-tab[data-pane]'));
  if (!tabs.length) return;
  boundTabs = tabs;
  tabs.forEach((tab, i) => {
    tab.addEventListener('click', () => {
      if (tab.dataset.pane) selectTab(tab.dataset.pane);
    }, { signal });
    if (tab.dataset.pane === 'pane-mixer') {
      const preloadMixer = (): void => { void loadMixerTab().catch(() => { /* selectTabInternal reintenta al click */ }); };
      tab.addEventListener('pointerenter', preloadMixer, { once: true, signal });
      tab.addEventListener('focus', preloadMixer, { once: true, signal });
    }
    if (tab.dataset.pane === 'pane-cadena' || tab.dataset.pane === 'pane-salida') {
      const preloadCadena = (): void => { void ensureCadenaFragment().catch(() => {}); };
      tab.addEventListener('pointerenter', preloadCadena, { once: true, signal });
      tab.addEventListener('focus', preloadCadena, { once: true, signal });
    }
    tab.addEventListener('keydown', (rawE) => {
      const e = rawE as KeyboardEvent;
      if (e.key === 'ArrowRight' || e.key === 'ArrowDown') {
        e.preventDefault();
        const next = tabs[(i + 1) % tabs.length];
        if (!next) return;
        next.focus();
        if (next.dataset.pane) selectTab(next.dataset.pane);
      } else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') {
        e.preventDefault();
        const prev = tabs[(i - 1 + tabs.length) % tabs.length];
        if (!prev) return;
        prev.focus();
        if (prev.dataset.pane) selectTab(prev.dataset.pane);
      }
    }, { signal });
  });
  let saved: string | null = null;
  try { saved = storage.get('active-tab'); } catch { /* ignore */ }
  let urlTab: string | null = null;
  try { urlTab = new URL(window.location.href).searchParams.get('tab'); } catch { /* ignore */ }
  const initial = urlTab && VALID_TABS.includes(urlTab)
    ? urlTab
    : saved && VALID_TABS.includes(saved)
      ? saved
      : 'pane-mastering-ref';
  selectTabInternal(initial);
}

export function teardownTabsHandler(): void {
  if (controller) { controller.abort(); controller = null; }
  boundTabs = [];
  lgmdm().tabsHandlerBound = false;
}
window.addEventListener('beforeunload', teardownTabsHandler, { once: true });

// Bridge to window.LGMDM.tabs (legacy compat — keyboard-shortcuts may read).
const g = lgmdm();
g.tabs = g.tabs || { state: TAB_STATE };
g.tabs.select = selectTab;
g.tabs.getActive = getActiveTab;
g.tabs.state = TAB_STATE;

// Boot.
if (document.readyState === 'loading') {
  bindOnce(document, 'DOMContentLoaded', initTabs, 'tabs-handler-dom-ready', { once: true });
} else {
  initTabs();
}
