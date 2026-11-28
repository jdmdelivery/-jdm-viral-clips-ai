"""Limpieza del panel (pedido de Jose, 2026-11-28): «Eliminar todos los
clips» y «Limpiar sesiones creadas».

- DELETE /clips borra TODOS los clips visibles para el usuario: registros
  en la base y archivos almacenados en el servidor (copia, derivado
  subtitulado y JPG junto al original).
- POST /sessions/limpiar-creadas borra SOLO sesiones en estado «creada»
  sin ningún clip (ni directo ni heredado por un momento); respeta la
  sesión activa, las que tienen clips y las de otros estados.
- Cableado: los botones, diálogos y funciones existen en el panel y las
  rutas que invocan existen en la API.
"""
import re
from pathlib import Path

from fastapi.testclient import TestClient
import main as apimain

client = TestClient(apimain.app)
EMAIL, PW = "limpieza@test.do", "clave-segura-123"
ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "apps" / "web" / "index.html").read_text(encoding="utf-8")
APPJS = (ROOT / "apps" / "web" / "app.js").read_text(encoding="utf-8")


def _h():
    client.post("/auth/register", json={"email": EMAIL, "password": PW})
    r = client.post("/auth/login", json={"email": EMAIL, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _sesion(h, titulo):
    r = client.post("/sessions", json={"title": titulo, "mode": "general"}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _clip(h, **kw):
    body = {"title": "Clip de limpieza", "score": 90}
    body.update(kw)
    r = client.post("/clips", json=body, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _poner_copia_servidor(cid, ruta):
    s = apimain.SessionLocal()
    try:
        c = s.get(apimain.Clip, cid)
        c.archivo_servidor = str(ruta)
        s.commit()
    finally:
        s.close()


def _fijar_estado_sesion(sid, estado):
    s = apimain.SessionLocal()
    try:
        row = s.get(apimain.LiveSession, sid)
        row.status = estado
        s.commit()
    finally:
        s.close()


def _ids_sesiones(h):
    return {x["id"] for x in client.get("/sessions", headers=h).json()}


# ---------------------------------------------------------------------------
# Eliminar todos los clips
# ---------------------------------------------------------------------------
def test_eliminar_todos_borra_registros_y_archivos(tmp_path):
    h = _h()
    sid = _sesion(h, "Sesión con clips a borrar")
    # Archivo «local» del clip con su JPG al lado (en el servidor serían las
    # rutas servibles; en la PC del trabajador no existen aquí y se saltan).
    local = tmp_path / "clip-borrar.mp4"; local.write_bytes(b"video")
    jpg = tmp_path / "clip-borrar.jpg"; jpg.write_bytes(b"img")
    # Copia guardada en el servidor (carpeta de medios aislada por conftest).
    copia = Path(apimain.CLIPS_DIR) / "copia-borrar-todos.mp4"; copia.write_bytes(b"video")
    cid1 = _clip(h, session_id=sid, file_path=str(local))
    cid2 = _clip(h, session_id=sid)
    _poner_copia_servidor(cid2, copia)
    derivado = Path(apimain.directorio_medios()) / apimain.clave_subtitulado(cid2)
    derivado.write_bytes(b"subtitulado")

    r = client.request("DELETE", "/clips", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True and d["eliminados"] >= 2 and d["archivos"] >= 3

    restantes = client.get(f"/clips?session_id={sid}", headers=h).json()
    assert restantes == []
    assert not local.exists() and not jpg.exists()
    assert not copia.exists() and not derivado.exists()


def test_eliminar_todos_sin_clips_devuelve_cero():
    h = _h()
    # Primero se deja la cuenta sin clips visibles y luego el masivo es 0.
    client.request("DELETE", "/clips", headers=h)
    r = client.request("DELETE", "/clips", headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "eliminados": 0, "archivos": 0}


def test_eliminar_todos_requiere_sesion():
    assert client.request("DELETE", "/clips").status_code == 401


# ---------------------------------------------------------------------------
# Limpiar sesiones creadas
# ---------------------------------------------------------------------------
def test_limpiar_sesiones_solo_creadas_sin_clips():
    h = _h()
    vacia = _sesion(h, "Creada vacía")
    con_clip = _sesion(h, "Creada con clip")
    _clip(h, session_id=con_clip)
    con_clip_por_evento = _sesion(h, "Creada con clip por evento")
    ev = client.post("/events", json={"session_id": con_clip_por_evento, "type": "discusion",
                                      "score": 90}, headers=h).json()
    _clip(h, event_id=ev["id"])
    detenida = _sesion(h, "Detenida sin clips")
    _fijar_estado_sesion(detenida, "detenida")
    activa = _sesion(h, "Grabando sin clips")
    _fijar_estado_sesion(activa, "grabando")

    r = client.post("/sessions/limpiar-creadas", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True and vacia in d["ids"] and d["eliminadas"] == len(d["ids"])
    for protegida in (con_clip, con_clip_por_evento, detenida, activa):
        assert protegida not in d["ids"]

    ids = _ids_sesiones(h)
    assert vacia not in ids
    for protegida in (con_clip, con_clip_por_evento, detenida, activa):
        assert protegida in ids
    # El clip de la sesión protegida sigue ahí.
    assert client.get(f"/clips?session_id={con_clip}", headers=h).json()


def test_limpiar_sesiones_requiere_sesion():
    assert client.post("/sessions/limpiar-creadas").status_code == 401


# ---------------------------------------------------------------------------
# Cableado del panel: botones, diálogos y funciones
# ---------------------------------------------------------------------------
def test_panel_botones_y_dialogos_de_limpieza():
    assert "🗑 Eliminar todos los clips" in INDEX
    assert "🧹 Limpiar sesiones creadas" in INDEX
    for id_ in ("confirmar-borrar-todos", "confirmar-todos-texto", "confirmar-limpiar-sesiones"):
        assert f'id="{id_}"' in INDEX
    for fn in ("pedirEliminarTodosClips", "cancelarBorrarTodos", "confirmarBorrarTodos",
               "pedirLimpiarSesiones", "cancelarLimpiarSesiones", "confirmarLimpiarSesiones"):
        assert re.search(rf"(?:async\s+)?function\s+{fn}\s*\(", APPJS), fn
    assert 'api("DELETE", "/clips")' in APPJS
    assert 'api("POST", "/sessions/limpiar-creadas")' in APPJS
    # El conteo de la confirmación sale de la lista real de clips.
    assert "/clips?limit=500" in APPJS
