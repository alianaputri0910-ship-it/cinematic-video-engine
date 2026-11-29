"""Prompt builder — scene-specific cinematic visual direction."""

from typing import List
from src.models.scene import Scene

CINEMATIC_SUFFIX = (
    "photorealistic cinematic documentary, 16:9 widescreen, "
    "cold blue-grey color palette, restrained warm practical lights, "
    "volumetric atmosphere, realistic production design, subtle film grain, "
    "natural depth of field, high contrast but preserved shadow detail"
)

LIGHTING_PRESETS = [
    "moody moonlight and practical headlights",
    "dramatic motivated side lighting",
    "soft overcast daylight with cool shadows",
    "low-key tungsten practical lighting",
    "cold dawn haze with subtle warm highlights",
]

# Map Indonesian narration beats to concrete, searchable English visual scenes.
SCENE_CUES = [
    (("pedesaan", "pengemudi", "perjalanan", "jalan", "mobil", "tikungan"),
     "English countryside at night, narrow rural road between dark hedgerows and fields, lone car headlights cutting through drifting fog, cinematic tracking shot from behind"),
    (("gelas", "pecah", "pecahan", "dapur"),
     "quiet modern kitchen at night, broken drinking glass shards scattered across tiled floor, intact matching glass on kitchen counter, macro close-up and slow camera push"),
    (("jepang", "pelajar", "pesan", "ponsel", "telepon", "notifikasi"),
     "Japanese student alone in a dim Tokyo apartment at night, close-up smartphone glowing with an unread text message, rainy window reflections, over-shoulder cinematic shot"),
    (("simulasi", "realitas", "glitch", "matrix", "dunia paralel"),
     "surreal cinematic reality glitch, empty dark corridor with subtle digital signal distortion and light flicker, restrained visual effects, slow forward dolly"),
    (("otak", "ingatan", "tidur", "stres", "perhatian"),
     "cinematic macro visualization of human neural pathways and memory fragments, dark scientific documentary atmosphere, slow drifting camera"),
    (("hutan", "kabut", "pepohonan"),
     "dense forest at blue hour, towering trees disappearing into rolling ground fog, a faint warm light in the distance, slow lateral tracking shot"),
    (("rumah", "malam", "ruangan", "sendiri"),
     "isolated house interior at night, one warm practical lamp surrounded by cold blue shadows, quiet unsettling atmosphere, slow push-in"),
]

DEFAULT_VISUAL = (
    "mysterious real-world location at blue hour, atmospheric fog, "
    "one subtle unexplained detail in the environment, cinematic establishing shot"
)


class PromptBuilder:
    """Turn narration beats into specific cinematic scene prompts."""

    def __init__(self):
        self._lighting_index = 0

    def _scene_direction(self, narration: str, fallback: str) -> str:
        text = narration.lower()
        for keywords, direction in SCENE_CUES:
            if any(word in text for word in keywords):
                return direction
        # Keep an already meaningful English prompt; replace rule-based placeholders.
        if fallback.lower().startswith("cinematic scene:"):
            return DEFAULT_VISUAL
        return fallback

    def enhance(self, prompt: str, scene_index: int = 0) -> str:
        lighting = LIGHTING_PRESETS[scene_index % len(LIGHTING_PRESETS)]
        movement = (
            "slow controlled camera push-in with subtle foreground parallax"
            if scene_index % 2 == 0
            else "slow lateral tracking pan with restrained handheld realism"
        )
        return f"{prompt}, {movement}, {lighting}, {CINEMATIC_SUFFIX}"

    def enhance_all(self, scenes: List[Scene]) -> List[Scene]:
        for scene in scenes:
            base = self._scene_direction(scene.narration_text, scene.visual_prompt)
            scene.visual_prompt = self.enhance(base, scene.index)
        return scenes
