// upgrades.ts — pro upgrades (mini-metrics + undo patches)
//
// FIX P5: renderMini eliminado. Su destino #proMiniMetrics no existe en el
// DOM (ni index.html ni login.html): la función era un no-op silencioso en
// cada evento analysis-updated. Sin destino visible no hay nada que pintar.
// Para reponerla: crear el contenedor en index.html y restaurar el render
// (ya corregido con unidades C4.2: LUFS / dBTP / dB).
export {};
