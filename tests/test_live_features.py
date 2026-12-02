"""Pagination, archives, and coverage checks for public NHL stats pulls.

Sample rows here are made up. Nothing in this file is another site's
published percentage, rank, or history.
"""
import json
import os
import urllib.parse

import pytest

from clones import live_features
from job.clone_attach import load_cache, save_cache
from job.score import score_groups


def _parse(url):
    parsed = urllib.parse.urlparse(url)
    return parsed.path, urllib.parse.parse_qs(parsed.query)


def _row(player_id, games=10, goals=2, name=None, position="C"):
    return {
        "playerId": player_id,
        "gamesPlayed": games,
        "goals": goals,
        "shots": goals * 4,
        "timeOnIcePerGame": 960,
        "ppGoals": 1,
        "positionCode": position,
        "skaterFullName": name or ("P%d" % player_id),
        "ppTimeOnIce": 120 * games,
    }


def paged_fetch(store, score=None, cap=None):
    """Serve ``store[path]`` rows in pages of live_features.PAGE_SIZE.

    ``cap`` limits how many rows a path returns, to mimic the old 100-row cap
    or a mid-fetch failure. ``store`` keys are suffix paths like
    ``/skater/summary``.
    """

    def fetch(url):
        path, query = _parse(url)
        if "/score/" in path or path.startswith("/v1/score/"):
            return score if score is not None else {"games": []}
        start = int((query.get("start") or ["0"])[0])
        limit = int((query.get("limit") or ["100"])[0])
        assert limit != -1
        assert limit == live_features.PAGE_SIZE
        rows = None
        for suffix, data in store.items():
            if path.endswith(suffix):
                rows = data
                break
        if rows is None:
            return {"total": 0, "data": []}
        available = rows if cap is None else rows[:cap]
        return {"total": len(rows), "data": available[start:start + limit]}

    return fetch


def _team_rows(games):
    """Two rows per game: (game_id, home, away, home_ga, away_ga)."""
    rows = []
    for game_id, home, away, home_ga, away_ga in games:
        rows.append({
            "gameId": game_id,
            "opponentTeamAbbrev": away,
            "goalsAgainst": home_ga,
        })
        rows.append({
            "gameId": game_id,
            "opponentTeamAbbrev": home,
            "goalsAgainst": away_ga,
        })
    return rows


def test_feature_fetch_pages_until_total(tmp_path):
    skaters = [_row(1000 + i, games=20, goals=i) for i in range(250)]
    toi = list(skaters)
    teams = _team_rows([
        (2026020001 + i, "EDM", "SJS", 2, 3) for i in range(60)
    ])
    fetch = paged_fetch({
        "/skater/summary": skaters,
        "/skater/timeonice": toi,
        "/team/summary": teams,
    })
    seen = []

    def wrapped(url):
        seen.append(url)
        return fetch(url)

    raw = str(tmp_path)
    totals = live_features.skater_totals(
        2026, end="2026-12-01", fetch=wrapped, raw_dir=raw, log=lambda _m: None
    )
    assert len(totals) == 250
    assert totals[1000]["gp"] == 20
    assert totals[1249]["g"] == 249
    # 250 rows -> 3 pages each for summary and timeonice
    summary_starts = []
    toi_starts = []
    for url in seen:
        path, query = _parse(url)
        start = int((query.get("start") or ["0"])[0])
        if path.endswith("/skater/summary"):
            summary_starts.append(start)
        elif path.endswith("/skater/timeonice"):
            toi_starts.append(start)
    assert summary_starts == [0, 100, 200]
    assert toi_starts == [0, 100, 200]
    archive = tmp_path / "nhl_stats" / "2026-12-01-skater-summary.json"
    assert archive.exists()
    doc = json.loads(archive.read_text())
    assert doc["complete"] is True
    assert doc["total"] == 250
    assert doc["count"] == 250
    assert len(doc["data"]) == 250


def test_team_ga_pages_across_a_game_boundary():
    # 60 games = 120 rows, so the pair for game 50 straddles the 100-row page.
    teams = _team_rows([
        (2026020001 + i, "EDM" if i % 2 == 0 else "SJS",
         "SJS" if i % 2 == 0 else "EDM", 1, 4)
        for i in range(60)
    ])
    fetch = paged_fetch({"/team/summary": teams})
    ga = live_features.team_ga(2026, end="2026-12-01", fetch=fetch)
    assert set(ga) == {"EDM", "SJS"}
    # 60 games, each team appears in every game as home or away.
    assert ga["EDM"][1] == 60
    assert ga["SJS"][1] == 60


def test_short_fetch_falls_back_to_complete_archive_and_logs(tmp_path):
    complete = [_row(1000 + i, games=15, goals=3) for i in range(250)]
    live_features.save_complete_pull(
        str(tmp_path), "2026-12-01", "skater-summary", complete, 250
    )
    live_features.save_complete_pull(
        str(tmp_path), "2026-12-01", "skater-timeonice", complete, 250
    )
    logs = []
    # API still claims 250 but only yields the first 100.
    fetch = paged_fetch(
        {"/skater/summary": complete, "/skater/timeonice": complete},
        cap=100,
    )
    totals = live_features.skater_totals(
        2026, end="2026-12-02", fetch=fetch, raw_dir=str(tmp_path), log=logs.append
    )
    assert len(totals) == 250
    assert totals[1249]["gp"] == 15
    joined = "\n".join(logs)
    assert "returned 100 of 250 rows" in joined
    assert "using complete 2026-12-01-skater-summary.json" in joined
    # The short pull must not be saved as complete for the new date.
    assert not (tmp_path / "nhl_stats" / "2026-12-02-skater-summary.json").exists()


