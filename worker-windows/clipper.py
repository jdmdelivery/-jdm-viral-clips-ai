"""Generación/exportación de clips. Vertical 9:16 1080x1920 por defecto: la imagen
llena todo el cuadro (escala y recorte del sobrante), sin fondo borroso. También 16:9 y 1:1.
Subtítulos: NUNCA se queman en el MP4 exportado (aunque se pase srt).
La transcripción interna se conserva aparte para IA/títulos."""
import subprocess
from pathlib import Path
from procesos import SIN_VENTANA

FORMATOS = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}

# Regla de Jose (2026-11-14, ajustada el 2026-11-23: «tiene que hacer
# short de un minuto y más»): todo corte dura entre 60 y 120 segundos,
# «depende» del momento. Ver contexto().
MIN_CLIP_S = 60.0
MAX_CLIP_S = 120.0

def _ventana_crop(src_w, src_h, out_w, out_h, centro=None, zoom=1.0):
    """Ventana de recorte (ancho, alto, x, y) en píxeles de la FUENTE
    para llenar el formato de salida, centrada en «centro» (x, y de la
    fuente; por defecto el centro del cuadro) y con «zoom» < 1 para
    acercar (la ventana se encoge alrededor del centro). Dimensiones
    pares y ventana siempre dentro del cuadro: matemática pura."""
    escala = max(out_w / src_w, out_h / src_h)
    base_w, base_h = out_w / escala, out_h / escala
    cw = max(16.0, min(float(src_w), base_w * zoom))
    ch = max(16.0, min(float(src_h), base_h * zoom))
    # Mantener la proporción de salida tras el zoom/recorte.
    prop = out_w / out_h
    if cw / ch > prop:
        ch = cw / prop
    else:
        cw = ch * prop
    if cw > src_w:
        cw = float(src_w); ch = cw / prop
    if ch > src_h:
        ch = float(src_h); cw = ch * prop
    cx, cy = centro if centro else (src_w / 2, src_h / 2)
    x = min(max(0.0, cx - cw / 2), src_w - cw)
    y = min(max(0.0, cy - ch / 2), src_h - ch)
    par = lambda v: max(2, int(round(v / 2.0)) * 2)
    cw, ch = par(cw), par(ch)
    # El redondeo a pares puede empujar la ventana 1-2 px fuera: se
    # re-encaja dentro del cuadro para que crop nunca falle.
    x = min(par(x) if x > 0 else 0, max(0, src_w - cw))
    y = min(par(y) if y > 0 else 0, max(0, src_h - ch))
    return cw, ch, x, y


def duracion_clip(path):
    """Duración REAL de un archivo según ffprobe (format=duration).
    0.0 si no se pudo medir: quien la usa decide el respaldo, pero
    nadie debe reportar como duración la que se PIDIO sin medir la
    que SALIÓ (v1.3.23: el panel enseñó «60 s» en clips de 20/40 s)."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=60, creationflags=SIN_VENTANA)
        return float((r.stdout or "").strip())
    except Exception:
        return 0.0


def _datos_fuente(fuente):
    """(ancho, alto, hay_audio, duracion_s) de la fuente según ffprobe.
    La duración es la REAL del archivo (v1.3.23): las ventanas se
    validan contra ella, no contra lo que un manifest diga."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,width,height", "-of", "csv=p=0", str(fuente)],
                       capture_output=True, text=True, timeout=60, creationflags=SIN_VENTANA)
    ancho = alto = 0
    audio = False
    for linea in (r.stdout or "").splitlines():
        partes = [p.strip() for p in linea.split(",")]
        if "video" in partes:
            nums = [p for p in partes if p.isdigit()]
            if len(nums) >= 2:
                ancho, alto = int(nums[0]), int(nums[1])
        if "audio" in partes:
            audio = True
    return ancho, alto, audio, duracion_clip(fuente)


