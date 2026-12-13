from datetime import datetime, timezone

import httpx
import pytest
import respx

from akhbar.fpl.analysis import analyse
from akhbar.fpl.picks import plan, writer_data
from akhbar.matches import espn, fpl_mvp, mvp, pipeline, teamnames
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
def test_story_publish_sequence(monkeypatch):
    monkeypatch.setattr("agency_gate.approve",lambda *a: "")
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


# ---- top scorers & assists ----------------------------------------------------------------
def _leader(id, name, value, short, team="Club"):
    return {"value": float(value), "shortDisplayValue": short,
            "athlete": {"id": str(id), "displayName": name,
                        "team": {"displayName": team, "color": "112233", "logos": [{"href": f"https://img.example/{team}.png"}]}}}


def _stats(goals, assists=()):
    return {"season": {"year": 2026, "displayName": "2026-27 English Premier League"},
            "stats": [{"name": "goalsLeaders", "leaders": list(goals)}, {"name": "assistsLeaders", "leaders": list(assists)}]}


def test_leaders_level_on_goals_share_a_rank_and_assists_break_the_tie():
    data = _stats([
        _leader(1, "Slow Starter", 7, "M: 14, G: 7: A: 0"),
        _leader(2, "Top Man", 12, "M: 14, G: 12: A: 1"),
        _leader(3, "Provider Too", 7, "M: 14, G: 7: A: 4"),
        _leader(4, "Sixth Man", 5, "M: 10, G: 5: A: 0"),
        _leader(5, "No Goals", 0, "M: 3, G: 0: A: 0"),
    ])
    board = espn.parse_leaders("eng.1", data)
    assert board.season == "2026/27" and board.league_name == "Premier League"
    assert [(p.name, p.rank) for p in board.scorers] == [
        ("Top Man", 1), ("Provider Too", 2), ("Slow Starter", 2), ("Sixth Man", 4)]
    assert (board.scorers[0].matches, board.scorers[0].assists, board.scorers[0].team) == (14, 1, "Club")
    assert board.assists == []


def test_leaders_slide_says_how_many_more_are_level_with_the_last_row():
    from akhbar.matches import leaders

    board = espn.parse_leaders("eng.1", _stats(
        [_leader(i, f"Player {i}", 9 if i == 1 else 6, "M: 10, G: 6: A: 0") for i in range(1, 8)]))
    shown, level = leaders.top(board.scorers, 5)
    assert len(shown) == 5 and level == 2
    assert leaders.top(board.scorers, 7) == (board.scorers, 0)


def test_leaders_post_is_due_once_on_its_weekday_after_the_time():
    from akhbar.matches import leaders

    cfg = {"display": {"timezone": "Africa/Cairo"}, "leaders": {"days": ["tue"], "post_after_local": "13:00"}}
    state = empty_state()
    tuesday = datetime(2026, 12, 15, 11, 5, tzinfo=timezone.utc)                              # 13:05 Cairo
    assert not leaders.due(cfg, state, datetime(2026, 12, 14, 11, 5, tzinfo=timezone.utc))    # Monday
    assert not leaders.due(cfg, state, datetime(2026, 12, 15, 10, 30, tzinfo=timezone.utc))   # 12:30 Cairo
    assert leaders.due(cfg, state, tuesday)
    assert not leaders.due({**cfg, "leaders": {"enabled": False}}, state, tuesday)
    apply_update(state, {"leaders": [{"date": "2026-12-15", "sig": {"eng.1": "abc"}}]}, {"at": "x"})
    assert not leaders.due(cfg, state, tuesday)
    assert leaders.last_signatures(state) == {"eng.1": "abc"}


