import asyncio
import contextlib
import json
import os
import sqlite3
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import FastAPI, BackgroundTasks, HTTPException, Body
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# Importar funciones y clases del orquestador original
from visualbrian import slugify, ensure_project_metadata, run_pipeline, provider_for_export
from database import ProjectDatabase
from export_engine import ExportIntelligenceEngine
from settings_store import (
    load_providers_config, save_providers_config, get_public_config,
    PROVIDER_CATALOG,
)

app = FastAPI(title="VisualBrian Studio API")

DEFAULT_PROJECT_ROOT = "projects"
running_tasks = set()

# Redirección de stdout/stderr para capturar logs del pipeline en tiempo real
@contextlib.contextmanager
def redirect_stdout_to_file(file_path: Path):
    with open(file_path, "a", encoding="utf-8") as f:
        old_stdout = sys.stdout
        old_stderr = sys.stderr
        class DualOutput:
            def __init__(self, console, file):
                self.console = console
                self.file = file
            def write(self, data):
                self.console.write(data)
                self.file.write(data)
                self.file.flush()
            def flush(self):
                self.console.flush()
                self.file.flush()
        sys.stdout = DualOutput(old_stdout, f)
        sys.stderr = DualOutput(old_stderr, f)
        try:
            yield
        finally:
            sys.stdout = old_stdout
            sys.stderr = old_stderr

# Modelos Pydantic para peticiones
class ProjectCreate(BaseModel):
    name: str
    aspect_ratio: str = "16:9"
    frame_rate: float = 24.0
    profile: str = "DOCUMENTARY"
    input_type: str = "idea"  # "idea" o "script"
    input_text: str

class PipelineRunOptions(BaseModel):
    resume: bool = False
    skip_search: bool = False
    skip_ai: bool = False
    skip_download: bool = False
    no_captions: bool = False
    export: str = "davinci"
    target_os: str = "windows"
    omit_spatial: bool = False

class ReframeUpdate(BaseModel):
    x_interest: float = Field(..., ge=0.0, le=1.0)

class ReExportOptions(BaseModel):
    export: str = "davinci"  # "davinci" o "premiere"
    target_os: str = "windows"
    no_captions: bool = False
    omit_spatial: bool = False

class ProviderConfigEntry(BaseModel):
    api_key: str = ""        # vacío = no modificar la key existente
    model: Optional[str] = None
    enabled: bool = False

class ProvidersSettings(BaseModel):
    active_llm: Optional[str] = None
    active_image: Optional[str] = None
    providers: Dict[str, ProviderConfigEntry] = {}

# Clase auxiliar para emular Namespace de argparse
class PipelineArgs:
    def __init__(self, **kwargs):
        self.script = kwargs.get('script')
        self.idea = kwargs.get('idea')
        self.name = kwargs.get('name')
        self.project_id = kwargs.get('project_id')
        self.project_dir = kwargs.get('project_dir')
        self.resume = kwargs.get('resume', False)
        self.profile = kwargs.get('profile', 'DOCUMENTARY')
        self.aspect_ratio = kwargs.get('aspect_ratio', '16:9')
        self.frame_rate = kwargs.get('frame_rate', 24.0)
        self.handle_before = kwargs.get('handle_before', 1.5)
        self.handle_after = kwargs.get('handle_after', 2.0)
        self.skip_search = kwargs.get('skip_search', False)
        self.skip_ai = kwargs.get('skip_ai', False)
        self.skip_download = kwargs.get('skip_download', False)
        self.start_offset = kwargs.get('start_offset', 10.0)
        self.no_captions = kwargs.get('no_captions', False)
        self.export = kwargs.get('export', 'none')
        self.target_os = kwargs.get('target_os', 'windows')
        self.output_dir = kwargs.get('output_dir', 'exports')
        self.omit_spatial = kwargs.get('omit_spatial', False)

