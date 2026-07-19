"""
Proveedores LLM concretos vía API (VB-ENG-003 §3.1).

Implementan las ABCs existentes en narrative_engine.py:
- SemanticAnalyzer: análisis semántico por oración (intent, pacing, emotion)
- LLMExpander: expansión de ideas cortas en guion estructurado

Cada proveedor usa httpx (ya instalado) para llamadas asíncronas a su API.
Si la llamada falla (timeout, key inválida, red), lanza una excepción que el
motor captura para caer al default determinista — el pipeline nunca se rompe.
"""
import json
import sys
from typing import Any, Dict, List

import httpx

from narrative_engine import BlockSemantics, LLMExpander, SemanticAnalyzer


# =============================================================================
# Prompt de sistema compartido (force JSON estructurado)
# =============================================================================

ANALYZER_SYSTEM_PROMPT = """Eres un motor de analisis semantico de narrativas audiovisuales.
Para cada oracion que recibas, debes clasificarla y devolver EXCLUSIVAMENTE un
array JSON (sin texto adicional, sin markdown) con un objeto por oracion, en el
mismo orden, cada uno con estas claves:

- "intent": uno de [HOOK_QUESTION, REVELATION_ALERT, CALL_TO_ACTION, EXPLANATION, NARRATION]
- "pacing": uno de [SLOW, MEDIUM, FAST]
- "emotions": objeto con 1-3 emociones (clave) y pesos en [0,1] que sumen 1.0.
  Emociones validas: suspense, alarm, curiosity, danger, trust, neutral.

Ejemplo de salida para 2 oraciones:
[{"intent":"HOOK_QUESTION","pacing":"FAST","emotions":{"curiosity":0.8,"suspense":0.2}},
 {"intent":"REVELATION_ALERT","pacing":"FAST","emotions":{"alarm":0.9,"danger":0.1}}]"""

EXPANDER_SYSTEM_PROMPT = """Eres un guionista de videos cortos educativos/divulgativos.
Expandes una idea breve en un guion de 4-6 oraciones en espanol, con un gancho
inicial (pregunta que despierte curiosidad), desarrollo del tema y un cierre.
Devuelve SOLO el guion en texto plano, sin encabezados ni markdown."""


def _parse_analyzer_response(text: str, n_expected: int) -> List[BlockSemantics]:
    """
    Parsea la respuesta JSON del LLM a BlockSemantics.
    Tolerante: si el LLM se desvía, rellena con NARRATION/neutral.
    """
    # Limpiar posible markdown residual
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned.rsplit("```", 1)[0]
    cleaned = cleaned.strip()

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        # Fallback: todo NARRATION neutral
        return [BlockSemantics(intent="NARRATION", pacing="MEDIUM",
                               emotion_weights={"neutral": 1.0})
                for _ in range(n_expected)]

    if not isinstance(data, list):
        data = [data]

    valid_intents = {"HOOK_QUESTION", "REVELATION_ALERT", "CALL_TO_ACTION",
                     "EXPLANATION", "NARRATION"}
    valid_pacing = {"SLOW", "MEDIUM", "FAST"}
    valid_emotions = {"suspense", "alarm", "curiosity", "danger", "trust", "neutral"}

    results: List[BlockSemantics] = []
    for item in data[:n_expected]:
        if not isinstance(item, dict):
            results.append(BlockSemantics("NARRATION", "MEDIUM", {"neutral": 1.0}))
            continue
        intent = item.get("intent", "NARRATION")
        if intent not in valid_intents:
            intent = "NARRATION"
        pacing = item.get("pacing", "MEDIUM")
        if pacing not in valid_pacing:
            pacing = "MEDIUM"
        emotions = item.get("emotions", {})
        if not isinstance(emotions, dict) or not emotions:
            emotions = {"neutral": 1.0}
        else:
            # Filtrar emociones inválidas y normalizar a suma 1.0
            filtered = {k: float(v) for k, v in emotions.items()
                        if k in valid_emotions}
            if not filtered:
                filtered = {"neutral": 1.0}
            total = sum(filtered.values())
            if total > 0:
                filtered = {k: round(v / total, 2) for k, v in filtered.items()}
            emotions = filtered
        results.append(BlockSemantics(intent, pacing, emotions))

    # Rellenar si el LLM devolvió menos oraciones de las esperadas
    while len(results) < n_expected:
        results.append(BlockSemantics("NARRATION", "MEDIUM", {"neutral": 1.0}))
    return results


# =============================================================================
# Cliente LLM genérico (OpenAI-compatible: Groq, OpenAI, etc.)
# =============================================================================

class _OpenAICompatibleClient:
    """
    Cliente para APIs compatibles con OpenAI Chat Completions (Groq, OpenAI).
    Centraliza la lógica HTTP para reutilizarla en analyzer y expander.
    """

    def __init__(self, api_key: str, model: str, base_url: str,
                 timeout: float = 30.0):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def chat(self, system_prompt: str, user_content: str,
                   temperature: float = 0.3) -> str:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
        }
        url = f"{self.base_url}/chat/completions"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        return data["choices"][0]["message"]["content"]


# =============================================================================
# Proveedores LLM (SemanticAnalyzer + LLMExpander)
# =============================================================================

