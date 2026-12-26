from dataclasses import dataclass
import html
import json
import logging
import re
from typing import Any, Optional
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

from bs4 import BeautifulSoup
import httpx

import config

logger = logging.getLogger(__name__)

ANIHOME_URL_RE = re.compile(
    r"https?://(?:[a-z0-9-]+\.)?anihome\.org/[^\s<>\"']+",
    re.IGNORECASE,
)

SEASON_BRACKET_RE = re.compile(
    r"\s*[\(\[]\s*(?:season\s*0*(\d+)|0*(\d+)(?:st|nd|rd|th)\s+season|s0*([1-9]\d?))\s*[\)\]]",
    re.IGNORECASE,
)
SEASON_MID_RE = re.compile(
    r"(?<=.)\s*(?:\bseason\s*0*(\d+)|\b0*(\d+)(?:st|nd|rd|th)\s+season)\b\s*(?=[:\-–—|])",
    re.IGNORECASE,
)
SEASON_END_RE = re.compile(
    r"(?:\s+[\-–—]\s*|\s*[:,|]\s*|\s+)(?:\bseason\s*0*(\d+)|\b0*(\d+)(?:st|nd|rd|th)\s+season|\bs0*([1-9]\d?))\s*$",
    re.IGNORECASE,
)

HINT_SE_RE = re.compile(r"\bS(\d{1,2})\s*E(\d{1,4})\b", re.IGNORECASE)
HINT_EP_RE = re.compile(r"\b(?:ep|episode)\s*[:#-]?\s*(\d{1,4})\b", re.IGNORECASE)
HINT_SEASON_RE = re.compile(r"\b(?:season|s)\s*[:#-]?\s*(\d{1,2})\b", re.IGNORECASE)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_RUNTIME_API_BASE: Optional[str] = None
_BUNDLE_SRC_RE = re.compile(r'src="(/assets/index-[^"]+\.js)"')
_API_ORIGIN_RE = re.compile(r'https://anihome[a-z0-9-]*\.onrender\.com', re.IGNORECASE)


def get_api_base() -> str:
    return (_RUNTIME_API_BASE or config.ANIHOME_API_BASE).rstrip("/")


def set_runtime_api_base(url: Optional[str]) -> None:
    """Sets the active backend API base URL in memory."""
    global _RUNTIME_API_BASE
    cleaned = (url or "").strip().rstrip("/")
    _RUNTIME_API_BASE = cleaned or None


async def auto_detect_api_base() -> Optional[str]:
    """Fetches AniHome's live frontend bundle and returns the active Render backend URL."""
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/javascript"}
    timeout = httpx.Timeout(config.REQUEST_TIMEOUT, connect=15.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
        return await discover_anihome_api_base(client)


async def test_api_base(base_url: Optional[str] = None) -> tuple[bool, int, str]:
    """Pings /api/anime?limit=1&lang=hin on the active Render URL and returns (ok, status_code, detail)."""
    target = (base_url or get_api_base()).rstrip("/")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    timeout = httpx.Timeout(15.0, connect=10.0)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
            resp = await client.get(f"{target}/api/anime?limit=1&lang=hin")
            if resp.status_code == 200:
                payload = resp.json()
                total = payload.get("total") if isinstance(payload, dict) else None
                detail = f"HTTP 200 OK ({total} anime)" if total is not None else "HTTP 200 OK"
                return True, 200, detail
            return False, resp.status_code, f"HTTP {resp.status_code}"
    except Exception as exc:
        return False, 0, str(exc)


async def discover_anihome_api_base(client: httpx.AsyncClient) -> Optional[str]:
    """Discovers the active AniHome backend URL from the live frontend JS bundle."""
    global _RUNTIME_API_BASE
    try:
        home_resp = await client.get("https://anime.anihome.org/", headers={"Accept": "text/html"})
        if home_resp.status_code != 200:
            return None
        bundle_match = _BUNDLE_SRC_RE.search(home_resp.text)
        if not bundle_match:
            return None
        bundle_url = "https://anime.anihome.org" + bundle_match.group(1)
        bundle_resp = await client.get(bundle_url)
        if bundle_resp.status_code != 200:
            return None
        api_match = _API_ORIGIN_RE.search(bundle_resp.text)
        if not api_match:
            return None
        discovered = api_match.group(0).rstrip("/")
        if discovered and discovered != get_api_base():
            logger.info("Auto-discovered AniHome backend URL: %s", discovered)
            _RUNTIME_API_BASE = discovered
        return discovered
    except Exception as exc:
        logger.warning("Failed auto-discovering AniHome backend URL: %s", exc)
        return None


async def _api_get_json(client: httpx.AsyncClient, path: str) -> tuple[int, Any]:
    """Performs GET on AniHome backend API, auto-discovering a new backend URL on 5xx/network errors."""
    base = get_api_base()
    for attempt in range(2):
        url = f"{base}{path}"
        try:
            resp = await client.get(url)
            if resp.status_code == 200:
                return 200, resp.json()
            if resp.status_code == 404:
                return 404, None
            logger.warning("AniHome API %s returned HTTP %d", url, resp.status_code)
        except httpx.HTTPError as exc:
            logger.warning("AniHome API request failed (%s): %s", url, exc)

        if attempt == 0:
            discovered = await discover_anihome_api_base(client)
            if discovered and discovered != base:
                base = discovered
                continue
    return 503, None


@dataclass
class AnimeInfo:
    title: str
    season: int
    episode: int
    episodes_range: str
    total_episodes: int
    poster_url: str
    genres: list[str]
    year: str
    status: str
    rating: str
    language: str
    release_season: str
    page_url: str
    anilist_id: Optional[int] = None


@dataclass
class ScheduleEntry:
    anime_id: Optional[int]
    episode: int
    airing_at: int
    title: str


def extract_anihome_url(text: str) -> Optional[str]:
    """Extracts the first anihome.org URL from a user message."""
    if not text:
        return None
    match = ANIHOME_URL_RE.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,);!?")


