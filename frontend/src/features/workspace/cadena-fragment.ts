// cadena-fragment.ts — inyección diferida de los paneos Cadena y Salida.
//
// El markup completo (~49KB) ya no viene en index.html: vive en
// src/data/cadena-html.ts (chunk lazy vía import()). Este loader lo
// inyecta en los shells <details> vacíos al activar Cadena/Salida, al
// necesitarlo un flujo async (apply/collect/preview), o en idle (≤2s).
// Al completar, despacha 'lgmdm:cadena-injected' para que sliders-ui
// (fills), eq-waveform (draw+RO) y chain-family-tabs (agrupación)
// inicialicen sobre el DOM ya presente.

let cadPromise: Promise<void> | null = null;
let injected = false;

export function isCadenaInjected(): boolean {
  return injected;
}

function injectInto(id: string, html: string): void {
  const shell = document.getElementById(id);
  if (!shell || shell.dataset.injected === '1' || shell.children.length > 0) return;
  const tpl = document.createElement('template');
  tpl.innerHTML = html;
  const el = tpl.content.firstElementChild;
  if (!el || !(el instanceof HTMLElement)) return;
  el.dataset.injected = '1';
  shell.replaceWith(el);
}

export function ensureCadenaFragment(): Promise<void> {
  cadPromise ??= (async () => {
    const { CADENA_DETAILS_HTML, SALIDA_DETAILS_HTML } = await import('../../data/cadena-html');
    injectInto('pasoCadena', CADENA_DETAILS_HTML);
    injectInto('pasoSalida', SALIDA_DETAILS_HTML);
    injected = true;
    window.dispatchEvent(new CustomEvent('lgmdm:cadena-injected'));
  })().catch((err) => {
    cadPromise = null;
    throw err;
  });
  return cadPromise;
}

// Auto-inyección en idle al importar este módulo (tabs-handler lo importa
// estático): el fragmento está listo mucho antes del primer uso real.
if (typeof window.requestIdleCallback === 'function') {
  window.requestIdleCallback(() => { void ensureCadenaFragment().catch(() => {}); }, { timeout: 2000 });
} else {
  setTimeout(() => { void ensureCadenaFragment().catch(() => {}); }, 1500);
}
