"""
Proveedores de generación de imágenes concretos vía API (VB-ENG-003 §3.2).

Implementan la interfaz AIProvider del ai_selection_engine.py. Cada proveedor:
1. Llama a su API para generar la imagen a partir del prompt.
2. Descarga el PNG resultante al disco (directorio de salida).
3. Devuelve un AIGenerationResult con la ruta y metadatos.

Si la llamada falla (timeout, key inválida), lanza una excepción que el motor
captura para caer al default determinista — el pipeline nunca se rompe.
"""
import asyncio
import os
import re
import sys
import hashlib
from typing import Any, Dict

import httpx

from ai_selection_engine import (
    AIProvider, AICapability, AIGenerationResult, AISelectionRequest,
    TASK_TEXT_TO_IMAGE, TASK_GRAPHIC_VECTOR, TASK_SCREEN_CAPTURE,
    _hex_to_rgb, _slugify_filename, write_solid_color_png,
)


# =============================================================================
# Helper compartido: descargar un PNG desde una URL al disco
# =============================================================================

async def _download_png(url: str, headers: Dict[str, str],
                        file_path: str) -> bool:
    """Descarga un PNG desde una URL y lo guarda en file_path."""
    os.makedirs(os.path.dirname(os.path.abspath(file_path)) or ".", exist_ok=True)
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.get(url, headers=headers, follow_redirects=True)
            resp.raise_for_status()
            with open(file_path, "wb") as f:
                f.write(resp.content)
        return os.path.exists(file_path) and os.path.getsize(file_path) > 0
    except Exception as e:
        print(f"[ImageProvider] Error descargando PNG: {e}", file=sys.stderr)
        return False


def _resolve_dimensions(request: AISelectionRequest) -> tuple:
    """Dimensiones de salida según la relación de aspecto del proyecto."""
    if request.aspect_ratio == "9:16":
        return (1080, 1920)
    return (1920, 1080)


def _output_filename(request: AISelectionRequest, provider_tag: str) -> str:
    """Nombre de archivo determinista y reproducible para el PNG generado."""
    prompt = request.prompt_metadata.get("prompt_raw", "ai-asset")
    slug = _slugify_filename(prompt)
    digest = hashlib.md5(f"{provider_tag}:{request.task_id}:{prompt}".encode("utf-8")).hexdigest()[:8]
    return f"{slug}_{provider_tag}_{digest}.png"


# =============================================================================
# fal.ai (FLUX.1 Schnell / Dev) — API REST asíncrona con poll
# =============================================================================

class FalAIProvider(AIProvider):
    """
    Generación de imágenes vía fal.ai (FLUX.1). Modelo recomendado: Schnell
    (rápido y económico). Flujo: POST a fal.run -> respuesta síncrona con URL.
    """

    BASE_URL = "https://fal.run"
    DEFAULT_TIMEOUT = 90.0

    def __init__(self, api_key: str, model: str = "fal-ai/flux/schnell"):
        self.api_key = api_key
        self.model = model

    @property
    def provider_id(self) -> str:
        return "FAL_AI_FLUX"

    def capabilities(self) -> AICapability:
        return AICapability(
            task_types={TASK_TEXT_TO_IMAGE, TASK_GRAPHIC_VECTOR, TASK_SCREEN_CAPTURE},
            is_local=False,
            gpu_required=False,
            supports_vertical_native=True,
            quality=85.0,
            cost=30.0,      # ~$0.003/imagen en escala 0-100
            latency=25.0,
            compliance=70.0,
        )

    async def generate(self, request: AISelectionRequest) -> AIGenerationResult:
        prompt = request.prompt_metadata.get("prompt_raw", "ai-asset")
        width, height = _resolve_dimensions(request)

        headers = {
            "Authorization": f"Key {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "prompt": prompt,
            "image_size": {"width": width, "height": height},
            "num_inference_steps": 4 if "schnell" in self.model else 28,
        }
        url = f"{self.BASE_URL}/{self.model}"

        async with httpx.AsyncClient(timeout=self.DEFAULT_TIMEOUT) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

        # fal.ai devuelve images[0].url directamente (modo síncrono)
        image_url = (data.get("images") or [{}])[0].get("url")
        if not image_url:
            raise RuntimeError("fal.ai no devolvió URL de imagen")

        file_path = os.path.join(self._output_dir(), _output_filename(request, "fal"))
        ok = await _download_png(image_url, {}, file_path)
        if not ok:
            raise RuntimeError(f"Falló la descarga del PNG de fal.ai: {file_path}")

        return AIGenerationResult(
            file_path=file_path,
            resource_type="IMAGE",
            duration_seconds=None,
            resolution_width=width,
            resolution_height=height,
            license_type="CC_BY",
            cost_usd=0.003 if "schnell" in self.model else 0.025,
            mime="image/png",
        )

    @staticmethod
    def _output_dir() -> str:
        return "ai_assets"


# =============================================================================
# Replicate (FLUX.1 Pro) — API con creación + poll de predicción
# =============================================================================

