"""Picks the man of the match from the stats, with plain reasons.

Points: goal 4, assist 3, shot on target 0.5, goalkeeper save 0.6, keeper clean sheet 1.5,
on the winning team 1, own goal -3, red card -2. Highest total wins; on a tie the player
from the winning team is preferred (a loser never wins a tie).
"""
from __future__ import annotations

from dataclasses import dataclass

from .espn import Match, PlayerLine


@dataclass
class MVP:
    player: PlayerLine
    points: float
    reasons: list[str]
    winner_minute: str = ""
    source: str = "model"  # "fpl" = official FPL BPS, "model" = our stats model
    fpl_code: int = 0      # FPL photo code when the MVP came from FPL


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def winning_goal(match: Match):
    """The goal that put the eventual winner ahead for good, or None for a draw."""
    if match.home.score == match.away.score:
        return None
    win = match.home if match.home.winner or match.home.score > match.away.score else match.away
    lose_score = match.opponent(win.id).score
    count = 0
    for g in match.goals:
        if g.team_id == win.id:
            count += 1
            if count == lose_score + 1:
                return g
    return None


def points(match: Match, p: PlayerLine) -> float:
    team, opp = match.team(p.team_id), match.opponent(p.team_id)
    pts = 4 * p.s("totalGoals") + 3 * p.s("goalAssists") + 0.5 * p.s("shotsOnTarget")
    if p.position == "G":
        pts += 0.6 * p.s("saves") + (1.5 if opp.score == 0 else 0)
    pts += 1 if team.winner else 0
    pts -= 3 * p.s("ownGoals") + 2 * p.s("redCards")
    return round(pts, 2)


def pick(match: Match) -> MVP | None:
    if not match.players:
        return None
    # ties: a player from the winning team first, then a starter, then shots on target
    best = max(match.players, key=lambda p: (points(match, p), match.team(p.team_id).winner, p.starter,
                                             p.s("shotsOnTarget")))
    reasons = []
    win_goal = winning_goal(match)
    if win_goal and win_goal.scorer == best.name:
        reasons.append(f"Scored the winner ({win_goal.minute})")
    if best.s("totalGoals"):
        pens = sum(1 for g in match.goals if g.scorer == best.name and g.kind == "penalty")
        txt = _plural(best.s("totalGoals"), "goal")
        if pens:
            txt += f" ({pens} pen)"
        reasons.append(txt)
    if best.s("goalAssists"):
        reasons.append(_plural(best.s("goalAssists"), "assist"))
    if best.position == "G":
        if best.s("saves"):
            reasons.append(_plural(best.s("saves"), "save"))
        if match.opponent(best.team_id).score == 0:
            reasons.append("Clean sheet")
    if best.s("shotsOnTarget") >= 2 and len(reasons) < 3:
        reasons.append(f"{best.s('shotsOnTarget')} shots on target")
    if not reasons:
        reasons.append("Top performer by our match model")
    return MVP(player=best, points=points(match, best), reasons=reasons[:3],
               winner_minute=win_goal.minute if win_goal and win_goal.scorer == best.name else "")
