// session.ts — JWT session management

import { apiFetch, USER_KEY } from '../../core/api';
import type { User } from '../../types/auth';

// FIX M9: AuthUser ahora es alias de `User` de types/auth.ts (alineado con
// el backend). Antes tenía `role: 'admin' | 'user' | 'pending'` — pero
// 'pending' es un `status`, no un `role` (backend/auth.py: el rol siempre
// es 'admin'|'user', status es 'pending'|'approved'|'rejected').
export type AuthUser = User;

const LEGACY_TOKEN_KEY = 'master_auth_token';

/** Sesión en cliente: solo el perfil (no sensible). El JWT NO se guarda:
 *  vive en la cookie HttpOnly del backend (CRIT-X2). */
export interface Session {
  user: AuthUser;
}

let cached: Session | null = null;

function readUser(): AuthUser | null {
  try {
    const raw = sessionStorage.getItem(USER_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AuthUser;
    if (!parsed || typeof parsed !== 'object' || !parsed.id || !parsed.email) return null;
    return parsed;
  } catch {
    try { sessionStorage.removeItem(USER_KEY); } catch { /* ignore */ }
    return null;
  }
}

export function saveSession(user: AuthUser): void {
  try {
    sessionStorage.setItem(USER_KEY, JSON.stringify(user));
    // Purga defensiva: builds anteriores guardaban el JWT acá (CRIT-X2).
    try { sessionStorage.removeItem(LEGACY_TOKEN_KEY); } catch { /* ignore */ }
    cached = { user };
  } catch (err) {
    console.error('[session] saveSession failed:', err);
  }
}

export function clearSession(): void {
  try {
    sessionStorage.removeItem(USER_KEY);
    sessionStorage.removeItem(LEGACY_TOKEN_KEY);
  } catch { /* ignore */ }
  cached = null;
}

/**
 * CRIT-X2 cerrado: sin JWT en JS ya no hay nada que purgar del DOM — el
 * viejo watchdog `clearSessionOnXss` (escaneo de innerHTML c/5s) quedó sin
 * objeto y se eliminó. El token solo existe en la cookie HttpOnly.
 */


export function getSession(): Session | null {
  if (cached) return cached;
  const user = readUser();
  if (!user) return null;
  cached = { user };
  return cached;
}

/**
 * Validate the current session against `/auth/me`.
 * Returns `true` only if the server confirms the cookie session is valid.
 * On 401/403 it clears the session. On network failure it returns `false`
 * WITHOUT clearing (the user may retry when the server comes back).
 */
export type SessionValidation = 'ok' | 'unauthorized' | 'unreachable';

export async function validateSessionDetailed(): Promise<SessionValidation> {
  // La cookie HttpOnly es la fuente de verdad: se valida contra /auth/me
  // aunque no haya perfil cacheado (otra pestaña, storage limpio).
  try {
    const me = await apiFetch<AuthUser>('/auth/me');
    // Refresh user info in case role changed server-side.
    saveSession(me);
    return 'ok';
  } catch (err) {
    const status = (err as { status?: number }).status;
    if (status === 401 || status === 403) {
      clearSession();
      return 'unauthorized';
    }
    // 5xx, 0 (network), abort: keep session; user can retry.
    return 'unreachable';
  }
}

export async function validateSession(): Promise<boolean> {
  return (await validateSessionDetailed()) === 'ok';
}

/**
 * Login with email + password. On success, persists session and returns the user.
 * Throws `ApiError` with `.status` and `.detail` on failure.
 */
export async function login(email: string, password: string): Promise<AuthUser> {
  // El backend setea la cookie HttpOnly en esta misma respuesta
  // (routers/auth.py) y además devuelve access_token en el body por
  // compatibilidad con clientes no-browser: acá se ignora a propósito.
  const data = await apiFetch<{ access_token?: string; user: AuthUser }>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
  });
  if (!data?.user) {
    throw new Error('Respuesta de login inesperada del servidor.');
  }
  saveSession(data.user);
  return data.user;
}

/**
 * Register a new account. The account is created in `pending` state and
 * requires admin approval before login. Returns void on success.
 */
export async function register(name: string, email: string, password: string): Promise<void> {
  if (password.length < 8) {
    throw new Error('La contraseña debe tener al menos 8 caracteres.');
  }
  await apiFetch<{ message?: string }>('/auth/register', {
    method: 'POST',
    body: JSON.stringify({ email, password, name }),
  });
}

export async function logout(): Promise<void> {
  // Best-effort server logout (cookies + server-side session) — ignore errors.
  try {
    await apiFetch('/auth/logout', { method: 'POST' });
  } catch { /* ignore — local clear still happens */ }
  clearSession();
  // Avisar a polls/loops (dashboard, telemetría) para que paren ya, sin
  // esperar al próximo 401 cíclico.
  window.dispatchEvent(new CustomEvent('lgmdm:logged-out'));
}