class ReplicateProvider(AIProvider):
    """
    Generación de imágenes vía Replicate (FLUX.1 Pro). Flujo:
    POST /v1/predictions -> poll hasta status=succeeded -> descargar output URL.
    """

    BASE_URL = "https://api.replicate.com/v1"
    DEFAULT_TIMEOUT = 120.0
    POLL_INTERVAL = 2.0
    MAX_POLLS = 60  # 2 min máximo

    def __init__(self, api_key: str, model: str = "black-forest-labs/flux-1.1-pro"):
        self.api_key = api_key
        self.model = model

    @property
    def provider_id(self) -> str:
        return "REPLICATE_FLUX_PRO"

    def capabilities(self) -> AICapability:
        return AICapability(
            task_types={TASK_TEXT_TO_IMAGE, TASK_GRAPHIC_VECTOR, TASK_SCREEN_CAPTURE},
            is_local=False,
            gpu_required=False,
            supports_vertical_native=True,
            quality=95.0,    # máxima calidad
            cost=55.0,       # ~$0.055/imagen
            latency=45.0,
            compliance=70.0,
        )

    async def generate(self, request: AISelectionRequest) -> AIGenerationResult:
        prompt = request.prompt_metadata.get("prompt_raw", "ai-asset")
        width, height = _resolve_dimensions(request)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Prefer": "wait",   # solicitar respuesta síncrona cuando sea posible
        }
        # Replicate usa el formato {version|model: input}
        payload = {
            "input": {"prompt": prompt, "aspect_ratio": "16:9" if width > height else "9:16"},
        }
        # Usar el endpoint model-based (más simple que version hashes)
        url = f"{self.BASE_URL}/models/{self.model}/predictions"

        async with httpx.AsyncClient(timeout=self.DEFAULT_TIMEOUT) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

            # Si la respuesta ya trae output (Prefer: wait), usarla directo
            image_url = data.get("output")
            prediction_id = data.get("id")

            # Si no, hacer poll hasta completar
            if not image_url and prediction_id:
                get_url = data.get("urls", {}).get("get") or f"{self.BASE_URL}/predictions/{prediction_id}"
                for _ in range(self.MAX_POLLS):
                    await asyncio.sleep(self.POLL_INTERVAL)
                    poll_resp = await client.get(get_url, headers=headers)
                    poll_resp.raise_for_status()
                    poll_data = poll_resp.json()
                    status = poll_data.get("status")
                    if status == "succeeded":
                        image_url = poll_data.get("output")
                        break
                    elif status == "failed":
                        raise RuntimeError(f"Predicción de Replicate falló: {poll_data.get('error')}")
                if not image_url:
                    raise RuntimeError("Timeout esperando a Replicate")

        # output puede ser una lista o un string
        if isinstance(image_url, list):
            image_url = image_url[0] if image_url else None
        if not image_url:
            raise RuntimeError("Replicate no devolvió output")

        file_path = os.path.join(self._output_dir(), _output_filename(request, "replicate"))
        ok = await _download_png(image_url, {}, file_path)
        if not ok:
            raise RuntimeError(f"Falló la descarga del PNG de Replicate: {file_path}")

        return AIGenerationResult(
            file_path=file_path,
            resource_type="IMAGE",
            duration_seconds=None,
            resolution_width=width,
            resolution_height=height,
            license_type="CC_BY",
            cost_usd=0.055,
            mime="image/png",
        )

    @staticmethod
    def _output_dir() -> str:
        return "ai_assets"


# =============================================================================
# OpenAI (DALL-E 3) — API síncrona directa
# =============================================================================

class OpenAIImageProvider(AIProvider):
    """
    Generación de imágenes vía OpenAI DALL-E 3. Flujo: POST /images/generations
    -> b64_json o url. Usamos url para descargar.
    """

    BASE_URL = "https://api.openai.com/v1"
    DEFAULT_TIMEOUT = 90.0

    def __init__(self, api_key: str, model: str = "dall-e-3"):
        self.api_key = api_key
        self.model = model

    @property
    def provider_id(self) -> str:
        return "OPENAI_DALLE3"

    def capabilities(self) -> AICapability:
        return AICapability(
            task_types={TASK_TEXT_TO_IMAGE, TASK_GRAPHIC_VECTOR, TASK_SCREEN_CAPTURE},
            is_local=False,
            gpu_required=False,
            supports_vertical_native=False,  # DALL-E 3 solo soporta 1024x1024, 1792x1024, 1024x1792
            quality=75.0,
            cost=40.0,       # ~$0.040/imagen
            latency=30.0,
            compliance=70.0,
        )

    async def generate(self, request: AISelectionRequest) -> AIGenerationResult:
        prompt = request.prompt_metadata.get("prompt_raw", "ai-asset")
        # DALL-E 3 soporta 1024x1792 (vertical) y 1792x1024 (horizontal)
        size = "1792x1024" if request.aspect_ratio != "9:16" else "1024x1792"
        width, height = _resolve_dimensions(request)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "prompt": prompt[:4000],  # límite de DALL-E 3
            "n": 1,
            "size": size,
            "response_format": "url",
        }
        url = f"{self.BASE_URL}/images/generations"

        async with httpx.AsyncClient(timeout=self.DEFAULT_TIMEOUT) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

        image_url = (data.get("data") or [{}])[0].get("url")
        if not image_url:
            raise RuntimeError("OpenAI no devolvió URL de imagen")

        file_path = os.path.join(self._output_dir(), _output_filename(request, "openai"))
        ok = await _download_png(image_url, {}, file_path)
        if not ok:
            raise RuntimeError(f"Falló la descarga del PNG de OpenAI: {file_path}")

        return AIGenerationResult(
            file_path=file_path,
            resource_type="IMAGE",
            duration_seconds=None,
            resolution_width=width,
            resolution_height=height,
            license_type="CC_BY",
            cost_usd=0.040,
            mime="image/png",
        )

    @staticmethod
    def _output_dir() -> str:
        return "ai_assets"
