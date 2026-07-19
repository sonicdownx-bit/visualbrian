"""
Pruebas de integracion del AI Selection Engine (VB-ENG-003).

Valida la formula de utilidad U(p,t), el arbol de decision, las tres reglas
de negocio (presupuesto, formato, privacidad), la generacion E2E de assets
y la idempotencia. Usa el mismo patron de runner propio que los demas
test_*_engine.py.
"""
import asyncio
import json
import os
import sys

from database import ProjectDatabase
from ai_selection_engine import (
    AISelectionEngine,
    AIProvider,
    AISelectionRequest,
    AICapability,
    AIGenerationResult,
    DeterministicImageProvider,
    DeterministicVideoProvider,
    DEFAULT_BUDGET_LIMIT_USD,
    PRIVACY_STRICT,
    TASK_TEXT_TO_IMAGE,
    TASK_TEXT_TO_VIDEO,
)


# =============================================================================
# Helpers compartidos (mismo patron que test_visual_engine.py)
# =============================================================================

def _clean_db(db_path: str) -> None:
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
            for ext in ["-shm", "-wal"]:
                if os.path.exists(db_path + ext):
                    os.remove(db_path + ext)
        except Exception as e:
            print(f"Error al limpiar base de datos: {e}")


def _setup_project(db_path: str, project_id: str, *,
                   profile: str = "DOCUMENTARY",
                   privacy: str = "LOCAL_ONLY",
                   aspect_ratio: str = "16:9"):
    _clean_db(db_path)
    db = ProjectDatabase(db_path)
    db.create_schema()
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO project_metadata "
        "(project_id, name, project_profile, privacy_mode, aspect_ratio) "
        "VALUES (?, ?, ?, ?, ?)",
        (project_id, "Prueba AI", profile, privacy, aspect_ratio),
    )
    conn.commit()
    return db, conn


def _ai_image_scene(block_id: str = "proj_ai:NB-001",
                    palette=None) -> dict:
    """Construye una escena AI_IMAGE_GENERATION (la que el Visual Engine emite
    para bloques abstractos/historicos)."""
    return {
        "scene_id": "SCN-0001",
        "associated_block_id": block_id,
        "index": 1,
        "timing": {"start_seconds": 0.0, "end_seconds": 3.5, "nominal_duration": 3.5},
        "visual_specification": {
            "resource_type_target": "AI_IMAGE_GENERATION",
            "aesthetic_profile": "SYMBOLIC_MINIMALISM",
            "visual_context": {
                "shot_size": "CLOSE_UP",
                "lighting": "LOW_KEY_NEON",
                "dominant_color_palette": palette or ["#0F172A", "#00F0FF"],
            },
            "visual_idea": {
                "idea_id": "VI-001",
                "description": "Mota de polvo suspendida en un rayo de luz, minimalista",
                "visual_complexity": 3,
                "pacing_speed": "FAST",
            },
        },
    }


def _narrative_block(block_id: str = "proj_ai:NB-001") -> dict:
    return {
        "block_id": block_id,
        "index": 1,
        "text_original": "El vacio existencial de la nada representado visualmente.",
        "time_range": {"start_seconds": 0.0, "end_seconds": 3.5},
        "intent": "EXPLANATION",
        "pacing": "FAST",
        "emotion_weights": {"neutral": 1.0},
        "visual_concepts": [
            {"concept_id": "VC-001", "name": "vacio", "abstraction": "SYMBOLIC", "importance": 5}
        ],
    }


# Proveedor externo de prueba (API simulada, alta calidad pero con costo)
class _FakeExternalImageProvider(AIProvider):
    @property
    def provider_id(self) -> str:
        return "FAKE_EXTERNAL_FLUX_PRO"

    def capabilities(self) -> AICapability:
        return AICapability(
            task_types={TASK_TEXT_TO_IMAGE},
            is_local=False,
            gpu_required=False,
            supports_vertical_native=True,
            quality=92.0,
            cost=35.0,
            latency=8.0,
            compliance=60.0,
        )

    async def generate(self, request: AISelectionRequest) -> AIGenerationResult:
        # Simula una generacion externa: escribe un archivo de 1 byte (no PNG real,
        # alcanza para validar el registro del asset y el costo).
        path = os.path.join("test_ai_tmp", f"ext_{request.task_id}.png")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"\x89PNG-fake")
        return AIGenerationResult(
            file_path=path,
            resource_type="IMAGE",
            duration_seconds=None,
            resolution_width=1920,
            resolution_height=1080,
            license_type="CC_BY",
            cost_usd=0.035,
            mime="image/png",
        )


