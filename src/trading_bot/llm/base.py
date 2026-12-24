"""Protocol and message types for LLM clients.

The committee only needs one capability: turn a list of chat messages into a
JSON object. Concrete clients (Gemini, a local model, a stub) implement
:meth:`LLMClient.complete_json`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@dataclass
class LLMMessage:
    """A single chat message sent to an LLM."""

    role: str  # "system" | "user" | "model"
    content: str


@runtime_checkable
class LLMClient(Protocol):
    """Minimal LLM surface the committee depends on."""

    def complete_json(
        self, messages: List[LLMMessage], *, temperature: float = 0.2
    ) -> Optional[Dict[str, Any]]:
        """Return a parsed JSON object, or ``None`` on any failure.

        The committee treats ``None`` as "LLM unavailable" and falls back to
        deterministic weighted voting, so a client must never raise here.
        """
        ...
