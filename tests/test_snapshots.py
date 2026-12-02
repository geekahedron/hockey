"""Intra-day list snapshots. No live Tims calls and no pick submission."""
import json
import os

import features
from job.clone_attach import set_method_picks
from job.grade import apply_grade
from job.publish import assert_public, publish_day
from job.run_daily import run
from job.snapshots import backfill_starts, merge_lists, note_seen, open_slate, record_fingerprint, same_lists
from tests.test_clones import _stats_feed


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T0 = "2026-11-16T03:00:00-05:00"
T1 = "2026-11-16T15:30:00-05:00"
T2 = "2026-11-16T18:00:00-05:00"
T3 = "2026-11-16T19:30:00-05:00"


def _player(pid, name, prob, team="EDM", opp="SJS"):
    return {
        "pid": pid,
        "name": name,
        "team": team,
        "opp": opp,
        "home": 1,
        "position": "C",
        "probability": {"model": prob},
        "pick": False,
        "scored": None,
        "goals": None,
    }


def _group(gid, players):
    ordered = sorted(players, key=lambda row: (-row["probability"]["model"], row["pid"]))
    for player in ordered:
        player["pick"] = False
    pick = None
    if ordered:
        best = ordered[0]["probability"]["model"]
        tied = [player for player in ordered if player["probability"]["model"] == best]
        for player in tied:
            player["pick"] = True
        pick = {
            "pids": [player["pid"] for player in tied],
            "name": " / ".join(player["name"] for player in tied),
            "team": tied[0]["team"],
            "opp": tied[0]["opp"],
            "home": tied[0]["home"],
            "probability": best,
        }
    return {
        "id": gid,
        "status": "pending",
        "players": ordered,
        "pick": pick,
        "hit": None,
        "top3_hits": None,
        "random": None,
        "n": None,
        "scorers": None,
        "method_picks": {
            "model": {
                "pids": list((pick or {}).get("pids") or []),
                "name": None if pick is None else pick["name"],
                "team": None if pick is None else pick["team"],
                "opp": None if pick is None else pick["opp"],
                "home": None if pick is None else pick["home"],
                "probability": None if pick is None else pick["probability"],
                "top3": [player["pid"] for player in ordered[:3]],
                "hit": None,
                "top3_hits": None,
            }
        },
    }


def _shell(groups, when):
    return {
        "schema": 1,
        "date": "2026-11-16",
        "status": "pending",
        "generated_at": when,
        "season": "2026-27",
        "model": "logistic",
        "methods": [{
            "id": "model",
            "label": "Logistic model (player form + matchup)",
            "kind": "probability",
        }],
        "groups": groups,
        "skipped": [],
    }


def _opened(groups, when=T0):
    return open_slate(_shell(groups, when), when)


def _by_pid(group):
    return {player["pid"]: player for player in group["players"]}


def _final(scorers):
    return {"games": [{
        "gameType": 2,
        "gameState": "OFF",
        "homeTeam": {"abbrev": "EDM"},
        "awayTeam": {"abbrev": "SJS"},
        "goals": [
            {"playerId": pid, "periodDescriptor": {"periodType": "REG"}}
            for pid in scorers
        ],
    }]}


def test_stamp_converts_the_server_clock_to_toronto():
    from datetime import datetime, timezone
    from job.snapshots import stamp_toronto
    # 20:30 UTC on this date is 15:30 in Toronto (EST).
    text = stamp_toronto(datetime(2026, 11, 16, 20, 30, tzinfo=timezone.utc))
    assert text.startswith("2026-11-16T15:30:00")
    assert text.endswith("-05:00")


def test_same_list_updates_last_seen_without_a_snapshot():
    first = _opened([_group(1, [_player(1, "Star", 0.5), _player(2, "Depth", 0.2)])])
    again = note_seen(first, T1)
    assert again["snapshots"] == []
    assert again["morning"]["at"] == T0
    assert again["morning"]["groups"][0]["pick"]["pids"] == [1]
    star = _by_pid(again["groups"][0])[1]
    assert star["first_seen"] == T0
    assert star["last_seen"] == T1
    assert star["available"] is True
    assert again["lists"]["groups"][0]["players"][0]["pid"] == 1
    assert same_lists(first, _shell([_group(1, [_player(1, "Star", 0.5), _player(2, "Depth", 0.2)])], T1))


