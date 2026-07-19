import asyncio
import json
import math
import os
import re
import sys
import hashlib
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Any, Optional, Tuple

"""
DOCUMENTO DE INGENIERÍA: VB-ENG-001
Narrative Intelligence Engine (Motor de Inteligencia Narrativa)

Motor de entrada del sistema. Transforma señales no estructuradas
(texto, guion, idea) en un Narrative Model estructurado y lo persiste
en SQLite.

Diseño local-first con núcleo determinista + IA conectable por proveedor
(Principio de Sustitución, VB-ENG-000 §7). El motor nunca depende de una
IA concreta: los proveedores de embedding y análisis semántico son
intercambiables sin tocar el núcleo.
"""


# =============================================================================
# DTOs internos (Normalized Narrative y semántica por oración)
# =============================================================================

@dataclass
class Sentence:
    """Una oración tokenizada, con marcas de tiempo opcionales (audio)."""
    text: str
    start_ms: Optional[float] = None   # Marcas de tiempo en milisegundos (modo audio)
    end_ms: Optional[float] = None

    @property
    def word_count(self) -> int:
        return len([w for w in self.text.split() if w])


@dataclass
class NormalizedNarrative:
    """
    Objeto común inmutable de salida de los adaptadores de entrada.
    Es el punto de partida del pipeline de 7 fases (VB-ENG-001 §2).
    """
    source_type: str                 # 'SCRIPT', 'IDEA', 'AUDIO_MANUAL'
    language: str                    # código ISO 639-1, ej. 'es'
    sentences: List[Sentence]
    raw_text: str
    total_duration_seconds: Optional[float] = None  # Solo distinto de None en modo audio


@dataclass
class BlockSemantics:
    """Resultado del análisis semántico de una oración (Fase 5)."""
    intent: str                      # ej. 'HOOK_QUESTION', 'EXPLANATION'
    pacing: str                      # 'SLOW' | 'MEDIUM' | 'FAST'
    emotion_weights: Dict[str, float]


# =============================================================================
# Utilidades léxicas compartidas (puro Python, sin dependencias externas)
# =============================================================================

# Conectores sin significado semántico propio (para el chequeo de guion vacío)
_CONNECTORS_ES = {
    'el', 'la', 'los', 'las', 'un', 'una', 'unos', 'unas', 'y', 'o', 'u', 'de',
    'del', 'al', 'a', 'ante', 'bajo', 'con', 'contra', 'desde', 'en', 'entre',
    'hacia', 'hasta', 'para', 'por', 'según', 'sin', 'so', 'sobre', 'tras',
    'que', 'se', 'su', 'sus', 'lo', 'le', 'les', 'me', 'te', 'nos', 'os',
    'es', 'son', 'fue', 'fue', 'era', 'ser', 'estar', 'este', 'esta', 'esto',
    'estos', 'estas', 'ese', 'esa', 'eso', 'esos', 'esas', 'mi', 'tu', 'mis',
    'tus', 'pero', 'porque', 'cuando', 'como', 'donde', 'si', 'no', 'si',
}
_CONNECTORS_EN = {
    'the', 'a', 'an', 'and', 'or', 'of', 'to', 'in', 'on', 'at', 'by', 'for',
    'with', 'about', 'as', 'into', 'from', 'that', 'this', 'these', 'those',
    'is', 'are', 'was', 'were', 'be', 'been', 'being', 'it', 'its', 'he',
    'she', 'they', 'we', 'you', 'i', 'me', 'him', 'her', 'them', 'us', 'but',
    'because', 'when', 'where', 'how', 'if', 'not', 'so', 'than', 'then',
}


