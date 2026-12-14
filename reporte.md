# Reporte de desconexiones Frontend ↔ Backend

**Fecha:** 2026-12-09
**Base:** `/root/edit/Final2026---`
**Método:** 2 subagentes en paralelo (auditor HTTP + auditor WebSocket), consolidados sin omisiones.
**Estado:** Prioridad 1 (fixes 1–7) aplicada el 2026-12-11 tras autorización `OK DALE`. Prioridad 2 (ítems 8–11) aplicada el 2026-12-11 a pedido del usuario: 8) WS sin token (`AUTH_DISABLED`) ofrece `lgmdm-ws-ticket`; 9) preview ref-stream alineado al render final (pasadas iterativas reales, `eq_match_blend` 0.55, crest matching, gate `match_dynamics`, resto de toggles reportados como `not_applied_in_preview`); 10) `params_only` rezagado ya no trunca uploads WS; 11) `done`/`error` terminales en el cliente ref-stream (sin reconexión en loop). Ítem 12 (mixer) fuera de alcance — mixer desactivado. Ítem 13: backend-only verificado, sin cambios. Prioridad 3 (ítems de contrato/robustez) aplicada el 2026-12-11 a pedido del usuario: verificados ya resueltos en código (1: los tres runners de `job_runners.py` filtran por firma; 9: `q` declarado en `/phase-rotation` y enviado por el FE; 10: conversión `ceiling_db`→`limiter_ceiling` presente en `/master/sync`; 11: FE ya manda `output_format` como Form en `/ai/auto-master`); corregidos (2: `headroom_db` eliminado de `/master` y `/master/sync` — no existe en `process_audio`; 3: rama `client is None` de `ai_assistant.chat()` ahora devuelve `suggestion_explanation` como las demás; 4: CSRF double-submit — emisión de cookie `lgmdm_csrf` + validación header-vs-cookie presence-gated en `CsrfMiddleware`, FE lee la cookie en `getCsrfToken()`; 5: `wss://localhost:*` y `wss://127.0.0.1:*` en la CSP de `index.html` y `login.html`; 6: borrados módulos huérfanos `backend/dashboard.py` y `backend/info.py` — sin imports en el repo, `app.py` monta los de `routers/`; 7: tipo `fft_spectrum` corregido a objeto `{frequencies_hz, magnitudes_db, n_fft}`; 8: comentario `float32`/`int16` de `streaming_engine.py` corregido, referencia a `API.md` inexistente removida de `index.ts`, nuevos tests WS en `backend/tests/test_ws_ref_stream.py`). Validación: `py_compile` OK en backend tocado; `tsc` sin errores nuevos en los archivos frontend tocados (el resto del proyecto tiene errores preexistentes por falta de `node_modules`); tests runtime no ejecutables en este entorno (sin `librosa`/`pytest`).

> Regla de autorización vigente: ningún cambio relacionado con estos hallazgos se aplica sin la palabra exacta **`OK DALE`**.
> Nota de contexto: el **mixer queda desactivado por el momento** (los hallazgos de mixer se documentan igualmente para cuando se reactive).

---

# Parte 1 — Auditoría WebSocket (FE ↔ BE)

Base: `/root/edit/Final2026---`. Solo lectura; sin modificaciones.

**Mapa de rutas WS (BE)** — todas en `/root/edit/Final2026---/backend/routers/streaming.py` y `routers/dashboard.py`:

| Ruta BE | Línea | Consumidor FE |
|---|---|---|
| `/ws/master-stream` | streaming.py:195 | **Ninguno** |
| `/ws/ref-stream` | streaming.py:568 | `frontend/src/features/mastering/reference-mastering.ts:599` |
| `/ws/mix-stream` | streaming.py:870 | `frontend/src/features/audio/mixer-engine.ts:425` |
| `/ws/dashboard` | routers/dashboard.py:18 | **Ninguno** (polling HTTP) |

---

## 1) Rutas WS desajustadas

