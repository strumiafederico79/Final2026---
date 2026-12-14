import { lgmdm } from '../../../core/lgmdm';
// Namespace vía el accesor único core/lgmdm (antes: slices locales LgmdmGlobal).
// ms-imager.ts — pro widget

import { getPrefersReducedMotion, fitCanvas } from '../../../core/utils';

interface MsImagerData {
  width: number;
  correlation: number;
}

interface MsImagerUpdate {
  width?: number;
  correlation?: number;
}

interface MsImagerOptions {
  [key: string]: unknown;
}

interface ThemeColors {
  good?: string;
  warn?: string;
  danger?: string;
  accent?: string;
  text?: string;
  muted?: string;
  bg?: string;
}



function readThemeColors(): ThemeColors | null {
  const tc = lgmdm().themeColors?.();  if (tc) return tc;
  if (typeof document === 'undefined') return null;
  const s = getComputedStyle(document.documentElement);
  return {
    good: s.getPropertyValue('--ui-good').trim() || '#45f6b2',
    warn: s.getPropertyValue('--ui-warn').trim() || '#ffbd4a',
    danger: s.getPropertyValue('--ui-danger').trim() || '#ff4264',
    accent: s.getPropertyValue('--ui-accent').trim() || '#23e7ff',
    text: s.getPropertyValue('--ui-text').trim() || '#f4f7ff',
    muted: s.getPropertyValue('--ui-muted').trim() || '#8995b0',
    bg: s.getPropertyValue('--ui-surface').trim() || '#0d1220',
  };
}

const PALETTE = readThemeColors();

const COLOR_BG = (PALETTE && PALETTE.bg) || '#0d1020';
const COLOR_ARC = 'rgba(147,164,255,0.25)';
const COLOR_NEEDLE_GOOD = (PALETTE && PALETTE.good) || '#35f2a3';
const COLOR_NEEDLE_WARN = (PALETTE && PALETTE.warn) || '#ffd84d';
const COLOR_NEEDLE_BAD = (PALETTE && PALETTE.danger) || '#ff5f72';
const COLOR_TEXT = (PALETTE && PALETTE.text) || '#f7f8ff';
const COLOR_MUTED = (PALETTE && PALETTE.muted) || '#9ba6c4';
const COLOR_TICK = 'rgba(147,164,255,0.45)';

function colorForCorrelation(c: number): string {
  if (c >= 0) return COLOR_NEEDLE_GOOD;
  if (c >= -0.3) return COLOR_NEEDLE_WARN;
  return COLOR_NEEDLE_BAD;
}

export class MsImagerWidget {
  /** Insert instance (set by proInsertRack.create, MX-01). */
  static Insert: unknown = null;

  canvas: HTMLCanvasElement | null = null;
  ctx: CanvasRenderingContext2D | null = null;
  options: MsImagerOptions = {};
  cssSize = 400;
  data: MsImagerData = { width: 1.0, correlation: 0.5 };

  private _dpr = 1;
  private _needleAngle = 0;
  private _raf = 0;
  private _ro: ResizeObserver | null = null;
  private _abort: AbortController | null = null;
  private _destroyed = false;
  // FIX revisión: handler nombrado para poder removerlo en teardown (antes leak por instancia).
  private _beforeUnload = (): void => { try { this.teardown(); } catch (_) { /* noop */ } };
  // FIX P4: estado del arrastre del slider Width (antes solo se dibujaba).
  private _draggingWidth = false;
  private _dragStartX = 0;
  private _dragStartW = 1;

  constructor() {
    /* noop — fields initialised above. */
  }

