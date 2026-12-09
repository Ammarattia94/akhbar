"""Turns the FPL analysis into clear calls: BUY or SELL, each backed by the official numbers.

Every call comes from analysis.py (form, xGI per 90, minutes, availability, fixture
difficulty, transfers), never from opinion alone. The written "take" only explains the
numbers that made the call.
"""
from __future__ import annotations

from ..timefmt import local_time

from dataclasses import dataclass, field

from .analysis import Analysis, Player

THEME_TITLES = {
    "transfers": "BUY & SELL",
    "differentials": "DIFFERENTIALS",
    "fixtures": "FIXTURE SWING",
    "price_watch": "PRICE WATCH",
}


@dataclass
class Card:
    verdict: str            # "BUY" or "SELL"
    tag: str                # label beside the verdict, e.g. "TOP PICK", "INJURY DOUBT"
    player: Player
    reason: str = ""        # SELL: the concrete reason; BUY: ""
    facts: list[str] = field(default_factory=list)  # chips straight from the numbers
    take: str = ""          # our view, written from the same numbers


@dataclass
class Move:
    sell: Player
    buy: Player
    gain: float             # projected points gained over the horizon
    cost: float             # buy price - sell price (£m)
    take: str = ""


@dataclass
class Plan:
    theme: str
    gw: int
    gw_range: str
    deadline: str
    title: str
    buys: list[Card]
    sells: list[Card]
    move: Move | None

    @property
    def cards(self) -> list[Card]:
        return self.buys + self.sells

    def player_ids(self) -> list[int]:
        return [c.player.id for c in self.cards]


def _fresh(players: list[Player], n: int, exclude: set[int]) -> list[Player]:
    """First n players, preferring ones not featured in recent posts."""
    out = [p for p in players if p.id not in exclude][:n]
    if len(out) < n:
        out += [p for p in players if p.id in exclude and p not in out][: n - len(out)]
    return out


def _easy(p: Player) -> int:
    return sum(1 for f in p.fixtures if f.difficulty <= 2)


def _hard(p: Player) -> int:
    return sum(1 for f in p.fixtures if f.difficulty >= 4)


def _buy_facts(p: Player, tag: str) -> list[str]:
    facts = [f"Form {p.form:.1f}"]
    facts.append(f"{p.xgi90:.2f} xGI per 90" if p.pos != "GKP" and p.xgi90 > 0 else f"{p.ppg:.1f} pts per game")
    if tag == "DIFFERENTIAL":
        facts.insert(0, f"Only {p.ownership:.1f}% owned")
    elif tag == "PRICE RISE":
        facts.insert(0, f"+{p.net_transfers:,} transfers in")
    elif _easy(p) >= 2:
        facts.append(f"{_easy(p)} easy fixtures in {len(p.fixtures)}")
    else:
        facts.append(f"{p.ownership:.1f}% owned")
    return facts[:3]


def _sell_facts(p: Player, reason: str) -> list[str]:
    facts = [reason if len(reason) <= 46 else reason[:45].rstrip() + "…"]
    if _hard(p) >= 2 and "fixture" not in reason.lower():
        facts.append(f"{_hard(p)} tough fixtures in {len(p.fixtures)}")
    if "form" not in reason.lower():
        facts.append(f"Form {p.form:.1f}")
    if p.net_transfers < -20_000 and "transfers" not in reason.lower():
        facts.append(f"{abs(p.net_transfers):,} transfers out")
    return facts[:3]


def _sell_tag(p: Player, reason: str) -> str:
    r = reason.lower()
    if not p.available:
        return "INJURY DOUBT" if p.status in ("d", "i") else "UNAVAILABLE"
    if "fixture" in r:
        return "TOUGH FIXTURES"
    if "form" in r:
        return "FORM DROP"
    if "transfers out" in r:
        return "PRICE DROP"
    return "MOVE ON"


def _move(a: Analysis, sells: list[Card], buys: list[Card], min_minutes: int, bank: float = 1.0) -> Move | None:
    """Best same-position swap for the first SELL, at most £bank more expensive."""
    if not sells:
        return None
    out = sells[0].player
    pool = [p for p in a.eligible(min_minutes)
            if p.available and p.pos == out.pos and p.id != out.id and p.price <= out.price + bank]
    if not pool:
        return None
    preferred = [c.player for c in buys if c.player in pool]
    best = preferred[0] if preferred else max(pool, key=lambda p: p.projected)
    gain = round(best.projected - out.projected, 1)
    if gain <= 0:
        return None
    return Move(sell=out, buy=best, gain=gain, cost=round(best.price - out.price, 1))


