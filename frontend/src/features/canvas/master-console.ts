// master-console.ts — main mastering console. Port of dist/js/15-master-console.js.

import { audioTap } from '../../core/audio-tap';
import { lgmdm } from '../../core/lgmdm';
import { byId } from '../../core/dom';
import { bindOnce } from '../../core/ui';
import { getPrefersReducedMotion, fitCanvas } from '../../core/utils';

// Migración U-2 (2026-12-11): sin `any`. Namespace vía el accesor único
// core/lgmdm (slices core tipados; el resto legacy por índice `[key]: any`
// del namespace central). `state` tiene interfaz propia con los campos
// que el módulo efectivamente usa (init + asignaciones perezosas de
// buffers/cleanups).

interface ConsoleState {
  raf: number;
  start: number;
  playing: boolean;
  audio: HTMLAudioElement | null;
  ab: 'master' | 'original';
  applying: boolean;
  stageBypass: Record<string, boolean>;
  metrics: Record<string, unknown> | null;
  spectrum: number[];
  waveHistory: Array<{ peak: number; rms: number; gr: number }>;
  waveHistoryWriteIdx: number;
  waveHistoryLen: number;
  timeBuf: Float32Array<ArrayBuffer> | null;
  wfBuf: Uint8Array<ArrayBuffer> | null;
  dbOut: Float32Array<ArrayBuffer> | null;
  eqFreqs: Float32Array<ArrayBuffer> | null;
  _waveformCleanup: (() => void) | null;
  _waterfallCleanup: (() => void) | null;
  _eqChainCleanup: (() => void) | null;
  _windowListeners: AbortController | null;
  _fileNameObserver: MutationObserver | null;
  unsubscribeMetrics: (() => void) | null;
}

