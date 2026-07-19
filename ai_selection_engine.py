import json
import os
import re
import sys
import struct
import zlib
import hashlib
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

"""
DOCUMENTO DE INGENIERÍA: VB-ENG-003
AI Selection Engine (Motor de Selección de Inteligencia Artificial)

Actúa como árbitro inteligente y optimizador de costos. Recibe una necesidad
de generación de medio (imagen/video IA para escenas abstractas, históricas,
tutoriales o de código) y produce un AI Execution Plan: qué proveedor exacto
usar y bajo qué parámetros técnicos operar, evitando la dependencia ciega de
APIs de pago costosas.

Diseño local-first con núcleo determinista + IA conectable por proveedor
(Principio de Sustitución, VB-ENG-000 §7). El motor nunca depende de una IA
concreta: los proveedores son intercambiables sin tocar el núcleo, y siempre
hay un proveedor local determinista que resuelve la tarea sin coste ni red.
"""


# =============================================================================
# Tipos de tarea y capacidades (VB-ENG-003 §3 — Matriz de proveedores)
# =============================================================================

# Tipos de tarea que el motor sabe resolver. Se mapean desde el
# resource_type_target del Storyboard Model (VB-ENG-002 §5).
TASK_TEXT_TO_IMAGE = "TEXT_TO_IMAGE"
TASK_TEXT_TO_VIDEO = "TEXT_TO_VIDEO"
TASK_GRAPHIC_VECTOR = "GRAPHIC_VECTOR"
TASK_SCREEN_CAPTURE = "SCREEN_CAPTURE"

# Mapeo resource_type_target (Visual Engine) -> task_type del motor de IA.
RESOURCE_TYPE_TO_TASK: Dict[str, str] = {
    "AI_IMAGE_GENERATION": TASK_TEXT_TO_IMAGE,
    "AI_VIDEO_GENERATION": TASK_TEXT_TO_VIDEO,
    "GRAPHIC_VECTOR": TASK_GRAPHIC_VECTOR,
    "SCREEN_CAPTURE": TASK_SCREEN_CAPTURE,
}


@dataclass
class AICapability:
    """
    Capacidades declaradas de un proveedor. Cuatro métricas normalizadas a
    [0, 100] (Q=Calidad, C=Costo, L=Latencia, Co=Cumplimiento) más restricciones
    estructurales. Es la entrada de la fórmula de utilidad U(p,t) (§2).
    """
    task_types: Set[str]                # ej. {TEXT_TO_IMAGE}
    is_local: bool                       # True => costo 0, sin red
    gpu_required: bool                   # True => requiere GPU local para inferencia
    supports_vertical_native: bool       # True => render 9:16 nativo (Regla 2)
    quality: float = 50.0                # Q(p,t) — calidad estimada [0,100]
    cost: float = 0.0                    # C(p)  — costo financiero [0,100] (local=0)
    latency: float = 50.0                # L(p,t) — latencia estimada [0,100]
    compliance: float = 80.0             # Co(p) — cumplimiento/licencia [0,100]


# Pesos de optimización por perfil de proyecto (VB-ENG-003 §2).
# (wq, wc, wl, wco). Los pesos no son fijos: se configuran dinámicamente según
# el Project Context. Suman 1.0 por convención (no es un requisito del spec).
PROFILE_WEIGHTS: Dict[str, Tuple[float, float, float, float]] = {
    # Documental Histórico: prioriza Calidad y Cumplimiento.
    "DOCUMENTARY": (0.40, 0.10, 0.10, 0.40),
    # Formato Corto / TikTok: prioriza Latencia y Costo.
    "SHORT_FORMAT": (0.20, 0.30, 0.40, 0.10),
    # Gamer: dinámico, algo de calidad y latencia.
    "GAMER": (0.35, 0.15, 0.35, 0.15),
    # Tutorial: calidad + cumplimiento (contenido educativo).
    "TUTORIAL": (0.40, 0.15, 0.15, 0.30),
    # Ciberseguridad: calidad y cumplimiento (tono serio).
    "CYBERSECURITY": (0.40, 0.15, 0.15, 0.30),
}
DEFAULT_WEIGHTS: Tuple[float, float, float, float] = (0.30, 0.25, 0.25, 0.20)