def _tokenize(text: str, language: str = 'es') -> List[str]:
    """Tokeniza a palabras minúsculas, descartando puntuación."""
    return [w for w in re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+", text.lower()) if len(w) > 1]


def _meaningful_words(text: str, language: str = 'es') -> List[str]:
    """Palabras con significado real, descartando conectores (VB-ENG-001 §7)."""
    connectors = _CONNECTORS_EN if language.startswith('en') else _CONNECTORS_ES
    return [w for w in _tokenize(text, language) if w not in connectors]


def _term_frequency(words: List[str]) -> Dict[str, float]:
    """Vector TF normalizado de una lista de palabras."""
    if not words:
        return {}
    count = Counter(words)
    total = sum(count.values())
    return {term: freq / total for term, freq in count.items()}


def cosine_similarity_vectors(v1: Dict[str, float], v2: Dict[str, float]) -> float:
    """
    Similitud del coseno entre dos vectores dispersos representados
    como diccionarios término -> peso. Puro Python, sin numpy.
    """
    if not v1 or not v2:
        return 0.0
    common = set(v1.keys()) & set(v2.keys())
    if not common:
        return 0.0
    dot = sum(v1[t] * v2[t] for t in common)
    norm1 = math.sqrt(sum(w * w for w in v1.values()))
    norm2 = math.sqrt(sum(w * w for w in v2.values()))
    if norm1 == 0 or norm2 == 0:
        return 0.0
    return dot / (norm1 * norm2)


# =============================================================================
# Interfaz Abstracta de los Adaptadores de Entrada (espejo de SearchProvider)
# =============================================================================

class InputAdapter(ABC):
    """
    Contrato obligatorio para todos los adaptadores de entrada de VisualBrain
    (Script, Idea, Audio). Cada adaptador traduce una señal de entrada en el
    objeto común inmutable NormalizedNarrative (VB-ENG-001 §2).
    """

    @property
    @abstractmethod
    def adapter_id(self) -> str:
        """Devuelve el identificador único del adaptador (ej. 'SCRIPT')."""
        pass

    @abstractmethod
    async def normalize(self, raw_input: Any) -> NormalizedNarrative:
        """Traduce la entrada cruda en un NormalizedNarrative."""
        pass


def _split_into_sentences(text: str) -> List[str]:
    """
    Divide un texto en oraciones por signos de puntuación fuertes y saltos
    de párrafo. Conserva texto entre comillas y evita oraciones vacías.
    """
    # Normalizar espacios y separadores
    cleaned = re.sub(r'\r\n|\r', '\n', text.strip())
    # Marcar cortes en puntuación fuerte manteniendo el delimitador
    # (... . ! ? ; y dobles saltos de línea)
    parts = re.split(r'(?<=[.!?;])\s+|\n{2,}', cleaned)
    sentences = []
    for part in parts:
        part = re.sub(r'\s+', ' ', part).strip()
        if part:
            sentences.append(part)
    return sentences


class ScriptAdapter(InputAdapter):
    """
    Adaptador de Texto / Guion (.txt / .md / cadena plana).
    Normaliza codificación UTF-8, elimina marcas de formato y divide en
    oraciones. Sin marcas de tiempo automatizadas (VB-ENG-001 §2.1).
    """

    @property
    def adapter_id(self) -> str:
        return "SCRIPT"

    async def normalize(self, raw_input: Any) -> NormalizedNarrative:
        # raw_input puede ser una ruta a archivo o una cadena de texto directa
        text = raw_input
        if isinstance(raw_input, str) and os.path.exists(raw_input):
            with open(raw_input, 'r', encoding='utf-8') as f:
                text = f.read()

        if not isinstance(text, str):
            raise ValueError("ScriptAdapter espera una cadena de texto o ruta a archivo.")

        # Eliminar marcas ligeras de Markdown / procesadores de texto
        text = text.replace('\ufeff', '')  # BOM
        # Quitar símbolos de cabecera Markdown pero conservar el texto
        text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)
        text = re.sub(r'\*{1,2}|_{1,2}', '', text)  # énfasis
        text = re.sub(r'`', '', text)  # código inline

        sentences_text = _split_into_sentences(text)
        sentences = [Sentence(text=s) for s in sentences_text]
        language = _detect_language(text)

        return NormalizedNarrative(
            source_type="SCRIPT",
            language=language,
            sentences=sentences,
            raw_text=text.strip(),
            total_duration_seconds=None,
        )


class IdeaAdapter(InputAdapter):
    """
    Adaptador de Ideas (Texto Corto). Si hay un LLM provider conectado,
    expande la idea en guion; si no, aplica una expansión determinista por
    plantilla (intro + desarrollo + cierre) para no entregar un modelo vacío
    (VB-ENG-001 §2.1). La IA es colaborador, no arquitecto (VB-ENG-000 §10).
    """

    def __init__(self, llm_expander: Optional['LLMExpander'] = None):
        self.llm_expander = llm_expander

    @property
    def adapter_id(self) -> str:
        return "IDEA"

    async def normalize(self, raw_input: Any) -> NormalizedNarrative:
        if not isinstance(raw_input, str) or not raw_input.strip():
            raise ValueError("IdeaAdapter espera una cadena de texto no vacía.")

        idea = raw_input.strip()

        # Si hay un expansor LLM conectado, delegar la expansión
        if self.llm_expander is not None:
            try:
                expanded = await self.llm_expander.expand(idea)
                if expanded and expanded.strip():
                    idea = expanded.strip()
                    print("[Narrative] ✓ Idea expandida con LLM conectado correctamente.")
                else:
                    print("[Narrative] ⚠️ El LLM devolvió una respuesta vacía; "
                          "usando plantilla determinista.", file=sys.stderr)
            except Exception as e:
                # Mensaje claro y visible para que el usuario sepa que la IA falló
                # (ej. error 429 de cuota, key inválida, sin red) y no crea que se usó.
                print("=" * 60, file=sys.stderr)
                print(f"[Narrative] ❌ LA IA FALLÓ y no se pudo usar: {e}", file=sys.stderr)
                print("[Narrative]    Cayendo a plantilla determinista (sin IA real).", file=sys.stderr)
                print("[Narrative]    Revisa tu API key y la cuota del proveedor.", file=sys.stderr)
                print("=" * 60, file=sys.stderr)

        # Expansión determinista por plantilla (3 arcos narrativos básicos)
        template = (
            f"¿Sabías que {idea}? "
            f"Hoy te voy a contar por qué {idea} es más importante de lo que parece. "
            f"Para empezar, {idea} cambia la forma en que entendemos el tema. "
            f"Por eso, {idea} es algo que vale la pena conocer a fondo."
        )
        sentences_text = _split_into_sentences(template)
        sentences = [Sentence(text=s) for s in sentences_text]
        language = _detect_language(template)

        return NormalizedNarrative(
            source_type="IDEA",
            language=language,
            sentences=sentences,
            raw_text=template,
            total_duration_seconds=None,
        )


