/// <reference types="vite/client" />
// entrypoint for index.html — main mastering console.
import './../../css/base/reset.css';
// tokens.css y themes.css NO se importan: viven en public/css/base/ y se
// enlazan desde index.html (<link>), para que el minificador de CSS no
// pueda descartar sus definiciones :root (ver vite.config.ts).
import './../../css/base/themes-professional.css';
import './../../css/layout/layout-shell.css';
import './../../css/components/base.css';
import './../../css/components/utilities.css';
import './../../css/components/buttons.css';
import './../../css/components/forms.css';
import './../../css/components/header.css';
import './../../css/components/sidebar.css';
import './../../css/components/lgmdm.css';
import './../../css/components/lgmdm-studio.css';
import './../../css/components/studio-pro.css';
import './../../css/components/meters.css';
import './../../css/components/panels.css';
import './../../css/components/preview.css';
import './../../css/components/content-area.css';
import './../../css/components/workflow.css';
import './../../css/components/ai-panel.css';
import './../../css/components/toast.css';
// auth.css NO se importa acá: solo lo usa login.html (entrypoints/login.ts).
// Importarlo en la consola principal lo metía en el chunk compartido (~6.5KB).
// ── Orden de cascada (revisión CSS) ──
// pro-insert-rack ANTES de la skin (A-3/3b): la skin es la capa final; antes
// el rack, importado después, ganaba donde la skin no tenía !important →
// valores inconsistentes entre props del mismo componente.
import './../../css/widgets/pro-insert-rack.css';
import './../../css/skin/themes-professional-skin.css';
import './../../css/widgets/chain-family-tabs.css';
// responsive.css al FINAL (A-1): una media-query no agrega especificidad y el
// archivo iba 4º de 26 → 75 declaraciones de breakpoints anuladas por los
// componentes importados después. Como último, los breakpoints ganan los
// empates (y la skin conserva sus propias media-queries internas).
import './../../css/layout/responsive.css';
// pro-widgets-v2.css: lo importa premium-suite.ts (chunk lazy) — solo se usa
// cuando la suite/widgets están cargados.

import { validateSession, getSession } from '../features/auth/session';
import { initUserBar } from '../features/auth/user-bar';
import { USER_KEY } from '../core/api';
import { lg } from '../core/lgmdm';
import '../core/compat'; // browser compat check (wall si Chrome<108/Firefox<108/Opera<94) — must load FIRST
import '../core/dom'; // mounts window.LGMDM.dom
import '../core/state'; // mounts window.LGMDM.state (single source of truth) — must load BEFORE file-handling
import '../core/metrics-store'; // mounts window.LGMDM.metrics (single source of truth for telemetry)
import '../features/workspace/file-handling'; // fileInput → state.selectedFile + library + reference handling
import '../features/workspace/sliders-ui'; // slider live-update + multiband tabs + workflow rail (before mastering-actions)
import '../features/canvas/eq-waveform'; // EQ curve canvas (HP/LP/6 bands/shelves) + waveform + loudness meter
import '../features/workspace/mastering-actions'; // btnAnalyze/btnMaster*/btnPitch handlers (after sliders-ui + eq-waveform)
import '../features/audio/preview-controller'; // server preview (POST /preview/source, /preview, /preview/meters polling)
import '../features/workspace/meters-dashboard'; // dashboard polling + meters subscribe (lives in timeline-meters)
import '../features/audio/timeline-meters'; // real-time meters via server-side timeline pre-computed (RAF)
import '../features/workspace/lufs-normalize'; // btnNormalizeLufs → /master/normalize/sync (download)
import '../features/workspace/pitch-correction'; // btnPitchCorrection modal → /pitch-correct
import '../features/ai/assistant'; // AI panel: /ai/status, /ai/chat, /analysis request
// Canvas / audio pipeline.
// Mixer (engine+UI): CARGA DIFERIDA — solo se carga en la pestaña Mixer
// (loader en workspace/tabs-handler.ts, preload en hover/focus de la tab).
// Antes eager siempre (~78KB de fuente) para una pestaña no-default.
// audio-tap/master-console leen LGMDM.mixerEngine con ?. (null-safe).
import '../features/theme/switcher';
import '../features/ui/toast';
import { initFocusDim } from '../features/ui/focus-dim';
import '../features/presets/save'; // exposes window.saveCurrentPreset

