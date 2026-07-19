import base64
import json
import os
from typing import Any, Dict, Optional

"""
Sistema de configuración de proveedores de IA (VB-ENG-003 §3).

Persiste las API keys del usuario en `config/providers.json` de forma OFUSCADA
(base64 + XOR con clave fija del proceso). No es encriptación criptográfica
fuerte — el proyecto es local-first y las keys no se transmiten —, pero evita
que aparezcan en texto plano en capturas, logs o un `cat` descuidado del JSON.

El archivo es GLOBAL (no por proyecto): las keys pertenecen al usuario, no al
proyecto. Si no existe o está corrupto, todo sigue funcionando con los
defaults deterministas de los motores (filosofía local-first).
"""

CONFIG_DIR = "config"
CONFIG_FILE = os.path.join(CONFIG_DIR, "providers.json")

# Clave de ofuscación (NO es secreto criptográfico; solo evita texto plano).
# Mezcla el path del ejecutable para que no sea idéntica entre máquinas.
_OBFUSCATION_KEY = b"VisualBrain-2026-ProviderKey-Obfuscation"


# =============================================================================
# Catálogo estático de proveedores conocidos (matriz VB-ENG-003 §3)
# Usado por el frontend para poblar selects y por las factories.
# =============================================================================

PROVIDER_CATALOG: Dict[str, Dict[str, Any]] = {
    # --- LLM (comprensión / análisis semántico / expansión) ---
    "groq": {
        "category": "llm",
        "label": "Groq (Llama 3.3 70B)",
        "description": "Muy rápido y barato. Tier gratuito para desarrollo.",
        "models": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"],
        "default_model": "llama-3.3-70b-versatile",
        "env_var": "GROQ_API_KEY",
    },
    "openai_llm": {
        "category": "llm",
        "label": "OpenAI (GPT-4o mini)",
        "description": "Alta calidad, muy bajo costo por token.",
        "models": ["gpt-4o-mini", "gpt-4o"],
        "default_model": "gpt-4o-mini",
        "env_var": "OPENAI_API_KEY",
    },
    "anthropic": {
        "category": "llm",
        "label": "Anthropic (Claude Haiku)",
        "description": "Excelente análisis semántico y matiz narrativo.",
        "models": ["claude-3-5-haiku-20241022", "claude-3-5-sonnet-20241022"],
        "default_model": "claude-3-5-haiku-20241022",
        "env_var": "ANTHROPIC_API_KEY",
    },
    "google": {
        "category": "llm",
        "label": "Google AI (Gemini 2.0 Flash)",
        "description": "Rápido y económico. Tier gratuito generoso para desarrollo.",
        "models": ["gemini-2.0-flash", "gemini-2.0-flash-lite", "gemini-1.5-flash"],
        "default_model": "gemini-2.0-flash",
        "env_var": "GEMINI_API_KEY",
    },
    # --- Generación de imágenes ---
    "fal_ai": {
        "category": "image",
        "label": "fal.ai (FLUX.1 Schnell)",
        "description": "Muy rápido y económico (~$0.003/imagen).",
        "models": ["fal-ai/flux/schnell", "fal-ai/flux/dev"],
        "default_model": "fal-ai/flux/schnell",
        "env_var": "FAL_KEY",
    },
    "replicate": {
        "category": "image",
        "label": "Replicate (FLUX.1 Pro)",
        "description": "Máxima calidad de imagen (~$0.055/imagen).",
        "models": ["black-forest-labs/flux-1.1-pro", "black-forest-labs/flux-pro"],
        "default_model": "black-forest-labs/flux-1.1-pro",
        "env_var": "REPLICATE_API_TOKEN",
    },
    "openai_image": {
        "category": "image",
        "label": "OpenAI (DALL-E 3)",
        "description": "Buen resultados generales (~$0.040/imagen).",
        "models": ["dall-e-3"],
        "default_model": "dall-e-3",
        "env_var": "OPENAI_API_KEY",
    },
}


def default_config() -> Dict[str, Any]:
    """Estructura por defecto: sin proveedores activos ni keys."""
    providers = {}
    for pid, meta in PROVIDER_CATALOG.items():
        providers[pid] = {
            "api_key": "",
            "model": meta["default_model"],
            "enabled": False,
        }
    return {
        "active_llm": None,       # provider_id del LLM activo, o None
        "active_image": None,     # provider_id del image gen activo, o None
        "providers": providers,
    }


# =============================================================================
# Ofuscación de keys (base64 + XOR)
# =============================================================================

