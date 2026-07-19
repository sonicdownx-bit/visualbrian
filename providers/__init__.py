"""
Factories de motores con proveedores de IA configurados (VB-ENG-003).

Estas funciones son el PUNTO ÚNICO de integración entre la configuración del
usuario (settings_store.py) y los motores. Leen la config, construyen los
proveedores concretos que tienen key válida, y los inyectan en los constructores
de los motores.

REGLA DE ORO: si no hay config (o la key falta/falla), se devuelven los defaults
deterministas. El pipeline NUNCA se rompe por falta de configuración. Esto
preserva la filosofía local-first del proyecto (VB-ENG-000).
"""
import sys
from typing import List, Optional

from settings_store import get_active_llm, get_active_image
from narrative_engine import (
    NarrativeIntelligenceEngine,
    SemanticAnalyzer,
    LLMExpander,
    DeterministicEmbeddingProvider,
    RuleBasedSemanticAnalyzer,
    ScriptAdapter,
    IdeaAdapter,
    AudioAdapter,
)
from ai_selection_engine import (
    AISelectionEngine,
    AIProvider,
    DeterministicImageProvider,
    DeterministicVideoProvider,
)


# Mapa provider_id -> clases constructoras de LLM (analyzer, expander)
_LLM_BUILDERS = {
    "groq": lambda key, model: (
        __import__("providers.llm_providers", fromlist=["GroqLLMAnalyzer"]).GroqLLMAnalyzer(key, model),
        __import__("providers.llm_providers", fromlist=["GroqLLMExpander"]).GroqLLMExpander(key, model),
    ),
    "openai_llm": lambda key, model: (
        __import__("providers.llm_providers", fromlist=["OpenAILLMAnalyzer"]).OpenAILLMAnalyzer(key, model),
        __import__("providers.llm_providers", fromlist=["OpenAILLMExpander"]).OpenAILLMExpander(key, model),
    ),
    "anthropic": lambda key, model: (
        __import__("providers.llm_providers", fromlist=["AnthropicLLMAnalyzer"]).AnthropicLLMAnalyzer(key, model),
        None,  # Anthropic expander: se reutiliza el analyzer para expandir vía _chat
    ),
    "google": lambda key, model: (
        __import__("providers.llm_providers", fromlist=["GeminiLLMAnalyzer"]).GeminiLLMAnalyzer(key, model),
        __import__("providers.llm_providers", fromlist=["GeminiLLMExpander"]).GeminiLLMExpander(key, model),
    ),
}

# Mapa provider_id -> clase constructora de imagen
_IMAGE_BUILDERS = {
    "fal_ai": lambda key, model: (
        __import__("providers.image_providers", fromlist=["FalAIProvider"]).FalAIProvider(key, model)
    ),
    "replicate": lambda key, model: (
        __import__("providers.image_providers", fromlist=["ReplicateProvider"]).ReplicateProvider(key, model)
    ),
    "openai_image": lambda key, model: (
        __import__("providers.image_providers", fromlist=["OpenAIImageProvider"]).OpenAIImageProvider(key, model)
    ),
}


class _ResilientAnalyzer(SemanticAnalyzer):
    """
    Wrapper que envuelve un analyzer de IA real. Si la llamada a la API falla
    en runtime (429 Too Many Requests, key inválida, timeout de red), cae
    automáticamente al RuleBasedSemanticAnalyzer determinista PERO imprime un
    mensaje claramente visible para que el usuario sepa que la IA no se usó.

    Sin este wrapper, un fallo de la IA sería silencioso y el usuario creería
    que se procesó con IA cuando en realidad se usaron reglas léxicas.
    """

    def __init__(self, ai_analyzer: SemanticAnalyzer, provider_id: str):
        self._ai = ai_analyzer
        self._provider_id = provider_id
        self._fallback = RuleBasedSemanticAnalyzer()

    async def analyze(self, sentences, language, project_profile):
        try:
            result = await self._ai.analyze(sentences, language, project_profile)
            print(f"[Narrative] ✓ Análisis semántico con IA ({self._provider_id}) completado.")
            return result
        except Exception as e:
            print("=" * 60, file=sys.stderr)
            print(f"[Narrative] ❌ LA IA FALLÓ en análisis semántico: {e}", file=sys.stderr)
            print(f"[Narrative]    Proveedor: {self._provider_id}", file=sys.stderr)
            print("[Narrative]    Cayendo a reglas léxicas deterministas (sin IA real).", file=sys.stderr)
            print("[Narrative]    Posibles causas: cuota excedida (429), API key inválida, "
                  "sin red.", file=sys.stderr)
            print("=" * 60, file=sys.stderr)
            return await self._fallback.analyze(sentences, language, project_profile)


