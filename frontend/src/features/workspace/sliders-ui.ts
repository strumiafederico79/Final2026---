import { lgmdm } from '../../core/lgmdm';
// features/workspace/sliders-ui.ts — Sliders, tabs multiband, workflow rail.
//
// Carga tras `core/state.ts` (necesita el state) y antes de `mastering-actions.ts`
// (los sliders alimentan el payload de mastering).
//

import { SLIDERS_META, type SliderMetaEntry } from '../../data/sliders-meta';
import { showToast } from '../../core/ui';
import {
  EQ_FREQ_IDX_MAX,
  eqFreqPct,
  eqHzToIdx,
  eqIdxToHz,
  installEqFreqDomain,
  isEqFreqSlider,
} from './eq-freq-scale';

// ── Formatters canónicos (single source of truth) ──────────────────────
// F5.7 — Usado por sliders-ui via lookup contra sliders-meta JSON.

export type Fmt = (v: unknown) => string;

const F: Record<string, Fmt> = {
  signedDb: (v) => (Number(v) >= 0 ? '+' : '') + Number(v).toFixed(1) + ' dB',
  signedDb2: (v) => (Number(v) >= 0 ? '+' : '') + Number(v).toFixed(2) + ' dB',
  // Adimensional con signo (amounts −1..+1: transient attack/sustain…) —
  // bugfix LOW: iban con signedDb2 (les inventaba la unidad " dB").
  signed2: (v) => (Number(v) >= 0 ? '+' : '') + Number(v).toFixed(2),
  db: (v) => {
    const n = Number(v);
    if (!Number.isFinite(n)) return '—';
    return `${n >= 0 ? '+' : ''}${n.toFixed(1)} dB`;
  },
  hz: (v) => Math.round(Number(v)) + ' Hz',
  hzRaw: (v) => Number(v) + ' Hz',
  khz: (v) => (Number(v) >= 1000 ? (Number(v) / 1000).toFixed(1) + ' kHz' : Math.round(Number(v)) + ' Hz'),
  khzRaw: (v) => (Number(v) >= 1000 ? (Number(v) / 1000).toFixed(1) + ' kHz' : Number(v) + ' Hz'),
  khzFloat1: (v) => (Number(v) >= 1000 ? (Number(v) / 1000).toFixed(1) + ' kHz' : Number(v) + ' Hz'),
  ms: (v) => Math.round(Number(v)) + ' ms',
  ms1: (v) => Number(v).toFixed(1) + ' ms',
  ratio: (v) => Number(v).toFixed(1) + ':1',
  q: (v) => Number(v).toFixed(1),
  lufs: (v) => Number(v).toFixed(1) + ' LUFS',
  multi: (v) => parseFloat(String(v)).toFixed(2) + 'x',
  multi2: (v) => parseFloat(String(v)).toFixed(2),
  pct: (v) => Math.round(Number(v) * 100) + '%',
  int: (v) => Math.round(Number(v)).toString(),
  intPct: (v) => Math.round(Number(v)) + '%',
  linearToDbT: (v) => {
    const db = 20 * Math.log10(Math.max(Number(v), 1e-9));
    return (db >= 0 ? '+' : '') + db.toFixed(1) + ' dBTP';
  },
  parseSignedDb: (v) => (Number(v) >= 0 ? '+' : '') + parseFloat(String(v)).toFixed(1) + ' dB',
  parseHzKhz: (v) => {
    // Redondea ANTES de elegir la unidad: con la escala log el valor suele
    // caer a ~999.8 Hz y sin esto el default de 1 kHz se leería "1000 Hz".
    const n = Math.round(Number(v));
    return n >= 1000 ? (n / 1000).toFixed(1) + ' kHz' : n + ' Hz';
  },
  parseRatio: (v) => parseFloat(String(v)).toFixed(1) + ':1',
  parseMs1: (v) => parseFloat(String(v)).toFixed(1) + ' ms',
  parseMs: (v) => Math.round(Number(v)) + ' ms',
  parseRatio1: (v) => parseFloat(String(v)).toFixed(1) + ':1',
  parseHzKhzF: (v) => {
    const n = Number(v);
    return n >= 1000 ? (n / 1000).toFixed(1) + ' kHz' : Math.round(n) + ' Hz';
  },
  parseHzKhzRaw: (v) => {
    const n = Number(v);
    return n >= 1000 ? (n / 1000).toFixed(1) + ' kHz' : n + ' Hz';
  },
  parseSignedDbAlt: (v) => (Number(v) >= 0 ? '+' : '') + parseFloat(String(v)).toFixed(1) + ' dB',
  float2: (v) => parseFloat(String(v)).toFixed(2),
  float2_dB: (v) => parseFloat(String(v)).toFixed(1) + ' dB',
  float2_ms: (v) => parseFloat(String(v)).toFixed(1) + ' ms',
  float2_ratio: (v) => parseFloat(String(v)).toFixed(1) + ':1',
  float1Db: (v) => Number(v).toFixed(1) + ' dB',
  float1s: (v) => parseFloat(String(v)).toFixed(1) + ' s',
  plusDb: (v) => '+' + Number(v).toFixed(1) + ' dB',
};

