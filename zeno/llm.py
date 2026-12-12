"""Model routing.

``ModelRouter`` is the one interface the orchestrator, planner, agents, vision and
voice layers use. ``GeminiRouter`` talks to the Gemini REST API with the stdlib
(no SDK required), with a timeout and bounded retries. ``OfflineRouter`` is the
deterministic fallback used when no key is configured (and in tests).
The HTTP transport is injectable so every caller is unit-testable offline.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

log = logging.getLogger(__name__)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

Transport = Callable[[str, Dict[str, str], bytes, float], Dict[str, Any]]


@runtime_checkable
class ModelRouter(Protocol):
    def reason(self, prompt: str) -> str: ...

    def summarize(self, text: str) -> str: ...


class LLMError(RuntimeError):
    pass


def _urllib_transport(url: str, headers: Dict[str, str], body: bytes, timeout: float) -> Dict[str, Any]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")[:300]
        raise LLMError(f"HTTP {exc.code}: {detail}") from None


class OfflineRouter:
    """Deterministic stand-in: echoes prompts. Keeps the assistant usable without a key."""

    offline = True

    def reason(self, prompt: str) -> str:
        return prompt

    def summarize(self, text: str) -> str:
        return text

    def describe_image(self, image_png: bytes, prompt: str) -> str:
        return f"[offline] image of {len(image_png)} bytes; prompt: {prompt}"

    def transcribe(self, wav_bytes: bytes) -> str:
        return ""


class GeminiRouter:
    offline = False

    def __init__(
        self,
        api_key: str,
        reasoning_model: str = "gemini-2.5-flash",
        fast_model: str = "gemini-2.5-flash-lite",
        timeout: float = 60.0,
        retries: int = 2,
        transport: Optional[Transport] = None,
    ):
        if not api_key:
            raise ValueError("GeminiRouter needs an API key")
        self._api_key = api_key
        self.reasoning_model = reasoning_model
        self.fast_model = fast_model
        self.timeout = timeout
        self.retries = retries
        self._transport = transport or _urllib_transport

    def __repr__(self) -> str:  # never show the key
        return f"GeminiRouter(reasoning={self.reasoning_model!r}, fast={self.fast_model!r})"

    def _generate(self, model: str, parts: List[Dict[str, Any]]) -> str:
        body = json.dumps({"contents": [{"role": "user", "parts": parts}]}).encode("utf-8")
        headers = {"Content-Type": "application/json", "x-goog-api-key": self._api_key}
        url = GEMINI_URL.format(model=model)
        last: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            try:
                data = self._transport(url, headers, body, self.timeout)
                return _extract_text(data)
            except LLMError as exc:
                last = exc
                if not any(code in str(exc) for code in ("HTTP 429", "HTTP 500", "HTTP 503")):
                    break
            except (OSError, ValueError) as exc:
                last = exc
            time.sleep(min(2 ** attempt, 8) * 0.5)
        raise LLMError(f"Gemini call failed: {last}")

    def reason(self, prompt: str) -> str:
        return self._generate(self.reasoning_model, [{"text": prompt}])

    def summarize(self, text: str) -> str:
        return self._generate(self.fast_model, [{"text": "Summarise concisely for the user:\n\n" + text}])

    def describe_image(self, image_png: bytes, prompt: str) -> str:
        return self._generate(
            self.fast_model,
            [{"text": prompt}, {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(image_png).decode()}}],
        )

    def transcribe(self, wav_bytes: bytes) -> str:
        return self._generate(
            self.fast_model,
            [
                {"text": "Transcribe this audio verbatim. Reply with the transcript only."},
                {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav_bytes).decode()}},
            ],
        )


def _extract_text(data: Dict[str, Any]) -> str:
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        raise LLMError(f"unexpected Gemini response: {str(data)[:200]}") from None
    return "".join(p.get("text", "") for p in parts).strip()


def build_router(settings=None):
    from zeno.config import get_settings

    s = settings or get_settings()
    key = s.secret("GEMINI_API_KEY").get()
    if not key:
        log.info("GEMINI_API_KEY not configured; using offline router")
        return OfflineRouter()
    return GeminiRouter(key, s.reasoning_model, s.fast_model, timeout=s.step_timeout_s)
