"""Geocoding for UK postcodes (postcodes.io), place names (Nominatim), and lat/lon pairs."""

from __future__ import annotations

import re
from urllib.parse import quote

import httpx

from backend.config import HTTP_USER_AGENT, NOMINATIM_SEARCH_URL, POSTCODES_IO_URL
from backend.models import GeocodedLocation

_COORD_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*[,;\s]\s*([+-]?\d+(?:\.\d+)?)\s*$"
)
_UK_POSTCODE_RE = re.compile(
    r"^\s*([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\s*$", re.IGNORECASE
)

_GEOCODE_CACHE: dict[str, GeocodedLocation] = {}


def parse_lat_lon(query: str) -> tuple[float, float] | None:
    """Parse 'lat, lon' text if valid WGS84 coordinates."""
    match = _COORD_RE.match(query)
    if not match:
        return None
    lat = float(match.group(1))
    lon = float(match.group(2))
    if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
        return lat, lon
    return None


async def geocode_location(
    query: str, client: httpx.AsyncClient | None = None
) -> GeocodedLocation:
    """
    Resolve a query string accepting 'lat, lon', a UK postcode (via postcodes.io),
    or a place name (fallback to OSM Nominatim).
    """
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("Location query cannot be empty.")

    cache_key = cleaned.lower()
    if cache_key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[cache_key]

    coords = parse_lat_lon(cleaned)
    if coords is not None:
        lat, lon = coords
        loc = GeocodedLocation(
            query=cleaned,
            lat=lat,
            lon=lon,
            label=f"{lat:.5f}, {lon:.5f}",
            source="coordinates",
        )
        _GEOCODE_CACHE[cache_key] = loc
        return loc

    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(
            timeout=15.0, headers={"User-Agent": HTTP_USER_AGENT}
        )

    try:
        # Try postcodes.io first if it matches a UK postcode pattern (or even loosely)
        if _UK_POSTCODE_RE.match(cleaned):
            pc_clean = re.sub(r"\s+", "", cleaned.upper())
            url = POSTCODES_IO_URL.format(postcode=quote(pc_clean))
            resp = await client.get(url)
            if resp.status_code == 200:
                payload = resp.json()
                result = payload.get("result")
                if result and result.get("latitude") is not None:
                    district = result.get("admin_district") or result.get("parish") or ""
                    pc_fmt = result.get("postcode", pc_clean)
                    label = f"{pc_fmt} ({district})" if district else pc_fmt
                    loc = GeocodedLocation(
                        query=cleaned,
                        lat=float(result["latitude"]),
                        lon=float(result["longitude"]),
                        label=label,
                        source="postcodes.io",
                    )
                    _GEOCODE_CACHE[cache_key] = loc
                    return loc

        # Fallback to OpenStreetMap Nominatim
        params = {
            "q": cleaned,
            "format": "json",
            "limit": 1,
        }
        resp = await client.get(
            NOMINATIM_SEARCH_URL,
            params=params,
            headers={"User-Agent": HTTP_USER_AGENT},
        )
        resp.raise_for_status()
        items = resp.json()
        if not items:
            raise ValueError(f"Could not geocode location: '{cleaned}'")
        first = items[0]
        loc = GeocodedLocation(
            query=cleaned,
            lat=float(first["lat"]),
            lon=float(first["lon"]),
            label=str(first.get("display_name", cleaned)).split(",")[0:2]
            if isinstance(first.get("display_name"), str)
            else cleaned,
            source="nominatim",
        )
        if isinstance(loc.label, list):  # pragma: no cover
            loc.label = ", ".join(loc.label)
        _GEOCODE_CACHE[cache_key] = loc
        return loc
    finally:
        if own_client:
            await client.aclose()
