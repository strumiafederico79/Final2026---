import { lg } from '../../core/lgmdm';
// features/workspace/meters-dashboard.ts — Dashboard, medidores principales.
// Port de /root/nuevito/frontend/upstream-frontend/dist/js/10-meters-dashboard.js
// (PRODUCTION reference, no del aporte experimental).
//
// El live meters en tiempo real está separado en `features/audio/timeline-meters.ts`
// (sigue el patrón del dist: 10-meters-dashboard.js + 44-timeline-meters.js).
//

import { metricsStore, type MetricsEvent, type MetricsStore } from '../../core/metrics-store';
import { clamp01 } from '../../core/utils';





declare global {
  interface Window {
    // (window.clamp01 ya está declarado en core/utils.ts)
    showLoudnessMeter?: (v: number | null | undefined) => void;
  }
}

// lg() desde el accesor único core/lgmdm (antes: definición local duplicada).
type LgApiRequired = NonNullable<ReturnType<typeof lg>['api']> & {
  client: NonNullable<NonNullable<ReturnType<typeof lg>['api']>['client']>;
  apiBase: NonNullable<NonNullable<ReturnType<typeof lg>['api']>['apiBase']>;
};
function lgApi(): LgApiRequired {
  const a = lg().api;
  if (!a?.client || !a.apiBase) throw new Error('[meters-dashboard] api bridge no disponible');
  return a as LgApiRequired;
}

// ── Bind sliders → previewController.request() ────────────────────────

const previewTriggerIds = [
  's-preview-start',
  's-ingain', 's-peak', 's-uselufs', 's-lufstarget',
  's-thresh', 's-ratio', 's-cattack', 's-crelease', 's-cmakeup',
  's-comp-link', 's-oversample',
  's-glue-bypass', 's-glue-thresh', 's-glue-ratio', 's-glue-attack', 's-glue-release', 's-glue-makeup',
  's-glue-pdr', 's-glue-pdr-hold',
  's-hp', 's-air', 's-shelf-freq', 's-lowshelf', 's-lowshelf-freq',
  's-comp-pdr', 's-comp-pdr-hold', 's-mb-pdr', 's-mb-pdr-hold',
  's-mscomp-pdr', 's-mscomp-pdr-hold',
  's-mb-sw-lowx', 's-mb-sw-highx', 's-mb-sw-low', 's-mb-sw-mid', 's-mb-sw-high',
  's-eq1freq', 's-eq1gain', 's-eq1q',
  's-eq2freq', 's-eq2gain', 's-eq2q',
  's-eq3freq', 's-eq3gain', 's-eq3q',
  's-eq4freq', 's-eq4gain', 's-eq4q',
  's-eq5freq', 's-eq5gain', 's-eq5q',
  's-eq6freq', 's-eq6gain', 's-eq6q',
  's-tatt', 's-tsus', 's-satdrive', 's-satmode', 's-satmix',
  's-mgain', 's-sgain', 's-width', 's-enhancer', 's-haas', 's-bassmono',
  's-rsize', 's-rwet', 's-ceiling', 's-lrelease',
  's-format',
  's-mb-lowx', 's-mb-highx',
  's-mb-low-th', 's-mb-low-ratio', 's-mb-low-att', 's-mb-low-rel', 's-mb-low-mu',
  's-mb-mid-th', 's-mb-mid-ratio', 's-mb-mid-att', 's-mb-mid-rel', 's-mb-mid-mu',
  's-mb-high-th', 's-mb-high-ratio', 's-mb-high-att', 's-mb-high-rel', 's-mb-high-mu',
  'mb-bypass',
  's-dyneq-bypass', 's-dyneq-freq', 's-dyneq-q', 's-dyneq-thresh', 's-dyneq-ratio', 's-dyneq-attack', 's-dyneq-release', 's-dyneq-maxred',
  's-reso-bypass', 's-reso-freq', 's-reso-q', 's-reso-thresh', 's-reso-ratio', 's-reso-attack', 's-reso-release', 's-reso-maxred',
  's-mono-freq', 's-mono-amount', 's-eq-mode', 's-lp-taps',
  's-tonalbal-bypass', 's-tonalbal-amount', 's-tonalbal-boost', 's-tonalbal-cut', 's-tonalbal-bands',
  'parallelBypass', 'parallelMix', 'parallelThresh', 'parallelRatio', 'parallelAttack', 'parallelRelease',
  'mb-stereo-bypass',
  's-clip-bypass', 's-clip-mode', 's-clip-ceiling', 's-clip-drive',
  's-lp-bypass', 's-lp-cutoff',
  's-mseq-bypass', 's-mseq-mid-freq', 's-mseq-side-freq',
  's-mscomp-bypass',
  's-nr-bypass', 's-nr-strength', 's-nr-noise-sample-sec',
];

