#!/usr/bin/env python3
"""Runs "python -m akhbar publish" and makes sure a failed run can never lead to the same post going out twice.

The publish job calls this instead of the bot (same arguments). It watches the bot's calls to Instagram, so when
the run fails it knows whether Instagram was asked to publish the post, and says so as the step output "verdict":

  ok       nothing failed
  safe     Instagram was never asked to publish (or turned the request down at once): nothing is on the page, a retry is safe
  posted   the post is out, the bot stopped before writing it down: it is written to state/posted.json here
  maybe    Instagram was asked to publish and gave no clear answer: the post is written to state/posted.json as
           posted (marked "unconfirmed"), so neither a retry nor the schedule can send it a second time
  unknown  the guard itself could not tell (nothing is changed; the alert job then pauses the page)

The alert job (scripts/failure_alert.py) retries a failed publish only on "safe".
The part between the two "this page" marks differs per bot; the rest is the same file in the three bots.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# Answers that mean "refused before anything was published": token (190), request limits (4, 17, 32, 613),
# media not ready yet (9007). Any other error from the publish call counts as "maybe published".
REFUSED = {190, 4, 17, 32, 613, 9007}
UNCONFIRMED = " (not confirmed on Instagram)"


class Tracker:
    """Remembers, per caption, whether Instagram was asked to publish and what it answered."""

    def __init__(self) -> None:
        self.containers: dict[str, dict] = {}   # container id -> its caption, and whether it is a Story
        self.asked: list[dict] = []             # one entry per publish request for a post (Stories are left out)

    def before(self, method, url, kw: dict):
        if str(method).upper() != "POST":
            return None
        path = str(url).split("?")[0].rstrip("/")
        fields: dict = {}
        for name in ("params", "data", "json"):
            if isinstance(kw.get(name), dict):
                fields.update(kw[name])
        if path.endswith("/media"):
            return "create", fields
        if path.endswith("/media_publish"):
            box = self.containers.get(str(fields.get("creation_id", "")))
            if box and box["story"]:
                return None  # a Story goes out after its post: it says nothing about the post
            entry = {"caption": box["caption"] if box else None, "state": "asked", "media_id": ""}
            self.asked.append(entry)
            return "publish", entry
        return None

    def after(self, token, response) -> None:
        kind, item = token
        try:
            body = response.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        error = body.get("error") if isinstance(body.get("error"), dict) else None
        fine = response.status_code < 400 and not error and body.get("id")
        if kind == "create" and fine:
            self.containers[str(body["id"])] = {"caption": item.get("caption"), "story": str(item.get("media_type", "")).upper() == "STORIES"}
        elif kind == "publish" and fine:
            item.update(state="published", media_id=str(body["id"]))
        elif kind == "publish" and error and 400 <= response.status_code < 500 and error.get("code") in REFUSED:
            item["state"] = "refused"

    def outcome(self, caption: str) -> tuple[str, str]:
        """none | refused | asked | published (+ the media id), for the post with this caption."""
        from agency_gate import normalize
        mine = [a for a in self.asked if a["caption"] is None or normalize(a["caption"]) == normalize(caption or "")]  # None: a container the guard did not see being made
        done = next((a for a in mine if a["state"] == "published"), None)
        if done:
            return "published", done["media_id"]
        if any(a["state"] == "asked" for a in mine):
            return "asked", ""
        return ("refused" if mine else "none"), ""


def watch(tracker: Tracker) -> None:
    """Every request the bot makes with httpx passes through the tracker (which never changes or blocks it)."""
    import httpx

    original = httpx.Client.request

    def request(self, method, url, *args, **kw):
        token = None
        try:
            token = tracker.before(method, url, kw)
        except Exception:
            pass
        response = original(self, method, url, *args, **kw)  # an exception here leaves the entry at "asked"
        if token:
            try:
                tracker.after(token, response)
            except Exception:
                pass
        return response

    httpx.Client.request = request


# ---------------------------------------------------------------- this page
def bot_main(argv: list[str]) -> int:
    from akhbar.__main__ import main

    return main(["publish", *argv]) or 0


def settle(manifest_path: Path, tracker: Tracker) -> tuple[str, str]:
    """After a failed publish: the verdict, after writing to state/posted.json every post that is (or may be) out.

    One run can hold several posts. The bot records each post itself right after it goes out, and carries on after
    a failed one; so only two kinds need help here: published but not recorded, and asked-but-no-answer.
    """
    if not tracker.asked:
        return "safe", "Instagram was never asked to publish anything"
    from datetime import datetime, timezone

    from akhbar.state import apply_update, load_state, save_state

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    state = load_state()
    fixed: list[str] = []
    for post in manifest.get("posts") or [manifest]:
        result, media_id = tracker.outcome(post.get("caption", ""))
        if result in ("none", "refused"):
            continue  # nothing of this post is on Instagram: the bot's own notes are right, it may be tried again
        if result == "published" and any(p.get("media_id") == media_id for p in state["posts"]):
            continue  # went out and the bot recorded it
        sure = result == "published"
        record = {"slot": post.get("label", ""), "media_id": media_id, "at": datetime.now(timezone.utc).isoformat(),
                  "summary": post.get("summary", "") + ("" if sure else UNCONFIRMED)}
        apply_update(state, post.get("state_update", {}), record if sure else {**record, "unconfirmed": True})
        fixed.append("posted" if sure else "maybe")
    if not fixed:
        return "safe", "every post that did not go out stopped before Instagram was asked to publish it (or was turned down at once)"
    save_state(state)
    if "maybe" in fixed:
        return "maybe", "Instagram was asked to publish but did not confirm; recorded as posted so it can never go out twice"
    return "posted", "a post is out that the bot had not recorded; recorded in state/posted.json now"
# ---------------------------------------------------------------- end of this page


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--manifest", default=str(ROOT / "out" / "manifest.json"))
    known, _ = ap.parse_known_args(argv)
    tracker, watching = Tracker(), True
    try:
        watch(tracker)
    except Exception:
        watching = False
        traceback.print_exc()
    crash = ""
    try:
        code = bot_main(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
        crash = f"{exc.code}\n" if isinstance(exc.code, str) else ""
    except BaseException:
        crash = traceback.format_exc()
        code = 1
    if code == 0:
        verdict, detail = "ok", "all went well"
    elif not watching:
        verdict, detail = "unknown", "the guard could not watch the calls to Instagram"
    else:
        try:
            verdict, detail = settle(Path(known.manifest), tracker)
        except Exception:
            traceback.print_exc()
            verdict, detail = "unknown", "the guard itself broke"
    sys.stdout.flush()
    # The verdict first, then the bot's own error exactly as Python shows it: the error stays the last thing in the log.
    # (The wording here avoids the words the dashboard looks for when it picks "the error line" out of a log.)
    print(f"publish-guard: verdict={verdict} ({detail})", file=sys.stderr, flush=True)
    if crash:
        sys.stderr.write(crash)
        sys.stderr.flush()
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"verdict={verdict}\n")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
