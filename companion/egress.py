"""Stage 5: gate for anything that leaves this machine.

Cloud sends are a two-step flow: the user previews the exact prompt
(POST /propose/preview -> stored here), then confirms by sending the
returned preview_id. The stored prompt is what gets sent — it is never
rebuilt — so what the user saw is byte-for-byte what leaves. A preview
is single-use, tied to one provider, and expires.
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

MAX_CLOUD_PROMPT_CHARS = 20000
PREVIEW_TTL_SECONDS = 300
MAX_PENDING_PREVIEWS = 20

# Heuristic only: catches common credential shapes, not every secret.
_SECRET_PATTERNS = [
    ("Anthropic API key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI-style API key", re.compile(r"sk-[A-Za-z0-9_\-]{20,}")),
    ("AWS access key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("password assignment", re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key)\s*[:=]\s*\S{6,}")),
]


def scan_for_secrets(text: str) -> list[str]:
    return [label for label, pattern in _SECRET_PATTERNS if pattern.search(text)]


@dataclass
class Preview:
    id: str
    provider: str
    prompt: str
    created: float
    context: dict = field(default_factory=dict)  # goal, page_url, file_ref, skill, skill_ref


class PreviewStore:
    def __init__(self, ttl: int = PREVIEW_TTL_SECONDS, clock=time.monotonic):
        self._items: dict[str, Preview] = {}
        self._ttl = ttl
        self._clock = clock

    def _expire(self) -> None:
        cutoff = self._clock() - self._ttl
        self._items = {k: v for k, v in self._items.items() if v.created >= cutoff}

    def create(self, provider: str, prompt: str, context: dict) -> Preview:
        self._expire()
        while len(self._items) >= MAX_PENDING_PREVIEWS:
            self._items.pop(next(iter(self._items)))
        preview = Preview(str(uuid.uuid4()), provider, prompt, self._clock(), context)
        self._items[preview.id] = preview
        return preview

    def peek(self, preview_id: object, provider: str) -> Optional[Preview]:
        """Like take() but does not consume (used to check warnings first)."""
        self._expire()
        preview = self._items.get(preview_id) if isinstance(preview_id, str) else None
        return preview if preview is not None and preview.provider == provider else None

    def take(self, preview_id: object, provider: str) -> Optional[Preview]:
        """Consume a preview. None if unknown, expired, already used, or
        confirmed for a different provider than it was shown for."""
        self._expire()
        preview = self._items.get(preview_id) if isinstance(preview_id, str) else None
        if preview is None or preview.provider != provider:
            return None
        del self._items[preview.id]
        return preview
