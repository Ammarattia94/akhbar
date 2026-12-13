"""Offline tests for scripts/publish_guard.py: the bot's real publish code runs against a pretend Instagram.

Nothing here reaches the internet: every request the bot makes is answered by `Instagram` below.
Run:  python -m pytest -q scripts
"""
from __future__ import annotations

import json

import httpx
import pytest

import publish_guard as guard


class Instagram:
    """A pretend Graph API (and a pretend GitHub Pages for the picture links). `fail` names the call that goes
    wrong and how; "publish#2" means the second publish call."""

    def __init__(self, fail: dict | None = None):
        self.fail = fail or {}
        self.calls: list[str] = []
        self.seen: dict[str, int] = {}
        self.n = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if "graph." not in request.url.host:
            ok = request.method == "HEAD" and request.url.host == "example.github.io"
            return httpx.Response(200, headers={"content-type": "image/jpeg"}) if ok else httpx.Response(404)
        path = request.url.path.rsplit("/", 1)[-1]
        form = dict(httpx.QueryParams(request.content.decode())) if request.method == "POST" else {}
        if request.method == "POST" and path == "media":
            name = "create_story" if form.get("media_type") == "STORIES" else "create"
        elif request.method == "POST" and path == "media_publish":
            name = "publish_story" if form["creation_id"].startswith("story") else "publish"
        elif "permalink" in str(request.url):
            name = "permalink"
        else:
            name = "status"
        self.calls.append(name)
        self.seen[name] = self.seen.get(name, 0) + 1
        how = self.fail.get(f"{name}#{self.seen[name]}") or self.fail.get(name)
        if how == "timeout":
            raise httpx.ReadTimeout("The read operation timed out", request=request)
        if how == "status_error":
            return httpx.Response(200, json={"status_code": "ERROR"})
        if isinstance(how, tuple):
            return httpx.Response(how[0], json={"error": {"message": how[2], "code": how[1]}})
        if name in ("create", "create_story"):
            self.n += 1
            return httpx.Response(200, json={"id": f"{'story' if name == 'create_story' else 'box'}{self.n}"})
        if name == "status":
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if name in ("publish", "publish_story"):
            return httpx.Response(200, json={"id": f"media{self.seen[name]}" if name == "publish" else "story-media"})
        return httpx.Response(200, json={"permalink": "https://www.instagram.com/p/abc/"})


MATCH = {"kind": "single", "label": "Premier League", "images": ["99/match.jpg"], "story": "99/match-story.jpg", "caption": "Arsenal win it late",
         "used_ai": True, "summary": "Arsenal 2-1 Chelsea | MVP Bukayo Saka",
         "state_update": {"matches": [{"id": "eng.1:1", "status": "posted", "title": "Arsenal 2-1 Chelsea"}]}}
NEWS = {"kind": "single", "label": "News", "images": ["99/news.jpg"], "caption": "A transfer story", "used_ai": True, "summary": "A transfer story",
        "state_update": {"news": [{"url": "https://example.com/a", "title": "A transfer story", "source": "Example", "at": "2026-12-10T10:00:00+00:00"}]}}


