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
  if (typeof value !== 'number') return String(value);
  // Unidades por SUFIJO/semántica del parámetro (no por substring a ciegas):
  // `air`/`ceiling`/`target_peak` son dB (antes " Hz"), `width` es
  // multiplicador ×, `mb_sat_*_drive` es fracción 0..1 → %, los *_db van con
  // unidad y los adimensionales (blend, thresholds 0..1) sin ella.
  if (key.endsWith('_lufs') || key.includes('lufs') || key.includes('loudness_target')) {
    return `${value.toFixed(1)} LUFS`;
  }
  if (key.endsWith('_q')) return `Q ${value.toFixed(2)}`;             // unidad protegida
  if (key.includes('drive')) return `${Math.round(value * 100)} %`;    // unidad protegida
  if (key.includes('ratio')) return `${value.toFixed(1)}:1`;
  if (key === 'width' || key.includes('width')) return `${value.toFixed(2)} ×`;
  if (
    key.endsWith('_ms') || key === 'lrelease' ||
    key.includes('attack') || key.includes('release')
  ) {
    return `${value} ms`;
  }
  if (
    key.includes('freq') || key.endsWith('_hz') ||
    key === 'hp' || key === 'hp_cutoff'
  ) {
    return `${value} Hz`;
  }
  if (key.endsWith('_db') || key === 'air' || key === 'ceiling' || key === 'target_peak') {
    return `${value.toFixed(1)} dB`;
  }
  return String(value);   // adimensional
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
  if (Array.isArray(v)) {
    if (key === 'band_gains_array') {
      const activas = v.filter((b) => b && (b as { gain_db?: number }).gain_db
        && Math.abs((b as { gain_db?: number }).gain_db as number) > 0).length;
      return `${v.length} bandas (${activas} con ganancia)`;
    }
    return `${v.length} elementos`;
  }
  const n = typeof v === 'number' ? v : parseFloat(String(v));
  if (key.includes('ratio') && Number.isFinite(n)) return `Ratio ${formatParamValue(n, key)}`;
  if (key.includes('threshold_db') && Number.isFinite(n)) return `Threshold ${formatParamValue(n, key)}`;
  if (key.includes('attack_ms') && Number.isFinite(n)) return `Attack ${formatParamValue(n, key)}`;
  if (key.includes('release_ms') && Number.isFinite(n)) return `Release ${formatParamValue(n, key)}`;
  return formatParamValue(v, key);
}
