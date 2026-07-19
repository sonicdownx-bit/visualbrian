import asyncio
import os
import sys
import sqlite3
import json
import yt_dlp
from yt_dlp.utils import download_range_func
from env_utils import get_yt_dlp_runtime_options, setup_environment

class AssetManager:
    def __init__(self, db):
        setup_environment()
        self.db = db

    def _get_block_info_for_asset(self, cursor, asset_id: str):
        """Busca el block_id y los metadatos de handles asociados a un asset_id en el diario de eventos."""
        cursor.execute("""
            SELECT project_id, payload_json FROM project_journal 
            WHERE event_type = 'ResourceSelected' 
            ORDER BY event_id DESC
        """)
        rows = cursor.fetchall()
        for proj_id, payload_str in rows:
            try:
                payload = json.loads(payload_str)
                if payload.get('asset_id') == asset_id:
                    block_id = payload.get('block_id')
                    if block_id:
                        # Consultar tabla narrative_blocks
                        cursor.execute("""
                            SELECT duration_seconds, handle_before, handle_after 
                            FROM narrative_blocks WHERE block_id = ?
                        """, (block_id,))
                        block_row = cursor.fetchone()
                        if block_row:
                            return proj_id, block_id, block_row[0], block_row[1], block_row[2]
            except Exception:
                continue
        return None, None, 10.0, 1.5, 2.0  # Valores por defecto si no se encuentra

    async def process_pending_assets(self, start_offset: float = 10.0):
        """Busca assets con estado 'PENDING', los descarga y los corta usando yt-dlp y ffmpeg."""
        conn = self.db.get_connection()
        cursor = conn.cursor()

        # 1. Buscar assets en estado PENDING
        cursor.execute("""
            SELECT asset_id, file_path, provider_id, duration_seconds 
            FROM assets 
            WHERE download_status = 'PENDING'
        """)
        pending_assets = cursor.fetchall()

        if not pending_assets:
            print("No hay recursos pendientes por descargar.")
            return

        print(f"Detectados {len(pending_assets)} recurso(s) pendiente(s) de descarga.")

        for asset_id, file_path, provider_id, duration_sec in pending_assets:
            # Resolver información del bloque narrativo
            proj_id, block_id, duration_req, handle_before, handle_after = self._get_block_info_for_asset(cursor, asset_id)
            
            # Duración total del archivo recortado: Tfile = Trequired + handle_before + handle_after
            t_file = duration_req + handle_before + handle_after
            
            # Si el video de origen es más corto que start_offset + t_file, ajustamos el inicio a 0.0
            actual_start = start_offset
            if duration_sec and duration_sec < (actual_start + t_file):
                actual_start = 0.0
                
            actual_end = actual_start + t_file
            
            print(f"\nProcesando asset '{asset_id}' ({provider_id}) para bloque '{block_id}':")
            print(f"  Rango de descarga: {actual_start}s a {actual_end}s (Duración: {t_file}s)")

            # Cambiar estado a IN_PROGRESS (Auto-Recovery)
            cursor.execute("UPDATE assets SET download_status = 'IN_PROGRESS' WHERE asset_id = ?", (asset_id,))
            conn.commit()

            # Asegurar que el directorio de salida existe
            abs_file_path = os.path.abspath(file_path)
            os.makedirs(os.path.dirname(abs_file_path), exist_ok=True)

            # Configurar opciones de descarga de yt-dlp
            download_opts = {
                'format': 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best',
                'outtmpl': abs_file_path,
                'noplaylist': True,
                'download_ranges': download_range_func(None, [(actual_start, actual_end)]),
                'force_keyframes_at_cuts': True,
                'quiet': True,
            }
            download_opts.update(get_yt_dlp_runtime_options())

            url = f"https://www.youtube.com/watch?v={asset_id}" if provider_id == "YOUTUBE" else asset_id

            def download_asset():
                with yt_dlp.YoutubeDL(download_opts) as ydl:
                    ydl.download([url])

            try:
                # Ejecutar descarga e hilo dedicado de forma asíncrona
                await asyncio.to_thread(download_asset)

                # Verificar si el archivo se creó correctamente
                if os.path.exists(abs_file_path):
                    # Obtener tamaño del archivo en MB
                    file_size_bytes = os.path.getsize(abs_file_path)
                    file_size_mb = round(file_size_bytes / (1024 * 1024), 2)

                    # Actualizar estado a COMPLETED en base de datos.
                    # IMPORTANTE: guardar la ruta ABSOLUTA del archivo (no la
                    # relativa 'downloads/...'). Si se guarda relativa, el export
                    # engine no la encuentra al resolver desde otro CWD y exporta
                    # el clip como offline (bug: videos invisibles en DaVinci).
                    cursor.execute("""
                        UPDATE assets
                        SET download_status = 'COMPLETED', file_size_mb = ?, file_path = ?
                        WHERE asset_id = ?
                    """, (file_size_mb, abs_file_path, asset_id))

                    # Registrar evento 'VideoDescargado' en el diario (Auditoría)
                    cursor.execute("""
                        INSERT INTO project_journal (project_id, event_type, payload_json)
                        VALUES (?, 'VideoDescargado', ?)
                    """, (
                        proj_id or "unknown_proj",
                        json.dumps({
                            'block_id': block_id,
                            'asset_id': asset_id,
                            'file_path': abs_file_path,
                            'file_size_mb': file_size_mb,
                            'duration_seconds': t_file
                        })
                    ))
                    conn.commit()
                    print(f"Descarga y corte exitosos: '{abs_file_path}' ({file_size_mb} MB)")
                else:
                    raise FileNotFoundError(f"El archivo descargado no se encuentra en: {abs_file_path}")

            except Exception as e:
                print(f"Error descargando asset '{asset_id}': {e}", file=sys.stderr)
                # Revertir estado a FAILED en la base de datos
                cursor.execute("UPDATE assets SET download_status = 'FAILED' WHERE asset_id = ?", (asset_id,))
                conn.commit()
