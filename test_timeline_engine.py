"""
Pruebas de integracion del Timeline Intelligence Engine (VB-ENG-005).

Valida el ensamblado Storyboard Model + assets -> Timeline Model, el
algoritmo de handle math (corte no destructivo), auto-reframe 9:16,
el gap-fill de Video Track 1, el caso de borde de handles reducidos y el
agente de subtitulos. Sigue el patron de test_visual_engine.py.
"""
import asyncio
import json
import os
import sys

from database import ProjectDatabase
from timeline_engine import (
    TimelineIntelligenceEngine,
    AutoReframeService,
    CaptioningAgent,
    compute_handle_math,
    LANE_VIDEO_BROLL,
    LANE_VIDEO_TITLES,
    SCALE_VERTICAL,
    MAX_CAPTION_WORDS,
    MAX_CAPTION_SECONDS,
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


def _insert_project(cursor, conn, project_id: str, name: str,
                    aspect_ratio: str = "16:9") -> None:
    cursor.execute(
        "INSERT INTO project_metadata (project_id, name, project_profile, "
        "aspect_ratio) VALUES (?, ?, ?, ?);",
        (project_id, name, "DOCUMENTARY", aspect_ratio),
    )
    conn.commit()


def _seed_storyboard(conn, project_id: str, scenes, narrative_blocks):
    """
    Inyecta en el diario un Narrative Model y un Storyboard Model completados,
    mas las filas de narrative_blocks necesarias. Simula el estado del pipeline
    tras VB-ENG-001 + VB-ENG-002.
    """
    cursor = conn.cursor()

    # narrative_blocks (para handle math y FK)
    for b in narrative_blocks:
        cursor.execute(
            "INSERT INTO narrative_blocks "
            "(block_id, project_id, block_index, text_original, text_normalized, "
            " intent, pacing, duration_seconds, handle_before, handle_after) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                b["block_id"],
                project_id,
                b["block_index"],
                b["text_original"],
                b["text_normalized"],
                b["intent"],
                b["pacing"],
                b["duration_seconds"],
                b["handle_before"],
                b["handle_after"],
            ),
        )

    # Evento NarrativeProcessingCompleted (transporta el modelo completo)
    cursor.execute(
        "INSERT INTO project_journal (project_id, event_type, payload_json) "
        "VALUES (?, ?, ?)",
        (project_id, "NarrativeProcessingCompleted",
         json.dumps({
             "narrative_model": {
                 "project_id": project_id,
                 "narrative_version": "1.0",
                 "global_metadata": {"detected_language": "es"},
                 "narrative_blocks": narrative_blocks,
             },
             "persisted": True,
         }, ensure_ascii=False)),
    )

    # Evento StoryboardGenerationCompleted (transporta el storyboard)
    cursor.execute(
        "INSERT INTO project_journal (project_id, event_type, payload_json) "
        "VALUES (?, ?, ?)",
        (project_id, "StoryboardGenerationCompleted",
         json.dumps({
             "storyboard_model": {
                 "project_id": project_id,
                 "storyboard_version": "1.0",
                 "scenes": scenes,
             },
             "persisted": True,
         }, ensure_ascii=False)),
    )
    conn.commit()


def _inject_asset(conn, *, asset_id: str, resource_type: str = "VIDEO",
                  duration: float = 10.0, width: int = 1920, height: int = 1080,
                  status: str = "COMPLETED", file_path: str = None) -> None:
    """Inserta un asset COMPLETED (o el estado indicado) en la tabla assets."""
    conn.execute(
        "INSERT OR REPLACE INTO assets "
        "(asset_id, resource_type, provider_id, file_path, file_size_mb, "
        " duration_seconds, resolution_width, resolution_height, "
        " license_type, download_status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (asset_id, resource_type, "TEST", file_path or f"downloads/{asset_id}.mp4",
         1.0, duration, width, height, "PUBLIC_DOMAIN", status),
    )
    conn.commit()


def _link_asset_to_block(conn, project_id: str, block_id: str, asset_id: str):
    """Inyecta un evento ResourceSelected (asociacion block <-> asset)."""
    conn.execute(
        "INSERT INTO project_journal (project_id, event_type, payload_json) "
        "VALUES (?, ?, ?)",
        (project_id, "ResourceSelected",
         json.dumps({"block_id": block_id, "asset_id": asset_id, "cached": False})),
    )
    conn.commit()


