#!/usr/bin/env bash
# final.sh — Panel de control del servidor LGMDM (menú interactivo).
#
# Detección automática del modo de gestión:
#   - PRODUCCIÓN: systemd unit `lgmdm-backend.service` (uvicorn backend.app:app,
#     publicado por Caddy). Iniciar/Detener/Reiniciar/Estado/Logs van por
#     systemctl + journalctl.
#   - SIN systemd (dev): supervisor propio (backend/run_backend_supervisor.sh,
#     auto-reinicio + redacción de JWTs) o uvicorn directo en foreground.
#
# Convención D-1: en modo manual sólo se matan procesos PROPIOS (patrón
# exacto del venv, cubre ambos boots: app:app suelto y backend.app:app en
# paquete), jamás fuser sobre el puerto.

set -u

# ── Rutas y constantes ───────────────────────────────────────────────────────
ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
PORT=8000
HOST=127.0.0.1
HEALTH_URL="http://$HOST:$PORT/health"
BACKEND_LOG="$BACKEND_DIR/backend.log"
SUPERVISOR_LOG="$BACKEND_DIR/supervisor.log"
LOG_FILE="$BACKEND_DIR/final_menu.log"
SUPERVISOR_SCRIPT="$BACKEND_DIR/run_backend_supervisor.sh"
SYSTEMD_UNIT="lgmdm-backend.service"

# ── Colores (degradan a plano sin TTY) ───────────────────────────────────────
BOLD="" ; GREEN="" ; RED="" ; YELLOW="" ; DIM="" ; OFF=""
if [ -t 1 ]; then
    BOLD="\033[1m" ; GREEN="\033[32m" ; RED="\033[31m"
    YELLOW="\033[33m" ; DIM="\033[2m" ; OFF="\033[0m"
fi

c_ok()   { printf "%s%s%s" "$GREEN" "$*" "$OFF"; }
c_err()  { printf "%s%s%s" "$RED" "$*" "$OFF"; }
c_warn() { printf "%s%s%s" "$YELLOW" "$*" "$OFF"; }

menu_log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG_FILE" 2>/dev/null || true
}