const controller = new AbortController();
const { signal } = controller;
let unsubscribeMetrics: (() => void) | null = null;
const bind = lg().ui?.bindOnce;

previewTriggerIds.forEach((id) => {
  const el = document.getElementById(id);
  if (!el) return;
  const evt = el.tagName === 'SELECT' || (el as HTMLInputElement).type === 'checkbox' ? 'change' : 'input';
  bind?.(el, evt, () => {
    const pc = (window.LGMDM as { previewController?: { request?: () => void } }).previewController;
    pc?.request?.();
  }, `preview-${evt}`);
});

// ── Dashboard polling ─────────────────────────────────────────────────

// FIX M10: `dashboardWS` era dead code — se declaraba y se seteaba a null
// pero nunca se asignaba a un WebSocket real. El backend /ws/dashboard
// existe pero el FE no lo usa (solo hace polling HTTP). Eliminado.
let dashboardPollTimer: number | null = null;
// FIX revisión: generación del poll — stopDashboard() ya no resucita polls en vuelo.
let dashboardPollSeq = 0;

function paintSystemStats(stats: Record<string, unknown>): void {
  if (!stats) return;
  const cpu = document.getElementById('cpu-usage');
  const ram = document.getElementById('ram-usage');
  if (cpu && typeof stats.cpu_percent === 'number') {
    cpu.textContent = stats.cpu_percent.toFixed(0);
  }
  if (ram && typeof stats.ram_percent === 'number') {
    ram.textContent = stats.ram_percent.toFixed(0);
  }
  const chip = document.querySelector('.system-chip') as HTMLElement | null;
  if (chip) {
    const label = chip.querySelector('span:not(.system-dot)');
    const queue = stats.queue as { queued?: number; processing?: number } | undefined;
    const active = stats.active_job as { filename?: string } | undefined;
    if (label) {
      if (active || (queue?.processing && queue.processing > 0)) {
        label.textContent = `PROCESSING${active?.filename ? ` · ${active.filename}` : ''}`;
      } else if (queue?.queued && queue.queued > 0) {
        label.textContent = `QUEUED (${queue.queued})`;
      } else {
        label.textContent = 'ENGINE READY';
      }
    }
    const cpuStr = typeof stats.cpu_percent === 'number' ? `CPU: ${stats.cpu_percent}%` : '';
    const ramStr = typeof stats.ram_used_mb === 'number' && typeof stats.ram_total_mb === 'number'
      ? `RAM: ${stats.ram_used_mb}MB / ${stats.ram_total_mb}MB`
      : '';
    chip.title = `Backend OK · ${[cpuStr, ramStr].filter(Boolean).join(' · ')}`;
  }
  window.dispatchEvent(new CustomEvent('lgmdm:system-stats', { detail: stats }));
}

