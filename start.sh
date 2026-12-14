#!/usr/bin/env bash
# ============================================================================
#  start.sh — LGMDM Studio: instala (si hace falta), arranca y administra
#  Repo: https://github.com/strumiafederico79/Final2026---
#
#  COMANDO GLOBAL (recomendado): instalalo una sola vez y usalo desde
#  cualquier carpeta:
#      studio              abre el menú interactivo (1, 2, 3...)
#      studio 1            inicia el servidor
#      studio start|stop|restart|status|logs|build|install|ai-status
#
#  Sin instalar el comando global, desde la raíz del repo:
#      ./start.sh          menú interactivo si hay terminal; si no, inicia
#      ./start.sh menu     fuerza el menú interactivo
#      ./start.sh 2        reinicia (los números son los del menú)
#      ./start.sh stop     detiene todo
#
#  Se puede ejecutar desde la raíz del repo, o desde cualquier carpeta:
#  en ese caso usa/clona el repo en $HOME/Final2026--- la primera vez.
#
#  Variables opcionales:
#    ADMIN_EMAIL, ADMIN_PASSWORD   (solo se usan al crear backend/.env)
#    PUBLIC_HOST                   IP o dominio con el que accedés desde el navegador
#    FRONTEND_PORT (5173)  BACKEND_PORT (8000)
#    LGMDM_DIR                     ruta al repo si no está junto a este script
#    SKIP_APT=1                    no tocar paquetes del sistema
# ============================================================================
set -Eeuo pipefail

REPO_URL="https://github.com/strumiafederico79/Final2026---.git"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
BACKEND_PORT="${BACKEND_PORT:-8000}"
GLOBAL_CMD="studio"
GLOBAL_LINK="/usr/local/bin/${GLOBAL_CMD}"
GLOBAL_LINK_USER="${HOME}/.local/bin/${GLOBAL_CMD}"

c_ok=$'\e[32m'; c_warn=$'\e[33m'; c_err=$'\e[31m'; c_dim=$'\e[2m'; c_off=$'\e[0m'
say()  { echo "${c_ok}==>${c_off} $*"; }
warn() { echo "${c_warn}[!]${c_off} $*"; }
die()  { echo "${c_err}[x]${c_off} $*" >&2; exit 1; }

# --- ubicar el repo ---------------------------------------------------------
# Resuelve symlinks (el comando global `studio` es un symlink a este archivo)
SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"

find_repo() {
  local dir="$1"
  [[ -d "$dir/backend" && -d "$dir/frontend" ]]
}

if [[ -n "${LGMDM_DIR:-}" ]] && find_repo "$LGMDM_DIR"; then
  ROOT="$LGMDM_DIR"
elif find_repo "$SCRIPT_DIR"; then
  ROOT="$SCRIPT_DIR"
else
  ROOT="${LGMDM_DIR:-$HOME/Final2026---}"
  if [[ ! -d "$ROOT/.git" ]]; then
    command -v git >/dev/null || { sudo apt-get update -y && sudo apt-get install -y git; }
    say "Clonando repo en $ROOT"
    git clone "$REPO_URL" "$ROOT"
  fi
fi

BACKEND="$ROOT/backend"
FRONTEND="$ROOT/frontend"
RUN="$ROOT/.run"
mkdir -p "$RUN"
BACK_PID="$RUN/backend.pid"
FRONT_PID="$RUN/frontend.pid"
BACK_LOG="$RUN/backend.log"
FRONT_LOG="$RUN/frontend.log"
SELF="$ROOT/start.sh"

# sudo solo si no somos root y sudo existe
SUDO=""
if [[ $EUID -ne 0 ]] && command -v sudo >/dev/null; then SUDO="sudo"; fi

