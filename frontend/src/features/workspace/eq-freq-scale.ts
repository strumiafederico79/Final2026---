// features/workspace/eq-freq-scale.ts — escala logarítmica de frecuencia.
//
// Regla audio-ui `values-log-scale-frequency` (impact: MEDIUM):
//   "Hearing is logarithmic. On a linear 20 Hz to 20 kHz knob, the whole
//    musical range sits in the first few degrees."
//
// Los 6 sliders de frecuencia del EQ (s-eq1freq … s-eq6freq) iban de 20 a
// 20000 Hz en línea recta con step="10":
//   • 20–2000 Hz (donde vive el material musical) ocupaba el 9.9 % del travel;
//   • entre 20 y 100 Hz cabían solo 8 posiciones — todo el bass, 8 destinos;
//   • a 10 kHz el step de 10 Hz era inútil, a 40 Hz era el 25 % de la nota.
//
// Estrategia: el dominio NATIVO del <input> pasa a ser un índice log
// [0 … 10000], de modo que thumb, fill (`--pct`) y flechas reparten el travel
// en escala logarítmica; pero el accessor `value` de la instancia se
// redefinido para seguir exponiendo Hz. Así los ~10 lectores/escritores
// existentes — params-builder, eq-waveform, meters-dashboard (que solo
// adjunta listeners), presets/save, master-visual-suite y premium-suite —
// siguen viendo Hz sin que haya que tocarlos.
//
// El atributo HTML `value` (y por lo tanto `defaultValue`, que es lo que el
// menú contextual usa para "restablecer") queda escrito en Hz.

/** Posiciones del recorrido logarítmico (índice nativo 0 … 10000). */
export const EQ_FREQ_IDX_MAX = 10000;

const EQ_FREQ_MIN = 20;
const EQ_FREQ_MAX = 20000;
const LOG_SPAN = Math.log(EQ_FREQ_MAX / EQ_FREQ_MIN);

const EQ_FREQ_ID = /^s-eq[1-6]freq$/;

/** true si el elemento es uno de los 6 sliders de frecuencia del EQ. */
export function isEqFreqSlider(el: unknown): boolean {
  return el instanceof HTMLInputElement && EQ_FREQ_ID.test(el.id);
}

/** Índice log → Hz. Fuera de [0, EQ_FREQ_IDX_MAX] se recorta (igual que el nativo). */
export function eqIdxToHz(idx: number): number {
  const t = Math.min(1, Math.max(0, idx / EQ_FREQ_IDX_MAX));
  return EQ_FREQ_MIN * Math.exp(LOG_SPAN * t);
}

/** Hz → índice log, redondeado a la grilla nativa y recortado al rango. */
export function eqHzToIdx(hz: number): number {
  const n = Number(hz);
  if (!Number.isFinite(n)) return 0;
  const clamped = Math.min(EQ_FREQ_MAX, Math.max(EQ_FREQ_MIN, n));
  return Math.round((Math.log(clamped / EQ_FREQ_MIN) / LOG_SPAN) * EQ_FREQ_IDX_MAX);
}

/**
 * Posición del fill `--pct` en % del travel, calculada en espacio log para
 * que coincida con la posición real del thumb (si se calculaba en Hz lineal
 * el rellón quedaba desfasado respecto al pulgar).
 */
export function eqFreqPct(hz: number): number {
  return (eqHzToIdx(hz) / EQ_FREQ_IDX_MAX) * 100;
}

// Accesor nativo de `value` en el prototipo: es el que lee/escribe el valor
// interno del input (el que el arrastre y las flechas mueven). Se captura una
// sola vez para no crear un lazo de recursión con el propio accessor.
const NATIVE_VALUE = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');

/**
 * Instala el dominio logarítmico en un input de frecuencia del EQ.
 *
 * Redefine `value` en la instancia (sombrea el accessor del prototipo):
 *   get → índice interno convertido a Hz
 *   set → Hz convertido a índice interno
 *
 * El valor interno sigue siendo lo que mueve el navegador al arrastrar o
 * pulsar flechas, así que `input.value` siempre devuelve Hz sea cual sea la
 * vía de escritura. Idempotente; devuelve false si no aplica.
 */
export function installEqFreqDomain(s: HTMLInputElement): boolean {
  if (!EQ_FREQ_ID.test(s.id)) return false;
  if (!NATIVE_VALUE || typeof NATIVE_VALUE.get !== 'function' || typeof NATIVE_VALUE.set !== 'function') {
    return false;
  }
  // Ya instalado (re-bind tras un innerHTML de las tabs Pro, etc.).
  if (Object.getOwnPropertyDescriptor(s, 'value')) return false;

  // El atributo del HTML está en Hz — es también el defaultValue. Se lee el
  // atributo y no `.value` porque, si el índice nativo fuera más estrecho que
  // el Hz original, el navegador ya lo habría recortado al parsear.
  const attr = s.getAttribute('value');
  const initialHz = Number(attr === null ? s.value : attr);
  if (!Number.isFinite(initialHz)) return false;

  Object.defineProperty(s, 'value', {
    configurable: true,
    enumerable: true,
    get(this: HTMLInputElement): string {
      const raw = NATIVE_VALUE.get?.call(this);
      return String(eqIdxToHz(Number(raw)));
    },
    set(this: HTMLInputElement, v: string): void {
      NATIVE_VALUE.set?.call(this, String(eqHzToIdx(Number(v))));
    },
  });

  // Reinterpreta el atributo (Hz) como Hz → índice.
  s.value = String(initialHz);
  return true;
}
