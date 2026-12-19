// visualizer-helpers.ts — FFT/EQ/preview/A-B helpers

import { audioEngine } from '../../core/audio-engine';
import { lgmdm, type FftSeriesInput } from '../../core/lgmdm';
import { escapeHtml, getActiveWorkspaceOrBody } from '../../core/ui';
import { getPrefersReducedMotion, xFromFreq, fitCanvas } from '../../core/utils';
import type { ThemePalette } from '../../core/state';

// Migración U-2 (2026-12-11): sin `any` en este archivo. El namespace se
// lee del accesor único core/lgmdm; ui/utils se importan directo de core
// (sin pasar por el bridge); las series FFT y los payloads de análisis
// entran como `unknown` y se coercionan con helpers locales antes de
// interpolar/dibujar. Las declaraciones Window de renderFFT/Analysis*
// viven en analysis/view.ts y workspace/mastering-actions.ts — acá solo
// se declaran las que no declara ningún otro módulo.
declare global {
  interface Window {
    stopABPlayer?: () => void;
    setPreviewStatus?: (text: string) => void;
  }
}

(function () {
  const LGMDM = lgmdm();
  function themeColors(): ThemePalette {
    return window.themeColors?.() ?? ({} as ThemePalette);
  }

// DOM cache centralizado en 00-api.js.
// ── FFT ──────────────────────────────────────────────────────
// ── Visualizador de espectro en tiempo real (streaming chunk a chunk) ─────────
// Recibe el array bands_db (32 bandas log) que viene en metrics.spectrum
// y dibuja un bar graph animado sobre el canvas jobSpectrumCanvas.
// función de más abajo (canvas, dataL, dataR, sampleRate) que dibuja el
// espectro del monitor de entrada en vivo. Al haber DOS declaraciones
// "function drawLiveSpectrum" en el mismo scope global, la segunda
// pisaba a la primera (hoisting), y la llamada de acá (con 1 solo
// argumento, bandsDb) terminaba ejecutando la función equivocada —
// tratando el array bandsDb como si fuera un elemento <canvas>, lo que
// tiraba "canvas.getContext is not a function" cada vez que llegaba
// espectro por streaming durante el render. Se renombra a drawJobSpectrum
// para que ambas funciones convivan sin pisarse.
// ── Dynamic EQ — recomendación en vivo (resonancias / sibilancia) ───────────
// El servidor puede devolver recomendaciones de EQ junto con el análisis completo.
// (ver streaming_engine.py). Se recalcula cada ~6s de audio, no en cada chunk,
// así que comparamos por "summary" para no re-renderizar (y resetear el botón
// "Aplicado") en cada uno de los chunks que repiten la misma detección.
// ── FFT rendering ────────────────────────────────────────────
/** Coerciona un campo desconocido a number[] (no-finito ⇒ NaN, se saltea al dibujar). */
function toNumArray(v: unknown): number[] {
  if (!Array.isArray(v)) return [];
  return v.map((x) => {
    const n = Number(x);
    return Number.isFinite(n) ? n : NaN;
  });
}

interface FftSeriesNorm {
  label: string;
  color: string | undefined;
  freqs: number[];
  mags: number[];
}

/** Normaliza series FFT (posiblemente JSON crudo) a label/color/arrays numéricos. */
function normalizeSeries(series: FftSeriesInput[]): FftSeriesNorm[] {
  if (!Array.isArray(series)) return [];
  return series.map((s) => {
    const data = (s && typeof s === 'object' ? s.data : undefined) as
      { magnitudes_db?: unknown; frequencies_hz?: unknown } | null | undefined;
    return {
      label: s && typeof s.label === 'string' ? s.label : '',
      color: s && typeof s.color === 'string' ? s.color : undefined,
      freqs: toNumArray(data?.frequencies_hz),
      mags: toNumArray(data?.magnitudes_db),
    };
  });
}

function drawFFTOnCanvas(canvas: HTMLCanvasElement, seriesInput: FftSeriesInput[]): void {
  const series = normalizeSeries(seriesInput);
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const cssWidth = canvas.clientWidth || 600,
    cssHeight = 220;
  fitCanvas(canvas, cssWidth, cssHeight, dpr, 'none');
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, cssWidth, cssHeight);
  const allDb: number[] = series.flatMap((s) => s.mags.filter(Number.isFinite));
  const minDb = Math.min(...allDb, -80),
    maxDb = Math.max(...allDb, -10);
  const padL = 36,
    padB = 18,
    padT = 8,
    padR = 8;
  const plotW = cssWidth - padL - padR,
    plotH = cssHeight - padT - padB;
  const theme = themeColors();
  const colorOf = (c: string | undefined): string => {
    if (!c) return theme.accent;
    const m = c.match(/var\((--[a-z0-9-]+)\)/);
    return m ? theme.get(m[1]) : c;
  };
  const borderColor = theme.border,
    mutedColor = theme.muted;
  ctx.strokeStyle = borderColor;
  ctx.fillStyle = mutedColor;
  ctx.font = "10px monospace";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const db = maxDb - (i / 4) * (maxDb - minDb);
    const y = padT + (i / 4) * plotH;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + plotW, y);
    ctx.stroke();
    ctx.fillText(Math.round(db) + "dB", 2, y + 3);
  }
  const freqs = series[0]?.freqs ?? [];
  if (freqs.length === 0) return;
  const fMin = Math.max(freqs[0], 20),
    fMax = freqs[freqs.length - 1];
  [20, 100, 1000, 10000, 20000].forEach((f) => {
    if (f < fMin || f > fMax) return;
    const x = xFromFreq(f, padL, plotW, Math.log10(fMin), Math.log10(fMax));
    ctx.beginPath();
    ctx.moveTo(x, padT);
    ctx.lineTo(x, padT + plotH);
    ctx.stroke();
    ctx.fillText(f >= 1000 ? String(f / 1000) + "k" : String(f), x - 8, cssHeight - 4);
  });
  series.forEach((s) => {
    const freqs = s.freqs,
      mags = s.mags;
    ctx.beginPath();
    ctx.strokeStyle = colorOf(s.color);
    ctx.lineWidth = 2;
    freqs.forEach((f: number, i: number) => {
      if (!Number.isFinite(f) || !Number.isFinite(mags[i])) return;
      const x = xFromFreq(Math.max(f, fMin), padL, plotW, Math.log10(fMin), Math.log10(fMax));
      const norm = (mags[i] - minDb) / (maxDb - minDb);
      const y = padT + plotH - Math.max(0, Math.min(1, norm)) * plotH;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });
  let lx = padL + 6,
    ly = padT + 6;
  series.forEach((s) => {
    ctx.fillStyle = colorOf(s.color);
    ctx.fillRect(lx, ly - 7, 8, 8);
    ctx.fillStyle = mutedColor;
    ctx.fillText(s.label, lx + 12, ly);
    lx += 12 + ctx.measureText(s.label).width + 16;
  });
}

function renderFFT(series: FftSeriesInput[]): void {
  const wrap = document.createElement("div");
  wrap.className = "fft-wrap";
  const legendHtml = normalizeSeries(series)
    .map(
      (s) =>
        `<span style="color:${s.color || "var(--ui-accent)"}">■</span> <span class="lgjs-s-e8faeec7">${escapeHtml(s.label)}</span>`,
    )
    .join("");
  wrap.innerHTML = `<h3>Spectrum Analyzer (FFT)</h3><canvas></canvas><div class="lgjs-s-acef0958">${legendHtml}</div>`;
  analysisTarget().appendChild(wrap);
  drawFFTOnCanvas(wrap.querySelector("canvas") as HTMLCanvasElement, series);
}

// Contenedor de los resultados de ANÁLISIS (post-mastering, comparación
// antes/después, metering, FFT…).
// BUGFIX ("el análisis del post mastering con referencia sale roto"): las 5
// inyecciones de este módulo iban a getContent() = #analysisDynamicContent —
// el contenedor del tab Analysis, OCULTO cuando el usuario está en Console
// (el caso del post-mastering con ref: el panel de match aparece en el
// workspace activo y el análisis desaparecía al tab invisible — mismo linaje
// que el panel de confirmación invisible de la tanda anterior). Receta
// canónica: si el usuario está EN Analysis se respeta su contenedor dinámico
// (orden interno del tab); si no, el workspace activo — los paneles nacen
// VISIBLES.
function analysisTarget(): HTMLElement {
  if (document.body.dataset.workspace === 'analysis') {
    const dyn = document.getElementById('analysisDynamicContent');
    if (dyn) return dyn;
  }
  return getActiveWorkspaceOrBody();
}

function metricsHtml(a: Record<string, unknown>, b: Record<string, unknown> | null): string {
  // Los valores vienen de JSON del backend: coerción numérica explícita
  // antes de interpolar en innerHTML (defensa 3.3). No-finito ⇒ '—'.
  const num = (v: unknown): number | null => {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  };
  const fmtUnit = (unit: string) => (v: unknown): string => {
    const n = num(v);
    return n === null ? '—' : `${n} ${unit}`;
  };
  type MetricRow = [string, unknown, unknown, (v: unknown) => string, (v: unknown) => string];
  const rows: MetricRow[] = [
    [
      "LUFS",
      a.lufs,
      b?.lufs,
      fmtUnit("LUFS"),
      (v) => { const n = num(v); return n !== null && n >= -14 && n <= -8 ? "good" : n !== null && n >= -18 && n < -14 ? "warn" : "bad"; },
    ],
    ["RMS", a.rms_db, b?.rms_db, fmtUnit("dB"), () => "neutral"],
    ["Peak", a.peak_db, b?.peak_db, fmtUnit("dBFS"), (v) => { const n = num(v); return n !== null && n > -0.5 ? "warn" : "good"; }],
    [
      "Rango dinámico",
      a.dynamic_range_db,
      b?.dynamic_range_db,
      fmtUnit("dB"),
      (v) => { const n = num(v); return n === null ? "neutral" : n < 6 ? "bad" : n <= 12 ? "good" : "warn"; },
    ],
    ["BPM", a.bpm, b?.bpm, (v) => { const n = num(v); return n === null ? '—' : `${n}`; }, () => "neutral"],
    ["Duración", a.duration_sec, null, fmtUnit("s"), () => "neutral"],
    ["Sample rate", a.sample_rate, null, fmtUnit("Hz"), () => "neutral"],
    ["Canales", a.channels, null, (v) => (num(v) === 1 ? "Mono" : "Estéreo"), () => "neutral"],
  ];
  return rows
    .map(
      ([label, va, vb, fmt, cls]) => {
        const na = num(va);
        const nb = num(vb);
        const delta = b && nb !== null && na !== null
          ? ' <span class="delta ' + (nb > na ? "up" : "down") + '">' + (nb > na ? "+" : "") + (nb - na).toFixed(1) + "</span>"
          : "";
        return `<div class="metric-row"><span class="metric-label">${label}</span><span class="metric-value ${cls(va)}">${fmt(va)}${delta}</span></div>`;
      },
    )
    .join("");
}

// ── Análisis perceptual ("oídos" de Laia) ────────────────────────
const PERCEPTUAL_LABELS = {
  clarity: "Claridad",
  dynamic_feel: "Dinámica",
  tonal_balance: "Balance tonal",
  stereo_coherence: "Coherencia estéreo",
  instrumental_definition: "Definición",
  presence_feel: "Presencia",
  mix_cohesion: "Cohesión de mezcla",
  frequency_balance: "Balance de frecuencias",
  headroom_feel: "Headroom",
};

// Qué valor de cada dimensión se considera "problemático" a simple vista
// (colorea la fila en rojo/amarillo); el resto queda neutral (no hay un
// valor objetivamente "malo" — depende del género).
const PERCEPTUAL_BAD_VALUES: Record<string, string[]> = {
  clarity: ["muddy", "harsh"],
  stereo_coherence: ["phase_issues"],
  mix_cohesion: ["over_compressed", "disconnected"],
  headroom_feel: ["cramped"],
};
const PERCEPTUAL_WARN_VALUES: Record<string, string[]> = {
  presence_feel: ["in_your_face"],
};

function perceptualValueClass(key: string, value: string): string {
  if (PERCEPTUAL_BAD_VALUES[key]?.includes(value)) return "bad";
  if (PERCEPTUAL_WARN_VALUES[key]?.includes(value)) return "warn";
  return "neutral";
}

function perceptualPanelHtml(a: Record<string, unknown>, titleSuffix?: string): string {
  const rawP = a.perceptual;
  if (!rawP || typeof rawP !== 'object') return "";
  const p = rawP as Record<string, unknown>;
  const genre = typeof a.genre_detected === 'string' ? a.genre_detected : '';
  const genreConfN = Number(a.genre_confidence);
  const genreConf = a.genre_confidence != null && Number.isFinite(genreConfN) ? Math.round(genreConfN * 100) : null;
  const diagnosis = typeof a.perceptual_diagnosis === 'string' ? a.perceptual_diagnosis : '';
  const fatigueN = Number(p.fatigue_risk);
  const fatigue = Math.round((Number.isFinite(fatigueN) ? fatigueN : 0) * 100);
  const fatigueClass = fatigue >= 70 ? "bad" : fatigue >= 40 ? "warn" : "good";

  const rows = Object.entries(PERCEPTUAL_LABELS)
    .map(([key, label]) => {
      const val = p[key];
      if (val == null || val === "unknown") return "";
      const cls = perceptualValueClass(key, String(val));
      const text = escapeHtml(String(val).replace(/_/g, " "));
      return `<div class="metric-row"><span class="metric-label">${escapeHtml(label)}</span><span class="metric-value ${cls}">${text}</span></div>`;
    })
    .join("");

  return `
    <div class="analysis-panel perceptual-panel">
      <h3>👂 Cómo suena${titleSuffix ? " " + titleSuffix : ""}</h3>
      ${genre ? `<div class="perceptual-genre"><span class="perceptual-genre-tag">${escapeHtml(genre)}</span>${genreConf != null ? `<span class="perceptual-genre-conf">${escapeHtml(genreConf)}% confianza</span>` : ""}</div>` : ""}
      ${diagnosis ? `<p class="perceptual-diagnosis">${escapeHtml(diagnosis)}</p>` : ""}
      <div class="perceptual-fatigue">
        <span class="metric-label">Riesgo de fatiga</span>
        <div class="perceptual-fatigue-bar">
          <div class="perceptual-fatigue-fill ${fatigueClass}" style="width:${fatigue}%"></div>
        </div>
        <span class="metric-value ${fatigueClass}">${fatigue}%</span>
      </div>
      ${rows}
    </div>`;
}

function renderPerceptualStandalone(a: Record<string, unknown>): void {
  if (!a || !a.perceptual) return;
  const grid = document.createElement("div");
  grid.className = "analysis-grid";
  grid.innerHTML = perceptualPanelHtml(a);
  analysisTarget().appendChild(grid);
}

function renderAnalysisSingle(a: Record<string, unknown>): void {
  const grid = document.createElement("div");
  grid.className = "analysis-grid";
  grid.innerHTML = `<div class="analysis-panel"><h3>Métricas del audio</h3>${metricsHtml(a, null)}</div>${perceptualPanelHtml(a)}`;
  const target = analysisTarget();
  target.appendChild(grid);
  renderProfessionalMeter(a);
}

function renderAnalysisComparison(before: Record<string, unknown>, after: Record<string, unknown>): void {
  const grid = document.createElement("div");
  grid.className = "analysis-grid";
  grid.innerHTML = `<div class="analysis-panel"><h3>Antes</h3>${metricsHtml(before, null)}</div><div class="analysis-panel"><h3>Después</h3>${metricsHtml(after, before)}</div>${perceptualPanelHtml(after, "— Después")}`;
  const target = analysisTarget();
  target.appendChild(grid);
  renderProfessionalMeter(after);
  if (before.fft_spectrum && after.fft_spectrum) {
    renderFFT([
      { label: "Antes", data: before.fft_spectrum, color: "var(--ui-muted)" },
      { label: "Después", data: after.fft_spectrum, color: "var(--ui-accent)" },
    ]);
  }
}

// ── A/B Player con waveforms superpuestas ────────────────────
let _abOriginalBuf: AudioBuffer | null = null;   // AudioBuffer del original decodificado
let _abMasterBuf: AudioBuffer | null = null;   // AudioBuffer del master decodificado
let _abMode: "master" | "original" = "master";
let _abNode: AudioBufferSourceNode | null = null;   // AudioBufferSourceNode activo
let _abStartTime: number = 0;      // AudioContext.currentTime cuando arrancó la reproducción
let _abOffset: number = 0;      // posición en el buffer al momento de arrancar
let _abPlaying: boolean = false;
// FIX A7: handle del setTimeout(40) del crossfade A/B. Antes no se guardaba
// → si teardownAB corría en esos 40ms, _abPlay re-creaba _abNode y arrancaba
// playback post-teardown.
let _abFadeTimer: ReturnType<typeof setTimeout> | null = null;

// ── A/B loudness-matched (recomendación LANDR-gap #2) ───────────────────────
// El backend calcula ab_loudness_match al terminar cada master (LUFS de
// original y master medidos sobre las señales completas) y lo pasa acá. Sin
// match de nivel, el brazo más fuerte SIEMPRE "suena mejor" — el error
// clásico al juzgar un master de oído. Se igualan ambos brazos al LUFS del
// más quieto (sólo atenuación, nunca boost: no clipea el original ni
// disfraza el nivel real del master). Toggle en la UI del player A/B.
let _abMatch: import('../../core/lgmdm').ABLoudnessMatch | null = null;
let _abMatchEnabled = true;

function _abGainFor(mode: "master" | "original"): number {
  if (!_abMatch || !_abMatchEnabled) return 1;
  const db = mode === "master" ? _abMatch.master_gain_db : _abMatch.original_gain_db;
  // Sanity clamp: ganancias del backend son ≤ 0 dB; clamp defensivo por si
  // llega un valor corrupto de un backend viejo.
  return Math.pow(10, Math.max(-24, Math.min(0, db)) / 20);
}
let _abGain: GainNode | null = null;
let _abUiTimer: ReturnType<typeof setInterval> | null = null;

function renderABWaveforms(originalBuffer: AudioBuffer | null, masterBuffer: AudioBuffer | null): void {
  const canvas = document.getElementById("abWaveformCanvas") as HTMLCanvasElement | null;
  if (!canvas) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const W = canvas.clientWidth || 600;
  const H = canvas.clientHeight || 120;
  fitCanvas(canvas, W, H, dpr, 'none');
  const maybeCtx = canvas.getContext("2d");
  if (!maybeCtx) return;
  const ctx: CanvasRenderingContext2D = maybeCtx;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const theme = themeColors();
  ctx.fillStyle = theme.surface2;
  ctx.fillRect(0, 0, W, H);

  // Línea central
  ctx.strokeStyle = theme.border;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, H / 2);
  ctx.lineTo(W, H / 2);
  ctx.stroke();

  function drawBufferWaveform(buf: AudioBuffer, color: string, alpha: number, label: string): void {
    const data = buf.getChannelData(0);
    const step = Math.ceil(data.length / W);
    ctx.strokeStyle = color.startsWith("var(") ? theme.get(color.slice(4, -1)) : color;
    ctx.lineWidth = 1.2;
    ctx.globalAlpha = alpha;
    ctx.beginPath();
    for (let i = 0; i < W; i++) {
      let min = 1, max = -1;
      for (let j = 0; j < step; j++) {
        const v = data[i * step + j] || 0;
        if (v < min) min = v;
        if (v > max) max = v;
      }
      const yMin = (1 - (min + 1) / 2) * H;
      const yMax = (1 - (max + 1) / 2) * H;
      if (i === 0) ctx.moveTo(i, yMin);
      else ctx.lineTo(i, yMin);
      ctx.lineTo(i, yMax);
    }
    ctx.stroke();
    ctx.globalAlpha = 1;

    // Etiqueta de leyenda en el canvas
    ctx.fillStyle = color.startsWith("var(") ? theme.get(color.slice(4, -1)) : color;
    ctx.font = "10px monospace";
    ctx.fillText(label, W - 80, 14);
  }

  if (originalBuffer) drawBufferWaveform(originalBuffer, "var(--ui-muted)", 0.6, "Original");
  if (masterBuffer) drawBufferWaveform(masterBuffer, "var(--ui-accent-2)", 0.9, "Master");
}