def _centro_por_caras(vision, fuente, inicio_s, dur, src_w):
    """Centro (x, y) de la persona según las caras de la ventana.

    v1.3.23: se muestrea la ventana entera (un instante cada ~6 s,
    entre 3 y 10 muestras repartidas), no solo tres puntos como la
    1.3.22 — una cara que solo se ve un tramo ya no se pierde. Las
    caras se agrupan por cercanía horizontal (la misma persona a lo
    largo del clip) y gana el grupo más frecuente; a igualdad, el de
    mayor área total. Del grupo ganador se toma su cara más grande.
    Sin caras en ningún instante: None."""
    n = min(10, max(3, int(round(dur / 6.0))))
    cajas = []
    for i in range(n):
        ub = vision.ubicar_rostro(fuente, segundo=float(inicio_s) + dur * (i + 0.5) / n)
        if ub.get("disponible") and ub.get("rostro"):
            cajas.append(ub["rostro"])
    if not cajas:
        return None
    if len(cajas) == 1:
        x, y, rw, rh = cajas[0]
        return (x + rw / 2, y + rh / 2)
    tol = max(24.0, src_w * 0.15)
    grupos = []
    for caja in sorted(cajas, key=lambda c: c[0] + c[2] / 2):
        cx = caja[0] + caja[2] / 2
        if grupos:
            g = grupos[-1]
            media = sum(b[0] + b[2] / 2 for b in g) / len(g)
            if abs(cx - media) <= tol:
                g.append(caja)
                continue
        grupos.append([caja])
    ganador = max(grupos, key=lambda g: (len(g), sum(b[2] * b[3] for b in g)))
    x, y, rw, rh = max(ganador, key=lambda b: b[2] * b[3])
    return (x + rw / 2, y + rh / 2)


def _centro_por_movimiento(vision, fuente, inicio_s, fin_s, src_h):
    """Centro (x, y) según el movimiento de la ventana (respaldo sin
    caras de la v1.3.23): vision.centroide_movimiento da el centro de
    masas horizontal de lo que se mueve — la persona acostada hablando
    ES la acción aunque no enseñe la cara; el sofá vacío no se mueve.
    La y queda en el centro del cuadro (la señal es solo horizontal).
    Sin señal de movimiento: None."""
    mov = vision.centroide_movimiento(fuente, float(inicio_s), float(fin_s))
    if mov.get("disponible") and mov.get("centro_x") is not None:
        return (mov["centro_x"], src_h / 2)
    return None


def _filtro_encuadre(fuente, inicio_s, fin_s, formato):
    """Filtro de encuadre ENFOCADO EN LA GENTE (v1.3.22, reforzado en
    la v1.3.23 por orden de Jose: «encuadre profesional centrado en el
    personaje siempre»). Orden de decisión:
      1. CARAS muestreadas en toda la ventana (_centro_por_caras).
      2. MOVIMIENTO de la ventana (_centro_por_movimiento): cubre al
         personaje sin cara detectable (acostado, de espaldas, lejos).
      3. None: el llamador usa el recorte centrado clásico de la 1.3.19.
    Ante cualquier fallo: None. Una sola pasada de FFmpeg como la
    1.3.19; la duración y el audio del clip no se tocan."""
    try:
        import vision
        w, h = FORMATOS[formato]
        src_w, src_h, _audio, _dur = _datos_fuente(fuente)
        if not src_w or not src_h:
            return None
        dur = float(fin_s) - float(inicio_s)
        if dur <= 0:
            return None
        centro = _centro_por_caras(vision, fuente, inicio_s, dur, src_w)
        if centro is None:
            centro = _centro_por_movimiento(vision, fuente, inicio_s, fin_s, src_h)
        if centro is None:
            return None
        cw, ch, cx, cy = _ventana_crop(src_w, src_h, w, h, centro, 1.0)
        return f"[0:v]crop={cw}:{ch}:{cx}:{cy},scale={w}:{h},setsar=1[v]"
    except Exception:
        return None


