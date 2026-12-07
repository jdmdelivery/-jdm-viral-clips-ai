"""v1.3.23 — Encuadre profesional siempre sobre el personaje, cortes
de 60 s garantizados y duración reportada = la real.

El 2026-11-28 Jose enseñó un clip del Centro LIVE donde el recorte
vertical caía sobre un sofá y el personaje (acostado a un borde, sin
cara detectable) quedaba FUERA, y clips de 20/40 s enseñados como
«60 s». Orden: encuadre centrado en el personaje siempre, cortes de
un minuto en adelante y el audio revisado de punta a punta.

Lo que se prueba aquí:
  a) Sin cara detectable, el encuadre sigue al MOVIMIENTO (la persona
     que se mueve a un borde), no al centro clásico.
  b) Con cara, el encuadre la sigue como en la 1.3.22.
  c) Una ventana que se sale del final de la fuente se desplaza hacia
     atrás y el clip sale con el largo pedido (>= 60 s).
  d) Fuente más corta que 60 s (o ventana útil < 60 s): la
     exportación FALLA explícitamente y no deja archivo válido.
  e) La duración que el radar reporta al panel es la REAL sondada
     del archivo, no la ventana pedida.
"""
import json
import re
import subprocess
from pathlib import Path

import pytest

import vision
import worker as worker_mod
from clipper import _filtro_encuadre, _ventana_crop, duracion_clip, exportar_clip
from radar import RadarSesion

ROOT = Path(__file__).resolve().parents[1]
FOTO_JOSE = Path.home() / "workspace" / "profile-images" / "user-profile-reference.jpg"
ENC = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac"]


def _run(cmd):
    subprocess.run(cmd, check=True, capture_output=True, timeout=600)


def _fuente_color(tmp_path, nombre, dur, color="darkblue", size="1280x720"):
    p = tmp_path / nombre
    _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
          f"color=c={color}:size={size}:duration={dur}",
          "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
          "-shortest", *ENC, str(p)])
    return p


def _crop_del_filtro(filtro):
    m = re.search(r"crop=(\d+):(\d+):(\d+):(\d+)", filtro or "")
    assert m, f"el filtro no trae crop: {filtro}"
    return tuple(int(v) for v in m.groups())   # (w, h, x, y)


# ---------------------------------------------------------------------------
# a) Sin cara: el encuadre sigue al movimiento en el borde derecho
# ---------------------------------------------------------------------------
def test_encuadre_sigue_al_movimiento_sin_cara(tmp_path, monkeypatch):
    # Bloque blanco que se mueve en la zona derecha (su centro barre
    # x=1000..1140 de 1280, media ~1070) sobre fondo negro: NO hay
    # cara alguna; el recorte clásico centrado (x=438..842) lo deja
    # casi entero fuera. Se anima con overlay (drawbox evalúa su
    # expresión una sola vez en este FFmpeg: el bloque salía quieto).
    fuente = tmp_path / "bloque.mp4"
    _run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
          "color=c=black:size=1280x720:duration=65",
          "-f", "lavfi", "-i", "color=c=white:size=280x300:duration=65",
          "-f", "lavfi", "-i", "sine=frequency=440:duration=65",
          "-filter_complex",
          "[0:v][1:v]overlay=x='860+70*sin(t*0.7)':y=200[v]",
          "-map", "[v]", "-map", "2:a",
          "-shortest", *ENC, str(fuente)])
    # Sin caras «detectables» a la fuerza: el encuadre debe resolver
    # por MOVIMIENTO, no por el respaldo clásico.
    monkeypatch.setattr(vision, "ubicar_rostro",
                        lambda *a, **k: {"disponible": True, "rostro": None,
                                         "ancho": 1280, "alto": 720,
                                         "nota": "sin caras (prueba)"})
    filtro = _filtro_encuadre(str(fuente), 0, 65, "9:16")
    assert filtro is not None, "con movimiento claro el encuadre no debe caer al clásico"
    cw, ch, x, y = _crop_del_filtro(filtro)
    clasico = _ventana_crop(1280, 720, 1080, 1920)
    assert x > clasico[2] + 200, f"el crop no se movió a la acción: x={x}, clásico={clasico[2]}"
    assert x <= 1070 <= x + cw, f"el bloque (centro medio ~1070) quedó fuera del crop {x}..{x + cw}"