1. **`/ws/master-stream` sin consumidor FE.** El BE lo implementa completo (config, caché, LUFS, streaming), pero el FE usa el flujo HTTP `POST /preview/source` + `POST /preview` + `GET /preview/meters/{id}` (`frontend/src/features/audio/preview-controller.ts:266,330,424,460`). Confirmado por el TODO explícito en `/root/edit/Final2026---/frontend/src/entrypoints/index.ts:60-64` ("WS9 TODO: /ws/master-stream es backend-only — sin consumer frontend… decidir si el endpoint se mantiene o se remueve"). También lo lista `backend/routers/info.py:26`.
2. **`/ws/dashboard` sin consumidor FE.** El BE emite stats cada 1 s (`backend/routers/dashboard.py:36`), pero el FE hace polling HTTP cada 5 s a `GET /dashboard` (`frontend/src/features/workspace/meters-dashboard.ts:151-165`). El código muerto fue borrado y documentado: `meters-dashboard.ts:109-111` ("`dashboardWS` era dead code… El backend /ws/dashboard existe pero el FE no lo usa").
3. **Subprotocolo: fallback incompatible.** El contrato canónico coincide: FE ofrece `["lgmdm-ws-ticket", token]` (`frontend/src/core/api.ts:98,140`) y el BE extrae el token de ese header (`backend/app.py:300-336`) y hace eco de `lgmdm-ws-ticket` (streaming.py:201,575,893). **Pero** cuando no hay token local, `wsAuthUrl` devuelve `protocols: []` (`api.ts:122`); el BE igual hace `accept(subprotocol=WS_SUBPROTOCOL)` → según el propio comentario FIX WS-2 (`api.ts:133-139`) el browser rechaza el handshake con **1006**. Es decir, el modo `AUTH_DISABLED=1` / sin sesión rompe todos los WS.
4. **Prefijo de ruta OK** (no hay desajuste): `wsUrl` preserva el `pathname` de `API_BASE` (`api.ts:90-95`, FIX WS-1) y las rutas FE (`/ws/ref-stream`, `/ws/mix-stream`) coinciden 1:1 con el BE.
5. **CSP potencialmente bloqueante:** `connect-src` en `/root/edit/Final2026---/frontend/index.html:17` lista `ws://localhost:8000` pero **no** `wss://localhost:*`; si la página se sirve por HTTPS en local, `wsUrl` generará `wss://localhost:8000` y el navegador bloqueará el WS. Mismo caso para cualquier origen no listado (el allowlist de `api-config.ts:6-13` sí está reflejado en CSP).
6. **Rutas HTTP hermanas sin consumidor FE** (mismo "desconectado"): `POST /mix/submit` (streaming.py:812) y `POST /mix/upload-stem` (routers/mixer.py:51) nunca se llaman desde el FE (grep en `frontend/src` → 0 matches); el FE sólo usa `/mix/stem-library/upload` (mixer-ui.ts:880).

---

## 2) Parámetros/payload ignorados o mal nombrados

### En `/ws/ref-stream` (FE → BE):

1. **`iterative_eq_passes` enviado pero ignorado.** FE lo envía desde el slider `s-ref-eq-passes` (`reference-mastering.ts:630`); el handler BE sólo lee `session_id, ref_session_id, library_id, ref_library_id, chunk_seconds, eq_bands, eq_max_boost_db, eq_max_cut_db, eq_q, eq_match_blend, eq_fit_method, ms_eq_matching, hp_cutoff, band_gains_array|band_gains_db` (streaming.py:581-596). El render final **sí** lo usa (`backend/mastering.py:7067,7210`) → **preview WS = 1 pasada vs final = N pasadas**.
2. **`eq_match_blend` con valores distintos:** el FE hardcodea `0.75` en el WS (`reference-mastering.ts:627`) y el BE default es `0.75` (streaming.py:592), pero el render final usa `0.55` (`mastering.py:7041`) porque `collectReferenceParamsObj()` (reference-mastering.ts:163-214) **no incluye** `eq_match_blend` y por lo tanto no lo manda en `POST /master/reference` → preview más agresivo que el resultado final.
3. **Parámetros "fantasma" en el payload:** `eq_bands`, `eq_q`, `eq_match_blend` se leen de `params.*` (reference-mastering.ts:623,626,627) que **no existen** en `collectReferenceParamsObj()` → siempre caen a los defaults `'28'/'1.3'/'0.75'`. No hay inputs en la UI (`frontend/index.html` no define `s-ref-eqbands/q/blend`), son valores muertos.
4. **`hp_cutoff` nunca enviado:** el BE lo lee con default 30.0 (streaming.py:595); el FE no lo incluye en el payload → siempre 30 Hz.
5. **`library_id` (archivo propio) nunca enviado:** el BE lo soporta para saltarse el upload (streaming.py:583,607-618), el FE sólo manda `ref_library_id` (reference-mastering.ts:619-633). Además `launchRefPreview` exige `state.selectedFile` (línea 574) → **el preview por referencia no existe para tracks que sólo viven en la librería**, aunque el BE lo soporta.
6. **Toda la familia `match_*` / premium no llega al WS:** `match_loudness, match_dynamics, match_stereo_width, match_transient, match_sub_bass, match_desser, match_saturation, dynamics_margin_db, stereo_blend, premium_*, match_crest/crest_amount, match_spectral_dynamics/*, parallel_*, mb_sat_*, use_two_stage_limiter, max_target_lufs, loudness_target_lufs, output_*` se recolectan (`reference-mastering.ts:163-214`) pero **no se envían por WS** y el BE WS no los lee (sólo aplica matching FIR + HP + `band_gains_db` + MB chain derivada, streaming.py:702-776). El preview en vivo **no refleja** ninguno de esos toggles que sí afectan el render final (`mastering.py:7034-7099`).
7. Sí coincide: `band_gains_array` formato `[{freq_hz, gain_db}]` (`reference-mastering.ts:371-373` vs streaming.py:596,743-747) y `eq_fit_method` `heuristic|ddsp` (index.html:278-281 vs streaming.py:713).

### En `/ws/mix-stream` (FE → BE):

