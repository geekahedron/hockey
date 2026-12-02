"""Write the static JSON the public page reads.

Layout of the publish directory (rsynced to public_html/tools/hockey/data/):

    today.json
    season.json
    seasons.json
    days/index.json
    days/YYYY-MM-DD.json

seasons.json is the list of seasons the page can switch to. The backtest
tree is not written here. It is dropped into data/seasons/<id>/ on the
web host (same file shapes: season.json, days/index.json, days/YYYY-MM-DD.json)
and cron_run.sh excludes seasons/ from rsync --delete.

Secrets never belong in this tree. assert_public refuses documents that
carry another site's pick brand, a credential key, or a TIMS_ secret.
"""
import datetime as dt
import json
import os
import re

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python 3.8 and earlier
    ZoneInfo = None

_BANNED_SUBSTRINGS = (
    "datadrivenhockey",
    "hockeychallengehelper",
)
_BANNED_WORDS = ("ddh", "hch")
# Our own method ids and the public labels. Bare "ddh" / "hch" still fail,
# so a scraped rating cannot ride along under those words.
_ALLOWED_PHRASES = (
    "ddh-style estimate",
    "ddh-style",
    "ddh_style",
    "hch-style",
    "hch_style",
)
_WORD = re.compile(r"[a-z0-9]+")
_SECRET_KEYS = {
    "authorization", "cookie", "token", "password", "secret",
    "tims_bearer", "tims_cookie", "tims_env",
}


class PublishError(Exception):
    pass


def assert_public(obj):
    """Raise PublishError if ``obj`` would publish a secret or a banned brand."""
    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                _check_text(str(key), "key")
                if str(key).lower() in _SECRET_KEYS:
                    raise PublishError("refusing to publish a secret field")
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            _check_text(node, "value")
    def _check_text(text, kind):
        low = text.lower()
        for banned in _BANNED_SUBSTRINGS:
            if banned in low:
                raise PublishError("refusing to publish banned content")
        scrubbed = low
        for phrase in _ALLOWED_PHRASES:
            scrubbed = scrubbed.replace(phrase, " ")
        words = set(_WORD.findall(scrubbed))
        for banned in _BANNED_WORDS:
            if banned in words:
                raise PublishError("refusing to publish banned content")
    walk(obj)