def test_leaders_nothing_new_is_remembered_and_an_unreadable_espn_is_tried_again_after_an_hour():
    from datetime import timedelta

    from akhbar.matches import leaders

    cfg = {"display": {"timezone": "Africa/Cairo"}, "leaders": {"days": ["tue"]}}
    tuesday = datetime(2026, 12, 15, 11, 5, tzinfo=timezone.utc)
    state = empty_state()
    assert leaders.mark_checked(state, cfg, tuesday - timedelta(days=1), "x") == (False, False)  # not a posting day
    assert leaders.mark_checked(state, cfg, tuesday, leaders.NO_ESPN) == (True, False)
    assert not leaders.due(cfg, state, tuesday + timedelta(minutes=30))
    assert leaders.due(cfg, state, tuesday + timedelta(minutes=61))
    assert leaders.mark_checked(state, cfg, tuesday + timedelta(minutes=61), "no table has changed") == (True, False)
    assert not leaders.due(cfg, state, tuesday + timedelta(hours=5))
    assert [e.get("skipped") for e in state["leaders"]] == ["no table has changed"]


def test_leaders_build_leaves_out_a_competition_whose_tables_did_not_move(monkeypatch, tmp_path):
    from akhbar.matches import leaders

    tables = {
        "eng.1": espn.parse_leaders("eng.1", _stats([_leader(1, "Top Man", 12, "M: 14, G: 12: A: 1")])),
        "esp.1": espn.parse_leaders("esp.1", _stats([_leader(2, "Otro Mas", 9, "M: 15, G: 9: A: 2")],
                                                     [_leader(2, "Otro Mas", 2, "M: 15, G: 9: A: 2")])),
    }
    monkeypatch.setattr(espn, "league_leaders", lambda lg: tables.get(lg))
    cfg = {"display": {"timezone": "Africa/Cairo"}, "matches": {"leagues": ["eng.1", "esp.1"]}, "leaders": {"top": 5}}
    state = empty_state()
    now = datetime(2026, 12, 15, 11, 5, tzinfo=timezone.utc)

    state["leaders"].append({"date": "2026-12-08", "sig": {lg: leaders.signature(b, 5) for lg, b in tables.items()}})
    assert leaders.build(cfg, state, now, tmp_path, "run") == "no table has changed since the last post"

    monkeypatch.setattr(espn, "league_leaders", lambda lg: None)
    assert leaders.build(cfg, state, now, tmp_path, "run") == "ESPN could not be read"

    tables["esp.1"].scorers[0].value = 10   # he scored: only La Liga is new
    monkeypatch.setattr(espn, "league_leaders", lambda lg: tables.get(lg))
    assert leaders.signature(tables["esp.1"], 5) != state["leaders"][0]["sig"]["esp.1"]
    assert leaders.signature(tables["eng.1"], 5) == state["leaders"][0]["sig"]["eng.1"]
    text = leaders.caption([tables["esp.1"]])
    assert "LA LIGA 2026/27" in text and "⚽ Goals: Otro Mas 10" in text and "🎯 Assists: Otro Mas 2" in text


def test_leaders_post_is_never_built_without_the_leaders_photo(monkeypatch, tmp_path):
    from datetime import timedelta

    from akhbar.matches import clubsite, headshots, leaders

    board = espn.parse_leaders("eng.1", _stats([_leader(1, "Top Man", 12, "M: 14, G: 12: A: 1", team="Easy FC")]))
    monkeypatch.setattr(espn, "league_leaders", lambda lg: board)
    monkeypatch.setattr("akhbar.matches.post.logo_uri", lambda url, tries=3: "")
    for source in (headshots.espn, headshots.sportsdb, clubsite.photo):
        monkeypatch.setattr(source.__module__ + "." + source.__name__, lambda *a, **k: None)
    cfg = {"display": {"timezone": "Africa/Cairo"}, "matches": {"leagues": ["eng.1"]}, "leaders": {"days": ["tue"]},
           "brand": {"name": "Pitch Pulse", "handle": "@x"}}
    state = empty_state()
    now = datetime(2026, 12, 15, 11, 5, tzinfo=timezone.utc)

    reason = leaders.build(cfg, state, now, tmp_path, "run")
    assert reason == "no verified photo for Top Man (Easy FC)"
    assert not list(tmp_path.iterdir())                                         # nothing was drawn
    assert leaders.mark_checked(state, cfg, now, reason) == (True, True)         # remembered, Telegram told once
    assert "Top Man (Easy FC)" in leaders.waiting_message(reason, cfg)
    assert not leaders.due(cfg, state, now + timedelta(hours=2))
    assert leaders.due(cfg, state, now + timedelta(hours=3, minutes=1))          # looks again three hours later
    assert leaders.mark_checked(state, cfg, now + timedelta(hours=3, minutes=1), reason) == (True, False)


