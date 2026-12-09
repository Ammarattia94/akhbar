from datetime import datetime, timezone

import httpx
import pytest
import respx

from akhbar.fpl.analysis import analyse
from akhbar.fpl.picks import plan, writer_data
from akhbar.matches import fpl_mvp, mvp, pipeline, teamnames
from akhbar.matches.espn import parse_summary
from akhbar.matches.post import scorer_lines, stat_rows
from akhbar.publish.instagram import Instagram
from akhbar.state import apply_update, empty_state
from akhbar.templates_text import fpl_cards, match as match_caption
from conftest import NOW


def _player(pid, name, team, pos, stats, starter=True, jersey="9"):
    return {"athlete": {"id": pid, "displayName": name}, "jersey": jersey, "starter": starter,
            "position": {"abbreviation": pos},
            "stats": [{"name": k, "value": v} for k, v in {"appearances": 1, **stats}.items()]}


def summary():
    def stats(poss, shots, on, corners, acc, passes, saves, fouls, yellows):
        vals = {"possessionPct": poss, "totalShots": shots, "shotsOnTarget": on, "wonCorners": corners,
                "accuratePasses": acc, "totalPasses": passes, "saves": saves, "foulsCommitted": fouls,
                "yellowCards": yellows, "redCards": 0}
        return [{"name": k, "displayValue": str(v)} for k, v in vals.items()]

    return {
        "header": {"id": "777", "competitions": [{
            "date": "2026-12-06T15:00Z",
            "competitors": [
                {"homeAway": "home", "score": "2", "winner": True,
                 "team": {"id": "1", "displayName": "Manchester United", "abbreviation": "MAN", "color": "da020e"}},
                {"homeAway": "away", "score": "1", "winner": False,
                 "team": {"id": "2", "displayName": "Tottenham Hotspur", "abbreviation": "TOT", "color": "ffffff"}},
            ]}]},
        "gameInfo": {"venue": {"fullName": "Old Trafford"}},
        "keyEvents": [
            {"type": {"text": "Goal"}, "clock": {"displayValue": "10'"}, "team": {"id": "1"},
             "participants": [{"athlete": {"displayName": "Bruno Fernandes"}}, {"athlete": {"displayName": "Amad"}}]},
            {"type": {"text": "Goal"}, "clock": {"displayValue": "50'"}, "team": {"id": "2"},
             "participants": [{"athlete": {"displayName": "Dominic Solanke"}}]},
            {"type": {"text": "Penalty - Scored"}, "clock": {"displayValue": "80'"}, "team": {"id": "1"},
             "participants": [{"athlete": {"displayName": "Bruno Fernandes"}}]},
            {"type": {"text": "Yellow Card"}, "clock": {"displayValue": "85'"}, "team": {"id": "2"}, "participants": []},
        ],
        "rosters": [
            {"team": {"id": "1"}, "roster": [
                _player(10, "Bruno Fernandes", "1", "M", {"totalGoals": 2, "shotsOnTarget": 3, "totalShots": 4}, jersey="8"),
                _player(11, "Amad", "1", "F", {"goalAssists": 1}),
                _player(12, "Unused Sub", "1", "D", {"appearances": 0}, starter=False),
            ]},
            {"team": {"id": "2"}, "roster": [
                _player(20, "Dominic Solanke", "2", "F", {"totalGoals": 1, "shotsOnTarget": 1}),
                _player(21, "Guglielmo Vicario", "2", "G", {"saves": 4}, jersey="1"),
            ]},
        ],
        "boxscore": {"teams": [
            {"team": {"id": "1"}, "statistics": stats(57.5, 14, 6, 5, 450, 500, 2, 10, 1)},
            {"team": {"id": "2"}, "statistics": stats(42.5, 8, 3, 2, 300, 380, 4, 12, 3)},
        ]},
    }


def test_team_names_across_sources():
    assert teamnames.score("Man Utd", "Manchester United") == 100
    assert teamnames.score("Spurs", "Tottenham Hotspur") == 100
    assert teamnames.score("Nott'm Forest", "Nottingham Forest") == 100
    assert teamnames.score("Bournemouth", "AFC Bournemouth") == 100
    clubs = {"a": "Manchester City", "b": "Manchester United", "c": "Wolverhampton Wanderers"}
    assert teamnames.best("Man Utd", clubs) == "b"
    assert teamnames.best("Man City", clubs) == "a"
    assert teamnames.best("Wolves", clubs) == "c"