def test_union_tracks_everyone_and_current_pick_ignores_removed():
    first = _opened([_group(1, [_player(1, "Star", 0.5), _player(2, "Depth", 0.4)])])
    second = merge_lists(
        first,
        _shell([_group(1, [_player(2, "Depth", 0.4), _player(3, "New", 0.6)])], T1),
        T1,
    )
    third = merge_lists(
        second,
        _shell([_group(1, [_player(3, "New", 0.6), _player(4, "Late", 0.2)])], T2),
        T2,
    )
    brought_back = merge_lists(
        third,
        _shell([_group(1, [_player(1, "Star", 0.5), _player(3, "New", 0.6)])], T3),
        T3,
    )
    assert [snap["time"] for snap in third["snapshots"]] == [T1, T2]
    assert third["snapshots"][0]["removed"] == [{"group": 1, "pid": 1, "name": "Star"}]
    assert third["snapshots"][0]["added"] == [{"group": 1, "pid": 3, "name": "New"}]
    assert third["snapshots"][1]["removed"] == [{"group": 1, "pid": 2, "name": "Depth"}]
    assert third["snapshots"][1]["added"] == [{"group": 1, "pid": 4, "name": "Late"}]

    seen = _by_pid(third["groups"][0])
    assert set(seen) == {1, 2, 3, 4}
    assert seen[1]["available"] is False
    assert seen[1]["first_seen"] == T0
    assert seen[1]["last_seen"] == T0
    assert seen[1]["removed_at"] == T1
    assert seen[1]["pick"] is False
    assert seen[2]["available"] is False
    assert seen[2]["first_seen"] == T0
    assert seen[2]["last_seen"] == T1
    assert seen[2]["removed_at"] == T2
    assert seen[3]["available"] is True
    assert seen[3]["first_seen"] == T1
    assert seen[3]["last_seen"] == T2
    assert seen[4]["first_seen"] == T2
    assert third["groups"][0]["pick"]["pids"] == [3]
    assert [row["pid"] for row in third["lists"]["groups"][0]["players"]] == [3, 4]
    assert third["morning"]["groups"][0]["pick"]["pids"] == [1]

    back = _by_pid(brought_back["groups"][0])[1]
    assert back["available"] is True
    assert back["first_seen"] == T0
    assert back["last_seen"] == T3
    assert "removed_at" not in back
    assert brought_back["groups"][0]["pick"]["pids"] == [3]


def test_grade_uses_current_pick_and_keeps_morning_as_reference(tmp_path):
    day = _opened([_group(1, [_player(1, "Star", 0.5), _player(2, "Depth", 0.4)])])
    day = merge_lists(
        day,
        _shell([_group(1, [_player(2, "Depth", 0.4), _player(3, "New", 0.2)])], T1),
        T1,
    )
    apply_grade(day, _final([1]))
    group = day["groups"][0]
    removed = _by_pid(group)[1]
    assert removed["available"] is False
    assert removed["scored"] == 1
    assert removed["goals"] == 1
    assert group["pick"]["pids"] == [2]
    assert group["hit"] == 0
    assert group["n"] == 2
    assert group["random"] == 0
    assert group["top3_hits"] == 0
    assert group["scorers"] == []
    morning = day["morning"]["groups"][0]
    assert morning["hit"] == 1
    assert morning["status"] == "graded"
    assert morning["method_picks"]["model"]["hit"] == 1
    assert group["method_picks"]["model"]["hit"] == 0
    assert_public(day)

    publish = tmp_path / "publish"
    publish_day(str(publish), day, as_today=True)
    season = json.load(open(publish / "season.json"))
    assert season["summary"]["picks"] == 1
    assert season["summary"]["hits"] == 0
    assert "morning" not in season["summary"]


