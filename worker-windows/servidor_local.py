"""Servidor local del motor: el panel abierto en ESTA PC reproduce, descarga y
muestra miniaturas desde el disco, sin subir nada a Render ni a R2.

- Escucha solo en 127.0.0.1 (nunca en la red).
- Cada petición lleva el token aleatorio de esta ejecución; el panel lo
  recibe de la API solo con sesión iniciada.
- Solo entrega archivos de video/imagen dentro de las carpetas de clips del
  motor, nunca grabaciones completas ni otras rutas del disco.
"""
import mimetypes
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

PUERTOS = (8765, 8766, 8767, 8768, 8769)
EXTENSIONES = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def ruta_permitida(ruta, carpetas):
    """Path resuelto si `ruta` es un video/imagen dentro de alguna carpeta
    permitida; None en cualquier otro caso."""
    try:
        p = Path(str(ruta)).resolve()
    except (OSError, ValueError):
        return None
    if p.suffix.lower() not in EXTENSIONES or p.name == "grabacion_completa.mp4":
        return None
    for carpeta in carpetas:
        if not carpeta:
            continue
        try:
            p.relative_to(Path(carpeta).resolve())
        except (ValueError, OSError):
            continue
        return p if p.is_file() else None
    return None


class ServidorLocal:
    def __init__(self, cfg, version="", origen_panel=""):
        self.cfg = cfg
        self.version = version
        self.origen = origen_panel.rstrip("/")
        self.token = secrets.token_urlsafe(24)
        self.puerto = None
        self.httpd = None

    def carpetas(self):
        # Carpeta actual y la base completa (incluye carpetas de clips
        # anteriores dentro de JDMViralClips); nunca la de grabaciones.
        clips = self.cfg.get("carpeta_clips")
        extra = self.cfg.get("carpetas_clips_anteriores") or []
        return [c for c in [clips, *extra] if c]

    def url_base(self):
        return f"http://127.0.0.1:{self.puerto}" if self.puerto else None

    def iniciar(self):
        servidor = self
        class Manejador(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _cors(self):
                origen = self.headers.get("Origin")
                if origen and (not servidor.origen or origen == servidor.origen):
                    self.send_header("Access-Control-Allow-Origin", origen)
                    self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Private-Network", "true")

            def _error(self, codigo, texto):
                cuerpo = texto.encode("utf-8")
                self.send_response(codigo)
                self._cors()
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Range")
                self.end_headers()

            def do_GET(self):
                url = urlparse(self.path)
                q = parse_qs(url.query)
                if not secrets.compare_digest((q.get("t") or [""])[0], servidor.token):
                    return self._error(403, "token inválido")
                if url.path == "/ping":
                    cuerpo = ('{"ok": true, "version": "%s"}' % servidor.version).encode("utf-8")
                    self.send_response(200); self._cors()
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(cuerpo)))
                    self.end_headers(); self.wfile.write(cuerpo)
                    return
                if url.path != "/archivo":
                    return self._error(404, "no encontrado")
                p = ruta_permitida((q.get("ruta") or [""])[0], servidor.carpetas())
                if p is None:
                    return self._error(404, "El archivo no está en esta PC.")
                self._enviar_archivo(p, (q.get("descargar") or ["0"])[0] == "1")

            def _enviar_archivo(self, p, descargar):
                total = p.stat().st_size
                inicio, fin = 0, total - 1
                rango = self.headers.get("Range")
                if rango and rango.startswith("bytes="):
                    a, _, b = rango[6:].split(",")[0].partition("-")
                    try:
                        if a: inicio = int(a); fin = int(b) if b else total - 1
                        elif b: inicio = max(0, total - int(b))
                    except ValueError:
                        inicio, fin = 0, total - 1
                    fin = min(fin, total - 1)
                    if inicio > fin:
                        return self._error(416, "rango inválido")
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {inicio}-{fin}/{total}")
                else:
                    self.send_response(200)
                self._cors()
                self.send_header("Content-Type", EXTENSIONES.get(p.suffix.lower()) or
                                 mimetypes.guess_type(p.name)[0] or "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(fin - inicio + 1))
                if descargar:
                    self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(p.name)}")
                self.end_headers()
                with open(p, "rb") as f:
                    f.seek(inicio)
                    pendiente = fin - inicio + 1
                    try:
                        while pendiente > 0:
                            bloque = f.read(min(1024 * 1024, pendiente))
                            if not bloque: break
                            self.wfile.write(bloque); pendiente -= len(bloque)
                    except (ConnectionError, OSError):
                        pass

        puertos = [int(self.cfg["puerto_local"])] if self.cfg.get("puerto_local") else list(PUERTOS)
        for puerto in puertos:
            try:
                self.httpd = ThreadingHTTPServer(("127.0.0.1", puerto), Manejador)
                self.httpd.daemon_threads = True
                self.puerto = puerto
                break
            except OSError:
                continue
        if self.httpd is None:
            return False
        threading.Thread(target=self.httpd.serve_forever, name="servidor-local", daemon=True).start()
        return True


def borrar_archivos_de_clips(rutas, carpetas):
    """Borra en ESTA PC el MP4 de cada clip y sus derivados (miniatura,
    subtítulos). Solo dentro de las carpetas de clips; nunca grabaciones
    completas. Devuelve (borrados, omitidos)."""
    borrados, omitidos = [], []
    for ruta in rutas or []:
        if not ruta:
            continue
        base = Path(str(ruta))
        candidatos = [base, base.with_suffix(".jpg"),
                      base.with_name(base.stem + ".subtitulado.mp4"),
                      base.with_name(base.stem + ".subtitulos.json"),
                      base.with_name(base.stem + ".subtitulos.ass")]
        principal_ok = False
        for i, cand in enumerate(candidatos):
            try:
                p = cand.resolve()
            except (OSError, ValueError):
                continue
            if p.name == "grabacion_completa.mp4" or not p.is_file():
                continue
            if not any(_dentro(p, c) for c in carpetas if c):
                if i == 0: omitidos.append(str(cand))
                continue
            try:
                os.remove(p); borrados.append(p.name)
                if i == 0: principal_ok = True
            except OSError:
                if i == 0: omitidos.append(str(cand))
        if not principal_ok and str(base) not in omitidos and base.exists():
            omitidos.append(str(base))
    return borrados, omitidos


def _dentro(p, carpeta):
    try:
        p.relative_to(Path(carpeta).resolve())
        return True
    except (ValueError, OSError):
        return False
