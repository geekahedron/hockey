"""Platt calibration for the published logistic probabilities.

p_cal = sigmoid(a * logit(p_raw) + b), with probabilities clipped to
[1e-4, 1 - 1e-4] before the logit. For a > 0 the map is strictly
increasing, so sorting by the raw probability keeps the same order.

model/data/calibration.json is the fallback shipped with the repo. It was
fit on this season's skater-games before 2026-12-10. Each scoring run
refits on games strictly before the slate date, using the box scores the
job already stores, and writes the result to model/raw/calibration.json
(not published, not in git). If that refit cannot run, the job uses the
host file, then the repo file, then the raw probability.

The fit is the same one-dimensional logistic regression as
LogisticRegression(C=1e6) on the logit. sklearn is used when it imports.
A numpy Newton fit is the fallback. Neither path loads the frozen model's
joblib pipeline.
"""
import datetime as dt
import errno
import fcntl
import json
import math
import os
import sys

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_MODEL = os.path.join(_ROOT, "model")
PATH = os.path.join(_MODEL, "data", "calibration.json")
CACHE_NAME = "calibration_cache.json"
LOCAL_NAME = "calibration.json"
MIN_ROWS = 3000
# A fitted slope below this is not a meaningful map. Callers keep the saved fit.
MIN_SLOPE = 0.2
_BINS = (0.0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 1.0)
_OFF = ("1", "true", "yes", "on")


def enabled(calibrate=None):
    """False when the caller or TIMS_NO_CALIBRATION turns calibration off."""
    if calibrate is False:
        return False
    if calibrate is True:
        return True
    flag = os.environ.get("TIMS_NO_CALIBRATION", "").strip().lower()
    return flag not in _OFF


def load(path=None):
    """Return a Platt dict, or None when the file is missing or unusable."""
    try:
        with open(path or PATH) as handle:
            payload = json.load(handle)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("method") != "platt":
        return None
    if "a" not in payload or "b" not in payload:
        return None
    try:
        a = float(payload["a"])
        b = float(payload["b"])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(a) and math.isfinite(b)) or a <= 0:
        return None
    payload["a"] = a
    payload["b"] = b
    return payload


def apply(p, cal):
    """Calibrated probabilities. ``cal`` None returns ``p`` unchanged.

    ``p`` may be a float or an array. The result is always a float64 array.
    NaN inputs are copied through unchanged. A non-finite result is replaced
    with the input, so a bad value is not published as NaN.
    """
    arr = np.asarray(p, dtype=np.float64)
    if cal is None:
        return arr
    flat = np.array(arr, copy=True).reshape(-1)
    out = np.array(flat, copy=True)
    usable = ~np.isnan(flat)
    if usable.any():
        src = flat[usable]
        q = np.clip(src, 1e-4, 1.0 - 1e-4)
        z = float(cal["a"]) * np.log(q / (1.0 - q)) + float(cal["b"])
        calibrated = np.empty(z.shape, dtype=np.float64)
        pos = z >= 0
        neg = ~pos
        if pos.any():
            calibrated[pos] = 1.0 / (1.0 + np.exp(-z[pos]))
        if neg.any():
            exp_x = np.exp(z[neg])
            calibrated[neg] = exp_x / (1.0 + exp_x)
        bad = ~np.isfinite(calibrated)
        if bad.any():
            calibrated[bad] = src[bad]
        out[usable] = calibrated
    return out.reshape(arr.shape)


def apply_scalar(p, cal):
    return float(np.asarray(apply(p, cal)).reshape(-1)[0])


def summary(cal, info):
    """Small block stored on a day file. No bucket tables, no paths."""
    out = {
        "applied": bool(info.get("applied")),
        "source": info.get("source") or "raw",
    }
    if info.get("error"):
        out["error"] = info["error"]
    if not out["applied"] or not cal:
        return out
    out["method"] = "platt"
    out["a"] = float(cal["a"])
    out["b"] = float(cal["b"])
    if cal.get("data_before"):
        out["data_before"] = cal.get("data_before")
    if cal.get("n") is not None:
        out["n"] = int(cal["n"])
    return out


def _season_year(when):
    from job.refresh import season_year
    return season_year(when)