// ── A/B player existente con integración de waveforms ────────
function _abGetCtx(): AudioContext {
  // V1: usar audioEngine.getContext() — antes leía (window.LGMDM).audio que
  // nunca se asigna → TypeError en el primer click A/B. Esto también consume
  // el import `audioEngine` de la línea 3 (antes dead import).
  const ctx = audioEngine.getContext();
  if (!_abGain || _abGain.context !== ctx) {
    _abGain = ctx.createGain();
    _abGain.connect(ctx.destination);
  }
  return ctx;
}

function _abCurrentPosition(): number {
  const ctx: AudioContext | undefined = LGMDM.state?.audio?.context;
  if (!_abPlaying || !ctx) return _abOffset;
  return _abOffset + (ctx.currentTime - _abStartTime);
}

function _abStop(): void {
  const wasPlaying = _abPlaying;
  if (_abNode) {
    try { _abNode.stop(); } catch(e) {}
    _abNode.disconnect();
    _abNode = null;
  }
  _abPlaying = false;
  if (wasPlaying) {
    try { window.dispatchEvent(new CustomEvent('lgmdm:playback-stopped', { detail: { source: 'ab-player' } })); } catch (_) {}
  }
}

function _abPlay(buf: AudioBuffer, offset: number): void {
  if (!buf) return;
  LGMDM.playback?.stopAll?.();
  const ctx = _abGetCtx();
  const gain = _abGain;
  if (!gain) return;
  // W2: ctx.resume() devuelve Promise flotante — atrapar reject para que no
  // quede "unhandled rejection" si el ctx se cierra entre el check y el resume.
  if (ctx.state === "suspended") void ctx.resume().catch(() => {});
  _abStop();
  _abOffset = Math.max(0, Math.min(offset, buf.duration - 0.01));
  _abNode = ctx.createBufferSource();
  _abNode.buffer = buf;
  _abNode.connect(gain);
  _abNode.start(0, _abOffset);
  _abStartTime = ctx.currentTime;
  _abPlaying = true;
  try { window.dispatchEvent(new CustomEvent('lgmdm:playback-started', { detail: { source: 'ab-player' } })); } catch (_) {}
  _abNode.onended = () => {
    _abPlaying = false;
    _abOffset = 0;
    if (_abNode) { try { _abNode.disconnect(); } catch (_) {} _abNode = null; }
    try { window.dispatchEvent(new CustomEvent('lgmdm:playback-stopped', { detail: { source: 'ab-player' } })); } catch (_) {}
    _updateABUI();
  };
}

