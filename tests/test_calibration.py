"""Platt calibration of published logistic probabilities.

The sample slate is scored twice. Order and the pick follow the raw score.
probability.model is the adjusted value the page shows.
"""
import datetime as dt
import json
import math
import os
import subprocess
import time

import numpy as np
import pytest

import features
from job.calibration import (
    MIN_ROWS,
    MIN_SLOPE,
    PATH,
    CalibrationLockError,
    acquire_cron_lock,
    apply,
    apply_day,
    apply_scalar,
    backfill,
    cron_lock_path,
    enabled,
    load,
    published_consistent,
    refit,
    resolve,
)
from job.publish import publish_day
from job.run_daily import run
from job.score import score_groups
from job.snapshots import _retie
from tests.test_clones import _stats_feed


def _cal():
    loaded = load(PATH)
    assert loaded is not None
    return loaded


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


def _groups():
    return {
        "date": "2026-11-14",
        "groups": [
            {"id": 1, "players": [
                {"nhlPlayerId": 1, "fullName": "Star", "team": "EDM", "opponent": "SJS",
                 "homeAway": "AWAY", "position": "C"},
                {"nhlPlayerId": 2, "fullName": "Depth", "team": "EDM", "opponent": "SJS",
                 "homeAway": "AWAY", "position": "C"},
            ]},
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


def _score(raw, calibrate):
    old = features.RAW
    features.RAW = raw
    try:
        return score_groups("2026-11-14", _groups(), {"EDM": 1, "SJS": 0}, calibrate=calibrate)
    finally:
        features.RAW = old


def test_saved_map_matches_the_shipped_fit():
    cal = _cal()
    assert cal["a"] == 0.95172
    assert cal["b"] == 0.01926
    # 10% -> 11.2%, 30% -> 31.3%, 45% -> 45.7% on the page (one decimal).
    expect = {0.05: 0.0582, 0.10: 0.1119, 0.20: 0.2141, 0.30: 0.3128, 0.40: 0.4094, 0.45: 0.4572, 0.50: 0.5048}
    for raw, published in expect.items():
        got = apply_scalar(raw, cal)
        assert got == pytest.approx(published, abs=5e-5)
        assert round(got * 1000) / 10 == round(published * 1000) / 10
    grid = np.linspace(0.02, 0.55, 40)
    adjusted = apply(grid, cal)
    assert np.all(np.diff(adjusted) > 0)


def test_sample_date_before_and_after_keeps_order(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_NO_CALIBRATION", raising=False)
    raw = str(tmp_path / "raw")
    _write_raw(raw)
    plain = _score(raw, calibrate=False)
    adjusted = _score(raw, calibrate=True)
    assert plain["calibration"]["applied"] is False
    assert plain["calibration"]["source"] == "disabled"
    assert adjusted["calibration"]["applied"] is True
    assert adjusted["calibration"]["source"] == "saved"
    assert adjusted["calibration"]["a"] == 0.95172
    moved = False
    for plain_group, adj_group in zip(plain["groups"], adjusted["groups"]):
        assert [p["pid"] for p in plain_group["players"]] == [p["pid"] for p in adj_group["players"]]
        assert plain_group["pick"]["pids"] == adj_group["pick"]["pids"]
        raws = [p["probability"]["model_raw"] for p in adj_group["players"]]
        assert raws == sorted(raws, reverse=True)
        for plain_player, adj_player in zip(plain_group["players"], adj_group["players"]):
            raw_p = plain_player["probability"]["model"]
            assert plain_player["probability"]["model_raw"] == raw_p
            assert adj_player["probability"]["model_raw"] == raw_p
            published = apply_scalar(raw_p, _cal())
            assert adj_player["probability"]["model"] == pytest.approx(published, abs=1.5e-4)
            if adj_player["probability"]["model"] != raw_p:
                moved = True
        assert adj_group["pick"]["probability"] == adj_group["players"][0]["probability"]["model"]
    assert moved

    monkeypatch.setenv("TIMS_NO_CALIBRATION", "1")
    skipped = _score(raw, calibrate=None)
    for group in skipped["groups"]:
        for player in group["players"]:
            assert player["probability"]["model"] == player["probability"]["model_raw"]
    assert skipped["calibration"]["source"] == "disabled"
    assert enabled(True) is True
    assert enabled(False) is False
    assert enabled(None) is False


def test_missing_parameters_publish_the_raw_score(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_NO_CALIBRATION", raising=False)
    raw = str(tmp_path / "raw")
    _write_raw(raw)
    monkeypatch.setattr("job.calibration.PATH", str(tmp_path / "missing.json"))

    def boom(*args, **kwargs):
        raise RuntimeError("fit exploded")

    monkeypatch.setattr("job.calibration.refit", boom)
    old = features.RAW
    features.RAW = raw
    try:
        day = score_groups("2026-11-14", _groups(), {"EDM": 1, "SJS": 0}, calibrate=True)
    finally:
        features.RAW = old
    assert day["calibration"]["source"] == "raw"
    assert day["calibration"]["applied"] is False
    assert day["calibration"]["error"] == "refit failed"
    for group in day["groups"]:
        probs = []
        for player in group["players"]:
            assert player["probability"]["model"] == player["probability"]["model_raw"]
            probs.append(player["probability"]["model"])
        assert probs == sorted(probs, reverse=True)


def test_refit_uses_cache_and_rejects_a_short_season(tmp_path):
    raw = str(tmp_path / "raw")
    _write_raw(raw)
    old = features.RAW
    features.RAW = raw
    try:
        skaters, teams, goalies = features.load()
        builder = features.FeatureBuilder(skaters, teams, goalies)
        assert refit(skaters, builder, dt.date(2026, 11, 14), raw_dir=raw, min_rows=MIN_ROWS) is None
        first = refit(skaters, builder, dt.date(2025, 11, 1), raw_dir=raw, min_rows=8)
        assert first is not None
        assert first["a"] > 0
        assert first["n"] >= 8
        cache = json.load(open(os.path.join(raw, "calibration_cache.json")))
        assert cache["rows"]
        saved = cache["rows"][0]["p"]
        for row in cache["rows"]:
            row["p"] = 0.2
        with open(os.path.join(raw, "calibration_cache.json"), "w") as handle:
            json.dump(cache, handle)
        second = refit(skaters, builder, dt.date(2025, 11, 1), raw_dir=raw, min_rows=8)
        assert second["a"] != pytest.approx(first["a"], abs=1e-4) or second["b"] != pytest.approx(first["b"], abs=1e-4)
        cache["rows"][0]["p"] = saved
        # A changed model hash drops the corrupted cache and rebuilds.
        import job.calibration as calibration
        monkey_hash = "0" * 64

        def fake_hash():
            return monkey_hash

        original = calibration._model_hash
        calibration._model_hash = fake_hash
        try:
            third = refit(skaters, builder, dt.date(2025, 11, 1), raw_dir=raw, min_rows=8)
        finally:
            calibration._model_hash = original
        assert third["a"] == pytest.approx(first["a"], abs=1e-8)
        assert third["b"] == pytest.approx(first["b"], abs=1e-8)
    finally:
        features.RAW = old


def test_numpy_fit_stays_close_to_sklearn():
    pytest.importorskip("sklearn")
    from job.calibration import _fit_newton, _fit_sklearn

    rng = np.random.default_rng(0)
    raw = np.clip(rng.beta(2, 8, size=4000), 1e-4, 1 - 1e-4)
    logits = np.log(raw / (1 - raw))
    labels = (rng.random(len(raw)) < raw).astype(np.int64)
    sk_a, sk_b = _fit_sklearn(logits, labels)
    nw_a, nw_b = _fit_newton(logits, labels)
    assert sk_a == pytest.approx(nw_a, abs=1e-3)
    assert sk_b == pytest.approx(nw_b, abs=1e-3)


def test_retie_ranks_on_the_raw_score():
    high_raw = {
        "pid": 1, "name": "Raw", "team": "EDM", "opp": "SJS", "home": 1,
        "available": True, "pick": False,
        "probability": {"model": 0.10, "model_raw": 0.40},
    }
    high_shown = {
        "pid": 2, "name": "Shown", "team": "EDM", "opp": "SJS", "home": 1,
        "available": True, "pick": True,
        "probability": {"model": 0.50, "model_raw": 0.20},
    }
    players = [high_shown, high_raw]
    pick = _retie(players)
    assert [player["name"] for player in players] == ["Raw", "Shown"]
    assert pick["pids"] == [1]
    assert pick["probability"] == 0.10
    assert players[0]["pick"] is True


def test_backfill_is_idempotent_and_keeps_order(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_NO_CALIBRATION", raising=False)
    publish = str(tmp_path / "publish")
    raw = str(tmp_path / "raw")
    _write_raw(raw)
    day = {
        "schema": 1,
        "date": "2026-11-14",
        "status": "graded",
        "generated_at": "2026-11-14T10:00:00-05:00",
        "season": "2026-27",
        "model": "logistic",
        "methods": [{
            "id": "model",
            "label": "Logistic model (player form + matchup)",
            "kind": "probability",
            "description": "old",
        }],
        "groups": [{
            "id": 1,
            "status": "graded",
            "hit": 1,
            "top3_hits": 1,
            "random": 0.5,
            "n": 2,
            "scorers": ["Star"],
            "players": [
                {
                    "pid": 1, "name": "Star", "team": "EDM", "opp": "SJS", "home": 1,
                    "position": "C", "probability": {"model": 0.30, "ddh_style": 0.22},
                    "pick": True, "scored": 1, "goals": 1,
                },
                {
                    "pid": 2, "name": "Depth", "team": "EDM", "opp": "SJS", "home": 1,
                    "position": "C", "probability": {"model": 0.10, "ddh_style": 0.08},
                    "pick": False, "scored": 0, "goals": 0,
                },
            ],
            "pick": {
                "pids": [1], "name": "Star", "team": "EDM", "opp": "SJS", "home": 1,
                "probability": 0.30,
            },
            "method_picks": {
                "model": {
                    "pids": [1], "name": "Star", "team": "EDM", "opp": "SJS", "home": 1,
                    "probability": 0.30,
                }
            },
        }],
    }
    publish_day(publish, day, as_today=True)
    lines = []
    failed = backfill(publish, lines.append, raw_dir=raw)
    assert failed == 0
    saved = json.load(open(os.path.join(publish, "days", "2026-11-14.json")))
    players = saved["groups"][0]["players"]
    assert [player["pid"] for player in players] == [1, 2]
    assert saved["groups"][0]["hit"] == 1
    assert saved["groups"][0]["pick"]["pids"] == [1]
    assert players[0]["probability"]["model_raw"] == 0.30
    assert players[0]["probability"]["ddh_style"] == 0.22
    assert players[0]["probability"]["model"] == round(apply_scalar(0.30, _cal()), 4)
    assert players[1]["probability"]["model"] == round(apply_scalar(0.10, _cal()), 4)
    assert saved["groups"][0]["pick"]["probability"] == players[0]["probability"]["model"]
    assert saved["groups"][0]["method_picks"]["model"]["probability"] == players[0]["probability"]["model"]
    assert "scoring rate" in saved["methods"][0]["description"]
    assert saved["calibration"]["source"] == "saved"
    again = []
    assert backfill(publish, again.append, raw_dir=raw) == 0
    assert any("unchanged" in line for line in again)
    reread = json.load(open(os.path.join(publish, "days", "2026-11-14.json")))
    assert reread["groups"][0]["players"][0]["probability"] == players[0]["probability"]


def test_run_daily_can_disable_calibration(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_ENV", raising=False)
    monkeypatch.delenv("TIMS_NO_CALIBRATION", raising=False)
    raw = str(tmp_path / "raw")
    publish = str(tmp_path / "publish")
    groups = str(tmp_path / "groups.json")
    _write_raw(raw)
    with open(groups, "w") as handle:
        json.dump(_groups(), handle)

    def feed(url):
        if "/stats/rest/" in str(url):
            return _stats_feed(url, pids=(1, 2, 3, 4))
        if not str(url).endswith("/score/2026-11-14"):
            return {"games": []}
        return {"games": [{
            "id": 1, "gameType": 2, "gameState": "FUT",
            "homeTeam": {"abbrev": "EDM"}, "awayTeam": {"abbrev": "SJS"}, "goals": [],
        }]}

    code = run([
        "--date", "2026-11-14",
        "--groups", groups,
        "--publish", publish,
        "--raw", raw,
        "--no-refresh",
        "--no-grade",
        "--no-calibration",
    ], get_json=feed)
    assert code == 0
    today = json.load(open(os.path.join(publish, "today.json")))
    assert today["calibration"]["source"] == "disabled"
    for group in today["groups"]:
        for player in group["players"]:
            assert player["probability"]["model"] == player["probability"]["model_raw"]


def test_resolve_falls_back_to_the_repo_file(tmp_path):
    cal, info = resolve(None, None, dt.date(2026, 12, 10), raw_dir=str(tmp_path), calibrate=True)
    assert info["source"] == "saved"
    assert info["applied"] is True
    assert cal["a"] == 0.95172


def _pick(pid, name, raw, model_raw=None):
    block = {
        "pids": [pid],
        "name": name,
        "team": "EDM",
        "opp": "SJS",
        "home": 1,
        "probability": raw,
    }
    if model_raw is not None:
        block["model_raw"] = model_raw
    return block


def _split_day():
    """One player, four stored raws: current, morning, full day, snapshot."""
    return {
        "schema": 1,
        "date": "2026-11-22",
        "status": "graded",
        "generated_at": "2026-11-22T10:00:00-05:00",
        "season": "2026-27",
        "model": "logistic",
        "methods": [{
            "id": "model",
            "label": "Logistic model (player form + matchup)",
            "kind": "probability",
            "description": "old",
        }],
        "groups": [{
            "id": 2,
            "status": "graded",
            "hit": 1,
            "top3_hits": 1,
            "random": 0.5,
            "n": 1,
            "scorers": ["DeBrusk"],
            "players": [{
                "pid": 1, "name": "DeBrusk", "team": "EDM", "opp": "SJS", "home": 1,
                "position": "L", "probability": {"model": 0.28, "ddh_style": 0.22},
                "pick": True, "scored": 1, "goals": 1,
            }],
            "pick": _pick(1, "DeBrusk", 0.28),
            "method_picks": {
                "model": _pick(1, "DeBrusk", 0.28),
                "ddh_style": _pick(1, "DeBrusk", 0.50),
            },
            "full_day": {
                "id": 2,
                "hit": 0,
                "pick": _pick(1, "DeBrusk", 0.22),
                "method_picks": {"model": _pick(1, "DeBrusk", 0.22)},
                "players": [{
                    "pid": 1, "name": "DeBrusk", "team": "EDM", "opp": "SJS", "home": 1,
                    "probability": {"model": 0.22},
                    "pick": True, "scored": 0, "goals": 0,
                }],
            },
        }],
        "morning": {
            "at": "2026-11-22T08:00:00-05:00",
            "groups": [{
                "id": 2,
                "hit": 1,
                "players": [{"pid": 1, "name": "DeBrusk", "team": "EDM"}],
                "pick": _pick(1, "DeBrusk", 0.32),
                "method_picks": {"model": _pick(1, "DeBrusk", 0.32)},
            }],
        },
        "full_day": {
            "groups": [{
                "id": 2,
                "hit": 0,
                "pick": _pick(1, "DeBrusk", 0.15),
                "method_picks": {"model": _pick(1, "DeBrusk", 0.15)},
            }],
        },
        "snapshots": [{
            "time": "2026-11-22T12:00:00-05:00",
            "added": [],
            "removed": [],
            "groups": [{
                "id": 2,
                "hit": None,
                "pick": _pick(1, "DeBrusk", 0.05, model_raw=0.18),
                "method_picks": {"model": _pick(1, "DeBrusk", 0.05, model_raw=0.18)},
            }],
        }],
    }


def _expected(raw):
    return round(apply_scalar(raw, _cal()), 4)


def test_backfill_uses_each_blocks_own_raw(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_NO_CALIBRATION", raising=False)
    publish = str(tmp_path / "publish")
    raw = str(tmp_path / "raw")
    _write_raw(raw)
    publish_day(publish, _split_day(), as_today=True)
    lines = []
    assert backfill(publish, lines.append, raw_dir=raw) == 0
    saved = json.load(open(os.path.join(publish, "days", "2026-11-22.json")))
    current = saved["groups"][0]
    morning = saved["morning"]["groups"][0]
    overlay = current["full_day"]
    later = saved["full_day"]["groups"][0]
    snap = saved["snapshots"][0]["groups"][0]
    # Current list and the morning block keep different raws.
    assert current["players"][0]["probability"]["model_raw"] == 0.28
    assert current["players"][0]["probability"]["model"] == _expected(0.28)
    assert current["players"][0]["probability"]["ddh_style"] == 0.22
    assert current["pick"]["model_raw"] == 0.28
    assert current["pick"]["probability"] == _expected(0.28)
    assert current["method_picks"]["model"]["probability"] == _expected(0.28)
    assert current["method_picks"]["ddh_style"]["probability"] == 0.50
    assert morning["pick"]["model_raw"] == 0.32
    assert morning["pick"]["probability"] == _expected(0.32)
    assert morning["method_picks"]["model"]["model_raw"] == 0.32
    assert morning["method_picks"]["model"]["probability"] == _expected(0.32)
    assert morning["pick"]["probability"] != current["pick"]["probability"]
    assert morning["pick"]["pids"] == [1]
    assert morning["hit"] == 1
    assert overlay["pick"]["model_raw"] == 0.22
    assert overlay["pick"]["probability"] == _expected(0.22)
    assert overlay["players"][0]["probability"]["model"] == _expected(0.22)
    assert overlay["players"][0]["probability"]["model_raw"] == 0.22
    assert later["pick"]["probability"] == _expected(0.15)
    assert later["pick"]["model_raw"] == 0.15
    # An older block that already stored model_raw ignores its stale probability.
    assert snap["pick"]["model_raw"] == 0.18
    assert snap["pick"]["probability"] == _expected(0.18)
    assert snap["pick"]["probability"] != _expected(0.05)
    assert published_consistent(saved, _cal())
    again = []
    assert backfill(publish, again.append, raw_dir=raw) == 0
    assert any("unchanged" in line for line in again)


def test_consistency_check_covers_snapshots_not_only_top_level():
    day = _split_day()
    apply_day(day, _cal())
    assert published_consistent(day, _cal())
    # Top-level groups still match. Only the morning block is wrong, which
    # is the value a current-list lookup would have written.
    day["morning"]["groups"][0]["pick"]["probability"] = day["groups"][0]["pick"]["probability"]
    assert published_consistent(day, _cal()) is False
    day["morning"]["groups"][0]["pick"]["probability"] = _expected(0.32)
    day["snapshots"][0]["groups"][0]["pick"]["probability"] = _expected(0.28)
    assert published_consistent(day, _cal()) is False
    day["snapshots"][0]["groups"][0]["pick"]["probability"] = _expected(0.18)
    day["groups"][0]["full_day"]["method_picks"]["model"]["probability"] = 0.01
    assert published_consistent(day, _cal()) is False


def test_backfill_refuses_a_mismatched_snapshot(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_NO_CALIBRATION", raising=False)
    publish = str(tmp_path / "publish")
    raw = str(tmp_path / "raw")
    _write_raw(raw)
    original = _split_day()
    publish_day(publish, original, as_today=False)
    before = json.load(open(os.path.join(publish, "days", "2026-11-22.json")))

    real = apply_day

    def twist(day, cal):
        real(day, cal)
        day["snapshots"][0]["groups"][0]["pick"]["probability"] = day["groups"][0]["pick"]["probability"]
        return day

    monkeypatch.setattr("job.calibration.apply_day", twist)
    lines = []
    assert backfill(publish, lines.append, raw_dir=raw) == 1
    assert any("does not match" in line for line in lines)
    saved = json.load(open(os.path.join(publish, "days", "2026-11-22.json")))
    assert saved["groups"][0]["players"][0]["probability"]["model"] == before["groups"][0]["players"][0]["probability"]["model"]
    assert saved["morning"]["groups"][0]["pick"]["probability"] == 0.32
    assert "model_raw" not in saved["morning"]["groups"][0]["pick"]


def test_nan_raw_is_left_unchanged():
    cal = _cal()
    out = apply(np.array([float("nan"), 0.30, float("inf")]), cal)
    assert math.isnan(out[0])
    assert out[1] == pytest.approx(apply_scalar(0.30, cal))
    assert math.isfinite(out[2])
    from job.calibration import _calibrate_pick_block, _calibrate_player

    player = {"pid": 1, "name": "Star", "probability": {"model": 0.30, "model_raw": float("nan")}}
    assert _calibrate_player(player, cal) is False
    assert player["probability"]["model"] == 0.30
    missing = {"pid": 2, "name": "Other", "probability": {"model": float("nan")}}
    assert _calibrate_player(missing, cal) is False
    assert "model_raw" not in missing["probability"]
    assert math.isnan(missing["probability"]["model"])
    block = {"pids": [1], "name": "Star", "probability": 0.41, "model_raw": float("nan")}
    assert _calibrate_pick_block(block, cal) is False
    assert block["probability"] == 0.41


def test_shallow_slope_falls_back_to_the_saved_fit(tmp_path, monkeypatch):
    assert MIN_SLOPE == 0.2
    raw = str(tmp_path / "raw")
    _write_raw(raw)
    old = features.RAW
    features.RAW = raw
    monkeypatch.setattr("job.calibration._fit_coefficients", lambda logits, labels: (0.19, 0.0))
    try:
        skaters, teams, goalies = features.load()
        builder = features.FeatureBuilder(skaters, teams, goalies)
        when = dt.date(2025, 11, 1)
        assert refit(skaters, builder, when, raw_dir=raw, min_rows=8) is None
        assert not os.path.exists(os.path.join(raw, "calibration.json"))
        cal, info = resolve(skaters, builder, when, raw_dir=raw, calibrate=True)
        assert info["source"] == "saved"
        assert info["applied"] is True
        assert cal["a"] == 0.95172
        monkeypatch.setattr("job.calibration._fit_coefficients", lambda logits, labels: (MIN_SLOPE, -0.01))
        fitted = refit(skaters, builder, when, raw_dir=raw, min_rows=8)
        assert fitted is not None
        assert fitted["a"] == MIN_SLOPE
    finally:
        features.RAW = old


def test_cron_lock_matches_flock_and_blocks_a_second_holder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = cron_lock_path()
    assert path == os.path.join(str(tmp_path), "tims-hockey", "logs", "cron.lock")
    held = acquire_cron_lock()
    try:
        blocked = subprocess.run(["flock", "-n", path, "true"], capture_output=True, text=True)
        assert blocked.returncode != 0
        with pytest.raises(CalibrationLockError, match="cron.lock is held"):
            acquire_cron_lock()
    finally:
        held.close()
    opened = subprocess.run(["flock", "-n", path, "true"], capture_output=True, text=True)
    assert opened.returncode == 0
    proc = subprocess.Popen(["flock", path, "sleep", "30"])
    try:
        caught = False
        deadline = time.time() + 3
        while time.time() < deadline:
            try:
                extra = acquire_cron_lock()
            except CalibrationLockError:
                caught = True
                break
            else:
                extra.close()
                time.sleep(0.05)
        assert caught
        with pytest.raises(CalibrationLockError):
            acquire_cron_lock()
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_backfill_command_fails_while_the_cron_lock_is_held(tmp_path, monkeypatch):
    monkeypatch.delenv("TIMS_NO_CALIBRATION", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    publish = str(tmp_path / "publish")
    raw_dir = str(tmp_path / "raw")
    _write_raw(raw_dir)
    day = _split_day()
    publish_day(publish, day, as_today=True)
    held = acquire_cron_lock()
    try:
        code = run([
            "--publish", publish,
            "--raw", raw_dir,
            "--backfill-calibration",
            "--no-refresh",
        ])
        assert code == 1
    finally:
        held.close()
    saved = json.load(open(os.path.join(publish, "days", "2026-11-22.json")))
    assert saved["morning"]["groups"][0]["pick"]["probability"] == 0.32
    assert "model_raw" not in saved["groups"][0]["players"][0]["probability"]
    code = run([
        "--publish", publish,
        "--raw", raw_dir,
        "--backfill-calibration",
        "--no-refresh",
    ])
    assert code == 0
    saved = json.load(open(os.path.join(publish, "days", "2026-11-22.json")))
    assert saved["morning"]["groups"][0]["pick"]["model_raw"] == 0.32
    assert saved["morning"]["groups"][0]["pick"]["probability"] == _expected(0.32)
    assert saved["groups"][0]["players"][0]["probability"]["model"] == _expected(0.28)