def _scene(block_id: str, index: int, start: float, end: float,
           resource_type: str = "VIDEO"):
    return {
        "scene_id": f"SCN-{index:04d}",
        "associated_block_id": block_id,
        "index": index,
        "timing": {
            "start_seconds": start,
            "end_seconds": end,
            "nominal_duration": round(end - start, 3),
        },
        "visual_specification": {
            "resource_type_target": resource_type,
            "aesthetic_profile": "TECH_CYBERPUNK",
            "visual_context": {
                "shot_size": "CLOSE_UP",
                "camera_movement": "STATIC",
                "lighting": "LOW_KEY_NEON",
                "dominant_color_palette": ["#0F172A", "#00F0FF", "#EF4444"],
            },
            "visual_idea": {
                "idea_id": f"VI-{index:03d}",
                "description": "Descripcion de prueba.",
                "visual_complexity": 3,
                "pacing_speed": "FAST",
            },
        },
    }


def _block(block_id: str, index: int, text: str, start: float, end: float,
           handle_before: float = 1.5, handle_after: float = 2.0):
    return {
        "block_id": block_id,
        "block_index": index,
        "text_original": text,
        "text_normalized": text.lower(),
        "intent": "NARRATION",
        "pacing": "MEDIUM",
        "duration_seconds": round(end - start, 3),
        "handle_before": handle_before,
        "handle_after": handle_after,
        # Campos del contrato JSON del Narrative Model (para el diario)
        "index": index,
        "time_range": {"start_seconds": start, "end_seconds": end},
    }