# --- utilidades -------------------------------------------------------------
is_running() {
  [[ -f "$1" ]] || return 1
  local pid; pid="$(cat "$1" 2>/dev/null)"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

stop_one() {
  local pidfile="$1" name="$2"
  if is_running "$pidfile"; then
    local pid; pid="$(cat "$pidfile")"
    # matar el grupo de procesos completo (uvicorn / vite / npm hijos)
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    for _ in {1..20}; do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -KILL -- "-$pid" 2>/dev/null || true
    say "$name detenido"
  fi
  rm -f "$pidfile"
}

detect_host() {
  if [[ -n "${PUBLIC_HOST:-}" ]]; then echo "$PUBLIC_HOST"; return; fi
  local ip; ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
  echo "${ip:-localhost}"
}

port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

# --- 1. dependencias del sistema -------------------------------------------
install_system_deps() {
  [[ "${SKIP_APT:-0}" == "1" ]] && return 0
  command -v apt-get >/dev/null || { warn "No es Debian/Ubuntu: instalá a mano git, python3-venv, ffmpeg, libsndfile1, nodejs>=18 y npm"; return 0; }

  local need=()
  command -v git     >/dev/null || need+=(git)
  command -v curl    >/dev/null || need+=(curl)
  command -v openssl >/dev/null || need+=(openssl)
  command -v ffmpeg  >/dev/null || need+=(ffmpeg)
  command -v python3 >/dev/null || need+=(python3)
  python3 -c "import venv, ensurepip" 2>/dev/null || need+=(python3-venv python3-pip)
  dpkg -s libsndfile1 >/dev/null 2>&1 || need+=(libsndfile1)
  dpkg -s build-essential >/dev/null 2>&1 || need+=(build-essential python3-dev)

  local node_major=0
  command -v node >/dev/null && node_major="$(node -p 'process.versions.node.split(".")[0]')"
  if (( node_major < 18 )); then need+=(nodejs npm); fi

  if (( ${#need[@]} )); then
    say "Instalando paquetes del sistema: ${need[*]}"
    $SUDO apt-get update -y
    $SUDO apt-get install -y --no-install-recommends "${need[@]}"
  fi

  if command -v node >/dev/null; then
    node_major="$(node -p 'process.versions.node.split(".")[0]')"
    (( node_major >= 18 )) || die "Node $(node -v) es muy viejo; Vite 4 necesita Node >= 18. Instalá Node 20+ (nodesource o nvm)."
  fi
}

# --- 2. backend -------------------------------------------------------------
setup_backend() {
  cd "$BACKEND"
  if [[ ! -x .venv/bin/python ]]; then
    say "Creando entorno virtual Python"
    python3 -m venv .venv
    .venv/bin/python -m pip install --upgrade pip setuptools wheel
  fi

  # reinstalar solo si cambió requirements.txt
  local stamp=".venv/.requirements.sha"
  local cur; cur="$(sha256sum requirements.txt | awk '{print $1}')"
  if [[ ! -f "$stamp" || "$(cat "$stamp")" != "$cur" ]]; then
    say "Instalando dependencias Python (la primera vez tarda: PyTorch, Demucs, etc.)"
    .venv/bin/python -m pip install -r requirements.txt
    echo "$cur" > "$stamp"
  fi

  if [[ ! -f .env ]]; then
    say "Creando backend/.env con secretos nuevos"
    local host; host="$(detect_host)"
    local email="${ADMIN_EMAIL:-admin@master.local}"
    local pass="${ADMIN_PASSWORD:-$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-16)}"
    (( ${#pass} >= 8 )) || die "ADMIN_PASSWORD debe tener al menos 8 caracteres"
    local origins="http://${host}:${FRONTEND_PORT},http://localhost:${FRONTEND_PORT},http://127.0.0.1:${FRONTEND_PORT}"
    umask 077
    cat > .env <<EOF
JWT_SECRET=$(openssl rand -hex 32)
ADMIN_EMAIL=${email}
ADMIN_PASSWORD=${pass}
FRONTEND_ORIGIN=http://${host}:${FRONTEND_PORT}
CORS_ORIGINS=${origins}
# GEMINI_API_KEY=   # opcional: habilita las sugerencias de IA (Laia)
EOF
    chmod 600 .env
    echo
    echo "  ${c_warn}Credenciales de administrador (guardalas, están en backend/.env):${c_off}"
    echo "    usuario:    ${email}"
    echo "    contraseña: ${pass}"
    echo
  fi
}

# --- 3. frontend ------------------------------------------------------------
setup_frontend() {
  cd "$FRONTEND"
  local stamp="node_modules/.package-lock.sha"
  local cur; cur="$(sha256sum package-lock.json | awk '{print $1}')"
  if [[ ! -d node_modules || ! -f "$stamp" || "$(cat "$stamp")" != "$cur" ]]; then
    say "Instalando dependencias del frontend (npm ci)"
    npm ci --no-audit --no-fund
    echo "$cur" > "$stamp"
  fi
}

# --- 4. arranque ------------------------------------------------------------
start_backend() {
  if is_running "$BACK_PID"; then say "Backend ya estaba corriendo (PID $(cat "$BACK_PID"))"; return; fi
  port_busy "$BACKEND_PORT" && die "El puerto $BACKEND_PORT ya está ocupado por otro proceso"
  cd "$BACKEND"
  say "Arrancando backend en 127.0.0.1:$BACKEND_PORT"
  # setsid => grupo propio, así stop mata uvicorn y sus workers
  # Loop supervisor: si uvicorn muere (crash/panic), relanza a los 2s en vez
  # de dejar el frontend polleando 500s contra un proxy muerto. El pidfile
  # guarda el PID del wrapper (líder del grupo setsid): stop lo mata igual.
  setsid bash -c 'while true; do .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port "$1" >> "$2" 2>&1; sleep 2; done' _ "$BACKEND_PORT" "$BACK_LOG" \
    < /dev/null &
  echo $! > "$BACK_PID"

  say "Esperando que el backend responda..."
  for i in {1..120}; do
    if curl -fsS "http://127.0.0.1:$BACKEND_PORT/health" >/dev/null 2>&1; then
      say "Backend OK"; return
    fi
    is_running "$BACK_PID" || { tail -n 30 "$BACK_LOG"; die "El backend se cayó al arrancar. Log: $BACK_LOG"; }
    sleep 2
  done
  tail -n 30 "$BACK_LOG"; die "El backend no respondió en /health tras 4 min. Log: $BACK_LOG"
}

start_frontend() {
  if is_running "$FRONT_PID"; then say "Frontend ya estaba corriendo (PID $(cat "$FRONT_PID"))"; return; fi
  port_busy "$FRONTEND_PORT" && die "El puerto $FRONTEND_PORT ya está ocupado por otro proceso"
  cd "$FRONTEND"
  say "Arrancando frontend en 0.0.0.0:$FRONTEND_PORT"
  VITE_BACKEND_TARGET="http://127.0.0.1:$BACKEND_PORT" \
  setsid npx vite --host 0.0.0.0 --port "$FRONTEND_PORT" --strictPort \
    >> "$FRONT_LOG" 2>&1 < /dev/null &
  echo $! > "$FRONT_PID"
  for i in {1..30}; do
    curl -fsS "http://127.0.0.1:$FRONTEND_PORT/" >/dev/null 2>&1 && return
    is_running "$FRONT_PID" || { tail -n 30 "$FRONT_LOG"; die "El frontend se cayó al arrancar. Log: $FRONT_LOG"; }
    sleep 1
  done
}

show_status() {
  local host; host="$(detect_host)"
  if is_running "$BACK_PID";  then echo "backend:  ${c_ok}corriendo${c_off} (PID $(cat "$BACK_PID"))";  else echo "backend:  ${c_err}detenido${c_off}"; fi
  if is_running "$FRONT_PID"; then echo "frontend: ${c_ok}corriendo${c_off} (PID $(cat "$FRONT_PID"))"; else echo "frontend: ${c_err}detenido${c_off}"; fi
  echo "URL: http://${host}:${FRONTEND_PORT}"
}

# --- comandos (reutilizados por CLI y por menús) ----------------------------
cmd_start() {
  install_system_deps
  setup_backend
  setup_frontend
  start_backend
  start_frontend
  echo
  say "Todo listo"
  show_status
  echo "${c_dim}Logs: $RUN/  |  Detener: ${GLOBAL_CMD} stop${c_off}"
}

cmd_stop() {
  stop_one "$FRONT_PID" frontend
  stop_one "$BACK_PID" backend
  say "Servidor detenido"
}

cmd_restart() {
  cmd_stop
  cmd_start
}

cmd_build() {
  install_system_deps
  setup_frontend
  cd "$FRONTEND" && npm run build
}

cmd_logs() {
  local which="${1:-both}"
  touch "$BACK_LOG" "$FRONT_LOG"
  echo "${c_dim}Siguiendo logs de ${which} (Ctrl+C para volver)…${c_off}"
  case "$which" in
    backend)  tail -n 40 -f "$BACK_LOG" ;;
    frontend) tail -n 40 -f "$FRONT_LOG" ;;
    *)        tail -n 40 -f "$BACK_LOG" "$FRONT_LOG" ;;
  esac
  return 0
}

cmd_install_deps() {
  local what="${1:-all}"
  case "$what" in
    backend)
      setup_backend
      say "Dependencias del backend listas"
      ;;
    frontend)
      setup_frontend
      say "Dependencias del frontend listas"
      ;;
    *)
      install_system_deps
      setup_backend
      setup_frontend
      say "Todas las dependencias instaladas/actualizadas (falta iniciar con 1)"
      ;;
  esac
}

cmd_ai_status() {
  is_running "$BACK_PID" || die "El backend no está corriendo: arrancalo primero (studio 1) para consultar la IA"
  local json
  json="$(curl -fsS --max-time 10 "http://127.0.0.1:${BACKEND_PORT}/ai/status")" \
    || die "No se pudo consultar /ai/status en el backend"
  python3 - "$json" <<'PY'
import json, sys
try:
    d = json.loads(sys.argv[1])
except Exception:
    print("Respuesta inesperada:", sys.argv[1][:300]); raise SystemExit(1)
if d.get("available"):
    print(f"IA (Gemini): {d.get('model') or 'disponible'}")
    print("El asistente está conectado: chat y auto-master usan IA real.")
else:
    print("IA (Gemini): NO disponible")
    print("Motivo:", d.get("reason") or "sin motivo informado")
    print("Sin clave/modelo válido el backend cae a la heurística local.")
PY
}

# --- comando global `studio` -------------------------------------------------
cmd_install_global() {
  [[ -f "$SELF" ]] || die "No encuentro $SELF para enlazar"
  chmod +x "$SELF" 2>/dev/null || true
  local target=""
  if [[ -w "$(dirname "$GLOBAL_LINK")" ]]; then
    ln -sf "$SELF" "$GLOBAL_LINK" && target="$GLOBAL_LINK"
  elif [[ -n "$SUDO" ]]; then
    $SUDO ln -sf "$SELF" "$GLOBAL_LINK" && target="$GLOBAL_LINK"
  else
    mkdir -p "$(dirname "$GLOBAL_LINK_USER")"
    ln -sf "$SELF" "$GLOBAL_LINK_USER" && target="$GLOBAL_LINK_USER"
    case ":${PATH}:" in
      *":${HOME}/.local/bin:"*) ;;
      *) warn "${HOME}/.local/bin no está en tu PATH: agregalo con: echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc" ;;
    esac
  fi
  hash -r 2>/dev/null || true
  say "Comando global instalado: ${GLOBAL_CMD} -> ${SELF}"
  echo "  Probalo desde cualquier carpeta:  ${c_ok}${GLOBAL_CMD}${c_off}        (menú interactivo)"
  echo "                                    ${c_ok}${GLOBAL_CMD} 1${c_off}      (iniciar servidor)"
  command -v "$GLOBAL_CMD" >/dev/null && echo "  Encontrado en PATH: $(command -v "$GLOBAL_CMD")"
}

