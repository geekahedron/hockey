"""Calendar-month rollup for the season tracker."""
from job.publish import build_season, months_from_days


def _day(date, picks, hits, status="graded"):
    groups = []
    for i in range(picks):
        hit = None
        if status == "graded" and picks:
            # Put the leftover fraction on the last group.
            if i < picks - 1:
                piece = int(hits // 1) and 0  # placeholder
                piece = 0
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
    # assign hits across groups for the model (and clones, same)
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
        "season": "2026-27",
        "methods": [
            {"id": "model", "label": "Logistic model (player form + matchup)", "kind": "probability"},
            {"id": "ddh_style", "label": "Scoring-rate estimate", "kind": "probability"},
            {"id": "hch_style", "label": "Goals per game", "kind": "rank"},
        ],
        "groups": groups,
    }


def test_months_from_days_marks_current_month_to_date():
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


def test_months_skip_pending_and_no_games_and_keep_half_hits():
    months = months_from_days([
        {"date": "2026-09-29", "picks": 3, "hits": 1.5},
        {"date": "2026-09-30", "picks": 0, "hits": None, "status": "no_games"},
        {"date": "2026-11-20", "picks": 0, "hits": None, "status": "pending"},
    ], as_of="2026-11-20")
    assert len(months) == 1
    assert months[0]["id"] == "2026-09"
    assert months[0]["hits"] == 1.5
    assert months[0]["to_date"] is False
    assert months[0]["display_label"] == "September"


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
        "September", "October", "November (to date)"
    ]
    assert model[-1]["to_date"] is True
    assert model[0]["days"] == 2 and model[0]["picks"] == 6 and model[0]["hits"] == 2
    assert model[1]["days"] == 1 and model[1]["hits"] == 0
    assert model[2]["days"] == 1 and model[2]["picks"] == 3 and model[2]["hits"] == 2
    # Hits sum to the season summary.
    assert sum(row["hits"] for row in model) == season["summary"]["hits"]
    assert sum(row["picks"] for row in model) == season["summary"]["picks"]
    assert sum(row["days"] for row in model) == season["summary"]["days"]
    # Same days for the other methods in this fixture.
    assert estimate == model
    assert goals == model
    # Past months are not to-date when as_of is later.
    later = build_season(days, as_of="2027-01-01")
    assert all(not row["to_date"] for row in later["months"])
    assert later["months"][-1]["display_label"] == "November"
