"""Gemini (Google AI free tier) LLM client over the REST API.

Uses :mod:`requests` against ``generativelanguage.googleapis.com`` so no heavy
SDK is required. The client never raises: on any network / auth / parse error
it returns ``None`` and the committee falls back to deterministic voting.

The decision schema is supplied via ``responseMimeType`` so Gemini returns
strict JSON we can parse directly.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import requests

from trading_bot.llm.base import LLMClient, LLMMessage
from trading_bot.logging_config import get_logger

logger = get_logger(__name__)

_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
_TIMEOUT = 20.0

# Response schema for the decision. Keeps Gemini's output parseable.
_DECISION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "action": {"type": "STRING", "enum": ["EXECUTE", "HOLD", "CLOSE"]},
        "side": {"type": "STRING", "enum": ["buy", "sell", "none"]},
        "confidence": {"type": "NUMBER"},
        "rationale": {"type": "STRING"},
        "suggested_risk_pct": {"type": "NUMBER"},
    },
    "required": ["action", "side", "confidence", "rationale"],
}


class GeminiClient:
    """Thin REST client for Gemini ``generateContent`` returning JSON.

    Parameters
    ----------
    api_key:
        Google AI Studio API key (free tier).
    model:
        Model id, e.g. ``gemini-2.0-flash`` (the free-tier default).
    timeout:
        Per-request timeout in seconds.

    """

    def __init__(
        self, api_key: str, model: str = "gemini-2.0-flash", timeout: float = _TIMEOUT
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout = timeout
        self._url = f"{_BASE_URL}/{model}:generateContent"

    def complete_json(
        self, messages: List[LLMMessage], *, temperature: float = 0.2
    ) -> Optional[Dict[str, Any]]:
        """Send ``messages`` and return parsed JSON, or ``None`` on failure."""
        if not self._api_key:
            return None
        contents = [
            {"role": _role(m.role), "parts": [{"text": m.content}]}
            for m in messages
        ]
        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
                "responseSchema": _DECISION_SCHEMA,
            },
        }
        try:
            resp = requests.post(
                self._url,
                params={"key": self._api_key},
                json=payload,
                timeout=self._timeout,
            )
            if resp.status_code != 200:
                logger.warning(
                    "Gemini returned HTTP %s: %s", resp.status_code, resp.text[:200]
                )
                return None
            data = resp.json()
            text = _extract_text(data)
            if not text:
                logger.warning("Gemini returned no content")
                return None
            return json.loads(text)
        except (requests.RequestException, ValueError, KeyError) as exc:
            logger.warning("Gemini request failed: %s", exc)
            return None


def _role(role: str) -> str:
    """Map our roles to Gemini's ``user`` / ``model`` vocabulary."""
    return "model" if role == "assistant" else "user"


def _extract_text(data: Dict[str, Any]) -> Optional[str]:
    """Pull the text part out of a ``generateContent`` response."""
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        return None
    chunks = [p.get("text", "") for p in parts if isinstance(p, dict)]
    return "".join(chunks) or None


def build_gemini_client(
    api_key: str, model: str = "gemini-2.0-flash"
) -> Optional[LLMClient]:
    """Return a Gemini client when an API key is present, else ``None``."""
    if not api_key:
        return None
    return GeminiClient(api_key=api_key, model=model)
