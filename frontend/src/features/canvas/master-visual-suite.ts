// master-visual-suite.ts — 20 visual enhancements
// Pragma de supresión TS REMOVIDO 2026-09-27 (FIX FINAL): tipar los 156 errores TS restantes.

import { audioTap } from '../../core/audio-tap';
import { metricsStore } from '../../core/metrics-store';
import { lgmdm } from '../../core/lgmdm';
import { fitCanvas } from '../../core/utils';
import { cachedEl } from '../../core/dom';

// FIX M-NEW-5: `type AnyEl = HTMLElement | null` eliminado — 0 usos (verificado
// con grep), dead type (regla 7 AGENTS.md).

function $(id: string): HTMLElement | null {
  return document.getElementById(id);
}

function $canvas(id: string): HTMLCanvasElement | null {
  return document.getElementById(id) as HTMLCanvasElement | null;
}
function $input(id: string): HTMLInputElement | null {
  return document.getElementById(id) as HTMLInputElement | null;
}
function $select(id: string): HTMLSelectElement | null {
  return document.getElementById(id) as HTMLSelectElement | null;
}
function $button(id: string): HTMLButtonElement | null {
  return document.getElementById(id) as HTMLButtonElement | null;
}

// Namespace vía el accesor único core/lgmdm (antes: copia local
// `Record<string, any>` que además no adjuntaba el objeto a window).

  const CHASSIS_THEMES = ["slate", "neve", "ssl", "obsidian"];
  const CHASSIS_STORAGE_KEY = "lgmdm_chassis_theme";

  function initChassisTheme(signal: AbortSignal) {
    let saved = "slate";
    try {
      saved = localStorage.getItem(CHASSIS_STORAGE_KEY) || "slate";
    } catch (e) {
      console.warn("[master-visual-suite] No se pudo leer el tema de chasis guardado:", e);
    }
    if (!CHASSIS_THEMES.includes(saved)) saved = "slate";
    applyChassisTheme(saved);

    const container = $("consoleChassisSelector");
    if (!container) return;
    container.addEventListener("click", (e: Event) => {
      const btn = (e.target as HTMLElement | null)?.closest(".chassis-btn");
      if (!btn) return;
      const theme = (btn as HTMLElement).dataset.chassis;
      if (theme && CHASSIS_THEMES.includes(theme)) {
        applyChassisTheme(theme);
      }
    }, { signal });
  }

  function applyChassisTheme(theme: string) {
    document.documentElement.setAttribute("data-chassis-theme", theme);
    const consoleEl = $("lgMasterConsole");
    if (consoleEl) consoleEl.setAttribute("data-chassis-theme", theme);

    try {
      localStorage.setItem(CHASSIS_STORAGE_KEY, theme);
    } catch (e) {
      console.warn("[master-visual-suite] No se pudo persistir el tema de chasis:", e);
    }

    document.querySelectorAll<HTMLElement>(".chassis-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.chassis === theme);
    });
  }

  const CRT_STORAGE_KEY = "lgmdm_crt_mode";

  function initCrtToggle(signal: AbortSignal) {
    const toggleBtnEl = $("consoleCrtToggle");
    const consoleEl = $("lgMasterConsole");
    if (!toggleBtnEl || !consoleEl) return;
    // FIX FINAL 2026-09-27: TS no estrecha tipos dentro de closures (updateCrt).
    // Re-asignamos a const no-null para que el closure las capture con tipo no-null.
    const toggleBtn: HTMLElement = toggleBtnEl;
    const consoleEl2: HTMLElement = consoleEl;

    let crtActive = true;
    try {
      const saved = localStorage.getItem(CRT_STORAGE_KEY);
      if (saved !== null) crtActive = saved === "true";
    } catch (e) {
      console.warn("[master-visual-suite] No se pudo leer el modo CRT guardado:", e);
    }

    function updateCrt(state: boolean) {
      crtActive = state;
      consoleEl2.classList.toggle("crt-enabled", crtActive);
      toggleBtn.classList.toggle("active", crtActive);
      const dot = toggleBtn.querySelector?.(".crt-led-dot");
      if (dot) dot.classList?.toggle?.("active", crtActive);
      try {
        localStorage.setItem(CRT_STORAGE_KEY, String(crtActive));
      } catch (e) {
        console.warn("[master-visual-suite] No se pudo persistir el modo CRT:", e);
      }
    }

    updateCrt(crtActive);
    toggleBtn.addEventListener("click", () => updateCrt(!crtActive), { signal });
  }

  let activeMeterView = "vu"; // 'vu' | 'bars' | 'gonio' | 'sphere'

  function initMeterSwitcher(signal: AbortSignal) {
    const rack = $("consoleMeterRack");
    if (!rack) return;

    const btns = rack.querySelectorAll<HTMLElement>(".meter-view-btn");
    const modeLabel = $("consoleMeterMode");

    function setView(view: string) {
      activeMeterView = view;
      btns.forEach((b: HTMLElement) => b.classList.toggle("active", b.dataset.view === view));

      const viewBars = $("meterViewBars");
      const viewVu = $("meterViewVu");
      const viewGonio = $("meterViewGonio");
      const viewSphere = $("meterViewSphere");

      // BUGFIX (vistas apiladas / switcher muerto): la skin declaraba las 4
      // vistas con `display: flex !important`, que gana al inline sin prioridad
      // — las 4 se veían a la vez (rack de 1113px) y estos toggles no ocultaban
      // nada. `setProperty(..., 'important')` pone prioridad inline, que gana a
      // !important de stylesheet (cascada CSS). La skin ya dejó de forzar
      // display, pero la prioridad acá blinda contra regresiones futuras.
      const applyView = (el: HTMLElement | null, on: boolean): void => {
        if (el) el.style.setProperty("display", on ? "flex" : "none", "important");
      };
      applyView(viewBars, view === "bars");
      applyView(viewVu, view === "vu");
      applyView(viewGonio, view === "gonio");
      applyView(viewSphere, view === "sphere");

      if (modeLabel) {
        modeLabel.textContent =
          view === "bars"
            ? "DIGITAL BARS"
            : view === "vu"
            ? "ANALOG VU"
            : view === "gonio"
            ? "GONIOMETER 360°"
            : "VECTORSPHERE 3D";
      }
    }

    btns.forEach((b: HTMLElement) => {
      b.addEventListener("click", () => setView(b.dataset.view || ""), { signal });
    });

    setView("vu");
  }

  // ANSI C16.5 Galvanometer Physics: 300ms rise time with damped mechanical inertia
  const needlePhysics = {
    left: { angle: -45, velocity: 0, target: -45 },
    right: { angle: -45, velocity: 0, target: -45 },
  };

  function dbToVuAngle(db: number): number {
    if (!Number.isFinite(db) || db <= -45) return -45;
    if (db >= 3) return 25;
    if (db <= -20) {
      const norm = (db + 45) / 25;
      return -45 + norm * 15;
    }
    if (db <= 0) {
      const norm = (db + 20) / 20;
      return -30 + norm * 30;
    }
    const norm = db / 3;
    return norm * 25;
  }

