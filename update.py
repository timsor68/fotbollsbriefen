#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import re
import ssl
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from difflib import SequenceMatcher
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from functools import lru_cache
from typing import Any

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "sources.json"
OUTPUT_PATH = ROOT / "news.json"
USER_AGENT = "Mozilla/5.0 Fotbollsbriefen/ArticleIntro-1.1"
NOW = dt.datetime.now(dt.timezone.utc)

# Enkel ordlista för att koppla nyheter till spelare/tränare och klubbar för bildarkivet
FAMOUS_ENTITIES = {
    "Klopp": ("jurgen-klopp", "coaches"),
    "Alonso": ("xabi-alonso", "coaches"),
    "Trossard": ("leandro-trossard", "players"),
    "Vuskovic": ("luka-vuskovic", "players"),
    "Baum": ("lisa-baum", "players"),
    "Balogun": ("folarin-balogun", "players"),
    "Tielemans": ("youri-tielemans", "players"),
    "Guardiola": ("pep-guardiola", "coaches"),
    "Arteta": ("mikel-arteta", "coaches"),
    "Haaland": ("erling-haaland", "players"),
    "Mbappe": ("kylian-mbappe", "players"),
    "Messi": ("lionel-messi", "players"),
    "Maradona": ("diego-maradona", "players"),
}

FAMOUS_CLUBS = {
    "Arsenal": "arsenal",
    "Man Utd": "manchester-united",
    "Manchester United": "manchester-united",
    "Man City": "manchester-city",
    "Manchester City": "manchester-city",
    "Liverpool": "liverpool",
    "Chelsea": "chelsea",
    "Tottenham": "tottenham",
    "Spurs": "tottenham",
    "Brighton": "brighton",
    "Everton": "everton",
    "Real Madrid": "real-madrid",
    "Barcelona": "barcelona",
    "Bayern": "bayern-munich",
    "Dortmund": "borussia-dortmund",
    "Paris Saint-Germain": "psg",
    "PSG": "psg",
}

# Utökad för att stoppa kändis-/livsstilsartiklar utan sportsligt nyhetsvärde
JUNK_RE = re.compile(
    r"\b(shop|store|shirt|jersey|kit|merchandise|tickets?|hospitality|gallery|"
    r"training gallery|inside training|watch now|video|quiz|wallpaper|download|"
    r"membership|museum|tour|matchday programme|podcast|fixtures?|kick-?off|"
    r"line-?up|starting xi|team news|live blog|live updates|academy|under-18|u18|"
    r"under-21|u21|women'?s|kids?|press conference|best of|how to watch|preview|"
    r"highlights|match report|standings|table|full-time|final score|"
    r"hair-stylist|haircut|barber|frisör|frisyr|fashion|style|lifestyle)\b",
    re.I,
)

# Utökad för att blockera IOK, OS-politik, orientering/simning/friidrott m.fl.
# icke-fotbollsrelaterade sporter som annars läcker in via breda SVT/allmänna sportkällor.
OTHER_SPORTS_RE = re.compile(
    r"\b(crick|golf|mcilroy|tiger woods|formula 1|f1|indycar|tennis|wimbledon|djokovic|"
    r"alcaraz|swimming|simning|simhopp|simstjärn\w*|simmare\w*|guldfyrling|athlet|rugby|nfl|"
    r"super bowl|nba|basket|baseball|"
    r"boxning|boxing|ufc|t20|test match|ashes|ryder cup|olympic|olympiska|os-hjält\w*|"
    r"os-guld|em-guld(?!.{0,20}fotboll)|"
    r"horse racing|jockey|dettori|newmarket|ascot|cheltenham|grand national|"
    r"equestrian|showjumping|dressage|ridsport|"
    r"skid|längdskid|skidskytte|alpin|slalom|frida karlsson|ebba andersson|kalla|"
    r"jonna sundling|shiffrin|victoriapris|victoriastipend|friidrott|löpning|"
    r"stavhopp|duplantis|ståhl|diskus|höjdhopp|ishockey|hockey|shl|nhl|"
    r"orientering|orienteering|stafetten|sträckan(?!.{0,15}fotboll)|"
    r"beachvolley\w*|volleyboll|handboll|innebandy|bordtennis|badminton|"
    r"brottning|gymnastik|cykel(?:sport|lopp|tempo)|cycling|roddare|rodd|"
    r"kanot|paddling|fäktning|fencing|bowling|curling|"
    r"shubman gill|julien alfred|tharp|axar patel|odi|häck|edgbaston|stands|"
    r"iok|ioc|olympiska kommitt|eu-stöd|sportpolitik)\w*",
    re.I,
)

NEWS_SIGNAL_RE = re.compile(
    r"\b(sign|signs|signed|transfer|joins|joined|appoint|appointed|sack|sacked|"
    r"leaves|left|contract|renew|extension|injury|injured|operation|surgery|"
    r"director|manager|coach|ban|suspension|investigation|fine|takeover|ownership|"
    r"bid|agreement|deal|medical|loan|release clause|retire|retirement|statement|"
    r"confirmed|official|agrees|talks|negotiations|offer|rejects?|accepts?|"
    r"värvning|klar för|kontrakt|skada|skadad|förlänger|tränare|sparkas|säljs)\b",
    re.I,
)

LOW_VALUE_TITLE_RE = re.compile(
    r"\b(transfer news today|latest transfer news|round-up|daily round-up|"
    r"what we learned|five things|everything you need to know|explained|"
    r"all you need to know|official website|club website|homepage)\b",
    re.I,
)

LIVE_AND_GOSSIP_RE = re.compile(
    r"\b(transfer centre live|transfer live|live transfer|deadline day live|"
    r"live blog|rumour mill|rumor mill|gossip|latest rumours?|latest rumors?|"
    r"transfer updates and rumours|transfer updates and rumors)\b",
    re.I,
)

CLUB_MARKETING_RE = re.compile(
    r"\b(supporters? club|fan club|membership|hospitality|tickets?|shop|store|"
    r"merchandise|museum|stadium tour|community programme|community program|"
    r"charity|foundation|meet the fans|we love you|official supporters?)\b",
    re.I,
)

CLICKBAIT_RE = re.compile(
    r"\b(iconic|stunning|amazing|fantastic|incredible|shock|shocking|"
    r"could change everything|you won't believe)\b",
    re.I,
)