// Workspace navigation + layout.
import '../features/workspace/tabs-handler'; // sidebar tab navigation (Ctrl+arrows)
import '../features/workspace/workspace-tabs'; // console/analysis/presets workspaces
import '../features/workspace/flex-layout'; // sidebar resize + collapse
import '../features/pro/upgrades'; // stub (renderMini removido en P5: sin destino en DOM)
import '../features/editor/undo-redo'; // Ctrl+Z / Ctrl+H history panel
// WS9 TODO: /ws/master-stream (routers/streaming.py:195) es backend-only — sin
// consumer frontend (verificado: grep "master-stream" frontend/src → 0 matches;
// no existe API.md en el repo). El preview en vivo usa /preview + /preview/meters
// polling (preview-controller.ts) en lugar de este WS. No implementar consumer
// acá sin antes decidir si el endpoint se mantiene o se remueve del backend.
import '../features/canvas/visualizer-helpers'; // exposes window.LGMDM.ab (audioTap reads getGainNode) + visualizers
import '../features/canvas/master-console'; // exposes window.LGMDM.console (getChainOverrides, isPlaying)
import '../features/canvas/params-builder'; // exposes window.LGMDM.params (collect/build/renderPreview)
import '../features/canvas/chain-family-tabs'; // chain family tabstrip (INPUT/EQ/DINÁMICA/STEREO/OUTPUT)
import '../features/canvas/master-visual-suite';
import '../features/mastering/reference-mastering'; // master con referencia (POST /master/reference, WS /ws/ref-stream, AB panel, multi-ref) // visual suite + audioTap

// Analysis workspace — renders backend /analysis results. Depends on the
// renderers exposed by visualizer-helpers (renderAnalysisSingle/renderFFT).
import '../features/analysis/view'; // exposes window.LGMDM.analysis (request/render/clear/redraw/teardown) + window.requestAnalysis

// Reference library picker (R shortcut focuses #refFileInput).
import '../features/library/reference-picker'; // exposes window.LGMDM.reference.libraryPicker

// Pro suite tab wrappers (compliance/abx/codec/waterfall) — delegated to
// 34-premium-suite.js which will be ported in Fase E.
import '../features/tabs';

// Premium suite + widgets: CARGA DIFERIDA (ver loader abajo, tras insert-rack).
// Antes: import eager de premium-suite + 14 widgets (~372KB de fuente, ~179KB
// minificados, 31% del chunk inicial) para una feature que solo se abre con
// el botón #btnOpenPremiumSuite. El rack queda eager porque monta visible por
// default en la consola.

// Pro Insert Rack — floating rack with drag-reorder for the premium DSP
// inserts. Must load BEFORE the pro widget modules (features/pro/widgets/*)
// so `window.LGMDM.proInsertRack` exists when they call `rack.create(...)`.
// Exposes `window.LGMDM.proInsertRack`
// (`create` / `remove` / `CATALOG` / `registry` / `teardown`).
import '../features/pro/insert-rack';

