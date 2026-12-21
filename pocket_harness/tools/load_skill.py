"""load_skill: the full instructions of one skill from the catalog."""

import os
from typing import ClassVar

from ..skills import SkillLoader
from .base import Tool


class LoadSkillTool(Tool):
    name = "load_skill"
    description = (
        "Load the full instructions of a skill listed under '# Skills'. "
        "Call it before starting a task that matches a skill's description."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Skill name exactly as listed in the catalog",
            },
        },
        "required": ["name"],
    }

    def __init__(self, loader: SkillLoader | None = None):
        # one loader per session, shared with sub-agents through copy.copy
        self.loader = loader

    def catalog(self) -> str:
        return self._loader().catalog()

    def execute(self, name: str) -> str:
        if not name or not name.strip():
            return "Error: name is empty"
        return self._loader().load(name)

    def _loader(self) -> SkillLoader:
        if self.loader is None:
            self.loader = SkillLoader(os.getcwd())
        return self.loader