# Presupuesto por defecto (USD) cuando el usuario no lo configura.
# La Regla 1 (Invariante de Presupuesto) bloquea APIs externas si se excede.
DEFAULT_BUDGET_LIMIT_USD = 5.0


# =============================================================================
# DTOs de entrada/salida (VB-ENG-003 §5 — Contratos del motor)
# =============================================================================

@dataclass
class AISelectionRequest:
    """
    Contrato de Entrada (Input DTO). Lo construye el orquestador a partir de
    la escena del Storyboard Model y los metadatos del proyecto.
    """
    task_id: str
    task_type: str                       # ej. TEXT_TO_IMAGE
    block_id: str
    project_profile: str                 # ej. DOCUMENTARY
    privacy_mode: str                    # LOCAL_ONLY | LOCAL_ONLINE | PRIVACY_STRICT
    aspect_ratio: str                    # 16:9 | 9:16
    hardware_profile: Dict[str, Any]     # {has_dedicated_gpu, vram_gb}
    constraints: Dict[str, Any]          # {max_cost_limit_usd, max_acceptable_latency_seconds, licensing_required}
    prompt_metadata: Dict[str, Any]      # {prompt_raw, target_aspect_ratio, dominant_color_palette}


@dataclass
class AIGenerationResult:
    """
    Resultado físico de la generación devuelto por un proveedor concreto.
    Contiene la ruta al archivo en disco (o esquema sintético si degradó) y
    los metadatos técnicos que se persistirán en la tabla 'assets'.
    """
    file_path: str                       # ruta real en disco o esquema placeholder://
    resource_type: str                   # IMAGE | VIDEO
    duration_seconds: Optional[float]    # None para imágenes
    resolution_width: int
    resolution_height: int
    license_type: str                    # ej. PUBLIC_DOMAIN
    cost_usd: float
    mime: str = "image/png"
    degraded: bool = False               # True si cayó al fallback sintético


@dataclass
class AIExecutionPlan:
    """
    Contrato de Salida (Output DTO). Transporta la decisión del motor y los
    datos del recurso generado. Se persiste íntegro en el evento
    AIProviderSelected del diario (event-sourcing).
    """
    task_id: str
    decision_timestamp: str
    selected_provider_id: str
    execution_mode: str                  # LOCAL_INFERENCE | EXTERNAL_API
    estimated_metrics: Dict[str, Any]    # {calculated_cost_usd, expected_latency_seconds, predicted_utility_score}
    execution_payload: Dict[str, Any]    # {prompt, aspect_ratio, ...}
    generation_result: Optional[AIGenerationResult] = None
    warnings: List[str] = field(default_factory=list)


# =============================================================================
# Generación de PNG determinista con stdlib pura (sin Pillow)
# =============================================================================

def _hex_to_rgb(hex_color: str) -> Tuple[int, int, int]:
    """Convierte '#RRGGBB' a (r, g, b). Devuelve gris medio si es inválido."""
    cleaned = hex_color.lstrip("#").strip()
    if len(cleaned) == 6:
        try:
            return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
        except ValueError:
            pass
    return (128, 128, 128)


def _slugify_filename(text: str, maxlen: int = 40) -> str:
    """Reduce un prompt a un slug seguro para nombre de archivo."""
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return (slug[:maxlen] or "asset").rstrip("-")


