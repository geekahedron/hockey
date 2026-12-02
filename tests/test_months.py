"""Tims monthly-period rollup for the season tracker."""
from job.publish import build_season, months_from_days


def _day(date, picks, hits, status="graded", phase="regular"):
    groups = []
    for i in range(picks):
        groups.append({
            "id": i + 1,
            "status": status,
            "pick": {"name": "P%s" % (i + 1), "pids": [i + 1], "probability": 0.2},
            "hit": 0,
            "top3_hits": 0,
            "random": 0.3,
            "n": 5,
            "scorers": [],
            "players": [{"pid": i + 1, "name": "P%s" % (i + 1)}],
            "method_picks": {
                "model": {"name": "P%s" % (i + 1), "pids": [i + 1], "hit": 0, "top3_hits": 0, "probability": 0.2},
                "ddh_style": {"name": "P%s" % (i + 1), "pids": [i + 1], "hit": 0, "top3_hits": 0, "probability": 0.2},
                "hch_style": {"name": "P%s" % (i + 1), "pids": [i + 1], "hit": 0, "top3_hits": 0, "rank": 1},
            },
        })
    remaining = float(hits)
    for group in groups:
        piece = 1.0 if remaining >= 1 else remaining
        if remaining <= 0:
            piece = 0.0
        remaining = max(0.0, remaining - piece)
        group["hit"] = piece
        group["pick"]["hit"] = piece
        for mid in group["method_picks"]:
            group["method_picks"][mid]["hit"] = piece
    return {
        "date": date,
        "status": status,
        "phase": phase,
        "season": "2026-27",
        "methods": [
            {"id": "model", "label": "Logistic model (player form + matchup)", "kind": "probability"},
            {"id": "ddh_style", "label": "Scoring-rate estimate", "kind": "probability"},
            {"id": "hch_style", "label": "Goals per game", "kind": "rank"},
        ],
        "groups": groups,
    }


def test_months_from_days_marks_current_period_to_date():
    days = [
        {"date": "2026-10-31", "picks": 3, "hits": 1},
        {"date": "2026-11-01", "picks": 3, "hits": 0},
        {"date": "2026-11-15", "picks": 3, "hits": 2},
        {"date": "2026-12-01", "picks": 3, "hits": 3},
        {"date": "2026-12-02", "picks": 0, "hits": None, "status": "pending"},
    ]
    months = months_from_days(days, as_of="2026-12-02")
    assert [row["id"] for row in months] == ["2026-10", "2026-11", "2026-12"]
    oct_ = months[0]
    assert oct_["label"] == "October"
    assert oct_["display_label"] == "October"
    assert oct_["to_date"] is False
    assert oct_["days"] == 1 and oct_["picks"] == 3 and oct_["hits"] == 1
    assert oct_["hit_rate"] == 0.3333
    nov = months[1]
    assert nov["label"] == "November"
    assert nov["to_date"] is False
    assert nov["days"] == 2 and nov["picks"] == 6 and nov["hits"] == 2
    assert nov["hit_rate"] == 0.3333
    dec = months[2]
    assert dec["label"] == "December"
    assert dec["display_label"] == "December (to date)"
    assert dec["to_date"] is True
    assert dec["days"] == 1 and dec["picks"] == 3 and dec["hits"] == 3
    assert dec["hit_rate"] == 1.0


def test_opening_days_fold_into_october():
    months = months_from_days([
        {"date": "2026-09-29", "picks": 3, "hits": 1},
        {"date": "2026-09-30", "picks": 3, "hits": 0.5},
        {"date": "2026-10-01", "picks": 3, "hits": 1},
        {"date": "2026-09-28", "picks": 0, "hits": None, "status": "no_games"},
    ], as_of="2026-10-15")
    assert len(months) == 1
    row = months[0]
    assert row["id"] == "2026-10"
    assert row["label"] == "October (incl. Sep 29\u201330)"
    assert row["display_label"] == "October (incl. Sep 29\u201330) (to date)"
    assert row["to_date"] is True
    assert row["days"] == 3 and row["picks"] == 9 and row["hits"] == 2.5
    # September as_of is still the October period.
    early = months_from_days([
        {"date": "2026-09-29", "picks": 3, "hits": 1},
        {"date": "2026-09-30", "picks": 3, "hits": 1},
    ], as_of="2026-09-30")
    assert early[0]["id"] == "2026-10"
    assert early[0]["to_date"] is True
    assert early[0]["display_label"] == "October (incl. Sep 29\u201330) (to date)"


