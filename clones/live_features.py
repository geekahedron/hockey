"""Fetch clone features for one game day from the public NHL APIs.

Python 3.9+, standard library only. No boxscore archive is required.

Uses api.nhle.com/stats/rest (season totals filtered to gameDate <= the day
before the slate, so a past morning can be rebuilt) and api-web.nhle.com
(schedule for home, opponent, and back-to-backs).

The stats/rest feeds cap a page at 100 rows even when limit=-1, and put the
true count in ``total``. Callers page through with limit=100 until start
reaches that total. Current-season pulls are archived under model/raw/nhl_stats;
a short or failed pull falls back to the newest complete archive rather than
filling zeros.
"""
import json
import os
import time
import urllib.parse
import urllib.request
import datetime as dt

UA = {"User-Agent": "Mozilla/5.0 (geekahedron hockey tool)"}
STATS = "https://api.nhle.com/stats/rest/en"
WEB = "https://api-web.nhle.com/v1"
PAGE_SIZE = 100
STATS_DIRNAME = "nhl_stats"
COVERAGE_MIN = 0.80
# After this date in the season-start year, almost every rostered skater
# has played, so a slate with mostly 0 GP is a feed failure, not October.
UNDERWAY_MONTH = 10
UNDERWAY_DAY = 15


class FeatureError(Exception):
    pass


class CoverageError(FeatureError):
    """Current-season totals cover too little of the slate to publish."""


def get(url, tries=3):
    for attempt in range(tries):
        try:
            request = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(request, timeout=40) as response:
                return json.loads(response.read())
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(2 + 2 * attempt)
    return None


def season_start_year(date):
    year, month = int(date[:4]), int(date[5:7])
    return year if month >= 8 else year - 1


def season_is_underway(date):
    """True once the regular season is far enough along that 0 GP is unusual."""
    year = season_start_year(date)
    return dt.date.fromisoformat(date) >= dt.date(year, UNDERWAY_MONTH, UNDERWAY_DAY)


def current_coverage(rows):
    """Return (players with cur_gp > 0, slate size, share)."""
    players = list(rows or [])
    if not players:
        return 0, 0, 0.0
    have = sum(1 for row in players if (row.get("cur_gp") or 0) > 0)
    return have, len(players), have / float(len(players))


def ensure_current_coverage(rows, date, log=None):
    """Raise CoverageError when an underway season would publish mostly zeros."""
    if not season_is_underway(date):
        return
    have, total, share = current_coverage(rows)
    if total == 0:
        return
    if share >= COVERAGE_MIN:
        return
    message = (
        "ERROR: current-season coverage %d/%d (%.0f%%) below 80%%; "
        "refusing to publish clone inputs"
        % (have, total, 100.0 * share)
    )
    if log:
        log(message)
    raise CoverageError(message)


def _feed_name(path):
    return path.replace("/", "-")


def _stats_dir(raw_dir):
    return os.path.join(raw_dir, STATS_DIRNAME)


def _archive_path(raw_dir, date, feed):
    return os.path.join(_stats_dir(raw_dir), "%s-%s.json" % (date, feed))


def save_complete_pull(raw_dir, date, feed, rows, total):
    """Write one complete current-season pull. Does not touch prior-season cache."""
    if not raw_dir or not date or not feed:
        return
    folder = _stats_dir(raw_dir)
    os.makedirs(folder, exist_ok=True)
    path = _archive_path(raw_dir, date, feed)
    payload = {
        "date": date,
        "feed": feed,
        "total": total if total is not None else len(rows),
        "count": len(rows),
        "complete": True,
        "data": rows,
    }
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(payload, handle)
        handle.write("\n")
    os.replace(tmp, path)


def list_complete_pulls(raw_dir, feed):
    """Newest-first (date, path, rows) for complete archives of ``feed``."""
    folder = _stats_dir(raw_dir) if raw_dir else ""
    if not folder or not os.path.isdir(folder):
        return []
    suffix = "-%s.json" % feed
    found = []
    for name in os.listdir(folder):
        if not name.endswith(suffix):
            continue
        day = name[:-len(suffix)]
        path = os.path.join(folder, name)
        try:
            with open(path) as handle:
                doc = json.load(handle)
        except (OSError, ValueError):
            continue
        if not doc.get("complete"):
            continue
        rows = doc.get("data")
        if not isinstance(rows, list):
            continue
        total = doc.get("total")
        try:
            total = int(total) if total is not None else len(rows)
        except (TypeError, ValueError):
            continue
        if len(rows) < total:
            continue
        found.append((day, path, rows))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def latest_complete_pull(raw_dir, feed):
    """Return (date, rows) for the newest complete archive, or None."""
    found = list_complete_pulls(raw_dir, feed)
    if not found:
        return None
    day, _path, rows = found[0]
    return day, rows


def _sort_for(path):
    """Compact JSON sort the stats/rest API accepts for ``path``.

    Since 2026-12-17 the API requires a sort parameter and only accepts
    certain keys: playerId for the aggregate skater reports, teamId for the
    per-game team report.
    """
    key = "teamId" if path.startswith("team/") else "playerId"
    return json.dumps([{"property": key, "direction": "ASC"}], separators=(",", ":"))


