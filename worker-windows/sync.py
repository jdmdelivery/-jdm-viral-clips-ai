"""Cliente de sincronización con la API (HTTPS). Cola local offline en JSON:
si no hay internet, los resultados se guardan y se envían al reconectar."""
import json
from pathlib import Path
import requests

class ApiClient:
    def __init__(self, base_url, worker_token, cola_path=None, subidas_automaticas=False):
        self.base = base_url.rstrip("/")
        self.headers = {"X-Worker-Token": worker_token}
        self.cola_path = Path(cola_path or "cola-offline.json")
        # Apagado por defecto: los clips se quedan en esta PC y solo se sube
        # lo que se pide explícitamente (trabajo «subir_clip»).
        self.subidas_automaticas = bool(subidas_automaticas)
    def _req(self, metodo, ruta, **kw):
        return requests.request(metodo, self.base + ruta, headers=self.headers, timeout=30, **kw)
    def heartbeat(self, version=None):
        try:
            if version is not None:
                r = self._req("POST", "/workers/heartbeat", json={"version": version})
            else:
                r = self._req("POST", "/workers/heartbeat")
            return r.status_code == 200
        except requests.RequestException:
            return False
    def reportar_almacen(self, version, almacen):
        """Latido con el resumen del almacenamiento local. Devuelve el JSON
        de la API (incluye «carpeta_local» si el dueño eligió otra) o None."""
        try:
            r = self._req("POST", "/workers/heartbeat",
                          json={"version": version, "almacen_local": almacen})
            return r.json() if r.status_code == 200 else None
        except (requests.RequestException, ValueError):
            return None
    def subida_directa(self, clip_id, ruta, thumb=None):
        """Sube el clip DIRECTO a R2 con una URL firmada que entrega la API:
        el video nunca pasa por el servidor. Devuelve None si la API no
        tiene R2 (el llamador usa la subida clásica), o un dict con el
        resultado. Si R2 ya tiene el mismo archivo, no se sube de nuevo."""
        import hashlib
        digest = hashlib.sha256()
        with open(ruta, "rb") as f:
            for bloque in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(bloque)
        sha, tam = digest.hexdigest(), Path(ruta).stat().st_size
        r = self._req("POST", f"/clips/{clip_id}/subida-directa", json={"sha256": sha, "bytes": tam})
        r.raise_for_status()
        plan = r.json()
        if plan.get("modo") == "servidor":
            return None
        if plan.get("modo") == "ya_existe":
            return {"modo": "ya_existe", "bytes": 0, "miniatura": False}
        with open(ruta, "rb") as f:
            requests.put(plan["url_video"], data=f, headers={"Content-Type": "video/mp4"},
                         timeout=600).raise_for_status()
        miniatura = False
        if thumb and Path(thumb).is_file() and plan.get("url_miniatura"):
            try:
                with open(thumb, "rb") as f:
                    requests.put(plan["url_miniatura"], data=f, headers={"Content-Type": "image/jpeg"},
                                 timeout=120).raise_for_status()
                miniatura = True
            except requests.RequestException:
                pass
        self._req("POST", f"/clips/{clip_id}/subida-directa/confirmar",
                  json={"sha256": sha, "bytes": tam, "miniatura": miniatura}).raise_for_status()
        return {"modo": "r2", "bytes": tam, "miniatura": miniatura}
    def descargar_proyecto(self, project_id, destino):
        """Descarga el video de un proyecto desde la API (GET /projects/{id}/file)
        en streaming: escribe a un .part y renombra atómicamente al completar."""
        destino = Path(destino)
        destino.parent.mkdir(parents=True, exist_ok=True)
        parcial = Path(str(destino) + ".part")
        with requests.get(self.base + f"/projects/{project_id}/file", headers=self.headers,
                          timeout=600, stream=True) as r:
            r.raise_for_status()
            with open(parcial, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk: f.write(chunk)
        parcial.replace(destino)
        return destino
    def reportar_en_vivo(self, session_id, events, clips):
        """Ingesta del radar EN VIVO: eventos y clips detectados DURANTE la
        grabación (POST /workers/sessions/{id}/live-events, token de
        trabajador). Devuelve el resumen de la API (guardados/duplicados)."""
        r = self._req("POST", f"/workers/sessions/{session_id}/live-events",
                      json={"events": events, "clips": clips})
        r.raise_for_status()
        return r.json()
    def reportar_progreso(self, session_id, bytes_captura):
        """Actualiza el contador de bytes de la sesión. Si la red falla, no tumba el bucle."""
        try:
            r = self._req("POST", f"/workers/sessions/{session_id}/progreso",
                          json={"bytes": int(bytes_captura or 0)})
            return r.status_code == 200
        except requests.RequestException:
            return False
    def reclamar(self):
        r = self._req("POST", "/jobs/claim")
        r.raise_for_status()
        return r.json().get("job")
    def completar(self, job_id, result):
        try:
            r = self._req("POST", f"/jobs/{job_id}/complete", json={"result": result})
            r.raise_for_status()
            return True
        except requests.RequestException:
            self.guardar_pendiente({"accion": "complete", "job_id": job_id, "result": result})
            return False
    def completar_detalle(self, job_id, result):
        """Igual que completar(), pero devuelve el JSON de la API (p. ej.
        {"ok": True, "clip_ids": [...]}) cuando la compleción llega; si la
        red falla, encola el resultado offline y devuelve None."""
        try:
            r = self._req("POST", f"/jobs/{job_id}/complete", json={"result": result})
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            self.guardar_pendiente({"accion": "complete", "job_id": job_id, "result": result})
            return None
    def subir_clip(self, clip_id, ruta, reintentos=3):
        """Sube la COPIA de un clip al servidor (POST /clips/{id}/archivo,
        token de trabajador) en streaming: el archivo se envía como cuerpo
        crudo desde disco, sin cargarlo entero en memoria. Reintenta ante
        fallos de red o 5xx; un 4xx (404/413…) no se reintenta. Devuelve el
        JSON de la API; si todo falla, lanza la última excepción."""
        import time as _time
        ultimo = None
        for intento in range(1, max(1, reintentos) + 1):
            try:
                with open(ruta, "rb") as f:
                    r = requests.post(self.base + f"/clips/{clip_id}/archivo",
                                      headers={**self.headers, "Content-Type": "video/mp4"},
                                      data=f, timeout=600)
                if r.status_code < 500:
                    r.raise_for_status()  # 4xx: error definitivo, sin reintento
                    return r.json()
                ultimo = requests.HTTPError(f"HTTP {r.status_code} al subir el clip {clip_id}")
            except requests.RequestException as e:
                ultimo = e
            if intento < max(1, reintentos):
                _time.sleep(2 * intento)
        raise ultimo
    def subir_miniatura(self, clip_id, ruta, reintentos=3):
        """Sube la MINIATURA (JPG) del clip al servidor (POST
        /clips/{id}/miniatura-archivo, token de trabajador): el JPG se
        genera en esta PC junto al MP4 y el panel no puede servir la ruta
        local, así que sin esta copia el clip sale «Sin miniatura».
        Mismo criterio de reintentos que subir_clip."""
        import time as _time
        ultimo = None
        for intento in range(1, max(1, reintentos) + 1):
            try:
                with open(ruta, "rb") as f:
                    r = requests.post(self.base + f"/clips/{clip_id}/miniatura-archivo",
                                      headers={**self.headers, "Content-Type": "image/jpeg"},
                                      data=f, timeout=120)
                if r.status_code < 500:
                    r.raise_for_status()  # 4xx: error definitivo, sin reintento
                    return r.json()
                ultimo = requests.HTTPError(f"HTTP {r.status_code} al subir la miniatura del clip {clip_id}")
            except requests.RequestException as e:
                ultimo = e
            if intento < max(1, reintentos):
                _time.sleep(2 * intento)
        raise ultimo
    def subir_subtitulado(self, clip_id, ruta, reintentos=3):
        """Sube el MP4 con subtítulos ya quemados. No envía la ruta local:
        el servidor lo guarda con la clave del clip."""
        import time as _time
        ultimo = None
        for intento in range(1, max(1, reintentos) + 1):
            try:
                with open(ruta, "rb") as f:
                    r = requests.post(self.base + f"/clips/{clip_id}/subtitulado",
                                      headers={**self.headers, "Content-Type": "video/mp4"},
                                      data=f, timeout=600)
                if r.status_code < 500:
                    r.raise_for_status()
                    return r.json()
                ultimo = requests.HTTPError(f"HTTP {r.status_code} al subir subtítulos del clip {clip_id}")
            except requests.RequestException as e:
                ultimo = e
            if intento < max(1, reintentos):
                _time.sleep(2 * intento)
        raise ultimo
    def reportar_subtitulos(self, file_path, estado, error="", texto="", subtitulo_path=""):
        """Avisa al panel el resultado de los subtítulos. Nunca lanza: un fallo
        de red no afecta a la grabación ni borra el clip original."""
        try:
            r = self._req("POST", "/workers/clips/subtitulos", json={
                "file_path": file_path, "estado": estado, "error": error or "",
                "texto": texto or "", "subtitulo_path": ""})
            if r.status_code >= 400:
                return {"ok": False, "motivo": f"HTTP {r.status_code}"}
            return r.json()
        except requests.RequestException as e:
            return {"ok": False, "motivo": str(e)}
    def fallar(self, job_id, error):
        try:
            self._req("POST", f"/jobs/{job_id}/fail", json={"error": str(error)})
        except requests.RequestException:
            self.guardar_pendiente({"accion": "fail", "job_id": job_id, "error": str(error)})
    def guardar_pendiente(self, item):
        cola = json.loads(self.cola_path.read_text(encoding="utf-8-sig")) if self.cola_path.exists() else []
        cola.append(item)
        self.cola_path.write_text(json.dumps(cola, indent=1), encoding="utf-8")
    def sincronizar_pendientes(self):
        if not self.cola_path.exists(): return 0
        cola = json.loads(self.cola_path.read_text(encoding="utf-8-sig"))
        enviados = 0
        for item in cola:
            try:
                if item["accion"] == "complete":
                    self._req("POST", f"/jobs/{item['job_id']}/complete", json={"result": item["result"]}).raise_for_status()
                else:
                    self._req("POST", f"/jobs/{item['job_id']}/fail", json={"error": item["error"]}).raise_for_status()
                enviados += 1
            except requests.RequestException:
                break
        self.cola_path.write_text(json.dumps(cola[enviados:], indent=1), encoding="utf-8")
        return enviados