function _abSetMode(mode: "master" | "original"): void {
  if (mode !== "master" && mode !== "original") return;
  const pos = _abCurrentPosition();
  _abMode = mode;
  const buf = _abMode === "master" ? _abMasterBuf : _abOriginalBuf;
  if (_abPlaying && buf) {
    _abStop();
    _abPlay(buf, pos);
    const ctx = _abGetCtx();
    if (_abGain && ctx) {
      _abGain.gain.cancelScheduledValues(ctx.currentTime);
      // FIX (recomendación #2): gain loudness-matched por brazo (antes: 1 fijo).
      _abGain.gain.setValueAtTime(_abGainFor(_abMode), ctx.currentTime);
    }
  } else {
    _abOffset = buf ? Math.max(0, Math.min(pos, Math.max(0, buf.duration - 0.01))) : pos;
  }
  _updateABUI();
}

function _abToggle(): void {
  const pos = _abCurrentPosition();
  const ctx = _abGetCtx();
  _abMode = _abMode === "master" ? "original" : "master";
  const buf = _abMode === "master" ? _abMasterBuf : _abOriginalBuf;
  if (_abPlaying) {
    if (!buf) { _updateABUI(); return; }
    // Fade out suave 30ms, cambia buffer, fade in — sin corte audible
    if (_abGain && ctx) {
      _abGain.gain.setTargetAtTime(0, ctx.currentTime, 0.015);
      _abFadeTimer = setTimeout(() => {
        _abFadeTimer = null;
        _abPlay(buf, pos);
        const currentCtx = _abGetCtx();
        // FIX (recomendación #2): el fade-in va al gain del brazo NUEVO
        // (loudness-matched), no a 1 fijo.
        if (currentCtx && _abGain) _abGain.gain.setTargetAtTime(_abGainFor(_abMode), currentCtx.currentTime, 0.015);
        _updateABUI();
      }, 40);
    } else {
      _abPlay(buf, pos);
      _updateABUI();
    }
  } else {
    _abOffset = pos;
    _updateABUI();
  }
}

