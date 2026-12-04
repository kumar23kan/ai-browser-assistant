"""Model-provider interface. Stage 2 wires up only Ollama (local-first,
per the brief's Section 3), but every provider implements the same
tiny Protocol so Claude/OpenAI/Gemini (Stage 5) are additions later,
not rewrites of this file.

Deliberately not a class hierarchy / plugin registry yet — one real
provider exists, so one small function per provider is enough. Build
the registry when there's a second provider to register.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Protocol


class ProviderError(Exception):
    pass


class ModelProvider(Protocol):
    def generate(self, prompt: str, *, timeout: int = 30) -> str:
        """Returns the raw text the model produced. Callers are
        responsible for parsing/validating that text — providers never
        parse domain JSON themselves, so swapping providers can't
        silently change validation behavior."""
        ...


class OllamaProvider:
    """Same call pattern as TaskTrack's voice_intake.py
    (parse_task_with_ollama): raw urllib POST to /api/generate,
    format=json, temperature=0, no third-party dependencies."""

    def __init__(self, model: str = "qwen2.5:3b", endpoint: str = "http://localhost:11434/api/generate"):
        self.model = model
        self.endpoint = endpoint

    def generate(self, prompt: str, *, timeout: int = 30) -> str:
        body = json.dumps({
            "model": self.model,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "options": {"temperature": 0},
        }).encode()
        req = urllib.request.Request(
            self.endpoint, data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read())
        except urllib.error.URLError as exc:
            raise ProviderError(
                f"Could not reach Ollama at {self.endpoint} — is `ollama serve` running? ({exc})"
            ) from exc
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            raise ProviderError(f"Ollama returned {exc.code}: {detail[:300]}") from exc

        text = payload.get("response", "")
        if not text:
            raise ProviderError(f"Ollama returned an empty response (model: {self.model!r}).")
        return text


def is_ollama_reachable(endpoint: str = "http://localhost:11434/api/tags", timeout: int = 2) -> bool:
    try:
        with urllib.request.urlopen(endpoint, timeout=timeout):
            return True
    except Exception:
        return False