// Pro widgets — se registran en `window.LGMDM.proFeatures` (consumido por
// premium-suite.setupProFeatures) y en el proInsertRack. Cargan DIFERIDO junto
// con premium-suite (abajo), siempre DESPUÉS de insert-rack (eager, ya cargado)
// para que exista el CATALOG del rack cuando se registran.
let premiumLoadPromise: Promise<void> | null = null;
let premiumLoaded = false;
function loadPremiumSuite(): Promise<void> {
  premiumLoadPromise ??= (async () => {
    await import('../features/pro/premium-suite');
    await Promise.all([
      import('../features/pro/widgets/phantom-sub'),
      import('../features/pro/widgets/iso-compensation'),
      import('../features/pro/widgets/resonance-tamer'),
      import('../features/pro/widgets/ms-imager'),
      import('../features/pro/widgets/cross-demask'),
      import('../features/pro/widgets/loudness-penalty'),
      import('../features/pro/widgets/loudness-war'),
      import('../features/pro/widgets/multiband-transient'),
      import('../features/pro/widgets/phase-rotation'),
      import('../features/pro/widgets/saturation'),
      import('../features/pro/widgets/reference-match'),
      import('../features/pro/widgets/reverb'),
      import('../features/pro/widgets/dr-meter'),
      import('../features/pro/widgets/spectral-tilt'),
    ]);
    premiumLoaded = true;
  })();
  return premiumLoadPromise;
}
const premiumBtn = document.getElementById('btnOpenPremiumSuite');
if (premiumBtn) {
  const preload = (): void => {
    void loadPremiumSuite().catch((err) => console.error('[premium] preload failed:', err));
  };
  premiumBtn.addEventListener('pointerenter', preload, { once: true });
  premiumBtn.addEventListener('focus', preload, { once: true });
  premiumBtn.addEventListener('click', async () => {
    // Si el preload ya terminó, el handler propio de premium-suite
    // (registrado al importar) abre la suite en este mismo click.
    if (premiumLoaded) return;
    await loadPremiumSuite();
    (lg().premium as { open?: () => void } | undefined)?.open?.();
  });
}

// Keyboard shortcuts (only loaded on the main console).
import '../core/keyboard-shortcuts';

// WT1: ?mockauth=1 short-circuits auth for frontend-only smoke testing
// (no backend). Injects a fake session into sessionStorage before boot() so
// getSession() returns a mock user and validateSession() is skipped.
// Uso: abrí la consola con `index.html?mockauth=1` cuando el backend no está.
//
// CRIT-X1 (audit): this IIFE must NEVER ship to production. Vite replaces
// `import.meta.env.DEV` with the literal `false` in production builds, so the
// `if (DEV)` branch is dead-code-eliminated and the entire block is stripped.
// Defense-in-depth inside the IIFE:
//   - `role: 'viewer'` (not `'admin'`) so the shortcut self-does-no-harm even
//     if someone hand-edits a build.
//   - Console warning on non-local hosts (no admin grant outside localhost).
const _mockAuth = import.meta.env.DEV && (() => {
  try {
    const params = new URLSearchParams(window.location.search);
    if (params.get('mockauth') === '1') {
      const isLocal = location.hostname === 'localhost' || location.hostname.endsWith('.local') || /^127\.|^192\.168\.|^10\.|^172\.(1[6-9]|2[0-9]|3[0-1])\./.test(location.hostname);
      if (!isLocal) {
        console.warn('[mockauth] ?mockauth=1 ignorado fuera de hosts confiables (no localhost / *.local / LAN privada).');
        return false;
      }
      sessionStorage.setItem(USER_KEY, JSON.stringify({ id: 'mock', email: 'mock@local', name: 'Mock', role: 'viewer', status: 'approved' }));
      return true;
    }
  } catch { /* ignore */ }
  return false;
})();

async function boot(): Promise<void> {
  // WT1: skip validation in mockauth mode (session injected above).
  if (_mockAuth) {
    initUserBar();
    return;
  }

  // Login activo: sin sesión válida, a login.html (antes estaba desactivado
  // y la consola quedaba abierta sin usuario — los endpoints con sesión
  // real (ticket WS, panel admin, descargas autenticadas) fallaban callados).
  try {
    const ok = await validateSession();
    if (!ok) {
      window.location.replace('login.html');
      return;
    }
    // Sesión confirmada → revelar la barra de usuario + cablear logout
    // (antes el markup era muerto: sin forma de cerrar sesión).
    initUserBar();
  } catch {
    window.location.replace('login.html');
  }
}

initFocusDim();
void boot();
