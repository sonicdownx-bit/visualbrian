import sqlite3
import os
import json

class ProjectDatabase:
    def __init__(self, db_path):
        self.db_path = db_path
        self.conn = None
        self.connect()

    def connect(self):
        """Conecta a la base de datos y configura los PRAGMAs obligatorios."""
        # Asegurar que el directorio padre existe
        parent_dir = os.path.dirname(self.db_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
            
        self.conn = sqlite3.connect(self.db_path)
        
        # Modo de registro obligatorio según VB-ENG-007 (Sección 5.1)
        self.conn.execute("PRAGMA journal_mode = WAL;")
        self.conn.execute("PRAGMA synchronous = NORMAL;")
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self.conn.commit()

    def get_connection(self):
        return self.conn

    def create_schema(self):
        """Crea el esquema físico oficial definido en VB-ENG-007."""
        cursor = self.conn.cursor()

        # 1. Tabla de Metadatos del Proyecto (Configuración Global)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS project_metadata (
            project_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            aspect_ratio TEXT NOT NULL DEFAULT '16:9',
            frame_rate REAL NOT NULL DEFAULT 24.0,
            project_profile TEXT NOT NULL, -- e.g., 'DOCUMENTARY', 'GAMER', 'TUTORIAL'
            current_state TEXT NOT NULL DEFAULT 'IDEA', -- e.g., 'IDEA', 'PREPARATION'
            privacy_mode TEXT NOT NULL DEFAULT 'LOCAL_ONLY'
        );
        """)

        # 2. Tabla de Bloques Narrativos (Persistencia de VB-DOM-002)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS narrative_blocks (
            block_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            block_index INTEGER NOT NULL,
            text_original TEXT NOT NULL,
            text_normalized TEXT NOT NULL,
            intent TEXT NOT NULL,
            pacing TEXT NOT NULL,
            duration_seconds REAL NOT NULL,
            handle_before REAL NOT NULL DEFAULT 1.5,
            handle_after REAL NOT NULL DEFAULT 2.0,
            FOREIGN KEY (project_id) REFERENCES project_metadata(project_id) ON DELETE CASCADE
        );
        """)

        # 3. Tabla de Conceptos Visuales (Persistencia de VB-DOM-003)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS visual_concepts (
            concept_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            abstraction_level TEXT NOT NULL
        );
        """)

        # 4. Tabla de Relación entre Bloques y Conceptos (N a N)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS block_concepts (
            block_id TEXT NOT NULL,
            concept_id TEXT NOT NULL,
            importance_level INTEGER NOT NULL DEFAULT 3,
            PRIMARY KEY (block_id, concept_id),
            FOREIGN KEY (block_id) REFERENCES narrative_blocks(block_id) ON DELETE CASCADE,
            FOREIGN KEY (concept_id) REFERENCES visual_concepts(concept_id) ON DELETE RESTRICT
        );
        """)

        # 5. Tabla de Recursos Físicos Descargados (Persistencia de VB-DOM-DICT)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS assets (
            asset_id TEXT PRIMARY KEY,
            resource_type TEXT NOT NULL, -- e.g., 'VIDEO', 'IMAGE', 'AUDIO'
            provider_id TEXT NOT NULL, -- e.g., 'PEXELS', 'NASA_ARCHIVE', 'LOCAL', 'YOUTUBE'
            file_path TEXT NOT NULL UNIQUE,
            file_size_mb REAL NOT NULL,
            duration_seconds REAL,
            resolution_width INTEGER,
            resolution_height INTEGER,
            license_type TEXT NOT NULL,
            download_status TEXT NOT NULL DEFAULT 'PENDING'
        );
        """)

        # 6. Tabla de Versiones del Proyecto (Control Inmutable)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS project_versions (
            version_id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            author TEXT NOT NULL,
            commit_message TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES project_metadata(project_id) ON DELETE CASCADE
        );
        """)

        # 7. Tabla de Clips colocados en la Línea de Tiempo (Relaciona Versiones, Bloques y Assets)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS timeline_clips (
            clip_id TEXT PRIMARY KEY,
            block_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            version_id INTEGER NOT NULL,
            track_lane INTEGER NOT NULL DEFAULT 1, -- Capas del timeline
            timeline_start REAL NOT NULL,
            timeline_end REAL NOT NULL,
            clip_in REAL NOT NULL, -- Punto de entrada no destructivo
            clip_out REAL NOT NULL, -- Punto de salida no destructivo
            scale_factor REAL NOT NULL DEFAULT 1.0,
            position_offset_x REAL NOT NULL DEFAULT 0.0,
            position_offset_y REAL NOT NULL DEFAULT 0.0,
            FOREIGN KEY (block_id) REFERENCES narrative_blocks(block_id) ON DELETE CASCADE,
            FOREIGN KEY (asset_id) REFERENCES assets(asset_id) ON DELETE RESTRICT,
            FOREIGN KEY (version_id) REFERENCES project_versions(version_id) ON DELETE CASCADE
        );
        """)

        # 8. Tabla de Diario del Proyecto (Project Journal / VB-ENG-000)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS project_journal (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            event_type TEXT NOT NULL, -- e.g., 'NarrativeNormalized', 'VideoDescargado'
            payload_json TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES project_metadata(project_id) ON DELETE CASCADE
        );
        """)

        self.conn.commit()

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None
