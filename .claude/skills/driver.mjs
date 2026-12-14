#!/usr/bin/env node
// driver.mjs — launch & drive LGMDM Studio (backend :8000 + Vite dev :5173).
//
// Zero dependencies: Node >= 22 (global fetch + WebSocket) + a Chromium
// binary on PATH (or $CHROMIUM_BIN). Talks CDP directly to headless Chromium:
// logs in through the real UI, screenshots login + console, verifies that
// window.applyPresetToUI actually moves sliders, and smoke-tests the API
// (login, dashboard, reference mastering sync) over HTTP.
//
// Usage:  node .claude/skills/run-lgmdm-studio/driver.mjs [--skip-api] [--skip-browser]
// Shots:  /tmp/lgmdm-shots/01-login.png, 02-console.png

import { execFile, spawn } from 'node:child_process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const execFileP = promisify(execFile);
const SKILL_DIR = path.dirname(fileURLToPath(import.meta.url));
const UNIT = path.resolve(SKILL_DIR, '../../..');
const FRONT = process.env.FRONTEND_URL || 'http://127.0.0.1:5173';
const BACK = process.env.BACKEND_URL || 'http://127.0.0.1:8000';
const SHOTS = process.env.LGMDM_SHOTS || '/tmp/lgmdm-shots';
const CDP_PORT = Number(process.env.CDP_PORT || 9222);
const args = new Set(process.argv.slice(2));
const results = [];
const ok = (name, extra = '') => { results.push(['PASS', name]); console.log(`PASS  ${name}${extra ? ' — ' + extra : ''}`); };
const fail = (name, extra = '') => { results.push(['FAIL', name]); console.log(`FAIL  ${name}${extra ? ' — ' + extra : ''}`); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitFor(fn, timeoutMs, label) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    try { if (await fn()) return true; } catch { /* retry */ }
    await sleep(500);
  }
  throw new Error(`timeout waiting for ${label}`);
}

function readBackendEnv() {
  const env = {};
  for (const line of readFileSync(path.join(UNIT, 'backend/.env'), 'utf8').split('\n')) {
    const m = line.match(/^([A-Z_]+)=(.*)$/);
    if (m) env[m[1]] = m[2].trim();
  }
  return env;
}

// ---------- servers ----------
async function ensureServers() {
  const up = await fetch(`${BACK}/health`).then((r) => r.ok).catch(() => false);
  if (!up) {
    console.log('backend down — running ./start.sh start (creates venv/npm deps on first run)…');
    await execFileP('./start.sh', ['start'], { cwd: UNIT, timeout: 900_000 });
  }
  await waitFor(async () => (await fetch(`${BACK}/health`)).ok, 120_000, 'backend /health');
  await waitFor(async () => (await fetch(`${FRONT}/`)).ok, 60_000, 'frontend :5173');
  ok('servers up', `${BACK} + ${FRONT}`);
}

// ---------- API smoke (same calls the browser makes) ----------
function sineWav(freq, seconds = 2, amp = 0.3) {
  const sr = 44100, n = sr * seconds, buf = Buffer.alloc(44 + n * 2 * 2);
  buf.write('RIFF', 0); buf.writeUInt32LE(36 + n * 4, 4); buf.write('WAVE', 8);
  buf.write('fmt ', 12); buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(2, 22);
  buf.writeUInt32LE(sr, 24); buf.writeUInt32LE(sr * 4, 28); buf.writeUInt16LE(4, 32); buf.writeUInt16LE(16, 34);
  buf.write('data', 36); buf.writeUInt32LE(n * 4, 40);
  for (let i = 0; i < n; i++) {
    const v = Math.round(amp * Math.sin(2 * Math.PI * freq * i / sr) * 32767);
    buf.writeInt16LE(v, 44 + i * 4); buf.writeInt16LE(v, 44 + i * 4 + 2);
  }
  return buf;
}

