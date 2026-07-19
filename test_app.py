import json
import os
import sqlite3
import shutil
import uuid
from pathlib import Path
from fastapi.testclient import TestClient
from app import app, DEFAULT_PROJECT_ROOT

client = TestClient(app)

def test_project_lifecycle():
    print("Iniciando pruebas de la API de VisualBrian Studio...")

    # 1. Obtener listado de proyectos
    response = client.get("/api/projects")
    assert response.status_code == 200, f"Error listando proyectos: {response.text}"
    initial_count = len(response.json())
    print(f"  Listado de proyectos inicial: {initial_count} proyecto(s) encontrado(s).")
    
    # Definir nombre del proyecto de prueba
    test_project_name = "API Test Project Temp"
    test_project_id = "api-test-project-temp"
    test_dir = Path(DEFAULT_PROJECT_ROOT) / test_project_id
    
    # Limpiar previamente si existía por alguna falla anterior
    if test_dir.exists():
        shutil.rmtree(test_dir)
        
    # 2. Crear un nuevo proyecto
    payload = {
        "name": test_project_name,
        "aspect_ratio": "9:16",
        "frame_rate": 30.0,
        "profile": "CYBERSECURITY",
        "input_type": "idea",
        "input_text": "Una idea corta de prueba para validar la creación desde la API."
    }
    
    print(f"  Creando proyecto de prueba '{test_project_name}'...")
    response = client.post("/api/projects", json=payload)
    assert response.status_code == 200, f"Error al crear proyecto: {response.text}"
    data = response.json()
    assert data["project_id"] == test_project_id
    assert data["status"] == "created"
    print("    - Creación de proyecto exitosa.")

    # 3. Listar proyectos nuevamente para validar incremento
    response = client.get("/api/projects")
    assert response.status_code == 200
    projects = response.json()
    assert len(projects) == initial_count + 1, "El proyecto creado no se reflejó en la lista."
    print("    - Conteo de proyectos incrementado correctamente.")
    
    # 4. Obtener detalles del proyecto creado
    print("  Consultando detalles del proyecto recién creado...")
    response = client.get(f"/api/projects/{test_project_id}")
    assert response.status_code == 200, f"Error al consultar detalles: {response.text}"
    details = response.json()
    
    # Validar campos de metadatos
    assert details["metadata"]["name"] == test_project_name
    assert details["metadata"]["aspect_ratio"] == "9:16"
    assert details["metadata"]["frame_rate"] == 30.0
    assert details["metadata"]["project_profile"] == "CYBERSECURITY"
    assert details["input_type"] == "idea"
    assert details["input_text"] == "Una idea corta de prueba para validar la creación desde la API."
    print("    - Campos de metadatos validados correctamente.")

    # 5. Limpieza final de archivos de prueba
    print("  Limpiando archivos de prueba de la base de datos...")
    if test_dir.exists():
        shutil.rmtree(test_dir)
        
    print("\n¡Todas las pruebas del ciclo de vida pasaron exitosamente!")


