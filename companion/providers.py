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
    is_cloud: bool   # True = prompt goes to a host you have not trusted; requires a confirmed preview
    is_remote: bool  # True = prompt leaves this machine at all (cloud, or a trusted LAN host)

    def generate(self, prompt: str, *, timeout: Optional[int] = None, schema: Optional[dict] = None) -> str:
        """Returns the raw text the model produced. Callers are
        responsible for parsing/validating that text — providers never
        parse domain JSON themselves, so swapping providers can't
        silently change validation behavior."""
        ...


LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
DEFAULT_OLLAMA_URL = "http://localhost:11434"


def parse_trusted_hosts(raw: Optional[str]) -> frozenset:
    """TRUSTED_LOCAL_HOSTS: comma-separated exact hostnames/IPs the user
    owns (e.g. a GPU server on the LAN). No wildcards or CIDR ranges — an
    entry containing '*' or '/' is ignored, so a typo fails closed."""
    hosts = (h.strip().lower() for h in (raw or "").split(","))
    return frozenset(h for h in hosts if h and "*" not in h and "/" not in h)


def _host_of(url: str) -> str:
    return (urllib.parse.urlparse(url).hostname or "").lower()


def _is_remote(url: str) -> bool:
    return _host_of(url) not in LOOPBACK_HOSTS


def _is_cloud(url: str, trusted: frozenset) -> bool:
    host = _host_of(url)
    return host not in LOOPBACK_HOSTS and host not in trusted


class OllamaProvider:
    """Same call pattern as TaskTrack's voice_intake.py
    (parse_task_with_ollama): raw urllib POST to /api/generate,
    temperature=0, no third-party dependencies. Output is constrained by
    a JSON schema when the caller supplies one (structured outputs); the
    reply is still parsed and validated by propose.py either way.

    base_url may point at another machine you own (e.g. a GPU server) if
    its host is in TRUSTED_LOCAL_HOSTS; build_registry enforces that."""

    name = "ollama"

    def __init__(self, model: str = "qwen2.5:3b", base_url: str = DEFAULT_OLLAMA_URL,
                 trusted_hosts: frozenset = frozenset(), timeout: int = 30):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.trusted_hosts = trusted_hosts
        self.timeout = timeout
        self.config_warning: Optional[str] = None

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/api/generate"

    @property
    def tags_url(self) -> str:
        return f"{self.base_url}/api/tags"

    @property
    def destination(self) -> str:
        return urllib.parse.urlparse(self.base_url).netloc

    @property
    def is_remote(self) -> bool:
        return _is_remote(self.base_url)

    @property
    def is_cloud(self) -> bool:
        return _is_cloud(self.base_url, self.trusted_hosts)

    def _post(self, fmt, prompt: str, timeout: int) -> dict:
        body = json.dumps({
            "model": self.model,
            "prompt": prompt,
            "format": fmt,
            "stream": False,
            "options": {"temperature": 0},
        }).encode()
        req = urllib.request.Request(
            self.endpoint, data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())

    def generate(self, prompt: str, *, timeout: Optional[int] = None, schema: Optional[dict] = None) -> str:
        timeout = timeout or self.timeout
        try:
            try:
                payload = self._post(schema or "json", prompt, timeout)
            except urllib.error.HTTPError as exc:
                if schema is None or exc.code != 400:
                    raise
                # An Ollama too old for schema-constrained output rejects the
                # request; plain JSON mode still works, and propose.py validates.
                payload = self._post("json", prompt, timeout)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            raise ProviderError(f"Ollama returned {exc.code}: {detail[:300]}") from exc
        except urllib.error.URLError as exc:
            raise ProviderError(
                f"Could not reach Ollama at {self.endpoint} — is `ollama serve` running? ({exc})"
            ) from exc
        except TimeoutError as exc:
            raise ProviderError(
                f"Ollama at {self.endpoint} did not answer within {timeout}s "
                "(a cold model load can take longer; raise OLLAMA_TIMEOUT_SECONDS)."
            ) from exc

        text = payload.get("response", "")
        if not text:
            raise ProviderError(f"Ollama returned an empty response (model: {self.model!r}).")
        return text


