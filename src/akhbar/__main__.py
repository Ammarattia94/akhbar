"""Command line.

  python -m akhbar build --slot news|fpl     make images + caption, write out/manifest.json
  python -m akhbar publish --base-url URL     post what build made, then update state/posted.json
  python -m akhbar check-token                confirm the Instagram token works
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
    if manifest.get("caption"):
        (out / "caption.txt").write_text(manifest["caption"], encoding="utf-8")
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
    from .fpl.analysis import analyse, build_slides, choose_theme
    from .fpl.api import fetch_data
    from .render.render import html, render_pages
    from .writer import finish_caption, write_fpl

    today = now.date().isoformat()
    if not force and any(e.get("date") == today for e in state["fpl"]):
        return "FPL post already made today"

    bootstrap, fixtures = fetch_data()
    analysis = analyse(bootstrap, fixtures, int(cfg["fpl"].get("horizon_gws", 4)), now)
    if analysis is None:
        return "no upcoming gameweek"
    theme = choose_theme(analysis, cfg["fpl"], now)
    slides = build_slides(analysis, theme, cfg["fpl"])
    log.info("FPL GW%s theme=%s", analysis.gw, theme)

    common = {"c": cfg["brand"]["colors"], "brand": cfg["brand"], "gw_range": slides["gw_range"]}
    total = len(slides["slides"]) + 1
    pages = [html("fpl_cover.html.j2", cover=slides["cover"], slides=slides["slides"], **common)]
    for i, s in enumerate(slides["slides"], start=2):
        tpl = "fpl_players.html.j2" if s["type"] == "players" else "fpl_fixtures.html.j2"
        pages.append(html(tpl, slide=s, index=i, total=total, **common))
    images = render_pages(pages, site_dir / run_id, "fpl")

    body, used_ai = write_fpl(slides, cfg)
    caption = finish_caption(body, cfg["hashtags"]["fpl"])
    return {
        "kind": "carousel",
        "images": [f"{run_id}/{p.name}" for p in images],
        "caption": caption,
        "used_ai": used_ai,
        "state_update": {"fpl": [{"date": today, "gw": analysis.gw, "theme": theme}]},
        "summary": slides["cover"]["title"],
    }


def cmd_build(args) -> int:
    cfg = load_config()
    state = load_state()
    now = _now(args.now)
    out, site = Path(args.out), Path(args.site)
    run_id = args.run_id or now.strftime("%Y%m%d-%H%M%S")

    if args.slot == "news":
        result = build_news(cfg, state, now, site, run_id)
    else:
        result = build_fpl(cfg, state, now, site, run_id, args.force)
    if isinstance(result, str):
        return _skip(out, args.slot, result)

    manifest = {"skip": False, "slot": args.slot, "created_at": now.isoformat(), **result}
    _write_manifest(out, manifest)
    if not result["used_ai"]:
        log.warning("caption written from template (Claude unavailable)")
    log.info("built %s: %d image(s) in %s", args.slot, len(result["images"]), site / run_id)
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


def cmd_publish(args) -> int:
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    if manifest.get("skip"):
        log.info("nothing to publish: %s", manifest.get("reason"))
        return 0
    base = args.base_url.rstrip("/") + "/"
    urls = [base + rel for rel in manifest["images"]]
    _wait_for_urls(urls)

    ig = _instagram()
    if manifest["kind"] == "carousel":
        media_id = ig.post_carousel(urls, manifest["caption"])
    else:
        media_id = ig.post_image(urls[0], manifest["caption"])

    state = load_state()
    apply_update(state, manifest.get("state_update", {}), {
        "slot": manifest["slot"],
        "media_id": media_id,
        "at": datetime.now(timezone.utc).isoformat(),
        "summary": manifest.get("summary", ""),
    })
    save_state(state)
    log.info("posted %s -> %s", manifest["slot"], media_id)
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
    b.add_argument("--slot", choices=["news", "fpl"], required=True)
    b.add_argument("--out", default=str(ROOT / "out"))
    b.add_argument("--site", default=str(ROOT / "site"))
    b.add_argument("--run-id", default="")
    b.add_argument("--now", default=None, help="pretend the time is this ISO timestamp (testing)")
    b.add_argument("--force", action="store_true", help="FPL: post even if one went out today")
    b.set_defaults(func=cmd_build)

    pub = sub.add_parser("publish", help="post the built manifest to Instagram")
    pub.add_argument("--manifest", default=str(ROOT / "out" / "manifest.json"))
    pub.add_argument("--base-url", required=True, help="public URL that serves the site/ folder")
    pub.set_defaults(func=cmd_publish)

    c = sub.add_parser("check-token", help="check the Instagram token")
    c.set_defaults(func=cmd_check_token)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