function startDashboardPolling(): void {
  stopDashboard();
  const seq = dashboardPollSeq;
  // FIX revisión: lgApi() lanza si falta el bridge (el guard if(!api) era muerto).
  let api: LgApiRequired;
  try {
    api = lgApi();
  } catch {
    return;
  }
  let pollFailures = 0;
  let delayMs = 5000;
  // Single-flight con setTimeout recursivo (antes setInterval+async: un poll
  // lento/reintentado se solapaba con el siguiente y martillaba un backend
  // caído). Backoff exponencial hasta 30s entre fallos; corta tras 12.
  const schedule = (): void => {
    if (seq !== dashboardPollSeq) return;
    dashboardPollTimer = window.setTimeout(() => { void poll(); }, delayMs);
  };
  const poll = async (): Promise<void> => {
    if (seq !== dashboardPollSeq) return;
    try {
      // FIX K4: client.get lanza ApiError en !ok (incluido 401/403). Revisamos
      // .status en el error para detener el polling si la sesión expiró.
      const res = await api.client.get(`${api.apiBase()}/dashboard`);
      if (seq !== dashboardPollSeq) return;
      if (res.ok) {
        pollFailures = 0;
        delayMs = 5000;
        const stats = await res.json() as Record<string, unknown>;
        paintSystemStats(stats);
      }
    } catch (e) {
      if (seq !== dashboardPollSeq) return;
      const status = (e as { status?: number }).status;
      if (status === 401 || status === 403) { stopDashboard(); return; }
      pollFailures++;
      if (pollFailures >= 12) { stopDashboard(); return; }
      delayMs = Math.min(30_000, delayMs * 2);
    }
    schedule();
  };
  schedule();
}

function stopDashboard(): void {
  dashboardPollSeq++;
  if (dashboardPollTimer) {
    clearTimeout(dashboardPollTimer);
    dashboardPollTimer = null;
  }
}

function startDashboard(): void {
  stopDashboard();
  if (!lg().api?.hasSession?.()) return;
  startDashboardPolling();
}

bind?.(window, 'lgmdm:authenticated', startDashboard as EventListener, 'dashboard-authenticated');
bind?.(window, 'lgmdm:logged-out', stopDashboard as EventListener, 'dashboard-logged-out');
startDashboard();

// ── Metrics Store → meters principales ───────────────────────────────