def test_removed_player_does_not_take_top3_or_the_hit():
    gone = _player(1, "Star", 0.9)
    gone["available"] = False
    gone["pick"] = True
    stay = _player(2, "Depth", 0.2)
    stay["pick"] = True
    day = _shell([{
        "id": 1,
        "status": "pending",
        "players": [gone, stay],
        "pick": {
            "pids": [2], "name": "Depth", "team": "EDM", "opp": "SJS", "home": 1, "probability": 0.2,
        },
        "hit": None,
        "top3_hits": None,
        "random": None,
        "n": None,
        "scorers": None,
        "method_picks": {
            "model": {
                "pids": [2], "name": "Depth", "team": "EDM", "opp": "SJS", "home": 1,
                "probability": 0.2, "top3": [2], "hit": None, "top3_hits": None,
            }
        },
    }], T1)
    apply_grade(day, _final([1]))
    group = day["groups"][0]
    assert group["hit"] == 0
    assert group["top3_hits"] == 0
    assert group["n"] == 1
    assert group["random"] == 0
    assert group["players"][0]["scored"] == 1


def test_method_picks_skip_players_who_left_the_list():
    group = {
        "players": [
            {
                "pid": 1, "name": "Gone", "team": "EDM", "opp": "SJS", "home": 1,
                "probability": {"model": 0.9, "ddh_style": 0.9},
                "rank": {"hch_style": 1}, "style": {"goals_per_game": 1.2},
                "available": False, "pick": False,
            },
            {
                "pid": 2, "name": "Stay", "team": "EDM", "opp": "SJS", "home": 1,
                "probability": {"model": 0.2, "ddh_style": 0.2},
                "rank": {"hch_style": 2}, "style": {"goals_per_game": 0.1},
                "available": True, "pick": True,
            },
        ],
        "pick": {
            "pids": [2], "name": "Stay", "team": "EDM", "opp": "SJS", "home": 1, "probability": 0.2,
        },
        "hit": None,
        "top3_hits": None,
    }
    set_method_picks(group)
    assert group["method_picks"]["model"]["pids"] == [2]
    assert group["method_picks"]["ddh_style"]["pids"] == [2]
    assert group["method_picks"]["hch_style"]["pids"] == [2]
    assert 1 not in group["method_picks"]["model"]["top3"]
    assert 1 not in group["method_picks"]["hch_style"]["top3"]


def test_already_graded_group_is_not_rewritten():
    day = _opened([_group(1, [_player(1, "Star", 0.5), _player(2, "Depth", 0.4)])])
    apply_grade(day, _final([1]))
    assert day["status"] == "graded"
    assert day["groups"][0]["hit"] == 1
    changed = merge_lists(
        day,
        _shell([_group(1, [_player(2, "Depth", 0.4)])], T1),
        T1,
        frozen_ids=[1],
    )
    assert changed["groups"][0]["hit"] == 1
    assert changed["groups"][0]["pick"]["pids"] == [1]
    assert _by_pid(changed["groups"][0])[1]["available"] is True
    assert changed["snapshots"][0]["removed"][0]["name"] == "Star"
    assert changed["morning"]["groups"][0]["hit"] == 1


def _evening_board(postponed=False):
    """EDM starts 19:00 Toronto. TOR starts 22:00. Optional postponed EDM game."""
    early = {
        "gameType": 2,
        "gameState": "FUT",
        "gameScheduleState": "PPD" if postponed else "OK",
        "startTimeUTC": "2026-11-17T00:00:00Z",
        "homeTeam": {"abbrev": "EDM"},
        "awayTeam": {"abbrev": "SJS"},
    }
    late = {
        "gameType": 2,
        "gameState": "FUT",
        "gameScheduleState": "OK",
        "startTimeUTC": "2026-11-17T03:00:00Z",
        "homeTeam": {"abbrev": "TOR"},
        "awayTeam": {"abbrev": "CBJ"},
    }
    return {"games": [early, late]}