// ── Estado del módulo ──────────────────────────────────────────────────

const controller = new AbortController();
const { signal } = controller;

// HMR-safe: si ya estaba bindado, no re-bind
const lg = lgmdm();

// ── Sliders desde sliders-meta ─────────────────────────────────────────

const sliders: Array<[string, string, Fmt]> = (SLIDERS_META as readonly SliderMetaEntry[]).map(({ id, vid, fmt }) => [id, vid, F[fmt] || String]);

// ── Gramática de interacción (C4.1) + valor con unidad (C4.2) ─────────
// C4.1: Shift+arrastre = fino (≥5× más lento) · doble clic Y Ctrl/Cmd+clic =
// restablecer · rueda = ±paso, Shift+rueda = fino · tooltip valor+unidad.
// P1.6/R7.12: modificadores descubribles vía tooltip/title, nunca silenciosos.
// P1.2: respuesta en el evento `input` (sin esperar al hilo de audio).

const TIP_ID = 'lgmdm-slider-tip';
let tipEl = document.getElementById(TIP_ID) as HTMLElement | null;
if (!tipEl) {
  tipEl = document.createElement('div');
  tipEl.id = TIP_ID;
  tipEl.setAttribute('role', 'tooltip');
  tipEl.style.cssText =
    'position:fixed;z-index:9999;pointer-events:none;display:none;white-space:pre-line;' +
    'background:var(--mat-plate);color:var(--ui-text);border:1px solid var(--ui-border-strong);border-radius:6px;' +
    'padding:6px 10px;font:var(--text-sm)/1.45 var(--ui-font-mono);text-align:center;' +
    'box-shadow:var(--shadow-elev);';
  document.body.appendChild(tipEl);
}
const sliderTip: HTMLElement = tipEl;
let tipTimer = 0;
let tipFor: HTMLInputElement | null = null;
let tipVisible = false;

const tipText = (f: string): string =>
  f + '\nDoble clic/Ctrl+clic: restablecer · Shift+arrastrar: fino · Rueda: ±paso · Clic derecho: menú';
const titleText = (f: string): string =>
  f + ' · Doble clic o Ctrl+clic: restablecer · Shift+arrastrar: fino · Clic derecho: menú';

function showTip(s: HTMLInputElement, formatted: string): void {
  const r = s.getBoundingClientRect();
  const cx = Math.min(Math.max(r.left + r.width / 2, 110), window.innerWidth - 110);
  sliderTip.textContent = tipText(formatted);
  sliderTip.style.left = cx + 'px';
  sliderTip.style.top = Math.max(8, r.top - 10) + 'px';
  sliderTip.style.transform = 'translate(-50%,-100%)';
  sliderTip.style.display = 'block';
  tipFor = s;
  tipVisible = true;
}

function hideTip(): void {
  sliderTip.style.display = 'none';
  tipVisible = false;
  tipFor = null;
}

