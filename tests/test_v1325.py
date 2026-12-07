"""v1.3.25 — la ventana de login del motor se abre SIN el puerto de
depuración.

Motivo (2026-12-03, en vivo en la PC de Jose): el motor abría su
ventana de YouTube con --remote-debugging-port=9223 y Google
bloqueaba el inicio de sesión en esa ventana («iniciar sesión no me
deja»). La ventana de login ahora es un navegador normal con el
perfil dedicado; Jose inicia sesión, la cierra, y el motor levanta
el perfil sin ventana (con puerto) solo para exportar las cookies.
Si la ventana sigue abierta al exportar, el perfil queda «en uso»
y el aviso le dice que la cierre.
"""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "worker-windows"))

import sesion_youtube as sy  # noqa: E402


def _captura_lanzamiento(monkeypatch):
    """Sustituye Popen y _buscar_navegador; devuelve la lista de
    listas de argumentos con las que se «lanzó» el navegador."""
    lanzamientos = []

    class _Proc:
        pass

    monkeypatch.setattr(sy, "_buscar_navegador", lambda: "msedge.exe")
    monkeypatch.setattr(sy.subprocess, "Popen",
                        lambda args, **kw: lanzamientos.append(list(args))
                        or _Proc())
    return lanzamientos


def test_ventana_login_sin_puerto_de_depuracion(monkeypatch, tmp_path):
    monkeypatch.setenv("JDM_CARPETA_DATOS", str(tmp_path))
    lanzamientos = _captura_lanzamiento(monkeypatch)
    assert sy._lanzar_navegador(visible=True)
    args = lanzamientos[0]
    assert any(a.startswith("--user-data-dir=") for a in args)
    assert not any("remote-debugging-port" in a for a in args), (
        "la ventana de login NO debe llevar el puerto: Google "
        "bloquea el inicio de sesión en navegadores con ese flag")
    assert "--headless=new" not in args


def test_lanzamiento_headless_con_puerto_para_exportar(monkeypatch, tmp_path):
    monkeypatch.setenv("JDM_CARPETA_DATOS", str(tmp_path))
    lanzamientos = _captura_lanzamiento(monkeypatch)
    assert sy._lanzar_navegador(visible=False)
    args = lanzamientos[0]
    assert f"--remote-debugging-port={sy.PUERTO_CDP}" in args
    assert "--headless=new" in args


def test_refresco_perfil_en_uso_pide_cerrar_la_ventana(monkeypatch):
    monkeypatch.setattr(sy, "_ventana_abierta", False)
    monkeypatch.setattr(
        sy, "exportar_cookies_cdp",
        lambda carpeta=None: (False, "el perfil del motor está en uso: "
                                     "la ventana de YouTube del motor "
                                     "sigue abierta"))
    reintentar, aviso = sy.refrescar_sesion()
    assert not reintentar
    assert "sigue abierta" in aviso and "GRABAR" in aviso


def test_aviso_primera_ventana_pide_cerrarla_al_terminar(monkeypatch):
    monkeypatch.setattr(sy, "_ventana_abierta", False)
    monkeypatch.setattr(
        sy, "exportar_cookies_cdp",
        lambda carpeta=None: (False, "el perfil del motor aún no "
                                     "tiene la sesión de YouTube "
                                     "iniciada"))
    monkeypatch.setattr(sy, "abrir_ventana_login",
                        lambda carpeta=None: True)
    _, aviso = sy.refrescar_sesion()
    assert "inicia sesión" in aviso and "solo una vez" in aviso
    assert "CIÉRRALA" in aviso


def test_version_1_3_25_y_manifiesto():
    import worker as worker_mod
    assert worker_mod.VERSION == "1.3.28"
    manifiesto = json.loads((REPO / "worker-windows" / "manifest.json")
                            .read_text(encoding="utf-8"))
    assert manifiesto["version"] == "1.3.28"
    assert "sesion_youtube.py" in manifiesto["files"]