def is_ollama_reachable(tags_url: str = DEFAULT_OLLAMA_URL + "/api/tags", timeout: int = 2) -> bool:
    try:
        with urllib.request.urlopen(tags_url, timeout=timeout):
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
    except TimeoutError as exc:
        raise ProviderError(f"{label} did not answer within {timeout}s.") from exc
    except json.JSONDecodeError as exc:
        raise ProviderError(f"{label} returned a non-JSON response.") from exc


class ClaudeProvider:
    """Anthropic Messages API over plain urllib (no SDK dependency)."""
    name = "claude"
    is_cloud = True  # always — even if ANTHROPIC_BASE_URL points elsewhere (e.g. a proxy)
    is_remote = True

    def __init__(self, api_key: Optional[str], model: str = "claude-sonnet-5",
                 base_url: str = "https://api.anthropic.com"):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")

    @property
    def destination(self) -> str:
        return urllib.parse.urlparse(self.base_url).netloc

    def generate(self, prompt: str, *, timeout: Optional[int] = None, schema: Optional[dict] = None) -> str:
        timeout = timeout or 60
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
                 base_url: str = "https://api.openai.com/v1", trusted_hosts: frozenset = frozenset()):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.trusted_hosts = trusted_hosts

    @property
    def destination(self) -> str:
        return urllib.parse.urlparse(self.base_url).netloc

    @property
    def is_remote(self) -> bool:
        return _is_remote(self.base_url)

    @property
    def is_cloud(self) -> bool:
        return _is_cloud(self.base_url, self.trusted_hosts)

    def generate(self, prompt: str, *, timeout: Optional[int] = None, schema: Optional[dict] = None) -> str:
        timeout = timeout or 60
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
    trusted = parse_trusted_hosts(env.get("TRUSTED_LOCAL_HOSTS"))
    model = env.get("OLLAMA_MODEL") or "qwen2.5:3b"
    timeout = _int_or(env.get("OLLAMA_TIMEOUT_SECONDS"), 30)
    ollama = OllamaProvider(model, env.get("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_URL, trusted, timeout)
    if ollama.is_cloud:
        # Ollama is the no-preview default, so a remote host that is not
        # explicitly trusted must not be used silently: ignore it, say so.
        warning = (f"OLLAMA_BASE_URL host {_host_of(ollama.base_url)!r} is not loopback and not in "
                   f"TRUSTED_LOCAL_HOSTS — ignoring it and using {DEFAULT_OLLAMA_URL}.")
        ollama = OllamaProvider(model, DEFAULT_OLLAMA_URL, trusted, timeout)
        ollama.config_warning = warning
    return {
        "ollama": ollama,
        "claude": ClaudeProvider(
            env.get("ANTHROPIC_API_KEY"), env.get("ANTHROPIC_MODEL") or "claude-sonnet-5",
            env.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com"),
        "openai_compat": OpenAICompatProvider(
            env.get("OPENAI_COMPAT_API_KEY"), env.get("OPENAI_COMPAT_MODEL") or "gpt-4o-mini",
            env.get("OPENAI_COMPAT_BASE_URL") or "https://api.openai.com/v1", trusted),
    }


def _int_or(raw: Optional[str], default: int) -> int:
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return value if value > 0 else default


def is_configured(provider) -> bool:
    if provider.name == "ollama":
        return True
    if provider.name == "openai_compat" and not provider.is_cloud:
        return True  # local server: key optional
    return bool(getattr(provider, "api_key", None))


def provider_status(registry: dict) -> list[dict]:
    """What the UI may show. Never includes the key itself."""
    return [{
        "name": p.name, "model": p.model, "is_cloud": p.is_cloud, "is_remote": p.is_remote,
        "configured": is_configured(p), "destination": p.destination,
    } for p in registry.values()]
