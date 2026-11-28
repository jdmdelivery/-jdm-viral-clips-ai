"""v1.3.24 — Sincronía por construcción: «-copyts» en vez de compensar.

El 2026-11-28 Jose reportó lo CONTRARIO del día anterior: en el clip
de la marca 780 s «la voz se escucha antes de que la persona mueva
los labios». La investigación (laboratorio con fuentes flash/pitido
pasadas por los comandos reales del pipeline) encontró dos causas:

1. GRABACIÓN. La compensación de la v1.3.18 (sondear el start_time de
   cada señal y retrasar la adelantada con «-itsoffset») depende de
   dos sondeos de red SECUENCIALES sobre la lista del directo, cuya
   ventana se desplaza sin parar. Si la ventana se mueve entre el
   sondeo del video y el del audio, la «corrección» es falsa y el
   error queda clavado en toda la grabación (hasta la rotación de
   30 min) y en cada clip cortado de ella: medido −5,0 s (la voz
   antes que los labios) con un corrimiento de ventana de 5 s. Si el
   sondeo fallaba o el corrimiento pasaba de 8 s, no se compensaba
   nada y quedaba el error crudo (±2 s). La v1.3.24 elimina el paso
   que introduce el desfase: «-copyts» antes de cada entrada
   conserva las marcas absolutas reales de las dos señales, que
   comparten la línea de tiempo del directo, y el contenido nace
   alineado por construcción (medido: 0/−1 ms en régimen permanente
   en AMBAS direcciones del corrimiento).
2. UNIÓN DEL RADAR. El concat «-c copy» sin «-copyts» ignora las
   listas de edición de los segmentos MP4: el video del archivo
   unido nacía +66 ms contra el audio (medido; en el clip final,
   −46/−49 ms). Con «-copyts» en el concat: 0 ms. El mismo arreglo
   se aplicó a Recorder.unir.

Estas pruebas fijan el mecanismo: colocación de «-copyts», ausencia
de «-itsoffset», sincronía extremo a extremo de la grabación en las
dos direcciones del corrimiento y sincronía de la unión del radar.
"""
import json
import math
import subprocess
from array import array
from pathlib import Path

import worker as worker_mod
from radar import RadarSesion
from recorder import _cmd_grabar, segmentar_archivo

ROOT = Path(__file__).resolve().parents[1]
DOS = "https://v.example.com/video\nhttps://v.example.com/audio"
UNA = "https://v.example.com/live.m3u8"


# ---------- colocación de -copyts en el comando de grabación ----------

def _indices(cmd, token):
    return [i for i, t in enumerate(cmd) if t == token]


def test_copyts_antes_de_cada_entrada_con_dos_senales():
    for cmd in (_cmd_grabar(DOS, "salida", en_vivo=True),
                _cmd_grabar(DOS, "salida")):
        entradas = _indices(cmd, "-i")
        assert len(entradas) == 2
        # «-copyts» es una opción de ENTRADA: va en el grupo de opciones
        # que precede a su «-i» (antes de las de reconexión también vale:
        # lo que importa es que se aplique a esa entrada).
        previo = -1
        for i in entradas:
            assert "-copyts" in cmd[previo + 1:i], cmd
            previo = i
        assert "-itsoffset" not in cmd     # la compensación se retiró


def test_una_sola_senal_sin_copyts_como_siempre():
    cmd = _cmd_grabar(UNA, "salida", en_vivo=True)
    assert "-copyts" not in cmd
    assert "-itsoffset" not in cmd


def test_cmd_concat_del_radar_lleva_copyts():
    cmd = RadarSesion._cmd_concat("lista.txt", "unido.mp4")
    i = cmd.index("-i")
    assert cmd[i - 1] == "-copyts"
    assert cmd[i + 1] == "lista.txt"
    assert "copy" in cmd                    # sigue siendo copia sin recodificar


# ---------- medición de sincronía (solo biblioteca estándar) ----------

def _start_time(ruta, selector):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", selector,
                        "-show_entries", "stream=start_time", "-of", "csv=p=0",
                        str(ruta)], capture_output=True, text=True, timeout=60)
    for linea in (r.stdout or "").splitlines():
        try:
            return float(linea.strip().split(",")[0])
        except (ValueError, IndexError):
            continue
    return 0.0


