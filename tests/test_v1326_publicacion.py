"""v1.3.26 — procesamiento local, subida directa PC -> R2 y turnos de publicación.

- La API entrega URLs firmadas: el video va de la PC a R2 sin pasar por Render.
- Anti-duplicados: un archivo ya subido (mismo sha256) no se vuelve a subir.
- El motor informa el espacio que ocupan los videos; la carpeta se elige en el panel.
- Programador: 4 turnos al día (10, 14, 18, 21); elige el mejor clip, solo pide
  la subida si de verdad se va a publicar y publica a la hora del turno.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import almacen_r2
import main as apimain
import worker as worker_mod

client = TestClient(apimain.app)
EMAIL, PW = "v1326pub@test.do", "clave-segura-123"
SHA = "a" * 64


def _usuario():
    client.post("/auth/register", json={"email": EMAIL, "password": PW})
    r = client.post("/auth/login", json={"email": EMAIL, "password": PW})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _worker(h):
    d = client.post("/workers/register", json={"name": "PC turnos", "info": {}}, headers=h).json()
    return d["id"], {"X-Worker-Token": d["worker_token"]}


def _clip(score=90, event_id=None, dur=30.0, **kw):
    s = apimain.SessionLocal()
    try:
        c = apimain.Clip(file_path=f"C:\\JDM\\clips\\c-{score}.mp4", score=score, title=f"clip {score}",
                         duration_s=dur, event_id=event_id, **kw)
        s.add(c); s.commit(); return c.id
    finally:
        s.close()


def _fila(cid):
    s = apimain.SessionLocal()
    try:
        return s.get(apimain.Clip, cid)
    finally:
        s.close()


def _cfg(clave, valor):
    s = apimain.SessionLocal()
    try:
        apimain._cfg_set(s, clave, valor); s.commit()
    finally:
        s.close()


class _R2Falso:
    def __init__(self):
        self.objetos = set()
    def existe(self, clave): return clave in self.objetos
    def uri(self, clave): return f"r2://bucket/{clave}"
    def url_firmada(self, metodo, clave, expira_s=900):
        return f"https://r2.test/{clave}?firma=1&metodo={metodo}"


@pytest.fixture
def r2(monkeypatch):
    falso = _R2Falso()
    monkeypatch.setattr(almacen_r2, "desde_entorno", lambda: falso)
    return falso


# ---------- URL firmada ----------
def test_url_firmada_sigv4_por_query():
    a = almacen_r2.AlmacenR2("cuenta", "jdm-viral-clips", "ACCESO", "secreto")
    url = a.url_firmada("PUT", "usuarios/1/sesiones/2/clips/3/original.mp4", 900,
                        ahora=datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc))
    assert url.startswith("https://cuenta.r2.cloudflarestorage.com/jdm-viral-clips/usuarios/1/")
    for parte in ("X-Amz-Algorithm=AWS4-HMAC-SHA256", "X-Amz-Expires=900",
                  "X-Amz-SignedHeaders=host", "X-Amz-Date=20261207T150000Z", "X-Amz-Signature="):
        assert parte in url
    assert "secreto" not in url


# ---------- Subida directa ----------
def test_subida_directa_solo_si_se_pidio(r2):
    h = _usuario(); _, wh = _worker(h); cid = _clip()
    assert client.post(f"/clips/{cid}/subida-directa", json={"sha256": SHA}, headers=wh).status_code == 409


def test_subida_directa_sin_r2_usa_la_clasica(monkeypatch):
    monkeypatch.setattr(almacen_r2, "desde_entorno", lambda: None)
    h = _usuario(); _, wh = _worker(h); cid = _clip()
    client.post(f"/clips/{cid}/solicitar-subida", headers=h)
    assert client.post(f"/clips/{cid}/subida-directa", json={}, headers=wh).json() == {"modo": "servidor"}


def test_subida_directa_r2_confirma_y_evita_duplicados(r2):
    h = _usuario(); _, wh = _worker(h)
    cid = _clip(); client.post(f"/clips/{cid}/solicitar-subida", headers=h)
    plan = client.post(f"/clips/{cid}/subida-directa", json={"sha256": SHA, "bytes": 1000}, headers=wh).json()
    assert plan["modo"] == "r2" and "url_video" in plan and "url_miniatura" in plan
    # Confirmar sin que R2 tenga el objeto: no se marca nada.
    assert client.post(f"/clips/{cid}/subida-directa/confirmar", json={"sha256": SHA},
                       headers=wh).status_code == 409
    clave = plan["url_video"].split("https://r2.test/")[1].split("?")[0]
    r2.objetos.add(clave)
    assert client.post(f"/clips/{cid}/subida-directa/confirmar", json={"sha256": SHA, "bytes": 1000},
                       headers=wh).json()["ok"] is True
    assert _fila(cid).archivo_servidor == f"r2://bucket/{clave}"
    # Otro clip con el MISMO archivo: no se sube de nuevo, reutiliza la copia.
    otro = _clip(); client.post(f"/clips/{otro}/solicitar-subida", headers=h)
    r = client.post(f"/clips/{otro}/subida-directa", json={"sha256": SHA}, headers=wh).json()
    assert r == {"modo": "ya_existe", "duplicado_de": cid}
    assert _fila(otro).archivo_servidor == f"r2://bucket/{clave}"


def test_job_subir_clip_usa_subida_directa(tmp_path):
    video = tmp_path / "c.mp4"; video.write_bytes(b"x" * 10)
    (tmp_path / "c.jpg").write_bytes(b"jpg")

    class Api:
        def __init__(self): self.directas, self.clasicas = [], []
        def subida_directa(self, cid, ruta, thumb):
            self.directas.append((cid, ruta, thumb)); return {"modo": "r2", "bytes": 10, "miniatura": True}
        def subir_clip(self, cid, ruta): self.clasicas.append(cid)

    api = Api()
    r = worker_mod.procesar({"type": "subir_clip", "payload": {"clip_id": 5, "file_path": str(video)}}, {}, api)
    assert r["destino"] == "r2" and r["miniatura_subida"] is True
    assert api.directas == [(5, str(video), str(tmp_path / "c.jpg"))] and api.clasicas == []


# ---------- Almacenamiento local ----------
def test_latido_guarda_almacen_y_panel_lo_muestra():
    h = _usuario(); wid, wh = _worker(h)
    datos = {"carpeta_clips": "C:\\JDM\\clips", "carpeta_grabaciones": "C:\\JDM\\grabaciones",
             "bytes_clips": 3 * 1024 ** 3, "bytes_grabaciones": 0, "bytes_total": 3 * 1024 ** 3,
             "videos": 412, "libre_bytes": 50 * 1024 ** 3, "medido_en": 1}
    r = client.post("/workers/heartbeat", json={"version": "1.3.26", "almacen_local": datos}, headers=wh)
    assert r.status_code == 200 and "carpeta_local" in r.json()
    vista = client.get("/almacen-local", headers=h).json()
    motor = next(m for m in vista["motores"] if m["worker_id"] == wid)
    assert motor["videos"] == 412 and motor["bytes_total"] == 3 * 1024 ** 3


def test_carpeta_local_se_valida_y_llega_al_motor():
    h = _usuario(); _, wh = _worker(h)
    assert client.put("/almacen-local", json={"carpeta": "relativa\\x"}, headers=h).status_code == 400
    assert client.put("/almacen-local", json={"carpeta": "D:\\..\\Windows"}, headers=h).status_code == 400
    r = client.put("/almacen-local", json={"carpeta": "D:\\JDMViralClips"}, headers=h)
    assert r.status_code == 200 and "no se mueven ni se borran" in r.json()["nota"]
    assert client.post("/workers/heartbeat", json={"version": "1.3.26"}, headers=wh).json()["carpeta_local"] == "D:\\JDMViralClips"
    _cfg("carpeta_local", None)


def test_motor_mide_y_cambia_carpeta_sin_mover_nada(tmp_path):
    import almacen_local
    viejo = tmp_path / "viejo"; (viejo / "clips").mkdir(parents=True); (viejo / "grabaciones").mkdir()
    (viejo / "clips" / "a.mp4").write_bytes(b"x" * 1000)
    (viejo / "clips" / "a.jpg").write_bytes(b"y" * 10)
    cfg_path = tmp_path / "worker-config.json"
    cfg = {"worker_token": "secreto", "carpeta_clips": str(viejo / "clips"),
           "carpeta_grabaciones": str(viejo / "grabaciones")}
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    m = almacen_local.medir(cfg)
    assert m["bytes_total"] == 1010 and m["videos"] == 1 and m["libre_bytes"] > 0
    nuevo = tmp_path / "nuevo"
    cambiado, _ = almacen_local.aplicar_carpeta(cfg, cfg_path, str(nuevo))
    assert cambiado and cfg["carpeta_clips"] == str(nuevo / "clips")
    guardado = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert guardado["carpeta_clips"] == str(nuevo / "clips") and guardado["worker_token"] == "secreto"
    assert (viejo / "clips" / "a.mp4").is_file()  # nada se movió ni se borró
    assert almacen_local.aplicar_carpeta(cfg, cfg_path, str(nuevo)) == (False, "sin cambios")
    assert almacen_local.aplicar_carpeta(cfg, cfg_path, "relativa")[0] is False


# ---------- Programador de turnos ----------
@pytest.fixture
def turnos_limpios():
    _cfg("publicacion_turnos", {}); _cfg("publicacion_horarios", None)
    _cfg("autopilot_activo", False); _cfg("autopilot_plataformas", ["youtube"])
    _cfg("autopilot_timezone", "America/Santo_Domingo"); _cfg("autopilot_min_score", 80)
    s = apimain.SessionLocal()
    try:
        for c in s.query(apimain.Clip).filter(apimain.Clip.score >= 900).all():
            c.status = "descartado"
        s.commit()
    finally:
        s.close()
    yield
    _cfg("publicacion_turnos", {}); _cfg("autopilot_activo", False)
    s = apimain.SessionLocal()
    try:
        for a in s.query(apimain.SocialAccount).filter_by(account_name="prueba-turnos").all():
            s.delete(a)
        s.commit()
    finally:
        s.close()


def _a_las(hhmm, delta_min=0):
    tz = ZoneInfo("America/Santo_Domingo")
    h, m = map(int, hhmm.split(":"))
    return datetime.now(tz).replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(minutes=delta_min)


def _jobs_subir(cid):
    s = apimain.SessionLocal()
    try:
        return [j for j in s.query(apimain.Job).filter_by(type="subir_clip").all()
                if json.loads(j.payload).get("clip_id") == cid and j.status == "pendiente"]
    finally:
        s.close()


def test_horarios_por_defecto_cuatro_al_dia(turnos_limpios):
    h = _usuario()
    t = client.get("/publicacion/turnos", headers=h).json()
    assert t["horarios"] == ["10:00", "14:00", "18:00", "21:00"]
    assert client.put("/publicacion/horarios", json={"horarios": ["25:00"]}, headers=h).status_code == 400


def test_sin_piloto_elige_el_mejor_pero_no_sube(turnos_limpios):
    mejor = _clip(score=999); _clip(score=998)
    s = apimain.SessionLocal()
    try:
        acciones = apimain.programador_tick(s, _a_las("10:00", -30))
    finally:
        s.close()
    assert any(f"seleccionado {mejor}" in a for _, a in acciones)
    assert _jobs_subir(mejor) == []
    s = apimain.SessionLocal()
    try:
        turnos = apimain._cfg_get(s, "publicacion_turnos")
    finally:
        s.close()
    turno = next(v for k, v in turnos.items() if k.endswith("10:00"))
    assert turno["clip_id"] == mejor and turno["estado"] == "sin_cuentas"


def test_con_piloto_pide_subida_y_publica_a_la_hora(turnos_limpios, monkeypatch):
    _cfg("autopilot_activo", True)
    s = apimain.SessionLocal()
    try:
        s.add(apimain.SocialAccount(platform="youtube", account_name="prueba-turnos", status="conectado"))
        s.commit()
    finally:
        s.close()
    mejor = _clip(score=997, event_id=777)
    mismo_evento = _clip(score=996, event_id=777)
    segundo = _clip(score=995)
    publicados = []
    monkeypatch.setattr(apimain, "_publicar_clip", lambda s, c, p, actor: publicados.append((c.id, p)) or True)

    s = apimain.SessionLocal()
    try:
        apimain.programador_tick(s, _a_las("10:00", -50))
    finally:
        s.close()
    assert len(_jobs_subir(mejor)) == 1  # solo el elegido se sube
    # La PC subió la copia (en R2): a la hora del turno se publica.
    s = apimain.SessionLocal()
    try:
        c = s.get(apimain.Clip, mejor); c.archivo_servidor = "r2://bucket/x.mp4"; s.commit()
        apimain.programador_tick(s, _a_las("10:00", 1))
        apimain.programador_tick(s, _a_las("10:00", 2))  # idempotente: no publica dos veces
        acciones = apimain.programador_tick(s, _a_las("14:00", -45))
    finally:
        s.close()
    assert publicados == [(mejor, "youtube")]
    # El siguiente turno no repite clip ni evento.
    assert any(f"seleccionado {segundo}" in a for _, a in acciones)
    assert _jobs_subir(mismo_evento) == []


def test_turno_pasado_no_se_recupera_tarde(turnos_limpios):
    _clip(score=990)
    s = apimain.SessionLocal()
    try:
        acciones = apimain.programador_tick(s, _a_las("10:00", 100))
    finally:
        s.close()
    assert not any(k.endswith("10:00") for k, _ in acciones)


def test_programador_no_arranca_hilo_en_pruebas():
    fuente = (Path(apimain.__file__)).read_text(encoding="utf-8")
    assert 'os.environ.get("JDM_PROGRAMADOR", "1")' in fuente