NON_NEWS_PROFILE_RE = re.compile(
    r"\b(here we go.*phrase|phrase happened by accident|origin of.*phrase|"
    r"meet the journalist|inside the life of|journey to becoming)\b",
    re.I,
)

OFF_TOPIC_RE = re.compile(
    r"\b(crypto-backed|cryptocurrency|crypto market|nft|web3|"
    r"picks two midfielders to keep|picks .* to keep at)\b",
    re.I,
)

TRUSTED_PUBLISHERS = {
    "Reuters", "BBC Sport", "Simon Stone / BBC Sport",
    "David Ornstein / The Athletic", "The Athletic", "Fabrizio Romano",
    "Gianluca Di Marzio", "Sky Sports", "Kicker", "L'Équipe",
    "RMC Sport", "The Guardian", "ESPN", "Football Italia",
    "Marca", "AS", "Mundo Deportivo", "Football España", "Bulinews",
    "Paul Joyce", "Sam Lee", "Laurie Whitwell", "James Pearce", "Guillem Balagué",
    "SVT Sport", "SvenskaFans", "Fotbolltransfers", "Fotbollskanalen"
}

BLOCKED_PUBLISHERS = {
    "Business Upturn", "FootballTransfers", "Sports Mole", "CaughtOffside",
    "TEAMtalk", "Transfer Tavern", "Football365", "OneFootball", "Tribuna.com",
    "Opinion Nigeria", "Daily Post Nigeria", "Crypto Briefing",
    "Football FanCast", "GiveMeSport", "EPL Index", "The Hard Tackle",
    "The Peoples Person", "Football Insider", "Soccer Laduma", "Sportskeeda",
    "The Sun", "Daily Mail", "Mirror", "Express",
}

SOURCE_ALIASES = {
    "BBC": "BBC Sport",
    "BBC.com": "BBC Sport",
    "Reuters.com": "Reuters",
    "The Athletic - The New York Times": "The Athletic",
    "The New York Times": "The Athletic",
    "Sky Sports Football": "Sky Sports",
    "GianlucaDiMarzio.com": "Gianluca Di Marzio",
    "Official Manchester United Website": "Manchester United",
    "Chelsea Football Club": "Chelsea",
    "Manchester City FC": "Manchester City",
    "Liverpool FC": "Liverpool",
    "Arsenal.com": "Arsenal",
    "Juventus.com": "Juventus",
}

SOURCE_RANK = {
    "Reuters": 105,
    "BBC Sport": 104,
    "Simon Stone / BBC Sport": 104,
    "David Ornstein / The Athletic": 103,
    "Paul Joyce": 103,
    "The Athletic": 102,
    "SVT Sport": 102,
    "Fabrizio Romano": 101,
    "Gianluca Di Marzio": 101,
    "Sam Lee": 100,
    "Laurie Whitwell": 100,
    "James Pearce": 100,
    "Guillem Balagué": 99,
    "Fotbolltransfers": 96,
    "Sky Sports": 95,
    "Fotbollskanalen": 93,
    "The Guardian": 91,
    "SvenskaFans": 90,
    "ESPN": 89,
    "Football Italia": 88,
    "Football España": 91,
    "Bulinews": 90,
}

OFFICIAL_SOURCES = {
    "Manchester United", "Manchester City", "Liverpool", "Arsenal", "Chelsea",
    "Tottenham Hotspur", "Newcastle United", "Aston Villa", "Barcelona",
    "Real Madrid", "Inter", "AC Milan", "Juventus",
    "Bayern Munich", "Borussia Dortmund", "Bayer Leverkusen",
    "Monaco",
}

DOMAIN_RE = re.compile(
    r"(?:\s|^)(?:[A-Za-z0-9-]+\.)+(?:com|net|org|co\.uk|it|fr|de|es|se)\b",
    re.I,
)

SOURCE_RESIDUE_RE = re.compile(
    r"\b(?:Reuters|BBC Sport|Sky Sports|The Athletic|Football Italia|ESPN|"
    r"The Guardian|L'Équipe|RMC Sport|Marca|AS|Mundo Deportivo|Official Site|"
    r"Official Website|Latest News|News)\b\s*$",
    re.I,
)

STOPWORDS = {
    "the", "and", "for", "from", "with", "into", "over", "after", "before",
    "amid", "about", "near", "close", "sign", "signs", "signed", "transfer",
    "news", "official", "football", "club", "deal", "move", "talks", "report",
    "reports", "latest", "today", "why", "what", "how", "when", "this", "that",
}

SWEDISH_WORDS = {"och", "att", "en", "ett", "med", "om", "eller", "men", "hos", "till", "från", "av", "på", "i"}


def fetch(url: str, timeout: int = 22) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(
        request,
        timeout=timeout,
        context=ssl.create_default_context(),
    ) as response:
        return response.read()


def clean_text(value: str) -> str:
    value = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", value).strip()


def parse_date(value: str) -> dt.datetime | None:
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        try:
            return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
        except Exception:
            return None


def normalize(value: str) -> str:
    value = re.sub(r"[^a-zåäö0-9 ]", " ", value.lower())
    return re.sub(r"\s+", " ", value).strip()


def significant_words(value: str) -> set[str]:
    return {
        word for word in re.findall(r"[a-zåäö0-9]+", normalize(value))
        if len(word) >= 4 and word not in STOPWORDS
    }


def similarity(first: str, second: str) -> float:
    if not first or not second:
        return 0.0
    return SequenceMatcher(None, normalize(first), normalize(second)).ratio()


def node_text(node: ET.Element, names: list[str]) -> str:
    for name in names:
        child = node.find(name)
        if child is not None and child.text:
            return child.text.strip()
    return ""


def google_news_url(query: str, days: int) -> str:
    query = f"{query} when:{days}d"
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": query, "hl": "sv-SE", "gl": "SE", "ceid": "SE:sv"} if "fotbollskanalen" in query else {"q": query, "hl": "en-GB", "gl": "GB", "ceid": "GB:en"}
    )


def split_google_title(raw_title: str) -> tuple[str, str | None]:
    if " - " not in raw_title:
        return raw_title.strip(), None
    title, publisher = raw_title.rsplit(" - ", 1)
    return title.strip(), publisher.strip()


