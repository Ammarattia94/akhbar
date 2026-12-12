"""Remembers what has been posted so stories are never repeated.

The state lives in state/posted.json and is committed back to the repo after each
successful post.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import STATE_PATH

MAX_NEWS = 400
MAX_FPL = 100
MAX_POSTS = 500
MAX_MATCHES = 1500


def empty_state() -> dict[str, list]:
    return {"news": [], "fpl": [], "matches": [], "fixtures": [], "leaders": [], "tables": [], "posts": []}


def load_state(path: Path = STATE_PATH) -> dict[str, list]:
    if not path.exists():
        return empty_state()
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    base = empty_state()
    base.update({k: v for k, v in data.items() if k in base})
    return base


def save_state(state: dict[str, list], path: Path = STATE_PATH) -> None:
    state["news"] = state["news"][-MAX_NEWS:]
    state["fpl"] = state["fpl"][-MAX_FPL:]
    state["posts"] = state["posts"][-MAX_POSTS:]
    state["matches"] = state.get("matches", [])[-MAX_MATCHES:]
    state["fixtures"] = state.get("fixtures", [])[-60:]
    state["leaders"] = state.get("leaders", [])[-60:]
    state["tables"] = state.get("tables", [])[-60:]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
        f.write("\n")


def apply_update(state: dict[str, list], update: dict[str, Any], post_record: dict[str, Any]) -> None:
    """Merge a manifest's pending state update after a successful publish."""
    for key in ("news", "fpl", "fixtures", "leaders", "tables"):
        state.setdefault(key, []).extend(update.get(key, []))
    matches = state.setdefault("matches", [])
    for entry in update.get("matches", []):  # replaces an earlier failed attempt
        matches[:] = [m for m in matches if m.get("id") != entry["id"]]
        matches.append({**entry, "at": post_record.get("at", "")})
    state["posts"].append(post_record)