def extract_overrides(text: str, url: str) -> tuple[Optional[int], Optional[int]]:
    """Extracts optional season/episode overrides from URL query params or message text."""
    season_override: Optional[int] = None
    episode_override: Optional[int] = None

    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    for key in ("season", "s"):
        if key in qs and qs[key]:
            try:
                season_override = int(qs[key][0])
                break
            except ValueError:
                pass
    for key in ("ep", "episode", "e"):
        if key in qs and qs[key]:
            try:
                episode_override = int(qs[key][0])
                break
            except ValueError:
                pass

    remainder = text.replace(url, " ").strip()
    if remainder:
        m_se = HINT_SE_RE.search(remainder)
        if m_se:
            season_override = int(m_se.group(1))
            episode_override = int(m_se.group(2))
        else:
            m_s = HINT_SEASON_RE.search(remainder)
            if m_s and season_override is None:
                season_override = int(m_s.group(1))
            m_ep = HINT_EP_RE.search(remainder)
            if m_ep and episode_override is None:
                episode_override = int(m_ep.group(1))

    return season_override, episode_override


def parse_anihome_path(url: str) -> tuple[str, str, str]:
    """Parses (lang, slug, inferred_language_label) from an AniHome anime URL."""
    parsed = urlparse(url)
    parts = [unquote(p) for p in parsed.path.strip("/").split("/") if p]

    lang = "eng"
    if parts and parts[0].lower() in ("hin", "eng"):
        lang = parts[0].lower()
        parts = parts[1:]

    slug = ""
    if len(parts) >= 2 and parts[0].lower() in ("anime", "page", "blog"):
        slug = parts[1]
    elif parts:
        slug = parts[-1] if parts[-1].lower() != "watch" or len(parts) < 2 else parts[-2]

    lower_slug = slug.lower()
    if "hindi-dub" in lower_slug:
        language_label = "Hindi Dubbed"
    elif lang == "hin" or "hindi-sub" in lower_slug:
        language_label = "Hindi Subbed"
    elif "english-dub" in lower_slug:
        language_label = "English Dubbed"
    else:
        language_label = "English Subbed"

    return lang, slug, language_label


