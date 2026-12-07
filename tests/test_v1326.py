"""v1.3.26 — fin de las subidas masivas a Render/R2.

Los clips se quedan en la PC. La API solo acepta la copia de un clip si
alguien la pidió (trabajo «subir_clip» activo: botón VER/DESCARGAR o
selección para publicar) o, para el subtitulado, si el usuario pidió una
corrección. El motor ya no sube nada por su cuenta (ver también
test_clips_servidor: radar y compleción con el interruptor apagado).
"""
import json
from pathlib import Path

from fastapi.testclient import TestClient

import main as apimain
import worker as worker_mod
from sync import ApiClient

client = TestClient(apimain.app)
EMAIL, PW = "v1326@test.do", "clave-segura-123"
BYTES = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 4


def _usuario():
    client.post("/auth/register", json={"email": EMAIL, "password": PW})
    r = client.post("/auth/login", json={"email": EMAIL, "password": PW})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _worker(h):
    d = client.post("/workers/register", json={"name": "PC v1326", "info": {}}, headers=h).json()
    return {"X-Worker-Token": d["worker_token"]}


def _clip():
    s = apimain.SessionLocal()
    try:
        c = apimain.Clip(file_path="C:\\Users\\x\\JDMViralClips\\clips\\c.mp4", score=90, title="v1326")
        s.add(c); s.commit(); return c.id
    finally:
        s.close()


def test_subida_no_pedida_se_rechaza_sin_guardar_nada():
    h = _usuario(); wh = _worker(h); cid = _clip()
    r = client.post(f"/clips/{cid}/archivo", content=BYTES,
                    headers={**wh, "Content-Type": "video/mp4"})
    assert r.status_code == 409
    assert "solo en tu PC" in r.json()["detail"]
    assert client.post(f"/clips/{cid}/miniatura-archivo", content=b"\xff\xd8jpg",
                       headers={**wh, "Content-Type": "image/jpeg"}).status_code == 409
    assert client.post(f"/clips/{cid}/subtitulado", content=BYTES,
                       headers={**wh, "Content-Type": "video/mp4"}).status_code == 409
    s = apimain.SessionLocal()
    try:
        c = s.get(apimain.Clip, cid)
        assert not c.archivo_servidor and not c.miniatura_servidor
    finally:
        s.close()


def test_subida_pedida_desde_el_panel_si_entra():
    h = _usuario(); wh = _worker(h); cid = _clip()
    pedido = client.post(f"/clips/{cid}/solicitar-subida", headers=h)
    assert pedido.status_code == 200 and pedido.json()["estado"] == "subiendo"
    r = client.post(f"/clips/{cid}/archivo", content=BYTES,
                    headers={**wh, "Content-Type": "video/mp4"})
    assert r.status_code == 200, r.text
    assert client.post(f"/clips/{cid}/miniatura-archivo", content=b"\xff\xd8jpg",
                       headers={**wh, "Content-Type": "image/jpeg"}).status_code == 200


def test_correccion_de_subtitulos_pedida_si_entra():
    h = _usuario(); wh = _worker(h); cid = _clip()
    assert client.put(f"/clips/{cid}/subtitulos", json={"texto": "hola"}, headers=h).status_code == 200
    r = client.post(f"/clips/{cid}/subtitulado", content=BYTES,
                    headers={**wh, "Content-Type": "video/mp4"})
    assert r.status_code != 409, r.text


def test_motor_apaga_subidas_automaticas_por_defecto():
    assert ApiClient("http://x", "t").subidas_automaticas is False
    assert ApiClient("http://x", "t", subidas_automaticas=True).subidas_automaticas is True
    fuente = (Path(worker_mod.__file__).parent / "worker.py").read_text(encoding="utf-8")
    assert 'cfg.get("subidas_automaticas", False)' in fuente


def test_version_1_3_26_y_manifiesto():
    assert worker_mod.VERSION == "1.3.28"
    raiz = Path(__file__).resolve().parents[1]
    manifiesto = json.loads((raiz / "worker-windows" / "manifest.json").read_text(encoding="utf-8"))
    assert manifiesto["version"] == "1.3.28"
    for nombre in ("worker.py", "sync.py", "radar.py", "subtitulos.py"):
        assert nombre in manifiesto["files"]