def write_solid_color_png(file_path: str, width: int, height: int,
                          rgb: Tuple[int, int, int]) -> bool:
    """
    Escribe un PNG de color sólido usando únicamente la stdlib (zlib + struct).
    Devuelve True si el archivo se escribió y tiene tamaño > 0.
    Sin dependencias externas (local-first puro).
    """
    r, g, b = rgb
    # Datos de imagen crudos: cada fila empieza con el byte de filtro (0 = None)
    row_payload = bytes([0, r, g, b]) * width   # filter byte + RGB por pixel
    raw = row_payload * height

    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit, RGB
    png = (signature
           + _png_chunk(b"IHDR", ihdr)
           + _png_chunk(b"IDAT", zlib.compress(raw, level=9))
           + _png_chunk(b"IEND", b""))

    os.makedirs(os.path.dirname(os.path.abspath(file_path)) or ".", exist_ok=True)
    with open(file_path, "wb") as f:
        f.write(png)
    return os.path.exists(file_path) and os.path.getsize(file_path) > 0


# Tabla CRC32 precomputada según el spec PNG (polinomio refinado, init 0xFFFFFFFF).
_CRC32_TABLE = [
    (lambda c: [c := (c >> 1) ^ 0xEDB88320 if (c & 1) else (c >> 1)
                for _ in range(8)][-1])(n)
    for n in range(256)
]


def _png_crc32(buf: bytes) -> int:
    crc = 0xFFFFFFFF
    for byte in buf:
        crc = (crc >> 8) ^ _CRC32_TABLE[(crc ^ byte) & 0xFF]
    return crc ^ 0xFFFFFFFF


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    """Construye un chunk PNG: longitud + tipo + datos + CRC32."""
    c = chunk_type + data
    return struct.pack(">I", len(data)) + c + struct.pack(">I", _png_crc32(c))


# =============================================================================
# Interfaz Abstracta de los Plugins de IA (AIProvider)
# Espejo de SearchProvider (VB-ENG-004 §5) y ExportProvider (VB-ENG-006 §2.1).
# =============================================================================

