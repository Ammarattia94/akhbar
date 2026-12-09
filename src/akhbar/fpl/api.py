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
