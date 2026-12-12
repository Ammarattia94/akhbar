#!/usr/bin/env python3
"""Explains a failed "Post to Instagram" run on Telegram, starts it again, and holds off after repeated failures.

Used by .github/workflows/post.yml and watch.yml:

  alert          alert job, after a failure: which post, which step, why in plain words, the raw error line,
                 the link, and what happens next. Then it starts the workflow again (up to MAX_ATTEMPTS
                 attempts, waiting longer each time) or holds off for an hour.
  gate           check job and the watcher: should this run wait because of earlier failures?
  posted         publish job, after a post went out: forget the failures and say "posted on attempt N".
  nothing-left   a retry that ran fine but had nothing (left) to post: say so, so a retry never ends in silence.
  describe FILE  build job: name the post in out/manifest.json, for the messages above.
  force-save F   publish job, when "git push" keeps failing: save one file through the GitHub API instead.

The failures are counted in state/retry.json (written by the alert job, removed after the next real post).
Only the Python standard library. It never talks to Instagram.

The part between the two "this page" marks differs per bot; everything else is the same file in the three bots.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------- this page
PAGE = "Pitch Pulse"
BOT_NAME = "akhbar-bot"
SCHEDULE = "5 minutes"             # how often the regular schedule looks for due posts
LABELS = {"matches": "Match post", "fixtures": "Today's matches", "leaders": "Top scorers & assists",
          "tables": "League table", "fpl": "FPL post", "news": "News post"}
# A retry always starts the workflow in its automatic mode: there every post is checked against
# state/posted.json before it is built, which is what keeps a post from going out twice. (Asked for by
# name, "fixtures" and "news" are built without that check, and "force" skips it for the FPL post.)
RETRY_INPUTS = {"slot": "auto", "dry_run": "false", "force": "false"}
# what the owner can do when a post was recorded as "maybe posted" and turns out to be missing
IF_MISSING = ("it has to be put back by hand: take its entry out of state/posted.json and the bot posts it again "
              "(today's matches, FPL and news can also be started from the workflow form with \"Dry run\" switched off).")


def forced(inputs: dict) -> bool:
    """A run started by hand for one kind of post: it posts even when that post is not due, so it is never repeated automatically."""
    return inputs.get("slot", "") not in ("", "auto", "matches") or inputs.get("force") == "true"


def unbuilt_post(check: dict, inputs: dict) -> tuple[str, str]:
    """(id, label) of the post when the run failed before the post was built. `check` holds the check job's outputs."""
    slot = check.get("slot") or (inputs.get("slot", "") if inputs.get("slot") not in ("", "auto", None) else "")
    return (slot, LABELS.get(slot, slot)) if slot else ("post", "Post")


def describe(manifest: dict) -> tuple[str, str]:
    """(id, label) of what is in out/manifest.json: the slot, and the first post's title (plus how many more)."""
    slot = manifest.get("slot", "") or "post"
    posts = manifest.get("posts") or []
    label = LABELS.get(slot, slot)
    title = " ".join(str(posts[0].get("summary", "")).split(" | ")[0].split()) if posts else ""
    if title:
        label = title if title.lower().startswith(label.lower()) else f"{label}: {title}"
    return slot, label + (f" (+{len(posts) - 1} more)" if len(posts) > 1 else "")
# ---------------------------------------------------------------- end of this page


MAX_ATTEMPTS = 4        # quick attempts per post (the first run counts as attempt 1)
WAITS = (2, 5, 10)      # minutes to wait before attempts 2, 3 and 4
COOLDOWN = 60           # minutes the page holds off after giving up, or when retrying at once cannot help
PAUSE = 180             # minutes the page is paused when a post may be out but is not recorded (time for you to look)
STALE_HOURS = 3         # failures older than this no longer count: the next failure is "attempt 1" again
REMIND_EVERY = 6        # while on hold: one message per this many failed tries
WORKFLOW = "post.yml"
PUBLISH_STEP = "Publish to Instagram"
SAVE_STEP = "Save posted memory"
ROOT = Path(__file__).resolve().parents[1]
NOTE = ROOT / "state" / "retry.json"
UTC = timezone.utc

