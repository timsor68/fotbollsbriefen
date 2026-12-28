#!/usr/bin/env python3
"""Publicera kommande matcher, tabeller och form från verifierade ligamatcher.

football-data.org (FOOTBALL_DATA_API_KEY) ger ligornas matcher och tabeller.
API-Football (APIFOOTBALL_KEY, valfri) kan ge en separat PL-skadelista.
Osäkra extra uppgifter hindrar inte uppdatering av kärndata.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
OUTPUT_PATH = ROOT / "matches.json"
USER_AGENT = "Mozilla/5.0 Fotbollsbriefen/Matches-1.0"

FOOTBALL_DATA_BASE = "https://api.football-data.org/v4"
FOOTBALL_DATA_TOKEN = os.environ.get("FOOTBALL_DATA_API_KEY", "").strip()

# Standard: direkt mot api-sports.io (enklast — bara APIFOOTBALL_KEY
# behövs). Sätt APIFOOTBALL_PROVIDER=rapidapi för att i stället gå via
# RapidAPI/Rapid, då används APIFOOTBALL_HOST + rapidapi-headers.
APIFOOTBALL_KEY = os.environ.get("APIFOOTBALL_KEY", "").strip()
APIFOOTBALL_PROVIDER = os.environ.get("APIFOOTBALL_PROVIDER", "direct").strip().lower()
APIFOOTBALL_HOST = os.environ.get("APIFOOTBALL_HOST", "api-football-v1.p.rapidapi.com").strip()
APIFOOTBALL_DIRECT_BASE = "https://v3.football.api-sports.io"
APIFOOTBALL_PL_LEAGUE_ID = 39  # Premier League i API-Footballs egen numrering

# Samma fem ligor som redan används för nyheter/Skador-sektionen.
LEAGUES: list[tuple[str, str]] = [
    ("Premier League", "PL"),
    ("La Liga", "PD"),
    ("Serie A", "SA"),
    ("Bundesliga", "BL1"),
    ("Ligue 1", "FL1"),
]

# Utökad från 10 till 14 dagar: med bara 10 dagars fönster missade vi
# ofta hela ligor under perioder mellan spelomgångar/landslagsuppehåll,
# särskilt tidigt på säsongen innan alla ligor kommit igång.
DAYS_AHEAD = 14
H2H_LOOKUP_LIMIT = 2     # bara de N närmaste matcherna per liga får inbördes-möten (rate limit-hänsyn)
FOOTBALL_DATA_MIN_INTERVAL = 6.2  # sekunder mellan anrop, håller oss under 10/min med marginal

RESULT_POINTS = {"W": 3, "D": 1, "L": 0}


class RateLimiter:
    """Enkel throttling så vi respekterar football-data.orgs 10 anrop/minut."""

    def __init__(self, min_interval: float) -> None:
        self.min_interval = min_interval
        self._last = 0.0

    def wait(self) -> None:
        elapsed = time.monotonic() - self._last
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last = time.monotonic()


football_data_limiter = RateLimiter(FOOTBALL_DATA_MIN_INTERVAL)


def fetch_json(url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> Any:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=timeout, context=ssl.create_default_context()) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_football_data(path: str) -> Any:
    if not FOOTBALL_DATA_TOKEN:
        raise RuntimeError("FOOTBALL_DATA_API_KEY saknas — hoppar över football-data.org")
    football_data_limiter.wait()
    return fetch_json(
        f"{FOOTBALL_DATA_BASE}{path}",
        headers={"X-Auth-Token": FOOTBALL_DATA_TOKEN},
    )


def fetch_apifootball(path: str, params: dict[str, str]) -> Any:
    if not APIFOOTBALL_KEY:
        raise RuntimeError("APIFOOTBALL_KEY saknas — hoppar över API-Football-berikning")
    query = "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in params.items())
    if APIFOOTBALL_PROVIDER == "rapidapi":
        base = f"https://{APIFOOTBALL_HOST}/v3"
        headers = {"x-rapidapi-key": APIFOOTBALL_KEY, "x-rapidapi-host": APIFOOTBALL_HOST}
    else:
        base = APIFOOTBALL_DIRECT_BASE
        headers = {"x-apisports-key": APIFOOTBALL_KEY}
    return fetch_json(f"{base}{path}?{query}", headers=headers)


def current_season_start_year(today: dt.date | None = None) -> int:
    """European-säsonger namnges efter startåret (t.ex. '2025' för 2025/26).
    Säsongen brukar dra igång i augusti, så juni/juli räknas som förra säsongens svans."""
    today = today or dt.date.today()
    return today.year if today.month >= 7 else today.year - 1


def _standings_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "played": row.get("playedGames"),
        "won": row.get("won"),
        "draw": row.get("draw"),
        "lost": row.get("lost"),
        "goals_for": row.get("goalsFor"),
        "goals_against": row.get("goalsAgainst"),
        "goal_difference": row.get("goalDifference"),
    }


def get_standings(competition_code: str) -> dict[int, dict[str, Any]]:
    """Returnerar {team_id: {position, points, played, won, draw, lost, form,
    goals_for, goals_against, goal_difference, home:{...}, away:{...}}}.

    football-data.orgs standings-endpoint ger TOTAL/HOME/AWAY i samma anrop
    (ingen extra API-kostnad), så vi passar på att spara hemma-/borta-split
    också — det är precis den typen av statistik en fullständig tabell ska
    ha (mål gjorda/insläppta hemma vs borta, W-D-L-split, osv)."""
    payload = fetch_football_data(f"/competitions/{competition_code}/standings")
    by_type: dict[str, dict[int, dict[str, Any]]] = {}
    total_teams = 0

    for group in payload.get("standings", []):
        gtype = group.get("type")
        if gtype not in ("TOTAL", "HOME", "AWAY"):
            continue
        rows = group.get("table", [])
        if gtype == "TOTAL":
            total_teams = max(total_teams, len(rows))
        type_table: dict[int, dict[str, Any]] = {}
        for row in rows:
            team = row.get("team", {})
            team_id = team.get("id")
            if team_id is None:
                continue
            form_raw = (row.get("form") or "")
            form = [r for r in form_raw.split(",") if r in RESULT_POINTS] if form_raw else []
            type_table[team_id] = {
                "team_id": team_id,
                "team_name": team.get("name"),
                "crest": team.get("crest"),
                "position": row.get("position"),
                "points": row.get("points"),
                "form": form[-5:],
                **_standings_row(row),
            }
        by_type[gtype] = type_table

    total = by_type.get("TOTAL", {})
    home = by_type.get("HOME", {})
    away = by_type.get("AWAY", {})

    table: dict[int, dict[str, Any]] = {}
    for team_id, row in total.items():
        table[team_id] = {
            **row,
            "total_teams": total_teams,
            "home": home.get(team_id),
            "away": away.get(team_id),
        }
    return table


def build_table(standings: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Sorterad, komplett tabell (alla lag) för Statistik-vyn."""
    rows = list(standings.values())
    rows.sort(key=lambda r: (r.get("position") is None, r.get("position", 999)))
    return rows