def plan(a: Analysis, theme: str, fpl_cfg: dict, exclude: set[int] | None = None,
         n_buy: int = 3, n_sell: int = 2) -> Plan:
    exclude = exclude or set()
    mm = int(fpl_cfg.get("min_minutes", 270))
    gw_range = f"GW{a.horizon[0]}–{a.horizon[-1]}" if len(a.horizon) > 1 else f"GW{a.gw}"
    deadline = local_time(a.deadline, fpl_cfg)
    sell_pairs = a.sell(mm, n=n_sell + 6)

    if theme == "differentials":
        buy_tag = "DIFFERENTIAL"
        buy_players = a.differentials(mm, float(fpl_cfg.get("differential_max_ownership", 10)), n=n_buy + 6)
    elif theme == "fixtures":
        buy_tag = "EASY FIXTURES"
        ranking = a.fixture_ranking()
        best_teams = {t for t, _, _ in ranking[:5]}
        worst_teams = {t for t, _, _ in ranking[-5:]}
        buy_players = sorted([p for p in a.eligible(mm) if p.team in best_teams and p.available],
                             key=lambda p: p.projected, reverse=True)
        worst = sorted([p for p in a.eligible(mm) if p.team in worst_teams and p.ownership >= 5],
                       key=lambda p: p.ownership, reverse=True)
        sell_pairs = [(p, "Tough run of fixtures") for p in worst] or sell_pairs
    elif theme == "price_watch":
        buy_tag = "PRICE RISE"
        risers, fallers = a.price_watch(n=20)
        buy_players = [p for p in risers if p.available and p.minutes >= mm and p.net_transfers > 0]
        sell_pairs = [(p, f"{abs(p.net_transfers):,} net transfers out") for p in fallers
                      if p.ownership >= 5 and p.net_transfers < 0] or sell_pairs
    else:
        theme, buy_tag = "transfers", "TOP PICK"
        buy_players = a.transfers_in(mm, n=n_buy + 6)

    buys = [Card("BUY", buy_tag, p, facts=_buy_facts(p, buy_tag)) for p in _fresh(buy_players, n_buy, exclude)]
    reasons = {p.id: r for p, r in sell_pairs}
    chosen = _fresh([p for p, _ in sell_pairs], n_sell, exclude)
    sells = [Card("SELL", _sell_tag(p, reasons[p.id]), p, reason=reasons[p.id], facts=_sell_facts(p, reasons[p.id]))
             for p in chosen]
    title = f"GW{a.gw} {THEME_TITLES[theme]}" if theme != "fixtures" else f"{THEME_TITLES[theme]} {gw_range}"
    return Plan(theme=theme, gw=a.gw, gw_range=gw_range, deadline=deadline, title=title,
                buys=buys, sells=sells, move=_move(a, sells, buys, mm))


def writer_data(p: Plan) -> dict:
    """Plain data for the caption writer: only what the slides show."""
    def card(c: Card) -> dict:
        pl = c.player
        return {
            "verdict": c.verdict, "tag": c.tag, "name": pl.name, "team": pl.team, "position": pl.pos,
            "price": f"£{pl.price:.1f}m", "form": f"{pl.form:.1f}", "points_per_game": f"{pl.ppg:.1f}",
            "xgi_per_90": f"{pl.xgi90:.2f}", "ownership": f"{pl.ownership:.1f}%",
            "projected": f"{pl.projected:.1f}", "net_transfers": f"{pl.net_transfers:+,}",
            "fixtures": [f"{f.label} FDR {f.difficulty}" for f in pl.fixtures[:4]],
            "news": pl.news, "reason": c.reason, "facts": c.facts,
        }

    move = None
    if p.move:
        m = p.move
        move = {"sell": m.sell.name, "buy": m.buy.name, "gain": f"+{m.gain:.1f}",
                "price_change": f"{m.cost:+.1f}m", "sell_projected": f"{m.sell.projected:.1f}",
                "buy_projected": f"{m.buy.projected:.1f}"}
    return {"title": p.title, "gameweeks": p.gw_range, "deadline": p.deadline,
            "cards": [card(c) for c in p.cards], "move": move}