def test_reframe_endpoint():
    """
    Verifica el endpoint POST /api/projects/{project_id}/clips/{clip_id}/reframe.
    Crea un proyecto auxiliar, inyecta un clip sintético en su DB, llama al
    endpoint de reencuadre y valida que position_offset_x se actualizó en la DB.
    """
    print("\nIniciando pruebas del endpoint de Reencuadre...")

    test_project_id = "reframe-test-project"
    test_dir = Path(DEFAULT_PROJECT_ROOT) / test_project_id

    # Limpiar si existía por falla anterior
    if test_dir.exists():
        shutil.rmtree(test_dir)

    # Crear proyecto base
    payload = {
        "name": "Reframe Test Project",
        "aspect_ratio": "9:16",
        "frame_rate": 30.0,
        "profile": "DOCUMENTARY",
        "input_type": "idea",
        "input_text": "Video de prueba para validar el reencuadre interactivo."
    }
    response = client.post("/api/projects", json=payload)
    assert response.status_code == 200, f"Error al crear proyecto de reencuadre: {response.text}"
    print("  Proyecto auxiliar creado.")

    # Inyectar clip sintético directamente en la DB del proyecto
    db_path = test_dir / "project.db"
    fake_clip_id  = f"clip-{uuid.uuid4().hex[:8]}"
    fake_version_id = 1
    fake_asset_id = "PLACEHOLDER:reframe-test"

    con = sqlite3.connect(str(db_path))
    con.execute("PRAGMA foreign_keys = OFF;")
    cur = con.cursor()

    # Insertar versión del timeline
    cur.execute("""
        INSERT INTO project_versions (version_id, project_id, author, commit_message)
        VALUES (?, ?, 'test-author', 'test-commit')
    """, (fake_version_id, test_project_id))

    # Insertar clip en track V1 (track_lane = 1) sin reencuadre
    # En el esquema oficial, timeline_clips tiene:
    # clip_id, block_id, asset_id, version_id, track_lane, timeline_start, timeline_end, clip_in, clip_out, scale_factor, position_offset_x, position_offset_y
    cur.execute("""
        INSERT INTO timeline_clips
            (clip_id, block_id, asset_id, version_id, track_lane, timeline_start, timeline_end,
             clip_in, clip_out, scale_factor, position_offset_x, position_offset_y)
        VALUES (?, 'block-dummy', ?, ?, 1, 0.0, 5.0, 0.0, 5.0, 1.0, 0.0, 0.0)
    """, (fake_clip_id, fake_asset_id, fake_version_id))
    con.commit()
    con.close()
    print(f"  Clip sintético insertado: {fake_clip_id}")

    # Probar con x_interest = 0.75 → offset esperado = -(0.75 - 0.5) = -0.25
    x_interest = 0.75
    expected_offset = round(-(x_interest - 0.5), 3)  # -0.25

    print(f"  Enviando reencuadre: x_interest={x_interest} → offset esperado={expected_offset}")
    response = client.post(
        f"/api/projects/{test_project_id}/clips/{fake_clip_id}/reframe",
        json={"x_interest": x_interest}
    )
    assert response.status_code == 200, f"Error al llamar reframe: {response.text}"
    result = response.json()
    assert result["clip_id"] == fake_clip_id, "clip_id incorrecto en la respuesta."
    assert result["x_interest"] == x_interest, "x_interest incorrecto en la respuesta."
    assert result["position_offset_x"] == expected_offset, (
        f"Offset incorrecto: esperado {expected_offset}, recibido {result['position_offset_x']}"
    )
    print(f"    - Respuesta correcta: position_offset_x = {result['position_offset_x']}")

    # Verificar directamente en la base de datos que el valor fue persistido
    con = sqlite3.connect(str(db_path))
    cur = con.cursor()
    cur.execute("SELECT position_offset_x FROM timeline_clips WHERE clip_id = ?", (fake_clip_id,))
    row = cur.fetchone()
    con.close()
    assert row is not None, "El clip no se encontró en la DB tras el reencuadre."
    assert row[0] == expected_offset, (
        f"DB no actualizada: esperado {expected_offset}, encontrado {row[0]}"
    )
    print("    - Valor persistido en DB verificado correctamente.")

    # Probar error 404 con clip inexistente
    response = client.post(
        f"/api/projects/{test_project_id}/clips/clip-nonexistent/reframe",
        json={"x_interest": 0.5}
    )
    assert response.status_code == 404, "Debería retornar 404 para clip inexistente."
    print("    - Respuesta 404 para clip inexistente validada.")

    # Probar error 422/400 con x_interest fuera de rango
    response = client.post(
        f"/api/projects/{test_project_id}/clips/{fake_clip_id}/reframe",
        json={"x_interest": 1.5}
    )
    assert response.status_code in (400, 422), "Debería rechazar x_interest > 1.0."
    print("    - Validación de rango [0.0, 1.0] correcta.")

    # Limpieza
    if test_dir.exists():
        shutil.rmtree(test_dir)
    print("\n¡Todas las pruebas de Reencuadre pasaron exitosamente!")


