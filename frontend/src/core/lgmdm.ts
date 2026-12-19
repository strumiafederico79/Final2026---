// core/lgmdm.ts — Accesor ÚNICO al namespace global `window.LGMDM`.
//
// Antes cada módulo definía su propia copia de `lg()`/`lgmdm()` con un slice
// tipado ad-hoc (39 definiciones). Como los slices no coincidían entre sí,
// los módulos terminaban casteando (`as unknown as`) en cada frontera — la
// causa raíz del bug de contrato `metrics` (TS2345). Migration 2026-12-11:
//
//  - Los slices que montan los módulos core (api, ui, dom, utils, metrics,
//    state, formatters) tienen tipo concreto y compartido acá.
//  - El índice `[key: string]: any` queda como vía legacy para los slices
//    todavía sin declarar (ai, mixer*, console, …): a medida que un slice
//    se tipa en serio, se declara arriba y sale del índice.
//  - `state` se intersecta con `Record<string, any>` porque el estado
//    público acumula props dinámicas por módulo (abSnapshotA, etc.) que
//    `PublicState` no declara; las props declaradas conservan su tipo.

import type { PublicState, ThemePalette } from './state';
import type { bindOnce, escapeHtml, getContent, safeAudioSrc, showStatus, showToast, clearResults } from './ui';
import type { byId, cachedEl, invalidateCachedEl, requireById } from './dom';
import type { clamp, clamp01, formatDbValue, formatLinearThresholdToDb, genUUID, logFreq, getPrefersReducedMotion, prefersReducedMotion } from './utils';
import type { MetricsEvent, MetricsSnapshot } from './metrics-store';
import type { ApiClient, DownloadResult, WsAuthTarget } from './api';
import type { ModalHandle, ModalOptions } from './modal-helper';

/** Slice `api` montado por core/api (bridge `window.LGMDM.api`). */
/**
 * A/B loudness-matched (recomendación LANDR-gap #2): metadatos que el backend
 * calcula al terminar un master (analysis_before/after LUFS) para que el
 * player A/B iguale el loudness de ambos brazos — sólo atenuación (ganancias
 * ≤ 0 dB), nunca boost.
 */
export interface ABLoudnessMatch {
  original_lufs: number;
  master_lufs: number;
  target_lufs: number;
  original_gain_db: number;
  master_gain_db: number;
}

export interface LgmdmApiSlice {
  apiBase?: () => string;
  apiUrl?: (path?: string) => string;
  wsUrl?: (path?: string) => string;
  wsAuthUrl?: (path?: string) => Promise<WsAuthTarget>;
  hasSession?: () => boolean;
  /** @deprecated compat: devuelve 'cookie-session' si hay sesión, ya no un JWT. */
  authToken?: () => string;
  csrfToken?: () => string;
  authHeaders?: (extra?: HeadersInit, method?: string) => Record<string, string>;
  apiFetch?: <T>(endpoint: string, options?: RequestInit) => Promise<T>;
  downloadAuthenticated?: (endpoint: string, options?: { filename?: string } & RequestInit) => Promise<DownloadResult>;
  resolveApiTarget?: (path: string) => string;
  client?: ApiClient;
}

/** Slice `ui` montado por core/ui (bridge `window.LGMDM.ui`). El índice
 *  absorbe extensiones de otros módulos (modal-helper cuelga openModal…). */
export interface LgmdmUiSlice {
  bindOnce?: typeof bindOnce;
  initDeclarativeControls?: () => void;
  escapeHtml?: typeof escapeHtml;
  safeAudioSrc?: typeof safeAudioSrc;
  getContent?: typeof getContent;
  clearResults?: typeof clearResults;
  showStatus?: typeof showStatus;
  showToast?: typeof showToast;
  openModal?: (opts?: ModalOptions) => ModalHandle | null;
  closeModal?: (modalEl: HTMLElement) => void;
  isModalOpen?: (modalEl: HTMLElement) => boolean;
  closeAllModals?: () => void;
  teardownModals?: () => void;
  [key: string]: unknown;
}