8. **`mix_params.chain_params` tiene la forma equivocada y se descarta en silencio.** El FE manda `chain_params: stemParams` (dict `{nombreStem: StemParams…}`) — mixer-engine.ts:417-421 con comentario MAJ-9 que afirma que esto "arregló" que el backend no pudiera aplicar EQ/comps por stem. El BE lo hace `coerce_ws_chain_params(dict(mp.chain_params))` (streaming.py:980) y lo pasa a `apply_mastering_chain(..., **chain_params)` (`mastering.py:4213` declara `**_ignored`) → **claves = nombres de stem → totalmente ignorados**. No llega ningún chain param real al preview ni al render (`mixer.py:474-480`).
9. **`mix_params.target_lufs` ignorado:** el FE lo manda (mixer-engine.ts:414), `MixParams` lo tiene (mixer.py:134), pero ni el handler WS (streaming.py:941-986) ni `mix_and_master` (mixer.py:472-485) lo usan → **slider de LUFS del mixer sin efecto**.
10. **FE ignora `metrics` del evento `chunk`** que el BE emite en cada chunk (streaming.py:1003): el parser sólo conserva `event/sample_rate/channels/message` (mixer-engine.ts:461-479). Los medidores del mix server-preview quedan vacíos.
11. **Dependencia cruzada no declarada:** `/ws/mix-stream` resuelve stems por `stem_library_ids` o por `mix_{session_id}_{name}.*` en sesión (streaming.py:918,124-134). Como el FE nunca llama a `/mix/upload-stem`, **todo stem sin `libraryId` falla** con `"Stem 'X' no encontrado"` (streaming.py:920).

### Muertos en el FE:

12. `let previewWS: WebSocket | null = null` en `/root/edit/Final2026---/frontend/src/core/state.ts:147` — nunca asignado (dead state).

---

## 3) Eventos esperados vs emitidos

**`/ws/ref-stream` — cobertura de eventos: completa.** BE emite `use_cache` (605,618), `use_cache_ref` (658,670), `need_upload` (621), `need_upload_ref` (673), `analyzing` (703), `matching_ready` (752), `chunk` (790), `done` (798), `error` (804) → el FE los maneja todos (reference-mastering.ts:646-688).

Hallazgos concretos sobre esos eventos:

1. **⚠️ `params_only` puede truncar la subida de la referencia (desajuste de protocolo real).** El FE responde a `use_cache`/`use_cache_ref` con `{"event":"params_only"}` (reference-mastering.ts:657,674), pero el BE sólo consume `params_only` **dentro de los loops de upload** (streaming.py:633,685). Escenario: archivo propio en caché (→ `use_cache`) + referencia que necesita upload (`ref_session_id` nuevo con archivo local, p. ej. al cambiar la referencia y mover un slider de banda) → en el loop de la referencia el primer mensaje recibido es el `params_only` colado → `break` con **0 bytes** → error `"No se recibió referencia."` (streaming.py:689-691). En todos los demás caminos el `params_only` queda como mensaje sin leer (inocuo).
2. **El ack `params_only` de `/ws/master-stream` no tiene lector:** el BE lo documenta (streaming.py:244,295-296) pero si hay caché no entra en loop → mensaje huérfano (moot hoy porque no hay consumidor FE).
3. **⚠️ Ciclo de vida de `done`: reconexión indefinita.** El BE cierra el socket al terminar el handler tras enviar `done` (streaming.py:798 → return). El FE **no** limpia `previewActive` en `done` (reference-mastering.ts:684-685; sólo se limpia en `stopRefPreview` línea 538 o en close `4001` línea 706) → `onclose` dispara reconexión (línea 710-723) y **`onopen` resetea `reconnectAttempts = 0` (línea 613)** → el ciclo reconecta → re-procesa el matching → `done` → reconecta… indefinidamente. Contraste: el cliente `mix-stream` sí trackea `gotDone` y cierra él mismo (mixer-engine.ts:458,481,511,547-549), por eso no tiene este problema. **Asimetría entre los dos clientes WS del FE.**
4. **No hay eventos de actualización de parámetros.** El protocolo sólo acepta config en el primer mensaje; ante cualquier cambio de slider el FE se ve obligado a reconectar (debounce 120 ms, reference-mastering.ts:727-731), lo que re-ejecuta el FIR de matching en el BE en cada cambio.
5. **`lufs_safety` emitido sin handler:** streaming.py:410-415 y 445-450 lo emiten en `/ws/master-stream`; grep en `frontend/src` → **0 matches** (consecuencia del punto 1 de la sección anterior).
6. **`/ws/dashboard`: push sin consumidor.** Emite stats crudos **sin campo `event`** cada 1 s (routers/dashboard.py:36) → inutilizado; el FE pollea `GET /dashboard` cada 5 s (meters-dashboard.ts:151-165), con latencia x5 y sin los campos de cola/estado que el push traería "gratis".
7. **Sin heartbeat (documentado como known gap):** `reference-mastering.ts:696-699` y `mixer-engine.ts:500-502` (WS8 TODO) confirman que el BE no tiene handler `ping|pong` en `routers/streaming.py` (grep → 0 matches). El BE tampoco emite keepalive → sesiones WS muertas sólo se detectan por TCP timeout.
8. **Eventos que el BE espera y el FE sí manda:** `upload_complete` y `params_only` (streaming.py:296,633,685) → el FE envía `upload_complete` tras los binarios (reference-mastering.ts:653,670) ✓.

---

## 4) Formato de mensajes

