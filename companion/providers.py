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
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Mapping, Optional, Protocol

SECRETS_FILE = Path(__file__).resolve().parent / "secrets.env"
MAX_OUTPUT_TOKENS = 1024  # per-run cap on what a cloud model may generate


class ProviderError(Exception):
    pass


class ModelProvider(Protocol):
    name: str
    model: str
    is_cloud: bool  # True = prompt leaves this machine; requires a confirmed preview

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

    name = "ollama"
    is_cloud = False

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


# ------------------------------------------------------------ cloud (Stage 5)
def _post_json(url: str, headers: dict, payload: dict, timeout: int, label: str) -> dict:
    """Shared by the cloud providers. Error text never includes request
    headers (which carry the API key)."""
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise ProviderError(f"{label} returned {exc.code}: {detail[:300]}") from exc
    except urllib.error.URLError as exc:
        raise ProviderError(f"Could not reach {label}: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise ProviderError(f"{label} returned a non-JSON response.") from exc


class ClaudeProvider:
    """Anthropic Messages API over plain urllib (no SDK dependency)."""
    name = "claude"
    is_cloud = True  # always — even if ANTHROPIC_BASE_URL points elsewhere (e.g. a proxy)

    def __init__(self, api_key: Optional[str], model: str = "claude-sonnet-5",
                 base_url: str = "https://api.anthropic.com"):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")

    @property
    def destination(self) -> str:
        return urllib.parse.urlparse(self.base_url).netloc

    def generate(self, prompt: str, *, timeout: int = 60) -> str:
        if not self.api_key:
            raise ProviderError("No Anthropic API key configured (set ANTHROPIC_API_KEY in companion/secrets.env).")
        payload = _post_json(
            f"{self.base_url}/v1/messages",
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            {"model": self.model, "max_tokens": MAX_OUTPUT_TOKENS, "temperature": 0,
             "messages": [{"role": "user", "content": prompt}]},
            timeout, "the Anthropic API",
        )
        text = "".join(b.get("text", "") for b in payload.get("content", []) if b.get("type") == "text")
        if not text.strip():
            raise ProviderError(f"Claude returned no text (model: {self.model!r}).")
        return text


class OpenAICompatProvider:
    """Any server speaking POST {base_url}/chat/completions: OpenAI,
    Gemini's OpenAI-compatible endpoint, or a local server (LM Studio,
    vLLM...). Whether it counts as 'cloud' is decided by the host: a
    loopback base_url never leaves this machine."""
    name = "openai_compat"

    def __init__(self, api_key: Optional[str], model: str = "gpt-4o-mini",
                 base_url: str = "https://api.openai.com/v1"):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")

    @property
    def destination(self) -> str:
        return urllib.parse.urlparse(self.base_url).netloc

    @property
    def is_cloud(self) -> bool:
        host = urllib.parse.urlparse(self.base_url).hostname or ""
        return host not in {"localhost", "127.0.0.1", "::1"}

    def generate(self, prompt: str, *, timeout: int = 60) -> str:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        payload = _post_json(
            f"{self.base_url}/chat/completions", headers,
            {"model": self.model, "max_tokens": MAX_OUTPUT_TOKENS, "temperature": 0,
             "messages": [{"role": "user", "content": prompt}]},
            timeout, f"{self.destination}",
        )
        try:
            text = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("Unexpected response shape from the OpenAI-compatible server.") from exc
        if not isinstance(text, str) or not text.strip():
            raise ProviderError(f"The server returned no text (model: {self.model!r}).")
        return text


def load_secrets_file(path: Path = SECRETS_FILE) -> tuple[dict, Optional[str]]:
    """Parse KEY=VALUE lines. Returns (values, warning). The file is
    gitignored; a warning is returned if other users can read it."""
    if not path.exists():
        return {}, None
    warning = None
    if path.stat().st_mode & 0o077:
        warning = f"{path.name} is readable by other users — run: chmod 600 {path}"
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values, warning


def build_registry(env: Optional[Mapping[str, str]] = None) -> dict:
    """Name -> provider. Ollama is always present and is the default;
    cloud providers are present too (so the UI can say 'no key yet') but
    unusable until a key is set. Keys come from the environment or
    companion/secrets.env — never from the extension, SQLite, or git."""
    if env is None:
        file_values, _ = load_secrets_file()
        env = {**file_values, **os.environ}
    return {
        "ollama": OllamaProvider(),
        "claude": ClaudeProvider(
            env.get("ANTHROPIC_API_KEY"), env.get("ANTHROPIC_MODEL") or "claude-sonnet-5",
            env.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"),
        "openai_compat": OpenAICompatProvider(
            env.get("OPENAI_COMPAT_API_KEY"), env.get("OPENAI_COMPAT_MODEL") or "gpt-4o-mini",
            env.get("OPENAI_COMPAT_BASE_URL") or "https://api.openai.com/v1"),
    }


def is_configured(provider) -> bool:
    if provider.name == "ollama":
        return True
    if provider.name == "openai_compat" and not provider.is_cloud:
        return True  # local server: key optional
    return bool(getattr(provider, "api_key", None))


def provider_status(registry: dict) -> list[dict]:
    """What the UI may show. Never includes the key itself."""
    return [{
        "name": p.name, "model": p.model, "is_cloud": p.is_cloud, "configured": is_configured(p),
        "destination": getattr(p, "destination", "localhost:11434"),
    } for p in registry.values()]