def _as_date(when):
    if isinstance(when, dt.datetime):
        return when.date()
    if isinstance(when, dt.date):
        return when
    return dt.date.fromisoformat(str(when)[:10])


def _model_hash():
    import hashlib
    digest = hashlib.sha256()
    with open(os.path.join(_MODEL, "data", "logistic.json"), "rb") as handle:
        digest.update(handle.read())
    return digest.hexdigest()


def _key(date, gid, pid):
    return "%s|%s|%s" % (str(date)[:10], int(gid), int(pid))


def _read_json(path):
    try:
        with open(path) as handle:
            payload = json.load(handle)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _write_json(path, payload):
    full = os.path.abspath(path)
    if "public_html" in full.split(os.sep):
        raise OSError("refusing to write calibration under public_html")
    parent = os.path.dirname(full)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = full + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    os.replace(tmp, full)


def _fit_coefficients(logits, labels):
    """Slope and intercept. sklearn when it imports, otherwise Newton."""
    labels = np.asarray(labels, dtype=np.int64)
    logits = np.asarray(logits, dtype=np.float64)
    try:
        a, b = _fit_sklearn(logits, labels)
    except Exception:
        a, b = _fit_newton(logits, labels)
    if not (math.isfinite(a) and math.isfinite(b)):
        a, b = _fit_newton(logits, labels)
    return float(a), float(b)


def _fit_sklearn(logits, labels):
    import inspect
    import warnings
    from sklearn.linear_model import LogisticRegression

    params = inspect.signature(LogisticRegression.__init__).parameters
    kwargs = {"max_iter": 1000, "solver": "lbfgs"}
    # C=1e6 matches the private fit. Newer sklearn spells that as alpha=1/C.
    if "alpha" in params:
        kwargs["alpha"] = 1e-6
    else:
        kwargs["C"] = 1e6
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FutureWarning)
        model = LogisticRegression(**kwargs)
        model.fit(logits.reshape(-1, 1), labels)
    return float(model.coef_[0, 0]), float(model.intercept_[0])


def _fit_newton(logits, labels):
    """Weakly penalized 1-d logistic regression (C about 1e6 on the sum)."""
    n = float(len(labels))
    penalty = 1e-6 / n if n else 0.0
    slope = 1.0
    intercept = 0.0
    for _ in range(30):
        z = np.clip(slope * logits + intercept, -30.0, 30.0)
        prob = 1.0 / (1.0 + np.exp(-z))
        weight = np.clip(prob * (1.0 - prob), 1e-12, None)
        grad_a = float(np.dot(prob - labels, logits) / n + penalty * slope)
        grad_b = float(np.sum(prob - labels) / n)
        hess_aa = float(np.dot(weight, logits * logits) / n + penalty)
        hess_ab = float(np.dot(weight, logits) / n)
        hess_bb = float(np.sum(weight) / n)
        det = hess_aa * hess_bb - hess_ab * hess_ab
        if abs(det) < 1e-18:
            break
        step_a = (hess_bb * grad_a - hess_ab * grad_b) / det
        step_b = (hess_aa * grad_b - hess_ab * grad_a) / det
        slope -= step_a
        intercept -= step_b
        if abs(step_a) < 1e-12 and abs(step_b) < 1e-12:
            break
    return float(slope), float(intercept)


def _log_loss(labels, prob):
    p = np.clip(np.asarray(prob, dtype=np.float64), 1e-15, 1.0 - 1e-15)
    y = np.asarray(labels, dtype=np.float64)
    return float(-(y * np.log(p) + (1.0 - y) * np.log(1.0 - p)).mean())


def _brier(labels, prob):
    y = np.asarray(labels, dtype=np.float64)
    p = np.asarray(prob, dtype=np.float64)
    return float(np.mean((p - y) ** 2))


def _table(prob, labels):
    p = np.asarray(prob, dtype=np.float64)
    y = np.asarray(labels, dtype=np.float64)
    rows = []
    for lo, hi in zip(_BINS[:-1], _BINS[1:]):
        mask = (p > lo) & (p <= hi)
        n = int(mask.sum())
        if n == 0:
            continue
        hi_label = "1.0" if hi >= 1 else ("%s" % hi)
        rows.append({
            "bucket": "(%s, %s]" % (lo if lo else "0.0", hi_label),
            "n": n,
            "mean_p": round(float(p[mask].mean()), 4),
            "actual": round(float(y[mask].mean()), 4),
        })
    return rows