1. **Config inicial:** JSON por texto en ambos sentidos ✓ (`receive_json` streaming.py:204,579,895; `ws.send(JSON.stringify(...))` reference-mastering.ts:619, mixer-engine.ts:443).
2. **Upload:** binario (`ArrayBuffer`) + texto de cierre ✓ (BE acepta `bytes` y `text`, streaming.py:279-301,624-636,676-688; FE `binaryType='arraybuffer'` reference-mastering.ts:603, mixer-engine.ts:432).
3. **Streaming:** patrón "JSON `chunk` + frame binario PCM" en los tres WS (streaming.py:525-526, 790-796, 1003-1004) ✓. El FE ref-stream decodifica como `Int16Array` (reference-mastering.ts:512) y coincide con `pcm_format="int16"` forzado en ref-stream (streaming.py:775-776, nota U-1) y mix-stream (streaming.py:989) ✓.
4. **Desajuste de documentación:** `/root/edit/Final2026---/backend/streaming_engine.py:276-277` dice `pcm_format="float32": ref-stream`, pero el BE usa `"int16"` (streaming.py:775) → comentario desactualizado que puede inducir a error.
5. **`pcm24`/`stream_pcm_format` sólo existen en `/ws/master-stream`** (streaming.py:209-211,495-523) → sin consumidor FE, código de formato sin uso.
6. **Formato del dashboard:** objetos planos sin envoltorio `event` (routers/dashboard.py:36), incompatible con el resto del protocolo de eventos del FE (si algún día se conecta, habría que tratarlo aparte).
7. **Métricas:** el BE incluye `metrics` en cada `chunk` (los tres WS); el FE sólo las usa en ref-stream (`pendingMetrics`, reference-mastering.ts:639,683) y las descarta en mix-stream.

---

## 5) Otros hallazgos WS

- **Comentarios/TODOs que declaran los desajustes:**
  - `frontend/src/entrypoints/index.ts:60-64` — WS9: `/ws/master-stream` backend-only, sin consumidor.
  - `frontend/src/features/workspace/meters-dashboard.ts:109-111` — `/ws/dashboard` existe pero el FE sólo hace polling.
  - `frontend/src/features/mastering/reference-mastering.ts:696-699` y `mixer-engine.ts:500-502` — WS8: sin heartbeat porque el BE no tiene ping/pong.
  - `frontend/src/core/api.ts:124-126` (FIX K2), `:133-139` (FIX WS-2), `:90-95` (FIX WS-1) — historial de desajustes de ticket/subprotocolo/prefijo, ya corregidos.
  - `frontend/src/features/audio/mixer-engine.ts:417-421` (MAJ-9) — afirmación **incorrecta**: `chain_params: stemParams` no llega a la cadena (ver sección 2.8).
  - `frontend/src/core/state.ts:147` — `previewWS` dead code; `api.ts:60-61` — TODO de cookie httpOnly para eliminar el header Authorization.
- **Auth del ticket:** `GET /auth/ws-ticket` (`backend/routers/auth.py:121`) → `{token, expires_in}` (`backend/auth.py:352-367`) coincide con lo que parsea el FE (`api.ts:112-131`); TTL 60 s (`auth.py:350`) y el FE pide ticket en **cada** apertura de WS (cada preview) → OK. `verify_ws_token` acepta `aud in (None,"websocket")` (app.py:289) ✓.
- **Módulos duplicados huérfanos en el BE:** existen `backend/dashboard.py` (auth por `?token=`, sin subprotocolo) y `backend/info.py` además de `backend/routers/dashboard.py` y `backend/routers/info.py`; `app.py:63/89` importa siempre los de `routers/` → los de raíz quedan sin montar (posible confusión al mantener el contrato WS).
- **Sin cobertura ni docs:** grep en `backend/tests` para `/ws/` → **0 matches** (ningún test del protocolo WS); no hay `API.md` pese a la referencia en `index.ts:62` ("solo aparece en API.md:169") → el contrato FE/BE está sólo en comentarios.
- **Riesgo operativo derivado:** por el punto 3.3, cada preview de referencia completado puede generar reconexiones repetidas que re-ejecutan `spectral_energy_at_bands` + FIR de matching + `derive_mb_chain_params_from_reference` en el BE (CPU), hasta que el usuario pulsa Stop.

---

# Parte 2 — Auditoría HTTP (FE ↔ BE)

## 1. Rutas y métodos

### 1.1 Estados de fallo no detectados por el FE (crítico — polling infinito)
- El backend marca fallos con status **`"failed"`** (`/root/edit/Final2026---/backend/job_service.py:185-192`, `mark_failed` → `status="failed"` + campo `error`), pero el frontend solo compara contra **`'error'`**:
  - `/root/edit/Final2026---/frontend/src/features/workspace/mastering-actions.ts:507` (stems) y `:676` (mastering)
  - `/root/edit/Final2026---/frontend/src/features/mastering/reference-mastering.ts:915`
  - `/root/edit/Final2026---/frontend/src/features/pro/premium-suite.ts:2206`
- Consecuencia: un job que falla nunca termina el loop de polling; la UI queda colgada en "procesando" sin mostrar `error`.

### 1.2 `library_id` sin `file` → 422 en endpoints que exigen archivo
- El FE envía un `else-if` con solo `library_id`:
  - `/root/edit/Final2026---/frontend/src/features/mastering/reference-mastering.ts:224-228`
  - `/root/edit/Final2026---/frontend/src/features/workspace/lufs-normalize.ts:63-67`
  - Riesgo equivalente en `/root/edit/Final2026---/frontend/src/features/workspace/pitch-correction.ts:283`