def clean_headline(title: str) -> str:
    title = clean_text(title)
    title = re.sub(
        r"\s*[\|\-–—]\s*(Official Site|Official Website|News|Latest News|SVT Sport|Fotbollskanalen|SvenskaFans).*$",
        "",
        title,
        flags=re.I,
    )
    return re.sub(r"\s+", " ", title).strip(" .-|–—")


def clean_excerpt(summary: str, title: str) -> str:
    summary = clean_text(summary)
    summary = DOMAIN_RE.sub(" ", summary)
    summary = SOURCE_RESIDUE_RE.sub("", summary).strip(" .-|–—")
    if similarity(title, summary) >= 0.86:
        return ""

    sentences: list[str] = []
    seen: set[str] = set()
    for sentence in re.split(r"(?<=[.!?])\s+", summary):
        sentence = clean_text(sentence)
        if len(sentence) < 35 or similarity(title, sentence) >= 0.86:
            continue
        key = normalize(sentence)
        if not key or key in seen:
            continue
        seen.add(key)
        sentences.append(sentence)
        if len(sentences) >= 3:
            break
    return " ".join(sentences)[:850]


INJURY_NEWS_RE = re.compile(
    r"\b(?:injur(?:y|ies)(?![-\s]+time\b)|injured|hamstring|torn acl|ruptured acl|"
    r"concussion|broken (?:ankle|leg|foot)|skad(?:a|an|ad|ade|or|orna)|"
    r"(?:knä|fot|lår)skad\w*|korsband\w*|hjärnskakning)\b", re.I
)

# A published byline, matched exactly in a verified publisher feed. No name
# matching in headlines, Google labels or unrelated publisher names.
EXPERT_PUBLISHERS = {
    "The Guardian": {"Luke Entwistle", "Sid Lowe", "Jonathan Wilson", "Philippe Auclair"},
    "Bulinews": {"Rune Gjerulff", "Eskender Tamrat"},
    "BBC Sport": {"Simon Stone", "Guillem Balagué"},
    "The Athletic": {"David Ornstein", "Laurie Whitwell", "James Pearce", "Sam Lee"},
    "Football Italia": {"James Horncastle", "Gianluca Di Marzio"},
}


def is_expert_byline(byline: str, publisher: str) -> bool:
    return byline.casefold() in {author.casefold() for author in EXPERT_PUBLISHERS.get(publisher, set())}


# Club names are season-dependent. Use our current standings rather than
# treating every historic Premier League club as a current member.
PL_ALIASES = {
    "Manchester City FC": ("man city",), "Manchester United FC": ("man utd", "man united"),
    "Tottenham Hotspur FC": ("tottenham", "spurs"), "Newcastle United FC": ("newcastle",),
    "Brighton & Hove Albion FC": ("brighton",), "Leeds United FC": ("leeds",),
    "AFC Bournemouth": ("bournemouth",), "Hull City AFC": ("hull",),
    "Coventry City FC": ("coventry",), "Ipswich Town FC": ("ipswich",),
    "Wolverhampton Wanderers FC": ("wolves", "wolverhampton"),
    "West Ham United FC": ("west ham",), "Nottingham Forest FC": ("nottingham forest",),
    "Sunderland AFC": ("sunderland",),
}

@lru_cache(maxsize=1)
def premier_league_names() -> tuple[str, ...]:
    try:
        data = json.loads((ROOT / "matches.json").read_text(encoding="utf-8"))
        snapshot = parse_date(data.get("updated_at", ""))
        if snapshot is None or abs((NOW - snapshot).total_seconds()) > 7 * 86400:
            return ()  # stale standings must not turn old membership into fact
        table = data["leagues"]["Premier League"]["table"]
        if len(table) != 20:
            return ()
        names = set()
        for row in table:
            team = row["team_name"]
            names.add(re.sub(r"\b(?:FC|AFC)\b", "", team).strip().lower())
            names.update(PL_ALIASES.get(team, ()))
        return tuple(sorted(names))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ()

CHAMPIONSHIP_RE = re.compile(r"\b(?:EFL |Sky Bet )?Championship\b", re.I)
MATCH_REPORT_RE = re.compile(r"/report/\d+(?:/|$)", re.I)
GENERIC_STORY_WORDS = {"double", "steers", "past", "win", "wins", "winner", "victory", "beat", "beats", "back", "late", "early", "return", "returns", "goal", "goals", "football", "championship", "premier", "league", "match", "report", "first", "second", "season", "club", "team", "new"}

def story_words(value: str) -> set[str]:
    return significant_words(value) - GENERIC_STORY_WORDS

def relevant_excerpt(summary: str, title: str) -> bool:
    # Prefer a source link to an unsupported summary. Generic headline verbs
    # or competition terminology alone do not identify the actual event.
    return bool(story_words(summary) & story_words(title))

def match_report_categories(cats: list[str], title: str, summary: str, url: str) -> list[str]:
    if MATCH_REPORT_RE.search(urllib.parse.urlsplit(url).path) and (
        CHAMPIONSHIP_RE.search(title) or (relevant_excerpt(summary, title) and CHAMPIONSHIP_RE.search(summary))
    ):
        leagues = {"Premier League", "La Liga", "Serie A", "Bundesliga", "Ligue 1", "Football"}
        return list(dict.fromkeys(["Championship", *(c for c in cats if c not in leagues)]))
    return cats

def categories(title: str, publisher: str = "") -> list[str]:
    lowered = title.lower()
    output: list[str] = []

    if publisher in {"SVT Sport", "SvenskaFans", "Fotbolltransfers", "Fotbollskanalen"}:
        output.append("Sverige")

    pairs = [
        ("Premier League", r"\bpremier league\b"),
        ("La Liga", r"barcelona|real madrid|atl[eé]tico|la liga|sevilla|villarreal|valencia|celta"),
        ("Serie A", r"juventus|milan|\binter\b|napoli|\broma\b|lazio|atalanta|fiorentina|serie a"),
        ("Bundesliga", r"bayern|dortmund|leverkusen|bundesliga|leipzig|frankfurt"),
        ("Ligue 1", r"psg|paris saint|paris fc|marseille|monaco|lyon|ligue 1|\brc lens\b|\blosc\b|\blille\b|\bogc nice\b"),
        ("Transfer", r"transfer|sign|deal|bid|joins|move|contract|renew|loan|medical|talks|agreement|värvning|övergång"),
        ("Coach", r"manager|coach|head coach|trainer|sack|appointed|tränare|sparkas"),
        ("Club management", r"sporting director|director of football|chief executive|ceo|owner|ownership"),
    ]
    for category, pattern in pairs:
        if re.search(pattern, lowered):
            output.append(category)

    if "Premier League" not in output and any(
        re.search(r"\b" + re.escape(name) + r"\b", lowered) for name in premier_league_names()
    ):
        output.append("Premier League")
    if INJURY_NEWS_RE.search(title):
        output.append("Injury")
    return output or ["Football"]