function _updateABUI(): void {
  const isMaster = _abMode === "master";
  const buf = isMaster ? _abMasterBuf : _abOriginalBuf;
  const label = isMaster ? "🎚 Master" : "🎵 Original";
  const toggleLabel = isMaster ? "⇄ Escuchar Original" : "⇄ Escuchar Master";
  const pos = _abCurrentPosition();
  const dur = buf ? buf.duration : 0;
  const pct = dur > 0 ? Math.min(100, (pos / dur) * 100) : 0;

  const labelEl  = document.getElementById("abLabel");
  const toggleEl = document.getElementById("btnABToggle");
  const barEl    = document.getElementById("abProgressBar");
  const timeEl   = document.getElementById("abTimeReadout");
  const playEl   = document.getElementById("btnABPlay");

  // BUGFIX (a11y): abProgressWrap es role="slider" pero aria-valuenow quedaba
  // en 0 para siempre (solo se movía el width del div interno) — el SR
  // anunciaba "0" aunque la posición cambie, y sin unidad de tiempo.
  const wrapEl = document.getElementById("abProgressWrap");
  if (wrapEl) {
    wrapEl.setAttribute("aria-valuenow", String(Math.round(pct)));
    const fmtAB = (s: number): string => `${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,"0")}`;
    wrapEl.setAttribute("aria-valuetext", dur > 0 ? `${fmtAB(pos)} / ${fmtAB(dur)}` : "sin audio");
  }

  if (labelEl)  labelEl.textContent = label;
  if (labelEl)  labelEl.style.color = isMaster ? "var(--ui-accent)" : "var(--ui-muted)";
  if (toggleEl) toggleEl.textContent = toggleLabel;

  // FIX (recomendación LANDR-gap #2): estado del loudness match en la UI.
  const matchEl = document.getElementById("btnABMatch");
  const matchMetaEl = document.getElementById("abMatchMeta");
  if (matchEl) {
    if (!_abMatch) {
      matchEl.textContent = "⚖ Match: —";
      matchEl.style.opacity = "0.5";
      matchEl.setAttribute("aria-pressed", "false");
    } else {
      matchEl.textContent = _abMatchEnabled ? "⚖ Match: ON" : "⚖ Match: OFF";
      matchEl.style.opacity = _abMatchEnabled ? "1" : "0.6";
      matchEl.setAttribute("aria-pressed", String(_abMatchEnabled));
    }
  }
  if (matchMetaEl) {
    if (_abMatch) {
      const curDb = isMaster ? _abMatch.master_gain_db : _abMatch.original_gain_db;
      const shown = _abMatchEnabled ? `· ${curDb >= -0.05 ? "0.0" : curDb.toFixed(1)} dB en este brazo` : "· sin igualar";
      matchMetaEl.textContent =
        `⚖ master ${_abMatch.master_lufs.toFixed(1)} vs original ${_abMatch.original_lufs.toFixed(1)} LUFS ${shown}`;
    } else {
      matchMetaEl.textContent = "toggle sin corte";
    }
  }
  if (barEl)    barEl.style.width = pct.toFixed(1) + "%";
  if (timeEl && dur > 0) {
    const fmt = (s: number): string => `${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,"0")}`;
    timeEl.textContent = fmt(pos) + " / " + fmt(dur);
  }
  if (playEl)   playEl.textContent = _abPlaying ? "⏸" : "▶";

  // Actualizar waveform overlay
  const waveformCanvas = document.getElementById("abWaveformCanvas");
  if (waveformCanvas && _abOriginalBuf && _abMasterBuf) {
    renderABWaveforms(_abOriginalBuf, _abMasterBuf);
  }
}

