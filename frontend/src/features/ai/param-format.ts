// features/ai/param-format.ts — formateo ÚNICO de valores de parámetro.
//
// BUGFIX (A2-M10, dedup ×3): formatParamValue existía en 3 copias divergentes
// (assistant.ts, params-builder.ts, reference-mastering.ts), cada una con
// reglas distintas para los mismos keys: el mismo `ceiling` salía "dB" en un
// sitio y " Hz" en otro; `drive` como % en uno y dB en otro. Un solo contrato:
//
//   formatParamValue(value, key)  → "Q 0.71" / "12 %" / "-14.0 LUFS" / …
//   formatParamEntry(value, key)  → con etiqueta y casos de array (salida de
//                                   chat/resumen: "Ratio 3.0:1", "5 bandas…")
//
// Unidades protegidas (contrato del proyecto, jamás alterar):
//   dr-meter LU · Crest dB · drive % · Q x.xx

export function formatParamValue(value: unknown, key: string): string {
  // BUGFIX (panel de confirmación del matching por referencia): los valores que
  // nacen en <input> viajan como STRINGS ("3", "0.60", "0.070") y el resto como
  // números — con el chequeo `typeof value !== 'number'` previo, los strings
  // salían crudos: "EQ Boost máx 3" sin unidad (vs "Parallel thr -20.0 dB" con
  // ella) y `band_gains_array` como "[object Object],[object Object],…".
  // Coerción numérica + formato de arrays ACÁ (única fuente de verdad).
  if (typeof value === 'boolean') return value ? 'Sí' : 'No';
  if (Array.isArray(value)) {
    if (key === 'band_gains_array') {
      const activas = value.filter((b) => {
        const g = (b as { gain_db?: number } | null)?.gain_db;
        return typeof g === 'number' && Math.abs(g) > 0;
      }).length;
      return `${value.length} bandas (${activas} con ganancia)`;
    }
    return `${value.length} elementos`;
  }
  const num =
    typeof value === 'number'
      ? value
      : (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))
          ? Number(value)
          : NaN);
  if (!Number.isFinite(num)) return String(value);
  const v = num;
  // Unidades por SUFIJO/semántica del parámetro (no por substring a ciegas):
  // `air`/`ceiling`/`target_peak` son dB (antes " Hz"), `width` es
  // multiplicador ×, `mb_sat_*_drive` es fracción 0..1 → %, los *_db van con
  // unidad y los adimensionales (blend, thresholds 0..1) sin ella.
  if (key.endsWith('_lufs') || key.includes('lufs') || key.includes('loudness_target')) {
    return `${v.toFixed(1)} LUFS`;
  }
  if (key.endsWith('_q')) return `Q ${v.toFixed(2)}`;             // unidad protegida
  if (key.includes('drive')) return `${Math.round(v * 100)} %`;    // unidad protegida
  // Amplitudes lineales del motor (ratio de 0 dBFS: 0.95 = -0.4 dBFS):
  // caían en la rama dB y la tarjeta mostraba "0.9 dB" por un 0.9 LINEAL
  // (= -0.9 dBFS) — unidad falsa. Se muestran con su escala real + dBFS.
  if (key === 'target_peak' || key === 'limiter_ceiling' || key === 'clipper_ceiling' || key === 'ceiling') {
    return `${v.toFixed(2)} (${(20 * Math.log10(Math.max(v, 1e-6))).toFixed(1)} dBFS)`;
  }
  if (key.includes('ratio')) return `${v.toFixed(1)}:1`;
  if (key === 'width' || key.includes('width')) return `${v.toFixed(2)} ×`;
  if (
    key.endsWith('_ms') || key === 'lrelease' ||
    key.includes('attack') || key.includes('release')
  ) {
    return `${v} ms`;
  }
  if (
    key.includes('freq') || key.endsWith('_hz') ||
    key === 'hp' || key === 'hp_cutoff'
  ) {
    return `${v} Hz`;
  }
  if (key.endsWith('_db') || key === 'air') {
    return `${v.toFixed(1)} dB`;
  }
  return String(v);   // adimensional
}

const DITHER_MODE_LABELS: Record<string, string> = {
  none: 'Sin dither', rpwp: 'RPWP', tpdf: 'TPDF', shibata: 'Shibata', shaped: 'Shaped',
};

/** Entrada con etiqueta para salidas de chat/resumen (era la copia divergente
 *  de params-builder): etiqueta legible + casos de array. */
export function formatParamEntry(v: unknown, key: string): string {
  if (key === 'dither_mode') {
    return typeof v === 'string' ? (DITHER_MODE_LABELS[v] || v) : String(v);
  }
  const n = typeof v === 'number' ? v : parseFloat(String(v));
  if (key.includes('ratio') && Number.isFinite(n)) return `Ratio ${formatParamValue(n, key)}`;
  if (key.includes('threshold_db') && Number.isFinite(n)) return `Threshold ${formatParamValue(n, key)}`;
  if (key.includes('attack_ms') && Number.isFinite(n)) return `Attack ${formatParamValue(n, key)}`;
  if (key.includes('release_ms') && Number.isFinite(n)) return `Release ${formatParamValue(n, key)}`;
  return formatParamValue(v, key);
}