def _tiempos_evento_abs(ruta):
    """(t absoluto del destello, t absoluto del pitido) del PRIMER
    evento del archivo: tiempo decodificado + start_time de su pista
    (así mide un reproductor). Solo biblioteca estándar."""
    raw_v = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(ruta), "-map", "0:v:0",
         "-vf", "fps=10,scale=32:24", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True, check=True, timeout=120).stdout
    tam = 32 * 24
    t_flash = None
    for i in range(len(raw_v) // tam):
        if sum(raw_v[i * tam:(i + 1) * tam]) / tam > 200:
            t_flash = i / 10
            break
    raw_a = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(ruta), "-map", "0:a:0",
         "-ac", "1", "-ar", "8000", "-f", "f32le", "-"],
        capture_output=True, check=True, timeout=120).stdout
    a = array("f")
    a.frombytes(raw_a[:len(raw_a) // 4 * 4])
    w = 800
    t_beep = None
    for i in range(len(a) // w):
        ventana = a[i * w:(i + 1) * w]
        if math.sqrt(sum(x * x for x in ventana) / w) > 0.2:
            t_beep = i / 10
            break
    if t_flash is None or t_beep is None:
        return None, None
    return (_start_time(ruta, "v:0") + t_flash,
            _start_time(ruta, "a:0") + t_beep)


def _sin_reconnect(cmd):
    limpio, saltar = [], False
    for tok in cmd:
        if tok in ("-reconnect", "-reconnect_streamed", "-reconnect_delay_max"):
            saltar = True
            continue
        if saltar:
            saltar = False
            continue
        limpio.append(tok)
    return limpio


# ---------- grabación extremo a extremo, en las dos direcciones ----------

def _ts_direccion(tmp_path, video_mayor):
    """Dos .ts (video solo / audio solo) sobre UNA línea de tiempo
    compartida, con DOS instantes compartidos (destello y pitido son
    el mismo momento): la línea que arranca 2 s más tarde pone su
    evento local 2 s antes. `video_mayor` elige qué señal nace con la
    marca mayor (las dos direcciones del corrimiento real)."""
    off_v, off_a = (3602, 3600) if video_mayor else (3600, 3602)
    loc_v = (6.6, 16.6) if video_mayor else (8.6, 18.6)
    loc_a = (8.6, 18.6) if video_mayor else (6.6, 16.6)
    video = tmp_path / "video.ts"
    audio = tmp_path / "audio.ts"
    enc_v = f"between(t,{loc_v[0]},{loc_v[0] + 0.5})+between(t,{loc_v[1]},{loc_v[1] + 0.5})"
    enc_a = f"between(t,{loc_a[0]},{loc_a[0] + 0.5})+between(t,{loc_a[1]},{loc_a[1] + 0.5})"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=black:s=320x240:r=10:d=25",
         "-vf", f"drawbox=x=0:y=0:w=iw:h=ih:c=white:t=fill:enable='{enc_v}'",
         "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-output_ts_offset", str(off_v), str(video)],
        check=True, capture_output=True, timeout=120)
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "sine=frequency=880:duration=25",
         "-af", f"volume=0:enable='not({enc_a})',volume=8",
         "-c:a", "aac", "-output_ts_offset", str(off_a), str(audio)],
        check=True, capture_output=True, timeout=120)
    return video, audio


def test_grabacion_copyts_alinea_en_ambas_direcciones(tmp_path):
    for video_mayor in (True, False):
        carpeta = tmp_path / ("vmayor" if video_mayor else "amayor")
        carpeta.mkdir()
        video, audio = _ts_direccion(carpeta, video_mayor)
        destino = carpeta / "grabacion"
        destino.mkdir()
        cmd = _sin_reconnect(_cmd_grabar(f"{video}\n{audio}", destino,
                                         en_vivo=True))
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        segmentos = sorted(destino.glob("seg_*.mp4"))
        assert len(segmentos) >= 2, segmentos
        # Se mide el segmento 1 (régimen permanente): el segmento 0 de
        # un lanzamiento arrastra un artefacto de arranque del muxer
        # (la cabeza puede nacer desplazada o con el primer frame
        # retenido ~el corrimiento; pasa en TODAS las variantes,
        # también en la compensación retirada, y solo afecta a los
        # primeros ~10 s tras arrancar). Lo que esta prueba fija es lo
        # que dura todo el lanzamiento: sin compensar el hueco sería
        # ~2 s y con la compensación falseada ~5 s.
        seg = segmentos[1]
        t_flash, t_beep = _tiempos_evento_abs(seg)
        assert t_flash is not None and t_beep is not None, seg
        hueco = abs(t_beep - t_flash)
        assert hueco <= 0.6, \
            f"video_mayor={video_mayor} {seg.name}: hueco {hueco:.2f} s"


# ---------- unión del radar extremo a extremo ----------

def test_union_del_radar_conserva_la_sincronia(tmp_path):
    fuente = tmp_path / "fuente.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=black:s=320x240:r=10:d=40",
         "-f", "lavfi", "-i", "sine=frequency=880:duration=40",
         "-vf", "drawbox=x=0:y=0:w=iw:h=ih:c=white:t=fill:"
                "enable='between(t,5,5.5)+between(t,15,15.5)+between(t,25,25.5)+between(t,35,35.5)'",
         "-af", "volume=0:enable='not(between(t,5,5.5)+between(t,15,15.5)"
                "+between(t,25,25.5)+between(t,35,35.5))',volume=8",
         "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(fuente)],
        check=True, capture_output=True, timeout=180)
    carpeta = tmp_path / "segmentos"
    segmentos = segmentar_archivo(str(fuente), carpeta)
    assert len(segmentos) >= 3
    lista = tmp_path / "lista.txt"
    lista.write_text("".join(f"file '{s.resolve()}'\n" for s in segmentos),
                     encoding="utf-8")
    unido = tmp_path / "unido.mp4"
    r = subprocess.run(RadarSesion._cmd_concat(lista, unido),
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and unido.exists(), r.stderr[-300:]
    # La marca del arreglo: sin «-copyts» el video del unido nacía
    # +0,066 s contra el audio (listas de edición ignoradas); con
    # «-copyts» queda como mucho el retardo de un frame AAC (0,021 s).
    desfase_marcas = abs(_start_time(unido, "v:0") - _start_time(unido, "a:0"))
    assert desfase_marcas <= 0.035, f"marcas del unido: {desfase_marcas:.3f} s"
    t_flash, t_beep = _tiempos_evento_abs(unido)
    assert t_flash is not None and t_beep is not None
    assert abs(t_beep - t_flash) <= 0.2


def test_version_1_3_24_y_manifiesto():
    assert worker_mod.VERSION == "1.3.24"
    manifiesto = json.loads((ROOT / "worker-windows" / "manifest.json")
                            .read_text(encoding="utf-8"))
    assert manifiesto["version"] == "1.3.24"
    assert "recorder.py" in manifiesto["files"]
    assert "radar.py" in manifiesto["files"]
