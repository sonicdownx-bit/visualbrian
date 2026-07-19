"""
Pruebas del sistema de configuración de proveedores de IA (VB-ENG-003).

Valida: settings_store (ofuscación, roundtrip), factories (con/sin config),
endpoints de la API, y fallback al default determinista. Usa el mismo patrón
de runner propio que los demás test_*_engine.py.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile

from database import ProjectDatabase
from settings_store import (
    load_providers_config, save_providers_config, get_active_llm,
    get_active_image, get_public_config, get_provider_config,
    obfuscate, deobfuscate, mask_key, PROVIDER_CATALOG, CONFIG_FILE,
)
from narrative_engine import (
    RuleBasedSemanticAnalyzer, DeterministicEmbeddingProvider, IdeaAdapter,
)
from ai_selection_engine import DeterministicImageProvider


# =============================================================================
# Helpers
# =============================================================================

def _backup_and_clear_config():
    """Respalda config existente y trabaja en un directorio temporal limpio."""
    backup = {}
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            backup["content"] = f.read()
        os.remove(CONFIG_FILE)
    if os.path.exists("config"):
        backup["config_dir_existed"] = True
    return backup


def _restore_config(backup):
    """Restaura el config original."""
    if os.path.exists(CONFIG_FILE):
        os.remove(CONFIG_FILE)
    if os.path.exists("config") and not backup.get("config_dir_existed"):
        os.rmdir("config")
    if backup.get("content"):
        os.makedirs("config", exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            f.write(backup["content"])


def _save_test_config(provider_id, category, api_key, model=None, enabled=True):
    """Guarda una config mínima de prueba con un proveedor activo."""
    config = load_providers_config()
    config["providers"][provider_id] = {
        "api_key": api_key,
        "model": model or PROVIDER_CATALOG[provider_id]["default_model"],
        "enabled": enabled,
    }
    if category == "llm":
        config["active_llm"] = provider_id
    else:
        config["active_image"] = provider_id
    save_providers_config(config)


async def run_tests():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    backup = _backup_and_clear_config()

    try:
        # ==================================================================
        # PRUEBA 1: Ofuscación de API keys
        # ==================================================================
        print("\n--- PRUEBA 1: Ofuscación de API keys ---")
        test_key = "sk-groq-test-1234567890ABCDEF"
        obf = obfuscate(test_key)
        assert deobfuscate(obf) == test_key, "Roundtrip de ofuscación falló"
        assert test_key not in obf, "La key aparece en texto plano en su forma ofuscada"
        assert mask_key(test_key) == "sk-g...CDEF", f"mask_key incorrecto: {mask_key(test_key)}"
        assert mask_key("") == "", "mask_key de vacío debe ser vacío"
        assert deobfuscate("") == "", "deobfuscate de vacío debe ser vacío"
        print(f"  Roundtrip OK | ofuscada no expone key | mask: {mask_key(test_key)}")
        print("  Prueba 1 EXITOSA.")

        # ==================================================================
        # PRUEBA 2: settings_store sin config -> defaults
        # ==================================================================
        print("\n--- PRUEBA 2: Sin config -> defaults ---")
        cfg = load_providers_config()
        assert cfg["active_llm"] is None
        assert cfg["active_image"] is None
        assert get_active_llm() is None
        assert get_active_image() is None
        assert all(not p["api_key"] for p in cfg["providers"].values())
        print("  active_llm=None, active_image=None, providers sin keys")
        print("  Prueba 2 EXITOSA.")

        # ==================================================================
        # PRUEBA 3: Guardar + cargar roundtrip (keys preservadas)
        # ==================================================================
        print("\n--- PRUEBA 3: Roundtrip guardar/cargar ---")
        _save_test_config("groq", "llm", "sk-groq-real-key")
        cfg2 = load_providers_config()
        assert cfg2["active_llm"] == "groq"
        assert cfg2["providers"]["groq"]["enabled"] is True

        active = get_active_llm()
        assert active is not None
        assert active["provider_id"] == "groq"
        assert active["api_key"] == "sk-groq-real-key", "La key no se desofuscó correctamente"
        print(f"  groq activo, key desofuscada correcta: {active['api_key']}")
        print("  Prueba 3 EXITOSA.")

        # ==================================================================
        # PRUEBA 4: Key no aparece en texto plano en disco
        # ==================================================================
        print("\n--- PRUEBA 4: Key ofuscada en disco ---")
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            disk_content = f.read()
        assert "sk-groq-real-key" not in disk_content, "¡La key aparece en texto plano en disco!"
        print("  Key NO aparece en texto plano en config/providers.json")
        print("  Prueba 4 EXITOSA.")

        # ==================================================================
        # PRUEBA 5: get_public_config enmascara keys (segura para API)
        # ==================================================================
        print("\n--- PRUEBA 5: API pública enmascara keys ---")
        pub = get_public_config()
        groq_pub = pub["providers"]["groq"]
        assert groq_pub["has_key"] is True
        assert groq_pub["api_key_masked"] == "sk-g...-key", f"mask incorrecto: {groq_pub['api_key_masked']}"
        assert "sk-groq-real-key" not in json.dumps(pub), "Key completa expuesta en config pública"
        assert "catalog" in pub, "Falta el catálogo en la config pública"
        print(f"  has_key=True, masked={groq_pub['api_key_masked']}, sin key completa")
        print("  Prueba 5 EXITOSA.")

        # ==================================================================
        # PRUEBA 6: Factory build_narrative_engine SIN config -> determinista
        # ==================================================================
        print("\n--- PRUEBA 6: Factory Narrative sin config -> determinista ---")
        # Limpiar config para esta prueba
        if os.path.exists(CONFIG_FILE):
            os.remove(CONFIG_FILE)

        from providers import build_narrative_engine
        d = tempfile.mkdtemp()
        db = ProjectDatabase(os.path.join(d, "test.db"))
        db.create_schema()

        ne = build_narrative_engine(db)
        assert isinstance(ne.analyzer, RuleBasedSemanticAnalyzer), \
            "Sin config el analyzer debe ser el determinista"
        assert isinstance(ne.embedder, DeterministicEmbeddingProvider)
        # IdeaAdapter sin LLM -> None
        idea_adapter = next(a for a in ne.adapters if isinstance(a, IdeaAdapter))
        assert idea_adapter.llm_expander is None, "Sin config no debe haber LLMExpander"
        print(f"  analyzer: {type(ne.analyzer).__name__}")
        print(f"  idea_adapter.llm_expander: None (sin LLM)")
        print("  Prueba 6 EXITOSA.")

        # ==================================================================
        # PRUEBA 7: Factory build_ai_selection_engine SIN config -> solo deterministas
        # ==================================================================
        print("\n--- PRUEBA 7: Factory AI Selection sin config -> solo deterministas ---")
        from providers import build_ai_selection_engine
        ae = build_ai_selection_engine(db, output_dir="test_ai_tmp")
        provider_types = [type(p).__name__ for p in ae.providers]
        assert "DeterministicImageProvider" in provider_types
        assert "DeterministicVideoProvider" in provider_types
        assert len(ae.providers) == 2, f"Deben ser solo 2 deterministas, hay {len(ae.providers)}"
        print(f"  providers: {provider_types}")
        print("  Prueba 7 EXITOSA.")

        db.close()
        shutil.rmtree(d, ignore_errors=True)

        # ==================================================================
        # PRUEBA 8: Factory CON config de Groq -> analyzer Groq
        # ==================================================================
        print("\n--- PRUEBA 8: Factory Narrative con config Groq -> analyzer Groq ---")
        _save_test_config("groq", "llm", "sk-groq-real-key", model="llama-3.3-70b-versatile")
        d = tempfile.mkdtemp()
        db = ProjectDatabase(os.path.join(d, "test.db"))
        db.create_schema()

        ne2 = build_narrative_engine(db)
        from providers.llm_providers import GroqLLMAnalyzer
        # Con config de Groq, el analyzer es un _ResilientAnalyzer que envuelve
        # al GroqLLMAnalyzer real (para caer al determinista si la API falla).
        from providers import _ResilientAnalyzer
        assert isinstance(ne2.analyzer, _ResilientAnalyzer), \
            f"Con config de Groq el analyzer debe ser _ResilientAnalyzer, es {type(ne2.analyzer).__name__}"
        assert isinstance(ne2.analyzer._ai, GroqLLMAnalyzer), \
            "El analyzer interno del wrapper debe ser GroqLLMAnalyzer"
        # IdeaAdapter ahora debería tener un LLMExpander
        idea_adapter2 = next(a for a in ne2.adapters if isinstance(a, IdeaAdapter))
        assert idea_adapter2.llm_expander is not None, "Con config de Groq debe haber LLMExpander"
        print(f"  analyzer: {type(ne2.analyzer).__name__} -> {type(ne2.analyzer._ai).__name__}")
        print(f"  idea_adapter.llm_expander: {type(idea_adapter2.llm_expander).__name__}")
        print("  Prueba 8 EXITOSA.")

        # ==================================================================
        # PRUEBA 9: Factory CON config de fal.ai -> incluye FalAIProvider
        # ==================================================================
        print("\n--- PRUEBA 9: Factory AI Selection con config fal.ai ---")
        _save_test_config("fal_ai", "image", "fal-test-key", model="fal-ai/flux/schnell")
        ae2 = build_ai_selection_engine(db, output_dir="test_ai_tmp")
        provider_types2 = [type(p).__name__ for p in ae2.providers]
        assert "FalAIProvider" in provider_types2, "Debe incluir FalAIProvider"
        assert "DeterministicImageProvider" in provider_types2, "Debe seguir incluyendo el fallback determinista"
        print(f"  providers: {provider_types2}")
        print(f"  (fal.ai + deterministas como fallback)")
        print("  Prueba 9 EXITOSA.")

        db.close()
        shutil.rmtree(d, ignore_errors=True)

        # ==================================================================
        # PRUEBA 10: Endpoints de la API (vía TestClient)
        # ==================================================================
        print("\n--- PRUEBA 10: Endpoints de configuración ---")
        from fastapi.testclient import TestClient
        import app
        c = TestClient(app.app)

        # GET providers
        r = c.get("/api/settings/providers")
        assert r.status_code == 200
        data = r.json()
        assert "catalog" in data
        assert "groq" in data["catalog"]
        assert "fal_ai" in data["catalog"]

        # GET models
        r2 = c.get("/api/settings/models")
        assert r2.status_code == 200
        assert "groq" in r2.json()

        # POST guardar config
        r3 = c.post("/api/settings/providers", json={
            "active_llm": None, "active_image": None, "providers": {}
        })
        assert r3.status_code == 200
        assert r3.json()["status"] == "saved"

        # POST test sin key
        r4 = c.post("/api/settings/providers/groq/test")
        assert r4.status_code == 200
        assert r4.json()["valid"] is False

        print("  GET /api/settings/providers -> 200")
        print("  GET /api/settings/models -> 200")
        print("  POST /api/settings/providers -> 200 saved")
        print("  POST /test sin key -> valid=False")
        print("  Prueba 10 EXITOSA.")

        print("\n" + "=" * 60)
        print("Todas las validaciones de configuración de proveedores pasaron!")
        print("=" * 60)

    finally:
        _restore_config(backup)
        # Limpieza de temporales
        if os.path.exists("test_ai_tmp"):
            shutil.rmtree("test_ai_tmp", ignore_errors=True)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    asyncio.run(run_tests())


if __name__ == "__main__":
    main()
