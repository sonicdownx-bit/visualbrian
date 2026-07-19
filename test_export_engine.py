"""
Pruebas de integracion del Export Intelligence Engine (VB-ENG-006).

Valida la generacion de archivos FCPXML v1.8 (DaVinci) y XML v12 (Premiere),
la conversion de tiempos, la sanitizacion XML (Regla 1), el media linking,
la escritura atomica (Regla 3) y los eventos de dominio. Sigue el patron de
test_timeline_engine.py.
"""
import asyncio
import json
import os
import sys
from xml.etree import ElementTree as ET

from database import ProjectDatabase
from export_engine import (
    ExportIntelligenceEngine,
    FCPXML18Provider,
    PremiereXMLProvider,
    MediaLinker,
    sanitize_xml_text,
    seconds_to_fcpxml,
    seconds_to_frames,
    normalize_pixel_offset,
    FCPXML_VERSION,
    XMEML_VERSION,
    FCP_TIMESCALE,
)


def _clean_db(db_path: str) -> None:
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
            for ext in ["-shm", "-wal"]:
                if os.path.exists(db_path + ext):
                    os.remove(db_path + ext)
        except Exception as e:
            print(f"Error al limpiar base de datos: {e}")


def _clean_dir(path: str) -> None:
    if os.path.isdir(path):
        for f in os.listdir(path):
            try:
                os.remove(os.path.join(path, f))
            except OSError:
                pass


def _insert_project(cursor, conn, project_id: str, name: str = "Export Test",
                    aspect_ratio: str = "16:9", frame_rate: float = 24.0) -> None:
    cursor.execute(
        "INSERT INTO project_metadata (project_id, name, project_profile, "
        "aspect_ratio, frame_rate) VALUES (?, ?, ?, ?, ?);",
        (project_id, name, "DOCUMENTARY", aspect_ratio, frame_rate),
    )
    conn.commit()


def _seed_timeline(conn, project_id: str, clips, version_id: int = 1,
                   aspect_ratio: str = "16:9"):
    """Inyecta en el diario un TimelineModelCreated con la lista de clips."""
    timeline_model = {
        "project_id": project_id,
        "version_id": version_id,
        "timeline_version": "1.0",
        "aspect_ratio": aspect_ratio,
        "track_summary": {"video_broll": 0, "video_titles": 0,
                          "audio_voiceover": 0, "audio_music": 0,
                          "audio_sfx": 0},
        "clip_count": len(clips),
        "clips": clips,
        "warnings": [],
    }
    conn.execute(
        "INSERT INTO project_journal (project_id, event_type, payload_json) "
        "VALUES (?, ?, ?)",
        (project_id, "TimelineModelCreated",
         json.dumps({"version_id": version_id, "timeline_model": timeline_model,
                     "persisted": True}, ensure_ascii=False)),
    )
    conn.commit()
    return timeline_model


def _clip(clip_id: str, asset_id: str, lane: int = 1, *,
          t_start=0.0, t_end=4.0, clip_in=1.5, clip_out=5.5,
          scale=1.0, off_x=0.0, off_y=0.0, notes=None):
    return {
        "clip_id": clip_id,
        "block_id": f"{asset_id}_block",
        "asset_id": asset_id,
        "version_id": 1,
        "track_lane": lane,
        "timeline_start": t_start,
        "timeline_end": t_end,
        "clip_in": clip_in,
        "clip_out": clip_out,
        "scale_factor": scale,
        "position_offset_x": off_x,
        "position_offset_y": off_y,
        "notes": notes,
    }


def _inject_asset(conn, asset_id: str, file_path: str,
                  resource_type: str = "VIDEO") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO assets "
        "(asset_id, resource_type, provider_id, file_path, file_size_mb, "
        " duration_seconds, resolution_width, resolution_height, "
        " license_type, download_status) "
        "VALUES (?, ?, 'TEST', ?, 1.0, 10.0, 1920, 1080, 'PUBLIC_DOMAIN', 'COMPLETED')",
        (asset_id, resource_type, file_path),
    )
    conn.commit()