class GroqLLMAnalyzer(SemanticAnalyzer):
    """Analizador semántico vía Groq (Llama 3.3)."""

    BASE_URL = "https://api.groq.com/openai/v1"

    def __init__(self, api_key: str, model: str = "llama-3.3-70b-versatile"):
        self._client = _OpenAICompatibleClient(api_key, model, self.BASE_URL)

    async def analyze(self, sentences: List[str], language: str,
                      project_profile: str) -> List[BlockSemantics]:
        user_content = json.dumps(sentences, ensure_ascii=False)
        text = await self._client.chat(ANALYZER_SYSTEM_PROMPT, user_content)
        return _parse_analyzer_response(text, len(sentences))


class GroqLLMExpander(LLMExpander):
    """Expansor de ideas vía Groq (Llama 3.3)."""

    BASE_URL = "https://api.groq.com/openai/v1"

    def __init__(self, api_key: str, model: str = "llama-3.3-70b-versatile"):
        self._client = _OpenAICompatibleClient(api_key, model, self.BASE_URL)

    async def expand(self, idea: str) -> str:
        return await self._client.chat(EXPANDER_SYSTEM_PROMPT, idea, temperature=0.7)


class OpenAILLMAnalyzer(SemanticAnalyzer):
    """Analizador semántico vía OpenAI (GPT-4o mini)."""

    BASE_URL = "https://api.openai.com/v1"

    def __init__(self, api_key: str, model: str = "gpt-4o-mini"):
        self._client = _OpenAICompatibleClient(api_key, model, self.BASE_URL)

    async def analyze(self, sentences: List[str], language: str,
                      project_profile: str) -> List[BlockSemantics]:
        user_content = json.dumps(sentences, ensure_ascii=False)
        text = await self._client.chat(ANALYZER_SYSTEM_PROMPT, user_content)
        return _parse_analyzer_response(text, len(sentences))


class OpenAILLMExpander(LLMExpander):
    """Expansor de ideas vía OpenAI (GPT-4o mini)."""

    BASE_URL = "https://api.openai.com/v1"

    def __init__(self, api_key: str, model: str = "gpt-4o-mini"):
        self._client = _OpenAICompatibleClient(api_key, model, self.BASE_URL)

    async def expand(self, idea: str) -> str:
        return await self._client.chat(EXPANDER_SYSTEM_PROMPT, idea, temperature=0.7)


# =============================================================================
# Anthropic (Claude) — API Messages propia (no OpenAI-compatible)
# =============================================================================

class AnthropicLLMAnalyzer(SemanticAnalyzer):
    """Analizador semántico vía Anthropic (Claude Haiku/Sonnet)."""

    BASE_URL = "https://api.anthropic.com/v1"
    API_VERSION = "2023-06-01"

    def __init__(self, api_key: str, model: str = "claude-3-5-haiku-20241022"):
        self.api_key = api_key
        self.model = model

    async def _chat(self, system_prompt: str, user_content: str,
                    temperature: float = 0.3) -> str:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": self.API_VERSION,
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "max_tokens": 2048,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_content}],
            "temperature": temperature,
        }
        url = f"{self.BASE_URL}/messages"
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        # Anthropic devuelve content como lista de bloques
        blocks = data.get("content", [])
        return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")

    async def analyze(self, sentences: List[str], language: str,
                      project_profile: str) -> List[BlockSemantics]:
        user_content = json.dumps(sentences, ensure_ascii=False)
        text = await self._chat(ANALYZER_SYSTEM_PROMPT, user_content)
        return _parse_analyzer_response(text, len(sentences))


# =============================================================================
# Google AI (Gemini) — API propia generateContent
# =============================================================================

class GeminiLLMAnalyzer(SemanticAnalyzer):
    """Analizador semántico vía Google AI (Gemini 2.0 Flash)."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, api_key: str, model: str = "gemini-2.0-flash"):
        self.api_key = api_key
        self.model = model

    async def _generate(self, system_prompt: str, user_content: str,
                        temperature: float = 0.3) -> str:
        headers = {"Content-Type": "application/json"}
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_content}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": 2048},
        }
        url = f"{self.BASE_URL}/models/{self.model}:generateContent?key={self.api_key}"
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        # Gemini devuelve candidates[0].content.parts[].text
        candidates = data.get("candidates", [])
        if not candidates:
            raise RuntimeError("Gemini no devolvió candidatos")
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in parts)

    async def analyze(self, sentences: List[str], language: str,
                      project_profile: str) -> List[BlockSemantics]:
        user_content = json.dumps(sentences, ensure_ascii=False)
        text = await self._generate(ANALYZER_SYSTEM_PROMPT, user_content)
        return _parse_analyzer_response(text, len(sentences))


class GeminiLLMExpander(LLMExpander):
    """Expansor de ideas vía Google AI (Gemini 2.0 Flash)."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, api_key: str, model: str = "gemini-2.0-flash"):
        self.api_key = api_key
        self.model = model

    async def expand(self, idea: str) -> str:
        headers = {"Content-Type": "application/json"}
        payload = {
            "contents": [{"role": "user", "parts": [{"text": f"{EXPANDER_SYSTEM_PROMPT}\n\n{idea}"}]}],
            "generationConfig": {"temperature": 0.7, "maxOutputTokens": 1024},
        }
        url = f"{self.BASE_URL}/models/{self.model}:generateContent?key={self.api_key}"
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        candidates = data.get("candidates", [])
        if not candidates:
            raise RuntimeError("Gemini no devolvió candidatos")
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in parts)


# =============================================================================
# Helper para tests: analizar respuesta sin red
# =============================================================================

def parse_analyzer_response_for_test(text: str, n_expected: int) -> List[BlockSemantics]:
    """Expone el parser para testing sin necesidad de red."""
    return _parse_analyzer_response(text, n_expected)
