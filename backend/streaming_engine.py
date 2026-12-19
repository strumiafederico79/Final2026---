"""
Motor de mastering en tiempo real / streaming.
Procesa el audio en bloques (chunks) entregando PCM float32 y métricas completas
(LUFS, peak, RMS, correlación estéreo, GR multibanda, GR banda ancha y
glue) para visualización en vivo sin bloquear la interfaz.

Optimizaciones de CPU:
- Chunks de 4s por defecto (antes 2s) — mitad de llamadas a apply_mastering_chain
- LUFS integrado solo cada 4 chunks — el cálculo es costoso y no cambia tanto chunk a chunk
- FFT con N_FFT=1024 (antes 2048) — suficiente resolución para 32 bandas visuales
- recommend_dynamic_eq cada 8s (antes 6s)
- true_peak y mono_compat solo cada 8 chunks

Nota sobre overlap y potencia de 2 (informe DSP agente 2): el
DEFAULT_OVERLAP_SECONDS es contexto TEMPORAL para calentar los filtros IIR
del chunk siguiente (sosfiltfilt corre por chunk sobre contexto+bloque), NO
un overlap-add de FFT. Por eso ningún constraint de potencia de 2 aplica ni
al tamaño de chunk ni al overlap — ambos pueden ser cualquier número de
muestras. La única FFT del camino de métricas usa N_FFT=1024 fijo (2^10,
ya potencia de 2), independiente del tamaño de chunk.
"""
import time

import numpy as np  # type: ignore

try:
    from .mastering import (
        apply_mastering_chain,
        measure_lufs_integrated,
        measure_lufs_power_fallback,
        mono_compatibility_db,
        recommend_dynamic_eq,
        stereo_correlation,
        true_peak_dbfs,
    )
except ImportError:  # pragma: no cover - fallback for direct script execution
    from mastering import (
        apply_mastering_chain,
        measure_lufs_integrated,
        measure_lufs_power_fallback,
        mono_compatibility_db,
        recommend_dynamic_eq,
        stereo_correlation,
        true_peak_dbfs,
    )

# El ProcessPoolExecutor anterior se creaba al importar el módulo aunque no se usaba.
# En Python 3.14 eso puede dejar semáforos IPC pendientes al terminar el proceso.
# El streaming actual procesa por bloques sin usar ese pool global, así que se elimina
# la creación eager y se conserva una API de shutdown idempotente para el lifecycle.

def shutdown_chain_pool() -> None:
    return None


CHUNK_SECONDS_DEFAULT = 4.0        # era 2.0 — mitad de chunks = mitad de DSP calls
# Overlap de contexto: cada chunk se procesa concatenando los últimos
# DEFAULT_OVERLAP_SECONDS del chunk anterior, y sólo se emite la parte que
# corresponde a los samples propios del chunk (`out_block` arranca en
# `overlap_samples`). Así los filtros IIR arrancan con estado caliente y NO se
# pierde ni se repite ni una muestra: los chunks son contiguos en el tiempo.
#
# BUGFIX: antes había además un crossfade coseno de 50ms entre "la cola del
# chunk anterior" y "la cabeza del actual". Esos dos operandos cubrían intervalos
# de entrada DISTINTOS ([end-50ms, end), ya emitido, contra [end, end+50ms)), así
# que en j=0 salía la muestra de hace 50 ms a nivel completo: el audio saltaba
# hacia atrás y el inicio de cada chunk entraba atenuado. Un glitch cada
# CHUNK_SECONDS_DEFAULT. Un crossfade sólo tiene sentido si ambos operandos
# cubren el MISMO intervalo, y acá no lo hacen — se elimina.
DEFAULT_OVERLAP_SECONDS = 0.05     # 50ms — suficiente para preview (era 100ms)
DYNAMIC_EQ_DETECT_SECONDS_DEFAULT = 8.0  # era 6.0
_LUFS_EVERY_N_CHUNKS = 4           # LUFS integrado cada 4 chunks
_HEAVY_METRICS_EVERY_N = 8         # true_peak y mono_compat cada 8 chunks
_FFT_SIZE = 1024                   # era 2048 — suficiente para 32 bandas visuales


