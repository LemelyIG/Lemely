"""``lemely.db.exam_zones``: the one location → Cambridge zone mapping."""

from __future__ import annotations

import re
from collections import defaultdict

from lemely.db.exam_zones import (
    DEFAULT_EXAM_LOCATION,
    DEFAULT_EXAM_ZONE,
    EXAM_LOCATIONS,
    EXAM_ZONES,
)


def test_every_location_maps_to_a_valid_zone_under_its_own_key():
    assert len(EXAM_LOCATIONS) > 200
    for key, location in EXAM_LOCATIONS.items():
        assert location.key == key
        assert location.zone in EXAM_ZONES
        assert location.country.strip() == location.country != ""


def test_keys_are_iso_codes_or_iso_dash_city():
    for key, location in EXAM_LOCATIONS.items():
        if location.city is None:
            assert re.fullmatch(r"[A-Z]{2}", key), key
        else:
            assert re.fullmatch(r"[A-Z]{2}-[a-z]+(-[a-z]+)*", key), key


def test_egypt_is_the_default_in_zone_3():
    assert DEFAULT_EXAM_LOCATION == "EG"
    assert EXAM_LOCATIONS["EG"].zone == DEFAULT_EXAM_ZONE == "3"
    assert EXAM_LOCATIONS["EG"].label == "Egypt"


def test_united_kingdom_has_its_own_timetable():
    assert EXAM_LOCATIONS["GB"].zone == "uk"
    assert [loc.key for loc in EXAM_LOCATIONS.values() if loc.zone == "uk"] == ["GB"]


def test_spot_checks_from_cambridge_guidance():
    for key in ("EG", "SA", "QA", "KW", "BH", "AX", "FI"):
        assert EXAM_LOCATIONS[key].zone == "3", key
    for key in ("PK", "AE", "OM"):
        assert EXAM_LOCATIONS[key].zone == "4", key


def test_split_countries_require_a_city_key():
    by_iso: defaultdict[str, list] = defaultdict(list)
    for location in EXAM_LOCATIONS.values():
        by_iso[location.key[:2]].append(location)
    split = {iso for iso, locations in by_iso.items() if len({loc.zone for loc in locations}) > 1}
    assert split == {"US", "CA", "ID", "GL"}
    for iso in split:
        assert iso not in EXAM_LOCATIONS  # no bare key: the city decides the zone
        assert all(loc.city for loc in by_iso[iso])
    # A country with one zone has exactly one entry and no city.
    for iso, locations in by_iso.items():
        if iso not in split:
            assert [loc.key for loc in locations] == [iso]
            assert locations[0].city is None
    assert EXAM_LOCATIONS["US-chicago"].zone == "1"
    assert EXAM_LOCATIONS["US-new-york"].zone == "2"
    assert EXAM_LOCATIONS["US-chicago"].label.startswith("United States · Chicago")


def test_locations_are_sorted_by_country_then_city():
    import unicodedata

    def fold(text: str) -> str:
        return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()

    order = [(fold(loc.country), loc.city or "") for loc in EXAM_LOCATIONS.values()]
    assert order == sorted(order)