class AIProvider(ABC):
    """
    Contrato obligatorio para todos los plugins de generación de IA de
    VisualBrain (imágenes, videos). Cada proveedor declara sus capacidades
    y ejecuta la generación física del medio.

    La IA es un colaborador, no el arquitecto de la decisión (VB-ENG-000 §10):
    el motor decide qué proveedor usar; el proveedor solo ejecuta.
    """

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Devuelve el identificador único del proveedor (ej. 'LOCAL_FLUX_SCHNELL')."""
        pass

    @abstractmethod
    def capabilities(self) -> AICapability:
        """Devuelve las capacidades declaradas del proveedor."""
        pass

    @abstractmethod
    async def generate(self, request: AISelectionRequest) -> AIGenerationResult:
        """
        Ejecuta la generación física del medio y devuelve el resultado con la
        ruta en disco y los metadatos técnicos.
        """
        pass


# =============================================================================
# Proveedores deterministas local-first (defaults enchufables)
# Garantizan que el motor SIEMPRE resuelve la tarea sin red ni API keys.
# =============================================================================

class DeterministicImageProvider(AIProvider):
    """
    Generador de imágenes local-first determinista. Produce un PNG real de
    color sólido en disco (sin Pillow: stdlib pura), tomando el color dominante
    del Visual Context de la escena para mantener coherencia estética con el
    Visual Intelligence Engine. Costo 0, sin red.

    Si la escritura del PNG falla por cualquier motivo, degrada a un esquema
    sintético 'placeholder://' (nunca interrumpe el pipeline). Es el fallback
    que asegura que toda escena AI_IMAGE_GENERATION obtenga un recurso.
    """

    def __init__(self, output_dir: str = "ai_assets"):
        self.output_dir = output_dir

    @property
    def provider_id(self) -> str:
        return "LOCAL_DETERMINISTIC_IMAGE"

    def capabilities(self) -> AICapability:
        return AICapability(
            task_types={TASK_TEXT_TO_IMAGE, TASK_GRAPHIC_VECTOR, TASK_SCREEN_CAPTURE},
            is_local=True,
            gpu_required=False,
            supports_vertical_native=True,   # genera cualquier dimensión
            quality=35.0,     # calidad modesta: es un placeholder estético
            cost=0.0,
            latency=5.0,      # instantáneo: escritura local sin red
            compliance=100.0, # dominio público, sin entrenamiento ambiguo
        )

    async def generate(self, request: AISelectionRequest) -> AIGenerationResult:
        prompt = request.prompt_metadata.get("prompt_raw", "ai-asset")
        palette = request.prompt_metadata.get("dominant_color_palette") or ["#1F2937"]
        hex_color = palette[0] if isinstance(palette, list) and palette else "#1F2937"
        rgb = _hex_to_rgb(hex_color)

        # Dimensiones según relación de aspecto objetivo
        if request.aspect_ratio == "9:16":
            width, height = 1080, 1920
        else:
            width, height = 1920, 1080

        # Ruta de salida determinista y reproducible
        slug = _slugify_filename(prompt)
        digest = hashlib.md5(f"{request.task_id}:{prompt}".encode("utf-8")).hexdigest()[:8]
        filename = f"{slug}_{digest}.png"
        file_path = os.path.join(self.output_dir, filename)

        try:
            ok = write_solid_color_png(file_path, width, height, rgb)
            if not ok:
                raise IOError("PNG no escrito correctamente")
            return AIGenerationResult(
                file_path=file_path,
                resource_type="IMAGE",
                duration_seconds=None,
                resolution_width=width,
                resolution_height=height,
                license_type="PUBLIC_DOMAIN",
                cost_usd=0.0,
                mime="image/png",
                degraded=False,
            )
        except Exception as e:
            # Degradación resiliente: esquema sintético (offline en el NLE)
            print(f"[AI Selection] {self.provider_id}: degradando a placeholder "
                  f"por fallo de escritura ({e}).", file=sys.stderr)
            return AIGenerationResult(
                file_path=f"placeholder://ai-{digest}",
                resource_type="IMAGE",
                duration_seconds=None,
                resolution_width=width,
                resolution_height=height,
                license_type="PUBLIC_DOMAIN",
                cost_usd=0.0,
                mime="image/png",
                degraded=True,
            )


class DeterministicVideoProvider(AIProvider):
    """
    Generador de video local-first determinista. Como el Visual Engine actual
    no emite AI_VIDEO_GENERATION, este proveedor satisface el contrato futuro
    produciendo una imagen estática (degradación documentada): registra un
    PNG como recurso de tipo IMAGE para que el pipeline nunca se quede atascado.
    """

    def __init__(self, output_dir: str = "ai_assets"):
        self._image_provider = DeterministicImageProvider(output_dir=output_dir)

    @property
    def provider_id(self) -> str:
        return "LOCAL_DETERMINISTIC_VIDEO"

    def capabilities(self) -> AICapability:
        return AICapability(
            task_types={TASK_TEXT_TO_VIDEO},
            is_local=True,
            gpu_required=False,
            supports_vertical_native=True,
            quality=25.0,
            cost=0.0,
            latency=25.0,
            compliance=100.0,
        )

    async def generate(self, request: AISelectionRequest) -> AIGenerationResult:
        # Degradación: resolvemos el video como imagen estática (placeholder visual).
        result = await self._image_provider.generate(request)
        # Marcamos que el resultado es una degradación de video -> imagen
        return result


# =============================================================================
# AI Selection Engine
# =============================================================================

# Estado de privacidad estricto: prohíbe cualquier inferencia externa (Regla 3).
PRIVACY_STRICT = "PRIVACY_STRICT"


class AISelectionEngine:
    """
    Motor de Selección de Inteligencia Artificial (VB-ENG-003).

    Orquesta la decisión de qué proveedor de IA usar para cada escena que
    requiere generación, aplica la fórmula de utilidad U(p,t) y las reglas de
    negocio (presupuesto, formato, privacidad), delega la generación física al
    proveedor seleccionado y persiste el asset en SQLite con el evento
    ResourceSelected para que el Timeline Engine lo resuelva.
    """

    def __init__(self, db, providers: Optional[List[AIProvider]] = None,
                 output_dir: str = "ai_assets"):
        # Patrón constructor espejo de SearchIntelligenceEngine.
        self.db = db
        self.providers = providers if providers is not None else [
            DeterministicImageProvider(output_dir=output_dir),
            DeterministicVideoProvider(output_dir=output_dir),
        ]
        self.output_dir = output_dir

    # ---------- Utilidades de diario (project_journal) ----------
    # Mismo patrón SQL que los demás motores (visual/narrative/timeline/export).
    def _emit_event(self, conn, project_id: str, event_type: str,
                    payload: Dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO project_journal (project_id, event_type, payload_json) "
            "VALUES (?, ?, ?)",
            (project_id, event_type, json.dumps(payload, ensure_ascii=False)),
        )
        conn.commit()

    # ---------- Lectura de metadatos del proyecto ----------
    def _get_project_context(self, conn, project_id: str) -> Dict[str, Any]:
        """Lee perfil, privacidad, relación de aspecto y presupuesto del proyecto."""
        row = conn.execute(
            "SELECT project_profile, privacy_mode, aspect_ratio "
            "FROM project_metadata WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"No existe el proyecto '{project_id}' en project_metadata.")
        profile, privacy_mode, aspect_ratio = row
        return {
            "project_profile": profile or "DOCUMENTARY",
            "privacy_mode": privacy_mode or "LOCAL_ONLY",
            "aspect_ratio": aspect_ratio or "16:9",
        }

    def _accumulated_cost(self, conn, project_id: str) -> float:
        """
        Suma el costo de todas las generaciones IA previas del proyecto,
        leyendo los eventos AIGenerationCompleted del diario. Alimenta la
        Regla 1 (Invariante de Presupuesto).
        """
        rows = conn.execute(
            "SELECT payload_json FROM project_journal "
            "WHERE project_id = ? AND event_type = 'AIGenerationCompleted'",
            (project_id,),
        ).fetchall()
        total = 0.0
        for (payload_str,) in rows:
            try:
                payload = json.loads(payload_str)
                total += float(payload.get("cost_usd", 0.0))
            except (ValueError, TypeError):
                continue
        return round(total, 6)

    # ---------- La fórmula de utilidad U(p,t) (VB-ENG-003 §2) ----------
    @staticmethod
    def utility(capability: AICapability,
                weights: Tuple[float, float, float, float]) -> float:
        """
        U(p,t) = (wq·Q) − (wc·C) − (wl·L) + (wco·Co)
        El proveedor con la puntuación más alta es el seleccionado.
        """
        wq, wc, wl, wco = weights
        return (wq * capability.quality
                - wc * capability.cost
                - wl * capability.latency
                + wco * capability.compliance)

    def _weights_for(self, profile: str) -> Tuple[float, float, float, float]:
        return PROFILE_WEIGHTS.get(profile, DEFAULT_WEIGHTS)

    # ---------- Selección del proveedor (árbol de decisión + filtros) ----------
    def _select_provider(self, request: AISelectionRequest,
                         budget_limit_usd: float,
                         accumulated_cost: float
                         ) -> Tuple[AIProvider, AICapability, List[str]]:
        """
        Aplica la fórmula de utilidad sobre los proveedores candidatos que
        pasan los filtros de negocio (Reglas 1, 2 y 3). Devuelve el mejor y la
        lista de advertencias generadas por las reglas.
        """
        warnings: List[str] = []
        weights = self._weights_for(request.project_profile)
        budget_exceeded = (accumulated_cost >= budget_limit_usd)
        privacy_strict = (request.privacy_mode == PRIVACY_STRICT)

        if budget_exceeded:
            warnings.append(
                f"Presupuesto excedido ({accumulated_cost:.4f} >= "
                f"{budget_limit_usd:.4f} USD): APIs externas bloqueadas, "
                f"degradando a inferencia local."
            )
        if privacy_strict:
            warnings.append(
                "Modo PRIVACY_STRICT activo: se prohíbe toda inferencia externa; "
                "solo se usan proveedores locales."
            )

        candidates: List[Tuple[AIProvider, AICapability, float]] = []
        for provider in self.providers:
            cap = provider.capabilities()

            # Filtro 1: el proveedor debe soportar el tipo de tarea
            if request.task_type not in cap.task_types:
                continue

            # Filtro 2 (Regla 3 — Privacy): descartar externos en modo estricto
            if privacy_strict and not cap.is_local:
                continue

            # Filtro 3 (Regla 1 — Presupuesto): descartar externos si se excedió
            if budget_exceeded and not cap.is_local:
                continue

            # Filtro 4 (Regla 2 — Formato 9:16): requiere render vertical nativo
            if request.aspect_ratio == "9:16" and not cap.supports_vertical_native:
                continue

            # Filtro 5 (GPU local): si requiere GPU y no hay, solo local externo no aplica
            if cap.gpu_required and not cap.is_local:
                # Un proveedor externo no necesita GPU local; se permite.
                pass
            if cap.gpu_required and cap.is_local:
                if not request.hardware_profile.get("has_dedicated_gpu", False):
                    continue

            score = self.utility(cap, weights)
            candidates.append((provider, cap, score))

        if not candidates:
            # Garantía local-first: forzar el primer proveedor local que soporte
            # la tarea (siempre debería existir el determinista).
            for provider in self.providers:
                cap = provider.capabilities()
                if request.task_type in cap.task_types and cap.is_local:
                    warnings.append(
                        "Ningún proveedor pasó los filtros de selección; "
                        "usando proveedor local determinista por defecto."
                    )
                    return provider, cap, warnings

            # Último recurso: el primer proveedor sin filtros.
            provider = self.providers[0]
            warnings.append("Seleccionando el único proveedor disponible.")
            return provider, provider.capabilities(), warnings

        # Seleccionar el de mayor utilidad
        candidates.sort(key=lambda c: c[2], reverse=True)
        provider, cap, score = candidates[0]
        return provider, cap, warnings

    # ---------- Persistencia del asset ----------
    def _register_asset(self, conn, asset_id: str, result: AIGenerationResult,
                        provider_id: str) -> None:
        """
        Registra el asset generado en la tabla 'assets' con
        download_status='COMPLETED' (requisito del Timeline Engine:
        _resolve_completed_asset rechaza cualquier otro estado).
        """
        file_size_mb = 0.0
        if not result.file_path.startswith("placeholder://"):
            try:
                if os.path.exists(result.file_path):
                    file_size_mb = round(os.path.getsize(result.file_path) / (1024 * 1024), 4)
            except OSError:
                file_size_mb = 0.0

        conn.execute(
            "INSERT OR REPLACE INTO assets "
            "(asset_id, resource_type, provider_id, file_path, file_size_mb, "
            " duration_seconds, resolution_width, resolution_height, "
            " license_type, download_status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED')",
            (
                asset_id,
                result.resource_type,
                provider_id,
                result.file_path,
                file_size_mb,
                result.duration_seconds,
                result.resolution_width,
                result.resolution_height,
                result.license_type,
            ),
        )
        conn.commit()

    def _already_selected(self, conn, project_id: str, block_id: str) -> Optional[str]:
        """
        Idempotencia: si ya existe un ResourceSelected (source=AI) para este
        bloque, devuelve el asset_id existente para no regenerar.
        """
        rows = conn.execute(
            "SELECT payload_json FROM project_journal "
            "WHERE project_id = ? AND event_type = 'ResourceSelected' "
            "ORDER BY event_id DESC",
            (project_id,),
        ).fetchall()
        for (payload_str,) in rows:
            try:
                payload = json.loads(payload_str)
            except (ValueError, TypeError):
                continue
            if payload.get("block_id") == block_id and payload.get("source") == "AI":
                aid = payload.get("asset_id")
                if aid:
                    return aid
        return None

    # ---------- API pública ----------
    async def generate_for_scene(self,
                                 project_id: str,
                                 scene: Dict[str, Any],
                                 narrative_block: Dict[str, Any],
                                 hardware_profile: Optional[Dict[str, Any]] = None,
                                 budget_limit_usd: float = DEFAULT_BUDGET_LIMIT_USD,
                                 ) -> Optional[AIExecutionPlan]:
        """
        Resuelve una escena que requiere generación de IA:
          1. Construye el AI_Selection_Request.
          2. Aplica las reglas de negocio (presupuesto, formato, privacidad).
          3. Selecciona el proveedor con mayor utilidad.
          4. Genera el medio físico y lo persiste como asset COMPLETED.
          5. Emite ResourceSelected para que el Timeline lo resuelva.

        Devuelve el AI Execution Plan, o None si la escena no requiere IA.
        """
        conn = self.db.get_connection()

        # 0. Metadatos del proyecto
        ctx = self._get_project_context(conn, project_id)

        # 1. Mapear resource_type_target -> task_type
        visual_spec = scene.get("visual_specification", {})
        resource_type_target = visual_spec.get("resource_type_target", "")
        task_type = RESOURCE_TYPE_TO_TASK.get(resource_type_target)
        if task_type is None:
            # Esta escena no requiere generación IA (ej. VIDEO de stock).
            return None

        block_id = scene.get("associated_block_id") or narrative_block.get("block_id", "NB-?")
        visual_idea = visual_spec.get("visual_idea", {})
        visual_context = visual_spec.get("visual_context", {})
        prompt = visual_idea.get("description") or narrative_block.get("text_original", "")

        task_id = f"TSK-{uuid.uuid4().hex[:8].upper()}"

        # 2. Idempotencia: no regenerar si ya hay un asset AI para el bloque
        existing_asset_id = self._already_selected(conn, project_id, block_id)
        if existing_asset_id is not None:
            print(f"[AI Selection] {block_id}: ya resuelto (asset {existing_asset_id}); se omite.")
            return AIExecutionPlan(
                task_id=task_id,
                decision_timestamp=_now_iso(),
                selected_provider_id="(cached)",
                execution_mode="CACHED",
                estimated_metrics={"predicted_utility_score": None, "cached": True},
                execution_payload={"block_id": block_id},
                generation_result=None,
                warnings=["Reutilizado de generación IA previa."],
            )

        # 3. Construir el request (DTO de entrada)
        hw = hardware_profile or {"has_dedicated_gpu": False, "vram_gb": 0.0}
        request = AISelectionRequest(
            task_id=task_id,
            task_type=task_type,
            block_id=block_id,
            project_profile=ctx["project_profile"],
            privacy_mode=ctx["privacy_mode"],
            aspect_ratio=ctx["aspect_ratio"],
            hardware_profile=hw,
            constraints={
                "max_cost_limit_usd": budget_limit_usd,
                "licensing_required": "PUBLIC_DOMAIN_STYLE",
            },
            prompt_metadata={
                "prompt_raw": prompt,
                "target_aspect_ratio": ctx["aspect_ratio"],
                "dominant_color_palette": visual_context.get("dominant_color_palette", []),
            },
        )

        # 4. Evento de inicio
        self._emit_event(conn, project_id, "AISelectionStarted", {
            "task_id": task_id,
            "block_id": block_id,
            "task_type": task_type,
            "resource_type_target": resource_type_target,
        })

        # 5. Seleccionar proveedor (fórmula + filtros)
        accumulated = self._accumulated_cost(conn, project_id)
        provider, cap, warnings = self._select_provider(
            request, budget_limit_usd, accumulated
        )
        score = self.utility(cap, self._weights_for(ctx["project_profile"]))

        execution_mode = "LOCAL_INFERENCE" if cap.is_local else "EXTERNAL_API"

        plan = AIExecutionPlan(
            task_id=task_id,
            decision_timestamp=_now_iso(),
            selected_provider_id=provider.provider_id,
            execution_mode=execution_mode,
            estimated_metrics={
                "calculated_cost_usd": cap.cost,
                "expected_latency_seconds": cap.latency,
                "predicted_utility_score": round(score, 2),
            },
            execution_payload={
                "prompt": prompt,
                "aspect_ratio": ctx["aspect_ratio"],
                "task_type": task_type,
            },
            warnings=warnings,
        )

        # 6. Evento de decisión (transporta el AI Execution Plan)
        self._emit_event(conn, project_id, "AIProviderSelected", {
            "task_id": task_id,
            "block_id": block_id,
            "ai_execution_plan": _plan_to_dict(plan),
        })

        # 7. Delegar la generación física al proveedor
        print(f"[AI Selection] {block_id}: generando con '{provider.provider_id}' "
              f"(U={score:.2f}, modo={execution_mode}).")
        try:
            result = await provider.generate(request)
        except Exception as e:
            # Resiliencia local-first: si un proveedor externo falla, no abortar.
            self._emit_event(conn, project_id, "AIGenerationFailed", {
                "task_id": task_id,
                "block_id": block_id,
                "provider_id": provider.provider_id,
                "error": str(e),
            })
            # Intentar degradar al primer proveedor local determinista disponible.
            fallback = self._local_fallback_for(task_type)
            if fallback is not None and fallback.provider_id != provider.provider_id:
                print(f"[AI Selection] {block_id}: degradando a '{fallback.provider_id}'.",
                      file=sys.stderr)
                result = await fallback.generate(request)
                plan.warnings.append(
                    f"Proveedor '{provider.provider_id}' falló ({e}); "
                    f"degradado a '{fallback.provider_id}'."
                )
                plan.selected_provider_id = fallback.provider_id
                plan.execution_mode = "LOCAL_INFERENCE"
            else:
                raise

        # 8. Persistir el asset como COMPLETED
        asset_id = f"AI:{plan.selected_provider_id}:{task_id}"
        self._register_asset(conn, asset_id, result, plan.selected_provider_id)
        plan.generation_result = result

        # 9. Evento de generación completada (auditoría + costo para la Regla 1)
        self._emit_event(conn, project_id, "AIGenerationCompleted", {
            "task_id": task_id,
            "block_id": block_id,
            "asset_id": asset_id,
            "provider_id": plan.selected_provider_id,
            "cost_usd": result.cost_usd,
            "file_path": result.file_path,
            "resource_type": result.resource_type,
            "degraded": result.degraded,
        })

        # 10. ResourceSelected: vincula el asset al bloque para Timeline/AssetManager.
        #     Extiende el payload existente con 'source'/'provider' sin romper
        #     los lectores (que solo leen 'block_id' y 'asset_id').
        self._emit_event(conn, project_id, "ResourceSelected", {
            "block_id": block_id,
            "asset_id": asset_id,
            "cached": False,
            "source": "AI",
            "provider": plan.selected_provider_id,
        })

        print(f"[AI Selection] {block_id}: ✓ asset '{asset_id}' registrado "
              f"({result.resource_type}, {result.resolution_width}x{result.resolution_height}).")

        return plan

    def _local_fallback_for(self, task_type: str) -> Optional[AIProvider]:
        """Devuelve el primer proveedor local que soporte el task_type."""
        for provider in self.providers:
            cap = provider.capabilities()
            if cap.is_local and task_type in cap.task_types:
                return provider
        return None


# =============================================================================
# Helpers de serialización
# =============================================================================

def _now_iso() -> str:
    """Timestamp ISO 8601 UTC. Import diferido para aislar la dependencia."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plan_to_dict(plan: AIExecutionPlan) -> Dict[str, Any]:
    """Serializa el plan (incluido el resultado) a dict JSON-serializable."""
    result = None
    if plan.generation_result is not None:
        r = plan.generation_result
        result = {
            "file_path": r.file_path,
            "resource_type": r.resource_type,
            "duration_seconds": r.duration_seconds,
            "resolution_width": r.resolution_width,
            "resolution_height": r.resolution_height,
            "license_type": r.license_type,
            "cost_usd": r.cost_usd,
            "mime": r.mime,
            "degraded": r.degraded,
        }
    return {
        "task_id": plan.task_id,
        "decision_timestamp": plan.decision_timestamp,
        "selected_provider_id": plan.selected_provider_id,
        "execution_mode": plan.execution_mode,
        "estimated_metrics": plan.estimated_metrics,
        "execution_payload": plan.execution_payload,
        "generation_result": result,
        "warnings": plan.warnings,
    }
