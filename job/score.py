"""Score one day's normalized pick groups with the frozen logistic model.

Probabilities come from model/logistic_json.py (numpy only). The joblib
pipeline is not loaded. Feature construction is features.FeatureBuilder;
this module does not change those formulas.

Published model probabilities are then Platt-scaled (job/calibration.py).
Players are still sorted and picked by the raw probability, which is kept
on probability.model_raw. probability.model is the calibrated value the
page shows. TIMS_NO_CALIBRATION=1 or calibrate=False skips that step.

Published players carry a probability object keyed by method id. "model"
is the frozen logistic probability. "ddh_style" is the scoring-rate estimate
(also a probability). The goals-per-game ranking lives on ``rank.hch_style``
and ``style``, because it is not a probability. Neither extra method is
another site's published number. The public labels do not use those sites'
names.
"""
import datetime as dt
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MODEL = os.path.join(_ROOT, "model")
if _MODEL not in sys.path:
    sys.path.insert(0, _MODEL)

from job.refresh import season_year

# Plug-in list. The page renders one column per entry.
# "model" is the frozen logistic probability. The other two are computed
# from public NHL season totals. Do not put another site's published
# percentages, ranks, or picks in this list.
class ScoreError(Exception):
    pass


METHODS = [
    {
        "id": "model",
        "label": "Logistic model (player form + matchup)",
        "kind": "probability",
        "description": (
            "Probability of at least one non-shootout goal, adjusted to "
            "this season's scoring rate. Shrunk player goals, shots, and "
            "ice time, plus the opponent, home or away, and rest."
        ),
    },
    {
        "id": "ddh_style",
        "label": "Scoring-rate estimate",
        "kind": "probability",
        "description": (
            "Even-strength and power-play scoring rates times expected ice time, "
            "adjusted for the opponent, home or away, and rest. "
            "An estimate from public NHL totals, not another site's rating."
        ),
    },
    {
        "id": "hch_style",
        "label": "Goals per game",
        "kind": "rank",
        "description": (
            "Ranked by this season's goals per game. "
            "Ties break toward the lower player id."
        ),
    },
]


def _as_date(when):
    if isinstance(when, dt.datetime):
        return when.date()
    if isinstance(when, dt.date):
        return when
    return dt.date.fromisoformat(str(when)[:10])


def _stamp():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def season_label(when):
    year = season_year(when)
    return "%d-%02d" % (year, (year + 1) % 100)


def schedule_map(payload):
    """Map team abbrev -> 1 home, 0 away, from an NHL score document."""
    out = {}
    if not isinstance(payload, dict):
        return out
    for game in payload.get("games") or []:
        if game.get("gameType") not in (None, 2, "2"):
            continue
        home = (game.get("homeTeam") or {}).get("abbrev")
        away = (game.get("awayTeam") or {}).get("abbrev")
        if home:
            out[home] = 1
        if away:
            out[away] = 0
    return out


def _round_prob(value):
    return round(float(value), 4)