(function subscribeToMetrics(): void {
  const store = lg().metrics || metricsStore;
  if (!store?.subscribe) return;

  function fill(id: string, value: unknown, floor: number, ceiling = 0): void {
    const el = document.getElementById(id);
    if (!el) return;
    const n = Number(value);
    const pct = `${clamp01((n - floor) / (ceiling - floor)) * 100}%`;
    el.style.height = pct;
    el.style.width = '100%';
    if (Number.isFinite(n)) {
      el.setAttribute('aria-valuenow', String(Math.round(n * 10) / 10));
    }
  }

  function text(id: string, value: unknown, suffix = ''): void {
    const el = document.getElementById(id);
    if (!el) return;
    const n = Number(value);
    el.textContent = Number.isFinite(n) ? `${n.toFixed(1)}${suffix}` : `-∞${suffix}`;
  }

  // ── Peak hold + clip latch (C4.4) ─────────────────────────────────────
  // Peak hold 1.5 s y luego caída rápida (20 dB/s). Clip: latch ≥2 s o
  // hasta clic (C4.4). Rojo es semántico de metering, no decoración (§5).
  interface HoldState { hold: number; ts: number; last: number }
  const peakHoldSt: HoldState = { hold: -Infinity, ts: 0, last: 0 };
  const tpHoldSt: HoldState = { hold: -Infinity, ts: 0, last: 0 };
  let clipUntil = 0;

  function stepHold(st: HoldState, v: number, now: number): number {
    if (Number.isFinite(v)) {
      if (v >= st.hold) { st.hold = v; st.ts = now; }
      else if (now - st.ts > 1500) {
        const dt = Math.max(0, now - st.last) / 1000;
        st.hold = Math.max(v, st.hold - 20 * dt);
        if (st.hold <= v) { st.hold = v; st.ts = now; }
      }
    }
    st.last = now;
    return st.hold;
  }

  function ensureHoldMarker(fillId: string): HTMLElement | null {
    const fill = document.getElementById(fillId);
    const track = fill?.parentElement;
    if (!fill || !track) return null;
    let marker = track.querySelector<HTMLElement>(':scope > .meter-peak-hold');
    if (!marker) {
      marker = document.createElement('div');
      marker.className = 'meter-peak-hold';
      marker.setAttribute('aria-hidden', 'true');
      marker.style.cssText =
        'position:absolute;left:0;right:0;height:2px;background:#F4F1EA;pointer-events:none;';
      if (getComputedStyle(track).position === 'static') track.style.position = 'relative';
      track.appendChild(marker);
    }
    return marker;
  }

  const peakMarker = ensureHoldMarker('meterPeakFill');
  const tpMarker = ensureHoldMarker('meterTruePeakFill');
  const holdMarkers: Record<string, HTMLElement | null> = {
    meterPeakFill: peakMarker,
    meterTruePeakFill: tpMarker,
  };

  function placeHold(fillId: string, holdDb: number, floor: number, ceiling = 0): void {
    const marker = holdMarkers[fillId];
    if (!marker) return;
    if (!Number.isFinite(holdDb)) { marker.style.display = 'none'; return; }
    marker.style.display = 'block';
    marker.style.bottom = `${clamp01((holdDb - floor) / (ceiling - floor)) * 100}%`;
  }

  // Clic limpia el latch de clipping (C4.4: latch hasta clic o ≥2 s).
  ['meterPeakFill', 'meterTruePeakFill', 'meterPeakReadout', 'meterTruePeakReadout'].forEach((id) => {
    const el = document.getElementById(id);
    el?.addEventListener('pointerdown', () => { clipUntil = 0; });
    el?.parentElement?.addEventListener('pointerdown', () => { clipUntil = 0; });
  });

  function update(payload: MetricsEvent): void {
    const m = payload.metrics || {};
    const peak = Number(m.peak_db);
    const rms = Number(m.rms_db);
    const lufs = Number(m.lufs_momentary ?? m.lufs);
    const truePeak = Number(m.true_peak_db);
    const corr = Number(m.stereo_correlation);
    const mono = Number(m.mono_compatibility_db);

    fill('meterPeakFill', peak, -60, 0);
    fill('meterRmsFill', rms, -60, 0);
    fill('meterLufsFill', lufs, -40, 0);
    fill('meterTruePeakFill', truePeak, -60, 0);
    // C4.4: peak/clip a partir de la telemetría en vivo (≥30 FPS vía rAF).
    const now = performance.now();
    if ((Number.isFinite(peak) && peak >= 0) || (Number.isFinite(truePeak) && truePeak >= 0)) {
      clipUntil = now + 2000;
    }
    const clipped = now < clipUntil;
    placeHold('meterPeakFill', stepHold(peakHoldSt, peak, now), -60);
    placeHold('meterTruePeakFill', stepHold(tpHoldSt, truePeak, now), -60);
    text('meterPeakReadout', peak, clipped ? ' dB · CLIP' : ' dB');
    text('meterRmsReadout', rms, ' dB');
    text('meterLufsReadout', lufs, ' LUFS');
    text('meterTruePeakReadout', truePeak, clipped ? ' dBTP · CLIP' : ' dBTP');
    const peakReadEl = document.getElementById('meterPeakReadout');
    if (peakReadEl) {
      peakReadEl.style.color = clipped ? '#ff5a4e' : '';
      peakReadEl.title = clipped ? 'Clipping detectado · clic para limpiar' : '';
    }

    // eq-waveform.ts expone showLoudnessMeter en LGMDM.eqWaveform (no en window).
    const showLufs = (lg().eqWaveform as { showLoudnessMeter?: (v: number | null | undefined) => void } | undefined)
      ?.showLoudnessMeter ?? window.showLoudnessMeter;
    if (typeof showLufs === 'function' && Number.isFinite(lufs)) {
      showLufs(lufs);
    }

    const stereoFill = document.getElementById('stereoMeterFill');
    if (stereoFill && Number.isFinite(corr)) {
      stereoFill.style.width = `${clamp01((corr + 1) / 2) * 100}%`;
      stereoFill.setAttribute('aria-valuenow', String(Math.round(corr * 100) / 100));
      stereoFill.setAttribute('aria-valuetext', `correlación ${corr.toFixed(2)}`);
    }
    if (Number.isFinite(corr)) {
      const el = document.getElementById('stereoMeterReadout');
      if (el) el.textContent = `corr: ${corr.toFixed(2)}`;
    }
    if (Number.isFinite(mono)) {
      const el = document.getElementById('monoCompatReadout');
      if (el) el.textContent = `mono: ${mono.toFixed(1)} dB`;
    }

    const bands = Array.isArray(m.spectrum) ? (m.spectrum as number[]) : [];
    const bandIds = ['sub', 'bass', 'lowmid', 'mid', 'highmid', 'air'];
    bandIds.forEach((id, i) => {
      const v = Number(bands[i]);
      const bar = document.getElementById(`fb-${id}`);
      const read = document.getElementById(`fbv-${id}`);
      if (bar && Number.isFinite(v)) {
        bar.style.width = `${clamp01((v + 80) / 80) * 100}%`;
        bar.setAttribute('aria-valuenow', String(Math.round(v)));
        bar.setAttribute('aria-valuetext', `${Math.round(v)} dB`);
      }
      if (read && Number.isFinite(v)) read.textContent = `${v.toFixed(0)} dB`;
    });

    const _chain = (m.meters as Record<string, unknown> | undefined) || (m.chain_meters as Record<string, unknown> | undefined) || m;
    const mb = (_chain.mb as Record<string, unknown> | undefined) || (_chain.mb_meters as Record<string, unknown> | undefined) || {};
    const compM = (_chain.comp as Record<string, unknown> | undefined) || (_chain.comp_meters as Record<string, unknown> | undefined) || {};
    const glueM = (_chain.glue as Record<string, unknown> | undefined) || (_chain.glue_meters as Record<string, unknown> | undefined) || {};
    const parM = (_chain.parallel as Record<string, unknown> | undefined) || (_chain.parallel_meters as Record<string, unknown> | undefined) || {};
    const msComp = (_chain.ms_comp as Record<string, unknown> | undefined) || (_chain.ms_comp_meters as Record<string, unknown> | undefined) || {};
    const deess = (_chain.deess_meters as Record<string, unknown> | undefined) || {};
    const reso = (_chain.reso as Record<string, unknown> | undefined) || (_chain.reso_meters as Record<string, unknown> | undefined) || {};
    const preLim = (_chain.pre_limiter as Record<string, unknown> | undefined) || {};
    const postLim = (_chain.post_limiter as Record<string, unknown> | undefined) || {};

    // GR section SIEMPRE visible (no show/hide).
    const grSection = document.getElementById('mbGrSection');
    if (grSection) grSection.classList.remove('hidden-panel');

    function grBar(barId: string, readId: string, grDb: unknown, opts: { bypassLabel?: string } = {}): void {
      const bar = document.getElementById(barId);
      const read = document.getElementById(readId);
      const v = Number(grDb);
      const reducedDb = Number.isFinite(v) ? Math.abs(v) : 0;
      if (bar) {
        bar.style.width = `${clamp01(reducedDb / 18) * 100}%`;
        bar.setAttribute('aria-valuenow', String(Math.round(reducedDb * 10) / 10));
        bar.setAttribute('aria-valuetext', `${reducedDb.toFixed(1)} dB`);
      }
      const textVal = Number.isFinite(v) ? `${reducedDb.toFixed(1)} dB` : (opts.bypassLabel || '0.0 dB');
      if (read) {
        read.textContent = textVal;
        read.setAttribute?.('aria-valuenow', String(Math.round(reducedDb * 10) / 10));
        read.setAttribute?.('aria-valuetext', textVal);
      }
    }

    grBar('grBarLow', 'grReadLow', mb.low_gr_db);
    grBar('grBarMid', 'grReadMid', mb.mid_gr_db);
    grBar('grBarHigh', 'grReadHigh', mb.high_gr_db);
    grBar('grBarComp', 'grReadComp', compM.gr_db);
    grBar('grBarGlue', 'grReadGlue', glueM.bypass ? null : glueM.gr_db, { bypassLabel: 'bypass' });
    grBar('grBarParallel', 'grReadParallel', parM.bypass ? null : parM.gr_db, { bypassLabel: 'bypass' });
    grBar('grBarMsCompMid', 'grReadMsCompMid', msComp.bypass ? null : (msComp.mid as Record<string, unknown> | undefined)?.gr_db, { bypassLabel: 'bypass' });
    grBar('grBarMsCompSide', 'grReadMsCompSide', msComp.bypass ? null : (msComp.side as Record<string, unknown> | undefined)?.gr_db, { bypassLabel: 'bypass' });
    grBar('grBarDeess', 'grReadDeess', deess.bypass ? null : deess.gr_db, { bypassLabel: 'bypass' });
    grBar('grBarReso', 'grReadReso', reso.bypass ? null : reso.gr_db, { bypassLabel: 'bypass' });

    function vuBar(id: string, dbValue: unknown, suffix: string): void {
      const el = document.getElementById(id);
      if (!el) return;
      const v = Number(dbValue);
      if (Number.isFinite(v)) {
        el.textContent = `${v.toFixed(1)}${suffix}`;
        el.setAttribute('aria-valuenow', String(Math.round(v * 10) / 10));
        el.setAttribute('aria-valuetext', `${v.toFixed(1)}${suffix}`);
      } else {
        el.textContent = '--';
        el.setAttribute('aria-valuenow', '0');
        el.setAttribute('aria-valuetext', '--');
      }
    }

    vuBar('vuPreRms', preLim.rms_db, ' dB');
    vuBar('vuPrePeak', preLim.peak_db, ' dB');
    // BUGFIX (id fantasma): 'vuPreLufs' no existe en el markup (el Pre-Limiter
    // solo tiene RMS/Peak — el backend mide rms_db/peak_db, sin LUFS pre) y
    // esta llamada escribía en la nada. El LUFS real vive post-limiter
    // ('vuPostLufs', el único con campo en pre/post_limiter).
    vuBar('vuPostRms', postLim.rms_db, ' dB');
    vuBar('vuPostPeak', postLim.peak_db, ' dB');
    vuBar('vuPostLufs', postLim.lufs, ' LUFS');
    vuBar('vuPostGr', postLim.gr_db, ' dB');

    updateMetersSummary(m);
  }

  // SR no debe recibir 60 updates/segundo del meter — solo anunciamos
  // cruces significativos (peak > -3 dBFS, true peak > -1 dBTP, cambio
  // grande de LUFS). Throttle: 1 Hz máx.
  const _summaryState = { lastText: '', lastTs: 0, lastPeak: -Infinity, lastLufs: -Infinity as number };
  function updateMetersSummary(m: Record<string, unknown>): void {
    const now = performance.now();
    if (now - _summaryState.lastTs < 1000) return;
    const peak = Number(m.peak_db);
    const truePeak = Number(m.true_peak_db);
    const lufs = Number(m.lufs_momentary ?? m.lufs);
    let textVal: string | null = null;
    if (Number.isFinite(truePeak) && truePeak > -1) {
      textVal = `Atención: True Peak ${truePeak.toFixed(1)} dBTP cerca del clipping.`;
    } else if (Number.isFinite(peak) && peak > -3 && _summaryState.lastPeak <= -3) {
      textVal = `Peak subió a ${peak.toFixed(1)} dB.`;
    } else if (Number.isFinite(lufs) && Math.abs(lufs - (_summaryState.lastLufs ?? lufs)) > 2) {
      textVal = `Loudness momentáneo: ${lufs.toFixed(1)} LUFS.`;
    }
    _summaryState.lastTs = now;
    _summaryState.lastPeak = Number.isFinite(peak) ? peak : _summaryState.lastPeak;
    _summaryState.lastLufs = Number.isFinite(lufs) ? lufs : _summaryState.lastLufs;
    if (textVal && textVal !== _summaryState.lastText) {
      const el = document.getElementById('metersSummary');
      if (el) el.textContent = textVal;
      _summaryState.lastText = textVal;
    }
  }

  // BUGFIX (panel de medidores sordo para siempre — "LUFS no funciona"):
  // antes `unsubscribeMetrics = store.subscribe(update)` se liberaba en
  // teardownLiveMeters(), que file-handling llama en CADA carga de archivo
  // (para limpiar medidores viejos). Tras el primer archivo, update() quedaba
  // desuscripto PARA SIEMPRE: Peak/RMS/LUFS/Stereo/bands dejaban de pintarse
  // aunque el análisis publicara métricas (verificado en vivo: 2 análisis OK,
  // evento analysis-updated ✓, publish ✓, DOM muerto). Ahora: (a) la
  // suscripción se gestiona por su cuenta con guard anti-doble-suscripción
  // (HMR: el objeto LGMDM sobrevive a la re-eval del módulo) y (b) se libera
  // SOLO en unload — el ciclo real del dashboard.
  subscribeDashboardMetrics(store as MetricsStore, update);

  window.addEventListener('analysis-updated', (evt) => {
    const data = (evt as CustomEvent).detail;
    if (data && typeof store.publish === 'function') {
      try { store.publish(data, { source: 'analysis' }); } catch (_) { /* ignore */ }
    }
  }, { signal });
})();