def test_game_start_drop_keeps_the_pick_and_the_grade():
    # 21:00 Toronto is after the 19:00 EDM start and before the 22:00 TOR start.
    at_nine = "2026-11-16T21:00:00-05:00"
    day = _opened([_group(1, [
        _player(1, "Early", 0.6, team="EDM", opp="SJS"),
        _player(2, "Late", 0.2, team="TOR", opp="CBJ"),
    ])])
    early = _by_pid(day["groups"][0])[1]
    kept_prob = early["probability"]["model"]
    assert day["groups"][0]["pick"]["pids"] == [1]
    fresh = _shell([_group(1, [_player(2, "Late", 0.9, team="TOR", opp="CBJ")])], at_nine)
    merged = merge_lists(day, fresh, at_nine, schedule=_evening_board())
    group = merged["groups"][0]
    locked = _by_pid(group)[1]
    assert group["pick"]["pids"] == [1]
    assert group["pick_locked"] is True
    assert locked["available"] is False
    assert locked["unavailable_reason"] == "game_started"
    assert locked["probability"]["model"] == kept_prob
    assert locked["pick"] is True
    assert merged["snapshots"][-1]["removed"] == []
    assert merged["snapshots"][-1]["added"] == []
    assert merged["snapshots"][-1]["started"] == [{"group": 1, "pid": 1, "name": "Early"}]
    assert [row["pid"] for row in merged["lists"]["groups"][0]["players"]] == [2]
    apply_grade(merged, {"games": [
        {"gameType": 2, "gameState": "OFF", "homeTeam": {"abbrev": "EDM"}, "awayTeam": {"abbrev": "SJS"},
         "goals": [{"playerId": 1, "periodDescriptor": {"periodType": "REG"}}]},
        {"gameType": 2, "gameState": "OFF", "homeTeam": {"abbrev": "TOR"}, "awayTeam": {"abbrev": "CBJ"},
         "goals": []},
    ]})
    assert merged["groups"][0]["hit"] == 1
    assert merged["groups"][0]["pick"]["pids"] == [1]
    assert merged["groups"][0]["n"] == 2
    later = "2026-11-16T21:30:00-05:00"
    again = merge_lists(
        merged,
        _shell([_group(1, [_player(2, "Late", 0.9, team="TOR", opp="CBJ")])], later),
        later,
        schedule=_evening_board(),
    )
    assert again["groups"][0]["pick"]["pids"] == [1]
    assert len(again["snapshots"]) == 1


def test_pre_game_removal_changes_the_pick():
    # 18:00 Toronto is before the 19:00 EDM start.
    before = "2026-11-16T18:00:00-05:00"
    day = _opened([_group(1, [
        _player(1, "Early", 0.6, team="EDM", opp="SJS"),
        _player(2, "Late", 0.2, team="TOR", opp="CBJ"),
    ])])
    fresh = _shell([_group(1, [_player(2, "Late", 0.2, team="TOR", opp="CBJ")])], before)
    merged = merge_lists(day, fresh, before, schedule=_evening_board())
    group = merged["groups"][0]
    gone = _by_pid(group)[1]
    assert gone["available"] is False
    assert gone.get("game_started") is not True
    assert gone["removed_at"] == before
    assert gone["pick"] is False
    assert group["pick"]["pids"] == [2]
    assert merged["snapshots"][-1]["removed"] == [{"group": 1, "pid": 1, "name": "Early"}]
    assert merged["snapshots"][-1]["started"] == []
    assert 1 not in [row["pid"] for row in merged["lists"]["groups"][0]["players"]]


def test_disappearance_at_start_time_is_a_game_start_not_a_removal():
    at_start = "2026-11-16T19:00:00-05:00"
    day = _opened([_group(1, [
        _player(1, "Early", 0.6, team="EDM", opp="SJS"),
        _player(2, "Late", 0.2, team="TOR", opp="CBJ"),
    ])])
    fresh = _shell([_group(1, [_player(2, "Late", 0.2, team="TOR", opp="CBJ")])], at_start)
    merged = merge_lists(day, fresh, at_start, schedule=_evening_board())
    assert merged["groups"][0]["pick"]["pids"] == [1]
    assert merged["snapshots"][-1]["started"][0]["pid"] == 1
    assert merged["snapshots"][-1]["removed"] == []