async def run_tests():
    db_path = "test_timeline_project.db"
    _clean_db(db_path)

    print("Inicializando base de datos para pruebas del Timeline Engine...")
    db = ProjectDatabase(db_path)
    db.create_schema()
    conn = db.get_connection()

    engine = TimelineIntelligenceEngine(db)

    # ==================================================================
    # PRUEBA 1 — E2E Storyboard + asset COMPLETED -> Timeline Model
    # ==================================================================
    print("\n--- PRUEBA 1: Ensamblado E2E de Timeline Model ---")
    project_id = "proj_timeline_e2e"
    _insert_project(cursor=conn.cursor(), conn=conn, project_id=project_id,
                    name="Timeline E2E", aspect_ratio="16:9")

    blocks = [
        _block("proj_timeline_e2e:NB-001", 0,
               "Un atacante abre tu sesion en segundos.",
               start=0.0, end=4.0, handle_before=1.5, handle_after=2.0),
    ]
    scenes = [_scene(blocks[0]["block_id"], 1, 0.0, 4.0)]
    _seed_storyboard(conn, project_id, scenes, blocks)

    # Asset COMPLETED asociado al bloque
    _inject_asset(conn, asset_id="asset-001", duration=12.0,
                  width=1920, height=1080)
    _link_asset_to_block(conn, project_id, blocks[0]["block_id"], "asset-001")

    timeline = await engine.assemble(project_id, captions_enabled=True)

    assert timeline["project_id"] == project_id
    assert timeline["version_id"] >= 1
    assert timeline["clip_count"] >= 1
    assert timeline["track_summary"]["video_broll"] == 1
    print(f"  version_id={timeline['version_id']}, clips={timeline['clip_count']}, "
          f"broll={timeline['track_summary']['video_broll']}, "
          f"titulos={timeline['track_summary']['video_titles']}")

    # Persistencia: al menos 1 fila en timeline_clips + 1 version
    cur = conn.execute(
        "SELECT COUNT(*) FROM timeline_clips WHERE version_id = ?",
        (timeline["version_id"],),
    )
    assert cur.fetchone()[0] == timeline["clip_count"], \
        "El numero de clips en DB debe coincidir con el modelo."

    cur = conn.execute(
        "SELECT commit_message FROM project_versions WHERE version_id = ?",
        (timeline["version_id"],),
    )
    assert cur.fetchone()[0] == "Timeline assembly"

    # Eventos de dominio publicados
    cur = conn.execute(
        "SELECT event_type FROM project_journal WHERE project_id = ? "
        "AND event_type IN ('TimelineAssemblyStarted', "
        "'TimelineSincronizacionCompletada', 'TimelineModelCreated')",
        (project_id,),
    )
    events = {r[0] for r in cur.fetchall()}
    assert {
        "TimelineAssemblyStarted",
        "TimelineSincronizacionCompletada",
        "TimelineModelCreated",
    }.issubset(events), f"Faltan eventos del Timeline: {events}"
    print("  Eventos de dominio presentes y persistencia verificada.")

    # Idempotencia: no reensamblar un proyecto completado
    try:
        await engine.assemble(project_id)
        print("Error: se permitio reensamblar un Timeline ya completado.")
        sys.exit(1)
    except ValueError as e:
        print(f"  Idempotencia OK: {e}")
    print("  Prueba 1 EXITOSA.")

    # ==================================================================
    # PRUEBA 2 — Handle math exacto (ejemplo numerico del spec)
    # ==================================================================
    print("\n--- PRUEBA 2: Handle math (corte no destructivo) ---")
    # Spec §2.2: Trequired=3.5, hb=1.5, ha=1.5, start=15.0
    hm = compute_handle_math(
        start_seconds_scene=15.0, t_required=3.5,
        handle_before=1.5, handle_after=1.5, asset_duration=None,
    )
    assert hm.Tfile == 6.5, f"Tfile esperado 6.5, obtenido {hm.Tfile}"
    assert hm.clip_in == 1.5, f"clip_in esperado 1.5, obtenido {hm.clip_in}"
    assert hm.clip_out == 5.0, f"clip_out esperado 5.0, obtenido {hm.clip_out}"
    assert hm.timeline_start == 15.0
    assert hm.timeline_end == 18.5
    assert hm.reduced is False
    print(f"  clip_in={hm.clip_in}, clip_out={hm.clip_out}, "
          f"timeline=[{hm.timeline_start},{hm.timeline_end}]")

    # En DB: verificar el clip de B-Roll de la prueba 1
    cur = conn.execute(
        "SELECT clip_in, clip_out, timeline_start, timeline_end "
        "FROM timeline_clips WHERE track_lane = ? AND version_id = ? "
        "ORDER BY timeline_start LIMIT 1",
        (LANE_VIDEO_BROLL, timeline["version_id"]),
    )
    row = cur.fetchone()
    assert row is not None, "Debe existir un clip de Video Track 1."
    # Bloque: Trequired=4.0, hb=1.5, ha=2.0 => clip_in=1.5, clip_out=5.5
    assert row[0] == 1.5, f"clip_in en DB esperado 1.5, obtenido {row[0]}"
    assert row[1] == 5.5, f"clip_out en DB esperado 5.5, obtenido {row[1]}"
    assert row[2] == 0.0 and row[3] == 4.0
    print("  Prueba 2 EXITOSA (handle math reproducido en DB).")

    # ==================================================================
    # PRUEBA 3 — Auto-reframe 9:16 (escala 1.778)
    # ==================================================================
    print("\n--- PRUEBA 3: Auto-reframe 9:16 ---")
    reframe = AutoReframeService()
    t_v = reframe.compute(aspect_ratio="9:16", resource_is_horizontal=True)
    assert abs(t_v.scale_factor - SCALE_VERTICAL) < 1e-3
    assert t_v.reframe_applied is True
    assert t_v.position_offset_x == 0.0  # centrado (Xinterest=0.5)

    # Sin reframe para 16:9 o recurso vertical
    t_h = reframe.compute(aspect_ratio="16:9", resource_is_horizontal=True)
    assert t_h.reframe_applied is False
    assert t_h.scale_factor == 1.0

    # Proyecto 9:16 en DB: scale_factor se persiste en el clip
    project_id_v = "proj_timeline_vertical"
    _insert_project(cursor=conn.cursor(), conn=conn, project_id=project_id_v,
                    name="Timeline Vertical", aspect_ratio="9:16")
    blocks_v = [_block(f"{project_id_v}:NB-001", 0, "Texto vertical corto.",
                       start=0.0, end=3.0)]
    scenes_v = [_scene(blocks_v[0]["block_id"], 1, 0.0, 3.0)]
    _seed_storyboard(conn, project_id_v, scenes_v, blocks_v)
    _inject_asset(conn, asset_id="asset-v1", duration=8.0,
                  width=1920, height=1080)  # horizontal
    _link_asset_to_block(conn, project_id_v, blocks_v[0]["block_id"], "asset-v1")

    timeline_v = await engine.assemble(project_id_v, captions_enabled=False)
    cur = conn.execute(
        "SELECT scale_factor FROM timeline_clips WHERE track_lane = ? "
        "AND version_id = ?",
        (LANE_VIDEO_BROLL, timeline_v["version_id"]),
    )
    sf = cur.fetchone()[0]
    assert abs(sf - SCALE_VERTICAL) < 1e-3, \
        f"scale_factor esperado ~{SCALE_VERTICAL}, obtenido {sf}"
    print(f"  scale_factor persistido en clip 9:16: {sf}")
    print("  Prueba 3 EXITOSA.")

    # ==================================================================
    # PRUEBA 4 — Regla 1: gap-fill de Video Track 1 (sin asset)
    # ==================================================================
    print("\n--- PRUEBA 4: Regla 1 (gap-fill con placeholder) ---")
    project_id_gap = "proj_timeline_gap"
    _insert_project(cursor=conn.cursor(), conn=conn, project_id=project_id_gap,
                    name="Timeline Gap", aspect_ratio="16:9")
    # Tres bloques consecutivos: el del medio NO tendra asset
    blocks_gap = [
        _block(f"{project_id_gap}:NB-001", 0, "Inicio de la historia.",
               start=0.0, end=3.0),
        _block(f"{project_id_gap}:NB-002", 1, "Desarrollo sin recurso.",
               start=3.0, end=6.0),
        _block(f"{project_id_gap}:NB-003", 2, "Cierre de la historia.",
               start=6.0, end=9.0),
    ]
    scenes_gap = [_scene(b["block_id"], i + 1, b["time_range"]["start_seconds"],
                         b["time_range"]["end_seconds"])
                  for i, b in enumerate(blocks_gap)]
    _seed_storyboard(conn, project_id_gap, scenes_gap, blocks_gap)

    # Solo se inyectan assets para los bloques 1 y 3 (hueco en el 2)
    _inject_asset(conn, asset_id="asset-gap1", duration=10.0)
    _inject_asset(conn, asset_id="asset-gap3", duration=10.0)
    _link_asset_to_block(conn, project_id_gap, blocks_gap[0]["block_id"], "asset-gap1")
    _link_asset_to_block(conn, project_id_gap, blocks_gap[2]["block_id"], "asset-gap3")
    # El bloque 2 queda intencionalmente sin ResourceSelected

    timeline_gap = await engine.assemble(project_id_gap, captions_enabled=False)
    cur = conn.execute(
        "SELECT clip_id, asset_id, timeline_start, timeline_end "
        "FROM timeline_clips WHERE track_lane = ? AND version_id = ? "
        "ORDER BY timeline_start",
        (LANE_VIDEO_BROLL, timeline_gap["version_id"]),
    )
    v1_clips = cur.fetchall()
    assert len(v1_clips) == 3, \
        "Video Track 1 debe tener un clip por bloque (3), incluido el placeholder."

    # El clip del medio debe ser placeholder
    middle = v1_clips[1]
    assert middle[1].startswith("PLACEHOLDER:"), \
        f"El bloque sin asset debe rellenarse con placeholder, no con {middle[1]}."
    print(f"  Clip del medio (placeholder): asset_id={middle[1]}")

    # Continuidad: sin gaps ni solapes en Video Track 1
    prev_end = v1_clips[0][3]
    for clip in v1_clips[1:]:
        # El siguiente debe iniciar donde termino el anterior (sin hueco)
        assert abs(clip[2] - prev_end) < 1e-6, \
            f"Gap/solape en Video Track 1: clip inicia {clip[2]} != {prev_end}."
        prev_end = clip[3]
    print(f"  Continuidad Video Track 1: 0->{prev_end}s sin huecos.")
    print("  Prueba 4 EXITOSA.")

    # ==================================================================
    # PRUEBA 5 — Caso de borde: asset con duracion insuficiente
    # ==================================================================
    print("\n--- PRUEBA 5: Handles reducidos (asset corto) ---")
    project_id_short = "proj_timeline_short"
    _insert_project(cursor=conn.cursor(), conn=conn, project_id=project_id_short,
                    name="Timeline Short", aspect_ratio="16:9")
    blocks_short = [_block(f"{project_id_short}:NB-001", 0,
                           "Bloque con asset mas corto que lo requerido.",
                           start=0.0, end=4.0, handle_before=1.5, handle_after=2.0)]
    scenes_short = [_scene(blocks_short[0]["block_id"], 1, 0.0, 4.0)]
    _seed_storyboard(conn, project_id_short, scenes_short, blocks_short)

    # Asset de solo 4.0s: insuficiente para Trequired(4.0) + handle_before(1.5) = 5.5
    _inject_asset(conn, asset_id="asset-short", duration=4.0, width=1920, height=1080)
    _link_asset_to_block(conn, project_id_short, blocks_short[0]["block_id"], "asset-short")

    timeline_short = await engine.assemble(project_id_short, captions_enabled=False)

    # clip_in debe ser 0.0 y debe existir el evento HandlesReducedWarning
    cur = conn.execute(
        "SELECT clip_in FROM timeline_clips WHERE track_lane = ? "
        "AND version_id = ?",
        (LANE_VIDEO_BROLL, timeline_short["version_id"]),
    )
    clip_in_db = cur.fetchone()[0]
    assert clip_in_db == 0.0, \
        f"Caso de borde: clip_in debe ser 0.0, obtenido {clip_in_db}."

    cur = conn.execute(
        "SELECT payload_json FROM project_journal "
        "WHERE project_id = ? AND event_type = 'HandlesReducedWarning'",
        (project_id_short,),
    )
    warn = cur.fetchone()
    assert warn is not None, "Debe publicarse el evento HandlesReducedWarning."
    payload = json.loads(warn[0])
    assert payload["block_id"] == blocks_short[0]["block_id"]
    assert any("Handles reducidos" in w for w in timeline_short["warnings"])
    print(f"  clip_in reducido a 0.0, advertencia registrada: "
          f"'{timeline_short['warnings'][0]}'")
    print("  Prueba 5 EXITOSA.")

    # ==================================================================
    # PRUEBA 6 — Captioning Agent: micro-segmentos sin colision
    # ==================================================================
    print("\n--- PRUEBA 6: Captioning Agent (Video Track 2) ---")
    agent = CaptioningAgent()
    # Texto con muchas palabras para forzar varios micro-segmentos
    text = "uno dos tres cuatro cinco seis siete ocho nueve diez"
    segments = agent.segment(text, block_start=0.0, block_end=5.0)
    assert len(segments) > 1, "Debe generar varios micro-segmentos."
    for seg in segments:
        assert seg.word_count <= MAX_CAPTION_WORDS, \
            f"Segmento excede {MAX_CAPTION_WORDS} palabras: {seg.text}"
        dur = seg.timeline_end - seg.timeline_start
        assert dur <= MAX_CAPTION_SECONDS + 1e-6, \
            f"Segmento excede {MAX_CAPTION_SECONDS}s: {dur}"

    # Anti-colision: cada segmento termina antes del inicio del siguiente
    for a, b in zip(segments, segments[1:]):
        assert b.timeline_start >= a.timeline_end - 1e-6, \
            f"Colision de subtitulos: {a.text} solapa {b.text}."
    print(f"  Segmentos generados: {len(segments)} "
          f"(max {MAX_CAPTION_WORDS} palabras, sin solapes).")

    # En DB: los clips de subtitulo estan en lane 2 (verificar con la prueba 1)
    cur = conn.execute(
        "SELECT track_lane, COUNT(*) FROM timeline_clips "
        "WHERE version_id = ? AND track_lane = ? GROUP BY track_lane",
        (timeline["version_id"], LANE_VIDEO_TITLES),
    )
    row = cur.fetchone()
    assert row is not None, "Deben existir clips de subtitulo en Video Track 2."
    assert row[1] >= 1
    print(f"  Clips de subtitulo en Video Track 2 (prueba 1): {row[1]}")
    print("  Prueba 6 EXITOSA.")

    db.close()
    print("\n¡Todas las validaciones del Timeline Intelligence Engine pasaron!")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    asyncio.run(run_tests())


if __name__ == "__main__":
    main()