// ── Menú contextual (C4.1): restablecer / escribir valor / copiar-pegar ──
// MIDI Learn no aplica a sliders web sin capa MIDI (C4.1: "where supported").
interface SliderActions { applyVal: (v: number) => void; reset: () => void; fmt: Fmt }
const sliderActions = new Map<HTMLInputElement, SliderActions>();
const MENU_ID = 'lgmdm-slider-menu';
if (!document.getElementById(MENU_ID + '-style')) {
  const st = document.createElement('style');
  st.id = MENU_ID + '-style';
  st.textContent =
    '#lgmdm-slider-menu{position:fixed;z-index:10000;background:var(--mat-plate);color:var(--ui-text);' +
    'border:1px solid var(--ui-border-strong);border-radius:8px;padding:6px;min-width:220px;' +
    'box-shadow:var(--shadow-modal);font:var(--text-base)/1.4 var(--ui-font-display)}' +
    '#lgmdm-slider-menu button{display:block;width:100%;text-align:left;background:none;border:0;' +
    'color:inherit;font:inherit;padding:7px 10px;border-radius:5px;cursor:pointer}' +
    '#lgmdm-slider-menu button:hover,#lgmdm-slider-menu button:focus-visible{' +
    'background:var(--ui-surface-ghost);outline:none}' +
    '#lgmdm-slider-menu input{width:100%;box-sizing:border-box;background:var(--ui-bg);color:var(--ui-text);' +
    'border:1px solid var(--ui-border-strong);border-radius:5px;padding:7px 9px;font:inherit}' +
    '#lgmdm-slider-menu .lgmdm-menu-hint{font-size:var(--text-xs);opacity:.75;padding:6px 10px 2px}';
  document.head.appendChild(st);
}
let menuEl = document.getElementById(MENU_ID) as HTMLElement | null;
if (!menuEl) {
  menuEl = document.createElement('div');
  menuEl.id = MENU_ID;
  menuEl.setAttribute('role', 'menu');
  menuEl.style.display = 'none';
  menuEl.innerHTML =
    '<div data-view="list">' +
    '<button type="button" data-act="reset">Restablecer al valor por defecto</button>' +
    '<button type="button" data-act="type">Escribir valor…</button>' +
    '<button type="button" data-act="copy">Copiar valor</button>' +
    '<button type="button" data-act="paste">Pegar valor</button>' +
    '</div>' +
    '<div data-view="edit" style="display:none">' +
    '<input type="text" inputmode="decimal" aria-label="Valor numérico">' +
    '<div class="lgmdm-menu-hint">Enter: confirmar · Esc: cancelar</div>' +
    '</div>';
  document.body.appendChild(menuEl);
}
const sliderMenu: HTMLElement = menuEl;
let menuTarget: HTMLInputElement | null = null;

function closeMenu(): void {
  sliderMenu.style.display = 'none';
  menuTarget = null;
}

function menuView(name: string): HTMLElement | null {
  return sliderMenu.querySelector<HTMLElement>(`[data-view="${name}"]`);
}

function openMenu(s: HTMLInputElement, x: number, y: number): void {
  menuTarget = s;
  const list = menuView('list');
  const edit = menuView('edit');
  if (list) list.style.display = 'block';
  if (edit) edit.style.display = 'none';
  sliderMenu.style.display = 'block';
  const w = sliderMenu.offsetWidth;
  const h = sliderMenu.offsetHeight;
  sliderMenu.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 8)) + 'px';
  sliderMenu.style.top = Math.max(8, Math.min(y, window.innerHeight - h - 8)) + 'px';
  list?.querySelector<HTMLButtonElement>('button')?.focus();
}

function parseTypedValue(raw: string): number {
  return parseFloat(raw.trim().replace(',', '.'));
}

function commitTypedValue(): void {
  const s = menuTarget;
  const actions = s ? sliderActions.get(s) : undefined;
  const input = sliderMenu.querySelector<HTMLInputElement>('[data-view="edit"] input');
  if (!s || !actions || !input) { closeMenu(); return; }
  const v = parseTypedValue(input.value);
  if (Number.isFinite(v)) actions.applyVal(v);
  closeMenu();
  s.focus();
}

