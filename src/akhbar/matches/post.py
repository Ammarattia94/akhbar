"""Turns one finished match into an Instagram post (image + caption)."""
from __future__ import annotations

import base64
from dataclasses import replace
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


def big_reasons(mvp: MVP) -> list[dict]:
    """MVP reasons as a big number + a short label, e.g. {"n": "2", "t": "goals (1 pen)"}."""
    import re

    out = []
    for r in mvp.reasons:
        m = re.match(r"Scored the winner \((.+)\)", r)
        if m:
            out.append({"n": m.group(1), "t": "winning goal"})
            continue
        m = re.match(r"Top FPL bonus score \((\d+) BPS\)", r)
        if m:
            out.append({"n": m.group(1), "t": "FPL bonus points (BPS) · top in the game"})
            continue
        if r == "Clean sheet":
            out.append({"n": "0", "t": "goals conceded"})
            continue
        m = re.match(r"(\d+) (.+)", r)
        out.append({"n": m.group(1), "t": m.group(2)} if m else {"n": "★", "t": r})
    return out[:3]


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


def logo_uri(url: str, tries: int = 3) -> str:
    """Club crest as an embedded image, or '' if it can't be fetched (the card then shows initials)."""
    if not url:
        return ""
    for _ in range(tries):
        try:
            r = httpx.get(url, timeout=20, follow_redirects=True)
            r.raise_for_status()
            ctype = r.headers.get("content-type", "image/png").split(";")[0]
            return f"data:{ctype};base64," + base64.b64encode(r.content).decode()
        except httpx.HTTPError:
            continue
    return ""


def scorers(match: Match, goals: list, logos: dict, per_side: int = 4) -> dict[str, list[dict]]:
    """Each side's scorers with their minutes and a verified photo (ESPN id, or name + current club
    on TheSportsDB); no photo -> the scorer's club crest. {"home": [...], "away": [...]}"""
    from . import clubsite, headshots

    by_id = {pl.athlete_id: pl for pl in match.players if pl.athlete_id}
    sides: dict[str, dict[str, dict]] = {"home": {}, "away": {}}
    for g in goals:
        side = "away" if g.team_id == match.away.id else "home"
        key = g.scorer_id or g.scorer
        name = (g.scorer.split()[-1] if g.scorer else "Goal") + (" (og)" if g.kind == "own goal" else "")
        entry = sides[side].setdefault(key, {"who": name, "minutes": [], "id": g.scorer_id, "full": g.scorer, "og": g.kind == "own goal"})
        entry["minutes"].append(g.minute + (" pen" if g.kind == "penalty" else ""))
    out: dict[str, list[dict]] = {}
    for side, entries in sides.items():
        rows = []
        for e in list(entries.values())[:per_side]:
            pl = by_id.get(e["id"])
            club_team = match.team(pl.team_id) if pl else (match.opponent(match.home.id if side == "home" else match.away.id)
                                                            if e["og"] else (match.home if side == "home" else match.away))
            photo = headshots.espn(e["id"], club_team.name) or headshots.sportsdb(e["full"], club_team.name) or clubsite.photo(e["full"], club_team.name)
            crest = logos["home"] if club_team is match.home else logos["away"]
            rows.append({"who": e["who"], "minutes": ", ".join(e["minutes"]), "photo": photo, "crest": crest})
        out[side] = rows
    return out