@pytest.fixture
def publish(tmp_path, monkeypatch):
    monkeypatch.setattr("agency_gate.approve", lambda channel,caption,sources: caption)
    """Runs the guard (and with it the bot's publish command) for a run with two posts: a match, then a news post.
    Returns (exit code, verdict, state, pretend Instagram)."""
    import akhbar.__main__ as bot
    from akhbar import state as st

    state_path, manifest_path, outputs = tmp_path / "posted.json", tmp_path / "manifest.json", tmp_path / "outputs.txt"
    load, save = st.load_state, st.save_state
    for module in (st, bot):  # the bot imported the two functions by name, so both places are pointed at the test file
        monkeypatch.setattr(module, "load_state", lambda path=state_path: load(path))
        monkeypatch.setattr(module, "save_state", lambda state, path=state_path: save(state, path))
    monkeypatch.setattr(httpx.Client, "request", httpx.Client.request)   # put back after the guard has wrapped it
    monkeypatch.setenv("IG_USER_ID", "1784")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "EAAtest")
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "IG_API_VERSION"):
        monkeypatch.delenv(name, raising=False)

    def go(fail: dict | None = None):
        instagram = Instagram(fail)
        init = httpx.Client.__init__
        monkeypatch.setattr(httpx.Client, "__init__", lambda self, *a, **k: init(self, *a, **{**k, "transport": httpx.MockTransport(instagram)}))
        manifest_path.write_text(json.dumps({"skip": False, "slot": "matches", "created_at": "2026-12-10T10:00:00+00:00", "posts": [MATCH, NEWS]}),
                                 encoding="utf-8")
        code = guard.main(["--manifest", str(manifest_path), "--base-url", "https://example.github.io/akhbar/", "--site", str(tmp_path)])
        verdict = outputs.read_text(encoding="utf-8").strip().splitlines()[-1].removeprefix("verdict=")
        return code, verdict, load(state_path), instagram

    return go


def match(state: dict) -> dict:
    return next((m for m in state["matches"] if m["id"] == "eng.1:1"), {})


def test_normal_posts_are_left_to_the_bot(publish):
    code, verdict, state, ig = publish()
    assert (code, verdict) == (0, "ok")
    assert [p["media_id"] for p in state["posts"]] == ["media1", "media2"] and match(state)["status"] == "posted" and len(state["news"]) == 1
    assert ig.calls.count("publish") == 2 and ig.calls.count("publish_story") == 1


def test_one_post_out_and_the_next_failing_early_is_safe_to_retry(publish):
    code, verdict, state, ig = publish({"create#2": (400, 100, "The media could not be fetched from this URI")})
    assert code != 0 and verdict == "safe"
    assert [p["media_id"] for p in state["posts"]] == ["media1"] and state["news"] == []   # the news post stays due
    assert ig.calls.count("publish") == 1


def test_expired_token_is_safe_to_retry_and_marks_nothing_as_posted(publish):
    code, verdict, state, ig = publish({"create": (400, 190, "Error validating access token: Session has expired")})
    assert code != 0 and verdict == "safe"
    assert state["posts"] == [] and state["news"] == [] and "publish" not in ig.calls
    assert match(state).get("status") == "failed"   # the bot's own note: this match is tried again


def test_a_timeout_on_the_publish_call_is_recorded_and_never_retried(publish):
    code, verdict, state, ig = publish({"publish#1": "timeout"})
    assert code != 0 and verdict == "maybe"
    assert match(state)["status"] == "posted"                                   # not built again by any later run
    first, second = state["posts"]
    assert {first["summary"], second["summary"]} == {"Arsenal 2-1 Chelsea | MVP Bukayo Saka (not confirmed on Instagram)", "A transfer story"}
    assert ig.calls.count("publish") == 2                                       # the news post still went out normally


def test_publish_refused_because_the_media_is_not_ready_is_safe_to_retry(publish):
    code, verdict, state, _ = publish({"publish#1": (400, 9007, "Media ID is not available")})
    assert code != 0 and verdict == "safe"
    assert match(state).get("status") == "failed" and [p["summary"] for p in state["posts"]] == ["A transfer story"]


def test_a_crash_right_after_a_post_went_out_is_recorded_as_posted(publish, monkeypatch):
    import akhbar.__main__ as bot

    real, calls = bot.apply_update, []

    def broken_once(*args):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(*args)

    monkeypatch.setattr(bot, "apply_update", broken_once)
    code, verdict, state, ig = publish()
    assert code != 0 and verdict == "posted"
    assert sorted(p["media_id"] for p in state["posts"]) == ["media1", "media2"] and match(state)["status"] == "posted"
    assert ig.calls.count("publish") == 2