  init(canvas: HTMLCanvasElement | null, options: MsImagerOptions = {}): void {
    if (!canvas) return;
    this.canvas = canvas;
    this.options = options || {};
    this._abort = new AbortController();

    // Canvas cuadrado (min(width, height)), DPR-aware.
    const rect = canvas.getBoundingClientRect();
    const side = Math.max(Math.min(rect.width, rect.height), 240);
    this.cssSize = side;
    this._dpr = Math.min(window.devicePixelRatio || 1, 2);
    fitCanvas(canvas, side, side, this._dpr, 'css');
    canvas.style.width = `${side}px`;
    canvas.style.height = `${side}px`;
    const ctx = canvas.getContext('2d');
    if (ctx) {
      this.ctx = ctx;
    }
    canvas.setAttribute('tabindex', '0');
    // FIX P4: el canvas es operable (slider Width) además de medidor.
    canvas.setAttribute('role', 'slider');
    canvas.setAttribute('aria-label', 'Mid/Side width (0–200%) · correlation meter (−1 anti-phase to +1 mono)');
    canvas.title = 'Width: arrastrar · doble clic o Ctrl+clic restablece (100%) · Shift+arrastrar o Shift+rueda: fino';
    this._bindWidth(canvas);
    this._updateWidthAria();

    this._render();

    // ResizeObserver — re-dimensiona y redibuja cuando el CSS cambia.
    if (typeof ResizeObserver !== 'undefined') {
      this._ro = new ResizeObserver(() => this.onResize());
      this._ro.observe(canvas);
    }

    // rAF loop sólo cuando NO hay preferencia de reducción de movimiento.
    if (!getPrefersReducedMotion()) {
      this._startTick();
    }

    // Coordinated disposal: aborting tears down the rAF + ResizeObserver.
    this._abort.signal.addEventListener('abort', () => {
      if (this._raf) {
        cancelAnimationFrame(this._raf);
        this._raf = 0;
      }
      if (this._ro) {
        try {
          this._ro.disconnect();
        } catch {
          /* noop */
        }
        this._ro = null;
      }
    });

    window.addEventListener('beforeunload', this._beforeUnload, { once: true });
  }

  onResize(): void {
    if (!this.canvas || this._destroyed) return;
    this._dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = this.canvas.getBoundingClientRect();
    const side = Math.max(Math.min(rect.width, rect.height), 240);
    this.cssSize = side;
    fitCanvas(this.canvas, side, side, this._dpr, 'css');
    this.canvas.style.width = `${side}px`;
    this.canvas.style.height = `${side}px`;
    this._render();
  }

  onTick(): void {
    this._render();
  }

  update(data: MsImagerUpdate | null = null): void {
    const d = data || {};
    this.data = {
      width: typeof d.width === 'number' ? d.width : 1.0,
      correlation: typeof d.correlation === 'number' ? d.correlation : 0.5,
    };
    this._updateWidthAria();
    // Sin loop rAF: cada update() repinta sincrónicamente (antes el loop
    // infinito a 60fps era el único camino fuera de reduced-motion).
    this._render();
  }

  // ── Width slider interactivo (FIX P4) ─────────────────────────
  // Geometría ÚNICA compartida por draw e hit-test (zona ±12px ≥ 24px, L2.1).
  private _widthSliderGeom(): { x: number; y: number; w: number } {
    const sz = this.cssSize;
    return { x: 20, y: sz - 18, w: sz - 40 };
  }

  private _bindWidth(canvas: HTMLCanvasElement): void {
    const signal = this._abort?.signal;
    if (!signal) return;
    canvas.addEventListener('mousedown', (e) => this._onWidthDown(e), { signal });
    canvas.addEventListener('mousemove', (e) => this._onWidthMove(e), { signal });
    window.addEventListener('mouseup', () => { this._draggingWidth = false; }, { signal });
    canvas.addEventListener('dblclick', (e) => this._onWidthReset(e), { signal });
    canvas.addEventListener('wheel', (e) => this._onWidthWheel(e), { passive: false, signal });
    canvas.addEventListener('keydown', (e) => this._onWidthKey(e), { signal });
  }

  private _widthFromX(x: number): number {
    const g = this._widthSliderGeom();
    return Math.max(0, Math.min(2, ((x - g.x) / g.w) * 2));
  }

  private _setWidth(w: number): void {
    if (this._destroyed) return;
    this.data.width = Math.max(0, Math.min(2, w));
    const cb = (this.options as { onWidthChange?: unknown }).onWidthChange;
    if (typeof cb === 'function') (cb as (v: number) => void)(this.data.width);
    this._updateWidthAria();
    this._render();
  }

  private _updateWidthAria(): void {
    if (!this.canvas) return;
    this.canvas.setAttribute('aria-valuemin', '0');
    this.canvas.setAttribute('aria-valuemax', '2');
    this.canvas.setAttribute('aria-valuenow', this.data.width.toFixed(2));
    this.canvas.setAttribute('aria-valuetext', `${Math.round(this.data.width * 100)}%`);
  }

  private _onWidthDown(e: MouseEvent): void {
    if (!this.canvas) return;
    const rect = this.canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    const g = this._widthSliderGeom();
    // Ctrl/Cmd+clic = restablecer al 100% (gramática C4.1).
    if (e.ctrlKey || e.metaKey) {
      if (Math.abs(y - g.y) <= 12) { e.preventDefault(); this._setWidth(1); }
      return;
    }
    if (x >= g.x && x <= g.x + g.w && Math.abs(y - g.y) <= 12) {
      this._draggingWidth = true;
      this._dragStartX = x;
      this._dragStartW = this.data.width;
      if (!e.shiftKey) this._setWidth(this._widthFromX(x));
    }
  }

