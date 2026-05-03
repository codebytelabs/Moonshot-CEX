"""
LoadSkillTool — returns a skill markdown body inline for the agent.
"""
from __future__ import annotations

from ..agent.tools import Tool
from ..agent.skills import SkillLoader


class LoadSkillTool(Tool):
    name = "load_skill"
    description = "Load a named skill's full markdown content into the conversation. Use to activate domain expertise."
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Skill name, e.g. perp-funding-basis"},
        },
        "required": ["name"],
    }

    def __init__(self, loader: SkillLoader) -> None:
        self._loader = loader

    async def run(self, name: str):
        skill = self._loader.get(name)
        if skill is None:
            available = [s.name for s in self._loader.list()]
            return {"error": f"Skill '{name}' not found. Available: {available}"}
        return {"name": name, "content": skill.body}