def exportar_clip(fuente, inicio_s, fin_s, salida, formato="9:16", subtitulos=False, srt=None,
                  minimo_s=MIN_CLIP_S):
    """Exporta el clip [inicio_s, fin_s] de la fuente a «salida».

    GARANTÍA DE DURACIÓN (v1.3.23; regla de Jose: cortes de un minuto
    en adelante). El panel llegó a enseñar «60 s» en clips reales de
    20/40 s porque la ventana se calculaba contra duraciones de un
    manifest y nadie medía el archivo que salía. Ahora:
      - Se sonda la duración REAL de la fuente. Si la ventana se sale
        del final, se DESPLAZA hacia atrás conservando el largo pedido
        (fin = fin real de la fuente).
      - Si ni desplazando cabe el mínimo (la fuente misma dura menos
        que minimo_s), se levanta ValueError EXPLÍCITO: el llamador
        (radar/analyzer) elige otro momento en vez de entregar en
        silencio un clip corto.
      - Tras exportar se sonda el archivo producido: si dura menos
        que minimo_s − 0,5 s, se BORRA y se levanta RuntimeError.
    minimo_s=0 desactiva la garantía (solo lo usan las pruebas del
    encuadre, con fuentes sintéticas cortas a propósito).

    AUDIO (auditoría v1.3.23, precisión medida en la v1.3.24): el corte
    usa «-ss»/«-to» como opciones de ENTRADA con recodificación
    completa de ambas pistas (libx264 + AAC; no hay copia de flujo en
    ningún paso): FFmpeg busca el keyframe anterior y
    decodifica/descarta hasta el instante exacto, así que audio y
    video se cortan sobre la MISMA línea de tiempo de la fuente y la
    exportación PRESERVA la sincronía que traiga la fuente. Medido con
    fuentes flash/pitido: la recodificación añade solo un residuo
    propio de ≈ −35/−46 ms (la pista de video nace ~1 frame tras el
    audio: retardo inicial del codificador x264 + granularidad del
    AAC), dentro de la tolerancia habitual de emisión (+40/−60 ms) y
    sin deriva. Los desfases de SEGUNDOS no nacen aquí: nacían en la
    grabación (compensación v1.3.18 retirada en la v1.3.24, ver
    recorder.py) y el sesgo de ~66 ms del concat sin «-copyts» del
    radar (corregido en radar.py). No se «corrige» el residuo con
    retrasos fijos: sería peor que el residuo."""
    if fin_s <= inicio_s: raise ValueError("fin debe ser mayor que inicio")
    # subtitulos/srt se ignoran a propósito: no quemar SRT/ASS/VTT.
    _ = (subtitulos, srt)
    inicio_s, fin_s = float(inicio_s), float(fin_s)
    if inicio_s < 0.0:
        inicio_s = 0.0
    if minimo_s and minimo_s > 0:
        _w, _h, _a, dur_fuente = _datos_fuente(fuente)
        if dur_fuente > 0:
            if fin_s > dur_fuente:
                largo = fin_s - inicio_s
                fin_s = dur_fuente
                inicio_s = max(0.0, fin_s - largo)
        if fin_s - inicio_s < minimo_s - 0.5:
            detalle = (f"fuente de {dur_fuente:.1f} s" if dur_fuente > 0
                       else "fuente sin duración medible")
            raise ValueError(
                f"Clip imposible sin romper la regla de {minimo_s:.0f} s: ventana útil "
                f"{fin_s - inicio_s:.1f} s ({detalle}). "
                "No se entrega un clip corto en silencio; elige otro momento.")
    w, h = FORMATOS[formato]
    fc = _filtro_encuadre(fuente, inicio_s, fin_s, formato) or \
        f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}[v]"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-ss", str(inicio_s), "-to", str(fin_s), "-i", str(fuente),
           "-filter_complex", fc, "-map", "[v]", "-map", "0:a:0?",
           "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-ar", "48000", "-shortest", str(salida)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, creationflags=SIN_VENTANA)
    if r.returncode != 0 or not Path(salida).exists():
        raise RuntimeError(f"FFmpeg exportando clip falló: {r.stderr[-600:]}")
    if minimo_s and minimo_s > 0:
        real = duracion_clip(salida)
        if real < minimo_s - 0.5:
            try: Path(salida).unlink(missing_ok=True)
            except OSError: pass
            raise RuntimeError(
                f"El clip exportado dura {real:.1f} s (< {minimo_s - 0.5:.1f} s): "
                "se descarta en vez de reportarlo como válido.")
    return str(salida)

