"""Tests de regresión para los fixes DSP del backend (auditoría de audio).

Patrón de naming: test_<unidad>_<escenario>_<resultado>.

Cuatro bugs concretos que estaban escritos como "FIX" en comentarios pero no
tenían ninguna prueba que los verificara (por eso sobrevivieron):

1. mixer.mix_and_master  → stem mono + solo activo crasheaba la mezcla entera.
2. mastering.run_lufs_safety_check → piso de clip anclado al gain de partida,
   el safety check sólo PODÍA subir la ganancia (nunca bajarla).
3. reverb._synthesize_ir → IR de 4 taps sueltos: `decay_time` no hacía nada.
4. streaming_engine.iter_mastering_chunks → crossfade de 50ms entre chunks
   cubría intervalos distintos: reemitía audio viejo y atenuaba el inicio de
   cada chunk.

Correr:
    cd backend && .venv/bin/python -m pytest tests/test_dsp_fixes.py -v
"""
import numpy as np
import pytest

SR = 48000


# ── 1. mixer: stem mono + solo ───────────────────────────────────────────────

def test_mix_and_master_mono_stem_with_solo_mixes_without_crash(tmp_path, monkeypatch):
    """Un stem mono (1, N) silenciado por un solo no debe romper la mezcla.

    Antes: el muted guardaba zeros_like(shape CRUDO) = (1, N) mientras que la
    rama audible pasaba por _ensure_stereo() = (2, N) → np.sum() recibía
    [(1, N), (2, N)] → ValueError: inhomogeneous shape.
    """
    import os

    import soundfile as sf

    import mixer
    from mixer import MixParams, StemParams, mix_and_master

    # PROCESSED_DIR se importa al cargar el módulo (no se lee del env en runtime),
    # así que hay que parchear el atributo, no la variable de entorno.
    monkeypatch.setattr(mixer, "PROCESSED_DIR", str(tmp_path))
    os.makedirs(tmp_path, exist_ok=True)

    n = SR // 2  # 0.5 s
    t = np.arange(n) / SR
    mono_vocals = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)   # (N,)
    stereo_drums = np.stack([
        0.4 * np.sin(2 * np.pi * 100 * t),
        0.4 * np.sin(2 * np.pi * 100 * t),
    ]).astype(np.float32)                                                  # (2, N)

    stems = {"vocals": mono_vocals, "drums": stereo_drums}
    stem_params = {
        "vocals": StemParams(name="vocals", solo=False),
        "drums": StemParams(name="drums", solo=True),   # solo activo → vocals muteado
    }

    result = mix_and_master(stems, SR, stem_params, MixParams())

    # No crasheó (antes: ValueError) y devolvió un mix estéreo utilizable
    assert result["n_stems"] == 2
    assert result["stem_meters"]["vocals"]["soloed_out"] is True
    out, out_sr = sf.read(result["output_path"], always_2d=True)
    assert out_sr == SR
    assert out.shape[1] == 2, "el mix debe ser estéreo"
    # Con solo activo, sólo drums suena → no debe salir silencio total
    assert np.max(np.abs(out)) > 1e-4
    # Y la longitud corresponde al stem más largo
    assert out.shape[0] == n


# ── 2. mastering: safety check debe poder BAJAR ganancia ─────────────────────

def test_lufs_safety_check_lowers_gain_when_render_is_too_loud():
    """Con un render más fuerte que el target, el gain de entrada debe bajar.

    Antes el piso era max(-24.0, input_gain_de_partida) = 0.0 con el default,
    así que el delta negativo se recortaba al piso → bail-out a la primera
    iteración → el master quedaba en el LUFS original, no en el target.
    """
    from mastering import run_lufs_safety_check

    rng = np.random.default_rng(1234)
    # Ruido con envolvente → señal con contenido en todos los bandos
    n = SR * 3
    env = 0.5 + 0.5 * np.sin(2 * np.pi * 0.5 * np.arange(n) / SR)
    audio = (rng.standard_normal(n) * 0.5 * env).astype(np.float32)
    audio = np.stack([audio, audio]).astype(np.float32)  # estéreo

    target = -23.0  # bastante por debajo del nivel de esta señal
    out, meters, notes, final_gain = run_lufs_safety_check(
        audio, SR,
        chain_kwargs={"input_gain_db": 0.0},
        target_lufs=target,
        max_iters=4,
    )

    assert final_gain < -0.05, (
        f"el safety check debía bajar la ganancia (target {target} LUFS) "
        f"y quedó en {final_gain:+.2f} dB. Notas: {notes}"
    )
    assert out.shape == audio.shape
    # Debe haber dejado registro de por qué cortó
    assert notes, "el safety check debe reportar qué hizo"