def match_time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        timestamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return timestamp if timestamp.tzinfo else None
    except ValueError:
        return None


def get_league_fixtures(competition_code: str) -> tuple[list[dict[str, Any]], dict[int, list[str]]]:
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    date_to = (today + dt.timedelta(days=DAYS_AHEAD)).isoformat()

    def read(date_from: dt.date) -> list:
        payload = fetch_football_data(
            f"/competitions/{competition_code}/matches?dateFrom={date_from.isoformat()}&dateTo={date_to}"
        )
        rows = payload.get("matches") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ValueError("Oväntat svar för spelschemat")
        return rows

    try:
        # Same league endpoint for results and fixtures, to avoid per-team calls.
        fixtures = read(today - dt.timedelta(days=60))
    except Exception as exc:
        print(f"WARN {competition_code}: formdata uteblir ({exc}); behåller kommande matcher")
        fixtures = read(today)

    upcoming = []
    completed = []
    seen = set()
    for fixture in fixtures:
        if not isinstance(fixture, dict):
            continue
        fixture_id, status = fixture.get("id"), fixture.get("status")
        kickoff = match_time(fixture.get("utcDate"))
        if not isinstance(fixture_id, int) or fixture_id in seen or kickoff is None:
            continue
        seen.add(fixture_id)
        if status in {"SCHEDULED", "TIMED"} and kickoff > now:
            upcoming.append((kickoff, fixture))
        if status == "FINISHED" and kickoff <= now:
            completed.append((kickoff, fixture))

    form: dict[int, list[str]] = {}
    for _, fixture in sorted(completed, key=lambda item: item[0]):
        home = nested_dict(fixture, "homeTeam").get("id")
        away = nested_dict(fixture, "awayTeam").get("id")
        final = nested_dict(nested_dict(fixture, "score"), "fullTime")
        x, y = final.get("home"), final.get("away")
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (home, away, x, y)):
            continue
        if x < 0 or y < 0 or home == away:
            continue
        form.setdefault(home, []).append("W" if x > y else "L" if x < y else "D")
        form.setdefault(away, []).append("W" if y > x else "L" if y < x else "D")

    upcoming.sort(key=lambda item: item[0])
    return ([fixture for _, fixture in upcoming],
            {team: results[-5:] for team, results in form.items()})


