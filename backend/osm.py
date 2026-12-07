"""OpenStreetMap Overpass fetching, disk caching, way filtering, and graph construction."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
from typing import Literal, Optional

import httpx

from backend.config import (
    EXCLUDED_HIGHWAYS,
    HTTP_USER_AGENT,
    OVERPASS_API_URLS,
    OVERPASS_CACHE_DIR,
    TIER_1_DESIGNATIONS,
    TIER_1_HIGHWAYS,
    TIER_2_HIGHWAYS,
    TIER_3_HIGHWAYS,
)
from backend.geometry import SectorContext, geodesic_distance_and_bearing


@dataclass
class GraphNode:
    id: int
    lat: float
    lon: float
    x_m: float
    y_m: float
    elevation_m: float = 0.0


@dataclass
class GraphEdge:
    edge_id: int
    u: int
    v: int
    way_id: int
    tier: Literal[1, 2, 3]
    highway: str
    length_m: float


@dataclass
class RoutingGraph:
    nodes: dict[int, GraphNode] = field(default_factory=dict)
    adj: dict[int, list[GraphEdge]] = field(default_factory=dict)
    edge_count: int = 0

    def degree(self, node_id: int) -> int:
        return len(self.adj.get(node_id, ()))


def is_way_excluded(tags: dict[str, str]) -> bool:
    """
    Strictly exclude motorways, private/no-access ways, foot=private/no,
    and area=yes unless explicitly a pedestrian path/footway.
    """
    highway = str(tags.get("highway", "")).strip().lower()
    access = str(tags.get("access", "")).strip().lower()
    foot = str(tags.get("foot", "")).strip().lower()
    area = str(tags.get("area", "")).strip().lower()

    if highway in EXCLUDED_HIGHWAYS:
        return True
    if access in {"private", "no"}:
        return True
    if foot in {"private", "no"}:
        return True
    if area == "yes" and highway not in {"footway", "pedestrian", "path"}:
        return True
    return False


def classify_way_tier(tags: dict[str, str]) -> Optional[tuple[Literal[1, 2, 3], str]]:
    """
    Classify an OSM way into Tier 1 (trails/PROW), Tier 2 (B/minor roads),
    or Tier 3 (A-roads). Returns None if excluded or non-routable.
    """
    if is_way_excluded(tags):
        return None

    highway = str(tags.get("highway", "")).strip().lower()
    designation = str(tags.get("designation", "")).strip().lower()

    if designation in TIER_1_DESIGNATIONS:
        label = highway if highway else designation
        return 1, label

    if highway in TIER_1_HIGHWAYS:
        return 1, highway

    if highway in TIER_2_HIGHWAYS:
        return 2, highway

    if highway in TIER_3_HIGHWAYS:
        return 3, highway

    return None


def rounded_bbox_key(bbox: tuple[float, float, float, float]) -> tuple[tuple[float, float, float, float], str]:
    """Round bbox outward to 3 decimal places (~110m) and return (rounded_bbox, sha256_prefix)."""
    min_lat, min_lon, max_lat, max_lon = bbox
    r_bbox = (
        math.floor(min_lat * 1000.0) / 1000.0,
        math.floor(min_lon * 1000.0) / 1000.0,
        math.ceil(max_lat * 1000.0) / 1000.0,
        math.ceil(max_lon * 1000.0) / 1000.0,
    )
    key_str = f"{r_bbox[0]:.3f},{r_bbox[1]:.3f},{r_bbox[2]:.3f},{r_bbox[3]:.3f}"
    digest = hashlib.sha256(key_str.encode("utf-8")).hexdigest()[:16]
    return r_bbox, digest


async def fetch_overpass_data(
    bbox: tuple[float, float, float, float],
    cache_dir: Path = OVERPASS_CACHE_DIR,
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[dict, bool]:
    """
    Fetch OSM ways and nodes for the buffered sector bounding box from Overpass API
    or local disk cache. Returns (overpass_json, cache_hit).
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    r_bbox, digest = rounded_bbox_key(bbox)
    cache_path = cache_dir / f"overpass_{digest}.json"

    if cache_path.exists():
        with cache_path.open("r", encoding="utf-8") as f:
            return json.load(f), True

    s, w, n, e = r_bbox
    query = (
        f"[out:json][timeout:60];"
        f"("
        f'way["highway"]({s},{w},{n},{e});'
        f'way["designation"]({s},{w},{n},{e});'
        f");"
        f"out body;"
        f">;"
        f"out skel qt;"
    )

    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(
            timeout=65.0, headers={"User-Agent": HTTP_USER_AGENT}
        )

    last_exc: Exception | None = None
    try:
        for endpoint in OVERPASS_API_URLS:
            try:
                resp = await client.post(endpoint, data={"data": query})
                resp.raise_for_status()
                data = resp.json()
                if "elements" in data:
                    with cache_path.open("w", encoding="utf-8") as f:
                        json.dump(data, f)
                    return data, False
            except Exception as exc:  # pragma: no cover - network fallback
                last_exc = exc
                continue
        raise RuntimeError(f"All Overpass endpoints failed: {last_exc}")
    finally:
        if own_client:
            await client.aclose()