def source_status(source: str, source_count: int) -> str:
    if source in OFFICIAL_SOURCES:
        return "Official"
    if source_count >= 2:
        return "Reported by several outlets"
    if source in {"Reuters", "BBC Sport", "Simon Stone / BBC Sport", "SVT Sport"}:
        return "Confirmed"
    if source in {
        "David Ornstein / The Athletic",
        "Fabrizio Romano",
        "The Athletic",
    }:
        return "Highly credible"
    return "Reported"


def normalized_source(name: str) -> str:
    return SOURCE_ALIASES.get(name.strip(), name.strip())


def source_score(name: str, configured_priority: int) -> int:
    name = normalized_source(name)
    if name in SOURCE_RANK:
        return SOURCE_RANK[name]
    if name in OFFICIAL_SOURCES:
        return 90
    return configured_priority


def rank_sources(sources: list[dict[str, str]]) -> list[dict[str, str]]:
    unique: dict[str, dict[str, str]] = {}
    for source in sources:
        name = normalized_source(source.get("name", ""))
        if not name or name in BLOCKED_PUBLISHERS:
            continue
        if name not in unique:
            unique[name] = {"name": name, "url": source.get("url", "")}
    return sorted(
        unique.values(),
        key=lambda source: source_score(source["name"], 50),
        reverse=True,
    )


def quality_score(
    title: str,
    description: str,
    publisher: str,
    configured_priority: int,
) -> int:
    combined = f"{title} {description}"
    score = source_score(publisher, configured_priority)
    if publisher in TRUSTED_PUBLISHERS or publisher in OFFICIAL_SOURCES:
        score += 25
    if NEWS_SIGNAL_RE.search(combined):
        score += 20
    if publisher in OFFICIAL_SOURCES and NEWS_SIGNAL_RE.search(combined):
        score += 10
    if JUNK_RE.search(combined):
        score -= 150
    if OTHER_SPORTS_RE.search(combined):
        score -= 200
    if LOW_VALUE_TITLE_RE.search(title):
        score -= 100
    if LIVE_AND_GOSSIP_RE.search(title):
        score -= 180
    if CLUB_MARKETING_RE.search(combined):
        score -= 180
    if CLICKBAIT_RE.search(title) and publisher not in TRUSTED_PUBLISHERS and publisher not in OFFICIAL_SOURCES:
        score -= 70
    if publisher not in TRUSTED_PUBLISHERS and publisher not in OFFICIAL_SOURCES:
        score -= 25
    if len(clean_text(description)) < 45:
        score -= 15
    return score


NON_ENGLISH_WORDS = {
    "della", "degli", "delle", "alla", "allo", "agli", "nella", "nello",
    "calciomercato", "arriva", "arrivano", "giocatore", "allenatore",
    "squadra", "ufficiale", "contratto", "infortunio", "prestito", "cessione",
    "avec", "pour", "chez", "dans", "entraîneur", "entraineur",
    "joueur", "équipe", "equipe", "blessure", "contrat", "prêt", "pret",
    "fichaje", "fichajes", "entrenador", "jugador", "equipo", "lesion",
    "lesión", "contrato", "cesion", "cesión", "llega", "llegan",
    "spieler", "vertrag", "verletzung", "wechsel", "verpflichtet",
    "mannschaft", "bundestrainer",
}

NON_ENGLISH_FUNCTION_WORDS = {
    "della", "degli", "delle", "nella", "nello", "agli", "allo",
    "avec", "pour", "chez", "dans", "des", "les",
    "para", "desde", "hasta", "tambien", "también",
    "der", "die", "das", "ein", "eine", "einen", "einem", "einer", "und", "für",
}


def is_acceptable_language(title: str, description: str = "") -> bool:
    text = clean_text(f"{title} {description}").lower()
    words = re.findall(r"[a-zåäöà-öø-ÿ]+", text)

    swedish_hits = sum(word in SWEDISH_WORDS for word in words)
    if swedish_hits >= 2:
        return True

    strong_hits = sum(word in NON_ENGLISH_WORDS for word in words)
    function_hits = sum(word in NON_ENGLISH_FUNCTION_WORDS for word in words)

    if strong_hits >= 1 or function_hits >= 3:
        return False

    return True


ARTICLE_BLOCKLIST_RE = re.compile(
    r"\b(cookie|privacy|newsletter|subscribe|sign up|advertisement|"
    r"related articles?|read more|follow us|share this article|"
    r"all rights reserved|terms and conditions|accept all|manage preferences)\b",
    re.I,
)

ARTICLE_BOILERPLATE_RE = re.compile(
    r"^(home|football|sport|sports|news|latest|menu|search|live|"
    r"advertisement|skip to content)$",
    re.I,
)


class ParagraphExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._inside_p = False
        self._inside_ignored = 0
        self._buffer: list[str] = []
        self.paragraphs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "nav", "footer", "header", "aside", "form", "noscript"}:
            self._inside_ignored += 1
            return
        if self._inside_ignored:
            return
        if tag == "p":
            self._inside_p = True
            self._buffer = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "nav", "footer", "header", "aside", "form", "noscript"}:
            if self._inside_ignored:
                self._inside_ignored -= 1
            return
        if self._inside_ignored:
            return
        if tag == "p" and self._inside_p:
            text = clean_text(" ".join(self._buffer))
            if text:
                self.paragraphs.append(text)
            self._inside_p = False
            self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._inside_p and not self._inside_ignored:
            self._buffer.append(data)


class MetaExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "meta":
            return
        attr = {k.lower(): (v or "") for k, v in attrs}
        key = (attr.get("property") or attr.get("name") or "").lower()
        content = attr.get("content", "").strip()
        if key and content and key not in self.meta:
            self.meta[key] = content


def is_article_url(url: str) -> bool:
    try:
        split = urllib.parse.urlsplit(url)
        host = (split.hostname or "").lower()
        if split.scheme not in {"https", "http"} or not host:
            return False
        if host in {"googleusercontent.com", "gstatic.com"} or host.endswith((".googleusercontent.com", ".gstatic.com")):
            return False
        if host in {"google.com", "www.google.com", "policies.google.com", "support.google.com"}:
            return False
        return not re.search(r"\.(?:png|jpe?g|gif|webp|svg|ico)$", split.path, re.I)
    except ValueError:
        return False


def resolve_article_url(url: str) -> str:
    if "news.google.com" not in url:
        return url
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=15, context=ssl.create_default_context()) as response:
            final = response.geturl()
            if "news.google.com" not in final:
                return final if is_article_url(final) and "image/" not in response.headers.get("Content-Type", "").lower() else url
            page = response.read().decode("utf-8", errors="replace")
    except Exception:
        return url

    for pattern in (
        r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\'](https?://[^"\']+)',
        r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\'](https?://[^"\']+)',
        r'data-n-au=["\'](https?://[^"\']+)',
    ):
        for match in re.finditer(pattern, page, re.I):
            candidate = html.unescape(match.group(1))
            if "news.google.com" not in candidate and is_article_url(candidate):
                return candidate
    return url


def usable_article_paragraph(text: str, title: str) -> bool:
    text = clean_text(text)
    if len(text) < 70 or len(text) > 900:
        return False
    if ARTICLE_BLOCKLIST_RE.search(text):
        return False
    if ARTICLE_BOILERPLATE_RE.fullmatch(text):
        return False
    if similarity(title, text) >= 0.86:
        return False

    words = text.split()
    if len(words) < 12:
        return False

    if text.count("|") >= 2 or text.count("›") >= 2:
        return False

    return True


def article_meta_description(meta: dict[str, str], title: str) -> str:
    candidate = clean_text(
        meta.get("og:description")
        or meta.get("twitter:description")
        or meta.get("description")
        or ""
    )
    if not candidate:
        return ""
    candidate = SOURCE_RESIDUE_RE.sub("", candidate).strip(" .-|–—")
    if (
        len(candidate) < 60
        or not relevant_excerpt(candidate, title)
        or similarity(title, candidate) >= 0.9
        or ARTICLE_BLOCKLIST_RE.search(candidate)
    ):
        return ""
    return candidate[:500]


def extract_article_metadata(article_url: str, title: str, competition_out: dict[str, str] | None = None) -> tuple[str, str]:
    try:
        if "news.google.com" in article_url:
            return "", ""

        html_bytes = fetch(article_url, timeout=15)
        encoding = "utf-8"
        match = re.search(
            br'charset=["\']?\s*([A-Za-z0-9._-]+)',
            html_bytes[:5000],
            re.I,
        )
        if match:
            encoding = match.group(1).decode("ascii", errors="ignore") or "utf-8"

        page = html_bytes.decode(encoding, errors="replace")

        meta_parser = MetaExtractor()
        meta_parser.feed(page)

        page_title = meta_parser.meta.get("og:title") or meta_parser.meta.get("title") or ""
        # The fetched page itself must identify the story before we trust its photo.
        if page_title and not relevant_excerpt(page_title, title):
            return "", ""
        if competition_out is not None and MATCH_REPORT_RE.search(urllib.parse.urlsplit(article_url).path):
            for field in ("description", "x:description", "og:description"):
                value = meta_parser.meta.get(field, "")
                if relevant_excerpt(value, title) and CHAMPIONSHIP_RE.search(value):
                    competition_out["league"] = "Championship"
                    break
        og_image = meta_parser.meta.get("og:image") or ""

        meta_summary = article_meta_description(meta_parser.meta, title)
        if meta_summary:
            return meta_summary, og_image

        parser = ParagraphExtractor()
        parser.feed(page)

        selected: list[str] = []
        seen: set[str] = set()
        for paragraph in parser.paragraphs:
            paragraph = clean_text(paragraph)
            key = normalize(paragraph)
            if not key or key in seen:
                continue
            seen.add(key)

            if not usable_article_paragraph(paragraph, title) or not relevant_excerpt(paragraph, title):
                continue

            selected.append(paragraph)
            if len(" ".join(selected)) >= 220 or len(selected) >= 2:
                break

        return " ".join(selected)[:850], og_image
    except Exception:
        return "", ""


def rss_only_summary(title: str, rss_description: str) -> str:
    rss_summary = clean_excerpt(rss_description, title)
    if rss_summary and len(rss_summary) >= 70 and relevant_excerpt(rss_summary, title):
        return rss_summary

    fragment = clean_text(rss_description)
    fragment = DOMAIN_RE.sub(" ", fragment)
    fragment = SOURCE_RESIDUE_RE.sub("", fragment).strip(" .-|–—")
    if (
        len(fragment) >= 45
        and relevant_excerpt(fragment, title)
        and similarity(title, fragment) < 0.86
        and not ARTICLE_BLOCKLIST_RE.search(fragment)
    ):
        return fragment[:500]
    return ""


