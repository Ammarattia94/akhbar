"""Turns raw FPL data into transfer recommendations.

The model is deliberately simple and explainable:

    projected points = per-match rate x minutes share x availability x fixture ease (summed over the horizon)

  per-match rate   0.5 x form + 0.3 x points-per-game + xGI/90 x position weight
  minutes share    minutes played / minutes available this season (capped at 1)
  availability     chance of playing next round (100% if no news)
  fixture ease     per fixture: FDR 1 -> 1.67, 2 -> 1.33, 3 -> 1.0, 4 -> 0.67, 5 -> 0.33
                   (double gameweeks count twice, blanks count zero)
"""
from __future__ import annotations

from ..timefmt import local_time

from dataclasses import dataclass, field
from datetime import datetime, timezone

POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
XGI_WEIGHT = {1: 0.0, 2: 3.0, 3: 3.5, 4: 3.0}
UNAVAILABLE = {"i", "s", "u", "n"}  # injured, suspended, unavailable, not in squad


def ease(difficulty: int) -> float:
    return round((6 - difficulty) / 3, 2)


def _f(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


@dataclass
class Fixture:
    gw: int
    opponent: str
    home: bool
    difficulty: int

    @property
    def label(self) -> str:
        return f"{self.opponent} ({'H' if self.home else 'A'})"


@dataclass
class Player:
    id: int
    name: str
    team: str
    team_id: int
    pos: str
    price: float
    ownership: float
    form: float
    ppg: float
    xgi90: float
    minutes: int
    availability: float
    status: str
    news: str
    net_transfers: int
    price_change: float
    projected: float = 0.0
    fixture_ease: float = 0.0
    fixtures: list[Fixture] = field(default_factory=list)
    full_name: str = ""
    code: int = 0  # FPL photo code

    @property
    def available(self) -> bool:
        return self.status not in UNAVAILABLE and self.availability >= 0.75

    @property
    def value(self) -> float:
        return self.projected / self.price if self.price else 0.0

    def as_row(self, stat_label: str, stat: str, note: str = "", tone: str = "neutral") -> dict:
        return {
            "name": self.name,
            "team": self.team,
            "pos": self.pos,
            "price": f"£{self.price:.1f}m",
            "ownership": f"{self.ownership:.1f}%",
            "stat_label": stat_label,
            "stat": stat,
            "note": note,
            "tone": tone,
            "fixtures": " · ".join(f.label for f in self.fixtures[:4]),
        }


@dataclass
class Analysis:
    gw: int
    deadline: datetime
    horizon: list[int]
    players: list[Player]
    team_fixtures: dict[str, list[Fixture]]

    # ---- recommendation lists ----------------------------------------------------------
    def eligible(self, min_minutes: int) -> list[Player]:
        return [p for p in self.players if p.minutes >= min_minutes]

    def transfers_in(self, min_minutes: int, n: int = 5) -> list[Player]:
        caps = {"GKP": 1, "DEF": 2, "MID": 2, "FWD": 2}
        picks: list[Player] = []
        for p in sorted(self.eligible(min_minutes), key=lambda p: p.projected, reverse=True):
            if not p.available or caps[p.pos] == 0:
                continue
            caps[p.pos] -= 1
            picks.append(p)
            if len(picks) == n:
                break
        return picks

    def sell(self, min_minutes: int, n: int = 5) -> list[tuple[Player, str]]:
        """Popular players (>=5% owned) with a concrete reason to move them on."""
        by_pos: dict[str, list[float]] = {}
        for p in self.eligible(min_minutes):
            by_pos.setdefault(p.pos, []).append(p.projected)
        top_pos = {pos: sorted(v, reverse=True)[min(9, len(v) - 1)] for pos, v in by_pos.items()}

        out: list[tuple[float, Player, str]] = []
        for p in self.players:
            if p.ownership < 5.0 or p.minutes < min_minutes:
                continue
            reason, weight = "", 0.0
            if not p.available:
                reason, weight = (p.news or "Flagged as doubtful"), 3.0
            elif p.fixture_ease < 0.8 * len(self.horizon) and p.projected < top_pos.get(p.pos, 0):
                reason, weight = "Tough run of fixtures", 2.0
            elif p.form < 0.6 * p.ppg and p.ppg >= 3:
                reason, weight = f"Form dropped to {p.form:.1f} (season {p.ppg:.1f})", 1.5
            elif p.net_transfers < -50_000:
                reason, weight = f"{abs(p.net_transfers):,} net transfers out: price drop risk", 1.0
            if reason:
                out.append((weight * p.ownership, p, reason))
        out.sort(key=lambda t: t[0], reverse=True)
        return [(p, r) for _, p, r in out[:n]]

    def differentials(self, min_minutes: int, max_ownership: float, n: int = 5) -> list[Player]:
        pool = [p for p in self.eligible(min_minutes) if p.available and p.ownership < max_ownership]
        return sorted(pool, key=lambda p: p.projected, reverse=True)[:n]

    def fixture_ranking(self) -> list[tuple[str, float, list[Fixture]]]:
        rows = []
        for team, fx in self.team_fixtures.items():
            rows.append((team, round(sum(ease(f.difficulty) for f in fx), 2), fx))
        rows.sort(key=lambda r: r[1], reverse=True)
        return rows

    def price_watch(self, n: int = 5) -> tuple[list[Player], list[Player]]:
        movers = [p for p in self.players if p.minutes > 0 or p.ownership >= 1]
        risers = sorted(movers, key=lambda p: p.net_transfers, reverse=True)[:n]
        fallers = sorted(movers, key=lambda p: p.net_transfers)[:n]
        return risers, fallers


def analyse(bootstrap: dict, fixtures: list, horizon_gws: int = 4, now: datetime | None = None) -> Analysis | None:
    """Build the analysis for the next gameweek. Returns None when no gameweek is coming up."""
    now = now or datetime.now(timezone.utc)
    upcoming = [
        e for e in bootstrap["events"] if not e.get("finished") and e.get("deadline_time") and parse_time(e["deadline_time"]) > now
    ]
    if not upcoming:
        return None
    nxt = min(upcoming, key=lambda e: e["id"])
    gw = nxt["id"]
    max_gw = max(e["id"] for e in bootstrap["events"])
    horizon = [g for g in range(gw, gw + horizon_gws) if g <= max_gw]

    teams = {t["id"]: t["short_name"] for t in bootstrap["teams"]}
    team_fx: dict[int, list[Fixture]] = {tid: [] for tid in teams}
    for fx in sorted(fixtures, key=lambda f: (f.get("event") or 0, f.get("kickoff_time") or "")):
        if fx.get("event") not in horizon:
            continue
        h, a = fx["team_h"], fx["team_a"]
        team_fx[h].append(Fixture(fx["event"], teams[a], True, fx["team_h_difficulty"]))
        team_fx[a].append(Fixture(fx["event"], teams[h], False, fx["team_a_difficulty"]))

    finished_gws = sum(1 for e in bootstrap["events"] if e.get("finished"))
    max_minutes = max(finished_gws, 1) * 90

    players: list[Player] = []
    for e in bootstrap["elements"]:
        if e.get("removed") or e.get("can_select") is False:
            continue
        chance = e.get("chance_of_playing_next_round")
        availability = 1.0 if chance is None else chance / 100
        if e.get("status") in UNAVAILABLE and chance is None:
            availability = 0.0
        fx = team_fx.get(e["team"], [])
        p = Player(
            id=e["id"],
            name=e["web_name"],
            full_name=f"{e.get('first_name', '')} {e.get('second_name', '')}".strip(),
            code=int(e.get("code") or 0),
            team=teams[e["team"]],
            team_id=e["team"],
            pos=POS[e["element_type"]],
            price=e["now_cost"] / 10,
            ownership=_f(e.get("selected_by_percent")),
            form=_f(e.get("form")),
            ppg=_f(e.get("points_per_game")),
            xgi90=_f(e.get("expected_goal_involvements_per_90")),
            minutes=int(e.get("minutes") or 0),
            availability=availability,
            status=e.get("status", "a"),
            news=e.get("news") or "",
            net_transfers=int(e.get("transfers_in_event") or 0) - int(e.get("transfers_out_event") or 0),
            price_change=(e.get("cost_change_event") or 0) / 10,
            fixtures=fx,
        )
        rate = 0.5 * p.form + 0.3 * p.ppg + p.xgi90 * XGI_WEIGHT[e["element_type"]]
        minutes_share = min(p.minutes / max_minutes, 1.0)
        p.fixture_ease = sum(ease(f.difficulty) for f in fx)
        p.projected = round(rate * minutes_share * p.availability * p.fixture_ease, 1)
        players.append(p)

    return Analysis(
        gw=gw,
        deadline=parse_time(nxt["deadline_time"]),
        horizon=horizon,
        players=players,
        team_fixtures={teams[tid]: fx for tid, fx in team_fx.items()},
    )


def choose_theme(analysis: Analysis, fpl_cfg: dict, now: datetime) -> str:
    hours_left = (analysis.deadline - now).total_seconds() / 3600
    if hours_left <= float(fpl_cfg.get("deadline_window_hours", 48)):
        return "transfers"
    themes = fpl_cfg.get("rotate_themes") or ["fixtures", "differentials", "price_watch"]
    return themes[now.date().toordinal() % len(themes)]


def build_slides(analysis: Analysis, theme: str, fpl_cfg: dict) -> dict:
    """Everything the renderer and the caption writer need, as plain data."""
    mm = int(fpl_cfg.get("min_minutes", 270))
    gw = analysis.gw
    gw_range = f"GW{analysis.horizon[0]}–{analysis.horizon[-1]}" if len(analysis.horizon) > 1 else f"GW{gw}"
    proj_label = f"Proj. pts ({len(analysis.horizon)} GW)"
    deadline = local_time(analysis.deadline, fpl_cfg)

    def players_slide(title, subtitle, rows):
        return {"type": "players", "title": title, "subtitle": subtitle, "rows": rows}

    def fixtures_slide(title, subtitle, ranking):
        rows = [
            {"team": t, "score": f"{s:.1f}", "fixtures": [{"label": f.label, "difficulty": f.difficulty} for f in fx]}
            for t, s, fx in ranking
        ]
        return {"type": "fixtures", "title": title, "subtitle": subtitle, "rows": rows}

    ins = [p.as_row(proj_label, f"{p.projected:.1f}", f"{p.value:.2f} pts per £m", "good") for p in analysis.transfers_in(mm)]
    diffs = [
        p.as_row(proj_label, f"{p.projected:.1f}", f"Owned by {p.ownership:.1f}%", "good")
        for p in analysis.differentials(mm, float(fpl_cfg.get("differential_max_ownership", 10)))
    ]
    ranking = analysis.fixture_ranking()

    slides: list[dict]
    if theme == "transfers":
        outs = [p.as_row(proj_label, f"{p.projected:.1f}", reason, "bad") for p, reason in analysis.sell(mm)]
        cover = {"title": f"GW{gw} Transfer Targets", "subtitle": f"Deadline {deadline}"}
        slides = [
            players_slide("Transfers In", f"Best projected picks for {gw_range}", ins),
            players_slide("Consider Selling", "Popular players with a reason to move", outs),
            players_slide("Differentials", "Under-owned players with strong projections", diffs),
            fixtures_slide("Best Fixtures", f"Easiest runs {gw_range}", ranking[:6]),
        ]
    elif theme == "fixtures":
        best_teams = {t for t, _, _ in ranking[:5]}
        targets = sorted(
            [p for p in analysis.eligible(mm) if p.team in best_teams and p.available],
            key=lambda p: p.projected,
            reverse=True,
        )[:5]
        cover = {"title": f"Fixture Ticker {gw_range}", "subtitle": f"Next deadline {deadline}"}
        slides = [
            fixtures_slide("Best Fixtures", f"Easiest runs {gw_range}", ranking[:6]),
            fixtures_slide("Worst Fixtures", f"Toughest runs {gw_range}", list(reversed(ranking[-6:]))),
            players_slide(
                "Who To Target", "Top projected players from the best-fixture teams",
                [p.as_row(proj_label, f"{p.projected:.1f}", "", "good") for p in targets],
            ),
        ]
    elif theme == "differentials":
        cover = {"title": f"GW{gw} Differentials", "subtitle": f"Next deadline {deadline}"}
        slides = [
            players_slide("Differentials", "Under-owned players with strong projections", diffs),
            players_slide("Template Picks", f"Highest projected for {gw_range}", ins),
        ]
    elif theme == "price_watch":
        risers, fallers = analysis.price_watch()
        cover = {"title": "Price Change Watch", "subtitle": f"GW{gw} · deadline {deadline}"}
        slides = [
            players_slide("Likely Risers", "Most net transfers in this gameweek",
                          [p.as_row("Net in", f"+{p.net_transfers:,}", "", "good") for p in risers]),
            players_slide("Likely Fallers", "Most net transfers out this gameweek",
                          [p.as_row("Net out", f"{p.net_transfers:,}", "", "bad") for p in fallers]),
        ]
    else:
        raise ValueError(f"unknown FPL theme: {theme}")

    return {"theme": theme, "gw": gw, "gw_range": gw_range, "deadline": deadline, "cover": cover, "slides": slides}