# What a log line means, in plain words. First match wins; {0} is the first group of the pattern.
#   retry: a new attempt may well work        wait: trying again at once cannot help, try in an hour
#   fix:   it will not work until someone repairs it (the bot still looks once an hour)
PLAIN = [
    (r"Unable to locate package|Failed to install browsers|has no installation candidate", "retry",
     "GitHub's build machine could not install the browser that draws the images. A fault on GitHub's side, not in the post."),
    (r"transfermarkt\S* -> (\d+)", "wait",
     "Transfermarkt refused the request coming from GitHub (it answered {0}), so no reel could be prepared there. "
     "The reels have to come from the PC: turn it on so it refills the queue."),
    (r"no pool player passed the checks", "fix",
     "No player in the pool passed the quality checks, so there is no reel to post. Add players or let the PC refill the queue."),
    (r"KeyError: '(?:IG_|TELEGRAM_)|missing environment variable", "fix",
     "The Instagram secrets are missing in the GitHub repository settings."),
    (r"OAuthException|Error validating access token|Invalid OAuth access token|Session has expired|"
     r"access token.{0,60}(?:expired|invalid|decrypted|revoked)|\"code\": ?190\b", "fix",
     "Instagram refused the token: it has expired or was withdrawn. A new token is needed."),
    (r"API rate limit exceeded|secondary rate limit", "wait",
     "GitHub's own request limit was reached."),
    (r"maximum number of posts|publishing limit", "wait",
     "Instagram's daily limit for posts was reached."),
    (r"Application request limit|request limit reached|rate limit|too many calls|\(#(?:4|17|32|613|80002)\)|-> 429\b|"
     r"\"code\": ?(?:4|17|32|613)\b", "wait",
     "Instagram's hourly limit was reached."),
    (r"aspect ratio|image (?:size|format) is not supported|Unsupported (?:image|video|post)", "fix",
     "Instagram rejected the picture or video itself (its shape or format)."),
    (r"image not reachable|could not be fetched|media download has failed|Only photo or video can be accepted", "retry",
     "Instagram could not fetch the picture from GitHub Pages: it was not online yet."),
    (r"container \S+ status (?:ERROR|EXPIRED)", "retry",
     "Instagram could not process the picture or video it was given."),
    (r"not ready after|media.{0,40}not (?:ready|available)|Media ID is not available|\"code\": ?9007\b", "retry",
     "Instagram had not finished processing the media in time."),
    (r"failed to push|could not save state|\[rejected\]|cannot lock ref", "retry",
     "The bot could not save its notes back to GitHub."),
    (r"Deployment request failed|Failed to create deployment|deployment (?:failed|was cancell?ed)|Timeout reached, aborting", "retry",
     "GitHub Pages did not put the pictures online."),
    (r"No matching distribution|Could not find a version that satisfies|npm ERR!|npm error|ERROR: Could not install packages", "retry",
     "A package the bot needs could not be downloaded."),
    (r"Executable doesn't exist|BrowserType\.launch|Target page, context or browser has been closed|Timeout \d+ms exceeded", "retry",
     "The browser that draws the images did not start, crashed or took too long."),
    (r"exceeded the maximum execution time|The operation was canceled", "retry",
     "The step ran for longer than it is allowed to."),
    (r"ConnectTimeout|ReadTimeout|ConnectError|ReadError|RemoteProtocolError|timed out|Temporary failure in name resolution|"
     r"Connection reset", "retry",
     "A connection timed out."),
    (r"HTTP/\S+ 5\d\d|-> 5\d\d\b|Server Error|Bad Gateway|Service Unavailable|An unexpected error has occurred|"
     r"retry your request later", "retry",
     "The other side answered with a server error."),
    (r"ModuleNotFoundError|ImportError|SyntaxError|IndentationError|NameError|TypeError|KeyError|AttributeError", "fix",
     "An error in the bot's own code."),
]
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_STAMP = re.compile(r"^﻿?\d{4}-\d\d-\d\dT[\d:.]+Z ")
_SECRET = re.compile(r"(access_token=)[^&\s\"']+|(/bot)\d{6,}:[\w-]{20,}")