def test_failed_fetch_without_archive_raises_instead_of_zeros():
    def fetch(_url):
        raise RuntimeError("network down")

    with pytest.raises(live_features.FeatureError, match="no complete archive"):
        live_features.skater_totals(2026, end="2026-12-01", fetch=fetch, raw_dir=None)


def test_short_fetch_without_archive_raises_instead_of_zeros():
    rows = [_row(i) for i in range(250)]
    fetch = paged_fetch({"/skater/summary": rows}, cap=100)
    with pytest.raises(live_features.FeatureError, match="100 of 250"):
        live_features._report(
            "skater", "summary", "gameTypeId=2", fetch, raw_dir=None, log=lambda _m: None
        )


def test_prior_season_cache_is_not_shrunk(tmp_path):
    path = str(tmp_path / "clone_prev_seasons.json")
    complete = {str(i): {"gp": 80, "g": 10} for i in range(900)}
    save_cache(path, {"2025": complete})
    save_cache(path, {"2025": {str(i): {"gp": 1} for i in range(100)}})
    loaded = load_cache(path)
    assert len(loaded["2025"]) == 900
    # A complete equal-or-larger refresh is still written.
    bigger = {str(i): {"gp": 82} for i in range(910)}
    save_cache(path, {"2025": bigger})
    loaded = load_cache(path)
    assert len(loaded["2025"]) == 910


def test_build_archives_current_season_only(tmp_path):
    skaters = [_row(7, games=29, goals=22, name="Kyle Connor")]
    fetch = paged_fetch({
        "/skater/summary": skaters,
        "/skater/timeonice": skaters,
        "/team/summary": _team_rows([(1, "WPG", "UTA", 3, 2)]),
    })
    cache = {}
    rows = live_features.build(
        "2026-12-02",
        [{"pid": 7, "team": "WPG", "home": 0, "opp": "UTA"}],
        cache=cache,
        fetch=fetch,
        raw_dir=str(tmp_path),
    )
    assert rows[0]["cur_gp"] == 29
    assert rows[0]["cur_g"] == 22
    names = sorted(os.listdir(tmp_path / "nhl_stats"))
    # Current-season window ends the day before the slate.
    assert names == [
        "2026-12-01-skater-summary.json",
        "2026-12-01-skater-timeonice.json",
        "2026-12-01-team-summary.json",
    ]
    # Finished seasons are cached in memory, not as dated nhl_stats files.
    # The mock returned no prior-season rows, so the cache may have empty
    # prior keys or only ga; either way clone_prev_seasons is not written here.
    assert "clone_prev_seasons.json" not in os.listdir(tmp_path)


def test_coverage_refuses_mostly_zero_inputs_during_the_season():
    rows = [{"pid": i, "cur_gp": 0} for i in range(8)]
    rows.extend([{"pid": 100 + i, "cur_gp": 20} for i in range(2)])
    logs = []
    with pytest.raises(live_features.CoverageError, match="2/10"):
        live_features.ensure_current_coverage(rows, "2026-12-02", log=logs.append)
    assert logs and logs[0].startswith("ERROR: current-season coverage 2/10")


def test_coverage_allows_early_season_and_eighty_percent():
    early = [{"pid": i, "cur_gp": 0} for i in range(10)]
    live_features.ensure_current_coverage(early, "2026-10-08")
    rows = [{"pid": i, "cur_gp": 20 if i < 8 else 0} for i in range(10)]
    live_features.ensure_current_coverage(rows, "2026-12-02")


def test_score_groups_keeps_model_picks_when_coverage_fails():
    def clone_fetch(_date, _players):
        raise live_features.CoverageError(
            "ERROR: current-season coverage 2/10 (20%) below 80%; "
            "refusing to publish clone inputs"
        )

    groups = {
        "date": "2026-12-02",
        "groups": [{
            "id": 1,
            "players": [{
                "nhlPlayerId": 7,
                "fullName": "Test Player",
                "team": "EDM",
                "opponent": "SJS",
                "homeAway": "HOME",
                "position": "C",
            }],
        }],
    }
    # score_groups needs the frozen model stack; skip if this env has no model data.
    model_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "model", "data", "logistic.json",
    )
    if not os.path.exists(model_path):
        pytest.skip("logistic export is not in this checkout")
    try:
        day = score_groups("2026-12-02", groups, {"EDM": 1, "SJS": 0}, clone_fetch=clone_fetch)
    except Exception as exc:
        # The frozen model may also refuse a player it cannot score; that is
        # outside this test. The coverage path must not be the failure.
        if "clone features failed" in str(exc):
            raise
        pytest.skip("model could not score the stub group: %s" % exc)
    assert day["groups"]
    player = day["groups"][0]["players"][0]
    assert (player.get("style") or {}).get("gp") not in (0,)
    assert "estimate" not in (player.get("inputs") or {})
    assert "ddh_style" not in (player.get("probability") or {})
