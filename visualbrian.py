import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from asset_manager import AssetManager
from database import ProjectDatabase
from env_utils import setup_environment
from export_engine import ExportIntelligenceEngine, FCPXML18Provider, PremiereXMLProvider
from narrative_engine import NarrativeIntelligenceEngine
from search_engine import SearchIntelligenceEngine
from timeline_engine import TimelineIntelligenceEngine
from visual_engine import VisualIntelligenceEngine
from ai_selection_engine import AISelectionEngine
from providers import build_narrative_engine, build_ai_selection_engine


DEFAULT_PROJECT_ROOT = "projects"
DEFAULT_EXPORT_DIR = "exports"


def slugify(value: str, fallback: str = "visualbrian-project") -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = value.strip("-")
    return value or fallback


@contextmanager
def pushd(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def event_exists(conn, project_id: str, event_type: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM project_journal WHERE project_id = ? AND event_type = ?",
        (project_id, event_type),
    ).fetchone()
    return row is not None


def load_event_payload(conn, project_id: str, event_type: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT payload_json FROM project_journal "
        "WHERE project_id = ? AND event_type = ? "
        "ORDER BY event_id DESC LIMIT 1",
        (project_id, event_type),
    ).fetchone()
    if row is None:
        return None
    return json.loads(row[0])


def ensure_project_metadata(conn, *, project_id: str, name: str, aspect_ratio: str,
                            frame_rate: float, profile: str) -> None:
    row = conn.execute(
        "SELECT 1 FROM project_metadata WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    if row is not None:
        return

    conn.execute(
        "INSERT INTO project_metadata "
        "(project_id, name, aspect_ratio, frame_rate, project_profile) "
        "VALUES (?, ?, ?, ?, ?)",
        (project_id, name, aspect_ratio, frame_rate, profile),
    )
    conn.commit()


def derive_project_name(args) -> str:
    if args.name:
        return args.name
    if args.script:
        return Path(args.script).stem
    idea = (args.idea or "").strip()
    words = re.findall(r"[A-Za-z0-9]+", idea)
    return " ".join(words[:5]) or "VisualBrian Project"


def narrative_block_map(narrative_model: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        block["block_id"]: block
        for block in narrative_model.get("narrative_blocks", [])
    }


def concept_names(block: Dict[str, Any]) -> List[str]:
    names = []
    for concept in block.get("visual_concepts", []):
        name = concept.get("name")
        if name and name not in names:
            names.append(name)
    return names


def build_search_query(block: Dict[str, Any], scene: Dict[str, Any]) -> str:
    concepts = concept_names(block)
    if concepts:
        return " ".join(concepts[:5])

    idea = (
        scene.get("visual_specification", {})
        .get("visual_idea", {})
        .get("description", "")
    )
    words = re.findall(r"[A-Za-z0-9]+", idea or block.get("text_original", ""))
    return " ".join(words[:8]) or block.get("text_original", "")[:80]


def scene_targets_searchable_video(scene: Dict[str, Any]) -> bool:
    resource_type = (
        scene.get("visual_specification", {})
        .get("resource_type_target", "")
    )
    return resource_type == "VIDEO"


def scene_requires_ai_generation(scene: Dict[str, Any]) -> bool:
    """
    Una escena requiere generación IA cuando su resource_type_target no es
    VIDEO de stock (VB-ENG-002): AI_IMAGE_GENERATION, AI_VIDEO_GENERATION,
    GRAPHIC_VECTOR o SCREEN_CAPTURE. El AI Selection Engine (VB-ENG-003)
    es responsable de resolverlas.
    """
    from ai_selection_engine import RESOURCE_TYPE_TO_TASK
    resource_type = (
        scene.get("visual_specification", {})
        .get("resource_type_target", "")
    )
    return resource_type in RESOURCE_TYPE_TO_TASK


async def run_ai_generation_stage(db: ProjectDatabase, project_id: str,
                                  narrative_model: Dict[str, Any],
                                  storyboard_model: Dict[str, Any],
                                  project_dir: Path) -> List[Dict[str, Any]]:
    """
    Etapa de generación IA (VB-ENG-003): resuelve las escenas que no son VIDEO
    de stock (imágenes/videos IA, gráficos vectoriales, capturas de pantalla).
    El motor decide el proveedor y genera el medio físico, registrándolo como
    asset COMPLETED enlazado al bloque vía el evento ResourceSelected.
    """
    engine = build_ai_selection_engine(db, output_dir=str(project_dir / "ai_assets"))
    blocks = narrative_block_map(narrative_model)
    generated_plans: List[Dict[str, Any]] = []

    for scene in storyboard_model.get("scenes", []):
        if not scene_requires_ai_generation(scene):
            continue

        block_id = scene["associated_block_id"]
        block = blocks.get(block_id)
        if not block:
            print(f"[AI Selection] {block_id}: bloque no encontrado; se omitira.")
            continue

        plan = await engine.generate_for_scene(
            project_id=project_id,
            scene=scene,
            narrative_block=block,
        )
        if plan is not None:
            from ai_selection_engine import _plan_to_dict
            generated_plans.append(_plan_to_dict(plan))

    return generated_plans


async def run_search_stage(db: ProjectDatabase, project_id: str,
                           narrative_model: Dict[str, Any],
                           storyboard_model: Dict[str, Any]) -> List[Dict[str, Any]]:
    engine = SearchIntelligenceEngine(db)
    blocks = narrative_block_map(narrative_model)
    selected_assets = []

    for scene in storyboard_model.get("scenes", []):
        block_id = scene["associated_block_id"]
        if not scene_targets_searchable_video(scene):
            print(f"[Search] {block_id}: no requiere video externo; se omitira.")
            continue

        block = blocks.get(block_id)
        if not block:
            print(f"[Search] {block_id}: bloque no encontrado; se omitira.")
            continue

        query = build_search_query(block, scene)
        concepts = concept_names(block)
        duration = float(block.get("duration_seconds") or 0.0)
        handle_before = float(block.get("handle_before", 1.5))
        handle_after = float(block.get("handle_after", 2.0))

        print(f"[Search] {block_id}: query='{query}'")
        selected = await engine.search_and_acquire(
            project_id=project_id,
            block_id=block_id,
            query=query,
            visual_concepts=concepts,
            duration_req=duration,
            handle_before=handle_before,
            handle_after=handle_after,
        )
        selected_assets.append(selected)

    return selected_assets


def provider_for_export(target: str):
    if target == "premiere":
        return PremiereXMLProvider()
    return FCPXML18Provider()


async def run_pipeline(args) -> Dict[str, Any]:
    setup_environment()

    project_name = derive_project_name(args)
    project_id = args.project_id or slugify(project_name)
    project_dir = Path(args.project_dir or Path(DEFAULT_PROJECT_ROOT) / slugify(project_name))
    project_dir = project_dir.resolve()
    db_path = project_dir / "project.db"

    if db_path.exists() and not args.resume:
        raise RuntimeError(
            f"Ya existe un proyecto en '{project_dir}'. Usa --resume o elige otro --project-dir."
        )

    project_dir.mkdir(parents=True, exist_ok=True)

    raw_input: Any
    adapter_id: str
    if args.script:
        raw_input = str(Path(args.script).resolve())
        adapter_id = "SCRIPT"
    else:
        raw_input = args.idea
        adapter_id = "IDEA"

    db = ProjectDatabase(str(db_path))
    db.create_schema()
    conn = db.get_connection()

    try:
        ensure_project_metadata(
            conn,
            project_id=project_id,
            name=project_name,
            aspect_ratio=args.aspect_ratio,
            frame_rate=args.frame_rate,
            profile=args.profile,
        )

        with pushd(project_dir):
            print(f"[VisualBrian] Proyecto: {project_name} ({project_id})")
            print(f"[VisualBrian] Carpeta: {project_dir}")

            narrative_engine = build_narrative_engine(db)
            visual_engine = VisualIntelligenceEngine(db)
            timeline_engine = TimelineIntelligenceEngine(db)

            if event_exists(conn, project_id, "NarrativeProcessingCompleted"):
                payload = load_event_payload(conn, project_id, "NarrativeProcessingCompleted")
                narrative_model = payload["narrative_model"]
                print("[Narrative] Ya existe modelo narrativo; se reutiliza.")
            else:
                narrative_model = await narrative_engine.process(
                    project_id=project_id,
                    raw_input=raw_input,
                    adapter_id=adapter_id,
                    project_profile=args.profile,
                    frame_rate=args.frame_rate,
                    handle_before=args.handle_before,
                    handle_after=args.handle_after,
                )

            if event_exists(conn, project_id, "StoryboardGenerationCompleted"):
                payload = load_event_payload(conn, project_id, "StoryboardGenerationCompleted")
                storyboard_model = payload["storyboard_model"]
                print("[Visual] Ya existe storyboard; se reutiliza.")
            else:
                storyboard_model = await visual_engine.generate(project_id, narrative_model)

            selected_assets: List[Dict[str, Any]] = []
            if args.skip_search:
                print("[Search] Etapa omitida por --skip-search.")
            else:
                selected_assets = await run_search_stage(
                    db, project_id, narrative_model, storyboard_model
                )

            # Etapa de generación IA (VB-ENG-003): resuelve escenas no-VIDEO
            # (imágenes/videos IA, gráficos, capturas) que el Search Engine omite.
            ai_plans: List[Dict[str, Any]] = []
            if args.skip_ai:
                print("[AI Selection] Etapa omitida por --skip-ai.")
            else:
                ai_plans = await run_ai_generation_stage(
                    db, project_id, narrative_model, storyboard_model, project_dir
                )

            if args.skip_download:
                print("[Download] Etapa omitida por --skip-download.")
            else:
                await AssetManager(db).process_pending_assets(start_offset=args.start_offset)

            if event_exists(conn, project_id, "TimelineModelCreated"):
                payload = load_event_payload(conn, project_id, "TimelineModelCreated")
                timeline_model = payload["timeline_model"]
                print("[Timeline] Ya existe timeline; se reutiliza.")
            else:
                timeline_model = await timeline_engine.assemble(
                    project_id,
                    captions_enabled=not args.no_captions,
                )

            export_result = None
            if args.export == "none":
                print("[Export] Etapa omitida por --export none.")
            elif event_exists(conn, project_id, "ExportationCompleted"):
                payload = load_event_payload(conn, project_id, "ExportationCompleted")
                export_result = payload
                print("[Export] Ya existe exportacion; se reutiliza.")
            else:
                export_engine = ExportIntelligenceEngine(
                    db,
                    provider=provider_for_export(args.export),
                )
                export_result = await export_engine.export(
                    project_id,
                    target_os=args.target_os,
                    output_dir=str(project_dir / args.output_dir),
                    captions_enabled=not args.no_captions,
                    omit_spatial=args.omit_spatial,
                )

            summary = {
                "project_id": project_id,
                "project_name": project_name,
                "project_dir": str(project_dir),
                "db_path": str(db_path),
                "narrative_blocks": len(narrative_model.get("narrative_blocks", [])),
                "storyboard_scenes": len(storyboard_model.get("scenes", [])),
                "selected_assets": len(selected_assets),
                "ai_generated": len(ai_plans),
                "timeline_clips": timeline_model.get("clip_count", 0),
                "export": export_result,
            }

            print("[VisualBrian] Pipeline completado.")
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return summary
    finally:
        db.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visualbrian.py",
        description="Orquestador principal de VisualBrian.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="Ejecuta el pipeline completo.")
    input_group = run.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--script", help="Ruta a un guion .txt/.md.")
    input_group.add_argument("--idea", help="Idea corta para expandir en guion.")

    run.add_argument("--name", help="Nombre visible del proyecto.")
    run.add_argument("--project-id", help="ID estable del proyecto en SQLite.")
    run.add_argument("--project-dir", help="Carpeta del proyecto. Por defecto: projects/<name>.")
    run.add_argument("--resume", action="store_true", help="Reutiliza etapas ya completadas.")
    run.add_argument("--profile", default="DOCUMENTARY",
                     choices=["DOCUMENTARY", "GAMER", "TUTORIAL", "CYBERSECURITY"])
    run.add_argument("--aspect-ratio", default="16:9", choices=["16:9", "9:16"])
    run.add_argument("--frame-rate", type=float, default=24.0)
    run.add_argument("--handle-before", type=float, default=1.5)
    run.add_argument("--handle-after", type=float, default=2.0)
    run.add_argument("--skip-search", action="store_true",
                     help="No busca recursos externos; el timeline usara placeholders.")
    run.add_argument("--skip-ai", action="store_true",
                     help="No genera recursos por IA; las escenas no-VIDEO quedaran como placeholders.")
    run.add_argument("--skip-download", action="store_true",
                     help="No descarga assets pendientes.")
    run.add_argument("--start-offset", type=float, default=10.0,
                     help="Segundo inicial para recorte de descargas.")
    run.add_argument("--no-captions", action="store_true",
                     help="Desactiva la pista de subtitulos generada.")
    run.add_argument("--export", default="davinci",
                     choices=["davinci", "premiere", "none"])
    run.add_argument("--target-os", choices=["windows", "macos", "linux"])
    run.add_argument("--output-dir", default=DEFAULT_EXPORT_DIR)
    run.add_argument("--omit-spatial", action="store_true",
                     help="Omite transforms espaciales nativos en exportacion.")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            asyncio.run(run_pipeline(args))
        return 0
    except (ValueError, RuntimeError, sqlite3.Error) as exc:
        print(f"[VisualBrian] Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