def _document(slope, intercept, before, season, labels, raw):
    year = int(season)
    rounded = {
        "method": "platt",
        "a": round(float(slope), 5),
        "b": round(float(intercept), 5),
    }
    checked = apply(raw, rounded)
    return {
        "method": "platt",
        "a": rounded["a"],
        "b": rounded["b"],
        "fit_on": (
            "live logistic, out-of-sample, season %d-%02d skater-games before %s"
            % (year, (year + 1) % 100, before.isoformat())
        ),
        "fit_date": dt.date.today().isoformat(),
        "data_before": before.isoformat(),
        "n": int(len(labels)),
        "base_rate": round(float(np.mean(labels)), 4),
        "in_sample_check": {
            "raw": {
                "ll": round(_log_loss(labels, raw), 5),
                "brier": round(_brier(labels, raw), 5),
                "mean_p": round(float(np.mean(raw)), 4),
            },
            "calibrated": {
                "ll": round(_log_loss(labels, checked), 5),
                "brier": round(_brier(labels, checked), 5),
                "mean_p": round(float(np.mean(checked)), 4),
            },
            "table_raw": _table(raw, labels),
            "table_calibrated": _table(checked, labels),
        },
        "example_map": {
            ("%.2f" % x): round(apply_scalar(x, rounded), 4)
            for x in (0.05, 0.1, 0.2, 0.3, 0.4, 0.45, 0.5)
        },
    }


def _cache_path(raw_dir):
    return os.path.join(raw_dir, CACHE_NAME)


def _local_path(raw_dir):
    return os.path.join(raw_dir, LOCAL_NAME)


def _load_cache(path, model_sha, season, labels):
    """Cached raw probabilities, or empty when the archive no longer matches.

    A cached game whose goal label changed, or that disappeared, invalidates
    the file: later games' features use everything strictly before them.
    """
    payload = _read_json(path) if path and os.path.exists(path) else None
    if not payload:
        return {}
    if payload.get("model_sha256") != model_sha or payload.get("season") != int(season):
        return {}
    stored = {}
    for row in payload.get("rows") or []:
        try:
            key = _key(row["date"], row["gid"], row["pid"])
            y = int(row["y"])
            p = float(row["p"])
        except (KeyError, TypeError, ValueError):
            return {}
        if key not in labels or labels[key] != y or not math.isfinite(p):
            return {}
        stored[key] = {"date": str(row["date"])[:10], "y": y, "p": p}
    return stored


def _max_date(stored):
    latest = ""
    for row in stored.values():
        if row["date"] > latest:
            latest = row["date"]
    return latest


