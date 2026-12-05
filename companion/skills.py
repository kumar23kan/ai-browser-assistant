"""Pure skill logic: no DB, no HTTP — easy to unit test.

A skill here is a reviewed, saved recipe for one ask: a goal template,
which context it needs (page and/or file), and the action type the
result must have. It is data, not code: replay goes through the same
/propose validator and approval clicks as any other ask, so a saved
skill can only ever produce the whitelisted actions in propose.py.
"""
from __future__ import annotations

import re
from typing import Optional

from propose import ALLOWED_ACTION_TYPES

_MAX = {"purpose": 500, "trigger_text": 500, "goal_template": 1000, "checks": 1000, "name": 80}
_STOPWORDS = {"the", "and", "for", "this", "that", "with", "from", "what", "how", "you", "are",
              "can", "please", "about", "into", "page", "make", "give"}


def clean_fields(raw: dict) -> dict:
    """Validate/normalise user-supplied skill fields; raises ValueError."""
    out = {}
    for key in ("purpose", "trigger_text", "goal_template", "checks"):
        val = raw.get(key, "")
        if not isinstance(val, str):
            raise ValueError(f"{key} must be text")
        val = val.strip()
        if len(val) > _MAX[key]:
            raise ValueError(f"{key} is too long (max {_MAX[key]} characters)")
        out[key] = val
    if not out["goal_template"]:
        raise ValueError("goal_template is required")
    for key in ("needs_page", "needs_file"):
        out[key] = bool(raw.get(key, False))
    expected = raw.get("expected_action_type") or None
    if expected is not None and expected not in ALLOWED_ACTION_TYPES:
        raise ValueError(f"expected_action_type must be one of {sorted(ALLOWED_ACTION_TYPES)}")
    out["expected_action_type"] = expected
    return out


def clean_name(name) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name is required")
    name = name.strip()
    if len(name) > _MAX["name"]:
        raise ValueError(f"name is too long (max {_MAX['name']} characters)")
    return name


MAX_IMPORT_SKILLS = 20
MAX_IMPORT_CHARS = 50_000


def parse_import(raw) -> list[tuple[str, dict]]:
    """Turn pasted JSON (a skill from this app's Export, a flat
    {name, goal_template, ...} object, or a list of either) into
    [(name, cleaned_fields)]. Anything about status/approval in the input
    is ignored: imports only ever become drafts. For an exported skill
    with several versions, only the newest version's fields are used.
    Raises ValueError on anything malformed."""
    items = raw if isinstance(raw, list) else [raw]
    if not items or len(items) > MAX_IMPORT_SKILLS:
        raise ValueError(f"import 1-{MAX_IMPORT_SKILLS} skills at a time")
    out = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("each skill must be a JSON object")
        source = item
        versions = item.get("versions")
        if versions is not None:
            if not isinstance(versions, list) or not versions or not all(isinstance(v, dict) for v in versions):
                raise ValueError("'versions' must be a non-empty list of objects")
            source = max(versions, key=lambda v: v.get("version") if isinstance(v.get("version"), int) else 0)
        out.append((clean_name(item.get("name")), clean_fields(source)))
    return out


def draft_from_run(run: dict) -> tuple[str, dict]:
    """Seed a draft from a finished run. Only the user's own goal and the
    run's shape (page/file used, action type) are captured — never page
    or file text, which is untrusted and must not become a saved prompt."""
    goal = run["goal"]
    fields = {
        "purpose": goal, "trigger_text": goal, "goal_template": goal,
        "needs_page": bool(run.get("page_url")), "needs_file": bool(run.get("file_ref")),
        "expected_action_type": run.get("action_type"), "checks": "",
    }
    return goal[:_MAX["name"]], clean_fields(fields)


def check_replay_inputs(version: dict, page_text: str, has_file: bool) -> Optional[str]:
    if version["needs_page"] and not page_text.strip():
        return "This skill needs a page: click 'Read current page' first."
    if version["needs_file"] and not has_file:
        return "This skill needs a file: allow a folder and pick a file first."
    return None


def check_expected_action(version: dict, action_type: str) -> Optional[str]:
    expected = version.get("expected_action_type")
    if expected and action_type != expected:
        return f"Skill check failed: expected a '{expected}' result but the model returned '{action_type}'."
    return None


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) >= 3 and t not in _STOPWORDS}


def suggest(goal_text: str, versions: list[dict], limit: int = 3) -> list[dict]:
    """Keyword retrieval over approved skills (no embeddings yet)."""
    want = _tokens(goal_text)
    scored = []
    for v in versions:
        have = _tokens(f"{v['name']} {v['purpose']} {v['trigger_text']}")
        overlap = len(want & have)
        if overlap >= min(2, len(have)) and overlap > 0:
            scored.append((overlap, v))
    scored.sort(key=lambda p: p[0], reverse=True)
    return [v for _, v in scored[:limit]]
