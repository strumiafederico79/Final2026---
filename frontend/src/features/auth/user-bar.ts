// features/auth/user-bar.ts — barra de usuario del header: revelar + logout.
//
// BUGFIX (logout muerto): el markup existía en index.html (#auth-user-bar con
// #admin-panel-btn y #logout-btn) pero tenía CERO referencias en src/ — la
// barra arrancaba en `hidden` y nadie la revelaba nunca, y el botón ⎋ no tenía
// listener: no había forma de cerrar sesión desde la UI (usuario atrapado,
// login.html inalcanzable con cookie viva). Este módulo es el dueño único.

import { getSession, logout } from './session';

export function initUserBar(): void {
  const bar = document.getElementById('auth-user-bar');
  if (!bar) return;
  const session = getSession();
  if (!session) return;

  const name = bar.querySelector('.auth-user-name');
  if (name) name.textContent = session.user.name || session.user.email;

  // #admin-panel-btn queda oculto a propósito: no existe panel de
  // administración en el frontend (decisión honesta: sin UI muerta).
  bar.hidden = false;

  document.getElementById('logout-btn')?.addEventListener('click', () => {
    void logout().finally(() => {
      window.location.replace('login.html');
    });
  });
}