cmd_uninstall_global() {
  local removed=0
  for link in "$GLOBAL_LINK" "$GLOBAL_LINK_USER"; do
    [[ -L "$link" ]] || continue
    local dest; dest="$(readlink -f "$link" 2>/dev/null || echo "?")"
    if [[ "$dest" == "$SELF" ]]; then
      if [[ -w "$(dirname "$link")" ]]; then rm -f "$link"; else $SUDO rm -f "$link"; fi
      say "Quitado: $link"
      removed=1
    else
      warn "$link apunta a $dest (no es este repo): no lo toco"
    fi
  done
  (( removed )) || warn "No había comando global apuntando a este repo"
}

# --- menús interactivos -------------------------------------------------------
pause_menu() {
  read -r -p "    Enter para volver al menú..." _ || true
}

menu_header() {
  clear 2>/dev/null || true
  echo "╔════════════════════════════════════════════╗"
  echo "║   LGMDM STUDIO — panel de servidor           ║"
  echo "╚════════════════════════════════════════════╝"
  local b="detenido" f="detenido"
  is_running "$BACK_PID"  && b="${c_ok}corriendo${c_off}"
  is_running "$FRONT_PID" && f="${c_ok}corriendo${c_off}"
  echo "  backend: $b   frontend: $f   URL: http://$(detect_host):${FRONTEND_PORT}"
  echo "  repo: $ROOT"
  echo
}

