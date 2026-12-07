"""v1.3.18 — Compensación del corrimiento de nacimiento entre señales.

El 2026-11-27, ya con la v1.3.17 (sin frisado), Jose reportó que la
voz seguía desfasada: «primero habla y después a los dos segundos se
escucha lo que dijo». Corrimiento FIJO de ~2 s: las dos señales
separadas del directo comparten una línea de tiempo, pero el motor las
pegaba cada una desde su propio cero.

La v1.3.18 medía la marca de arranque (start_time) de cada señal con
ffprobe y retrasaba la adelantada con «-itsoffset» la diferencia
(_desfase_entre), en cada lanzamiento del Recorder.

v1.3.24 — RETIRADA la aplicación de esa compensación: los sondeos
eran secuenciales sobre la ventana móvil del directo y una ventana
corrida entre sondeo y sondeo convertía el arreglo en un desfase de
segundos en la dirección contraria (la voz ANTES que los labios, el
reporte de Jose del 2026-11-28). La grabación ahora conserva las
marcas reales con «-copyts» (ver test_v1324.py). De este archivo
quedan las pruebas de la regla pura y del sondeo, que sobreviven como
utilidades de diagnóstico en recorder.py.
"""
import json
from pathlib import Path

import worker as worker_mod
from recorder import _desfase_entre, _sondear_inicio

ROOT = Path(__file__).resolve().parents[1]


# ---------- _desfase_entre: la regla pura (diagnóstico) ----------

def test_audio_tarde_se_retrasa_el_video():
    # Video con marca MAYOR: su contenido va adelantado, la voz llega
    # tarde (el caso de Jose) → la adelantada sería la entrada 0.
    assert _desfase_entre(3603.4, 3601.4) == (0, 2.0)


def test_video_tarde_se_retrasa_el_audio():
    assert _desfase_entre(3601.4, 3603.4) == (1, 2.0)


def test_corrimiento_menor_o_absurdo_no_se_toca():
    assert _desfase_entre(100.0, 100.1) is None      # inaudible
    assert _desfase_entre(100.0, 130.0) is None      # absurdo: no fiar
    assert _desfase_entre(None, 100.0) is None
    assert _desfase_entre(100.0, None) is None


def test_sondeo_fallido_devuelve_none():
    assert _sondear_inicio("/no/existe/nada.mp4") is None


def test_version_1_3_18_y_manifiesto():
    assert worker_mod.VERSION == "1.3.28"
    manifiesto = json.loads((ROOT / "worker-windows" / "manifest.json")
                            .read_text(encoding="utf-8"))
    assert manifiesto["version"] == "1.3.28"
    assert "recorder.py" in manifiesto["files"]