# ---- league table -------------------------------------------------------------------------
def _standing(rank, id, name, played, points, gd=0, zone=None):
    e = {"team": {"id": str(id), "displayName": name, "shortDisplayName": name.split()[0],
                  "logos": [{"href": f"https://img.example/{id}.png"}]},
         "stats": [{"name": "rank", "value": float(rank)}, {"name": "gamesPlayed", "value": float(played)},
                   {"name": "points", "value": float(points)}, {"name": "pointDifferential", "value": float(gd)},
                   {"name": "wins", "value": 1.0}, {"name": "ties", "value": 0.0}, {"name": "losses", "value": 0.0}]}
    if zone:
        e["note"] = {"description": zone, "color": "##B5E7CE"}
    return e


def _standings(entries):
    return {"name": "English Premier League", "children": [
        {"standings": {"season": 2026, "seasonDisplayName": "2026-27 English Premier League", "entries": entries}}]}


def _table():
    return espn.parse_table("eng.1", _standings([
        _standing(2, 20, "Second Town", 14, 27, 10, "Champions League"),
        _standing(1, 10, "First City", 14, 31, 12, "Champions League"),
        _standing(3, 30, "Third United", 14, 25, 6, "Europa League"),
        _standing(4, 40, "Fourth Rovers", 15, 22, 1),
        _standing(5, 50, "Fifth Albion", 14, 20, 0, "Europa League"),      # a stray mark in mid-table
        _standing(6, 60, "Sixth Wanderers", 14, 12, -9),
        _standing(7, 70, "Seventh Athletic", 14, 8, -20, "Relegation"),
    ]))


def test_table_is_read_in_order_with_zones_and_the_matchday_most_clubs_have_played():
    from akhbar.matches import tables

    t = _table()
    assert [r.short for r in t.rows] == ["First", "Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh"]
    assert (t.season, t.matchday, t.league_name) == ("2026/27", 14, "Premier League")
    assert [r.zone for r in t.rows] == ["Champions League", "Champions League", "Europa League", "", "", "", "Relegation"]
    tables.color_zones(t)
    assert [r.zone_color for r in t.rows] == ["#22d37f", "#22d37f", "#3d9bff", "", "", "", "#ff5570"]
    assert espn.parse_table("x", {"children": []}) is None                  # a cup: no single table


def test_table_arrows_show_places_gained_and_lost_since_our_last_table():
    from akhbar.matches import tables

    t = _table()
    tables.set_moves(t, None)
    assert all(r.move is None for r in t.rows)                               # first table: no arrows
    tables.set_moves(t, {"pos": {"10": 3, "20": 2, "30": 1, "40": 4, "60": 7, "70": 6}})
    assert [r.move for r in t.rows] == [2, 0, -2, 0, None, 1, -1]           # Fifth Albion was not in the old table
    text = tables.caption(t)
    assert "Premier League table after matchday 14" in text and "1. First City · 31 pts" in text
    assert "Relegation zone: Seventh Athletic (8)" in text
    assert "⬆️ First City up 2 to 1st" in text and "⬇️ Third United down 2 to 3rd" in text
    assert [len(c) for c in tables.chunks(list(range(20)))] == [10, 10]
    assert [len(c) for c in tables.chunks(list(range(36)))] == [12, 12, 12]


