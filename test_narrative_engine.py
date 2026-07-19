"""
Pruebas de integración del Narrative Intelligence Engine (VB-ENG-001).

Sigue el mismo patrón que test_search_engine.py: script ejecutable con
asyncio.run, limpieza de la base de datos (-shm/-wal), aserciones sobre filas
y eventos del diario, y comprobación de invariantes mediante excepciones.
"""
import asyncio
import json
import os
import sys

from database import ProjectDatabase
from narrative_engine import (
    NarrativeIntelligenceEngine,
    ScriptAdapter,
    IdeaAdapter,
)


def _clean_db(db_path: str) -> None:
    """Elimina la base de datos previa y sus archivos WAL sidecar."""
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
            for ext in ['-shm', '-wal']:
                if os.path.exists(db_path + ext):
                    os.remove(db_path + ext)
        except Exception as e:
            print(f"Error al limpiar base de datos: {e}")


async def run_tests():
    db_path = "test_narrative_project.db"
    _clean_db(db_path)

    print("Inicializando base de datos para pruebas del Narrative Engine...")
    db = ProjectDatabase(db_path)
    db.create_schema()
    conn = db.get_connection()
    cursor = conn.cursor()

    project_id = "proj_narrative_test"

    # Proyecto semilla (mismo patrón mínimo que test_search_engine.py)
    cursor.execute(
        "INSERT INTO project_metadata (project_id, name, project_profile) "
        "VALUES (?, 'Prueba Narrative Engine', 'CYBERSECURITY');",
        (project_id,),
    )
    conn.commit()

    engine = NarrativeIntelligenceEngine(db)

    # ==================================================================
    # PRUEBA 1 — E2E normal (Script) y verificación de persistencia
    # ==================================================================
    print("\n--- PRUEBA 1: Procesamiento E2E de un guion (ScriptAdapter) ---")
    guion = (
        "¿Sabías que cualquier persona con acceso físico a tu computadora puede "
        "ver todas tus contraseñas guardadas en menos de diez segundos? "
        "Un atacante podría tomar el control del dispositivo rápidamente. "
        "Por eso conviene proteger el acceso con una buena contraseña maestra."
    )

    model = await engine.process(
        project_id=project_id,
        raw_input=guion,
        adapter_id="SCRIPT",
        project_profile="CYBERSECURITY",
    )

    print(f"  Bloques generados: {len(model['narrative_blocks'])}")
    print(f"  Tono global: {model['global_metadata']['global_tone']}")
    print(f"  Género global: {model['global_metadata']['global_genre']}")
    for b in model['narrative_blocks']:
        print(f"    - {b['block_id']} [{b['intent']}/{b['pacing']}] "
              f"t={b['time_range']['start_seconds']}-{b['time_range']['end_seconds']}s "
              f"conceptos={len(b['visual_concepts'])}")

    # Aserciones E2E
    assert isinstance(model, dict), "El modelo debe ser un diccionario."
    assert model['project_id'] == project_id
    assert model['narrative_version'] == '1.0'
    assert len(model['narrative_blocks']) >= 1, "Debe generar al menos 1 bloque."
    assert 'global_metadata' in model
    assert 'detected_language' in model['global_metadata']

    # Verificar persistencia en narrative_blocks
    cursor.execute(
        "SELECT block_id, block_index, intent, pacing, duration_seconds "
        "FROM narrative_blocks WHERE project_id = ? ORDER BY block_index",
        (project_id,),
    )
    rows = cursor.fetchall()
    assert len(rows) == len(model['narrative_blocks']), \
        "El número de filas en narrative_blocks debe coincidir con el modelo."
    print(f"  Verificación en DB: {len(rows)} bloque(s) persistido(s).")

    # Verificar evento NarrativeProcessingCompleted en el diario
    cursor.execute(
        "SELECT payload_json FROM project_journal "
        "WHERE project_id = ? AND event_type = 'NarrativeProcessingCompleted'",
        (project_id,),
    )
    journal_row = cursor.fetchone()
    assert journal_row is not None, \
        "Debe existir el evento 'NarrativeProcessingCompleted' en el diario."
    payload = json.loads(journal_row[0])
    assert 'narrative_model' in payload, \
        "El evento debe transportar el Narrative Model completo."
    assert payload['persisted'] is True
    print("  Verificación en DB: evento 'NarrativeProcessingCompleted' presente.")

    # Verificar que se publicaron los 4 eventos de dominio
    cursor.execute(
        "SELECT event_type FROM project_journal WHERE project_id = ? "
        "AND event_type IN ('NarrativeNormalized','NarrativeStructured',"
        "'VisualConceptsExtracted','NarrativeProcessingCompleted')",
        (project_id,),
    )
    events = {r[0] for r in cursor.fetchall()}
    expected_events = {'NarrativeNormalized', 'NarrativeStructured',
                       'VisualConceptsExtracted', 'NarrativeProcessingCompleted'}
    assert expected_events.issubset(events), \
        f"Faltan eventos. Esperados {expected_events}, obtenidos {events}."
    print("  Verificación en DB: los 4 eventos de dominio fueron publicados.")

    # Regla 1 (Integridad Temporal): sin gaps ni solapes
    blocks = model['narrative_blocks']
    prev_end = 0.0
    for b in blocks:
        assert abs(b['time_range']['start_seconds'] - prev_end) < 1e-6, \
            "Regla 1: gap/solape temporal entre bloques consecutivos."
        assert b['time_range']['end_seconds'] > b['time_range']['start_seconds'], \
            "Regla 1: duración de bloque no positiva."
        prev_end = b['time_range']['end_seconds']
    print("  Regla 1 (Integridad Temporal): OK — sin gaps ni solapes.")

    print("Prueba 1 EXITOSA.")

    # ==================================================================
    # PRUEBA 2 — Guion vacío / ambiguo (<5 palabras con significado)
    # ==================================================================
    print("\n--- PRUEBA 2: Caso de borde — Guion vacío/ambiguo ---")
    project_id_2 = "proj_empty_test"
    cursor.execute(
        "INSERT INTO project_metadata (project_id, name, project_profile) "
        "VALUES (?, 'Prueba Guion Vacío', 'TUTORIAL');",
        (project_id_2,),
    )
    conn.commit()

    try:
        await engine.process(
            project_id=project_id_2,
            raw_input="   el y de la con   ",  # solo conectores
            adapter_id="SCRIPT",
        )
        print("Error: La Prueba 2 falló. Se permitió un guion sin significado.")
        sys.exit(1)
    except ValueError as e:
        print(f"  Prueba 2 EXITOSA (guion rechazado): {e}")

    # Verificar que se publicó el evento de error de dominio
    cursor.execute(
        "SELECT 1 FROM project_journal "
        "WHERE project_id = ? AND event_type = 'NarrativeInvalidError'",
        (project_id_2,),
    )
    assert cursor.fetchone() is not None, \
        "Debe existir el evento 'NarrativeInvalidError' en el diario."
    print("  Verificación en DB: evento 'NarrativeInvalidError' registrado.")

    # ==================================================================
    # PRUEBA 3 — Segmentación: temas distintos => varios bloques
    # ==================================================================
    print("\n--- PRUEBA 3: Segmentación por deriva semántica ---")
    project_id_3 = "proj_segment_test"
    cursor.execute(
        "INSERT INTO project_metadata (project_id, name, project_profile) "
        "VALUES (?, 'Prueba Segmentación', 'DOCUMENTARY');",
        (project_id_3,),
    )
    conn.commit()

    # Dos temas MUY distintos (ciberseguridad vs. cocina) deben producir >=2 bloques
    guion_mixto = (
        "Un atacante malicioso tomó el control de la computadora de la víctima. "
        "El acceso no autorizado expuso todas las contraseñas guardadas en segundos. "
        "Por otro lado, receta de paella valenciana con azafrán y mariscos frescos. "
        "Cocinar arroz a fuego lento durante veinte minutos sirve el plato perfecto."
    )
    model_mix = await engine.process(
        project_id=project_id_3,
        raw_input=guion_mixto,
        adapter_id="SCRIPT",
        project_profile="DOCUMENTARY",
    )
    n_blocks_mix = len(model_mix['narrative_blocks'])
    print(f"  Bloques generados para texto multi-tema: {n_blocks_mix}")
    assert n_blocks_mix >= 2, \
        f"La segmentación debe producir >=2 bloques para temas distintos, salió {n_blocks_mix}."
    print("  Prueba 3 EXITOSA (la deriva semántica separó los temas).")

    # ==================================================================
    # PRUEBA 4 — Regla 2 (Consistencia de ID): índices secuenciales
    # ==================================================================
    print("\n--- PRUEBA 4: Regla 2 — Índices secuenciales en DB ---")
    cursor.execute(
        "SELECT block_index FROM narrative_blocks WHERE project_id = ? "
        "ORDER BY block_index",
        (project_id_3,),
    )
    indices = [r[0] for r in cursor.fetchall()]
    expected_idx = list(range(len(indices)))
    assert indices == expected_idx, \
        f"Los block_index {indices} no son secuenciales desde 0."
    # Verificar también los block_id del modelo (NB-001, NB-002, ...)
    block_ids = [b['block_id'] for b in model_mix['narrative_blocks']]
    expected_ids = [
        f"{project_id_3}:NB-{i:03d}" for i in range(1, len(block_ids) + 1)
    ]
    assert block_ids == expected_ids, \
        f"Los block_id {block_ids} no son unicos y correlativos por proyecto."
    print(f"  Indices en DB: {indices} | IDs en modelo: {block_ids}")
    print("  Prueba 4 EXITOSA (secuencia correlativa sin huecos).")

    # ==================================================================
    # PRUEBA 5 — Regla 3 (Anclaje de Conceptos): integridad referencial
    # ==================================================================
    print("\n--- PRUEBA 5: Regla 3 — Anclaje de Conceptos (integridad N:N) ---")
    # Todo concept_id de block_concepts debe existir en visual_concepts
    cursor.execute(
        "SELECT COUNT(*) FROM block_concepts bc "
        "WHERE NOT EXISTS (SELECT 1 FROM visual_concepts vc "
        "                  WHERE vc.concept_id = bc.concept_id)"
    )
    orphan_concepts = cursor.fetchone()[0]
    assert orphan_concepts == 0, \
        f"Hay {orphan_concepts} concepto(s) huérfanos (sin entrada en visual_concepts)."

    # Todo concept_id de block_concepts debe referenciar un bloque existente
    cursor.execute(
        "SELECT COUNT(*) FROM block_concepts bc "
        "WHERE NOT EXISTS (SELECT 1 FROM narrative_blocks nb "
        "                  WHERE nb.block_id = bc.block_id)"
    )
    orphan_blocks = cursor.fetchone()[0]
    assert orphan_blocks == 0, \
        f"Hay {orphan_blocks} anclaje(s) a bloques inexistentes."

    # Recuento real de anclajes del proyecto de la prueba 3
    cursor.execute(
        "SELECT COUNT(*) FROM block_concepts bc "
        "JOIN narrative_blocks nb ON nb.block_id = bc.block_id "
        "WHERE nb.project_id = ?",
        (project_id_3,),
    )
    anchor_count = cursor.fetchone()[0]
    assert anchor_count > 0, "Debe haber al menos un concepto anclado a un bloque."
    print(f"  Conceptos anclados (block_concepts) en el proyecto: {anchor_count}, "
          f"huérfanos: {orphan_concepts}.")
    print("  Prueba 5 EXITOSA (todo concepto está anclado a un bloque existente).")

    # ==================================================================
    # PRUEBA 6 — Idempotencia del diario (no reprocesar)
    # ==================================================================
    print("\n--- PRUEBA 6: Idempotencia — reprocesar un proyecto completado ---")
    try:
        await engine.process(
            project_id=project_id,  # ya procesado en la Prueba 1
            raw_input=guion,
            adapter_id="SCRIPT",
        )
        print("Error: La Prueba 6 falló. Se permitió reprocesar un proyecto completado.")
        sys.exit(1)
    except ValueError as e:
        print(f"  Prueba 6 EXITOSA (reproceso bloqueado): {e}")

    # Verificar que no se duplicaron bloques del proyecto 1
    cursor.execute(
        "SELECT COUNT(*) FROM narrative_blocks WHERE project_id = ?",
        (project_id,),
    )
    count_after = cursor.fetchone()[0]
    ids_project_1 = {b['block_id'] for b in model['narrative_blocks']}
    ids_project_3 = {b['block_id'] for b in model_mix['narrative_blocks']}
    assert ids_project_1.isdisjoint(ids_project_3), \
        "Los block_id de proyectos distintos no deben colisionar."
    assert count_after == len(model['narrative_blocks']), \
        f"Se duplicaron bloques: había {len(model['narrative_blocks'])}, ahora {count_after}."
    print(f"  Bloques del proyecto intactos: {count_after} (sin duplicación).")

    # ==================================================================
    # PRUEBA 7 (bonus) — IdeaAdapter con expansión determinista
    # ==================================================================
    print("\n--- PRUEBA 7 (bonus): IdeaAdapter (expansión determinista) ---")
    project_id_7 = "proj_idea_test"
    cursor.execute(
        "INSERT INTO project_metadata (project_id, name, project_profile) "
        "VALUES (?, 'Prueba Idea Adapter', 'DOCUMENTARY');",
        (project_id_7,),
    )
    conn.commit()

    model_idea = await engine.process(
        project_id=project_id_7,
        raw_input="Starlink",
        adapter_id="IDEA",
        project_profile="DOCUMENTARY",
    )
    assert len(model_idea['narrative_blocks']) >= 1, \
        "IdeaAdapter debe producir al menos un bloque."
    # La idea debe aparecer en el texto normalizado
    joined = " ".join(b['text_original']
                      for b in model_idea['narrative_blocks']).lower()
    assert "starlink" in joined, "La idea original debe estar presente en la expansión."
    print(f"  Bloques generados a partir de idea 'Starlink': "
          f"{len(model_idea['narrative_blocks'])}")
    print("  Prueba 7 EXITOSA (expansión determinista sin LLM conectado).")

    db.close()
    print("\n¡Todas las validaciones del Narrative Intelligence Engine pasaron!")


def main():
    # Codificación UTF-8 en consola (mismo patrón que test_search_engine.py)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')

    asyncio.run(run_tests())


if __name__ == "__main__":
    main()