async def run_pipeline_task(project_id: str, args: PipelineArgs):
    running_tasks.add(project_id)
    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    log_path = project_dir / "pipeline.log"
    
    # Inicializar el archivo de log
    project_dir.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8") as f:
        f.write("[Sistema] Iniciando pipeline de orquestación...\n")
        
    try:
        # Ejecutar pipeline con redirección de salida
        with redirect_stdout_to_file(log_path):
            await run_pipeline(args)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n[Sistema] Pipeline completado con éxito.\n")
    except Exception as e:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"\n[Sistema] Error crítico en el pipeline: {e}\n")
            f.write(traceback.format_exc())
    finally:
        running_tasks.discard(project_id)

@app.get("/api/projects")
async def list_projects():
    projects = []
    projects_dir = Path(DEFAULT_PROJECT_ROOT)
    if projects_dir.exists():
        for p_dir in projects_dir.iterdir():
            if p_dir.is_dir() and (p_dir / "project.db").exists():
                db_path = p_dir / "project.db"
                try:
                    conn = sqlite3.connect(str(db_path))
                    conn.row_factory = sqlite3.Row
                    row = conn.execute(
                        "SELECT name, aspect_ratio, frame_rate, project_profile, current_state, created_at "
                        "FROM project_metadata LIMIT 1"
                    ).fetchone()
                    if row:
                        projects.append({
                            "project_id": p_dir.name,
                            "name": row["name"],
                            "aspect_ratio": row["aspect_ratio"],
                            "frame_rate": row["frame_rate"],
                            "profile": row["project_profile"],
                            "state": row["current_state"],
                            "created_at": row["created_at"],
                            "is_running": p_dir.name in running_tasks
                        })
                    conn.close()
                except Exception:
                    pass
    return sorted(projects, key=lambda x: x["created_at"], reverse=True)

@app.post("/api/projects")
async def create_project(data: ProjectCreate):
    project_id = slugify(data.name)
    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    db_path = project_dir / "project.db"
    
    if db_path.exists():
        raise HTTPException(status_code=400, detail="El proyecto ya existe. Elige otro nombre.")
        
    project_dir.mkdir(parents=True, exist_ok=True)
    db = ProjectDatabase(str(db_path))
    db.create_schema()
    conn = db.get_connection()
    
    try:
        ensure_project_metadata(
            conn,
            project_id=project_id,
            name=data.name,
            aspect_ratio=data.aspect_ratio,
            frame_rate=data.frame_rate,
            profile=data.profile
        )
        
        # Guardar la entrada original en un archivo txt
        input_filename = "input_script.txt" if data.input_type == "script" else "input_idea.txt"
        with open(project_dir / input_filename, "w", encoding="utf-8") as f:
            f.write(data.input_text)
            
    except Exception as e:
        db.close()
        raise HTTPException(status_code=500, detail=f"Error al inicializar metadatos: {e}")
        
    db.close()
    return {"project_id": project_id, "status": "created"}