def stats_layout(scorer_rows: int, n_stats: int) -> dict:
    """Vertical positions for the stats slide, so scorers, sticker and stat rows never overlap."""
    sticker = 380 + scorer_rows * 84 + (10 if scorer_rows else 30)
    rows_top = sticker + 170
    fit = max(0, (1282 - rows_top) // 86)
    n = min(n_stats, fit)
    return {"sticker": sticker, "rows_top": 1282 - n * 86 if n else rows_top, "n": n}


def _lead(h: int, a: int) -> str:
    return "none" if h == a else ("home" if h > a else "away")


def render(match: Match, mvp: MVP, photo, cfg: dict, out_dir: Path, prefix: str) -> dict:
    """Slide 1 (MVP poster), slide 2 (match stats, when ESPN has them) and a Story image.
    Returns {"slides": [paths], "story": path}."""
    from ..render.render import html, render_pages
    from .themes import poster_for, theme_for

    t, p = theme_for(match.league), poster_for(match.league)
    home_s, away_s = scorer_lines(match)
    team = match.team(mvp.player.team_id)
    color = team.color if team.color.lower() not in ("#ffffff", "#000000") else team.alt_color
    logos = {"home": logo_uri(match.home.logo), "away": logo_uri(match.away.logo)}
    date = match.kickoff.strftime("%d %b %Y")

    pages = [html(
        "match_poster.html.j2", t=t, p=p, club=color, brand=cfg["brand"],
        match=match, mvp=mvp, mvp_team=team, photo=photo, home_scorers=home_s, away_scorers=away_s,
        date=date, logos=logos, mvp_logo=logos["home"] if team is match.home else logos["away"],
        big_reasons=big_reasons(mvp),
    )]
    rows = stat_rows(match)
    if rows:
        score = (match.home.score, match.away.score)
        sc = scorers(match, match.goals, logos)
        lay = stats_layout(max(len(sc["home"]), len(sc["away"])), len(rows))
        pages.append(html("match_stats.html.j2", t=t, p=p, brand=cfg["brand"], match=match, rows=rows[:lay["n"]],
                          logos=logos, date=date, phase="ft", score=score, lead=_lead(*score), scorers=sc, lay=lay))
    slides = render_pages(pages, out_dir, prefix)
    title = f"{match.home.name} {match.home.score}–{match.away.score} {match.away.name}"
    story = render_story(slides[0], title, cfg, p, out_dir, prefix)
    return {"slides": slides, "story": story}


# ---- half time -----------------------------------------------------------------------------
def _minute(text: str) -> int:
    import re

    m = re.match(r"(\d+)", text or "")
    return int(m.group(1)) if m else 0


def first_half_goals(match: Match) -> list:
    return [g for g in match.goals if _minute(g.minute) <= 45]


def ht_score(match: Match) -> tuple[int, int]:
    """Half-time score: ESPN's first-half line score, else counted from the first-half goals."""
    if match.home.ht is not None and match.away.ht is not None:
        return match.home.ht, match.away.ht
    goals = first_half_goals(match)
    h = sum(1 for g in goals if g.team_id == match.home.id)
    return h, len(goals) - h


def at_break(match: Match) -> bool:
    """True while it is still half time, so the stats are first-half stats."""
    return match.status == "STATUS_HALFTIME"


def ht_facts(match: Match) -> dict:
    """The only facts the half-time caption may use."""
    h, a = ht_score(match)
    first = replace(match, goals=first_half_goals(match))
    home_s, away_s = scorer_lines(first)
    out = {
        "competition": match.league_name,
        "half_time_score": f"{match.home.name} {h}-{a} {match.away.name}",
        "home_scorers": home_s or "none",
        "away_scorers": away_s or "none",
    }
    if at_break(match):
        out["first_half_stats"] = {r["label"]: f"{r['home']} - {r['away']}" for r in stat_rows(match)}
    return out


def top_of_half(match: Match):
    """Best player of the first half by our stats model (live FPL bonus is not final at the break)."""
    from . import mvp

    h, a = ht_score(match)
    half = replace(match, goals=first_half_goals(match),
                   home=replace(match.home, score=h, winner=False), away=replace(match.away, score=a, winner=False))
    best = mvp.pick(half)
    if best:
        best.reasons = [r for r in best.reasons if not r.startswith("Scored the winner")] or ["Top performer by our match model"]
    return best


def render_halftime(match: Match, cfg: dict, out_dir: Path, prefix: str) -> dict:
    """Half-time post: slide 1 = score, each team's scorers and the top player of the half;
    slide 2 = first-half stats (only while it is still half time). Plus a Story."""
    from ..render.render import html, render_pages
    from . import clubsite, headshots
    from .themes import poster_for, theme_for

    t, p = theme_for(match.league), poster_for(match.league)
    first = replace(match, goals=first_half_goals(match))
    logos = {"home": logo_uri(match.home.logo), "away": logo_uri(match.away.logo)}
    score = ht_score(match)
    date = match.kickoff.strftime("%d %b %Y")
    sc = scorers(match, first.goals, logos)
    sheet_rows = max(len(sc["home"]), len(sc["away"]))

    top = top_of_half(match)
    photo, team, color, top_logo = None, None, p["hot"], ""
    if top:
        team = match.team(top.player.team_id)
        color = team.color if team.color.lower() not in ("#ffffff", "#000000") else team.alt_color
        photo = headshots.espn(top.player.athlete_id, team.name) or headshots.sportsdb(top.player.name, team.name) or clubsite.photo(top.player.name, team.name)
        top_logo = logos["home"] if team is match.home else logos["away"]
    low = max(380 + sheet_rows * 66 + 30, 430)
    reasons = big_reasons(top)[: (3 if sheet_rows < 3 else 2)] if top else []
    pages = [html("match_halftime.html.j2", t=t, p=p, brand=cfg["brand"], match=match, logos=logos, date=date,
                  score=score, scorers=sc, top=top, top_team=team, photo=photo, top_logo=top_logo, club=color,
                  reasons=reasons, low=low)]
    rows = stat_rows(match) if at_break(match) else []
    if rows:
        lay = stats_layout(0, len(rows))
        pages.append(html("match_stats.html.j2", t=t, p=p, brand=cfg["brand"], match=match, rows=rows[:lay["n"]],
                          logos=logos, date=date, phase="ht", score=score, lead=_lead(*score),
                          scorers={"home": [], "away": []}, lay=lay))
    slides = render_pages(pages, out_dir, prefix)
    title = f"HT: {match.home.name} {score[0]}–{score[1]} {match.away.name}"
    story = render_story(slides[0], title, cfg, p, out_dir, prefix)
    return {"slides": slides, "story": story, "top": top}


def render_story(first_slide: Path, title: str, cfg: dict, p: dict, out_dir: Path, prefix: str) -> Path:
    """A 1080x1920 Story image showing the post's first slide, in the poster look."""
    from ..render.render import html, render_pages

    image = "data:image/jpeg;base64," + base64.b64encode(first_slide.read_bytes()).decode()
    page = html("story.html.j2", image=image, title=title, handle=cfg["brand"]["handle"],
                cta="Full post on our page", p=p)
    return render_pages([page], out_dir, f"{prefix}-story", size=(1080, 1920))[0]
