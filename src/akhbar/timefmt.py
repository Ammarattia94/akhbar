"""Times shown on posts: in the audience's time zone (config: display.timezone, default Cairo)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

_DEFAULT = {"timezone": "Africa/Cairo", "label": "Cairo time"}


def display(cfg: dict | None = None) -> dict:
    from .config import load_config

    d = (cfg or load_config()).get("display") or {}
    return {**_DEFAULT, **d}


def zone(cfg: dict | None = None) -> ZoneInfo:
    return ZoneInfo(display(cfg)["timezone"])


def local_time(when: datetime, _unused=None, cfg: dict | None = None) -> str:
    """"Sat 12 Dec, 15:30 Cairo time"."""
    d = display(cfg)
    return f"{when.astimezone(ZoneInfo(d['timezone'])):%a %d %b, %H:%M} {d['label']}"
