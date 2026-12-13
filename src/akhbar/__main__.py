"""Command line.

  python -m akhbar check --slot auto            is anything due? (light: no browser, no Claude)
  python -m akhbar build --slot matches|fixtures|tables|leaders|fpl|news
                                                make images + captions, write out/manifest.json
  python -m akhbar publish --base-url URL        post what build made, then update state/posted.json
  python -m akhbar check-token                   confirm the Instagram token works
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .config import ROOT, load_config
from .state import apply_update, load_state, save_state

log = logging.getLogger("akhbar")


def _now(arg: str | None) -> datetime:
    if arg:
        return datetime.fromisoformat(arg.replace("Z", "+00:00")).astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def _gh_output(**values) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for k, v in values.items():
                f.write(f"{k}={v}\n")


def _write_manifest(out: Path, manifest: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    captions = [p["caption"] for p in manifest.get("posts", []) if p.get("caption")]
    if captions:
        (out / "captions.txt").write_text("\n\n----------\n\n".join(captions), encoding="utf-8")
    _gh_output(skip="true" if manifest.get("skip") else "false")


def _skip(out: Path, slot: str, reason: str) -> int:
    log.info("skipping %s slot: %s", slot, reason)
    _write_manifest(out, {"skip": True, "slot": slot, "reason": reason})
    return 0


# ---- build ---------------------------------------------------------------------------------
def build_news(cfg: dict, state: dict, now: datetime, site_dir: Path, run_id: str) -> dict | str:
    from .news.fetch import fetch_all
    from .news.select import pick_story
    from .render.render import html, render_pages
    from .writer import finish_caption, write_news

    items = fetch_all(cfg["news"]["feeds"])
    story = pick_story(items, state["news"], cfg["news"], now)
    if story is None:
        return "no new Premier League story"
    log.info("story: %s (%s)", story.primary.title, ", ".join(story.sources))

    text, used_ai = write_news(story, cfg)
    page = html(
        "news_card.html.j2",
        c=cfg["brand"]["colors"], brand=cfg["brand"], date=now.strftime("%d %b %Y"),
        headline=text["headline"], points=text["points"], sources=story.sources,
    )
    images = render_pages([page], site_dir / run_id, "news")
    caption = finish_caption(text["caption"], cfg["hashtags"]["news"], "Source: " + ", ".join(story.sources))
    return {
        "kind": "single",
        "images": [f"{run_id}/{p.name}" for p in images],
        "caption": caption,
        "used_ai": used_ai,
        "state_update": {
            "news": [{"url": i.url, "title": i.title, "source": i.source, "at": now.isoformat()} for i in story.items]
        },
        "summary": story.primary.title,
    }


def build_fpl(cfg: dict, state: dict, now: datetime, site_dir: Path, run_id: str, force: bool) -> dict | str:
    from .fpl.post import build

    return build(cfg, state, now, site_dir, run_id, force)


def build_matches(cfg: dict, state: dict, now: datetime, site_dir: Path, run_id: str) -> list[dict] | str:
    from .matches import pipeline
    from .matches.fpl_mvp import NotReady

    posts, failed = [], False
    # half time first: it is only worth posting during the break
    ht_limit = int(cfg.get("matches", {}).get("halftime_max_per_run", 4))
    for m in pipeline.pending_halftime(state, cfg, now)[:ht_limit]:
        k = pipeline.ht_key(m.league, m.id)
        try:
            posts.append(pipeline.build_halftime_post(m, cfg, site_dir, run_id))
        except Exception as exc:
            log.exception("building %s failed", k)
            pipeline.record_failure(state, k, f"build: {exc}", now.isoformat())
            failed = True

    matches = pipeline.pending(state, cfg, now)
    limit = int(cfg.get("matches", {}).get("max_per_run", 2))
    for m in matches[:limit]:
        k = pipeline.key(m.league, m.id)
        try:
            posts.append(pipeline.build_post(m, cfg, site_dir, run_id))
        except NotReady:
            log.info("%s: FPL not confirmed yet", k)
        except Exception as exc:  # one broken match must not block the others
            log.exception("building %s failed", k)
            pipeline.record_failure(state, k, f"build: {exc}", now.isoformat())
            failed = True
    if failed:
        save_state(state)  # remembered, so a broken match is not rebuilt every 5 minutes
        _gh_output(state_changed="true")
    if not posts:
        return "no match post could be built" if matches else "no finished matches waiting"
    return posts


def cmd_build(args) -> int:
    cfg = load_config()
    state = load_state()
    now = _now(args.now)
    out, site = Path(args.out), Path(args.site)
    run_id = args.run_id or now.strftime("%Y%m%d-%H%M%S")

    if args.slot == "news":
        result = build_news(cfg, state, now, site, run_id)
    elif args.slot == "fixtures":
        from .matches.fixtures import build as build_fixtures

        result = build_fixtures(cfg, state, now, site, run_id)
    elif args.slot == "tables":
        from .matches import tables

        result, noted = tables.build(cfg, state, now, site, run_id, args.force)
        if noted:  # a due table with nothing new: remembered, so the 5-minute check does not ask again
            save_state(state)
            _gh_output(state_changed="true")
        result = result or "no table has changed since its last post"
    elif args.slot == "leaders":
        from .matches import leaders

        result = leaders.build(cfg, state, now, site, run_id, args.force)
        if isinstance(result, str):
            # nothing to post on a due day: remembered, so the 5-minute check does not ask again
            changed, tell = leaders.mark_checked(state, cfg, now, result)
            if changed:
                save_state(state)
                _gh_output(state_changed="true")
            if tell:  # waiting for a player's photo: say so once
                try:
                    from .notify import send_text

                    send_text(leaders.waiting_message(result, cfg))
                except Exception as exc:  # the message is a nice-to-have
                    log.warning("telegram message error: %s", exc)
    elif args.slot == "fpl":
        result = build_fpl(cfg, state, now, site, run_id, args.force)
    else:
        result = build_matches(cfg, state, now, site, run_id)
    if isinstance(result, str):
        return _skip(out, args.slot, result)

    posts = result if isinstance(result, list) else [result]
    for post in posts:
        post.setdefault("label", {"news": "News", "fpl": "FPL", "fixtures": "Today's matches",
                                  "leaders": "Top scorers & assists", "tables": "League table"}.get(args.slot, args.slot))
        if not post["used_ai"]:
            log.warning("%s: caption written from template (Claude unavailable)", post["summary"])
    _write_manifest(out, {"skip": False, "slot": args.slot, "created_at": now.isoformat(), "posts": posts})
    log.info("built %s: %d post(s) in %s", args.slot, len(posts), site / run_id)
    return 0


# ---- publish -------------------------------------------------------------------------------
def _wait_for_urls(urls: list[str], timeout: float = 300) -> None:
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=20, follow_redirects=True) as http:
        for url in urls:
            while True:
                try:
                    r = http.head(url)
                    if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/jpeg"):
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError(f"image not reachable: {url}")
                time.sleep(5)


def _instagram():
    from .publish.instagram import Instagram

    try:
        return Instagram(
            os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"], api_version=os.environ.get("IG_API_VERSION", "")
        )
    except KeyError as exc:
        raise SystemExit(f"missing environment variable {exc}") from None


def _board(post: dict) -> None:
    """Before a match post (or the morning fixtures post) goes out, tell Telegram where the day stands."""
    update = post.get("state_update", {})
    if update.get("matches"):
        current, title = update["matches"][0]["id"], update["matches"][0].get("title", "")
    elif update.get("fixtures"):
        current, title = "", ""
    else:
        return
    try:
        from .notify import send_board

        if send_board(load_config(), load_state(), current, title, datetime.now(timezone.utc)):
            log.info("telegram board sent")
    except Exception as exc:  # the board is a nice-to-have; it must never stop a post
        log.warning("telegram board error: %s", exc)


def _publish_one(ig, post: dict, base: str, site: Path, stories: bool) -> str:
    urls = [base + rel for rel in post["images"]]
    story_url = base + post["story"] if stories and post.get("story") else ""
    _wait_for_urls(urls + ([story_url] if story_url else []))
    _board(post)
    if post["kind"] == "carousel":
        media_id = ig.post_carousel(urls, post["caption"])
    else:
        media_id = ig.post_image(urls[0], post["caption"])

    state = load_state()
    apply_update(state, post.get("state_update", {}), {
        "slot": post.get("label", ""), "media_id": media_id,
        "at": datetime.now(timezone.utc).isoformat(), "summary": post.get("summary", ""),
    })
    save_state(state)
    log.info("posted %s -> %s", post.get("summary", ""), media_id)

    if story_url:
        try:
            ig.post_story(story_url)
            log.info("story posted")
        except Exception as exc:  # the post is out; a failed story must not fail the run
            log.warning("story failed: %s", exc)
    try:
        from .notify import send_post

        if send_post([site / rel for rel in post["images"]], post.get("label", ""), post["caption"],
                     ig.permalink(media_id)):
            log.info("telegram message sent")
    except Exception as exc:  # a failed notification must never fail the post
        log.warning("telegram notification error: %s", exc)
    return media_id


def cmd_publish(args) -> int:
    from .matches.pipeline import record_failure

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    if manifest.get("skip"):
        log.info("nothing to publish: %s", manifest.get("reason"))
        return 0
    posts = manifest.get("posts") or [manifest]  # older single-post manifests
    base = args.base_url.rstrip("/") + "/"
    stories = bool(load_config().get("instagram", {}).get("stories", True))
    ig = _instagram()
    failures = 0
    from agency_strategy import prioritize
    posts = prioritize(posts,[str(p.get("label","")).split(" ⚠️")[0].strip() for p in posts],
                       manifest.get("created_at","")[:10])
    for post in posts:
        try:
            _publish_one(ig, post, base, Path(args.site), stories)
        except Exception as exc:
            failures += 1
            log.error("posting %s failed: %s", post.get("summary", ""), exc)
            state = load_state()
            for entry in post.get("state_update", {}).get("matches", []):
                record_failure(state, entry["id"], f"publish: {exc}", datetime.now(timezone.utc).isoformat())
            save_state(state)
    return 1 if failures else 0


def cmd_check(args) -> int:
    """Light check run every few minutes: says whether a post is due and which kind."""
    cfg = load_config()
    state = load_state()
    now = _now(args.now)
    slot = args.slot
    if slot == "auto":
        # half time first (only worth posting during the break), then the daily posts, then full time
        from .fpl.api import fpl_due
        from .matches import fixtures
        from .matches.pipeline import pending, pending_halftime

        ht = pending_halftime(state, cfg, now)
        if ht:
            slot = "matches"
        elif fixtures.due(cfg, state, now) and fixtures.todays(cfg, now):
            slot = "fixtures"
        else:
            try:
                due = fpl_due(cfg, state, now)
            except httpx.HTTPError as exc:  # FPL down: check again in 5 minutes
                log.warning("FPL check failed: %s", exc)
                due = False
            slot = "fpl" if due else "matches"
        if slot == "matches":
            waiting = ht or pending(state, cfg, now)
            log.info("%d match post(s) ready", len(waiting))
            # the table and the weekly top scorers posts go last: they never hold up a match post
            from .matches import leaders, tables

            if not waiting and tables.ready(cfg, state, now):
                slot = "tables"
            elif not waiting and leaders.due(cfg, state, now):
                slot = "leaders"
        run = slot != "matches" or bool(waiting)
    elif slot == "matches":
        from .matches.pipeline import pending, pending_halftime

        ht = pending_halftime(state, cfg, now)
        waiting = pending(state, cfg, now)
        log.info("%d half-time and %d full-time post(s) ready", len(ht), len(waiting))
        run = bool(ht or waiting)
    else:
        run = True
    _gh_output(slot=slot, run="true" if run else "false")
    log.info("slot=%s run=%s", slot, run)
    return 0


def cmd_stats(args) -> int:
    """Followers and post numbers -> state/stats.json and state/growth.json (read by the dashboard). See igstats.py."""
    from . import igstats
    from .config import STATE_PATH

    if not (os.environ.get("IG_USER_ID") and os.environ.get("IG_ACCESS_TOKEN")):
        print("::notice::Instagram secrets are not set yet.")
        return 0
    # the kind of post is its slot: "Champions League", "La Liga · Half time", "Today's matches", "news" ...
    posts = [{**p, "kind": str(p.get("slot") or "post").split(" ⚠️")[0].strip()} for p in load_state().get("posts") or []]
    print(igstats.collect(_instagram(), posts, STATE_PATH.parent, tz=load_config().get("display", {}).get("timezone", "Africa/Cairo")))
    return 0


def cmd_check_token(args) -> int:
    info = _instagram().check()
    log.info("token OK for @%s (%s)", info.get("username"), info.get("id"))
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="akhbar")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="make the images and caption for one post")
    b.add_argument("--slot", choices=["matches", "fpl", "fixtures", "tables", "leaders", "news"], required=True)
    b.add_argument("--out", default=str(ROOT / "out"))
    b.add_argument("--site", default=str(ROOT / "site"))
    b.add_argument("--run-id", default="")
    b.add_argument("--now", default=None, help="pretend the time is this ISO timestamp (testing)")
    b.add_argument("--force", action="store_true",
                   help="FPL: post even if one went out today; tables, leaders: every competition, changed or not")
    b.set_defaults(func=cmd_build)

    pub = sub.add_parser("publish", help="post the built manifest to Instagram")
    pub.add_argument("--manifest", default=str(ROOT / "out" / "manifest.json"))
    pub.add_argument("--base-url", required=True, help="public URL that serves the site/ folder")
    pub.add_argument("--site", default=str(ROOT / "site"), help="local copy of the site/ folder (for Telegram)")
    pub.set_defaults(func=cmd_publish)

    ck = sub.add_parser("check", help="is a post due? (used by the 5-minute schedule)")
    ck.add_argument("--slot", choices=["auto", "matches", "fpl", "fixtures", "tables", "leaders", "news"], default="auto")
    ck.add_argument("--now", default=None)
    ck.set_defaults(func=cmd_check)

    c = sub.add_parser("check-token", help="check the Instagram token")
    c.set_defaults(func=cmd_check_token)

    s = sub.add_parser("stats", help="read followers and post numbers for the dashboard (never posts)")
    s.set_defaults(func=cmd_stats)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