def test_table_is_due_the_morning_after_a_round_on_a_day_without_games(monkeypatch):
    from akhbar.matches import tables

    cfg = {"display": {"timezone": "Africa/Cairo"}, "matches": {"leagues": ["eng.1", "esp.1"]},
           "tables": {"post_after_local": "10:00", "window_hours": 3}}
    morning = datetime(2026, 12, 15, 8, 5, tzinfo=timezone.utc)             # Tuesday 10:05 Cairo
    state = empty_state()
    assert tables.candidates(cfg, state, morning) == []                      # no game was posted: nothing to show
    apply_update(state, {"matches": [{"id": "eng.1:1", "status": "posted"}]}, {"at": "2026-12-14T22:10:00+00:00"})
    apply_update(state, {"matches": [{"id": "ht:esp.1:2", "status": "posted"}]}, {"at": "2026-12-14T21:00:00+00:00"})
    assert tables.candidates(cfg, state, morning) == ["eng.1"]               # a half-time post is not a result
    assert tables.candidates(cfg, state, datetime(2026, 12, 15, 7, 30, tzinfo=timezone.utc)) == []   # 09:30: too early
    assert tables.candidates(cfg, state, datetime(2026, 12, 15, 11, 30, tzinfo=timezone.utc)) == []  # 13:30: window over
    assert tables.candidates({**cfg, "tables": {"enabled": False}}, state, morning) == []

    seen = []
    monkeypatch.setattr(espn, "fixtures_on", lambda day, tz, lgs: seen.append(lgs) or [])
    assert tables.ready(cfg, state, morning) == ["eng.1"] and seen == [["eng.1"]]
    game = type("F", (), {"league": "eng.1"})()
    monkeypatch.setattr(espn, "fixtures_on", lambda day, tz, lgs: [game])
    assert tables.ready(cfg, state, morning) == []                           # the round goes on tonight: wait

    apply_update(state, {"tables": [{"league": "eng.1", "date": "2026-12-15", "at": morning.isoformat(),
                                     "sig": "abc", "pos": {"10": 1}}]}, {"at": "x"})
    assert tables.candidates(cfg, state, morning) == []                      # posted: once per round
    assert tables.last_post(state, "eng.1")["pos"] == {"10": 1}
    next_day = datetime(2026, 12, 16, 8, 5, tzinfo=timezone.utc)
    assert tables.candidates(cfg, state, next_day) == []                     # and no new game since
    apply_update(state, {"matches": [{"id": "eng.1:3", "status": "posted"}]}, {"at": "2026-12-15T22:10:00+00:00"})
    assert tables.candidates(cfg, state, next_day) == ["eng.1"]


def test_table_build_notes_an_unchanged_table_and_retries_an_unreadable_espn(monkeypatch, tmp_path):
    from datetime import timedelta

    from akhbar.matches import tables

    cfg = {"display": {"timezone": "Africa/Cairo"}, "matches": {"leagues": ["eng.1"]}, "tables": {}}
    morning = datetime(2026, 12, 15, 8, 5, tzinfo=timezone.utc)
    state = empty_state()
    apply_update(state, {"matches": [{"id": "eng.1:1", "status": "posted"}]}, {"at": "2026-12-14T22:10:00+00:00"})
    monkeypatch.setattr(espn, "fixtures_on", lambda day, tz, lgs: [])
    drawn = []
    monkeypatch.setattr(tables, "build_post", lambda table, *a, **k: drawn.append(table) or {"summary": "x"})

    monkeypatch.setattr(espn, "league_table", lambda lg: None)
    assert tables.build(cfg, state, morning, tmp_path, "run") == ([], True)
    assert tables.candidates(cfg, state, morning + timedelta(minutes=10)) == []
    assert tables.candidates(cfg, state, morning + timedelta(minutes=31)) == ["eng.1"]   # looks again half an hour later

    t = _table()
    monkeypatch.setattr(espn, "league_table", lambda lg: t)
    state["tables"].append({"league": "eng.1", "date": "2026-12-08", "at": "2026-12-08T08:05:00+00:00",
                            "sig": tables.signature(t), "pos": {r.team_id: r.rank for r in t.rows}})
    later = morning + timedelta(minutes=31)
    assert tables.build(cfg, state, later, tmp_path, "run") == ([], True)    # same table as last week: no post
    assert tables.candidates(cfg, state, later + timedelta(minutes=5)) == []
    assert [e.get("skipped") for e in state["tables"] if e.get("date") == "2026-12-15"] == ["table unchanged"]

    t.rows[0].points += 3                                                    # the leaders won again
    posts, noted = tables.build(cfg, state, datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc), tmp_path, "run")
    assert len(posts) == 1 and not noted and drawn[0].rows[0].move == 0      # by hand, any time: the changed table