def _atomic_write(path, obj):
    assert_public(obj)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(obj, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.replace(tmp, path)


def _check_date(iso):
    if not isinstance(iso, str) or len(iso) != 10 or iso[4] != "-" or iso[7] != "-":
        raise PublishError("bad slate date")
    year, month, day = iso.split("-")
    if not (year.isdigit() and month.isdigit() and day.isdigit()):
        raise PublishError("bad slate date")
    return iso


def day_path(publish_dir, iso):
    return os.path.join(publish_dir, "days", _check_date(iso) + ".json")


def load_day(publish_dir, iso):
    path = day_path(publish_dir, iso)
    if not os.path.exists(path):
        return None
    with open(path) as handle:
        return json.load(handle)


def list_days(publish_dir):
    folder = os.path.join(publish_dir, "days")
    if not os.path.isdir(folder):
        return []
    days = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json") or name == "index.json":
            continue
        with open(os.path.join(folder, name)) as handle:
            days.append(json.load(handle))
    days.sort(key=lambda day: day.get("date") or "")
    return days


def publish_day(publish_dir, day, as_today=False):
    """Write days/DATE.json and rebuild the index and season tracker.

    When ``as_today`` is set, also replace today.json with this slate.
    """
    iso = _check_date(day.get("date"))
    _atomic_write(day_path(publish_dir, iso), day)
    if as_today:
        _atomic_write(os.path.join(publish_dir, "today.json"), day)
    return rebuild(publish_dir)


def _round(value, places=4):
    if value is None:
        return None
    return round(float(value), places)


def _spec_by_id():
    from job.score import METHODS
    return {item["id"]: item for item in METHODS}


def _method_catalog(days):
    """Methods in first-seen order, with the current public label for known ids."""
    catalog = []
    seen = set()
    specs = _spec_by_id()
    for day in days:
        for method in day.get("methods") or []:
            method_id = method.get("id")
            if not method_id or method_id in seen:
                continue
            seen.add(method_id)
            spec = specs.get(method_id) or {}
            catalog.append({
                "id": method_id,
                "label": spec.get("label") or method.get("label") or method_id,
                "kind": spec.get("kind") or method.get("kind") or "probability",
            })
    if "model" not in seen:
        spec = specs.get("model") or {}
        catalog.insert(0, {
            "id": "model",
            "label": spec.get("label") or "Logistic model (player form + matchup)",
            "kind": spec.get("kind") or "probability",
        })
    return catalog


def _group_view(group, method_id):
    """One tracker row. The model row reads the original graded fields."""
    if method_id == "model":
        pick = group.get("pick") or {}
        return {
            "id": group.get("id"),
            "pick": pick.get("name"),
            "pid": (pick.get("pids") or [None])[0],
            "pids": pick.get("pids") or [],
            "team": pick.get("team"),
            "opp": pick.get("opp"),
            "home": pick.get("home"),
            "probability": pick.get("probability"),
            "hit": group.get("hit"),
            "top3_hits": group.get("top3_hits"),
            "random": group.get("random"),
            "n": group.get("n"),
            "scorers": group.get("scorers"),
            "status": group.get("status"),
        }
    block = (group.get("method_picks") or {}).get(method_id) or {}
    return {
        "id": group.get("id"),
        "pick": block.get("name"),
        "pid": (block.get("pids") or [None])[0],
        "pids": block.get("pids") or [],
        "team": block.get("team"),
        "opp": block.get("opp"),
        "home": block.get("home"),
        "probability": block.get("probability"),
        "rank": block.get("rank"),
        "goals_per_game": block.get("goals_per_game"),
        "hit": block.get("hit"),
        "top3_hits": block.get("top3_hits"),
        "random": group.get("random"),
        "n": group.get("n"),
        "scorers": group.get("scorers"),
        "status": group.get("status"),
    }


def _season_for_method(days, method_id):
    """Per-day picks plus a running hit rate, top-3 hits, and a random baseline.

    Pending groups are listed and do not move the running totals. The running
    hit rate is cumulative hits over cumulative graded picks. A tied pick
    contributes its fractional hit (1, 0, or in between).
    """
    running_hits = 0.0
    running_picks = 0
    running_top3 = 0
    running_top3_slots = 0
    running_random_sum = 0.0
    running_random_n = 0
    out_days = []
    for day in days:
        if day.get("status") == "no_games":
            continue
        graded_groups = []
        listed = []
        for group in day.get("groups") or []:
            row = _group_view(group, method_id)
            listed.append(row)
            if group.get("status") == "graded" and row.get("hit") is not None:
                graded_groups.append((group, row))
        day_picks = len(graded_groups)
        day_hits = sum(row["hit"] for _group, row in graded_groups) if graded_groups else None
        day_top3 = sum(row["top3_hits"] for _group, row in graded_groups) if graded_groups else None
        day_slots = 0
        for group, _row in graded_groups:
            day_slots += min(3, len(group.get("players") or []))
        randoms = [
            group["random"] for group, _row in graded_groups if group.get("random") is not None
        ]
        day_random = (sum(randoms) / float(len(randoms))) if randoms else None
        if graded_groups:
            running_hits += day_hits
            running_picks += day_picks
            running_top3 += day_top3
            running_top3_slots += day_slots
            running_random_sum += sum(randoms)
            running_random_n += len(randoms)
        # A day with nothing graded yet does not extend the running series.
        show_running = bool(graded_groups)
        point = {
            "date": day.get("date"),
            "status": day.get("status"),
            "picks": day_picks,
            "hits": _round(day_hits),
            "hit_rate": _round(day_hits / day_picks) if day_picks else None,
            "top3_hits": day_top3,
            "top3_slots": day_slots if graded_groups else None,
            "random": _round(day_random),
            "running_hits": _round(running_hits) if show_running else None,
            "running_picks": running_picks if show_running else None,
            "running_hit_rate": _round(running_hits / running_picks) if show_running else None,
            "running_top3_hits": running_top3 if show_running else None,
            "running_top3_slots": running_top3_slots if show_running else None,
            "running_top3_rate": (
                _round(running_top3 / float(running_top3_slots))
                if show_running and running_top3_slots else None
            ),
            "running_random": (
                _round(running_random_sum / float(running_random_n))
                if show_running and running_random_n else None
            ),
            "groups": listed,
        }
        if day.get("reconstructed"):
            point["reconstructed"] = True
        phase = day.get("phase") or day.get("season_phase")
        if phase == "playoff":
            phase = "playoffs"
        point["phase"] = "playoffs" if phase == "playoffs" else "regular"
        out_days.append(point)
    summary = {
        "days": sum(1 for d in out_days if d["picks"]),
        "picks": running_picks,
        "hits": _round(running_hits),
        "hit_rate": _round(running_hits / running_picks) if running_picks else None,
        "top3_hits": running_top3,
        "top3_slots": running_top3_slots,
        "top3_rate": (
            _round(running_top3 / float(running_top3_slots)) if running_top3_slots else None
        ),
        "random_baseline": (
            _round(running_random_sum / float(running_random_n)) if running_random_n else None
        ),
    }
    return summary, out_days


def _graded_hit(day, method_id, group_id):
    """Return (hit, random) for one method and group, or (None, None)."""
    for group in day.get("groups") or []:
        if group_id is not None and group.get("id") != group_id:
            continue
        if group.get("status") != "graded" or group.get("hit") is None:
            if group_id is not None:
                return None, None
            continue
        if group_id is None:
            continue
        return group.get("hit"), group.get("random")
    return None, None


def _accumulate(dates, value_on):
    """Running sum and rate. ``value_on(date)`` is (amount, count) or (None, 0)."""
    total = 0.0
    count = 0
    started = False
    sums = []
    rates = []
    for date in dates:
        amount, n = value_on(date)
        if amount is not None and n:
            started = True
            total += amount
            count += n
        if not started or not count:
            sums.append(None)
            rates.append(None)
            continue
        sums.append(_round(total))
        rates.append(_round(total / float(count)))
    return sums, rates


def _chart_dates(by_method, methods, group_id=None):
    found = []
    seen = set()
    for method in methods:
        days = (by_method.get(method["id"]) or {}).get("days") or []
        for day in days:
            iso = day.get("date")
            if not iso or iso in seen:
                continue
            if group_id is None:
                if day.get("picks"):
                    seen.add(iso)
                    found.append(iso)
                continue
            hit, _random = _graded_hit(day, method["id"], group_id)
            if hit is not None:
                seen.add(iso)
                found.append(iso)
    found.sort()
    return found


def _group_ids(by_method):
    found = []
    seen = set()
    for block in by_method.values():
        for day in block.get("days") or []:
            for group in day.get("groups") or []:
                gid = group.get("id")
                if gid is None or gid in seen:
                    continue
                seen.add(gid)
                found.append(gid)
    found.sort()
    return found


def build_charts(by_method, methods):
    """Year-to-date hits and hit rate for every method, overall and per pick.

    The random line is the cumulative share of the group who scored, which is
    the hit rate of a random pick. It does not depend on the method.
    """
    model_days = {
        day.get("date"): day
        for day in (by_method.get("model") or {}).get("days") or []
    }

    def pack(dates, group_id):
        series = []
        for method in methods:
            days = {
                day.get("date"): day
                for day in (by_method.get(method["id"]) or {}).get("days") or []
            }

            def value_on(date, _days=days, _method=method["id"]):
                day = _days.get(date) or {}
                if group_id is None:
                    if not day.get("picks") or day.get("hits") is None:
                        return None, 0
                    return day["hits"], day["picks"]
                hit, _random = _graded_hit(day, _method, group_id)
                if hit is None:
                    return None, 0
                return hit, 1

            hits, rate = _accumulate(dates, value_on)
            series.append({
                "id": method["id"],
                "label": method["label"],
                "kind": method.get("kind") or "probability",
                "hits": hits,
                "hit_rate": rate,
            })

        def random_on(date):
            day = model_days.get(date) or {}
            if group_id is None:
                total = 0.0
                n = 0
                for group in day.get("groups") or []:
                    if group.get("status") != "graded" or group.get("hit") is None:
                        continue
                    if group.get("random") is None:
                        continue
                    total += group["random"]
                    n += 1
                if not n:
                    return None, 0
                return total, n
            _hit, random = _graded_hit(day, "model", group_id)
            if random is None or _hit is None:
                return None, 0
            return random, 1

        random_hits, random_rate = _accumulate(dates, random_on)
        return {
            "dates": dates,
            "series": series,
            "random_hits": random_hits,
            "random_rate": random_rate,
        }

    overall_dates = _chart_dates(by_method, methods, None)
    groups = []
    for gid in _group_ids(by_method):
        dates = _chart_dates(by_method, methods, gid)
        block = pack(dates, gid)
        block["id"] = gid
        block["label"] = "Pick %s" % gid
        groups.append(block)
    return {"overall": pack(overall_dates, None), "groups": groups}



_MONTH_NAMES = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _as_of_date(as_of=None):
    """Calendar date in America/Toronto, or an explicit as-of date for tests."""
    if as_of is not None:
        if isinstance(as_of, dt.datetime):
            return as_of.date()
        if isinstance(as_of, dt.date):
            return as_of
        return dt.date.fromisoformat(str(as_of)[:10])
    if ZoneInfo is not None:
        return dt.datetime.now(ZoneInfo("America/Toronto")).date()
    return dt.date.today()


def _short_day(when):
    """'Sep 29' — English, no leading zero, not locale-dependent."""
    return "%s %d" % (_MONTH_NAMES[when.month][:3], when.day)


def _incl_range(dates):
    dates = sorted(dates)
    if not dates:
        return ""
    first, last = dates[0], dates[-1]
    if first == last:
        return _short_day(first)
    if first.month == last.month and first.year == last.year:
        return "%s %d\u2013%d" % (_MONTH_NAMES[first.month][:3], first.day, last.day)
    return "%s\u2013%s" % (_short_day(first), _short_day(last))


def _day_phase(day):
    phase = day.get("phase") or day.get("season_phase")
    if phase in ("playoff", "playoffs"):
        return "playoffs"
    return "regular"


def _opening_year(dates):
    """Season-start year: August or later is the opening year, else the prior year."""
    first = min(dates)
    if first.month >= 8:
        return first.year
    return first.year - 1


def _period_for_regular(when, open_year):
    """Tims monthly period for a regular-season slate date.

    The first period runs from opening day through October 31 of
    ``open_year``. November through February are calendar months.
    March runs through the end of the regular season, so April
    regular-season days stay in March.
    """
    if when < dt.date(open_year, 11, 1):
        return open_year, 10, "%04d-10" % open_year
    if when < dt.date(open_year + 1, 3, 1):
        return when.year, when.month, "%04d-%02d" % (when.year, when.month)
    return open_year + 1, 3, "%04d-03" % (open_year + 1)


def months_from_days(out_days, as_of=None):
    """Roll graded tracker days into Tims monthly periods.

    Slate dates are America/Toronto game days. Only days with graded
    picks count. Hits are correct-pick credits (one point per correct
    pick). Days before November 1 fold into October, and regular-season
    days after March 31 fold into March. Playoff days stay in a
    separate Playoffs row. The current period, relative to ``as_of``
    (default: today in America/Toronto), is marked month-to-date.
    """
    today = _as_of_date(as_of)
    graded = []
    for day in out_days or []:
        if not day.get("picks") or day.get("hits") is None:
            continue
        iso = day.get("date") or ""
        try:
            when = dt.date.fromisoformat(iso[:10])
        except ValueError:
            continue
        graded.append((when, day))
    if not graded:
        return []

    regular_dates = [when for when, day in graded if _day_phase(day) != "playoffs"]
    open_year = _opening_year(regular_dates or [when for when, _day in graded])
    last_regular = max(regular_dates) if regular_dates else None

    current_id = "playoffs"
    if last_regular is not None and today <= last_regular:
        current_id = _period_for_regular(today, open_year)[2]
    elif not any(_day_phase(day) == "playoffs" and when <= today for when, day in graded):
        current_id = _period_for_regular(today, open_year)[2]

    buckets = {}
    order = []
    for when, day in graded:
        if _day_phase(day) == "playoffs":
            period_id = "playoffs"
            year, month = None, None
        else:
            year, month, period_id = _period_for_regular(when, open_year)
        if period_id not in buckets:
            buckets[period_id] = {
                "id": period_id,
                "year": year,
                "month": month,
                "label": "Playoffs" if period_id == "playoffs" else _MONTH_NAMES[month],
                "phase": "playoffs" if period_id == "playoffs" else "regular",
                "to_date": period_id == current_id,
                "days": 0,
                "picks": 0,
                "hits": 0.0,
                "extra_dates": [],
            }
            order.append(period_id)
        block = buckets[period_id]
        block["days"] += 1
        block["picks"] += int(day["picks"])
        block["hits"] += day["hits"] or 0
        if period_id != "playoffs" and when.month != month:
            block["extra_dates"].append(when)

    # Keep playoffs after the regular periods even if a playoff day
    # appears before a leftover April regular-season day.
    order = [key for key in order if key != "playoffs"] + (
        ["playoffs"] if "playoffs" in buckets else []
    )

    months = []
    for period_id in order:
        block = buckets[period_id]
        hits = _round(block["hits"])
        picks = block["picks"]
        label = block["label"]
        extra = _incl_range(block["extra_dates"])
        if extra:
            label = "%s (incl. %s)" % (label, extra)
        display = ("%s (to date)" % label) if block["to_date"] else label
        months.append({
            "id": block["id"],
            "year": block["year"],
            "month": block["month"],
            "label": label,
            "display_label": display,
            "to_date": block["to_date"],
            "phase": block["phase"],
            "days": block["days"],
            "picks": picks,
            "hits": hits,
            "hit_rate": _round(hits / picks) if picks else None,
        })
    return months



def build_season(days, as_of=None):
    """Season tracker. The top-level summary is the model, and ``by_method`` grades each method."""
    season_name = None
    for day in days:
        if day.get("season"):
            season_name = day["season"]
            break
    catalog = _method_catalog(days)
    summary, out_days = _season_for_method(days, "model")
    by_method = {}
    for method in catalog:
        method_summary, method_days = _season_for_method(days, method["id"])
        by_method[method["id"]] = {
            "summary": method_summary,
            "days": method_days,
            "months": months_from_days(method_days, as_of),
        }
    model_block = by_method.get("model") or {}
    return {
        "schema": 1,
        "season": season_name,
        "method": "model",
        "methods": catalog,
        "summary": summary,
        "days": out_days,
        "months": model_block.get("months") or months_from_days(out_days, as_of),
        "by_method": by_method,
        "charts": build_charts(by_method, catalog),
    }


def build_index(days, today):
    rows = []
    for day in days:
        hits = 0.0
        picks = 0
        if day.get("status") != "no_games":
            for group in day.get("groups") or []:
                if group.get("status") == "graded" and group.get("hit") is not None:
                    hits += group["hit"]
                    picks += 1
        row = {
            "date": day.get("date"),
            "status": day.get("status"),
            "groups": len(day.get("groups") or []),
            "picks": picks,
            "hits": round(hits, 4) if picks else None,
        }
        if day.get("reconstructed"):
            row["reconstructed"] = True
        rows.append(row)
    rows.sort(key=lambda row: row["date"] or "", reverse=True)
    updated = None
    for day in days:
        stamp = day.get("graded_at") or day.get("generated_at")
        if stamp and (updated is None or stamp > updated):
            updated = stamp
    return {
        "schema": 1,
        "updated": updated,
        "today": today,
        "season": (days[-1].get("season") if days else None),
        "days": rows,
    }


# The page reads this file and picks a base path by season id. The backtest
# directory itself is not part of the daily publish.
SEASONS_MANIFEST = [
    {"id": "2026-27", "label": "2026-27 (live)", "base": "data/"},
    {
        "id": "2025-26",
        "label": "2025-26 backtest",
        "base": "data/seasons/2025-26/",
        "backtest": True,
    },
    {
        "id": "2024-25",
        "label": "2024-25 backtest",
        "base": "data/seasons/2024-25/",
        "backtest": True,
    },
    {
        "id": "2023-24",
        "label": "2023-24 backtest",
        "base": "data/seasons/2023-24/",
        "backtest": True,
    },
    {
        "id": "2022-23",
        "label": "2022-23 backtest",
        "base": "data/seasons/2022-23/",
        "backtest": True,
    },
    {
        "id": "2021-22",
        "label": "2021-22 backtest",
        "base": "data/seasons/2021-22/",
        "backtest": True,
    },
]


def write_seasons_manifest(publish_dir):
    """Write seasons.json so a publish always leaves the season list in place."""
    _atomic_write(os.path.join(publish_dir, "seasons.json"), SEASONS_MANIFEST)


def rebuild(publish_dir):
    days = list_days(publish_dir)
    today = None
    today_path = os.path.join(publish_dir, "today.json")
    if os.path.exists(today_path):
        with open(today_path) as handle:
            today = json.load(handle).get("date")
    if today is None and days:
        today = days[-1].get("date")
    season = build_season(days)
    index = build_index(days, today)
    _atomic_write(os.path.join(publish_dir, "season.json"), season)
    _atomic_write(os.path.join(publish_dir, "days", "index.json"), index)
    write_seasons_manifest(publish_dir)
    return season, index