def _clean_html_title(raw_title: str) -> str:
    title = html.unescape(raw_title or "").strip()
    title = re.sub(r"\s*\|\s*AniHome\s*$", "", title, flags=re.IGNORECASE)
    title = re.sub(r"^Watch\s+", "", title, flags=re.IGNORECASE)
    title = re.sub(
        r"\s*(?:\((?:Hindi|English)\s+Sub(?:bed)?\)|–\s*(?:Hindi|English)\s+Subbed\s+Anime)\s*Watch\s+Online.*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(
        r"\s*Online\s*\((?:Hindi|English)\s+Sub(?:bed)?\)\s*in\s*HD.*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    title = re.sub(r"\s*–\s*(?:Hindi|English)\s+Subbed\s+Anime\s*$", "", title, flags=re.IGNORECASE)
    return title.strip()


def extract_season_from_title(title: str) -> tuple[str, Optional[int]]:
    """Extracts an explicit season number from an anime title and returns (clean_title, season)."""
    raw = (title or "").strip()
    if not raw:
        return raw, None

    detected: Optional[int] = None
    cleaned = raw

    def _first_int(match: re.Match[str]) -> Optional[int]:
        for grp in match.groups():
            if grp:
                try:
                    return max(1, int(grp))
                except ValueError:
                    pass
        return None

    for pattern, repl in (
        (SEASON_BRACKET_RE, " "),
        (SEASON_MID_RE, ""),
        (SEASON_END_RE, ""),
    ):
        m = pattern.search(cleaned)
        if m:
            val = _first_int(m)
            if val is not None:
                detected = val
            cleaned = pattern.sub(repl, cleaned, count=1)

    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if not cleaned:
        cleaned = raw
    return cleaned, detected


def _compute_season_and_episode(
    data: dict[str, Any],
    episodes: list[dict[str, Any]],
    title: str,
    season_override: Optional[int],
    episode_override: Optional[int],
    title_season: Optional[int] = None,
) -> tuple[int, int, str, int]:
    """Computes (season, latest_episode, episodes_range, total_episodes) from API payload."""
    valid_eps: list[tuple[int, int]] = []
    for ep in episodes or []:
        if not isinstance(ep, dict):
            continue
        try:
            ep_num = int(ep.get("number"))
        except (TypeError, ValueError):
            continue
        try:
            ep_season = int(ep.get("season") or 1)
        except (TypeError, ValueError):
            ep_season = 1
        valid_eps.append((ep_season, ep_num))

    if title_season is None:
        _, title_season = extract_season_from_title(title)

    max_ep_season = max((s for s, _ in valid_eps), default=1)

    if season_override is not None:
        season = max(1, season_override)
    elif title_season is not None:
        season = max(title_season, max_ep_season)
    elif valid_eps:
        season = max_ep_season
    else:
        season = 1

    season_eps = sorted({n for s, n in valid_eps if s == season})
    if not season_eps and valid_eps:
        season_eps = sorted({n for _, n in valid_eps})

    if episode_override is not None:
        latest_ep = max(1, episode_override)
    elif season_eps:
        latest_ep = season_eps[-1]
    else:
        try:
            latest_ep = int(data.get("latestAiredEpisode") or data.get("numberOfEpisodes") or 1)
        except (TypeError, ValueError):
            latest_ep = 1

    total_episodes = len(season_eps) if season_eps else max(1, latest_ep)

    if len(season_eps) >= 2:
        episodes_range = f"{season_eps[0]:02d} - {season_eps[-1]:02d}"
    elif len(season_eps) == 1:
        episodes_range = f"{season_eps[0]:02d}"
    elif latest_ep > 1:
        episodes_range = f"01 - {latest_ep:02d}"
    else:
        episodes_range = f"{latest_ep:02d}"

    return season, latest_ep, episodes_range, total_episodes


def parse_html_fallback(
    page_html: str,
    page_url: str,
    language_label: str,
    season_override: Optional[int] = None,
    episode_override: Optional[int] = None,
) -> AnimeInfo:
    """Parses AniHome SEO prerender HTML tags when the backend API is unavailable."""
    soup = BeautifulSoup(page_html, "html.parser")

    ld_data: dict[str, Any] = {}
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = (script.string or "").strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("@type") in ("TVSeries", "Movie", "CreativeWork"):
                ld_data = parsed
                break
        except json.JSONDecodeError:
            continue

    og_title = soup.find("meta", attrs={"property": "og:title"})
    h1 = soup.find("h1")
    title = (
        str(ld_data.get("name") or "").strip()
        or _clean_html_title(h1.get_text(" ", strip=True) if h1 else "")
        or _clean_html_title(og_title.get("content", "") if og_title else "")
        or _clean_html_title(soup.title.string if soup.title and soup.title.string else "")
        or "Anime"
    )

    og_image = soup.find("meta", attrs={"property": "og:image"})
    tw_image = soup.find("meta", attrs={"name": "twitter:image"})
    poster_img = soup.find("img", class_="seo-poster")
    poster_url = (
        str(ld_data.get("image") or "").strip()
        or (og_image.get("content", "").strip() if og_image else "")
        or (tw_image.get("content", "").strip() if tw_image else "")
        or (poster_img.get("src", "").strip() if poster_img else "")
    )
    if poster_url.rstrip("/").lower().endswith("/favicon.jpg"):
        poster_url = ""

    is_generic_title = (
        title.lower() in ("anihome", "anime")
        or title.lower().startswith("anihome -")
        or "admin panel" in title.lower()
    )
    has_prerender = bool(soup.find("meta", attrs={"name": "anihome-prerender"}))
    if is_generic_title or (not ld_data and not has_prerender):
        raise ValueError("AniHome page returned generic shell without anime metadata.")

    genres = ld_data.get("genre") if isinstance(ld_data.get("genre"), list) else []
    genres = [str(g).strip() for g in genres if str(g).strip()]
    if not genres:
        genre_p = soup.find("p", class_="seo-genres")
        if genre_p:
            genres = [sp.get_text(strip=True) for sp in genre_p.find_all("span") if sp.get_text(strip=True)]

    num_eps = ld_data.get("numberOfEpisodes")
    year = str(ld_data.get("startDate") or "").strip()
    rating = ""
    if isinstance(ld_data.get("aggregateRating"), dict):
        rating = str(ld_data["aggregateRating"].get("ratingValue") or "").strip()

    status = ""
    for li in soup.select(".seo-facts li"):
        txt = li.get_text(" ", strip=True)
        if txt.lower().startswith("status:"):
            status = txt.split(":", 1)[1].strip()
        elif txt.lower().startswith("release year:") and not year:
            year = txt.split(":", 1)[1].strip()
        elif txt.lower().startswith("episode entries:") and not num_eps:
            try:
                num_eps = int(txt.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif txt.lower().startswith("rating:") and not rating:
            rating = txt.split(":", 1)[1].strip()

    if num_eps is None and episode_override is None:
        raise ValueError("AniHome backend unavailable and HTML fallback had no episode count.")

    fake_data = {"numberOfEpisodes": num_eps}
    clean_title, title_season = extract_season_from_title(title)
    season, episode, episodes_range, total_episodes = _compute_season_and_episode(
        fake_data, [], clean_title, season_override, episode_override, title_season=title_season
    )

    return AnimeInfo(
        title=clean_title,
        season=season,
        episode=episode,
        episodes_range=episodes_range,
        total_episodes=total_episodes,
        poster_url=poster_url,
        genres=genres,
        year=year or "N/A",
        status=status or "N/A",
        rating=rating or "N/A",
        language=language_label,
        release_season="N/A",
        page_url=page_url,
    )


def _clean_slug_for_search(slug: str) -> str:
    cleaned = re.sub(r"-(?:english|hindi)-(?:subbed|subb|dubbed)(?:-(?:download|watch))?$", "", slug, flags=re.IGNORECASE)
    cleaned = re.sub(r"-(?:download|watch)$", "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"[-_]+", " ", cleaned).strip()


async def fetch_anime_info(
    url: str,
    season_override: Optional[int] = None,
    episode_override: Optional[int] = None,
) -> AnimeInfo:
    """Fetches anime title, season, episode, and poster from AniHome API with HTML fallback."""
    lang, slug, language_label = parse_anihome_path(url)
    if not slug:
        raise ValueError("Could not extract anime slug from the provided AniHome URL.")

    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html"}
    timeout = httpx.Timeout(config.REQUEST_TIMEOUT, connect=15.0)

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
        api_data: Optional[dict[str, Any]] = None
        status_code, payload = await _api_get_json(client, f"/api/anime/{slug}?lang={lang}")
        if status_code == 200 and isinstance(payload, dict) and (payload.get("title") or payload.get("id")):
            api_data = payload
        elif status_code == 404:
            query = _clean_slug_for_search(slug)
            if query:
                s_code, s_payload = await _api_get_json(
                    client, f"/api/anime?q={quote_plus(query)}&lang={lang}&limit=8"
                )
                items = s_payload.get("items") if isinstance(s_payload, dict) else []
                if s_code == 200 and isinstance(items, list) and items:
                    norm_q = _normalize_title_key(query)
                    best_id = None
                    for item in items:
                        if not isinstance(item, dict) or not item.get("id"):
                            continue
                        if _normalize_title_key(str(item.get("title") or "")) == norm_q:
                            best_id = item["id"]
                            break
                    best_id = best_id or items[0].get("id")
                    if best_id:
                        d_code, d_payload = await _api_get_json(
                            client, f"/api/anime/{best_id}?lang={lang}"
                        )
                        if d_code == 200 and isinstance(d_payload, dict) and (d_payload.get("title") or d_payload.get("id")):
                            api_data = d_payload

        if api_data is not None:
            episodes = api_data.get("episodes") if isinstance(api_data.get("episodes"), list) else []
            if not episodes and api_data.get("id"):
                ep_code, ep_payload = await _api_get_json(
                    client, f"/api/anime/{api_data['id']}/episodes?lang={lang}"
                )
                if ep_code == 200:
                    if isinstance(ep_payload, list):
                        episodes = ep_payload
                    elif isinstance(ep_payload, dict) and isinstance(ep_payload.get("episodes"), list):
                        episodes = ep_payload["episodes"]

            raw_title = str(api_data.get("title") or api_data.get("englishTitle") or slug).strip()
            title, title_season = extract_season_from_title(raw_title)
            poster_url = str(api_data.get("poster") or api_data.get("cover") or api_data.get("image") or "").strip()
            season, episode, episodes_range, total_episodes = _compute_season_and_episode(
                api_data,
                episodes,
                title,
                season_override,
                episode_override,
                title_season=title_season,
            )

            genres = api_data.get("genres") if isinstance(api_data.get("genres"), list) else []
            genres = [str(g).strip() for g in genres if str(g).strip()]
            release_season = str(api_data.get("season") or "").strip()
            release_season = release_season.title() if release_season else "N/A"

            if not poster_url:
                # Try page HTML just for og:image if missing in API payload
                try:
                    page_resp = await client.get(url)
                    if page_resp.status_code == 200:
                        fb = parse_html_fallback(page_resp.text, url, language_label)
                        poster_url = fb.poster_url
                except httpx.HTTPError:
                    pass

            raw_anilist = api_data.get("anilistId") or api_data.get("anilist_id")
            try:
                anilist_id = int(raw_anilist) if raw_anilist is not None else None
            except (TypeError, ValueError):
                anilist_id = None

            return AnimeInfo(
                title=title,
                season=season,
                episode=episode,
                episodes_range=episodes_range,
                total_episodes=total_episodes,
                poster_url=poster_url,
                genres=genres,
                year=str(api_data.get("year") or "N/A"),
                status=str(api_data.get("status") or "N/A"),
                rating=str(api_data.get("rating") or "N/A"),
                language=language_label,
                release_season=release_season,
                page_url=url,
                anilist_id=anilist_id,
            )

        # Fallback: parse HTML page directly
        page_resp = await client.get(url)
        page_resp.raise_for_status()
        return parse_html_fallback(
            page_resp.text,
            url,
            language_label,
            season_override=season_override,
            episode_override=episode_override,
        )


def _normalize_title_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


async def fetch_schedule_entries(lang: str = "hin") -> list[ScheduleEntry]:
    """Fetches AniHome's airing schedule (/api/schedule) with episode airing timestamps."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    timeout = httpx.Timeout(config.REQUEST_TIMEOUT, connect=15.0)

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
        status_code, payload = await _api_get_json(client, f"/api/schedule?lang={lang}")
        if status_code != 200 or not isinstance(payload, dict):
            raise RuntimeError(f"AniHome schedule API returned HTTP {status_code}")

    items = payload.get("items") if isinstance(payload, dict) else []
    entries: list[ScheduleEntry] = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        try:
            ep = int(raw.get("episode"))
            airing_at = int(raw.get("airingAt"))
        except (TypeError, ValueError):
            continue
        raw_aid = raw.get("animeId")
        try:
            anime_id = int(raw_aid) if raw_aid is not None else None
        except (TypeError, ValueError):
            anime_id = None
        title = str(raw.get("englishTitle") or raw.get("title") or raw.get("romajiTitle") or "").strip()
        entries.append(
            ScheduleEntry(
                anime_id=anime_id,
                episode=ep,
                airing_at=airing_at,
                title=title,
            )
        )
    return entries


def find_schedule_for_anime(
    entries: list[ScheduleEntry],
    anilist_id: Optional[int],
    title: str,
    last_episode: int = 0,
) -> Optional[ScheduleEntry]:
    """Finds the best matching schedule entry for an anime (upcoming episode preferred)."""
    if not entries:
        return None

    matches: list[ScheduleEntry] = []
    if anilist_id is not None:
        matches = [e for e in entries if e.anime_id == anilist_id]

    if not matches and title:
        clean_target, _ = extract_season_from_title(title)
        norm_targets = {_normalize_title_key(title), _normalize_title_key(clean_target)} - {""}
        for entry in entries:
            entry_clean, _ = extract_season_from_title(entry.title)
            if (
                _normalize_title_key(entry.title) in norm_targets
                or _normalize_title_key(entry_clean) in norm_targets
            ):
                matches.append(entry)

    if not matches:
        return None

    newer = [e for e in matches if e.episode > last_episode]
    if newer:
        return min(newer, key=lambda e: (e.airing_at, e.episode))
    return max(matches, key=lambda e: (e.airing_at, e.episode))
