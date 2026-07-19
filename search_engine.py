import asyncio
import os
import sys
import sqlite3
import json
import math
from abc import ABC, abstractmethod
from typing import Dict, List, Any
from collections import Counter
import yt_dlp
from env_utils import get_yt_dlp_runtime_options, setup_environment

# --- Interfaz Base y Auxiliares ---

class SearchProvider(ABC):
    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Devuelve el identificador único del proveedor."""
        pass
    
    @abstractmethod
    async def search(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Ejecuta la consulta asíncrona contra la API del proveedor externo."""
        pass
    
    @abstractmethod
    def parse_metadata(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        """Toma el JSON crudo del proveedor y lo normaliza bajo el contrato común."""
        pass
    
    @abstractmethod
    def validate_license(self, raw_data: Dict[str, Any]) -> str:
        """Evalúa las políticas de derechos de autor y devuelve un string estándar."""
        pass


def calculate_cosine_similarity(list1: List[str], list2: List[str]) -> float:
    words1 = [str(x).lower().strip() for x in list1 if x]
    words2 = [str(x).lower().strip() for x in list2 if x]
    
    if not words1 or not words2:
        return 0.0
        
    c1 = Counter(words1)
    c2 = Counter(words2)
    
    intersection = set(c1.keys()) & set(c2.keys())
    numerator = sum(c1[x] * c2[x] for x in intersection)
    
    sum1 = sum(c1[x]**2 for x in c1.keys())
    sum2 = sum(c2[x]**2 for x in c2.keys())
    denominator = math.sqrt(sum1) * math.sqrt(sum2)
    
    if not denominator:
        return 0.0
    return numerator / denominator


def calculate_resolution_score(width: int, height: int) -> float:
    if not width and not height:
        return 40.0  # Por defecto asumimos calidad estándar (720p) si es desconocido
    w = width or 0
    h = height or 0
    if w >= 3840 or h >= 2160:
        return 100.0
    elif w >= 1920 or h >= 1080:
        return 80.0
    elif w >= 1280 or h >= 720:
        return 40.0
    else:
        return 0.0


def calculate_license_score(candidate_license: str) -> float:
    if candidate_license in ('PUBLIC_DOMAIN', 'CC0'):
        return 100.0
    elif candidate_license == 'CC_BY':
        return 80.0
    else:
        return 50.0  # Compatible pero comercial estándar o no especificado


# --- Proveedor Concreto: YouTube ---

class YouTubeSearchProvider(SearchProvider):
    @property
    def provider_id(self) -> str:
        return "YOUTUBE"
        
    async def search(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        setup_environment()
        search_query = f"ytsearch{limit}:{query}"
        search_opts = {
            'noplaylist': True,
            'quiet': True,
            'ignoreerrors': True,
            'skip_download': True,
            'extract_flat': False, # Necesitamos información detallada para calificar
        }
        search_opts.update(get_yt_dlp_runtime_options())
        
        def run_search():
            with yt_dlp.YoutubeDL(search_opts) as ydl:
                return ydl.extract_info(search_query, download=False)
                
        try:
            # Ejecución en un hilo asíncrono
            info = await asyncio.to_thread(run_search)
            if not info or 'entries' not in info:
                return []
            return [entry for entry in info['entries'] if entry]
        except Exception as e:
            # Regla 3: Aislamiento de Errores por Proveedor
            print(f"Advertencia: Error en YouTubeSearchProvider al buscar '{query}': {e}", file=sys.stderr)
            return []
            
    def parse_metadata(self, raw_data: Dict[str, Any]) -> Dict[str, Any]:
        tags = raw_data.get('tags', []) or []
        if not tags:
            # Si no hay tags, los extraemos de las palabras del título
            title_words = [w.lower() for w in raw_data.get('title', '').split() if len(w) > 3]
            tags.extend(title_words)
            
        license_str = self.validate_license(raw_data)
        
        return {
            'id': raw_data.get('id'),
            'title': raw_data.get('title', 'Video sin título'),
            'url': raw_data.get('webpage_url') or raw_data.get('url'),
            'duration': raw_data.get('duration'),
            'resolution_width': raw_data.get('width'),
            'resolution_height': raw_data.get('height'),
            'license': license_str,
            'tags': tags,
            'raw': raw_data
        }
        
    def validate_license(self, raw_data: Dict[str, Any]) -> str:
        license_field = (raw_data.get('license', '') or '').lower()
        description = (raw_data.get('description', '') or '').lower()
        
        if 'creative commons' in license_field or 'cc-by' in license_field or 'creative commons' in description:
            return 'CC_BY'
        elif 'public domain' in license_field or 'public domain' in description or 'cc0' in description:
            return 'PUBLIC_DOMAIN'
        return 'COMMERCIAL_COMPATIBLE'


# --- Algoritmo de Calificación (Resource Ranking) ---

class ResourceRanking:
    def __init__(self, w_rel=0.40, w_res=0.30, w_dur=0.20, w_lic=0.10):
        self.w_rel = w_rel
        self.w_res = w_res
        self.w_dur = w_dur
        self.w_lic = w_lic
        
    def score(self, candidate: Dict[str, Any], visual_concepts: List[str], duration_req: float, handle_before: float, handle_after: float) -> float:
        # T_target
        t_target = duration_req + handle_before + handle_after
        t_asset = candidate.get('duration')
        
        # 1. Cumplimiento de Duración y Márgenes (Invariante Estricta)
        if not t_asset or t_asset < duration_req:
            return 0.0  # Decae inmediatamente a 0 (inutilizable)
            
        if t_asset >= t_target:
            score_dur = 100.0
        else:
            score_dur = 40.0
            
        # 2. Relevancia Semántica (Coseno)
        candidate_words = list(candidate.get('tags', []))
        title = candidate.get('title', '')
        title_words = [w.lower() for w in title.split() if w.isalnum() and len(w) > 3]
        candidate_words.extend(title_words)
        
        score_rel = calculate_cosine_similarity(visual_concepts, candidate_words) * 100.0
        
        # 3. Calidad de Resolución
        score_res = calculate_resolution_score(candidate.get('resolution_width'), candidate.get('resolution_height'))
        
        # 4. Validación de Licencia
        score_lic = calculate_license_score(candidate.get('license'))
        
        # Puntuación final ponderada
        final_score = (self.w_rel * score_rel) + (self.w_res * score_res) + (self.w_dur * score_dur) + (self.w_lic * score_lic)
        return round(final_score, 2)


# --- Motor de Inteligencia de Búsqueda ---

class SearchIntelligenceEngine:
    def __init__(self, db, providers: List[SearchProvider] = None, ranking: ResourceRanking = None):
        self.db = db
        self.providers = providers if providers is not None else [YouTubeSearchProvider()]
        self.ranking = ranking if ranking is not None else ResourceRanking()
        
    async def search_and_acquire(self, project_id: str, block_id: str, query: str, visual_concepts: List[str], duration_req: float, handle_before: float = 1.5, handle_after: float = 2.0) -> Dict[str, Any]:
        """Coordina el flujo de búsqueda, calificación y persistencia de recursos."""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        
        # Regla 2: No Duplicación de Búsquedas Activas
        cursor.execute("""
            SELECT event_type, payload_json FROM project_journal 
            WHERE project_id = ? AND event_type IN ('SearchDispatched', 'SearchCompleted', 'ResourceSelected')
        """, (project_id,))
        events = cursor.fetchall()
        
        dispatched = set()
        completed = set()
        for etype, payload_str in events:
            try:
                payload = json.loads(payload_str)
                bid = payload.get('block_id')
                if not bid:
                    continue
                if etype == 'SearchDispatched':
                    dispatched.add(bid)
                elif etype in ('SearchCompleted', 'ResourceSelected'):
                    completed.add(bid)
            except Exception:
                continue
                
        active_searches = dispatched - completed
        if block_id in active_searches:
            raise ValueError(f"Operación denegada (Regla 2): Ya existe una búsqueda en progreso para el block_id '{block_id}'.")
            
        # Registrar evento 'SearchDispatched'
        cursor.execute("""
            INSERT INTO project_journal (project_id, event_type, payload_json)
            VALUES (?, 'SearchDispatched', ?)
        """, (project_id, json.dumps({'block_id': block_id, 'query': query, 'concepts': visual_concepts})))
        conn.commit()
        
        print(f"Búsqueda despachada para el bloque '{block_id}'...")
        
        # Fase 2: Ejecución de Búsqueda Concurrente
        tasks = []
        for provider in self.providers:
            tasks.append(provider.search(query, limit=5))
            
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        # Consolidar candidatos y normalizar
        candidates = []
        for provider, res in zip(self.providers, results):
            if isinstance(res, Exception):
                print(f"Error asíncrono en proveedor '{provider.provider_id}': {res}", file=sys.stderr)
                continue
            for item in res:
                try:
                    norm = provider.parse_metadata(item)
                    norm['provider'] = provider.provider_id
                    candidates.append(norm)
                except Exception as ex:
                    print(f"Error normalizando metadatos del candidato: {ex}", file=sys.stderr)
                    
        if not candidates:
            # Registrar que la búsqueda falló por falta de resultados
            cursor.execute("""
                INSERT INTO project_journal (project_id, event_type, payload_json)
                VALUES (?, 'SearchCompleted', ?)
            """, (project_id, json.dumps({'block_id': block_id, 'error': 'No candidates found'})))
            conn.commit()
            raise FileNotFoundError(f"No se encontraron recursos candidatos para la consulta: '{query}'")
            
        # Fase 4: Calificación y Selección (Resource Ranking)
        ranked_candidates = []
        for candidate in candidates:
            score = self.ranking.score(candidate, visual_concepts, duration_req, handle_before, handle_after)
            candidate['score'] = score
            ranked_candidates.append(candidate)
            
        # Ordenar por puntuación descendente
        ranked_candidates.sort(key=lambda x: x['score'], reverse=True)
        best_candidate = ranked_candidates[0]
        
        print(f"Candidato seleccionado: '{best_candidate['title']}' (Score: {best_candidate['score']})")
        
        # Regla 1 (Invariante de Duración Mínima)
        if best_candidate['score'] <= 0.0 or (best_candidate['duration'] and best_candidate['duration'] < duration_req):
            cursor.execute("""
                INSERT INTO project_journal (project_id, event_type, payload_json)
                VALUES (?, 'SearchCompleted', ?)
            """, (project_id, json.dumps({'block_id': block_id, 'error': 'Best candidate duration insufficient'})))
            conn.commit()
            raise ValueError(f"Regla 1 violada: El recurso seleccionado tiene duración insuficiente ({best_candidate.get('duration')}s < {duration_req}s).")
            
        # Registrar evento 'SearchCompleted'
        cursor.execute("""
            INSERT INTO project_journal (project_id, event_type, payload_json)
            VALUES (?, 'SearchCompleted', ?)
        """, (project_id, json.dumps({'block_id': block_id, 'selected_asset_id': best_candidate['id'], 'score': best_candidate['score']})))
        conn.commit()
        
        # Caché check (Recursos Existentes en Caché)
        cursor.execute("SELECT asset_id, download_status FROM assets WHERE asset_id = ?", (best_candidate['id'],))
        existing_asset = cursor.fetchone()
        
        if existing_asset:
            asset_id, status = existing_asset
            if status == 'COMPLETED':
                print(f"Recurso {asset_id} ya existe en caché ('COMPLETED'). Se omite descarga.")
                cursor.execute("""
                    INSERT INTO project_journal (project_id, event_type, payload_json)
                    VALUES (?, 'ResourceSelected', ?)
                """, (project_id, json.dumps({'block_id': block_id, 'asset_id': asset_id, 'cached': True})))
                conn.commit()
                return best_candidate
                
        # Si no existe o no está completado, crear/actualizar registro inicial como 'PENDING'
        clean_title = "".join(c for c in best_candidate['title'] if c.isalnum() or c in (' ', '-', '_')).strip()
        expected_path = os.path.join("downloads", f"{clean_title}_{best_candidate['id']}.mp4")
        
        cursor.execute("""
            INSERT OR REPLACE INTO assets (
                asset_id, resource_type, provider_id, file_path, 
                file_size_mb, duration_seconds, resolution_width, 
                resolution_height, license_type, download_status
            ) VALUES (?, 'VIDEO', ?, ?, 0.0, ?, ?, ?, ?, 'PENDING')
        """, (
            best_candidate['id'],
            best_candidate['provider'],
            expected_path,
            best_candidate['duration'],
            best_candidate['resolution_width'],
            best_candidate['resolution_height'],
            best_candidate['license']
        ))
        
        # Registrar evento final 'ResourceSelected'
        cursor.execute("""
            INSERT INTO project_journal (project_id, event_type, payload_json)
            VALUES (?, 'ResourceSelected', ?)
        """, (project_id, json.dumps({'block_id': block_id, 'asset_id': best_candidate['id'], 'cached': False})))
        conn.commit()
        
        return best_candidate
