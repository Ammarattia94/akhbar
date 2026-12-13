"""Growth numbers for the dashboard: read-only, never posts. The same file lives in all three bots.

Writes two files next to the bot's state:
  stats.json   per post of the last 14 days: likes, comments and (when the token may read insights) reach, saves,
               views, shares, interactions. Posts of the last 7 days are read every run, older ones once a day.
  growth.json  one row per day (Cairo date; a later run that day overwrites it): followers, following, posts, and
               the account's reach / views / accounts engaged / interactions over the last 7 days (insights, once a day).

Posting and these reads share the token's hourly Instagram limit, so a run stops at the first rate-limit answer and
keeps the numbers it had. Without the insights permission only likes, comments and followers are read.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

MEDIA_METRICS = "reach,saved,views,shares,total_interactions"        # valid for feed posts, carousels and reels
ACCOUNT_METRICS = "reach,views,accounts_engaged,total_interactions"   # metric_type=total_value
FRESH_DAYS, KEEP_DAYS, GROWTH_DAYS = 7, 14, 400
_LIMIT = re.compile(r"request limit|rate limit|too many calls|\(#(4|17|32|613)\)|\"code\": ?(4|17|32|613)\b", re.I)


class RateLimited(RuntimeError):
    pass


def _limited(exc: Exception) -> bool:
    return bool(_LIMIT.search(str(exc)))


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def _stamp(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(value: str) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


class Reader:
    """Reads one account through an Instagram client that has .user and ._call(method, path, **params)."""

    def __init__(self, ig):
        self.ig = ig
        self.insights = True        # switched off after two failed insights reads in a row (no permission)
        self._misses = 0

    def _get(self, path: str, **params) -> dict:
        try:
            return self.ig._call("GET", path, **params)
        except Exception as exc:
            if _limited(exc):
                raise RateLimited(str(exc)) from exc
            raise

    def media(self, media_id: str) -> dict:
        got = self._get(media_id, fields="like_count,comments_count")
        out = {"likes": int(got.get("like_count") or 0), "comments": int(got.get("comments_count") or 0)}
        if self.insights:
            try:
                for row in self._get(f"{media_id}/insights", metric=MEDIA_METRICS).get("data", []):
                    value = (row.get("values") or [{}])[0].get("value")
                    if value is not None:
                        out[row["name"]] = int(value)
                self._misses = 0
            except RateLimited:
                raise
            except Exception as exc:            # no insights permission, or a post too new to have numbers
                self._misses += 1
                self.insights = self._misses < 2
                log.info("no insights for %s: %s", media_id, exc)
        return out

    def account(self, now: datetime, with_insights: bool) -> dict:
        got = self._get(self.ig.user, fields="followers_count,follows_count,media_count")
        out = {"followers": int(got.get("followers_count") or 0), "follows": int(got.get("follows_count") or 0),
               "media": int(got.get("media_count") or 0)}
        if with_insights:
            out["insights_read"] = _stamp(now)
            try:
                rows = self._get(f"{self.ig.user}/insights", metric=ACCOUNT_METRICS, period="day", metric_type="total_value",
                                 since=int((now - timedelta(days=7)).timestamp()), until=int(now.timestamp())).get("data", [])
                for row in rows:
                    value = (row.get("total_value") or {}).get("value")
                    if value is not None:
                        out[f"{row['name']}_7d"] = int(value)
            except RateLimited:
                raise
            except Exception as exc:
                log.info("no account insights: %s", exc)
        return out


def collect(ig, posts: list[dict], state_dir: Path, now: datetime | None = None, tz: str = "Africa/Cairo") -> str:
    """posts: the bot's own record, each with media_id, at, kind, summary (and optionally theme).
    Updates state_dir/stats.json and state_dir/growth.json; returns a one-line summary."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(tz)).date().isoformat()
    stats_path, growth_path = state_dir / "stats.json", state_dir / "growth.json"
    before_run = _load(stats_path)
    old = before_run.get("posts", {})
    gone = set(before_run.get("gone", []))     # deleted on Instagram: not asked for again (saves the hourly limit)
    growth = _load(growth_path)
    days = {row["date"]: row for row in growth.get("days", []) if row.get("date")}
    reader, limited, read, failed = Reader(ig), False, 0, 0

    # the account first: followers every run, insights once a day
    try:
        row = days.get(today, {})
        fresh = reader.account(now, with_insights="insights_read" not in row)
        days[today] = {**row, **fresh, "date": today, "read": _stamp(now)}
    except RateLimited as exc:
        limited = True
        log.warning("Instagram's limit reached; trying again next run: %s", exc)
    except Exception as exc:
        log.warning("account numbers could not be read: %s", exc)

    out: dict[str, dict] = {}
    for p in sorted(posts, key=lambda p: str(p.get("at", "")), reverse=True):     # newest first: they matter most
        mid, at = str(p.get("media_id") or ""), _when(p.get("at", ""))
        if not mid or not at or now - at > timedelta(days=KEEP_DAYS) or mid in gone:
            continue
        row = {k: p[k] for k in ("kind", "at", "summary", "theme") if p.get(k)}
        before = old.get(mid, {})
        recent = now - at <= timedelta(days=FRESH_DAYS)
        if limited or (not recent and str(before.get("read", "")).startswith(today)):
            if before:
                out[mid] = {**before, **row}
            continue
        try:
            out[mid] = {**row, **reader.media(mid), "read": _stamp(now)}
            read += 1
        except RateLimited as exc:
            limited = True
            log.warning("Instagram's limit reached after %d posts; the rest keep their last numbers: %s", read, exc)
            if before:
                out[mid] = {**before, **row}
        except Exception as exc:
            if "does not exist" in str(exc):     # deleted on Instagram: remembered and skipped from now on
                gone.add(mid)
                continue
            failed += 1                         # Instagram is busy: keep the last numbers
            log.warning("stats for %s (%s) failed: %s", p.get("kind"), mid, exc)
            if before:
                out[mid] = {**before, **row}

    listed = {str(p.get("media_id")) for p in posts if _when(p.get("at", "")) and now - _when(p["at"]) <= timedelta(days=KEEP_DAYS)}
    from agency_strategy import remember
    history = remember(before_run.get("strategy24", {}), out, now)
    _save(stats_path, {"updated": _stamp(now), "posts": out, "gone": sorted(gone & listed), "strategy24":history})
    rows = sorted(days.values(), key=lambda r: r["date"])[-GROWTH_DAYS:]
    if rows:
        _save(growth_path, {"updated": _stamp(now), "days": rows})
    followers = days.get(today, {}).get("followers")
    return (f"followers {followers if followers is not None else '?'}; stats for {read} posts read, {failed} failed"
            + ("; stopped at Instagram's limit" if limited else "") + ("" if reader.insights else "; no insights permission"))