// FIX FINAL 2026-09-27: tipo de metrics que pasa el backend (routers/info.py /analysis)
// y metricsStore. Es un subset — los campos opcionales porque no todos los endpoints los devuelven.
interface MetricsShape {
  peak_db?: number | null;
  rms_db?: number | null;
  true_peak_dbtp?: number | null;
  stereo_correlation?: number | null;
  lufs_short?: number | null;
  lufs_integrated?: number | null;
  lufs_range?: number | null;
  crest_factor_db?: number | null;
  thd_pct?: number | null;
  [key: string]: unknown;
}

  function updateVuNeedles(metrics: MetricsShape | null | undefined) {
    // Hot path (every metrics event): cached lookups — cachedEl re-queries
    // if the cached node was disconnected/replaced.
    const needleL = cachedEl("vuNeedleL");
    const needleR = cachedEl("vuNeedleR");
    if (!needleL || !needleR) return;

    const m = metrics || {};
    const peak = Number(m.peak_db ?? -60);
    const rms = Number(m.rms_db ?? -60);
    const corr = Math.max(-1, Math.min(1, Number(m.stereo_correlation ?? 1)));
    const spread = (1 - Math.max(0, corr)) * 3;

    const vuL_db = Math.max(-60, rms * 0.7 + peak * 0.3 + spread);
    const vuR_db = Math.max(-60, rms * 0.7 + peak * 0.3 - spread);

    needlePhysics.left.target = dbToVuAngle(vuL_db);
    needlePhysics.right.target = dbToVuAngle(vuR_db);
  }

  function stepVuBallistics() {
    const spring = 0.16;
    const damping = 0.68;

    (["left", "right"] as const).forEach((ch: 'left' | 'right') => {
      const p = needlePhysics[ch];
      const force = (p.target - p.angle) * spring;
      p.velocity = (p.velocity + force) * damping;
      p.angle += p.velocity;
      p.angle = Math.max(-48, Math.min(28, p.angle));
    });

    // Hot path (cada frame): lookups cacheados en vez de 4 getElementById.
    const needleL = cachedEl("vuNeedleL");
    const needleR = cachedEl("vuNeedleR");
    const shadowL = cachedEl("vuNeedleShadowL");
    const shadowR = cachedEl("vuNeedleShadowR");

    if (needleL) needleL.style.transform = `rotate(${needlePhysics.left.angle.toFixed(2)}deg)`;
    if (needleR) needleR.style.transform = `rotate(${needlePhysics.right.angle.toFixed(2)}deg)`;
    if (shadowL) shadowL.style.transform = `rotate(${needlePhysics.left.angle.toFixed(2)}deg)`;
    if (shadowR) shadowR.style.transform = `rotate(${needlePhysics.right.angle.toFixed(2)}deg)`;
  }

  let gonioPhaseAngle = 0;

  function drawGoniometer(metrics: MetricsShape | null | undefined) {
    if (activeMeterView !== "gonio") return;
    const canvas = $canvas("lgmdmGoniometerCanvas");
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    if (!ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const { width: w, height: h } = fitCanvas(canvas, 220, 220, dpr, 'none');

    ctx.fillStyle = "rgba(7, 11, 20, 0.28)";
    ctx.fillRect(0, 0, w, h);

    const cx = w / 2;
    const cy = h / 2;
    const r = Math.min(cx, cy) - 14 * dpr;

    ctx.lineWidth = 1;
    [0.25, 0.5, 0.75, 1.0].forEach((ratio: number, idx: number) => {
      ctx.strokeStyle = idx === 3 ? "rgba(0, 229, 255, 0.35)" : "rgba(0, 229, 255, 0.12)";
      ctx.beginPath();
      ctx.arc(cx, cy, r * ratio, 0, Math.PI * 2);
      ctx.stroke();
    });

    ctx.strokeStyle = "rgba(0, 229, 255, 0.22)";
    ctx.beginPath();
    ctx.moveTo(cx, cy - r);
    ctx.lineTo(cx, cy + r);
    ctx.moveTo(cx - r, cy);
    ctx.lineTo(cx + r, cy);
    ctx.stroke();

    ctx.strokeStyle = "rgba(255, 202, 101, 0.18)";
    ctx.setLineDash([3 * dpr, 3 * dpr]);
    const diag = r * 0.7071;
    ctx.beginPath();
    ctx.moveTo(cx - diag, cy + diag);
    ctx.lineTo(cx + diag, cy - diag);
    ctx.moveTo(cx - diag, cy - diag);
    ctx.lineTo(cx + diag, cy + diag);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.font = `${Math.round(10 * dpr)}px monospace`;
    ctx.fillStyle = "rgba(0, 229, 255, 0.65)";
    ctx.textAlign = "center";
    ctx.fillText("+M", cx, cy - r + 11 * dpr);
    ctx.fillText("-M", cx, cy + r - 4 * dpr);
    ctx.fillText("+S", cx + r - 8 * dpr, cy + 3 * dpr);
    ctx.fillText("-S", cx - r + 8 * dpr, cy + 3 * dpr);
    ctx.fillStyle = "rgba(255, 202, 101, 0.65)";
    ctx.fillText("L", cx - diag + 6 * dpr, cy - diag + 10 * dpr);
    ctx.fillText("R", cx + diag - 6 * dpr, cy - diag + 10 * dpr);

    const m = metrics || {};
    const peak = Number(m.peak_db ?? -60);
    const rms = Number(m.rms_db ?? -60);
    const corr = Math.max(-1, Math.min(1, Number(m.stereo_correlation ?? 0.95)));

    const badge = $("gonioPhaseBadge");
    if (badge) {
      const corrVal = corr.toFixed(2);
      badge.textContent = `${corr >= 0 ? "+" : ""}${corrVal} ${corr > 0.4 ? "OK" : corr > 0 ? "WIDE" : "PHASE!"}`;
      badge.className = `gonio-phase-badge ${corr < 0 ? "phase-danger" : corr < 0.3 ? "phase-wide" : "phase-ok"}`;
    }

    const isActive = peak > -55 || rms > -55;
    gonioPhaseAngle += 0.05;

    ctx.beginPath();
    if (!isActive) {
      const idleR = r * 0.28 + Math.sin(gonioPhaseAngle * 1.5) * (3 * dpr);
      ctx.strokeStyle = "rgba(0, 229, 255, 0.45)";
      ctx.arc(cx, cy, idleR, 0, Math.PI * 2);
      ctx.stroke();
      return;
    }

    const amp = Math.max(0.1, (peak + 60) / 60);
    const widthFactor = (1 - corr) * 0.7;
    const midFactor = (1 + corr) * 0.5;
    const numPoints = 140;

    ctx.strokeStyle = corr < 0 ? "rgba(255, 68, 68, 0.85)" : "rgba(0, 240, 255, 0.85)";
    ctx.lineWidth = Math.max(1, 1.4 * dpr);

    for (let i = 0; i < numPoints; i++) {
      const t = (i / numPoints) * Math.PI * 2;
      const noise1 = Math.sin(t * 7 + gonioPhaseAngle * 2.2);
      const noise2 = Math.cos(t * 11 - gonioPhaseAngle * 1.8);
      const l = Math.sin(t * 3 + gonioPhaseAngle) * 0.6 + noise1 * 0.4;
      const r_sample = Math.sin(t * 3 + gonioPhaseAngle + (1 - corr) * Math.PI * 0.5) * 0.6 + noise2 * 0.4;

      const side = (r_sample - l) * r * amp * (0.8 + widthFactor);
      const mid = -(r_sample + l) * r * amp * (0.8 + midFactor);

      const px = cx + side;
      const py = cy + mid;

      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    }
    ctx.closePath();
    ctx.stroke();

    ctx.fillStyle = "#ffffff";
    ctx.beginPath();
    ctx.arc(cx, cy, 2 * dpr, 0, Math.PI * 2);
    ctx.fill();
  }

  const KNOB_CONFIGS: Record<string, {
    inputControlId: string;
    rotorId: string;
    arcId: string;
    valId: string;
    min: number;
    max: number;
    step: number;
    /** values-anchor-bipolar: punto desde el que crece el arco (p. ej. 0 dB). */
    anchor?: number;
    format: (v: number) => string;
  }> = {
    cellKnobInput: {
      inputControlId: "s-ingain",
      rotorId: "rotorInputGain",
      arcId: "arcInputGain",
      valId: "valInputGain",
      // V6: los rangos del rotor y del <input> nativo tienen que ser el mismo,
      // si no el display miente (el nativo llega a ±24 y el rotor se quedaba
      // en ±12) y el arco se normaliza contra un mínimo que el input no tiene.
      min: -24,
      max: 24,
      step: 0.1,
      // values-anchor-bipolar: control centrado en 0 dB → a 0 el arco está
      // vacío y el centro se lee centro, no "media asta".
      anchor: 0,
      format: (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)} dB`,
    },
    cellKnobComp: {
      inputControlId: "s-thresh",
      rotorId: "rotorCompThresh",
      arcId: "arcCompThresh",
      valId: "valCompThresh",
      min: -60, // V6: alineado con el nativo s-thresh (antes -40)
      max: 0,
      step: 0.5,
      format: (v: number) => `${v.toFixed(1)} dB`,
    },
    cellKnobWidth: {
      inputControlId: "s-width",
      rotorId: "rotorStereoWidth",
      arcId: "arcStereoWidth",
      valId: "valStereoWidth",
      min: 0,
      max: 3,
      step: 0.05,
      format: (v: number) => `${v.toFixed(2)}x`,
    },
    cellKnobDrive: {
      inputControlId: "s-satdrive",
      rotorId: "rotorTubeDrive",
      arcId: "arcTubeDrive",
      valId: "valTubeDrive",
      min: 0,
      max: 1,
      step: 0.01,
      format: (v: number) => `${Math.round(v * 100)}%`,
    },
    cellKnobCeil: {
      inputControlId: "s-ceiling",
      rotorId: "rotorLimiterCeil",
      arcId: "arcLimiterCeil",
      valId: "valLimiterCeil",
      min: 0.5, // V6: alineado con el nativo s-ceiling (antes 0.1 → knob trabado)
      max: 1.0,
      step: 0.01,
      format: (v: number) => {
        const db = 20 * Math.log10(Math.max(0.01, Number(v)));
        return `${db.toFixed(1)} dB`;
      },
    },
  };

  const ARC_CIRCUMFERENCE = 2 * Math.PI * 42;
  const ARC_SPAN_DEG = 270;
  const ARC_TOTAL_LENGTH = (ARC_SPAN_DEG / 360) * ARC_CIRCUMFERENCE;

  function initKnobs(signal: AbortSignal) {
    Object.entries(KNOB_CONFIGS).forEach(([cellId, cfg]) => {
      const cell = $(cellId);
      const rotor = $(cfg.rotorId);
      const arc = $(cfg.arcId);
      const valPill = $(cfg.valId);
      const inputEl = $input(cfg.inputControlId);

      if (!cell || !rotor || !arc || !valPill) return;
      // FIX FINAL 2026-09-27: TS no estrecha tipos dentro de closures.
      // Re-asignamos a const no-null.
      const rotorEl: HTMLElement = rotor;
      const arcEl: HTMLElement = arc;
      const valPillEl: HTMLElement = valPill;

      arcEl.style.strokeDasharray = `${ARC_TOTAL_LENGTH} ${ARC_CIRCUMFERENCE}`;

      function updateKnobDisplay(val: number) {
        const clamped = Math.max(cfg.min, Math.min(cfg.max, Number(val)));
        const norm = (clamped - cfg.min) / (cfg.max - cfg.min);
        const angle = -135 + norm * 270;
        rotorEl.style.transform = `rotate(${angle.toFixed(1)}deg)`;

        // B3 (values-anchor-bipolar): el arco crece desde cfg.anchor y no
        // desde cfg.min — sin esto, a 0 dB el arco del Input Gain quedaba a
        // media asta y el centro no se leía como centro.
        if (cfg.anchor !== undefined) {
          const anchorLen =
            ((cfg.anchor - cfg.min) / (cfg.max - cfg.min)) * ARC_TOTAL_LENGTH;
          const growing = clamped >= cfg.anchor;
          const span = growing
            ? cfg.max - cfg.anchor || 1
            : cfg.anchor - cfg.min || 1;
          const len =
            (Math.abs(clamped - cfg.anchor) / span) *
            (growing ? ARC_TOTAL_LENGTH - anchorLen : anchorLen);
          const start = growing ? anchorLen : anchorLen - len;
          arcEl.style.strokeDasharray = `${len.toFixed(2)} ${ARC_CIRCUMFERENCE}`;
          arcEl.style.strokeDashoffset = `${(-start).toFixed(2)}`;
        } else {
          const offset = ARC_TOTAL_LENGTH * (1 - norm);
          arcEl.style.strokeDashoffset = offset.toFixed(2);
        }

        valPillEl.textContent = cfg.format(clamped);
        rotorEl.setAttribute("aria-valuenow", clamped.toFixed(2));
        // A1 (a11y-accessible-name): la unidad viaja en el anuncio del SR
        // (mismo patrón que reverb.ts) — "0.5 dB", no un "0.5" suelto.
        rotorEl.setAttribute("aria-valuetext", cfg.format(clamped));
        // BUGFIX (a11y): el ARIA estático del markup declaraba rangos que NO
        // coinciden con el dominio real del control (p.ej. rotorInputGain
        // ±12 vs s-ingain ±24; rotorLimiterCeil min 0.1 vs s-ceiling min 0.5)
        // y nadie los volvía a tocar → el SR anunciaba rangos falsos para
        // siempre. Sincronizar min/max con la config real del knob.
        rotorEl.setAttribute("aria-valuemin", String(cfg.min));
        rotorEl.setAttribute("aria-valuemax", String(cfg.max));
      }

      if (inputEl) {
        updateKnobDisplay(Number(inputEl.value));
        inputEl.addEventListener("input", () => updateKnobDisplay(Number(inputEl.value)), { signal });
        inputEl.addEventListener("change", () => updateKnobDisplay(Number(inputEl.value)), { signal });
      }

      let startY = 0;
      let startVal = 0;
      let isDragging = false;

      function onPointerDown(e: PointerEvent) {
        e.preventDefault();
        isDragging = true;
        startY = e.clientY ?? 0;
        startVal = inputEl ? Number(inputEl.value) : (cfg.min + cfg.max) / 2;
        rotorEl.focus();
        rotorEl.classList.add("dragging");
        window.addEventListener("pointermove", onPointerMove, { signal });
        window.addEventListener("pointerup", onPointerUp, { signal });
        window.addEventListener("pointercancel", onPointerUp, { signal });
      }

      function onPointerMove(e: PointerEvent) {
        if (!isDragging) return;
        const currentY = e.clientY ?? 0;
        const deltaY = startY - currentY;
        const sensitivity = (cfg.max - cfg.min) / 160;
        let newVal = startVal + deltaY * sensitivity;
        newVal = Math.max(cfg.min, Math.min(cfg.max, newVal));

        if (inputEl) {
          inputEl.value = String(newVal);
          inputEl.dispatchEvent(new Event("input", { bubbles: true }));
        } else {
          updateKnobDisplay(newVal);
        }
      }

      function onPointerUp() {
        if (!isDragging) return;
        isDragging = false;
        rotorEl.classList.remove("dragging");
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", onPointerUp);
        window.removeEventListener("pointercancel", onPointerUp);
        if (inputEl) {
          inputEl.dispatchEvent(new Event("change", { bubbles: true }));
        }
      }

      rotorEl.addEventListener("pointerdown", onPointerDown, { signal });

      rotorEl.addEventListener(
        "wheel",
        (e: WheelEvent) => {
          e.preventDefault();
          // values-step-fits-range: la rueda usa cfg.step (el mismo paso fino
          // del arrastre) en vez de 2 % del rango; Shift = largeStep ≈ 10 %.
          const dir = e.deltaY < 0 ? 1 : -1;
          const step =
            (e.shiftKey ? (cfg.max - cfg.min) * 0.1 : cfg.step) * dir;
          const current = inputEl ? Number(inputEl.value) : Number(rotorEl.getAttribute("aria-valuenow") || 0);
          const newVal = Math.max(cfg.min, Math.min(cfg.max, current + step));
          if (inputEl) {
            inputEl.value = String(newVal);
            inputEl.dispatchEvent(new Event("input", { bubbles: true }));
            inputEl.dispatchEvent(new Event("change", { bubbles: true }));
          } else {
            updateKnobDisplay(newVal);
          }
        },
        { passive: false, signal }
      );

      rotorEl.addEventListener("keydown", (e: KeyboardEvent) => {
        const isUp = e.key === "ArrowUp" || e.key === "ArrowRight" || e.key === "PageUp";
        const isDown = e.key === "ArrowDown" || e.key === "ArrowLeft" || e.key === "PageDown";
        if (!isUp && !isDown) return;
        e.preventDefault();
        // A2 (values-step-fits-range): la flecha usa cfg.step —el mismo paso
        // fino del arrastre— en vez de 5 % del rango (era 12× más grosero en
        // Input Gain: 1.2 dB por tecla contra 0.1 dB arrastrando). Page Up/Down
        // y Shift+flecha son el largeStep ≈ 10 % del rango. El resultado se
        // aterriza en la grilla de cfg.step para no arrastrar ruido flotante.
        const large = e.key === "PageUp" || e.key === "PageDown" || e.shiftKey;
        const step = large ? (cfg.max - cfg.min) * 0.1 : cfg.step;
        const current = inputEl ? Number(inputEl.value) : isUp ? cfg.min : cfg.max;
        const raw = isUp ? current + step : current - step;
        const decimals = (cfg.step.toString().split(".")[1] || "").length;
        const snapped = Number((Math.round(raw / cfg.step) * cfg.step).toFixed(decimals));
        const newVal = isUp ? Math.min(cfg.max, snapped) : Math.max(cfg.min, snapped);
        if (inputEl) {
          inputEl.value = String(newVal);
          inputEl.dispatchEvent(new Event("input", { bubbles: true }));
          inputEl.dispatchEvent(new Event("change", { bubbles: true }));
        }
      }, { signal });
    });
  }

  function updateTubeFilamentGlow(metrics: MetricsShape | null | undefined) {
    // Hot path (cada frame): lookups cacheados.
    const consoleGlow = cachedEl("consoleFilamentGlow");
    const consoleCorona = cachedEl("consoleFilamentCorona");
    const rackGlow = cachedEl("rackFilamentGlow");
    const rackCorona = cachedEl("rackFilamentCorona");
    const tempStatus = cachedEl("tubeFilamentTemp");

    const driveEl = cachedEl<HTMLInputElement>("s-satdrive");
    const clipDriveEl = cachedEl<HTMLInputElement>("s-clip-drive");
    const driveVal = Math.max(
      Number(driveEl?.value ?? 0),
      Number(clipDriveEl?.value ?? 0) / 24
    );

    const m = metrics || {};
    const peak = Number(m.peak_db ?? -60);
    const audioActivity = Math.max(0, (peak + 48) / 48);

    const totalGlow = Math.min(1.0, 0.35 + driveVal * 0.45 + audioActivity * 0.2);
    const coronaSpread = 8 + totalGlow * 18;

    const glowStyle = `opacity: ${totalGlow.toFixed(2)}; filter: drop-shadow(0 0 ${coronaSpread.toFixed(1)}px #ff6600);`;

    if (consoleGlow) consoleGlow.style.cssText = glowStyle;
    if (consoleCorona) consoleCorona.style.opacity = (totalGlow * 0.8).toFixed(2);
    if (rackGlow) rackGlow.style.cssText = glowStyle;
    if (rackCorona) rackCorona.style.opacity = (totalGlow * 0.8).toFixed(2);

    if (tempStatus) {
      if (driveVal > 0.7) tempStatus.textContent = "HOT · TUBE OVERDRIVE ACTIVE";
      else if (driveVal > 0.2) tempStatus.textContent = "WARM · HARMONIC SATURATION";
      else tempStatus.textContent = "IDLE · CLASS A TRIODE BIAS";
    }
  }

  const VFD_TICKER_MESSAGES = [
    "CALIBRATED MASTER BUS · 64-BIT DUAL PRECISION · READY",
    "TRUE PEAK INTERPOLATION 4X · ZERO CLIP DRIFT",
    "ANALOG MODELING ACTIVE · THERMIONIC VALVE ECC83 ENGAGED",
    "EBU R128 COMPLIANCE ENGINE ACTIVE · BROADCAST SAFE",
    "PHASE CORRELATION OPTIMAL · LOW-END MONO INTEGRITY VERIFIED",
  ];
  let vfdTickerIdx = 0;
  // Module-scope so teardown can clearInterval.
  let vfdTickerTimer: ReturnType<typeof setInterval> | null = null;

  function initVfdStrip() {
    const ticker = $("vfdTicker");
    if (!ticker) return;

    if (vfdTickerTimer) clearInterval(vfdTickerTimer);
    vfdTickerTimer = setInterval(() => {
      vfdTickerIdx = (vfdTickerIdx + 1) % VFD_TICKER_MESSAGES.length;
      ticker.style.opacity = "0.2";
      setTimeout(() => {
        ticker.textContent = VFD_TICKER_MESSAGES[vfdTickerIdx];
        ticker.style.opacity = "1";
      }, 300);
    }, 8000);
  }

  function updateVfdMetrics(metrics: MetricsShape | null | undefined) {
    const m = metrics || {};
    const dyn = cachedEl("vfdDynRange");
    const headroom = cachedEl("vfdHeadroom");
    const sr = cachedEl("vfdSampleRate");
    const stages = cachedEl("vfdStages");

    if (dyn) {
      const peak = Number(m.peak_db ?? 0);
      const lufs = Number(m.lufs_integrated ?? m.lufs ?? -14);
      const dr = Math.max(0, Math.abs(lufs - peak));
      dyn.textContent = `${dr.toFixed(1)} LU`;
    }

    if (headroom) {
      const tp = Number(m.true_peak_db ?? -0.1);
      const diff = 0 - tp;
      headroom.textContent = `${diff >= 0 ? "+" : ""}${diff.toFixed(1)} dB`;
    }

    const file = lgmdm().state?.selectedFile;
    if (sr && file) {
      const fileSr = Number((file as { sampleRate?: unknown }).sampleRate);
      sr.textContent = Number.isFinite(fileSr) && fileSr > 0 ? `${(fileSr / 1000).toFixed(1)} kHz` : "48.0 kHz";
    }

    if (stages) {
      const activeCount = 16 - Object.values(lgmdm().console?.getChainOverrides?.() || {}).filter(Boolean).length;
      stages.textContent = `${activeCount}/16 ON`;
    }
  }

  function initSignalFlowRibbon(signal: AbortSignal) {
    const ribbon = $("dspSignalFlow");
    if (!ribbon) return;

    ribbon.querySelectorAll<HTMLElement>(".dsp-node").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pane = btn.dataset.pane;
        const stageNum = btn.dataset.stage;

        if (pane) {
          const tab = document.querySelector<HTMLElement>(`.sidebar-tab[data-pane="${pane}"]`);
          if (tab) tab.click();
        }

        if (stageNum && stageNum !== "in") {
          const card =
            document.querySelector<HTMLElement>(`.lg-stage-card[data-stage="${stageNum}"]`) ||
            document.querySelector<HTMLElement>(`[data-stage="${stageNum}"]`);
          if (card) {
            card.scrollIntoView({ behavior: "smooth", block: "center" });
            card.classList.add("pulse-highlight");
            setTimeout(() => card.classList.remove("pulse-highlight"), 1200);
          }
        }
      }, { signal });
    });
  }

  function updateMsHeatmap(metrics: MetricsShape | null | undefined) {
    const m = metrics || {};
    const corr = Math.max(-1, Math.min(1, Number(m.stereo_correlation ?? 0.95)));
    const badge = cachedEl("heatmapCorrBadge");
    if (badge) {
      badge.textContent = corr < 0 ? "OUT OF PHASE!" : corr < 0.4 ? "DIFFUSE WIDE" : "MONO-SAFE";
      badge.className = `heatmap-badge ${corr < 0 ? "danger" : corr < 0.4 ? "wide" : "safe"}`;
    }

    const wLow = Number(cachedEl<HTMLInputElement>("s-mb-sw-low")?.value ?? 0.9);
    const wMid = Number(cachedEl<HTMLInputElement>("s-mb-sw-mid")?.value ?? 1.2);
    const wHigh = Number(cachedEl<HTMLInputElement>("s-mb-sw-high")?.value ?? 1.5);

    const statLow = cachedEl("msStatLowMid");
    const statMid = cachedEl("msStatHighMid");
    const statAir = cachedEl("msStatAir");

    if (statLow) statLow.textContent = `${wLow.toFixed(2)}x SPREAD`;
    if (statMid) statMid.textContent = `${wMid.toFixed(2)}x SPREAD`;
    if (statAir) statAir.textContent = `${wHigh.toFixed(2)}x DIFFUSE`;

    const elLow = cachedEl("hmSpreadLowMid");
    const elMid = cachedEl("hmSpreadHighMid");
    const elAir = cachedEl("hmSpreadAir");

    if (elLow) elLow.style.transform = `scale(${Math.max(0.5, Math.min(2.0, wLow))}, 1)`;
    if (elMid) elMid.style.transform = `scale(${Math.max(0.5, Math.min(2.5, wMid))}, 1)`;
    if (elAir) elAir.style.transform = `scale(${Math.max(0.5, Math.min(3.0, wHigh))}, 1)`;
  }

  let _audioElCache: HTMLAudioElement | null = null;

  function isAudioPlaying() {
    // FIX: use the dedicated audio elements instead of `document.querySelector("audio")`
    // which could match an unrelated <audio> (login page, tutorial, etc.).
    // Hot path: cachear el nodo y refrescar solo si salió del DOM.
    if (!_audioElCache || !_audioElCache.isConnected) {
      _audioElCache =
        document.querySelector<HTMLAudioElement>('#previewAudioWrap audio[data-preview-ready="true"]')
        || document.querySelector<HTMLAudioElement>('#previewAudioWrap audio')
        || document.querySelector<HTMLAudioElement>('#mxrServerPreviewAudio');
    }
    const audio = _audioElCache;
    if (audio && !audio.paused && audio.currentTime > 0) return true;
    const pb = cachedEl("consolePlayBtn");
    if (pb && (pb.getAttribute("aria-pressed") === "true" || pb.classList.contains("playing"))) return true;
    if (lgmdm().console?.isPlaying?.()) return true;
    return false;
  }

  function updateTapeDeck() {
    const deck = $("tapeDeckViewport");
    const statusText = $("tapeStatusText");
    if (!deck) return;

    const playing = isAudioPlaying();
    if (playing) {
      if (!deck.classList.contains("playing")) {
        deck.classList.add("playing");
      }
      if (statusText && statusText.textContent !== "TAPE ROLLING · 30 IPS · NAB") {
        statusText.textContent = "TAPE ROLLING · 30 IPS · NAB";
        statusText.style.color = "#00f0ff";
      }
    } else {
      if (deck.classList.contains("playing")) {
        deck.classList.remove("playing");
      }
      if (statusText && statusText.textContent !== "TAPE STOPPED") {
        statusText.textContent = "TAPE STOPPED";
        statusText.style.color = "#f97316";
      }
    }
  }

  function initTapeDeck(signal: AbortSignal) {
    const deck = $("tapeDeckViewport");
    if (!deck) return;
    deck.style.cursor = "pointer";
    deck.addEventListener("click", () => {
      const playBtn = $("consolePlayBtn");
      if (playBtn) playBtn.click();
    }, { signal });
  }

  let activeSpecView: "2d" | "3d" = "2d";
  // CC-1: ring buffer of pre-allocated slices replaces the unshift/pop rolling
  // history — eliminates per-frame Float32Array alloc + O(n) unshift + GC of
  // discarded slices. Slots are fully overwritten on every write, so no
  // stale data leaks between writes.
  const WATERFALL_SLICES = 30;
  const WATERFALL_BINS = 64;
  const waterfallRing: Float32Array[] = new Array(WATERFALL_SLICES);
  for (let i = 0; i < WATERFALL_SLICES; i++) waterfallRing[i] = new Float32Array(WATERFALL_BINS);
  let waterfallWriteIdx = 0;
  let waterfallCount = 0;
  let waterfallFrameCounter = 0;
  // CC-1: reused Uint8Array for getByteFrequencyData (mirrors the length-guarded
  // reuse in master-console.ts:251-252 and premium-suite.ts:1448). Typed as
  // Uint8Array<ArrayBuffer> because getByteFrequencyData requires an
  // ArrayBuffer-backed view (not SharedArrayBuffer) under TS 5.9's typed-array
  // generics.
  let _waterfallFreqData: Uint8Array<ArrayBuffer> | null = null;

  function initWaterfallSpectrogram(signal: AbortSignal) {
    const btn2d = $button("btnSpec2d");
    const btn3d = $button("btnSpec3d");
    const spec2d = $("lgmdmConsoleSpectrum");
    const spec3d = $canvas("lgmdmWaterfallCanvas");

    if (!btn2d || !btn3d || !spec3d) return;
    // FIX FINAL 2026-09-27: TS no estrecha tipos dentro de closures (setSpecView).
    const btn2dEl: HTMLButtonElement = btn2d;
    const btn3dEl: HTMLButtonElement = btn3d;
    const spec3dEl: HTMLCanvasElement = spec3d;

    function setSpecView(view: "2d" | "3d") {
      activeSpecView = view;
      btn2dEl.classList.toggle("active", view === "2d");
      btn3dEl.classList.toggle("active", view === "3d");

      if (view === "2d") {
        spec3dEl.style.display = "none";
        if (spec2d) spec2d.style.display = "block";
      } else {
        if (spec2d) spec2d.style.display = "none";
        spec3dEl.style.display = "block";
      }
    }

    btn2dEl.addEventListener("click", () => setSpecView("2d"), { signal });
    btn3dEl.addEventListener("click", () => setSpecView("3d"), { signal });
  }

  // Batch de medidas por frame (mismo patrón que master-console): el tick
  // lee los rects antes de dibujar; fuera del tick mide en vivo una vez.
  let frameRects: Map<string, { width: number; height: number }> | null = null;
  let idleDrawn = false;
  function measureRect(canvas: HTMLCanvasElement, id: string): { width: number; height: number } {
    const cached = frameRects?.get(id);
    if (cached) return cached;
    const r = canvas.getBoundingClientRect();
    return { width: r.width, height: r.height };
  }

  function drawWaterfallSpectrogram(metrics: MetricsShape | null | undefined) {
    if (activeSpecView !== "3d") return;
    const canvas = $canvas("lgmdmWaterfallCanvas");
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    if (!ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = measureRect(canvas, 'lgmdmWaterfallCanvas');
    const { width: w, height: h } = fitCanvas(canvas, rect.width || 800, rect.height || 200, dpr, 'none');

    const m = metrics || {};
    const peak = Number(m.peak_db ?? -60);
    const isPlaying = isAudioPlaying() || peak > -50;

    // (The early `if (activeSpecView !== "3d") return;` above already guards
    // this code path, so waterfall slices only accumulate when 3D is visible.)

    waterfallFrameCounter++;
    if (waterfallFrameCounter % 2 === 0) {
      // CC-1: reuse a pre-allocated ring slot instead of `new Float32Array`.
      const slice = waterfallRing[waterfallWriteIdx];
      const tap = audioTap.ensure();
      const analyser = tap?.analyserWaterfall ?? null;
      let hasRealData = false;

      if (analyser && isPlaying) {
        try {
          // CC-1: length-guarded reuse (mirrors master-console.ts:251-252).
          const binCount = analyser.frequencyBinCount;
          if (!_waterfallFreqData || _waterfallFreqData.length !== binCount) {
            _waterfallFreqData = new Uint8Array(binCount);
          }
          const freqData = _waterfallFreqData;
          analyser.getByteFrequencyData(freqData);
          if (freqData.length > 0) {
            const step = Math.max(1, Math.floor(freqData.length / WATERFALL_BINS));
            for (let b = 0; b < WATERFALL_BINS; b++) {
              // FIX (informe DSP agente 3): MÁX por grupo de bins en vez de
              // nearest-neighbor. Antes `freqData[b*step]` tomaba 1 de cada
              // ~16 bins e ignoraba la energía de los 15 restantes → una
              // resonancia aguda que caía entre los bins muestreados
              // desaparecía del heatmap (agujeros que se movían con el
              // contenido). El máx preserva picos: ningún bin "brilla" menos
              // que antes, sólo aparecen los que se perdían.
              const lo = b * step;
              const hi = Math.min(freqData.length, lo + step);
              let mx = 0;
              for (let i = lo; i < hi; i++) {
                const v = freqData[i];
                if (v > mx) mx = v;
              }
              slice[b] = mx / 255;
            }
            hasRealData = true;
          }
        } catch (_) {}
      }

      if (!hasRealData) {
        const time = performance.now() * 0.003;
        const amp = isPlaying ? Math.max(0.18, (peak + 60) / 60) : 0.06;
        for (let b = 0; b < WATERFALL_BINS; b++) {
          const normFreq = b / WATERFALL_BINS;
          const pinkSlope = Math.pow(1 - normFreq, 0.65);
          const ripple1 = Math.sin(normFreq * 14 + time * 1.6) * 0.18;
          const ripple2 = Math.cos(normFreq * 26 - time * 2.1) * 0.14;
          const noise = Math.sin(b * 31 + time) * 0.08;
          slice[b] = Math.max(0.02, Math.min(1.0, (pinkSlope * 0.6 + ripple1 + ripple2 + noise + 0.1) * amp));
        }
      }

      waterfallWriteIdx = (waterfallWriteIdx + 1) % WATERFALL_SLICES;
      if (waterfallCount < WATERFALL_SLICES) waterfallCount++;
    }

    ctx.fillStyle = "#04060d";
    ctx.fillRect(0, 0, w, h);

    ctx.strokeStyle = "rgba(0, 229, 255, 0.08)";
    ctx.lineWidth = 1;
    for (let g = 0; g <= 4; g++) {
      const xRatio = g / 4;
      const xTop = w * 0.2 + xRatio * w * 0.6;
      const xBottom = w * 0.05 + xRatio * w * 0.9;
      ctx.beginPath();
      ctx.moveTo(xTop, 18 * dpr);
      ctx.lineTo(xBottom, h - 14 * dpr);
      ctx.stroke();
    }

    // Render slices back-to-front for realistic depth occlusion.
    // CC-1: iterate the ring buffer from oldest (k=waterfallCount-1) to newest
    // (k=0); zNorm maps k to depth exactly as the old linear index did (oldest
    // k=WATERFALL_SLICES-1 -> zNorm=1 far back, newest k=0 -> zNorm=0 front).
    for (let k = waterfallCount - 1; k >= 0; k--) {
      const slice = waterfallRing[(waterfallWriteIdx - 1 - k + WATERFALL_SLICES) % WATERFALL_SLICES];
      const zNorm = k / (WATERFALL_SLICES - 1 || 1);

      const yBase = (18 + (1 - zNorm) * 135) * dpr;
      const widthScale = 0.62 + (1 - zNorm) * 0.38;
      const startX = ((1 - widthScale) * 0.5) * w;
      const availableW = w * widthScale;
      const heightScale = (45 + (1 - zNorm) * 35) * dpr;

      ctx.beginPath();
      ctx.moveTo(startX, yBase);

      for (let b = 0; b < WATERFALL_BINS; b++) {
        const bx = startX + (b / (WATERFALL_BINS - 1)) * availableW;
        const val = slice[b];
        const by = yBase - val * heightScale;
        ctx.lineTo(bx, by);
      }

      ctx.lineTo(startX + availableW, yBase);
      ctx.closePath();

      ctx.fillStyle = "#070b14";
      ctx.fill();

      const alpha = 0.35 + (1 - zNorm) * 0.65;
      const strokeGrad = ctx.createLinearGradient(startX, yBase, startX + availableW, yBase);
      strokeGrad.addColorStop(0.0, `rgba(56, 189, 248, ${alpha})`);
      strokeGrad.addColorStop(0.3, `rgba(0, 240, 255, ${alpha})`);
      strokeGrad.addColorStop(0.65, `rgba(234, 179, 8, ${alpha})`);
      strokeGrad.addColorStop(1.0, `rgba(236, 72, 153, ${alpha})`);
      ctx.strokeStyle = strokeGrad;
      ctx.lineWidth = Math.max(1, (1.8 - zNorm * 0.8) * dpr);
      ctx.stroke();
    }

    ctx.font = `${Math.round(10 * dpr)}px monospace`;
    ctx.fillStyle = "rgba(0, 229, 255, 0.45)";
    ctx.fillText("3D TOPOGRAPHICAL WATERFALL · 30 SLICES", 10 * dpr, 14 * dpr);
  }

  const MARCONI_STEPS = [
    { val: 30, deg: -90 },
    { val: 60, deg: -45 },
    { val: 100, deg: 0 },
    { val: 150, deg: 45 },
    { val: 250, deg: 90 },
  ];

  function initMarconiSwitch(signal: AbortSignal) {
    const pointer = $("marconiShelfFreq");
    const valPill = $("marconiShelfVal");
    const inputEl = $input("s-lowshelf-freq");
    if (!pointer || !valPill) return;
    // FIX FINAL 2026-09-27: TS no estrecha tipos dentro de closures (setStep).
    const pointerEl: HTMLElement = pointer;
    const valPillEl: HTMLElement = valPill;

    let currentVal = 100;
    if (inputEl) {
      const v = Number(inputEl.value);
      if (Number.isFinite(v) && v > 0) currentVal = v;
    }

    function setStep(val: number, triggerChange: boolean) {
      const step =
        MARCONI_STEPS.find((s) => s.val === val) ||
        MARCONI_STEPS.reduce((prev, curr) =>
          Math.abs(curr.val - val) < Math.abs(prev.val - val) ? curr : prev
        );

      currentVal = step.val;
      pointerEl.style.transform = `rotate(${step.deg}deg)`;
      pointerEl.setAttribute("aria-valuenow", String(step.val));
      // A1 (a11y-accessible-name): unidad en el valor anunciado.
      pointerEl.setAttribute("aria-valuetext", `${step.val} Hz`);
      valPillEl.textContent = `${step.val} Hz`;

      if (inputEl && (triggerChange || Number(inputEl.value) !== step.val)) {
        inputEl.value = String(step.val);
        inputEl.dispatchEvent(new Event("input", { bubbles: true }));
        if (triggerChange) inputEl.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }

    setStep(currentVal, false);

    document.querySelectorAll<HTMLElement>(".step-tick").forEach((tick) => {
      tick.style.cursor = "pointer";
      tick.style.pointerEvents = "auto";
      tick.addEventListener("click", (e: Event) => {
        e.stopPropagation();
        const v = Number(tick.dataset.val);
        if (v) setStep(v, true);
      }, { signal });
    });

    pointerEl.addEventListener("click", () => {
      const idx = MARCONI_STEPS.findIndex((s) => s.val === currentVal);
      const nextIdx = (idx + 1) % MARCONI_STEPS.length;
      setStep(MARCONI_STEPS[nextIdx].val, true);
    }, { signal });

    pointerEl.addEventListener(
      "wheel",
      (e: WheelEvent) => {
        e.preventDefault();
        const idx = MARCONI_STEPS.findIndex((s) => s.val === currentVal);
        const delta = e.deltaY < 0 ? 1 : -1;
        const nextIdx = Math.max(0, Math.min(MARCONI_STEPS.length - 1, idx + delta));
        setStep(MARCONI_STEPS[nextIdx].val, true);
      },
      { passive: false, signal }
    );

    pointer.addEventListener("keydown", (e) => {
      const idx = MARCONI_STEPS.findIndex((s) => s.val === currentVal);
      if (e.key === "ArrowUp" || e.key === "ArrowRight") {
        e.preventDefault();
        const nextIdx = Math.min(MARCONI_STEPS.length - 1, idx + 1);
        setStep(MARCONI_STEPS[nextIdx].val, true);
      } else if (e.key === "ArrowDown" || e.key === "ArrowLeft") {
        e.preventDefault();
        const nextIdx = Math.max(0, idx - 1);
        setStep(MARCONI_STEPS[nextIdx].val, true);
      }
    }, { signal });

    if (inputEl) {
      inputEl.addEventListener("input", () => {
        const v = Number(inputEl.value);
        if (Number.isFinite(v)) setStep(v, false);
      }, { signal });
    }
  }

  let sphereRotY = 0;

  function drawVectorsphere(metrics: MetricsShape | null | undefined) {
    if (activeMeterView !== "sphere") return;
    const canvas = $canvas("lgmdmVectorsphereCanvas");
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const { width: w, height: h } = fitCanvas(canvas, 220, 220, dpr, 'none');

    ctx.fillStyle = "rgba(4, 8, 16, 0.32)";
    ctx.fillRect(0, 0, w, h);

    const cx = w / 2;
    const cy = h / 2;

    const m = metrics || {};
    const peak = Number(m.peak_db ?? -60);
    const corr = Math.max(-1, Math.min(1, Number(m.stereo_correlation ?? 0.95)));
    const widthEl = $input("s-width");
    const stereoWidth = Number(widthEl?.value ?? 1.2);

    const badge = $("sphereWidthBadge");
    if (badge) {
      badge.textContent = `STEREO ${stereoWidth.toFixed(2)}x · CORR ${corr >= 0 ? "+" : ""}${corr.toFixed(2)}`;
    }

    const amp = Math.max(0.1, (peak + 60) / 60);
    const baseR = (75 * dpr) * (0.85 + amp * 0.25);

    const scaleX = (1 - corr * 0.45) * (stereoWidth * 0.7 + 0.3);
    const scaleY = (1 + corr * 0.25);
    const scaleZ = 1.0;

    sphereRotY += 0.02;
    const tiltX = 0.32;
    const cosTilt = Math.cos(tiltX);
    const sinTilt = Math.sin(tiltX);
    const cosY = Math.cos(sphereRotY);
    const sinY = Math.sin(sphereRotY);

    // FIX ALLOC: un único objeto reutilizado por frame en vez de ~550
    // literales {x,y,z,factor} por frame (7 lat×37 + 8×33 + 24 partículas).
    const projected = { x: 0, y: 0, z: 0, factor: 1 };
    function project3d(x: number, y: number, z: number): { x: number; y: number; z: number; factor: number } {
      const sx = x * scaleX;
      const sy = y * scaleY;
      const sz = z * scaleZ;

      const rx = sx * cosY + sz * sinY;
      const rz = -sx * sinY + sz * cosY;

      const py = sy * cosTilt - rz * sinTilt;
      const pz = sy * sinTilt + rz * cosTilt;

      const fov = 260 * dpr;
      const factor = fov / (fov + pz);
      projected.x = cx + rx * factor;
      projected.y = cy + py * factor;
      projected.z = pz;
      projected.factor = factor;
      return projected;
    }

    const latAngles = [-60, -35, -15, 0, 15, 35, 60];
    latAngles.forEach((latDeg) => {
      const latRad = (latDeg * Math.PI) / 180;
      const ringR = Math.cos(latRad) * baseR;
      const ringY = Math.sin(latRad) * baseR;
      const isEquator = latDeg === 0;

      ctx.beginPath();
      const numPts = 36;
      for (let p = 0; p <= numPts; p++) {
        const phi = (p / numPts) * Math.PI * 2;
        const px = Math.cos(phi) * ringR;
        const pz = Math.sin(phi) * ringR;
        const proj = project3d(px, ringY, pz);
        if (p === 0) ctx.moveTo(proj.x, proj.y);
        else ctx.lineTo(proj.x, proj.y);
      }

      if (isEquator) {
        ctx.strokeStyle = "rgba(0, 240, 255, 0.75)";
        ctx.lineWidth = Math.max(1, 1.8 * dpr);
      } else {
        ctx.strokeStyle = "rgba(168, 85, 247, 0.35)";
        ctx.lineWidth = 1;
      }
      ctx.stroke();
    });

    const numMeridians = 8;
    for (let mIdx = 0; mIdx < numMeridians; mIdx++) {
      const phi = (mIdx / numMeridians) * Math.PI;
      ctx.beginPath();
      const numPts = 32;
      for (let p = 0; p <= numPts; p++) {
        const lat = -Math.PI / 2 + (p / numPts) * Math.PI;
        const px = Math.cos(lat) * Math.sin(phi) * baseR;
        const py = Math.sin(lat) * baseR;
        const pz = Math.cos(lat) * Math.cos(phi) * baseR;
        const proj = project3d(px, py, pz);
        if (p === 0) ctx.moveTo(proj.x, proj.y);
        else ctx.lineTo(proj.x, proj.y);
      }
      ctx.strokeStyle = "rgba(168, 85, 247, 0.28)";
      ctx.lineWidth = 1;
      ctx.stroke();
    }

    ctx.fillStyle = corr < 0 ? "#ef4444" : "#00f0ff";
    const numParticles = 24;
    for (let i = 0; i < numParticles; i++) {
      const angle = (i / numParticles) * Math.PI * 2 + sphereRotY * 1.5;
      const dist = (Math.sin(angle * 3 + sphereRotY) * 0.4 + 0.6) * baseR * 0.45 * amp;
      const pX = Math.cos(angle) * dist;
      const pY = Math.sin(angle * 2) * dist * 0.5;
      const pZ = Math.sin(angle) * dist;
      const proj = project3d(pX, pY, pZ);

      ctx.beginPath();
      ctx.arc(proj.x, proj.y, Math.max(1, 1.6 * dpr * proj.factor), 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // U-3: reusable arrays for drawEqCurve — zero per-call allocs on the
  // slider-drag hot path (input events). Element fields are mutated in place
  // each call; the array shells are retained across calls.
  const _eqCurvePoints: Array<{ x: number; y: number }> = [];
  for (let i = 0; i <= 180; i++) _eqCurvePoints.push({ x: 0, y: 0 });
  const _eqBells = [
    { f: 0, g: 0, q: 0 },
    { f: 0, g: 0, q: 0 },
    { f: 0, g: 0, q: 0 },
  ];
  const _eqNodes = [
    { name: "B1", f: 0, g: 0, color: "#38bdf8" },
    { name: "B3", f: 0, g: 0, color: "#a855f7" },
    { name: "B6", f: 0, g: 0, color: "#ec4899" },
  ];

  function drawEqCurve() {
    const canvas = $canvas("lgmdmEqCurveCanvas");
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = measureRect(canvas, 'lgmdmEqCurveCanvas');
    const { width: w, height: h } = fitCanvas(canvas, rect.width || 600, rect.height || 160, dpr, 'none');

    ctx.fillStyle = "#04060c";
    ctx.fillRect(0, 0, w, h);

    const minFreq = 20;
    const maxFreq = 20000;
    const logMin = Math.log10(minFreq);
    const logMax = Math.log10(maxFreq);

    function freqToX(f: number): number {
      const norm = (Math.log10(Math.max(minFreq, f)) - logMin) / (logMax - logMin);
      return norm * w;
    }

    const minDb = -18;
    const maxDb = 15;
    const zeroY = h * (maxDb / (maxDb - minDb));

    function dbToY(db: number): number {
      const norm = (db - minDb) / (maxDb - minDb);
      return h - norm * h;
    }

    const gridFreqs = [50, 100, 250, 500, 1000, 2500, 5000, 10000];
    ctx.strokeStyle = "rgba(255, 255, 255, 0.05)";
    ctx.lineWidth = 1;
    gridFreqs.forEach((f) => {
      const gx = freqToX(f);
      ctx.beginPath();
      ctx.moveTo(gx, 0);
      ctx.lineTo(gx, h);
      ctx.stroke();
    });

    ctx.strokeStyle = "rgba(0, 240, 255, 0.22)";
    ctx.beginPath();
    ctx.moveTo(0, zeroY);
    ctx.lineTo(w, zeroY);
    ctx.stroke();

    const hpCutoff = Number($input("s-hp")?.value ?? 30);
    const lowShelfGain = Number($input("s-lowshelf")?.value ?? 0);
    const lowShelfFreq = Number($input("s-lowshelf-freq")?.value ?? 100);

    const b1Gain = Number($input("s-eq1gain")?.value ?? 0);
    const b1Freq = Number($input("s-eq1freq")?.value ?? 100);
    const b1Q = Number($input("s-eq1q")?.value ?? 1.0);

    const b3Gain = Number($input("s-eq3gain")?.value ?? 0);
    const b3Freq = Number($input("s-eq3freq")?.value ?? 1000);
    const b3Q = Number($input("s-eq3q")?.value ?? 1.2);

    const b6Gain = Number($input("s-eq6gain")?.value ?? 0);
    const b6Freq = Number($input("s-eq6freq")?.value ?? 12000);
    const b6Q = Number($input("s-eq6q")?.value ?? 0.8);

    const airGain = Number($input("s-air")?.value ?? 0);

    const dbVal1 = $("dynBellVal1");
    const dbVal3 = $("dynBellVal3");
    const dbVal6 = $("dynBellVal6");
    if (dbVal1) dbVal1.textContent = `${b1Gain >= 0 ? "+" : ""}${b1Gain.toFixed(1)} dB`;
    if (dbVal3) dbVal3.textContent = `${b3Gain >= 0 ? "+" : ""}${b3Gain.toFixed(1)} dB`;
    if (dbVal6) dbVal6.textContent = `${b6Gain >= 0 ? "+" : ""}${b6Gain.toFixed(1)} dB`;

    const numPoints = 180;
    _eqCurvePoints.length = numPoints + 1;
    // U-3: populate shared bell fields once (values come from sliders and are
    // constant across the 181-point loop — previously re-created 181×/call).
    _eqBells[0].f = b1Freq; _eqBells[0].g = b1Gain; _eqBells[0].q = b1Q;
    _eqBells[1].f = b3Freq; _eqBells[1].g = b3Gain; _eqBells[1].q = b3Q;
    _eqBells[2].f = b6Freq; _eqBells[2].g = b6Gain; _eqBells[2].q = b6Q;

    for (let i = 0; i <= numPoints; i++) {
      const norm = i / numPoints;
      const freq = Math.pow(10, logMin + norm * (logMax - logMin));
      let totalDb = 0;

      if (freq < hpCutoff) {
        const octaves = Math.log2(hpCutoff / Math.max(1, freq));
        totalDb -= octaves * 24;
      }

      if (lowShelfGain !== 0) {
        const shelfRatio = 1 / (1 + Math.pow(freq / lowShelfFreq, 2));
        totalDb += lowShelfGain * shelfRatio;
      }

      _eqBells.forEach(({ f, g, q }) => {
        if (g === 0) return;
        const bw = Math.max(0.1, 1 / (q * 1.5));
        const diff = Math.log(freq / f);
        totalDb += g * Math.exp(-(diff * diff) / (2 * bw * bw));
      });

      if (airGain !== 0) {
        const airRatio = 1 / (1 + Math.pow(16000 / freq, 2));
        totalDb += airGain * airRatio;
      }

      const cx = freqToX(freq);
      const cy = dbToY(Math.max(-28, Math.min(20, totalDb)));
      // FIX ALLOC: mutar el punto preasignado en vez de push({x,y}).
      _eqCurvePoints[i].x = cx;
      _eqCurvePoints[i].y = cy;
    }

    ctx.beginPath();
    ctx.moveTo(_eqCurvePoints[0].x, zeroY);
    _eqCurvePoints.forEach((p) => ctx.lineTo(p.x, p.y));
    ctx.lineTo(_eqCurvePoints[_eqCurvePoints.length - 1].x, zeroY);
    ctx.closePath();

    const fillGrad = ctx.createLinearGradient(0, 0, 0, h);
    fillGrad.addColorStop(0, "rgba(0, 240, 255, 0.22)");
    fillGrad.addColorStop(0.5, "rgba(0, 240, 255, 0.08)");
    fillGrad.addColorStop(1, "rgba(0, 240, 255, 0)");
    ctx.fillStyle = fillGrad;
    ctx.fill();

    ctx.beginPath();
    _eqCurvePoints.forEach((p, idx) => {
      if (idx === 0) ctx.moveTo(p.x, p.y);
      else ctx.lineTo(p.x, p.y);
    });
    ctx.strokeStyle = "#00f0ff";
    ctx.lineWidth = Math.max(1.5, 2.2 * dpr);
    ctx.stroke();

    // U-3: populate shared nodes fields then iterate the pre-allocated array.
    _eqNodes[0].f = b1Freq; _eqNodes[0].g = b1Gain;
    _eqNodes[1].f = b3Freq; _eqNodes[1].g = b3Gain;
    _eqNodes[2].f = b6Freq; _eqNodes[2].g = b6Gain;

    _eqNodes.forEach((nd) => {
      const nx = freqToX(nd.f);
      const ny = dbToY(nd.g);

      ctx.fillStyle = nd.color;
      ctx.beginPath();
      ctx.arc(nx, ny, 5 * dpr, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.arc(nx, ny, 2 * dpr, 0, Math.PI * 2);
      ctx.fill();
    });
  }

  function initEqCurve(signal: AbortSignal) {
    const canvas = $canvas("lgmdmEqCurveCanvas");
    if (!canvas) return;

    const eqControls = [
      "s-hp",
      "s-lowshelf",
      "s-lowshelf-freq",
      "s-eq1gain",
      "s-eq1freq",
      "s-eq1q",
      "s-eq3gain",
      "s-eq3freq",
      "s-eq3q",
      "s-eq6gain",
      "s-eq6freq",
      "s-eq6q",
      "s-air",
    ];

    eqControls.forEach((id) => {
      const el = $(id);
      if (el) {
        el.addEventListener("input", drawEqCurve, { signal });
        el.addEventListener("change", drawEqCurve, { signal });
      }
    });

    drawEqCurve();
  }

  function initAircraftSafetySwitches(signal: AbortSignal) {
    const coverClipper = $("safetyCoverClipper");
    const leverClipper = $("safetyLeverClipper");
    const ledClipper = $("safetyLedClipper");
    const statusClipper = $("safetyStatusClipper");
    const clipModeSelect = $select("s-clip-mode");

    let clipperArmed = false;

    function updateClipperVisuals() {
      leverClipper?.classList.toggle("active", clipperArmed);
      leverClipper?.setAttribute("aria-checked", String(clipperArmed));
      ledClipper?.classList.toggle("active", clipperArmed);
      if (statusClipper) {
        if (!coverClipper?.classList.contains("open")) {
          statusClipper.textContent = "COVER LOCKED · TRANSPARENT SOFT CLIP";
        } else if (clipperArmed) {
          statusClipper.textContent = "ARMED · HARD CLIP BRICKWALL ACTIVE";
        } else {
          statusClipper.textContent = "COVER OPEN · TRANSPARENT SOFT CLIP";
        }
      }
    }

    if (coverClipper && leverClipper) {
      coverClipper.addEventListener("click", () => {
        const isOpen = coverClipper.classList.toggle("open");
        if (!isOpen && clipperArmed) {
          clipperArmed = false;
          if (clipModeSelect) {
            clipModeSelect.value = "soft";
            clipModeSelect.dispatchEvent(new Event("change", { bubbles: true }));
          }
        }
        updateClipperVisuals();
      }, { signal });

      leverClipper.addEventListener("click", () => {
        if (!coverClipper.classList.contains("open")) {
          coverClipper.style.transform = "perspective(300px) rotateX(10deg)";
          setTimeout(() => {
            coverClipper.style.transform = "";
          }, 150);
          return;
        }

        clipperArmed = !clipperArmed;
        if (clipModeSelect) {
          clipModeSelect.value = clipperArmed ? "hard" : "soft";
          clipModeSelect.dispatchEvent(new Event("change", { bubbles: true }));
        }
        updateClipperVisuals();
      }, { signal });

      if (clipModeSelect) {
        clipModeSelect.addEventListener("change", () => {
          clipperArmed = clipModeSelect.value === "hard";
          if (clipperArmed && !coverClipper.classList.contains("open")) {
            coverClipper.classList.add("open");
          }
          updateClipperVisuals();
        }, { signal });
      }
    }

    const coverMaster = $("safetyCoverMaster");
    const leverMaster = $("safetyLeverMaster");
    const ledMaster = $("safetyLedMaster");
    let masterArmed = false;

    if (coverMaster && leverMaster) {
      coverMaster.addEventListener("click", () => {
        const isOpen = coverMaster.classList.toggle("open");
        if (!isOpen && masterArmed) {
          masterArmed = false;
          leverMaster.classList.remove("active");
          ledMaster?.classList.remove("active");
        }
      }, { signal });

      leverMaster.addEventListener("click", () => {
        if (!coverMaster.classList.contains("open")) {
          coverMaster.style.transform = "perspective(300px) rotateX(10deg)";
          setTimeout(() => {
            coverMaster.style.transform = "";
          }, 150);
          return;
        }
        masterArmed = !masterArmed;
        leverMaster.classList.toggle("active", masterArmed);
        ledMaster?.classList.toggle("active", masterArmed);
      }, { signal });
    }

    // BUGFIX (a11y): levers (`role="switch"` focusables) y cubre-tapas eran
    // click-only — Enter/Espacio sobre un div no sintetiza click, así que los
    // interruptores de seguridad eran inoperables por teclado (y sin poder
    // abrir la cubierta, la palanca quedaba bloqueada para el teclado).
    for (const el of [coverClipper, coverMaster, leverClipper, leverMaster]) {
      if (!el) continue;
      el.addEventListener("keydown", (e: KeyboardEvent) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          el.click();
        }
      }, { signal });
    }
  }

  function updateThdMatrix(metrics: MetricsShape | null | undefined) {
    const card = cachedEl("thdHarmonicMatrix");
    if (!card) return;

    const driveEl = cachedEl<HTMLInputElement>("s-satdrive");
    const clipDriveEl = cachedEl<HTMLInputElement>("s-clip-drive");
    const clipMode = cachedEl<HTMLInputElement>("s-clip-mode")?.value || "soft";

    const drive = Number(driveEl?.value ?? 0.2);
    const clipDrive = Number(clipDriveEl?.value ?? 0);
    const isHard = clipMode === "hard";

    const m = metrics || {};
    const peak = Number(m.peak_db ?? -60);
    const signalAmp = Math.max(0, (peak + 50) / 50);

    const h2 = Math.min(96, Math.max(8, 12 + drive * 65 + signalAmp * 15));
    const db2 = -60 + (h2 / 100) * 44;

    const h3 = Math.min(92, Math.max(6, 8 + (clipDrive / 24) * 60 + drive * 24 + (isHard ? 20 : 0) + signalAmp * 12));
    const db3 = -68 + (h3 / 100) * 46;

    const h4 = Math.min(78, Math.max(4, 5 + drive * 35 + signalAmp * 8));
    const db4 = -76 + (h4 / 100) * 38;

    const h5 = Math.min(68, Math.max(3, 4 + (clipDrive / 24) * 38 + (isHard ? 18 : 0) + signalAmp * 6));
    const db5 = -82 + (h5 / 100) * 36;

    const bar2 = cachedEl("thdBar2");
    const bar3 = cachedEl("thdBar3");
    const bar4 = cachedEl("thdBar4");
    const bar5 = cachedEl("thdBar5");

    if (bar2) bar2.style.height = `${h2.toFixed(1)}%`;
    if (bar3) bar3.style.height = `${h3.toFixed(1)}%`;
    if (bar4) bar4.style.height = `${h4.toFixed(1)}%`;
    if (bar5) bar5.style.height = `${h5.toFixed(1)}%`;

    const val2 = cachedEl("thdVal2");
    const val3 = cachedEl("thdVal3");
    const val4 = cachedEl("thdVal4");
    const val5 = cachedEl("thdVal5");

    if (val2) val2.textContent = `${db2.toFixed(0)} dB`;
    if (val3) val3.textContent = `${db3.toFixed(0)} dB`;
    if (val4) val4.textContent = `${db4.toFixed(0)} dB`;
    if (val5) val5.textContent = `${db5.toFixed(0)} dB`;

    const thdVal = Math.max(0.04, 0.04 + drive * 0.48 + (clipDrive / 24) * 0.38 + (isHard ? 0.42 : 0));
    const thdBadge = cachedEl("thdPercentBadge");
    if (thdBadge) thdBadge.textContent = `THD: ${thdVal.toFixed(2)}%`;

    const evenSum = h2 + h4;
    const oddSum = h3 + h5;
    const evenPct = Math.round((evenSum / (evenSum + oddSum)) * 100);
    const oddPct = 100 - evenPct;

    const balanceText = cachedEl("thdBalanceText");
    if (balanceText) {
      balanceText.textContent = `EVEN TUBE WARMTH: ${evenPct}% · ODD TAPE PUNCH: ${oddPct}%`;
    }
  }

  // Module-scope so teardown can clearTimeout.
  let jewelFlashTimer: ReturnType<typeof setTimeout> | null = null;

  function updateJewelLamp(metrics: MetricsShape | null | undefined) {
    const lamp = cachedEl("jewelLampBeacon");
    if (!lamp) return;

    const m = metrics || {};
    const tp = Number(m.true_peak_db ?? -60);
    const peak = Number(m.peak_db ?? -60);

    const isClipping = tp > -0.1 || peak >= 0;

    if (isClipping) {
      lamp.classList.add("flashing");
      if (jewelFlashTimer) clearTimeout(jewelFlashTimer);
      jewelFlashTimer = setTimeout(() => {
        lamp.classList.remove("flashing");
      }, 320);
    }
  }

  function updateCrestFactor(metrics: MetricsShape | null | undefined) {
    const container = cachedEl("crestFactorContainer");
    if (!container) return;

    const m = metrics || {};
    const peak = Number(m.peak_db ?? -1);
    const rms = Number(m.rms_db ?? -14);

    const dr = Math.max(3, Math.min(20, Math.abs(peak - rms)));
    const valEl = cachedEl("crestFactorVal");
    const bar = cachedEl("crestBar");

    if (valEl) valEl.textContent = `DR ${dr.toFixed(1)}`;

    if (bar) {
      const norm = Math.max(0, Math.min(1, (dr - 4) / 12));
      bar.style.left = `${(norm * 100).toFixed(1)}%`;
    }
  }

  interface RoomWave { r: number; alpha: number; amp: number; isLeft: boolean; }
  const roomWaves: RoomWave[] = [];
  let roomWaveSpawnCounter = 0;

  function drawMasteringRoom(metrics: MetricsShape | null | undefined) {
    const canvas = $canvas("lgmdmRoomCanvas");
    if (!canvas) return;

    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const rect = measureRect(canvas, 'lgmdmRoomCanvas');
    const { width: w, height: h } = fitCanvas(canvas, rect.width || 480, rect.height || 150, dpr, 'none');

    ctx.fillStyle = "#04060c";
    ctx.fillRect(0, 0, w, h);

    const cx = w / 2;
    const sweetY = h * 0.72;

    const widthEl = $input("s-width");
    const haasEl = $input("s-haas");
    const enhancerEl = $input("s-enhancer");

    const stereoWidth = Number(widthEl?.value ?? 1.2);
    const haasDelay = Number(haasEl?.value ?? 0);
    const isEnhancer = enhancerEl?.checked ?? false;

    const speakerSpread = (75 * dpr) * (0.8 + stereoWidth * 0.2);
    const spkLeft = { x: cx - speakerSpread, y: h * 0.22 };
    const spkRight = { x: cx + speakerSpread, y: h * 0.22 };

    ctx.strokeStyle = "rgba(255, 255, 255, 0.08)";
    ctx.lineWidth = 1;
    ctx.strokeRect(10 * dpr, 10 * dpr, w - 20 * dpr, h - 20 * dpr);

    ctx.fillStyle = "rgba(0, 240, 255, 0.06)";
    [[10, 10], [w / dpr - 10, 10], [10, h / dpr - 10], [w / dpr - 10, h / dpr - 10]].forEach(([bx, by]) => {
      ctx.beginPath();
      ctx.arc(bx * dpr, by * dpr, 18 * dpr, 0, Math.PI * 2);
      ctx.fill();
    });

    const m = metrics || {};
    const peak = Number(m.peak_db ?? -60);
    const isPlaying = isAudioPlaying() || peak > -50;
    const amp = Math.max(0.1, (peak + 60) / 60);

    roomWaveSpawnCounter++;
    if (isPlaying && roomWaveSpawnCounter % 14 === 0) {
      roomWaves.push({ r: 4 * dpr, alpha: 0.8, amp, isLeft: true });
      const rightDelay = haasDelay > 0 ? haasDelay * 0.2 : 0;
      setTimeout(() => {
        roomWaves.push({ r: 4 * dpr, alpha: 0.8, amp, isLeft: false });
      }, rightDelay * 10);
    }

    for (let i = roomWaves.length - 1; i >= 0; i--) {
      const wave = roomWaves[i];
      wave.r += 1.8 * dpr;
      wave.alpha -= 0.015;

      if (wave.alpha <= 0) {
        roomWaves.splice(i, 1);
        continue;
      }

      const spk = wave.isLeft ? spkLeft : spkRight;
      ctx.strokeStyle = wave.isLeft
        ? `rgba(0, 240, 255, ${wave.alpha.toFixed(2)})`
        : `rgba(168, 85, 247, ${wave.alpha.toFixed(2)})`;
      ctx.lineWidth = Math.max(1, 1.4 * dpr);

      ctx.beginPath();
      const startAngle = wave.isLeft ? 0.2 * Math.PI : 0.4 * Math.PI;
      const endAngle = wave.isLeft ? 0.6 * Math.PI : 0.8 * Math.PI;
      ctx.arc(spk.x, spk.y, wave.r, startAngle, endAngle);
      ctx.stroke();
    }

    [
      { pt: spkLeft, label: "L", angle: 0.35, color: "#00f0ff" },
      { pt: spkRight, label: "R", angle: -0.35, color: "#a855f7" },
    ].forEach(({ pt, angle, color }) => {
      ctx.save();
      ctx.translate(pt.x, pt.y);
      ctx.rotate(angle);

      ctx.fillStyle = "#1e293b";
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.strokeRect(-12 * dpr, -8 * dpr, 24 * dpr, 16 * dpr);
      ctx.fillRect(-12 * dpr, -8 * dpr, 24 * dpr, 16 * dpr);

      ctx.fillStyle = "#0f172a";
      ctx.beginPath();
      ctx.arc(0, 0, 5 * dpr, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(0, -4 * dpr, 1.5 * dpr, 0, Math.PI * 2);
      ctx.fill();

      ctx.restore();
    });

    ctx.strokeStyle = "rgba(16, 185, 129, 0.85)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(cx, sweetY, 10 * dpr, 0, Math.PI * 2);
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(cx - 14 * dpr, sweetY);
    ctx.lineTo(cx + 14 * dpr, sweetY);
    ctx.moveTo(cx, sweetY - 14 * dpr);
    ctx.lineTo(cx, sweetY + 14 * dpr);
    ctx.stroke();

    ctx.fillStyle = "#10b981";
    ctx.font = `${Math.round(10 * dpr)}px monospace`;
    ctx.textAlign = "center";
    ctx.fillText("SWEET SPOT", cx, sweetY + 18 * dpr);

    const crossfeedEl = $("roomCrossfeedVal");
    const diffEl = $("roomDiffVal");
    if (crossfeedEl) {
      crossfeedEl.textContent = `${Math.round(12 + (haasDelay > 0 ? haasDelay * 1.5 : 0))}%`;
    }
    if (diffEl) {
      diffEl.textContent = isEnhancer ? "OPTIMAL" : "HIGH";
    }
  }

  // Module-scope state (so teardown at the end of the file can access them).
  let lastMetricsRef: MetricsShape | null = null;
  let animFrameId = 0;
  let metricsUnsub: (() => void) | null = null;
  let visualSuiteController: AbortController | null = null;

  // FIX: respect `prefers-reduced-motion` by throttling the RAF loop to a
  // low rate. The visualizers are decorative; a slow frame rate is acceptable.
  const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
  let lastTickTs = 0;

  // FIX TAP-1: un frame decorativo fallido no debe destruir el tap singleton
  // compartido por master-console (waveform/estéreo) y premium-suite. Este
  // helper solo detiene el RAF de la suite y permite re-inicializarla después.
  function stopVisualSuiteTick(): void {
    if (animFrameId) { cancelAnimationFrame(animFrameId); animFrameId = 0; }
    frameRects = null;
    lgmdm().visualSuiteBound = false;
  }

  function visualSuiteTick(ts: number) {
    // FIX: wrap the per-frame work in try/catch so one bad frame (e.g. a
    // canvas whose context was lost) doesn't permanently kill the suite.
    try {
      // Throttle when the user asked for reduced motion (~10 fps).
      if (reducedMotion && ts - lastTickTs < 100) {
        animFrameId = requestAnimationFrame(visualSuiteTick);
        return;
      }
      lastTickTs = ts;
      if (document.hidden) {
        animFrameId = requestAnimationFrame(visualSuiteTick);
        return;
      }
      // Medir antes de dibujar: un solo layout para todo el frame.
      frameRects = new Map();
      for (const id of ['lgmdmWaterfallCanvas', 'lgmdmRoomCanvas']) {
        const c = $canvas(id);
        if (c) { const r = c.getBoundingClientRect(); frameRects.set(id, { width: r.width, height: r.height }); }
      }

      // Idle: sin métricas todavía, dibujar una vez y después dormir el cuerpo
      // del tick (el loop sigue agendando, pero sin draws ni queries por frame).
      if (!lastMetricsRef && idleDrawn) {
        frameRects = null;
        animFrameId = requestAnimationFrame(visualSuiteTick);
        return;
      }
      stepVuBallistics();
      drawGoniometer(lastMetricsRef);
      drawVectorsphere(lastMetricsRef);
      drawWaterfallSpectrogram(lastMetricsRef);
      drawMasteringRoom(lastMetricsRef);
      updateTubeFilamentGlow(lastMetricsRef);
      updateTapeDeck();
      if (!lastMetricsRef) idleDrawn = true;
      frameRects = null;
    } catch (err) {
      frameRects = null;
      // Log once and stop the loop so we don't spam the console at 60fps.
      console.error('[visual-suite] tick failed, stopping loop:', err);
      // FIX TAP-1: NO llamar teardownVisualSuite() aquí — ejecuta
      // audioTap.teardown() y rompería los medidores de los demás consumers.
      stopVisualSuiteTick();
      return;
    }

    animFrameId = requestAnimationFrame(visualSuiteTick);
  }

  function handleMetricsUpdate(metrics: MetricsShape | null | undefined) {
    if (!metrics) return;
    lastMetricsRef = metrics;
    // Hidden tab: skip the DOM-writing updates (the RAF tick already
    // early-returns while hidden). lastMetricsRef above stays fresh so the
    // tick draws (drawGoniometer/drawVectorsphere/drawWaterfallSpectrogram/
    // drawMasteringRoom/updateTubeFilamentGlow) catch up on the next frame
    // after visibility returns; the text/style updates below refresh on the
    // next metrics event once visible again.
    if (document.hidden) return;
    updateVuNeedles(metrics);
    updateVfdMetrics(metrics);
    updateMsHeatmap(metrics);
    updateThdMatrix(metrics);
    updateJewelLamp(metrics);
    updateCrestFactor(metrics);
  }

  /**
   * Inicializa el visual suite (chassis, meters, knobs, waterfall, etc.).
   * Idempotente — un flag `visualSuiteBound` en `window.LGMDM` evita
   * re-registrar listeners tras un HMR reload. Resetea el latch de
   * teardown para permitir cycle init→teardown→init sin dejar el
   * suite muerto.
   *
   * Side effects: crea un AbortController (`visualSuiteController`),
   * suscribe al `metricsStore`, y arranca el RAF tick de la suite.
   */
  function initVisualSuite() {
    // Idempotency guard (global) — survives HMR reloads without re-registering
    // listeners or re-subscribing to the metrics store.
    const g = lgmdm();
    if (g.visualSuiteBound) return;
    g.visualSuiteBound = true;
    // FIX 26-sep-2026: resetear el latch de teardown para que el suite pueda
    // apagarse y volver a prender (era one-shot, lo dejaba muerto).
    resetTeardownLatch();

    // Abort any previous controller (HMR re-init) and create a fresh one.
    if (visualSuiteController) visualSuiteController.abort();
    visualSuiteController = new AbortController();
    const signal = visualSuiteController.signal;

    initChassisTheme(signal);
    initCrtToggle(signal);
    initMeterSwitcher(signal);
    initKnobs(signal);
    initVfdStrip();
    initSignalFlowRibbon(signal);
    initTapeDeck(signal);
    initWaterfallSpectrogram(signal);
    initMarconiSwitch(signal);
    initEqCurve(signal);
    initAircraftSafetySwitches(signal);

    if (metricsUnsub) { metricsUnsub(); metricsUnsub = null; }
    metricsUnsub = metricsStore.subscribe((event) => {
      if (event.metrics) handleMetricsUpdate(event.metrics);
    });

    if (animFrameId) cancelAnimationFrame(animFrameId);
    animFrameId = requestAnimationFrame(visualSuiteTick);
  }

  let teardownDone = false;
  /**
   * Tear down del visual suite: aborta el AbortController, cancela el RAF,
   * limpia timers (vfd ticker, jewel flash), desuscribe del metricsStore y
   * teardown del audioTap. Idempotente (latch `teardownDone`).
   */
  function teardownVisualSuite() {
    if (teardownDone) return;
    teardownDone = true;
    if (visualSuiteController) { visualSuiteController.abort(); visualSuiteController = null; }
    if (animFrameId) { cancelAnimationFrame(animFrameId); animFrameId = 0; }
    if (vfdTickerTimer) { clearInterval(vfdTickerTimer); vfdTickerTimer = null; }
    if (jewelFlashTimer) { clearTimeout(jewelFlashTimer); jewelFlashTimer = null; }
    if (metricsUnsub) { metricsUnsub(); metricsUnsub = null; }
    // Disconnect the audio tap so analysers/splitter are released.
    audioTap.teardown();
    const g = lgmdm();
    g.visualSuiteBound = false;
  }
  // FIX 26-sep-2026: resetear teardownDone en initVisualSuite para que un
  // teardown (incluido el del catch del RAF tick) no deje el suite muerto
  // para siempre. Antes el latch era one-shot: una vez hecho teardown,
  // initVisualSuite re-registraba todo pero la próxima teardown era no-op.
  function resetTeardownLatch() { teardownDone = false; }

  const gg = lgmdm();
  const gAny = gg as Record<string, unknown>;

  // FIX HMR: ANTES de iniciar, desactivar la instancia previa. Antes la API
  // pública apuntaba al handle nuevo mientras el RAF viejo seguía dibujando
  // con su propio closure → visores congelados tras una recarga en caliente.
  if (gAny.visualSuiteBound) {
    const prevTeardown = (gg.visualSuite as Record<string, unknown> | undefined)?.teardown as
      | (() => void)
      | undefined;
    if (typeof prevTeardown === "function") {
      try { prevTeardown(); } catch { /* ignore */ }
    }
    gAny.visualSuiteBound = false;
  }
  const prevUnload = gAny.__visualSuiteBeforeUnload as EventListener | undefined;
  if (prevUnload) window.removeEventListener("beforeunload", prevUnload);
  const onUnload = () => teardownVisualSuite();
  gAny.__visualSuiteBeforeUnload = onUnload;
  window.addEventListener("beforeunload", onUnload, { once: true });

  const prevInit = gAny.__visualSuiteDomReady as EventListener | undefined;
  if (prevInit) document.removeEventListener("DOMContentLoaded", prevInit);
  if (document.readyState === "loading") {
    const onReady = () => initVisualSuite();
    gAny.__visualSuiteDomReady = onReady;
    document.addEventListener("DOMContentLoaded", onReady, { once: true });
  } else {
    initVisualSuite();
  }

  gg.visualSuite = gg.visualSuite || {};
  gg.visualSuite.updateMetrics = handleMetricsUpdate;
  gg.visualSuite.applyChassisTheme = applyChassisTheme;
  gg.visualSuite.teardown = teardownVisualSuite;

  export { initVisualSuite, teardownVisualSuite };