def iter_mastering_chunks(audio: np.ndarray, sr: int,
                          chunk_seconds: float = CHUNK_SECONDS_DEFAULT,
                          overlap_seconds: float = DEFAULT_OVERLAP_SECONDS,
                          detect_dynamic_eq: bool = True,
                          dynamic_eq_detect_seconds: float = DYNAMIC_EQ_DETECT_SECONDS_DEFAULT,
                          **chain_params):
    """
    Yields (processed_block, metrics_dict) for each chunk.

    Para reducir artefactos entre bloques, el motor procesa cada chunk con un
    pequeño contexto del chunk anterior (solapamiento temporal). Esto mejora la
    continuidad del procesamiento sin cambiar la API pública.

    Si `detect_dynamic_eq=True` (default), cada `dynamic_eq_detect_seconds`
    se corre `recommend_dynamic_eq` sobre el bloque crudo (antes de la cadena).
    """
    if audio is None:
        return

    if audio.ndim == 1:
        audio_2d = audio[np.newaxis, :]
        input_is_mono = True
    elif audio.ndim == 2:
        audio_2d = audio
        input_is_mono = False
    else:
        raise ValueError("audio debe ser mono o estéreo (1D/2D)")

    total_samples = int(audio_2d.shape[-1])
    chunk_samples = max(1, int(chunk_seconds * sr))
    overlap_samples = max(0, int(overlap_seconds * sr))
    overlap_samples = min(overlap_samples, max(1, chunk_samples // 2))
    n_chunks = int(np.ceil(total_samples / chunk_samples))

    # El contexto de overlap se alimenta al final de cada chunk con las últimas
    # muestras de ENTRADA del bloque (ver el `context = ...` al final del loop).
    # Es lo que necesitan los filtros IIR para arrancar el siguiente chunk con
    # estado caliente, coherente con lo que ya entró/emitió (comentario módulo).

    context = np.zeros((audio_2d.shape[0], overlap_samples), dtype=np.float32)

    # FIX (recomendación #1 — gap (a) resuelto): TRAILING context. Además del
    # contexto DELANTERO (que calienta los filtros IIR), se procesan
    # `trailing_samples` del chunk SIGUIENTE y se descartan: así el lookahead
    # del limiter "ve" los picos que cruzan el borde y su curva de ganancia al
    # final del chunk matchea el single-pass. Sin esto el detector quedaba
    # ciego al futuro y el error de paridad se concentraba en los últimos
    # ~12 ms de cada chunk (medido: rms 0.16 con material transiente —
    # audible como micro-escalón del nivel en cada borde). El trailing es
    # simétrico al leading (50 ms): cubre la ventana del detector del limiter
    # de la cadena (lookahead 5 ms + 7·attack 1 ms = 12 ms) con margen 4×.
    # Cubre attack_ms ≤ ~6 ms; un attack mayor en streaming requeriría
    # agrandarlo (ver test_parity_golden).
    trailing_samples = overlap_samples

    # FIX (informe DSP agente 2 — TODO de largo plazo resuelto): estado del
    # limiter ENTRE chunks. El release del seguidor se reiniciaba en cada
    # chunk (prev saltaba al target del primer sample) → un pico justo antes
    # del borde dejaba la reducción a medias y el chunk siguiente arrancaba
    # sin el trailing del release — un mini-escalón de nivel por chunk. Ahora
    # la cadena recibe un dict de estado que `limiter()` muta in-place; el
    # estado se captura `overlap` ANTES del final del audio del chunk (donde
    # el chunk siguiente realmente arranca a procesar) y se siembra como prev
    # inicial del siguiente chunk. Dict NUEVO por generador: el estado nunca
    # cruza streams/tracks distintos.
    chain_params = dict(chain_params)

    # FIX (recomendación LANDR-gap #1, parte 2 — etapas ADAPTATIVAS):
    # NR es la etapa 0 de la cadena y re-estimaba su perfil de ruido POR
    # CHUNK (la cabeza de cada chunk es música en los chunks 2..N, no
    # ruido) → el preview variaba de carácter de chunk a chunk y divergía
    # del render final. Como es la PRIMERA etapa, se pre-aplica UNA vez
    # sobre el buffer completo (perfil del inicio del material — lo mismo
    # que hace el render final con el track entero) y los chunks siguen con
    # nr_bypass=True. La aproximación restante es material (crop vs track
    # completo) — inherente al preview, documentada en test_parity_golden.
    #
    # tonal_balance NO se pre-aplica: analiza el audio DENTRO de la cadena
    # (post-comp), no el material crudo — pre-aplicarla sobre el audio raw
    # la ubicaría en la posición equivocada. En su lugar, su estado de
    # espectro Welch se ACUMULA entre chunks (ver auto_tonal_balance):
    # cada chunk deriva bandas del material visto hasta acá — convergen
    # monótonamente a las del render final en vez de flapear por chunk.
    if chain_params.get("tonal_balance_bypass") is False:
        chain_params["tonal_balance_state"] = {}

    # NR (etapa 0 de la cadena): pre-aplicada UNA vez sobre el buffer
    # completo — cada chunk re-estimaba su perfil de ruido LOCAL (la cabeza
    # de los chunks 2..N es música, no ruido). Con nr_bypass=True en los
    # chunks ya no se repite. La aproximación restante es material (crop vs
    # track completo) — inherente al preview, documentada en test_parity_golden.
    if chain_params.get("nr_bypass") is False:
        try:
            from mastering import noise_reduction as _nr
            _nr_sec = float(chain_params.get("nr_noise_sample_sec", 0.5) or 0.5)
            audio_2d = np.asarray(
                _nr(audio_2d, sr,
                    strength=float(chain_params.get("nr_strength", 0.5)),
                    noise_sample_sec=_nr_sec),
                dtype=np.float32,
            )
            # Ya aplicada al buffer completo: los chunks no deben repetirla.
            chain_params["nr_bypass"] = True
        except Exception:
            pass  # error en el NR del buffer → la cadena la corre por chunk (comportamiento anterior)

    chain_params["limiter_state"] = {
        "capture_back_samples": overlap_samples + trailing_samples,
    } if overlap_samples > 0 else {}

    dynamic_eq_recommendation = None
    last_dynamic_eq_detect_time = -float(dynamic_eq_detect_seconds)

    _last_lufs = -70.0
    _last_true_peak = -70.0
    _last_mono_compat = 0.0
    _last_corr = 0.0
    _fft_window = np.hanning(_FFT_SIZE).astype(np.float32)
    # Bandas log FFT — dependen solo de sr y _FFT_SIZE (constantes para todo el
    # stream). Se precomputan una vez fuera del loop, no por cada chunk.
    # FIX (informe DSP agente 2): las MÁSCARAS de banda también son constantes
    # por stream — antes se reconstruían 32 máscaras booleanas por chunk.
    freqs = np.fft.rfftfreq(_FFT_SIZE, 1.0 / sr)
    N_BANDS = 32
    edges = np.logspace(np.log10(20.0), np.log10(20000.0), N_BANDS + 1)
    freq_edges = [round(e, 1) for e in edges.tolist()]
    band_masks = [(freqs >= edges[b]) & (freqs < edges[b + 1]) for b in range(N_BANDS)]
    # Curva dB completa en log-frecuencia para interpolar bandas SIN bins
    # (mismo enfoque que mastering._log_band_average_db — ver el fix abajo).
    log_freqs = np.log10(np.maximum(freqs, 1e-6))

    for i in range(n_chunks):
        start = i * chunk_samples
        end = min(start + chunk_samples, total_samples)
        block = audio_2d[:, start:end]
        if block.shape[-1] == 0:
            continue

        block = np.asarray(block, dtype=np.float32)
        if overlap_samples > 0 and context.shape[-1] > 0:
            # FIX (recomendación #1): trailing context — los primeros
            # `trailing_samples` del chunk SIGUIENTE entran al procesado para
            # que el lookahead del limiter vea los picos que cruzan el borde;
            # se descartan al emitir (out_block termina en overlap+block_len).
            tail = audio_2d[:, end:min(end + trailing_samples, total_samples)]
            if tail.shape[-1] > 0:
                combined = np.concatenate([context, block, tail], axis=1)
            else:
                combined = np.concatenate([context, block], axis=1)
        else:
            combined = block

        _t0 = time.perf_counter()
        processed, chain_meters = apply_mastering_chain(combined, sr, **chain_params)
        processed = np.asarray(processed, dtype=np.float32)
        # Métrica de back-pressure (informe DSP agente 2): cuánto tardó el DSP
        # de ESTE chunk. Junto con queue_depth (master_stream_to_pcm) permite
        # diagnosticar en vivo si el stream consume más CPU de la que produce
        # (underruns) o si el cliente va a remolque.
        _chunk_ms = (time.perf_counter() - _t0) * 1000.0

        # Extraer el bloque útil (sin el overlap de contexto)
        if overlap_samples > 0 and processed.shape[-1] > overlap_samples:
            out_block = processed[:, overlap_samples:overlap_samples + block.shape[-1]]
        else:
            out_block = processed[:, :block.shape[-1]]

        if out_block.shape[-1] < block.shape[-1]:
            pad = np.zeros((out_block.shape[0], block.shape[-1] - out_block.shape[-1]), dtype=np.float32)
            out_block = np.concatenate([out_block, pad], axis=1)

        # ── Sin crossfade entre chunks ──────────────────────────────────────
        # `out_block` arranca en `overlap_samples`, o sea que ya es sample-
        # alineado con el audio de entrada: el chunk i termina exactamente
        # donde empieza el i+1. Mezclar acá la "cola" del chunk anterior
        # (que cubría [end-50ms, end), ya emitido) con la cabeza del actual
        # habría reemitido 50 ms viejos a nivel completo — un glitch cada
        # CHUNK_SECONDS. Ver comentario de módulo.

        # (El contexto para el siguiente chunk se actualiza al final del loop,
        # con las últimas muestras de ENTRADA — es lo que necesitan los filtros
        # IIR para arrancar con estado caliente.)

        if input_is_mono:
            out_block = out_block[0]

        # BUGFIX (mono-sum en medidores): peak/rms se medían sobre el mono
        # (`out_block.mean(axis=0)`), que CANCELA material en antifase. Peak =
        # máximo entre canales (defínición estándar) y rms = potencia total
        # (todos los canales) — igual que el VU pre/post-limiter de la cadena.
        x_all = np.asarray(out_block, dtype=np.float64)
        peak = float(np.max(np.abs(x_all))) if x_all.size else 0.0
        rms = float(np.sqrt(np.mean(x_all ** 2))) if x_all.size else 0.0
        peak_db = float(20.0 * np.log10(peak + 1e-9))
        rms_db  = float(20.0 * np.log10(rms  + 1e-9))

        # LUFS — costoso, solo cada N chunks
        if i % _LUFS_EVERY_N_CHUNKS == 0:
            # BUGFIX: el fallback era `rms_db - 0.691` (mono, sin K-weighting)
            # mostrado al frontend como "LUFS". Ahora usa el fallback canónico
            # de potencia por canal (measure_lufs_power_fallback).
            try:
                v = measure_lufs_integrated(out_block, sr)
                _last_lufs = v if np.isfinite(v) else measure_lufs_power_fallback(out_block, sr)
            except Exception:
                _last_lufs = measure_lufs_power_fallback(out_block, sr)
        lufs_chunk = _last_lufs

        # Correlación estéreo — liviana, cada chunk
        try:
            _last_corr = stereo_correlation(out_block)
        except Exception:
            pass
        corr = _last_corr

        # True peak y mono compat — costosos, solo cada N chunks
        if i % _HEAVY_METRICS_EVERY_N == 0:
            try:
                _last_true_peak = true_peak_dbfs(out_block, sr)
            except Exception:
                _last_true_peak = peak_db
            try:
                _last_mono_compat = mono_compatibility_db(out_block)
            except Exception:
                _last_mono_compat = 0.0
        true_peak = _last_true_peak
        mono_compat = _last_mono_compat

        # Dynamic EQ detection
        if detect_dynamic_eq:
            current_time_sec = start / sr
            if current_time_sec - last_dynamic_eq_detect_time >= dynamic_eq_detect_seconds:
                try:
                    dynamic_eq_recommendation = recommend_dynamic_eq(block, sr)
                except Exception:
                    pass
                last_dynamic_eq_detect_time = current_time_sec

        # FFT compacta — 32 bandas log, N_FFT=1024
        try:
            mono_fft = (out_block.mean(axis=0) if out_block.ndim == 2 else out_block).astype(np.float32)
            if len(mono_fft) >= _FFT_SIZE:
                frame = mono_fft[-_FFT_SIZE:]
            else:
                frame = np.pad(mono_fft, (_FFT_SIZE - len(mono_fft), 0))
            spectrum = np.abs(np.fft.rfft(frame * _fft_window))
            # FIX (informe DSP agente 2): dos bugs heredados del path de
            # análisis, ya documentados y corregidos en
            # mastering._log_band_average_db:
            # 1) Bandas sin bins → -180 dB. Con N_FFT=1024 el bin de FFT mide
            #    sr/1024 (43 Hz @ 44.1k): las bandas log más graves (20-25,
            #    25-32, 32-40 Hz) son más angostas que el bin y quedaban SIN
            #    ningún bin adentro → valían 0.0 → 20·log10(1e-9) = -180 dB:
            #    dientes de sierra en el extremo grave del espectro en vivo.
            #    Ahora se interpolan en log-frecuencia desde los bins vecinos.
            # 2) Promedio de MAGNITUD lineal → ahora promedia ENERGÍA (RMS de
            #    magnitudes), igual que el path canónico, para que el espectro
            #    en vivo y el de /spectrum midan lo mismo para el mismo audio.
            mag_db_full = 20.0 * np.log10(spectrum + 1e-9)
            bands_db = []
            for b in range(N_BANDS):
                mask = band_masks[b]
                if mask.any():
                    energy = float(np.sqrt(np.mean(spectrum[mask] ** 2)))
                    val_db = 20.0 * np.log10(energy + 1e-9)
                else:
                    center = 0.5 * (edges[b] + edges[b + 1])
                    val_db = float(np.interp(np.log10(max(center, 1e-6)), log_freqs, mag_db_full))
                bands_db.append(round(val_db, 1))
            spectrum_data = {"bands_db": bands_db, "freq_edges": freq_edges}
        except Exception:
            spectrum_data = {}

        metrics = {
            "chunk_index": i,
            "n_chunks": n_chunks,
            "progress_pct": round(((i + 1) / n_chunks) * 100.0, 1),
            "peak_db": round(peak_db, 2),
            "rms_db": round(rms_db, 2),
            "lufs_momentary": round(lufs_chunk, 2),
            "true_peak_db": round(true_peak, 2),
            "mono_compatibility_db": round(mono_compat, 2),
            "stereo_correlation": round(corr, 3),
            "time_sec": round(start / sr, 2),
            "chain_meters":   chain_meters,
            "comp_gr_db": round(float(chain_meters.get("comp", {}).get("gr_db", 0.0)), 2),
            "limiter_gr_db": round(float(chain_meters.get("limiter", {}).get("gr_db", 0.0)), 2),
            "glue_gr_db": round(float(chain_meters.get("glue", {}).get("gr_db", 0.0)), 2),
            "limiter_meters": chain_meters.get("limiter", {}),
            "mb_meters":      chain_meters.get("mb", {}),
            "comp_meters":    chain_meters.get("comp", {}),
            "parallel_meters": chain_meters.get("parallel", {}),
            "glue_meters":    chain_meters.get("glue", {}),
            "dyneq_meters":   chain_meters.get("dyneq", {}),
            "reso_meters":    chain_meters.get("reso", {}),
            "ms_comp_meters": chain_meters.get("ms_comp", {}),
            "tonal_balance_meters": chain_meters.get("tonal_balance", {}),
            "pre_limiter":    chain_meters.get("pre_limiter", {}),
            "post_limiter":   chain_meters.get("post_limiter", {}),
            "spectrum": spectrum_data,
            "dynamic_eq_recommendation": dynamic_eq_recommendation,
            # Back-pressure/salud del stream (informe DSP agente 2): el tiempo
            # de DSP del chunk. queue_depth lo agrega master_stream_to_pcm
            # desde la cola de prefetch. Envuelto en el evento "chunk" del WS.
            "perf": {"chunk_ms": round(_chunk_ms, 1)},
        }

        context = block[:, -overlap_samples:] if overlap_samples > 0 else np.zeros((block.shape[0], 0), dtype=np.float32)
        yield out_block, metrics


def master_stream_to_pcm(audio: np.ndarray, sr: int,
                           chunk_seconds: float = CHUNK_SECONDS_DEFAULT,
                           pcm_format: str = "float32",
                           prefetch: int = 3,
                           **chain_params):
    """
    Yields (pcm_bytes, metrics_dict) para cada chunk procesado.

    `prefetch` mantiene una pequeña cola de chunks ya procesados para amortiguar
    jitter del consumidor. El procesamiento de DSP sigue siendo secuencial y
    ordenado; no se anuncia paralelismo que el generador no realiza.

    pcm_format="int16": preview estándar (/ws/master-stream) y ref-stream
        (forzado en routers/streaming.py — el FE decodifica Int16Array)
    pcm_format="float32": default genérico del generador
    pcm_format="pcm24": signed 24-bit PCM little-endian (3 bytes/sample)
    """
    chain_params.setdefault("detect_dynamic_eq", False)

    # FIX ruff F841: audio_2d se preparaba por si audio era 1D, pero ninguna
    # función lo usa (iter_mastering_chunks recibe audio original, _to_pcm
    # maneja 1D y 2D internamente). El generador usa chunk_seconds (parámetro).

    def _to_pcm(processed: np.ndarray) -> bytes:
        block = processed.T if processed.ndim == 2 else processed
        # Soft-knee safety net (CC-2): avoids hard-clip fold-back aliasing on
        # inter-sample overshoots that survive per-chunk limiting.
        # UPDATE (post recomendación LANDR-gap #1): los DOS gaps de frontera
        # quedaron resueltos — (b) el release se lleva entre chunks via
        # `limiter_state`, y (a) el TRAILING CONTEXT de iter_mastering_chunks
        # procesa 50 ms del chunk siguiente (descartados al emitir) para que
        # el lookahead del limiter vea los picos que cruzan el borde. Este
        # soft-knee queda como red de seguridad permanente (belt-and-
        # suspenders): identity for |x| <= 0.98, gentle saturation above
        # (asymptote to 1.0, no fold-back) — cubre cualquier edge case
        # residual (p. ej. el último chunk, sin trailing disponible).
        _KNEE = 0.98
        _abs_block = np.abs(block)
        clipped = np.sign(block) * np.where(
            _abs_block > _KNEE,
            1.0 - (1.0 - _KNEE) * np.exp(-(_abs_block - _KNEE)),
            _abs_block,
        )
        if pcm_format == "int16":
            # BUGFIX: `.astype(np.int16)` TRUNCA hacia cero; el path pcm24 de
            # abajo usa np.rint (redondea). Error de cuantización sistemático en
            # el stream de preview. Se redondea igual que el 24-bit.
            return np.rint(clipped * 32767.0).astype(np.int16).tobytes()
        if pcm_format in ("pcm24", "int24"):
            # PCM lineal entero firmado de 24 bits, little-endian, intercalado.
            # El rango útil es [-8388608, 8388607].
            q = np.rint(clipped * 8388607.0).astype(np.int32)
            u = q.astype(np.uint32)
            packed = np.stack((
                u & 0xFF,
                (u >> 8) & 0xFF,
                (u >> 16) & 0xFF,
            ), axis=-1).astype(np.uint8)
            return packed.reshape(-1).tobytes()
        return clipped.astype(np.float32).tobytes()

    # Generador base (sin prefetch) — fallback y para ref-stream
    def _serial_gen():
        for processed, metrics in iter_mastering_chunks(audio, sr,
                                                        chunk_seconds=chunk_seconds,
                                                        **chain_params):
            yield _to_pcm(processed), metrics

    # Cola de prefetch secuencial: mantiene N chunks preparados para amortiguar
    # jitter del consumidor sin introducir otro scheduler de DSP.
    try:
        from collections import deque

        # BUGFIX: con prefetch <= 0 el llenado inicial ponía 0 items y el
        # `while queue` nunca iteraba → el stream emitía CERO chunks (nadie lo
        # notaba porque el default es 3 y ref-stream usa el generador serial).
        # prefetch<=0 significa "sin cola": serial directo.
        if prefetch <= 0:
            yield from _serial_gen()
            return

        queue: deque = deque()
        gen = _serial_gen()

        # Llenar la cola inicial con prefetch chunks
        for _ in range(prefetch):
            try:
                item = next(gen)
                queue.append(item)
            except StopIteration:
                break

        while queue:
            # Yield el chunk más antiguo (ya procesado)
            pcm, metrics = queue.popleft()
            # Métrica de back-pressure (informe DSP agente 2): cuántos chunks
            # ya procesados quedan en la cola de prefetch al entregar este.
            # queue_depth sostenida en 0 = el consumidor va más lento que el
            # DSP (o justo); sostenida en prefetch-1 = el DSP va a remolque
            # (candidato a underrun). Se expone en el evento "chunk" del WS.
            if isinstance(metrics, dict):
                _perf = metrics.setdefault("perf", {})
                _perf["queue_depth"] = len(queue)
                _perf["prefetch"] = prefetch
            yield pcm, metrics
            # Intentar agregar otro chunk al final de la cola
            try:
                queue.append(next(gen))
            except StopIteration:
                pass

    except Exception:
        # Fallback serial si algo falla
        yield from _serial_gen()


# Compatibilidad con integraciones existentes. Nuevo nombre canónico: master_stream_to_pcm.
master_stream_to_pcm16 = master_stream_to_pcm