def test_postponed_game_drop_is_a_removal():
    at_nine = "2026-11-16T21:00:00-05:00"
    day = _opened([_group(1, [
        _player(1, "Early", 0.6, team="EDM", opp="SJS"),
        _player(2, "Late", 0.2, team="TOR", opp="CBJ"),
    ])])
    fresh = _shell([_group(1, [_player(2, "Late", 0.2, team="TOR", opp="CBJ")])], at_nine)
    merged = merge_lists(day, fresh, at_nine, schedule=_evening_board(postponed=True))
    gone = _by_pid(merged["groups"][0])[1]
    assert gone["available"] is False
    assert merged["groups"][0]["pick"]["pids"] == [2]
    assert merged["snapshots"][-1]["removed"][0]["name"] == "Early"
    assert merged["snapshots"][-1]["started"] == []


def test_game_start_drops_a_player_tims_still_lists():
    at_nine = "2026-11-16T21:00:00-05:00"
    day = _opened([_group(1, [
        _player(1, "Early", 0.6, team="EDM", opp="SJS"),
        _player(2, "Late", 0.2, team="TOR", opp="CBJ"),
    ])])
    checked = note_seen(day, at_nine, schedule=_evening_board())
    group = checked["groups"][0]
    assert group["pick_locked"] is True
    assert group["pick"]["pids"] == [1]
    assert _by_pid(group)[1]["available"] is False
    assert _by_pid(group)[1]["unavailable_reason"] == "game_started"
    assert _by_pid(group)[2]["available"] is True


def test_every_pre_game_scratch_grades_nothing():
    before = "2026-11-16T18:00:00-05:00"
    day = _opened([_group(1, [
        _player(1, "Early", 0.6, team="EDM", opp="SJS"),
        _player(2, "Late", 0.2, team="TOR", opp="CBJ"),
    ])])
    cleared = merge_lists(day, _shell([_group(1, [])], before), before, schedule=_evening_board())
    graded = note_seen(cleared, "2026-11-16T23:00:00-05:00", schedule=_evening_board())
    apply_grade(graded, {"games": [
        {"gameType": 2, "gameState": "OFF", "homeTeam": {"abbrev": "EDM"}, "awayTeam": {"abbrev": "SJS"}, "goals": []},
        {"gameType": 2, "gameState": "OFF", "homeTeam": {"abbrev": "TOR"}, "awayTeam": {"abbrev": "CBJ"}, "goals": []},
    ]})
    assert graded["groups"][0]["status"] == "graded"
    assert graded["groups"][0]["hit"] is None
    assert graded["groups"][0]["pick_locked"] is False


def test_top3_locks_at_each_players_start():
    at_close = "2026-11-16T23:00:00-05:00"
    day = _opened([_group(1, [
        _player(1, "A", 0.9, team="EDM", opp="SJS"),
        _player(2, "B", 0.8, team="EDM", opp="SJS"),
        _player(3, "C", 0.7, team="TOR", opp="CBJ"),
        _player(4, "D", 0.1, team="TOR", opp="CBJ"),
    ])])
    checked = note_seen(day, at_close, schedule=_evening_board())
    model = checked["groups"][0]["method_picks"]["model"]
    assert model["locked"] is True
    assert model["pids"] == [1]
    assert model["top3"] == [1, 2, 3]
    assert model["top3_locked"] is True


def test_open_slate_publishes_start_on_players_picks_morning_and_lists():
    day = open_slate(_shell([_group(1, [
        _player(1, "Early", 0.6, team="EDM", opp="SJS"),
        _player(2, "Late", 0.2, team="TOR", opp="CBJ"),
    ])], T0), T0, schedule=_evening_board())
    assert day["games"]["EDM"].startswith("2026-11-17T00:00:00")
    assert day["games"]["TOR"].startswith("2026-11-17T03:00:00")
    by_pid = _by_pid(day["groups"][0])
    assert by_pid[1]["start"] == day["games"]["EDM"]
    assert by_pid[2]["start"] == day["games"]["TOR"]
    assert day["groups"][0]["pick"]["start"] == day["games"]["EDM"]
    assert day["groups"][0]["method_picks"]["model"]["start"] == day["games"]["EDM"]
    morning_players = day["morning"]["groups"][0]["players"]
    assert {row["pid"]: row["start"] for row in morning_players} == {
        1: day["games"]["EDM"],
        2: day["games"]["TOR"],
    }
    assert day["morning"]["groups"][0]["pick"]["start"] == day["games"]["EDM"]
    listed = {row["pid"]: row["start"] for row in day["lists"]["groups"][0]["players"]}
    assert listed[1] == day["games"]["EDM"]
    assert listed[2] == day["games"]["TOR"]