@app.get("/api/projects/{project_id}")
async def get_project_details(project_id: str):
    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    db_path = project_dir / "project.db"
    
    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
        
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    
    try:
        # Metadatos
        meta_row = cursor.execute("SELECT * FROM project_metadata LIMIT 1").fetchone()
        if not meta_row:
            raise HTTPException(status_code=404, detail="No se encontraron metadatos del proyecto.")
        meta = dict(meta_row)
        
        # Bloques narrativos
        blocks_rows = cursor.execute("SELECT * FROM narrative_blocks ORDER BY block_index").fetchall()
        blocks = [dict(b) for b in blocks_rows]
        
        # Conceptos visuales
        concepts_rows = cursor.execute("SELECT * FROM visual_concepts").fetchall()
        concepts = [dict(c) for c in concepts_rows]
        
        # Relaciones de conceptos
        relations_rows = cursor.execute("SELECT * FROM block_concepts").fetchall()
        relations = [dict(r) for r in relations_rows]
        
        # Assets
        assets_rows = cursor.execute("SELECT * FROM assets").fetchall()
        assets = [dict(a) for a in assets_rows]
        
        # Clips colocados en timeline (filtrado por la versión más reciente)
        latest_version_row = cursor.execute(
            "SELECT version_id FROM project_versions WHERE project_id = ? ORDER BY version_id DESC LIMIT 1",
            (project_id,)
        ).fetchone()
        
        clips = []
        if latest_version_row:
            latest_version_id = latest_version_row[0]
            clips_rows = cursor.execute(
                "SELECT * FROM timeline_clips WHERE version_id = ?",
                (latest_version_id,)
            ).fetchall()
            clips = [dict(c) for c in clips_rows]
        
        # Diario del proyecto
        journal_rows = cursor.execute("SELECT * FROM project_journal ORDER BY event_id DESC").fetchall()
        journal = []
        for r in journal_rows:
            jd = dict(r)
            try:
                jd["payload"] = json.loads(jd["payload_json"])
            except Exception:
                jd["payload"] = {}
            journal.append(jd)
            
        # Intentar leer el texto original si existe
        input_text = ""
        input_type = "idea"
        if (project_dir / "input_script.txt").exists():
            input_type = "script"
            with open(project_dir / "input_script.txt", "r", encoding="utf-8") as f:
                input_text = f.read()
        elif (project_dir / "input_idea.txt").exists():
            input_type = "idea"
            with open(project_dir / "input_idea.txt", "r", encoding="utf-8") as f:
                input_text = f.read()
                
    except Exception as e:
        conn.close()
        raise HTTPException(status_code=500, detail=f"Error consultando la base de datos: {e}")
        
    conn.close()
    
    return {
        "metadata": meta,
        "input_text": input_text,
        "input_type": input_type,
        "blocks": blocks,
        "concepts": concepts,
        "relations": relations,
        "assets": assets,
        "clips": clips,
        "journal": journal,
        "is_running": project_id in running_tasks
    }

@app.post("/api/projects/{project_id}/clips/{clip_id}/reframe")
async def update_clip_reframe(project_id: str, clip_id: str, data: ReframeUpdate):
    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    db_path = project_dir / "project.db"
    
    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
        
    # Calcular position_offset_x basándose en x_interest: position_offset_x = round(-(x_interest - 0.5), 3)
    new_offset_x = round(-(data.x_interest - 0.5), 3)
    
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    
    try:
        # 1. Actualizar tabla timeline_clips
        cursor.execute(
            "UPDATE timeline_clips SET position_offset_x = ? WHERE clip_id = ?",
            (new_offset_x, clip_id)
        )
        if cursor.rowcount == 0:
            conn.close()
            raise HTTPException(status_code=404, detail="Clip no encontrado en timeline_clips.")
            
        # 2. Actualizar el diario del proyecto (TimelineModelCreated)
        row = cursor.execute(
            "SELECT event_id, payload_json FROM project_journal "
            "WHERE project_id = ? AND event_type = 'TimelineModelCreated' "
            "ORDER BY event_id DESC LIMIT 1",
            (project_id,)
        ).fetchone()
        
        if row:
            event_id, payload_str = row
            payload = json.loads(payload_str)
            timeline_model = payload.get("timeline_model", {})
            clips = timeline_model.get("clips", [])
            
            # Buscar el clip en el payload y actualizarlo
            updated = False
            for clip in clips:
                if clip.get("clip_id") == clip_id:
                    clip["position_offset_x"] = new_offset_x
                    updated = True
                    break
                    
            if updated:
                payload["timeline_model"] = timeline_model
                cursor.execute(
                    "UPDATE project_journal SET payload_json = ? WHERE event_id = ?",
                    (json.dumps(payload, ensure_ascii=False), event_id)
                )
                
        # 3. Eliminar eventos de exportación completados para permitir re-exportar
        cursor.execute(
            "DELETE FROM project_journal WHERE project_id = ? AND event_type = 'ExportationCompleted'",
            (project_id,)
        )
        
        conn.commit()
    except HTTPException:
        raise
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=f"Error al actualizar reencuadre: {e}")
        
    conn.close()
    return {
        "status": "success",
        "clip_id": clip_id,
        "x_interest": data.x_interest,
        "position_offset_x": new_offset_x
    }

