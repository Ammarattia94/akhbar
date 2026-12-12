"""Official (free, public) Fantasy Premier League API."""
from __future__ import annotations

import time

import httpx

from ..config import USER_AGENT

BASE = "https://fantasy.premierleague.com/api"
RETRY_STATUS = {403, 429, 500, 502, 503, 504}   # FPL's firewall (403 on 10 Dec 2026) and update moments pass
RETRY_WAITS = (5, 15, 30)


def _get(client: httpx.Client, url: str, **kw) -> httpx.Response:
    """GET with three more tries on a refusal, rate limit, server error or timeout."""
    for wait in (*RETRY_WAITS, None):
        try:
            r = client.get(url, **kw)
            if r.status_code not in RETRY_STATUS:
                r.raise_for_status()
                return r
            problem: Exception = httpx.HTTPStatusError(f"{r.status_code} from FPL", request=r.request, response=r)
        except httpx.TransportError as exc:
            problem = exc
        if wait is None:
            raise problem
        time.sleep(wait)


def fetch_data(timeout: float = 30.0) -> tuple[dict, list]:
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True) as client:
        bootstrap = _get(client, f"{BASE}/bootstrap-static/")
        fixtures = _get(client, f"{BASE}/fixtures/", params={"future": 1})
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
        events = _get(client, f"{BASE}/bootstrap-static/").json().get("events", [])
    for e in events:
        if e.get("finished") or not e.get("deadline_time"):
            continue
        if datetime.fromisoformat(e["deadline_time"].replace("Z", "+00:00")).astimezone(timezone.utc) > now:
            return True
    return False
