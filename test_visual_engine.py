"""
Pruebas de integracion del Visual Intelligence Engine (VB-ENG-002).

Valida la transformacion Narrative Model -> Storyboard Model, invariantes de
tiempo, eventos de dominio y casos de borde definidos en el documento.
"""
import asyncio
import os
import sys

from database import ProjectDatabase
from narrative_engine import NarrativeIntelligenceEngine
from visual_engine import VisualIntelligenceEngine


def _clean_db(db_path: str) -> None:
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
            for ext in ["-shm", "-wal"]:
                if os.path.exists(db_path + ext):
                    os.remove(db_path + ext)
        except Exception as e:
            print(f"Error al limpiar base de datos: {e}")


def _insert_project(cursor, conn, project_id: str, name: str,
                    profile: str = "DOCUMENTARY") -> None:
    cursor.execute(
        "INSERT INTO project_metadata (project_id, name, project_profile) "
        "VALUES (?, ?, ?);",
        (project_id, name, profile),
    )
    conn.commit()


def _manual_narrative_model(project_id: str, *, global_tone: str = "NEUTRAL",
                            global_genre: str = "DOCUMENTARY_EXPOSURE",
                            project_profile: str = "DOCUMENTARY",
                            intent: str = "NARRATION",
                            pacing: str = "MEDIUM",
                            emotion: str = "neutral",
                            text: str = "El concepto central necesita una imagen.",
                            concepts=None):
    if concepts is None:
        concepts = [
            {
                "concept_id": "VC-ABSTRACT",
                "name": "vacio existencial",
                "abstraction": "SYMBOLIC",
                "importance": 5,
            }
        ]

    return {
        "project_id": project_id,
        "narrative_version": "1.0",
        "global_metadata": {
            "detected_language": "es",
            "global_tone": global_tone,
            "global_genre": global_genre,
            "target_audience": "ADULT_18_35",
            "estimated_total_pacing": pacing,
            "project_profile": project_profile,
        },
        "frame_rate": 24.0,
        "narrative_blocks": [
            {
                "block_id": f"{project_id}:NB-001",
                "index": 1,
                "text_original": text,
                "time_range": {
                    "start_seconds": 0.0,
                    "end_seconds": 3.5,
                },
                "intent": intent,
                "pacing": pacing,
                "emotion_weights": {emotion: 1.0},
                "visual_concepts": concepts,
            }
        ],
    }