// ── Live Meters (no-op: el RAF y el AudioContext viven en timeline-meters.ts) ──

// Suscripción del dashboard al metrics store (single source of truth).
// Idempotente entre re-evals de módulo (HMR): el unsubscribe anterior vive en
// LGMDM.meters, que sobrevive al HMR — un listener huérfano actualizaría DOM
// muerto.
function subscribeDashboardMetrics(
  storeRef: MetricsStore,
  updateFn: (event: MetricsEvent) => void,
): void {
  const api = (lg().meters = lg().meters || {}) as Record<string, unknown>;
  const prev = api.__unsubMetrics as (() => void) | undefined;
  if (typeof prev === 'function') {
    try { prev(); } catch { /* ignore */ }
    api.__unsubMetrics = undefined;
  }
  unsubscribeMetrics = storeRef.subscribe(updateFn);
  api.__unsubMetrics = unsubscribeMetrics;
}

function teardownLiveMeters(): void {
  // U-4: the old live-meters teardown (cancelAnimationFrame, src.stop(),
  // ctx.close()) was dead — metersRafId/metersSourceNode/metersAudioCtx were
  // never assigned (only `|| null` inits + `= null` here). Real cleanup of the
  // live-meters RAF/AudioContext lives in timeline-meters.ts.
  // BUGFIX (panel sordo para siempre): la suscripción al metrics store YA NO
  // se libera acá — este teardown lo llama file-handling en CADA carga de
  // archivo y mataba el dashboard entero (ver subscribeDashboardMetrics). La
  // liberación real es releaseDashboardMetrics(), en unload.
}

