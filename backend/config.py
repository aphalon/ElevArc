"""Configuration constants and defaults for ClimbArc."""

import os
from pathlib import Path


def normalize_base_path(raw: str | None) -> str:
    """Normalize a URL prefix like 'ElevArc/' or '/ElevArc' into '/ElevArc' or ''."""
    if not raw:
        return ""
    cleaned = raw.strip().strip("/")
    return f"/{cleaned}" if cleaned else ""


BASE_PATH = normalize_base_path(
    os.getenv("BASE_PATH") or os.getenv("CLIMBARC_BASE_PATH") or ""
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
CACHE_DIR = PROJECT_ROOT / "data" / "cache"
OVERPASS_CACHE_DIR = CACHE_DIR / "overpass"
TERRARIUM_CACHE_DIR = CACHE_DIR / "terrarium"

# External free APIs (zero API keys required)
POSTCODES_IO_URL = "https://api.postcodes.io/postcodes/{postcode}"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_API_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
TERRARIUM_TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
TERRARIUM_ZOOM = 14

HTTP_USER_AGENT = "ClimbArc/1.0 (local trail route planner)"

# Geometry & Buffers
SECTOR_BUFFER_METERS = 150.0
END_POINT_BUFFER_METERS = 250.0
MAX_OUTSIDE_SECTOR_METERS = 1500.0
AUTO_DISTANCE_MIN_MULT = 1.35
AUTO_DISTANCE_MAX_MULT = 1.80

# Elevation deadband filter (meters)
ELEVATION_DEADBAND_METERS = 1.5

# Road & Path Tiers
TIER_1_COST_MULTIPLIER = 1.0
TIER_2_COST_MULTIPLIER = 2.2
TIER_3_COST_MULTIPLIER = 4.0  # Discouraged even within crossing cap
MAX_CONSECUTIVE_A_ROAD_METERS = 250.0

EXCLUDED_HIGHWAYS = frozenset({
    "motorway",
    "motorway_link",
    "bus_guideway",
    "escape",
    "raceway",
    "construction",
    "proposed",
})

TIER_1_HIGHWAYS = frozenset({
    "footway",
    "path",
    "bridleway",
    "track",
    "steps",
    "pedestrian",
    "cycleway",
})

TIER_1_DESIGNATIONS = frozenset({
    "public_footpath",
    "public_bridleway",
    "restricted_byway",
    "byway_open_to_all_traffic",
})

TIER_2_HIGHWAYS = frozenset({
    "secondary",
    "secondary_link",
    "tertiary",
    "tertiary_link",
    "unclassified",
    "residential",
    "living_street",
    "service",
    "road",
})

TIER_3_HIGHWAYS = frozenset({
    "primary",
    "primary_link",
    "trunk",
    "trunk_link",
})