- El backend exige `file: File(...)` y **no declara `library_id`**:
  - `POST /master/reference` → `/root/edit/Final2026---/backend/routers/mastering.py:394-398`
  - `POST /master/normalize/sync` → `mastering.py:637` (más `library_id` no declarado en 639)
  - `POST /pitch-correct` → `mastering.py` (mismo patrón de `file` obligatorio)
- Resultado: 422 `field required` cuando el usuario trabaja desde la librería sin archivo en memoria.
- Contrapunto: `POST /preview/source` **sí** soporta `library_id` sin `file` (`/root/edit/Final2026---/backend/routers/preview_router.py:49-67`), y el FE lo usa correctamente (`preview-controller.ts:325-326`).

### 1.3 Endpoints sin consumidor en el frontend (backend-only)
- `POST /master/reference/sync` (`mastering.py`, ruta `/master/reference/sync`) — grep en FE: 0 usos.
- `POST /master/normalize` (async) — el FE solo usa `/master/normalize/sync` (`lufs-normalize.ts:74`).
- `WS /ws/master-stream` (`/root/edit/Final2026---/backend/routers/streaming.py:195`) — TODO WS9 en `/root/edit/Final2026---/frontend/src/entrypoints/index.ts:60-61`.
- `POST /mix/submit` (`streaming.py:812`) — sin uso FE.
- `POST /mix/upload-stem` (`/root/edit/Final2026---/backend/routers/mixer.py:51`) — el FE usa `/mix/stem-library/upload` (`mixer-ui.ts:880`).
- `GET /analyze` (legacy, deprecado), `GET /preset/{name}`, `GET /platform-targets` (`/root/edit/Final2026---/backend/routers/info.py:94-103`), `POST /ai/suggest`, endpoints admin `jobs*` — 0 matches en FE.

### 1.4 Rutas pro verificadas (coinciden)
- `GET /presets` → `info.py:90` vs `premium-suite.ts:666` ✓ (el FE no usa `/preset/{name}` ni `/platform-targets`).
- `POST /dsp/loudness-penalty` → `/root/edit/Final2026---/backend/routers/advanced_dsp.py:531` con `prefix="/dsp"` (`advanced_dsp.py:205`, montado en `app.py:823-828`) vs `loudness-penalty.ts:177` (`apiUrl('/dsp/loudness-penalty')`) ✓.
- `POST /dsp/phase-rotation` → `advanced_dsp.py:598` vs `phase-rotation.ts:265` (`apiUrl('/phase-rotation')`) ✓ — **pero ver 2.4**.
- Librería: `POST /library/upload`, `GET /library`, `GET /library/{file_id}/download`, `DELETE /library/{file_id}` → `/root/edit/Final2026---/backend/routers/library.py:14,22,31,41` vs `file-handling.ts:371,250,384,402,553` y `pitch-correction.ts:225` ✓.
- `GET /reference-library` → `/root/edit/Final2026---/backend/routers/reference_library.py:10-13` devuelve `{entries, dir}`; `list_entries()` (`/root/edit/Final2026---/backend/reference_library.py:198-204`) expone `id/filename/duration_sec/lufs/peak_db/sr` que el picker lee (`reference-picker.ts:117-118, 214-222`) ✓.

---

## 2. Parámetros y campos ignorados

### 2.1 `output_format` ignorado en todos los endpoints "sync"
- El FE lo envía **solo por query string**: `/root/edit/Final2026---/frontend/src/features/canvas/params-builder.ts:128` y `mastering-actions.ts:200`.
- El backend lo declara como **`Form("wav")`** (no acepta query):
  - `POST /master/sync` → `mastering.py:351`
  - `POST /master/reference` → `mastering.py:403` (además excluido del loop de query en `mastering.py:444`)
  - `POST /master/normalize/sync` → `mastering.py:639`
- Resultado: la salida siempre es WAV aunque el usuario pida mp3/flac.
- En `POST /master` (async) **sí funciona**: aunque el parámetro sea `Form("wav")` (`mastering.py:237`), el loop sobre `request.query_params` (`mastering.py:267-310`) lo reescribe porque `output_format` está en la firma de `process_audio` (`/root/edit/Final2026---/backend/mastering.py:4965`) — `mastering.py:294-310`.

### 2.2 `POST /master/sync` descarta ~145 de ~150 parámetros del FE
- `mastering.py:348-363` solo lee `file, platform_target, output_format, output_bit_depth, loudness_target, headroom_db, ceiling_db` y **no tiene** el bucle de query params que sí tiene `/master` (`mastering.py:267-310`).
- Todos los sliders (comp/eq/mb/dyneq/stereo/…) que el FE adjunta por query (`params-builder.ts`, ~150 keys) se descartan silenciosamente → el "sync" masteriza con defaults, no con la cadena configurada.

### 2.3 `POST /master/reference` — solo se pierde `output_format`
- Los ~45 parámetros de `collectReferenceParamsObj` (`reference-mastering.ts:163-214`) sí pasan: todos están en la firma `ref_sig` de `process_audio_with_reference` (`mastering.py:7034-7106`), incluido el alias `band_gains_array` → `band_gains_db` (`mastering.py:43-49`) y `output_bit_depth` como `Query` (`mastering.py:404`). Única pérdida: `output_format` (ver 2.1).