# ── Detección de modo ─────────────────────────────────────────────────────────
have_systemd() {
    [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1 \
        && systemctl cat "$SYSTEMD_UNIT" >/dev/null 2>&1
}

# ── Consulta de procesos / salud (modo manual) ────────────────────────────────
# Cubre ambos boots: `python3 -m uvicorn app:app` (supervisor) y
# `python -m uvicorn backend.app:app` (package/systemd sin el unit).
UVICORN_PATTERN='\.venv/bin/python3? -m uvicorn (backend\.)?app:app'
SUPERVISOR_PATTERN='bash.*run_backend_supervisor\.sh'

supervisor_pid() { pgrep -f "$SUPERVISOR_PATTERN" 2>/dev/null | head -1 || true; }
uvicorn_pids()   { pgrep -f "$UVICORN_PATTERN" 2>/dev/null || true; }

health_ok() { curl -s -f -m 3 "$HEALTH_URL" >/dev/null 2>&1; }

wait_uvicorn_down() {
    local i
    for i in $(seq 1 20); do
        [ -z "$(uvicorn_pids)" ] && return 0
        sleep 0.5
    done
    return 1
}

# ── Acciones: inicio ──────────────────────────────────────────────────────────

do_start() {
    echo
    if health_ok; then
        c_warn "El backend ya está respondiendo en $HOST:$PORT"; echo
        return 0
    fi

    if have_systemd; then
        echo "→ systemctl start $SYSTEMD_UNIT …"
        systemctl start "$SYSTEMD_UNIT" || { c_err "✗ systemctl start falló"; echo; return 1; }
    else
        if [ ! -x "$BACKEND_DIR/.venv/bin/python3" ]; then
            c_err "No existe $BACKEND_DIR/.venv/bin/python3 — creá el venv antes."; echo
            return 1
        fi
        if [ ! -f "$SUPERVISOR_SCRIPT" ]; then
            c_err "No existe $SUPERVISOR_SCRIPT"; echo
            return 1
        fi
        echo "→ Iniciando supervisor propio (auto-reinicio + redacción de JWTs)…"
        (cd "$BACKEND_DIR" && nohup bash "$SUPERVISOR_SCRIPT" >> "$SUPERVISOR_LOG" 2>&1 &)
        echo "  Supervisor lanzado"
    fi

    local i
    printf "  Esperando /health "
    for i in $(seq 1 30); do
        if health_ok; then
            echo
            c_ok "✓ Backend ARRIBA en http://$HOST:$PORT"; echo
            menu_log "start: backend arriba ($(have_systemd && echo systemd || echo supervisor))"
            return 0
        fi
        sleep 1
        printf "."
    done
    echo
    c_warn "El backend no respondió en 30 s — mirá los logs (opción 6)."; echo
    menu_log "start: sin respuesta de /health tras 30 s"
    return 1
}

do_start_fg() {
    echo
    if health_ok; then
        c_warn "El backend ya está corriendo en $HOST:$PORT (detenelo primero)."; echo
        return 1
    fi
    if [ ! -x "$BACKEND_DIR/.venv/bin/python3" ]; then
        c_err "No existe $BACKEND_DIR/.venv/bin/python3"; echo
        return 1
    fi
    echo "→ uvicorn en PRIMER PLANO (modo dev — Ctrl+C para detener)."
    echo "  Log → backend.log con redacción de JWTs (misma que el supervisor)."
    echo
    cd "$BACKEND_DIR" || return 1
    .venv/bin/python3 -m uvicorn app:app --host "$HOST" --port "$PORT" 2>&1 \
        | sed -E 's/(eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)/<REDACTED_JWT>/g' \
        | tee -a "$BACKEND_LOG"
    echo
    echo "→ uvicorn terminó."
    menu_log "start-fg: uvicorn terminó"
}

# ── Acciones: detener / reiniciar ─────────────────────────────────────────────

do_stop() {
    echo
    if have_systemd; then
        echo "→ systemctl stop $SYSTEMD_UNIT …"
        systemctl stop "$SYSTEMD_UNIT" || { c_err "✗ systemctl stop falló"; echo; return 1; }
    else
        local sup_pid uv_pids i
        sup_pid="$(supervisor_pid)"
        uv_pids="$(uvicorn_pids)"
        if [ -z "$sup_pid" ] && [ -z "$uv_pids" ]; then
            c_warn "No hay nada corriendo (ni supervisor ni uvicorn propios)."; echo
            return 0
        fi
        # 1) Supervisor PRIMERO: si queda vivo, revive a uvicorn.
        if [ -n "$sup_pid" ]; then
            echo "→ Deteniendo supervisor (PID $sup_pid)…"
            kill -TERM "$sup_pid" 2>/dev/null || true
            for i in $(seq 1 20); do
                [ -z "$(supervisor_pid)" ] && break
                sleep 0.5
            done
            if [ -n "$(supervisor_pid)" ]; then
                echo "  Supervisor no terminó — SIGKILL."
                kill -KILL "$(supervisor_pid)" 2>/dev/null || true
            fi
        fi
        # 2) uvicorn: SIGTERM (graceful), KILL de fallback.
        uv_pids="$(uvicorn_pids)"
        if [ -n "$uv_pids" ]; then
            echo "→ Deteniendo uvicorn (PID: $(echo "$uv_pids" | tr '\n' ' '))…"
            kill -TERM $uv_pids 2>/dev/null || true
            if ! wait_uvicorn_down; then
                echo "  uvicorn no terminó en 10 s — SIGKILL."
                kill -KILL $(uvicorn_pids) 2>/dev/null || true
            fi
        fi
    fi

    # Confirmación (cubre también que systemd ya lo tenga caído).
    local i
    printf "  Confirmando "
    for i in $(seq 1 20); do
        health_ok || break
        sleep 0.5
        printf "."
    done
    echo
    if health_ok; then
        c_err "✗ Sigue respondiendo en $HOST:$PORT — un supervisor externo lo reinició."; echo
        menu_log "stop: $PORT sigue respondiendo"
        return 1
    fi
    c_ok "✓ Backend DETENIDO"; echo
    menu_log "stop: backend detenido"
    return 0
}

do_restart() {
    echo
    c_warn "Reiniciando…"; echo
    if have_systemd; then
        systemctl restart "$SYSTEMD_UNIT" || { c_err "✗ systemctl restart falló"; echo; return 1; }
        local i
        printf "  Esperando /health "
        for i in $(seq 1 30); do
            if health_ok; then
                echo
                c_ok "✓ Backend ARRIBA en http://$HOST:$PORT"; echo
                menu_log "restart: backend arriba (systemd)"
                return 0
            fi
            sleep 1
            printf "."
        done
        echo
        c_warn "No respondió en 30 s — mirá el journal (opción 6)."; echo
        return 1
    fi
    do_stop >/dev/null 2>&1 || true
    sleep 1
    do_start
}

# ── Acciones: estado / logs / extras ─────────────────────────────────────────

do_status() {
    echo
    echo "── Estado del servidor ─────────────────────────────────────"
    if have_systemd; then
        printf "  %-13s " "gestión:"
        c_ok "systemd ($SYSTEMD_UNIT)"; echo
    else
        printf "  %-13s " "gestión:"
        c_warn "manual (supervisor/foreground)"; echo
    fi

    printf "  %-13s " "health:"
    if health_ok; then
        c_ok "OK  $HEALTH_URL"; echo
        curl -s -m 3 "$HEALTH_URL" | head -c 400 | sed 's/^/               /'
        echo
    else
        c_err "SIN RESPUESTA  $HEALTH_URL"; echo
    fi

    if have_systemd; then
        printf "  %-13s " "servicio:"
        if systemctl is-active --quiet "$SYSTEMD_UNIT"; then
            c_ok "active (running)"; echo
            systemctl show "$SYSTEMD_UNIT" --property="MainPID,ActiveEnterTimestamp" \
                2>/dev/null | sed 's/^/               /'
        else
            c_err "$(systemctl is-active "$SYSTEMD_UNIT" 2>/dev/null || echo unknown)"; echo
        fi
    else
        local sup_pid uv_pids
        sup_pid="$(supervisor_pid)"
        uv_pids="$(uvicorn_pids)"
        printf "  %-13s " "supervisor:"
        if [ -n "$sup_pid" ]; then
            c_ok "corriendo (PID $sup_pid)"; echo
            ps -o etime= -p "$sup_pid" 2>/dev/null | sed 's/^/               uptime: /'
        else
            c_err "detenido"; echo
        fi
        printf "  %-13s " "uvicorn:"
        if [ -n "$uv_pids" ]; then
            c_ok "corriendo (PID: $(echo "$uv_pids" | tr '\n' ' '))"; echo
        else
            c_err "detenido"; echo
        fi
    fi
    echo "────────────────────────────────────────────────────────────"
}

do_backend_log() {
    echo
    if have_systemd; then
        echo "→ journalctl -u $SYSTEMD_UNIT (Ctrl+C para volver al menú)"
        echo
        journalctl -u "$SYSTEMD_UNIT" -n 40 --no-pager -q 2>/dev/null
        journalctl -u "$SYSTEMD_UNIT" -f --no-pager -q 2>/dev/null &
        local jpid=$!
        trap 'kill "$jpid" 2>/dev/null' INT
        wait "$jpid" 2>/dev/null
        trap - INT
        echo
        return 0
    fi
    do_tail_file "$BACKEND_LOG"
}

do_tail_file() {
    local target="$1"
    echo
    if [ ! -f "$target" ]; then
        c_warn "No existe aún: $target"; echo
        return 0
    fi
    echo "→ $target (últimas 40 líneas + seguimiento — Ctrl+C para volver al menú)"
    echo
    tail -n 40 -f "$target" &
    local tail_pid=$!
    trap 'kill "$tail_pid" 2>/dev/null' INT
    wait "$tail_pid" 2>/dev/null
    trap - INT
    echo
}

do_tests() {
    echo
    if [ ! -f "$BACKEND_DIR/lint.sh" ]; then
        c_err "No existe backend/lint.sh"; echo
        return 1
    fi
    echo "→ ruff + mypy + pytest (backend/lint.sh)…"
    echo
    (cd "$BACKEND_DIR" && bash lint.sh)
    local rc=$?
    echo
    if [ "$rc" -eq 0 ]; then
        c_ok "✓ Suite verde"; echo
    else
        c_err "✗ lint.sh falló (rc=$rc)"; echo
    fi
}

do_build_frontend() {
    echo
    if [ ! -f "$FRONTEND_DIR/package.json" ]; then
        c_err "No existe $FRONTEND_DIR/package.json"; echo
        return 1
    fi
    echo "→ Rebuild del frontend (npm run build → dist/ + SRI + CSP)…"
    (cd "$FRONTEND_DIR" && npm run build) || { c_err "✗ build falló"; echo; return 1; }
    echo
    c_ok "✓ dist/ actualizado"; echo
}

# ── Menú ──────────────────────────────────────────────────────────────────────

print_menu() {
    clear 2>/dev/null || true
    echo
    printf "%s" "$BOLD"
    echo "╔══════════════════════════════════════════════════════╗"
    echo "║         LGMDM — Panel de control del servidor        ║"
    echo "╚══════════════════════════════════════════════════════╝"
    printf "%s" "$OFF"

    local modo="manual"
    have_systemd && modo="systemd"
    if health_ok; then
        printf "  estado: %s● ARRIBA%s   %s   [%s]\n" "$GREEN" "$OFF" "$HEALTH_URL" "$modo"
    else
        printf "  estado: %s○ DETENIDO%s   [%s]\n" "$RED" "$OFF" "$modo"
    fi
    echo
    echo "   1) Iniciar servidor        (systemd o supervisor según el equipo)"
    echo "   2) Iniciar en foreground    (uvicorn directo, modo dev)"
    echo "   3) Detener servidor"
    echo "   4) Reiniciar servidor"
    echo "   5) Estado / salud           (/health, PIDs, uptime)"
    echo "   6) Ver log del backend      (journal o backend.log)"
    echo "   7) Ver log del supervisor   (supervisor.log)"
    echo "   8) Tests + lint             (bash lint.sh)"
    echo "   9) Rebuild frontend         (npm run build → dist/)"
    echo "   0) Salir"
    echo
}

main() {
    local choice
    while true; do
        print_menu
        read -r -p "  Opción [0-9]: " choice || { echo; break; }
        case "$choice" in
            1) do_start ;;
            2) do_start_fg ;;
            3) do_stop ;;
            4) do_restart ;;
            5) do_status ;;
            6) do_backend_log ;;
            7) do_tail_file "$SUPERVISOR_LOG" ;;
            8) do_tests ;;
            9) do_build_frontend ;;
            0|q|Q) echo; break ;;
            *) c_warn "Opción inválida: $choice"; echo ;;
        esac
        echo
        printf "%s" "$DIM"
        read -r -p "  [Enter] volver al menú · [Ctrl+C] salir " _ || { echo; printf "%s" "$OFF"; break; }
        printf "%s" "$OFF"
    done
    echo "Chau."
    exit 0
}

main
