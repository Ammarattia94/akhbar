from datetime import datetime, timezone

import pytest

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def offline_fpl():
    """Photos look players up in FPL first: tests start with an empty FPL in memory, never the real site.
    A test that needs FPL data puts its own in fpl_mvp._cache (or clears it and mocks the HTTP)."""
    from akhbar.matches import fpl_mvp

    fpl_mvp._cache.update(boot={"teams": [], "elements": []}, fixtures=[])
    yield
    fpl_mvp.clear_cache()


def _el(id, name, team, pos, cost, own, form, ppg, xgi90, minutes, status="a", chance=None, news="", t_in=0, t_out=0):
    return {
        "id": id, "web_name": name, "team": team, "element_type": pos, "now_cost": cost,
        "selected_by_percent": str(own), "form": str(form), "points_per_game": str(ppg),
        "expected_goal_involvements_per_90": str(xgi90), "minutes": minutes, "status": status,
        "chance_of_playing_next_round": chance, "news": news,
        "transfers_in_event": t_in, "transfers_out_event": t_out, "cost_change_event": 0,
        "removed": False, "can_select": True,
    }


@pytest.fixture
def bootstrap():
    events = [
        {"id": gw, "deadline_time": f"2026-12-{gw - 5:02d}T11:00:00Z", "finished": gw < 14, "is_next": gw == 14}
        for gw in range(10, 20)
    ]
    # GW14 deadline 2026-12-09T11:00 is in the past relative to NOW -> GW15 (deadline 12-10 11:00) is next
    teams = [
        {"id": 1, "short_name": "EAS", "name": "Easy FC"},
        {"id": 2, "short_name": "HRD", "name": "Hard FC"},
        {"id": 3, "short_name": "MID", "name": "Middle FC"},
        {"id": 4, "short_name": "OTH", "name": "Other FC"},
    ]
    elements = [
        _el(1, "Striker", 1, 4, 90, 45.0, 8.0, 7.0, 0.9, 1100),
        _el(2, "Winger", 1, 3, 75, 6.0, 7.0, 6.0, 0.7, 1050),
        _el(3, "HardStriker", 2, 4, 85, 30.0, 4.0, 5.0, 0.6, 1100),
        _el(4, "Injured", 3, 3, 100, 60.0, 6.0, 6.5, 0.8, 1000, status="i", chance=0, news="Hamstring injury"),
        _el(5, "Bencher", 3, 2, 45, 2.0, 1.0, 1.0, 0.0, 100),
        _el(6, "Defender", 1, 2, 55, 8.0, 5.0, 4.5, 0.2, 1170),
        _el(7, "Keeper", 4, 1, 50, 20.0, 4.0, 4.0, 0.0, 1170, t_in=80_000),
        _el(8, "Falling", 4, 3, 70, 25.0, 1.5, 5.0, 0.3, 900, t_out=120_000),
    ]
    return {"events": events, "teams": teams, "elements": elements}


@pytest.fixture
def fixtures():
    out = []
    fid = 1
    for gw in range(15, 19):
        # EAS always plays at home vs weak opposition; HRD always faces the hardest
        out.append({"id": fid, "event": gw, "team_h": 1, "team_a": 4, "team_h_difficulty": 2, "team_a_difficulty": 4,
                    "kickoff_time": f"2026-12-{gw:02d}T15:00:00Z"})
        out.append({"id": fid + 1, "event": gw, "team_h": 2, "team_a": 3, "team_h_difficulty": 5, "team_a_difficulty": 3,
                    "kickoff_time": f"2026-12-{gw:02d}T15:00:00Z"})
        fid += 2
    return out


@pytest.fixture(autouse=True)
def _no_real_claude(monkeypatch):
    """Tests never call the real Claude CLI (captions use templates; kit checks fall back to dates)."""
    monkeypatch.setenv("AKHBAR_NO_AI", "1")