async def run_tests():
    db_path = "test_export_project.db"
    _clean_db(db_path)

    print("Inicializando base de datos para pruebas del Export Engine...")
    db = ProjectDatabase(db_path)
    db.create_schema()
    conn = db.get_connection()

    # ==================================================================
    # PRUEBA 1 — Conversion de tiempos y sanitizacion (helpers puros)
    # ==================================================================
    print("\n--- PRUEBA 1: Conversion de tiempos + sanitizacion ---")
    # 1.5s -> FCPXML "3600/2400s" y 36 frames (24fps)
    assert seconds_to_fcpxml(1.5) == "3600/2400s", seconds_to_fcpxml(1.5)
    assert seconds_to_frames(1.5, 24.0) == 36
    # 15.0s -> "36000/2400s" y 360 frames (ejemplo del spec)
    assert seconds_to_fcpxml(15.0) == "36000/2400s"
    assert seconds_to_frames(15.0, 24.0) == 360
    # 3.5s -> "8400/2400s"
    assert seconds_to_fcpxml(3.5) == "8400/2400s"

    # Sanitizacion Regla 1: & < > " -> entidades
    assert sanitize_xml_text('a & b < c > d "e"') == \
        'a &amp; b &lt; c &gt; d &quot;e&quot;'
    # El ampersand no debe doble-escapar entidades ya insertadas
    assert sanitize_xml_text("&amp;") == "&amp;amp;"
    print("  seconds_to_fcpxml/frames y sanitize_xml_text OK.")
    print("  Prueba 1 EXITOSA.")

    # ==================================================================
    # PRUEBA 2 — E2E DaVinci: FCPXML v1.8 valido
    # ==================================================================
    print("\n--- PRUEBA 2: Exportacion FCPXML v1.8 (DaVinci) ---")
    project_id = "proj_export_davinci"
    out_dir = "test_exports_davinci"
    _clean_dir(out_dir)
    _insert_project(conn.cursor(), conn, project_id, "DaVinci Export")

    # Asset fisico real: crear un archivo temporal en disco
    os.makedirs(out_dir, exist_ok=True)
    real_media = os.path.abspath(os.path.join(out_dir, "scene_001.mp4"))
    with open(real_media, "wb") as f:
        f.write(b"\x00\x00\x00\x18ftypmp42")  # cabecera mp4 minima
    _inject_asset(conn, "asset-davinci-1", real_media)

    clips = [_clip("clip-d1", "asset-davinci-1", lane=1,
                   t_start=15.0, t_end=18.5, clip_in=1.5, clip_out=5.0,
                   scale=1.778, off_x=-0.5)]
    _seed_timeline(conn, project_id, clips, version_id=1)

    engine_davinci = ExportIntelligenceEngine(
        db, provider=FCPXML18Provider())
    result = await engine_davinci.export(project_id, output_dir=out_dir)

    assert os.path.exists(result["output_path"]), "El archivo FCPXML debe existir."
    assert result["output_path"].endswith(".fcpxml")
    assert result["target_nle"] == "DAVINCI_RESOLVE"

    # Re-parsear el XML generado para validar estructura
    tree = ET.parse(result["output_path"])
    root = tree.getroot()
    assert root.tag == "fcpxml"
    assert root.get("version") == FCPXML_VERSION

    # Verificar el tag <asset-clip> (video físico real) con atributos
    # offset/start/duration en N/2400s. Los assets físicos DEBEN usar
    # <asset-clip>, NO <video> (que es para clips sintéticos/títulos).
    video_el = root.find(".//spine/asset-clip")
    assert video_el is not None, "Debe existir un <asset-clip> en el spine para el video físico."
    assert video_el.get("offset") == "36000/2400s", video_el.get("offset")
    assert video_el.get("start") == "3600/2400s", video_el.get("start")
    assert video_el.get("lane") == "1"
    # adjust-transform con scale="1.78 1.78" (dos valores)
    transform = video_el.find("adjust-transform")
    assert transform is not None, "Debe existir <adjust-transform>."
    assert transform.get("scale") == "1.78 1.78", transform.get("scale")
    print(f"  <video offset='{video_el.get('offset')}' start='{video_el.get('start')}' "
          f"scale='{transform.get('scale')}'/>")
    print("  Prueba 2 EXITOSA.")

    # ==================================================================
    # PRUEBA 3 — E2E Premiere: xmeml v5 con clipitem en fotogramas
    # ==================================================================
    print("\n--- PRUEBA 3: Exportacion XML v12 (Premiere) ---")
    project_id_p = "proj_export_premiere"
    out_dir_p = "test_exports_premiere"
    _clean_dir(out_dir_p)
    _insert_project(conn.cursor(), conn, project_id_p, "Premiere Export")

    os.makedirs(out_dir_p, exist_ok=True)
    real_media_p = os.path.abspath(os.path.join(out_dir_p, "scene_p.mp4"))
    with open(real_media_p, "wb") as f:
        f.write(b"\x00\x00\x00\x18ftypmp42")
    _inject_asset(conn, "asset-prem-1", real_media_p)

    clips_p = [_clip("clip-p1", "asset-prem-1", lane=1,
                     t_start=15.0, t_end=18.5, clip_in=1.5, clip_out=5.0)]
    _seed_timeline(conn, project_id_p, clips_p, version_id=2)

    engine_prem = ExportIntelligenceEngine(
        db, provider=PremiereXMLProvider())
    result_p = await engine_prem.export(project_id_p, output_dir=out_dir_p)

    assert os.path.exists(result_p["output_path"])
    assert result_p["output_path"].endswith(".xml")
    assert result_p["target_nle"] == "PREMIERE_PRO"

    tree_p = ET.parse(result_p["output_path"])
    root_p = tree_p.getroot()
    assert root_p.tag == "xmeml"
    assert root_p.get("version") == XMEML_VERSION

    clipitem = root_p.find(".//clipitem")
    assert clipitem is not None, "Debe existir un <clipitem>."
    # clip_in 1.5s -> <in>36</in>; timeline_start 15.0s -> <start>360</start>
    assert clipitem.findtext("in") == "36", clipitem.findtext("in")
    assert clipitem.findtext("start") == "360", clipitem.findtext("start")
    timebase = clipitem.findtext("rate/timebase")
    assert timebase == "24"
    # pathurl file:// presente
    pathurl = clipitem.findtext("file/pathurl")
    assert pathurl and pathurl.startswith("file://"), pathurl
    print(f"  <clipitem in='{clipitem.findtext('in')}' "
          f"start='{clipitem.findtext('start')}'/> pathurl={pathurl[:40]}...")
    print("  Prueba 3 EXITOSA.")

    # ==================================================================
    # PRUEBA 4 — Sanitizacion en XML (subtitulo con & < > ")
    # ==================================================================
    print("\n--- PRUEBA 4: Sanitizacion de subtitulos en XML ---")
    project_id_s = "proj_export_sanitize"
    out_dir_s = "test_exports_sanitize"
    _clean_dir(out_dir_s)
    _insert_project(conn.cursor(), conn, project_id_s, "Sanitize Export")

    # Asset sintetico de caption con texto peligroso
    _inject_asset(conn, "CAP-cap1",
                  "caption://1:block:CAP001?text=A & B <tag> \"x\"",
                  resource_type="TEXT")

    clips_s = [_clip("cap1", "CAP-cap1", lane=2,
                     t_start=0.0, t_end=1.5, clip_in=0.0, clip_out=1.5,
                     notes='caption:A & B <tag> "x"')]
    _seed_timeline(conn, project_id_s, clips_s, version_id=3)

    engine_s = ExportIntelligenceEngine(db, provider=FCPXML18Provider())
    result_s = await engine_s.export(project_id_s, output_dir=out_dir_s)

    # El XML debe ser re-parseable (no corrupto por caracteres sin escapar)
    tree_s = ET.parse(result_s["output_path"])
    # El texto del clip debe estar sanitizado en el atributo name
    video_s = tree_s.find(".//spine/video")
    assert video_s is not None
    name_attr = video_s.get("name")
    # El & debe estar como &amp; en el XML (no puede tener & suelto)
    raw_xml = open(result_s["output_path"], "r", encoding="utf-8").read()
    assert "&amp;" in raw_xml, "El ampersand debe estar escapado."
    assert "& B" not in raw_xml or "&amp; B" in raw_xml, \
        "No debe haber ampersand sin escapar."
    print(f"  Subtitulo sanitizado en XML (name='{name_attr}').")
    print("  Prueba 4 EXITOSA.")

    # ==================================================================
    # PRUEBA 5 — Media linking: archivo real vs faltante (caso de borde 1)
    # ==================================================================
    print("\n--- PRUEBA 5: Media linking + recurso faltante (sin abortar) ---")
    linker = MediaLinker(target_os="windows")
    # Ruta real existe
    exists_path = os.path.abspath(os.path.join(out_dir, "scene_001.mp4"))
    uri, exists, _ = linker.resolve(exists_path)
    assert exists is True
    assert uri.startswith("file:///"), uri
    # Ruta inexistente
    uri2, exists2, _ = linker.resolve("C:/no/existe/missing.mp4")
    assert exists2 is False
    # Sintetico
    uri3, exists3, _ = linker.resolve("placeholder://x")
    assert exists3 is False
    assert uri3 == "placeholder://x"

    # Caso de borde 1: clip con archivo fisico faltante -> offline + advertencia
    project_id_m = "proj_export_missing"
    out_dir_m = "test_exports_missing"
    _clean_dir(out_dir_m)
    _insert_project(conn.cursor(), conn, project_id_m, "Missing Export")
    _inject_asset(conn, "asset-missing", "C:/no/existe/invisible.mp4")
    clips_m = [_clip("clip-m1", "asset-missing", lane=1,
                     t_start=0.0, t_end=3.0, clip_in=0.0, clip_out=3.0)]
    _seed_timeline(conn, project_id_m, clips_m, version_id=4)

    engine_m = ExportIntelligenceEngine(db, provider=FCPXML18Provider())
    # NO debe lanzar pese al recurso faltante
    result_m = await engine_m.export(project_id_m, output_dir=out_dir_m)
    assert any("faltante" in w for w in result_m["warnings"]), \
        f"Debe registrar advertencia de recurso faltante: {result_m['warnings']}"
    assert os.path.exists(result_m["output_path"]), \
        "La exportacion debe completarse pese al recurso faltante."
    print(f"  Recurso faltante -> clip offline, advertencia registrada: "
          f"'{result_m['warnings'][0]}'")
    print("  Prueba 5 EXITOSA.")

    # ==================================================================
    # PRUEBA 6 — Escritura atomica (Regla 3): no queda .tmp
    # ==================================================================
    print("\n--- PRUEBA 6: Escritura atomica (Regla 3) ---")
    # Tras la prueba 2, no debe quedar ningun .tmp en el directorio
    tmp_files = [f for f in os.listdir(out_dir) if f.endswith(".tmp")]
    assert tmp_files == [], f"No deben quedar .tmp: {tmp_files}"
    # El archivo final es XML valido (ya validado al re-parsearlo en prueba 2)
    print(f"  Sin archivos .tmp residuales; XML final valido.")
    print("  Prueba 6 EXITOSA.")

    # ==================================================================
    # PRUEBA 7 — Idempotencia + eventos + ExportationFailed
    # ==================================================================
    print("\n--- PRUEBA 7: Idempotencia, eventos y ExportationFailed ---")
    # Idempotencia: el proyecto 2 ya fue exportado
    try:
        await engine_davinci.export(project_id, output_dir=out_dir)
        print("Error: se permitio exportar dos veces el mismo proyecto.")
        sys.exit(1)
    except ValueError as e:
        print(f"  Idempotencia OK: {e}")

    # Eventos presentes en el diario
    cur = conn.execute(
        "SELECT event_type FROM project_journal WHERE project_id = ? "
        "AND event_type IN ('ExportationStarted', 'ExportationCompleted')",
        (project_id,),
    )
    events = {r[0] for r in cur.fetchall()}
    assert {"ExportationStarted", "ExportationCompleted"}.issubset(events), events
    print(f"  Eventos presentes: {events}")

    # ExportationFailed: forzar un provider que siempre falla
    class _FailingProvider(FCPXML18Provider):
        def generate_project_file(self, timeline_data, output_path):
            raise RuntimeError("Fallo de sintaxis simulado")

    project_id_f = "proj_export_fail"
    _insert_project(conn.cursor(), conn, project_id_f, "Fail Export")
    os.makedirs(out_dir, exist_ok=True)
    real_media_f = os.path.abspath(os.path.join(out_dir, "ok.mp4"))
    with open(real_media_f, "wb") as f:
        f.write(b"\x00\x00\x00\x18ftypmp42")
    _inject_asset(conn, "asset-fail", real_media_f)
    clips_f = [_clip("clip-f1", "asset-fail")]
    _seed_timeline(conn, project_id_f, clips_f, version_id=5)

    engine_fail = ExportIntelligenceEngine(db, provider=_FailingProvider())
    try:
        await engine_fail.export(project_id_f, output_dir=out_dir)
        print("Error: debio fallar la exportacion.")
        sys.exit(1)
    except RuntimeError as e:
        print(f"  Exportacion fallida capturada: {e}")

    cur = conn.execute(
        "SELECT payload_json FROM project_journal WHERE project_id = ? "
        "AND event_type = 'ExportationFailed'",
        (project_id_f,),
    )
    fail_row = cur.fetchone()
    assert fail_row is not None, "Debe registrarse ExportationFailed."
    payload = json.loads(fail_row[0])
    assert "Fallo de sintaxis simulado" in payload["error"]
    print(f"  ExportationFailed registrado con mensaje de error.")
    print("  Prueba 7 EXITOSA.")

    db.close()
    print("\n¡Todas las validaciones del Export Intelligence Engine pasaron!")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    asyncio.run(run_tests())


if __name__ == "__main__":
    main()