  private _onWidthMove(e: MouseEvent): void {
    if (!this._draggingWidth || !this.canvas) return;
    const rect = this.canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const g = this._widthSliderGeom();
    if (e.shiftKey) {
      const dw = ((x - this._dragStartX) / g.w) * 2 * 0.1;
      this._setWidth(this._dragStartW + dw);
    } else {
      this._setWidth(this._widthFromX(x));
    }
  }

  private _onWidthReset(e: MouseEvent): void {
    if (!this.canvas) return;
    const rect = this.canvas.getBoundingClientRect();
    const y = e.clientY - rect.top;
    const g = this._widthSliderGeom();
    if (Math.abs(y - g.y) <= 12) this._setWidth(1);
  }

  private _onWidthWheel(e: WheelEvent): void {
    if (!this.canvas) return;
    const rect = this.canvas.getBoundingClientRect();
    const y = e.clientY - rect.top;
    const g = this._widthSliderGeom();
    if (Math.abs(y - g.y) > 12) return;
    e.preventDefault();
    const step = (e.shiftKey ? 0.005 : 0.05) * (e.deltaY < 0 ? 1 : -1);
    this._setWidth(this.data.width + step);
  }

  private _onWidthKey(e: KeyboardEvent): void {
    let delta = 0;
    if (e.key === 'ArrowRight' || e.key === 'ArrowUp') delta = e.shiftKey ? 0.005 : 0.05;
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') delta = e.shiftKey ? -0.005 : -0.05;
    else if (e.key === 'Home') { e.preventDefault(); this._setWidth(0); return; }
    else if (e.key === 'End') { e.preventDefault(); this._setWidth(2); return; }
    else return;
    e.preventDefault();
    this._setWidth(this.data.width + delta);
  }

  resize(): void {
    this.onResize();
  }

  /** Alias kept for legacy callers (premium-suite.teardownProFeatures). */
  destroy(): void {
    this.teardown();
  }

  teardown(): void {
    window.removeEventListener('beforeunload', this._beforeUnload);
    if (this._destroyed) return;
    this._destroyed = true;
    if (this._abort) {
      this._abort.abort();
      this._abort = null;
    }
    this.canvas = null;
    this.ctx = null;
  }

  private _startTick(): void {
    // Render estático único: onTick solo dibuja desde this.data, que cambia
    // vía update() (que ya repinta). Nada de loop infinito a 60fps.
    this.onTick();
  }