# ---------------------------------------------------------------- reading the failure
def clean(log_text: str) -> list[str]:
    """A job log without GitHub's time stamps and colour codes."""
    return [_ANSI.sub("", _STAMP.sub("", line)) for line in log_text.splitlines()]


def explain(log_text: str, step: str = "") -> dict:
    """Why a job failed: {"why": plain words, "raw": the error line, "policy": retry | wait | fix}.

    Looks at the lines just before the first error mark of the failed job's log.
    """
    unknown = f"The step “{step}” stopped with an error." if step else "The run stopped with an error."
    out = {"why": unknown, "raw": "", "policy": "retry", "known": False}
    lines = clean(log_text)
    stop = next((i for i, l in enumerate(lines) if l.startswith("##[error]")), None)
    if stop is None:
        return out
    block = [l for l in lines[max(0, stop - 40):stop]
             if l.strip() and not l.startswith(("##[", "  ", "publish-guard:")) and not re.match(r"[a-z_]+=\S*$", l)]
    marked = lines[stop][9:].strip()
    said = [l for l in block if re.search(r"(?i)\b(error|failed|fatal|exception|refused|denied)\b|^E: ", l)]
    raw = marked if not marked.startswith("Process completed") else (said[-1] if said else (block[-1] if block else ""))
    if any(l.startswith("Traceback") for l in block):
        raw = block[-1]
    for pattern, policy, plain in PLAIN:
        hit = next((l for l in block + [marked] if re.search(pattern, l, re.I)), None)
        if hit:
            out.update(why=plain.format(*re.search(pattern, hit, re.I).groups()), policy=policy, known=True)
            raw = hit  # the line that says it, not the last line of the log
            break
    out["raw"] = _SECRET.sub(lambda m: (m.group(1) or m.group(2)) + "***", raw.strip())[:240]
    if not out["known"] and out["raw"]:
        out["why"] = unknown[:-1] + " the bot has no plain explanation for (the error line is below)."
    return out


def failed_step(jobs: list[dict]) -> tuple[dict | None, str]:
    """The first failed job of a run (never the alert job itself) and the step it stopped at."""
    bad = next((j for j in jobs if j.get("conclusion") == "failure" and j.get("name") != "alert"), None)
    step = next((s["name"] for s in (bad or {}).get("steps") or [] if s.get("conclusion") == "failure"), "")
    return bad, step