def parse_feed(xml_bytes: bytes, source: dict[str, Any], cutoff: dt.datetime) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_bytes)
    output: list[dict[str, Any]] = []

    for node in root.findall(".//item"):
        raw_title = clean_text(node_text(node, ["title"]))
        link = clean_text(node_text(node, ["link"]))
        published = parse_date(node_text(node, ["pubDate", "published", "updated"]))
        raw_description = node_text(node, ["description", "summary"])
        content_encoded = node_text(node, ["{http://purl.org/rss/1.0/modules/content/}encoded"])
        # Prefer the editorial RSS excerpt over the whole page. Full body often
        # includes unrelated promotions/other sports that falsely reject the story.
        raw_description = (clean_text(raw_description) or clean_text(content_encoded))[:600]

        if not raw_title or not link or not published or published < cutoff:
            continue

        if source["type"] == "google":
            title, publisher = split_google_title(raw_title)
            publisher = normalized_source(publisher or source["name"])
        else:
            title = raw_title
            publisher = normalized_source(source["name"])

        title = clean_headline(title)
        combined = f"{title} {raw_description}"

        if not is_acceptable_language(title, raw_description):
            continue
        if publisher in BLOCKED_PUBLISHERS:
            continue
        if JUNK_RE.search(combined) or OTHER_SPORTS_RE.search(combined) or LOW_VALUE_TITLE_RE.search(title):
            continue
        if LIVE_AND_GOSSIP_RE.search(title):
            continue
        if CLUB_MARKETING_RE.search(combined):
            continue
        if NON_NEWS_PROFILE_RE.search(combined):
            continue
        if OFF_TOPIC_RE.search(combined):
            continue
        if publisher in OFFICIAL_SOURCES and not NEWS_SIGNAL_RE.search(combined):
            continue

        score = quality_score(
            title,
            raw_description,
            publisher,
            int(source.get("priority", 50)),
        )
        if score < 95:
            continue

        summary = rss_only_summary(title, raw_description)
        cats = categories(title, publisher)
        hint = source.get("league") if source["type"] == "rss" else None
        if hint and hint not in cats:
            # Even specialist feeds can contain lower leagues, national teams or cups.
            # Keep their slot only when a positive league cue actually exists.
            cues = {
                "Ligue 1": r"(?i)\bligue\s+1\b|\b(?:lens|nice|rennes|strasbourg|nantes|toulouse|lorient|le havre|angers|auxerre)\b",
                "La Liga": r"(?i)\bla\s*liga\b|\b(?:getafe|espanyol|osasuna|alav[eé]s|girona|elche|real sociedad|athletic club|betis|levante|mallorca)\b",
                "Serie A": r"(?i)\bserie\s+a\b|\b(?:como|bologna|sassuolo|torino|udinese|genoa|cremonese|pisa|cagliari)\b",
                "Bundesliga": r"(?i)(?<!2\. )\bbundesliga\b|\b(?:mainz|werder|freiburg|stuttgart|hoffenheim|augsburg|wolfsburg|heidenheim|gladbach|hamburg|union berlin)\b",
            }
            if hint in cues and re.search(cues[hint], combined):
                cats = [c for c in cats if c != "Football"] + [hint]

        cats = match_report_categories(cats, title, summary, link)
        byline = ""
        if source["type"] == "rss":
            raw_byline = clean_text(node_text(node, ["{http://purl.org/dc/elements/1.1/}creator", "author"]))
            if 2 <= len(raw_byline) <= 80 and "@" not in raw_byline:
                byline = raw_byline
        if byline and is_expert_byline(byline, publisher):
            cats.append("Experter")

        output.append({
            "published_at": published.isoformat(),
            **({"byline": byline} if byline else {}),
            "updated_at": published.isoformat(),
            "title": title,
            "summary": summary,
            "category": cats,
            "status": source_status(publisher, 1),
            "entity": "",
            "entity_type": "players",
            "club": "",
            "image": "",
            "source_priority": score,
            "sources": [{"name": publisher, "url": link}],
            "language": "en",
        })

    return output


ATHLETIC_PODCAST_EXPERTS = ("David Ornstein", "James Pearce", "Laurie Whitwell", "Sam Lee")
ROMANO_CHANNEL_ID = "UCX1em-uaFMS02Rrk_Bowyng"
ATOM = "{http://www.w3.org/2005/Atom}"
YOUTUBE = "{http://www.youtube.com/xml/schemas/2015}"


def original_expert_item(title: str, link: str, published: dt.datetime, publisher: str,
                         experts: list[str], kind: str, item_id: str) -> dict[str, Any]:
    src = {"name": publisher, "url": link}
    return {
        "id": item_id, "title": title,
        "summary": ("Lyssna på The Athletics originalavsnitt." if kind == "podcast"
                    else "Se Fabrizio Romanos egen transferuppdatering på YouTube."),
        "published_at": published.isoformat(), "updated_at": published.isoformat(),
        "category": ["Experter"], "status": "Originalkälla", "content_format": kind,
        "experts": experts, "main_source": src, "sources": [src], "confirmed_by": [],
        "language": "en"
    }


def parse_expert_feed(raw: bytes, kind: str, cutoff: dt.datetime) -> list[dict[str, Any]]:
    root = ET.fromstring(raw)
    if kind == "athletic_podcast":
        items = root.findall("./channel/item")[:40]
    elif kind == "romano_youtube":
        if root.findtext(YOUTUBE + "channelId") not in {ROMANO_CHANNEL_ID, ROMANO_CHANNEL_ID[2:]}:
            return []
        items = root.findall(ATOM + "entry")
    else:
        return []
    output = []
    for item in items:
        if kind == "athletic_podcast":
            title = clean_headline(item.findtext("title", ""))
            published = parse_date(item.findtext("pubDate", ""))
            link = item.findtext("link", "")
            parsed = urllib.parse.urlsplit(link)
            episode = re.fullmatch(r"/the-athletic-fc-podcast/episodes/([a-z0-9-]+)", parsed.path)
            if parsed.scheme != "https" or parsed.netloc != "shows.acast.com" or not episode:
                continue
            # A mention in the headline or description is not a contributor credit.
            desc = html.unescape(item.findtext("description", ""))
            credits = re.findall(r"<p[^>]*>\s*(?:Panelists?|Guests?|Co-hosts?|Featuring)\s*:\s*(.*?)</p>",
                                 desc, flags=re.I | re.S)
            credited_names = {name.strip().casefold() for part in credits
                              for name in re.split(r"\s*(?:,|&|\band\b)\s*", clean_text(part), flags=re.I)}
            experts = [name for name in ATHLETIC_PODCAST_EXPERTS if name.casefold() in credited_names]
            publisher, fmt, item_id = "The Athletic FC Podcast", "podcast", f"acast-{episode[1]}"
        else:
            title = clean_headline(item.findtext(ATOM + "title", "")).lstrip("🚨💣😳🔥🔴⚪🟢❗️ ")
            published = parse_date(item.findtext(ATOM + "published", ""))
            video_id = item.findtext(YOUTUBE + "videoId", "")
            if item.findtext(YOUTUBE + "channelId") != ROMANO_CHANNEL_ID or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                continue
            link = f"https://www.youtube.com/watch?v={video_id}"
            experts = ["Fabrizio Romano"]
            publisher, fmt, item_id = "Fabrizio Romano på YouTube", "video", f"youtube-{video_id}"
        if not title or not published or not experts or not cutoff <= published <= NOW:
            continue
        output.append(original_expert_item(title, link, published, publisher, experts, fmt, item_id))
    return output


