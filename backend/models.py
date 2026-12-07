"""Pydantic data models for ClimbArc API, progress streaming, and routing."""

from typing import Literal, Optional
from pydantic import BaseModel, Field


class LatLon(BaseModel):
    lat: float
    lon: float


class GeocodedLocation(BaseModel):
    query: str
    lat: float
    lon: float
    label: str
    source: Literal["coordinates", "postcodes.io", "nominatim"]


class SectorGeometry(BaseModel):
    end_point: GeocodedLocation
    start1: GeocodedLocation
    start2: GeocodedLocation
    r1_m: float
    theta1_deg: float
    r2_m: float
    theta2_deg: float
    r_min_m: float
    r_max_m: float
    theta_start_deg: float
    theta_end_deg: float
    delta_theta_deg: float
    arc_ray_intersection: LatLon
    closer_start_label: Literal["S1", "S2"]
    sector_polygon: list[list[float]]  # [[lat, lon], ...]
    buffered_polygon: list[list[float]]  # [[lat, lon], ...]
    relaxed_polygon: list[list[float]] = Field(default_factory=list)  # [[lat, lon], ...]
    bbox: tuple[float, float, float, float]  # (min_lat, min_lon, max_lat, max_lon)
    relaxed_bbox: Optional[tuple[float, float, float, float]] = None
    auto_distance_min_km: float
    auto_distance_max_km: float
    target_distance_km: Optional[float] = None


class RouteSegment(BaseModel):
    tier: Literal[1, 2, 3]
    tier_name: str
    highway: str
    distance_m: float
    coords: list[list[float]]  # [[lat, lon], ...]


class ElevationPoint(BaseModel):
    distance_km: float
    elevation_m: float
    lat: float
    lon: float
    tier: Literal[1, 2, 3]


class RouteStats(BaseModel):
    chosen_start_lat: float
    chosen_start_lon: float
    chosen_start_label: str
    total_distance_km: float
    total_ascent_m: float
    total_descent_m: float
    ascent_per_km: float
    trail_pct: float
    connector_road_pct: float
    a_road_pct: float
    longest_a_road_segment_m: float
    max_outside_sector_m: float = 0.0
    outside_sector_pct: float = 0.0
    score: float


class RouteCandidate(BaseModel):
    id: str
    rank: int
    stats: RouteStats
    segments: list[RouteSegment]
    elevation_profile: list[ElevationPoint]
    waypoints: list[LatLon]
    track_points: list[list[float]]  # [[lat, lon, ele], ...]


class ProgressEvent(BaseModel):
    stage: int = Field(..., ge=1, le=6)
    stage_name: str
    percent: float = Field(..., ge=0.0, le=100.0)
    message: str
    level: Literal["info", "warning"] = "info"
    elapsed_s: float = 0.0
    best_ascent_m: Optional[float] = None
    best_distance_km: Optional[float] = None


class RouteGenerationResult(BaseModel):
    sector: SectorGeometry
    sampled_starts: list[LatLon]
    routes: list[RouteCandidate]
    warnings: list[str] = Field(default_factory=list)
    graph_nodes_count: int
    graph_edges_count: int
    tiles_total: int
    tiles_cached: int


class GpxExportRequest(BaseModel):
    name: str = "ClimbArc Route"
    track_points: list[list[float]]  # [[lat, lon, ele], ...]