def test_lufs_safety_check_keeps_gain_when_already_on_target():
    """Si el render ya está en el target, no debe tocar la ganancia."""
    from mastering import run_lufs_safety_check

    rng = np.random.default_rng(99)
    n = SR * 2
    audio = (rng.standard_normal(n) * 0.05).astype(np.float32)
    audio = np.stack([audio, audio])

    # Primero medimos qué LUFS da con gain 0
    from mastering import apply_mastering_chain
    _, meters = apply_mastering_chain(audio, SR, input_gain_db=0.0)
    achieved = meters.get("post_limiter", {}).get("lufs")
    if achieved is None:
        pytest.skip("la cadena no reportó post_limiter.lufs en este build")

    _, _, notes, final_gain = run_lufs_safety_check(
        audio, SR,
        chain_kwargs={"input_gain_db": 0.0},
        target_lufs=float(achieved),
        max_iters=4,
    )
    assert abs(final_gain - 0.0) < 0.05, (
        f"estando en el target ({achieved:.2f} LUFS) el gain no debía cambiar: "
        f"quedó en {final_gain:+.2f} dB. Notas: {notes}"
    )


# ── 3. reverb: la IR debe decaer con el RT60 pedido ──────────────────────────

@pytest.mark.parametrize("decay_time", [0.5, 1.5])
def test_reverb_ir_rt60_matches_requested_decay(decay_time):
    """La envolvente de la IR debe llegar a -60 dB en ~decay_time segundos.

    Antes la IR tenía exactamente 4 taps no nulos (flutter echoes) y
    `decay_time` apenas variaba la cola → medir el decaimiento daba ~0.
    """
    from reverb import _synthesize_ir

    ir = _synthesize_ir(SR, decay_time)
    assert ir.ndim == 1 and ir.size > 0
    assert np.all(np.isfinite(ir))

    # Envolvente por ventanas de 50 ms tomando el MÁXIMO (la IR es sparse:
    # taps cada ~40 ms, así que con RMS en ventanas de 10 ms casi todas las
    # ventanas serían silencio y el -60 dB se mediría en t=0).
    win = max(1, int(0.05 * SR))
    n_win = ir.size // win
    assert n_win > 1, "la IR es demasiado corta para medir el decaimiento"
    env = np.array([
        np.max(np.abs(ir[i * win:(i + 1) * win]))
        for i in range(n_win)
    ]).astype(np.float64)

    peak = env.max()
    assert peak > 0, "la IR no puede ser silencio"

    db = 20.0 * np.log10(env / peak + 1e-12)
    # Primer momento (en segundos) en que la envolvente cae por debajo de -60 dB
    below = np.flatnonzero(db <= -60.0)
    if below.size == 0:
        t60 = ir.size / SR  # nunca llegó a -60 dentro de la IR
    else:
        t60 = below[0] * win / SR

    # La IR dura min(decay_time*2, 5s): debe llegar a -60 dentro de su cola
    assert t60 <= decay_time * 1.35, (
        f"RT60 pedido {decay_time}s, la IR tarda {t60:.2f}s en llegar a -60 dB"
    )
    # Y no puede decaer "demasiado rápido" tampoco (antes: 4 taps y nada más)
    assert t60 >= decay_time * 0.5, (
        f"RT60 pedido {decay_time}s, la IR se desvanece en {t60:.2f}s"
    )


def test_reverb_ir_has_repeated_echoes_not_four_taps():
    """La cola debe tener muchos taps (comb real), no 4 impulsos sueltos."""
    from reverb import _synthesize_ir

    ir = _synthesize_ir(SR, decay_time=2.0)
    n_taps = int(np.count_nonzero(np.abs(ir) > 1e-4))
    # Antes: 4 taps exactos. Con 4 combs × ~50 repeticiones en 4 s → cientos.
    assert n_taps > 40, f"sólo {n_taps} taps no nulos: la cola no es un comb"


def test_reverb_ir_larger_size_lengthens_the_taps():
    """`size` escala los delays: un espacio grande debe alargar la cola."""
    from reverb import _synthesize_ir

    def first_tap(ir):
        nz = np.flatnonzero(np.abs(ir) > 1e-4)
        return nz[0] if nz.size else -1

    small = _synthesize_ir(SR, 1.5, size=0.6)
    large = _synthesize_ir(SR, 1.5, size=2.0)
    assert first_tap(large) > first_tap(small), (
        f"size=2.0 debe retardar más el primer echo que size=0.6 "
        f"({first_tap(large)} vs {first_tap(small)} muestras)"
    )