async def run_tests():
    db_path = "test_visual_project.db"
    _clean_db(db_path)

    print("Inicializando base de datos para pruebas del Visual Engine...")
    db = ProjectDatabase(db_path)
    db.create_schema()
    conn = db.get_connection()
    cursor = conn.cursor()

    narrative_engine = NarrativeIntelligenceEngine(db)
    visual_engine = VisualIntelligenceEngine(db)

    # ==================================================================
    # PRUEBA 1 - E2E Narrative Model -> Storyboard Model
    # ==================================================================
    print("\n--- PRUEBA 1: Generacion E2E de Storyboard Model ---")
    project_id = "proj_visual_e2e"
    _insert_project(cursor, conn, project_id, "Prueba Visual E2E", "CYBERSECURITY")

    script = (
        "Sabias que un atacante puede abrir tu sesion en segundos? "
        "El acceso fisico a la computadora expone contrasenas y documentos. "
        "Por eso conviene proteger el equipo antes de dejarlo solo."
    )
    narrative_model = await narrative_engine.process(
        project_id=project_id,
        raw_input=script,
        adapter_id="SCRIPT",
        project_profile="CYBERSECURITY",
    )

    storyboard = await visual_engine.generate(project_id, narrative_model)
    scenes = storyboard["scenes"]
    blocks = narrative_model["narrative_blocks"]

    assert storyboard["project_id"] == project_id
    assert storyboard["storyboard_version"] == "1.0"
    assert len(scenes) == len(blocks), "Debe existir una escena por bloque."

    for scene, block in zip(scenes, blocks):
        assert scene["associated_block_id"] == block["block_id"]
        assert scene["timing"]["start_seconds"] == block["time_range"]["start_seconds"]
        assert scene["timing"]["end_seconds"] == block["time_range"]["end_seconds"]
        assert isinstance(
            scene["visual_specification"]["resource_type_target"], str
        )

    first_spec = scenes[0]["visual_specification"]
    assert first_spec["aesthetic_profile"] == "TECH_CYBERPUNK"
    print(f"  Escenas generadas: {len(scenes)}")
    print(f"  Primera escena: {scenes[0]['scene_id']} -> "
          f"{first_spec['resource_type_target']} / {first_spec['aesthetic_profile']}")

    cursor.execute(
        "SELECT event_type FROM project_journal WHERE project_id = ? "
        "AND event_type IN ('StoryboardGenerationStarted', 'VisualIdeasComposed', "
        "'StoryboardGenerationCompleted')",
        (project_id,),
    )
    events = {r[0] for r in cursor.fetchall()}
    expected_events = {
        "StoryboardGenerationStarted",
        "VisualIdeasComposed",
        "StoryboardGenerationCompleted",
    }
    assert expected_events.issubset(events), \
        f"Faltan eventos del Visual Engine: {expected_events - events}"
    print("  Eventos de dominio del Visual Engine presentes.")

    # Idempotencia: no generar storyboard dos veces para el mismo proyecto.
    try:
        await visual_engine.generate(project_id, narrative_model)
        print("Error: se permitio regenerar un Storyboard completado.")
        sys.exit(1)
    except ValueError as e:
        print(f"  Idempotencia OK: {e}")

    # ==================================================================
    # PRUEBA 2 - Texto altamente abstracto => AI_IMAGE_GENERATION
    # ==================================================================
    print("\n--- PRUEBA 2: Caso abstracto => AI_IMAGE_GENERATION ---")
    abstract_project = "proj_visual_abstract"
    _insert_project(cursor, conn, abstract_project, "Prueba Abstracta", "DOCUMENTARY")
    abstract_model = _manual_narrative_model(
        abstract_project,
        text="El vacio existencial de la nada se abre en silencio.",
        concepts=[
            {
                "concept_id": "VC-VOID",
                "name": "vacio existencial",
                "abstraction": "SYMBOLIC",
                "importance": 5,
            },
            {
                "concept_id": "VC-NADA",
                "name": "nada",
                "abstraction": "SYMBOLIC",
                "importance": 4,
            },
        ],
    )
    abstract_storyboard = await visual_engine.generate(abstract_project, abstract_model)
    resource_type = abstract_storyboard["scenes"][0]["visual_specification"][
        "resource_type_target"
    ]
    assert resource_type == "AI_IMAGE_GENERATION"
    print(f"  Tipo asignado: {resource_type}")

    # ==================================================================
    # PRUEBA 3 - Consistencia estetica documental
    # ==================================================================
    print("\n--- PRUEBA 3: Consistencia estetica documental ---")
    doc_project = "proj_visual_doc_style"
    _insert_project(cursor, conn, doc_project, "Prueba Estilo Documental", "DOCUMENTARY")
    doc_model = _manual_narrative_model(
        doc_project,
        global_tone="CURIOSITY",
        intent="REVELATION_ALERT",
        pacing="FAST",
        emotion="alarm",
        text="Una alerta historica aparece en el archivo principal.",
        concepts=[
            {
                "concept_id": "VC-ALERT",
                "name": "alerta",
                "abstraction": "CONCRETE",
                "importance": 5,
            }
        ],
    )
    doc_storyboard = await visual_engine.generate(doc_project, doc_model)
    doc_spec = doc_storyboard["scenes"][0]["visual_specification"]
    context = doc_spec["visual_context"]
    assert doc_spec["aesthetic_profile"] == "DOCUMENTARY_ARCHIVAL"
    assert context["lighting"] == "SOFT_NATURAL"
    assert context["camera_movement"] == "SLOW_PAN"
    print("  Estilo intenso recalculado a DOCUMENTARY_ARCHIVAL / SOFT_NATURAL.")

    db.close()
    print("\nTodas las validaciones del Visual Intelligence Engine pasaron.")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    asyncio.run(run_tests())


if __name__ == "__main__":
    main()