def _paged_rows(path, cayenne, fetch, is_aggregate, log=None):
    """Page a stats/rest report. Return (rows, total, complete).

    ``total`` is the API's count when present, otherwise None. ``complete``
    is false when the API reported a total we did not reach, or a page failed.
    """
    rows = []
    start = 0
    reported_total = None
    while True:
        query = urllib.parse.urlencode({
            "isAggregate": "true" if is_aggregate else "false",
            "isGame": "true",
            "limit": PAGE_SIZE,
            "start": start,
            "sort": _sort_for(path),
            "cayenneExp": cayenne,
        })
        url = "%s/%s?%s" % (STATS, path, query)
        payload = fetch(url)
        if not isinstance(payload, dict) or "data" not in payload:
            if log:
                log("warning: %s returned no data at start=%d" % (path, start))
            return rows, reported_total, False
        batch = payload["data"]
        if not isinstance(batch, list):
            if log:
                log("warning: %s returned no data at start=%d" % (path, start))
            return rows, reported_total, False
        if reported_total is None and payload.get("total") is not None:
            try:
                reported_total = int(payload["total"])
            except (TypeError, ValueError):
                reported_total = None
        rows.extend(batch)
        if reported_total is not None and len(rows) >= reported_total:
            break
        if len(batch) == 0 or len(batch) < PAGE_SIZE:
            break
        start += len(batch)
        if start > 100000:
            break
    complete = True
    if reported_total is not None and len(rows) < reported_total:
        complete = False
        if log:
            log("warning: %s returned %d of %d rows" % (path, len(rows), reported_total))
    return rows, reported_total, complete


def _feed_rows(path, cayenne, fetch, is_aggregate, raw_dir=None, archive_date=None, log=None):
    """Fetch every page of a report, archive a complete current-season pull, or fall back."""
    feed = _feed_name(path)
    try:
        rows, total, complete = _paged_rows(path, cayenne, fetch, is_aggregate, log=log)
        failed = False
    except Exception as exc:
        if log:
            log("warning: %s fetch failed: %s" % (path, exc))
        rows, total, complete = [], None, False
        failed = True

    if complete and archive_date and raw_dir:
        save_complete_pull(raw_dir, archive_date, feed, rows, total if total is not None else len(rows))
        return rows
    if complete:
        return rows

    fallback = latest_complete_pull(raw_dir, feed) if raw_dir else None
    if fallback:
        day, archived = fallback
        if log:
            if failed:
                detail = "failed"
            elif total is not None:
                detail = "%d of %d rows" % (len(rows), total)
            else:
                detail = "incomplete"
            log(
                "warning: %s %s; using complete %s-%s.json"
                % (path, detail, day, feed)
            )
        return archived

    if failed:
        raise FeatureError("%s fetch failed and no complete archive is stored" % path)
    if total is not None:
        raise FeatureError(
            "%s returned %d of %d rows and no complete archive is stored"
            % (path, len(rows), total)
        )
    raise FeatureError("%s was incomplete and no complete archive is stored" % path)


def _report(kind, report, cayenne, fetch, raw_dir=None, archive_date=None, log=None):
    """Return every row of a skater report, paging at PAGE_SIZE."""
    return _feed_rows(
        "%s/%s" % (kind, report),
        cayenne,
        fetch,
        True,
        raw_dir=raw_dir,
        archive_date=archive_date,
        log=log,
    )


def _range(year, end=None):
    """Regular-season window for the season that starts in ``year``.

    ``end`` caps the window (inclusive). The morning of a slate uses the
    previous calendar day so that night's games are not in the totals.
    """
    cap = end or ("%d-07-31" % (year + 1))
    if len(cap) == 10:
        cap = cap + " 23:59:59"
    # Canonical clause order required by the stats/rest API since 2026-12-17.
    return 'gameDate<="%s" and gameDate>="%d-08-01" and gameTypeId=2' % (cap, year)


def skater_totals(year, end=None, cache=None, fetch=None, raw_dir=None, log=None):
    """Map player id to gp, goals, shots, toi minutes, pp toi, pp goals, position.

    Finished seasons are cacheable. The current season is not: it is always
    read through ``end``, and a complete pull is archived when ``raw_dir`` is
    set. A short or failed current-season pull falls back to the newest
    complete archive instead of zeros.
    """
    fetch = fetch or get
    key = ("%d" % year) if end is None else None
    if cache is not None and key and key in cache:
        return {int(pid): row for pid, row in cache[key].items()}
    archive_date = end
    summary = _report("skater", "summary", _range(year, end), fetch, raw_dir=raw_dir, archive_date=archive_date, log=log)
    toi_rows = _report("skater", "timeonice", _range(year, end), fetch, raw_dir=raw_dir, archive_date=archive_date, log=log)
    toi = {row["playerId"]: row for row in toi_rows}
    out = {}
    for row in summary:
        ice = toi.get(row["playerId"], {})
        games = row.get("gamesPlayed") or 0
        out[row["playerId"]] = {
            "gp": games,
            "g": row.get("goals") or 0,
            "sog": row.get("shots") or 0,
            "toi": (row.get("timeOnIcePerGame") or 0) * games / 60.0,
            "pptoi": (ice.get("ppTimeOnIce") or 0) / 60.0,
            "ppg": row.get("ppGoals") or 0,
            "pos": row.get("positionCode"),
            "name": row.get("skaterFullName"),
        }
    if cache is not None and key:
        cache[key] = out
    return out