# ── 4. streaming: continuidad entre chunks ───────────────────────────────────

def _render(iter_fn, audio, chunk_seconds):
    """Consume un iter_mastering_chunks y devuelve la señal concatenada."""
    blocks = [
        np.asarray(b, dtype=np.float64)
        for b, _ in iter_fn(
            audio, SR, chunk_seconds=chunk_seconds, detect_dynamic_eq=False
        )
    ]
    assert blocks, "el stream no produjo ningún bloque"
    return np.concatenate(blocks) if blocks[0].ndim == 1 else np.concatenate(blocks, axis=-1)


def test_streaming_chunks_keep_impulse_position_and_level():
    """Un impulso puesto en el borde de chunk debe salir en su sitio y a nivel.

    Antes: el crossfade de 50ms mezclaba la cola YA EMITIDA del chunk anterior
    con la cabeza del actual cubriendo intervalos de entrada distintos → el
    inicio de cada chunk salía atenuado (el impulso caía a ~0.06 en vez de
    ~0.95) y la cola vieja se reemitía.
    """
    from streaming_engine import iter_mastering_chunks

    chunk = SR  # 1 s por chunk
    x = np.zeros(chunk * 3 + 1000, dtype=np.float32)
    pos = chunk + 100          # 100 samples DESPUÉS del primer borde
    x[pos] = 1.0

    out = _render(iter_mastering_chunks, x, 1.0)

    assert out.size == x.size, "la salida debe tener la misma longitud que la entrada"
    peak = float(np.max(np.abs(out)))
    at_pos = float(np.abs(out[pos]))

    # La cadena de mastering atenúa un poco el impulso, pero jamás lo aplasta
    # a ~1/15 (que es lo que daba el crossfade viejo: 0.062).
    assert at_pos > 0.5 * peak, (
        f"el pico no está en la posición de entrada: |out[{pos}]|={at_pos:.4f} "
        f"vs pico global {peak:.4f}"
    )
    assert peak > 0.5, f"el impulso se perdió en la cadena (pico {peak:.4f})"


def test_streaming_chunks_match_single_pass_render():
    """Render por chunks debe ser casi idéntico al render de una sola pasada.

    Es la afirmación directa de "no se pierde ni se repite una muestra":
    si un chunk reemitiera 50 ms viejos o atenuara su cabeza, la diferencia
    contra el render completo salta de ~1e-4 a ~1e-1.
    """
    from streaming_engine import iter_mastering_chunks

    rng = np.random.default_rng(7)
    n = SR * 3
    t = np.arange(n) / SR
    sig = (0.3 * np.sin(2 * np.pi * 997 * t) + 0.1 * rng.standard_normal(n)).astype(np.float32)
    x = np.stack([sig, sig])  # estéreo → no se reduce a mono en el yield

    single = _render(iter_mastering_chunks, x, 60.0)   # 1 solo chunk
    chunked = _render(iter_mastering_chunks, x, 1.0)   # 3 chunks

    assert chunked.shape == single.shape
    err = np.abs(chunked - single)
    rms = float(np.sqrt(np.mean(err ** 2)))
    # Cerca de los bordes de chunk queda la diferencia de "estado caliente" del
    # IIR (50 ms de contexto): es real pero chica. Lo que NO debe pasar es la
    # repetición/atenación del crossfade viejo, que daba max≈0.63, rms≈0.028.
    assert rms < 0.005, (
        f"el render por chunks difiere del de una pasada en rms={rms:.5f} "
        "(crossfade/repetición entre chunks)"
    )
    assert float(err.max()) < 0.15, (
        f"desviación máxima {float(err.max()):.4f} en el borde de un chunk"
    )


def test_streaming_chunks_last_block_is_not_truncated():
    """El último bloque (parcial) debe emitirse completo, sin perder la cola."""
    from streaming_engine import iter_mastering_chunks

    n = int(SR * 2.5)   # 2.5 chunks de 1 s
    x = np.zeros(n, dtype=np.float32)
    x[-1] = 1.0         # impulso en la ÚLTIMA muestra
    out = _render(iter_mastering_chunks, x, 1.0)

    assert out.size == n, f"salida {out.size} != entrada {n}"
    assert np.abs(out[-1]) > 1e-3, "se perdió la última muestra del stream"
