// Toast notification system — fachada sobre core/ui.showToast.
//
// BUGFIX (duplicado ×3): esta clase, core/ui.showToast y el HTML estático
// (#toast-container de index.html) creaban/usaban el MISMO contenedor con
// contratos distintos: esta clase creaba el container sin role/aria-label y
// cerraba a los 3 s; core/ui lo creaba con role="region" y cerraba a 4 s;
// el HTML estático lo declaraba solo con aria-live. Ganaba "el primero en
// correr" y todo llegaba por región polite (los errores deberían ser alert).
// Una sola implementación real (core/ui.showToast) y esta clase queda como
// alias de compatibilidad para los callers existentes.
import { showToast } from '../../core/ui';

export interface ToastOptions {
  message: string;
  type?: 'error' | 'success' | 'warning' | 'info';
  duration?: number;
}

export class Toast {
  error(message: string, duration = 3000): void {
    this.show({ message, type: 'error', duration });
  }

  success(message: string, duration = 3000): void {
    this.show({ message, type: 'success', duration });
  }

  warning(message: string, duration = 3000): void {
    this.show({ message, type: 'warning', duration });
  }

  info(message: string, duration = 3000): void {
    this.show({ message, type: 'info', duration });
  }

  private show(options: ToastOptions): void {
    showToast(options.message, options.type ?? 'info', options.duration ?? 3000);
  }
}