logs_menu() {
  while true; do
    menu_header
    echo "  ── Logs ──────────────────────────────────────"
    echo "   1 - Ver logs del backend"
    echo "   2 - Ver logs del frontend"
    echo "   3 - Ver ambos logs"
    echo "   0 - Volver"
    echo
    local opt=""
    read -r -p "  Eligí una opción: " opt || return 0
    case "$opt" in
      1) cmd_logs backend ;;
      2) cmd_logs frontend ;;
      3) cmd_logs both ;;
      0|q|Q) return 0 ;;
      "") ;;
      *) warn "Opción inválida: $opt"; sleep 0.6 ;;
    esac
  done
}

install_menu() {
  while true; do
    menu_header
    echo "  ── Instalar / actualizar dependencias ────────"
    echo "   1 - Todo (sistema + backend + frontend)"
    echo "   2 - Solo backend (Python)"
    echo "   3 - Solo frontend (npm)"
    echo "   0 - Volver"
    echo
    local opt=""
    read -r -p "  Eligí una opción: " opt || return 0
    case "$opt" in
      1) ( cmd_install_deps all ) || warn "La instalación no terminó bien"; pause_menu ;;
      2) ( cmd_install_deps backend ) || warn "La instalación no terminó bien"; pause_menu ;;
      3) ( cmd_install_deps frontend ) || warn "La instalación no terminó bien"; pause_menu ;;
      0|q|Q) return 0 ;;
      "") ;;
      *) warn "Opción inválida: $opt"; sleep 0.6 ;;
    esac
  done
}

