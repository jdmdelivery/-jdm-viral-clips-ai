"""v1.3.28 — ver/descargar/miniaturas desde la PC, borrado local seguro,
eliminar rechazados, limpieza automática (apagada por defecto) y tope de
4 publicaciones diarias."""
import json
import socket
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import main as apimain
import worker as worker_mod
from servidor_local import ServidorLocal, borrar_archivos_de_clips, ruta_permitida

client = TestClient(apimain.app)
EMAIL, PW = "v1328@test.do", "clave-segura-123"
ORIGEN = "https://jdm-viral-clips-ai.onrender.com"


def _usuario():
    client.post("/auth/register", json={"email": EMAIL, "password": PW})
    r = client.post("/auth/login", json={"email": EMAIL, "password": PW})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _worker(h):
    d = client.post("/workers/register", json={"name": "PC 1328", "info": {}}, headers=h).json()
    return d["id"], {"X-Worker-Token": d["worker_token"]}


def _cfg(clave, valor):
    s = apimain.SessionLocal()
    try:
        apimain._cfg_set(s, clave, valor); s.commit()
    finally:
        s.close()


def _clip(**kw):
    s = apimain.SessionLocal()
    try:
        datos = {"file_path": "C:\\JDM\\clips\\x.mp4", "score": 85, "title": "c1328", "duration_s": 30.0}
        datos.update(kw)
        c = apimain.Clip(**datos); s.add(c); s.commit(); return c.id
    finally:
        s.close()


def _existe(cid):
    s = apimain.SessionLocal()
    try:
        return s.get(apimain.Clip, cid) is not None
    finally:
        s.close()


def _jobs_borrado():
    s = apimain.SessionLocal()
    try:
        return [json.loads(j.payload)["rutas"] for j in
                s.query(apimain.Job).filter_by(type="eliminar_archivos_locales", status="pendiente").all()]
    finally:
        s.close()


# ---------- Servidor local del motor ----------
def _puerto_libre():
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0)); return so.getsockname()[1]


@pytest.fixture
def servidor(tmp_path):
    clips = tmp_path / "clips"; clips.mkdir()
    (clips / "a.mp4").write_bytes(bytes(range(256)) * 4)
    (clips / "a.jpg").write_bytes(b"\xff\xd8jpg")
    (tmp_path / "secreto.mp4").write_bytes(b"fuera")
    srv = ServidorLocal({"carpeta_clips": str(clips), "puerto_local": _puerto_libre()}, "1.3.28", ORIGEN)
    assert srv.iniciar()
    yield srv, clips, tmp_path
    srv.httpd.shutdown()


def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_servidor_local_solo_127_y_con_token(servidor):
    srv, clips, _ = servidor
    assert srv.url_base().startswith("http://127.0.0.1:")
    assert srv.httpd.server_address[0] == "127.0.0.1"
    assert _get(f"{srv.url_base()}/ping?t=malo")[0] == 403
    codigo, cab, cuerpo = _get(f"{srv.url_base()}/ping?t={srv.token}", {"Origin": ORIGEN})
    assert codigo == 200 and b"1.3.28" in cuerpo
    assert cab.get("Access-Control-Allow-Origin") == ORIGEN
    assert cab.get("Access-Control-Allow-Private-Network") == "true"
    # Otra web no recibe permiso CORS.
    assert "Access-Control-Allow-Origin" not in _get(f"{srv.url_base()}/ping?t={srv.token}",
                                                     {"Origin": "https://malo.example"})[1]


def test_servidor_local_sirve_video_con_rango_y_descarga(servidor):
    from urllib.parse import quote
    srv, clips, tmp = servidor
    base = f"{srv.url_base()}/archivo?t={srv.token}&ruta="
    codigo, cab, cuerpo = _get(base + quote(str(clips / "a.mp4")), {"Range": "bytes=0-9"})
    assert codigo == 206 and cuerpo == bytes(range(10)) and cab["Content-Range"] == "bytes 0-9/1024"
    codigo, cab, cuerpo = _get(base + quote(str(clips / "a.mp4")) + "&descargar=1")
    assert codigo == 200 and len(cuerpo) == 1024 and "attachment" in cab["Content-Disposition"]
    assert _get(base + quote(str(clips / "a.jpg")))[1]["Content-Type"] == "image/jpeg"
    # Fuera de la carpeta de clips o archivos que no son video/imagen: nunca.
    assert _get(base + quote(str(tmp / "secreto.mp4")))[0] == 404
    assert _get(base + quote(str(clips / ".." / "secreto.mp4")))[0] == 404