def saved_original_experts(previous: list[dict[str, Any]], kind: str,
                           cutoff: dt.datetime) -> list[dict[str, Any]]:
    """Reuse only an attributable, unexpired original in a known source format."""
    kept = []
    for item in previous:
        if not isinstance(item, dict):
            continue
        src = item.get("main_source")
        link = src.get("url") if isinstance(src, dict) else None
        title = item.get("title")
        ts = item.get("published_at")
        date = parse_date(ts) if isinstance(ts, str) else None
        names = item.get("experts")
        if not isinstance(link, str) or not isinstance(title, str) or not title.strip() or not date:
            continue
        if not cutoff <= date <= NOW or not isinstance(names, list) or not names:
            continue
        if kind == "athletic_podcast":
            episode = re.fullmatch(r"https://shows\.acast\.com/the-athletic-fc-podcast/episodes/([a-z0-9-]+)", link)
            if not episode or any(name not in ATHLETIC_PODCAST_EXPERTS for name in names):
                continue
            publisher, fmt, item_id = "The Athletic FC Podcast", "podcast", f"acast-{episode[1]}"
        elif kind == "romano_youtube":
            video = re.fullmatch(r"https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})", link)
            if not video or names != ["Fabrizio Romano"]:
                continue
            publisher, fmt, item_id = "Fabrizio Romano på YouTube", "video", f"youtube-{video[1]}"
        else:
            continue
        if (src.get("name") != publisher or item.get("id") != item_id
                or item.get("content_format") != fmt or item.get("status") != "Originalkälla"
                or item.get("category") != ["Experter"] or item.get("sources") != [src]
                or item.get("confirmed_by") != []):
            continue
        kept.append(original_expert_item(title, link, date, publisher, list(dict.fromkeys(names)), fmt, item_id))
    return kept