def refit(skaters, builder, before, raw_dir=None, min_rows=MIN_ROWS):
    """Fit Platt parameters on this season's games strictly before ``before``.

    Returns None when there are fewer than ``min_rows`` games or the slope
    is below MIN_SLOPE. A shallow fit is not written; the caller uses the
    saved parameters. Writes model/raw/calibration.json and a prediction
    cache when ``raw_dir`` is set. Raises on an unexpected scoring error so
    the caller can fall back.
    """
    if skaters is None or builder is None or len(skaters) == 0:
        return None
    before = _as_date(before)
    before_iso = before.isoformat()
    year = _season_year(before)
    dates = skaters["date"].astype(str).str.slice(0, 10)
    season_mask = skaters["season"] == year
    season_frame = skaters.loc[season_mask]
    if len(season_frame) == 0:
        return None
    labels = {}
    for record in season_frame.itertuples(index=False):
        labels[_key(record.date, record.gid, record.pid)] = int(record.goals > 0)
    cur = skaters.loc[season_mask & (dates < before_iso)]
    if len(cur) < int(min_rows):
        return None

    if _MODEL not in sys.path:
        sys.path.insert(0, _MODEL)
    import pandas as pd
    import logistic_json

    model_sha = _model_hash()
    cache_file = _cache_path(raw_dir) if raw_dir else None
    stored = _load_cache(cache_file, model_sha, year, labels) if cache_file else {}
    latest = _max_date(stored)
    records = list(cur.itertuples(index=False))
    needed = []
    for record in records:
        key = _key(record.date, record.gid, record.pid)
        if key not in stored:
            needed.append(str(record.date)[:10])
    if stored and any(day < latest for day in needed):
        stored = {}
    probs = [None] * len(records)
    outcomes = []
    missing = []
    for index, record in enumerate(records):
        outcome = int(record.goals > 0)
        outcomes.append(outcome)
        key = _key(record.date, record.gid, record.pid)
        cached = stored.get(key)
        if cached is not None:
            probs[index] = cached["p"]
        else:
            missing.append(index)
    if missing:
        feats = []
        for index in missing:
            record = records[index]
            feats.append(builder.build(
                int(record.pid),
                record.team,
                record.opp,
                int(record.home),
                str(record.date)[:10],
                int(record.season),
            ))
        predicted = logistic_json.predict_proba(pd.DataFrame(feats))[:, 1]
        for index, prob in zip(missing, predicted):
            probs[index] = float(prob)
            record = records[index]
            key = _key(record.date, record.gid, record.pid)
            stored[key] = {
                "date": str(record.date)[:10],
                "y": outcomes[index],
                "p": float(prob),
            }
    raw = np.asarray(probs, dtype=np.float64)
    labels_arr = np.asarray(outcomes, dtype=np.int64)
    if not np.isfinite(raw).all():
        return None
    q = np.clip(raw, 1e-4, 1.0 - 1e-4)
    logits = np.log(q / (1.0 - q))
    slope, intercept = _fit_coefficients(logits, labels_arr)
    if not (math.isfinite(slope) and math.isfinite(intercept)) or slope < MIN_SLOPE:
        return None
    document = _document(slope, intercept, before, year, labels_arr, raw)
    if raw_dir:
        try:
            rows = []
            for key, row in stored.items():
                date, gid, pid = key.split("|")
                rows.append({
                    "date": date,
                    "gid": int(gid),
                    "pid": int(pid),
                    "y": int(row["y"]),
                    "p": float(row["p"]),
                })
            rows.sort(key=lambda row: (row["date"], row["gid"], row["pid"]))
            _write_json(cache_file, {
                "model_sha256": model_sha,
                "season": int(year),
                "rows": rows,
            })
            _write_json(_local_path(raw_dir), document)
        except Exception:
            # The in-memory fit is still usable. The repo file remains the fallback.
            pass
    return document


def _saved(raw_dir):
    """Last host fit, then the file shipped in the repo."""
    if raw_dir:
        local = load(_local_path(raw_dir))
        if local is not None:
            return local
    return load(PATH)


def resolve(skaters, builder, before, raw_dir=None, calibrate=None):
    """(cal, info). Never raises. info['source'] is refit, saved, raw, or disabled."""
    if not enabled(calibrate):
        return None, {"applied": False, "source": "disabled"}
    error = None
    fitted = None
    try:
        fitted = refit(skaters, builder, before, raw_dir=raw_dir)
    except Exception:
        fitted = None
        error = "refit failed"
    if fitted is not None:
        return fitted, {"applied": True, "source": "refit"}
    saved = _saved(raw_dir)
    if saved is not None:
        info = {"applied": True, "source": "saved"}
        if error:
            info["error"] = error
        return saved, info
    info = {"applied": False, "source": "raw"}
    if error:
        info["error"] = error
    return None, info