/** Slice `dom` montado por core/dom (bridge `window.LGMDM.dom`). */
export interface LgmdmDomSlice {
  cachedEl?: typeof cachedEl;
  invalidateCachedEl?: typeof invalidateCachedEl;
  byId?: typeof byId;
  requireById?: typeof requireById;
  [key: string]: unknown;
}

/** Slice `utils` montado por core/utils (bridge `window.LGMDM.utils`). */
export interface LgmdmUtilsSlice {
  clamp?: typeof clamp;
  clamp01?: typeof clamp01;
  genUUID?: typeof genUUID;
  formatDbValue?: typeof formatDbValue;
  formatLinearThresholdToDb?: typeof formatLinearThresholdToDb;
  logFreq?: typeof logFreq;
  getPrefersReducedMotion?: typeof getPrefersReducedMotion;
  prefersReducedMotion?: typeof prefersReducedMotion;
  [key: string]: unknown;
}

/** Slice `metrics` (contrato real de core/metrics-store). */
export interface LgmdmMetricsSlice {
  subscribe?: (cb: (event: MetricsEvent) => void) => () => void;
  publish?: (data: unknown, meta?: { source?: string }) => MetricsSnapshot | null;
}

/** Instancia mínima de un widget pro (contrato runtime de premium-suite). */
export interface ProWidgetInstanceLike {
  init?(...args: unknown[]): unknown;
  update?(...args: unknown[]): unknown;
}

/** Clase widget montada en `LGMDM.proFeatures.<algo>Widget`. */
export type ProWidgetClassLike = new () => ProWidgetInstanceLike;

/** Slice `proFeatures.audioTap` (tipo exacto de core/audio-tap). */
export type LgmdmAudioTapSlice = typeof import('./audio-tap').audioTap;

/** Slice `proFeatures`: widgets por nombre legacy + registro `widgets` + tabs. */
export interface LgmdmProFeaturesSlice {
  widgets?: Record<string, unknown>;
  tabs?: Record<string, ((container: HTMLElement, metrics?: unknown) => void) | undefined>;
  audioTap?: LgmdmAudioTapSlice;
  crossDemaskWidget?: ProWidgetClassLike;
  drMeterWidget?: ProWidgetClassLike;
  isoCompensationWidget?: ProWidgetClassLike;
  loudnessPenaltyWidget?: ProWidgetClassLike;
  loudnessWarWidget?: ProWidgetClassLike;
  msImagerWidget?: ProWidgetClassLike;
  multibandTransientWidget?: ProWidgetClassLike;
  phantomSubWidget?: ProWidgetClassLike;
  phaseRotationWidget?: ProWidgetClassLike;
  referenceMatchWidget?: ProWidgetClassLike;
  resonanceTamerWidget?: ProWidgetClassLike;
  reverbWidget?: ProWidgetClassLike;
  saturationWidget?: ProWidgetClassLike;
  spectralTiltWidget?: ProWidgetClassLike;
  [key: string]: unknown;
}

/** Spec mínima aceptada por `proInsertRack.create` desde los widgets. */
export interface LgmdmInsertSpecLike {
  id: string;
  title?: string | undefined;
  endpoint?: string | undefined;
  widget?: unknown;
}

/** Slice `proInsertRack` (API pública de features/pro/insert-rack). */
export interface LgmdmProInsertRackSlice {
  create?(spec: LgmdmInsertSpecLike): unknown;
  CATALOG?: Record<string, unknown>;
  registry?: Record<string, unknown>;
  teardown?: () => void;
}

/** Slice `formatters` montado por core/state. */
export interface LgmdmFormattersSlice {
  formatDbValue: (v: unknown, digits?: number) => string;
  formatLinearThresholdToDb: (v: unknown, digits?: number) => string;
  genUUID: () => string;
  getTrackBaseName: () => string;
  currentTrackNameParam: () => string;
  prefillTrackNameFromFile: () => void;
}