def test_premier_league_players_get_the_official_fpl_photo_and_nothing_else(monkeypatch):
    # 12 Dec 2026: Fernández-Pardo (Newcastle) scored; ESPN had no headshot, and the club site's generic share
    # picture was posted instead of his photo. Premier League players now come from FPL only.
    from akhbar.matches import clubsite, headshots

    fpl_mvp._cache.update(boot={
        "teams": [{"id": 15, "name": "Newcastle", "short_name": "NEW"}, {"id": 20, "name": "Ipswich", "short_name": "IPS"}],
        "elements": [{"team": 15, "first_name": "Matías", "second_name": "Fernández-Pardo", "web_name": "Fernández-Pardo", "code": 555},
                     {"team": 15, "first_name": "Anthony", "second_name": "Gordon", "web_name": "Gordon", "code": 777},
                     {"team": 20, "first_name": "Matías", "second_name": "Other", "web_name": "Other", "code": 999}]}, fixtures=[])
    asked = []
    monkeypatch.setattr(headshots, "fpl", lambda code: asked.append(code) or (headshots.Photo("data:x", "Photo: Premier League") if code in (555, 777) else None))
    for name in ("espn", "sportsdb"):
        monkeypatch.setattr(headshots, name, lambda *a, **k: pytest.fail("not for Premier League players"))
    monkeypatch.setattr(clubsite, "photo", lambda *a, **k: pytest.fail("never the club site for Premier League players"))

    assert headshots.fpl_code_for("Matias Fernandez-Pardo", "Newcastle United") == 555      # accents and long club name
    assert headshots.player("Matias Fernandez-Pardo", "Newcastle United", "eng.1").credit == "Photo: Premier League"
    assert headshots.player("Anthony Gordon", "Newcastle United", "uefa.champions").credit == "Photo: Premier League"
    assert headshots.player("Nobody Known", "Newcastle United", "eng.1") is None             # no FPL photo -> the crest
    assert headshots.fpl_code_for("Matias Fernandez-Pardo", "Ipswich Town") == 0             # same first name, other club
    assert headshots.fpl_code_for("Vinicius Junior", "Real Madrid") == 0                     # not a Premier League club

    monkeypatch.setattr(headshots, "espn", lambda *a, **k: None)
    monkeypatch.setattr(headshots, "sportsdb", lambda *a, **k: None)
    monkeypatch.setattr(clubsite, "photo", lambda *a, **k: "club site")
    assert headshots.player("Vinicius Junior", "Real Madrid", "esp.1") == "club site"          # other leagues: as before


def test_club_site_never_uses_an_image_without_the_players_name(monkeypatch):
    from akhbar.matches import clubsite, headshots

    page = ('<div><img src="https://club.example/banner-prem-4.png"> Fernandez-Pardo '
            '<img src="https://club.example/fernandez-pardo.jpg"></div>')
    monkeypatch.setattr(clubsite, "site_for", lambda club, cfg: "https://club.example/")
    monkeypatch.setattr(clubsite, "_html", lambda url: page)
    monkeypatch.setattr(clubsite, "_allowed", lambda url: True)
    monkeypatch.setattr(headshots, "_kit_ok", lambda *a: True)
    big = b"x" * 20000
    files = {"https://club.example/banner-prem-4.png": (big * 3, None), "https://club.example/fernandez-pardo.jpg": None}
    monkeypatch.setattr(headshots, "_fetch", lambda url, headers=None: files.get(url))
    assert clubsite.photo("Matias Fernandez-Pardo", "Newcastle United", cfg={}) is None       # only the banner loaded: no photo
    files["https://club.example/fernandez-pardo.jpg"] = (big, None)
    assert clubsite.photo("Matias Fernandez-Pardo", "Newcastle United", cfg={}).data_uri.startswith("data:image/jpeg")