def miniatura(fuente, segundo, salida):
    r = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", str(segundo),
                        "-i", str(fuente), "-frames:v", "1", str(salida)],
                       capture_output=True, text=True, timeout=120, creationflags=SIN_VENTANA)
    return str(salida) if r.returncode == 0 and Path(salida).exists() else None

LARGOS_ELEGIBLES = (60, 75, 90, 120)

def ventana_solicitada(evento_inicio, evento_fin, duracion_total, largo_s=None, pre_s=30, post_s=25):
    """Si largo_s es 60, 75, 90 o 120, el clip dura eso (centrado en el momento
    y recortado al video real). Si no, se usa la ventana automática de contexto()."""
    if largo_s in LARGOS_ELEGIBLES:
        total = float(duracion_total)
        largo = float(largo_s)
        centro = (float(evento_inicio) + float(evento_fin)) / 2
        ini = max(0.0, centro - largo / 2)
        fin = min(total, ini + largo)
        ini = max(0.0, fin - largo)
        if fin - ini < 0.4:
            raise ValueError("El video es demasiado corto para generar ese clip.")
        return ini, fin
    return contexto(evento_inicio, evento_fin, duracion_total, pre_s, post_s)

def clip_tiene_video(path):
    """True si el MP4 existe, pesa algo y ffprobe ve una pista de video."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size < 1024:
        return False
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(p)],
                           capture_output=True, text=True, timeout=30, creationflags=SIN_VENTANA)
        return r.returncode == 0 and "video" in (r.stdout or "")
    except Exception:
        return False

def contexto(evento_inicio, evento_fin, duracion_total, pre_s=30, post_s=25):
    """Ventana del clip: el evento con pre_s de contexto antes y post_s después,
    ajustada a la regla de duración de Jose (60–120 s «depende» del momento):
    - Si el video completo dura menos de 60 s, el clip es el video entero
      (no se inventa duración que no existe).
    - Ventana base = evento + pre + post. Si queda por debajo de 60 s, se
      extiende primero por el post y luego por el pre hasta llegar a 60 s
      o agotar el video.
    - Si se pasa de 120 s, se recorta primero el post, luego el pre y por
      último la cola del evento; el inicio del evento nunca se mueve."""
    total = float(duracion_total)
    if total <= MIN_CLIP_S:
        return 0.0, total
    inicio = max(0.0, float(evento_inicio) - pre_s)
    fin = min(total, float(evento_fin) + post_s)
    dur = fin - inicio
    if dur < MIN_CLIP_S:
        falta = MIN_CLIP_S - dur
        extra_post = min(falta, total - fin)
        fin += extra_post; falta -= extra_post
        if falta > 0:
            extra_pre = min(falta, inicio)
            inicio -= extra_pre
    elif dur > MAX_CLIP_S:
        sobra = dur - MAX_CLIP_S
        # 1) recortar el post: del final de la ventana hacia el fin del evento
        recorte = min(sobra, max(0.0, fin - float(evento_fin)))
        fin -= recorte; sobra -= recorte
        # 2) recortar el pre: del inicio del evento hacia el inicio de la ventana
        if sobra > 0:
            recorte = min(sobra, max(0.0, float(evento_inicio) - inicio))
            inicio += recorte; sobra -= recorte
        # 3) recortar la cola del evento (su inicio queda intacto)
        if sobra > 0:
            fin -= sobra
    return inicio, fin