tools_menu() {
  while true; do
    menu_header
    echo "  ── Herramientas ──────────────────────────────"
    echo "   1 - Instalar comando global «${GLOBAL_CMD}»"
    echo "   2 - Quitar comando global «${GLOBAL_CMD}»"
    echo "   3 - Estado de la IA (Gemini)"
    echo "   4 - Ver carpeta de logs"
    echo "   0 - Volver"
    echo
    local opt=""
    read -r -p "  Eligí una opción: " opt || return 0
    case "$opt" in
      1) ( cmd_install_global ) || warn "No se pudo instalar el comando global"; pause_menu ;;
      2) ( cmd_uninstall_global ) || warn "No se pudo quitar el comando global"; pause_menu ;;
      3) ( cmd_ai_status ) || warn "No se pudo consultar el estado de la IA"; pause_menu ;;
      4) echo "  $RUN"; ls -lh "$RUN" 2>/dev/null || echo "  (vacío)"; pause_menu ;;
      0|q|Q) return 0 ;;
      "") ;;
      *) warn "Opción inválida: $opt"; sleep 0.6 ;;
    esac
  done
}

main_menu() {
  [[ -t 0 || "${1:-}" == "force" ]] || { cmd_start; return; }
  while true; do
    menu_header
    echo "   1 - Iniciar servidor"
    echo "   2 - Reiniciar servidor"
    echo "   3 - Detener servidor"
    echo "   4 - Estado"
    echo "   5 - Logs ▸"
    echo "   6 - Instalar / actualizar dependencias ▸"
    echo "   7 - Compilar frontend (build)"
    echo "   8 - Herramientas ▸ (comando global, IA, logs)"
    echo "   0 - Salir"
    echo
    local opt=""
    read -r -p "  Eligí una opción: " opt || { echo; break; }
    case "$opt" in
      1) ( cmd_start ) || warn "El arranque no terminó bien; seguimos en el menú"; pause_menu ;;
      2) ( cmd_restart ) || warn "El reinicio no terminó bien; seguimos en el menú"; pause_menu ;;
      3) cmd_stop; pause_menu ;;
      4) show_status; pause_menu ;;
      5) logs_menu ;;
      6) install_menu ;;
      7) ( cmd_build ) || warn "El build no terminó bien"; pause_menu ;;
      8) tools_menu ;;
      0|q|Q|salir|exit) echo "Chau."; break ;;
      "") ;;
      *) warn "Opción inválida: $opt"; sleep 0.6 ;;
    esac
  done
}

