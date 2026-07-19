import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

"""
DOCUMENTO DE INGENIERIA: VB-ENG-005
Timeline Intelligence Engine (Motor de Linea de Tiempo)

Traduce la intencion narrativa y los recursos fisicos descargados en una
secuencia ordenada de instrucciones de montaje (clips no destructivos).
No renderiza ni exporta: su limite de responsabilidad concluye al escribir
y congelar una nueva version de la linea de tiempo en SQLite
(project_versions + timeline_clips).
"""


# =============================================================================
# Jerarquia de pistas (Track Lanes) — convencion DaVinci/FCP
# (video positivo, audio negativo). VB-ENG-005 §3.
# =============================================================================

LANE_VIDEO_BROLL = 1      # Video Track 1: B-Roll principal (videos y fotos)
LANE_VIDEO_TITLES = 2     # Video Track 2: Subtitulos / titulos dinamicos
LANE_AUDIO_VOICEOVER = -1  # Audio Track 1: Narracion de Voz en Off master
LANE_AUDIO_MUSIC = -2      # Audio Track 2: Musica de fondo y ambientes
LANE_AUDIO_SFX = -3        # Audio Track 3: Foley y efectos de sonido puntuales

# Constantes del spec (VB-ENG-005 §2, §4, §5)
SCALE_VERTICAL = 1.778     # Factor de escala 16:9 -> 9:16 (177.8%)
MAX_CAPTION_WORDS = 3      # Micro-segmento de subtitulo: maximo 3 palabras
MAX_CAPTION_SECONDS = 1.5  # Micro-segmento de subtitulo: maximo 1.5 segundos
CAPTION_GAP_MS = 0.001     # 1 ms de tolerancia anti-colision entre subtitulos


# =============================================================================
# Algoritmo de Corte No Destructivo (Handle Math) — VB-ENG-005 §2
# =============================================================================

@dataclass
class HandleMath:
    """
    Resultado del calculo de los puntos de entrada/salida no destructivos.

    Tfile = Trequired + handle_before + handle_after
    clip_in  = handle_before              (oculta el margen izquierdo)
    clip_out = handle_before + Trequired  (oculta el margen derecho)
    timeline_start = start_seconds_scene
    timeline_end   = start_seconds_scene + Trequired

    El archivo fisico inicia exactamente en el limite del margen izquierdo,
    manteniendo ocultos los handles pero accesibles en el editor (ADR-002).
    """
    Tfile: float
    Trequired: float
    clip_in: float
    clip_out: float
    timeline_start: float
    timeline_end: float
    reduced: bool = False   # True si los handles fueron reducidos (caso de borde)


def compute_handle_math(start_seconds_scene: float,
                        t_required: float,
                        handle_before: float,
                        handle_after: float,
                        asset_duration: Optional[float] = None) -> HandleMath:
    """
    Calcula los metadatos de corte no destructivo (VB-ENG-005 §2.2).

    Si asset_duration es conocido y resulta menor que el tiempo objetivo
    (Trequired + handle_before), se aplica el caso de borde §7: se reduce
    clip_in a 0.0 y se ajusta la duracion nominal al material disponible.
    """
    t_file = t_required + handle_before + handle_after
    clip_in = handle_before
    clip_out = handle_before + t_required
    used_duration = t_required
    reduced = False

    # Caso de borde: archivo mas corto que Trequired + handle_before izquierdo
    if asset_duration is not None and asset_duration < (t_required + handle_before):
        clip_in = 0.0
        # Duracion nominal disponible dentro del archivo (preservando handle_after
        # si queda material, pero sin negativos)
        clip_out = max(asset_duration, 0.0)
        used_duration = clip_out
        reduced = True

    return HandleMath(
        Tfile=t_file,
        Trequired=used_duration,
        clip_in=clip_in,
        clip_out=clip_out,
        timeline_start=start_seconds_scene,
        timeline_end=start_seconds_scene + used_duration,
        reduced=reduced,
    )


# =============================================================================
# Auto-Reframe Domain Service — VB-ENG-005 §4
# =============================================================================

