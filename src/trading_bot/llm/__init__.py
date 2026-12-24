"""LLM clients used to direct the analyst committee.

The committee (see :mod:`trading_bot.committee`) asks an LLM for the final
trading decision. Only Google's Gemini free tier is wired in here; the client
talks to the REST endpoint with ``requests`` so no heavy SDK is required.
"""

from trading_bot.llm.base import LLMClient, LLMMessage
from trading_bot.llm.gemini import GeminiClient, build_gemini_client

__all__ = ["LLMClient", "LLMMessage", "GeminiClient", "build_gemini_client"]
