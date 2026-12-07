"""Almacenamiento local del motor: los videos viven en esta PC.

medir(cfg) cuenta cuánto ocupan los videos (clips y grabaciones) y cuánto
espacio queda libre en el disco. aplicar_carpeta() cambia la carpeta donde
se guardan los videos NUEVOS cuando el dueño la elige en el panel: nunca
mueve ni borra los que ya existen, y nunca se aplica con una grabación en
curso.
"""
import json
import os
import shutil
import time
from pathlib import Path

EXTENSIONES_VIDEO = {".mp4", ".mkv", ".mov", ".ts", ".webm", ".m4a"}


def _tamano_carpeta(carpeta):
    total, videos = 0, 0
    if not carpeta or not Path(carpeta).is_dir():
        return 0, 0
    for raiz, _dirs, archivos in os.walk(carpeta):
        for nombre in archivos:
            try:
                tam = os.path.getsize(os.path.join(raiz, nombre))
            except OSError:
                continue
            total += tam
            if Path(nombre).suffix.lower() in EXTENSIONES_VIDEO:
                videos += 1
    return total, videos


def medir(cfg):
    clips = cfg.get("carpeta_clips") or ""
    grabaciones = cfg.get("carpeta_grabaciones") or ""
    bytes_clips, n_clips = _tamano_carpeta(clips)
    bytes_grab, n_grab = _tamano_carpeta(grabaciones)
    libre = None
    for carpeta in (clips, grabaciones):
        if carpeta and Path(carpeta).exists():
            try:
                libre = shutil.disk_usage(carpeta).free
                break
            except OSError:
                pass
    return {
        "carpeta_clips": str(clips), "carpeta_grabaciones": str(grabaciones),
        "bytes_clips": bytes_clips, "bytes_grabaciones": bytes_grab,
        "bytes_total": bytes_clips + bytes_grab,
        "videos": n_clips + n_grab, "libre_bytes": libre,
        "medido_en": int(time.time()),
    }


def _base_actual(cfg):
    clips = cfg.get("carpeta_clips")
    return str(Path(clips).parent) if clips else ""


def aplicar_carpeta(cfg, config_path, nueva):
    """Apunta clips y grabaciones NUEVOS a <nueva>\\clips y <nueva>\\grabaciones.

    Devuelve (cambiado, motivo). Valida que la carpeta se pueda crear y
    escribir antes de tocar worker-config.json; los videos existentes se
    quedan donde están."""
    nueva = str(nueva or "").strip()
    if not nueva or os.path.normcase(os.path.abspath(nueva)) == os.path.normcase(os.path.abspath(_base_actual(cfg) or ".")):
        return False, "sin cambios"
    base = Path(nueva)
    if not base.is_absolute():
        return False, "la carpeta debe ser una ruta completa (ej. D:\\JDMViralClips)"
    clips, grabaciones = base / "clips", base / "grabaciones"
    try:
        clips.mkdir(parents=True, exist_ok=True)
        grabaciones.mkdir(parents=True, exist_ok=True)
        prueba = clips / ".prueba-escritura"
        prueba.write_text("ok", encoding="utf-8")
        prueba.unlink()
    except OSError as e:
        return False, f"no se puede escribir en {base}: {e}"
    ruta_cfg = Path(config_path)
    try:
        datos = json.loads(ruta_cfg.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        return False, f"no se pudo leer {ruta_cfg.name}: {e}"
    anteriores = [c for c in (datos.get("carpetas_clips_anteriores") or []) if c]
    previa = datos.get("carpeta_clips") or cfg.get("carpeta_clips")
    if previa and previa != str(clips) and previa not in anteriores:
        anteriores.append(previa)
    datos["carpetas_clips_anteriores"] = anteriores
    cfg["carpetas_clips_anteriores"] = anteriores
    datos["carpeta_clips"] = str(clips)
    datos["carpeta_grabaciones"] = str(grabaciones)
    temporal = ruta_cfg.with_suffix(".json.tmp")
    temporal.write_text(json.dumps(datos, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporal, ruta_cfg)
    cfg["carpeta_clips"] = str(clips)
    cfg["carpeta_grabaciones"] = str(grabaciones)
    return True, f"videos nuevos en {base}"
