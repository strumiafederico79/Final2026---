// features/library/album-panel.ts — Modo Álbum/EP: consistencia de loudness
// entre pistas de la librería (recomendación LANDR-gap #3).
//
// Backend: POST /album/consistency {library_ids, apply, ...} → plan de trims
// (ancla median, clamp ±12 dB, needs_limiter) + renders nivelados con
// apply=true (backend/album_consistency.py).
//
// UI: barra de acciones sobre #libraryList con botón "⚖ Consistencia de
// álbum" que analiza TODAS las pistas listadas; el reporte muestra ancla,
// spread antes/después y el trim por pista. "Aplicar y renderizar" escribe
// las versiones niveladas y lista los archivos generados.

import { lgmdm } from '../../core/lgmdm';
import { escapeHtml } from '../../core/ui';

type LgApiRequired = NonNullable<ReturnType<typeof lgmdm>['api']> & {
  client: NonNullable<NonNullable<ReturnType<typeof lgmdm>['api']>['client']>;
  apiBase: NonNullable<NonNullable<ReturnType<typeof lgmdm>['api']>['apiBase']>;
};

interface AlbumTrackPlan {
  name: string;
  lufs: number;
  true_peak_dbfs: number;
  trim_db: number;
  clamped?: boolean;
  projected_post_trim_lufs?: number;
  needs_limiter: boolean;
}

interface AlbumPlan {
  anchor_name: string;
  anchor_lufs: number;
  anchor_policy: string;
  lufs_spread_before_db: number;
  lufs_spread_after_db: number;
  tracks: AlbumTrackPlan[];
}

interface AlbumRenderTrack {
  name: string;
  render_id?: string;
  output_path: string;
  download_url?: string;
  lufs_after: number;
  true_peak_after_dbfs: number;
  limited: boolean;
}

interface AlbumResponse {
  applied: boolean;
  plan: AlbumPlan;
  render?: {
    tracks: AlbumRenderTrack[];
    lufs_spread_after_db: number;
  };
}

function lgApi(): LgApiRequired {
  const a = lgmdm().api;
  if (!a?.client || !a.apiBase) throw new Error('[album-panel] api bridge no disponible');
  return a as LgApiRequired;
}

const PANEL_ID = 'albumConsistencyPanel';

function fmtDb(v: number | null | undefined, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return '—';
  return `${v > 0 ? '+' : ''}${v.toFixed(digits)}`;
}

function renderAlbumReport(el: HTMLElement, data: AlbumResponse, ids: string[]): void {
  const plan = data.plan;
  const rows = plan.tracks.map((t) => {
    const trimCls = Math.abs(t.trim_db) >= 0.1 ? (t.trim_db > 0 ? 'pos' : 'neg') : '';
    return `<div class="library-row" style="flex-direction:column;gap:0;padding:.25rem .4rem;">
      <div style="display:flex;justify-content:space-between;width:100%;align-items:baseline;gap:.5rem;">
        <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(t.name)}">${escapeHtml(t.name)}</span>
        <span style="font-family:monospace;font-size:.78rem;white-space:nowrap;">
          <span style="opacity:.65;">${t.lufs.toFixed(1)} LUFS</span>
          <span class="${trimCls}" style="padding:0 .35rem;">${fmtDb(t.trim_db)} dB</span>
          ${t.needs_limiter ? '<span title="True peak post-trim sobre el techo → se re-limita">⚠ TP</span>' : ''}
        </span>
      </div>
    </div>`;
  }).join('');

  const renderedSection = data.applied && data.render
    ? `<div style="margin-top:.5rem;font-size:.8rem;">
        <div style="opacity:.75;margin-bottom:.25rem;">Archivos nivelados generados:</div>
        ${data.render.tracks.map((r) => `
          <div class="library-row" style="padding:.2rem .4rem;font-family:monospace;font-size:.75rem;align-items:center;">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(r.name)}">${escapeHtml(r.name)}</span>
            <span style="opacity:.75;margin-left:auto;white-space:nowrap;">${r.lufs_after.toFixed(1)} LUFS${r.limited ? ' · limitado' : ''}</span>
            ${r.download_url ? `<button class="btn" type="button" data-dl-url="${escapeHtml(r.download_url)}" data-dl-name="${escapeHtml(r.name)}.wav" style="font-size:.7rem;padding:.1rem .5rem;margin-left:.4rem;">⬇</button>` : ''}
          </div>`).join('')}
        <div style="opacity:.6;margin-top:.25rem;">Spread final: ${data.render.lufs_spread_after_db.toFixed(1)} LU</div>
      </div>`
    : '';

  el.innerHTML = `
    <div style="border:1px solid var(--ui-accent-2, #2bd4a0);border-radius:.5rem;padding:.6rem .7rem;margin:.4rem 0 .6rem;background:var(--ui-surface-2, rgba(255,255,255,.03));">
      <div style="display:flex;justify-content:space-between;align-items:baseline;gap:.5rem;flex-wrap:wrap;">
        <strong style="font-size:.85rem;">⚖ Consistencia de álbum (${plan.tracks.length} pistas)</strong>
        <span style="font-size:.78rem;opacity:.8;">
          Ancla: <strong>${escapeHtml(plan.anchor_name)}</strong> (${plan.anchor_lufs.toFixed(1)} LUFS, ${escapeHtml(plan.anchor_policy)})
        </span>
      </div>
      <div style="font-size:.78rem;opacity:.75;margin:.3rem 0 .4rem;">
        Spread de loudness: <strong>${plan.lufs_spread_before_db.toFixed(1)} LU</strong>
        <span style="opacity:.6;">(antes)</span> →
        <strong style="color:var(--ui-accent-2, #2bd4a0);">${plan.lufs_spread_after_db.toFixed(1)} LU</strong>
        <span style="opacity:.6;">(plan${data.applied ? ', aplicado' : ''})</span>
      </div>
      ${rows}
      ${renderedSection}
      <div style="display:flex;gap:.5rem;margin-top:.5rem;flex-wrap:wrap;">
        <button class="btn" type="button" id="albumCloseBtn" style="font-size:.75rem;">✕ Cerrar</button>
        ${data.applied ? '' : `<button class="btn btn-primary" type="button" id="albumApplyBtn" style="font-size:.75rem;">⚡ Aplicar y renderizar (${plan.tracks.length})</button>`}
      </div>
    </div>`;

  el.querySelector('#albumCloseBtn')?.addEventListener('click', () => { el.remove(); });
  // FIX (ítem pendiente #2): botones de descarga por render (download_url del
  // backend = /album/download/{render_id}, autenticado por api.downloadAuthenticated).
  el.querySelectorAll<HTMLButtonElement>('[data-dl-url]').forEach((b) => {
    b.addEventListener('click', () => {
      const url = b.dataset.dlUrl || '';
      const name = b.dataset.dlName || 'album-track.wav';
      const api2 = lgmdm().api;
      if (!api2?.apiBase || typeof api2.downloadAuthenticated !== 'function') {
        console.debug('[album-panel] api bridge no disponible para descarga');
        return;
      }
      try {
        void api2.downloadAuthenticated(`${api2.apiBase()}${url}`, { filename: name });
      } catch (e) {
        console.debug('[album-panel] descarga falló:', e);
      }
    });
  });
  if (!data.applied) {
    el.querySelector('#albumApplyBtn')?.addEventListener('click', () => {
      void runAlbumConsistency(ids, true);
    });
  }
}