// Delegación única (menú singleton): acciones + entrada numérica (C4.1/C4.9).
// FIX revisión: los tres listeners llevan {signal} (antes sobrevivían al teardown).
sliderMenu.addEventListener('click', (e) => {
  const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('button[data-act]');
  if (!btn) return;
  const s = menuTarget;
  const actions = s ? sliderActions.get(s) : undefined;
  if (!s || !actions) { closeMenu(); return; }
  const act = btn.dataset.act;
  if (act === 'reset') {
    actions.reset();
    closeMenu();
    s.focus();
  } else if (act === 'type') {
    const list = menuView('list');
    const edit = menuView('edit');
    const input = sliderMenu.querySelector<HTMLInputElement>('[data-view="edit"] input');
    if (list) list.style.display = 'none';
    if (edit) edit.style.display = 'block';
    if (input) {
      input.value = String(parseFloat(s.value));
      const w = sliderMenu.offsetWidth;
      sliderMenu.style.left = Math.max(8, Math.min(parseFloat(sliderMenu.style.left || '0'), window.innerWidth - w - 8)) + 'px';
      input.focus();
      input.select();
    }
  } else if (act === 'copy') {
    const text = actions.fmt(parseFloat(s.value));
    // BUGFIX (LOW: fallo en silencio): si el portapapeles no está disponible
    // (contexto inseguro/permiso denegado) el menú se cerraba y punto — el
    // usuario creía que había copiado. Feedback honesto.
    void navigator.clipboard?.writeText(text)
      .then(() => showToast('Valor copiado: ' + text, 'success', 1800))
      .catch(() => showToast('No se pudo copiar (portapapeles no disponible).', 'warning', 2500));
    closeMenu();
    s.focus();
  } else if (act === 'paste') {
    void (async () => {
      try {
        const text = await navigator.clipboard?.readText();
        const v = text ? parseTypedValue(text) : NaN;
        if (Number.isFinite(v)) actions.applyVal(v);
        else showToast('El texto del portapapeles no es un valor válido.', 'warning', 2500);
      } catch (_) {
        showToast('No se pudo leer el portapapeles (permiso denegado).', 'warning', 2500);
      }
      closeMenu();
      s.focus();
    })();
  }
}, { signal });

sliderMenu.addEventListener('keydown', (e) => {
  const ke = e as KeyboardEvent;
  // FIX revisión: guardar el target ANTES de closeMenu() (que lo anula);
  // antes menuTarget?.focus() era siempre no-op.
  if (ke.key === 'Escape') { ke.preventDefault(); const s = menuTarget; closeMenu(); s?.focus(); }
  else if (ke.key === 'Enter' && (e.target as HTMLElement).tagName === 'INPUT') {
    ke.preventDefault();
    commitTypedValue();
  }
}, { signal });
sliderMenu.addEventListener('focusout', (e) => {
  if (!sliderMenu.contains(e.relatedTarget as Node)) closeMenu();
}, { signal });

// Cierre global: clic fuera, Esc, scroll o resize (menú modal ligero).
document.addEventListener('pointerdown', (e) => {
  if (sliderMenu.style.display !== 'none' && !sliderMenu.contains(e.target as Node)) closeMenu();
}, { signal });
document.addEventListener('keydown', (e) => {
  const ke = e as KeyboardEvent;
  if (ke.key === 'Escape' && sliderMenu.style.display !== 'none') closeMenu();
}, { signal });
window.addEventListener('resize', closeMenu, { signal });
window.addEventListener('scroll', closeMenu, { signal, capture: true });

// Recorte + snap en el dominio NATIVO del input (min/max/step de los atributos).
function snapRaw(s: HTMLInputElement, raw: number): number {
  const min = parseFloat(s.min);
  const max = parseFloat(s.max);
  let v = Number.isFinite(raw) ? raw : 0;
  if (Number.isFinite(min)) v = Math.max(min, v);
  if (Number.isFinite(max)) v = Math.min(max, v);
  const step = parseFloat(s.step);
  if (Number.isFinite(step) && step > 0 && Number.isFinite(min)) {
    v = min + Math.round((v - min) / step) * step;
    if (Number.isFinite(max)) v = Math.min(max, v);
    v = Number(v.toFixed(10));
  }
  return v;
}

function snapToStep(s: HTMLInputElement, val: number): number {
  // Escala log del EQ (eq-freq-scale): el llamador trae Hz, pero min/max/step
  // son el índice log. Se convierte, se hace snap en índice y se vuelve a Hz.
  if (isEqFreqSlider(s)) return eqIdxToHz(snapRaw(s, eqHzToIdx(val)));
  return snapRaw(s, val);
}

