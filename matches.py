#!/usr/bin/env python3
"""
Hämtar kommande matcher, tabellplaceringar och en enkel, transparent
matchprognos per liga för Fotbollsbriefen.

Datakällor:
  - football-data.org (gratis, v4) — kommande matcher + tabell/form för
    samtliga fem ligor. Kräver miljövariabeln FOOTBALL_DATA_API_KEY.
  - API-Football — valfri, extra lagstatistik men BARA för Premier
    League, för att hålla oss inom den snäva gratiskvoten (100 anrop/
    dygn totalt). Kräver APIFOOTBALL_KEY. Går som standard direkt mot
    api-sports.io (registrera på dashboard.api-football.com, nyckeln
    finns under Account -> My Access). Sätt APIFOOTBALL_PROVIDER=rapidapi
    om du i stället vill gå via RapidAPI/Rapid-marknadsplatsen. Saknas
    nyckeln hoppas berikningen bara över.

Filen skrivs BARA om det faktiska matchinnehållet har ändrats sedan
förra körningen — annars lämnas matches.json orört så vi slipper
tomma commits/timestamp-churn var tredje timme när inget nytt har hänt
(matcher/tabeller ändras sällan mitt på dagen).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import unicodedata
from functools import lru_cache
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
MAX_MATCHES_PER_LEAGUE = 8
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


def get_scheduled_matches(competition_code: str) -> list[dict[str, Any]]:
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    date_from = today.isoformat()
    date_to = (today + dt.timedelta(days=DAYS_AHEAD)).isoformat()
    payload = fetch_football_data(
        f"/competitions/{competition_code}/matches?dateFrom={date_from}&dateTo={date_to}"
    )
    matches = payload.get("matches") if isinstance(payload, dict) else None
    if not isinstance(matches, list):
        raise ValueError("Oväntat svar för spelschemat")
    upcoming = []
    for fixture in matches:
        if not isinstance(fixture, dict) or fixture.get("status") not in {"SCHEDULED", "TIMED"}:
            continue
        kickoff = match_time(fixture.get("utcDate"))
        if kickoff is not None and kickoff > now:
            upcoming.append((kickoff, fixture))
    upcoming.sort(key=lambda item: item[0])
    return [fixture for _, fixture in upcoming[:MAX_MATCHES_PER_LEAGUE]]


def get_head_to_head(match_id: int) -> dict[str, Any] | None:
    try:
        payload = fetch_football_data(f"/matches/{match_id}/head2head?limit=10")
    except Exception:
        return None
    aggregates = payload.get("aggregates") if isinstance(payload, dict) else None
    if not isinstance(aggregates, dict):
        return None
    home, away = aggregates.get("homeTeam"), aggregates.get("awayTeam")
    total = aggregates.get("numberOfMatches")
    if not isinstance(home, dict) or not isinstance(away, dict) or not isinstance(total, int) or total < 1:
        return None
    home_wins, away_wins = home.get("wins"), away.get("wins")
    if not all(isinstance(value, int) and 0 <= value <= total for value in (home_wins, away_wins)):
        return None
    if home_wins + away_wins > total:
        return None
    return {"matches": total, "home_wins": home_wins, "away_wins": away_wins,
            "draws": total - home_wins - away_wins}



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


def _form_score(form: list[str]) -> float:
    """0-100 baserat på poäng i de senaste (max 5) matcherna."""
    if not form:
        return 50.0
    earned = sum(RESULT_POINTS.get(r, 0) for r in form)
    possible = len(form) * 3
    return (earned / possible) * 100 if possible else 50.0


def _table_score(position: int | None, total_teams: int | None) -> float:
    if not position or not total_teams:
        return 50.0
    # Klampad till 0-100: skyddar mot trasig/ofullständig tabelldata
    # (t.ex. en position som råkar ligga utanför antalet hämtade rader).
    raw = ((total_teams - position + 1) / total_teams) * 100
    return max(0.0, min(100.0, raw))


def _h2h_score(h2h: dict[str, Any] | None, home: bool) -> float:
    if not h2h or not h2h.get("matches"):
        return 50.0
    wins = h2h["home_wins"] if home else h2h["away_wins"]
    return max(0.0, min(100.0, (wins / h2h["matches"]) * 100))


def _apportion_to_100(values: dict[str, float]) -> dict[str, int]:
    """Rundar ett antal icke-negativa flyttal som summerar till ~100 till
    heltalsprocent som garanterat summerar till exakt 100 (largest-remainder-
    metoden). Förhindrar att avrundning kan ge en negativ eller >100 andel."""
    floors = {key: int(value // 1) for key, value in values.items()}
    remainder = 100 - sum(floors.values())
    remainders = sorted(values.items(), key=lambda kv: kv[1] - floors[kv[0]], reverse=True)
    result = dict(floors)
    for key, _ in remainders[:max(0, remainder)]:
        result[key] += 1
    return result


def predict_match(
    home: dict[str, Any],
    away: dict[str, Any],
    h2h: dict[str, Any] | None,
) -> dict[str, Any]:
    """Enkel, transparent prognos — INTE ett spelråd.

    Vikter: 45% formkurva (senaste 5 matcherna), 35% tabellplacering,
    20% inbördes möten, plus ett schablonmässigt hemmaplanstillägg.
    Allt bygger på offentligt tillgänglig tabell-/formdata, inga odds."""
    home_score = (
        0.45 * _form_score(home.get("form", []))
        + 0.35 * _table_score(home.get("position"), home.get("table_size"))
        + 0.20 * _h2h_score(h2h, home=True)
        + 8  # hemmaplansfördel
    )
    away_score = (
        0.45 * _form_score(away.get("form", []))
        + 0.35 * _table_score(away.get("position"), away.get("table_size"))
        + 0.20 * _h2h_score(h2h, home=False)
    )

    diff = home_score - away_score
    draw_pct = max(16.0, 30.0 - abs(diff) * 0.35)
    remaining = 100.0 - draw_pct

    total = home_score + away_score
    if total <= 0:
        home_share = away_share = 0.5
    else:
        home_share = home_score / total
        away_share = away_score / total

    home_pct = remaining * home_share
    away_pct = remaining * away_share

    # Largest-remainder-avrundning: garanterat icke-negativa heltal som
    # alltid summerar till exakt 100, oavsett indata.
    rounded = _apportion_to_100({"home": home_pct, "draw": draw_pct, "away": away_pct})

    return {
        "home_win_pct": rounded["home"],
        "draw_pct": rounded["draw"],
        "away_win_pct": rounded["away"],
        "basis": "Formkurva (45%), tabellplacering (35%), inbördes möten (20%) + hemmaplansfördel. "
                 "Statistisk uppskattning — inget spelråd.",
    }


def club_key(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    normalized = unicodedata.normalize("NFKD", value.casefold())
    words = re.findall(r"[a-z0-9]+", "".join(c for c in normalized if not unicodedata.combining(c)))
    return " ".join(w for w in words if w not in {"fc", "afc"})


@lru_cache(maxsize=2)
def pl_api_clubs(season: int) -> dict[str, int]:
    try:
        payload = fetch_apifootball("/teams", {"league": APIFOOTBALL_PL_LEAGUE_ID, "season": season})
        rows = payload.get("response") if isinstance(payload, dict) and not payload.get("errors") else None
        if not isinstance(rows, list):
            return {}
    except Exception as exc:
        print(f"WARN API-Football-lag kunde inte hämtas: {exc}")
        return {}
    ids: dict[str, set[int]] = {}
    for row in rows:
        team = row.get("team") if isinstance(row, dict) else None
        if isinstance(team, dict) and isinstance(team.get("id"), int):
            key = club_key(team.get("name"))
            if key:
                ids.setdefault(key, set()).add(team["id"])
    return {name: next(iter(matches)) for name, matches in ids.items() if len(matches) == 1}


def nested_dict(item: Any, key: str) -> dict[str, Any]:
    value = item.get(key) if isinstance(item, dict) else None
    return value if isinstance(value, dict) else {}


@lru_cache(maxsize=24)
def summarize_pl_club(season: int, team_id: int) -> dict[str, Any] | None:
    try:
        payload = fetch_apifootball("/teams/statistics",
                                  {"league": APIFOOTBALL_PL_LEAGUE_ID, "season": season, "team": team_id})
        if not isinstance(payload, dict) or payload.get("errors"):
            return None
        stats = payload.get("response")
        if not isinstance(stats, dict) or nested_dict(stats, "team").get("id") != team_id:
            return None
        fixtures, goals = nested_dict(stats, "fixtures"), nested_dict(stats, "goals")
        row = {
            "clean_sheets": nested_dict(stats, "clean_sheet").get("total"),
            "avg_goals_for": nested_dict(nested_dict(goals, "for"), "average").get("total"),
            "avg_goals_against": nested_dict(nested_dict(goals, "against"), "average").get("total"),
            "wins_home": nested_dict(fixtures, "wins").get("home"),
            "wins_away": nested_dict(fixtures, "wins").get("away"),
        }
        row = {key: value if isinstance(value, (str, int, float)) else None for key, value in row.items()}
        return row if any(value is not None for value in row.values()) else None
    except Exception as exc:
        print(f"WARN API-Football-berikning uteblir: {exc}")
        return None


def enrich_with_apifootball_pl(home: dict[str, Any], away: dict[str, Any]) -> dict[str, Any] | None:
    if not APIFOOTBALL_KEY:
        return None
    season = current_season_start_year()
    catalog = pl_api_clubs(season)
    home_id, away_id = (catalog.get(club_key(team.get("name"))) for team in (home, away))
    # The providers use different identifiers. Skip unmatched names rather than guess.
    if not home_id or not away_id or home_id == away_id:
        return None
    home_stats, away_stats = (summarize_pl_club(season, team_id) for team_id in (home_id, away_id))
    return {"home": home_stats, "away": away_stats} if home_stats and away_stats else None


def get_pl_injuries() -> list[dict[str, Any]]:
    """Officiell skaderapport för Premier League, ett enda anrop per körning
    (billigt — vi kör redan flera API-Football-anrop för PL varje körning
    och håller oss ändå gott och väl under 100/dygn).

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
        matches = get_scheduled_matches(code)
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

        h2h = get_head_to_head(raw["id"]) if index < H2H_LOOKUP_LIMIT and raw.get("id") else None
        prediction = predict_match(home, away, h2h)

        extra_stats = None
        if code == "PL":
            extra_stats = enrich_with_apifootball_pl(home_team, away_team)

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
            "prediction": prediction,
            "extra_stats": extra_stats,
            "source": "football-data.org" + (" + API-Football" if extra_stats else ""),
        })

    return {"competition_code": code, "table": build_table(standings), "matches": output_matches}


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
