"""Tests for 1.5km outside-sector hill-hunting relaxation and narrow-apex connectivity."""

import pytest

from backend.geometry import derive_sector, geodesic_destination
from backend.models import GeocodedLocation
from backend.osm import build_sector_graph
import backend.pipeline as pipeline_mod


@pytest.mark.asyncio
async def test_pipeline_bridges_narrow_apex_via_1500m_corridor(monkeypatch):
    """
    A narrow-wedge bottleneck near E where a footway steps ~260m outside the
    unbuffered sector before returning inside should connect cleanly using the
    1.5km corridor without failing.
    """
    end_lat, end_lon = 52.6109, -0.2684
    s1_lat, s1_lon = geodesic_destination(end_lat, end_lon, 286.0, 2000.0)
    s2_lat, s2_lon = geodesic_destination(end_lat, end_lon, 270.0, 2000.0)

    p1b = geodesic_destination(end_lat, end_lon, 278.0, 80.0)
    p2 = geodesic_destination(end_lat, end_lon, 315.0, 600.0)
    p3 = geodesic_destination(end_lat, end_lon, 278.0, 1200.0)
    p4 = geodesic_destination(end_lat, end_lon, 278.0, 1950.0)

    fake_overpass = {
        "elements": [
            {"type": "node", "id": 1, "lat": end_lat, "lon": end_lon},
            {"type": "node", "id": 101, "lat": p1b[0], "lon": p1b[1]},
            {"type": "node", "id": 2, "lat": p2[0], "lon": p2[1]},
            {"type": "node", "id": 3, "lat": p3[0], "lon": p3[1]},
            {"type": "node", "id": 4, "lat": p4[0], "lon": p4[1]},
            {"type": "node", "id": 5, "lat": s1_lat, "lon": s1_lon},
            {"type": "node", "id": 6, "lat": s2_lat, "lon": s2_lon},
            {"type": "way", "id": 9, "nodes": [101, 1], "tags": {"highway": "residential"}},
            {"type": "way", "id": 10, "nodes": [1, 2, 3, 4], "tags": {"highway": "footway"}},
            {"type": "way", "id": 11, "nodes": [4, 5], "tags": {"highway": "footway"}},
            {"type": "way", "id": 12, "nodes": [4, 6], "tags": {"highway": "footway"}},
        ]
    }

    async def fake_fetch_overpass(_bbox, cache_dir=None, client=None):
        return fake_overpass, True

    async def fake_enrich(graph, zoom=14, cache_dir=None, progress_cb=None, client=None):
        for i, node in enumerate(graph.nodes.values(), start=1):
            node.elevation_m = 100.0 + i * 10.0
        if progress_cb:
            await progress_cb(1, 1, 1)
        return 1, 1

    monkeypatch.setattr(pipeline_mod, "fetch_overpass_data", fake_fetch_overpass)
    monkeypatch.setattr(pipeline_mod, "enrich_graph_elevation", fake_enrich)

    result = await pipeline_mod.run_route_pipeline(
        end_query=f"{end_lat}, {end_lon}",
        start1_query=f"{s1_lat}, {s1_lon}",
        start2_query=f"{s2_lat}, {s2_lon}",
    )

    assert len(result.routes) >= 1
    assert result.routes[0].stats.max_outside_sector_m > 150.0
    assert result.routes[0].stats.max_outside_sector_m <= 1500.0