const abApi = (LGMDM.ab ??= {});
abApi.setMode = _abSetMode;
abApi.getGainNode = () => _abGain;
abApi.isPlaying = () => _abPlaying;
// FIX (recomendación LANDR-gap #2): control programático del loudness match
// (consola, keyboard shortcuts, tests de UI).
abApi.setLoudnessMatch = (enabled: boolean): void => {
  if (!_abMatch) return;
  _abMatchEnabled = !!enabled;
  const ctx = _abGetCtx();
  if (_abGain && ctx && _abPlaying) {
    _abGain.gain.setTargetAtTime(_abGainFor(_abMode), ctx.currentTime, 0.03);
  }
  _updateABUI();
};
abApi.getLoudnessMatch = () => _abMatch;

function _renderABPlayer() {
  const wrap = document.getElementById("previewAudioWrap");
  if (!wrap) return;
  wrap.innerHTML = `
    <div class="lgjs-ab-wrap">
      <div class="lgjs-ab-row">
        <span id="abLabel" class="lgjs-ab-label">🎚 Master</span>
        <button id="btnABToggle" class="lgjs-ab-toggle">⇄ Escuchar Original</button>
        <button id="btnABMatch" class="lgjs-ab-toggle" style="min-width:9.5rem" title="Igualar el loudness de ambos brazos (sin el sesgo de 'el más fuerte suena mejor'). Sólo atenuación al LUFS del más quieto.">⚖ Match: —</button>
        <span class="lgjs-ab-meta" id="abMatchMeta">toggle sin corte</span>
      </div>
      <div class="lgjs-s-d98eb85f">
        <button id="btnABPlay" class="lgjs-s-e7d3420f" aria-label="Reproducir A/B">▶</button>
        <button id="btnABStop" class="lgjs-s-7ed332e9" aria-label="Detener reproducción A/B">⏹</button>
        <div class="lgjs-s-e5af5485" id="abProgressWrap" role="slider" tabindex="0" aria-label="Posición de reproducción A/B" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
          <div id="abProgressBar" class="lgjs-s-5b664f9d"></div>
        </div>
        <span id="abTimeReadout" class="lgjs-s-cdc6f85e">0:00 / 0:00</span>
      </div>
      <div class="lgjs-s-edd2b65b">
        <canvas id="abWaveformCanvas" class="lgjs-s-13c00b3f"></canvas>
      </div>
    </div>`;

  document.getElementById("btnABToggle")?.addEventListener("click", _abToggle);
  // FIX (recomendación LANDR-gap #2): toggle del loudness match — aplica el
  // gain del brazo actual al vuelo (rampa 30 ms) sin cortar la reproducción.
  document.getElementById("btnABMatch")?.addEventListener("click", () => {
    if (!_abMatch) return; // sin metadatos del backend no hay nada que togglear
    _abMatchEnabled = !_abMatchEnabled;
    const ctx = _abGetCtx();
    if (_abGain && ctx && _abPlaying) {
      _abGain.gain.setTargetAtTime(_abGainFor(_abMode), ctx.currentTime, 0.03);
    }
    _updateABUI();
  });
  document.getElementById("btnABPlay")?.addEventListener("click", () => {
    if (_abPlaying) {
      _abOffset = _abCurrentPosition();
      _abStop();
    } else {
      const buf = _abMode === "master" ? _abMasterBuf : _abOriginalBuf;
      if (buf) _abPlay(buf, _abOffset);
    }
    _updateABUI();
  });
  document.getElementById("btnABStop")?.addEventListener("click", () => {
    _abOffset = 0;
    _abStop();
    _updateABUI();
  });
  document.getElementById("abProgressWrap")?.addEventListener("click", (e) => {
    const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
    const pct  = (e.clientX - rect.left) / rect.width;
    const buf  = _abMode === "master" ? _abMasterBuf : _abOriginalBuf;
    if (!buf) return;
    const newPos = pct * buf.duration;
    if (_abPlaying) { _abPlay(buf, newPos); }
    else            { _abOffset = newPos; }
    _updateABUI();
  });
  document.getElementById("abProgressWrap")?.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const buf = _abMode === "master" ? _abMasterBuf : _abOriginalBuf;
    if (!buf) return;
    const delta = e.key === "ArrowLeft" ? -2 : 2;
    const newPos = Math.max(0, Math.min(buf.duration, _abCurrentPosition() + delta));
    if (_abPlaying) _abPlay(buf, newPos);
    else _abOffset = newPos;
    _updateABUI();
  });

  if (_abUiTimer) clearInterval(_abUiTimer);
  _abUiTimer = setInterval(() => {
    if (getPrefersReducedMotion()) return;
    if (_abPlaying) _updateABUI();
  }, 200);
  _updateABUI();
}