def _number(value):
    """True for a finite int or float. Booleans and NaN are not probabilities."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _calibrated_value(raw, cal):
    """Rounded published probability, or None when ``raw`` cannot be mapped."""
    if not _number(raw):
        return None
    value = apply_scalar(raw, cal) if cal is not None else float(raw)
    if not math.isfinite(value):
        return None
    return round(value, 4)


def _calibrate_player(player, cal):
    """Calibrate one player from that player's own raw score.

    A missing model_raw means probability.model is still the raw score.
    NaN is left as stored rather than written back as NaN.
    """
    bag = player.get("probability")
    if not isinstance(bag, dict):
        return False
    if "model_raw" not in bag:
        if not _number(bag.get("model")):
            return False
        bag["model_raw"] = bag["model"]
    published = _calibrated_value(bag.get("model_raw"), cal)
    if published is None:
        return False
    bag["model"] = published
    return True


def _calibrate_pick_block(block, cal):
    """Calibrate one pick block from the raw stored on that block.

    Older blocks keep the raw score in ``probability`` and have no
    model_raw. The raw is then stored beside the calibrated value.
    """
    if not isinstance(block, dict):
        return False
    if "model_raw" not in block:
        if not _number(block.get("probability")):
            return False
        block["model_raw"] = block["probability"]
    published = _calibrated_value(block.get("model_raw"), cal)
    if published is None:
        return False
    block["probability"] = published
    return True


def _is_group(node):
    if not isinstance(node, dict):
        return False
    pick = node.get("pick")
    if isinstance(pick, dict) and "pids" in pick:
        return True
    if isinstance(node.get("method_picks"), dict):
        return True
    players = node.get("players")
    if isinstance(players, list) and players and isinstance(players[0], dict) and "pid" in players[0]:
        return True
    return False


def _iter_groups(day):
    """Current groups plus morning, full-day, and any other saved snapshot."""
    found = []

    def walk(value):
        if isinstance(value, list):
            for item in value:
                walk(item)
            return
        if not isinstance(value, dict):
            return
        if _is_group(value):
            found.append(value)
        for key, child in value.items():
            if key in ("pick", "method_picks", "players", "probability"):
                continue
            walk(child)

    walk(day)
    return found


def _iter_model_sites(day):
    """Every player bag and model pick block, including snapshots.

    Yields ("player", player) or ("block", pick). Other methods' pick
    blocks are not model probabilities and are left alone.
    """
    def walk(value):
        if isinstance(value, list):
            for item in value:
                for found in walk(item):
                    yield found
            return
        if not isinstance(value, dict):
            return
        bag = value.get("probability")
        if isinstance(bag, dict) and ("model" in bag or "model_raw" in bag) and (
            "pid" in value or "name" in value
        ):
            yield ("player", value)
        pick = value.get("pick")
        if isinstance(pick, dict) and "pids" in pick:
            yield ("block", pick)
        methods = value.get("method_picks")
        if isinstance(methods, dict):
            model = methods.get("model")
            if isinstance(model, dict):
                yield ("block", model)
        for key, child in value.items():
            if key in ("probability", "pick", "method_picks"):
                continue
            for item in walk(child):
                yield item

    for item in walk(day):
        yield item


def apply_day(day, cal):
    """Replace published model probabilities. Order, picks, and hits stay.

    Each player and each pick block is calibrated from its own raw value.
    A block without model_raw still has the raw score in its stored model
    value. Running this again recomputes from model_raw.
    """
    from job.score import METHODS

    for kind, node in _iter_model_sites(day):
        if kind == "player":
            _calibrate_player(node, cal)
        else:
            _calibrate_pick_block(node, cal)
    spec = None
    for item in METHODS:
        if item["id"] == "model":
            spec = item
            break
    if spec and spec.get("description"):
        for method in day.get("methods") or []:
            if method.get("id") == "model":
                method["description"] = spec["description"]
    return day


def _player_matches(player, cal):
    bag = player.get("probability")
    if not isinstance(bag, dict):
        return True
    if "model" not in bag and "model_raw" not in bag:
        return True
    if "model_raw" not in bag:
        return not _number(bag.get("model"))
    raw = bag.get("model_raw")
    if not _number(raw):
        return True
    expected = _calibrated_value(raw, cal)
    return expected is not None and bag.get("model") == expected


def _block_matches(block, cal):
    if not isinstance(block, dict):
        return True
    if "model_raw" not in block:
        return not _number(block.get("probability"))
    raw = block.get("model_raw")
    if not _number(raw):
        return True
    expected = _calibrated_value(raw, cal)
    return expected is not None and block.get("probability") == expected


def published_consistent(day, cal):
    """True when every published model value equals calibrate(that block's raw).

    Covers the current groups, morning, full-day, per-group full_day, and
    any snapshot that stores a player or a model pick. A NaN raw is skipped.
    """
    for kind, node in _iter_model_sites(day):
        if kind == "player":
            if not _player_matches(node, cal):
                return False
        elif not _block_matches(node, cal):
            return False
    return True


def _signature(day):
    """Order, pick identity, and grades across every snapshot.

    Probabilities are allowed to change. The published-value check is
    published_consistent.
    """
    groups = []
    for group in _iter_groups(day):
        players = [player for player in (group.get("players") or []) if isinstance(player, dict)]
        pick = group.get("pick") if isinstance(group.get("pick"), dict) else {}
        methods = group.get("method_picks") if isinstance(group.get("method_picks"), dict) else {}
        groups.append({
            "id": group.get("id"),
            "pids": [player.get("pid") for player in players],
            "pick": pick.get("pids"),
            "hit": group.get("hit"),
            "top3_hits": group.get("top3_hits"),
            "scored": [player.get("scored") for player in players],
            "goals": [player.get("goals") for player in players],
            "ddh": [(player.get("probability") or {}).get("ddh_style") for player in players],
            "method_pids": {
                method_id: (block or {}).get("pids")
                for method_id, block in methods.items()
                if isinstance(block, dict)
            },
        })
    return groups


class CalibrationLockError(Exception):
    """~/tims-hockey/logs/cron.lock is already held."""


def cron_lock_path(root=None):
    """Same file job/cron_run.sh locks: ~/tims-hockey/logs/cron.lock."""
    if root is None:
        root = os.path.join(os.path.expanduser("~"), "tims-hockey")
    return os.path.join(root, "logs", "cron.lock")


def acquire_cron_lock(path=None):
    """Non-blocking exclusive flock, the same lock cron_run.sh takes.

    The returned file has to stay open; closing it releases the lock.
    Raises CalibrationLockError when another process holds the lock.
    """
    path = path or cron_lock_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    handle = open(path, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
            raise CalibrationLockError(
                "cron.lock is held (%s); another run is in progress" % path
            )
        raise
    return handle


def backfill(publish_dir, log, raw_dir=None):
    """Calibrate published days in place. Graded results and order stay.

    Each date uses a fit on games before that date when the archive has
    enough rows, and the saved parameters otherwise. Returns the number of
    dates that could not be updated.
    """
    from job.publish import list_days, publish_day

    skaters = None
    builder = None
    try:
        import features
        if raw_dir:
            features.RAW = raw_dir
        skaters, teams, goalies = features.load()
        if len(skaters):
            builder = features.FeatureBuilder(skaters, teams, goalies)
        else:
            log("calibration backfill: no box scores; using saved parameters")
    except Exception as exc:
        log("calibration backfill: box scores unavailable (%s); using saved parameters" % type(exc).__name__)
        skaters = None
        builder = None

    today_date = None
    today_path = os.path.join(publish_dir, "today.json")
    if os.path.exists(today_path):
        with open(today_path) as handle:
            today_date = json.load(handle).get("date")

    failed = 0
    updated = 0
    for day in list_days(publish_dir):
        iso = day.get("date") or ""
        cal = None
        source = "saved"
        if skaters is not None and builder is not None and len(iso) == 10:
            try:
                cal = refit(skaters, builder, dt.date.fromisoformat(iso), raw_dir=raw_dir)
            except Exception as exc:
                log("calibration refit failed %s: %s" % (iso, type(exc).__name__))
                cal = None
            if cal is not None:
                source = "refit"
        if cal is None:
            cal = _saved(raw_dir)
            source = "saved"
        if cal is None:
            log("calibration skipped %s: no parameters" % iso)
            failed += 1
            continue
        before = json.dumps(_signature(day), sort_keys=True)
        previous = json.dumps(day, sort_keys=True)
        apply_day(day, cal)
        day["calibration"] = summary(cal, {"applied": True, "source": source})
        after = json.dumps(_signature(day), sort_keys=True)
        if after != before:
            log("calibration refused %s: picks or grades changed" % iso)
            failed += 1
            continue
        if not published_consistent(day, cal):
            log("calibration refused %s: published model does not match the block raw" % iso)
            failed += 1
            continue
        if json.dumps(day, sort_keys=True) == previous:
            log("calibration unchanged %s" % iso)
            continue
        publish_day(publish_dir, day, as_today=(iso == today_date))
        updated += 1
        log("calibration %s source=%s a=%s b=%s" % (iso, source, cal.get("a"), cal.get("b")))
    log("calibration backfill updated %d, failed %d" % (updated, failed))
    return failed
