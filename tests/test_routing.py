"""Tests for routing constraints: <= 250m consecutive A-road cap, reset, and simple paths."""

import pytest

from backend.geometry import derive_sector, geodesic_destination
from backend.models import GeocodedLocation
from backend.osm import GraphEdge, GraphNode, RoutingGraph
from backend.routing import constrained_astar, solve_sector_routes


def _make_node(graph: RoutingGraph, nid: int, bearing: float, dist_m: float, origin=(53.35, -1.75), ele=100.0):
    lat, lon = geodesic_destination(origin[0], origin[1], bearing, dist_m)
    # Approximate local x, y for heuristic
    import math
    rad = math.radians(bearing)
    x_m = dist_m * math.sin(rad)
    y_m = dist_m * math.cos(rad)
    graph.nodes[nid] = GraphNode(id=nid, lat=lat, lon=lon, x_m=x_m, y_m=y_m, elevation_m=ele)
    graph.adj.setdefault(nid, [])


def _add_edge(graph: RoutingGraph, edge_id: int, u: int, v: int, tier: int, length_m: float, highway: str = ""):
    hw = highway or {1: "footway", 2: "secondary", 3: "primary"}[tier]
    graph.adj[u].append(GraphEdge(edge_id=edge_id, u=u, v=v, way_id=edge_id, tier=tier, highway=hw, length_m=length_m))
    graph.adj[v].append(GraphEdge(edge_id=edge_id, u=v, v=u, way_id=edge_id, tier=tier, highway=hw, length_m=length_m))
    graph.edge_count += 1


def test_a_road_over_250m_consecutive_rejected():
    """
    A direct 300m A-road (split across two 150m consecutive Tier 3 edges) must be
    rejected in favor of a longer Tier 1 trail detour.
    """
    g = RoutingGraph()
    _make_node(g, 1, 0.0, 0.0)
    _make_node(g, 2, 0.0, 150.0)
    _make_node(g, 3, 0.0, 300.0)
    _make_node(g, 4, 45.0, 250.0)

    # Direct A-road 1 -> 2 -> 3 (150m + 150m = 300m > 250m)
    _add_edge(g, 10, 1, 2, tier=3, length_m=150.0)
    _add_edge(g, 11, 2, 3, tier=3, length_m=150.0)

    # Trail detour 1 -> 4 -> 3 (350m + 350m = 700m)
    _add_edge(g, 12, 1, 4, tier=1, length_m=350.0)
    _add_edge(g, 13, 4, 3, tier=1, length_m=350.0)

    res = constrained_astar(g, 1, 3, max_a_road_m=250.0)
    assert res is not None
    assert res.nodes == [1, 4, 3]
    assert all(e.tier == 1 for e in res.edges)


def test_a_road_no_fallback_returns_none():
    """If the only route exceeds 250m consecutive A-road, constrained_astar returns None."""
    g = RoutingGraph()
    _make_node(g, 1, 0.0, 0.0)
    _make_node(g, 2, 0.0, 260.0)
    _add_edge(g, 10, 1, 2, tier=3, length_m=260.0)

    res = constrained_astar(g, 1, 2, max_a_road_m=250.0)
    assert res is None


def test_a_road_crossing_under_250m_and_reset_on_tier1_or_tier2():
    """
    Two separate 200m A-road crossings separated by a Tier 1/Tier 2 edge must be
    allowed because the consecutive counter resets to 0 on Tier 1/2.
    """
    g = RoutingGraph()
    _make_node(g, 1, 0.0, 0.0)
    _make_node(g, 2, 0.0, 200.0)
    _make_node(g, 3, 0.0, 250.0)
    _make_node(g, 4, 0.0, 450.0)

    _add_edge(g, 1, 1, 2, tier=3, length_m=200.0)  # 200m <= 250m
    _add_edge(g, 2, 2, 3, tier=2, length_m=50.0)   # resets consecutive counter to 0
    _add_edge(g, 3, 3, 4, tier=3, length_m=200.0)  # 200m <= 250m

    res = constrained_astar(g, 1, 4, max_a_road_m=250.0)
    assert res is not None
    assert res.nodes == [1, 2, 3, 4]
    assert res.end_consec_a_road_m == pytest.approx(200.0)
    assert res.total_distance_m == pytest.approx(450.0)


def test_simple_path_respects_forbidden_edges_and_nodes():
    g = RoutingGraph()
    _make_node(g, 1, 0.0, 0.0)
    _make_node(g, 2, 0.0, 100.0)
    _make_node(g, 3, 0.0, 200.0)
    _make_node(g, 4, 30.0, 150.0)

    _add_edge(g, 100, 1, 2, tier=1, length_m=100.0)
    _add_edge(g, 101, 2, 3, tier=1, length_m=100.0)
    _add_edge(g, 102, 1, 4, tier=1, length_m=150.0)
    _add_edge(g, 103, 4, 3, tier=1, length_m=150.0)

    # Forbid edge 100 -> must take 1 -> 4 -> 3
    res = constrained_astar(g, 1, 3, forbidden_edges={100})
    assert res is not None
    assert res.nodes == [1, 4, 3]