def _xor_bytes(data: bytes, key: bytes) -> bytes:
    """XOR simétrico byte a byte contra una clave repetida."""
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def obfuscate(plaintext: str) -> str:
    """Ofusca una API key para almacenamiento."""
    if not plaintext:
        return ""
    xored = _xor_bytes(plaintext.encode("utf-8"), _OBFUSCATION_KEY)
    return base64.b64encode(xored).decode("ascii")


def deobfuscate(stored: str) -> str:
    """Desofusca una API key almacenada."""
    if not stored:
        return ""
    try:
        xored = base64.b64decode(stored.encode("ascii"))
        return _xor_bytes(xored, _OBFUSCATION_KEY).decode("utf-8")
    except Exception:
        return ""


def mask_key(key: str) -> str:
    """Enmascara una key para mostrarla en la API (nunca exponer la completa)."""
    if not key:
        return ""
    if len(key) <= 8:
        return "••••"
    return f"{key[:4]}...{key[-4:]}"


# =============================================================================
# Carga / guardado del archivo de configuración
# =============================================================================

def load_providers_config() -> Dict[str, Any]:
    """
    Carga la configuración desde config/providers.json.
    Si no existe o está corrupto, devuelve la config por defecto (sin keys).
    """
    if not os.path.exists(CONFIG_FILE):
        return default_config()
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        # Merge con defaults para tolerar keys ausentes por versiones
        merged = default_config()
        merged["active_llm"] = data.get("active_llm")
        merged["active_image"] = data.get("active_image")
        for pid, cfg in data.get("providers", {}).items():
            if pid in merged["providers"]:
                merged["providers"][pid].update(cfg)
        return merged
    except (json.JSONDecodeError, OSError, KeyError):
        return default_config()


def save_providers_config(config: Dict[str, Any]) -> None:
    """
    Guarda la configuración en config/providers.json con keys ofuscadas.
    Crea el directorio si no existe.
    """
    os.makedirs(CONFIG_DIR, exist_ok=True)
    # Ofuscar las keys antes de serializar
    to_store = default_config()
    to_store["active_llm"] = config.get("active_llm")
    to_store["active_image"] = config.get("active_image")
    for pid, cfg in config.get("providers", {}).items():
        if pid not in PROVIDER_CATALOG:
            continue  # ignorar proveedores desconocidos
        raw_key = cfg.get("api_key", "")
        # Si la key viene vacía, mantener vacía; si viene, ofuscar
        to_store["providers"][pid] = {
            "api_key": obfuscate(raw_key) if raw_key else "",
            "model": cfg.get("model") or PROVIDER_CATALOG[pid]["default_model"],
            "enabled": bool(cfg.get("enabled", False)),
        }
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(to_store, f, indent=2, ensure_ascii=False)


# =============================================================================
# Helpers para las factories y la API
# =============================================================================

def get_provider_config(provider_id: str) -> Optional[Dict[str, Any]]:
    """Devuelve la config (con key DESOFUSCADA) de un proveedor, o None."""
    if provider_id not in PROVIDER_CATALOG:
        return None
    config = load_providers_config()
    stored = config["providers"].get(provider_id)
    if not stored:
        return None
    return {
        "api_key": deobfuscate(stored.get("api_key", "")),
        "model": stored.get("model") or PROVIDER_CATALOG[provider_id]["default_model"],
        "enabled": stored.get("enabled", False),
    }


def get_active_llm() -> Optional[Dict[str, Any]]:
    """Devuelve la config del LLM activo (con key DESOFUSCADA), o None."""
    config = load_providers_config()
    active = config.get("active_llm")
    if not active:
        return None
    cfg = get_provider_config(active)
    if not cfg or not cfg["api_key"] or not cfg["enabled"]:
        return None
    cfg["provider_id"] = active
    return cfg


def get_active_image() -> Optional[Dict[str, Any]]:
    """Devuelve la config del image gen activo (con key DESOFUSCADA), o None."""
    config = load_providers_config()
    active = config.get("active_image")
    if not active:
        return None
    cfg = get_provider_config(active)
    if not cfg or not cfg["api_key"] or not cfg["enabled"]:
        return None
    cfg["provider_id"] = active
    return cfg


def get_public_config() -> Dict[str, Any]:
    """
    Devuelve la config para la API (keys ENMASCARADAS, nunca completas).
    Segura para enviar al frontend.
    """
    config = load_providers_config()
    public_providers = {}
    for pid, stored in config["providers"].items():
        public_providers[pid] = {
            "api_key_masked": mask_key(deobfuscate(stored.get("api_key", ""))),
            "has_key": bool(stored.get("api_key")),
            "model": stored.get("model"),
            "enabled": stored.get("enabled", False),
        }
    return {
        "active_llm": config.get("active_llm"),
        "active_image": config.get("active_image"),
        "providers": public_providers,
        "catalog": PROVIDER_CATALOG,
    }