@dataclass
class SpatialTransform:
    """Transformacion espacial nativa para un clip (escala y posicion)."""
    scale_factor: float = 1.0
    position_offset_x: float = 0.0
    position_offset_y: float = 0.0
    reframe_applied: bool = False


class AutoReframeService:
    """
    Servicio de dominio Auto-Reframe (VB-ENG-005 §4.1).

    Calcula los parametros de transformacion espacial nativos cuando un clip
    horizontal (16:9) debe rellenar una pantalla vertical (9:16). Por defecto
    asume la region de interes centrada (Xinterest = 0.5). En el futuro un
    detector de region de interes podra sobrescribir este valor sin tocar el
    resto del motor (Principio de Sustitucion).
    """

    def __init__(self, vertical_scale: float = SCALE_VERTICAL):
        self.vertical_scale = vertical_scale

    def compute(self, *, aspect_ratio: str, resource_is_horizontal: bool,
                x_interest: float = 0.5) -> SpatialTransform:
        if aspect_ratio == "9:16" and resource_is_horizontal:
            # 1. Escala estandarizada para rellenar la altura vertical de 1920px
            scale = self.vertical_scale
            # 2. Desplazamiento horizontal para centrar la accion.
            #    Xinterest en [0.0, 1.0]; 0.5 => centrado => offset 0.0
            position_offset_x = self._offset_from_interest(x_interest)
            return SpatialTransform(
                scale_factor=scale,
                position_offset_x=position_offset_x,
                reframe_applied=True,
            )
        return SpatialTransform()

    @staticmethod
    def _offset_from_interest(x_interest: float) -> float:
        """
        Traduce un Xinterest normalizado [0..1] a desplazamiento de posicion.
        Centrado (0.5) => 0.0. El signo y magnitud exactos dependen del NLE
        de destino; aqui se conserva el valor normalizado desplazado para que
        el Export Engine lo serialice al formato concreto (FCPXML/Premiere).
        """
        x = max(0.0, min(x_interest, 1.0))
        return round(-(x - 0.5), 3)


# =============================================================================
# Captioning Agent — VB-ENG-005 §5
# =============================================================================

@dataclass
class CaptionSegment:
    """Un micro-segmento de texto para la pista de subtitulos."""
    text: str
    word_count: int
    timeline_start: float
    timeline_end: float


class CaptioningAgent:
    """
    Agente de subtitulos (VB-ENG-005 §5).

    Toma el texto de un bloque narrativo y lo agrupa en micro-segmentos de
    maximo 3 palabras o 1.5 segundos, distribuyendo el tiempo proporcionalmente
    al numero de palabras. Garantiza que cada segmento termine al menos 1 ms
    antes del siguiente (politica estricta de no superposicion).
    """

    def segment(self, text: str, block_start: float, block_end: float
                ) -> List[CaptionSegment]:
        words = text.split()
        block_duration = max(block_end - block_start, 0.0)
        if not words or block_duration <= 0.0:
            return []

        # Agrupar en chunks de MAX_CAPTION_WORDS
        chunks: List[List[str]] = [
            words[i:i + MAX_CAPTION_WORDS]
            for i in range(0, len(words), MAX_CAPTION_WORDS)
        ]

        # Tiempo proporcional por palabra (denominador > 0 garantizado)
        total_words = len(words)
        seconds_per_word = block_duration / total_words

        segments: List[CaptionSegment] = []
        cursor = block_start
        for chunk in chunks:
            seg_duration = len(chunk) * seconds_per_word
            seg_start = cursor
            # Dejar CAPTION_GAP_MS de tolerancia antes del siguiente segmento
            seg_end = seg_start + seg_duration
            # Limitar duracion a MAX_CAPTION_SECONDS por micro-segmento
            if seg_duration > MAX_CAPTION_SECONDS:
                seg_end = seg_start + MAX_CAPTION_SECONDS
            cursor = seg_end + CAPTION_GAP_MS  # avance con anti-colision
            segments.append(CaptionSegment(
                text=" ".join(chunk),
                word_count=len(chunk),
                timeline_start=round(seg_start, 3),
                timeline_end=round(min(seg_end, block_end), 3),
            ))
        return segments


