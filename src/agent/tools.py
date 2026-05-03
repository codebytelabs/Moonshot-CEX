"""
Tool base class and registry for the agent loop.
"""
from __future__ import annotations

import abc
from typing import Any


class Tool(abc.ABC):
    name: str
    description: str
    parameters: dict  # JSON schema

    @abc.abstractmethod
    async def run(self, **kwargs: Any) -> Any: ...

    def to_openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def list(self) -> list[str]:
        return list(self._tools.keys())

    def schemas(self, names: list[str] | None = None) -> list[dict]:
        tools = [self._tools[n] for n in (names or self._tools) if n in self._tools]
        return [t.to_openai_schema() for t in tools]
