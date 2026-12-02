"""The two extra methods sit beside the frozen logistic model.

Sample features here are made up. Nothing in this file is another site's
published percentage, rank, or history.
"""
import json
import os

import pytest

import features
from job.clone_attach import attach_day, model_snapshot
from job.grade import apply_grade
from job.publish import PublishError, assert_public, build_season, publish_day
from job.run_daily import run
from job.score import score_groups
from clones import hch_clone, live_features
import urllib.parse


def _stats_feed(url, pids=None, games=12, goals=3):
    """Complete, pageable NHL stats/rest document for the test player ids."""
    if "/score/" in url or "/v1/score/" in url:
        return {"games": []}
    if "/stats/rest/" not in url:
        return {"data": []}
    pids = list(pids or (1, 2, 3, 4, 5, 7))
    parsed = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qs(parsed.query)
    start = int((query.get("start") or ["0"])[0])
    limit = int((query.get("limit") or ["100"])[0])
    if parsed.path.endswith("/team/summary"):
        rows = [
            {"gameId": 1, "opponentTeamAbbrev": "SJS", "goalsAgainst": 3},
            {"gameId": 1, "opponentTeamAbbrev": "EDM", "goalsAgainst": 2},
        ]
    else:
        rows = []
        for pid in pids:
            rows.append({
                "playerId": pid,
                "gamesPlayed": games,
                "goals": goals,
                "shots": 20,
                "timeOnIcePerGame": 960,
                "ppGoals": 1,
                "positionCode": "C",
                "skaterFullName": "P%d" % pid,
                "ppTimeOnIce": 120 * games,
            })
    return {"total": len(rows), "data": rows[start:start + limit]}



def _row(pid, goals, games=10, home=1, is_d=0, shots=None):
    row = {
        "pid": pid,
        "team": "EDM",
        "opp": "SJS",
        "home": home,
        "is_d": is_d,
        "rest_t": 2,
        "opp_ga_pg": 3.1,
        "lg_ga_pg": 3.0,
        "name": "P%d" % pid,
    }
    for prefix in ("cur", "prev", "prev2", "prev3"):
        for field in ("gp", "g", "sog", "toi", "pptoi", "ppg"):
            row["%s_%s" % (prefix, field)] = 0
    row["cur_gp"] = games
    row["cur_g"] = goals
    row["cur_sog"] = goals * 4 if shots is None else shots
    row["cur_toi"] = 16.0 * games
    row["cur_pptoi"] = 2.0 * games
    row["cur_ppg"] = 0
    return row


def _player(pid, name, prob, team="EDM", opp="SJS", position="C"):
    return {
        "nhlPlayerId": pid,
        "fullName": name,
        "team": team,
        "opponent": opp,
        "homeAway": "HOME",
        "position": position,
    }


def _groups():
    return {
        "date": "2026-11-14",
        "groups": [
            {"id": 1, "players": [
                _player(1, "Low", 0),
                _player(2, "High", 0),
                _player(3, "Mid", 0),
            ]},
            {"id": 2, "players": [_player(4, "Only", 0, "SJS", "EDM", "D")]},
            {"id": 3, "players": [_player(5, "Third", 0, "SJS", "EDM")]},
        ],
    }


def _write_raw(raw):
    os.makedirs(raw)
    games = []
    for index, date in enumerate(["2025-10-08", "2025-10-10", "2025-10-12", "2025-10-15"]):
        games.append({
            "id": 2025020001 + index,
            "date": date,
            "home": "EDM",
            "away": "SJS",
            "hs": 3,
            "as": 1,
            "lastPeriod": "REG",
            "sk": [
                [1, "EDM", "C", 0, 2, 900, 0, 18, "Low"],
                [2, "EDM", "C", 2, 6, 1100, 1, 20, "High"],
                [3, "EDM", "C", 1, 4, 1000, 0, 19, "Mid"],
                [4, "SJS", "D", 0, 1, 1200, 0, 22, "Only"],
                [5, "SJS", "C", 1, 3, 1000, 0, 18, "Third"],
            ],
            "gk": [[9001, "EDM", 1, 30, 27, 3600, "G1"], [9002, "SJS", 1, 28, 26, 3600, "G2"]],
        })
    with open(os.path.join(raw, "box_2025.jsonl"), "w") as handle:
        for game in games:
            handle.write(json.dumps(game) + "\n")
    toi = {}
    for game in games:
        for row in game["sk"]:
            toi["%s_%s" % (game["id"], row[0])] = [60, row[5] - 60, 0]
    with open(os.path.join(raw, "toi_2025.json"), "w") as handle:
        json.dump(toi, handle)