def get_head_to_head(match_id: int, home_id: int, away_id: int) -> dict[str, Any] | None:
    try:
        payload = fetch_football_data(f"/matches/{match_id}/head2head?limit=10")
    except Exception:
        return None
    rows = payload.get("matches") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or home_id == away_id:
        return None
    if not all(type(i) is int and i > 0 for i in (match_id, home_id, away_id)):
        return None
    now = dt.datetime.now(dt.timezone.utc)
    results = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "FINISHED":
            continue
        mid = row.get("id")
        when = match_time(row.get("utcDate"))
        h = nested_dict(row, "homeTeam").get("id")
        a = nested_dict(row, "awayTeam").get("id")
        if not all(type(i) is int and i > 0 for i in (mid, h, a)):
            continue
        if mid == match_id or not when or when >= now or {h, a} != {home_id, away_id}:
            continue
        score = nested_dict(nested_dict(row, "score"), "fullTime")
        x, y = score.get("home"), score.get("away")
        if not all(type(i) is int and i >= 0 for i in (x, y)):
            continue
        pair = (x, y) if h == home_id else (y, x)
        if mid in results and results[mid] != pair:
            return None
        results[mid] = pair
    if not results:
        return None
    return {"matches": len(results), "verified_scores": True,
            "home_wins": sum(x > y for x, y in results.values()),
            "away_wins": sum(x < y for x, y in results.values()),
            "draws": sum(x == y for x, y in results.values())}


def team_snapshot(team: dict[str, Any], standings: dict[int, dict[str, Any]]) -> dict[str, Any]:
    row = standings.get(team.get("id"), {})
    return {
        "id": team.get("id"),
        "name": team.get("name") or team.get("shortName") or "Okänt lag",
        "short_name": team.get("shortName") or team.get("tla") or team.get("name"),
        "crest": team.get("crest"),
        "position": row.get("position"),
        "points": row.get("points"),
        "played": row.get("played"),
        "form": row.get("form", []),
        "table_size": row.get("total_teams"),
    }


def nested_dict(item: Any, key: str) -> dict[str, Any]:
    value = item.get(key) if isinstance(item, dict) else None
    return value if isinstance(value, dict) else {}