usage() {
  cat <<EOF
${c_ok}LGMDM Studio — ${GLOBAL_CMD}${c_off}  (también: ./start.sh)

Uso:
  ${GLOBAL_CMD}                 menú interactivo numerado
  ${GLOBAL_CMD} menu            fuerza el menú interactivo
  ${GLOBAL_CMD} 1               inicia el servidor      ${GLOBAL_CMD} start
  ${GLOBAL_CMD} 2               reinicia el servidor    ${GLOBAL_CMD} restart
  ${GLOBAL_CMD} 3               detiene el servidor     ${GLOBAL_CMD} stop
  ${GLOBAL_CMD} 4               estado                  ${GLOBAL_CMD} status
  ${GLOBAL_CMD} 5               logs (backend|frontend) ${GLOBAL_CMD} logs [backend|frontend|both]
  ${GLOBAL_CMD} 6               instalar dependencias   ${GLOBAL_CMD} install [backend|frontend]
  ${GLOBAL_CMD} 7               compilar frontend       ${GLOBAL_CMD} build
  ${GLOBAL_CMD} 8               herramientas (menú)     ${GLOBAL_CMD} ai-status
  ${GLOBAL_CMD} install-global  instala el comando global «${GLOBAL_CMD}»
  ${GLOBAL_CMD} uninstall-global  quita el comando global

Sin terminal interactiva, «${GLOBAL_CMD}» a secas equivale a «${GLOBAL_CMD} start».
EOF
}

# --- despacho -------------------------------------------------------------------
cmd="${1:-}"
case "$cmd" in
  ""|menu)
    if [[ "$cmd" == "menu" ]]; then main_menu force; else main_menu; fi
    ;;
  1|start)       cmd_start ;;
  2|restart)     cmd_restart ;;
  3|stop)        cmd_stop ;;
  4|status)      show_status ;;
  5|logs)        cmd_logs "${2:-both}" ;;
  6|install)     cmd_install_deps "${2:-all}" ;;
  7|build)       cmd_build ;;
  8)             main_menu force ;;
  0|exit|quit)   echo "Chau." ;;
  ai-status)     cmd_ai_status ;;
  install-global)   cmd_install_global ;;
  uninstall-global) cmd_uninstall_global ;;
  -h|--help|help) usage ;;
  *)             usage; die "Comando desconocido: $cmd" ;;
esac