async function runAlbumConsistency(ids: string[], apply: boolean): Promise<void> {
  const listEl = document.getElementById('libraryList');
  if (!listEl || ids.length < 2) return;
  const api = lgApi();
  // Panel (o mensaje de carga) SIEMPRE al tope de la lista.
  let panel = document.getElementById(PANEL_ID) as HTMLElement | null;
  if (!panel) {
    panel = document.createElement('div');
    panel.id = PANEL_ID;
    listEl.parentElement?.insertBefore(panel, listEl);
  }
  panel.innerHTML = `<div style="border:1px solid var(--ui-accent-2, #2bd4a0);border-radius:.5rem;padding:.6rem .7rem;margin:.4rem 0 .6rem;font-size:.82rem;opacity:.85;">
    ${apply ? 'Renderizando álbum nivelado…' : 'Analizando consistencia del álbum…'}
  </div>`;
  try {
    const res = await api.client.post(`${api.apiBase()}/album/consistency`, {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ library_ids: ids, apply }),
    });
    if (!res.ok) {
      const errText = await res.text().catch(() => '');
      throw new Error(`HTTP ${res.status} ${errText.slice(0, 140)}`);
    }
    const data = (await res.json()) as AlbumResponse;
    renderAlbumReport(panel, data, ids);
  } catch (e) {
    panel.innerHTML = `<div style="border:1px solid var(--ui-danger, #ff5555);border-radius:.5rem;padding:.6rem .7rem;margin:.4rem 0 .6rem;font-size:.82rem;">
      ⚠ No se pudo ${apply ? 'renderizar' : 'analizar'} el álbum: ${escapeHtml(e instanceof Error ? e.message : String(e))}
      <button class="btn" type="button" id="albumCloseBtn" style="font-size:.75rem;margin-left:.5rem;">✕</button>
    </div>`;
    panel.querySelector('#albumCloseBtn')?.addEventListener('click', () => { panel?.remove(); });
  }
}

/**
 * Monta la barra de acciones del modo álbum sobre la lista de librería.
 * Llamado desde renderLibraryList (file-handling.ts) con los archivos listados.
 */
export function mountAlbumBar(files: Array<{ id: string; original_filename: string }>): void {
  const listEl = document.getElementById('libraryList');
  if (!listEl) return;
  const prev = document.getElementById('albumActionBar');
  prev?.remove();
  if (files.length < 2) return; // el análisis necesita ≥2 pistas
  const bar = document.createElement('div');
  bar.id = 'albumActionBar';
  bar.style.cssText = 'display:flex;justify-content:flex-end;margin:.15rem 0 .35rem;';
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'btn';
  btn.style.cssText = 'font-size:.75rem;opacity:.9;';
  btn.textContent = `⚖ Consistencia de álbum (${files.length})`;
  btn.title = 'Analiza el loudness de todas las pistas y arma un plan de trims hacia la ancla (mediana). Recomendación LANDR-gap #3.';
  btn.addEventListener('click', () => {
    void runAlbumConsistency(files.map((f) => f.id), false);
  });
  bar.appendChild(btn);
  listEl.parentElement?.insertBefore(bar, listEl);
}

// Bridge global opcional (mismo patrón que el resto de features).
const g = lgmdm();
g.reference = g.reference ?? {};
(g.reference as Record<string, unknown>).albumConsistency = runAlbumConsistency;