def build_sector_graph(
    overpass_data: dict,
    sector_ctx: SectorContext,
    include_relaxed: bool = False,
) -> RoutingGraph:
    """
    Build a sector-bounded RoutingGraph from Overpass JSON data, enforcing strict
    OSM exclusions and road tier classifications. When include_relaxed=True, includes
    nodes up to MAX_OUTSIDE_SECTOR_METERS (1.5 km) outside the sector perimeter.
    """
    raw_nodes: dict[int, tuple[float, float]] = {}
    raw_ways: list[dict] = []

    for elem in overpass_data.get("elements", []):
        etype = elem.get("type")
        if etype == "node":
            nid = int(elem["id"])
            raw_nodes[nid] = (float(elem["lat"]), float(elem["lon"]))
        elif etype == "way":
            raw_ways.append(elem)

    # First identify which raw nodes lie inside the target sector polygon
    contains_fn = (
        sector_ctx.contains_relaxed_latlon
        if include_relaxed
        else sector_ctx.contains_latlon
    )
    inside_nodes: dict[int, GraphNode] = {}
    for nid, (lat, lon) in raw_nodes.items():
        if contains_fn(lat, lon):
            x_m, y_m = sector_ctx.latlon_to_xy(lat, lon)
            inside_nodes[nid] = GraphNode(
                id=nid, lat=lat, lon=lon, x_m=x_m, y_m=y_m, elevation_m=0.0
            )

    graph = RoutingGraph()
    edge_counter = 0
    seen_pairs: set[tuple[int, int, int]] = set()

    for way in raw_ways:
        tags = way.get("tags") or {}
        tier_info = classify_way_tier(tags)
        if tier_info is None:
            continue
        tier, highway_label = tier_info
        way_id = int(way["id"])
        node_refs = way.get("nodes") or []
        if len(node_refs) < 2:
            continue

        for i in range(len(node_refs) - 1):
            u = int(node_refs[i])
            v = int(node_refs[i + 1])
            if u == v:
                continue
            node_u = inside_nodes.get(u)
            node_v = inside_nodes.get(v)
            if node_u is None or node_v is None:
                continue

            pair_key = (min(u, v), max(u, v), way_id)
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)

            dist_m, _ = geodesic_distance_and_bearing(
                node_u.lat, node_u.lon, node_v.lat, node_v.lon
            )
            if dist_m <= 0.1:
                continue

            if u not in graph.nodes:
                graph.nodes[u] = node_u
                graph.adj[u] = []
            if v not in graph.nodes:
                graph.nodes[v] = node_v
                graph.adj[v] = []

            edge_counter += 1
            graph.adj[u].append(
                GraphEdge(
                    edge_id=edge_counter,
                    u=u,
                    v=v,
                    way_id=way_id,
                    tier=tier,
                    highway=highway_label,
                    length_m=dist_m,
                )
            )
            graph.adj[v].append(
                GraphEdge(
                    edge_id=edge_counter,
                    u=v,
                    v=u,
                    way_id=way_id,
                    tier=tier,
                    highway=highway_label,
                    length_m=dist_m,
                )
            )

    graph.edge_count = edge_counter
    return graph