# Proveedor externo SIN soporte vertical nativo (para probar la Regla 2)
class _FakeNoVerticalProvider(AIProvider):
    @property
    def provider_id(self) -> str:
        return "FAKE_NO_VERTICAL"

    def capabilities(self) -> AICapability:
        return AICapability(
            task_types={TASK_TEXT_TO_IMAGE},
            is_local=False,
            gpu_required=False,
            supports_vertical_native=False,  # incompatible con 9:16
            quality=95.0,
            cost=20.0,
            latency=5.0,
            compliance=70.0,
        )

    async def generate(self, request: AISelectionRequest) -> AIGenerationResult:
        return AIGenerationResult(
            file_path="test_ai_tmp/fake.png",
            resource_type="IMAGE",
            duration_seconds=None,
            resolution_width=1920,
            resolution_height=1080,
            license_type="CC_BY",
            cost_usd=0.02,
        )


async def run_tests():
    db_path = "test_ai_selection_project.db"
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    # ==================================================================
    # PRUEBA 1: Formula de utilidad U(p,t) por perfil
    # ==================================================================
    print("\n--- PRUEBA 1: Formula de utilidad U(p,t) por perfil ---")
    local_cap = DeterministicImageProvider().capabilities()
    ext_cap = _FakeExternalImageProvider().capabilities()

    u_local_doc = AISelectionEngine.utility(local_cap, (0.40, 0.10, 0.10, 0.40))
    u_ext_doc = AISelectionEngine.utility(ext_cap, (0.40, 0.10, 0.10, 0.40))
    # En DOCUMENTARY (prioriza calidad+compliance) el externo de alta calidad gana
    assert u_ext_doc > u_local_doc, (
        f"En DOCUMENTARY el externo deberia ganar: ext={u_ext_doc} > local={u_local_doc}"
    )

    u_local_short = AISelectionEngine.utility(local_cap, (0.20, 0.30, 0.40, 0.10))
    u_ext_short = AISelectionEngine.utility(ext_cap, (0.20, 0.30, 0.40, 0.10))
    # En SHORT_FORMAT (prioriza latencia+costo) el local gratuito gana
    assert u_local_short > u_ext_short, (
        f"En SHORT_FORMAT el local deberia ganar: local={u_local_short} > ext={u_ext_short}"
    )
    print(f"  DOCUMENTARY: local={u_local_doc:.2f} externo={u_ext_doc:.2f} (gana externo)")
    print(f"  SHORT_FORMAT: local={u_local_short:.2f} externo={u_ext_short:.2f} (gana local)")
    print("  Prueba 1 EXITOSA.")

    # ==================================================================
    # PRUEBA 2: Arbol de decision (seleccion por mayor utilidad)
    # ==================================================================
    print("\n--- PRUEBA 2: Arbol de decision ---")
    project_id = "proj_ai_decision"
    db, conn = _setup_project(db_path, project_id, profile="DOCUMENTARY")
    try:
        engine = AISelectionEngine(db, providers=[
            DeterministicImageProvider(output_dir="test_ai_tmp"),
            _FakeExternalImageProvider(),
        ])
        scene = _ai_image_scene()
        block = _narrative_block()

        plan = await engine.generate_for_scene(
            project_id=project_id,
            scene=scene,
            narrative_block=block,
        )
        assert plan is not None, "El plan no deberia ser None para una escena AI."
        # En DOCUMENTARY con GPU disponible, el externo de mayor utilidad gana
        assert plan.selected_provider_id == "FAKE_EXTERNAL_FLUX_PRO", (
            f"Se esperaba FAKE_EXTERNAL_FLUX_PRO, fue {plan.selected_provider_id}"
        )
        assert plan.execution_mode == "EXTERNAL_API"
        print(f"  Proveedor seleccionado: {plan.selected_provider_id} "
              f"(U={plan.estimated_metrics['predicted_utility_score']})")
        print("  Prueba 2 EXITOSA.")
    finally:
        conn.close()
        db.close()
        _clean_db(db_path)

    # ==================================================================
    # PRUEBA 3: Regla 3 (Privacy) excluye externos -> local
    # ==================================================================
    print("\n--- PRUEBA 3: Privacy estricto fuerza proveedor local ---")
    project_id = "proj_ai_privacy"
    db, conn = _setup_project(db_path, project_id, privacy=PRIVACY_STRICT)
    try:
        engine = AISelectionEngine(db, providers=[
            DeterministicImageProvider(output_dir="test_ai_tmp"),
            _FakeExternalImageProvider(),
        ])
        plan = await engine.generate_for_scene(
            project_id=project_id,
            scene=_ai_image_scene(),
            narrative_block=_narrative_block(),
        )
        assert plan.selected_provider_id == "LOCAL_DETERMINISTIC_IMAGE", (
            f"En PRIVACY_STRICT debe seleccionarse el local, fue {plan.selected_provider_id}"
        )
        assert plan.execution_mode == "LOCAL_INFERENCE"
        # La advertencia de privacidad debe estar presente
        assert any("PRIVACY_STRICT" in w for w in plan.warnings), \
            "Falta la advertencia de privacidad."
        print(f"  Proveedor: {plan.selected_provider_id} (externo excluido por privacidad)")
        print("  Prueba 3 EXITOSA.")
    finally:
        conn.close()
        db.close()
        _clean_db(db_path)

    # ==================================================================
    # PRUEBA 4: Regla 1 (Presupuesto) bloquea externos al exceder tope
    # ==================================================================
    print("\n--- PRUEBA 4: Invariante de presupuesto bloquea externos ---")
    project_id = "proj_ai_budget"
    db, conn = _setup_project(db_path, project_id)
    try:
        engine = AISelectionEngine(db, providers=[
            DeterministicImageProvider(output_dir="test_ai_tmp"),
            _FakeExternalImageProvider(),
        ])
        # Forzar tope en 0: el acumulado (0.0) ya lo excede => solo locales
        plan = await engine.generate_for_scene(
            project_id=project_id,
            scene=_ai_image_scene(),
            narrative_block=_narrative_block(),
            budget_limit_usd=0.0,
        )
        assert plan.selected_provider_id == "LOCAL_DETERMINISTIC_IMAGE", (
            f"Con presupuesto excedido debe usar local, fue {plan.selected_provider_id}"
        )
        assert any("Presupuesto excedido" in w for w in plan.warnings), \
            "Falta la advertencia de presupuesto."
        print(f"  Proveedor: {plan.selected_provider_id} (externo bloqueado por presupuesto)")
        print("  Prueba 4 EXITOSA.")
    finally:
        conn.close()
        db.close()
        _clean_db(db_path)

    # ==================================================================
    # PRUEBA 5: Regla 2 (Formato 9:16) exige render vertical nativo
    # ==================================================================
    print("\n--- PRUEBA 5: Sincronizacion de formato 9:16 ---")
    project_id = "proj_ai_vertical"
    db, conn = _setup_project(db_path, project_id, aspect_ratio="9:16")
    try:
        engine = AISelectionEngine(db, providers=[
            # El proveedor de mayor calidad NO soporta vertical nativo
            _FakeNoVerticalProvider(),
            # El local determinista SI lo soporta
            DeterministicImageProvider(output_dir="test_ai_tmp"),
        ])
        plan = await engine.generate_for_scene(
            project_id=project_id,
            scene=_ai_image_scene(),
            narrative_block=_narrative_block(),
        )
        assert plan.selected_provider_id == "LOCAL_DETERMINISTIC_IMAGE", (
            f"En 9:16 debe usarse el que soporta vertical, fue {plan.selected_provider_id}"
        )
        # El resultado debe ser vertical (1080x1920)
        assert plan.generation_result.resolution_width == 1080
        assert plan.generation_result.resolution_height == 1920
        print(f"  Proveedor: {plan.selected_provider_id} "
              f"({plan.generation_result.resolution_width}x"
              f"{plan.generation_result.resolution_height} vertical)")
        print("  Prueba 5 EXITOSA.")
    finally:
        conn.close()
        db.close()
        _clean_db(db_path)

    # ==================================================================
    # PRUEBA 6: E2E asset COMPLETED + evento ResourceSelected + PNG en disco
    # ==================================================================
    print("\n--- PRUEBA 6: Generacion E2E y persistencia ---")
    project_id = "proj_ai_e2e"
    db, conn = _setup_project(db_path, project_id)
    try:
        engine = AISelectionEngine(db, providers=[
            DeterministicImageProvider(output_dir="test_ai_tmp"),
        ])
        plan = await engine.generate_for_scene(
            project_id=project_id,
            scene=_ai_image_scene(),
            narrative_block=_narrative_block(),
        )

        # (a) El asset debe estar en la tabla con download_status COMPLETED
        rows = conn.execute(
            "SELECT asset_id, download_status, resource_type, resolution_width "
            "FROM assets WHERE asset_id LIKE 'AI:%'"
        ).fetchall()
        assert len(rows) == 1, f"Deberia haber 1 asset AI, hay {len(rows)}"
        asset_id, status, rtype, rwidth = rows[0]
        assert status == "COMPLETED", f"El asset debe quedar COMPLETED, esta {status}"
        assert rtype == "IMAGE"
        assert rwidth == 1920

        # (b) El archivo PNG fisico debe existir en disco
        assert not plan.generation_result.degraded, "No deberia haber degradado."
        assert os.path.exists(plan.generation_result.file_path), \
            f"El PNG no existe: {plan.generation_result.file_path}"

        # (c) Eventos de dominio publicados
        ev_rows = conn.execute(
            "SELECT event_type FROM project_journal WHERE project_id = ? "
            "ORDER BY event_id",
            (project_id,),
        ).fetchall()
        event_types = [r[0] for r in ev_rows]
        for expected in ["AISelectionStarted", "AIProviderSelected",
                         "AIGenerationCompleted", "ResourceSelected"]:
            assert expected in event_types, f"Falta el evento {expected}"

        # (d) El ResourceSelected enlaza el asset al bloque
        rs = conn.execute(
            "SELECT payload_json FROM project_journal "
            "WHERE project_id = ? AND event_type = 'ResourceSelected'",
            (project_id,),
        ).fetchone()
        payload = json.loads(rs[0])
        assert payload["block_id"] == "proj_ai:NB-001"
        assert payload["asset_id"] == asset_id
        assert payload["source"] == "AI"
        print(f"  Asset: {asset_id} ({status}, {rwidth}px)")
        print(f"  PNG en disco: {plan.generation_result.file_path}")
        print(f"  Eventos: {', '.join(event_types)}")
        print("  Prueba 6 EXITOSA.")
    finally:
        conn.close()
        db.close()
        _clean_db(db_path)

    # ==================================================================
    # PRUEBA 7: Idempotencia (no regenera si ya hay ResourceSelected AI)
    # ==================================================================
    print("\n--- PRUEBA 7: Idempotencia ---")
    project_id = "proj_ai_idem"
    db, conn = _setup_project(db_path, project_id)
    try:
        engine = AISelectionEngine(db, providers=[
            DeterministicImageProvider(output_dir="test_ai_tmp"),
        ])
        first = await engine.generate_for_scene(
            project_id=project_id,
            scene=_ai_image_scene(),
            narrative_block=_narrative_block(),
        )
        # Contar assets y eventos antes de la segunda llamada
        assets_before = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        rs_before = conn.execute(
            "SELECT COUNT(*) FROM project_journal WHERE event_type='ResourceSelected'"
        ).fetchone()[0]

        second = await engine.generate_for_scene(
            project_id=project_id,
            scene=_ai_image_scene(),
            narrative_block=_narrative_block(),
        )
        # La segunda llamada debe detectar el cache y no crear nuevo asset/evento
        assets_after = conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        rs_after = conn.execute(
            "SELECT COUNT(*) FROM project_journal WHERE event_type='ResourceSelected'"
        ).fetchone()[0]
        assert assets_after == assets_before, "Se creo un asset duplicado."
        assert rs_after == rs_before, "Se publico un ResourceSelected duplicado."
        assert second.execution_mode == "CACHED"
        print(f"  Assets: {assets_before} -> {assets_after} (sin duplicacion)")
        print(f"  ResourceSelected: {rs_before} -> {rs_after} (sin duplicacion)")
        print("  Prueba 7 EXITOSA.")
    finally:
        conn.close()
        db.close()
        _clean_db(db_path)

    # ==================================================================
    # PRUEBA 8: Escena VIDEO no requiere IA (retorna None)
    # ==================================================================
    print("\n--- PRUEBA 8: Escena VIDEO no se enruta a IA ---")
    project_id = "proj_ai_skipvideo"
    db, conn = _setup_project(db_path, project_id)
    try:
        engine = AISelectionEngine(db, providers=[
            DeterministicImageProvider(output_dir="test_ai_tmp"),
        ])
        video_scene = _ai_image_scene()
        video_scene["visual_specification"]["resource_type_target"] = "VIDEO"
        plan = await engine.generate_for_scene(
            project_id=project_id,
            scene=video_scene,
            narrative_block=_narrative_block(),
        )
        assert plan is None, "Una escena VIDEO no debe generar recurso IA."
        # No debe haberse creado ningun asset AI
        ai_assets = conn.execute(
            "SELECT COUNT(*) FROM assets WHERE provider_id LIKE 'LOCAL_DETERMINISTIC%'"
        ).fetchone()[0]
        assert ai_assets == 0
        print("  Escena VIDEO correctamente ignorada por el motor de IA.")
        print("  Prueba 8 EXITOSA.")
    finally:
        conn.close()
        db.close()
        _clean_db(db_path)

    # Limpieza de temporales
    import shutil
    if os.path.exists("test_ai_tmp"):
        shutil.rmtree("test_ai_tmp", ignore_errors=True)

    print("\n" + "=" * 60)
    print("Todas las validaciones del AI Selection Engine pasaron!")
    print("=" * 60)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    asyncio.run(run_tests())


if __name__ == "__main__":
    main()