/**
 * Namespace global completo. Las props declaradas tienen tipo concreto;
 * el índice `any` absorbe los slices legacy aún sin tipar.
 */
export interface LgmdmNamespace {
  state?: PublicState & Record<string, any>;
  api?: LgmdmApiSlice & Record<string, any>;
  ui?: LgmdmUiSlice;
  dom?: LgmdmDomSlice;
  utils?: LgmdmUtilsSlice;
  metrics?: LgmdmMetricsSlice;
  formatters?: Readonly<LgmdmFormattersSlice>;
  themeColors?: () => ThemePalette;
  proFeatures?: LgmdmProFeaturesSlice;
  proInsertRack?: LgmdmProInsertRackSlice;
  config?: { maxFileBytes?: number; maxFileMb?: number; previewDurationSec?: number };
  errors?: {
    handleClientError?: (e: unknown, msg: string, ctx: Record<string, unknown>) => void;
    safeToast?: (title: string, err: unknown) => void;
    [key: string]: unknown;
  };
  storage?: {
    get?: (key: unknown, fallback?: unknown) => string | unknown | null;
    set?: (key: unknown, value: string) => boolean;
    remove?: (key: unknown) => boolean;
    getJSON?: <T = unknown>(key: unknown, fallback?: T) => T;
    setJSON?: (key: unknown, value: unknown) => boolean;
  };
  undo?: {
    manager?: unknown;
    undoLastChange?: () => void;
    redoLastChange?: () => void;
    toggleHistoryPanel?: () => void;
    [key: string]: unknown;
  };
  ab?: {
    // El player A/B real alterna 'master' | 'original' (visualizer-helpers).
    setMode?: (mode: 'master' | 'original') => void;
    getGainNode?: () => GainNode | null;
    isPlaying?: () => boolean;
    teardown?: () => void;
    stop?: () => void;
    toggle?: () => void;
    // A/B loudness-matched (recomendación LANDR-gap #2): igualar ambos brazos
    // al LUFS del más quieto para comparar de oído sin el sesgo del nivel.
    setLoudnessMatch?: (enabled: boolean) => void;
    getLoudnessMatch?: () => ABLoudnessMatch | null;
    [key: string]: unknown;
  };
  visualizers?: {
    renderFFT?: (series: FftSeriesInput[]) => void;
    renderAnalysisSingle?: (a: Record<string, unknown>) => void;
    renderAnalysisComparison?: (before: Record<string, unknown>, after: Record<string, unknown>) => void;
    renderPerceptualStandalone?: (a: Record<string, unknown>) => void;
    setupABPlayer?: (blob: Blob, match?: ABLoudnessMatch) => Promise<void>;
    stopAB?: () => void;
    setPreviewStatus?: (msg: string) => void;
    [key: string]: unknown;
  };
  // Legacy sin tipar (ai, mixer*, console, spectrum, …):
  // se tipan y declaran arriba a medida que se migran.
  [key: string]: any;
}

/**
 * Serie que acepta `renderFFT` (visualizer-helpers). Los campos son
 * `unknown` a propósito: los datos vienen de JSON del backend y el
 * renderer los coerciona/valida antes de dibujar. Compatible con el
 * `FftSeries` más estricto de analysis/view (contravarianza).
 */
export interface FftSeriesInput {
  label?: unknown;
  color?: unknown;
  data?: unknown;
}

/** Devuelve `window.LGMDM`, creándolo si falta (nunca pierde el bridge). */
export function lgmdm(): LgmdmNamespace {
  const w = window as Window & { LGMDM?: LgmdmNamespace };
  if (!w.LGMDM) w.LGMDM = {};
  return w.LGMDM;
}

/** Alias corto usado por la mayoría de los módulos (`lg().state…`). */
export const lg = lgmdm;