def _features():
    return [
        _row(1, 1),
        _row(2, 9),
        _row(3, 4),
        _row(4, 2, is_d=1),
        _row(5, 3),
    ]


def test_ranking_breaks_ties_toward_the_lower_player_id():
    rows = [
        _row(30, 5),
        _row(10, 5),
        _row(20, 2),
    ]
    # 1 goal in 3 games and 2 in 6 are both 0.33, so the lower id leads.
    rows[0]["cur_gp"], rows[0]["cur_g"] = 6, 2
    rows[1]["cur_gp"], rows[1]["cur_g"] = 3, 1
    places = hch_clone.rank(rows)
    assert places[10] == 1
    assert places[30] == 2
    assert places[20] == 3
    assert hch_clone.data_points(rows[1])["goals_per_game"] == 0.33
    assert hch_clone.data_points(rows[0])["goals_per_game"] == 0.33


def test_estimate_rises_with_goals_and_home(tmp_path):
    quiet = _row(1, 0, home=0)
    loud = _row(2, 25, home=0)
    home = _row(3, 25, home=1)
    from job.clone_attach import score_rows
    scored = score_rows([quiet, loud, home])
    assert 0 < scored[1] < scored[2] < scored[3] < 1


def test_attach_does_not_change_the_model(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_ENV", raising=False)
    raw = str(tmp_path / "raw")
    _write_raw(raw)
    old = features.RAW
    features.RAW = raw
    try:
        schedule = {"EDM": 1, "SJS": 0}
        plain = score_groups("2026-11-14", _groups(), schedule)
        cloned = score_groups(
            "2026-11-14", _groups(), schedule, clone_fetch=lambda date, players: _features()
        )
        for plain_group, cloned_group in zip(plain["groups"], cloned["groups"]):
            assert [p["probability"]["model"] for p in plain_group["players"]] == [
                p["probability"]["model"] for p in cloned_group["players"]
            ]
            assert [p["pid"] for p in plain_group["players"]] == [p["pid"] for p in cloned_group["players"]]
            assert plain_group["pick"] == cloned_group["pick"]
            assert cloned_group["method_picks"]["hch_style"]["pids"] == [
                max(
                    cloned_group["players"],
                    key=lambda player: (
                        (player.get("style") or {}).get("goals_per_game") or 0,
                        -player["pid"],
                    ),
                )["pid"]
            ]
        # High has 9 goals in 10, so the ranking pick is not the logistic pick
        # unless the model happens to agree. The estimate pick follows goals.
        group = cloned["groups"][0]
        assert group["method_picks"]["hch_style"]["name"] == "High"
        assert group["method_picks"]["ddh_style"]["name"] == "High"
        apply_grade(cloned, {"games": [{
            "gameType": 2,
            "gameState": "OFF",
            "homeTeam": {"abbrev": "EDM"},
            "awayTeam": {"abbrev": "SJS"},
            "goals": [{"playerId": 2, "periodDescriptor": {"periodType": "REG"}}],
        }]})
        # Group 2 is SJS, which is the away team of the final game above, so it grades too.
        graded = {group["id"]: group for group in cloned["groups"]}
        assert graded[1]["status"] == "graded"
        assert graded[1]["method_picks"]["hch_style"]["hit"] == 1
        assert graded[1]["method_picks"]["ddh_style"]["hit"] == 1
        if graded[1]["pick"]["pids"] != [2]:
            assert graded[1]["hit"] == 0
        season = build_season([cloned])
        assert season["summary"] == season["by_method"]["model"]["summary"]
        assert season["by_method"]["hch_style"]["summary"]["picks"] >= 1
        assert season["by_method"]["ddh_style"]["summary"]["hits"] >= 1
        assert_public(cloned)
        assert_public(season)
    finally:
        features.RAW = old


def test_public_copy_allows_the_method_labels_only():
    assert_public({"label": "Scoring-rate estimate", "id": "ddh_style"})
    assert_public({"label": "Goals per game", "id": "hch_style"})
    assert_public({"label": "Logistic model (player form + matchup)", "id": "model"})
    with pytest.raises(PublishError):
        assert_public({"hch": 1})
    with pytest.raises(PublishError):
        assert_public({"note": "ddh says 40"})
    with pytest.raises(PublishError):
        assert_public({"note": "see datadrivenhockey"})


def test_backfill_adds_columns_without_rescoring_the_model(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_ENV", raising=False)
    raw = str(tmp_path / "raw")
    publish = str(tmp_path / "publish")
    _write_raw(raw)
    old = features.RAW
    features.RAW = raw
    try:
        day = score_groups("2026-11-08", _groups(), {"EDM": 1, "SJS": 0})
        before = json.loads(json.dumps(model_snapshot(day)))
        publish_day(publish, day, as_today=True)

        def getter(url):
            return _stats_feed(url)

        code = run([
            "--publish", publish,
            "--raw", raw,
            "--backfill-clones",
            "--backfill-from", "2026-11-02",
            "--backfill-to", "2026-11-08",
            "--no-refresh",
        ], get_json=getter)
        assert code == 0
        saved = json.load(open(os.path.join(publish, "days", "2026-11-08.json")))
        assert model_snapshot(saved) == before
        assert saved["methods"][1]["label"] == "Scoring-rate estimate"
        assert saved["methods"][2]["label"] == "Goals per game"
        assert saved["groups"][0]["players"][0]["probability"]["ddh_style"] > 0
        assert "hch_style" in saved["groups"][0]["players"][0]["rank"]
        assert saved["groups"][0]["pick"] == before["groups"][0]["pick"]
        season = json.load(open(os.path.join(publish, "season.json")))
        assert "ddh_style" in season["by_method"]
        assert "hch_style" in season["by_method"]
    finally:
        features.RAW = old


def test_feature_fetch_stops_at_the_morning_before_the_slate():
    seen = []

    def fetch(url):
        seen.append(url)
        if "/score/" in url:
            return {"games": []}
        return {"data": []}

    live_features.build("2026-11-14", [{"pid": 7, "team": "EDM", "home": 1}], cache={}, fetch=fetch)
    joined = "\n".join(seen)
    assert "2026-11-13" in joined
    assert "gameTypeId" in joined
    assert "api.nhle.com/stats/rest" in joined
    assert "api-web.nhle.com" in joined


def _chart_group(gid, model_hit, rate_hit, rank_hit, random, scored=True):
    status = "graded" if scored else "pending"
    hit = (lambda value: value if scored else None)
    return {
        "id": gid,
        "status": status,
        "players": [{"pid": 1, "name": "A", "pick": True}],
        "pick": {"name": "A", "pids": [1], "probability": 0.2},
        "hit": hit(model_hit),
        "top3_hits": 1 if scored else None,
        "random": random if scored else None,
        "n": 1,
        "scorers": ["A"] if scored and model_hit else [],
        "method_picks": {
            "model": {"name": "A", "pids": [1], "probability": 0.2, "hit": hit(model_hit), "top3_hits": 1 if scored else None},
            "ddh_style": {"name": "B", "pids": [2], "probability": 0.3, "hit": hit(rate_hit), "top3_hits": 0 if scored else None},
            "hch_style": {"name": "C", "pids": [3], "hit": hit(rank_hit), "top3_hits": 0 if scored else None, "goals_per_game": 0.5, "rank": 1},
        },
    }


def test_charts_are_cumulative_for_every_method_and_pick():
    from job.publish import build_season
    from job.score import METHODS

    def day(iso, rows, status="graded"):
        return {
            "date": iso,
            "status": status,
            "season": "2026-27",
            "model": "logistic",
            "methods": [
                {"id": "model", "label": "old model"},
                {"id": "ddh_style", "label": "old rate"},
                {"id": "hch_style", "label": "old rank"},
            ],
            "groups": rows,
        }

    season = build_season([
        day("2026-11-02", [
            _chart_group(1, 1, 0, 1, 0.5),
            _chart_group(2, 0, 1, 0, 0.25),
        ]),
        day("2026-11-03", [
            _chart_group(1, 0, 1, 0, 0.2),
            _chart_group(2, 1, 1, 1, 0.4),
        ]),
        day("2026-11-04", [
            _chart_group(1, None, None, None, None, scored=False),
            _chart_group(2, None, None, None, None, scored=False),
        ], status="pending"),
    ])
    labels = {method["id"]: method["label"] for method in season["methods"]}
    assert labels["model"] == METHODS[0]["label"]
    assert labels["ddh_style"] == "Scoring-rate estimate"
    assert labels["hch_style"] == "Goals per game"
    for label in labels.values():
        words = set(part.strip("()").lower() for part in label.replace("-", " ").split())
        assert "ddh" not in words and "hch" not in words
    overall = season["charts"]["overall"]
    assert overall["dates"] == ["2026-11-02", "2026-11-03"]
    by_id = {series["id"]: series for series in overall["series"]}
    assert by_id["model"]["hits"] == [1.0, 2.0]
    assert by_id["model"]["hit_rate"] == [0.5, 0.5]
    assert by_id["ddh_style"]["hits"] == [1.0, 3.0]
    assert by_id["ddh_style"]["hit_rate"] == [0.5, 0.75]
    assert by_id["hch_style"]["hits"] == [1.0, 2.0]
    assert overall["random_hits"] == [0.75, 1.35]
    assert overall["random_rate"] == [0.375, 0.3375]
    assert season["summary"]["hits"] == by_id["model"]["hits"][-1]
    pick1 = next(group for group in season["charts"]["groups"] if group["id"] == 1)
    assert pick1["label"] == "Pick 1"
    series = {item["id"]: item for item in pick1["series"]}
    assert series["model"]["hits"] == [1.0, 1.0]
    assert series["model"]["hit_rate"] == [1.0, 0.5]
    assert series["ddh_style"]["hits"] == [0.0, 1.0]
    assert series["hch_style"]["hits"] == [1.0, 1.0]
    assert pick1["random_hits"] == [0.5, 0.7]
    assert pick1["random_rate"] == [0.5, 0.35]


def test_relabel_keeps_model_results(tmp_path):
    from job.publish import publish_day
    from job.run_daily import run

    publish = str(tmp_path / "publish")
    day = {
        "schema": 1,
        "date": "2026-11-02",
        "status": "graded",
        "generated_at": "2026-11-02T10:15:00-05:00",
        "season": "2026-27",
        "model": "logistic",
        "methods": [{"id": "model", "label": "Model", "kind": "probability"}],
        "groups": [{
            "id": 1,
            "status": "graded",
            "players": [{
                "pid": 1, "name": "A", "team": "EDM", "opp": "SJS", "home": 1,
                "position": "C", "probability": {"model": 0.2}, "pick": True,
                "scored": 1, "goals": 1,
            }],
            "pick": {"name": "A", "pids": [1], "probability": 0.2, "team": "EDM", "opp": "SJS", "home": 1},
            "hit": 1, "top3_hits": 1, "random": 1, "n": 1, "scorers": ["A"],
        }],
        "skipped": [],
    }
    publish_day(publish, day, as_today=True)
    code = run(["--publish", publish, "--relabel", "--no-refresh"], get_json=lambda url: {})
    assert code == 0
    saved = json.load(open(os.path.join(publish, "days", "2026-11-02.json")))
    assert saved["methods"][0]["label"] == "Logistic model (player form + matchup)"
    assert saved["groups"][0]["players"][0]["probability"]["model"] == 0.2
    assert saved["groups"][0]["hit"] == 1
    season = json.load(open(os.path.join(publish, "season.json")))
    assert season["charts"]["overall"]["series"][0]["label"] == saved["methods"][0]["label"]
    assert season["charts"]["groups"][0]["label"] == "Pick 1"
    assert season["charts"]["overall"]["series"][0]["hits"] == [1.0]

def test_attach_keeps_extra_picks_after_games_have_started():
    """Graded days mark every player unavailable; backfill must still store picks."""
    from job.clone_attach import attach_day
    from job.grade import fill_method_hits

    group = {
        "id": 1,
        "status": "graded",
        "hit": 1.0,
        "top3_hits": 1,
        "pick": {"pids": [1], "name": "A", "team": "EDM", "opp": "SJS", "home": 1, "probability": 0.2},
        "players": [
            {
                "pid": 1, "name": "Low", "team": "EDM", "opp": "SJS", "home": 1,
                "position": "C", "available": False, "unavailable_reason": "game_started",
                "probability": {"model": 0.2}, "scored": 0, "goals": 0, "pick": True,
            },
            {
                "pid": 2, "name": "High", "team": "EDM", "opp": "SJS", "home": 1,
                "position": "C", "available": False, "unavailable_reason": "game_started",
                "probability": {"model": 0.1}, "scored": 1, "goals": 1, "pick": False,
            },
            {
                "pid": 3, "name": "Gone", "team": "EDM", "opp": "SJS", "home": 1,
                "position": "C", "available": False, "unavailable_reason": "removed",
                "probability": {"model": 0.4}, "scored": 1, "goals": 1, "pick": False,
            },
        ],
    }
    day = {"date": "2026-11-21", "status": "graded", "groups": [group], "methods": []}
    features = [
        _row(1, goals=2, games=10),
        _row(2, goals=9, games=10),
        _row(3, goals=20, games=10),
    ]
    attach_day(day, features)
    picks = group["method_picks"]
    assert picks["model"]["name"] == "A"
    assert picks["model"]["hit"] == 1.0
    # High ranks above Low; Gone was removed from the list and is not eligible.
    assert picks["hch_style"]["name"] == "High"
    assert picks["hch_style"]["pids"] == [2]
    assert picks["ddh_style"]["name"] == "High"
    assert picks["hch_style"]["hit"] == 1
    assert picks["ddh_style"]["hit"] == 1
    assert "Gone" not in picks["hch_style"]["name"]
    assert "Gone" not in picks["ddh_style"]["name"]
