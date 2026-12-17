// save.ts — preset persistence

const PRESETS_KEY = 'lgmdm-presets';
const DEFAULT_PRESET_NAME = 'current';

export interface Preset {
  name: string;
  createdAt: number;
  params: Record<string, number | boolean | string>;
}

// Slider-ID → param-key map (la fuente canónica de la UI es
// lg().sliderIdToParam / PARAM_TO_ELEMENT; este mapa es el del persistidor).
// BUGFIX: apuntaba a ids inexistentes (s-attack/s-release/s-make — los reales
// son s-cattack/s-crelease/s-cmakeup) → esos 3 parámetros NUNCA se guardaban
// (collectParams los salteaba en silencio). Y 's-ceiling' guarda un valor
// LINEAL (0.5..1.0) bajo una clave *_db → al recargar el preset
// applyPresetToUI lo interpretaba como dB (10^(0.99/20)=1.12 → clamped).
// Ahora: clave 'limiter_ceiling' (lineal) + faltaban las bandas eq2/4/5.
const SLIDER_ID_TO_PARAM: Record<string, string> = {
  's-ingain': 'input_gain_db',
  's-thresh': 'comp_threshold_db',
  's-ratio': 'comp_ratio',
  's-cattack': 'comp_attack_ms',
  's-crelease': 'comp_release_ms',
  's-cmakeup': 'comp_makeup_db',
  's-width': 'stereo_width',
  's-ceiling': 'limiter_ceiling',
  's-satdrive': 'saturation_drive',
  's-clip-drive': 'clip_drive',
  's-hp': 'hp_freq',
  's-lowshelf': 'lowshelf_gain_db',
  's-lowshelf-freq': 'lowshelf_freq',
  's-eq1gain': 'eq1_gain_db',
  's-eq1freq': 'eq1_freq',
  's-eq1q': 'eq1_q',
  's-eq2gain': 'eq2_gain_db',
  's-eq2freq': 'eq2_freq',
  's-eq2q': 'eq2_q',
  's-eq3gain': 'eq3_gain_db',
  's-eq3freq': 'eq3_freq',
  's-eq3q': 'eq3_q',
  's-eq4gain': 'eq4_gain_db',
  's-eq4freq': 'eq4_freq',
  's-eq4q': 'eq4_q',
  's-eq5gain': 'eq5_gain_db',
  's-eq5freq': 'eq5_freq',
  's-eq5q': 'eq5_q',
  's-eq6gain': 'eq6_gain_db',
  's-eq6freq': 'eq6_freq',
  's-eq6q': 'eq6_q',
  's-air': 'air_gain_db',
  's-haas': 'haas_delay_ms',
  's-normalize-lufs': 'normalize_lufs_target',
};

function readPresets(): Record<string, Preset> {
  try {
    const raw = localStorage.getItem(PRESETS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, Preset>;
    if (!parsed || typeof parsed !== 'object') return {};
    return parsed;
  } catch (e) {
    console.warn('[presets] No se pudieron leer los presets guardados:', e);
    return {};
  }
}

function writePresets(presets: Record<string, Preset>): void {
  try {
    localStorage.setItem(PRESETS_KEY, JSON.stringify(presets));
  } catch (err) {
    console.error('[presets] could not save:', err);
  }
}

function collectParams(): Preset['params'] {
  const params: Preset['params'] = {};
  for (const [sliderId, paramKey] of Object.entries(SLIDER_ID_TO_PARAM)) {
    const el = document.getElementById(sliderId) as HTMLInputElement | null;
    if (!el) continue;
    if (el.type === 'checkbox') {
      params[paramKey] = el.checked;
    } else if (el.type === 'range' || el.type === 'number') {
      const n = parseFloat(el.value);
      if (Number.isFinite(n)) params[paramKey] = n;
    } else if (el.value) {
      params[paramKey] = el.value;
    }
  }
  return params;
}

export function saveCurrentPreset(name: string = DEFAULT_PRESET_NAME): Preset | null {
  const params = collectParams();
  if (Object.keys(params).length === 0) {
    console.warn('[presets] no sliders found — nothing to save');
    return null;
  }
  const preset: Preset = { name, createdAt: Date.now(), params };
  const presets = readPresets();
  presets[name] = preset;
  writePresets(presets);
  return preset;
}

// Bind to the global scope so keyboard shortcuts can call `window.saveCurrentPreset()`.
type SavePresetWindow = Window & typeof globalThis & { saveCurrentPreset?: (name?: string) => void };
(window as SavePresetWindow).saveCurrentPreset = (name?: string) => saveCurrentPreset(name);
