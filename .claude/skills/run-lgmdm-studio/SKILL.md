---
name: run-lgmdm-studio
description: Build, run, start, restart and drive LGMDM Studio from this repo — start the studio server, screenshot the login/console UI, log in, run the API smoke checks (dashboard, reference mastering) and the backend tests. Use when asked to run/start/stop/restart the app, take a screenshot of it, verify the UI, or smoke-test the backend.
---

LGMDM Studio: FastAPI backend (`backend/`, uvicorn :8000) + Vite/TypeScript frontend (`frontend/`, dev :5173).
Drive it headless with the zero-dependency driver in this directory — Node >=22 talks CDP directly to Chromium
(login form → console screenshots, `applyPresetToUI` slider probe) and smoke-tests the API over HTTP:
`node .claude/skills/run-lgmdm-studio/driver.mjs` (flags: `--skip-api`, `--skip-browser`).

All paths below are relative to the repo root (this unit). Verified on Ubuntu 26.10, Node v24.19.0, Python 3.14 venv.

## Prerequisites

```bash
sudo apt-get install -y chromium-browser   # snap Chromium 158 — headless CDP + screenshots
# Node >= 22 (global WebSocket/fetch) and python3-venv+ffmpeg etc. are installed
# on demand by ./start.sh (menu 6 / install_system_deps) — no manual apt lines needed beyond Chromium.
```

## Setup

One-time: `./start.sh start` creates `backend/.venv`, runs `npm ci`, and creates `backend/.env`
(secrets + admin) if missing. Optional global command (symlink to `/usr/local/bin/studio`):

```bash
./start.sh install-global   # afterwards `studio` works from any directory
```

`backend/.env` keys that matter for a working local run:

```bash
ADMIN_EMAIL=...            # login user (driver reads it; password never printed)
ADMIN_PASSWORD=...
AUTH_DISABLED=0            # REQUIRED for the login gate — code default is "1" (disabled!)
CORS_ORIGINS=http://127.0.0.1:5173,http://localhost:5173,http://<HOST_IP>:5173
GEMINI_API_KEY=...         # optional: enables the AI assistant (Gemini)
AI_ASSISTANT_MODEL=gemini-3.5-flash   # gemini-2.5-flash is DEAD (HTTP 404 "no longer available")
```

## Build

```bash
npm run build --prefix frontend   # tsc + vite build + SRI/CSP scripts; output in frontend/dist
./start.sh build                  # same, plus system/npm deps ensured first
```

## Run (agent path)

```bash
node .claude/skills/run-lgmdm-studio/driver.mjs
```

What it does, in order (all verified, exit 0, 7/7 PASS):

1. Ensures servers are up — if `GET :8000/health` fails, runs `./start.sh start` and polls.
2. API smoke with the admin login from `backend/.env`: `POST /auth/login`, `GET /dashboard`,
   `POST /master/reference/sync` with generated sine WAVs (asserts 200 + RIFF bytes).
3. Browser via CDP (Chromium `--headless=new --remote-debugging-port=9222`): clears cookies/storage,
   opens `:5173/` → asserts redirect to `login.html`, screenshots, fills `#login-email`/`#login-pwd`,
   clicks `#login-btn`, waits for the console, screenshots again.
4. Evaluates `window.applyPresetToUI({comp_ratio: 3.5, target_lufs: -11, hyperdrive: 99})` and asserts
   the real sliders moved (`s-ratio=3.5`, `s-lufstarget=-11`, `s-uselufs` checked) with 0 page exceptions.

Artifacts: screenshots `/tmp/lgmdm-shots/01-login.png`, `/tmp/lgmdm-shots/02-console.png`;
server logs `.run/backend.log`, `.run/frontend.log` (repo root).

## Run (human path)

```bash
studio            # interactive numbered menu: 1 start, 2 restart, 3 stop, 4 status, 5 logs, 6 install, 7 build, 8 tools
studio 1          # start now (same numbers as the menu, also accepts start|stop|restart|status|logs|build)
```

Then open `http://<HOST_IP>:5173` and log in. Without the global command, `./start.sh` is the same script.

## Test

pytest is **not** in `requirements.txt` — install it into the venv first (verified):

```bash
backend/.venv/bin/python -m pip install -r backend/requirements-dev.txt
backend/.venv/bin/python -m pytest backend/tests -q    # 28 passed (verified)
```

## Gotchas

- **Browser 500 spam on every `/api/*` call** = Vite proxy `ECONNREFUSED 127.0.0.1:8000` (see `.run/frontend.log`),
  i.e. the backend died, not a dashboard bug. Restart with `studio 2`. Backend death leaves no traceback in
  `.run/backend.log` (log just stops) — check `studio status` pidfile vs `ps`.
