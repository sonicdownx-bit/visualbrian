import os
import sys
import sqlite3
from database import ProjectDatabase

def run_tests(db_path):
    print("Iniciando pruebas de consistencia y configuración...")
    
    # Instanciar base de datos
    db = ProjectDatabase(db_path)
    conn = db.get_connection()
    cursor = conn.cursor()
    
    # 1. Verificar PRAGMAs
    journal_mode = cursor.execute("PRAGMA journal_mode;").fetchone()[0]
    synchronous = cursor.execute("PRAGMA synchronous;").fetchone()[0]
    foreign_keys = cursor.execute("PRAGMA foreign_keys;").fetchone()[0]
    
    print(f"  PRAGMA journal_mode = {journal_mode} (Esperado: wal)")
    print(f"  PRAGMA synchronous  = {synchronous} (Esperado: 1 [NORMAL])")
    print(f"  PRAGMA foreign_keys = {foreign_keys} (Esperado: 1 [ON])")
    
    assert journal_mode.lower() == "wal", "Error: journal_mode no es WAL"
    assert synchronous == 1, "Error: synchronous no es NORMAL"
    assert foreign_keys == 1, "Error: foreign_keys no está activado"
    
    # 2. Verificar existencia de las 8 tablas
    tables = cursor.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
    table_names = [t[0] for t in tables if not t[0].startswith("sqlite_")]
    
    expected_tables = {
        "project_metadata", "narrative_blocks", "visual_concepts", 
        "block_concepts", "assets", "project_versions", 
        "timeline_clips", "project_journal"
    }
    
    print(f"  Tablas encontradas ({len(table_names)}): {', '.join(table_names)}")
    missing = expected_tables - set(table_names)
    assert not missing, f"Error: Faltan las siguientes tablas: {missing}"
    
    # 3. Probar clave foránea e integridad referencial
    print("  Probando integridad referencial (Claves Foráneas)...")
    
    # Insertar proyecto válido
    cursor.execute("""
        INSERT INTO project_metadata (project_id, name, project_profile) 
        VALUES ('proj_test_001', 'Proyecto de Prueba', 'DOCUMENTARY');
    """)
    conn.commit()
    
    # Insertar bloque narrativo con proyecto válido (Debería tener éxito)
    cursor.execute("""
        INSERT INTO narrative_blocks (block_id, project_id, block_index, text_original, text_normalized, intent, pacing, duration_seconds)
        VALUES ('block_001', 'proj_test_001', 0, 'Hola Mundo original', 'hola mundo normalizado', 'INTRO', 'SLOW', 5.0);
    """)
    conn.commit()
    print("    - Inserción válida de bloque narrativo: EXITOSA")
    
    # Intentar insertar bloque narrativo con proyecto inválido (Debería lanzar IntegrityError)
    try:
        cursor.execute("""
            INSERT INTO narrative_blocks (block_id, project_id, block_index, text_original, text_normalized, intent, pacing, duration_seconds)
            VALUES ('block_002', 'proj_no_existente', 1, 'Invalido', 'invalido', 'BODY', 'FAST', 3.0);
        """)
        conn.commit()
        # Si llega aquí, falló la restricción de clave foránea
        print("    - Restricción de clave foránea: FALLIDA (se insertó registro huérfano)")
        sys.exit(1)
    except sqlite3.IntegrityError as e:
        print(f"    - Restricción de clave foránea: EXITOSA (error capturado: {e})")

    # Probar borrado en cascada (ON DELETE CASCADE)
    print("  Probando borrado en cascada (ON DELETE CASCADE)...")
    
    # Borrar proyecto
    cursor.execute("DELETE FROM project_metadata WHERE project_id = 'proj_test_001';")
    conn.commit()
    
    # Verificar si el bloque narrativo se eliminó automáticamente
    block = cursor.execute("SELECT * FROM narrative_blocks WHERE block_id = 'block_001';").fetchone()
    if block is None:
        print("    - Borrado en cascada: EXITOSO (el bloque fue eliminado automáticamente)")
    else:
        print("    - Borrado en cascada: FALLIDO (el bloque sigue existiendo)")
        sys.exit(1)
        
    db.close()
    print("\n¡Todas las pruebas pasaron exitosamente!")

def main():
    db_path = "project.db"
    
    # Si existe una base de datos previa de pruebas, la eliminamos para empezar limpios
    if os.path.exists(db_path):
        # A veces sqlite deja archivos temporales -shm y -wal, los eliminamos si existen
        try:
            os.remove(db_path)
            for ext in ['-shm', '-wal']:
                if os.path.exists(db_path + ext):
                    os.remove(db_path + ext)
            print(f"Base de datos anterior '{db_path}' eliminada para iniciar limpia.")
        except Exception as e:
            print(f"Advertencia: No se pudo eliminar la base de datos previa: {e}")
            
    print(f"Inicializando base de datos en: '{db_path}'...")
    
    # Crear y configurar esquema
    db = ProjectDatabase(db_path)
    db.create_schema()
    db.close()
    print("Esquema creado con éxito.\n")
    
    # Ejecutar pruebas
    run_tests(db_path)

if __name__ == "__main__":
    main()