def score_groups(when, groups, schedule, clone_fetch=None, calibrate=None):
    """Return a pending day document. ``schedule`` is abbrev -> 1/0.

    Players marked unavailable are left out. A player with no team or
    opponent is skipped and named in ``skipped`` (names only).

    ``clone_fetch(date, players)`` returns public-NHL feature rows for the
    two extra methods. The logistic probabilities are computed first and are
    not read back from those rows. Omit ``clone_fetch`` to publish the model
    only (tests of the frozen path). The daily runner always passes one.
    """
    import numpy as np
    import pandas as pd
    import features
    import logistic_json
    from job.inputs import model_inputs

    when = _as_date(when)
    ds = when.isoformat()
    year = season_year(when)
    skaters, teams, goalies = features.load()
    if len(skaters) == 0:
        raise ScoreError("no NHL box scores in raw/; refresh before scoring")
    builder = features.FeatureBuilder(skaters, teams, goalies)

    rows = []
    meta = []
    skipped = []
    for group in groups.get("groups") or []:
        for player in group.get("players") or []:
            if player.get("unavailable"):
                continue
            team = player.get("team")
            opponent = player.get("opponent")
            if not team or not opponent:
                skipped.append(player.get("fullName") or str(player.get("nhlPlayerId")))
                continue
            if team in schedule:
                home = int(schedule[team])
            else:
                home = 1 if player.get("homeAway") == "HOME" else 0
            position = player.get("position") or "F"
            hint = "D" if position == "D" else "F"
            feat = builder.build(
                int(player["nhlPlayerId"]), team, opponent, home, ds, year, hint
            )
            rows.append(feat)
            meta.append((int(group["id"]), player, home, position))

    raw = np.array([], dtype=float)
    if rows:
        frame = pd.DataFrame(rows)
        raw = logistic_json.predict_proba(frame)[:, 1]

    from job.calibration import apply as apply_calibration
    from job.calibration import resolve, summary

    cal, info = resolve(
        skaters, builder, when, raw_dir=features.RAW, calibrate=calibrate
    )
    published = apply_calibration(raw, cal) if cal is not None else raw

    by_group = {}
    for (gid, player, home, position), raw_p, pub_p, feat in zip(meta, raw, published, rows):
        by_group.setdefault(gid, []).append({
            "pid": int(player["nhlPlayerId"]),
            "name": player.get("fullName") or "",
            "team": player.get("team"),
            "opp": player.get("opponent"),
            "home": int(home),
            "position": position,
            "probability": {
                "model": _round_prob(pub_p),
                "model_raw": _round_prob(raw_p),
            },
            "inputs": {"model": model_inputs(feat)},
            "pick": False,
            "scored": None,
            "goals": None,
        })

    group_docs = []
    for group in groups.get("groups") or []:
        gid = int(group["id"])
        players = by_group.get(gid, [])
        # Rank on the raw score. Calibration is monotone, and rounding the
        # calibrated value must not change who is first.
        players.sort(key=lambda row: (
            -row["probability"]["model_raw"], row["name"], row["pid"]
        ))
        group_docs.append(_pending_group(gid, players))

    day = {
        "schema": 1,
        "date": ds,
        "status": "pending",
        "generated_at": _stamp(),
        "season": season_label(when),
        "model": "logistic",
        "methods": [dict(item) for item in METHODS],
        "groups": group_docs,
        "skipped": skipped,
        "calibration": summary(cal, info),
    }
    if clone_fetch is not None:
        from clones.live_features import CoverageError
        from job.clone_attach import CloneError, attach_day, players_for_fetch
        try:
            clone_rows = clone_fetch(ds, players_for_fetch(day))
        except CoverageError:
            # Model picks stay; do not publish zeroed current-season inputs.
            clone_rows = None
        except CloneError:
            raise
        except Exception as exc:
            raise ScoreError("clone features failed: %s" % exc)
        else:
            attach_day(day, clone_rows)
    return day


def _pending_group(gid, players):
    pick = _pick_block(players)
    return {
        "id": gid,
        "status": "pending",
        "players": players,
        "pick": pick,
        "hit": None,
        "top3_hits": None,
        "random": None,
        "n": None,
        "scorers": None,
    }


def _rank_key(player):
    """Raw score when calibration stored one. Older rows only have model."""
    bag = player.get("probability") or {}
    raw = bag.get("model_raw")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return raw
    return bag.get("model")


def _pick_block(players):
    if not players:
        return None
    best = _rank_key(players[0])
    tied = [p for p in players if _rank_key(p) == best]
    for player in players:
        player["pick"] = player in tied
    names = " / ".join(p["name"] for p in tied)
    bag = tied[0]["probability"]
    block = {
        "pids": [p["pid"] for p in tied],
        "name": names,
        "team": tied[0]["team"],
        "opp": tied[0]["opp"],
        "home": tied[0]["home"],
        "probability": bag["model"],
    }
    raw = bag.get("model_raw", bag.get("model"))
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        block["model_raw"] = raw
    return block