  private _render(): void {
    const ctx = this.ctx;
    if (!ctx) return;
    const sz = this.cssSize;
    ctx.clearRect(0, 0, sz, sz);
    ctx.fillStyle = COLOR_BG;
    ctx.fillRect(0, 0, sz, sz);

    const cx = sz / 2;
    const cy = sz * 0.55;
    const r = sz * 0.42;

    const startA = Math.PI;
    const endA = 2 * Math.PI;

    ctx.lineWidth = 14;
    ctx.strokeStyle = COLOR_ARC;
    ctx.beginPath();
    ctx.arc(cx, cy, r, startA, endA);
    ctx.stroke();

    const stops: ReadonlyArray<{ t: number; c: string }> = [
      { t: 0.0, c: COLOR_NEEDLE_BAD },
      { t: 0.3, c: COLOR_NEEDLE_WARN },
      { t: 0.5, c: COLOR_NEEDLE_GOOD },
      { t: 1.0, c: COLOR_NEEDLE_GOOD },
    ];
    const grad =
      typeof ctx.createConicGradient === 'function'
        ? ctx.createConicGradient(startA, cx, cy)
        : null;
    if (grad) {
      stops.forEach((s) => grad.addColorStop(s.t, s.c));
      ctx.lineWidth = 6;
      ctx.strokeStyle = grad;
    } else {
      ctx.lineWidth = 6;
      ctx.strokeStyle = COLOR_NEEDLE_GOOD;
    }
    ctx.beginPath();
    ctx.arc(cx, cy, r, startA, endA);
    ctx.stroke();

    const corr = Math.max(-1, Math.min(1, this.data.correlation || 0));
    const target = startA + ((corr + 1) / 2) * (endA - startA);
    // Bajo prefers-reduced-motion: snap (sin easing). Sino, easing suave.
    if (getPrefersReducedMotion()) {
      this._needleAngle = target;
    } else {
      this._needleAngle += (target - this._needleAngle) * 0.15;
    }
    const a = this._needleAngle;
    const nx = cx + Math.cos(a) * (r - 4);
    const ny = cy + Math.sin(a) * (r - 4);

    const ncol = colorForCorrelation(corr);
    ctx.lineCap = 'round';
    ctx.strokeStyle = ncol;
    ctx.shadowColor = ncol;
    ctx.shadowBlur = 10;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(nx, ny);
    ctx.stroke();
    ctx.shadowBlur = 0;

    ctx.fillStyle = ncol;
    ctx.beginPath();
    ctx.arc(cx, cy, 8, 0, Math.PI * 2);
    ctx.fill();

    ctx.fillStyle = COLOR_TEXT;
    ctx.font = '700 20px system-ui, -apple-system, sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(corr.toFixed(2), cx, sz * 0.42);

    ctx.fillStyle = COLOR_MUTED;
    ctx.font = '11px system-ui, -apple-system, sans-serif';
    ctx.fillText('Pearson correlation', cx, sz * 0.42 + 22);

    ctx.font = '600 12px system-ui, -apple-system, sans-serif';
    ctx.fillStyle = COLOR_MUTED;
    ctx.textAlign = 'left';
    ctx.fillText('−1 anti-phase', cx - r, cy + 20);
    ctx.textAlign = 'right';
    ctx.fillText('+1 mono', cx + r, cy + 20);
    ctx.textAlign = 'center';

    const tickY = cy + 26;
    for (let i = -5; i <= 5; i++) {
      const tt = (i + 5) / 10;
      const tx = cx - r + tt * 2 * r;
      ctx.strokeStyle = COLOR_TICK;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(tx, tickY);
      ctx.lineTo(tx, tickY + (i % 5 === 0 ? 8 : 4));
      ctx.stroke();
      if (i % 5 === 0) {
        ctx.fillStyle = COLOR_MUTED;
        ctx.font = '10px system-ui, -apple-system, sans-serif';
        ctx.fillText((i / 5).toFixed(1), tx, tickY + 16);
      }
    }

    const { x: sliderX, y: sliderY, w: sliderW } = this._widthSliderGeom();
    const wVal = Math.max(0, Math.min(2, this.data.width || 1));
    const wT = wVal / 2;

    ctx.fillStyle = 'rgba(147,164,255,0.18)';
    ctx.fillRect(sliderX, sliderY - 2, sliderW, 4);
    const fillW = sliderW * wT;
    const fillGrd = ctx.createLinearGradient(sliderX, 0, sliderX + fillW, 0);
    fillGrd.addColorStop(0, '#42e8ff');
    fillGrd.addColorStop(1, '#a78bff');
    ctx.fillStyle = fillGrd;
    ctx.fillRect(sliderX, sliderY - 2, fillW, 4);

    ctx.fillStyle = COLOR_TEXT;
    ctx.beginPath();
    ctx.arc(sliderX + fillW, sliderY, 6, 0, Math.PI * 2);
    ctx.fill();

    ctx.fillStyle = COLOR_MUTED;
    ctx.font = '10px system-ui, -apple-system, sans-serif';
    ctx.textAlign = 'left';
    ctx.fillText('Width', sliderX, sliderY - 10);
    ctx.textAlign = 'right';
    ctx.fillText(`${Math.round(wVal * 100)}%`, sliderX + sliderW, sliderY - 10);
    ctx.textAlign = 'center';
  }
}

// ── Registration on the LGMDM namespace (legacy compat) ──────────
const LG = lgmdm();
LG.proFeatures = LG.proFeatures || {};
LG.proFeatures.msImagerWidget = MsImagerWidget;
LG.proFeatures.widgets = LG.proFeatures.widgets || {};
LG.proFeatures.widgets['ms-imager'] = MsImagerWidget;

// ── MX-01 — Migrate to Insert abstraction (HMR-safe) ─────────────
// Frontend-only: correlación M/S + width slider local, sin /dsp/*.
let _registered = false;
function bootstrap(): void {
  if (_registered) return;
  _registered = true;
  try {
    const rack = LG.proInsertRack;
    if (
      rack &&
      typeof rack.create === 'function' &&
      rack.CATALOG &&
      rack.CATALOG['ms-imager']
    ) {
      const inst = rack.create({
        id: 'ms-imager',
        title: '📐 M/S Imager',
        widget: MsImagerWidget,
      });
      if (inst) {
        MsImagerWidget.Insert = inst;
        rack.registry = rack.registry || {};
        rack.registry['ms-imager'] = inst;
      }
    }
  } catch { /* insert-migration ya ejecutado */ }
}
bootstrap();