async function apiSmoke() {
  const env = readBackendEnv();
  if (!env.ADMIN_EMAIL || !env.ADMIN_PASSWORD) return fail('api login', 'ADMIN_* missing in backend/.env');
  const login = await fetch(`${BACK}/auth/login`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email: env.ADMIN_EMAIL, password: env.ADMIN_PASSWORD }),
  });
  const cookie = login.headers.get('set-cookie')?.split(';')[0] || '';
  login.ok ? ok('api login', `-> ${login.status}`) : fail('api login', `-> ${login.status}`);
  if (!login.ok) return;

  const dash = await fetch(`${BACK}/dashboard`, { headers: { Cookie: cookie } });
  dash.ok ? ok('api GET /dashboard', `-> ${dash.status}`) : fail('api GET /dashboard', `-> ${dash.status} ${await dash.text()}`);

  const fd = new FormData();
  fd.append('file', new Blob([sineWav(220)], { type: 'audio/wav' }), 'target.wav');
  fd.append('reference_file', new Blob([sineWav(330, 2, 0.5)], { type: 'audio/wav' }), 'reference.wav');
  fd.append('reference_source', 'upload');
  const ref = await fetch(`${BACK}/master/reference/sync?output_format=wav`, {
    method: 'POST', headers: { Cookie: cookie }, body: fd,
  });
  const bytes = new Uint8Array(await ref.arrayBuffer());
  const isRiff = bytes[0] === 82 && bytes[1] === 73 && bytes[2] === 70 && bytes[3] === 70; // "RIFF"
  ref.ok && isRiff ? ok('api POST /master/reference/sync', `-> ${ref.status}, WAV`) : fail('api POST /master/reference/sync', `-> ${ref.status}`);
}

