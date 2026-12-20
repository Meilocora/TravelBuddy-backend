"""
Looking up places in OpenStreetMap through the public Nominatim API.

The AI place suggestions use this to check that a place exists and to take
its name, coordinates and a link from OpenStreetMap instead of from the
model. OpenStreetMap data may be stored in the app's database; it is
licensed under the ODbL and the app shows "© OpenStreetMap contributors".

The public Nominatim server has a usage policy
(https://operations.osmfoundation.org/policies/nominatim/) that this module
follows:

- at most one request per second for the whole application: a lock and a
  minimum gap between requests, shared by all threads of the process
- an application-specific User-Agent instead of the HTTP library's default
- repeated queries are answered from a cache instead of being sent again
- only single, specific searches; no category sweeps or autocomplete
"""

import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass

from countryinfo import CountryInfo

SEARCH_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "TravelBuddy/1.0 (private travel planner; https://github.com/Meilocora/TravelBuddy-backend)"
ATTRIBUTION = "Data © OpenStreetMap contributors, ODbL 1.0. https://osm.org/copyright"

RESULT_LIMIT = 5
REQUEST_TIMEOUT_SECONDS = 10
# The policy allows one request per second; a little margin on top.
MIN_SECONDS_BETWEEN_REQUESTS = 1.1
CACHE_SECONDS = 24 * 60 * 60
CACHE_MAX_ENTRIES = 500

LINK_MAX_LENGTH = 200


class OsmSearchError(Exception):
    """Nominatim could not be reached or answered with an error."""


@dataclass(frozen=True)
class OsmPlace:
    """One search result, reduced to what the suggestions need."""

    osm_id: str  # e.g. "way/123456", stable enough for one suggestion run
    name: str
    latitude: float
    longitude: float
    category: str  # e.g. "tourism/attraction"
    address: str
    link: str


# One lock spaces out the requests, the other guards the cache, so a cache
# hit never waits for another thread's request.
_request_lock = threading.Lock()
_cache_lock = threading.Lock()
_last_request_at = 0.0
_cache: "OrderedDict[tuple[str, str], tuple[float, list[OsmPlace]]]" = OrderedDict()


def country_code_for(country_name: str) -> str | None:
    """ISO 3166-1 alpha-2 code (lowercase) for Nominatim's country filter."""
    try:
        return CountryInfo(country_name).iso(2).lower()
    except Exception:  # noqa: BLE001 - unknown country: search without filter
        return None


def distance_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two points (haversine formula)."""
    earth_radius = 6_371_000
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * earth_radius * math.asin(math.sqrt(a))


def _pick_name(result: dict) -> str:
    """The English name if OpenStreetMap has one, else the local name."""
    names = result.get("namedetails") or {}
    for key in ("name:en", "name"):
        value = names.get(key)
        if value:
            return str(value)
    if result.get("name"):
        return str(result["name"])
    return str(result.get("display_name", "")).split(",")[0]


def _pick_link(result: dict, osm_id: str) -> str:
    """The place's website, else its Wikipedia article, else its OSM page."""
    tags = result.get("extratags") or {}

    website = str(tags.get("website", "")).strip()
    if website.startswith(("https://", "http://")) and len(website) <= LINK_MAX_LENGTH:
        return website

    wikipedia = str(tags.get("wikipedia", "")).strip()
    if ":" in wikipedia:
        language, title = wikipedia.split(":", 1)
        if language.isalpha() and title:
            title = urllib.parse.quote(title.replace(" ", "_"))
            link = f"https://{language}.wikipedia.org/wiki/{title}"
            if len(link) <= LINK_MAX_LENGTH:
                return link

    return f"https://www.openstreetmap.org/{osm_id}"


def parse_result(result: dict) -> OsmPlace | None:
    """Turns one jsonv2 result into an ``OsmPlace``; None if it is unusable."""
    osm_type = result.get("osm_type")
    osm_id = result.get("osm_id")
    if osm_type not in ("node", "way", "relation") or osm_id in (None, ""):
        return None
    try:
        # The API sends lat/lon as strings
        latitude = float(result["lat"])
        longitude = float(result["lon"])
    except (KeyError, TypeError, ValueError):
        return None

    full_id = f"{osm_type}/{osm_id}"
    return OsmPlace(
        osm_id=full_id,
        name=" ".join(_pick_name(result).split()),
        latitude=latitude,
        longitude=longitude,
        category=f"{result.get('category', '')}/{result.get('type', '')}",
        address=str(result.get("display_name", "")),
        link=_pick_link(result, full_id),
    )


def _fetch(query: str, country_code: str | None) -> list[dict]:
    """One request to Nominatim, at most one per second across all threads."""
    global _last_request_at

    params = {
        "q": query,
        "format": "jsonv2",
        "limit": RESULT_LIMIT,
        "accept-language": "en",
        "extratags": 1,
        "namedetails": 1,
    }
    if country_code:
        params["countrycodes"] = country_code
    request = urllib.request.Request(
        f"{SEARCH_URL}?{urllib.parse.urlencode(params)}",
        headers={"User-Agent": USER_AGENT},
    )

    with _request_lock:
        wait = _last_request_at + MIN_SECONDS_BETWEEN_REQUESTS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            raise OsmSearchError(f"OpenStreetMap search failed: {error}") from error
        finally:
            _last_request_at = time.monotonic()


def search(query: str, country_code: str | None) -> list[OsmPlace]:
    """
    Searches OpenStreetMap for ``query``, limited to one country if given.

    Results are cached for a day, so the same query is never sent twice in
    a row. Raises ``OsmSearchError`` if Nominatim cannot be reached.
    """
    key = (" ".join(query.split()).casefold(), country_code or "")
    now = time.monotonic()

    with _cache_lock:
        cached = _cache.get(key)
        if cached and now - cached[0] < CACHE_SECONDS:
            _cache.move_to_end(key)
            return cached[1]

    raw = _fetch(query, country_code)
    places = [place for place in map(parse_result, raw if isinstance(raw, list) else []) if place]

    with _cache_lock:
        _cache[key] = (now, places)
        _cache.move_to_end(key)
        while len(_cache) > CACHE_MAX_ENTRIES:
            _cache.popitem(last=False)
    return places


def clear_cache() -> None:
    """Empties the cache (for tests)."""
    with _cache_lock:
        _cache.clear()