class AudioAdapter(InputAdapter):
    """
    Adaptador de Audio (Voice-Over / .wav).

    Ruta de contingencia del spec (VB-ENG-001 §7): cuando no se dispone de un
    transcriptor Whisper local (o el audio es de baja calidad SNR<12dB), el
    motor degrada a 'modo manual sin marcas de tiempo automatizadas' leyendo
    un archivo guion.txt provisto por el usuario.

    Si se pasa un .wav y no hay transcriptor conectado, lanza NotImplementedError:
    la interfaz queda lista para enchufar un Whisper real (futuro provider).
    """

    def __init__(self, transcriber: Optional['AudioTranscriber'] = None):
        self.transcriber = transcriber

    @property
    def adapter_id(self) -> str:
        return "AUDIO"

    async def normalize(self, raw_input: Any) -> NormalizedNarrative:
        if not isinstance(raw_input, str):
            raise ValueError("AudioAdapter espera una ruta a archivo (.wav o guion.txt).")

        ext = os.path.splitext(raw_input)[1].lower()

        # Caso A: el usuario pasó directamente un guion de texto
        if ext in ('.txt', '.md') or raw_input.lower().endswith('guion.txt'):
            return await self._load_fallback_script(raw_input)

        # Caso B: audio real (.wav). Necesita transcriptor.
        if not self.transcriber:
            # Degradar a guion.txt adyacente (contingencia del spec)
            fallback = os.path.join(os.path.dirname(raw_input) or '.', 'guion.txt')
            if os.path.exists(fallback):
                print(f"Advertencia: sin transcriptor conectado. Degradando a '{fallback}' "
                      f"(modo manual, sin marcas de tiempo).", file=sys.stderr)
                return await self._load_fallback_script(fallback, source_type="AUDIO_MANUAL")
            raise NotImplementedError(
                "No hay transcriptor de audio conectado ni guion.txt de respaldo. "
                "Conecta un AudioTranscriber (Whisper) o provee un guion.txt adyacente."
            )

        # Caso C: transcripción real (delegada al provider enchufable)
        result = await self.transcriber.transcribe(raw_input)
        language = result.get('language', _detect_language(result.get('text', '')))
        sentences = [
            Sentence(text=s['text'], start_ms=s.get('start_ms'), end_ms=s.get('end_ms'))
            for s in result.get('segments', [])
        ]
        return NormalizedNarrative(
            source_type="AUDIO",
            language=language,
            sentences=sentences,
            raw_text=result.get('text', ''),
            total_duration_seconds=result.get('total_duration_seconds'),
        )

    async def _load_fallback_script(self, path: str,
                                    source_type: str = "AUDIO_MANUAL") -> NormalizedNarrative:
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
        text = re.sub(r'\ufeff', '', text)
        sentences_text = _split_into_sentences(text)
        sentences = [Sentence(text=s) for s in sentences_text]
        return NormalizedNarrative(
            source_type=source_type,
            language=_detect_language(text),
            sentences=sentences,
            raw_text=text.strip(),
            total_duration_seconds=None,
        )


def _detect_language(text: str) -> str:
    """Detección léxica simple es/en por frecuencia de stopwords."""
    tokens = _tokenize(text)
    if not tokens:
        return 'es'
    es_hits = sum(1 for w in tokens if w in _CONNECTORS_ES)
    en_hits = sum(1 for w in tokens if w in _CONNECTORS_EN)
    return 'en' if en_hits > es_hits else 'es'


# =============================================================================
# Interfaces de proveedores de IA conectables (interfaces, default determinista)
# =============================================================================

class EmbeddingProvider(ABC):
    """
    Contrato para todo proveedor de embeddings de oraciones.
    Implementación por defecto: DeterministicEmbeddingProvider (TF-IDF léxico).
    Futuro: OllamaEmbeddingProvider (nomic-embed-text), sin tocar el motor.
    """

    @abstractmethod
    async def embed_sentences(self, sentences: List[str]) -> List[Dict[str, float]]:
        """Devuelve un vector disperso (dict término->peso) por cada oración."""
        pass


class DeterministicEmbeddingProvider(EmbeddingProvider):
    """
    Embedding léxico determinista basado en TF-IDF sobre el corpus de
    oraciones del propio proyecto. Sin dependencias externas (puro Python).
    Sirve como fallback local-first cuando no hay un modelo de IA conectado.
    """

    async def embed_sentences(self, sentences: List[str]) -> List[Dict[str, float]]:
        # Document frequency: en cuántas oraciones aparece cada término
        tokenized = [_meaningful_words(s) for s in sentences]
        n_docs = max(len(tokenized), 1)
        df: Counter = Counter()
        for words in tokenized:
            for term in set(words):
                df[term] += 1

        embeddings: List[Dict[str, float]] = []
        for words in tokenized:
            tf = _term_frequency(words)
            # IDF suavizado
            idf = {term: math.log((1 + n_docs) / (1 + df[term])) + 1.0
                   for term in tf}
            vec = {term: tf[term] * idf[term] for term in tf}
            # Normalización L2 para que la distancia del coseno sea válida
            norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
            embeddings.append({t: w / norm for t, w in vec.items()})
        return embeddings


class SemanticAnalyzer(ABC):
    """
    Contrato para el analizador semántico por oración (Fase 5).
    Produce intent, pacing y emotion_weights.
    """

    @abstractmethod
    async def analyze(self, sentences: List[str], language: str,
                      project_profile: str) -> List[BlockSemantics]:
        pass


# Léxicos por intención/emoción (multiidioma es/en). Deterministas.
_INTENT_LEXICON = {
    'HOOK_QUESTION': {'¿', '?', 'sabías', 'did you know', 'have you ever'},
    'REVELATION_ALERT': {'alerta', 'peligro', 'cuidado', 'warning', 'danger',
                         'crítico', 'critical', 'nunca', 'never', 'segundos'},
    'CALL_TO_ACTION': {'suscríbete', 'subscribe', 'comenta', 'comment', 'comparte',
                       'share', 'sigue', 'follow', 'descarga'},
    'EXPLANATION': {'porque', 'because', 'explica', 'explains', 'razón', 'reason',
                    'cómo', 'how', 'funciona', 'works', 'primero', 'first'},
}