def get_pl_injuries() -> list[dict[str, Any]]:
    """Officiell skaderapport för Premier League, ett enda anrop per körning
    (inga andra anrop till den leverantören krävs).

    OBS: API-Football portar skadedata bakom en per-liga/säsong
    coverage-flagga. Om planen inte har täckning för PL kommer det här
    bara ge en tom lista — det märks först när vi kör mot en riktig
    nyckel, så det hanteras genom att helt enkelt inte visa panelen
    i stället för att krascha eller gissa."""
    if not APIFOOTBALL_KEY:
        return []
    season = current_season_start_year()
    try:
        payload = fetch_apifootball(
            "/injuries",
            {"league": APIFOOTBALL_PL_LEAGUE_ID, "season": season},
        )
    except Exception as exc:
        print(f"WARN PL-skaderapport misslyckades: {exc}")
        return []

    items: list[dict[str, Any]] = []
    entries = payload.get("response") if isinstance(payload, dict) and not payload.get("errors") else None
    if not isinstance(entries, list):
        return []
    for entry in entries:
        player = nested_dict(entry, "player")
        team = nested_dict(entry, "team")
        fixture = nested_dict(entry, "fixture")
        if not player.get("name"):
            continue
        items.append({
            "team": team.get("name"),
            "team_crest": team.get("logo"),
            "player": player.get("name"),
            "type": player.get("type"),
            "reason": player.get("reason"),
            "date": fixture.get("date"),
        })

    # Nyast per spelare överst, deduplicerat så samma spelare inte listas
    # flera gånger för olika matcher de missat.
    items.sort(key=lambda x: x.get("date") or "", reverse=True)
    seen: set[tuple[str | None, str | None]] = set()
    deduped: list[dict[str, Any]] = []
    for item in items:
        key = (item["team"], item["player"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped[:40]


def build_league(display_name: str, code: str) -> dict[str, Any] | None:
    try:
        standings = get_standings(code)
        if len(standings) < 14:
            raise ValueError("Ofullständig tabell")
        matches, recent_form = get_league_fixtures(code)
        for team_id, results in recent_form.items():
            if team_id in standings:
                standings[team_id]["form"] = results
    except Exception as exc:
        print(f"WARN {display_name}: kunde inte hämta data ({exc})")
        return None

    output_matches = []
    for index, raw in enumerate(matches):
        home_team = nested_dict(raw, "homeTeam")
        away_team = nested_dict(raw, "awayTeam")
        if not raw.get("id") or not home_team.get("name") or not away_team.get("name"):
            continue
        home = team_snapshot(home_team, standings)
        away = team_snapshot(away_team, standings)

        h2h = get_head_to_head(raw["id"], home["id"], away["id"]) if index < H2H_LOOKUP_LIMIT and raw.get("id") else None
        output_matches.append({
            "id": f"fd-{raw.get('id')}",
            "league": display_name,
            "utc_kickoff": raw.get("utcDate"),
            "kickoff_confirmed": raw.get("status") == "TIMED",
            "matchday": raw.get("matchday"),
            "venue": (raw.get("venue") or None),
            "home": home,
            "away": away,
            "h2h": h2h,
            "source": "football-data.org",
        })

    return {"competition_code": code, "table": build_table(standings), "matches": output_matches, "window_days": DAYS_AHEAD}


def main() -> int:
    if not FOOTBALL_DATA_TOKEN:
        print("FOOTBALL_DATA_API_KEY saknas — lämnar matches.json orört.")
        return 1

    previous = json.loads(OUTPUT_PATH.read_text(encoding="utf-8")) if OUTPUT_PATH.exists() else {}
    cached = previous.get("leagues", {})
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    leagues: dict[str, Any] = {}
    fresh = 0
    for display_name, code in LEAGUES:
        league_data = build_league(display_name, code)
        if league_data is not None:
            league_data["source_updated_at"] = now
            league_data["source_status"] = "fresh"
            if code == "PL":
                league_data["injuries"] = get_pl_injuries()
            leagues[display_name] = league_data
            fresh += 1
        elif cached.get(display_name):
            old = cached[display_name]
            leagues[display_name] = {**old, "source_status": "saved",
                                     "source_updated_at": old.get("source_updated_at") or previous.get("updated_at")}
    if not fresh:
        print("Ingen ligadata kunde hämtas; lämnar matches.json orört.")
        return 1

    payload = {"updated_at": now, "leagues": leagues}
    new_path = OUTPUT_PATH.with_suffix(".tmp")
    new_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    new_path.replace(OUTPUT_PATH)
    total_matches = sum(len(l["matches"]) for l in leagues.values())
    print(f"Skrev {total_matches} matcher över {len(leagues)} ligor (innehållet hade ändrats).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