def test_ruta_permitida_protege_grabaciones(tmp_path):
    (tmp_path / "grabacion_completa.mp4").write_bytes(b"x")
    (tmp_path / "notas.txt").write_text("x")
    assert ruta_permitida(tmp_path / "grabacion_completa.mp4", [tmp_path]) is None
    assert ruta_permitida(tmp_path / "notas.txt", [tmp_path]) is None


# ---------- Borrado en la PC ----------
def test_borrado_local_solo_dentro_de_clips(tmp_path):
    clips = tmp_path / "clips"; clips.mkdir()
    for nombre in ("c.mp4", "c.jpg", "c.subtitulado.mp4", "c.subtitulos.json", "c.subtitulos.ass", "otro.mp4"):
        (clips / nombre).write_bytes(b"x")
    fuera = tmp_path / "fuera.mp4"; fuera.write_bytes(b"x")
    borrados, omitidos = borrar_archivos_de_clips([str(clips / "c.mp4"), str(fuera)], [str(clips)])
    assert sorted(borrados) == ["c.jpg", "c.mp4", "c.subtitulado.mp4", "c.subtitulos.ass", "c.subtitulos.json"]
    assert (clips / "otro.mp4").is_file() and fuera.is_file()
    assert str(fuera) in omitidos


def test_job_eliminar_archivos_locales(tmp_path):
    clips = tmp_path / "clips"; clips.mkdir(); (clips / "z.mp4").write_bytes(b"x")
    r = worker_mod.procesar({"type": "eliminar_archivos_locales", "payload": {"rutas": [str(clips / "z.mp4")]}},
                            {"carpeta_clips": str(clips)}, None)
    assert r["borrados"] == 1 and not (clips / "z.mp4").exists()


def test_cambiar_carpeta_recuerda_la_anterior(tmp_path):
    import almacen_local
    viejo = tmp_path / "viejo" / "clips"; viejo.mkdir(parents=True)
    cfg_path = tmp_path / "worker-config.json"
    cfg = {"carpeta_clips": str(viejo), "carpeta_grabaciones": str(tmp_path / "viejo" / "grabaciones")}
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    assert almacen_local.aplicar_carpeta(cfg, cfg_path, str(tmp_path / "nuevo"))[0]
    assert cfg["carpetas_clips_anteriores"] == [str(viejo)]


# ---------- API ----------
def test_latido_publica_servidor_local_al_panel():
    h = _usuario(); wid, wh = _worker(h)
    client.post("/workers/heartbeat", headers=wh, json={"version": "1.3.28", "almacen_local": {
        "bytes_total": 1, "videos": 1, "libre_bytes": 5 * 1024 ** 3,
        "local_url": "http://127.0.0.1:8765", "local_token": "tok"}})
    m = next(x for x in client.get("/almacen-local", headers=h).json()["motores"] if x["worker_id"] == wid)
    assert m["local_url"] == "http://127.0.0.1:8765" and m["local_token"] == "tok"


def test_eliminar_clip_pide_borrar_el_archivo_en_la_pc():
    h = _usuario(); cid = _clip(file_path="C:\\JDM\\clips\\borrar-uno.mp4")
    assert client.delete(f"/clips/{cid}", headers=h).status_code == 200
    assert ["C:\\JDM\\clips\\borrar-uno.mp4"] in _jobs_borrado()


def test_eliminar_rechazados_respeta_pendientes():
    h = _usuario()
    rechazado = _clip(status="descartado", file_path="C:\\JDM\\clips\\rech.mp4")
    pendiente = _clip(status="descartado")
    aprobado = _clip(status="aprobado")
    s = apimain.SessionLocal()
    try:
        s.add(apimain.Publication(clip_id=pendiente, platform="youtube", status="programada")); s.commit()
    finally:
        s.close()
    r = client.post("/clips/eliminar-rechazados", headers=h).json()
    assert r["eliminados"] >= 1
    assert not _existe(rechazado) and _existe(pendiente) and _existe(aprobado)
    assert any("C:\\JDM\\clips\\rech.mp4" in rutas for rutas in _jobs_borrado())


@pytest.fixture
def limpieza_off():
    _cfg("limpieza_auto", None); _cfg("limpieza_ultima", None)
    yield
    _cfg("limpieza_auto", None); _cfg("limpieza_ultima", None)


