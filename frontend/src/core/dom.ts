// DOM utilities — element lookup.
import { lgmdm } from './lgmdm';
// (Los helpers de CSS vars/touch/ResizeObserver que vivían acá no tenían
// ningún consumidor en el repo — eliminados en la limpieza §15 de la
// auditoría de código 2026-12-11.)

// ── Element lookup helpers (ported from aporte/js/00-api.js) ────
const domCache = new Map<string, HTMLElement>();

/** Cached element lookup. Returns null if missing. Results are cached by id
 *  so repeat lookups are O(1). Use `invalidateCachedEl` if the element may
 *  have been replaced. */
export function cachedEl<T extends HTMLElement = HTMLElement>(id: string): T | null {
  const cached = domCache.get(id);
  if (cached && document.body.contains(cached)) return cached as T;
  const el = document.getElementById(id) as T | null;
  if (el) domCache.set(id, el);
  else domCache.delete(id);
  return el;
}

/** Invalidate one or more cached elements (e.g. after swapping a container). */
export function invalidateCachedEl(...ids: string[]): void {
  ids.forEach((id) => domCache.delete(id));
}

const _byIdMissingLogged = new Set<string>();

/** Lookup by id with a one-time debug log if missing. */
export function byId<T extends HTMLElement = HTMLElement>(id: string): T | null {
  const node = document.getElementById(id) as T | null;
  if (!node && !_byIdMissingLogged.has(id)) {
    _byIdMissingLogged.add(id);
    console.debug(`[dom] #${id} not found`);
  }
  return node;
}

/** Lookup by id, throwing if missing. Use for elements that are required by a
 *  module's contract — fail loudly so missing DOM is caught early. */
export function requireById<T extends HTMLElement = HTMLElement>(id: string, owner = ''): T {
  const node = document.getElementById(id) as T | null;
  if (!node) {
    const err = new Error(`[DOM CONTRACT] ${owner || 'unknown'}: #${id} is required but missing`);
    console.error(err);
    throw err;
  }
  return node;
}

// Bridge a window.LGMDM.dom — accesor único en core/lgmdm.ts.
const g = lgmdm();
g.dom = g.dom || {};
g.dom.cachedEl = cachedEl;
g.dom.invalidateCachedEl = invalidateCachedEl;
g.dom.byId = byId;
g.dom.requireById = requireById;
