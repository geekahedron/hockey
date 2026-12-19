"""NHL stats/rest query shapes accepted since the 2026-12-17 API change.

The API now answers 400 "Unsupported request (...)" unless sort is present as
compact JSON on an allowed key, cayenneExp clauses are in canonical order,
seasonId is not an equality and is not mixed with gameDate, and a gameDate
upper bound carries " 23:59:59". These tests pin the URLs the job builds.
"""
import json
import sys
import os
import urllib.parse

from clones import live_features

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "model"))
import fetch_pptoi  # noqa: E402


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)


def _compact(value):
    return json.dumps(value, separators=(",", ":"))


class _Stop(Exception):
    pass


def test_pptoi_window_uses_canonical_date_filter_and_compact_sort(monkeypatch):
    seen = []

    def fake_get(url):
        seen.append(url)
        return {"data": [], "total": 0}

    monkeypatch.setattr(fetch_pptoi, "get", fake_get)
    fetch_pptoi.window((2026, "2026-12-15", "2026-12-16"))
    assert len(seen) == 1
    query = _query(seen[0])
    assert query["cayenneExp"] == ['gameDate<="2026-12-16 23:59:59" and gameDate>="2026-12-15" and gameTypeId=2']
    assert query["sort"] == [_compact([
        {"property": "gameId", "direction": "ASC"},
        {"property": "playerId", "direction": "ASC"},
    ])]
    assert " " not in query["sort"][0]


def _capture(path, is_aggregate):
    seen = []

    def fetch(url):
        seen.append(url)
        raise _Stop()

    try:
        live_features._paged_rows(path, live_features._range(2026, "2026-12-16"), fetch, is_aggregate)
    except _Stop:
        pass
    return _query(seen[0])


def test_live_features_range_is_canonical_and_ends_at_2359():
    assert live_features._range(2026, "2026-12-16") == (
        'gameDate<="2026-12-16 23:59:59" and gameDate>="2026-08-01" and gameTypeId=2'
    )
    assert live_features._range(2025) == (
        'gameDate<="2026-07-31 23:59:59" and gameDate>="2025-08-01" and gameTypeId=2'
    )


def test_live_features_skater_reports_sort_by_player_id():
    for path in ("skater/summary", "skater/timeonice"):
        query = _capture(path, True)
        assert query["sort"] == [_compact([{"property": "playerId", "direction": "ASC"}])]
        assert query["limit"] == ["100"]


def test_live_features_team_report_sorts_by_team_id():
    query = _capture("team/summary", False)
    assert query["sort"] == [_compact([{"property": "teamId", "direction": "ASC"}])]
