"""
ai_models - embedding_model
============================
Vector embedding model.
"""

from zeno.config import get_settings
from typing import Any, Dict, Optional


class EmbeddingModel:
    """Vector embedding model."""

    def __init__(self, api_key: Optional[str] = None, config: Optional[Dict[str, Any]] = None):
        self.api_key = api_key or get_settings().secret("GEMINI_API_KEY").get()
        self.config = config or {}
        self.model = None
        self.available = bool(self.api_key)

    def execute(self, prompt: str, context: Optional[Dict[str, Any]] = None) -> str:
        """Run a prompt through the model."""
        if not self.available:
            return "EmbeddingModel: no API key configured"
        # TODO: wire to real provider SDK
        return f"{type(self).__name__} stub response for: {prompt[:80]}"

    def is_available(self) -> bool:
        return self.available