def test_parse_summary_goals_players_and_stats():
    m = parse_summary("eng.1", summary())
    assert (m.home.name, m.home.score, m.away.score) == ("Manchester United", 2, 1)
    assert [g.kind for g in m.goals] == ["goal", "goal", "penalty"]
    assert m.goals[0].assist == "Amad"
    assert "Unused Sub" not in [p.name for p in m.players]
    assert m.team_stats["1"]["possessionPct"] == "57.5"
    assert scorer_lines(m) == ("Fernandes 10', 80' pen", "Solanke 50'")


def test_stat_rows_fit_the_slide():
    rows = stat_rows(parse_summary("eng.1", summary()))
    labels = [r["label"] for r in rows]
    assert labels[0] == "Possession" and len(rows) <= 8
    poss = rows[0]
    assert (poss["home"], poss["away"], poss["lead"]) == ("58%", "42%", "home")
    shots = rows[1]
    assert shots["share"] == pytest.approx(63.6, abs=0.1)
    assert next(r for r in rows if r["label"] == "Pass accuracy")["home"] == "90%"


def test_stats_model_mvp_and_reasons():
    m = parse_summary("esp.1", summary())
    best = mvp.pick(m)
    assert best.player.name == "Bruno Fernandes" and best.source == "model"
    assert best.reasons[0] == "Scored the winner (80')"
    assert "2 goals (1 pen)" in best.reasons


def _fpl_data(finished=True):
    boot = {
        "teams": [{"id": 1, "name": "Man Utd", "short_name": "MUN"}, {"id": 2, "name": "Spurs", "short_name": "TOT"}],
        "elements": [
            {"id": 100, "first_name": "Bruno", "second_name": "Borges Fernandes", "web_name": "B.Fernandes",
             "team": 1, "element_type": 3},
            {"id": 200, "first_name": "Guglielmo", "second_name": "Vicario", "web_name": "Vicario",
             "team": 2, "element_type": 1},
        ],
    }
    fixtures = [{
        "id": 55, "kickoff_time": "2026-12-06T15:00:00Z", "team_h": 1, "team_a": 2, "finished": finished,
        "stats": [
            {"identifier": "goals_scored", "h": [{"element": 100, "value": 2}], "a": []},
            {"identifier": "saves", "h": [], "a": [{"element": 200, "value": 4}]},
            {"identifier": "bps", "h": [{"element": 100, "value": 41}], "a": [{"element": 200, "value": 25}]},
        ],
    }]
    return boot, fixtures


@pytest.fixture
def fpl_cache():
    fpl_mvp.clear_cache()
    yield fpl_mvp._cache
    fpl_mvp.clear_cache()


def test_premier_league_mvp_is_top_fpl_bps(fpl_cache):
    fpl_cache["boot"], fpl_cache["fixtures"] = _fpl_data()
    m = parse_summary("eng.1", summary())
    assert fpl_mvp.status(m) == "ready"
    best = pipeline.choose_mvp(m)
    assert best.source == "fpl" and best.player.name == "Bruno Fernandes"  # matched to ESPN's name
    assert best.reasons[-1] == "Top FPL bonus score (41 BPS)"
    assert "2 goals (1 pen)" in best.reasons


def test_premier_league_waits_for_fpl_confirmation(fpl_cache):
    fpl_cache["boot"], fpl_cache["fixtures"] = _fpl_data(finished=False)
    m = parse_summary("eng.1", summary())
    assert fpl_mvp.status(m) == "waiting"
    with pytest.raises(fpl_mvp.NotReady):
        pipeline.choose_mvp(m)


def test_failed_builds_are_given_up_after_three_tries():
    state = empty_state()
    for _ in range(pipeline.MAX_TRIES):
        assert "eng.1:777" not in pipeline.finished_keys(state)
        pipeline.record_failure(state, "eng.1:777", "boom", "2026-12-06T18:00:00Z")
    assert "eng.1:777" in pipeline.finished_keys(state)