// FIX P2 — Exportada para que premium-suite (features/pro) bindee la misma
// gramática C4.1 en sus sliders dinámicos (creados tras el init del módulo).
// Idempotente vía dataset.grammarBound en el caller + poda de entradas
// detached (los tabs Pro re-renderizan con innerHTML: nodos nuevos cada vez).
export function bindSliderGrammar(s: HTMLInputElement, v: HTMLElement | null, fmt: Fmt): void {
  // FIX revisión: guard interno (los binds estáticos no seteaban el flag →
  // un re-bind duplicaba listeners, p. ej. wheel con doble paso).
  if (s.dataset.grammarBound) return;
  s.dataset.grammarBound = '1';
  // Escala log de frecuencia: instalar ANTES de cualquier listener/lectura,
  // para que syncPct, el wheel y el menú contextual trabajen en Hz mientras
  // el thumb se mueve en índice log.
  installEqFreqDomain(s);
  sliderActions.forEach((_actions, el) => { if (!el.isConnected) sliderActions.delete(el); });
  const applyVal = (val: number): void => {
    s.value = String(snapToStep(s, val));
    s.dispatchEvent(new Event('input', { bubbles: true }));
  };
  const resetToDefault = (): void => {
    const def = parseFloat(s.defaultValue);
    if (Number.isFinite(def)) applyVal(def);
  };
  sliderActions.set(s, { applyVal, reset: resetToDefault, fmt });

  // C4.1: clic derecho abre el menú contextual del parámetro.
  s.addEventListener('contextmenu', (e) => {
    const ce = e as MouseEvent;
    ce.preventDefault();
    openMenu(s, ce.clientX, ce.clientY);
  }, { signal });

  // --pct alimenta el fill del rango en CSS (forms.css); sin setter quedaba al 30% fijo.
  const syncPct = (val: number): void => {
    // Escala log: el fill debe medir el travel en índice log, si no el
    // rellón queda desfasado del thumb (val sigue en Hz).
    if (isEqFreqSlider(s)) {
      s.style.setProperty('--pct', `${eqFreqPct(val).toFixed(2)}%`);
      return;
    }
    const min = parseFloat(s.min);
    const max = parseFloat(s.max);
    if (Number.isFinite(min) && Number.isFinite(max) && max > min) {
      s.style.setProperty('--pct', `${(((val - min) / (max - min)) * 100).toFixed(2)}%`);
    }
  };

  s.addEventListener('input', () => {
    syncPct(parseFloat(s.value));
    const formatted = fmt(parseFloat(s.value));
    if (v) v.textContent = formatted;
    s.title = titleText(formatted);
    // a11y-accessible-name: el lector de pantalla anuncia el valor nativo del
    // input; sin esto diría el índice log ("233") en vez de "100 Hz".
    if (isEqFreqSlider(s)) s.setAttribute('aria-valuetext', formatted);
    if (tipVisible && tipFor === s) sliderTip.textContent = tipText(formatted);
  }, { signal });

  // C4.1: ambos caminos de reset, siempre.
  s.addEventListener('dblclick', () => { resetToDefault(); }, { signal });
  s.addEventListener('click', (e) => {
    const ce = e as MouseEvent;
    if (ce.ctrlKey || ce.metaKey) { ce.preventDefault(); resetToDefault(); }
  }, { signal });

  // C4.1: rueda = ±paso; Shift+rueda = fino (paso/10).
  s.addEventListener('wheel', (e) => {
    const we = e as WheelEvent;
    we.preventDefault();
    // scale="log": la rueda mueve una fracción del travel (1 %, 10 % con
    // Shift) en vez de un paso fijo de Hz — values-log-scale-frequency.
    if (isEqFreqSlider(s)) {
      const share = (we.shiftKey ? 0.1 : 0.01) * EQ_FREQ_IDX_MAX * (we.deltaY < 0 ? 1 : -1);
      applyVal(eqIdxToHz(eqHzToIdx(parseFloat(s.value)) + share));
      return;
    }
    const min = parseFloat(s.min);
    const max = parseFloat(s.max);
    const range = Number.isFinite(min) && Number.isFinite(max) ? max - min : 100;
    let step = parseFloat(s.step);
    if (!Number.isFinite(step) || step <= 0) step = range / 100 || 1;
    applyVal(parseFloat(s.value) + (we.shiftKey ? step / 10 : step) * (we.deltaY < 0 ? 1 : -1));
  }, { signal, passive: false });

  // scale="log": las teclas mueven una fracción del travel (1 %, 10 % con
  // Shift o Page) en vez de un paso fijo de Hz. En escala lineal el step
  // nativo ya cumple ese rol; acá el step es 1/1000 del recorrido, que a
  // 100 Hz serían 10 Hz y a 10 kHz también 10 Hz — muy fino y muy grueso
  // a la vez. Home/End siguen siendo nativos (índice 0 / 1000 = 20 / 20 kHz).
  if (isEqFreqSlider(s)) {
    s.addEventListener('keydown', (e: KeyboardEvent) => {
      const up = e.key === 'ArrowUp' || e.key === 'ArrowRight';
      const down = e.key === 'ArrowDown' || e.key === 'ArrowLeft';
      const page = e.key === 'PageUp' || e.key === 'PageDown';
      if (!up && !down && !page) return;
      e.preventDefault();
      // BUGFIX (doble paso por tecla): este handler YA movió el slider — sin
      // stopPropagation, la pulsación seguía burbujeando al handler global de
      // keyboard-shortcuts (adjustFocusedSlider), que le sumaba +1 Hz encima
      // y despachaba OTRO input+change (doble commit por tecla).
      e.stopPropagation();
      const dir = up || e.key === 'PageUp' ? 1 : -1;
      const share = (page || e.shiftKey ? 0.1 : 0.01) * EQ_FREQ_IDX_MAX * dir;
      applyVal(eqIdxToHz(eqHzToIdx(parseFloat(s.value)) + share));
    }, { signal });
  }

  // C4.1: Shift+arrastre = ajuste fino (10× más lento que el nominal).
  let dragId = -1;
  let dragStartX = 0;
  let dragStartVal = 0;
  s.addEventListener('pointerdown', (e) => {
    const pe = e as PointerEvent;
    if (!pe.shiftKey || pe.button !== 0) return;
    pe.preventDefault();
    try { s.setPointerCapture(pe.pointerId); } catch (_) { /* pointer liberado */ }
    s.focus();
    dragId = pe.pointerId;
    dragStartX = pe.clientX;
    dragStartVal = parseFloat(s.value);
    s.style.cursor = 'ew-resize';
    showTip(s, fmt(dragStartVal));
  }, { signal });
  s.addEventListener('pointermove', (e) => {
    const pe = e as PointerEvent;
    if (pe.pointerId !== dragId) return;
    const min = parseFloat(s.min);
    const max = parseFloat(s.max);
    const range = Number.isFinite(min) && Number.isFinite(max) ? max - min : 100;
    if (isEqFreqSlider(s)) {
      // dragStartVal está en Hz; el travel (range) es el índice log.
      applyVal(eqIdxToHz(eqHzToIdx(dragStartVal) + ((pe.clientX - dragStartX) / 200) * EQ_FREQ_IDX_MAX * 0.1));
      return;
    }
    applyVal(dragStartVal + ((pe.clientX - dragStartX) / 200) * range * 0.1);
  }, { signal });
  const endDrag = (e: PointerEvent): void => {
    if (e.pointerId !== dragId) return;
    dragId = -1;
    s.style.cursor = '';
    window.setTimeout(() => { if (tipFor === s && dragId === -1) hideTip(); }, 600);
  };
  s.addEventListener('pointerup', endDrag, { signal });
  s.addEventListener('pointercancel', endDrag, { signal });

  // C4.1: tooltip con valor+unidad tras ~250 ms de hover.
  let hovered = false;
  s.addEventListener('pointerenter', () => {
    hovered = true;
    window.clearTimeout(tipTimer);
    tipTimer = window.setTimeout(() => { if (hovered) showTip(s, fmt(parseFloat(s.value))); }, 250);
  }, { signal });
  s.addEventListener('pointerleave', () => {
    hovered = false;
    window.clearTimeout(tipTimer);
    if (tipFor === s && dragId === -1) hideTip();
  }, { signal });

  // Pintado inicial (comportamiento previo) + title descubrible (R7.12).
  syncPct(parseFloat(s.value));
  const initial = fmt(parseFloat(s.value));
  if (v) v.textContent = initial;
  s.title = titleText(initial);
  if (isEqFreqSlider(s)) s.setAttribute('aria-valuetext', initial);
}

