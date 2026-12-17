// features/ui/focus-dim.ts — audio-ui: "dim interface when unfocused".
//
// La consola atenúa su saturación cuando la PESTAÑA no es visible (el foco de
// ventana no es observable de forma fiable cross-browser; visibilitychange sí):
// señal de "el motor sigue corriendo pero esta superficie no es tu foco".
// La gradación vive en reset.css (.lg-window-dim) — saturación leve, sin
// grayscale total (la identidad "Consola grabada" vive en el latón y las
// señales de medición).

export function initFocusDim(): void {
  const apply = (): void => {
    document.body.classList.toggle('lg-window-dim', document.visibilityState === 'hidden');
  };
  document.addEventListener('visibilitychange', apply, { passive: true });
}