def test_posting_replaces_an_earlier_failure():
    state = empty_state()
    pipeline.record_failure(state, "esp.1:5", "boom", "t0")
    apply_update(state, {"matches": [{"id": "esp.1:5", "status": "posted", "title": "A 1-0 B"}]},
                 {"slot": "La Liga", "media_id": "1", "at": "t1"})
    assert state["matches"] == [{"id": "esp.1:5", "status": "posted", "title": "A 1-0 B", "at": "t1"}]
    assert "esp.1:5" in pipeline.finished_keys(state)


def test_hashtags_include_both_clubs():
    m = parse_summary("eng.1", summary())
    tags = pipeline.hashtags(m, {"hashtags": {"matches": {"eng.1": ["#PremierLeague"]}}})
    assert tags == ["#PremierLeague", "#ManchesterUnited", "#TottenhamHotspur"]


def test_match_caption_fallback_uses_only_facts():
    from akhbar.matches.post import facts

    m = parse_summary("esp.1", summary())
    text = match_caption(facts(m, mvp.pick(m)))
    assert text.startswith("Manchester United 2-1 Tottenham Hotspur | La Liga")
    assert "Bruno Fernandes" in text and "Possession 58% - 42%" in text


def test_fpl_plan_calls_come_from_the_numbers(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    p = plan(a, "transfers", {"min_minutes": 270})
    assert [c.verdict for c in p.cards] == ["BUY"] * len(p.buys) + ["SELL"] * len(p.sells)
    assert "Injured" not in [c.player.name for c in p.buys]
    assert p.sells[0].player.name == "Injured" and p.sells[0].tag == "INJURY DOUBT"
    data = writer_data(p)
    texts = fpl_cards(data)
    assert len(texts["takes"]) == len(p.cards)
    assert "BUY" in texts["caption"] and "SELL" in texts["caption"]


def test_fpl_plan_avoids_recent_players_when_it_can(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    first = plan(a, "transfers", {"min_minutes": 270}, n_buy=1)
    again = plan(a, "transfers", {"min_minutes": 270}, exclude={first.buys[0].player.id}, n_buy=1)
    assert again.buys[0].player.id != first.buys[0].player.id


def test_every_fpl_theme_builds(bootstrap, fixtures):
    a = analyse(bootstrap, fixtures, 4, NOW)
    for theme in ("transfers", "differentials", "fixtures", "price_watch"):
        p = plan(a, theme, {"min_minutes": 270, "differential_max_ownership": 10})
        assert p.title and p.buys, theme


@respx.mock
def test_story_publish_sequence():
    base = "https://graph.facebook.com"
    create = respx.post(f"{base}/42/media").mock(return_value=httpx.Response(200, json={"id": "c1"}))
    respx.get(f"{base}/c1").mock(return_value=httpx.Response(200, json={"status_code": "FINISHED"}))
    respx.post(f"{base}/42/media_publish").mock(return_value=httpx.Response(200, json={"id": "s1"}))
    ig = Instagram("42", "EAAtoken", poll_interval=0)
    assert ig.post_story("https://x/story.jpg") == "s1"
    assert b"media_type=STORIES" in create.calls[0].request.content


# ---- half time ---------------------------------------------------------------------------
def test_half_time_score_and_top_player_use_first_half_only():
    from akhbar.matches.post import first_half_goals, ht_score, top_of_half

    m = parse_summary("eng.1", summary())  # goals at 10', 50', 80'; no line scores
    assert [g.minute for g in first_half_goals(m)] == ["10'"]
    assert ht_score(m) == (1, 0)
    best = top_of_half(m)
    assert best is not None and not any(r.startswith("Scored the winner") for r in best.reasons)


def test_half_time_score_prefers_espn_line_scores():
    from akhbar.matches.post import ht_score

    data = summary()
    for c, ht in zip(data["header"]["competitions"][0]["competitors"], ("0", "0")):
        c["linescores"] = [{"displayValue": ht}]
    data["header"]["competitions"][0]["status"] = {"type": {"name": "STATUS_HALFTIME"}, "period": 1}
    m = parse_summary("eng.1", data)
    assert ht_score(m) == (0, 0) and m.status == "STATUS_HALFTIME"


def test_stats_layout_never_overlaps_the_footer():
    from akhbar.matches.post import stats_layout

    for scorer_rows in range(0, 5):
        lay = stats_layout(scorer_rows, 8)
        assert lay["rows_top"] >= lay["sticker"] + 150
        assert lay["rows_top"] + lay["n"] * 86 <= 1282


@respx.mock
def test_half_time_matches_are_found_on_the_scoreboard():
    from akhbar.matches import espn

    events = [
        {"id": "1", "status": {"type": {"name": "STATUS_HALFTIME", "state": "in"}, "period": 1, "displayClock": "45'"}},
        {"id": "2", "status": {"type": {"name": "STATUS_SECOND_HALF", "state": "in"}, "period": 2, "displayClock": "52'"}},
        {"id": "3", "status": {"type": {"name": "STATUS_SECOND_HALF", "state": "in"}, "period": 2, "displayClock": "75'"}},
        {"id": "4", "status": {"type": {"name": "STATUS_FIRST_HALF", "state": "in"}, "period": 1, "displayClock": "30'"}},
    ]
    respx.get(url__regex=r".*/scoreboard.*").mock(return_value=httpx.Response(200, json={"events": events}))
    ids = espn.halftime_event_ids(NOW, ["uefa.champions"], late_minutes=15)
    assert ids == [("uefa.champions", "1"), ("uefa.champions", "2")]


def test_half_time_posts_have_their_own_state_key():
    state = empty_state()
    apply_update(state, {"matches": [{"id": pipeline.ht_key("eng.1", "777"), "status": "posted"}]}, {"at": "x"})
    done = pipeline.finished_keys(state)
    assert "ht:eng.1:777" in done and pipeline.key("eng.1", "777") not in done


@respx.mock
def test_photo_needs_the_current_club_even_when_the_surname_matches():
    from akhbar.matches import headshots

    players = {"player": [{"strPlayer": "Álex Grimaldo", "strTeam": "Atlético Madrid",
                           "strCutout": "https://img.example/g.png"}]}
    respx.get(url__regex=r".*searchplayers.*").mock(return_value=httpx.Response(200, json=players))
    respx.get("https://img.example/g.png").mock(
        return_value=httpx.Response(200, content=b"x" * 3000, headers={"content-type": "image/png", "last-modified": _http_date(0)}))
    assert headshots.sportsdb("Alejandro Grimaldo", "Atlético Madrid") is not None
    assert headshots.sportsdb("Alejandro Grimaldo", "Bayer Leverkusen") is None


# ---- today's matches --------------------------------------------------------------------
def test_todays_matches_post_once_a_day_after_nine_cairo_time():
    from akhbar.matches import fixtures

    cfg = {"display": {"timezone": "Africa/Cairo", "label": "Cairo time"}, "fixtures": {"post_after_local": "09:00"}}
    state = empty_state()
    assert not fixtures.due(cfg, state, datetime(2026, 12, 13, 6, 30, tzinfo=timezone.utc))  # 08:30 Cairo
    assert fixtures.due(cfg, state, datetime(2026, 12, 13, 7, 5, tzinfo=timezone.utc))      # 09:05 Cairo
    state["fixtures"].append({"date": "2026-12-13"})
    assert not fixtures.due(cfg, state, datetime(2026, 12, 13, 20, 0, tzinfo=timezone.utc))
    # 22:30 UTC is already the 14th in Cairo, but only 00:30 there: too early
    assert not fixtures.due(cfg, state, datetime(2026, 12, 13, 22, 30, tzinfo=timezone.utc))


@respx.mock
def test_fixtures_are_the_days_games_in_cairo_time():
    from zoneinfo import ZoneInfo

    from akhbar.matches import espn

    def ev(eid, date, status="STATUS_SCHEDULED"):
        team = lambda i, side: {"homeAway": side, "team": {"id": i, "displayName": f"Team {i}", "abbreviation": f"T{i}"}}
        return {"id": eid, "date": date, "status": {"type": {"name": status}},
                "competitions": [{"competitors": [team("1", "home"), team("2", "away")]}]}

    events = [ev("a", "2026-12-13T20:00Z"), ev("b", "2026-12-13T22:30Z"), ev("c", "2026-12-13T14:00Z", "STATUS_POSTPONED")]
    respx.get(url__regex=r".*/scoreboard.*").mock(return_value=httpx.Response(200, json={"events": events}))
    games = espn.fixtures_on(datetime(2026, 12, 13).date(), ZoneInfo("Africa/Cairo"), ["eng.1"])
    assert [g.id for g in games] == ["a"]  # b is 00:30 on the 14th in Cairo; c is postponed


def _http_date(days_ago: int) -> str:
    from datetime import timedelta
    from email.utils import format_datetime

    return format_datetime(datetime.now(timezone.utc) - timedelta(days=days_ago), usegmt=True)


@respx.mock
def test_photo_from_before_this_season_is_refused():
    """A photo file older than 1 July may show the player's former club."""
    from akhbar.matches import headshots

    respx.get("https://img.example/new.png").mock(return_value=httpx.Response(
        200, content=b"x" * 3000, headers={"content-type": "image/png", "last-modified": _http_date(1)}))
    respx.get("https://img.example/old.png").mock(return_value=httpx.Response(
        200, content=b"x" * 3000, headers={"content-type": "image/png", "last-modified": _http_date(400)}))
    respx.get("https://img.example/nodate.png").mock(return_value=httpx.Response(
        200, content=b"x" * 3000, headers={"content-type": "image/png"}))
    assert headshots._get("https://img.example/new.png") is not None
    assert headshots._get("https://img.example/old.png") is None
    assert headshots._get("https://img.example/nodate.png") is None


def test_premier_league_photos_follow_the_season_automatically():
    from akhbar.matches import headshots

    urls = headshots.fpl_urls(123, datetime(2027, 8, 20, tzinfo=timezone.utc))
    assert "premierleague28/" in urls[0] and "premierleague27/" in urls[2]  # newest folder tried first
    assert headshots.season_start(datetime(2027, 1, 15, tzinfo=timezone.utc)).date().isoformat() == "2026-07-01"
    assert headshots.season_start(datetime(2027, 8, 1, tzinfo=timezone.utc)).date().isoformat() == "2027-07-01"


@respx.mock
def test_kit_check_decides_for_older_photos(monkeypatch):
    """An older photo is used only if Claude sees the current club's shirt; a 'no' always refuses."""
    from akhbar.matches import headshots
    import akhbar.writer as writer

    respx.get("https://img.example/p.png").mock(return_value=httpx.Response(
        200, content=b"x" * 3000, headers={"content-type": "image/png", "last-modified": _http_date(300)}))
    got = headshots._fetch("https://img.example/p.png")
    monkeypatch.setattr(writer, "check_kit", lambda *a, **k: "yes")
    assert headshots._kit_ok("https://img.example/p.png", got[0], got[1], "Lens")
    monkeypatch.setattr(writer, "check_kit", lambda *a, **k: "no")
    assert not headshots._kit_ok("https://img.example/p.png", got[0], got[1], "Lens")
    monkeypatch.setattr(writer, "check_kit", lambda *a, **k: "")  # Claude unavailable: dated last season -> refused
    assert not headshots._kit_ok("https://img.example/p.png", got[0], got[1], "Lens")


def test_mvp_tie_goes_to_the_winning_team():
    """Dortmund 2-1 Inter: Dimarco (Inter) tied Guirassy on points but must not win the tie."""
    data = summary()
    data["rosters"] = [
        {"team": {"id": "1"}, "roster": [_player(30, "Serhou Guirassy", "1", "F", {"totalGoals": 1, "shotsOnTarget": 1})]},
        {"team": {"id": "2"}, "roster": [_player(31, "Federico Dimarco", "2", "D", {"totalGoals": 1, "shotsOnTarget": 3})]},
    ]
    m = parse_summary("uefa.champions", data)
    m.home.winner, m.away.winner = True, False
    # Guirassy 4 + 0.5 + 1 (winner) = 5.5; Dimarco 4 + 1.5 = 5.5
    assert mvp.points(m, m.players[0]) == mvp.points(m, m.players[1])
    assert mvp.pick(m).player.name == "Serhou Guirassy"