(() => {
  'use strict';
  const LGMDM = lgmdm();
  LGMDM.masterConsole = LGMDM.masterConsole || {};
  const state: ConsoleState = {
    raf: 0, start: performance.now(), playing: false, audio: null,
    ab: 'master', applying: false,
    stageBypass: { input: false, comp: false, stereo: false, limiter: false },
    metrics: null, spectrum: [],
    // W1: ring buffer pre-asignado (90 objetos fijos) — elimina push/shift
    // y el alloc por frame. El consumer itera en orden cronológico.
    waveHistory: (() => { const a: Array<{ peak: number; rms: number; gr: number }> = []; for (let i = 0; i < 90; i++) a.push({ peak: 0, rms: 0, gr: 0 }); return a; })(),
    waveHistoryWriteIdx: 0,
    waveHistoryLen: 0,
    timeBuf: null, wfBuf: null, dbOut: null, eqFreqs: null,
    _waveformCleanup: null, _waterfallCleanup: null, _eqChainCleanup: null,
    _windowListeners: null, _fileNameObserver: null, unsubscribeMetrics: null,
  };

  // BUGFIX (estado muerto): existía un `mirror()` que sincronizaba 5 pares
  // slider-real ↔ input proxy (consoleInputFader, consoleCompThreshold, …).
  // Nadie leía esos proxies en todo el repo (eran `hidden aria-hidden`) y sin
  // min/max/step no podían reflejar siquiera el dominio real → triple estado
  // del mismo valor (slider + proxy + knob). Eliminados con su wiring.

    function formatDb(v: number | string): string { return `${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(1)} dB`; }
  function ceilingDb(v: number | string): number { return 20 * Math.log10(Math.max(0.01, Number(v))); }

      function toggleStage(stage: 'input' | 'comp' | 'stereo' | 'limiter') {
    state.stageBypass[stage] = !state.stageBypass[stage];
    const relatedMap: Record<string, string[]> = {
      comp: ['s-thresh', 's-ratio'],
      stereo: ['s-width'],
      limiter: ['s-ceiling'],
    };
    const related = relatedMap[stage] || [];
    related.forEach((id: string) => {
      const el = byId<HTMLInputElement>(id);
      if (!el) return;
      if (state.stageBypass[stage]) {
        if (el.dataset.consoleSaved == null) el.dataset.consoleSaved = el.value;
        if (stage === 'comp') el.value = id === 's-ratio' ? '1' : '0';
        if (stage === 'stereo') el.value = '1';
        if (stage === 'limiter') el.value = '0.999';
      } else if (el.dataset.consoleSaved != null) {
        el.value = el.dataset.consoleSaved;
      }
      el.dispatchEvent(new Event('input', { bubbles: true }));
    });
    updateReadouts(); updateStageCards(); scheduleConsolePreview();
  }

  function updateReadouts() {
    const input = Number(byId<HTMLInputElement>('s-ingain')?.value ?? 0);
    const ct = Number(byId<HTMLInputElement>('s-thresh')?.value ?? -18);
    const cr = Number(byId<HTMLInputElement>('s-ratio')?.value ?? 4);
    const sw = Number(byId<HTMLInputElement>('s-width')?.value ?? 1);
    const ceil = Number(byId<HTMLInputElement>('s-ceiling')?.value ?? .891);
    const setText = (id: string, text: string): void => { const el = byId(id); if (el) el.textContent = text; };
    setText('consoleInputReadout', formatDb(input));
    setText('consoleCompReadout', `${ct.toFixed(1)} dB · ${cr.toFixed(1)}:1`);
    setText('consoleStereoReadout', `${Math.round(sw * 100)}%`);
    setText('consoleLimiterControlReadout', `${ceilingDb(ceil).toFixed(1)} dB`);
    setText('consoleInputGr', formatDb(input));
    setText('consoleStereoGr', `WIDTH ${Math.round(sw * 100)}%`);
    setText('consoleLimiterReadout', `CEILING ${ceilingDb(ceil).toFixed(1)}`);
    setText('consoleCompGr', `GR 0.0 dB`);
  }

  function updateStageCards() {
    document.querySelectorAll('.lg-stage-card').forEach((card: Element) => {
      const stage = (card as HTMLElement).dataset.stage as keyof typeof state.stageBypass | undefined;
      if (!stage) return;
      card.classList.toggle('bypassed', !!state.stageBypass[stage]);
      const em = card.querySelector('em');
      if (em) em.textContent = state.stageBypass[stage] ? 'BYPASS' : 'ACTIVE';
    });
  }

  function setAB(mode: 'master' | 'original') {
    state.ab = mode;
    byId('consoleABReadout')?.replaceChildren(document.createTextNode(mode === 'master' ? 'MASTER' : 'ORIGINAL'));
    byId('consoleABMaster')?.classList.toggle('active', mode === 'master');
    byId('consoleABOriginal')?.classList.toggle('active', mode === 'original');
    if (typeof LGMDM.ab?.setMode === 'function') {
      try { LGMDM.ab.setMode(mode); return; } catch (_) {}
    }
    const audio = getPreviewAudio();
    if (audio) audio.dataset.abMode = mode;
  }

  function toggleAB() { setAB(state.ab === 'master' ? 'original' : 'master'); }

  function getPreviewAudio(): HTMLAudioElement | null {
    return document.querySelector('#previewAudioWrap audio, #mxrServerPreviewAudio') as HTMLAudioElement | null;
  }

  function stopAllPlayback() {
    document.querySelectorAll('#previewAudioWrap audio, #mxrServerPreviewAudio').forEach((a) => {
      try { (a as HTMLAudioElement).pause(); (a as HTMLAudioElement).currentTime = 0; } catch (_) {}
    });
    LGMDM.previewController?.stop?.();
    // FIX C2: mixer.stopPreview doesn't exist (it's on mixerEngine or mixer.functions).
    LGMDM.mixerEngine?.stopPreview?.(true);
    LGMDM.mixer?.functions?.stopPreview?.(true);
    // FIX C2: ab.stop doesn't exist — use the global stopABPlayer or ab.teardown.
    if (typeof window.stopABPlayer === 'function') window.stopABPlayer();
    LGMDM.ab?.stop?.();
    LGMDM.reference?.stopRefPreview?.();
  }
  function formatTime(sec: number): string {
    if (!Number.isFinite(sec)) return '--:--';
    const m = Math.floor(sec / 60).toString().padStart(2, '0');
    const s = Math.floor(sec % 60).toString().padStart(2, '0');
    return `${m}:${s}`;
  }

  function metricAmp(db: unknown, floor: number = -72): number { return window.clamp01((Number(db ?? floor) - floor) / (0 - floor)); }

  function ensureScopeTap(): ReturnType<typeof audioTap.ensure> {
    const tapApi = LGMDM.proFeatures?.audioTap;
    if (!tapApi?.ensure) return null;
    try { return tapApi.ensure(); } catch (_) { return null; }
  }

  function isSignalPlaying(): boolean {
    const a = (state.audio || getPreviewAudio()) as HTMLAudioElement | null;
    return !!(a && !a.paused && !a.ended);
  }

  function drawIdleWaveform(ctx: CanvasRenderingContext2D, w: number, h: number, dpr: number, label: string) {
    ctx.fillStyle = uiColorA('--ui-accent', 0.35, '#23e7ff');
    ctx.font = `${Math.max(10, 11 * dpr)}px ${getComputedStyle(document.documentElement).getPropertyValue('--ui-font-mono') || 'monospace'}`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(0, h / 2);
    ctx.lineTo(w, h / 2);
    ctx.strokeStyle = uiColorA('--ui-accent', 0.18, '#23e7ff');
    ctx.lineWidth = 1;
    ctx.stroke();
  }

  // Batch de medidas por frame: el tick lee los rects de los 3 canvas ANTES
  // de escribir (draws + textContent), así ningún getBoundingClientRect
  // fuerza un reflow síncrono a mitad de frame (read→write→read clásico).
  // Fuera del tick (callbacks de ResizeObserver) mide en vivo, una sola vez.
  let frameRects: Map<string, { width: number; height: number }> | null = null;
  function measureCanvas(canvas: HTMLCanvasElement, id: string): { width: number; height: number } {
    const cached = frameRects?.get(id);
    if (cached) return cached;
    const r = canvas.getBoundingClientRect();
    return { width: r.width, height: r.height };
  }

  // ── Tokens del tema para los painters (identidad "Consola grabada") ──────
  // BUGFIX ("se ven mal"): los 3 painters de la consola (scope, EQ chain,
  // analyzer + waterfall) dibujaban con la paleta glass vieja en hex crudo
  // (#42e8ff, rgba(87,230,255)…) — violación de identidad y de la auditoría
  // (hex crudos + un acento que ya no existe). Convención: SEÑAL viva (onda,
  // espectro) = --ui-accent (señal de medición); VOZ de la cadena (respuesta
  // EQ) y el trazo RMS = --ui-warm (latón héroe). Cache con TTL corto para no
  // llamar getComputedStyle N veces por frame a 60fps.
  let _tokCacheAt = 0;
  const _tokCache: Record<string, string> = {};
  function uiColor(name: string, fallback: string): string {
    const now = performance.now();
    if (now - _tokCacheAt > 500) {
      for (const k of Object.keys(_tokCache)) delete _tokCache[k];
      _tokCacheAt = now;
    }
    const hit = _tokCache[name];
    if (hit !== undefined) return hit;
    let v = fallback;
    try {
      v = getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
    } catch { /* ignore */ }
    _tokCache[name] = v;
    return v;
  }
  function uiColorA(name: string, alpha: number, fallback: string): string {
    return colorAlpha(uiColor(name, fallback), alpha);
  }
  function colorAlpha(color: string, alpha: number): string {
    const m = /^#([0-9a-fA-F]{6})$/.exec(color.trim());
    if (!m) return color;
    const nn = parseInt(m[1], 16);
    return `rgba(${(nn >> 16) & 255}, ${(nn >> 8) & 255}, ${nn & 255}, ${alpha})`;
  }
  function colorRgb(color: string, fb: [number, number, number]): [number, number, number] {
    const m = /^#([0-9a-fA-F]{6})$/.exec(color.trim());
    if (!m) return fb;
    const nn = parseInt(m[1], 16);
    return [(nn >> 16) & 255, (nn >> 8) & 255, nn & 255];
  }

  function drawWaveform() {
    const canvas = byId<HTMLCanvasElement>('lgmdmWaveformCanvas'); if (!canvas) return;
    const rect = measureCanvas(canvas, 'lgmdmWaveformCanvas'); const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const { width: w, height: h } = fitCanvas(canvas, Math.max(rect.width, 320 / dpr), Math.max(rect.height, 120 / dpr), dpr, 'device');
    const ctx = canvas.getContext('2d'); if (!ctx) return;
    // FIX M11: reset the transform so we operate in device pixels (setupCanvasResize
    // may have left a dpr-scale transform that would double our drawing).
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.strokeStyle = uiColorA('--ui-accent', 0.09, '#23e7ff'); ctx.lineWidth = 1;
    for (let i = 1; i < 8; i++) { const y = h / 8 * i; ctx.beginPath(); ctx.moveTo(0,y); ctx.lineTo(w,y); ctx.stroke(); }
    const mid = h / 2;
    const playing = isSignalPlaying();
    const tap = playing ? ensureScopeTap() : null;
    const analyser = tap?.analyserWaterfall || null;
    if (!playing || !analyser) {
      drawIdleWaveform(ctx, w, h, dpr, 'Sin señal — reproducí el Preview');
      return;
    }
    if (!state.timeBuf || state.timeBuf.length !== analyser.fftSize) {
      state.timeBuf = new Float32Array(analyser.fftSize);
    }
    try { analyser.getFloatTimeDomainData(state.timeBuf); } catch (_) {
      drawIdleWaveform(ctx, w, h, dpr, 'Sin señal — reproducí el Preview');
      return;
    }
    const buf = state.timeBuf;
    const n = buf.length;
    // Envelope history from real peak/rms metrics (for the amber RMS trail)
    const m = state.metrics || {};
    const peakAmp = metricAmp(m.peak_db, -72);
    const rmsAmp = metricAmp(m.rms_db, -72);
    // W1: escribe en el slot del ring (objeto fijo, muta in-place — cero alloc).
    {
      const wi = state.waveHistoryWriteIdx;
      const wh = state.waveHistory[wi] as { peak: number; rms: number; gr: number };
      wh.peak = peakAmp;
      wh.rms = rmsAmp;
      wh.gr = Math.max(0, Math.min(1, Math.abs(Number(m.comp_gr_db ?? 0)) / 12));
      state.waveHistoryWriteIdx = (wi + 1) % 90;
      if (state.waveHistoryLen < 90) state.waveHistoryLen++;
    }
    const grad = ctx.createLinearGradient(0,0,w,0);
    // Trazo: acento (señal) con núcleo de latón (héroe) — antes glass cian/violeta.
    grad.addColorStop(0, uiColorA('--ui-accent', 0.35, '#23e7ff'));
    grad.addColorStop(.5, uiColorA('--ui-warm-bright', 0.95, '#f0b840'));
    grad.addColorStop(1, uiColorA('--ui-accent', 0.35, '#23e7ff'));
    ctx.strokeStyle = grad; ctx.lineWidth = Math.max(1, 1.4 * dpr);
    // FIX (informe DSP agente 3): envolvente MIN/MÁX por columna de píxel en
    // vez de muestrear cada `step`-ésimo sample. Con zoom-out (step grande)
    // el point-sample perdía picos transitorios que caían entre los samples
    // elegidos (aliasing visual: un kick entero podía desaparecer de la
    // onda). Min/max por columna es el osciloscopio clásico: el pico real de
    // CADA columna siempre se dibuja.
    const step = Math.max(1, Math.floor(n / w));
    const colMax = new Float32Array(w);
    const colMin = new Float32Array(w);
    for (let x = 0; x < w; x++) {
      const i0 = Math.min(n - 1, x * step);
      const i1 = Math.min(n, i0 + step);
      let mn = 1, mx = -1;
      for (let i = i0; i < i1; i++) {
        const v = buf[i];
        if (v < mn) mn = v;
        if (v > mx) mx = v;
      }
      colMin[x] = mn; colMax[x] = mx;
    }
    const clamp1 = (v: number): number => Math.max(-1, Math.min(1, v));
    ctx.beginPath();
    for (let x = 0; x < w; x++) {
      const y = mid - clamp1(colMax[x]) * (h * 0.42);
      x ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
    }
    ctx.stroke();
    // Mirror half: envolvente inferior desde el MÍNIMO real de cada columna
    // (antes era |sample| del mismo punto muestreado — simétrico pero ciego
    // al valle real de la columna).
    ctx.beginPath();
    for (let x = 0; x < w; x++) {
      const y = mid - clamp1(colMin[x]) * (h * 0.42);
      x ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
    }
    ctx.strokeStyle = uiColorA('--ui-accent', 0.28, '#23e7ff'); ctx.lineWidth = Math.max(1, 1 * dpr); ctx.stroke();
    // Amber RMS history trail (real metrics, not fake texture)
    // W1: itera el ring en orden cronológico (oldest→newest). Si el ring
    // está lleno (90), el oldest está en writeIdx; sino, en 0..len-1.
    const hlen = state.waveHistoryLen;
    if (hlen > 1) {
      const start = (hlen === 90) ? state.waveHistoryWriteIdx : 0;
      const ring = state.waveHistory;
      ctx.beginPath();
      for (let i = 0; i < hlen; i++) {
        const item = ring[(start + i) % 90] as { peak: number; rms: number; gr: number };
        const x = i / (hlen - 1) * w;
        const y = mid - item.rms * h * 0.36;
        i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      }
      ctx.strokeStyle = uiColorA('--ui-warm', 0.85, '#e8a020'); ctx.lineWidth = Math.max(1, 1 * dpr); ctx.stroke();
    }
  }

  function drawWaterfall() {
    const canvas = byId<HTMLCanvasElement>('lgmdmWaterfallCanvas'); if (!canvas) return;
    const rect = measureCanvas(canvas, 'lgmdmWaterfallCanvas'); const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const { width: w, height: h } = fitCanvas(canvas, Math.max(rect.width, 320 / dpr), Math.max(rect.height, 80 / dpr), dpr, 'device');
    const ctx = canvas.getContext('2d'); if (!ctx) return;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    const playing = isSignalPlaying();
    const tap = playing ? ensureScopeTap() : null;
    const an = tap?.analyserWaterfall;
    if (!playing || !an) {
      ctx.fillStyle = uiColor('--ui-bg', '#0c0e13');
      ctx.fillRect(0, 0, w, h);
      ctx.fillStyle = uiColorA('--ui-accent', 0.35, '#23e7ff');
      ctx.font = `${Math.max(9, 10 * dpr)}px monospace`;
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      ctx.fillText('Sin señal', w / 2, h / 2);
      return;
    }
    if (!state.wfBuf || state.wfBuf.length !== an.frequencyBinCount) {
      state.wfBuf = new Uint8Array(an.frequencyBinCount);
    }
    try { an.getByteFrequencyData(state.wfBuf); } catch (_) { return; }
    const vr = LGMDM.visualizerRender;
    if (vr?.drawWaterfallFrame) {
      vr.drawWaterfallFrame(canvas, ctx, state.wfBuf);
      return;
    }
    const img = ctx.getImageData(0, 0, w, h);
    ctx.putImageData(img, 0, 1);
    const bins = state.wfBuf.length;
    // Rampa de calor de la identidad (antes glass azul→rosa en hex crudo):
    // grafito → latón oscuro → latón brillante (el material héroe).
    const rampC0 = colorRgb(uiColor('--ui-bg', '#0c0e13'), [12, 14, 19]);
    const rampC1 = colorRgb(uiColor('--ui-warm-dark', '#a8720c'), [168, 114, 12]);
    const rampC2 = colorRgb(uiColor('--ui-warm-bright', '#ffd77a'), [255, 215, 122]);
    const heat = (t: number): string => {
      const a = t < 0.5 ? rampC0 : rampC1;
      const b = t < 0.5 ? rampC1 : rampC2;
      const u = t < 0.5 ? t * 2 : (t - 0.5) * 2;
      return `rgb(${Math.round(a[0] + (b[0] - a[0]) * u)},`
        + `${Math.round(a[1] + (b[1] - a[1]) * u)},`
        + `${Math.round(a[2] + (b[2] - a[2]) * u)})`;
    };
    for (let x = 0; x < w; x++) {
      const binIdx = Math.min(bins - 1, Math.floor(Math.pow(x / w, 1.5) * (bins - 1)));
      const mag = state.wfBuf[binIdx] / 255;
      ctx.fillStyle = heat(mag);
      ctx.fillRect(x, 0, 1, 1);
    }
  }

  // U-1: reusable filters array — `.length = 0` per call instead of `[]`,
  // eliminating per-frame array alloc on the EQ response hot path.
  const _eqFilters: Array<{ kind: string; freq: number; gain: number; Q: number }> = [];

  // EQ Chain Response — cascada de 10 biquads: 6 peak + LS + HS + HP + LP.
  // Usa RBJ Audio EQ Cookbook. Multiplica magnitudes, devuelve dB por bin.
  // FIX: usa `wCut` (cutoff) para los coeficientes del biquad y `w` (eval)
  // para evaluar la respuesta — antes los dos usaban la misma variable.
  function computeEqChainResponse(params: Record<string, unknown>, freqs: Float32Array, fs: number): Float32Array {
    const N = freqs.length;
    // U-1: length-guarded reuse (mirrors state.timeBuf pattern at L183-184).
    if (!state.dbOut || state.dbOut.length !== N) state.dbOut = new Float32Array(N);
    const dbOut = state.dbOut;
    function magnitudeAt(f: number, type: { kind: string; freq: number; gain: number; Q: number }): number {
      let b0 = 0, b1 = 0, b2 = 0, a0 = 0, a1 = 0, a2 = 0;
      // Coeficientes: usan la frecuencia de CORTE del filtro (type.freq)
      const wCut = 2 * Math.PI * type.freq / fs;
      const cwCut = Math.cos(wCut), swCut = Math.sin(wCut);
      // Respuesta: usa la frecuencia de EVALUACIÓN (f)
      const w = 2 * Math.PI * f / fs;
      const cw = Math.cos(w), sw = Math.sin(w);
      const A = Math.pow(10, type.gain / 40);
      const alpha = type.Q ? (swCut / (2 * type.Q)) : 0;
      if (type.kind === 'peak') {
        b0 = 1 + alpha * A; b1 = -2 * cwCut; b2 = 1 - alpha * A;
        a0 = 1 + alpha / A; a1 = -2 * cwCut; a2 = 1 - alpha / A;
      } else if (type.kind === 'lowshelf') {
        const sqA = Math.sqrt(A);
        b0 = A * ((A + 1) - (A - 1) * cwCut + 2 * sqA * alpha);
        b1 = 2 * A * ((A - 1) - (A + 1) * cwCut);
        b2 = A * ((A + 1) - (A - 1) * cwCut - 2 * sqA * alpha);
        a0 = (A + 1) + (A - 1) * cwCut + 2 * sqA * alpha;
        a1 = -2 * ((A - 1) + (A + 1) * cwCut);
        a2 = (A + 1) + (A - 1) * cwCut - 2 * sqA * alpha;
      } else if (type.kind === 'highshelf') {
        const sqA = Math.sqrt(A);
        b0 = A * ((A + 1) + (A - 1) * cwCut + 2 * sqA * alpha);
        b1 = -2 * A * ((A - 1) + (A + 1) * cwCut);
        b2 = A * ((A + 1) + (A - 1) * cwCut - 2 * sqA * alpha);
        a0 = (A + 1) - (A - 1) * cwCut + 2 * sqA * alpha;
        a1 = 2 * ((A - 1) - (A + 1) * cwCut);
        a2 = (A + 1) - (A - 1) * cwCut - 2 * sqA * alpha;
      } else if (type.kind === 'lpf') {
        b0 = (1 - cwCut) / 2; b1 = 1 - cwCut; b2 = (1 - cwCut) / 2;
        a0 = 1 + alpha; a1 = -2 * cwCut; a2 = 1 - alpha;
      } else if (type.kind === 'hpf') {
        b0 = (1 + cwCut) / 2; b1 = -(1 + cwCut); b2 = (1 + cwCut) / 2;
        a0 = 1 + alpha; a1 = -2 * cwCut; a2 = 1 - alpha;
      }
      if (!Number.isFinite(a0) || a0 === 0) return 1;
      b0 /= a0; b1 /= a0; b2 /= a0; a1 /= a0; a2 /= a0;
      // |H(e^jw)| = |b0 + b1·e^-jw + b2·e^-j2w| / |1 + a1·e^-jw + a2·e^-j2w|
      const cos2w = Math.cos(2 * w), sin2w = Math.sin(2 * w);
      const numRe = b0 + b1 * cw + b2 * cos2w;
      const numIm = -b1 * sw - b2 * sin2w;
      const denRe = 1 + a1 * cw + a2 * cos2w;
      const denIm = -a1 * sw - a2 * sin2w;
      const numMag = Math.sqrt(numRe * numRe + numIm * numIm);
      const denMag = Math.sqrt(denRe * denRe + denIm * denIm);
      if (denMag < 1e-12 || !Number.isFinite(numMag) || !Number.isFinite(denMag)) return 1;
      return numMag / denMag;
    }
    _eqFilters.length = 0;
    const numF = (v: unknown, fb: number): number => { const n = parseFloat(String(v)); return Number.isFinite(n) ? n : fb; };
    const hpF = numF(params.hp_cutoff, 0);
    if (hpF >= 20 && hpF <= 20000) _eqFilters.push({ kind: 'hpf', freq: hpF, gain: 0, Q: 0.707 });
    for (let i = 1; i <= 6; i++) {
      const f = numF(params[`eq${i}_freq`], 0);
      const g = numF(params[`eq${i}_gain`], 0);
      const q = numF(params[`eq${i}_q`], 1);
      if (f >= 20 && f <= 20000 && Math.abs(g) > 0.01) {
        _eqFilters.push({ kind: 'peak', freq: f, gain: g, Q: Math.max(0.1, q) });
      }
    }
    const lsF = numF(params.low_shelf_freq_hz, 0);
    const lsG = numF(params.low_shelf_gain_db, 0);
    if (lsF >= 20 && lsF <= 20000 && Math.abs(lsG) > 0.01) {
      _eqFilters.push({ kind: 'lowshelf', freq: lsF, gain: lsG, Q: 0.707 });
    }
    const hsF = numF(params.high_shelf_freq_hz, 0);
    const hsG = numF(params.high_shelf_gain_db, 0);
    if (hsF >= 20 && hsF <= 20000 && Math.abs(hsG) > 0.01) {
      _eqFilters.push({ kind: 'highshelf', freq: hsF, gain: hsG, Q: 0.707 });
    }
    const lpF = numF(params.lp_cutoff, 0);
    const lpBypass = params.lp_bypass === true || params.lp_bypass === 'true';
    if (!lpBypass && lpF >= 20 && lpF <= 20000) {
      _eqFilters.push({ kind: 'lpf', freq: lpF, gain: 0, Q: 0.707 });
    }
    // Compute dB per freq bin (clamp a [-60, +60] para evitar log10(0))
    for (let i = 0; i < N; i++) {
      let H = 1;
      for (let j = 0; j < _eqFilters.length; j++) {
        H *= magnitudeAt(freqs[i], _eqFilters[j]);
      }
      let db = 20 * Math.log10(Math.max(1e-6, H));
      if (!Number.isFinite(db)) db = 0;
      dbOut[i] = Math.max(-60, Math.min(60, db));
    }
    return dbOut;
  }

  function drawEqChainResponse() {
    const canvas = byId<HTMLCanvasElement>('eqChainResponseCanvas'); if (!canvas) return;
    const rect = measureCanvas(canvas, 'eqChainResponseCanvas');
    if (rect.width < 4 || rect.height < 4) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const { width: W, height: H } = fitCanvas(canvas, rect.width, rect.height, dpr, 'css');
    const ctx = canvas.getContext('2d'); if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);
    const N = 256;
    // U-1: length-guarded reuse (N is constant 256; mirrors state.wfBuf L251-252).
    if (!state.eqFreqs || state.eqFreqs.length !== N) state.eqFreqs = new Float32Array(N);
    const freqs = state.eqFreqs;
    const fMin = Math.log10(20), fMax = Math.log10(20000);
    for (let i = 0; i < N; i++) freqs[i] = Math.pow(10, fMin + (fMax - fMin) * i / (N - 1));
    let params: Record<string, unknown> = {};
    try { params = (LGMDM.params?.collect?.() || {}); } catch (_) {}
    const audio = state.audio || document.querySelector<HTMLAudioElement>('#previewAudioWrap audio');
    const sr = audio ? Number((audio as { sampleRate?: unknown }).sampleRate) : NaN;
    const fs = Number.isFinite(sr) && sr > 0 ? sr : 48000;
    const dbMin = -24, dbMax = 24;
    const dbArr = computeEqChainResponse(params, freqs, fs);
    const cw = rect.width, ch = rect.height;
    const xOf = (f: number): number => (Math.log10(f) - fMin) / (fMax - fMin) * cw;
    const yOf = (db: number): number => (dbMax - db) / (dbMax - dbMin) * ch;
    ctx.strokeStyle = uiColorA('--ui-faint', 0.45, 'rgba(120,130,160,0.45)');
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, yOf(0)); ctx.lineTo(cw, yOf(0));
    ctx.stroke();
    ctx.strokeStyle = uiColorA('--ui-faint', 0.2, 'rgba(120,130,160,0.2)');
    [100, 1000, 10000].forEach((f) => {
      const x = xOf(f);
      ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, ch); ctx.stroke();
    });
    ctx.beginPath();
    ctx.moveTo(0, yOf(0));
    for (let i = 0; i < N; i++) ctx.lineTo(xOf(freqs[i]), yOf(dbArr[i]));
    ctx.lineTo(cw, yOf(0));
    ctx.closePath();
    const grad = ctx.createLinearGradient(0, 0, 0, ch);
    // Fill bajo la curva: latón (la voz de la cadena) — antes glass cian.
    grad.addColorStop(0, uiColorA('--ui-warm', 0.25, '#e8a020'));
    grad.addColorStop(0.5, uiColorA('--ui-warm', 0.10, '#e8a020'));
    grad.addColorStop(1, uiColorA('--ui-warm', 0.0, '#e8a020'));
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.beginPath();
    for (let i = 0; i < N; i++) {
      const x = xOf(freqs[i]), y = yOf(dbArr[i]);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = uiColor('--ui-warm', '#e8a020');
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }

  function drawConsoleSpectrum() {
    const canvas = byId<HTMLCanvasElement>('lgmdmConsoleSpectrum'); if (!canvas) return;
    const m = state.metrics || {};
    // El backend emite varios formatos según el endpoint:
    //   1) analysis → m.spectrum_bands_db (28 objetos {freq_hz, db}) y m.fft_spectrum.magnitudes_db
    //   2) preview live → m.meters.spectrum.bands_db (32 bandas con freq_edges)
    //   3) master chain → m.chain_meters no tiene spectrum
    const s28 = Array.isArray(m.spectrum_bands_db) ? (m.spectrum_bands_db as unknown[]) : null;
    const fftRaw = (m.fft_spectrum && typeof m.fft_spectrum === 'object')
      ? (m.fft_spectrum as Record<string, unknown>).magnitudes_db : undefined;
    const fftMags = Array.isArray(fftRaw) ? fftRaw : null;
    const s7 = (m.spectrum && typeof m.spectrum === 'object') ? (m.spectrum as Record<string, unknown>) : null;
    let bands: number[] | null = null; let edges: number[] | null = null;
    if (s28 && s28.length > 0 && typeof s28[0] === 'object' && s28[0] !== null && 'db' in (s28[0] as Record<string, unknown>)) {
      const rec28 = s28.map((b) => (b && typeof b === 'object' ? (b as Record<string, unknown>) : {}));
      bands = rec28.map((b) => Number(b.db));
      edges = [Number(rec28[0].freq_hz) * 0.9, ...rec28.map((b) => Number(b.freq_hz))];
    } else if (fftMags) {
      bands = fftMags.map((v: unknown) => Number(v));
    } else if (s7) {
      const order = ['sub_bass', 'bass', 'low_mid', 'mid', 'upper_mid', 'presence', 'air'];
      bands = order.map((k) => Number(s7[k])).filter(Number.isFinite);
      edges = [20, 80, 250, 500, 2000, 4000, 8000];
    }
    const rect = measureCanvas(canvas, 'lgmdmConsoleSpectrum');
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const { width: w, height: h } = fitCanvas(canvas, Math.max(rect.width, 320 / dpr), Math.max(rect.height, 120 / dpr), dpr, 'device');
    const ctx = canvas.getContext('2d'); if (!ctx) return;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, w, h);
    if (!bands || bands.length === 0) {
      // BUGFIX ("no anda": canvas 0% pintado): sin datos retornaba sin dibujar
      // NADA — el ANALYZER era una caja negra vacía sin feedback. Mismo idle
      // explícito que la onda del scope.
      drawIdleWaveform(ctx, w, h, dpr, 'Sin señal — cargá y reproducí el Preview');
      return;
    }
    const N = bands.length;
    const minDb = -90, maxDb = 0;
    const xForBand = (i: number): [number, number] => {
      const lo = edges && edges[i] != null ? edges[i] : Math.pow(10, Math.log10(20) + (i / N) * (Math.log10(20000) - Math.log10(20)));
      const hi = edges && edges[i + 1] != null ? edges[i + 1] : Math.pow(10, Math.log10(20) + ((i + 1) / N) * (Math.log10(20000) - Math.log10(20)));
      const logLo = Math.log10(Math.max(20, lo)), logHi = Math.log10(Math.max(20, hi));
      const xLo = ((logLo - Math.log10(20)) / (Math.log10(20000) - Math.log10(20))) * w;
      const xHi = ((logHi - Math.log10(20)) / (Math.log10(20000) - Math.log10(20))) * w;
      return [xLo, xHi];
    };
    for (let i = 0; i < N; i++) {
      const v = Number(bands[i]);
      const [xLo, xHi] = xForBand(i);
      const barH = Number.isFinite(v) ? Math.max(2, ((v - minDb) / (maxDb - minDb)) * h) : 2;
      const xCenter = (xLo + xHi) / 2;
      const barW = Math.max(2, (xHi - xLo) * 0.85);
      const y = h - barH;
      const grad = ctx.createLinearGradient(0, y, 0, h);
      grad.addColorStop(0, uiColorA('--ui-accent', 0.95, '#23e7ff'));
      grad.addColorStop(1, uiColorA('--ui-accent', 0.45, '#23e7ff'));
      ctx.fillStyle = grad;
      ctx.fillRect(xCenter - barW / 2, y, barW, barH);
      ctx.fillStyle = uiColorA('--ui-accent', 0.4, '#23e7ff');
      ctx.fillRect(xCenter - 0.5, 0, 1, h);
    }
  }

  function updateConsoleStereoVu() {
    const l = byId('consoleMeterL'), r = byId('consoleMeterR'); if(!l || !r) return;
    const m=state.metrics||{}; const peak=metricAmp(m.peak_db,-60); const corr=Math.max(-1,Math.min(1,Number(m.stereo_correlation ?? 1)));
    const spread=(1-Math.max(0,corr))*0.18;
    l.style.height=`${Math.max(3,Math.min(100,(peak*(1+spread))*100))}%`;
    r.style.height=`${Math.max(3,Math.min(100,(peak*(1-spread))*100))}%`;
    l.style.opacity = corr < 0 ? '1' : '.92'; r.style.opacity = corr < 0 ? '1' : '.92';
  }

  function setStatus(text: string, active: boolean = false): void { byId('consoleStatus')?.replaceChildren(document.createTextNode(text)); document.querySelector('.lg-status-dot')?.classList.toggle('active', active); }
  function syncTrackInfo() {
    const file = LGMDM.state?.selectedFile ?? null;
    if(!file){
      byId('consoleTrackTitle')?.replaceChildren(document.createTextNode('Sin archivo cargado'));
      byId('consoleTrackMeta')?.replaceChildren(document.createTextNode('Cargá un track para empezar'));
      return;
    }
    const title=file.name.replace(/\.[^/.]+$/,'');
    byId('consoleTrackTitle')?.replaceChildren(document.createTextNode(title));
    byId('consoleTrackMeta')?.replaceChildren(document.createTextNode(`${file.type||'audio'} · ${(file.size/1024/1024).toFixed(1)} MB`));
    setStatus('Audio cargado · listo para analizar',true);
  }
  // Re-entry guards (MX-13). syncChainMeters can be invoked multiple times per
  // frame: from updateConsoleMetrics (metrics subscriber) which can fire every
  // preview tick. JS is single-threaded, so the worst case is duplicated work +
  // "last-call-wins"; coalesce via guard + queueMicrotask so we collapse bursts
  // into one re-execution.
  let _metersSyncInFlight = false;
  let _metersSyncPending = false;
  let _lastMetrics: Record<string, unknown> | null = null;

  function updateConsoleMetrics(metrics: Record<string, unknown> | null): void {
    if (!metrics) return;
    state.metrics = metrics;
    const peak = Number(metrics.peak_db);
    const rms = Number(metrics.rms_db);
    const lufs = Number(metrics.lufs_momentary ?? metrics.lufs);
    const truePeak = Number(metrics.true_peak_db);
    const corr = Number(metrics.stereo_correlation);

    const pEl = byId('consolePeak');
    if (pEl && Number.isFinite(peak)) pEl.textContent = `${peak.toFixed(1)} dB`;

    const lEl = byId('consoleLufs');
    if (lEl && Number.isFinite(lufs)) lEl.textContent = `${lufs.toFixed(1)} LUFS`;

    const tpEl = byId('consoleTruePeak');
    if (tpEl && Number.isFinite(truePeak)) tpEl.textContent = `${truePeak.toFixed(1)} dBTP`;

    const rEl = byId('consoleRms');
    if (rEl && Number.isFinite(rms)) rEl.textContent = `${rms.toFixed(1)} dB`;

    const cEl = byId('consoleCorr');
    if (cEl && Number.isFinite(corr)) cEl.textContent = `${corr.toFixed(2)}`;

    updateConsoleStereoVu();
    syncChainMeters(metrics);
  }

  function syncChainMeters(metrics: Record<string, unknown> | null): void {
    if (metrics) _lastMetrics = metrics;
    if (_metersSyncInFlight) { _metersSyncPending = true; return; }
    _metersSyncInFlight = true;
    try {
      if (!_lastMetrics) return;
      const asRec = (v: unknown): Record<string, unknown> =>
        (v && typeof v === 'object' ? (v as Record<string, unknown>) : {});
      const chain = { ...asRec(_lastMetrics.chainMeters), ...asRec(_lastMetrics.chain_meters) };
      const comp = asRec(chain.comp) ?? asRec(_lastMetrics.comp_meters);
      const glue = asRec(chain.glue) ?? asRec(_lastMetrics.glue_meters);
      const limiter = asRec(chain.limiter) ?? asRec(_lastMetrics.limiter_meters);
      const compGr = Number(comp.gr_db ?? _lastMetrics.comp_gr_db ?? 0);
      const glueGr = Number(glue.gr_db ?? 0);
      const limGr = Number(limiter.gr_db ?? _lastMetrics.limiter_gr_db ?? 0);
      const compGrEl = byId('consoleCompGr'); if (compGrEl) compGrEl.textContent = `GR ${(Number.isFinite(compGr)?compGr:0).toFixed(1)} dB`;
      const limGrEl = byId('consoleLimiterGr'); if (limGrEl) limGrEl.textContent = `GR ${(Number.isFinite(limGr)?limGr:0).toFixed(1)} dB`;
      const glueReadout = byId('consoleGlueGr'); if (glueReadout) glueReadout.textContent = `GR ${(Number.isFinite(glueGr)?glueGr:0).toFixed(1)} dB`;
      const outReadout = byId('consoleOutputReadout'); if (outReadout) outReadout.textContent = _lastMetrics.output_lufs != null ? `${Number(_lastMetrics.output_lufs).toFixed(1)} LUFS` : (byId('consoleLufs')?.textContent || '-∞ LUFS');
    } finally {
      _metersSyncInFlight = false;
      if (_metersSyncPending) {
        _metersSyncPending = false;
        queueMicrotask(() => syncChainMeters(null));
      }
    }
  }

  LGMDM.masterConsole.syncChainMeters = syncChainMeters;

        function scheduleConsolePreview(){
    if (state.applying) return;
    clearTimeout(LGMDM.masterConsole.previewTimer);
    LGMDM.masterConsole.previewTimer = setTimeout(() => {
      LGMDM?.previewController?.request?.();
    }, 350);
  }

  let wired = false;
  function wire(){
    if (wired) return;
    wired = true;
    const _waveformCanvas = byId<HTMLCanvasElement>('lgmdmWaveformCanvas');
    if (_waveformCanvas && typeof window.setupCanvasResize === 'function') {
      state._waveformCleanup = window.setupCanvasResize(_waveformCanvas, () => drawWaveform());
    }
    const _waterfallCanvas = byId<HTMLCanvasElement>('lgmdmWaterfallCanvas');
    if (_waterfallCanvas && typeof window.setupCanvasResize === 'function') {
      state._waterfallCleanup = window.setupCanvasResize(_waterfallCanvas, () => drawWaterfall());
    }
    const _eqChainCanvas = byId<HTMLCanvasElement>('eqChainResponseCanvas');
    if (_eqChainCanvas && typeof window.setupCanvasResize === 'function') {
      state._eqChainCleanup = window.setupCanvasResize(_eqChainCanvas, () => drawEqChainResponse());
    }
    drawEqChainResponse();
    // FIX A5: guardamos un AbortController para los window listeners y así
    // teardown() puede removerlos (antes no había forma — acumulaban en HMR).
    if (!state._windowListeners) {
      state._windowListeners = new AbortController();
    }
    const wl = state._windowListeners;
    window.addEventListener('lgmdm:preview-ready', () => { ensureScopeTap(); }, { signal: wl.signal });
    byId('consoleAnalyzeBtn')?.addEventListener('click',()=>{byId('btnAnalyze')?.click();setStatus('Analizando audio…',true);}, { signal: wl.signal });
    byId('consoleMasterBtn')?.addEventListener('click',()=>{byId('btnMasterAsync')?.click();setStatus('Mastering en cola…',true);}, { signal: wl.signal });
    byId('consolePlayBtn')?.addEventListener('click',()=>{
      const audio=getPreviewAudio();
      if(!audio || !LGMDM?.previewController?.isReady?.()) {
        return setStatus('El Preview todavía no está listo: debe terminar el procesamiento del servidor.');
      }
      const pb = byId('consolePlayBtn');
      if(audio.paused){audio.play().catch((e: Error)=>setStatus('No se pudo reproducir el Preview: '+e.message));if(pb)pb.textContent='❚❚';pb?.setAttribute('aria-pressed','true');state.playing=true;state.start=performance.now();setStatus('Preview reproduciendo',true);}else{audio.pause();if(pb)pb.textContent='▶';pb?.setAttribute('aria-pressed','false');state.playing=false;setStatus('Preview en pausa');}
    }, { signal: wl.signal });
    byId('consoleStopBtn')?.addEventListener('click',()=>{
      stopAllPlayback();
      state.playing=false;const pbStop = byId('consolePlayBtn'); if (pbStop) pbStop.textContent='▶';setStatus('Preview detenido');
    }, { signal: wl.signal });
    const livePreviewToggle = byId<HTMLInputElement>('s-livepreview');
    if (livePreviewToggle) {
      bindOnce(livePreviewToggle, 'change', (ev: Event) => {
        if (ev && ev.isTrusted === false) return;
        if (livePreviewToggle.checked && LGMDM.state?.selectedFile) {
          setStatus('Preview habilitado · procesando en servidor…', true);
          LGMDM?.previewController?.request?.();
        } else if (!livePreviewToggle.checked) {
          LGMDM.previewController?.stop?.();
          setStatus('Preview deshabilitado');
        }
      }, 'server-preview-toggle-console');
    }
        byId('consoleABMaster')?.addEventListener('click',()=>setAB('master'), { signal: wl.signal }); byId('consoleABOriginal')?.addEventListener('click',()=>setAB('original'), { signal: wl.signal }); byId('consoleABToggle')?.addEventListener('click',toggleAB, { signal: wl.signal });
    document.querySelectorAll('.lg-stage-card').forEach((btn: Element) => btn.addEventListener('click', () => toggleStage((btn as HTMLElement).dataset.stage as 'input' | 'comp' | 'stereo' | 'limiter'), { signal: wl.signal }));
    // FIX revisión: query .lg-chain-node eliminada (clase inexistente en el DOM).
    byId('consoleShowChain')?.addEventListener('click', () => (document.querySelector('.sidebar-tab[data-pane="pane-cadena"]') as HTMLElement | null)?.click(), { signal: wl.signal });
    byId('btnAnalyze')?.addEventListener('click',()=>setStatus('Analizando audio…',true), { signal: wl.signal }); byId('btnMasterAsync')?.addEventListener('click',()=>setStatus('Mastering en cola…',true), { signal: wl.signal }); byId('btnMasterSync')?.addEventListener('click',()=>setStatus('Mastering en proceso…',true), { signal: wl.signal });
    byId('fileInput')?.addEventListener('change',syncTrackInfo, { signal: wl.signal });
    // Jerarquía de acción (héroe único): MASTER se "arma" cuando hay track
    // cargado — sin archivo el botón queda en latón mate (la acción no está
    // disponible y no debe gritar). Ver #consoleMasterBtn en la skin.
    const armMasterBtn = () => {
      const st = LGMDM.state as { selectedFile?: File | null; _previewLibraryId?: string | null } | undefined;
      byId('consoleMasterBtn')?.classList.toggle('is-armed', !!(st?.selectedFile || st?._previewLibraryId));
    };
    window.addEventListener('lgmdm:file-selected', armMasterBtn, { signal: wl.signal });
    armMasterBtn();
    window.addEventListener('lgmdm:preview-state', (ev: Event) => {
      const btn = byId<HTMLButtonElement>('consolePlayBtn');
      const detail = ((ev as CustomEvent).detail || {}) as { state?: string; text?: string };
      if (btn) btn.disabled = detail.state !== 'ready';
      if (detail.state === 'ready') setStatus('Preview completo listo para reproducir', true);
      else if (detail.state === 'processing') setStatus(detail.text || 'Procesando Preview en servidor…', true);
      else if (detail.state === 'disabled') setStatus(detail.text || 'Preview deshabilitado');
    }, { signal: wl.signal });
    syncTrackInfo(); updateReadouts(); updateStageCards();
    const observer=new MutationObserver(syncTrackInfo); const fileName=byId('fileName'); if(fileName)observer.observe(fileName,{childList:true,subtree:true,characterData:true});
    state._fileNameObserver = observer;
    let idleDrawn = false;
    const tick=()=>{
      if (!wired) return;
      if (getPrefersReducedMotion()) {
        state.raf = 0;
        return;
      }
      if (document.hidden) { state.raf = requestAnimationFrame(tick); return; }
      const onConsole = document.body.dataset.workspace === "console";
      const hasSignal = !!state.audio || !!state.metrics;
      // Idle sin señal: dibujar una vez (scopes en reposo) y después saltear
      // los draws por frame hasta que haya audio/métricas.
      if (onConsole && (hasSignal || !idleDrawn)) {
        // Medir todo ANTES de escribir (draws/textContent): un solo layout por frame.
        frameRects = new Map();
        for (const id of ['lgmdmWaveformCanvas', 'lgmdmConsoleSpectrum', 'eqChainResponseCanvas']) {
          const c = byId<HTMLCanvasElement>(id);
          if (c) { const r = c.getBoundingClientRect(); frameRects.set(id, { width: r.width, height: r.height }); }
        }
        drawWaveform(); updateConsoleStereoVu(); drawConsoleSpectrum(); drawEqChainResponse();
        if (!hasSignal) idleDrawn = true;
      }
      frameRects = null;
      // FIX C3: drawWaterfall() removed — the visual-suite owns lgmdmWaterfallCanvas
      // with real FFT data (audioTap.ensure()?.analyserWaterfall). Running both
      // renderers caused flicker (two owners on the same canvas).
      if (onConsole || !state.audio || !state.audio.isConnected) state.audio=getPreviewAudio();
      const audio=state.audio;
      if (audio && onConsole) {
        const timeEl = byId('consoleTime'); if (timeEl) timeEl.textContent = formatTime(audio.currentTime);
        const durEl = byId('consoleDuration'); if (durEl) durEl.textContent = formatTime(audio.duration);
        const ph = byId('consolePlayhead');
        if (Number.isFinite(audio.duration) && audio.duration > 0 && ph) ph.style.left = `${audio.currentTime / audio.duration * 100}%`;
      }
      state.raf = requestAnimationFrame(tick);
    };
    state.raf=requestAnimationFrame(tick);
    // W2 fix (web-audio-api re-pass): reduced-motion RAF stop era one-way.
    // matchMedia listener para restart el RAF si el user togglea reduced-motion
    // de "reduce" a "no-preference". Sin esto, una vez que el tick hace
    // state.raf=0 por prefersReducedMotion(), el loop nunca se reinicia.
    const _mqReduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    if (_mqReduced.addEventListener) {
      _mqReduced.addEventListener('change', (e) => {
        if (!e.matches && wired && state.raf === 0) {
          state.raf = requestAnimationFrame(tick);
        }
      }, { signal: wl.signal });
    }
    // Consume the shared Metrics Store instead of wrapping another producer.
    const metricsStore = LGMDM.metrics;
    if (metricsStore?.subscribe) {
      state.unsubscribeMetrics?.();
      state.unsubscribeMetrics = metricsStore.subscribe(({ metrics }) => {
        updateConsoleMetrics(metrics);
      });
    }
  }
  LGMDM.masterConsole.setStageBypass = (stage: 'input' | 'comp' | 'stereo' | 'limiter', bypass: boolean) => {
    if (!(stage in state.stageBypass)) throw new Error(`[Master Console] etapa desconocida: ${stage}`);
    state.stageBypass[stage] = Boolean(bypass);
    const relatedMap: Record<string, string[]> = {
      comp: ['s-thresh', 's-ratio'],
      stereo: ['s-width'],
      limiter: ['s-ceiling'],
    };
    const related = relatedMap[stage] || [];
    related.forEach((controlId) => {
      const el = byId<HTMLInputElement>(controlId);
      if (!el) throw new Error(`[Master Console] falta control técnico #${controlId}`);
      if (state.stageBypass[stage]) {
        if (el.dataset.consoleSaved == null) el.dataset.consoleSaved = el.value;
        if (stage === 'comp') el.value = controlId === 's-ratio' ? '1' : '0';
        if (stage === 'stereo') el.value = '1';
        if (stage === 'limiter') el.value = '0.999';
      } else if (el.dataset.consoleSaved != null) {
        el.value = el.dataset.consoleSaved;
        delete el.dataset.consoleSaved;
      }
      el.dispatchEvent(new Event('input', { bubbles: true }));
    });
    updateReadouts(); updateStageCards();
    scheduleConsolePreview();
  };
  LGMDM.masterConsole.getChainOverrides = () => ({
    comp_bypass: !!state.stageBypass.comp,
    stereo_bypass: !!state.stageBypass.stereo,
    limiter_bypass: !!state.stageBypass.limiter,
  });
  LGMDM.masterConsole.setAB=setAB; LGMDM.masterConsole.toggleAB=toggleAB; LGMDM.masterConsole.schedulePreview=scheduleConsolePreview;
  LGMDM.masterConsole.stopAllPlayback=stopAllPlayback;
  LGMDM.console = LGMDM.masterConsole;
  function teardown(){
    if(state.raf){ cancelAnimationFrame(state.raf); state.raf=0; }
    // FIX A5: limpiar previewTimer (línea 572) que antes no se cancelaba en
    // teardown → podía disparar previewController.request() post-teardown.
    if(LGMDM.masterConsole.previewTimer){ clearTimeout(LGMDM.masterConsole.previewTimer); LGMDM.masterConsole.previewTimer=null; }
    if(state._windowListeners){ try { state._windowListeners.abort(); } catch (_) {} state._windowListeners=null; }
    if(state._fileNameObserver){ state._fileNameObserver.disconnect(); state._fileNameObserver=null; }
    if(state._waveformCleanup){ state._waveformCleanup(); state._waveformCleanup=null; }
    if(state._waterfallCleanup){ state._waterfallCleanup(); state._waterfallCleanup=null; }
    if(state._eqChainCleanup){ state._eqChainCleanup(); state._eqChainCleanup=null; }
    if(state.unsubscribeMetrics){ state.unsubscribeMetrics(); state.unsubscribeMetrics=null; }
    state.timeBuf = null; state.wfBuf = null;
    // W1: resetear contadores del ring (los objetos quedan para reusar tras HMR).
    state.waveHistoryWriteIdx = 0; state.waveHistoryLen = 0;
    // U-1: release the EQ-response reusable buffers too.
    state.dbOut = null; state.eqFreqs = null; _eqFilters.length = 0;
    wired=false;
  }
  LGMDM.masterConsole.teardown=teardown;

  // FIX A5: el comentario decía "idempotent wire guard (global) — survives
  // HMR reloads" pero `consoleWired` era `let` dentro del IIFE → se reseteaba
  // en cada re-ejecución del módulo (HMR) → NO sobrevivía. Lo movemos a
  // LGMDM.masterConsole.consoleWired (global, persiste entre reloads) para que
  // el comentario sea verdad. (Regla 7: comentario que miente = prohibido.)
  function wireOnce() {
    if ((LGMDM.masterConsole as Record<string, unknown>).consoleWired) return;
    (LGMDM.masterConsole as Record<string, unknown>).consoleWired = true;
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', wire, { once: true });
    } else {
      wire();
    }
  }

  function teardownAll() {
    teardown();
    try { audioTap.teardown(); } catch (_) {}
    (LGMDM.masterConsole as Record<string, unknown>).consoleWired = false;
  }
  window.addEventListener('beforeunload', teardownAll, { once: true });

  wireOnce();
})();

// Public surface (typed) — consumed by visual suite, params-builder, etc.
export interface ChainOverrides {
  comp_bypass: boolean;
  stereo_bypass: boolean;
  limiter_bypass: boolean;
}

export function getChainOverrides(): ChainOverrides {
  const g = lgmdm();
  return (g.masterConsole?.getChainOverrides?.() ?? {
    comp_bypass: false,
    stereo_bypass: false,
    limiter_bypass: false,
  }) as ChainOverrides;
}

export function isPlaying(): boolean {
  const g = lgmdm();
  return Boolean(g.masterConsole?.isPlaying?.());
}

export function teardown(): void {
  const g = lgmdm();
  g.masterConsole?.teardown?.();
}

export type MasterConsole = {
  getChainOverrides: typeof getChainOverrides;
  isPlaying: typeof isPlaying;
  teardown: typeof teardown;
  setStageBypass: (stage: string, bypass: boolean) => void;
};

const g = lgmdm();
g.console = g.masterConsole;
