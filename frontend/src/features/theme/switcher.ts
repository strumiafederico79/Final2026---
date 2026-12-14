import { lgmdm } from '../../core/lgmdm';
// Theme switcher — cycles through the available themes and persists the choice.
// Exposes `window.toggleTheme()` so the keyboard-shortcuts module can bind
// `Ctrl+T` to the same controller.
//
// Orden del ciclo: dark → neon-tokyo → acid-terminal → synth-sunset → light.
// Los 3 presets cyberpunk viven en css/base/themes-professional.css
// (selectores :root[data-theme="…"] + .theme-…).
//
// Aligned with aporte/js/00-theme-manager.js storage key `lgmdm-theme`
// (instead of the older `theme` key) so cross-app navigation keeps the theme.

const STORAGE_KEY = 'lgmdm-theme';
const LEGACY_STORAGE_KEY = 'theme';

type Theme = 'light' | 'dark' | 'neon-tokyo' | 'acid-terminal' | 'synth-sunset';

// Ciclo del botón TEMA (y de Ctrl+T). El orden importa: es el orden de
// recorrido al hacer clic repetidamente.
const THEME_CYCLE: readonly Theme[] = [
  'dark',
  'neon-tokyo',
  'acid-terminal',
  'synth-sunset',
  'light',
];

// Nombre visible de cada tema (aria-label + tooltip del botón).
const THEME_LABELS: Record<Theme, string> = {
  dark: 'oscuro',
  'neon-tokyo': 'Neon Tokyo',
  'acid-terminal': 'Acid Terminal',
  'synth-sunset': 'Synth Sunset',
  light: 'claro',
};

function isTheme(value: unknown): value is Theme {
  return typeof value === 'string' && (THEME_CYCLE as readonly string[]).includes(value);
}

function readTheme(): Theme {
  try {
    const stored = localStorage.getItem(STORAGE_KEY) || localStorage.getItem(LEGACY_STORAGE_KEY);
    if (isTheme(stored)) return stored;
  } catch (e) {
    console.warn('[theme] No se pudo leer el tema guardado:', e);
  }
  // Default to dark for a mastering console UI.
  return 'dark';
}

function writeTheme(theme: Theme): void {
  try {
    localStorage.setItem(STORAGE_KEY, theme);
    // Drop the legacy key so there is a single source of truth.
    localStorage.removeItem(LEGACY_STORAGE_KEY);
  } catch (e) {
    console.warn('[theme] No se pudo persistir el tema:', e);
  }
}

function applyTheme(theme: Theme): void {
  const html = document.documentElement;
  html.setAttribute('data-theme', theme);
  // Estado visible del selector: tema vigente en aria-label + tooltip.
  // (Antes era aria-pressed; con 5 temas el clic ya no es un toggle de 2
  // estados sino un ciclo, así que aria-pressed queda mal — se remueve.)
  const btn = document.getElementById('theme-switcher-btn');
  if (btn) {
    const label = THEME_LABELS[theme];
    btn.setAttribute('aria-label', `Tema ${label} — clic para cambiar`);
    btn.title = `Tema ${label} — clic para cambiar`;
    btn.removeAttribute('aria-pressed');
  }
  // Notify other modules (theme manager, chassis skin, etc.).
  window.dispatchEvent(new CustomEvent('themechange', { detail: { theme } }));
}

let currentTheme: Theme = readTheme();

export function setTheme(theme: Theme): void {
  if (theme === currentTheme) return;
  currentTheme = theme;
  applyTheme(theme);
  writeTheme(theme);
}

/** Avanza al siguiente tema del ciclo (botón TEMA / Ctrl+T). */
export function toggleTheme(): Theme {
  const idx = THEME_CYCLE.indexOf(currentTheme);
  const next: Theme = THEME_CYCLE[(idx + 1) % THEME_CYCLE.length];
  setTheme(next);
  return next;
}

// Bind to the global scope so keyboard shortcuts can call `window.toggleTheme()`.
// (The visual suite and keyboard shortcuts both expect this to exist.)
type ToggleThemeWindow = Window & typeof globalThis & { toggleTheme?: () => void };
(window as ToggleThemeWindow).toggleTheme = toggleTheme;

export function initThemeSwitcher(): void {
  // Apply the persisted theme on boot.
  applyTheme(currentTheme);

  const themeToggle = document.getElementById('theme-switcher-btn') as HTMLButtonElement | null;
  if (!themeToggle) return;

  themeToggle.addEventListener('click', toggleTheme);

  // Re-apply the theme if it was changed in another tab/window.
  window.addEventListener('storage', (e: StorageEvent) => {
    if (e.key === STORAGE_KEY && isTheme(e.newValue)) {
      currentTheme = e.newValue;
      applyTheme(currentTheme);
    }
  });
}

// FIX C4: auto-boot so the persisted theme is restored and the 🎨 button works.
// Idempotent via a global flag on window.LGMDM (survives HMR).
// lgmdm() desde el accesor único core/lgmdm (antes: definición local).
const _g = lgmdm();
if (!_g.themeSwitcherBound) {
  _g.themeSwitcherBound = true;
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => initThemeSwitcher(), { once: true });
  } else {
    initThemeSwitcher();
  }
}
