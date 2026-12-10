"""Official (free, public) Fantasy Premier League API."""
from __future__ import annotations

import httpx

from ..config import USER_AGENT

BASE = "https://fantasy.premierleague.com/api"


def fetch_data(timeout: float = 30.0) -> tuple[dict, list]:
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True) as client:
        bootstrap = client.get(f"{BASE}/bootstrap-static/")
        bootstrap.raise_for_status()
        fixtures = client.get(f"{BASE}/fixtures/", params={"future": 1})
        fixtures.raise_for_status()
    return bootstrap.json(), fixtures.json()


def fpl_due(cfg: dict, state: dict, now, timeout: float = 30.0) -> bool:
    """True when today's FPL post should go out now: after the configured time, not posted
    today, and a gameweek is coming up (no posts in the off-season)."""
    from datetime import datetime, time, timezone

    if not cfg.get("fpl", {}).get("enabled", True):  # switched off in config.yaml: never due
        return False
    hh, mm = (int(x) for x in str(cfg.get("fpl", {}).get("post_after_utc", "17:00")).split(":"))
    if now.time() < time(hh, mm):
        return False
    today = now.date().isoformat()
    if any(e.get("date") == today for e in state.get("fpl", [])):
        return False
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True) as client:
        r = client.get(f"{BASE}/bootstrap-static/")
        r.raise_for_status()
        events = r.json().get("events", [])
    for e in events:
        if e.get("finished") or not e.get("deadline_time"):
            continue
        if datetime.fromisoformat(e["deadline_time"].replace("Z", "+00:00")).astimezone(timezone.utc) > now:
            return True
    return False
