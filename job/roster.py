"""Roster-status badges for Tims-list players missing from the current NHL roster.

A player can still be on a Tims list after a call-up is sent to the AHL.
This module records that against the current NHL club roster and, when
the NHL player record shows current-season AHL or ECHL games, a short
assignment note. Probabilities, picks, and grades are not inputs.
"""
from job.refresh import season_year

ROSTER_URL = "https://api-web.nhle.com/v1/roster/%s/current"
LANDING_URL = "https://api-web.nhle.com/v1/player/%s/landing"
MINOR_LEAGUES = ("AHL", "ECHL")
NOT_ON_ROSTER = "Not on NHL roster"


def _pid(player):
    try:
        return int(player.get("pid") or player.get("nhlPlayerId"))
    except (TypeError, ValueError):
        return None


def _team_name(value):
    if isinstance(value, dict):
        return (value.get("default") or "").strip()
    return str(value or "").strip()


def season_id_for(day):
    """NHL season id such as 20262027 for a published day."""
    year = season_year(day.get("date") if isinstance(day, dict) else day)
    return year * 10000 + year + 1


def roster_ids(payload):
    ids = set()
    if not isinstance(payload, dict):
        return ids
    for group in ("forwards", "defensemen", "goalies"):
        for player in payload.get(group) or []:
            pid = player.get("id") if player.get("id") is not None else player.get("playerId")
            if pid is None:
                continue
            try:
                ids.add(int(pid))
            except (TypeError, ValueError):
                continue
    return ids


def load_team_rosters(teams, getter):
    """NHL abbr -> set of player ids. Teams whose fetch fails are omitted."""
    found = {}
    for team in sorted(set(abbr for abbr in teams if abbr)):
        try:
            payload = getter(ROSTER_URL % team)
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            continue
        found[team] = roster_ids(payload)
    return found


def minor_assignment(landing, season_id):
    """Plain AHL/ECHL note from this season's totals, if the record has one."""
    if not isinstance(landing, dict) or not season_id:
        return ""
    best = None
    for row in landing.get("seasonTotals") or []:
        if not isinstance(row, dict):
            continue
        try:
            season = int(row.get("season") or 0)
        except (TypeError, ValueError):
            continue
        if season != int(season_id):
            continue
        league = str(row.get("leagueAbbrev") or "").upper()
        if league not in MINOR_LEAGUES:
            continue
        try:
            game_type = int(row.get("gameTypeId") or 0)
        except (TypeError, ValueError):
            game_type = 0
        if best is not None:
            try:
                best_type = int(best.get("gameTypeId") or 0)
            except (TypeError, ValueError):
                best_type = 0
            if best_type == 2 and game_type != 2:
                continue
        best = row
    if best is None:
        return ""
    league = str(best.get("leagueAbbrev") or "").upper()
    name = _team_name(best.get("teamName"))
    if name:
        return "%s, %s" % (league, name)
    return league


def _public_off_roster(detail):
    row = {
        "status": "not_on_roster",
        "label": NOT_ON_ROSTER,
        "detail": detail or None,
        "source": "nhl",
    }
    return row


def apply_roster_status(day, getter):
    """Set or clear ``roster`` from current NHL rosters. Does not touch picks.

    Only players whose team roster was fetched are updated. If no roster
    could be loaded, existing ``roster`` fields are left alone and the
    function returns None so current picks are not retied.
    """
    players = []
    teams = []
    for group in day.get("groups") or []:
        for player in group.get("players") or []:
            players.append(player)
            if player.get("team"):
                teams.append(player["team"])
    rosters = load_team_rosters(teams, getter)
    if not rosters:
        return None
    season_id = season_id_for(day)
    landings = {}
    count = 0
    for player in players:
        team = player.get("team")
        pid = _pid(player)
        if pid is None or team not in rosters:
            continue
        if pid in rosters[team]:
            player["roster"] = {"status": "on_roster"}
            continue
        if pid not in landings:
            try:
                landings[pid] = getter(LANDING_URL % pid)
            except Exception:
                landings[pid] = None
        detail = minor_assignment(landings.get(pid), season_id)
        player["roster"] = _public_off_roster(detail)
        count += 1
    return count


def is_off_roster(player):
    """True when the published player is marked not on the current NHL roster."""
    if not isinstance(player, dict):
        return False
    roster = player.get("roster")
    return isinstance(roster, dict) and roster.get("status") == "not_on_roster"