function releaseDashboardMetrics(): void {
  const api = (lg().meters = lg().meters || {}) as Record<string, unknown>;
  const unsub = (api.__unsubMetrics as (() => void) | undefined) ?? unsubscribeMetrics;
  if (typeof unsub === 'function') {
    try { unsub(); } catch { /* ignore */ }
  }
  api.__unsubMetrics = undefined;
  unsubscribeMetrics = null;
}

// ── API pública ───────────────────────────────────────────────────────

const wLGMDM = lg();
const metersApi = (wLGMDM.meters = wLGMDM.meters || {}) as Record<string, unknown>;
(metersApi as { stopDashboard: () => void }).stopDashboard = stopDashboard;
(metersApi as { teardownLiveMeters: () => void }).teardownLiveMeters = teardownLiveMeters;

// HMR idempotency: el flag ahora SÍ se lee. En re-eval se retira el listener
// anterior en vez de acumular un beforeunload por módulo cargado.
const gGlobal = wLGMDM as Record<string, unknown>;
if (gGlobal.metersDashboardBound === true) {
  const prev = gGlobal.__metersBeforeUnload as EventListener | undefined;
  if (prev) window.removeEventListener('beforeunload', prev);
}
gGlobal.metersDashboardBound = true;

// Cleanup en beforeunload
const onUnload = () => {
  stopDashboard();
  teardownLiveMeters();
  // La suscripción al store se libera acá (ciclo real del dashboard) — ya no
  // en teardownLiveMeters (que file-loading llama por cada archivo).
  releaseDashboardMetrics();
  controller.abort();
};
gGlobal.__metersBeforeUnload = onUnload;
window.addEventListener('beforeunload', onUnload);

export {};
