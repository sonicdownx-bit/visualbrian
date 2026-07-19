import asyncio
import os
import sqlite3
import json
import sys
from database import ProjectDatabase
from search_engine import SearchIntelligenceEngine

async def run_tests():
    db_path = "test_search_project.db"
    
    # 1. Limpiar base de datos para empezar de cero
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
            for ext in ['-shm', '-wal']:
                if os.path.exists(db_path + ext):
                    os.remove(db_path + ext)
        except Exception as e:
            print(f"Error al limpiar base de datos: {e}")
            
    print("Inicializando base de datos para pruebas...")
    db = ProjectDatabase(db_path)
    db.create_schema()
    
    conn = db.get_connection()
    cursor = conn.cursor()
    
    # Insertar datos base (Proyecto y Bloque narrativo)
    project_id = "proj_demo_1"
    block_id = "block_demo_1"
    
    cursor.execute("""
        INSERT INTO project_metadata (project_id, name, project_profile)
        VALUES (?, 'Demostración de VisualBrian', 'DOCUMENTARY');
    """, (project_id,))
    
    cursor.execute("""
        INSERT INTO narrative_blocks (block_id, project_id, block_index, text_original, text_normalized, intent, pacing, duration_seconds)
        VALUES (?, ?, 0, 'Gatos graciosos saltando', 'gatos graciosos saltando', 'COMEDY', 'FAST', 5.0);
    """, (block_id, project_id))
    conn.commit()
    
    # 2. Instanciar el motor de búsqueda
    engine = SearchIntelligenceEngine(db)
    
    print("\n--- PRUEBA 1: Búsqueda y Adquisición Normal ---")
    query = "gatos graciosos"
    visual_concepts = ["gatos", "graciosos", "saltando"]
    duration_req = 5.0
    
    try:
        best_candidate = await engine.search_and_acquire(
            project_id=project_id,
            block_id=block_id,
            query=query,
            visual_concepts=visual_concepts,
            duration_req=duration_req,
            handle_before=1.5,
            handle_after=2.0
        )
        
        print("\nPrueba 1 Exitosa:")
        print(f"  ID del Asset:      {best_candidate['id']}")
        print(f"  Título del Asset:  {best_candidate['title']}")
        print(f"  Duración:          {best_candidate['duration']} segundos")
        print(f"  Puntuación (S):    {best_candidate['score']}")
        
        # Verificar inserción en SQLite
        cursor.execute("SELECT asset_id, file_path, download_status FROM assets WHERE asset_id = ?", (best_candidate['id'],))
        row = cursor.fetchone()
        assert row is not None, "Error: El asset no fue insertado en la base de datos."
        print(f"  Verificación en DB: Registro encontrado en tabla 'assets'.")
        print(f"    - ID: {row[0]}")
        print(f"    - Ruta planificada: {row[1]}")
        print(f"    - Estado de descarga: {row[2]} (Esperado: PENDING)")
        
    except Exception as e:
        print(f"Error en Prueba 1: {e}")
        sys.exit(1)

    print("\n--- PRUEBA 2: Regla 2 (Prevención de búsquedas duplicadas activas) ---")
    # Para simular una búsqueda activa, insertaremos un evento 'SearchDispatched' en el diario 
    # sin su correspondiente 'SearchCompleted' para un nuevo bloque 'block_demo_2'
    dup_block_id = "block_demo_2"
    cursor.execute("""
        INSERT INTO project_journal (project_id, event_type, payload_json)
        VALUES (?, 'SearchDispatched', ?)
    """, (project_id, json.dumps({'block_id': dup_block_id})))
    conn.commit()
    
    try:
        print(f"Intentando buscar para el bloque '{dup_block_id}' que ya tiene una búsqueda activa...")
        await engine.search_and_acquire(
            project_id=project_id,
            block_id=dup_block_id,
            query=query,
            visual_concepts=visual_concepts,
            duration_req=duration_req
        )
        print("Error: La Prueba 2 falló. Se permitió una búsqueda duplicada activa.")
        sys.exit(1)
    except ValueError as e:
        print(f"Prueba 2 Exitosa (Regla 2 bloqueó la búsqueda duplicada): {e}")

    print("\n--- PRUEBA 3: Regla 1 (Invariante de duración mínima) ---")
    # Buscaremos un video solicitando una duración requerida gigante (100,000s) que ningún video tendrá.
    huge_block_id = "block_demo_huge"
    cursor.execute("""
        INSERT INTO narrative_blocks (block_id, project_id, block_index, text_original, text_normalized, intent, pacing, duration_seconds)
        VALUES (?, ?, 1, 'Gatos', 'gatos', 'COMEDY', 'FAST', 100000.0);
    """, (huge_block_id, project_id))
    conn.commit()
    
    try:
        print(f"Intentando buscar para '{huge_block_id}' requiriendo 100,000 segundos...")
        await engine.search_and_acquire(
            project_id=project_id,
            block_id=huge_block_id,
            query=query,
            visual_concepts=visual_concepts,
            duration_req=100000.0
        )
        print("Error: La Prueba 3 falló. Se permitió registrar un video más corto que la duración requerida.")
        sys.exit(1)
    except ValueError as e:
        print(f"Prueba 3 Exitosa (Regla 1 bloqueó el registro por duración insuficiente): {e}")

    # Cerrar conexiones
    db.close()
    print("\n¡Todas las validaciones del motor de búsqueda pasaron exitosamente!")

def main():
    # Evitar problemas de codificación de salida en consola
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')
        
    asyncio.run(run_tests())

if __name__ == "__main__":
    main()
