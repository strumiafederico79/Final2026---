// params-builder.ts — mastering params assembler

import { byId, requireById } from '../../core/dom';
import { lgmdm } from '../../core/lgmdm';
import { escapeHtml } from '../../core/ui';
// Sin ciclo: undo-redo no importa params-builder (usa window.applyPresetToUI).
import { recordChange } from '../editor/undo-redo';
import type { MasteringState } from '../editor/undo-redo';

(function () {
  // dom/ui/formatters directos de core; namespace vía core/lgmdm.
      // Lectura tolerante por campo: un slider faltante omite ESE campo
      // (undefined -> buildParams lo filtra y el backend aplica su default)
      // en vez de abortar todo el collect. Logueo una sola vez por id.
      const softMissing = new Set<string>();
      function softEl(id: string): HTMLInputElement | null {
        const el = byId<HTMLInputElement>(id);
        if (!el && !softMissing.has(id)) {
          softMissing.add(id);
          console.error(`[params] control faltante, campo omitido: #${id}`);
        }
        return el;
      }
      function softVal(id: string): string | undefined {
        const el = softEl(id);
        if (!el) return undefined;
        return (el.dataset && el.dataset.consoleSaved != null) ? el.dataset.consoleSaved : el.value;
      }
      function softChecked(id: string): boolean | undefined {
        const el = softEl(id);
        return el ? el.checked : undefined;
      }
      function getParamVal(id: string): string | undefined {
        return softVal(id);
      }
      function collectStrict(): Record<string, string | boolean | number | undefined> {
        const platform = softVal("s-platform");
        const obj: Record<string, string | boolean | number | undefined> = {
          input_gain_db: softVal("s-ingain"),
          target_peak: softVal("s-peak"),
          use_lufs_normalize: softChecked("s-uselufs"),
          // FIX K6: el backend declara `loudness_target` (mastering.py:186, 266, 368),
          // no `target_lufs`. Antes se mandaba `target_lufs` y se descartaba en
          // silencio → el LUFS objetivo del usuario nunca se aplicaba.
          loudness_target: softVal("s-lufstarget"),
          // MEJORA: LUFS adaptativo a la sensibilidad del oído humano (ISO 226),
          // el mismo mecanismo que ya existía solo para reference matching
          // (ver 08-reference-mastering.js) — ahora también disponible acá.
          adaptive_loudness_weighting: byId<HTMLInputElement>("s-uselufs-adaptive")?.checked ?? false,
          loudness_sensitivity_amount: ((parseFloat(byId<HTMLInputElement>("s-uselufs-sensitivity")?.value || "65") / 100)).toFixed(2),
          comp_threshold_db: getParamVal("s-thresh"),
          comp_ratio: getParamVal("s-ratio"),
          comp_attack_ms: softVal("s-cattack"),
          comp_release_ms: softVal("s-crelease"),
          comp_makeup_db: softVal("s-cmakeup"),
          comp_pdr: softChecked("s-comp-pdr"),
          comp_pdr_hold_ms: softVal("s-comp-pdr-hold"),
          comp_stereo_link: softChecked("s-comp-link"),
          oversample_mode: softVal("s-oversample"),
          nr_bypass: softChecked("s-nr-bypass"),
          nr_strength: softVal("s-nr-strength"),
          nr_noise_sample_sec: softVal("s-nr-noise-sample-sec"),
          glue_bypass: softChecked("s-glue-bypass"),
          glue_threshold_db: softVal("s-glue-thresh"),
          glue_ratio: softVal("s-glue-ratio"),
          glue_attack_ms: softVal("s-glue-attack"),
          glue_release_ms: softVal("s-glue-release"),
          glue_makeup_db: softVal("s-glue-makeup"),
          glue_pdr: softChecked("s-glue-pdr"),
          glue_pdr_hold_ms: softVal("s-glue-pdr-hold"),
          clipper_bypass: softChecked("s-clip-bypass"),
          clipper_mode: softVal("s-clip-mode"),
          clipper_ceiling: softVal("s-clip-ceiling"),
          clipper_drive_db: softVal("s-clip-drive"),
          hp_cutoff: softVal("s-hp"),
          lp_bypass: softChecked("s-lp-bypass"),
          lp_cutoff: softVal("s-lp-cutoff"),
          high_shelf_gain_db: softVal("s-air"),
          high_shelf_freq_hz: softVal("s-shelf-freq"),
          low_shelf_gain_db: softVal("s-lowshelf"),
          low_shelf_freq_hz: softVal("s-lowshelf-freq"),
          eq1_freq: softVal("s-eq1freq"),
          eq1_gain: softVal("s-eq1gain"),
          eq1_q: softVal("s-eq1q"),
          eq2_freq: softVal("s-eq2freq"),
          eq2_gain: softVal("s-eq2gain"),
          eq2_q: softVal("s-eq2q"),
          eq3_freq: softVal("s-eq3freq"),
          eq3_gain: softVal("s-eq3gain"),
          eq3_q: softVal("s-eq3q"),
          eq4_freq: softVal("s-eq4freq"),
          eq4_gain: softVal("s-eq4gain"),
          eq4_q: softVal("s-eq4q"),
          eq5_freq: softVal("s-eq5freq"),
          eq5_gain: softVal("s-eq5gain"),
          eq5_q: softVal("s-eq5q"),
          eq6_freq: softVal("s-eq6freq"),
          eq6_gain: softVal("s-eq6gain"),
          eq6_q: softVal("s-eq6q"),
          transient_attack: softVal("s-tatt"),
          transient_sustain: softVal("s-tsus"),
          saturation_drive: softVal("s-satdrive"),
          saturation_mode: softVal("s-satmode"),
          saturation_mix: softVal("s-satmix"),
          mid_gain_db: softVal("s-mgain"),
          side_gain_db: softVal("s-sgain"),
          stereo_width_amount: getParamVal("s-width"),
          use_stereo_enhancer: softChecked("s-enhancer"),
          haas_delay_ms: softVal("s-haas"),
          enhancer_bass_mono_freq: softVal("s-bassmono"),
          reverb_size: softVal("s-rsize"),
          reverb_wet: softVal("s-rwet"),
          limiter_ceiling: getParamVal("s-ceiling"),
          // FIX K6: /master/sync no declara `limiter_ceiling` (lineal 0.5–1.0),
          // solo `ceiling_db` (dB, rango -1.0 a 0.0; mastering.py:268). Antes el
          // ceiling del usuario se descartaba en /master/sync. Convertimos
          // lineal→dB (20·log10) y clampeamos a [-1.0, 0.0] para que pase la
          // validación de FastAPI en ambos endpoints. /master async acepta
          // ambos y prioriza `limiter_ceiling` (mastering.py:208), así que el
          // valor lineal exacto se preserva ahí; /master/sync usa este ceiling_db.
          ceiling_db: (() => {
            const lin = parseFloat(getParamVal("s-ceiling") ?? "");
            if (!Number.isFinite(lin) || lin <= 0) return -0.3; // default del backend
            const db = 20 * Math.log10(lin);
            return Math.max(-1.0, Math.min(0.0, db));
          })(),
          limiter_release_ms: softVal("s-lrelease"),
          output_format: softVal("s-format"),
          output_bit_depth: softVal("s-bitdepth"),
          dither_mode: softVal("s-dither-mode"),
          // multiband
          mb_low_crossover: softVal("s-mb-lowx"),
          mb_high_crossover: softVal("s-mb-highx"),
          mb_low_threshold_db: softVal("s-mb-low-th"),
          mb_low_ratio: softVal("s-mb-low-ratio"),
          mb_low_attack_ms: softVal("s-mb-low-att"),
          mb_low_release_ms: softVal("s-mb-low-rel"),
          mb_low_makeup_db: softVal("s-mb-low-mu"),
          mb_mid_threshold_db: softVal("s-mb-mid-th"),
          mb_mid_ratio: softVal("s-mb-mid-ratio"),
          mb_mid_attack_ms: softVal("s-mb-mid-att"),
          mb_mid_release_ms: softVal("s-mb-mid-rel"),
          mb_mid_makeup_db: softVal("s-mb-mid-mu"),
          mb_high_threshold_db: softVal("s-mb-high-th"),
          mb_high_ratio: softVal("s-mb-high-ratio"),
          mb_high_attack_ms: softVal("s-mb-high-att"),
          mb_high_release_ms: softVal("s-mb-high-rel"),
          mb_high_makeup_db: softVal("s-mb-high-mu"),
          mb_pdr: softChecked("s-mb-pdr"),
          mb_pdr_hold_ms: softVal("s-mb-pdr-hold"),
          mb_bypass: softChecked("mb-bypass"),
          // Multiband Stereo Width
          mb_stereo_bypass: softChecked("mb-stereo-bypass"),
          mb_stereo_low_width: softVal("s-mb-sw-low"),
          mb_stereo_mid_width: softVal("s-mb-sw-mid"),
          mb_stereo_high_width: softVal("s-mb-sw-high"),
          mb_stereo_low_crossover: softVal("s-mb-sw-lowx"),
          mb_stereo_high_crossover: softVal("s-mb-sw-highx"),
        };
        // Master console overrides (A/B + per-stage bypass)
        const consoleOverrides = lgmdm().console?.getChainOverrides?.() || {};
        Object.assign(obj, consoleOverrides);
        // Dynamic EQ
        obj.parallel_bypass = softChecked("parallelBypass");
        obj.parallel_mix = softVal("parallelMix");
        obj.parallel_threshold_db = softVal("parallelThresh");
        obj.parallel_ratio = softVal("parallelRatio");
        obj.parallel_attack_ms = softVal("parallelAttack");
        obj.parallel_release_ms = softVal("parallelRelease");
        obj.ms_eq_bypass = softChecked("s-mseq-bypass");
        obj.ms_mid_freq = softVal("s-mseq-mid-freq");
        obj.ms_mid_gain = softVal("s-mseq-mid-gain");
        obj.ms_mid_q = softVal("s-mseq-mid-q");
        obj.ms_side_freq = softVal("s-mseq-side-freq");
        obj.ms_side_gain = softVal("s-mseq-side-gain");
        obj.ms_side_q = softVal("s-mseq-side-q");
        obj.ms_comp_bypass = softChecked("s-mscomp-bypass");
        obj.ms_comp_mid_threshold_db = softVal("s-mscomp-mid-thresh");
        obj.ms_comp_mid_ratio = softVal("s-mscomp-mid-ratio");
        obj.ms_comp_mid_attack_ms = softVal("s-mscomp-mid-attack");
        obj.ms_comp_mid_release_ms = softVal("s-mscomp-mid-release");
        obj.ms_comp_mid_makeup_db = softVal("s-mscomp-mid-makeup");
        obj.ms_comp_side_threshold_db = softVal("s-mscomp-side-thresh");
        obj.ms_comp_side_ratio = softVal("s-mscomp-side-ratio");
        obj.ms_comp_side_attack_ms = softVal("s-mscomp-side-attack");
        obj.ms_comp_side_release_ms = softVal("s-mscomp-side-release");
        obj.ms_comp_side_makeup_db = softVal("s-mscomp-side-makeup");
        obj.ms_comp_pdr = softChecked("s-mscomp-pdr");
        obj.ms_comp_pdr_hold_ms = softVal("s-mscomp-pdr-hold");
        obj.dyneq_bypass = softChecked("s-dyneq-bypass");
        obj.dyneq_freq = softVal("s-dyneq-freq");
        obj.dyneq_q = softVal("s-dyneq-q");
        obj.dyneq_threshold_db = softVal("s-dyneq-thresh");
        obj.dyneq_ratio = softVal("s-dyneq-ratio");
        obj.dyneq_attack_ms = softVal("s-dyneq-attack");
        obj.dyneq_release_ms = softVal("s-dyneq-release");
        obj.dyneq_max_reduction_db = softVal("s-dyneq-maxred");
        // Dynamic EQ — banda de resonancias (etapa 3)
        obj.reso_bypass = softChecked("s-reso-bypass");
        obj.reso_freq = softVal("s-reso-freq");
        obj.reso_q = softVal("s-reso-q");
        obj.reso_threshold_db = softVal("s-reso-thresh");
        obj.reso_ratio = softVal("s-reso-ratio");
        obj.reso_attack_ms = softVal("s-reso-attack");
        obj.reso_release_ms = softVal("s-reso-release");
        obj.reso_max_reduction_db = softVal("s-reso-maxred");
        // Low-End Mono Maker
        obj.low_end_mono_freq = softVal("s-mono-freq");
        obj.low_end_mono_amount = softVal("s-mono-amount");
        // EQ Mode
        obj.eq_mode = softVal("s-eq-mode");
        obj.linear_phase_taps = softVal("s-lp-taps");
        obj.tonal_balance_bypass = softChecked("s-tonalbal-bypass");
        obj.tonal_balance_amount = softVal("s-tonalbal-amount");
        obj.tonal_balance_max_boost_db = softVal("s-tonalbal-boost");
        obj.tonal_balance_max_cut_db = softVal("s-tonalbal-cut");
        obj.tonal_balance_max_bands = softVal("s-tonalbal-bands");
        const platformTargetVal = softVal("s-platform");
        if (platformTargetVal) obj.platform_target = platformTargetVal;
        // FIX G: arrancar preview desde segundo 30 del track (no desde el
        // segundo 15 default). Backend ya soporta este parámetro en
        // POST /preview (routers/preview.py:188-189). Si en el futuro se
        // quiere parametrizable, mover a un slider en la UI.
        obj.preview_start_sec = 30;
        return obj;
      }
      // Resiliencia: collect usa ~150 requireById (throw si falta un slider).
      // Sin esto, un solo id renombrado abortaba master/preview completos.
      // Degradación: ante el primer faltante se loguea y se devuelve {} —
      // buildParams filtra null/undefined, así que el backend aplica sus
      // defaults en vez de que el flujo muera. (Refino por-campo pendiente:
      // requiere mapa de defaults; hoy los defaults viven en el backend.)
      function collectMasterParamsObj(): Record<string, string | boolean | number | undefined> {
        try {
          return collectStrict();
        } catch (err) {
          console.error('[params] collect abortado por slider faltante; se envían defaults del backend:', err);
          return {};
        }
      }
      function buildParams() {
        const obj = collectMasterParamsObj();
        // URLSearchParams convierte null/undefined en el string literal "null"/"undefined",
        // lo cual rompe la validación de FastAPI (pattern regex). Se filtran esos valores
        // y se stringifican el resto (booleans/numbers → "true"/"false"/"123") para que
        // el backend reciba el parámetro directamente omitido o como string y use su default.
        const stringObj: Record<string, string> = {};
        for (const [k, v] of Object.entries(obj)) {
          if (v !== null && v !== undefined) stringObj[k] = String(v);
        }
        return new URLSearchParams(stringObj);
      }

      // ── Aplicar parámetros a los controles (inverso de collect) ──────────────
      // window.applyPresetToUI NO existía en ningún módulo: los botones
      // "Confirmar cambios" del chat IA y "Sugerir" llamaban con ?.() sobre
      // undefined → no-op silencioso (el mensaje decía "cargué los parámetros
      // en los controles" pero ningún slider se movía). Este mapa es el
      // inverso exacto de collectMasterParamsObj: clave de parámetro -> id
      // del control que collect lee.
      const PARAM_TO_ELEMENT: Record<string, string> = {
        input_gain_db: "s-ingain", target_peak: "s-peak", use_lufs_normalize: "s-uselufs",
        loudness_target: "s-lufstarget", adaptive_loudness_weighting: "s-uselufs-adaptive",
        loudness_sensitivity_amount: "s-uselufs-sensitivity",
        comp_threshold_db: "s-thresh", comp_ratio: "s-ratio", comp_attack_ms: "s-cattack",
        comp_release_ms: "s-crelease", comp_makeup_db: "s-cmakeup", comp_pdr: "s-comp-pdr",
        comp_pdr_hold_ms: "s-comp-pdr-hold", comp_stereo_link: "s-comp-link",
        oversample_mode: "s-oversample",
        nr_bypass: "s-nr-bypass", nr_strength: "s-nr-strength", nr_noise_sample_sec: "s-nr-noise-sample-sec",
        glue_bypass: "s-glue-bypass", glue_threshold_db: "s-glue-thresh", glue_ratio: "s-glue-ratio",
        glue_attack_ms: "s-glue-attack", glue_release_ms: "s-glue-release", glue_makeup_db: "s-glue-makeup",
        glue_pdr: "s-glue-pdr", glue_pdr_hold_ms: "s-glue-pdr-hold",
        clipper_bypass: "s-clip-bypass", clipper_mode: "s-clip-mode", clipper_ceiling: "s-clip-ceiling",
        clipper_drive_db: "s-clip-drive",
        hp_cutoff: "s-hp", lp_bypass: "s-lp-bypass", lp_cutoff: "s-lp-cutoff",
        high_shelf_gain_db: "s-air", high_shelf_freq_hz: "s-shelf-freq",
        low_shelf_gain_db: "s-lowshelf", low_shelf_freq_hz: "s-lowshelf-freq",
        eq1_freq: "s-eq1freq", eq1_gain: "s-eq1gain", eq1_q: "s-eq1q",
        eq2_freq: "s-eq2freq", eq2_gain: "s-eq2gain", eq2_q: "s-eq2q",
        eq3_freq: "s-eq3freq", eq3_gain: "s-eq3gain", eq3_q: "s-eq3q",
        eq4_freq: "s-eq4freq", eq4_gain: "s-eq4gain", eq4_q: "s-eq4q",
        eq5_freq: "s-eq5freq", eq5_gain: "s-eq5gain", eq5_q: "s-eq5q",
        eq6_freq: "s-eq6freq", eq6_gain: "s-eq6gain", eq6_q: "s-eq6q",
        transient_attack: "s-tatt", transient_sustain: "s-tsus",
        saturation_drive: "s-satdrive", saturation_mode: "s-satmode", saturation_mix: "s-satmix",
        mid_gain_db: "s-mgain", side_gain_db: "s-sgain", stereo_width_amount: "s-width",
        use_stereo_enhancer: "s-enhancer", haas_delay_ms: "s-haas", enhancer_bass_mono_freq: "s-bassmono",
        reverb_size: "s-rsize", reverb_wet: "s-rwet",
        limiter_ceiling: "s-ceiling", limiter_release_ms: "s-lrelease",
        output_format: "s-format", output_bit_depth: "s-bitdepth", dither_mode: "s-dither-mode",
        mb_low_crossover: "s-mb-lowx", mb_high_crossover: "s-mb-highx",
        mb_low_threshold_db: "s-mb-low-th", mb_low_ratio: "s-mb-low-ratio",
        mb_low_attack_ms: "s-mb-low-att", mb_low_release_ms: "s-mb-low-rel", mb_low_makeup_db: "s-mb-low-mu",
        mb_mid_threshold_db: "s-mb-mid-th", mb_mid_ratio: "s-mb-mid-ratio",
        mb_mid_attack_ms: "s-mb-mid-att", mb_mid_release_ms: "s-mb-mid-rel", mb_mid_makeup_db: "s-mb-mid-mu",
        mb_high_threshold_db: "s-mb-high-th", mb_high_ratio: "s-mb-high-ratio",
        mb_high_attack_ms: "s-mb-high-att", mb_high_release_ms: "s-mb-high-rel", mb_high_makeup_db: "s-mb-high-mu",
        mb_pdr: "s-mb-pdr", mb_pdr_hold_ms: "s-mb-pdr-hold", mb_bypass: "mb-bypass",
        mb_stereo_bypass: "mb-stereo-bypass", mb_stereo_low_width: "s-mb-sw-low",
        mb_stereo_mid_width: "s-mb-sw-mid", mb_stereo_high_width: "s-mb-sw-high",
        mb_stereo_low_crossover: "s-mb-sw-lowx", mb_stereo_high_crossover: "s-mb-sw-highx",
        parallel_bypass: "parallelBypass", parallel_mix: "parallelMix",
        parallel_threshold_db: "parallelThresh", parallel_ratio: "parallelRatio",
        parallel_attack_ms: "parallelAttack", parallel_release_ms: "parallelRelease",
        ms_eq_bypass: "s-mseq-bypass", ms_mid_freq: "s-mseq-mid-freq", ms_mid_gain: "s-mseq-mid-gain",
        ms_mid_q: "s-mseq-mid-q", ms_side_freq: "s-mseq-side-freq", ms_side_gain: "s-mseq-side-gain",
        ms_side_q: "s-mseq-side-q",
        ms_comp_bypass: "s-mscomp-bypass", ms_comp_mid_threshold_db: "s-mscomp-mid-thresh",
        ms_comp_mid_ratio: "s-mscomp-mid-ratio", ms_comp_mid_attack_ms: "s-mscomp-mid-attack",
        ms_comp_mid_release_ms: "s-mscomp-mid-release", ms_comp_mid_makeup_db: "s-mscomp-mid-makeup",
        ms_comp_side_threshold_db: "s-mscomp-side-thresh", ms_comp_side_ratio: "s-mscomp-side-ratio",
        ms_comp_side_attack_ms: "s-mscomp-side-attack", ms_comp_side_release_ms: "s-mscomp-side-release",
        ms_comp_side_makeup_db: "s-mscomp-side-makeup", ms_comp_pdr: "s-mscomp-pdr",
        ms_comp_pdr_hold_ms: "s-mscomp-pdr-hold",
        dyneq_bypass: "s-dyneq-bypass", dyneq_freq: "s-dyneq-freq", dyneq_q: "s-dyneq-q",
        dyneq_threshold_db: "s-dyneq-thresh", dyneq_ratio: "s-dyneq-ratio",
        dyneq_attack_ms: "s-dyneq-attack", dyneq_release_ms: "s-dyneq-release",
        dyneq_max_reduction_db: "s-dyneq-maxred",
        reso_bypass: "s-reso-bypass", reso_freq: "s-reso-freq", reso_q: "s-reso-q",
        reso_threshold_db: "s-reso-thresh", reso_ratio: "s-reso-ratio",
        reso_attack_ms: "s-reso-attack", reso_release_ms: "s-reso-release",
        reso_max_reduction_db: "s-reso-maxred",
        low_end_mono_freq: "s-mono-freq", low_end_mono_amount: "s-mono-amount",
        eq_mode: "s-eq-mode", linear_phase_taps: "s-lp-taps",
        tonal_balance_bypass: "s-tonalbal-bypass", tonal_balance_amount: "s-tonalbal-amount",
        tonal_balance_max_boost_db: "s-tonalbal-boost", tonal_balance_max_cut_db: "s-tonalbal-cut",
        tonal_balance_max_bands: "s-tonalbal-bands",
        platform_target: "s-platform",
      };

      function applyPresetToUI(params: Record<string, unknown>, undoLabel: string | null = 'Ajuste de parámetros'): number {
        if (!params || typeof params !== "object") return 0;
        // BUGFIX (undo real): snapshot del estado ANTES de mutar controles;
        // si el apply toca algún campo, se registra en el historial vía
        // recordChange (undo-redo) para que la edición sea deshacible.
        // undoLabel=null → no registrar (restore de undo/redo: applyMasteringState).
        const snapshot = (): MasteringState => {
          const raw = collectMasterParamsObj();
          const out: MasteringState = {};
          for (const [k, v] of Object.entries(raw)) {
            if (v !== undefined && v !== null) out[k] = v as MasteringState[string];
          }
          return out;
        };
        const before = snapshot();
        // Normalizar alias/escalas del backend IA antes de tocar controles:
        // - thresholds que vienen lineales (0..1, chat/fallback) -> *_db dB
        // - target_lufs -> loudness_target + activar "usar LUFS"
        // - limiter_ceiling_db -> lineal para el slider s-ceiling (0.5..1.0)
        const norm: Record<string, unknown> = { ...params };
        const num = (v: unknown): number => (typeof v === "string" ? parseFloat(v) : (v as number));
        for (const k of ["comp_threshold", "mb_low_threshold", "mb_mid_threshold", "mb_high_threshold"]) {
          const v = norm[k];
          if (typeof v === "number" || typeof v === "string") {
            const n = num(v);
            if (Number.isFinite(n)) norm[`${k}_db`] = n <= 1 ? Math.max(-40, Math.min(0, 20 * Math.log10(Math.max(n, 1e-4)))) : n;
          }
          delete norm[k];
        }
        for (const k of ["limiter_ceiling_db", "ceiling_db"]) {
          const v = norm[k];
          if (typeof v === "number" || typeof v === "string") {
            const n = num(v);
            if (Number.isFinite(n)) norm.limiter_ceiling = Math.pow(10, n / 20);
          }
          delete norm[k];
        }
        if (typeof norm.limiter_ceiling === "number" && norm.limiter_ceiling > 1) {
          norm.limiter_ceiling = Math.pow(10, norm.limiter_ceiling / 20);
        }
        if (norm.target_lufs !== undefined) { norm.loudness_target = norm.target_lufs; norm.use_lufs_normalize = true; delete norm.target_lufs; }
        if (norm.platform !== undefined && norm.platform_target === undefined) norm.platform_target = norm.platform;
        delete norm.platform;
        if (norm.stereo_width !== undefined && norm.stereo_width_amount === undefined) norm.stereo_width_amount = norm.stereo_width;
        delete norm.stereo_width;
        if (typeof norm.loudness_sensitivity_amount === "number" && norm.loudness_sensitivity_amount <= 1) {
          norm.loudness_sensitivity_amount = norm.loudness_sensitivity_amount * 100;
        }
        if (norm.ingain !== undefined && norm.input_gain_db === undefined) norm.input_gain_db = norm.ingain;
        delete norm.ingain;

        let applied = 0;
        const skipped: string[] = [];
        for (const [key, value] of Object.entries(norm)) {
          if (value === null || value === undefined) continue;
          const elId = PARAM_TO_ELEMENT[key];
          if (!elId) { skipped.push(key); continue; }
          const el = byId(elId);
          if (!el) { skipped.push(key); continue; }
          if (el instanceof HTMLInputElement && el.type === "checkbox") {
            el.checked = value === true || value === "true" || value === 1;
          } else if (el instanceof HTMLSelectElement) {
            const v = String(value);
            if (!Array.from(el.options).some((o) => o.value === v)) { skipped.push(key); continue; }
            el.value = v;
          } else {
            // BUGFIX (ai-pure-reducers): el valor del modelo se re-clampea al
            // dominio real del control antes de escribirlo (min/max del input),
            // en vez de confiar en que el DOM acote al vuelo: así el valor que
            // viaja en los eventos y queda en el estado es EXACTAMENTE el que
            // se ve en pantalla, y los text/select fuera de dominio se
            // descartan declaradamente (skipped) — nunca "a lo usuario".
            let out: string;
            const num = typeof value === 'number' ? value : Number(value);
            if (Number.isFinite(num)) {
              const mn = Number((el as HTMLInputElement).min);
              const mx = Number((el as HTMLInputElement).max);
              const clamped = Number.isFinite(mn) && num < mn ? mn
                : Number.isFinite(mx) && num > mx ? mx
                : num;
              out = String(clamped);
            } else {
              out = String(value);
            }
            (el as HTMLInputElement).value = out;
          }
          // Disparar eventos para que displays/EQ/canvas se enteren al instante.
          el.dispatchEvent(new Event("input", { bubbles: true }));
          el.dispatchEvent(new Event("change", { bubbles: true }));
          applied++;
        }
        if (skipped.length) console.debug(`[applyPresetToUI] ${applied} aplicados; sin control para: ${skipped.join(", ")}`);
        // Registrar el cambio COMPLETADO en el historial (una entrada de undo
        // por apply de IA/preset/mastering-actions). Si nada se aplicó no hay
        // cambio que registrar.
        if (applied > 0 && undoLabel) {
          try {
            recordChange(before, snapshot(), undoLabel);
          } catch (err) {
            console.error('[applyPresetToUI] recordChange failed:', err);
          }
        }
        return applied;
      }

      (window as unknown as { applyPresetToUI?: typeof applyPresetToUI }).applyPresetToUI = applyPresetToUI;

      // ── Vista previa de parámetros corregidos antes de masterizar ───────────────
      const PARAM_PREVIEW_GROUPS = [
        {
          title: "Entrada / Loudness",
          keys: ["input_gain_db", "target_peak", "use_lufs_normalize", "loudness_target",
                 "adaptive_loudness_weighting", "loudness_sensitivity_amount", "platform_target"],
        },
        {
          title: "Compresor",
          keys: [
            "comp_threshold_db",
            "comp_ratio",
            "comp_attack_ms",
            "comp_release_ms",
            "comp_makeup_db",
            "comp_pdr",
            "comp_pdr_hold_ms",
            "comp_stereo_link",
            "oversample_mode",
          ],
        },
        {
          title: "EQ",
          keys: [
            "hp_cutoff",
            "high_shelf_gain_db",
            "high_shelf_freq_hz",
            "low_shelf_gain_db",
            "low_shelf_freq_hz",
            "eq1_freq",
            "eq1_gain",
            "eq1_q",
            "eq2_freq",
            "eq2_gain",
            "eq2_q",
            "eq3_freq",
            "eq3_gain",
            "eq3_q",
            "eq4_freq",
            "eq4_gain",
            "eq4_q",
            "eq5_freq",
            "eq5_gain",
            "eq5_q",
            "eq6_freq",
            "eq6_gain",
            "eq6_q",
          ],
        },
        {
          title: "Transient / Saturación",
          keys: ["transient_attack", "transient_sustain", "saturation_drive", "saturation_mode", "saturation_mix"],
        },
        {
          title: "Estéreo",
          keys: [
            "mid_gain_db",
            "side_gain_db",
            "stereo_width_amount",
            "use_stereo_enhancer",
            "haas_delay_ms",
            "enhancer_bass_mono_freq",
          ],
        },
        {
          title: "Glue Compressor",
          keys: [
            "glue_bypass",
            "glue_threshold_db",
            "glue_ratio",
            "glue_attack_ms",
            "glue_release_ms",
            "glue_makeup_db",
            "glue_pdr",
            "glue_pdr_hold_ms",
          ],
        },
        {
          title: "Reverb / Limiter / Salida",
          keys: [
            "reverb_size",
            "reverb_wet",
            "limiter_ceiling",
            "ceiling_db",
            "limiter_release_ms",
            "output_format",
            "output_bit_depth",
          ],
        },
        {
          title: "Multibanda — Compresión",
          keys: [
            "mb_bypass",
            "mb_low_crossover",
            "mb_high_crossover",
            "mb_low_threshold_db",
            "mb_low_ratio",
            "mb_low_attack_ms",
            "mb_low_release_ms",
            "mb_low_makeup_db",
            "mb_mid_threshold_db",
            "mb_mid_ratio",
            "mb_mid_attack_ms",
            "mb_mid_release_ms",
            "mb_mid_makeup_db",
            "mb_high_threshold_db",
            "mb_high_ratio",
            "mb_high_attack_ms",
            "mb_high_release_ms",
            "mb_high_makeup_db",
            "mb_pdr",
            "mb_pdr_hold_ms",
          ],
        },
        {
          title: "Multibanda — Ancho estéreo",
          keys: [
            "mb_stereo_bypass",
            "mb_stereo_low_width",
            "mb_stereo_mid_width",
            "mb_stereo_high_width",
            "mb_stereo_low_crossover",
            "mb_stereo_high_crossover",
          ],
        },
        {
          title: "Dynamic EQ / De-esser",
          keys: [
            "dyneq_bypass",
            "dyneq_freq",
            "dyneq_q",
            "dyneq_threshold_db",
            "dyneq_ratio",
            "dyneq_attack_ms",
            "dyneq_release_ms",
            "dyneq_max_reduction_db",
          ],
        },
        {
          title: "Dynamic EQ / Resonancias",
          keys: [
            "reso_bypass",
            "reso_freq",
            "reso_q",
            "reso_threshold_db",
            "reso_ratio",
            "reso_attack_ms",
            "reso_release_ms",
            "reso_max_reduction_db",
          ],
        },
        { title: "Low-End Mono Maker", keys: ["low_end_mono_freq", "low_end_mono_amount"] },
        {
          title: "EQ Mid/Side",
          keys: [
            "ms_eq_bypass", "ms_mid_freq", "ms_mid_gain", "ms_mid_q", "ms_side_freq", "ms_side_gain", "ms_side_q",
            "ms_comp_bypass",
            "ms_comp_mid_threshold_db", "ms_comp_mid_ratio", "ms_comp_mid_attack_ms",
            "ms_comp_mid_release_ms", "ms_comp_mid_makeup_db",
            "ms_comp_side_threshold_db", "ms_comp_side_ratio", "ms_comp_side_attack_ms",
            "ms_comp_side_release_ms", "ms_comp_side_makeup_db",
            "ms_comp_pdr", "ms_comp_pdr_hold_ms",
          ],
        },
        { title: "Modo EQ", keys: ["eq_mode", "linear_phase_taps"] },
      ];
      const PARAM_LABELS = {
        input_gain_db: "Ganancia entrada (dB)",
        target_peak: "Peak objetivo",
        use_lufs_normalize: "Normalizar LUFS",
        loudness_target: "LUFS objetivo",
        adaptive_loudness_weighting: "LUFS adaptativo al oído",
        loudness_sensitivity_amount: "Sensibilidad auditiva 3-6kHz",
        platform_target: "Plataforma",
        comp_threshold_db: "Threshold (dB)",
        comp_ratio: "Ratio",
        comp_attack_ms: "Attack",
        comp_release_ms: "Release",
        comp_makeup_db: "Makeup",
        comp_pdr: "PDR (banda ancha)",
        comp_pdr_hold_ms: "PDR Hold (banda ancha)",
        comp_stereo_link: "Stereo link L/R",
        oversample_mode: "Oversampling",
        hp_cutoff: "High-pass (Hz)",
        high_shelf_gain_db: "Shelf ganancia (dB)",
        high_shelf_freq_hz: "Shelf freq (Hz)",
        low_shelf_gain_db: "Low shelf ganancia (dB)",
        low_shelf_freq_hz: "Low shelf freq (Hz)",
        eq1_freq: "EQ1 freq",
        eq1_gain: "EQ1 ganancia",
        eq1_q: "EQ1 Q",
        eq2_freq: "EQ2 freq",
        eq2_gain: "EQ2 ganancia",
        eq2_q: "EQ2 Q",
        eq3_freq: "EQ3 freq",
        eq3_gain: "EQ3 ganancia",
        eq3_q: "EQ3 Q",
        eq4_freq: "EQ4 freq",
        eq4_gain: "EQ4 ganancia",
        eq4_q: "EQ4 Q",
        eq5_freq: "EQ5 freq",
        eq5_gain: "EQ5 ganancia",
        eq5_q: "EQ5 Q",
        eq6_freq: "EQ6 freq",
        eq6_gain: "EQ6 ganancia",
        eq6_q: "EQ6 Q",
        transient_attack: "Transient attack",
        transient_sustain: "Transient sustain",
        saturation_drive: "Saturación drive",
        saturation_mode: "Saturación modo",
        saturation_mix: "Saturación mix",
        mid_gain_db: "Mid gain (dB)",
        side_gain_db: "Side gain (dB)",
        stereo_width_amount: "Ancho estéreo",
        use_stereo_enhancer: "Stereo enhancer",
        haas_delay_ms: "Haas delay (ms)",
        enhancer_bass_mono_freq: "Bass mono freq",
        nr_bypass: "Bypass noise reduction",
        nr_strength: "Intensidad NR",
        nr_noise_sample_sec: "Muestra ruido (s)",
        glue_bypass: "Bypass glue",
        glue_threshold_db: "Threshold (dB)",
        glue_ratio: "Ratio",
        glue_attack_ms: "Attack",
        glue_release_ms: "Release",
        glue_makeup_db: "Makeup",
        glue_pdr: "PDR (glue)",
        glue_pdr_hold_ms: "PDR Hold (glue)",
        reverb_size: "Reverb tamaño",
        reverb_wet: "Reverb wet",
        limiter_ceiling: "Limiter ceiling",
        ceiling_db: "Limiter ceiling (dB)",
        limiter_release_ms: "Limiter release (ms)",
        output_format: "Formato salida",
        output_bit_depth: "Bit depth",
        dither_mode: "Modo de dither",
        mb_bypass: "Bypass multibanda",
        mb_low_crossover: "Cruce low (Hz)",
        mb_high_crossover: "Cruce high (Hz)",
        mb_low_threshold_db: "Low threshold (dB)",
        mb_low_ratio: "Low ratio",
        mb_low_attack_ms: "Low attack",
        mb_low_release_ms: "Low release",
        mb_low_makeup_db: "Low makeup",
        mb_mid_threshold_db: "Mid threshold (dB)",
        mb_mid_ratio: "Mid ratio",
        mb_mid_attack_ms: "Mid attack",
        mb_mid_release_ms: "Mid release",
        mb_mid_makeup_db: "Mid makeup",
        mb_high_threshold_db: "High threshold (dB)",
        mb_high_ratio: "High ratio",
        mb_high_attack_ms: "High attack",
        mb_high_release_ms: "High release",
        mb_high_makeup_db: "High makeup",
        mb_pdr: "PDR (multibanda)",
        mb_pdr_hold_ms: "PDR Hold (multibanda)",
        mb_stereo_bypass: "Bypass ancho MB",
        mb_stereo_low_width: "Ancho low",
        mb_stereo_mid_width: "Ancho mid",
        mb_stereo_high_width: "Ancho high",
        dyneq_bypass: "Bypass Dynamic EQ",
        dyneq_freq: "Freq (Hz)",
        dyneq_q: "Q",
        dyneq_threshold_db: "Threshold (dB)",
        dyneq_ratio: "Ratio",
        dyneq_attack_ms: "Attack (ms)",
        dyneq_release_ms: "Release (ms)",
        dyneq_max_reduction_db: "Reducción máx. (dB)",
        reso_bypass: "Bypass Resonancias",
        reso_freq: "Freq (Hz)",
        reso_q: "Q",
        reso_threshold_db: "Threshold (dB)",
        reso_ratio: "Ratio",
        reso_attack_ms: "Attack (ms)",
        reso_release_ms: "Release (ms)",
        reso_max_reduction_db: "Reducción máx. (dB)",
        low_end_mono_freq: "Corte mono (Hz)",
        low_end_mono_amount: "Cantidad mono",
        ms_eq_bypass: "Bypass EQ M/S",
        ms_mid_freq: "Mid freq (Hz)",
        ms_mid_gain: "Mid ganancia",
        ms_mid_q: "Mid Q",
        ms_side_freq: "Side freq (Hz)",
        ms_side_gain: "Side ganancia",
        ms_side_q: "Side Q",
        ms_comp_bypass: "Bypass Comp M/S",
        ms_comp_mid_threshold_db: "Mid threshold (dB)",
        ms_comp_mid_ratio: "Mid ratio",
        ms_comp_mid_attack_ms: "Mid attack",
        ms_comp_mid_release_ms: "Mid release",
        ms_comp_mid_makeup_db: "Mid makeup",
        ms_comp_side_threshold_db: "Side threshold (dB)",
        ms_comp_side_ratio: "Side ratio",
        ms_comp_side_attack_ms: "Side attack",
        ms_comp_side_release_ms: "Side release",
        ms_comp_side_makeup_db: "Side makeup",
        ms_comp_pdr: "PDR (M/S)",
        ms_comp_pdr_hold_ms: "PDR Hold (M/S)",
        eq_mode: "Modo EQ",
        linear_phase_taps: "FIR Taps",
        mb_stereo_low_crossover: "Cruce low (Hz)",
        mb_stereo_high_crossover: "Cruce high (Hz)",
      };
      const DITHER_MODE_LABELS: Record<string, string> = { tpdf: "TPDF plano", high_shelf: "High-shelf", f_weighted: "F-weighted" };
      function formatParamValue(v: unknown, key: string): string {
        if (key === "dither_mode") {
          return typeof v === 'string' ? (DITHER_MODE_LABELS[v] || v) : String(v);
        }
        if (Array.isArray(v)) {
          if (key === "band_gains_array") {
            const activas = v.filter((b) => b && b.gain_db && Math.abs(b.gain_db) > 0).length;
            return `${v.length} bandas (${activas} con ganancia)`;
          }
          return `${v.length} elementos`;
        }
        const n = parseFloat(String(v));
        if (key && key.includes("ratio") && !Number.isNaN(n)) return `Ratio ${n.toFixed(1)}:1`;
        if (key && key.includes("threshold_db") && !Number.isNaN(n)) return `Threshold ${lgmdm().formatters?.formatDbValue(n) ?? n.toFixed(1) + ' dB'}`;
        if (key && key.includes("attack_ms") && !Number.isNaN(n)) return `Attack ${n.toFixed(1)} ms`;
        if (key && key.includes("release_ms") && !Number.isNaN(n)) return `Release ${Math.round(n)} ms`;
        if (key && key.includes("makeup_db") && !Number.isNaN(n))
          return `Makeup ${n >= 0 ? "+" : ""}${n.toFixed(1)} dB`;
        if (v === true) return "Sí";
        if (v === false) return "No";
        if (v === "" || v == null) return "—";
        return String(v);
      }

      function renderParamsPreview(
        paramsObj: Record<string, string | boolean | number>,
        {
          onConfirm,
          onCancel,
          confirmLabel = "✅ Confirmar y masterizar",
          readOnly = false,
          title = "🔎 Parámetros corregidos — revisá antes de masterizar",
        }: { onConfirm?: () => void; onCancel?: () => void; confirmLabel?: string; readOnly?: boolean; title?: string } = {},
      ) {
        // BUGFIX: getContent() devuelve #analysisDynamicContent (dentro del tab
        // Analysis). Si el usuario está en el tab Console al clickear MASTER, el
        // modal aparece en un tab oculto y no se ve. Renderizamos en el workspace
        // activo (console/analysis/presets) o caemos a body si no hay ninguno.
        const activeWs = document.querySelector('.lg-workspace-workspace.active')
          || document.querySelector('.lg-workspace-workspace:not([hidden])');
        const container = activeWs || document.body;
        const oldPanel = container.querySelector(".params-preview");
        if (oldPanel) oldPanel.remove();

        const panel = document.createElement("div");
        panel.className = "params-preview";
        let html = `<h3>${escapeHtml(title)}</h3>`;
        PARAM_PREVIEW_GROUPS.forEach((group) => {
          const items = group.keys.filter((k) => paramsObj[k] !== undefined);
          if (!items.length) return;
          html += `<div class="pp-group"><div class="pp-group-title">${escapeHtml(group.title)}</div><div class="pp-grid">`;
          items.forEach((k) => {
            html += `<div class="pp-item"><span>${escapeHtml((PARAM_LABELS as Record<string, string>)[k] || k)}</span><span>${escapeHtml(formatParamValue(paramsObj[k], k))}</span></div>`;
          });
          html += `</div></div>`;
        });
        if (!readOnly) {
          html += `<div class="pp-actions">
      <button class="btn btn-secondary" id="ppCancelBtn">✕ Cancelar</button>
      <button class="btn btn-primary" id="ppConfirmBtn">${escapeHtml(confirmLabel)}</button>
    </div>`;
        }
        panel.innerHTML = html;
        container.prepend(panel);
        if (!readOnly) {
          panel.querySelector("#ppConfirmBtn")?.addEventListener("click", () => {
            panel.remove();
            onConfirm && onConfirm();
          });
          panel.querySelector("#ppCancelBtn")?.addEventListener("click", () => {
            panel.remove();
            onCancel && onCancel();
          });
        }
        return panel;
      }

// Tipado del registro `LGMDM.params` (área FIX K6). Antes `{} as any` +
// `(LG as any).params`. Ahora slice local `ParamsSlice` con los 3 handlers
// tipados vía `typeof`. El cast pasa por `unknown` porque la declaración
// global de `Window.LGMDM` (core/state.ts) es deliberadamente mínima.
(function () {
  const LG = lgmdm();
  LG.params = Object.assign(LG.params || {}, {
    collect: collectMasterParamsObj,
    build: buildParams,
    apply: applyPresetToUI,
    renderPreview: renderParamsPreview,
  });
})();

})();
