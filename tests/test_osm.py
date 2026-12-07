"""Tests for OSM way filtering, exclusions, tier classification, and sector graph pruning."""

from backend.geometry import derive_sector, geodesic_destination
from backend.models import GeocodedLocation
from backend.osm import build_sector_graph, classify_way_tier, is_way_excluded


def test_osm_strict_exclusions():
    assert is_way_excluded({"highway": "motorway"})
    assert is_way_excluded({"highway": "motorway_link"})
    assert is_way_excluded({"highway": "footway", "access": "private"})
    assert is_way_excluded({"highway": "path", "access": "no"})
    assert is_way_excluded({"highway": "bridleway", "foot": "private"})
    assert is_way_excluded({"highway": "cycleway", "foot": "no"})
    assert is_way_excluded({"highway": "service", "area": "yes"})

    # Pedestrian areas and footways with area=yes are allowed
    assert not is_way_excluded({"highway": "pedestrian", "area": "yes"})
    assert not is_way_excluded({"highway": "footway", "area": "yes"})


def test_osm_tier_classification():
    assert classify_way_tier({"highway": "footway"}) == (1, "footway")
    assert classify_way_tier({"highway": "path"}) == (1, "path")
    assert classify_way_tier({"highway": "bridleway"}) == (1, "bridleway")
    assert classify_way_tier({"highway": "cycleway"}) == (1, "cycleway")
    assert classify_way_tier({"designation": "public_footpath"}) == (1, "public_footpath")
    assert classify_way_tier({"highway": "unclassified", "designation": "public_bridleway"}) == (
        1,
        "unclassified",
    )

    assert classify_way_tier({"highway": "secondary"}) == (2, "secondary")
    assert classify_way_tier({"highway": "tertiary"}) == (2, "tertiary")
    assert classify_way_tier({"highway": "unclassified"}) == (2, "unclassified")

    assert classify_way_tier({"highway": "primary"}) == (3, "primary")
    assert classify_way_tier({"highway": "trunk"}) == (3, "trunk")

    # Excluded returns None
    assert classify_way_tier({"highway": "motorway"}) is None
    assert classify_way_tier({"highway": "track", "access": "private"}) is None
    assert classify_way_tier({"highway": "path", "foot": "no"}) is None


def test_build_sector_graph_prunes_excluded_and_outside_ways():
    end = GeocodedLocation(query="E", lat=53.35, lon=-1.75, label="E", source="coordinates")
    s1_lat, s1_lon = geodesic_destination(end.lat, end.lon, 350.0, 1000.0)
    s2_lat, s2_lon = geodesic_destination(end.lat, end.lon, 30.0, 1200.0)
    ctx = derive_sector(
        end,
        GeocodedLocation(query="S1", lat=s1_lat, lon=s1_lon, label="S1", source="coordinates"),
        GeocodedLocation(query="S2", lat=s2_lat, lon=s2_lon, label="S2", source="coordinates"),
    )

    p1 = geodesic_destination(end.lat, end.lon, 10.0, 300.0)
    p2 = geodesic_destination(end.lat, end.lon, 10.0, 600.0)
    p_out = geodesic_destination(end.lat, end.lon, 180.0, 1000.0)  # well outside sector

    overpass_data = {
        "elements": [
            {"type": "node", "id": 1, "lat": end.lat, "lon": end.lon},
            {"type": "node", "id": 2, "lat": p1[0], "lon": p1[1]},
            {"type": "node", "id": 3, "lat": p2[0], "lon": p2[1]},
            {"type": "node", "id": 4, "lat": p_out[0], "lon": p_out[1]},
            # Valid trail inside sector
            {"type": "way", "id": 100, "nodes": [1, 2], "tags": {"highway": "footway"}},
            # Private path (must be excluded)
            {"type": "way", "id": 101, "nodes": [2, 3], "tags": {"highway": "path", "access": "private"}},
            # Motorway (must be excluded)
            {"type": "way", "id": 102, "nodes": [1, 3], "tags": {"highway": "motorway"}},
            # Trail leaving sector (node 4 is outside, edge must be pruned)
            {"type": "way", "id": 103, "nodes": [1, 4], "tags": {"highway": "footway"}},
        ]
    }

    graph = build_sector_graph(overpass_data, ctx)
    assert set(graph.nodes.keys()) == {1, 2}
    assert graph.edge_count == 1
    assert graph.adj[1][0].tier == 1
