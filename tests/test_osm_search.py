"""
Tests for the OpenStreetMap (Nominatim) search used by the AI suggestions.

No request leaves the machine: ``urlopen`` is replaced by a fake that
returns prepared JSON and records the requests. The tests check the request
the policy asks for (own User-Agent, country filter), the one-per-second
spacing, the cache, and how results are turned into places.
"""

import json
import urllib.error

import pytest

from app.services import osm_search
from app.services.osm_search import OsmSearchError, parse_result


def _result(**overrides):
    """One jsonv2 result as Nominatim sends it (lat/lon are strings)."""
    return {
        "osm_type": "way",
        "osm_id": 123,
        "lat": "34.9671",
        "lon": "135.7727",
        "name": "伏見稲荷大社",
        "display_name": "伏見稲荷大社, Kyoto, Japan",
        "category": "amenity",
        "type": "place_of_worship",
        "namedetails": {"name": "伏見稲荷大社", "name:en": "Fushimi Inari Taisha"},
        "extratags": {"website": "https://inari.jp", "wikipedia": "en:Fushimi Inari-taisha"},
        **overrides,
    }


class FakeResponse:
    def __init__(self, body):
        self._body = json.dumps(body).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


@pytest.fixture
def nominatim(monkeypatch):
    """Records requests and answers with ``nominatim.body``; no real waiting."""
    osm_search.clear_cache()
    monkeypatch.setattr(osm_search, "_last_request_at", 0.0)
    state = {"requests": [], "body": [_result()], "sleeps": [], "now": 1000.0}

    def fake_urlopen(request, timeout):
        state["requests"].append(request)
        if isinstance(state["body"], Exception):
            raise state["body"]
        return FakeResponse(state["body"])

    def fake_sleep(seconds):
        state["sleeps"].append(seconds)
        state["now"] += seconds

    monkeypatch.setattr(osm_search.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(osm_search.time, "sleep", fake_sleep)
    monkeypatch.setattr(osm_search.time, "monotonic", lambda: state["now"])
    yield state
    osm_search.clear_cache()


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


def test_request_identifies_the_app_and_filters_the_country(nominatim):
    osm_search.search("Fushimi Inari, Kyoto", "jp")

    (request,) = nominatim["requests"]
    assert request.get_header("User-agent") == osm_search.USER_AGENT
    assert "countrycodes=jp" in request.full_url
    assert "format=jsonv2" in request.full_url
    assert "namedetails=1" in request.full_url
    assert "extratags=1" in request.full_url


def test_requests_are_at_least_a_second_apart(nominatim):
    osm_search.search("first", None)
    osm_search.search("second", None)

    assert len(nominatim["requests"]) == 2
    assert nominatim["sleeps"] == [pytest.approx(osm_search.MIN_SECONDS_BETWEEN_REQUESTS)]


def test_repeated_queries_come_from_the_cache(nominatim):
    first = osm_search.search("Kyoto  Tower", "jp")
    second = osm_search.search("kyoto tower", "jp")

    assert first == second
    assert len(nominatim["requests"]) == 1


def test_cache_expires_after_a_day(nominatim):
    osm_search.search("Kyoto Tower", "jp")
    nominatim["now"] += osm_search.CACHE_SECONDS + 1

    osm_search.search("Kyoto Tower", "jp")

    assert len(nominatim["requests"]) == 2


def test_network_errors_raise_osm_search_error(nominatim):
    nominatim["body"] = urllib.error.URLError("offline")

    with pytest.raises(OsmSearchError):
        osm_search.search("Kyoto Tower", "jp")


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def test_result_uses_english_name_and_numeric_coordinates():
    place = parse_result(_result())

    assert place.osm_id == "way/123"
    assert place.name == "Fushimi Inari Taisha"
    assert place.latitude == pytest.approx(34.9671)
    assert place.longitude == pytest.approx(135.7727)
    assert place.category == "amenity/place_of_worship"


def test_local_name_when_there_is_no_english_one():
    place = parse_result(_result(namedetails={"name": "伏見稲荷大社"}))

    assert place.name == "伏見稲荷大社"


@pytest.mark.parametrize(
    ("extratags", "link"),
    [
        ({"website": "https://inari.jp", "wikipedia": "en:Fushimi Inari-taisha"}, "https://inari.jp"),
        ({"wikipedia": "en:Fushimi Inari-taisha"}, "https://en.wikipedia.org/wiki/Fushimi_Inari-taisha"),
        ({"website": "javascript:alert(1)"}, "https://www.openstreetmap.org/way/123"),
        ({}, "https://www.openstreetmap.org/way/123"),
    ],
    ids=["website", "wikipedia", "unsafe-website", "nothing"],
)
def test_link_prefers_website_then_wikipedia_then_osm(extratags, link):
    assert parse_result(_result(extratags=extratags)).link == link


@pytest.mark.parametrize(
    "overrides",
    [{"osm_type": "postcode"}, {"lat": None}, {"lon": "east"}, {"osm_id": None}],
)
def test_unusable_results_are_skipped(overrides):
    assert parse_result(_result(**overrides)) is None


def test_country_code_comes_from_the_country_name():
    assert osm_search.country_code_for("Japan") == "jp"
    assert osm_search.country_code_for("Atlantis") is None


def test_distance_between_two_points():
    # Brandenburg Gate to the Reichstag: about 300 m
    assert osm_search.distance_meters(52.5163, 13.3777, 52.5186, 13.3762) == pytest.approx(280, abs=30)