_EMOTION_LEXICON = {
    'suspense': {'peligro', 'amenaza', 'intruso', 'danger', 'threat', 'intruder',
                 'secreto', 'secret', 'oculto', 'hidden'},
    'alarm': {'alerta', 'urgente', 'crítico', 'alert', 'urgent', 'critical',
              'rápido', 'ahora', 'now', 'inmediato'},
    'curiosity': {'sabías', 'did you know', 'curioso', 'interesting', 'increíble',
                  'amazing', 'descubre', 'discover'},
    'danger': {'ataque', 'attack', 'vulnerabilidad', 'vulnerability', 'riesgo',
               'risk', 'virus', 'malware'},
    'trust': {'seguro', 'safe', 'protege', 'protect', 'garantiza', 'guarantee',
              'confiable', 'reliable'},
}


class RuleBasedSemanticAnalyzer(SemanticAnalyzer):
    """
    Analizador semántico determinista basado en reglas léxicas.
    Detecta intención, ritmo (pacing) y pesos de emoción por oración.
    Fallback local-first sin IA externa.
    """

    async def analyze(self, sentences: List[str], language: str,
                      project_profile: str) -> List[BlockSemantics]:
        results: List[BlockSemantics] = []
        for s in sentences:
            lowered = s.lower()
            # 1. Intención: primera categoría léxica que coincida, o NARRATION
            intent = 'NARRATION'
            for intent_name, lexicon in _INTENT_LEXICON.items():
                if any(token in lowered for token in lexicon):
                    intent = intent_name
                    break

            # 2. Emociones: suma de coincidencias léxicas, normalizada a [0,1]
            emotion_scores: Dict[str, float] = {}
            for emotion, lexicon in _EMOTION_LEXICON.items():
                hits = sum(1 for token in lexicon if token in lowered)
                if hits > 0:
                    emotion_scores[emotion] = float(hits)
            if emotion_scores:
                total = sum(emotion_scores.values())
                emotion_weights = {e: round(v / total, 2)
                                   for e, v in emotion_scores.items()}
            else:
                # Emoción neutra por defecto
                emotion_weights = {'neutral': 1.0}

            # 3. Pacing: por densidad de palabras (más palabras => más rápido)
            wc = len(_tokenize(s, language))
            if wc <= 8:
                pacing = 'SLOW'
            elif wc <= 16:
                pacing = 'MEDIUM'
            else:
                pacing = 'FAST'

            results.append(BlockSemantics(
                intent=intent, pacing=pacing, emotion_weights=emotion_weights
            ))
        return results


# Interfaces (stubs) para los providers enchufables del futuro.
# Documentan el contrato sin imponer dependencias hoy.
class LLMExpander(ABC):
    """Contrato opcional para expansión de ideas por LLM (IdeaAdapter)."""
    @abstractmethod
    async def expand(self, idea: str) -> str:
        pass


class AudioTranscriber(ABC):
    """Contrato opcional para transcripción de audio (AudioAdapter)."""
    @abstractmethod
    async def transcribe(self, audio_path: str) -> Dict[str, Any]:
        pass


# =============================================================================
# Motor de Inteligencia Narrativa
# =============================================================================

# Constantes del spec
EMBEDDING_DISTANCE_THRESHOLD = 0.42   # Ds > 0.42 (VB-ENG-001 §4)
SECONDS_PER_WORD = 0.35               # ritmo de narración estimado (modo texto)
DEFAULT_FRAME_RATE = 24.0
DEFAULT_HANDLE_BEFORE = 1.5
DEFAULT_HANDLE_AFTER = 2.0


