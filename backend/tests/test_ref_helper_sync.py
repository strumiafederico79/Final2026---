"""Test de sync: apply_reference_match_stages_preview (preview) vs
process_audio_with_reference (render final).

Ítem pendiente #3: el helper del preview es un ESPEJO de la secuencia
§2d-§8 del render final. Si una etapa cambia allá (orden, argumentos,
defaults) sin actualizar el helper, el preview diverge silenciosamente del
master. Este test espía las funciones de etapa y compara la SECUENCIA de
llamadas y los argumentos clave entre ambos caminos sobre el mismo
material — la deriva estructural queda atrapada acá, no de oído del
usuario.
"""
import sys
import types
from unittest import mock

import numpy as np
import pytest
import soundfile as sf

import mastering
from mastering import apply_reference_match_stages_preview, process_audio_with_reference

SR = 44100

# Etapas espiables en ORDEN de pipeline (los nombres que ambos caminos
# deben llamar). match_transient_punch es el fallback del envelope — se
# espía también por si el modo cambia.
SPIED_STAGES = [
    "spectral_balance_by_dynamic_range",
    "compute_dynamic_range_eq_curves",
    "apply_dynamic_range_eq_matching",
    "band_stereo_correlation",
    "match_stereo_bands",
    "match_envelope_transfer",
    "match_sub_bass_profile",
    "detect_sibilance",
    "match_desser_calibrated",
    "analyze_harmonic_character",
    "match_saturation_character",
    "apply_profile_tilt",
    "measure_lufs_integrated",
    "measure_human_weighted_loudness",
]


def _pair_paths(tmp_path):
    rng = np.random.default_rng(5)
    t = np.arange(SR * 2) / SR
    own = np.stack([0.2 * rng.standard_normal(len(t)),
                    0.2 * rng.standard_normal(len(t))]).astype(np.float32)
    ref = np.stack([0.35 * rng.standard_normal(len(t)),
                    0.35 * rng.standard_normal(len(t))]).astype(np.float32)
    own_p = str(tmp_path / "own.wav")
    ref_p = str(tmp_path / "ref.wav")
    sf.write(own_p, own.T, SR)
    sf.write(ref_p, ref.T, SR)
    return own_p, ref_p


def _spy_calls():
    """Parchea las etapas en mastering y devuelve la grabadora de llamadas."""
    calls: list = []
    originals = {}

    def make_spy(name):
        orig = getattr(mastering, name)
        originals[name] = orig
        def spy(*args, **kwargs):
            # args/kwargs serializables para comparación (ndarray → shape)
            a = [tuple(x.shape) if isinstance(x, np.ndarray) else x for x in args]
            k = {key: (tuple(v.shape) if isinstance(v, np.ndarray) else v)
                 for key, v in kwargs.items()}
            calls.append((name, a, k))
            return orig(*args, **kwargs)
        return spy

    patches = []
    for name in SPIED_STAGES:
        p = mock.patch.object(mastering, name, make_spy(name))
        p.start()
        patches.append(p)
    return calls, originals, patches


def _stage_sequence(calls):
    """Secuencia de NOMBRES de etapa llamados (colapsando repeticiones de
    análisis interno que no son etapas de pipeline, ej. measure_* usadas
    adentro de otras)."""
    return [c[0] for c in calls]


PIPELINE_ORDER = [
    "spectral_balance_by_dynamic_range",   # §2d
    "match_stereo_bands",                  # §3
    "match_envelope_transfer",             # §5 (transient, envelope mode)
    "match_sub_bass_profile",             # §6
    "match_desser_calibrated",             # §7
    "match_saturation_character",         # §7b
    "apply_profile_tilt",                  # tilt premium (bright/warm)
]