### 2.4 `POST /dsp/phase-rotation` — parámetro `q` posiblemente no declarado
- El FE envía `freq_hz`, `angle_deg`, `q` (`/root/edit/Final2026---/frontend/src/features/pro/widgets/phase-rotation.ts:260-263`); el endpoint está en `advanced_dsp.py:598` — si `q` no está declarado como `Form`, FastAPI lo ignora silenciosamente (el FE ya trata el 404 como "no disponible" en `phase-rotation.ts:247-250`).

### 2.5 `POST /pitch-correct` — no-op (el shift nunca se aplica)
- El FE envía `mode` y `scale` por query pero **nunca `corrections`**: `/root/edit/Final2026---/frontend/src/features/workspace/pitch-correction.ts:275-279`.
- El backend calcula `cents = (corrections or 0) * 100 = 0` → `mastering.py:791`; `scale` se ignora con warning (`mastering.py:780-781`).
- Resultado: el endpoint responde OK pero con 0 cents de corrección.

### 2.6 `headroom_db` declarado pero muerto
- Declarado en `POST /master` (`mastering.py:259`) y `POST /master/sync` (`mastering.py:354,358`), pero `process_audio` no lo tiene en su firma (`mastering.py:4817-4974`) → nunca llega al motor (en `/master/sync` además viaja en `params` pero el runner lo traga sin efecto).

### 2.7 Preview ignora el objetivo LUFS
- `/root/edit/Final2026---/frontend/src/features/audio/preview-controller.ts:111-113` filtra `loudness_target` de `PREVIEW_UNSUPPORTED_PARAMS` con el comentario "process_audio no lo acepta", pero `process_audio` **sí** lo acepta (`mastering.py:4972`, efecto en `4978-4979`) → el preview renderiza con LUFS por defecto distinto del master final (preview ≠ master). `ceiling_db` sí se filtra correctamente (no está en la firma).

### 2.8 `POST /ai/chat` — campo inexistente
- El FE lee `suggestion_explanation`: `/root/edit/Final2026---/frontend/src/features/ai/assistant.ts:316,319`.
- El backend solo emite `reply`, `suggested_params`, `suggestion_summary` (`/root/edit/Final2026---/backend/ai_assistant.py:419-422`) → siempre `undefined`.

### 2.9 WS `/ws/ref-stream` — parámetros cruzados
- FE envía `iterative_eq_passes` que el backend no lee: `reference-mastering.ts` vs `streaming.py:588-596`.
- Backend lee `hp_cutoff` (`streaming.py:595`) que el FE no envía.
- El FE no envía `library_id` propio (`streaming.py:583`) → siempre recibe `need_upload=true` y debe re-subir el archivo aunque ya esté en la librería.
- El resto de la config y eventos (`use_cache/need_upload/use_cache_ref/need_upload_ref/analyzing/matching_ready/chunk/done/error`) coinciden ✓.

### 2.10 `run_mastering_job` no filtra parámetros
- `/root/edit/Final2026---/backend/job_runners.py:60-62`: al detectar `**kwargs` en `process_audio`, **no** filtra contra `_PROCESS_AUDIO_PARAMS` (`mastering.py:30-40`) → cualquier key extra enviada por el FE entra al motor y queda tragada por `**kwargs` sin validación ni error (a diferencia de `run_reference_job`, `job_runners.py:103-163`, que sí filtra).

---

## 3. Contrato de respuesta

### 3.1 `POST /analysis` — wrapper roto (rompe el contexto del asistente IA)
- El backend devuelve el **dict crudo** del análisis: `/root/edit/Final2026---/backend/routers/analysis.py:64` → `audio_service.analyze_with_spectrum` (`/root/edit/Final2026---/backend/audio_service.py:36-51`, devuelve `analysis`, `mix_advice`, `fft_spectrum`, `analysis_source` al nivel raíz).
- El FE espera `data.analysis`:
  - `assistant.ts:480-481` → `setContext()` nunca corre
  - `assistant.ts:306` → `/ai/chat` recibe `analysis: undefined`
- Consecuencia: el asistente IA responde sin contexto acústico del track.

### 3.2 `GET /job/{id}` — campos condicionales a `status == "done"`
- `/root/edit/Final2026---/backend/routers/jobs.py:279-295`: `download_url/report_url/analysis_before/analysis_after/mix_advice_*/recommendations_*/chain_meters/reference_match/analysis_reference` **solo** existen si `done`; el `result` se borra (`:294`).
- El FE lee `data.analysis?.fft_spectrum` en `mastering-actions.ts:412,424-425` — correcto solo si el poll ya está en `done`; en cualquier otro status el campo no existe (compatibles, pero ver 1.1: en `failed` el FE nunca sale del loop).

### 3.3 Campos de stems OK
- `GET /job/{id}` para `type == "stems"` devuelve el job completo con `stem_analysis` y `available_stems` (seteados en `/root/edit/Final2026---/backend/job_runners.py:243-245`, expuestos en `routers/jobs.py:272-278`) — coincide con lo que lee `mastering-actions.ts:498,506` ✓.

