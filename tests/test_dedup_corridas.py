"""Dedup de la ingesta en vivo ACOTADA a la corrida de grabación.

Bug 2026-11-28 (sesión #34 de Jose): `live_events_ingest` deduplicaba cada
evento entrante contra TODOS los eventos guardados de la sesión. Como cada
grabación nueva reinicia la línea de tiempo del trabajador en 0, los
momentos de la corrida nueva solapaban (>70%) con los de corridas
anteriores de la MISMA sesión, se marcaban duplicados y sus clips se
descartaban en silencio: la sesión reutilizada no generaba clips nuevos.

Corrección: la dedup solo compara contra eventos/clips de la corrida en
curso. El payload no trae id de corrida; el marcador es
LiveSession.started_at, que el complete de «iniciar_grabacion» re-fija al
confirmarse CADA inicio: pertenecen a la corrida actual las filas con
created_at >= started_at. Sin started_at (la sesión nunca confirmó un
inicio) se mantiene el criterio histórico contra todo lo guardado.

Contrato probado:
(a) Un evento de una corrida nueva que solapa con uno de una corrida
    anterior YA NO se descarta: se guarda y su clip también (incluso si
    el clip trae la misma ruta clip-radar-<marca>s.mp4 de la sesión).
(b) El mismo momento reportado dos veces DENTRO de la misma corrida se
    sigue deduplicando (evento y clip).
(c) Una sesión sin started_at mantiene el comportamiento anterior.
"""
import uuid
from datetime import timedelta

from fastapi.testclient import TestClient

import main as apimain

client = TestClient(apimain.app)
PW = "clave-segura-123"
URL_HLS = "https://8.8.8.8/live/stream.m3u8"
RUTA_CLIP = "C:/Users/thene/JDMViralClips/clips/sesion-x/clip-radar-100s.mp4"


