import json
import os
import platform
import shutil
import subprocess
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET
from env_utils import get_ffmpeg_exe

"""
DOCUMENTO DE INGENIERIA: VB-ENG-006
Export Intelligence Engine (Motor de Exportacion e Intercambio)

Lee el estado estructurado del Timeline guardado en SQLite y escribe un
archivo XML/EDL de sintaxis perfecta para DaVinci Resolve (FCPXML v1.8) o
Adobe Premiere Pro (FCP XML v12 / <xmeml version="5">).

No descarga archivos, no comprime video ni modifica la estructura logica
del proyecto: su limite concluye con la escritura fisica exitosa del
archivo de intercambio en disco.
"""


# =============================================================================
# Constantes del spec (VB-ENG-006 §4, §5)
# =============================================================================

FCPXML_VERSION = "1.8"          # Version de sintaxis FCPXML para DaVinci Resolve
FCP_TIMESCALE = 2400            # 24fps * 100 (escala temporal FCPXML). El ejemplo
                                # XML del spec es internamente consistente con 2400
                                # (1.5s -> 3600/2400s), a diferencia de la prosa
                                # "150/100s" que es inconsistente. Se usa 2400.
XMEML_VERSION = "5"             # Raiz <xmeml version="5"> para Premiere Pro
DEFAULT_FRAME_RATE = 24.0
TARGET_AUDIO_SAMPLE_RATE = 48000  # Caso de borde §7: remuestreo a 48kHz

# Conversion de offset normalizado (~[-0.5, 0.5]) a pixeles. El ejemplo del spec
# muestra position="-430.0" para un reframe centrado a la izquierda; este factor
# reproduce ese rango (~860px de ancho efectivo en 1080p escalado a vertical).
POSITION_PIXEL_CONVERSION = 860.0

# Esquemas sinteticos: no apuntan a archivos fisicos reales en disco.
SYNTHETIC_SCHEMES = ("placeholder://", "caption://")


# =============================================================================
# Helpers puros de conversion de tiempo y sanitizacion (Regla 1)
# =============================================================================

def seconds_to_fcpxml(t: float, timescale: int = FCP_TIMESCALE) -> str:
    """
    Convierte segundos a fraccion temporal FCPXML: '3600/2400s' para 1.5s.
    """
    if t is None:
        t = 0.0
    ticks = int(round(float(t) * timescale))
    return f"{ticks}/{timescale}s"


def seconds_to_frames(t: float, fps: float = DEFAULT_FRAME_RATE) -> int:
    """Convierte segundos a fotogramas absolutos (Premiere XML v12)."""
    if t is None:
        t = 0.0
    return int(round(float(t) * fps))


def sanitize_xml_text(text: str) -> str:
    """
    Regla 1 (Sanitizacion Obligatoria de Texto, VB-ENG-006 §6).
    Traduce caracteres especiales a sus entidades XML. El orden importa: el
    ampersand se procesa primero para no doble-escapar las entidades insertadas.
    """
    if text is None:
        return ""
    # 'amp' primero
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    text = text.replace('"', "&quot;")
    return text


def parse_caption_text_from_path(file_path: str) -> str:
    """
    Extrae el texto de un subtitulo desde el file_path del asset sintetico
    de caption ('caption://<id>?text=<texto>') generado por el Timeline Engine.
    """
    if not file_path or "text=" not in file_path:
        return ""
    return file_path.split("text=", 1)[1]


def normalize_pixel_offset(normalized_offset: float) -> float:
    """
    Convierte el offset de posicion normalizado (proveniente del Timeline Engine,
    rango ~[-0.5, 0.5]) a pixeles para serializarlo al XML del NLE destino.
    """
    return round(float(normalized_offset) * POSITION_PIXEL_CONVERSION, 1)


# =============================================================================
# Media Linker — algoritmo de vinculacion de medios (VB-ENG-006 §3)
# =============================================================================