# ---------------------------------------------------------------- deciding what happens next
def decide(*, policy: str, attempt: int, dry_run: bool = False, forced_run: bool = False, job: str = "", step: str = "",
           verdict: str = "", reason_changed: bool = True) -> dict:
    """What to do after a failure, and how to say it.

    action: retry (start the workflow again after `minutes`) | hold (page waits `minutes`) | none
    count:  does this failure count as an attempt in state/retry.json
    head:   which first line the message gets (see message)
    """
    hour = "an hour" if COOLDOWN == 60 else f"{COOLDOWN} minutes"
    pause = f"{PAUSE // 60} hours" if PAUSE % 60 == 0 and PAUSE > 60 else f"{PAUSE} minutes"
    quiet = f"The bot tries again by itself about once {'an hour' if COOLDOWN == 60 else f'every {COOLDOWN} minutes'} and tells you when the post is out."
    base = {"action": "none", "minutes": 0, "notify": True, "count": False, "head": "failed"}
    if dry_run:
        return {**base, "head": "dry", "next": "This was a dry run (a test): nothing was posted and nothing is retried."}
    if job == "publish" and step == SAVE_STEP:
        return {**base, "action": "hold", "minutes": PAUSE, "head": "unsaved",
                "next": f"The post IS on Instagram, but the bot could not record that on GitHub, so a later run could post it again. "
                        f"Posting is paused for {pause}: the post has to be added to state/posted.json before then."}
    if job == "publish" and step == PUBLISH_STEP and verdict != "safe":
        if verdict == "posted":
            return {**base, "head": "posted",
                    "next": "The post IS on Instagram and is recorded as posted, so it will not go out again. Nothing to do."}
        if verdict == "maybe":
            return {**base, "head": "maybe",
                    "next": "Instagram was asked to publish it but did not confirm, so it may or may not be on the page. "
                            "So that it can never go out twice, it is recorded as posted and is NOT retried. "
                            f"Please look at the page. If the post is there, nothing to do. If it is missing: {IF_MISSING}"}
        return {**base, "action": "hold", "minutes": PAUSE, "head": "maybe",
                "next": f"The bot could not tell whether Instagram received the post, so it did NOT retry it. Posting is paused for {pause}: "
                        "please look at the page. If the post is there, it must be added to state/posted.json before the pause ends."}
    if forced_run:
        return {**base, "next": "This run was started by hand for this one post. The bot never repeats such a run by itself "
                                "(that is how a post could go out twice): please start it again by hand."}
    base["count"] = True
    if policy in ("fix", "wait"):
        again = attempt > 1 and not reason_changed and (attempt - 1) % REMIND_EVERY != 0  # already said, nothing new
        cause = "this will not work until it is repaired" if policy == "fix" else "trying again at once would not help"
        return {**base, "action": "hold", "minutes": COOLDOWN, "notify": not again, "head": "plain" if attempt == 1 else "still",
                "next": f"No quick retries: {cause}. {quiet}"}
    if attempt < MAX_ATTEMPTS:
        wait = WAITS[min(attempt, len(WAITS)) - 1]
        return {**base, "action": "retry", "minutes": wait, "next": f"Retrying in {wait} minute{'s' if wait != 1 else ''}."}
    if attempt == MAX_ATTEMPTS:
        return {**base, "action": "hold", "minutes": COOLDOWN, "next": f"Gave up the quick retries after {MAX_ATTEMPTS} attempts. {quiet}"}
    remind = reason_changed or (attempt - MAX_ATTEMPTS) % REMIND_EVERY == 0
    return {**base, "action": "hold", "minutes": COOLDOWN, "notify": remind, "head": "still",
            "next": f"Still on hold: next try in about {hour}."}


def message(*, label: str, attempt: int, plan: dict, why: str, raw: str, job: str, step: str, url: str) -> str:
    """The Telegram text: short, for reading on a phone."""
    head = {
        "failed": f"❌ {PAGE} · {label} failed (attempt {attempt} of {MAX_ATTEMPTS})" if plan["count"] else f"❌ {PAGE} · {label} failed",
        "plain": f"❌ {PAGE} · {label} failed",
        "still": f"❌ {PAGE} · {label} is still failing (try {attempt})",
        "dry": f"❌ {PAGE} · {label}: the dry run failed",
        "posted": f"⚠️ {PAGE} · {label} was posted, but the run ended with an error",
        "maybe": f"⚠️ {PAGE} · {label}: not sure it was posted",
        "unsaved": f"⚠️ {PAGE} · {label} was posted, but could not be recorded",
    }[plan["head"]]
    lines = [head, f"Why: {why}"]
    if job or step:
        lines.append("Where: " + " → ".join(x for x in (job, step) if x))
    if raw and raw not in why:
        lines.append(f"Error: {raw}")
    lines += [f"Next: {plan['next']}", url]
    return "\n".join(l for l in lines if l)


def which_post(needs: dict, inputs: dict) -> tuple[str, str]:
    """(id, label) of the post a run was about, from the jobs' outputs."""
    def outputs(job: str) -> dict:
        return (needs.get(job) or {}).get("outputs") or {}

    built = outputs("build")
    if built.get("post_id"):
        return built["post_id"], built.get("post") or LABELS.get(built["post_id"], built["post_id"])
    return unbuilt_post(outputs("check"), inputs)


# ---------------------------------------------------------------- the failure note (state/retry.json)
def now_utc() -> datetime:
    return datetime.now(UTC)