def test_backfill_starts_keeps_grades_and_skips_seasons(tmp_path):
    publish = tmp_path / "data"
    days = publish / "days"
    days.mkdir(parents=True)
    seasons = publish / "seasons" / "2025-26"
    seasons.mkdir(parents=True)
    kept = seasons / "season.json"
    kept.write_text('{"kept": true}\n')
    day = {
        "schema": 1,
        "date": "2026-11-15",
        "status": "graded",
        "generated_at": "2026-11-15T10:00:00-05:00",
        "groups": [{
            "id": 1,
            "status": "graded",
            "hit": 1,
            "top3_hits": 1,
            "random": 0.5,
            "n": 2,
            "scorers": ["Early"],
            "pick_locked": True,
            "pick": {"pids": [1], "name": "Early", "team": "EDM", "opp": "SJS", "home": 1, "probability": 0.6},
            "players": [
                {"pid": 1, "name": "Early", "team": "EDM", "opp": "SJS", "home": 1,
                 "probability": {"model": 0.6}, "pick": True, "available": False,
                 "scored": 1, "goals": 1, "game_started": True,
                 "game_started_at": "2026-11-16T02:00:00-05:00"},
                {"pid": 2, "name": "Late", "team": "TOR", "opp": "CBJ", "home": 1,
                 "probability": {"model": 0.2}, "pick": False, "available": True,
                 "scored": 0, "goals": 0},
            ],
            "method_picks": {
                "model": {"pids": [1], "name": "Early", "team": "EDM", "opp": "SJS", "home": 1,
                          "probability": 0.6, "hit": 1, "top3": [1], "locked": True, "top3_hits": 1}
            },
        }],
        "morning": {
            "at": "2026-11-15T08:00:00-05:00",
            "groups": [{
                "id": 1,
                "hit": 1,
                "pick": {"pids": [1], "name": "Early", "team": "EDM", "opp": "SJS", "home": 1},
                "players": [{"pid": 1, "name": "Early", "team": "EDM", "opp": "SJS", "home": 1}],
                "method_picks": {},
            }],
        },
        "lists": {"at": "2026-11-15T18:00:00-05:00", "groups": [{"id": 1, "players": [{"pid": 2, "name": "Late"}]}]},
        "skipped": [],
    }
    before = record_fingerprint(day)
    raw = json.dumps(day)
    (days / "2026-11-15.json").write_text(raw)
    (publish / "today.json").write_text(raw)

    def getter(url):
        assert url.endswith("/score/2026-11-15")
        return _evening_board()

    failed = backfill_starts(str(publish), getter, lambda msg: None)
    assert failed == 0
    filled = json.loads((days / "2026-11-15.json").read_text())
    visible = json.loads((publish / "today.json").read_text())
    assert record_fingerprint(filled) == before
    assert record_fingerprint(visible) == before
    assert filled["games"]["EDM"].startswith("2026-11-17T00:00:00")
    assert filled["groups"][0]["players"][0]["start"] == filled["games"]["EDM"]
    assert filled["groups"][0]["pick"]["start"] == filled["games"]["EDM"]
    assert filled["groups"][0]["method_picks"]["model"]["start"] == filled["games"]["EDM"]
    assert filled["morning"]["groups"][0]["pick"]["start"] == filled["games"]["EDM"]
    assert filled["morning"]["groups"][0]["players"][0]["start"] == filled["games"]["EDM"]
    assert filled["lists"]["groups"][0]["players"][0]["start"] == filled["games"]["TOR"]
    assert filled["groups"][0]["hit"] == 1
    assert filled["groups"][0]["pick"]["pids"] == [1]
    assert kept_text(kept) == '{"kept": true}\n'
    first = (days / "2026-11-15.json").read_text()
    assert backfill_starts(str(publish), getter, lambda msg: None) == 0
    assert (days / "2026-11-15.json").read_text() == first
    assert kept_text(kept) == '{"kept": true}\n'