// ---------- browser (CDP over websocket, no deps) ----------
async function cdpList() {
  const r = await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`);
  return r.json();
}

async function launchChromium() {
  try { await cdpList(); return { spawned: null }; } catch { /* not running */ }
  const bin = process.env.CHROMIUM_BIN || 'chromium';
  const child = spawn(bin, [
    '--headless=new', '--no-sandbox', '--disable-gpu',
    `--remote-debugging-port=${CDP_PORT}`,
    '--user-data-dir=/tmp/lgmdm-chrome-profile', 'about:blank',
  ], { stdio: 'ignore', detached: true });
  child.unref();
  await waitFor(async () => !!(await cdpList().catch(() => null)), 60_000, 'chromium CDP');
  return { spawned: child };
}

class Cdp {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.exceptions = []; this.logs = [];
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && this.pending.has(m.id)) { const p = this.pending.get(m.id); this.pending.delete(m.id); m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result); }
      else if (m.method === 'Runtime.exceptionThrown') this.exceptions.push(m.params.exceptionDetails?.text || 'exception');
      else if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') this.logs.push(m.params.args?.map((a) => a.value ?? a.description ?? '').join(' '));
    };
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => { this.pending.set(id, { resolve, reject }); this.ws.send(JSON.stringify({ id, method, params })); });
  }
  async evalJs(expr) {
    const r = await this.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'eval failed');
    return r.result.value;
  }
  async waitEval(expr, timeoutMs = 30_000) {
    return waitFor(async () => !!(await this.evalJs(expr).catch(() => null)), timeoutMs, expr);
  }
  async shot(name) {
    const { data } = await this.send('Page.captureScreenshot', { format: 'png' });
    const file = path.join(SHOTS, name);
    writeFileSync(file, Buffer.from(data, 'base64'));
    console.log(`shot  ${file}`);
    return file;
  }
}

async function browserFlow() {
  const env = readBackendEnv();
  const { spawned } = await launchChromium();
  const pages = await cdpList();
  const page = pages.find((p) => p.type === 'page');
  if (!page) throw new Error('no CDP page target');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  const cdp = new Cdp(ws);
  await cdp.send('Page.enable'); await cdp.send('Runtime.enable'); await cdp.send('Log.enable').catch(() => {});
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1400, height: 900, deviceScaleFactor: 1, mobile: false });
  mkdirSync(SHOTS, { recursive: true });
  // Reused Chromium profile keeps the previous run's session cookie — the
  // root-redirect check would land on the console instead of login. Wipe it.
  await cdp.send('Network.enable').catch(() => {});
  await cdp.send('Network.clearBrowserCookies').catch(() => {});
  await cdp.send('Storage.clearDataForOrigin', { origin: FRONT, storageTypes: 'all' }).catch(() => {});

  // 1) root without session -> login.html gate
  await cdp.send('Page.navigate', { url: `${FRONT}/` });
  await cdp.waitEval(`location.href.includes('login.html')`, 30_000).catch(async () => {
    await sleep(3000);
  });
  const atLogin = await cdp.evalJs(`location.href.includes('login.html')`);
  atLogin ? ok('browser root redirects to login') : fail('browser root redirects to login', `at ${await cdp.evalJs('location.href')}`);
  await cdp.waitEval(`!!document.querySelector('#login-btn')`);
  await sleep(2000); // login.ts binds submit on DOMContentLoaded — DOM presence != handlers bound
  await cdp.shot('01-login.png');

  // 2) fill + submit the real login form
  await cdp.evalJs(`(() => {
    const set = (id, v) => { const el = document.getElementById(id);
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, v);
      el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true })); };
    set('login-email', ${JSON.stringify(env.ADMIN_EMAIL || '')});
    set('login-pwd', ${JSON.stringify(env.ADMIN_PASSWORD || '')});
    document.getElementById('login-btn').click();
    return true; })()`);
  try {
    await cdp.waitEval(`location.href.includes('index.html') && !!document.querySelector('.logo')`, 45_000);
  } catch {
    const state = await cdp.evalJs(`({ href: location.href, msg: document.getElementById('login-msg')?.textContent || '',
      btn: document.getElementById('login-btn')?.textContent || '' })`).catch(() => ({}));
    throw new Error(`login did not reach console: ${JSON.stringify(state)}`);
  }
  await sleep(4000); // console boot + first dashboard poll
  await cdp.shot('02-console.png');
  ok('browser login -> console');

  // 3) the AI apply path: window.applyPresetToUI must move real sliders
  const probe = await cdp.evalJs(`(() => {
    if (typeof window.applyPresetToUI !== 'function') return { fn: false };
    const before = document.getElementById('s-ratio')?.value;
    const applied = window.applyPresetToUI({ comp_ratio: 3.5, target_lufs: -11, hyperdrive: 99 });
    return { fn: true, applied,
      ratio: document.getElementById('s-ratio')?.value,
      lufsTarget: document.getElementById('s-lufstarget')?.value,
      useLufs: document.getElementById('s-uselufs')?.checked, before };
  })()`);
  (probe.fn && probe.ratio === '3.5' && probe.lufsTarget === '-11' && probe.useLufs === true)
    ? ok('applyPresetToUI moves sliders', `ratio ${probe.before}->${probe.ratio}, LUFS target=${probe.lufsTarget}, useLufs=${probe.useLufs} (unknown keys skipped w/o throwing)`)
    : fail('applyPresetToUI moves sliders', JSON.stringify(probe));

  console.log(`browser exceptions: ${cdp.exceptions.length}, console errors: ${cdp.logs.length}`);
  cdp.exceptions.slice(0, 3).forEach((e) => console.log('  EXC:', e));

  ws.close();
  if (spawned) spawned.kill('SIGTERM');
}

// ---------- main ----------
try {
  await ensureServers();
  if (!args.has('--skip-api')) await apiSmoke().catch((e) => fail('api smoke', e.message));
  if (!args.has('--skip-browser')) await browserFlow().catch((e) => fail('browser flow', e.message));
} catch (e) {
  fail('driver', e.message);
}
const failed = results.filter(([s]) => s === 'FAIL').length;
console.log(`\n${results.length - failed}/${results.length} checks passed`);
process.exit(failed ? 1 : 0);
