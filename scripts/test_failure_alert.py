"""Offline tests for scripts/failure_alert.py: nothing here talks to GitHub, Telegram or Instagram.

Run:  python -m pytest -q scripts
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

import failure_alert as fa

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

# ---------------------------------------------------------------- this page
CHECK = {"slot": "fixtures", "run": "true"}        # what the check job said before the failure
LABEL = "Today's matches"                          # how that post is named in the messages
BY_HAND = {"IN_SLOT": "fixtures"}                  # a run started by hand for one post
AUTOMATIC = {"IN_SLOT": "auto", "IN_FORCE": "false"}   # the same form left on automatic


def test_naming_the_post():
    needs = {"check": {"result": "success", "outputs": CHECK}, "build": {"result": "failure", "outputs": {}}}
    assert fa.which_post(needs, {}) == ("fixtures", "Today's matches")
    assert fa.which_post({}, {"slot": "auto"}) == ("post", "Post")
    assert fa.which_post({}, {"slot": "news"}) == ("news", "News post")
    two = {"slot": "matches", "posts": [{"summary": "Arsenal 2-1 Chelsea | MVP Bukayo Saka"}, {"summary": "Lille 0-0 Lyon | MVP X"}]}
    assert fa.describe(two) == ("matches", "Match post: Arsenal 2-1 Chelsea (+1 more)")
    assert fa.describe({"slot": "fixtures", "posts": [{"summary": "Today's matches: 6 games"}]}) == ("fixtures", "Today's matches: 6 games")
    built = {"build": {"result": "success", "outputs": {"post_id": "matches", "post": "Match post: Arsenal 2-1 Chelsea"}}}
    assert fa.which_post(built, {}) == ("matches", "Match post: Arsenal 2-1 Chelsea")


def test_what_counts_as_a_run_forced_by_hand():
    assert not fa.forced({"slot": "auto", "force": "false"}) and not fa.forced({"slot": "matches"}) and not fa.forced({})
    assert fa.forced({"slot": "fixtures"}) and fa.forced({"slot": "news"}) and fa.forced({"slot": "fpl"}) and fa.forced({"slot": "auto", "force": "true"})
# ---------------------------------------------------------------- end of this page (the rest is the same in the three bots)

FAILED_BUILD = {"check": {"result": "success", "outputs": CHECK}, "build": {"result": "failure", "outputs": {}}}
FAILED_PUBLISH = {"check": {"result": "success", "outputs": CHECK}, "build": {"result": "success", "outputs": {"post": LABEL, "post_id": "it"}},
                  "deploy": {"result": "success", "outputs": {}}, "publish": {"result": "failure", "outputs": {"verdict": "?"}}}


def publish_failed(verdict: str) -> dict:
    return {**FAILED_PUBLISH, "publish": {"result": "failure", "outputs": {"verdict": verdict}}}


def log(*lines: str) -> str:
    """Lines as GitHub stores them: each with a time stamp in front."""
    return "\n".join(f"2026-12-10T05:10:{i % 60:02d}.1234567Z {line}" for i, line in enumerate(lines))


BROWSER = log(
    "##[group]Run pip install -r requirements.txt",
    "\x1b[36;1mpip install -r requirements.txt\x1b[0m",
    "##[endgroup]",
    "Successfully installed playwright-1.49.0",
    "Installing dependencies...",
    "Reading package lists...",
    "Building dependency tree...",
    "E: Unable to locate package libasound2",
    "E: Unable to locate package libicu70",
    "Failed to install browsers",
    "Error: Installation process exited with code: 100",
    "##[error]Process completed with exit code 1.",
    "Post job cleanup.",
)
TRANSFERMARKT = log(
    "##[group]Run python -m hakam build",
    "  PYTHONPATH: src",
    "##[endgroup]",
    "INFO hakam: added 0 players to the pool",
    "ERROR hakam: no episode: GET https://www.transfermarkt.com/schnellsuche/ergebnis/schnellsuche?query=x -> 202",
    "skip=true",
    "##[error]Process completed with exit code 1.",
)
TOKEN = log(
    "Traceback (most recent call last):",
    '  File "/home/runner/work/x/x/src/fantasyguru/instagram.py", line 62, in _create',
    '    return self._call("POST", f"{self.user}/media", **params)["id"]',
    "fantasyguru.instagram.InstagramError: POST 1784/media -> 400: Error validating access token: Session has expired on Monday",
    "publish-guard: verdict=safe (Instagram was never asked to publish)",
    "##[error]Process completed with exit code 1.",
)
NOT_READY = log(
    "Traceback (most recent call last):",
    "fantasyguru.instagram.InstagramError: container 1790 not ready after 300.0s (IN_PROGRESS)",
    "##[error]Process completed with exit code 1.",
)
UNKNOWN = log("INFO fantasyguru: starting", "ValueError: something nobody has seen before", "##[error]Process completed with exit code 1.")


# ---------------------------------------------------------------- the reason
def test_browser_install_failure_is_explained():
    out = fa.explain(BROWSER, "Install Python packages and Chromium")
    assert out["why"].startswith("GitHub's build machine could not install the browser")
    assert out["raw"] == "E: Unable to locate package libasound2"
    assert out["policy"] == "retry"


def test_transfermarkt_refusal_is_explained():
    out = fa.explain(TRANSFERMARKT, "Build reel")
    assert "Transfermarkt refused the request coming from GitHub (it answered 202)" in out["why"]
    assert out["raw"].startswith("ERROR hakam: no episode: GET https://www.transfermarkt.com/")
    assert out["raw"].endswith("-> 202")
    assert out["policy"] == "wait"  # trying again at once cannot help: the reels come from the PC


def test_expired_token_needs_a_fix_and_the_guard_line_is_not_the_error():
    out = fa.explain(TOKEN, "Publish to Instagram")
    assert out["why"].startswith("Instagram refused the token")
    assert out["policy"] == "fix"
    assert "publish-guard" not in out["raw"] and "Session has expired" in out["raw"]


def test_media_not_ready_is_retried():
    out = fa.explain(NOT_READY, "Publish to Instagram")
    assert out["why"] == "Instagram had not finished processing the media in time."
    assert out["policy"] == "retry"


def test_unknown_error_shows_the_raw_line_and_is_retried():
    out = fa.explain(UNKNOWN, "Build the post")
    assert out["raw"] == "ValueError: something nobody has seen before"
    assert "Build the post" in out["why"] and out["policy"] == "retry" and not out["known"]


def test_no_error_mark_still_gives_a_reason():
    out = fa.explain(log("hello"), "Build the post")
    assert out["why"] == "The step “Build the post” stopped with an error." and out["raw"] == ""


def test_an_error_annotation_is_the_raw_line():
    out = fa.explain(log("To github.com:x/y", "##[error]could not save state/posted.json: the next run may repeat this post"))
    assert out["raw"].startswith("could not save state/posted.json")
    assert out["why"] == "The bot could not save its notes back to GitHub."


def test_tokens_never_reach_the_message():
    out = fa.explain(log("error: GET https://graph.facebook.com/1?fields=id&access_token=EAAB1234567890abcdef failed",
                         "##[error]Process completed with exit code 1."))
    assert "EAAB" not in out["raw"] and "access_token=***" in out["raw"]


def test_claude_login_is_not_mistaken_for_the_instagram_token():
    out = fa.explain(log("WARNING akhbar.writer: claude failed: OAuth token has expired", "RuntimeError: boom",
                         "##[error]Process completed with exit code 1."))
    assert not out["why"].startswith("Instagram refused the token")


def test_failed_step_skips_the_alert_job():
    jobs = [{"name": "check", "conclusion": "success", "steps": []},
            {"name": "build", "conclusion": "failure", "id": 7,
             "steps": [{"name": "Set up job", "conclusion": "success"}, {"name": "Build the post", "conclusion": "failure"}]},
            {"name": "alert", "conclusion": None, "steps": []}]
    bad, step = fa.failed_step(jobs)
    assert bad["id"] == 7 and step == "Build the post"


# ---------------------------------------------------------------- what happens next
def test_quick_retries_wait_longer_each_time_then_give_up():
    plans = [fa.decide(policy="retry", attempt=n, job="build", step="Build the post") for n in (1, 2, 3, 4)]
    assert [(p["action"], p["minutes"]) for p in plans] == [("retry", 2), ("retry", 5), ("retry", 10), ("hold", 60)]
    assert plans[0]["next"] == "Retrying in 2 minutes."
    assert plans[3]["next"].startswith("Gave up the quick retries after 4 attempts.")
    assert all(p["notify"] and p["count"] for p in plans)


def test_after_giving_up_the_hourly_tries_are_quiet():
    quiet = fa.decide(policy="retry", attempt=5, job="build", reason_changed=False)
    assert quiet["action"] == "hold" and not quiet["notify"]
    assert fa.decide(policy="retry", attempt=10, job="build", reason_changed=False)["notify"]  # one reminder per 6 tries
    assert fa.decide(policy="retry", attempt=5, job="build", reason_changed=True)["notify"]    # a new reason is always told


def test_a_failure_that_needs_a_fix_is_not_retried_at_once():
    first = fa.decide(policy="fix", attempt=1, job="publish", step="Publish to Instagram", verdict="safe")
    assert first["action"] == "hold" and first["notify"] and "No quick retries" in first["next"]
    assert not fa.decide(policy="fix", attempt=2, job="publish", step="Publish to Instagram", verdict="safe", reason_changed=False)["notify"]
    assert fa.decide(policy="wait", attempt=1, job="build")["action"] == "hold"


def test_publish_is_only_retried_when_nothing_was_sent():
    step = {"job": "publish", "step": "Publish to Instagram", "policy": "retry", "attempt": 1}
    assert fa.decide(**step, verdict="safe")["action"] == "retry"
    posted, maybe, unknown = (fa.decide(**step, verdict=v) for v in ("posted", "maybe", ""))
    assert posted["action"] == "none" and "will not go out again" in posted["next"]
    assert maybe["action"] == "none" and "NOT retried" in maybe["next"]
    assert unknown["action"] == "hold" and "did NOT retry" in unknown["next"]
    assert not any(p["count"] for p in (posted, maybe, unknown))
    # a step before the publish step (installing packages, fetching the build): nothing was sent, so it is retried
    assert fa.decide(policy="retry", attempt=1, job="publish", step="Run pip install -r requirements-check.txt")["action"] == "retry"


def test_a_post_that_is_out_but_not_saved_is_never_retried():
    plan = fa.decide(policy="retry", attempt=1, job="publish", step="Save posted memory", verdict="ok")
    assert plan["action"] == "hold" and plan["head"] == "unsaved" and "IS on Instagram" in plan["next"]
    assert plan["minutes"] == 180 and "paused for 3 hours" in plan["next"]


def test_the_wording_reads_well():
    texts = [fa.decide(policy=p, attempt=n, job="build")["next"] for p in ("retry", "wait", "fix") for n in (1, 4, 5)]
    assert all("every an hour" not in t and "  " not in t for t in texts)
    assert "about once an hour" in fa.decide(policy="fix", attempt=1, job="build")["next"]


def test_dry_runs_and_forced_runs_are_not_retried():
    assert fa.decide(policy="retry", attempt=1, dry_run=True, job="build")["action"] == "none"
    forced = fa.decide(policy="retry", attempt=1, forced_run=True, job="build")
    assert forced["action"] == "none" and "by hand" in forced["next"] and not forced["count"]


def test_message_shape():
    plan = fa.decide(policy="retry", attempt=1, job="build", step="Install Python packages and Chromium")
    found = fa.explain(BROWSER, "Install Python packages and Chromium")
    text = fa.message(label="Team of the week", attempt=1, plan=plan, why=found["why"], raw=found["raw"], job="build",
                      step="Install Python packages and Chromium", url="https://github.com/o/r/actions/runs/1")
    assert text.splitlines() == [
        f"❌ {fa.PAGE} · Team of the week failed (attempt 1 of 4)",
        "Why: GitHub's build machine could not install the browser that draws the images. A fault on GitHub's side, not in the post.",
        "Where: build → Install Python packages and Chromium",
        "Error: E: Unable to locate package libasound2",
        "Next: Retrying in 2 minutes.",
        "https://github.com/o/r/actions/runs/1",
    ]


# ---------------------------------------------------------------- counting attempts
def test_attempts_are_counted_per_post_and_forgotten_after_a_while():
    note = {"post": "captain", "attempts": 2, "last_failure": fa.stamp(NOW - timedelta(minutes=10)), "hold_until": ""}
    assert fa.next_attempt(note, "captain", NOW) == 3
    assert fa.next_attempt(note, "injuries", NOW) == 1                       # another post: counted from 1
    assert fa.next_attempt(note, "captain", NOW + timedelta(hours=4)) == 1   # long ago: counted from 1
    assert fa.next_attempt({}, "captain", NOW, asked=3) == 3                 # the note was lost: the retry's own number
    held = {**note, "attempts": 4, "last_failure": fa.stamp(NOW - timedelta(hours=5)), "hold_until": fa.stamp(NOW + timedelta(minutes=5))}
    assert fa.next_attempt(held, "captain", NOW) == 5                        # still on hold: still the same row of failures


def test_note_holds_only_when_the_plan_says_so():
    plan = fa.decide(policy="retry", attempt=4, job="build")
    note = fa.updated_note({}, post_id="captain", label="Captain picks", attempt=4, plan=plan, why="x", url="u", now=NOW)
    assert note["attempts"] == 4 and note["hold_until"] == "2026-12-10T13:00:00Z"
    again = fa.updated_note(note, post_id="captain", label="Captain picks", attempt=2,
                            plan=fa.decide(policy="retry", attempt=2, job="build"), why="x", url="u", now=NOW)
    assert again["hold_until"] == ""


def test_gate(tmp_path, monkeypatch, capsys):
    note = tmp_path / "retry.json"
    monkeypatch.setattr(fa, "NOTE", note)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("MANUAL", raising=False)
    fa.cmd_gate()
    assert "hold=false" in capsys.readouterr().out                           # no note: go ahead
    note.write_text(json.dumps({"hold_until": fa.stamp(fa.now_utc() + timedelta(minutes=30)), "attempts": 4, "why": "x"}))
    fa.cmd_gate()
    assert "hold=true" in capsys.readouterr().out                            # on hold: schedule and watcher wait
    monkeypatch.setenv("MANUAL", "true")
    fa.cmd_gate()
    assert "hold=false" in capsys.readouterr().out                           # the owner's own run is never held
    monkeypatch.delenv("MANUAL")
    note.write_text(json.dumps({"hold_until": fa.stamp(fa.now_utc() - timedelta(minutes=1)), "attempts": 4}))
    fa.cmd_gate()
    assert "hold=false" in capsys.readouterr().out                           # the hold has run out
    note.write_text("not json")
    fa.cmd_gate()
    assert "hold=false" in capsys.readouterr().out                           # a broken note never blocks posting


# ---------------------------------------------------------------- the alert job, start to end (all outside calls replaced)
@pytest.fixture
def run(tmp_path, monkeypatch):
    """Runs cmd_alert with a made-up failed run. Returns what was sent, what was started and the note."""
    seen = {"sent": [], "started": [], "slept": [], "pushed": []}
    monkeypatch.setattr(fa, "NOTE", tmp_path / "state" / "retry.json")
    monkeypatch.setattr(fa, "send", lambda text: seen["sent"].append(text) or True)
    monkeypatch.setattr(fa, "push_note", lambda text: seen["pushed"].append(text) or True)
    monkeypatch.setattr(fa.time, "sleep", lambda s: seen["slept"].append(s))
    for name in list(__import__("os").environ):
        if name.startswith("IN_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_ACTOR", "someone")

    def go(job: str, step: str, text: str, needs: dict, **environ) -> dict:
        for key, value in environ.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setenv("NEEDS", json.dumps(needs))

        def api(path, body=None, method=""):
            if path.startswith("actions/runs/99/jobs"):
                return {"jobs": [{"name": job, "id": 5, "conclusion": "failure", "steps": [{"name": step, "conclusion": "failure"}]},
                                 {"name": "alert", "id": 6, "conclusion": None, "steps": []}]}
            if path.endswith("/dispatches"):
                seen["started"].append(body)
                return {}
            if "/runs?" in path:
                return {"workflow_runs": [{"id": 100, "status": "queued", "created_at": fa.stamp(fa.now_utc())}]}
            raise AssertionError(path)

        monkeypatch.setattr(fa, "api", api)
        monkeypatch.setattr(fa, "job_log", lambda job_id: text)
        assert fa.cmd_alert() == 0
        seen["note"] = fa.load_note(fa.NOTE)
        return seen

    return go


def test_alert_retries_a_failed_build(run):
    seen = run("build", "Install Python packages and Chromium", BROWSER, FAILED_BUILD)
    assert seen["sent"][0].startswith(f"❌ {fa.PAGE} · {LABEL} failed (attempt 1 of 4)")
    assert "Retrying in 2 minutes." in seen["sent"][0] and seen["sent"][0].endswith("https://github.com/o/r/actions/runs/99")
    assert 120 in seen["slept"]
    assert seen["started"] == [{"ref": "main", "inputs": {**fa.RETRY_INPUTS, "attempt": "2"}}]
    assert seen["note"]["attempts"] == 1 and seen["note"]["hold_until"] == "" and seen["note"]["label"] == LABEL
    assert seen["pushed"]


def test_the_retry_always_starts_in_automatic_mode(run):
    assert all(value in ("auto", "false", "") for value in fa.RETRY_INPUTS.values())
    assert "dry_run" in fa.RETRY_INPUTS  # the form's default is a dry run: a retry must say "post for real"


def test_alert_gives_up_on_the_fourth_failure_and_holds(run, tmp_path):
    post_id = fa.which_post(FAILED_BUILD, {})[0]
    note = tmp_path / "state" / "retry.json"
    note.parent.mkdir()
    note.write_text(json.dumps({"post": post_id, "attempts": 3, "last_failure": fa.stamp(fa.now_utc()), "why": "old", "hold_until": ""}))
    seen = run("build", "Install Python packages and Chromium", BROWSER, FAILED_BUILD)  # started by the schedule: counted from the note
    assert "(attempt 4 of 4)" in seen["sent"][0] and "Gave up the quick retries after 4 attempts." in seen["sent"][0]
    assert seen["started"] == []
    assert seen["note"]["attempts"] == 4 and fa.on_hold(seen["note"], fa.now_utc())


def test_alert_stays_quiet_on_the_hourly_tries_after_giving_up(run, tmp_path):
    post_id = fa.which_post(FAILED_BUILD, {})[0]
    why = fa.explain(BROWSER)["why"]
    note = tmp_path / "state" / "retry.json"
    note.parent.mkdir()
    note.write_text(json.dumps({"post": post_id, "attempts": 4, "last_failure": fa.stamp(fa.now_utc() - timedelta(minutes=61)), "why": why,
                                "hold_until": fa.stamp(fa.now_utc() - timedelta(minutes=1))}))
    seen = run("build", "Install Python packages and Chromium", BROWSER, FAILED_BUILD)
    assert seen["sent"] == [] and seen["started"] == []
    assert seen["note"]["attempts"] == 5 and fa.on_hold(seen["note"], fa.now_utc())


def test_alert_never_restarts_a_publish_that_may_have_gone_out(run):
    timeout = log("httpx.ReadTimeout: The read operation timed out", "##[error]Process completed with exit code 1.")
    seen = run("publish", "Publish to Instagram", timeout, publish_failed("maybe"))
    assert seen["started"] == [] and seen["slept"] == []
    assert seen["sent"][0].startswith(f"⚠️ {fa.PAGE} · {LABEL}: not sure it was posted")
    assert seen["note"] == {}  # no hold either: the post is recorded as posted, so the schedule cannot repeat it


def test_alert_never_restarts_a_publish_that_went_out(run):
    seen = run("publish", "Publish to Instagram", UNKNOWN, publish_failed("posted"))
    assert seen["started"] == [] and seen["sent"][0].startswith(f"⚠️ {fa.PAGE} · {LABEL} was posted, but the run ended with an error")


def test_alert_pauses_when_the_guard_gave_no_verdict(run):
    seen = run("publish", "Publish to Instagram", UNKNOWN, publish_failed(""))
    assert seen["started"] == [] and fa.on_hold(seen["note"], fa.now_utc()) and "did NOT retry" in seen["sent"][0]


def test_alert_reads_the_verdict_from_the_log_when_the_job_output_is_missing(run):
    text = log("httpx.ReadTimeout: The read operation timed out", "publish-guard: verdict=maybe (Instagram was asked to publish but did not confirm)",
               "##[error]Process completed with exit code 1.")
    seen = run("publish", "Publish to Instagram", text, publish_failed(""))
    assert seen["started"] == [] and seen["note"] == {} and "not sure it was posted" in seen["sent"][0]


def test_alert_treats_an_unsaved_post_as_posted_even_when_publish_failed_first(run, monkeypatch):
    seen = run("publish", "Publish to Instagram", UNKNOWN, publish_failed("posted"))
    real = fa.api
    monkeypatch.setattr(fa, "api", lambda path, body=None, method="": {"jobs": [{"name": "publish", "id": 5, "conclusion": "failure", "steps": [
        {"name": "Publish to Instagram", "conclusion": "failure"}, {"name": "Save posted memory", "conclusion": "failure"}]}]}
        if "/jobs" in path else real(path, body, method))
    seen["sent"].clear()
    fa.cmd_alert()
    assert seen["started"] == [] and "could not be recorded" in seen["sent"][0] and fa.on_hold(fa.load_note(), fa.now_utc())


def test_alert_retries_a_publish_that_never_reached_instagram(run):
    seen = run("publish", "Publish to Instagram", NOT_READY, publish_failed("safe"))
    assert len(seen["started"]) == 1 and "Retrying in 2 minutes." in seen["sent"][0]


def test_alert_does_not_wait_for_a_new_token(run):
    seen = run("publish", "Publish to Instagram", TOKEN, publish_failed("safe"))
    assert seen["started"] == [] and fa.on_hold(seen["note"], fa.now_utc())
    assert seen["sent"][0].splitlines()[0] == f"❌ {fa.PAGE} · {LABEL} failed" and "No quick retries" in seen["sent"][0]


def test_alert_does_not_repeat_a_run_forced_by_hand_or_a_dry_run(run):
    seen = run("build", "Build the post", UNKNOWN, FAILED_BUILD, GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR="owner", IN_DRY_RUN="false", **BY_HAND)
    assert seen["started"] == [] and "by hand" in seen["sent"][0] and seen["note"] == {}
    seen = run("build", "Build the post", UNKNOWN, FAILED_BUILD, GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR="owner", IN_DRY_RUN="true", **AUTOMATIC)
    assert seen["started"] == [] and "dry run" in seen["sent"][1]


def test_alert_retries_a_run_the_owner_started_on_automatic(run):
    seen = run("build", "Build the post", UNKNOWN, FAILED_BUILD, GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR="owner", IN_DRY_RUN="false", **AUTOMATIC)
    assert seen["started"] == [{"ref": "main", "inputs": {**fa.RETRY_INPUTS, "attempt": "2"}}]


def test_alert_still_sends_when_github_cannot_be_read(run, monkeypatch):
    seen = run("check", "Anything due?", "", {"check": {"result": "failure", "outputs": {}}})
    monkeypatch.setattr(fa, "api", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    seen["sent"].clear()
    assert fa.cmd_alert() == 0
    assert seen["sent"] and seen["sent"][0].startswith(f"❌ {fa.PAGE} · ") and "Where: check" in seen["sent"][0]


def test_posted_clears_the_note_and_says_which_attempt(tmp_path, monkeypatch):
    sent = []
    note = tmp_path / "retry.json"
    monkeypatch.setattr(fa, "NOTE", note)
    monkeypatch.setattr(fa, "send", lambda text: sent.append(text) or True)
    monkeypatch.setenv("NEEDS", json.dumps({"build": {"result": "success", "outputs": {"post": LABEL, "post_id": "it"}}}))
    fa.cmd_posted()
    assert sent == []                                                        # no failures before: nothing to say
    note.write_text(json.dumps({"post": "it", "label": LABEL, "attempts": 1, "last_failure": fa.stamp(fa.now_utc())}))
    fa.cmd_posted()
    assert sent == [f"✅ {fa.PAGE} · {LABEL} posted on attempt 2."] and not note.exists()
    note.write_text(json.dumps({"post": "other", "label": "Another post", "attempts": 5, "last_failure": fa.stamp(fa.now_utc())}))
    fa.cmd_posted()
    assert sent[-1] == f"✅ {fa.PAGE} is posting again: {LABEL} is out (after 5 failed tries on Another post)." and not note.exists()


# ---------------------------------------------------------------- talking to GitHub (a pretend GitHub on this computer)
@pytest.fixture
def github(monkeypatch):
    """A small local server that plays api.github.com. Returns what it was asked."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    asked: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, code: int, body: bytes = b"", **headers):
            self.send_response(code)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def handle_any(self):
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            asked.append({"method": self.command, "path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            port = self.server.server_address[1]
            if self.path == "/repos/o/r/actions/jobs/5/logs":
                self.answer(302, Location=f"http://127.0.0.1:{port}/storage/log.txt")
            elif self.path == "/storage/log.txt":
                self.answer(200, BROWSER.encode())
            elif self.path == "/repos/o/r/actions/workflows/post.yml/dispatches":
                self.answer(204)
            elif self.path.startswith("/repos/o/r/actions/workflows/post.yml/runs"):
                self.answer(200, json.dumps({"workflow_runs": [
                    {"id": 99, "status": "in_progress", "created_at": "2026-12-10T10:00:00Z"},
                    {"id": 100, "status": "queued", "created_at": fa.stamp(fa.now_utc())}]}).encode())
            elif self.path.startswith("/repos/o/r/contents/state/posted.json") and self.command == "GET":
                self.answer(200, json.dumps({"sha": "abc123"}).encode())
            elif self.path == "/repos/o/r/contents/state/posted.json" and self.command == "PUT":
                self.answer(200, b"{}")
            else:
                self.answer(404, b"{}")

        do_GET = do_POST = do_PUT = handle_any

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GITHUB_API_URL", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_RUN_ID", "99")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    monkeypatch.setattr(fa.time, "sleep", lambda s: None)
    yield asked
    server.shutdown()


def test_the_job_log_is_fetched_without_handing_the_token_to_the_storage_link(github):
    assert fa.explain(fa.job_log(5))["raw"] == "E: Unable to locate package libasound2"
    first, second = github
    assert first["auth"] == "Bearer test-token" and second["path"] == "/storage/log.txt" and second["auth"] is None


def test_starting_the_workflow_again(github):
    assert fa.start_again(2, fa.now_utc() - timedelta(seconds=30))
    start = github[0]
    assert (start["method"], start["path"]) == ("POST", "/repos/o/r/actions/workflows/post.yml/dispatches")
    assert start["body"] == {"ref": "main", "inputs": {**fa.RETRY_INPUTS, "attempt": "2"}}
    assert all(isinstance(value, str) for value in start["body"]["inputs"].values())   # GitHub only takes text here
    assert github[1]["path"].startswith("/repos/o/r/actions/workflows/post.yml/runs")  # waited until the new run showed up


def test_force_save_writes_the_file_over_the_latest_version(github, tmp_path, monkeypatch):
    monkeypatch.setattr(fa, "ROOT", tmp_path)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "posted.json").write_text('{"posts": [1]}', encoding="utf-8")
    assert fa.main(["force-save", "state/posted.json"]) == 0
    get, put = github
    assert get["method"] == "GET" and put["method"] == "PUT" and put["body"]["sha"] == "abc123" and put["body"]["branch"] == "main"
    import base64
    assert base64.b64decode(put["body"]["content"]) == b'{"posts": [1]}'


def test_force_save_reports_failure_without_a_crash(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(fa, "ROOT", tmp_path)
    monkeypatch.setattr(fa, "api", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "posted.json").write_text("{}", encoding="utf-8")
    assert fa.main(["force-save", "state/posted.json"]) == 1
    assert "Traceback" not in capsys.readouterr().err