@pytest.mark.timeout(300)
def test_preview_helper_matches_render_stage_sequence(tmp_path):
    """Ambos caminos llaman las etapas EN EL MISMO ORDEN con los mismos
    argumentos clave (blend, amount, max_reduction) sobre el mismo material.
    """
    own_p, ref_p = _pair_paths(tmp_path)
    import librosa
    own_audio, own_sr = librosa.load(own_p, sr=None, mono=False)
    ref_audio, ref_sr = librosa.load(ref_p, sr=None, mono=False)
    if own_audio.ndim == 1:
        own_audio = own_audio[np.newaxis, :]
    if ref_audio.ndim == 1:
        ref_audio = ref_audio[np.newaxis, :]

    common = dict(
        match_spectral_dynamics=True, match_stereo_width=True,
        match_transient=True, transient_mode="envelope",
        match_sub_bass=True, match_desser=True, premium_vocal_protect=True,
        match_saturation=True, premium_match_profile="warm",
        match_loudness=True, adaptive_loudness_weighting=False,
        spectral_dynamics_amount=0.45, spectral_dynamics_bins=4,
        stereo_blend=0.65, max_target_lufs=-12.0,
    )

    # ── Camino A: helper del preview ──
    calls_a, _, patches = _spy_calls()
    try:
        _, _ = apply_reference_match_stages_preview(
            own_audio, own_sr, ref_audio, ref_sr, **common)
    finally:
        for p in patches:
            p.stop()
    seq_a = [n for n in _stage_sequence(calls_a) if n in PIPELINE_ORDER]

    # ── Camino B: render final (process_audio_with_reference con las
    # mismas toggles; iterative_eq_passes=1 y sin preview para acotar) ──
    calls_b, _, patches = _spy_calls()
    try:
        process_audio_with_reference(
            own_p, ref_p,
            iterative_eq_passes=1,
            match_dynamics=False, match_crest=False,
            **common,
        )
    finally:
        for p in patches:
            p.stop()
    seq_b = [n for n in _stage_sequence(calls_b) if n in PIPELINE_ORDER]

    # La secuencia de etapas de pipeline debe ser la MISMA.
    assert seq_a == seq_b, (
        f"deriva de secuencia render↔helper:\n  preview: {seq_a}\n  render:  {seq_b}"
    )
    assert set(PIPELINE_ORDER).issubset(set(seq_a)), (
        f"etapas faltantes en el preview: {set(PIPELINE_ORDER) - set(seq_a)}"
    )

    # Argumentos de CONFIGURACIÓN por etapa: los defaults del render deben
    # matchear los del helper. Los kwargs MEDIDOS (target_corr, *_db de
    # energía de banda, sibilancias, ref_audio) dependen del material de cada
    # camino y legítimamente difieren — se excluyen de la comparación.
    CONFIG_KWARGS = {
        "match_stereo_bands": {"blend", "min_k", "max_k"},
        "match_envelope_transfer": {"amount", "max_gain_db"},
        "match_sub_bass_profile": {"max_gain_db", "max_cut_db", "margin_db"},
        "match_desser_calibrated": {"max_reduction_db"},
    }

    def first_kwargs(calls, stage):
        for n, a, k in calls:
            if n == stage:
                return k
        return None

    for stage, keys in CONFIG_KWARGS.items():
        ka, kb = first_kwargs(calls_a, stage), first_kwargs(calls_b, stage)
        assert ka is not None and kb is not None, f"{stage} no llamada en ambos"
        for key in keys:
            va = ka.get(key)
            vb = kb.get(key)
            assert va == vb, (
                f"{stage}.{key} divergió: helper={va} vs render={vb} — "
                f"defaults desincronizados entre preview y render final"
            )


def test_helper_loudness_mode_parity():
    """El helper replica la lógica de techo max_target_lufs del render:
    con una referencia hot, el gain se frena en el techo."""
    rng = np.random.default_rng(7)
    t = np.arange(SR * 2) / SR
    own = np.stack([0.1 * rng.standard_normal(len(t))] * 2).astype(np.float32)
    ref = np.stack([0.7 * rng.standard_normal(len(t))] * 2).astype(np.float32)

    _, metas = apply_reference_match_stages_preview(
        own, SR, ref, SR,
        match_loudness=True, adaptive_loudness_weighting=False,
        max_target_lufs=-12.0,
    )
    assert "gain_db" in metas.get("loudness", {})
    # La ref está ~-3 LUFS; sin techo el gain sería ~+15 dB → clamp al techo.
    assert metas["loudness"]["gain_db"] <= 1.0, metas["loudness"]