def test_months_skip_pending_and_no_games_and_keep_half_hits():
    months = months_from_days([
        {"date": "2026-09-29", "picks": 3, "hits": 1.5},
        {"date": "2026-09-30", "picks": 0, "hits": None, "status": "no_games"},
        {"date": "2026-11-20", "picks": 0, "hits": None, "status": "pending"},
    ], as_of="2026-11-20")
    assert len(months) == 1
    assert months[0]["id"] == "2026-10"
    assert months[0]["hits"] == 1.5
    assert months[0]["to_date"] is False
    assert months[0]["label"] == "October (incl. Sep 29)"
    assert months[0]["display_label"] == "October (incl. Sep 29)"


def test_april_regular_folds_into_march_playoffs_stay_separate():
    months = months_from_days([
        {"date": "2027-03-31", "picks": 3, "hits": 1, "phase": "regular"},
        {"date": "2027-04-02", "picks": 3, "hits": 2, "phase": "regular"},
        {"date": "2027-04-12", "picks": 3, "hits": 1, "phase": "regular"},
        {"date": "2027-04-19", "picks": 3, "hits": 3, "phase": "playoffs"},
        {"date": "2027-04-21", "picks": 3, "hits": 0, "phase": "playoffs"},
    ], as_of="2027-04-12")
    assert [row["id"] for row in months] == ["2027-03", "playoffs"]
    march = months[0]
    assert march["label"] == "March (incl. Apr 2\u201312)"
    assert march["display_label"] == "March (incl. Apr 2\u201312) (to date)"
    assert march["to_date"] is True
    assert march["phase"] == "regular"
    assert march["days"] == 3 and march["picks"] == 9 and march["hits"] == 4
    playoffs = months[1]
    assert playoffs["label"] == "Playoffs"
    assert playoffs["to_date"] is False
    assert playoffs["days"] == 2 and playoffs["picks"] == 6 and playoffs["hits"] == 3
    later = months_from_days([
        {"date": "2027-03-31", "picks": 3, "hits": 1, "phase": "regular"},
        {"date": "2027-04-12", "picks": 3, "hits": 1, "phase": "regular"},
        {"date": "2027-04-19", "picks": 3, "hits": 1, "phase": "playoffs"},
    ], as_of="2027-04-21")
    assert later[0]["to_date"] is False
    assert later[0]["display_label"] == "March (incl. Apr 12)"
    assert later[1]["id"] == "playoffs"
    assert later[1]["to_date"] is True
    assert later[1]["display_label"] == "Playoffs (to date)"


def test_build_season_includes_months_for_each_method():
    days = [
        _day("2026-09-29", 3, 1),
        _day("2026-09-30", 3, 1),
        _day("2026-10-01", 3, 0),
        {"date": "2026-10-02", "status": "no_games", "season": "2026-27", "groups": [], "methods": []},
        _day("2026-11-01", 3, 2),
    ]
    season = build_season(days, as_of="2026-11-15")
    assert "months" in season
    model = season["by_method"]["model"]["months"]
    estimate = season["by_method"]["ddh_style"]["months"]
    goals = season["by_method"]["hch_style"]["months"]
    assert season["months"] == model
    assert [row["display_label"] for row in model] == [
        "October (incl. Sep 29\u201330)", "November (to date)"
    ]
    assert model[0]["id"] == "2026-10"
    assert model[-1]["to_date"] is True
    assert model[0]["days"] == 3 and model[0]["picks"] == 9 and model[0]["hits"] == 2
    assert model[1]["days"] == 1 and model[1]["picks"] == 3 and model[1]["hits"] == 2
    assert sum(row["hits"] for row in model) == season["summary"]["hits"]
    assert sum(row["picks"] for row in model) == season["summary"]["picks"]
    assert sum(row["days"] for row in model) == season["summary"]["days"]
    assert estimate == model
    assert goals == model
    # Phase is copied onto tracker days so later rebuilds can split playoffs.
    assert {day["phase"] for day in season["days"]} == {"regular"}
    later = build_season(days, as_of="2027-01-01")
    assert all(not row["to_date"] for row in later["months"])
    assert later["months"][-1]["display_label"] == "November"