### 3.4 `reference_match` — forma coincidente
- El backend devuelve `before/after_eq/after/eq_curve_db/eq_curve_mid_db/eq_curve_side_db/intelligent_report/dynamics_by_band/stereo_width_by_band/lra/loudness_match` (`/root/edit/Final2026---/backend/mastering.py:7629-7646+`) y el FE lee exactamente esos (`reference-mastering.ts:1035,1053-1054,1103-1111,1159`) ✓.

### 3.5 `spectrum_bands_db` / `fft_spectrum`
- El backend sí emite `spectrum_bands_db` (28 bandas) en el análisis (`mastering.py:3265,3329,3383`) y `fft_spectrum` como objeto `{frequencies_hz, magnitudes_db, n_fft}` (`mastering.py:2706`, `audio_service.py:43`).
- El FE lee `m.spectrum_bands_db` y `m.fft_spectrum?.magnitudes_db` (`mastering-actions.ts:424-425`, `master-console.ts:468-469`, `visualizer-helpers.ts:106`) ✓ — pero `reference-mastering.ts:814` tipa `fft_spectrum?: number[]` (objeto en runtime; funciona porque `renderFFT` lee `.magnitudes_db`, aunque el tipo es incorrecto).

### 3.6 Headers de respuesta
- `X-Output-LUFS` emitido (`mastering.py:138`) y leído (`lufs-normalize.ts:80`) ✓.
- `X-Preview-ID` emitido por `/preview` y leído (`preview-controller.ts:453`) ✓.
- `X-Reference-Match` / `X-Confidence` / `X-Mode` / `X-Detected-Key` en `/dsp/*` leídos en `premium-suite.ts:1821-1838` ✓.
- `Content-Disposition` para descargas leído en `api.ts:320` y `mastering-actions.ts:208`; `GET /download/{id}?name=` acepta `name` (`jobs.py:297-308`) ✓.

### 3.7 Preview: duración fija 25 s coherente
- FE `PREVIEW_DURATION_SEC = 25` (`/root/edit/Final2026---/frontend/src/core/config.ts:12`, `preview-controller.ts:11,75-80`) y backend `duration_sec: int = 25` (`/root/edit/Final2026---/backend/preview_service.py:90,160-161`); además `/preview` valida `|snapshot − solicitada| ≤ 0.25 s` (`preview_router.py:141-146`) ✓. `POST /preview` fija `output_format=wav` y `output_bit_depth=24` del lado servidor (`preview_router.py:154-155`) — coherente con lo que manda el FE (`preview-controller.ts:323-324`) ✓.

---

## 4. Otros hallazgos HTTP

### 4.1 Comentarios FIX/TODO que documentan desajustes conocidos
- **FIX A10** (`reference_source`): resuelto en `_read_reference_params` (`mastering.py:365-391`, comentario F10.1/F10.2-fix).
- **FIX K2** (ws-ticket por GET): FE usa `method: 'GET'` (`/root/edit/Final2026---/frontend/src/core/api.ts:112,127`) ✓.
- **FIX K6** (`ceiling_db`/`limiter_ceiling` + `loudness_target`): mapeo presente en `/master` (`mastering.py:271-285`) pero **ausente en `/master/sync`** (ver 2.2) y `ceiling_db` muere en sync porque no se convierte a `limiter_ceiling` ahí.
- **FIX K10** (pitch-correct): ver 2.5 — el desajuste persiste.
- **FIX K4** (multipart): el FE borra `Content-Type` manual para FormData (`/root/edit/Final2026---/frontend/src/core/api.ts:223-225`) ✓.
- **FIX A11** (`output_format` Form en ai.py): `ai.py:160` lo declara `Form` — verificar que el FE de auto-master lo mande como form, no query.
- **WS8** (heartbeat sin ping/pong en backend) y **WS9** (`/ws/master-stream` solo-backend, `entrypoints/index.ts:60-61`) siguen abiertos.
- **TODO CRIT-X2** (cookie httpOnly) sigue abierto.

### 4.2 `X-CSRF-Token` sin validación en el backend
- El FE envía `X-CSRF-Token` en mutaciones, pero grep en `backend/` → 0 menciones de CSRF. Inofensivo (header ignorado), indica que la protección CSRF no está implementada server-side.

### 4.3 Mismatch de tipado `fft_spectrum`
- `reference-mastering.ts:814` declara `fft_spectrum?: number[]` pero el backend entrega un objeto (`mastering.py:2706`); funciona por azar porque `renderFFT` lee `.magnitudes_db`.

### 4.4 Verificación de coherencias (sin desajuste)
- `GET /library` devuelve `{files, total, offset, limit}` (`library.py:28-29`) coherente con el FE.
- `GET /mix/stem-library` devuelve `{files}` vs `mixer-engine.ts:733` ✓.
- Config del WS `/ws/mix-stream` coincide ✓.
- Ticket de WS por GET + subprotocolos ✓.
- `POST /ai/auto-master` devuelve `{job_id, status, ai_decision, analysis, poll_url}` (`ai.py:220-226`) y el FE lee `job_id/analysis/ai_decision` (`mastering-actions.ts:272-284`) ✓.
- `GET /auth/me`, `/auth/login`, `/auth/logout` (`session.ts:131,151,170`) ✓.
- `GET /dashboard` (`dashboard.py:14`) usado en `meters-dashboard.ts:155` ✓.

---

# Parte 3 — Resumen de prioridad consolidado