def test_re_export_endpoint():
    """
    Verifica el endpoint POST /api/projects/{project_id}/re-export.
    Crea un proyecto auxiliar, inyecta un evento TimelineModelCreated con
    un clip sintético (PLACEHOLDER) y llama al endpoint de re-exportación.
    Verifica que el archivo XML es generado en disco.
    """
    print("\nIniciando pruebas del endpoint de Re-exportación Rápida...")

    test_project_id = "re-export-test-project"
    test_dir = Path(DEFAULT_PROJECT_ROOT) / test_project_id

    if test_dir.exists():
        shutil.rmtree(test_dir)

    # Crear proyecto base
    payload = {
        "name": "Re Export Test Project",
        "aspect_ratio": "9:16",
        "frame_rate": 30.0,
        "profile": "DOCUMENTARY",
        "input_type": "idea",
        "input_text": "Video de prueba para validar la re-exportación rápida.",
    }
    response = client.post("/api/projects", json=payload)
    assert response.status_code == 200, f"Error al crear proyecto: {response.text}"
    print("  Proyecto auxiliar creado.")

    db_path = test_dir / "project.db"

    # Inyectar un TimelineModelCreated con un clip PLACEHOLDER sintético
    timeline_model_payload = {
        "timeline_model": {
            "version_id": 1,
            "clip_count": 1,
            "clips": [
                {
                    "clip_id": "clip-synth-001",
                    "block_id": "block-dummy",
                    "asset_id": "PLACEHOLDER:synth",
                    "track_lane": 1,
                    "timeline_start": 0.0,
                    "timeline_end": 5.0,
                    "clip_in": 0.0,
                    "clip_out": 5.0,
                    "scale_factor": 1.0,
                    "position_offset_x": 0.0,
                    "position_offset_y": 0.0,
                    "notes": None,
                }
            ],
        }
    }

    con = sqlite3.connect(str(db_path))
    con.execute("PRAGMA foreign_keys = OFF;")
    cur = con.cursor()
    cur.execute(
        "INSERT INTO project_journal (project_id, event_type, payload_json) VALUES (?, ?, ?)",
        (test_project_id, "TimelineModelCreated", json.dumps(timeline_model_payload))
    )
    con.commit()
    con.close()
    print("  Evento TimelineModelCreated inyectado en el diario.")

    # Verificar que sin timeline devuelve 400 cuando no existe (ya fue inyectado — flujo positivo)
    # Probamos primero que la petición funciona
    response = client.post(
        f"/api/projects/{test_project_id}/re-export",
        json={"export": "davinci", "target_os": "windows"}
    )
    assert response.status_code == 200, f"Error al re-exportar: {response.text}"
    result = response.json()
    assert result["status"] == "success", "La respuesta no reporta éxito."
    assert result["clip_count"] >= 1, "Se esperaba al menos 1 clip exportado."

    # Verificar que el archivo XML fue generado físicamente
    output_path = Path(result["output_path"])
    assert output_path.exists(), f"El archivo XML no fue creado en disco: {output_path}"
    assert output_path.suffix in (".fcpxml", ".xml"), f"Extensión de archivo inesperada: {output_path.suffix}"
    print(f"  Archivo generado en disco: {output_path.name} ({output_path.stat().st_size} bytes)")

    # Verificar que re-exportar de nuevo también funciona (idempotencia del endpoint)
    response = client.post(
        f"/api/projects/{test_project_id}/re-export",
        json={"export": "davinci", "target_os": "windows"}
    )
    assert response.status_code == 200, "Re-exportar por segunda vez debe funcionar correctamente."
    print("  Segunda re-exportación (idempotencia) correcta.")

    # Verificar que un proyecto sin timeline retorna 400
    no_tl_project_id = "no-timeline-test"
    no_tl_dir = Path(DEFAULT_PROJECT_ROOT) / no_tl_project_id
    if no_tl_dir.exists():
        shutil.rmtree(no_tl_dir)

    client.post("/api/projects", json={
        "name": "No Timeline Test", "aspect_ratio": "16:9",
        "frame_rate": 24.0, "profile": "DOCUMENTARY",
        "input_type": "idea", "input_text": "Proyecto sin timeline.",
    })
    response = client.post(
        f"/api/projects/{no_tl_project_id}/re-export",
        json={"export": "davinci"}
    )
    assert response.status_code == 400, "Debe retornar 400 si no existe TimelineModelCreated."
    print("  Respuesta 400 para proyecto sin timeline validada.")

    # Limpieza
    if test_dir.exists():
        shutil.rmtree(test_dir)
    if no_tl_dir.exists():
        shutil.rmtree(no_tl_dir)
    print("\n¡Todas las pruebas de Re-exportación pasaron exitosamente!")


if __name__ == "__main__":
    test_project_lifecycle()
    test_reframe_endpoint()
    test_re_export_endpoint()
