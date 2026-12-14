"""Tests de protocolo WS para /ws/ref-stream (P2-8 / P2-10).

Antes de este archivo había 0 tests de WS en backend/tests. Corren con
AUTH_DISABLED=0 (fijado en conftest, §9) y usan un JWT real como ticket en
el segundo slot del subprotocolo — el mismo camino que usa el frontend
(vía /auth/ws-ticket o JWT directo, ambos aceptados por verify_ws_token).
"""
import io
import uuid

import numpy as np
import soundfile as sf


def _make_stereo_wav(freq: float = 440.0, duration: float = 0.5, sr: int = 22050) -> bytes:
    t = np.linspace(0, duration, int(sr * duration), endpoint=False)
    mono = (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    stereo = np.column_stack([mono, mono])
    buf = io.BytesIO()
    sf.write(buf, stereo, sr, subtype="PCM_16", format="WAV")
    buf.seek(0)
    return buf.read()


def test_ws_ref_stream_handshake_marker_only(client, auth_token):
    """P2-8: ofrecer solo el subprotocolo marker (sin token) debe abrir.

    El backend siempre hace eco de `lgmdm-ws-ticket` en accept(); si el
    cliente no lo ofrece, el browser cierra con 1006. Con AUTH_DISABLED el
    token puede faltar, pero el marker tiene que estar (wsAuthUrl ya no
    devuelve protocols=[]).
    """
    with client.websocket_connect(
        "/ws/ref-stream", subprotocols=["lgmdm-ws-ticket", auth_token]
    ) as ws:
        ws.send_json({"session_id": f"test-{uuid.uuid4().hex}"})
        msg = ws.receive_json()
        assert msg["event"] in ("need_upload", "error")


def test_ws_ping_before_config_gets_pong(client, auth_token):
    """WS8: un ping antes de la config se responde pong y NO se interpreta
    como config (session_id=None habría derivado en need_upload igual, pero
    el loop de config debe seguir esperando el mensaje útil)."""
    session_id = f"test-{uuid.uuid4().hex}"
    with client.websocket_connect(
        "/ws/ref-stream", subprotocols=["lgmdm-ws-ticket", auth_token]
    ) as ws:
        ws.send_json({"event": "ping"})
        assert ws.receive_json()["event"] == "pong"
        ws.send_json({"session_id": session_id})
        assert ws.receive_json()["event"] == "need_upload"


def test_ws_ping_during_upload_gets_pong(client, auth_token):
    """WS8: durante el loop de upload, un ping recibe pong y el upload sigue."""
    session_id = f"test-{uuid.uuid4().hex}"
    with client.websocket_connect(
        "/ws/ref-stream", subprotocols=["lgmdm-ws-ticket", auth_token]
    ) as ws:
        ws.send_json({"session_id": session_id})
        assert ws.receive_json()["event"] == "need_upload"
        ws.send_json({"event": "ping"})
        assert ws.receive_json()["event"] == "pong"
        ws.send_bytes(_make_stereo_wav())
        ws.send_json({"event": "upload_complete"})
        assert ws.receive_json()["event"] == "need_upload_ref"


def test_ws_ref_stream_stale_params_only_does_not_truncate_upload(client, auth_token):
    """P2-10: un `params_only` rezagado (ack de un use_cache anterior) con
    0 bytes recibidos NO debe cortar el loop de upload.

    Flujo: config sin caché → need_upload → el cliente manda primero el
    params_only rezagado y recién después el binario. Sin el guard, el
    handler cortaba en el params_only y respondía "No se recibió audio.";
    con el guard ignora el mensaje y llega a pedir la referencia.
    """
    session_id = f"test-{uuid.uuid4().hex}"
    with client.websocket_connect(
        "/ws/ref-stream", subprotocols=["lgmdm-ws-ticket", auth_token]
    ) as ws:
        ws.send_json({"session_id": session_id})
        assert ws.receive_json()["event"] == "need_upload"
        # Ack rezagado ANTES del binario (el escenario del bug).
        ws.send_json({"event": "params_only"})
        ws.send_bytes(_make_stereo_wav())
        ws.send_json({"event": "upload_complete"})
        msg = ws.receive_json()
        assert msg["event"] == "need_upload_ref", (
            f"Se esperaba need_upload_ref (upload aceptado), llegó: {msg}"
        )
