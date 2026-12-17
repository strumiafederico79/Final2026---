#!/bin/bash
# Linting del backend: ruff (estilo) + mypy (tipos)
# CORRE SIN TOCAR EL CÓDIGO (solo reporta). Para auto-fix, correr ruff --fix
# manualmente y revisar los cambios antes de commitear.
set -e
cd "$(dirname "$0")"

# Usar el venv del proyecto si existe (donde están ruff/mypy/pytest)
PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"

echo "=== ruff check (estilo + pyflakes) ==="
$PY -m ruff check . || echo "ruff: errores encontrados (ver arriba)"

echo ""
echo "=== mypy (tipos) — módulos con línea de base saneada ==="
$PY -m mypy mixer.py reverb.py streaming_engine.py mastering.py \
    advanced_dsp.py stem_analysis.py codec_simulator.py \
    ai_assistant.py audio_service.py \
    --ignore-missing-imports --explicit-package-bases || echo "mypy: errores encontrados"

echo ""
echo "=== pytest ==="
$PY -m pytest tests/ -q || echo "pytest: tests fallando"