@app.post("/api/projects/{project_id}/re-export")
async def re_export_project(project_id: str, options: ReExportOptions):
    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    db_path = project_dir / "project.db"
    
    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
        
    db = ProjectDatabase(str(db_path))
    conn = db.get_connection()
    
    # 1. Verificar si el timeline ya fue creado previamente
    row = conn.execute(
        "SELECT 1 FROM project_journal "
        "WHERE project_id = ? AND event_type = 'TimelineModelCreated' "
        "ORDER BY event_id DESC LIMIT 1",
        (project_id,)
    ).fetchone()
    
    if not row:
        db.close()
        raise HTTPException(
            status_code=400, 
            detail="No se puede exportar: el timeline del proyecto no ha sido creado aún. Ejecuta el pipeline primero."
        )
        
    # 2. Remover marcas previas de exportación para permitir re-exportación
    try:
        conn.execute(
            "DELETE FROM project_journal "
            "WHERE project_id = ? AND event_type IN ('ExportationCompleted', 'ExportationFailed')",
            (project_id,)
        )
        conn.commit()
    except Exception as e:
        db.close()
        raise HTTPException(status_code=500, detail=f"Error al limpiar exportación previa: {e}")
        
    # 3. Inicializar el motor de exportación y ejecutar
    try:
        export_engine = ExportIntelligenceEngine(
            db,
            provider=provider_for_export(options.export),
        )
        
        export_result = await export_engine.export(
            project_id,
            target_os=options.target_os,
            output_dir=str(project_dir / "exports"),
            captions_enabled=not options.no_captions,
            omit_spatial=options.omit_spatial,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Fallo al regenerar el archivo XML: {e}")
    finally:
        db.close()
        
    return {
        "status": "success",
        "output_path": export_result.get("output_path"),
        "clip_count": export_result.get("clip_count"),
        "warnings": export_result.get("warnings", [])
    }

@app.get("/api/projects/{project_id}/assets/{asset_id}/thumbnail")
async def get_asset_thumbnail(project_id: str, asset_id: str):
    """
    Extrae y devuelve una miniatura JPEG del primer segundo del video del asset.
    - Usa ffmpeg (vía imageio-ffmpeg o PATH del sistema).
    - Cachea el archivo en {project_dir}/thumbnails/{asset_id}.jpg.
    - Retorna 204 si ffmpeg no está disponible o el asset no es un video real.
    """
    import subprocess
    from env_utils import get_ffmpeg_exe

    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    db_path = project_dir / "project.db"

    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    # Buscar el file_path del asset en la DB
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT file_path, resource_type FROM assets WHERE asset_id = ?",
        (asset_id,)
    ).fetchone()
    conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Asset no encontrado.")

    file_path = row["file_path"]
    resource_type = row["resource_type"]

    # Solo procesar videos físicos reales
    SYNTHETIC_PREFIXES = ("placeholder://", "caption://", "PLACEHOLDER:", "caption:")
    is_synthetic = any(file_path.startswith(p) for p in SYNTHETIC_PREFIXES)
    if is_synthetic or resource_type not in ("VIDEO", "video"):
        return Response(status_code=204)

    if not Path(file_path).exists():
        return Response(status_code=204)

    # Verificar caché
    thumbnails_dir = project_dir / "thumbnails"
    thumbnails_dir.mkdir(exist_ok=True)
    # Sanitizar asset_id para nombre de archivo
    safe_id = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in asset_id)
    thumb_path = thumbnails_dir / f"{safe_id}.jpg"

    if not thumb_path.exists():
        ffmpeg = get_ffmpeg_exe()
        if not ffmpeg:
            return Response(status_code=204)

        try:
            subprocess.run(
                [
                    ffmpeg,
                    "-y",               # sobrescribir sin preguntar
                    "-ss", "1",         # saltar al segundo 1 (más representativo que frame 0)
                    "-i", str(file_path),
                    "-frames:v", "1",   # solo 1 frame
                    "-vf", "scale=320:-1",  # escalar a 320px ancho
                    "-q:v", "5",        # calidad JPEG (2=alta, 31=baja)
                    str(thumb_path),
                ],
                capture_output=True,
                timeout=15,
                check=True,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
            return Response(status_code=204)

    if not thumb_path.exists():
        return Response(status_code=204)

    with open(thumb_path, "rb") as f:
        image_bytes = f.read()

    return Response(
        content=image_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )

@app.post("/api/projects/{project_id}/run")
async def run_project_pipeline(project_id: str, options: PipelineRunOptions, background_tasks: BackgroundTasks):
    if project_id in running_tasks:
        raise HTTPException(status_code=400, detail="El pipeline ya se está ejecutando para este proyecto.")
        
    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    db_path = project_dir / "project.db"
    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
        
    # Obtener el texto del script o idea guardado
    script_path = project_dir / "input_script.txt"
    idea_path = project_dir / "input_idea.txt"
    
    script_arg = None
    idea_arg = None
    
    if script_path.exists():
        script_arg = str(script_path.resolve())
    elif idea_path.exists():
        with open(idea_path, "r", encoding="utf-8") as f:
            idea_arg = f.read()
    else:
        raise HTTPException(status_code=400, detail="No se encontró archivo de entrada (script/idea) para el proyecto.")
        
    # Leer el profile actual para pasar las opciones correctas
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    meta = conn.execute("SELECT * FROM project_metadata LIMIT 1").fetchone()
    conn.close()
    
    if not meta:
        raise HTTPException(status_code=500, detail="No se encontraron metadatos en la base de datos del proyecto.")
        
    args = PipelineArgs(
        script=script_arg,
        idea=idea_arg,
        name=meta["name"],
        project_id=project_id,
        project_dir=str(project_dir.resolve()),
        # En el flujo web el project.db SIEMPRE existe (se crea al inicializar el
        # proyecto). run_pipeline lanza RuntimeError si el DB existe y resume=False,
        # por lo que forzamos resume=True aquí: el orquestador es idempotente por
        # diseño (cada etapa se reutiliza vía el diario de eventos).
        resume=True,
        profile=meta["project_profile"],
        aspect_ratio=meta["aspect_ratio"],
        frame_rate=meta["frame_rate"],
        skip_search=options.skip_search,
        skip_ai=options.skip_ai,
        skip_download=options.skip_download,
        no_captions=options.no_captions,
        export=options.export,
        target_os=options.target_os,
        omit_spatial=options.omit_spatial
    )
    
    # Enviar la tarea al background
    background_tasks.add_task(run_pipeline_task, project_id, args)
    return {"status": "started"}

@app.get("/api/projects/{project_id}/download-progress")
async def get_download_progress(project_id: str):
    """
    Devuelve el conteo en tiempo real de assets de VIDEO por estado de descarga.
    Solo cuenta assets reales (VIDEO con provider de descarga física), excluyendo
    placeholders, captions e imágenes IA sintéticas.
    """
    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    db_path = project_dir / "project.db"
    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        # Contar assets de VIDEO reales (excluye placeholders/captions/imágenes IA)
        rows = conn.execute(
            "SELECT download_status, COUNT(*) as n FROM assets "
            "WHERE resource_type = 'VIDEO' AND provider_id NOT IN "
            "('PLACEHOLDER', 'CAPTION_AGENT', 'LOCAL_DETERMINISTIC_IMAGE', 'LOCAL_DETERMINISTIC_VIDEO') "
            "GROUP BY download_status"
        ).fetchall()
    finally:
        conn.close()

    counts = {r["download_status"]: r["n"] for r in rows}
    completed = counts.get("COMPLETED", 0)
    failed = counts.get("FAILED", 0)
    pending = counts.get("PENDING", 0)
    in_progress = counts.get("IN_PROGRESS", 0)
    total = completed + failed + pending + in_progress

    # Progreso = completados + fallidos sobre el total (los fallidos ya no se reintentan)
    progress = round(((completed + failed) / total) * 100, 1) if total > 0 else 0.0

    return {
        "total": total,
        "completed": completed,
        "failed": failed,
        "pending": pending,
        "in_progress": in_progress,
        "progress": progress,
        "is_downloading": in_progress > 0 or pending > 0,
    }

@app.get("/api/projects/{project_id}/logs")
async def get_project_logs(project_id: str):
    # Streaming de logs mediante Server-Sent Events (SSE)
    async def log_generator():
        project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
        log_path = project_dir / "pipeline.log"
        
        # Esperar un momento a que se cree el archivo
        for _ in range(30):
            if log_path.exists():
                break
            await asyncio.sleep(0.1)
            
        if not log_path.exists():
            yield "data: [Sistema] Esperando a que comience la ejecución...\n\n"
            return
            
        # Abrir el archivo y empezar a transmitir
        with open(log_path, "r", encoding="utf-8") as f:
            # Leer todo lo existente
            lines = f.readlines()
            for line in lines:
                yield f"data: {line.strip()}\n\n"
                
            # Seguir leyendo nuevas líneas
            while True:
                line = f.readline()
                if line:
                    yield f"data: {line.strip()}\n\n"
                else:
                    if project_id not in running_tasks:
                        # Leer remanente que pudo haber escrito al final
                        for rem_line in f.readlines():
                            yield f"data: {rem_line.strip()}\n\n"
                        yield "data: [Sistema] Fin del log de ejecución.\n\n"
                        break
                    await asyncio.sleep(0.3)
                    
    return StreamingResponse(log_generator(), media_type="text/event-stream")

@app.get("/api/projects/{project_id}/download-export")
async def download_export(project_id: str):
    project_dir = Path(DEFAULT_PROJECT_ROOT) / project_id
    db_path = project_dir / "project.db"
    
    if not db_path.exists():
        raise HTTPException(status_code=404, detail="Proyecto no encontrado.")
        
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT payload_json FROM project_journal WHERE event_type = 'ExportationCompleted' ORDER BY event_id DESC LIMIT 1").fetchone()
    conn.close()
    
    if not row:
        raise HTTPException(status_code=404, detail="El proyecto aún no ha sido exportado exitosamente.")
        
    payload = json.loads(row["payload_json"])
    output_path_str = payload.get("output_path")
    if not output_path_str:
        raise HTTPException(status_code=404, detail="No se encontró la ruta de exportación.")
        
    output_path = Path(output_path_str)
    if not output_path.exists():
        raise HTTPException(status_code=404, detail=f"El archivo exportado no existe físicamente en: {output_path}")
        
    return FileResponse(
        path=output_path,
        filename=output_path.name,
        media_type="application/xml"
    )

# =============================================================================
# ENDPOINTS DE CONFIGURACIÓN DE PROVEEDORES DE IA (VB-ENG-003)
# =============================================================================

@app.get("/api/settings/providers")
async def get_providers_settings():
    """Devuelve la config actual con keys ENMASCARADAS + el catálogo de modelos."""
    return get_public_config()

@app.post("/api/settings/providers")
async def save_providers_settings(settings: ProvidersSettings):
    """Guarda la configuración de proveedores. Keys ofuscadas en disco."""
    # Si una key viene vacía, preservar la existente (no sobrescribir con vacío)
    current = load_providers_config()
    providers_to_save = {}
    for pid, entry in settings.providers.items():
        if pid not in PROVIDER_CATALOG:
            continue
        existing = current["providers"].get(pid, {})
        providers_to_save[pid] = {
            # Vacío => mantener la key existente; no vacío => actualizar
            "api_key": entry.api_key if entry.api_key else existing.get("api_key", ""),
            "model": entry.model or PROVIDER_CATALOG[pid]["default_model"],
            "enabled": entry.enabled,
        }
    config_to_store = {
        "active_llm": settings.active_llm,
        "active_image": settings.active_image,
        "providers": providers_to_save,
    }
    try:
        save_providers_config(config_to_store)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error al guardar configuración: {e}")
    return {"status": "saved"}

@app.get("/api/settings/models")
async def get_available_models():
    """Devuelve el catálogo estático de proveedores y modelos (para poblar selects)."""
    return PROVIDER_CATALOG

@app.post("/api/settings/providers/{provider_id}/test")
async def test_provider_key(provider_id: str, body: dict = Body({})):
    """
    Valida una API key haciendo una llamada mínima al proveedor.
    No consume créditos de pago (usa endpoints gratuitos de validación).
    """
    from settings_store import get_provider_config, deobfuscate
    import httpx

    if provider_id not in PROVIDER_CATALOG:
        raise HTTPException(status_code=404, detail="Proveedor desconocido.")

    # Usar la key del body si viene; si no, la guardada en config
    api_key = body.get("api_key", "")
    if not api_key:
        cfg = get_provider_config(provider_id)
        api_key = cfg["api_key"] if cfg else ""
    if not api_key:
        return {"valid": False, "error": "No hay API key configurada."}

    category = PROVIDER_CATALOG[provider_id]["category"]
    headers: Dict[str, Any] = {}
    url = ""

    try:
        if provider_id == "groq":
            headers = {"Authorization": f"Bearer {api_key}"}
            url = "https://api.groq.com/openai/v1/models"
        elif provider_id == "openai_llm" or provider_id == "openai_image":
            headers = {"Authorization": f"Bearer {api_key}"}
            url = "https://api.openai.com/v1/models"
        elif provider_id == "anthropic":
            headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
            url = "https://api.anthropic.com/v1/models"
        elif provider_id == "google":
            url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
        elif provider_id == "fal_ai":
            headers = {"Authorization": f"Key {api_key}"}
            url = "https://fal.run/fal-ai/flux/schnell/status"
        elif provider_id == "replicate":
            headers = {"Authorization": f"Bearer {api_key}"}
            url = "https://api.replicate.com/v1/account"
        else:
            return {"valid": False, "error": "Proveedor sin test definido."}

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=headers)
        # 200 = key válida; 401/403 = inválida; otros = ambiguo
        if resp.status_code in (200, 201):
            return {"valid": True}
        elif resp.status_code in (401, 403):
            return {"valid": False, "error": f"Key inválida (HTTP {resp.status_code})."}
        else:
            return {"valid": False, "error": f"Respuesta inesperada HTTP {resp.status_code}."}
    except httpx.RequestError as e:
        return {"valid": False, "error": f"Error de red: {e}"}
    except Exception as e:
        return {"valid": False, "error": str(e)}

# Servir archivos estáticos del frontend
static_dir = Path("static")
static_dir.mkdir(exist_ok=True)

@app.get("/")
async def get_index():
    index_path = static_dir / "index.html"
    if not index_path.exists():
        return {"message": "VisualBrian Studio API corriendo. Frontend no inicializado aún."}
    # Cache-busting: inyecta un versionado en las referencias a CSS/JS para que
    # el navegador siempre descargue la version fresca (evita el bug de "se ve
    # sin CSS" cuando el navegador cachea una version vieja del HTML).
    content = index_path.read_text(encoding="utf-8")
    cache_bust = str(int(index_path.stat().st_mtime))
    content = content.replace("/static/index.css", f"/static/index.css?v={cache_bust}")
    content = content.replace("/static/app.js", f"/static/app.js?v={cache_bust}")
    return Response(
        content=content,
        media_type="text/html",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )

# Nota: Este mount se registrará DESPUÉS de definir los archivos estáticos para no sombrear la ruta "/"
# Pero podemos usar app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/static", StaticFiles(directory="static"), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