# ---------------------------------------------------------------------------
# Utilidades (patrón de tests/test_flujo_live.py)
# ---------------------------------------------------------------------------
def _usuario():
    email = f"dedup-{uuid.uuid4().hex[:10]}@test.do"
    client.post("/auth/register", json={"email": email, "password": PW})
    r = client.post("/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _worker(h):
    r = client.post("/workers/register",
                    json={"name": "PC dedup corridas", "info": {}}, headers=h)
    assert r.status_code == 200, r.text
    return {"X-Worker-Token": r.json()["worker_token"]}


def _reclamar(wh, job_id, intentos=300):
    for _ in range(intentos):
        r = client.post("/jobs/claim", headers=wh)
        assert r.status_code == 200, r.text
        job = r.json()["job"]
        assert job is not None, f"La cola se vació antes de llegar al job {job_id}"
        if job["id"] == job_id:
            return job
        client.post(f"/jobs/{job['id']}/complete", json={"result": {}}, headers=wh)
    raise AssertionError(f"El job {job_id} no fue reclamado")


def _completar(wh, job_id, result):
    r = client.post(f"/jobs/{job_id}/complete", json={"result": result}, headers=wh)
    assert r.status_code == 200, r.text


def _sesion_estado(h, sid):
    sesiones = client.get("/sessions?limit=500", headers=h).json()
    ses = next((s for s in sesiones if s["id"] == sid), None)
    assert ses is not None, f"La sesión {sid} no aparece en GET /sessions"
    return ses


def _crear_sesion_con_fuente(h):
    r = client.post("/sessions", json={"title": "Sesión dedup", "mode": "general"}, headers=h)
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    r = client.post(f"/sessions/{sid}/sources", json={"url": URL_HLS}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["allowed"] is True, r.text
    return sid


def _iniciar(h, wh, sid):
    """start + claim/complete de iniciar_grabacion: la sesión queda
    «grabando» y started_at se (re)fija al instante de ESTA corrida."""
    r = client.post(f"/sessions/{sid}/start", headers=h)
    assert r.status_code == 200, r.text
    job = _reclamar(wh, r.json()["job_id"])
    assert job["type"] == "iniciar_grabacion"
    _completar(wh, job["id"], {"estado": "grabando", "bytes": 120000, "tiene_video": True})
    ses = _sesion_estado(h, sid)
    assert ses["status"] == "grabando", ses
    assert ses["started_at"] is not None, ses
    return ses["started_at"]


def _detener(h, wh, sid):
    r = client.post(f"/sessions/{sid}/stop", headers=h)
    assert r.status_code == 200, r.text
    job = _reclamar(wh, r.json()["job_id"])
    assert job["type"] == "detener_grabacion"
    _completar(wh, job["id"], {"estado": "detenida", "bytes": 130000,
                               "grabacion_completa": "C:/grabaciones/completa.mp4"})
    assert _sesion_estado(h, sid)["status"] == "detenida"


def _ingestar(wh, sid, eventos, clips):
    r = client.post(f"/workers/sessions/{sid}/live-events",
                    json={"events": eventos, "clips": clips}, headers=wh)
    assert r.status_code == 200, r.text
    return r.json()


def _evento(inicio, fin, score=90):
    return {"start_s": inicio, "end_s": fin, "type": "discusion",
            "mode": "general", "score": score, "breakdown": {}}


def _clip(score=90):
    return {"event_index": 0, "file_path": RUTA_CLIP, "format": "9:16",
            "duration_s": 60.0, "score": score, "title": "Momento radar",
            "titles": {}, "subtitles": False}


def _envejecer_corrida(sid, horas=2):
    """Retrocede created_at de eventos y clips de la sesión: la corrida
    anterior ocurrió hace horas, no en el mismo segundo que la nueva."""
    s = apimain.SessionLocal()
    try:
        antes = apimain.now() - timedelta(hours=horas)
        for e in s.query(apimain.Event).filter_by(session_id=sid).all():
            e.created_at = antes
        for c in s.query(apimain.Clip).filter_by(session_id=sid).all():
            c.created_at = antes
        s.commit()
    finally:
        s.close()


def _eventos(h, sid):
    return client.get(f"/events?session_id={sid}&limit=500", headers=h).json()


def _clips(h, sid):
    return [c for c in client.get("/clips?limit=500", headers=h).json()
            if c["session_id"] == sid]


# ---------------------------------------------------------------------------
# (a) La corrida nueva NO se deduplica contra la anterior
# ---------------------------------------------------------------------------
def test_corrida_nueva_no_deduplica_contra_corrida_anterior():
    h = _usuario(); wh = _worker(h)
    sid = _crear_sesion_con_fuente(h)

    # Corrida 1: momento [100,160] con su clip. Se guarda.
    _iniciar(h, wh, sid)
    d = _ingestar(wh, sid, [_evento(100, 160)], [_clip()])
    assert d["eventos_guardados"] == 1 and d["eventos_duplicados"] == 0, d
    assert d["clips_guardados"] == 1, d

    # La grabación se detiene; la corrida 1 queda en el pasado.
    _detener(h, wh, sid)
    _envejecer_corrida(sid)

    # Corrida 2 (misma sesión): la línea de tiempo reinicia en 0 y el radar
    # detecta un momento [105,165] que solapa 91% con el de la corrida 1.
    # NO es el mismo momento: debe guardarse, y su clip también, aunque el
    # trabajador lo nombre con la misma ruta de la carpeta de la sesión.
    _iniciar(h, wh, sid)
    d = _ingestar(wh, sid, [_evento(105, 165, score=88)], [_clip(score=88)])
    assert d["eventos_guardados"] == 1, (
        f"El momento de la corrida nueva se descartó como duplicado: {d}")
    assert d["eventos_duplicados"] == 0, d
    assert d["clips_guardados"] == 1, (
        f"El clip de la corrida nueva se descartó: {d}")
    assert len(_eventos(h, sid)) == 2
    assert len(_clips(h, sid)) == 2


# ---------------------------------------------------------------------------
# (b) Dentro de la misma corrida la dedup sigue funcionando
# ---------------------------------------------------------------------------
def test_duplicado_dentro_de_la_misma_corrida_se_deduplica():
    h = _usuario(); wh = _worker(h)
    sid = _crear_sesion_con_fuente(h)
    _iniciar(h, wh, sid)

    d = _ingestar(wh, sid, [_evento(100, 160)], [_clip()])
    assert d["eventos_guardados"] == 1 and d["clips_guardados"] == 1, d

    # El trabajador re-reporta el MISMO momento de ESTA corrida (solape
    # total) con su clip: evento y clip se deduplican.
    d = _ingestar(wh, sid, [_evento(102, 158)], [_clip()])
    assert d["eventos_guardados"] == 0 and d["eventos_duplicados"] == 1, d
    assert d["clips_guardados"] == 0, d
    assert len(_eventos(h, sid)) == 1
    assert len(_clips(h, sid)) == 1


# ---------------------------------------------------------------------------
# (c) Sin started_at, el comportamiento histórico no cambia
# ---------------------------------------------------------------------------
def test_sin_started_at_dedup_historica_contra_toda_la_sesion():
    h = _usuario(); wh = _worker(h)
    r = client.post("/sessions", json={"title": "Sesión sin grabar", "mode": "general"},
                    headers=h)
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    assert _sesion_estado(h, sid)["started_at"] is None

    d = _ingestar(wh, sid, [_evento(10, 20)], [_clip()])
    assert d["eventos_guardados"] == 1 and d["clips_guardados"] == 1, d
    d = _ingestar(wh, sid, [_evento(10, 20)], [_clip()])
    assert d["eventos_guardados"] == 0 and d["eventos_duplicados"] == 1, d
    assert d["clips_guardados"] == 0, d
    assert len(_eventos(h, sid)) == 1
    assert len(_clips(h, sid)) == 1