def load_original_experts(feeds: list[dict[str, Any]], cutoff: dt.datetime,
                          previous: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    def collect(source: dict[str, Any]) -> list[dict[str, Any]]:
        kind = source["type"]
        try:
            fresh = parse_expert_feed(fetch(source["url"], timeout=10), kind, cutoff)
        except (OSError, ValueError, ET.ParseError) as exc:
            print(f"WARN original expert feed {kind}: {exc}")
            fresh = []
        if fresh:
            return fresh
        saved = saved_original_experts(previous or [], kind, cutoff)
        if saved:
            print(f"INFO original expert feed {kind}: keeping {len(saved)} verified items within cutoff")
        return saved
    with ThreadPoolExecutor(max_workers=2) as pool:
        items = [item for group in pool.map(collect, feeds) for item in group]
    # Keep the mix useful: max three fresh original posts per lead expert.
    selected: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for item in sorted(items, key=lambda x: x["published_at"], reverse=True):
        lead = item["experts"][0]
        if counts.get(lead, 0) < 3 and item["id"] not in selected:
            selected[item["id"]] = item
            counts[lead] = counts.get(lead, 0) + 1
    return list(selected.values())


def same_story(first: dict[str, Any], second: dict[str, Any]) -> bool:
    def source_keys(item):
        return {(normalized_source(src.get("name", "")), urllib.parse.urlsplit(src.get("url", ""))._replace(fragment="").geturl()) for src in item.get("sources", []) if src.get("url")}
    first_src, second_src = source_keys(first), source_keys(second)
    if first_src & second_src:
        return True
    # Two distinct article URLs from one publisher are independent records.
    if {name for name, _ in first_src} & {name for name, _ in second_src}:
        return False
    words_a, words_b = story_words(first["title"]), story_words(second["title"])
    overlap = words_a & words_b
    if not overlap:
        return False
    if normalize(first["title"]) == normalize(second["title"]):
        return True
    # Loose overlap of stock headline wording merged unrelated match reports.
    # Conservative grouping is safer than silently combining different games.
    return len(overlap) >= 3 and similarity(first["title"], second["title"]) >= 0.82


def detect_entities_and_clubs(item: dict[str, Any]) -> None:
    title = item.get("title", "")

    for club_key, club_slug in FAMOUS_CLUBS.items():
        if re.search(rf"\b{re.escape(club_key)}\b", title, re.I):
            item["club"] = club_slug
            break

    for entity_key, (entity_slug, entity_type) in FAMOUS_ENTITIES.items():
        if re.search(rf"\b{re.escape(entity_key)}\b", title, re.I):
            item["entity"] = entity_slug
            item["entity_type"] = entity_type
            break


def merge_stories(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items.sort(
        key=lambda item: (item.get("source_priority", 50), item["published_at"]),
        reverse=True,
    )

    groups: list[list[dict[str, Any]]] = []
    for item in items:
        matching: list[dict[str, Any]] | None = None
        for group in groups:
            if same_story(item, group[0]):
                matching = group
                break
        if matching is None:
            groups.append([item])
        else:
            matching.append(item)

    merged: list[dict[str, Any]] = []
    for group in groups:
        group.sort(key=lambda item: item.get("source_priority", 50), reverse=True)
        lead = dict(group[0])

        all_sources: list[dict[str, str]] = []
        for item in group:
            all_sources.extend(item.get("sources", []))
        ranked_sources = rank_sources(all_sources)
        if not ranked_sources:
            continue

        primary = next((item for item in group if any(
            src.get("url") == ranked_sources[0].get("url") for src in item.get("sources", [])
        )), group[0])
        # Title, prose, photo, league and main URL belong to the same entry.
        # Secondary reports may corroborate; they cannot supply the lead text.
        lead = dict(primary)
        lead["category"] = list(dict.fromkeys(c for c in primary.get("category", []) if c != "Experter"))
        lead["sources"] = ranked_sources
        lead["main_source"] = ranked_sources[0]
        if any(src["name"] in {"SVT Sport", "SvenskaFans", "Fotbolltransfers", "Fotbollskanalen"} for src in ranked_sources) and "Sverige" not in lead["category"]:
            lead["category"].append("Sverige")
        lead.pop("byline", None)
        if primary and primary.get("byline"):
            lead["byline"] = primary["byline"]
            if is_expert_byline(lead["byline"], ranked_sources[0]["name"]):
                lead["category"].append("Experter")
        lead["confirmed_by"] = ranked_sources[1:5]
        lead["status"] = source_status(ranked_sources[0]["name"], len(ranked_sources))
        lead["rank_score"] = max(item.get("source_priority", 50) for item in group) + min(30, (len(ranked_sources) - 1) * 10)
        lead["id"] = re.sub(r"[^a-z0-9]+", "-", normalize(lead["title"])).strip("-")[:90]

        summary = clean_text(primary.get("summary", ""))
        lead["summary"] = summary[:850] if relevant_excerpt(summary, lead["title"]) else ""

        lead.pop("source_priority", None)
        merged.append(lead)

    merged.sort(
        key=lambda item: (item["rank_score"], item["published_at"]),
        reverse=True,
    )
    return merged


GENERIC_FALLBACK = "Read the full report from the main source."


def build_fallback(source_name: str) -> str:
    name = (source_name or "").strip()
    if not name:
        return GENERIC_FALLBACK
    if name in OFFICIAL_SOURCES:
        return f"Official update from {name} — full announcement at the source."
    if "/" in name:
        journalist = name.split("/", 1)[0].strip()
        return f"{journalist} has the full story at the source."
    return f"Read the full report at {name}."


def enrich_summary(item: dict[str, Any]) -> None:
    current_summary = clean_text(item.get("summary", ""))
    needs_intro = len(current_summary) < 70 or not relevant_excerpt(current_summary, item.get("title", ""))
    if needs_intro:
        item["summary"] = ""

    source = item.get("main_source") or (item.get("sources") or [{}])[0]
    url = source.get("url", "")
    if not url:
        if not clean_text(item.get("summary", "")):
            item["summary"] = build_fallback(source.get("name", ""))
        return

    resolved = resolve_article_url(url)
    if resolved and resolved != url:
        source["url"] = resolved
        for other in item.get("sources", []):
            if other.get("url") == url:
                other["url"] = resolved
        url = resolved

    detect_entities_and_clubs(item)

    competition = {}
    if needs_intro or not item.get("image") or MATCH_REPORT_RE.search(urllib.parse.urlsplit(url).path):
        intro, og_image = extract_article_metadata(url, item.get("title", ""), competition)
        if intro and needs_intro and relevant_excerpt(intro, item.get("title", "")):
            item["summary"] = intro
        if og_image:
            item["image"] = og_image

    item["category"] = match_report_categories(item.get("category", []), item.get("title", ""), item.get("summary", ""), url)
    if competition.get("league") == "Championship":
        item["category"] = ["Championship"] + [c for c in item["category"] if c not in {"Championship", "Premier League", "Football", "La Liga", "Serie A", "Bundesliga", "Ligue 1"}]
    if not clean_text(item.get("summary", "")):
        item["summary"] = build_fallback(source.get("name", ""))


def enrich_selected(items: list[dict[str, Any]], workers: int = 8) -> None:
    if not items:
        return
    with ThreadPoolExecutor(max_workers=workers) as executor:
        list(executor.map(enrich_summary, items))


def select_stories(merged: list[dict[str, Any]], max_items: int) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    publisher_counts: dict[str, int] = {}

    # Reserve a few relevant items per league before ranking the rest together.
    # This never adds low-quality items or labels stories from guessed leagues.
    priority_leagues = ("Ligue 1", "La Liga", "Serie A", "Bundesliga", "Premier League", "Experter", "Injury")
    first = [item for league in priority_leagues
             for item in [x for x in merged if league in x.get("category", [])][:4]]
    seen_items: set[str] = set()
    for item in [*first, *merged]:
        if item["id"] in seen_items:
            continue
        source_name = item["main_source"]["name"]
        if source_name in OFFICIAL_SOURCES:
            limit = 3
        elif source_name in SOURCE_RANK:
            limit = 10
        else:
            limit = 4
        if publisher_counts.get(source_name, 0) >= limit:
            continue
        publisher_counts[source_name] = publisher_counts.get(source_name, 0) + 1

        item = dict(item)
        item.pop("rank_score", None)
        selected.append(item)
        seen_items.add(item["id"])
        if len(selected) >= max_items:
            break

    selected.sort(key=lambda story: story["published_at"], reverse=True)
    return selected


def main() -> int:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cutoff = NOW - dt.timedelta(days=int(config.get("max_age_days", 7)))

    collected: list[dict[str, Any]] = []
    failed_feeds = 0
    for source in config["feeds"]:
        url = source["url"] if source["type"] == "rss" else google_news_url(
            source["query"],
            int(config.get("max_age_days", 7)),
        )
        try:
            collected.extend(parse_feed(fetch(url), source, cutoff))
        except Exception as exc:
            failed_feeds += 1
            print(f"WARN {source['name']}: {exc}")

    try:
        previous_payload = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        previous = previous_payload.get("items", []) if isinstance(previous_payload, dict) else []
    except (OSError, ValueError):
        previous = []
    expert_items = load_original_experts(config.get("expert_feeds", []), cutoff,
                                         previous if isinstance(previous, list) else [])

    if not collected:
        print("No fresh news fetched; keeping the existing news.json unchanged.")
        return 1 if failed_feeds else 0

    for item in collected:
        detect_entities_and_clubs(item)

    merged = merge_stories(collected)

    max_items = int(config.get("max_items", 75))
    expert_items = expert_items[: max(0, max_items // 3)]
    selected = select_stories(merged, max_items - len(expert_items))

    if not selected:
        print("No acceptable stories remained; keeping the existing news.json unchanged.")
        return 0

    enrich_selected(selected)
    selected = sorted([*selected, *expert_items], key=lambda x: x["published_at"], reverse=True)

    payload = {"updated_at": NOW.isoformat(), "source_health": {"failed": failed_feeds, "total": len(config["feeds"])}, "items": selected}
    OUTPUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Wrote {len(selected)} stories from {len({s['name'] for i in selected for s in i['sources']})} sources")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
