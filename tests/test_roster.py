"""Current-roster badges. Picks and probabilities stay as they are."""
from job.roster import (
    LANDING_URL,
    ROSTER_URL,
    apply_roster_status,
    is_off_roster,
    minor_assignment,
    season_id_for,
)
from job.snapshots import retie_open_picks, _retie


def _day():
    return {
        "date": "2026-12-07",
        "season": "2026-27",
        "groups": [
            {
                "id": 3,
                "pick": {"pids": [8483752], "name": "Dominic James"},
                "players": [
                    {
                        "pid": 8483752,
                        "name": "Dominic James",
                        "team": "TBL",
                        "pick": True,
                        "probability": {"model": 0.1271},
                    },
                    {
                        "pid": 8482663,
                        "name": "Dylan Duke",
                        "team": "TBL",
                        "pick": False,
                        "probability": {"model": 0.094},
                    },
                ],
            }
        ],
    }


def _tbl_roster(*ids):
    return {
        "forwards": [{"id": pid, "sweaterNumber": i, "firstName": {"default": "X"}, "lastName": {"default": "Y"}} for i, pid in enumerate(ids, 1)],
        "defensemen": [],
        "goalies": [],
    }


def _duke_landing():
    return {
        "playerId": 8482663,
        "currentTeamAbbrev": "TBL",
        "seasonTotals": [
            {
                "season": 20262027,
                "leagueAbbrev": "NHL",
                "gameTypeId": 2,
                "gamesPlayed": 1,
                "teamName": {"default": "Tampa Bay Lightning"},
            },
            {
                "season": 20262027,
                "leagueAbbrev": "AHL",
                "gameTypeId": 2,
                "gamesPlayed": 20,
                "teamName": {"default": "Syracuse Crunch"},
            },
        ],
    }


def test_season_id_and_ahl_note():
    assert season_id_for({"date": "2026-12-07"}) == 20262027
    assert minor_assignment(_duke_landing(), 20262027) == "AHL, Syracuse Crunch"
    assert minor_assignment(_duke_landing(), 20252026) == ""
    nhl_only = {"seasonTotals": [{"season": 20262027, "leagueAbbrev": "NHL", "gameTypeId": 2, "teamName": {"default": "Tampa Bay Lightning"}}]}
    assert minor_assignment(nhl_only, 20262027) == ""


def test_marks_off_roster_player_and_leaves_picks():
    calls = []

    def getter(url):
        calls.append(url)
        if url == ROSTER_URL % "TBL":
            return _tbl_roster(8483752, 8478519)
        if url == LANDING_URL % 8482663:
            return _duke_landing()
        raise AssertionError(url)

    day = _day()
    assert apply_roster_status(day, getter) == 1
    james, duke = day["groups"][0]["players"]
    assert james["roster"] == {"status": "on_roster"}
    assert duke["roster"] == {
        "status": "not_on_roster",
        "label": "Not on NHL roster",
        "detail": "AHL, Syracuse Crunch",
        "source": "nhl",
    }
    assert day["groups"][0]["pick"]["name"] == "Dominic James"
    assert james["pick"] is True
    assert duke["pick"] is False
    assert james["probability"]["model"] == 0.1271
    assert any(url.endswith("/roster/TBL/current") for url in calls)
    assert any("/player/8482663/landing" in url for url in calls)
    # On-roster players do not trigger a landing fetch.
    assert not any("/player/8483752/landing" in url for url in calls)


def test_feed_failure_leaves_existing_roster_and_picks():
    day = _day()
    day["groups"][0]["players"][1]["roster"] = {
        "status": "not_on_roster",
        "label": "Not on NHL roster",
        "detail": "kept",
        "source": "nhl",
    }

    def getter(url):
        raise RuntimeError("network down")

    assert apply_roster_status(day, getter) is None
    assert day["groups"][0]["players"][1]["roster"]["detail"] == "kept"
    assert day["groups"][0]["players"][0]["pick"] is True