async function setupABPlayer(masterBlob: Blob, match?: import('../../core/lgmdm').ABLoudnessMatch | null): Promise<void> {
  try {
    const cachedBuf: ArrayBuffer | null = LGMDM.state?.cachedFileBuffer ?? null;
    const origBlob = cachedBuf
      ? new Blob([cachedBuf], { type: LGMDM.state?.selectedFile?.type || "audio/wav" })
      : null;
    if (!origBlob) return;

    const ctx = _abGetCtx();

    // FIX M-NEW-12: usar Promise.allSettled en vez de Promise.all para que
    // una decodificación fallida no deje la otra pendiente. Antes Promise.all
    // era fail-fast → si una fallaba, la otra quedaba corriendo sin cancelación.
    const [origRes, masterRes] = await Promise.allSettled([
      origBlob.arrayBuffer().then(ab => ctx.decodeAudioData(ab)),
      masterBlob.arrayBuffer().then(ab => ctx.decodeAudioData(ab)),
    ]);
    if (origRes.status !== 'fulfilled' || masterRes.status !== 'fulfilled') {
      console.debug("Error en setupABPlayer (decode):", origRes.status === 'rejected' ? origRes.reason : masterRes.status === 'rejected' ? masterRes.reason : 'unknown');
      return;
    }
    const origAB = origRes.value;
    const masterAB = masterRes.value;

    _abOriginalBuf = origAB;
    _abMasterBuf   = masterAB;
    _abMode        = "master";
    _abOffset      = 0;
    _abPlaying     = false;

    // FIX (recomendación LANDR-gap #2): metadatos de loudness-matched que el
    // backend adjunta al master (analysis_before/after LUFS). Null/undefined
    // (backend viejo o sin análisis) → A/B sin match, comportamiento previo.
    _abMatch = match ?? null;

    _renderABPlayer();
  } catch (e) {
    console.debug("Error en setupABPlayer:", e);
  }
}

