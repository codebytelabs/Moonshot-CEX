"""
SessionSearchTool — FTS5 search over sessions.db conversation history.
"""
from __future__ import annotations

from ..agent.tools import Tool
from ..session.search import SessionSearch


class SessionSearchTool(Tool):
    name = "session_search"
    description = "Full-text search over past conversation sessions. Returns top-k matching message excerpts."
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer", "default": 5},
        },
        "required": ["query"],
    }

    def __init__(self, search: SessionSearch) -> None:
        self._search = search

    async def run(self, query: str, limit: int = 5):
        results = self._search.search(query, k=limit)
        return {"results": results, "count": len(results)}