def test_recalled_player_clears_off_roster_badge():
    day = _day()
    day["groups"][0]["players"][1]["roster"] = {
        "status": "not_on_roster",
        "label": "Not on NHL roster",
        "detail": "AHL, Syracuse Crunch",
        "source": "nhl",
    }

    def getter(url):
        if url == ROSTER_URL % "TBL":
            return _tbl_roster(8483752, 8482663)
        raise AssertionError(url)

    assert apply_roster_status(day, getter) == 0
    assert day["groups"][0]["players"][1]["roster"] == {"status": "on_roster"}
    assert day["groups"][0]["players"][1]["pick"] is False



def _group_for_retie():
    james = {
        "pid": 8483752,
        "name": "Dominic James",
        "team": "TBL",
        "opp": "CBJ",
        "home": 1,
        "available": True,
        "pick": False,
        "probability": {"model": 0.10, "ddh_style": 0.16},
        "rank": {"hch_style": 2},
        "style": {"goals_per_game": 0.2},
        "start": "2026-12-08T00:00:00+00:00",
        "roster": {"status": "on_roster"},
    }
    duke = {
        "pid": 8482663,
        "name": "Dylan Duke",
        "team": "TBL",
        "opp": "CBJ",
        "home": 1,
        "available": True,
        "pick": True,
        "probability": {"model": 0.20, "ddh_style": 0.30},
        "rank": {"hch_style": 1},
        "style": {"goals_per_game": 0.5},
        "start": "2026-12-08T00:00:00+00:00",
        "roster": {
            "status": "not_on_roster",
            "label": "Not on NHL roster",
            "detail": "AHL, Syracuse Crunch",
            "source": "nhl",
        },
    }
    return {
        "id": 3,
        "status": "pending",
        "pick": {"pids": [8482663], "name": "Dylan Duke", "probability": 0.20},
        "players": [duke, james],
        "method_picks": {},
    }


def test_retie_skips_off_roster_and_keeps_tile_data():
    group = _group_for_retie()
    day = {"date": "2026-12-07", "status": "pending", "groups": [group], "morning": {"groups": []}}
    assert is_off_roster(group["players"][0]) is True
    assert retie_open_picks(day) == 1
    assert group["pick"]["pids"] == [8483752]
    assert group["pick"]["name"] == "Dominic James"
    assert group["pick"]["start"] == "2026-12-08T00:00:00+00:00"
    by_name = {p["name"]: p for p in group["players"]}
    assert by_name["Dylan Duke"]["pick"] is False
    assert by_name["Dominic James"]["pick"] is True
    # Still on the list, same probabilities, still off roster.
    assert by_name["Dylan Duke"]["available"] is True
    assert by_name["Dylan Duke"]["probability"]["model"] == 0.20
    assert by_name["Dylan Duke"]["roster"]["status"] == "not_on_roster"
    # Display order still ranks him by model probability.
    assert [p["name"] for p in group["players"]][0] == "Dylan Duke"
    assert group["method_picks"]["model"]["pids"] == [8483752]
    assert group["method_picks"]["ddh_style"]["pids"] == [8483752]
    assert group["method_picks"]["hch_style"]["pids"] == [8483752]


def test_retie_leaves_graded_and_locked_groups():
    graded = _group_for_retie()
    graded["status"] = "graded"
    locked = _group_for_retie()
    locked["id"] = 2
    locked["pick"]["locked"] = True
    day = {"date": "2026-12-07", "status": "pending", "groups": [graded, locked]}
    assert retie_open_picks(day) == 0
    assert graded["pick"]["pids"] == [8482663]
    assert locked["pick"]["pids"] == [8482663]


def test_retie_without_off_roster_keeps_the_leader():
    group = _group_for_retie()
    group["players"][0]["roster"] = {"status": "on_roster"}
    day = {"date": "2026-12-07", "status": "pending", "groups": [group]}
    assert retie_open_picks(day) == 0 or group["pick"]["pids"] == [8482663]
    assert group["pick"]["pids"] == [8482663]
    assert group["players"][0]["pick"] is True