- **Login missing/disabled**: two switches. Backend `AUTH_DISABLED` defaults to `"1"` in `backend/auth.py:225`
  (no `.env` line = disabled, every request becomes local-admin). Set `AUTH_DISABLED=0` in `backend/.env` **and**
  restart. Frontend `entrypoints/index.ts boot()` redirects to `login.html` only when `validateSession()` fails.
- **CORS blocks localhost dev**: opening `http://127.0.0.1:5173` makes the API base go direct to `:8000`, so
  `backend/.env` needs `CORS_ORIGINS` with the 5173 origins or preflight fails ("No se pudo conectar con el
  servidor" on login). Via `http://<HOST_IP>:5173` the API base is same-origin `/api` through the Vite proxy
  (see `frontend/src/core/api-config.ts`) and CORS never engages.
- **Snap Chromium screenshots**: `chromium --screenshot=/tmp/x.png` writes inside the snap sandbox —
  the file lands in `/tmp/snap-private-tmp/snap.chromium/tmp/x.png`, and the process exits nonzero (dbus
  noise) even on success. Check file existence, not exit code. The driver avoids this via CDP base64.
- **Reused Chromium profile keeps the session cookie** — a second driver run lands on the console instead of
  login. The driver clears cookies/storage first; if you drive manually, expect that.
- **Login handlers bind on DOMContentLoaded**: `#login-btn` in the DOM ≠ submit handler bound. Wait ~2s after
  the button appears before filling/clicking or the click is lost.
- **Range inputs quantize to `step`** (`s-ratio` step 0.5): setting 3.3 lands on 3.5. Assert post-step values.
- **Dist CSS loses design tokens**: esbuild CSS minify drops `:root` definitions from `tokens.css` that aren't
  "used in the same file" — dist shipped `var(--text-*)` with zero definitions while dev looked fine.
  Fixed structurally: `tokens.css` and `themes.css` live in `frontend/public/css/base/` (verbatim `<link>`s,
  NOT TS imports, NOT copied-to-source edits — edit the source copies and re-copy), the rest minifies normally,
  and the `build` script greps dist for `--canvas-md:`/`--text-2xs:` definitions as a hard gate.
- **Premium suite is lazy**: `premium-suite` + the 14 pro widgets load via dynamic `import()` on
  hover/focus/click of `#btnOpenPremiumSuite` (`entrypoints/index.ts` loader). `insert-rack` stays eager
  (docked rack is default-visible). If pro widgets don't register, check the loader promise resolved before open.
- **Dead Gemini model**: `gemini-2.5-flash` returns 404 "no longer available to new users" despite being
  listed by `/models`. `AI_ASSISTANT_MODEL` in `.env` overrides the code default — check both. Failures fall
  back to a local heuristic silently; the redacted error + Google's response body are in the backend log.
  Auto-master needs `maxOutputTokens=16384` (dynamic thinking eats the shared budget and truncates the JSON).
- **`applyPresetToUI` lives in `frontend/src/features/canvas/params-builder.ts`** (inverse of `collect()`),
  assigned to `window`. The AI suggest/chat/undo paths call it; if sliders don't move, check that assignment
  survived a refactor.
- **Ports busy**: `studio stop` only kills pidfile processes (`.run/*.pid`). A manually started vite/uvicorn
  on 5173/8000 makes `studio start` die with "puerto ocupado" — free the port first.
- **`meters_timeline` is not implemented in the backend** (no `compute_meters_timeline`); realtime meters use
  the GR curves from the telemetry snapshot. The console line is `debug`, not an error.

## Troubleshooting

- **`POST /auth/login` from the browser: "No se pudo conectar con el servidor"** → CORS preflight rejected.
  Add the 5173 origins to `CORS_ORIGINS` in `backend/.env`, restart (`studio 2`). Confirm with:
  `curl -i -X OPTIONS http://127.0.0.1:8000/auth/login -H 'Origin: http://127.0.0.1:5173' -H 'Access-Control-Request-Method: POST'`
- **Every `/api/*` request returns 500 in the browser** → backend down; Vite proxy returns 500 on
  `ECONNREFUSED`. `studio status`, then `studio 2`; read `.run/backend.log` tail.
- **`gemini-2.5-flash` 404 in backend log** → `AI_ASSISTANT_MODEL=gemini-2.5-flash` pinned in `.env` (overrides
  the code default `gemini-3.5-flash`). Update it and restart. Verify: `curl http://127.0.0.1:8000/ai/status` (with cookie).
- **AI suggestions identical for every track** → it was the heuristic fallback (dead model above), not Gemini.
  Check the log line for the HTTP error body before debugging prompts.
- **`npm install playwright` blocked by permission classifier** → use the snap Chromium + this skill's CDP
  driver (zero npm deps). That is the documented agent path above.
- **`[vite] http proxy error … ECONNREFUSED 127.0.0.1:8000`** in `.run/frontend.log` → backend down (see above).