def build_narrative_engine(db) -> NarrativeIntelligenceEngine:
    """
    Construye el NarrativeIntelligenceEngine con el proveedor LLM activo
    configurado por el usuario (si existe y tiene key válida).

    Si no hay LLM configurado, devuelve el motor con defaults deterministas
    (RuleBasedSemanticAnalyzer + sin LLMExpander). Comportamiento idéntico al
    actual — cero regresión.
    """
    analyzer: Optional[SemanticAnalyzer] = None
    llm_expander: Optional[LLMExpander] = None

    active_llm = get_active_llm()
    if active_llm:
        provider_id = active_llm["provider_id"]
        api_key = active_llm["api_key"]
        model = active_llm["model"]
        builder = _LLM_BUILDERS.get(provider_id)
        if builder:
            try:
                ai_analyzer, llm_expander = builder(api_key, model)
                # Envolver el analyzer de IA en un wrapper resiliente: si la IA
                # falla en runtime (429, key inválida, red), cae al determinista
                # con un mensaje claro para que el usuario sepa qué pasó.
                analyzer = _ResilientAnalyzer(ai_analyzer, provider_id)
                print(f"[Config] LLM activo: {provider_id} ({model})")
            except Exception as e:
                print(f"[Config] No se pudo construir LLM '{provider_id}': {e}. "
                      f"Usando default determinista.")

    # Defaults si no se construyó nada (filosofía local-first)
    if analyzer is None:
        analyzer = RuleBasedSemanticAnalyzer()

    adapters = [
        ScriptAdapter(),
        IdeaAdapter(llm_expander=llm_expander),   # None si no hay LLM -> plantilla determinista
        AudioAdapter(),
    ]

    return NarrativeIntelligenceEngine(
        db,
        adapters=adapters,
        embedder=DeterministicEmbeddingProvider(),
        analyzer=analyzer,
    )


def build_ai_selection_engine(db, output_dir: str = "ai_assets") -> AISelectionEngine:
    """
    Construye el AISelectionEngine con:
    - El proveedor de imagen activo (si hay key válida)
    - SIEMPRE los defaults deterministas como fallback final

    Así, si el proveedor externo falla o se excede el presupuesto, el motor
    degrada automáticamente al local (lo garantiza _local_fallback_for).
    """
    providers: List[AIProvider] = []

    active_image = get_active_image()
    if active_image:
        provider_id = active_image["provider_id"]
        api_key = active_image["api_key"]
        model = active_image["model"]
        builder = _IMAGE_BUILDERS.get(provider_id)
        if builder:
            try:
                image_provider = builder(api_key, model)
                providers.append(image_provider)
                print(f"[Config] Image provider activo: {image_provider.provider_id} ({model})")
            except Exception as e:
                print(f"[Config] No se pudo construir image provider '{provider_id}': {e}. "
                      f"Usando default determinista.")

    # Siempre incluir los defaults deterministas al final (fallback garantizado)
    providers.append(DeterministicImageProvider(output_dir=output_dir))
    providers.append(DeterministicVideoProvider(output_dir=output_dir))

    return AISelectionEngine(db, providers=providers, output_dir=output_dir)