sliders.forEach(([sid, vid, fmt]) => {
  const s = document.getElementById(sid) as HTMLInputElement | null;
  const v = document.getElementById(vid);
  if (!s || !v) return;
  bindSliderGrammar(s, v, fmt);
});

// ── Sliders inline (referencia) ────────────────────────────────────────

const inlineSliders: Array<[string, string, Fmt]> = [
  ['s-normalize-lufs', 'v-normalize-lufs', (v) => parseFloat(String(v)).toFixed(1) + ' LUFS'],
  ['s-uselufs-sensitivity', 'v-uselufs-sensitivity', (v) => Math.round(Number(v)) + '%'],
  ['s-band-count', 'v-band-count', (v) => Math.round(Number(v)).toString()],
  ['s-ref-loudness-sensitivity', 'v-ref-loudness-sensitivity', (v) => Math.round(Number(v)) + '%'],
  ['s-ref-fixed-lufs-value', 'v-ref-fixed-lufs', (v) => parseFloat(String(v)).toFixed(1) + ' LUFS'],
  ['s-ref-max-lufs', 'v-ref-max-lufs', (v) => parseFloat(String(v)).toFixed(1) + ' LUFS'],
  ['s-ref-eq-passes', 'v-ref-eq-passes', (v) => Math.round(Number(v)).toString()],
  ['s-ref-crest-amount', 'v-ref-crest-amount', (v) => Math.round(Number(v)).toString()],
  ['s-ref-spectral-dyn-amount', 'v-ref-spectral-dyn-amount', (v) => Math.round(Number(v)).toString()],
  ['s-ref-spectral-dyn-bins', 'v-ref-spectral-dyn-bins', (v) => Math.round(Number(v)).toString()],
  ['s-ref-parallel-mix', 'v-ref-parallel-mix', (v) => Math.round(Number(v)).toString()],
  ['s-ref-parallel-thr', 'v-ref-parallel-thr', (v) => parseFloat(String(v)).toFixed(0) + ' dB'],
  ['s-ref-parallel-ratio', 'v-ref-parallel-ratio', (v) => parseFloat(String(v)).toFixed(1) + ':1'],
  ['s-ref-parallel-makeup', 'v-ref-parallel-makeup', (v) => Math.round(Number(v)).toString()],
  ['s-ref-mb-sat-mix', 'v-ref-mb-sat-mix', (v) => Math.round(Number(v)).toString()],
  ['s-ref-mb-sat-low', 'v-ref-mb-sat-low', (v) => Math.round(Number(v)).toString()],
  ['s-ref-mb-sat-mid', 'v-ref-mb-sat-mid', (v) => Math.round(Number(v)).toString()],
  ['s-ref-mb-sat-high', 'v-ref-mb-sat-high', (v) => Math.round(Number(v)).toString()],
  ['s-ref-gentle-ceil', 'v-ref-gentle-ceil', (v) => parseFloat(String(v)).toFixed(1) + ' dB'],
  ['s-ref-gentle-rel', 'v-ref-gentle-rel', (v) => Math.round(Number(v)).toString()],
];