## 🔴 Prioridad 1 — Rompe funciones hoy

| # | Desconexión | Dónde | Efecto |
|---|---|---|---|
| 1 | **Job status `"failed"` (BE) vs `'error'` (FE)** | BE `job_service.py:185-192`; FE `mastering-actions.ts:507,676`, `reference-mastering.ts:915`, `premium-suite.ts:2206` | Job fallido **nunca sale del polling**; UI colgada |
| 2 | **`library_id` sin `file` → 422** | FE `reference-mastering.ts:224-228`, `lufs-normalize.ts:63-67`, `pitch-correction.ts:283`; BE `mastering.py:394-398,637` | Rompe flujo **desde librería** |
| 3 | **`output_format` como `Form` en sync** | FE query (`params-builder.ts:128`); BE `mastering.py:351,403,639` | Salida **siempre WAV** |
| 4 | **`/master/sync` descarta ~145 params** | `mastering.py:348-363` sin loop de query | Masteriza con **defaults** |
| 5 | **`/analysis` sin wrapper `analysis`** | `analysis.py:64` vs `assistant.ts:480-481,306` | Asistente IA **sin contexto** |
| 6 | **`/pitch-correct` no-op** | `pitch-correction.ts:275-279` vs `mastering.py:791` | 0 cents siempre |
| 7 | **Preview ignora `loudness_target`** | `preview-controller.ts:111-113` vs `mastering.py:4972` | Preview ≠ master |

## 🟠 Prioridad 2 — WS desconectado

| # | Desconexión | Efecto |
|---|---|---|
| 8 | **`AUTH_DISABLED=1` rompe todos los WS** (`protocols: []` vs eco `lgmdm-ws-ticket` → 1006) | Con login desactivado, ref-stream y mix-stream **no conectan** |
| 9 | **Preview ≠ final en ref-stream** (`iterative_eq_passes` ignorado, `eq_match_blend` 0.75 vs 0.55, familia `match_*` no enviada) | Preview **no refleja** el final |
| 10 | **`params_only` puede truncar upload de referencia** (`streaming.py:689-691`) | Error `"No se recibió referencia"` |
| 11 | **Reconexión indefinita tras `done`** (`reference-mastering.ts:684-685,613`) | Loop de CPU hasta Stop |
| 12 | **Mixer: `chain_params` mal forma + `target_lufs` ignorado + `metrics` descartados + stems sin `libraryId` fallan** | *Segundo plano: mixer desactivado por el momento* |
| 13 | **`/ws/master-stream`, `/ws/dashboard`, `/mix/submit`, `/mix/upload-stem`, `/master/reference/sync`, `/master/normalize` async sin consumidor FE** | Código backend-only |

## 🟡 Prioridad 3 — Contrato/robustez

- `run_mastering_job` no filtra params (`job_runners.py:60-62`).
- `headroom_db` declarado pero muerto (`mastering.py:259,354`).
- `/ai/chat` lee `suggestion_explanation` inexistente (`assistant.ts:316,319` vs `ai_assistant.py:419-422`).
- `X-CSRF-Token` sin validación server-side (0 matches en `backend/`).
- CSP sin `wss://localhost:*` (`index.html:17`).
- Módulos BE huérfanos: `backend/dashboard.py`, `backend/info.py` duplicados de `routers/`.
- Tipado incorrecto `fft_spectrum?: number[]` (`reference-mastering.ts:814`).
- Docs/comentarios rotos: `streaming_engine.py:276` (`float32` vs real `int16`); no existe `API.md` pese a `index.ts:62`; 0 tests de WS en `backend/tests`.
- `phase-rotation`: `q` posiblemente no declarado (`advanced_dsp.py:598`).
- `FIX K6` (`ceiling_db`→`limiter_ceiling`) ausente en `/master/sync`.
- `FIX A11`: verificar envío de `output_format` en `/ai/auto-master` como form.

## ✅ Lo que sí está conectado (verificado)

- Rutas `/ws/ref-stream`, `/ws/mix-stream` (paths + prefijo + subprotocolo canónico con token).
- Eventos de ref-stream — cobertura completa.
- Formato upload binario + streaming PCM int16 + JSON chunk.
- `reference_match` — forma idéntica FE/BE.
- Librería (`/library/*`), reference-library, `/presets`, `/dsp/*`, headers `X-Output-LUFS`/`X-Preview-ID`/`X-Reference-Match`, preview 25 s ±0.25, `/auth/*`, `/ai/auto-master`, `GET /dashboard`.
- Los ~45 params de `collectReferenceParamsObj` **sí** pasan a `/master/reference` (salvo `output_format`).
- `GET /job/{id}` stems (`stem_analysis`, `available_stems`), `spectrum_bands_db`, `X-Preview-ID`, `Content-Disposition`, duración de preview, config `/ws/mix-stream`, ticket WS por GET.

## Orden de fix sugerido (pendiente de autorización `OK DALE`)

1. `'failed'` vs `'error'` (1.1) — desbloquea toda la UI de jobs
2. `library_id` sin `file` (1.2)
3. `output_format` + query params en sync (2.1/2.2)
4. Wrapper de `/analysis` (3.1)
5. WS: fix del modo sin token (8) + `done`/reconexión (11)
6. `pitch-correct` (2.5) y preview `loudness_target` (2.7)