// ── Estado y UI del preview ──────────────────────────────────
function setPreviewStatus(text: string): void {
  const el = document.getElementById("previewStatus");
  if (el) el.textContent = text;
  const panel = document.getElementById("previewPanelStatus");
  if (panel) panel.textContent = text;
}
function renderProfessionalMeter(a: Record<string, unknown>): void {
  if (!a) return;
  const existing = document.querySelector(".professional-meter");
  if (existing) existing.remove();
  const wrap = document.createElement("div");
  wrap.className = "professional-meter";
  // Coerción numérica: el payload viene de JSON; no-finito ⇒ null (muestra
  // "--" y el status cae a la rama por defecto, igual que con undefined).
  const num = (v: unknown): number | null => {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  };
  const truePeak = num(a.true_peak_db);
  const plr = num(a.plr_db);
  const dynRange = num(a.dynamic_range_db);
  const corr = num(a.stereo_correlation);
  const mono = num(a.mono_compatibility_db);
  const lufs = num(a.lufs);
  const rows: Array<{ label: string; value: number | null; unit: string; status: string; hint: string }> = [
    {
      label: "True Peak",
      value: truePeak,
      unit: "dBTP",
      status: truePeak !== null && truePeak > -0.5 ? "bad" : truePeak !== null && truePeak > -1.2 ? "warn" : "good",
      hint: "Inter-sample peak real",
    },
    {
      label: "PLR",
      value: plr,
      unit: "dB",
      status: plr !== null && plr > 10 ? "good" : plr !== null && plr > 6 ? "warn" : "bad",
      hint: "Peak-to-Loudness Ratio",
    },
    {
      label: "Dinámica",
      value: dynRange,
      unit: "dB",
      status: dynRange !== null && dynRange >= 10 ? "good" : dynRange !== null && dynRange >= 6 ? "warn" : "bad",
      hint: "Rango dinámico global",
    },
    {
      label: "Correlación estéreo",
      value: corr,
      unit: "",
      status: corr !== null && corr < 0.85 ? "warn" : "good",
      hint: "L/R total",
    },
    {
      label: "Mono compatibilidad",
      value: mono,
      unit: "dB",
      status: mono !== null && mono < -5 ? "bad" : "good",
      hint: "Pérdida al sumar L+R",
    },
    {
      label: "Loudness",
      value: lufs,
      unit: "LUFS",
      status: lufs !== null && lufs >= -14 && lufs <= -9 ? "good" : lufs !== null && lufs >= -18 && lufs < -14 ? "warn" : "bad",
      hint: "LUFS integrado",
    },
  ];
  const cards = rows
    .map((item) => {
      const suffix = item.unit ? ` ${item.unit}` : "";
      return `<div class="professional-meter-card"><strong>${item.label}</strong><span class="metric-value ${item.status}">${item.value != null ? item.value.toFixed(item.unit === "" ? 3 : 1) + suffix : "--"}</span><em>${item.hint}</em></div>`;
    })
    .join("");
  const warnings: string[] = [];
  if (truePeak != null && truePeak > -0.5) warnings.push("True peak peligroso: ajustá el ceiling para evitar clipping inter-sample.");
  if (mono != null && mono < -5) warnings.push("Compatibilidad mono baja: el mix puede colapsar al sumarlo a mono.");
  if (corr != null && corr < 0.8) warnings.push("Correlación estéreo baja: el paneo o los efectos pueden generar huecos o cancelaciones.");
  if (dynRange != null && dynRange < 6) warnings.push("Dinámica muy comprimida: cuidado con el limiteador para no aplastar el groove.");
  if (lufs != null && lufs > -9) warnings.push("El loudness ya es alto para streaming, mantené el ceiling conservador.");
  wrap.innerHTML = `
    <h3>Professional Metering</h3>
    <div class="professional-meter-grid">${cards}</div>
    ${warnings.length ? `<div class="professional-meter-warning">${warnings.map((line) => `• ${line}`).join("<br>")}</div>` : ""}
  `;
  analysisTarget().appendChild(wrap);
}