def stamp(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def load_note(path: Path | None = None) -> dict:
    try:
        note = json.loads((path or NOTE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


def on_hold(note: dict, now: datetime) -> datetime | None:
    until = parse(note.get("hold_until")) if note else None
    return until if until and until > now else None


def live(note: dict, now: datetime) -> bool:
    """Does the note still count: the page is on hold, or the last failure is recent."""
    last = parse(note.get("last_failure")) if note else None
    return bool(on_hold(note, now) or (last and now - last <= timedelta(hours=STALE_HOURS)))


def next_attempt(note: dict, post_id: str, now: datetime, asked: int = 1) -> int:
    """Which attempt the failure that just happened was. `asked` is the number the retry was started with."""
    counted = int(note.get("attempts") or 0) + 1 if live(note, now) and note.get("post") == post_id else 1
    return max(counted, asked)


def updated_note(note: dict, *, post_id: str, label: str, attempt: int, plan: dict, why: str, url: str, now: datetime) -> dict:
    out = dict(note) if live(note, now) else {}
    if plan["count"]:
        out.update(post=post_id, label=label, attempts=attempt, last_failure=stamp(now), why=why, run=url)
    else:
        out.setdefault("post", post_id)
        out.setdefault("label", label)
        out.setdefault("attempts", 0)
        out.update(last_failure=stamp(now), why=why, run=url)
    out["hold_until"] = stamp(now + timedelta(minutes=plan["minutes"])) if plan["action"] == "hold" else ""
    return out


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def push_note(text: str) -> bool:
    """Commit state/retry.json (written or removed) and push it. A failed push is not fatal."""
    git("add", "-A", "--", "state/retry.json")
    done = git("-c", f"user.name={BOT_NAME}", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
               "commit", "-m", text, "--", "state/retry.json")
    if done.returncode != 0:
        return True  # nothing changed
    for i in range(4):
        if git("pull", "--rebase").returncode == 0 and git("push").returncode == 0:
            return True
        git("rebase", "--abort")
        time.sleep(5 * (i + 1))
    print("::warning::could not push state/retry.json: the next failure may be counted as attempt 1 again")
    return False


# ---------------------------------------------------------------- GitHub and Telegram
def env(name: str, default: str = "") -> str:
    return os.environ.get(name, "") or default


def api(path: str, body: dict | None = None, method: str = "", timeout: float = 30):
    """One call to this repository's GitHub API, with the workflow's own token."""
    url = f"{env('GITHUB_API_URL', 'https://api.github.com')}/repos/{env('GITHUB_REPOSITORY')}/{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"), headers={
        "Authorization": f"Bearer {env('GITHUB_TOKEN')}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "post-failure-alert"})
    last: Exception | None = None
    for wait in (2, 5, 10):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                text = r.read().decode("utf-8")
            return json.loads(text) if text.strip() else {}
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                raise
            last = exc
        except Exception as exc:  # timeouts and resets: try again
            last = exc
        time.sleep(wait)
    raise last or RuntimeError(path)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def job_log(job_id: int) -> str:
    """A job's log. GitHub answers with a redirect to a storage link that must be opened without the token."""
    url = f"{env('GITHUB_API_URL', 'https://api.github.com')}/repos/{env('GITHUB_REPOSITORY')}/actions/jobs/{job_id}/logs"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {env('GITHUB_TOKEN')}", "User-Agent": "post-failure-alert"})
    for _ in range(6):  # the log of a job that has just ended can take a few seconds to appear
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=20) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 307) and exc.headers.get("Location"):
                plain = urllib.request.Request(exc.headers["Location"], headers={"User-Agent": "post-failure-alert"})
                with urllib.request.urlopen(plain, timeout=30) as r:
                    return r.read().decode("utf-8", "replace")
            if exc.code not in (404, 500, 502, 503):
                raise
        except OSError:
            pass
        time.sleep(5)
    return ""


def send(text: str) -> bool:
    """Telegram message to the owner. Without the two secrets nothing is sent."""
    token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    print(text)
    if not token or not chat:
        print("(Telegram is not set up: nothing sent)")
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"}).encode()
    for wait in (3, 10, 0):
        try:
            with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20):
                return True
        except Exception as exc:  # never show the address: it holds the token
            print(f"(Telegram did not take the message: {type(exc).__name__})")
            time.sleep(wait)
    return False