class MediaLinker:
    """
    Resuelve rutas absolutas de medios y normaliza URIs file:// segun el
    sistema operativo de destino del editor. Verifica la existencia fisica
    del recurso antes de escribirlo en el XML.
    """

    def __init__(self, target_os: Optional[str] = None):
        # Si no se especifica, se asume el OS actual del proceso
        self.target_os = (target_os or self._detect_os()).lower()

    @staticmethod
    def _detect_os() -> str:
        system = platform.system().lower()
        if system.startswith("win"):
            return "windows"
        if system == "darwin":
            return "macos"
        return "linux"

    @staticmethod
    def is_synthetic(path: str) -> bool:
        """Un recurso sintetico (placeholder/caption) no es un archivo fisico."""
        if not path:
            return True
        return path.startswith(SYNTHETIC_SCHEMES)

    def resolve(self, file_path: str) -> Tuple[str, bool, Optional[str]]:
        """
        Verifica la existencia fisica del recurso.

        Devuelve (uri_normalizada, existe_fisicamente, ruta_fisica).
        Para recursos sinteticos, existe=False y uri=el esquema tal cual.
        """
        if self.is_synthetic(file_path):
            # Los sinteticos no son archivos offline reales: se exportan como
            # clips de texto/placeholder, no se enlazan a un file:// fisico.
            return (file_path, False, None)

        abs_path = os.path.abspath(file_path)
        exists = os.path.exists(abs_path)
        uri = self.normalize_uri(abs_path, self.target_os)
        return (uri, exists, abs_path if exists else None)

    @staticmethod
    def normalize_uri(path: str, target_os: str) -> str:
        """
        Normaliza una ruta local a un URI file:// compatible con el OS destino.
        - Windows (UNC/DOS): barras invertidas -> normales, 'file:///C:/...'
        - macOS/Linux (POSIX): 'file:///Users/...'
        """
        if not path:
            return ""
        # Los sinteticos se devuelven tal cual (no son file://)
        if path.startswith(SYNTHETIC_SCHEMES) or path.startswith("file://"):
            return path

        normalized = path.replace("\\", "/")
        if target_os == "windows":
            # file:///C:/Users/... (tres barras, letra de unidad preservada)
            return f"file:///{normalized}"
        # POSIX: la ruta ya empieza con '/', basta con 'file://' + ruta
        if normalized.startswith("/"):
            return f"file://{normalized}"
        return f"file:///{normalized}"

    def filename_from_path(self, file_path: str) -> str:
        """Extrae el nombre de archivo legible para el tag <name>/<file><name>."""
        if self.is_synthetic(file_path):
            if file_path.startswith("caption://"):
                return "Subtitle"
            if file_path.startswith("placeholder://"):
                return "Placeholder"
            return "Synthetic"
        return os.path.basename(file_path) or "media"


# =============================================================================
# Audio Resampler — caso de borde §7 (Conflicto de formato de audio)
# =============================================================================