class NarrativeIntelligenceEngine:
    """
    Motor de Inteligencia Narrativa (VB-ENG-001).

    Orquesta el pipeline de 7 fases que transforma una entrada no
    estructurada en un Narrative Model estructurado y lo persiste en SQLite.
    """

    def __init__(self, db,
                 adapters: Optional[List[InputAdapter]] = None,
                 embedder: Optional[EmbeddingProvider] = None,
                 analyzer: Optional[SemanticAnalyzer] = None):
        # Patrón constructor espejo de SearchIntelligenceEngine
        self.db = db
        self.adapters = adapters if adapters is not None else [
            ScriptAdapter(), IdeaAdapter(), AudioAdapter()
        ]
        self.embedder = embedder if embedder is not None else DeterministicEmbeddingProvider()
        self.analyzer = analyzer if analyzer is not None else RuleBasedSemanticAnalyzer()
        self._adapter_map = {a.adapter_id: a for a in self.adapters}

    # ---------- Utilidades de diario (project_journal) ----------
    # Mismo patrón SQL que search_engine.py
    def _emit_event(self, conn, project_id: str, event_type: str,
                    payload: Dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO project_journal (project_id, event_type, payload_json) "
            "VALUES (?, ?, ?)",
            (project_id, event_type, json.dumps(payload, ensure_ascii=False))
        )
        conn.commit()

    def _has_completed(self, conn, project_id: str) -> bool:
        """Comprueba si ya existe un NarrativeProcessingCompleted (idempotencia)."""
        row = conn.execute(
            "SELECT 1 FROM project_journal WHERE project_id = ? AND event_type = ?",
            (project_id, 'NarrativeProcessingCompleted')
        ).fetchone()
        return row is not None

    # ---------- API pública ----------
    async def process(self,
                      project_id: str,
                      raw_input: Any,
                      *,
                      adapter_id: str = "SCRIPT",
                      project_profile: str = "DOCUMENTARY",
                      frame_rate: float = DEFAULT_FRAME_RATE,
                      handle_before: float = DEFAULT_HANDLE_BEFORE,
                      handle_after: float = DEFAULT_HANDLE_AFTER) -> Dict[str, Any]:
        """
        Ejecuta el pipeline cognitivo completo de 7 fases.
        Devuelve el Narrative Model (contrato de salida del spec).
        Persiste en SQLite y publica eventos en project_journal.
        """
        conn = self.db.get_connection()

        # Regla de idempotencia: no reprocesar un proyecto ya completado
        if self._has_completed(conn, project_id):
            raise ValueError(
                f"Operación denegada: el proyecto '{project_id}' ya tiene un "
                f"Narrative Model completado. Usa una nueva versión o vacía el diario."
            )

        adapter = self._adapter_map.get(adapter_id)
        if adapter is None:
            raise ValueError(f"Adaptador desconocido: '{adapter_id}'. "
                             f"Disponibles: {list(self._adapter_map.keys())}")

        # ------------------------------------------------------------------
        # FASE 1 — Percepción: registrar y validar metadatos técnicos
        # ------------------------------------------------------------------
        print(f"[Narrative] Fase 1 — Percepción (adaptador='{adapter_id}', "
              f"perfil='{project_profile}', fps={frame_rate})")

        # ------------------------------------------------------------------
        # FASE 2 — Normalización: ejecutar el adaptador -> NormalizedNarrative
        # ------------------------------------------------------------------
        print(f"[Narrative] Fase 2 — Normalización")
        narrative = await adapter.normalize(raw_input)

        # Caso de borde §7: guion vacío / ambiguo (<5 palabras con significado)
        meaningful = _meaningful_words(narrative.raw_text, narrative.language)
        if len(meaningful) < 5:
            self._emit_event(conn, project_id, 'NarrativeInvalidError', {
                'reason': 'Guion vacío o ambiguo',
                'meaningful_word_count': len(meaningful),
                'adapter': adapter_id,
            })
            raise ValueError(
                "Guion vacío o ambiguo: la entrada posee menos de 5 palabras con "
                "significado real. Introduce un tema o narración válidos."
            )

        # Caso de borde §7: sin oraciones segmentables
        if not narrative.sentences:
            self._emit_event(conn, project_id, 'NarrativeInvalidError', {
                'reason': 'Sin oraciones segmentables',
                'adapter': adapter_id,
            })
            raise ValueError("La narrativa no contiene oraciones segmentables.")

        self._emit_event(conn, project_id, 'NarrativeNormalized', {
            'source_type': narrative.source_type,
            'language': narrative.language,
            'sentence_count': len(narrative.sentences),
            'word_count': sum(s.word_count for s in narrative.sentences),
        })

        # ------------------------------------------------------------------
        # FASE 3 — Comprensión: tono/género/ritmo/audiencia globales
        # ------------------------------------------------------------------
        print(f"[Narrative] Fase 3 — Comprensión")
        global_metadata = self._derive_global_metadata(narrative, project_profile)

        # ------------------------------------------------------------------
        # FASE 4 — Segmentación: cortar en Narrative Blocks por deriva semántica
        # ------------------------------------------------------------------
        print(f"[Narrative] Fase 4 — Segmentación (Ds>{EMBEDDING_DISTANCE_THRESHOLD})")
        blocks = await self._segment(narrative, project_profile)

        self._emit_event(conn, project_id, 'NarrativeStructured', {
            'block_count': len(blocks),
            'block_indices': [b['index'] for b in blocks],
        })

        # ------------------------------------------------------------------
        # FASE 5 — Análisis Semántico por bloque
        # ------------------------------------------------------------------
        print(f"[Narrative] Fase 5 — Análisis Semántico")
        sentence_texts = [s.text for b in blocks for s in b['sentences']]
        all_semantics = await self.analyzer.analyze(
            sentence_texts, narrative.language, project_profile
        )
        # Reasignar la semántica por oración a cada bloque y consolidar por bloque
        sem_cursor = 0
        for block in blocks:
            n = len(block['sentences'])
            block_sem = all_semantics[sem_cursor:sem_cursor + n]
            sem_cursor += n
            block['intent'] = self._dominant_intent(block_sem)
            block['pacing'] = self._dominant_pacing(block_sem)
            block['emotion_weights'] = self._merge_emotions(block_sem)

        # ------------------------------------------------------------------
        # FASE 6 — Extracción de Visual Concepts (globales y locales)
        # ------------------------------------------------------------------
        print(f"[Narrative] Fase 6 — Extracción de Visual Concepts")
        self._extract_concepts(blocks, narrative.language)

        self._emit_event(conn, project_id, 'VisualConceptsExtracted', {
            'concept_count': len({c['concept_id']
                                  for b in blocks for c in b['visual_concepts']}),
        })

        # ------------------------------------------------------------------
        # FASE 7 — Ensamblado: construir el Narrative Knowledge Graph
        # ------------------------------------------------------------------
        print(f"[Narrative] Fase 7 — Ensamblado (Narrative Model)")
        narrative_model = self._assemble_model(
            project_id, global_metadata, blocks, narrative, frame_rate
        )

        # Invariantes del motor (VB-ENG-001 §6)
        self._validate_invariants(narrative_model, narrative)

        # Persistir el modelo en SQLite
        self._persist(conn, narrative_model, handle_before, handle_after)

        # Evento final: transporta el Narrative Model completo
        self._emit_event(conn, project_id, 'NarrativeProcessingCompleted', {
            'narrative_model': narrative_model,
            'persisted': True,
        })

        print(f"[Narrative] ✓ Narrative Model generado: "
              f"{len(narrative_model['narrative_blocks'])} bloque(s), "
              f"{len(narrative_model.get('_concept_index', {}))} concepto(s).")

        return narrative_model

    # ===================== Fases internas ============================

    def _derive_global_metadata(self, narrative: NormalizedNarrative,
                                project_profile: str) -> Dict[str, Any]:
        """Fase 3: tono, género, ritmo y audiencia globales."""
        # Mapeo de perfil de proyecto -> género objetivo
        profile_genre = {
            'DOCUMENTARY': 'DOCUMENTARY_EXPOSURE',
            'GAMER': 'GAMING_ENTERTAINMENT',
            'TUTORIAL': 'EDUCATIONAL_TUTORIAL',
            'CYBERSECURITY': 'CYBERSECURITY_EXPOSURE',
        }
        # Tono global: analizar emociones agregadas del texto completo
        full_text = ' '.join(s.text for s in narrative.sentences).lower()
        tone_scores = {}
        for emotion, lexicon in _EMOTION_LEXICON.items():
            hits = sum(1 for token in lexicon if token in full_text)
            if hits > 0:
                tone_scores[emotion] = hits
        if not tone_scores:
            global_tone = 'NEUTRAL'
        else:
            # Convertir la emoción dominante a un tono global en mayúsculas
            global_tone = max(tone_scores, key=tone_scores.get).upper()

        # Ritmo global por densidad media de palabras
        avg_wc = (sum(s.word_count for s in narrative.sentences)
                  / max(len(narrative.sentences), 1))
        if avg_wc <= 8:
            pacing = 'SLOW'
        elif avg_wc <= 16:
            pacing = 'MEDIUM'
        else:
            pacing = 'FAST'

        return {
            'detected_language': narrative.language,
            'global_tone': global_tone,
            'global_genre': profile_genre.get(project_profile, 'GENERAL_EXPOSURE'),
            'target_audience': 'ADULT_18_35',
            'estimated_total_pacing': pacing,
            'project_profile': project_profile,
        }

    async def _segment(self, narrative: NormalizedNarrative,
                       project_profile: str) -> List[Dict[str, Any]]:
        """
        Fase 4: Segmentación semántica. Aplica el algoritmo
        evaluar_segmentacion del spec (Ds>0.42 o cambio de intención o
        cambio de emoción => nuevo bloque).
        """
        sentences = narrative.sentences
        if not sentences:
            return []

        # Embeddings para la distancia semántica
        embeddings = await self.embedder.embed_sentences([s.text for s in sentences])

        # Semántica por oración (necesaria para detectar Ic y Ec)
        semantics = await self.analyzer.analyze(
            [s.text for s in sentences], narrative.language, project_profile
        )

        # El primer bloque siempre arranca con la primera oración
        blocks: List[Dict[str, Any]] = [{
            'sentences': [sentences[0]],
            'embeddings': [embeddings[0]],
            'semantics': [semantics[0]],
        }]

        for i in range(1, len(sentences)):
            decision = self._evaluar_segmentacion(
                sentences[i - 1], sentences[i],
                embeddings[i - 1], embeddings[i],
                semantics[i - 1], semantics[i],
            )
            if decision:  # CREAR_NUEVO_NARRATIVE_BLOCK_MARKER
                blocks.append({
                    'sentences': [sentences[i]],
                    'embeddings': [embeddings[i]],
                    'semantics': [semantics[i]],
                })
            else:  # CONTINUAR_BLOQUE_ACTUAL
                blocks[-1]['sentences'].append(sentences[i])
                blocks[-1]['embeddings'].append(embeddings[i])
                blocks[-1]['semantics'].append(semantics[i])

        # Asignar índices secuenciales (Regla 2: consistencia de ID)
        for idx, block in enumerate(blocks):
            block['index'] = idx

        return blocks

    def _evaluar_segmentacion(self,
                              s_actual: Sentence, s_siguiente: Sentence,
                              embed_actual: Dict[str, float],
                              embed_sig: Dict[str, float],
                              sem_actual: BlockSemantics,
                              sem_sig: BlockSemantics) -> bool:
        """
        Algoritmo del spec (VB-ENG-001 §4). Devuelve True si hay que crear
        un nuevo bloque (marcador de corte).
        """
        similitud = cosine_similarity_vectors(embed_actual, embed_sig)
        distancia_semantica = 1.0 - similitud

        cambio_intencion = sem_actual.intent != sem_sig.intent
        cambio_emocion = self._emocion_drastica(
            sem_actual.emotion_weights, sem_sig.emotion_weights
        )

        return (distancia_semantica > EMBEDDING_DISTANCE_THRESHOLD
                or cambio_intencion or cambio_emocion)

    @staticmethod
    def _emocion_drastica(e1: Dict[str, float], e2: Dict[str, float]) -> bool:
        """
        Evalúa si la carga emocional cambia drásticamente entre oraciones.
        Se considera drástico si el conjunto de emociones dominantes cambia
        o la emoción principal muta.
        """
        if not e1 or not e2:
            return False
        top1 = max(e1, key=e1.get) if e1 else None
        top2 = max(e2, key=e2.get) if e2 else None
        # Cambio drástico = la emoción dominante principal es distinta
        return top1 != top2

    @staticmethod
    def _dominant_intent(semantics: List[BlockSemantics]) -> str:
        """Intención dominante de un bloque (la más frecuente entre sus oraciones)."""
        if not semantics:
            return 'NARRATION'
        counts = Counter(s.intent for s in semantics)
        return counts.most_common(1)[0][0]

    @staticmethod
    def _dominant_pacing(semantics: List[BlockSemantics]) -> str:
        """Ritmo dominante de un bloque (el más rápido presente gana tensión)."""
        if not semantics:
            return 'MEDIUM'
        order = {'FAST': 3, 'MEDIUM': 2, 'SLOW': 1}
        # El bloque hereda el pacing más intenso (más dinamismo)
        return max((s.pacing for s in semantics), key=lambda p: order.get(p, 0))

    @staticmethod
    def _merge_emotions(semantics: List[BlockSemantics]) -> Dict[str, float]:
        """Combina los pesos de emoción de las oraciones de un bloque."""
        merged: Dict[str, float] = {}
        for s in semantics:
            for emotion, weight in s.emotion_weights.items():
                merged[emotion] = merged.get(emotion, 0.0) + weight
        total = sum(merged.values())
        if total > 0:
            merged = {e: round(w / total, 2) for e, w in merged.items()}
        return merged or {'neutral': 1.0}

    def _extract_concepts(self, blocks: List[Dict[str, Any]], language: str) -> None:
        """
        Fase 6: Extracción de Visual Concepts globales y locales por bloque.
        Heurística léxica determinista: sustantivos/frases clave como conceptos.
        Cada concepto queda anclado a su bloque (Regla 3: Anclaje de Conceptos).
        """
        for block in blocks:
            # Frecuencia de cada término con significado en el bloque entero
            block_words = [w for s in block['sentences']
                           for w in _meaningful_words(s.text, language)]
            freq = Counter(block_words)

            concepts = []
            seen = set()
            for sentence in block['sentences']:
                words = _meaningful_words(sentence.text, language)
                # Tomar términos relevantes (>=4 caracteres para es/en) como conceptos
                for w in words:
                    if len(w) < 4:
                        continue
                    if w in seen:
                        continue
                    seen.add(w)
                    # Importancia por frecuencia: 1 aparición=3, >=3 apariciones=5
                    importance = min(3 + max(freq[w] - 1, 0), 5)
                    concept_id = self._concept_id(w)
                    concepts.append({
                        'concept_id': concept_id,
                        'name': w,
                        'abstraction': self._abstraction_level(w, language),
                        'importance': importance,
                        'category': self._categorize(w, language),
                    })
            # Limitar a los 5 conceptos más relevantes por bloque
            concepts.sort(key=lambda c: c['importance'], reverse=True)
            block['visual_concepts'] = concepts[:5]

    @staticmethod
    def _concept_id(name: str) -> str:
        """ID estable y reproducible para un concepto (hash corto)."""
        h = hashlib.md5(name.lower().encode('utf-8')).hexdigest()[:8].upper()
        return f"VC-{h}"

    @staticmethod
    def _abstraction_level(word: str, language: str) -> str:
        """Heurística de nivel de abstracción del concepto."""
        # Palabras muy largas o abstractas tienden a SYMBOLIC, cortas a CONCRETE
        if len(word) >= 8:
            return 'SYMBOLIC'
        return 'CONCRETE'

    @staticmethod
    def _categorize(word: str, language: str) -> str:
        """
        Sintetiza la columna 'category' de visual_concepts (no existe en el
        contrato JSON del spec; se infiere léxicamente para satisfacer el
        esquema NOT NULL de la base de datos).
        """
        # Verbos de acción comunes -> ACCIÓN
        action_tokens = {'correr', 'saltar', 'tomar', 'control', 'atacar',
                         'run', 'jump', 'take', 'attack', 'hack', 'access'}
        if word in action_tokens:
            return 'ACTION'
        # Lugares -> LUGAR
        place_tokens = {'casa', 'ciudad', 'mundo', 'pc', 'computadora', 'red',
                        'home', 'city', 'world', 'network', 'internet'}
        if word in place_tokens:
            return 'PLACE'
        return 'OBJECT'

    # ===================== Ensamblado y validación ===================

    def _assemble_model(self,
                        project_id: str,
                        global_metadata: Dict[str, Any],
                        blocks: List[Dict[str, Any]],
                        narrative: NormalizedNarrative,
                        frame_rate: float) -> Dict[str, Any]:
        """
        Fase 7: construye el Narrative Knowledge Graph con el contrato JSON
        exacto del spec (VB-ENG-001 §5), incluyendo el cálculo temporal de
        cada bloque (Regla 1: Integridad Temporal).
        """
        # Cálculo temporal acumulado
        cursor_time = 0.0
        narrative_blocks = []
        concept_index: Dict[str, Dict[str, Any]] = {}  # concept_id -> concepto

        for block in blocks:
            # Duración del bloque = suma de la duración de sus oraciones
            block_word_count = sum(s.word_count for s in block['sentences'])
            block_duration = block_word_count * SECONDS_PER_WORD

            start_seconds = cursor_time
            end_seconds = round(cursor_time + block_duration, 3)
            cursor_time = end_seconds

            # Serializar conceptos del bloque al formato JSON del spec
            json_concepts = []
            for c in block['visual_concepts']:
                json_concepts.append({
                    'concept_id': c['concept_id'],
                    'name': c['name'],
                    'abstraction': c['abstraction'],
                    'importance': c['importance'],
                })
                # Mantener un índice global con la categoría (para persistencia)
                concept_index[c['concept_id']] = {
                    'concept_id': c['concept_id'],
                    'name': c['name'],
                    'abstraction_level': c['abstraction'],
                    'category': c['category'],
                }

            narrative_blocks.append({
                'block_id': self._block_id(project_id, block['index'] + 1),
                'index': block['index'] + 1,   # indexación desde 1 en el contrato JSON
                'text_original': ' '.join(s.text for s in block['sentences']),
                'time_range': {
                    'start_seconds': round(start_seconds, 3),
                    'end_seconds': end_seconds,
                },
                'intent': block['intent'],
                'pacing': block['pacing'],
                'emotion_weights': block['emotion_weights'],
                'visual_concepts': json_concepts,
            })

        model = {
            'project_id': project_id,
            'narrative_version': '1.0',
            'global_metadata': global_metadata,
            'frame_rate': frame_rate,
            'narrative_blocks': narrative_blocks,
            # Campo auxiliar interno (no rompe el contrato; útil para persistencia)
            '_concept_index': concept_index,
        }
        return model

    @staticmethod
    def _block_id(project_id: str, block_number: int) -> str:
        """
        ID globalmente unico para SQLite, preservando la secuencia narrativa
        NB-001/NB-002 dentro de cada proyecto.
        """
        return f"{project_id}:NB-{block_number:03d}"

    def _validate_invariants(self, model: Dict[str, Any],
                             narrative: NormalizedNarrative) -> None:
        """
        Reglas de negocio e invariantes del motor (VB-ENG-001 §6).
        Regla 1: la suma de duraciones == duración total (sin gaps/solapes).
        Regla 2: block_id secuenciales y correlativos.
        Regla 3: todo concepto anclado a un bloque.
        """
        conn_dummy = None  # validación pura, sin DB
        blocks = model['narrative_blocks']

        # Regla 2: índices secuenciales
        expected = list(range(1, len(blocks) + 1))
        actual = [b['index'] for b in blocks]
        if actual != expected:
            raise ValueError(
                f"Regla 2 violada (Consistencia de ID): los índices de bloque "
                f"{actual} no son secuenciales correlativos."
            )

        # Regla 1: integridad temporal (sin gaps ni solapes)
        prev_end = 0.0
        for b in blocks:
            start = b['time_range']['start_seconds']
            end = b['time_range']['end_seconds']
            if abs(start - prev_end) > 1e-6:
                raise ValueError(
                    f"Regla 1 violada (Integridad Temporal): gap/solape entre "
                    f"bloques en t={start} (anterior terminó en {prev_end})."
                )
            if end <= start:
                raise ValueError(
                    f"Regla 1 violada: duración no positiva en bloque {b['block_id']}."
                )
            prev_end = end

        # Regla 3: todo concepto anclado a un bloque (estructural por construcción)
        for b in blocks:
            for c in b['visual_concepts']:
                if not c.get('concept_id'):
                    raise ValueError(
                        f"Regla 3 violada (Anclaje de Conceptos): concepto sin "
                        f"anclar en bloque {b['block_id']}."
                    )

    # ===================== Persistencia en SQLite ====================

    def _persist(self, conn, model: Dict[str, Any],
                 handle_before: float, handle_after: float) -> None:
        """
        Persiste el Narrative Model en SQLite resolviendo las brechas de
        mapeo con el esquema existente (VB-ENG-007). Las columnas ausentes
        (time_range, emotion_weights, global_metadata) se preservan íntegramente
        en el evento 'NarrativeProcessingCompleted' del diario (event-sourcing).
        """
        cursor = conn.cursor()
        try:
            project_id = model['project_id']

            # 1) narrative_blocks
            for b in model['narrative_blocks']:
                duration = (b['time_range']['end_seconds']
                            - b['time_range']['start_seconds'])
                text_norm = ' '.join(_tokenize(b['text_original'],
                                               model['global_metadata']['detected_language']))
                cursor.execute(
                    "INSERT OR REPLACE INTO narrative_blocks "
                    "(block_id, project_id, block_index, text_original, text_normalized, "
                    " intent, pacing, duration_seconds, handle_before, handle_after) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        b['block_id'],
                        project_id,
                        b['index'] - 1,   # block_index en base 0 en la BD
                        b['text_original'],
                        text_norm,
                        b['intent'],
                        b['pacing'],
                        float(duration),
                        float(handle_before),
                        float(handle_after),
                    ),
                )

            # 2) visual_concepts (reutilizables entre bloques => INSERT OR IGNORE)
            concept_index = model.get('_concept_index', {})
            for concept_id, c in concept_index.items():
                cursor.execute(
                    "INSERT OR IGNORE INTO visual_concepts "
                    "(concept_id, name, category, abstraction_level) "
                    "VALUES (?, ?, ?, ?)",
                    (concept_id, c['name'], c['category'], c['abstraction_level']),
                )

            # 3) block_concepts (N:N) — garantiza la Regla 3 de anclaje
            for b in model['narrative_blocks']:
                for c in b['visual_concepts']:
                    cursor.execute(
                        "INSERT OR IGNORE INTO block_concepts "
                        "(block_id, concept_id, importance_level) "
                        "VALUES (?, ?, ?)",
                        (b['block_id'], c['concept_id'], int(c['importance'])),
                    )

            conn.commit()
        except Exception:
            # Resiliencia local-first: revertir solo los cambios de este cursor
            conn.rollback()
            raise
