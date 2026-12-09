"""Turns one finished match into an Instagram post (image + caption)."""
from __future__ import annotations

import base64
import random
from pathlib import Path

import httpx

from .espn import Match
from .mvp import MVP


def scorer_lines(match: Match) -> tuple[str, str]:
    """'Danjuma 68', 78' · Pepelu 65' (pen)' for each side; own goals count for the other side."""
    sides: dict[str, dict[str, list[str]]] = {match.home.id: {}, match.away.id: {}}
    for g in match.goals:
        team = g.team_id if g.team_id in sides else match.home.id
        if g.kind == "own goal":
            # ESPN files an own goal under the team that benefits; label it clearly
            label = f"{g.scorer.split()[-1]} (og)"
        else:
            label = g.scorer.split()[-1] if g.scorer else "Goal"
        minute = g.minute + (" pen" if g.kind == "penalty" else "")
        sides[team].setdefault(label, []).append(minute)
    fmt = lambda d: " · ".join(f"{who} {', '.join(m)}" for who, m in d.items())
    return fmt(sides[match.home.id]), fmt(sides[match.away.id])


def _num(value) -> float:
    try:
        return float(str(value).replace("%", ""))
    except (TypeError, ValueError):
        return 0.0


def _int(v: float) -> str:
    return str(int(round(v)))


def stat_rows(match: Match) -> list[dict]:
    """Rows for the stats slide: {label, home, away, share (home % of the bar), lead}."""
    h, a = match.team_stats.get(match.home.id), match.team_stats.get(match.away.id)
    if not h or not a:
        return []
    rows: list[dict] = []

    def add(label: str, hv: float, av: float, fmt=_int, share: float | None = None) -> None:
        total = hv + av
        if share is None:
            share = 50.0 if total == 0 else round(100 * hv / total, 1)
        lead = "none" if hv == av else ("home" if hv > av else "away")
        rows.append({"label": label, "home": fmt(hv), "away": fmt(av), "share": share, "lead": lead})

    poss_h = _num(h.get("possessionPct"))
    if poss_h:
        ph = round(poss_h)
        add("Possession", ph, 100 - ph, fmt=lambda v: f"{int(v)}%", share=ph)
    add("Shots", _num(h.get("totalShots")), _num(a.get("totalShots")))
    add("On target", _num(h.get("shotsOnTarget")), _num(a.get("shotsOnTarget")))
    add("Corners", _num(h.get("wonCorners")), _num(a.get("wonCorners")))
    acc = [(_num(x.get("accuratePasses")), _num(x.get("totalPasses"))) for x in (h, a)]
    if acc[0][1] and acc[1][1]:
        ah, aa = round(100 * acc[0][0] / acc[0][1]), round(100 * acc[1][0] / acc[1][1])
        add("Pass accuracy", ah, aa, fmt=lambda v: f"{int(v)}%", share=round(100 * ah / (ah + aa), 1))
    add("Saves", _num(h.get("saves")), _num(a.get("saves")))
    add("Fouls", _num(h.get("foulsCommitted")), _num(a.get("foulsCommitted")))
    reds = _num(h.get("redCards")) + _num(a.get("redCards"))
    if reds:
        add("Red cards", _num(h.get("redCards")), _num(a.get("redCards")))
    else:
        add("Yellow cards", _num(h.get("yellowCards")), _num(a.get("yellowCards")))
    return rows


def mvp_basis(mvp: MVP) -> str:
    if mvp.source == "fpl":
        return "official FPL Bonus Points System (BPS) score, the Premier League's own per-match rating"
    return "our match-stats model (goals, assists, winning goal, saves, shots on target)"


def facts(match: Match, mvp: MVP) -> dict:
    """The only facts the caption writer may use."""
    p = mvp.player
    home_s, away_s = scorer_lines(match)
    return {
        "competition": match.league_name,
        "date": match.kickoff.strftime("%d %B %Y"),
        "venue": match.venue,
        "result": f"{match.home.name} {match.home.score}-{match.away.score} {match.away.name}",
        "home_scorers": home_s or "none",
        "away_scorers": away_s or "none",
        "mvp": {
            "name": p.name, "team": match.team(p.team_id).name, "position": p.position,
            "goals": p.s("totalGoals"), "assists": p.s("goalAssists"), "shots": p.s("totalShots"),
            "shots_on_target": p.s("shotsOnTarget"), "saves": p.s("saves"), "reasons": mvp.reasons,
            "chosen_by": mvp_basis(mvp),
        },
        "team_stats": {r["label"]: f"{r['home']} - {r['away']}" for r in stat_rows(match)},
    }


def logo_uri(url: str) -> str:
    """Club crest as an embedded image, or '' if it can't be fetched."""
    if not url:
        return ""
    try:
        r = httpx.get(url, timeout=20, follow_redirects=True)
        r.raise_for_status()
        ctype = r.headers.get("content-type", "image/png").split(";")[0]
        return f"data:{ctype};base64," + base64.b64encode(r.content).decode()
    except httpx.HTTPError:
        return ""


def _stars(seed: int, n: int = 90) -> list[tuple]:
    rnd = random.Random(seed)
    return [(rnd.randint(0, 1080), rnd.randint(0, 420), round(rnd.uniform(.8, 2.6), 1), round(rnd.uniform(.15, .7), 2))
            for _ in range(n)]


def render(match: Match, mvp: MVP, photo, cfg: dict, out_dir: Path, prefix: str) -> dict:
    """Slide 1 (MVP card), slide 2 (match stats, when ESPN has them) and a Story image.
    Returns {"slides": [paths], "story": path}."""
    from ..render.render import html, render_pages
    from .themes import theme_for

    t = theme_for(match.league)
    home_s, away_s = scorer_lines(match)
    team = match.team(mvp.player.team_id)
    color = team.color if team.color.lower() not in ("#ffffff", "#000000") else team.alt_color
    logos = {"home": logo_uri(match.home.logo), "away": logo_uri(match.away.logo)}
    stars = _stars(int(match.id) % 10_000)
    date = match.kickoff.strftime("%d %b %Y")
    pages = [html(
        "match_card.html.j2", t=t, brand=cfg["brand"], match=match, mvp=mvp,
        mvp_team=team, mvp_color=color, photo=photo, home_scorers=home_s, away_scorers=away_s,
        date=date, logos=logos, mvp_logo=logos["home"] if team is match.home else logos["away"], stars=stars,
    )]
    rows = stat_rows(match)
    if rows:
        pages.append(html("match_stats.html.j2", t=t, brand=cfg["brand"], match=match, rows=rows, logos=logos,
                          home_scorers=home_s, away_scorers=away_s, date=date, stars=stars))
    slides = render_pages(pages, out_dir, prefix)
    title = f"{match.home.name} {match.home.score}–{match.away.score} {match.away.name}"
    story = render_story(slides[0], title, cfg, t["bg"], t["accent"], t["accent_ink"], out_dir, prefix)
    return {"slides": slides, "story": story}


def render_story(first_slide: Path, title: str, cfg: dict, bg: str, accent: str, accent_ink: str,
                 out_dir: Path, prefix: str) -> Path:
    """A 1080x1920 Story image showing the post's first slide."""
    from ..render.render import html, render_pages

    image = "data:image/jpeg;base64," + base64.b64encode(first_slide.read_bytes()).decode()
    page = html("story.html.j2", image=image, title=title, handle=cfg["brand"]["handle"],
                cta="Full post on our page", bg=bg, accent=accent, accent_ink=accent_ink)
    return render_pages([page], out_dir, f"{prefix}-story", size=(1080, 1920))[0]