@pytest.mark.asyncio
async def test_route_detours_up_to_1500m_outside_sector_for_higher_climb(monkeypatch):
    """
    When a trail peak ~900m outside the sector offers substantially more climb
    than the flat interior path, the solver should detour out to capture it,
    while still pruning nodes beyond 1.5km outside the sector.
    """
    end_lat, end_lon = 53.3500, -1.7500
    s1_lat, s1_lon = geodesic_destination(end_lat, end_lon, 0.0, 3000.0)
    s2_lat, s2_lon = geodesic_destination(end_lat, end_lon, 30.0, 3000.0)

    # Interior flat trail: 3000m -> 2000m -> 1000m -> E (all ~100m ele)
    in_mid1 = geodesic_destination(end_lat, end_lon, 15.0, 2000.0)
    in_mid2 = geodesic_destination(end_lat, end_lon, 15.0, 1000.0)

    # Exterior big hill peak ~900m east of the 30 deg ray (inside 1500m corridor)
    # At r=1800m, bearing 62 deg -> ~900m perpendicular distance from the 30 deg edge
    out_peak = geodesic_destination(end_lat, end_lon, 62.0, 1800.0)
    # Too-far peak ~2200m outside sector (> 1500m cap, must be excluded from graph)
    too_far_peak = geodesic_destination(end_lat, end_lon, 95.0, 2400.0)

    elevs = {
        1: 100.0,   # E
        2: 110.0,   # S1
        3: 110.0,   # S2
        4: 115.0,   # in_mid1
        5: 105.0,   # in_mid2
        6: 460.0,   # out_peak (+350m climb!)
        7: 900.0,   # too_far_peak (outside 1.5km, must NOT be used)
    }

    fake_overpass = {
        "elements": [
            {"type": "node", "id": 1, "lat": end_lat, "lon": end_lon},
            {"type": "node", "id": 2, "lat": s1_lat, "lon": s1_lon},
            {"type": "node", "id": 3, "lat": s2_lat, "lon": s2_lon},
            {"type": "node", "id": 4, "lat": in_mid1[0], "lon": in_mid1[1]},
            {"type": "node", "id": 5, "lat": in_mid2[0], "lon": in_mid2[1]},
            {"type": "node", "id": 6, "lat": out_peak[0], "lon": out_peak[1]},
            {"type": "node", "id": 7, "lat": too_far_peak[0], "lon": too_far_peak[1]},
            # Flat interior path
            {"type": "way", "id": 10, "nodes": [2, 4, 5, 1], "tags": {"highway": "footway"}},
            {"type": "way", "id": 11, "nodes": [3, 4], "tags": {"highway": "footway"}},
            # Big hill detour inside 1.5km
            {"type": "way", "id": 12, "nodes": [3, 6, 5], "tags": {"highway": "footway"}},
            # Too-far peak > 1.5km outside
            {"type": "way", "id": 13, "nodes": [6, 7, 1], "tags": {"highway": "footway"}},
        ]
    }

    # Verify node 7 (>1.5km outside) is pruned by build_sector_graph(..., include_relaxed=True)
    ctx = derive_sector(
        GeocodedLocation(query="E", lat=end_lat, lon=end_lon, label="E", source="coordinates"),
        GeocodedLocation(query="S1", lat=s1_lat, lon=s1_lon, label="S1", source="coordinates"),
        GeocodedLocation(query="S2", lat=s2_lat, lon=s2_lon, label="S2", source="coordinates"),
    )
    g = build_sector_graph(fake_overpass, ctx, include_relaxed=True)
    assert 6 in g.nodes
    assert 7 not in g.nodes

    async def fake_fetch_overpass(_bbox, cache_dir=None, client=None):
        return fake_overpass, True

    async def fake_enrich(graph, zoom=14, cache_dir=None, progress_cb=None, client=None):
        for nid, node in graph.nodes.items():
            node.elevation_m = elevs[nid]
        if progress_cb:
            await progress_cb(1, 1, 1)
        return 1, 1

    monkeypatch.setattr(pipeline_mod, "fetch_overpass_data", fake_fetch_overpass)
    monkeypatch.setattr(pipeline_mod, "enrich_graph_elevation", fake_enrich)

    result = await pipeline_mod.run_route_pipeline(
        end_query=f"{end_lat}, {end_lon}",
        start1_query=f"{s1_lat}, {s1_lon}",
        start2_query=f"{s2_lat}, {s2_lon}",
    )

    best = result.routes[0]
    assert best.stats.total_ascent_m >= 300.0
    assert 150.0 < best.stats.max_outside_sector_m <= 1500.0
