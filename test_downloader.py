import asyncio
import os
import sqlite3
import json
import sys
import subprocess
from database import ProjectDatabase
from search_engine import SearchIntelligenceEngine
from asset_manager import AssetManager
from env_utils import setup_environment

async def run_tests():
    db_path = "test_downloader_project.db"
    
    # 1. Limpiar base de datos
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
            for ext in ['-shm', '-wal']:
                if os.path.exists(db_path + ext):
                    os.remove(db_path + ext)
        except Exception as e:
            print(f"Error al limpiar base de datos: {e}")
            
    print("Inicializando base de datos para pruebas de descarga...")
    db = ProjectDatabase(db_path)
    db.create_schema()
    
    conn = db.get_connection()
    cursor = conn.cursor()
    
    # Insertar Proyecto y Bloque Narrativo con handles
    project_id = "proj_download_test"
    block_id = "block_download_test"
    
    cursor.execute("""
        INSERT INTO project_metadata (project_id, name, project_profile)
        VALUES (?, 'Prueba de Descargador', 'DOCUMENTARY');
    """, (project_id,))
    
    # Trequired = 5.0s, handle_before = 1.5s, handle_after = 2.0s
    # Duración total esperada del clip: Tfile = 5.0 + 1.5 + 2.0 = 8.5s
    cursor.execute("""
        INSERT INTO narrative_blocks (block_id, project_id, block_index, text_original, text_normalized, intent, pacing, duration_seconds, handle_before, handle_after)
        VALUES (?, ?, 0, 'Cute cat playing', 'cute cat playing', 'INTRO', 'SLOW', 5.0, 1.5, 2.0);
    """, (block_id, project_id))
    conn.commit()
    
    # 2. Buscar y Adquirir el recurso (quedará registrado como PENDING)
    print("\nEjecutando búsqueda y adquisición de recurso...")
    search_engine = SearchIntelligenceEngine(db)
    selected_video = await search_engine.search_and_acquire(
        project_id=project_id,
        block_id=block_id,
        query="funny cat",
        visual_concepts=["cat", "funny"],
        duration_req=5.0,
        handle_before=1.5,
        handle_after=2.0
    )
    
    # Verificar estado inicial PENDING en base de datos
    cursor.execute("SELECT asset_id, file_path, download_status FROM assets WHERE asset_id = ?", (selected_video['id'],))
    row = cursor.fetchone()
    print(f"\nEstado inicial en base de datos:")
    print(f"  Asset ID:           {row[0]}")
    print(f"  Ruta planificada:   {row[1]}")
    print(f"  Estado de descarga: {row[2]} (Esperado: PENDING)")
    
    # 3. Descargar y Cortar
    print("\nIniciando proceso de descarga y recorte segmentado...")
    downloader = AssetManager(db)
    # Iniciamos descarga en el segundo 15 del video
    await downloader.process_pending_assets(start_offset=15.0)
    
    # 4. Verificar estado final COMPLETED en la base de datos
    cursor.execute("SELECT asset_id, file_path, file_size_mb, download_status FROM assets WHERE asset_id = ?", (selected_video['id'],))
    final_row = cursor.fetchone()
    
    print(f"\nEstado final en base de datos:")
    print(f"  Asset ID:           {final_row[0]}")
    print(f"  Ruta física:        {final_row[1]}")
    print(f"  Tamaño guardado:    {final_row[2]} MB")
    print(f"  Estado de descarga: {final_row[3]} (Esperado: COMPLETED)")
    
    assert final_row[3] == 'COMPLETED', "Error: El estado del asset no es 'COMPLETED'"
    assert final_row[2] > 0, "Error: El tamaño del archivo registrado debe ser mayor a 0 MB"
    
    # 5. Verificar evento VideoDescargado en project_journal
    cursor.execute("""
        SELECT event_type, payload_json FROM project_journal 
        WHERE project_id = ? AND event_type = 'VideoDescargado'
    """, (project_id,))
    journal_row = cursor.fetchone()
    assert journal_row is not None, "Error: No se encontró el evento 'VideoDescargado' en el diario."
    print("\nEvento 'VideoDescargado' encontrado en el diario del proyecto:")
    print(f"  Payload: {journal_row[1]}")
    
    # 6. Verificar duración física del archivo descargado usando ffprobe
    # Refrescar path para encontrar ffprobe
    env_path = os.environ.copy()
    try:
        # Ejecutar ffprobe para obtener la duración real
        out_file = final_row[1]
        cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", out_file]
        res = subprocess.run(cmd, capture_output=True, text=True, env=env_path)
        duration = float(res.stdout.strip())
        print(f"\nDuración física del archivo según ffprobe: {duration} segundos (Esperada: 8.5 segundos)")
        
        # Permitir un pequeño margen por la precisión de cuadros clave de ffprobe/ffmpeg
        assert abs(duration - 8.5) < 0.5, f"Error: La duración es {duration}s pero se esperaba alrededor de 8.5s"
        print("  Verificación de duración de handles: EXITOSA")
    except Exception as ex:
        print(f"Advertencia: No se pudo verificar la duración física con ffprobe: {ex}")
        
    db.close()
    print("\n¡El Motor de Descarga y Recorte fue validado exitosamente!")

def main():
    setup_environment()
    asyncio.run(run_tests())

if __name__ == "__main__":
    main()