def kept_text(path):
    return path.read_text()


def test_page_shows_removed_players_and_morning_picks():
    script = open(os.path.join(ROOT, "web", "app.js")).read()
    style = open(os.path.join(ROOT, "web", "style.css")).read()
    assert "Removed from the Tims list at " in script
    assert "Game started" in script
    assert "torontoGameTime" in script
    assert "teamsAndTime" in script
    assert "List changes" in script
    assert "Morning pick" in script
    assert "Current pick" in script
    assert "player.removed" in style


def _write_raw(raw):
    os.makedirs(raw)
    games = []
    dates = ["2025-10-08", "2025-10-10", "2025-10-12", "2025-10-15"]
    for index, date in enumerate(dates):
        games.append({
            "id": 2025020001 + index,
            "date": date,
            "home": "EDM",
            "away": "SJS",
            "hs": 3,
            "as": 1,
            "lastPeriod": "REG",
            "sk": [
                [1, "EDM", "C", 1 if index < 3 else 0, 5, 1200, 1, 20, "Star"],
                [2, "EDM", "C", 0, 1, 700, 0, 12, "Depth"],
                [3, "SJS", "C", 1 if index == 0 else 0, 3, 1000, 0, 16, "Other"],
                [4, "SJS", "D", 0, 1, 1100, 0, 18, "Dee"],
            ],
            "gk": [
                [9001, "EDM", 1, 30, 27, 3600, "G1"],
                [9002, "SJS", 1, 28, 26, 3600, "G2"],
            ],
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


def _groups(path, drop=()):
    players = [
        {"nhlPlayerId": 1, "fullName": "Star", "team": "EDM", "opponent": "SJS",
         "homeAway": "AWAY", "position": "C"},
        {"nhlPlayerId": 2, "fullName": "Depth", "team": "EDM", "opponent": "SJS",
         "homeAway": "AWAY", "position": "C"},
    ]
    players = [row for row in players if row["nhlPlayerId"] not in drop]
    doc = {
        "date": "2026-11-14",
        "groups": [
            {"id": 1, "players": players},
            {"id": 2, "players": [
                {"nhlPlayerId": 3, "fullName": "Other", "team": "SJS", "opponent": "EDM",
                 "homeAway": "HOME", "position": "C"},
            ]},
            {"id": 3, "players": [
                {"nhlPlayerId": 4, "fullName": "Dee", "team": "SJS", "opponent": "EDM",
                 "homeAway": "HOME", "position": "D"},
            ]},
        ],
    }
    with open(path, "w") as handle:
        json.dump(doc, handle)


def _feed(final=False, scorers=()):
    def get_json(url):
        if "/stats/rest/" in url:
            return _stats_feed(url, pids=(1, 2, 3, 4, 5, 7, 99))
        if not url.endswith("/score/2026-11-14"):
            return {"games": []}
        state = "OFF" if final else "FUT"
        goals = [
            {"playerId": pid, "periodDescriptor": {"periodType": "REG"}}
            for pid in scorers
        ]
        return {"games": [{
            "id": 2026020200,
            "gameType": 2,
            "gameState": state,
            "homeTeam": {"abbrev": "EDM", "score": 2 if final else 0},
            "awayTeam": {"abbrev": "SJS", "score": 1 if final else 0},
            "goals": goals if final else [],
        }]}
    return get_json


def test_run_grades_the_latest_list_and_leaves_a_graded_day_alone(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_ENV", raising=False)
    raw = str(tmp_path / "raw")
    publish = str(tmp_path / "publish")
    groups = str(tmp_path / "groups.json")
    _write_raw(raw)
    _groups(groups)
    old = features.RAW
    try:
        code = run([
            "--date", "2026-11-14",
            "--groups", groups,
            "--publish", publish,
            "--raw", raw,
            "--no-refresh",
            "--no-grade",
        ], get_json=_feed(final=False))
        assert code == 0
        first = json.load(open(os.path.join(publish, "days", "2026-11-14.json")))
        assert first["snapshots"] == []
        assert first["morning"]["groups"][0]["pick"]["pids"] == first["groups"][0]["pick"]["pids"]
        morning_pids = list(first["groups"][0]["pick"]["pids"])
        assert first["groups"][0]["players"][0]["first_seen"]
        assert_public(first)
        drop = list(morning_pids)
        if drop == [1, 2] or drop == [2, 1]:
            drop = drop[:1]

        _groups(groups, drop=tuple(drop))
        # The game has not started, so dropping the morning pick is a real removal.
        code = run([
            "--date", "2026-11-14",
            "--groups", groups,
            "--publish", publish,
            "--raw", raw,
            "--no-refresh",
        ], get_json=_feed(final=False))
        assert code == 0
        removed = json.load(open(os.path.join(publish, "days", "2026-11-14.json")))
        assert removed["status"] == "pending"
        assert removed["groups"][0]["hit"] is None
        for pid in drop:
            assert pid not in removed["groups"][0]["pick"]["pids"]
            gone = [row for row in removed["groups"][0]["players"] if row["pid"] == pid][0]
            assert gone["available"] is False
            assert gone.get("game_started") is not True
        assert {row["pid"] for row in removed["snapshots"][0]["removed"]} == set(drop)
        assert removed["snapshots"][0]["started"] == []

        code = run([
            "--date", "2026-11-14",
            "--groups", groups,
            "--publish", publish,
            "--raw", raw,
            "--no-refresh",
        ], get_json=_feed(final=True, scorers=tuple(drop)))
        assert code == 0
        changed = json.load(open(os.path.join(publish, "days", "2026-11-14.json")))
        assert changed["status"] == "graded"
        assert changed["groups"][0]["hit"] == 0
        for pid in drop:
            assert pid not in changed["groups"][0]["pick"]["pids"]
        scored_morning = sum(1 for pid in morning_pids if pid in drop)
        assert changed["morning"]["groups"][0]["hit"] == round(
            scored_morning / float(len(morning_pids)), 4
        )
        assert changed["morning"]["groups"][0]["pick"]["pids"] == morning_pids
        for pid in drop:
            gone = [row for row in changed["groups"][0]["players"] if row["pid"] == pid][0]
            assert gone["available"] is False
            assert gone["scored"] == 1
            assert gone["first_seen"] == first["generated_at"]
            assert gone["last_seen"] == first["current_at"]
            assert gone["removed_at"]
            assert pid not in [row["pid"] for row in changed["lists"]["groups"][0]["players"]]
        assert {row["pid"] for row in changed["snapshots"][0]["removed"]} == set(drop)
        season = json.load(open(os.path.join(publish, "season.json")))
        assert season["summary"]["hits"] == round(sum(group["hit"] for group in changed["groups"]), 4)
        assert changed["groups"][0]["hit"] == 0

        frozen_hit = changed["groups"][0]["hit"]
        frozen_pick = list(changed["groups"][0]["pick"]["pids"])
        snap_count = len(changed["snapshots"])
        _groups(groups)
        code = run([
            "--date", "2026-11-14",
            "--groups", groups,
            "--publish", publish,
            "--raw", raw,
            "--no-refresh",
        ], get_json=_feed(final=True, scorers=tuple(drop)))
        assert code == 0
        kept = json.load(open(os.path.join(publish, "days", "2026-11-14.json")))
        assert kept["groups"][0]["hit"] == frozen_hit
        assert kept["groups"][0]["pick"]["pids"] == frozen_pick
        assert len(kept["snapshots"]) == snap_count
        assert kept["morning"]["groups"][0]["pick"]["pids"] == morning_pids
    finally:
        features.RAW = old