inlineSliders.forEach(([sid, vid, fmt]) => {
  const s = document.getElementById(sid) as HTMLInputElement | null;
  const v = document.getElementById(vid);
  if (!s || !v) return;
  bindSliderGrammar(s, v, fmt);
});

// ── Multiband tabs (ARIA tablist + roving tabindex + arrow keys) ──────

const mbTabs = Array.from(document.querySelectorAll<HTMLElement>('.mb-tab'));

function selectMbTab(idx: number): void {
  const tab = mbTabs[idx];
  if (!tab) return;
  // FIX revisión: validar ANTES de mutar clases; si falta data-band/panel se
  // conserva la UI anterior en vez de dejar todo sin panel activo (y sin throw).
  const band = tab.dataset.band;
  const panel = band ? document.getElementById(`mb-panel-${band}`) : null;
  if (!band || !panel) {
    console.error(`[LGMDM DOM CONTRACT] 02-sliders-ui: .mb-tab sin data-band o panel mb-panel-${band ?? '?'} no encontrado`);
    return;
  }
  mbTabs.forEach((t, i) => {
    const selected = i === idx;
    t.classList.toggle('active', selected);
    t.setAttribute('aria-selected', String(selected));
    t.setAttribute('tabindex', selected ? '0' : '-1');
  });
  document.querySelectorAll<HTMLElement>('.mb-panel').forEach((p) => p.classList.remove('active'));
  panel.classList.add('active');
}