// ── Array de IDs que disparan preview (se usa en 10) ────────

// Expose externally-consumed functions as window globals for retrocompatibility
window.renderFFT = renderFFT;
window.renderAnalysisSingle = renderAnalysisSingle;
window.renderAnalysisComparison = renderAnalysisComparison;
window.renderPerceptualStandalone = renderPerceptualStandalone;
window.setupABPlayer = setupABPlayer;
window.stopABPlayer = _abStop;
window.setPreviewStatus = setPreviewStatus;
LGMDM.visualizers = Object.assign(LGMDM.visualizers || {}, { renderFFT, renderAnalysisSingle, renderAnalysisComparison, renderPerceptualStandalone, setupABPlayer, stopAB: _abStop, setPreviewStatus });

// FIX: teardown — cancel RAF, UI timer, fade timer, disconnect gain, abort node.
function teardownAB() {
  try { _abStop(); } catch (_) {}
  // FIX A7: cancelar el timer del crossfade para evitar playback post-teardown.
  if (_abFadeTimer) { clearTimeout(_abFadeTimer); _abFadeTimer = null; }
  // FIX (recomendación #2): sin buffers no tiene sentido retener el match
  // del master anterior — se repone con el próximo setupABPlayer.
  _abMatch = null;
  _abMatchEnabled = true;
  if (_abUiTimer) { clearInterval(_abUiTimer); _abUiTimer = null; }
  if (_abGain) { try { _abGain.disconnect(); } catch (_) {} _abGain = null; }
  if (_abNode) { try { _abNode.stop(); _abNode.disconnect(); } catch (_) {} _abNode = null; }
}
const abApi2 = (LGMDM.ab ??= {});
abApi2.teardown = teardownAB;
// FIX C2: expose ab.stop so master-console's stopAllPlayback can halt A/B playback.
abApi2.stop = _abStop;
// FIX HMR: retirar el listener anterior en cada re-eval del módulo.
const _abGlobal = LGMDM as Record<string, unknown>;
const _prevAbUnload = _abGlobal.__abBeforeUnload as EventListener | undefined;
if (_prevAbUnload) window.removeEventListener('beforeunload', _prevAbUnload);
_abGlobal.__abBeforeUnload = teardownAB;
window.addEventListener('beforeunload', teardownAB);

})();

