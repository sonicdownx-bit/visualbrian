import json
import re
from typing import Any, Dict, List, Optional

"""
DOCUMENTO DE INGENIERIA: VB-ENG-002
Visual Intelligence Engine (Motor de Inteligencia Visual)

Transforma un Narrative Model en un Storyboard Model. No busca, descarga ni
genera archivos fisicos: solo decide la representacion visual mas adecuada
para cada Narrative Block y publica eventos de dominio en SQLite.
"""


class VisualIntelligenceEngine:
    def __init__(self, db):
        self.db = db

    # ---------- Diario / carga de modelos ----------
    def _emit_event(self, conn, project_id: str, event_type: str,
                    payload: Dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO project_journal (project_id, event_type, payload_json) "
            "VALUES (?, ?, ?)",
            (project_id, event_type, json.dumps(payload, ensure_ascii=False)),
        )
        conn.commit()

    def _has_completed(self, conn, project_id: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM project_journal WHERE project_id = ? AND event_type = ?",
            (project_id, "StoryboardGenerationCompleted"),
        ).fetchone()
        return row is not None

    def _load_latest_narrative_model(self, conn, project_id: str) -> Dict[str, Any]:
        row = conn.execute(
            "SELECT payload_json FROM project_journal "
            "WHERE project_id = ? AND event_type = 'NarrativeProcessingCompleted' "
            "ORDER BY event_id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if row is None:
            raise ValueError(
                f"No existe Narrative Model completado para el proyecto '{project_id}'."
            )
        payload = json.loads(row[0])
        narrative_model = payload.get("narrative_model")
        if not isinstance(narrative_model, dict):
            raise ValueError("El evento NarrativeProcessingCompleted no contiene un modelo valido.")
        return narrative_model

    # ---------- API publica ----------
    async def generate(self, project_id: str,
                       narrative_model: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Ejecuta las 5 fases de VB-ENG-002 y devuelve el Storyboard Model.
        Si no se pasa narrative_model, carga el ultimo modelo narrativo del diario.
        """
        conn = self.db.get_connection()

        if self._has_completed(conn, project_id):
            raise ValueError(
                f"Operacion denegada: el proyecto '{project_id}' ya tiene un "
                "Storyboard Model completado."
            )

        if narrative_model is None:
            narrative_model = self._load_latest_narrative_model(conn, project_id)

        if narrative_model.get("project_id") != project_id:
            raise ValueError(
                "El project_id del Narrative Model no coincide con el proyecto solicitado."
            )

        blocks = narrative_model.get("narrative_blocks", [])
        if not blocks:
            raise ValueError("El Narrative Model no contiene bloques narrativos.")

        self._emit_event(conn, project_id, "StoryboardGenerationStarted", {
            "block_count": len(blocks),
            "narrative_version": narrative_model.get("narrative_version"),
        })

        scenes: List[Dict[str, Any]] = []
        global_metadata = narrative_model.get("global_metadata", {})

        for block in blocks:
            analysis = self._analyze_block(block)
            resource_type = self._assign_resource_type(block, analysis, global_metadata)
            context = self._build_visual_context(block, analysis, global_metadata)
            aesthetic_profile = self._choose_aesthetic_profile(
                block, analysis, global_metadata, resource_type
            )
            context, aesthetic_profile = self._enforce_style_consistency(
                context, aesthetic_profile, global_metadata
            )
            idea = self._compose_visual_idea(block, analysis, context, resource_type)

            scene = self._assemble_scene(
                block=block,
                index=len(scenes) + 1,
                resource_type=resource_type,
                aesthetic_profile=aesthetic_profile,
                context=context,
                idea=idea,
            )
            scenes.append(scene)

        self._emit_event(conn, project_id, "VisualIdeasComposed", {
            "scene_count": len(scenes),
            "idea_ids": [
                s["visual_specification"]["visual_idea"]["idea_id"] for s in scenes
            ],
        })

        storyboard_model = {
            "project_id": project_id,
            "storyboard_version": "1.0",
            "scenes": scenes,
        }

        self._validate_invariants(storyboard_model, narrative_model)

        self._emit_event(conn, project_id, "StoryboardGenerationCompleted", {
            "storyboard_model": storyboard_model,
            "persisted": True,
        })

        return storyboard_model

    # ---------- Fase 1: analisis semantico visual ----------
    def _analyze_block(self, block: Dict[str, Any]) -> Dict[str, Any]:
        concepts = block.get("visual_concepts", [])
        concept_names = [c.get("name", "") for c in concepts if c.get("name")]
        abstractions = [c.get("abstraction") for c in concepts]
        symbolic_count = sum(1 for value in abstractions if value == "SYMBOLIC")
        dominant_emotion = self._dominant_emotion(block.get("emotion_weights", {}))

        return {
            "concept_names": concept_names,
            "concept_density": len(concepts),
            "symbolic_ratio": symbolic_count / max(len(concepts), 1),
            "dominant_emotion": dominant_emotion,
            "has_code": self._has_code_signal(block.get("text_original", "")),
            "has_historical_pre_1890": self._has_historical_pre_1890(
                block.get("text_original", ""), concept_names
            ),
            "is_highly_abstract": self._is_highly_abstract(
                block.get("text_original", ""), concept_names
            ),
            "has_rights_risk": self._has_rights_risk(concept_names),
        }

    @staticmethod
    def _dominant_emotion(emotions: Dict[str, float]) -> str:
        if not emotions:
            return "neutral"
        return max(emotions, key=emotions.get)

    @staticmethod
    def _has_code_signal(text: str) -> bool:
        lowered = text.lower()
        code_tokens = {
            "def ", "function ", "class ", "import ", "console.", "return ",
            "terminal", "comando", "codigo", "script", "api", "{", "}",
            "</", "npm ", "pip ",
        }
        return any(token in lowered for token in code_tokens)

    @staticmethod
    def _has_historical_pre_1890(text: str, concept_names: List[str]) -> bool:
        joined = " ".join([text, *concept_names]).lower()
        historical_tokens = {
            "edad media", "medieval", "imperio romano", "antiguo", "ancient",
            "middle ages", "renaissance", "renacimiento", "siglo xv",
            "siglo xvi", "siglo xvii", "siglo xviii",
        }
        if any(token in joined for token in historical_tokens):
            return True
        years = [int(y) for y in re.findall(r"\b(1[0-8]\d{2})\b", joined)]
        return any(year < 1890 for year in years)

    @staticmethod
    def _is_highly_abstract(text: str, concept_names: List[str]) -> bool:
        joined = " ".join([text, *concept_names]).lower()
        abstract_tokens = {
            "vacio", "existencial", "nada", "verdad", "libertad", "miedo",
            "memoria", "destino", "conciencia", "infinito", "soledad",
            "meaning", "truth", "freedom", "consciousness", "infinity",
            "existential", "void",
        }
        return any(token in joined for token in abstract_tokens)

    @staticmethod
    def _has_rights_risk(concept_names: List[str]) -> bool:
        protected_terms = {
            "starlink", "disney", "marvel", "apple", "windows", "microsoft",
            "google", "youtube", "tesla", "nike", "coca cola", "coca-cola",
        }
        joined = " ".join(concept_names).lower()
        return any(term in joined for term in protected_terms)

    # ---------- Fase 2: asignacion de tipo ----------
    def _assign_resource_type(self, block: Dict[str, Any], analysis: Dict[str, Any],
                              global_metadata: Dict[str, Any]) -> str:
        profile = global_metadata.get("project_profile", "")
        genre = global_metadata.get("global_genre", "")
        intent = block.get("intent", "")

        if analysis["has_code"]:
            return "SCREEN_CAPTURE"
        if profile == "TUTORIAL" or genre == "EDUCATIONAL_TUTORIAL":
            return "GRAPHIC_VECTOR"
        if analysis["has_historical_pre_1890"]:
            return "AI_IMAGE_GENERATION"
        if analysis["is_highly_abstract"]:
            return "AI_IMAGE_GENERATION"
        if intent == "EXPLANATION" and analysis["concept_density"] <= 2:
            return "GRAPHIC_VECTOR"
        return "VIDEO"

    # ---------- Fase 3: contexto visual ----------
    def _build_visual_context(self, block: Dict[str, Any], analysis: Dict[str, Any],
                              global_metadata: Dict[str, Any]) -> Dict[str, Any]:
        dimension = self._visual_dimension(block, analysis, global_metadata)

        if dimension == "TENSION_ALERT":
            return {
                "shot_size": "CLOSE_UP",
                "camera_movement": "SLOW_PUSH_IN",
                "lighting": "LOW_KEY_NEON",
                "dominant_color_palette": ["#0F172A", "#00F0FF", "#EF4444"],
                "blur_background": bool(analysis["has_rights_risk"]),
            }
        if dimension == "EXPLANATION_DATA":
            return {
                "shot_size": "MEDIUM_SHOT",
                "camera_movement": "STATIC",
                "lighting": "STUDIO_NEUTRAL",
                "dominant_color_palette": ["#111827", "#F9FAFB", "#38BDF8"],
                "blur_background": bool(analysis["has_rights_risk"]),
            }
        if dimension == "DYNAMIC_ACTION":
            return {
                "shot_size": "DUTCH_ANGLE",
                "camera_movement": "HANDHELD_SIMULATED",
                "lighting": "DYNAMIC_BACKLIGHT",
                "dominant_color_palette": ["#111827", "#F97316", "#2563EB"],
                "blur_background": bool(analysis["has_rights_risk"]),
            }
        return {
            "shot_size": "WIDE_SHOT",
            "camera_movement": "SLOW_PAN",
            "lighting": "SOFT_NATURAL",
            "dominant_color_palette": ["#1F2937", "#D6C6A8", "#F8FAFC"],
            "blur_background": bool(analysis["has_rights_risk"]),
        }

    @staticmethod
    def _visual_dimension(block: Dict[str, Any], analysis: Dict[str, Any],
                          global_metadata: Dict[str, Any]) -> str:
        emotion = analysis["dominant_emotion"]
        intent = block.get("intent", "")
        pacing = block.get("pacing", "")
        genre = global_metadata.get("global_genre", "")

        if intent == "EXPLANATION" or genre == "EDUCATIONAL_TUTORIAL":
            return "EXPLANATION_DATA"
        if emotion in {"alarm", "danger", "suspense"} or intent == "REVELATION_ALERT":
            return "TENSION_ALERT"
        if pacing == "FAST":
            return "DYNAMIC_ACTION"
        return "SOLEMN_WONDER"

    # ---------- Fase 4: composicion ----------
    def _choose_aesthetic_profile(self, block: Dict[str, Any], analysis: Dict[str, Any],
                                  global_metadata: Dict[str, Any],
                                  resource_type: str) -> str:
        profile = global_metadata.get("project_profile", "")
        genre = global_metadata.get("global_genre", "")
        emotion = analysis["dominant_emotion"]

        if resource_type in {"SCREEN_CAPTURE", "GRAPHIC_VECTOR"}:
            return "CLEAN_INFORMATIONAL"
        if resource_type == "AI_IMAGE_GENERATION":
            return "SYMBOLIC_MINIMALISM"
        if profile == "CYBERSECURITY" or emotion in {"alarm", "danger", "suspense"}:
            return "TECH_CYBERPUNK"
        if genre == "DOCUMENTARY_EXPOSURE":
            return "DOCUMENTARY_ARCHIVAL"
        if block.get("pacing") == "FAST":
            return "HIGH_ENERGY_REALISM"
        return "NATURAL_EDITORIAL"

    @staticmethod
    def _enforce_style_consistency(context: Dict[str, Any], aesthetic_profile: str,
                                   global_metadata: Dict[str, Any]):
        genre = global_metadata.get("global_genre", "")
        tone = global_metadata.get("global_tone", "")
        profile = global_metadata.get("project_profile", "")
        intense_lighting = {"LOW_KEY_NEON", "DYNAMIC_BACKLIGHT", "DYNAMIC_STROBE"}

        solemn_documentary = (
            genre == "DOCUMENTARY_EXPOSURE"
            and tone in {"NEUTRAL", "TRUST", "CURIOSITY"}
            and profile != "CYBERSECURITY"
        )
        if solemn_documentary and context.get("lighting") in intense_lighting:
            adjusted = dict(context)
            adjusted.update({
                "shot_size": "WIDE_SHOT",
                "camera_movement": "SLOW_PAN",
                "lighting": "SOFT_NATURAL",
                "dominant_color_palette": ["#1F2937", "#D6C6A8", "#F8FAFC"],
            })
            return adjusted, "DOCUMENTARY_ARCHIVAL"

        return context, aesthetic_profile

    def _compose_visual_idea(self, block: Dict[str, Any], analysis: Dict[str, Any],
                             context: Dict[str, Any], resource_type: str) -> Dict[str, Any]:
        scene_number = int(block.get("index", 1))
        concept_text = self._concept_phrase(analysis["concept_names"])
        if analysis["has_rights_risk"]:
            concept_text = self._genericize_brand_terms(concept_text)

        if resource_type == "SCREEN_CAPTURE":
            description = (
                f"Captura de pantalla limpia que muestra el flujo de {concept_text}, "
                "con interfaz legible y foco en la accion principal."
            )
        elif resource_type == "GRAPHIC_VECTOR":
            description = (
                f"Composicion grafica clara sobre {concept_text}, con formas simples, "
                "jerarquia visual fuerte y espacio para lectura rapida."
            )
        elif resource_type == "AI_IMAGE_GENERATION":
            description = (
                f"Imagen simbolica de {concept_text}, representada como una metafora "
                f"visual en {context['shot_size']} con iluminacion {context['lighting']}."
            )
        else:
            description = (
                f"Plano {context['shot_size']} que muestra {concept_text}, con movimiento "
                f"{context['camera_movement']} e iluminacion {context['lighting']}."
            )

        return {
            "idea_id": f"VI-{scene_number:03d}",
            "description": description,
            "visual_complexity": self._visual_complexity(block, analysis, resource_type),
            "pacing_speed": self._pacing_speed(block, analysis),
        }

    @staticmethod
    def _concept_phrase(concept_names: List[str]) -> str:
        clean = [c for c in concept_names if c]
        if not clean:
            return "el tema principal del bloque"
        if len(clean) == 1:
            return clean[0]
        return ", ".join(clean[:3])

    @staticmethod
    def _genericize_brand_terms(text: str) -> str:
        replacements = {
            "starlink": "servicio de internet satelital",
            "youtube": "plataforma de video",
            "google": "buscador web",
            "windows": "sistema operativo de escritorio",
            "microsoft": "empresa tecnologica",
            "apple": "marca tecnologica",
            "tesla": "vehiculo electrico",
        }
        generic = text
        for brand, replacement in replacements.items():
            generic = re.sub(brand, replacement, generic, flags=re.IGNORECASE)
        return generic

    @staticmethod
    def _visual_complexity(block: Dict[str, Any], analysis: Dict[str, Any],
                           resource_type: str) -> int:
        score = 1
        score += min(analysis["concept_density"], 4) // 2
        if block.get("pacing") == "FAST":
            score += 1
        if resource_type in {"AI_IMAGE_GENERATION", "AI_VIDEO_GENERATION"}:
            score += 1
        return max(1, min(score, 5))

    @staticmethod
    def _pacing_speed(block: Dict[str, Any], analysis: Dict[str, Any]) -> str:
        if block.get("pacing") == "FAST" and analysis["dominant_emotion"] in {
            "alarm", "danger", "suspense",
        }:
            return "VERY_FAST"
        return block.get("pacing", "MEDIUM")

    # ---------- Fase 5: estructuracion ----------
    @staticmethod
    def _assemble_scene(block: Dict[str, Any], index: int, resource_type: str,
                        aesthetic_profile: str, context: Dict[str, Any],
                        idea: Dict[str, Any]) -> Dict[str, Any]:
        start = float(block["time_range"]["start_seconds"])
        end = float(block["time_range"]["end_seconds"])
        return {
            "scene_id": f"SCN-{index:04d}",
            "associated_block_id": block["block_id"],
            "index": index,
            "timing": {
                "start_seconds": start,
                "end_seconds": end,
                "nominal_duration": round(end - start, 3),
            },
            "visual_specification": {
                "resource_type_target": resource_type,
                "aesthetic_profile": aesthetic_profile,
                "visual_context": context,
                "visual_idea": idea,
            },
        }

    def _validate_invariants(self, storyboard_model: Dict[str, Any],
                             narrative_model: Dict[str, Any]) -> None:
        scenes = storyboard_model.get("scenes", [])
        blocks = narrative_model.get("narrative_blocks", [])

        if len(scenes) != len(blocks):
            raise ValueError(
                "Regla 1 violada: el Storyboard debe tener una escena por bloque narrativo."
            )

        for scene, block in zip(scenes, blocks):
            timing = scene["timing"]
            block_time = block["time_range"]
            if scene["associated_block_id"] != block["block_id"]:
                raise ValueError(
                    "Regla 1 violada: una escena no apunta al bloque narrativo asociado."
                )
            if abs(timing["start_seconds"] - block_time["start_seconds"]) > 1e-6:
                raise ValueError("Regla 1 violada: start_seconds no coincide.")
            if abs(timing["end_seconds"] - block_time["end_seconds"]) > 1e-6:
                raise ValueError("Regla 1 violada: end_seconds no coincide.")

            resource_type = scene["visual_specification"].get("resource_type_target")
            if not isinstance(resource_type, str) or not resource_type:
                raise ValueError(
                    "Regla 2 violada: resource_type_target debe ser un unico string."
                )

        self._validate_style_consistency(storyboard_model, narrative_model)

    @staticmethod
    def _validate_style_consistency(storyboard_model: Dict[str, Any],
                                    narrative_model: Dict[str, Any]) -> None:
        global_metadata = narrative_model.get("global_metadata", {})
        genre = global_metadata.get("global_genre", "")
        tone = global_metadata.get("global_tone", "")
        profile = global_metadata.get("project_profile", "")
        intense_lighting = {"LOW_KEY_NEON", "DYNAMIC_BACKLIGHT", "DYNAMIC_STROBE"}

        if not (
            genre == "DOCUMENTARY_EXPOSURE"
            and tone in {"NEUTRAL", "TRUST", "CURIOSITY"}
            and profile != "CYBERSECURITY"
        ):
            return

        for scene in storyboard_model.get("scenes", []):
            lighting = scene["visual_specification"]["visual_context"].get("lighting")
            if lighting in intense_lighting:
                raise ValueError(
                    "Regla 3 violada: estilo intenso incompatible con documental solemne."
                )