mbTabs.forEach((tab, idx) => {
  tab.addEventListener('click', () => selectMbTab(idx), { signal });
  tab.addEventListener('keydown', (e) => {
    const ne = e as KeyboardEvent;
    if (ne.key === 'ArrowRight' || ne.key === 'ArrowDown') {
      ne.preventDefault();
      const next = (idx + 1) % mbTabs.length;
      selectMbTab(next);
      mbTabs[next]?.focus();
    } else if (ne.key === 'ArrowLeft' || ne.key === 'ArrowUp') {
      ne.preventDefault();
      const prev = (idx - 1 + mbTabs.length) % mbTabs.length;
      selectMbTab(prev);
      mbTabs[prev]?.focus();
    } else if (ne.key === 'Home') {
      ne.preventDefault();
      selectMbTab(0);
      mbTabs[0]?.focus();
    } else if (ne.key === 'End') {
      ne.preventDefault();
      selectMbTab(mbTabs.length - 1);
      mbTabs[mbTabs.length - 1]?.focus();
    }
  }, { signal });
});

// ── Workflow rail / etapas ─────────────────────────────────────────────

const workflowCards = Array.from(document.querySelectorAll<HTMLDetailsElement>('.process-card-collapsible'));
const workflowChips = Array.from(document.querySelectorAll<HTMLElement>('.workflow-chip'));

function syncWorkflowState(): void {
  const openIndex = workflowCards.findIndex((card) => card.open);
  const currentIndex = openIndex >= 0 ? openIndex : 0;
  workflowChips.forEach((chip, index) => {
    chip.classList.toggle('active', index === currentIndex);
    chip.classList.toggle('done', index < currentIndex);
    chip.style.cursor = 'pointer';
  });
}

workflowCards.forEach((card, index) => {
  card.addEventListener('toggle', syncWorkflowState, { signal });
  card.dataset.stageIndex = String(index);
});

workflowChips.forEach((chip, index) => {
  chip.setAttribute('role', 'button');
  chip.setAttribute('tabindex', '0');
  chip.setAttribute('aria-label', `Ir al paso ${index + 1}`);
  chip.addEventListener('click', () => {
    workflowCards.forEach((card, cardIndex) => {
      card.open = cardIndex === index;
    });
    syncWorkflowState();
  }, { signal });
  chip.addEventListener('keydown', (e) => {
    const ne = e as KeyboardEvent;
    if (ne.key === 'Enter' || ne.key === ' ') {
      ne.preventDefault();
      chip.click();
    }
  }, { signal });
});

syncWorkflowState();

// ── CTA "Ir a Presets" desde empty state del workspace ────────────────

document.getElementById('gotoPresetsSidebar')?.addEventListener('click', () => {
  const grid = document.getElementById('presetGrid');
  if (grid) {
    grid.scrollIntoView({ behavior: 'smooth', block: 'start' });
    const first = grid.querySelector<HTMLElement>('.preset-btn');
    if (first) setTimeout(() => first.focus({ preventScroll: true }), 250);
  }
}, { signal });

// ── API pública (window.LGMDM.sliders) ─────────────────────────────────

function getValues(): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [sid] of sliders) {
    const el = document.getElementById(sid) as HTMLInputElement | null;
    if (el) out[sid] = parseFloat(el.value);
  }
  for (const [sid] of inlineSliders) {
    const el = document.getElementById(sid) as HTMLInputElement | null;
    if (el) out[sid] = parseFloat(el.value);
  }
  return out;
}

function setValues(values: Record<string, number>): void {
  for (const [id, val] of Object.entries(values)) {
    const el = document.getElementById(id) as HTMLInputElement | null;
    if (el) {
      el.value = String(val);
      el.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }
}

function teardown(): void {
  controller.abort();
}

// HMR idempotency: si el módulo se re-ejecuta, abortamos el controller anterior
if (lg.slidersBound) {
  // No podemos acceder al controller anterior (es local), pero los listeners
  // con signal:{signal} no se re-bindearán si el módulo viejo fue GC'd.
  // El nuevo controller empieza limpio.
}
lg.slidersBound = true;

// Exponer API
const slidersApi = (lg.sliders = lg.sliders || {}) as Record<string, unknown>;
(slidersApi as { init: () => void }).init = () => {
  // Re-init si es necesario (los listeners ya están bindados por el side-effect).
};
(slidersApi as { getValues: () => Record<string, number> }).getValues = getValues;
(slidersApi as { setValues: (v: Record<string, number>) => void }).setValues = setValues;
(slidersApi as { teardown: () => void }).teardown = teardown;

// Cleanup en beforeunload
window.addEventListener('beforeunload', teardown, { once: true });