def output(**values) -> None:
    lines = [f"{k}={str(v).lower() if isinstance(v, bool) else v}" for k, v in values.items()]
    print("\n".join(lines))
    if env("GITHUB_OUTPUT"):
        with open(env("GITHUB_OUTPUT"), "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def start_again(attempt: int, since: datetime) -> bool:
    """Start the workflow again and wait until GitHub shows the new run, so no other run slips in between."""
    api(f"actions/workflows/{WORKFLOW}/dispatches", {"ref": env("GITHUB_REF_NAME", "main"),
                                                      "inputs": {**RETRY_INPUTS, "attempt": str(attempt)}})
    for _ in range(15):
        time.sleep(3)
        try:
            runs = api(f"actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page=10").get("workflow_runs", [])
        except Exception:
            continue
        if any(str(r["id"]) != env("GITHUB_RUN_ID") and r["status"] != "completed" and (parse(r["created_at"]) or since) >= since
               for r in runs):
            return True
    print("::warning::the retry was started but did not show up within 45 seconds")
    return True


# ---------------------------------------------------------------- commands
def context() -> tuple[dict, dict]:
    try:
        needs = json.loads(env("NEEDS", "{}"))
    except ValueError:
        needs = {}
    inputs = {k[3:].lower(): v for k, v in os.environ.items() if k.startswith("IN_")}
    return needs if isinstance(needs, dict) else {}, inputs


def cmd_alert() -> int:
    needs, inputs = context()
    now = now_utc()
    url = f"{env('GITHUB_SERVER_URL', 'https://github.com')}/{env('GITHUB_REPOSITORY')}/actions/runs/{env('GITHUB_RUN_ID')}"
    post_id, label = which_post(needs, inputs)
    job = next((name for name in ("check", "build", "deploy", "publish") if (needs.get(name) or {}).get("result") == "failure"), "")
    step, found = "", {"why": "The run stopped with an error.", "raw": "", "policy": "retry"}
    verdict = ((needs.get("publish") or {}).get("outputs") or {}).get("verdict", "")
    try:
        bad, step = failed_step(api(f"actions/runs/{env('GITHUB_RUN_ID')}/jobs?per_page=100").get("jobs", []))
        job = (bad or {}).get("name") or job
        text = job_log(bad["id"]) if bad else ""
        if job == "publish" and not verdict:  # the job's output did not arrive: the guard also prints its verdict
            verdict = (re.findall(r"publish-guard: verdict=(\w+)", text) or [""])[-1]
        if verdict != "safe" and any(s.get("name") == SAVE_STEP and s.get("conclusion") == "failure" for s in (bad or {}).get("steps") or []):
            step = SAVE_STEP  # the post is (or may be) out: what matters now is that state/posted.json was not saved
        found = explain(text, step)
    except Exception as exc:  # the message still goes out, with less in it
        print(f"::warning::could not read the failed job: {type(exc).__name__}: {exc}")
    manual = env("GITHUB_EVENT_NAME") == "workflow_dispatch" and env("GITHUB_ACTOR") != "github-actions[bot]"
    dry_run = env("GITHUB_EVENT_NAME") == "workflow_dispatch" and inputs.get("dry_run") == "true"
    note = load_note()
    asked = int(inputs["attempt"]) if inputs.get("attempt", "").isdigit() else 1
    attempt = next_attempt(note, post_id, now, asked)
    plan = decide(policy=found["policy"], attempt=attempt, dry_run=dry_run, forced_run=manual and forced(inputs), job=job, step=step,
                  verdict=verdict, reason_changed=found["why"] != note.get("why"))
    print(f"failed: job={job} step={step} post={post_id} attempt={attempt} policy={found['policy']} verdict={verdict or '-'} "
          f"-> {plan['action']} {plan['minutes']} min, notify={plan['notify']}")
    if plan["notify"]:
        send(message(label=label, attempt=attempt, plan=plan, why=found["why"], raw=found["raw"], job=job, step=step, url=url))
    if plan["count"] or plan["action"] == "hold":
        new = updated_note(note, post_id=post_id, label=label, attempt=attempt, plan=plan, why=found["why"], url=url, now=now)
        NOTE.parent.mkdir(parents=True, exist_ok=True)
        NOTE.write_text(json.dumps(new, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        push_note(f"state: failure note from run {env('GITHUB_RUN_ID')}")
    if plan["action"] == "retry":
        # The wait happens here, inside the failed run: the workflow's concurrency group keeps every other
        # run (schedule, watcher) queued until this job ends, so nothing else posts in between.
        time.sleep(plan["minutes"] * 60)
        try:
            start_again(attempt + 1, now_utc() - timedelta(seconds=30))
            print(f"started attempt {attempt + 1}")
        except Exception as exc:
            send(f"⚠️ {PAGE} · {label}: the bot could not start the retry itself ({type(exc).__name__}). "
                 f"The regular schedule tries again within about {SCHEDULE}.\n{url}")
    return 0


def cmd_gate() -> int:
    """hold=true: this run must not build or post. A run started by hand is never held."""
    now, note = now_utc(), load_note()
    until = on_hold(note, now)
    held = bool(until) and env("MANUAL") != "true"
    if held:
        print(f"::notice::On hold until {until:%H:%M} UTC after a failed post ({note.get('label', '')}): {note.get('why', '')}")
    elif until:
        print("on hold, but this run was started by hand: going ahead")
    output(hold=held)
    return 0


def cmd_posted() -> int:
    needs, inputs = context()
    now, note = now_utc(), load_note()
    if not NOTE.exists():
        return 0
    tries = int(note.get("attempts") or 0)
    if live(note, now) and tries:
        post_id, label = which_post(needs, inputs)
        if note.get("post") == post_id:
            send(f"✅ {PAGE} · {label} posted on attempt {tries + 1}.")
        else:
            send(f"✅ {PAGE} is posting again: {label} is out (after {tries} failed {'try' if tries == 1 else 'tries'} "
                 f"on {note.get('label', 'a post')}).")
    NOTE.unlink()  # "Save posted memory" commits the removal together with state/posted.json
    return 0


def cmd_nothing_left() -> int:
    note = load_note()
    send(f"ℹ️ {PAGE}: the retry (attempt {env('IN_ATTEMPT', '?')}) ran without an error, but there was nothing left to post"
         + (f" for {note['label']}" if note.get("label") else "") + ". Nothing else to do.")
    return 0


def cmd_describe(path: str) -> int:
    post_id, label = describe(json.loads(Path(path).read_text(encoding="utf-8")))
    output(post_id=post_id, post=" ".join(label.split())[:120])
    return 0


def cmd_force_save(path: str) -> int:
    """Write one file straight to the branch through the GitHub API (when git push keeps failing)."""
    rel = Path(path).as_posix()
    branch = env("GITHUB_REF_NAME", "main")
    try:
        sha = api(f"contents/{rel}?ref={urllib.parse.quote(branch)}").get("sha")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        sha = None
    body = {"message": f"state: save {rel} from run {env('GITHUB_RUN_ID')} (git push failed)", "branch": branch,
            "content": base64.b64encode((ROOT / rel).read_bytes()).decode()}
    api(f"contents/{rel}", {**body, **({"sha": sha} if sha else {})}, method="PUT")
    print(f"saved {rel} through the GitHub API")
    return 0


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    cmd, args = (argv[0] if argv else ""), argv[1:]
    if cmd == "alert":
        return cmd_alert()
    if cmd == "gate":
        return cmd_gate()
    if cmd == "posted":
        return cmd_posted()
    if cmd == "nothing-left":
        return cmd_nothing_left()
    if cmd == "describe" and args:
        return cmd_describe(args[0])
    if cmd == "force-save" and args:
        try:
            return cmd_force_save(args[0])
        except Exception as exc:
            print(f"::warning::saving through the GitHub API failed too: {type(exc).__name__}: {exc}")
            return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