def test_limpieza_desactivada_por_defecto_y_validada(limpieza_off):
    h = _usuario()
    assert client.get("/limpieza", headers=h).json()["activo"] is False
    assert client.put("/limpieza", json={"activo": True, "dias": 10}, headers=h).status_code == 400
    viejo = _clip()
    s = apimain.SessionLocal()
    try:
        c = s.get(apimain.Clip, viejo); c.created_at = datetime.now(timezone.utc) - timedelta(days=90); s.commit()
        assert apimain.limpieza_tick(s) == 0
    finally:
        s.close()
    assert _existe(viejo)


def test_limpieza_activada_nunca_borra_aprobados_ni_pendientes(limpieza_off):
    h = _usuario()
    viejo, aprobado, publicado, reciente = _clip(), _clip(status="aprobado"), _clip(), _clip()
    s = apimain.SessionLocal()
    try:
        hace = datetime.now(timezone.utc) - timedelta(days=20)
        for cid in (viejo, aprobado, publicado):
            s.get(apimain.Clip, cid).created_at = hace
        s.add(apimain.Publication(clip_id=publicado, platform="youtube", status="publicado")); s.commit()
    finally:
        s.close()
    assert client.put("/limpieza", json={"activo": True, "dias": 15}, headers=h).json()["activo"] is True
    s = apimain.SessionLocal()
    try:
        assert apimain.limpieza_tick(s) >= 1
        assert apimain.limpieza_tick(s) == 0  # una vez al día
    finally:
        s.close()
    assert not _existe(viejo)
    assert _existe(aprobado) and _existe(publicado) and _existe(reciente)


def test_maximo_cuatro_publicaciones_diarias(monkeypatch):
    h = _usuario()
    assert client.put("/publicacion/horarios", json={"horarios": ["08:00", "10:00", "14:00", "18:00", "21:00"]},
                      headers=h).status_code == 400
    _cfg("publicacion_horarios", None); _cfg("autopilot_activo", True); _cfg("autopilot_plataformas", ["youtube"])
    _cfg("autopilot_timezone", "America/Santo_Domingo")
    s = apimain.SessionLocal()
    try:
        s.add(apimain.SocialAccount(platform="youtube", account_name="prueba-1328", status="conectado")); s.commit()
        tz = ZoneInfo("America/Santo_Domingo")
        ahora = datetime.now(tz).replace(hour=21, minute=1, second=0, microsecond=0)
        hoy = ahora.date().isoformat()
        cid = _clip(score=950, archivo_servidor="r2://b/x.mp4")
        turnos = {f"{hoy} 0{i}:00": {"clip_id": None, "estado": "publicado"} for i in range(4)}
        turnos[f"{hoy} 21:00"] = {"clip_id": cid, "estado": "seleccionado"}
        apimain._cfg_set(s, "publicacion_turnos", turnos); s.commit()
        publicados = []
        monkeypatch.setattr(apimain, "_publicar_clip", lambda *a: publicados.append(a) or True)
        acciones = apimain.programador_tick(s, ahora)
        assert (f"{hoy} 21:00", "tope_diario") in acciones and publicados == []
    finally:
        apimain._cfg_set(s, "publicacion_turnos", {}); apimain._cfg_set(s, "autopilot_activo", False)
        for a in s.query(apimain.SocialAccount).filter_by(account_name="prueba-1328").all(): s.delete(a)
        s.commit(); s.close()


def test_panel_modo_local_cableado():
    raiz = Path(__file__).resolve().parents[1]
    js = (raiz / "apps" / "web" / "app.js").read_text(encoding="utf-8")
    html = (raiz / "apps" / "web" / "index.html").read_text(encoding="utf-8")
    for fn in ("detectarMotorLocal", "urlLocal", "htmlMiniatura", "bajarDesdeLocal",
               "eliminarRechazados", "guardarLimpieza", "pintarAlertaEspacio"):
        assert f"function {fn}(" in js
    assert "10 * 1024 ** 3" in js
    assert 'id="alerta-espacio"' in html and 'id="limpieza-dias"' in html
    assert '<option value="0">Desactivada</option>' in html


def test_version_1_3_28_y_manifiesto():
    assert worker_mod.VERSION == "1.3.28"
    raiz = Path(__file__).resolve().parents[1]
    m = json.loads((raiz / "worker-windows" / "manifest.json").read_text(encoding="utf-8"))
    assert m["version"] == "1.3.28" and "servidor_local.py" in m["files"]