# ---------------------------------------------------------------------------
# b) Con cara: el encuadre la sigue (como la 1.3.22) en un clip de 60 s
# ---------------------------------------------------------------------------
def test_encuadre_con_cara_sigue_funcionando(tmp_path):
    if not FOTO_JOSE.exists():
        pytest.skip("Sin la foto de referencia de Jose en esta máquina.")
    fuente = tmp_path / "persona.mp4"
    _run(["ffmpeg", "-y", "-v", "error",
          "-f", "lavfi", "-i", "color=c=teal:size=1280x720:duration=65",
          "-loop", "1", "-i", str(FOTO_JOSE),
          "-f", "lavfi", "-i", "sine=frequency=440:duration=65",
          "-filter_complex",
          "[1:v]scale=340:-1[foto];[0:v][foto]overlay=900:150[v]",
          "-map", "[v]", "-map", "2:a", "-t", "65",
          *ENC, str(fuente)])
    ub0 = vision.ubicar_rostro(str(fuente), segundo=30)
    if not ub0["disponible"] or not ub0["rostro"]:
        pytest.skip(f"Detección no disponible aquí: {ub0['nota']}")
    filtro = _filtro_encuadre(str(fuente), 0, 65, "9:16")
    cw, ch, x, y = _crop_del_filtro(filtro)
    clasico = _ventana_crop(1280, 720, 1080, 1920)
    assert x > clasico[2] + 200, f"el crop no siguió a la persona: x={x}, clásico={clasico[2]}"
    # Y el clip completo de 60 s la trae dentro del encuadre final.
    salida = tmp_path / "clip.mp4"
    exportar_clip(str(fuente), 2, 62, str(salida), "9:16")
    assert abs(duracion_clip(salida) - 60.0) < 0.7
    ub = vision.ubicar_rostro(str(salida), segundo=30)
    assert ub["rostro"] is not None, f"la persona no quedó en el encuadre: {ub['nota']}"


# ---------------------------------------------------------------------------
# c) Ventana que se sale del final: se desplaza y sale con el largo pedido
# ---------------------------------------------------------------------------
def test_ventana_fuera_del_final_se_desplaza(tmp_path):
    fuente = _fuente_color(tmp_path, "f75.mp4", 75)
    salida = tmp_path / "clip.mp4"
    # Ventana de 60 s que termina 10 s DESPUÉS del fin real (75 s):
    # debe desplazarse a (15, 75) y salir de 60 s, no de 50.
    exportar_clip(str(fuente), 25, 85, str(salida), "9:16")
    real = duracion_clip(salida)
    assert 59.5 <= real < 60.8, f"el clip desplazado dura {real} s, no 60"


# ---------------------------------------------------------------------------
# d) Fuente corta / ventana corta: fallo explícito, sin archivo válido
# ---------------------------------------------------------------------------
def test_fuente_corta_falla_explicito(tmp_path):
    fuente = _fuente_color(tmp_path, "f40.mp4", 40)
    salida = tmp_path / "clip.mp4"
    with pytest.raises((ValueError, RuntimeError)):
        exportar_clip(str(fuente), 0, 60, str(salida), "9:16")
    assert not salida.exists(), "un clip imposible no debe dejar archivo"
    # Y con fuente larga pero ventana pedida de 30 s: tampoco se
    # entrega un corte por debajo del mínimo en silencio.
    larga = _fuente_color(tmp_path, "f75.mp4", 75)
    salida2 = tmp_path / "clip2.mp4"
    with pytest.raises((ValueError, RuntimeError)):
        exportar_clip(str(larga), 0, 30, str(salida2), "9:16")
    assert not salida2.exists()


# ---------------------------------------------------------------------------
# e) El radar reporta la duración REAL sondada, no la pedida
# ---------------------------------------------------------------------------
class _BufferFalso:
    def __init__(self): self.entradas = []
    def segmentos(self): return list(self.entradas)
    def proteger(self, indices): pass
    def marcar_en_uso(self, indices): pass
    def liberar_en_uso(self, indices): pass


class _RecorderFalso:
    def __init__(self):
        self.buffer = _BufferFalso()
        self.inicio = None


class _ApiFalsa:
    def reportar_en_vivo(self, session_id, eventos, clips):
        return {"ok": True, "clip_ids": []}


def test_radar_reporta_duracion_real(tmp_path):
    # El manifest MIENTE hacia arriba (segmentos de «40 s») pero los
    # archivos reales duran 22 s: total real 66 s, total declarado
    # 120 s. La ventana pedida es de 85 s: imposible tal cual; el clip
    # debe salir desplazado/ajustado a lo real (>= 60 s) y la
    # duración reportada debe ser la del archivo, no 85.
    segs = tmp_path / "segs"; segs.mkdir()
    rec = _RecorderFalso()
    for i in range(3):
        p = segs / f"s{i}.mp4"
        _fuente_color(segs, f"s{i}.mp4", 22, color="darkred", size="640x360")
        rec.buffer.entradas.append({"indice": i, "path": str(p),
                                    "inicio_s": i * 40.0, "duracion_s": 40.0})
    radar = RadarSesion(rec, 9, _ApiFalsa(), tmp_path / "clips",
                        umbral=40, intervalo_s=1)
    clip = radar._generar_clip({"start_s": 45, "end_s": 75, "score": 90}, 120.0)
    assert clip is not None
    real = duracion_clip(clip["file_path"])
    assert real >= 59.5, f"el clip real dura {real} s"
    assert abs(clip["duration_s"] - real) < 0.6, (
        f"lo reportado ({clip['duration_s']}) no es lo real ({real})")
    assert abs(clip["duration_s"] - 85.0) > 5, (
        "se reportó la ventana pedida (85 s), no la duración real")


def test_version_1_3_23_y_manifiesto():
    assert worker_mod.VERSION == "1.3.28"
    manifiesto = json.loads((ROOT / "worker-windows" / "manifest.json")
                            .read_text(encoding="utf-8"))
    assert manifiesto["version"] == "1.3.28"
    for nombre in ("clipper.py", "vision.py", "radar.py", "analyzer.py", "worker.py"):
        assert nombre in manifiesto["files"]
