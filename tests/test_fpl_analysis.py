from datetime import timedelta

from akhbar.fpl.analysis import analyse, build_slides, choose_theme, ease
from conftest import NOW

CFG = {"min_minutes": 270, "differential_max_ownership": 10.0, "deadline_window_hours": 48,
       "rotate_themes": ["fixtures", "differentials", "price_watch"]}


def test_ease_scale():
    assert ease(2) > ease(3) > ease(4)
    assert ease(3) == 1.0


def test_next_gameweek_and_horizon(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    assert a.gw == 15
    assert a.horizon == [15, 16, 17, 18]


def test_no_upcoming_gameweek(bootstrap, fixtures):
    for e in bootstrap["events"]:
        e["finished"] = True
    assert analyse(bootstrap, fixtures, 4, NOW) is None


def test_easy_fixtures_beat_hard_fixtures(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    p = {x.name: x for x in a.players}
    assert p["Striker"].projected > p["HardStriker"].projected
    assert p["Injured"].projected == 0


def test_transfers_in_skips_injured_and_low_minutes(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    names = [x.name for x in a.transfers_in(270)]
    assert names[0] == "Striker"
    assert "Injured" not in names
    assert "Bencher" not in names


def test_sell_flags_injured_popular_player_first(bootstrap, fixtures):
    # ten better forwards on the easy team, so HardStriker is outside the top 10 at his position
    from conftest import _el
    bootstrap["elements"] += [_el(100 + i, f"Fwd{i}", 1, 4, 60, 1.0, 6.0, 5.0, 0.5, 1000) for i in range(10)]
    a = analyse(bootstrap, fixtures, 4, NOW)
    sells = a.sell(270)
    assert sells[0][0].name == "Injured"
    assert "Hamstring" in sells[0][1]
    assert "HardStriker" in [p.name for p, _ in sells]  # tough fixtures


def test_differentials_under_ownership_cap(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    diffs = a.differentials(270, 10.0)
    assert diffs and all(p.ownership < 10.0 for p in diffs)


def test_fixture_ranking_and_blanks(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    ranking = a.fixture_ranking()
    assert ranking[0][0] == "EAS"
    assert ranking[-1][0] == "HRD"


def test_price_watch(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    risers, fallers = a.price_watch()
    assert risers[0].name == "Keeper"
    assert fallers[0].name == "Falling"


def test_theme_transfers_near_deadline(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    assert choose_theme(a, CFG, a.deadline - timedelta(hours=10)) == "transfers"
    far = a.deadline - timedelta(hours=100)
    assert choose_theme(a, CFG, far) in CFG["rotate_themes"]


def test_build_slides_every_theme(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    for theme in ("transfers", "fixtures", "differentials", "price_watch"):
        s = build_slides(a, theme, CFG)
        assert s["cover"]["title"]
        assert 2 <= len(s["slides"]) + 1 <= 10  # Instagram carousel limits
        for slide in s["slides"]:
            assert slide["type"] in ("players", "fixtures")