@pytest.mark.asyncio
async def test_solve_sector_routes_maximizes_climb_and_returns_alternatives():
    end = GeocodedLocation(query="E", lat=53.35, lon=-1.75, label="E", source="coordinates")
    s1_lat, s1_lon = geodesic_destination(end.lat, end.lon, 350.0, 2000.0)
    s2_lat, s2_lon = geodesic_destination(end.lat, end.lon, 40.0, 2200.0)
    ctx = derive_sector(
        end,
        GeocodedLocation(query="S1", lat=s1_lat, lon=s1_lon, label="S1", source="coordinates"),
        GeocodedLocation(query="S2", lat=s2_lat, lon=s2_lon, label="S2", source="coordinates"),
    )

    g = RoutingGraph()

    def add_pt(nid: int, bearing: float, dist_m: float, ele: float):
        lat, lon = geodesic_destination(end.lat, end.lon, bearing, dist_m)
        x_m, y_m = ctx.latlon_to_xy(lat, lon)
        g.nodes[nid] = GraphNode(id=nid, lat=lat, lon=lon, x_m=x_m, y_m=y_m, elevation_m=ele)
        g.adj.setdefault(nid, [])

    # End node (valley 100m)
    add_pt(1, 0.0, 0.0, 100.0)
    # West branch (S1 side, big 450m ridge!)
    add_pt(10, 352.0, 2000.0, 180.0)
    add_pt(11, 356.0, 1500.0, 380.0)
    add_pt(12, 5.0, 1100.0, 460.0)
    add_pt(13, 2.0, 600.0, 220.0)
    # East branch (S2 side, flatter 160m hill)
    add_pt(20, 38.0, 2200.0, 120.0)
    add_pt(21, 30.0, 1500.0, 160.0)
    add_pt(22, 22.0, 900.0, 140.0)
    # Cross-ridge connector
    add_pt(30, 15.0, 1300.0, 320.0)

    eid = 0
    for u, v, tier in [
        (10, 11, 1), (11, 12, 1), (12, 13, 1), (13, 1, 1),
        (20, 21, 1), (21, 22, 1), (22, 1, 1),
        (21, 30, 1), (30, 12, 1), (11, 30, 1),
    ]:
        eid += 1
        nu, nv = g.nodes[u], g.nodes[v]
        import math
        d = math.hypot(nu.x_m - nv.x_m, nu.y_m - nv.y_m)
        _add_edge(g, eid, u, v, tier=tier, length_m=d)

    routes, starts, warnings = await solve_sector_routes(g, ctx)
    assert len(routes) >= 2
    assert len(starts) >= 2
    assert warnings == []
    # Winner should climb the 460m peak rather than staying on the flat 160m valley
    assert routes[0].stats.total_ascent_m >= 250.0
    assert routes[0].stats.longest_a_road_segment_m <= 250.0
    assert routes[0].rank == 1


@pytest.mark.asyncio
async def test_solve_sector_routes_relaxes_250m_a_road_ideal_with_warning():
    """
    When no route satisfies <= 250m consecutive A-road, solve_sector_routes should
    fall back to minimizing A-road usage and emit a warning instead of failing.
    """
    end = GeocodedLocation(query="E", lat=53.35, lon=-1.75, label="E", source="coordinates")
    s1_lat, s1_lon = geodesic_destination(end.lat, end.lon, 350.0, 1500.0)
    s2_lat, s2_lon = geodesic_destination(end.lat, end.lon, 25.0, 1500.0)
    ctx = derive_sector(
        end,
        GeocodedLocation(query="S1", lat=s1_lat, lon=s1_lon, label="S1", source="coordinates"),
        GeocodedLocation(query="S2", lat=s2_lat, lon=s2_lon, label="S2", source="coordinates"),
    )

    g = RoutingGraph()

    def add_pt(nid: int, bearing: float, dist_m: float, ele: float):
        lat, lon = geodesic_destination(end.lat, end.lon, bearing, dist_m)
        x_m, y_m = ctx.latlon_to_xy(lat, lon)
        g.nodes[nid] = GraphNode(id=nid, lat=lat, lon=lon, x_m=x_m, y_m=y_m, elevation_m=ele)
        g.adj.setdefault(nid, [])

    # End node E and valley junction across A-road bridge
    add_pt(1, 0.0, 0.0, 100.0)
    add_pt(2, 5.0, 350.0, 120.0)     # 350m A-road bridge (> 250m ideal)
    add_pt(3, 15.0, 800.0, 120.0)    # 800m longer A-road alternative
    # Trail ridge beyond bridge
    add_pt(10, 352.0, 1500.0, 200.0)
    add_pt(11, 5.0, 1100.0, 340.0)
    add_pt(12, 22.0, 1500.0, 210.0)

    # Mandatory A-road bottleneck from valley to E (350m shorter vs 800m longer)
    _add_edge(g, 1, 2, 1, tier=3, length_m=350.0)
    _add_edge(g, 2, 3, 1, tier=3, length_m=800.0)
    # Trails on the hill side
    _add_edge(g, 3, 10, 11, tier=1, length_m=550.0)
    _add_edge(g, 4, 11, 2, tier=1, length_m=750.0)
    _add_edge(g, 5, 12, 11, tier=1, length_m=600.0)
    _add_edge(g, 6, 12, 3, tier=1, length_m=720.0)

    cb_warnings: list[str] = []

    async def capture_warning(msg: str) -> None:
        cb_warnings.append(msg)

    routes, _starts, warnings = await solve_sector_routes(
        g, ctx, warning_cb=capture_warning
    )
    assert len(routes) >= 1
    assert len(warnings) == 1
    assert "250m" in warnings[0]
    assert cb_warnings == warnings
    # Must choose the shorter 350m A-road segment rather than the 800m one
    assert routes[0].stats.longest_a_road_segment_m == pytest.approx(350.0)