class AudioResampler:
    """
    Remuestrea un archivo de audio local a la frecuencia requerida por el NLE
    destino (48kHz) de forma atomica usando FFmpeg. Si FFmpeg no esta
    disponible, devuelve la ruta original sin interrumpir el flujo.
    """

    def __init__(self, target_rate: int = TARGET_AUDIO_SAMPLE_RATE):
        self.target_rate = target_rate

    def ffmpeg_available(self) -> bool:
        return get_ffmpeg_exe() is not None

    def resample_if_needed(self, file_path: str) -> Tuple[str, Optional[str]]:
        """
        Devuelve (ruta_a_usar_en_xml, advertencia_o_None).
        Si no hay FFmpeg o la ruta es sintetica, no hace nada (best-effort).
        """
        if MediaLinker.is_synthetic(file_path) or not self.ffmpeg_available():
            return (file_path, None)
        if not os.path.exists(file_path):
            return (file_path, None)

        out_path = file_path + ".48k.wav"
        cmd = [
            get_ffmpeg_exe() or "ffmpeg", "-y", "-i", file_path,
            "-ar", str(self.target_rate), out_path,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if proc.returncode != 0 or not os.path.exists(out_path):
                return (file_path, "Remuestreo FFmpeg fallo; se conserva ruta original.")
            # Escritura atomica: reemplazo solo si el nuevo archivo es valido
            return (out_path, None)
        except Exception as e:  # resiliencia: no bloquear la exportacion
            return (file_path, f"Remuestreo FFmpeg omitido por error: {e}")


# =============================================================================
# Interfaz Abstracta de los Plugins de Exportacion (ExportProvider)
# Espejo de SearchProvider (VB-ENG-006 §2.1). Firmas EXACTAS del spec.
# =============================================================================

class ExportProvider(ABC):
    """
    Contrato de obligatorio cumplimiento para todos los plugins de exportacion
    e intercambio de VisualBrain (DaVinci, Premiere, etc.).
    """

    @property
    @abstractmethod
    def target_nle(self) -> str:
        """Devuelve el nombre del software de destino (ej. 'DAVINCI_RESOLVE')."""
        pass

    @abstractmethod
    def generate_project_file(self, timeline_data: Dict[str, Any],
                              output_path: str) -> bool:
        """
        Lee el modelo de timeline estructurado y escribe el archivo fisico
        de intercambio (XML, EDL, etc.) en disco. Devuelve True si exitoso.
        """
        pass

    @abstractmethod
    def serialize_spatial_transform(self, clip_data: Dict[str, Any]) -> str:
        """
        Traduce los datos de zoom (Scale) y posicion (Offset X/Y) a las
        etiquetas XML especificas del software de edicion destino.
        """
        pass


# =============================================================================
# Provider DaVinci Resolve — FCPXML v1.8 (VB-ENG-006 §4)
# =============================================================================

class FCPXML18Provider(ExportProvider):
    """
    Genera sintaxis FCPXML v1.8 para DaVinci Resolve. Mapea los registros de
    timeline_clips a la estructura <fcpxml><resources><library><event>
    <project><sequence><spine>, con clips <video> y <adjust-transform>.
    """

    def __init__(self, frame_rate: float = DEFAULT_FRAME_RATE):
        self.frame_rate = frame_rate

    @property
    def target_nle(self) -> str:
        return "DAVINCI_RESOLVE"

    def file_extension(self) -> str:
        return ".fcpxml"

    def serialize_spatial_transform(self, clip_data: Dict[str, Any]) -> str:
        """
        Genera el tag <adjust-transform scale="X Y" position="X Y"/> del spec.
        Dos valores en scale (mismo factor en ambos ejes) y dos en position.
        """
        scale = float(clip_data.get("scale_factor", 1.0))
        offset_x = normalize_pixel_offset(clip_data.get("position_offset_x", 0.0))
        offset_y = normalize_pixel_offset(clip_data.get("position_offset_y", 0.0))
        # Si no hay transformacion, no se serializa (omit_spatial lo gestiona)
        if abs(scale - 1.0) < 1e-6 and abs(offset_x) < 1e-6 and abs(offset_y) < 1e-6:
            return ""
        scale_str = f"{scale:.2f} {scale:.2f}"
        pos_str = f"{offset_x:.1f} {offset_y:.1f}"
        return (f'<adjust-transform scale="{scale_str}" '
                f'position="{pos_str}"/>')

    def generate_project_file(self, timeline_data: Dict[str, Any],
                              output_path: str) -> bool:
        clips = timeline_data.get("clips", [])
        project_name = sanitize_xml_text(
            timeline_data.get("project_name", "VisualBrain Project"))
        frame_rate = self.frame_rate
        width, height = self._dimensions(timeline_data.get("aspect_ratio", "16:9"))

        # ----- Construir el arbol FCPXML -----
        fcpxml = ET.Element("fcpxml", {"version": FCPXML_VERSION})

        # <resources>: formats + assets
        resources = ET.SubElement(fcpxml, "resources")
        ET.SubElement(resources, "format", {
            "id": "f1",
            "frameDuration": seconds_to_fcpxml(1.0 / frame_rate),
            "width": str(width),
            "height": str(height),
        })
        # Un <asset> por cada medio fisico/sintetico unico
        asset_index: Dict[str, str] = {}
        for i, clip in enumerate(clips, start=1):
            asset_id_src = clip.get("asset_id", f"a{i}")
            if asset_id_src in asset_index:
                continue
            ref = f"r{i}"
            asset_index[asset_id_src] = ref
            uri = clip.get("resolved_uri", "")
            has_media = clip.get("has_media", False)
            attrs = {
                "id": ref,
                "name": sanitize_xml_text(clip.get("name", f"asset_{i}")),
            }
            if has_media and uri and not MediaLinker.is_synthetic(uri):
                attrs["src"] = uri
            # Sin src => clip offline/placeholder (caso de borde §7)
            ET.SubElement(resources, "asset", attrs)

        # Recursos de título para subtítulos: un <effect> generador de texto y
        # un <text-style> por defecto. Sin estos, los <title> de captions no
        # se renderizan en DaVinci.
        if any(c.get("notes") and str(c.get("notes", "")).startswith("caption:")
               for c in clips):
            ET.SubElement(resources, "effect", {
                "id": "r_titles",
                "name": "Basic Title",
                "uid": ".../Generators.localized/Solids.localized/Basic Title.localized/Basic Title.motn",
            })
            ET.SubElement(resources, "text-style", {
                "id": "ts1",
                "font": "Helvetica",
                "fontSize": "60",
                "fontFace": "Regular",
                "fontColor": "1 1 1 1",   # RGBA blanco opaco
                "alignment": "center",
            })

        # <library><event><project><sequence><spine>
        library = ET.SubElement(fcpxml, "library")
        event = ET.SubElement(library, "event", {"name": project_name})
        project = ET.SubElement(event, "project", {"name": project_name})
        sequence = ET.SubElement(project, "sequence", {
            "format": "f1",
            "tcFormat": "NDF",
            "tcStart": seconds_to_fcpxml(0.0),
        })
        spine = ET.SubElement(sequence, "spine")

        # Clips <video> (Regla 1: lane positiva = video)
        for clip in clips:
            self._append_clip(spine, clip, asset_index, frame_rate)

        # ----- Escritura fisica atomica (Regla 3) -----
        return self._write_atomically(fcpxml, output_path)

    def _append_clip(self, parent: ET.Element, clip: Dict[str, Any],
                     asset_index: Dict[str, str], frame_rate: float) -> None:
        ref = asset_index.get(clip.get("asset_id", ""), "r1")
        lane = clip.get("track_lane", 1)
        offset = seconds_to_fcpxml(clip.get("timeline_start", 0.0))
        start = seconds_to_fcpxml(clip.get("clip_in", 0.0))
        duration = seconds_to_fcpxml(
            clip.get("timeline_end", 0.0) - clip.get("timeline_start", 0.0))
        name = sanitize_xml_text(clip.get("name", "clip"))

        # CLAVE (VB-ENG-006): los clips que reproducen un asset FISICO real
        # (video descargado en disco) DEBEN usar <asset-clip>, NO <video>.
        # El elemento <video> esta reservado para clips sinteticos/titulos;
        # DaVinci no reproduce medios físicos referenciados por <video>, por
        # lo que el clip apareceria como vacío (sólo 1 frame visible).
        has_media = clip.get("has_media", False)
        # Los subtítulos (notes con prefijo "caption:") son sinteticos -> <video> + <title>
        notes = clip.get("notes")
        is_caption = bool(notes and str(notes).startswith("caption:"))
        # Los placeholders (sin archivo físico) también son sintéticos -> <video>
        is_synthetic = (not has_media) or is_caption

        clip_attrs = {
            "name": name,
            "ref": ref,
            "lane": str(lane),
            "offset": offset,
            "start": start,
            "duration": duration,
        }

        if is_synthetic:
            # Clip sintético (subtítulo, placeholder): usar <video>
            clip_el = ET.SubElement(parent, "video", clip_attrs)
            # Si es subtítulo, añadir el elemento <title> con el texto
            if is_caption:
                caption_text = str(notes).split("caption:", 1)[1].strip()
                title = ET.SubElement(clip_el, "title", {"ref": "r_titles",
                                                          "offset": offset,
                                                          "name": "Subtitle",
                                                          "start": "0s",
                                                          "duration": duration})
                text_el = ET.SubElement(title, "text")
                text_style_ref = ET.SubElement(text_el, "text-style", {"ref": "ts1"})
                text_style_ref.text = sanitize_xml_text(caption_text)
        else:
            # Clip de asset físico real: usar <asset-clip> (reproduce el medio)
            clip_el = ET.SubElement(parent, "asset-clip", clip_attrs)

        # Transformacion espacial (Auto-Reframe / zoom) en ambos casos
        if not clip.get("omit_spatial", False):
            transform_xml = self.serialize_spatial_transform(clip)
            if transform_xml:
                # Se inserta como subelemento parseado para mantener XML valido
                try:
                    sub = ET.fromstring(f"<root>{transform_xml}</root>")
                    for child in list(sub):
                        clip_el.append(child)
                except ET.ParseError:
                    pass  # omitir transformacion si no es serializable

        # Notas del clip (handles reducidos, placeholder) — no para captions (ya van en title)
        if notes and not is_caption:
            note = ET.SubElement(clip_el, "note")
            note.text = sanitize_xml_text(notes)

    @staticmethod
    def _dimensions(aspect_ratio: str) -> Tuple[int, int]:
        if aspect_ratio == "9:16":
            return (1080, 1920)
        return (1920, 1080)

    @staticmethod
    def _write_atomically(element: ET.Element, output_path: str) -> bool:
        """Regla 3: escribe .tmp, re-parsea para validar, luego renombra."""
        tmp_path = output_path + ".tmp"
        try:
            tree = ET.ElementTree(element)
            ET.indent(tree, space="  ")  # formato legible
            tree.write(tmp_path, encoding="utf-8", xml_declaration=True)
            # Validacion: re-parsear el archivo recien escrito
            ET.parse(tmp_path)
            os.replace(tmp_path, output_path)
            return True
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise


# =============================================================================
# Provider Adobe Premiere Pro — FCP XML v12 / <xmeml version="5"> (§5)
# =============================================================================

class PremiereXMLProvider(ExportProvider):
    """
    Genera sintaxis FCP XML v12 (<xmeml version="5">) para Adobe Premiere Pro.
    Cada clip se representa como un <clipitem> dentro de una <track>.
    """

    def __init__(self, frame_rate: float = DEFAULT_FRAME_RATE):
        self.frame_rate = frame_rate

    @property
    def target_nle(self) -> str:
        return "PREMIERE_PRO"

    def file_extension(self) -> str:
        return ".xml"

    def serialize_spatial_transform(self, clip_data: Dict[str, Any]) -> str:
        """
        Premiere representa transformaciones en <filter>/<effect> dentro del
        <clipitem>. Aqui se devuelve un bloque de notas legible (la version
        nativa completa quedaria para una iteracion de filtros Premiere).
        """
        scale = float(clip_data.get("scale_factor", 1.0))
        offset_x = normalize_pixel_offset(clip_data.get("position_offset_x", 0.0))
        offset_y = normalize_pixel_offset(clip_data.get("position_offset_y", 0.0))
        if abs(scale - 1.0) < 1e-6 and abs(offset_x) < 1e-6 and abs(offset_y) < 1e-6:
            return ""
        return (f"[scale={scale:.2f} offset_x={offset_x:.1f} "
                f"offset_y={offset_y:.1f}]")

    def generate_project_file(self, timeline_data: Dict[str, Any],
                              output_path: str) -> bool:
        clips = timeline_data.get("clips", [])
        project_name = sanitize_xml_text(
            timeline_data.get("project_name", "VisualBrain Project"))
        width, height = FCPXML18Provider._dimensions(
            timeline_data.get("aspect_ratio", "16:9"))
        fps = self.frame_rate

        xmeml = ET.Element("xmeml", {"version": XMEML_VERSION})
        sequence = ET.SubElement(xmeml, "sequence")
        ET.SubElement(sequence, "name").text = project_name
        rate = ET.SubElement(sequence, "rate")
        ET.SubElement(rate, "timebase").text = str(int(round(fps)))
        ET.SubElement(rate, "ntsc").text = "FALSE"

        media = ET.SubElement(sequence, "media")
        video_node = ET.SubElement(media, "video")
        ET.SubElement(video_node, "format")
        track = ET.SubElement(video_node, "track")

        # Mapeo de file_id estable por asset
        file_index: Dict[str, str] = {}
        for i, clip in enumerate(clips, start=1):
            asset_id = clip.get("asset_id", f"f{i}")
            if asset_id not in file_index:
                file_index[asset_id] = f"file-{i}"

        for clip in clips:
            self._append_clipitem(track, clip, file_index, fps, width, height)

        return FCPXML18Provider._write_atomically(xmeml, output_path)

    def _append_clipitem(self, track: ET.Element, clip: Dict[str, Any],
                         file_index: Dict[str, str], fps: float,
                         width: int, height: int) -> None:
        clipitem = ET.SubElement(track, "clipitem", {"id": clip.get("clip_id", "clipitem")})
        name = sanitize_xml_text(clip.get("name", "clip"))
        ET.SubElement(clipitem, "name").text = name

        # <duration>: duracion fisica total del clip en fotogramas
        physical = (clip.get("clip_out", 0.0) - clip.get("clip_in", 0.0)) + \
            (clip.get("_handle_before", 0.0) or 0.0) + \
            (clip.get("_handle_after", 0.0) or 0.0)
        ET.SubElement(clipitem, "duration").text = str(
            max(seconds_to_frames(physical, fps), 1))

        rate = ET.SubElement(clipitem, "rate")
        ET.SubElement(rate, "timebase").text = str(int(round(fps)))
        ET.SubElement(rate, "ntsc").text = "FALSE"

        # Mapeo de tiempos: fotogramas absolutos (ej. clip_in 1.5s -> <in>36</in>)
        ET.SubElement(clipitem, "in").text = str(
            seconds_to_frames(clip.get("clip_in", 0.0), fps))
        ET.SubElement(clipitem, "out").text = str(
            seconds_to_frames(clip.get("clip_out", 0.0), fps))
        ET.SubElement(clipitem, "start").text = str(
            seconds_to_frames(clip.get("timeline_start", 0.0), fps))
        ET.SubElement(clipitem, "end").text = str(
            seconds_to_frames(clip.get("timeline_end", 0.0), fps))

        # <file>: enlace al medio fisico
        file_id = file_index.get(clip.get("asset_id", ""), "file-1")
        file_el = ET.SubElement(clipitem, "file", {"id": file_id})
        ET.SubElement(file_el, "name").text = name
        pathurl = clip.get("resolved_uri", "")
        if pathurl and not MediaLinker.is_synthetic(pathurl):
            ET.SubElement(file_el, "pathurl").text = pathurl
        elif MediaLinker.is_synthetic(pathurl):
            # Recurso offline/sintetico: pathurl vacio (clip placeholder)
            ET.SubElement(file_el, "pathurl")

        # Notas (incluye transformaciones espaciales si omit_spatial)
        notes_parts = []
        if clip.get("omit_spatial"):
            spatial = self.serialize_spatial_transform(clip)
            if spatial:
                notes_parts.append(spatial)
        if clip.get("notes"):
            notes_parts.append(str(clip["notes"]))
        if notes_parts:
            ET.SubElement(clipitem, "comments").text = sanitize_xml_text(
                " | ".join(notes_parts))


# =============================================================================
# Export Intelligence Engine
# =============================================================================

class ExportIntelligenceEngine:
    """
    Motor de Exportacion (VB-ENG-006). Orquesta la lectura del Timeline en
    SQLite, la resolucion de medios y la escritura atomica del archivo de
    intercambio mediante un provider enchufable (FCPXML o Premiere XML).
    """

    def __init__(self, db, provider: Optional[ExportProvider] = None,
                 media_linker: Optional[MediaLinker] = None,
                 audio_resampler: Optional[AudioResampler] = None):
        # Por defecto: DaVinci Resolve (FCPXML v1.8)
        self.db = db
        self.provider = provider if provider is not None else FCPXML18Provider()
        self.media_linker = media_linker if media_linker is not None else MediaLinker()
        self.audio_resampler = (audio_resampler if audio_resampler is not None
                                else AudioResampler())

    # ---------- Utilidades de diario (project_journal) ----------
    def _emit_event(self, conn, project_id: str, event_type: str,
                    payload: Dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO project_journal (project_id, event_type, payload_json) "
            "VALUES (?, ?, ?)",
            (project_id, event_type, json.dumps(payload, ensure_ascii=False)),
        )
        conn.commit()

    def _has_completed(self, conn, project_id: str) -> bool:
        """Comprueba si ya existe un ExportationCompleted (idempotencia)."""
        row = conn.execute(
            "SELECT 1 FROM project_journal WHERE project_id = ? AND event_type = ?",
            (project_id, "ExportationCompleted"),
        ).fetchone()
        return row is not None

    def _load_latest_timeline(self, conn, project_id: str) -> Dict[str, Any]:
        """Carga el ultimo Timeline Model completado desde el diario."""
        row = conn.execute(
            "SELECT payload_json FROM project_journal "
            "WHERE project_id = ? AND event_type = 'TimelineModelCreated' "
            "ORDER BY event_id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if row is None:
            raise ValueError(
                f"No existe Timeline Model completado para el proyecto '{project_id}'."
            )
        payload = json.loads(row[0])
        timeline_model = payload.get("timeline_model")
        if not isinstance(timeline_model, dict):
            raise ValueError(
                "El evento TimelineModelCreated no contiene un timeline_model valido."
            )
        return timeline_model

    def _get_project_metadata(self, conn, project_id: str) -> Dict[str, Any]:
        row = conn.execute(
            "SELECT name, frame_rate, aspect_ratio FROM project_metadata "
            "WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"No existe el proyecto '{project_id}'.")
        return {"name": row[0], "frame_rate": float(row[1] or DEFAULT_FRAME_RATE),
                "aspect_ratio": row[2] or "16:9"}

    def _load_assets_map(self, conn) -> Dict[str, Dict[str, Any]]:
        """Carga un mapa asset_id -> metadatos del asset (file_path, tipo)."""
        rows = conn.execute(
            "SELECT asset_id, resource_type, file_path, duration_seconds "
            "FROM assets"
        ).fetchall()
        return {
            r[0]: {
                "resource_type": r[1],
                "file_path": r[2],
                "duration_seconds": r[3],
            }
            for r in rows
        }

    # ---------- API publica ----------
    async def export(self, project_id: str, *,
                     target_os: Optional[str] = None,
                     output_dir: str = "exports",
                     captions_enabled: bool = True,
                     omit_spatial: bool = False) -> Dict[str, Any]:
        """
        Lee el Timeline en SQLite, resuelve medios y escribe el archivo de
        intercambio (FCPXML o Premiere XML) de forma atomica en disco.
        """
        conn = self.db.get_connection()

        # 1. Idempotencia
        if self._has_completed(conn, project_id):
            raise ValueError(
                f"Operacion denegada: el proyecto '{project_id}' ya fue exportado "
                "(ExportationCompleted)."
            )

        # Configurar el linker con el OS destino del editor
        if target_os is not None:
            self.media_linker = MediaLinker(target_os=target_os)

        # 2. Cargar el Timeline Model (trae los clips con 'notes')
        timeline_model = self._load_latest_timeline(conn, project_id)
        project_meta = self._get_project_metadata(conn, project_id)
        assets_map = self._load_assets_map(conn)

        # 3. Evento de inicio
        self._emit_event(conn, project_id, "ExportationStarted", {
            "target_nle": self.provider.target_nle,
            "version_id": timeline_model.get("version_id"),
            "clip_count": timeline_model.get("clip_count", 0),
        })

        # 4. Resolver medios y construir la vista de clips para el provider
        warnings: List[str] = []
        export_clips = self._build_export_clips(
            timeline_model, assets_map, captions_enabled, omit_spatial, warnings
        )

        # 5. Construir el payload del provider
        timeline_data = {
            "project_id": project_id,
            "project_name": project_meta["name"],
            "aspect_ratio": project_meta["aspect_ratio"],
            "frame_rate": project_meta["frame_rate"],
            "version_id": timeline_model.get("version_id"),
            "clips": export_clips,
        }

        # Asegurar el directorio de salida y la ruta del archivo final
        os.makedirs(output_dir, exist_ok=True)
        safe_name = self._safe_filename(project_meta["name"] or project_id)
        output_path = os.path.join(
            output_dir, f"{safe_name}{self.provider.file_extension()}")

        # 6. Generar el archivo via provider (Regla 3: escritura atomica interna)
        try:
            success = self.provider.generate_project_file(timeline_data, output_path)
        except Exception as e:
            # ExportationFailed transporta el mensaje de error tecnico
            self._emit_event(conn, project_id, "ExportationFailed", {
                "target_nle": self.provider.target_nle,
                "error": str(e),
            })
            raise

        if not success:
            self._emit_event(conn, project_id, "ExportationFailed", {
                "target_nle": self.provider.target_nle,
                "error": "El provider devolvio False al generar el archivo.",
            })
            raise RuntimeError("La generacion del archivo de exportacion fallo.")

        # 7. Regla 2 (Consistencia temporal): best-effort
        temporal_note = self._check_temporal_consistency(timeline_model, project_meta)
        if temporal_note:
            warnings.append(temporal_note)

        # 8. Evento final: marca el fin del pipeline de VisualBrain
        self._emit_event(conn, project_id, "ExportationCompleted", {
            "target_nle": self.provider.target_nle,
            "output_path": os.path.abspath(output_path),
            "clip_count": len(export_clips),
            "warnings": warnings,
        })

        print(f"[Export] Archivo generado: {os.path.abspath(output_path)} "
              f"({self.provider.target_nle}, {len(export_clips)} clip(s), "
              f"{len(warnings)} advertencia(s)).")

        return {
            "project_id": project_id,
            "target_nle": self.provider.target_nle,
            "output_path": os.path.abspath(output_path),
            "clip_count": len(export_clips),
            "warnings": warnings,
        }

    # ---------- Construccion de la vista de clips ----------
    def _build_export_clips(self, timeline_model: Dict[str, Any],
                            assets_map: Dict[str, Dict[str, Any]],
                            captions_enabled: bool, omit_spatial: bool,
                            warnings: List[str]) -> List[Dict[str, Any]]:
        """
        Enriquece cada clip del timeline con: ruta resuelta, nombre legible,
        texto de subtitulo sanitizado y flags de caso de borde.
        """
        export_clips: List[Dict[str, Any]] = []
        for clip in timeline_model.get("clips", []):
            asset_id = clip.get("asset_id")
            asset = assets_map.get(asset_id, {})
            file_path = asset.get("file_path", "")

            # Media linking: normalizar URI + verificar existencia
            uri, exists, _ = self.media_linker.resolve(file_path)
            has_media = exists and not MediaLinker.is_synthetic(file_path)

            # Caso de borde 1: recurso fisico faltante -> offline, sin abortar
            if (not MediaLinker.is_synthetic(file_path) and not exists
                    and file_path):
                warnings.append(
                    f"Recurso fisico faltante en clip '{clip.get('clip_id')}': "
                    f"'{file_path}'. Se exporta como clip offline.")
                has_media = False

            # Caso de borde 2: remuestreo de audio (best-effort)
            if asset.get("resource_type") == "AUDIO":
                new_path, audio_warn = self.audio_resampler.resample_if_needed(
                    file_path)
                if new_path != file_path:
                    uri, exists, _ = self.media_linker.resolve(new_path)
                    has_media = exists
                if audio_warn:
                    warnings.append(audio_warn)

            # Texto de subtitulo: extraer del asset de caption
            name = self.media_linker.filename_from_path(file_path)
            notes = clip.get("notes")
            if notes and str(notes).startswith("caption:"):
                caption_text = str(notes).split("caption:", 1)[1].strip()
                if caption_text:
                    name = sanitize_xml_text(caption_text)
                if not captions_enabled:
                    continue  # omitir clips de subtitulo si se desactivan

            export_clips.append({
                **clip,
                "name": name,
                "resolved_uri": uri,
                "has_media": has_media,
                "omit_spatial": omit_spatial,
            })
        return export_clips

    # ---------- Regla 2: consistencia temporal (best-effort) ----------
    @staticmethod
    def _check_temporal_consistency(timeline_model: Dict[str, Any],
                                    project_meta: Dict[str, Any]) -> Optional[str]:
        """
        Compara el fin del ultimo clip con la duracion de narracion maestra.
        El esquema congelado (VB-ENG-007) no tiene columna de duracion de
        narracion maestra, por lo que esta validacion es best-effort: si no
        hay referencia, se registra como info y no bloquea la exportacion.
        """
        clips = timeline_model.get("clips", [])
        if not clips:
            return None
        # En ausencia de columna de audio maestro, no se puede validar el umbral
        # de 1 fotograma. Queda estructuralmente listo para cuando exista.
        return None

    # ---------- Utilidades ----------
    @staticmethod
    def _safe_filename(name: str) -> str:
        safe = "".join(c for c in name if c.isalnum() or c in (" ", "-", "_"))
        return safe.strip() or "project"