# =============================================================================
# Timeline Intelligence Engine
# =============================================================================

class TimelineIntelligenceEngine:
    """
    Motor de Linea de Tiempo (VB-ENG-005).

    Orquesta la compilacion del Storyboard Model + recursos fisicos
    descargados en una linea de tiempo estructurada (clips no destructivos),
    la persiste en SQLite como una nueva version y publica eventos de dominio.
    """

    def __init__(self, db, auto_reframe: Optional[AutoReframeService] = None,
                 captioning: Optional[CaptioningAgent] = None):
        # Patron constructor espejo de los demas motores
        self.db = db
        self.auto_reframe = auto_reframe if auto_reframe is not None else AutoReframeService()
        self.captioning = captioning if captioning is not None else CaptioningAgent()

    # ---------- Utilidades de diario (project_journal) ----------
    # Mismo patron SQL que visual_engine.py / narrative_engine.py
    def _emit_event(self, conn, project_id: str, event_type: str,
                    payload: Dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO project_journal (project_id, event_type, payload_json) "
            "VALUES (?, ?, ?)",
            (project_id, event_type, json.dumps(payload, ensure_ascii=False)),
        )
        conn.commit()

    def _has_completed(self, conn, project_id: str) -> bool:
        """Comprueba si ya existe un TimelineModelCreated (idempotencia)."""
        row = conn.execute(
            "SELECT 1 FROM project_journal WHERE project_id = ? AND event_type = ?",
            (project_id, "TimelineModelCreated"),
        ).fetchone()
        return row is not None

    def _load_latest_storyboard(self, conn, project_id: str) -> Dict[str, Any]:
        """Carga el ultimo Storyboard Model completado desde el diario."""
        row = conn.execute(
            "SELECT payload_json FROM project_journal "
            "WHERE project_id = ? AND event_type = 'StoryboardGenerationCompleted' "
            "ORDER BY event_id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if row is None:
            raise ValueError(
                f"No existe Storyboard Model completado para el proyecto '{project_id}'."
            )
        payload = json.loads(row[0])
        storyboard = payload.get("storyboard_model")
        if not isinstance(storyboard, dict):
            raise ValueError(
                "El evento StoryboardGenerationCompleted no contiene un storyboard valido."
            )
        return storyboard

    def _load_latest_narrative(self, conn, project_id: str) -> Dict[str, Any]:
        """Carga el ultimo Narrative Model completado desde el diario."""
        row = conn.execute(
            "SELECT payload_json FROM project_journal "
            "WHERE project_id = ? AND event_type = 'NarrativeProcessingCompleted' "
            "ORDER BY event_id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if row is None:
            raise ValueError(
                f"No existe Narrative Model completado para el proyecto '{project_id}'."
            )
        payload = json.loads(row[0])
        narrative_model = payload.get("narrative_model")
        if not isinstance(narrative_model, dict):
            raise ValueError(
                "El evento NarrativeProcessingCompleted no contiene un modelo valido."
            )
        return narrative_model

    # ---------- Resolucion de recursos y metadatos ----------
    def _get_project_aspect_ratio(self, conn, project_id: str) -> str:
        row = conn.execute(
            "SELECT aspect_ratio FROM project_metadata WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"No existe el proyecto '{project_id}' en project_metadata.")
        return row[0] or "16:9"

    def _get_block_row(self, conn, block_id: str) -> Tuple[float, float, float]:
        """Devuelve (duration_seconds, handle_before, handle_after) del bloque."""
        row = conn.execute(
            "SELECT duration_seconds, handle_before, handle_after "
            "FROM narrative_blocks WHERE block_id = ?",
            (block_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"El bloque '{block_id}' no existe en narrative_blocks.")
        return float(row[0]), float(row[1]), float(row[2])

    def _resolve_completed_asset(self, conn, block_id: str) -> Optional[Dict[str, Any]]:
        """
        Resuelve el asset COMPLETED asociado a un bloque, leyendo el evento
        ResourceSelected del diario (mismo patron que AssetManager) y
        verificando su estado en la tabla assets.
        """
        # Buscar el ResourceSelected mas reciente para este block_id
        rows = conn.execute(
            "SELECT payload_json FROM project_journal "
            "WHERE event_type = 'ResourceSelected' "
            "ORDER BY event_id DESC",
        ).fetchall()
        target_asset_id = None
        for (payload_str,) in rows:
            try:
                payload = json.loads(payload_str)
            except (ValueError, TypeError):
                continue
            if payload.get("block_id") == block_id:
                target_asset_id = payload.get("asset_id")
                if target_asset_id:
                    break

        if target_asset_id is None:
            return None

        asset_row = conn.execute(
            "SELECT asset_id, provider_id, resource_type, file_path, "
            "duration_seconds, resolution_width, resolution_height, "
            "license_type, download_status "
            "FROM assets WHERE asset_id = ?",
            (target_asset_id,),
        ).fetchone()
        if asset_row is None:
            return None

        (asset_id, provider_id, resource_type, file_path, duration_seconds,
         resolution_width, resolution_height, license_type,
         download_status) = asset_row
        if download_status != "COMPLETED":
            return None

        return {
            "asset_id": asset_id,
            "provider_id": provider_id,
            "resource_type": resource_type,
            "file_path": file_path,
            "duration_seconds": float(duration_seconds) if duration_seconds is not None else None,
            "resolution_width": resolution_width,
            "resolution_height": resolution_height,
            "license_type": license_type,
        }

    @staticmethod
    def _resource_is_horizontal(asset: Optional[Dict[str, Any]]) -> bool:
        """Un recurso es horizontal si su ancho es mayor que su alto."""
        if not asset:
            return False
        w = asset.get("resolution_width") or 0
        h = asset.get("resolution_height") or 0
        return w > 0 and h > 0 and w > h

    # ---------- Creacion de assets sinteticos ----------
    def _ensure_placeholder_asset(self, conn, project_id: str,
                                  clip_id: str) -> str:
        """
        Crea (si no existe) un asset placeholder para rellenar un gap en
        Video Track 1 (Regla 1: continuidad). Es una imagen estatica con
        efecto Ken Burns / color de seguridad, sin archivo fisico real.
        """
        asset_id = f"PLACEHOLDER:{clip_id}"
        conn.execute(
            "INSERT OR IGNORE INTO assets "
            "(asset_id, resource_type, provider_id, file_path, file_size_mb, "
            " duration_seconds, resolution_width, resolution_height, "
            " license_type, download_status) "
            "VALUES (?, 'IMAGE', 'PLACEHOLDER', ?, 0.0, NULL, 1920, 1080, "
            " 'PUBLIC_DOMAIN', 'COMPLETED')",
            (asset_id, f"placeholder://{clip_id}"),
        )
        return asset_id

    def _ensure_caption_asset(self, conn, clip_id: str, caption_text: str) -> str:
        """
        Crea (si no existe) un asset sintetico de texto para un micro-segmento
        de subtitulo. El file_path transporta el texto sanitizado para que el
        Export Engine pueda serializarlo despues.
        """
        asset_id = f"CAP:{clip_id}"
        safe_text = caption_text.replace('"', "'")
        conn.execute(
            "INSERT OR IGNORE INTO assets "
            "(asset_id, resource_type, provider_id, file_path, file_size_mb, "
            " duration_seconds, resolution_width, resolution_height, "
            " license_type, download_status) "
            "VALUES (?, 'TEXT', 'CAPTION_AGENT', ?, 0.0, NULL, 1920, 1080, "
            " 'PUBLIC_DOMAIN', 'COMPLETED')",
            (asset_id, f"caption://{clip_id}?text={safe_text}"),
        )
        return asset_id

    # ---------- API publica ----------
    async def assemble(self, project_id: str, *,
                       captions_enabled: bool = True) -> Dict[str, Any]:
        """
        Ejecuta el ensamblado completo de la linea de tiempo y devuelve el
        Timeline Model (resumen). Persiste una nueva version en SQLite.
        """
        conn = self.db.get_connection()

        # 1. Idempotencia: no reensamblar un proyecto ya completado
        if self._has_completed(conn, project_id):
            raise ValueError(
                f"Operacion denegada: el proyecto '{project_id}' ya tiene una "
                "linea de tiempo completada (TimelineModelCreated)."
            )

        # 2. Cargar modelos de entrada desde el diario
        storyboard = self._load_latest_storyboard(conn, project_id)
        narrative_model = self._load_latest_narrative(conn, project_id)
        aspect_ratio = self._get_project_aspect_ratio(conn, project_id)

        scenes = storyboard.get("scenes", [])
        if not scenes:
            raise ValueError("El Storyboard Model no contiene escenas.")

        # Mapa block_id -> texto original (para subtitulos)
        block_text_map = {
            b["block_id"]: b.get("text_original", "")
            for b in narrative_model.get("narrative_blocks", [])
        }

        # 3. Evento de inicio
        self._emit_event(conn, project_id, "TimelineAssemblyStarted", {
            "scene_count": len(scenes),
            "aspect_ratio": aspect_ratio,
            "captions_enabled": captions_enabled,
        })

        # 4. Crear nueva version del proyecto
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO project_versions (project_id, author, commit_message) "
            "VALUES (?, ?, ?)",
            (project_id, "TimelineIntelligenceEngine", "Timeline assembly"),
        )
        version_id = cursor.lastrowid
        conn.commit()

        clips: List[Dict[str, Any]] = []
        warnings: List[str] = []

        # 5. Procesar cada escena (1:1 con bloque narrativo)
        for scene in scenes:
            block_id = scene["associated_block_id"]
            scene_timing = scene["timing"]
            start_scene = float(scene_timing["start_seconds"])
            end_scene = float(scene_timing["end_seconds"])
            nominal_duration = max(end_scene - start_scene, 0.0)

            # Metadatos del bloque (Trequired y handles)
            duration_db, handle_before, handle_after = self._get_block_row(conn, block_id)
            t_required = duration_db if duration_db > 0 else nominal_duration

            # Resolver asset COMPLETED asociado al bloque
            asset = self._resolve_completed_asset(conn, block_id)

            # --- Handle math (corte no destructivo) ---
            handle_math = compute_handle_math(
                start_seconds_scene=start_scene,
                t_required=t_required,
                handle_before=handle_before,
                handle_after=handle_after,
                asset_duration=(asset["duration_seconds"] if asset else None),
            )

            if handle_math.reduced:
                msg = (f"Handles reducidos en bloque '{block_id}': "
                       f"asset de {asset['duration_seconds']}s < "
                       f"Trequired+handle_before={t_required + handle_before}s.")
                warnings.append(msg)
                self._emit_event(conn, project_id, "HandlesReducedWarning", {
                    "block_id": block_id,
                    "asset_id": asset["asset_id"],
                    "asset_duration": asset["duration_seconds"],
                    "clip_in": handle_math.clip_in,
                    "clip_out": handle_math.clip_out,
                })

            # --- Auto-reframe (9:16) ---
            resource_is_horizontal = self._resource_is_horizontal(asset)
            transform = self.auto_reframe.compute(
                aspect_ratio=aspect_ratio,
                resource_is_horizontal=resource_is_horizontal,
            )

            # --- Video Track 1: clip de B-Roll o placeholder ---
            clip_id_broll = f"{version_id}:{block_id}:V1"
            if asset is not None:
                asset_id_v1 = asset["asset_id"]
                resource_type_v1 = asset["resource_type"]
                notes = "handles_reduced" if handle_math.reduced else None
            else:
                # Regla 1: gap-fill con placeholder (sin huecos en Video Track 1)
                asset_id_v1 = self._ensure_placeholder_asset(
                    conn, project_id, clip_id_broll
                )
                resource_type_v1 = "IMAGE"
                notes = "placeholder_ken_burns"

            broll_clip = self._build_clip_record(
                clip_id=clip_id_broll,
                block_id=block_id,
                asset_id=asset_id_v1,
                version_id=version_id,
                lane=LANE_VIDEO_BROLL,
                handle_math=handle_math,
                transform=transform,
                notes=notes,
            )
            self._persist_clip(conn, broll_clip)
            clips.append(broll_clip)

            # --- Video Track 2: subtitulos (Captioning Agent) ---
            if captions_enabled:
                captions = self._build_caption_clips(
                    conn=conn,
                    block_id=block_id,
                    text=block_text_map.get(block_id, ""),
                    block_start=start_scene,
                    block_end=handle_math.timeline_end,
                    version_id=version_id,
                )
                # Persistir y registrar todos los micro-segmentos
                for cap in captions:
                    self._persist_clip(conn, cap)
                clips.extend(captions)

        # 6. Pistas de audio: estructuralmente listas.
        #    Voice-Off (lane -1) y musica (lane -2) se dejan vacias si no hay
        #    assets de narracion/musica (Regla: la ausencia de musica no bloquea).

        # 7. Evento de sincronizacion (tras el handle math)
        self._emit_event(conn, project_id, "TimelineSincronizacionCompletada", {
            "version_id": version_id,
            "clip_count": len(clips),
        })

        # 8. Validar invariantes del motor
        self._validate_invariants(clips)

        # 9. Evento final: transporta el version_id y activa el Export Engine
        timeline_model = self._build_timeline_model(
            project_id=project_id,
            version_id=version_id,
            clips=clips,
            aspect_ratio=aspect_ratio,
            warnings=warnings,
        )

        self._emit_event(conn, project_id, "TimelineModelCreated", {
            "version_id": version_id,
            "timeline_model": timeline_model,
            "persisted": True,
        })

        print(f"[Timeline] Linea de tiempo generada: version {version_id}, "
              f"{len(clips)} clip(s), {len(warnings)} advertencia(s).")

        return timeline_model

    # ---------- Helpers de construccion / persistencia de clips ----------
    def _build_clip_record(self, *, clip_id: str, block_id: str, asset_id: str,
                           version_id: int, lane: int, handle_math: HandleMath,
                           transform: SpatialTransform,
                           notes: Optional[str] = None) -> Dict[str, Any]:
        return {
            "clip_id": clip_id,
            "block_id": block_id,
            "asset_id": asset_id,
            "version_id": version_id,
            "track_lane": lane,
            "timeline_start": round(handle_math.timeline_start, 3),
            "timeline_end": round(handle_math.timeline_end, 3),
            "clip_in": round(handle_math.clip_in, 3),
            "clip_out": round(handle_math.clip_out, 3),
            "scale_factor": round(transform.scale_factor, 3),
            "position_offset_x": round(transform.position_offset_x, 3),
            "position_offset_y": round(transform.position_offset_y, 3),
            "notes": notes,
        }

    def _build_caption_clips(self, *, conn, block_id: str, text: str,
                             block_start: float, block_end: float,
                             version_id: int) -> List[Dict[str, Any]]:
        """Genera los clips de subtitulo (Video Track 2) para un bloque."""
        segments = self.captioning.segment(text, block_start, block_end)
        caption_clips: List[Dict[str, Any]] = []
        for idx, seg in enumerate(segments, start=1):
            cap_clip_id = f"{version_id}:{block_id}:CAP{idx:03d}"
            asset_id = self._ensure_caption_asset(conn, cap_clip_id, seg.text)
            caption_clips.append({
                "clip_id": cap_clip_id,
                "block_id": block_id,
                "asset_id": asset_id,
                "version_id": version_id,
                "track_lane": LANE_VIDEO_TITLES,
                "timeline_start": seg.timeline_start,
                "timeline_end": seg.timeline_end,
                "clip_in": 0.0,
                "clip_out": round(seg.timeline_end - seg.timeline_start, 3),
                "scale_factor": 1.0,
                "position_offset_x": 0.0,
                "position_offset_y": 0.0,
                "notes": f"caption:{seg.text}",
            })
        return caption_clips

    def _persist_clip(self, conn, clip: Dict[str, Any]) -> None:
        """
        Inserta un clip en timeline_clips. La columna 'notes' no existe en el
        esquema congelado, asi que solo se escriben las columnas oficiales;
        las notas se conservan en el evento TimelineModelCreated del diario.
        """
        conn.execute(
            "INSERT OR REPLACE INTO timeline_clips "
            "(clip_id, block_id, asset_id, version_id, track_lane, "
            " timeline_start, timeline_end, clip_in, clip_out, "
            " scale_factor, position_offset_x, position_offset_y) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clip["clip_id"],
                clip["block_id"],
                clip["asset_id"],
                clip["version_id"],
                clip["track_lane"],
                clip["timeline_start"],
                clip["timeline_end"],
                clip["clip_in"],
                clip["clip_out"],
                clip["scale_factor"],
                clip["position_offset_x"],
                clip["position_offset_y"],
            ),
        )
        conn.commit()

    # ---------- Validacion de invariantes (VB-ENG-005 §6) ----------
    def _validate_invariants(self, clips: List[Dict[str, Any]]) -> None:
        if not clips:
            raise ValueError(
                "La linea de tiempo no contiene clips tras el ensamblado."
            )

        # Regla 1: continuidad de Video Track 1 (sin gaps ni solapes)
        v1 = [c for c in clips if c["track_lane"] == LANE_VIDEO_BROLL]
        v1_sorted = sorted(v1, key=lambda c: c["timeline_start"])
        prev_end = None
        for clip in v1_sorted:
            if prev_end is not None:
                # tolerancia de 1 ms por redondeo
                if clip["timeline_start"] < prev_end - CAPTION_GAP_MS:
                    raise ValueError(
                        "Regla 1 violada: solape en Video Track 1 "
                        f"en t={clip['timeline_start']} (prev_end={prev_end})."
                    )
            prev_end = max(prev_end or 0.0, clip["timeline_end"])

        # Regla 2: pista de audio -1 exclusiva para voz en off
        # (estructural: aqui solo se escriben clips de subtitulo en lane 2 y
        #  b-roll en lane 1; la narracion iria en lane -1 si existiera).
        for clip in clips:
            if clip["track_lane"] == LANE_AUDIO_VOICEOVER:
                asset_row = self.db.get_connection().execute(
                    "SELECT resource_type FROM assets WHERE asset_id = ?",
                    (clip["asset_id"],),
                ).fetchone()
                if asset_row and asset_row[0] != "AUDIO":
                    raise ValueError(
                        "Regla 2 violada: la pista -1 contiene un recurso "
                        f"de tipo '{asset_row[0]}' (debe ser AUDIO/Voz en Off)."
                    )

        # Regla 3: alineacion de SFX (anclados a tiempo relativo al bloque).
        # Estructural: no se generan SFX en esta iteracion; queda documentado.

        # Anti-colision de subtitulos: sin solapes en Video Track 2
        caps = sorted(
            [c for c in clips if c["track_lane"] == LANE_VIDEO_TITLES],
            key=lambda c: c["timeline_start"],
        )
        for a, b in zip(caps, caps[1:]):
            if b["timeline_start"] < a["timeline_end"] - CAPTION_GAP_MS:
                raise ValueError(
                    "Colision de subtitulos: el segmento en "
                    f"t={b['timeline_start']} solapa con el anterior "
                    f"(fin={a['timeline_end']})."
                )

    # ---------- Construccion del Timeline Model (salida) ----------
    @staticmethod
    def _build_timeline_model(*, project_id: str, version_id: int,
                              clips: List[Dict[str, Any]], aspect_ratio: str,
                              warnings: List[str]) -> Dict[str, Any]:
        # Conteo de clips por pista
        per_lane: Dict[int, int] = {}
        for c in clips:
            per_lane[c["track_lane"]] = per_lane.get(c["track_lane"], 0) + 1

        return {
            "project_id": project_id,
            "version_id": version_id,
            "timeline_version": "1.0",
            "aspect_ratio": aspect_ratio,
            "track_summary": {
                "video_broll": per_lane.get(LANE_VIDEO_BROLL, 0),
                "video_titles": per_lane.get(LANE_VIDEO_TITLES, 0),
                "audio_voiceover": per_lane.get(LANE_AUDIO_VOICEOVER, 0),
                "audio_music": per_lane.get(LANE_AUDIO_MUSIC, 0),
                "audio_sfx": per_lane.get(LANE_AUDIO_SFX, 0),
            },
            "clip_count": len(clips),
            "clips": clips,
            "warnings": warnings,
        }