def team_ga(year, end=None, fetch=None, raw_dir=None, log=None):
    """Map team abbrev to (goals against, games) from per-game team rows.

    Each game has two rows. A team's abbrev is the other row's opponent.
    """
    fetch = fetch or get
    rows = _feed_rows(
        "team/summary",
        _range(year, end),
        fetch,
        False,
        raw_dir=raw_dir,
        archive_date=end,
        log=log,
    )
    by_game = {}
    for row in rows:
        by_game.setdefault(row["gameId"], []).append(row)
    out = {}
    for game_rows in by_game.values():
        if len(game_rows) != 2:
            continue
        for me, other in ((game_rows[0], game_rows[1]), (game_rows[1], game_rows[0])):
            abbrev = other["opponentTeamAbbrev"]
            against, games = out.get(abbrev, (0, 0))
            out[abbrev] = (against + (me.get("goalsAgainst") or 0), games + 1)
    return out


def schedule(date, fetch=None):
    """Map team abbrev to opponent, home flag, and start time for one date."""
    fetch = fetch or get
    payload = fetch("%s/score/%s" % (WEB, date))
    if not isinstance(payload, dict):
        raise FeatureError("score feed returned no document")
    out = {}
    for game in payload.get("games") or []:
        away = game["awayTeam"]["abbrev"]
        home = game["homeTeam"]["abbrev"]
        out[home] = {"opp": away, "home": 1, "start": game.get("startTimeUTC")}
        out[away] = {"opp": home, "home": 0, "start": game.get("startTimeUTC")}
    return out


def build(date, players, cache=None, fetch=None, raw_dir=None, log=None):
    """Return feature dicts for ``players`` (each needs pid and team).

    Opponent and home are taken from the player when present, otherwise from
    the NHL schedule. Pass ``fetch(url) -> dict`` to avoid the network.
    Current-season stats are archived under ``raw_dir``/nhl_stats when set.
    Previous seasons still use ``cache`` (clone_prev_seasons.json) and are
    not written to the dated archive.
    """
    fetch = fetch or get
    year = season_start_year(date)
    yesterday = (dt.date.fromisoformat(date) - dt.timedelta(days=1)).isoformat()
    current = skater_totals(year, yesterday, fetch=fetch, raw_dir=raw_dir, log=log)
    previous = [
        skater_totals(year - k, None, cache, fetch=fetch, log=log)
        for k in (1, 2, 3)
    ]
    ga_current = team_ga(year, yesterday, fetch=fetch, raw_dir=raw_dir, log=log)
    ga_key = "ga%d" % (year - 1)
    if cache is not None and ga_key in cache:
        ga_previous = cache[ga_key]
    else:
        ga_previous = team_ga(year - 1, None, fetch=fetch, log=log)
        if cache is not None:
            cache[ga_key] = ga_previous
    played = sum(games for _against, games in ga_previous.values())
    if played:
        league_ga = sum(against for against, _games in ga_previous.values()) / float(played)
    else:
        league_ga = None
    slate = schedule(date, fetch=fetch)
    played_yesterday = set(schedule(yesterday, fetch=fetch))
    out = []
    for player in players:
        pid = int(player["pid"])
        team = player["team"]
        booked = slate.get(team, {})
        opponent = player.get("opp") or booked.get("opp")
        if player.get("home") is None:
            home = booked.get("home", 0)
        else:
            home = player.get("home")
        row = {
            "pid": pid,
            "date": date,
            "team": team,
            "opp": opponent,
            "home": int(home or 0),
        }
        position = None
        seasons = (("cur", current), ("prev", previous[0]), ("prev2", previous[1]), ("prev3", previous[2]))
        for key, totals in seasons:
            stats = totals.get(pid) or {}
            position = position or stats.get("pos")
            for field in ("gp", "g", "sog", "toi", "pptoi", "ppg"):
                row["%s_%s" % (key, field)] = stats.get(field, 0)
        row["is_d"] = int(position == "D")
        if opponent and opponent in ga_current and ga_current[opponent][1]:
            against, games = ga_current[opponent]
            row["opp_ga_pg"] = against / float(games)
        elif league_ga:
            row["opp_ga_pg"] = league_ga
        if league_ga:
            row["lg_ga_pg"] = league_ga
        row["rest_t"] = 1 if team in played_yesterday else 2
        named = player.get("name")
        if not named:
            named = (current.get(pid) or previous[0].get(pid) or {}).get("name")
        row["name"] = named
        out.append(row)
    return out
