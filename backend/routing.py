"""Sector-bounded elevation-maximizing route solver with A-road cap and beam search."""

from __future__ import annotations

from dataclasses import dataclass
import heapq
import math
from typing import Awaitable, Callable, Literal, Optional

from shapely.geometry import Point

from backend.config import (
    MAX_CONSECUTIVE_A_ROAD_METERS,
    MAX_OUTSIDE_SECTOR_METERS,
    SECTOR_BUFFER_METERS,
    TIER_1_COST_MULTIPLIER,
    TIER_2_COST_MULTIPLIER,
    TIER_3_COST_MULTIPLIER,
)
from backend.elevation import calculate_ascent_descent
from backend.geometry import SectorContext, geodesic_distance_and_bearing
from backend.models import (
    ElevationPoint,
    LatLon,
    RouteCandidate,
    RouteSegment,
    RouteStats,
)
from backend.osm import GraphEdge, RoutingGraph


@dataclass
class PathResult:
    nodes: list[int]
    edges: list[GraphEdge]
    total_distance_m: float
    end_consec_a_road_m: float


def _tier_cost_multiplier(tier: Literal[1, 2, 3]) -> float:
    if tier == 1:
        return TIER_1_COST_MULTIPLIER
    if tier == 2:
        return TIER_2_COST_MULTIPLIER
    return TIER_3_COST_MULTIPLIER


def find_nearest_node(
    graph: RoutingGraph,
    lat: float,
    lon: float,
    prefer_tiers: set[int] | None = None,
    allowed_nodes: set[int] | None = None,
) -> Optional[int]:
    """Find the closest graph node to (lat, lon), optionally preferring Tier 1/2 nodes."""
    best_id: Optional[int] = None
    best_dist = float("inf")
    fallback_id: Optional[int] = None
    fallback_dist = float("inf")

    for nid, node in graph.nodes.items():
        if allowed_nodes is not None and nid not in allowed_nodes:
            continue
        edges = graph.adj.get(nid)
        if not edges:
            continue
        d, _ = geodesic_distance_and_bearing(lat, lon, node.lat, node.lon)
        if d < fallback_dist:
            fallback_dist = d
            fallback_id = nid
        if prefer_tiers is None or any(e.tier in prefer_tiers for e in edges):
            if d < best_dist:
                best_dist = d
                best_id = nid

    if best_id is not None and (fallback_id is None or best_dist <= fallback_dist + 250.0):
        return best_id
    return fallback_id


def reachable_component_from_end(
    graph: RoutingGraph,
    end_node_id: int,
    max_a_road_m: Optional[float] = MAX_CONSECUTIVE_A_ROAD_METERS,
) -> set[int]:
    """
    BFS from end_node_id respecting an optional consecutive A-road cap so we only
    consider nodes that can reach E.
    """
    visited_best_a: dict[int, float] = {end_node_id: 0.0}
    queue: list[tuple[int, float]] = [(end_node_id, 0.0)]
    head = 0
    while head < len(queue):
        u, consec_a = queue[head]
        head += 1
        for edge in graph.adj.get(u, ()):
            if edge.tier == 3:
                next_a = consec_a + edge.length_m
                if max_a_road_m is not None and next_a > max_a_road_m:
                    continue
            else:
                next_a = 0.0
            prev = visited_best_a.get(edge.v)
            if prev is None or next_a < prev - 1e-6:
                visited_best_a[edge.v] = next_a
                queue.append((edge.v, next_a))
    return set(visited_best_a.keys())


def constrained_astar(
    graph: RoutingGraph,
    start_id: int,
    goal_id: int,
    initial_consec_a_m: float = 0.0,
    max_a_road_m: Optional[float] = MAX_CONSECUTIVE_A_ROAD_METERS,
    forbidden_edges: Optional[set[int]] = None,
    forbidden_nodes: Optional[set[int]] = None,
    hill_seeking: bool = True,
    max_expansions: int = 25000,
    outside_m_by_node: Optional[dict[int, float]] = None,
) -> Optional[PathResult]:
    """
    Constraint-aware A* enforcing:
      1. Consecutive Tier 3 (A-road) distance <= max_a_road_m when set (resets to 0 on Tier 1/2),
         or heavily minimizing Tier 3 usage when max_a_road_m is None.
      2. Simple path (no forbidden edges or forbidden interior nodes).
    """
    if start_id == goal_id:
        return PathResult(
            nodes=[start_id],
            edges=[],
            total_distance_m=0.0,
            end_consec_a_road_m=initial_consec_a_m,
        )

    goal_node = graph.nodes.get(goal_id)
    start_node = graph.nodes.get(start_id)
    if goal_node is None or start_node is None:
        return None

    gx, gy = goal_node.x_m, goal_node.y_m
    min_mult = 0.45 if hill_seeking else 1.0

    # State pool for parent backpointers: (node_id, prev_state_idx, via_edge, consec_a, g_cost)
    states: list[tuple[int, int, Optional[GraphEdge], float, float]] = [
        (start_id, -1, None, initial_consec_a_m, 0.0)
    ]
    # Pareto-frontier per node: list of (g_cost, consec_a)
    pareto: dict[int, list[tuple[float, float]]] = {start_id: [(0.0, initial_consec_a_m)]}

    h0 = math.hypot(gx - start_node.x_m, gy - start_node.y_m) * min_mult
    pq: list[tuple[float, int]] = [(h0, 0)]
    expansions = 0

    while pq:
        _f, s_idx = heapq.heappop(pq)
        u, _prev_idx, _via_e, consec_a, g_cost = states[s_idx]

        if u == goal_id:
            # Reconstruct path
            rev_nodes: list[int] = []
            rev_edges: list[GraphEdge] = []
            cur = s_idx
            while cur != -1:
                nid, p_idx, e, _ca, _g = states[cur]
                rev_nodes.append(nid)
                if e is not None:
                    rev_edges.append(e)
                cur = p_idx
            rev_nodes.reverse()
            rev_edges.reverse()
            total_d = sum(e.length_m for e in rev_edges)
            return PathResult(
                nodes=rev_nodes,
                edges=rev_edges,
                total_distance_m=total_d,
                end_consec_a_road_m=consec_a,
            )

        expansions += 1
        if expansions > max_expansions:
            return None

        # Check if this state was already dominated after being pushed
        dominated = False
        for pg, pa in pareto.get(u, ()):
            if (pg < g_cost - 1e-6 and pa <= consec_a + 1e-6) or (
                pg <= g_cost + 1e-6 and pa < consec_a - 1e-6
            ):
                dominated = True
                break
        if dominated:
            continue

        u_node = graph.nodes[u]
        for edge in graph.adj.get(u, ()):
            v = edge.v
            if forbidden_edges is not None and edge.edge_id in forbidden_edges:
                continue
            if forbidden_nodes is not None and v in forbidden_nodes and v != goal_id:
                continue

            if edge.tier == 3:
                next_a = consec_a + edge.length_m
                if max_a_road_m is not None and next_a > max_a_road_m + 1e-9:
                    continue
            else:
                next_a = 0.0

            mult = _tier_cost_multiplier(edge.tier)
            if edge.tier == 3 and max_a_road_m is None:
                # Relaxed mode: strongly minimize A-road usage, especially beyond the 250m ideal
                mult = 20.0 if next_a > MAX_CONSECUTIVE_A_ROAD_METERS else 12.0
            v_node = graph.nodes[v]
            if hill_seeking and edge.tier == 1:
                climb = max(0.0, v_node.elevation_m - u_node.elevation_m)
                grade = climb / max(edge.length_m, 1.0)
                # Gently reward climbing on trails while keeping cost >= 0.45 * length_m
                mult = max(0.45, mult - min(0.55, grade * 2.5))

            if outside_m_by_node is not None:
                out_m = outside_m_by_node.get(v, 0.0)
                if out_m > SECTOR_BUFFER_METERS:
                    # Soft bias to stay inside the nominal sector unless detouring for a bigger climb
                    mult += 0.6 + min(1.5, (out_m - SECTOR_BUFFER_METERS) / 1000.0)

            step_cost = edge.length_m * mult
            next_g = g_cost + step_cost

            # Pareto dominance check at v
            v_frontier = pareto.get(v)
            if v_frontier is not None:
                is_dom = False
                for pg, pa in v_frontier:
                    if pg <= next_g + 1e-6 and pa <= next_a + 1e-6:
                        is_dom = True
                        break
                if is_dom:
                    continue
                # Prune existing worse states and cap frontier size
                new_frontier = [
                    (pg, pa)
                    for pg, pa in v_frontier
                    if not (next_g <= pg + 1e-6 and next_a <= pa + 1e-6)
                ]
                if len(new_frontier) >= 4:
                    # Keep lowest g_cost and lowest consec_a representatives
                    new_frontier.sort(key=lambda t: t[0])
                    if next_g >= new_frontier[-1][0]:
                        continue
                    new_frontier = new_frontier[:3]
                new_frontier.append((next_g, next_a))
                pareto[v] = new_frontier
            else:
                pareto[v] = [(next_g, next_a)]

            h = math.hypot(gx - v_node.x_m, gy - v_node.y_m) * min_mult
            new_idx = len(states)
            states.append((v, s_idx, edge, next_a, next_g))
            heapq.heappush(pq, (next_g + h, new_idx))

    return None


def sample_candidate_starts(
    graph: RoutingGraph,
    sector_ctx: SectorContext,
    reachable_nodes: set[int],
    end_node_id: Optional[int] = None,
    n_arc_bins: int = 13,
) -> list[tuple[int, str]]:
    """
    Sample accessible Tier 1/2 graph junctions along the outer arc (R ~ R_max)
    and outer radial band (R_min <= R <= R_max) across [theta_start, theta_end],
    always including nearest nodes to S1 and S2.
    """
    geom = sector_ctx.geometry
    r_min = geom.r_min_m
    r_max = geom.r_max_m
    theta_start = geom.theta_start_deg
    delta_theta = geom.delta_theta_deg

    # Never allow start candidates to snap onto E or right beside E
    min_start_r = max(150.0, r_min * 0.25)
    outer_reachable = {
        nid
        for nid in reachable_nodes
        if nid != end_node_id
        and math.hypot(graph.nodes[nid].x_m, graph.nodes[nid].y_m) >= min_start_r
    }
    if not outer_reachable:
        return []

    s1_node = find_nearest_node(
        graph, geom.start1.lat, geom.start1.lon, prefer_tiers={1, 2}, allowed_nodes=outer_reachable
    )
    s2_node = find_nearest_node(
        graph, geom.start2.lat, geom.start2.lon, prefer_tiers={1, 2}, allowed_nodes=outer_reachable
    )

    candidates: list[tuple[int, str]] = []
    seen_ids: set[int] = set()

    if s1_node is not None:
        candidates.append((s1_node, "S1"))
        seen_ids.add(s1_node)
    if s2_node is not None and s2_node not in seen_ids:
        candidates.append((s2_node, "S2"))
        seen_ids.add(s2_node)

    # Pre-index Tier 1/2 nodes in the outer band
    band_low = max(200.0, r_min * 0.90)
    band_high = r_max + 150.0
    eligible: list[tuple[int, float, float, int, int]] = []
    for nid in reachable_nodes:
        node = graph.nodes[nid]
        edges = graph.adj.get(nid, ())
        if not edges:
            continue
        has_t1 = any(e.tier == 1 for e in edges)
        has_t2 = any(e.tier == 2 for e in edges)
        if not (has_t1 or has_t2):
            continue
        r, b = sector_ctx.polar_from_xy(node.x_m, node.y_m)
        if band_low <= r <= band_high:
            rel_b = (b - theta_start) % 360.0
            if rel_b <= delta_theta + 5.0 or rel_b >= 355.0:
                deg = len(edges)
                eligible.append((nid, r, rel_b, 0 if has_t1 else 1, -deg))

    if not eligible:
        return candidates

    bin_width = max(delta_theta, 1.0) / n_arc_bins
    for i in range(n_arc_bins):
        b_lo = i * bin_width
        b_hi = (i + 1) * bin_width
        b_mid = 0.5 * (b_lo + b_hi)
        in_bin = [item for item in eligible if b_lo <= item[2] <= b_hi]
        if not in_bin:
            # Widen slightly
            in_bin = [item for item in eligible if abs(item[2] - b_mid) <= bin_width * 1.2]
        if not in_bin:
            continue
        # Prefer Tier 1 junctions closest to outer arc R_max and bin midpoint
        in_bin.sort(
            key=lambda item: (
                item[3],  # Tier 1 first
                abs(item[1] - r_max) + abs(item[2] - b_mid) * (r_max / 180.0),
                item[4],  # Higher degree
            )
        )
        for item in in_bin:
            nid = item[0]
            if nid not in seen_ids:
                seen_ids.add(nid)
                arc_deg = (theta_start + item[2]) % 360.0
                candidates.append((nid, f"Arc {arc_deg:.0f}°"))
                break

    return candidates


def identify_hill_waypoints(
    graph: RoutingGraph,
    sector_ctx: SectorContext,
    reachable_nodes: set[int],
    end_node_id: int,
    outside_m_by_node: Optional[dict[int, float]] = None,
    max_outside_m: float = MAX_OUTSIDE_SECTOR_METERS,
) -> list[int]:
    """
    Partition the sector (plus up to 1.5 km exterior hill-hunting band) into
    angular/radial cells and identify top local elevation peaks, steep climbs,
    and ridge nodes.
    """
    geom = sector_ctx.geometry
    r_max = max(geom.r_max_m, 500.0)
    theta_start = geom.theta_start_deg
    delta_theta = max(geom.delta_theta_deg, 1.0)

    n_ang_cells = 5
    n_rad_cells = 4
    cells: dict[tuple[int, int], list[tuple[float, int]]] = {}

    for nid in reachable_nodes:
        if nid == end_node_id:
            continue
        node = graph.nodes[nid]
        edges = graph.adj.get(nid, ())
        if len(edges) < 2:
            continue
        # Only place waypoints on Tier 1 or Tier 2 nodes
        if not any(e.tier in (1, 2) for e in edges):
            continue

        out_m = (
            outside_m_by_node.get(nid, 0.0)
            if outside_m_by_node is not None
            else sector_ctx.distance_outside_sector_xy(node.x_m, node.y_m)
        )
        if out_m > max_outside_m + 1e-6:
            continue

        r, b = sector_ctx.polar_from_xy(node.x_m, node.y_m)
        if r < 0.12 * r_max or r > r_max + max_outside_m:
            continue

        rel_b = (b - theta_start) % 360.0
        # Clamp exterior waypoints to nearest angular edge cell
        if rel_b > delta_theta:
            ang_dist_to_end = rel_b - delta_theta
            ang_dist_to_start = 360.0 - rel_b
            clamped_rel = delta_theta if ang_dist_to_end <= ang_dist_to_start else 0.0
        else:
            clamped_rel = rel_b

        a_idx = min(n_ang_cells - 1, max(0, int((clamped_rel / delta_theta) * n_ang_cells)))
        r_idx = min(n_rad_cells - 1, max(0, int((r / r_max) * n_rad_cells)))

        # Compute hill/ridge score: elevation + local steepness + trail preference - outside bias
        max_slope = 0.0
        for e in edges:
            nbr = graph.nodes[e.v]
            if e.length_m > 1.0:
                slope = abs(node.elevation_m - nbr.elevation_m) / e.length_m
                if slope > max_slope:
                    max_slope = slope
        trail_bonus = 15.0 if any(e.tier == 1 for e in edges) else 0.0
        outside_bias = max(0.0, out_m - SECTOR_BUFFER_METERS) * 0.03
        hill_score = node.elevation_m + min(30.0, max_slope * 150.0) + trail_bonus - outside_bias

        cells.setdefault((a_idx, r_idx), []).append((hill_score, nid))

    selected: list[int] = []
    seen: set[int] = set()
    # Pick top 2 nodes per cell (with >= 250m spacing inside same cell)
    for cell_key in sorted(cells.keys()):
        items = sorted(cells[cell_key], reverse=True)
        picked_in_cell = 0
        for _score, nid in items:
            if nid in seen:
                continue
            node = graph.nodes[nid]
            too_close = False
            for prev_id in selected:
                prev_node = graph.nodes[prev_id]
                if math.hypot(node.x_m - prev_node.x_m, node.y_m - prev_node.y_m) < 220.0:
                    too_close = True
                    break
            if too_close:
                continue
            selected.append(nid)
            seen.add(nid)
            picked_in_cell += 1
            if picked_in_cell >= 2:
                break

    # Sort overall by elevation descending
    selected.sort(key=lambda nid: graph.nodes[nid].elevation_m, reverse=True)
    return selected[:36]


def _assemble_candidate(
    graph: RoutingGraph,
    sector_ctx: SectorContext,
    start_id: int,
    start_label: str,
    waypoint_ids: list[int],
    legs: list[PathResult],
    target_distance_km: Optional[float],
    candidate_idx: int,
    outside_m_by_node: Optional[dict[int, float]] = None,
) -> RouteCandidate:
    """Build RouteCandidate stats, tier-colored segments, elevation profile, and score."""
    all_edges: list[GraphEdge] = []
    all_nodes: list[int] = [legs[0].nodes[0]]
    for leg in legs:
        all_edges.extend(leg.edges)
        all_nodes.extend(leg.nodes[1:])

    elevations = [graph.nodes[nid].elevation_m for nid in all_nodes]
    total_ascent_m, total_descent_m = calculate_ascent_descent(elevations)

    total_dist_m = sum(e.length_m for e in all_edges)
    total_dist_km = total_dist_m / 1000.0
    ascent_per_km = (total_ascent_m / total_dist_km) if total_dist_km > 0.01 else 0.0

    t1_m = 0.0
    t2_m = 0.0
    t3_m = 0.0
    longest_a_m = 0.0
    cur_a_m = 0.0

    segments: list[RouteSegment] = []
    elev_profile: list[ElevationPoint] = []
    track_points: list[list[float]] = []

    tier_names = {1: "Trail / Footpath", 2: "B-Road / Minor Road", 3: "A-Road Crossing"}

    cum_dist_m = 0.0
    first_node = graph.nodes[all_nodes[0]]
    first_tier: Literal[1, 2, 3] = all_edges[0].tier if all_edges else 1
    elev_profile.append(
        ElevationPoint(
            distance_km=0.0,
            elevation_m=round(first_node.elevation_m, 1),
            lat=first_node.lat,
            lon=first_node.lon,
            tier=first_tier,
        )
    )
    track_points.append([first_node.lat, first_node.lon, round(first_node.elevation_m, 2)])

    cur_seg_tier: Optional[Literal[1, 2, 3]] = None
    cur_seg_highway = ""
    cur_seg_dist = 0.0
    cur_seg_coords: list[list[float]] = []

    for edge in all_edges:
        if edge.tier == 1:
            t1_m += edge.length_m
            cur_a_m = 0.0
        elif edge.tier == 2:
            t2_m += edge.length_m
            cur_a_m = 0.0
        else:
            t3_m += edge.length_m
            cur_a_m += edge.length_m
            if cur_a_m > longest_a_m:
                longest_a_m = cur_a_m

        u_node = graph.nodes[edge.u]
        v_node = graph.nodes[edge.v]
        cum_dist_m += edge.length_m

        elev_profile.append(
            ElevationPoint(
                distance_km=round(cum_dist_m / 1000.0, 4),
                elevation_m=round(v_node.elevation_m, 1),
                lat=v_node.lat,
                lon=v_node.lon,
                tier=edge.tier,
            )
        )
        track_points.append([v_node.lat, v_node.lon, round(v_node.elevation_m, 2)])

        if cur_seg_tier == edge.tier and cur_seg_highway == edge.highway:
            cur_seg_dist += edge.length_m
            cur_seg_coords.append([v_node.lat, v_node.lon])
        else:
            if cur_seg_tier is not None:
                segments.append(
                    RouteSegment(
                        tier=cur_seg_tier,
                        tier_name=tier_names[cur_seg_tier],
                        highway=cur_seg_highway,
                        distance_m=round(cur_seg_dist, 1),
                        coords=cur_seg_coords,
                    )
                )
            cur_seg_tier = edge.tier
            cur_seg_highway = edge.highway
            cur_seg_dist = edge.length_m
            cur_seg_coords = [[u_node.lat, u_node.lon], [v_node.lat, v_node.lon]]

    if cur_seg_tier is not None:
        segments.append(
            RouteSegment(
                tier=cur_seg_tier,
                tier_name=tier_names[cur_seg_tier],
                highway=cur_seg_highway,
                distance_m=round(cur_seg_dist, 1),
                coords=cur_seg_coords,
            )
        )

    trail_pct = round((t1_m / total_dist_m * 100.0) if total_dist_m > 0 else 0.0, 1)
    conn_pct = round((t2_m / total_dist_m * 100.0) if total_dist_m > 0 else 0.0, 1)
    a_pct = round((t3_m / total_dist_m * 100.0) if total_dist_m > 0 else 0.0, 1)

    max_outside_m = 0.0
    outside_dist_m = 0.0
    if outside_m_by_node is not None:
        for nid in all_nodes:
            om = outside_m_by_node.get(nid, 0.0)
            if om > max_outside_m:
                max_outside_m = om
        for edge in all_edges:
            if max(outside_m_by_node.get(edge.u, 0.0), outside_m_by_node.get(edge.v, 0.0)) > SECTOR_BUFFER_METERS:
                outside_dist_m += edge.length_m
    outside_pct = round((outside_dist_m / total_dist_m * 100.0) if total_dist_m > 0 else 0.0, 1)

    # Exact scoring formula:
    # Score = (total_ascent_m * 12) + (ascent_per_km * 25) - road_tier_penalties - target_distance_deviation_penalty - outside_sector_penalty
    excess_a_m = max(0.0, longest_a_m - MAX_CONSECUTIVE_A_ROAD_METERS)
    road_tier_penalties = (
        (t2_m / 1000.0) * 180.0
        + (t3_m / 100.0) * 120.0
        + excess_a_m * 40.0
    )
    outside_sector_penalty = (
        (outside_dist_m / 1000.0) * 120.0
        + (max(0.0, max_outside_m - SECTOR_BUFFER_METERS) / 1000.0) * 250.0
    )

    geom = sector_ctx.geometry
    if target_distance_km is not None:
        dev_km = abs(total_dist_km - target_distance_km)
        # Penalize deviation linearly, plus steeper penalty outside +-20%
        excess_km = max(0.0, dev_km - 0.20 * target_distance_km)
        target_distance_deviation_penalty = dev_km * 350.0 + excess_km * 600.0
    else:
        if geom.auto_distance_min_km <= total_dist_km <= geom.auto_distance_max_km:
            target_distance_deviation_penalty = 0.0
        elif total_dist_km < geom.auto_distance_min_km:
            target_distance_deviation_penalty = (geom.auto_distance_min_km - total_dist_km) * 350.0
        else:
            target_distance_deviation_penalty = (total_dist_km - geom.auto_distance_max_km) * 350.0

    score = (
        (total_ascent_m * 12.0)
        + (ascent_per_km * 25.0)
        - road_tier_penalties
        - target_distance_deviation_penalty
        - outside_sector_penalty
    )

    s_node = graph.nodes[start_id]
    stats = RouteStats(
        chosen_start_lat=s_node.lat,
        chosen_start_lon=s_node.lon,
        chosen_start_label=start_label,
        total_distance_km=round(total_dist_km, 2),
        total_ascent_m=round(total_ascent_m, 1),
        total_descent_m=round(total_descent_m, 1),
        ascent_per_km=round(ascent_per_km, 1),
        trail_pct=trail_pct,
        connector_road_pct=conn_pct,
        a_road_pct=a_pct,
        longest_a_road_segment_m=round(longest_a_m, 1),
        max_outside_sector_m=round(max_outside_m, 1),
        outside_sector_pct=outside_pct,
        score=round(score, 1),
    )

    waypoints = [
        LatLon(lat=graph.nodes[wid].lat, lon=graph.nodes[wid].lon)
        for wid in waypoint_ids
    ]

    return RouteCandidate(
        id=f"route-{candidate_idx}",
        rank=0,
        stats=stats,
        segments=segments,
        elevation_profile=elev_profile,
        waypoints=waypoints,
        track_points=track_points,
    )


async def _run_arc_search(
    graph: RoutingGraph,
    sector_ctx: SectorContext,
    end_node_id: int,
    target_distance_km: Optional[float],
    pass_max_a_road_m: Optional[float],
    outside_m_by_node: dict[int, float],
    progress_cb: Optional[Callable[[int, int, Optional[float], Optional[float]], Awaitable[None]]],
) -> tuple[list[tuple[int, RouteCandidate]], list[LatLon]]:
    """Run one multi-waypoint beam-search pass across arc starts for a given A-road cap."""
    geom = sector_ctx.geometry
    reachable = reachable_component_from_end(graph, end_node_id, max_a_road_m=pass_max_a_road_m)
    candidate_starts = sample_candidate_starts(
        graph, sector_ctx, reachable, end_node_id=end_node_id
    )
    if not candidate_starts:
        return [], []

    hill_waypoints = identify_hill_waypoints(
        graph,
        sector_ctx,
        reachable,
        end_node_id,
        outside_m_by_node=outside_m_by_node,
    )

    if target_distance_km is not None:
        target_m = target_distance_km * 1000.0
    else:
        target_m = 0.5 * (geom.auto_distance_min_km + geom.auto_distance_max_km) * 1000.0
    max_budget_m = max(target_m * 1.35, geom.r_max_m * 1.25)

    end_node = graph.nodes[end_node_id]
    sampled_start_latlons = [
        LatLon(lat=graph.nodes[nid].lat, lon=graph.nodes[nid].lon)
        for nid, _lbl in candidate_starts
    ]

    all_candidates: list[tuple[int, RouteCandidate]] = []
    best_ascent_so_far: Optional[float] = None
    best_dist_so_far: Optional[float] = None
    best_score_so_far = float("-inf")

    wp_max_exp = max(16000, min(60000, len(graph.nodes) * 2))
    close_max_exp = max(25000, min(120000, len(graph.nodes) * 4))

    total_starts = len(candidate_starts)
    for idx, (s_id, s_label) in enumerate(candidate_starts, start=1):
        s_node = graph.nodes[s_id]
        direct_se = math.hypot(end_node.x_m - s_node.x_m, end_node.y_m - s_node.y_m)

        # Beam state: (beam_score, cur_node, wp_ids, legs, used_edges, used_nodes, consec_a, dist_m)
        beam: list[
            tuple[
                float,
                int,
                list[int],
                list[PathResult],
                frozenset[int],
                frozenset[int],
                float,
                float,
            ]
        ] = [(0.0, s_id, [], [], frozenset(), frozenset({s_id}), 0.0, 0.0)]

        best_for_start: Optional[RouteCandidate] = None

        def try_close_to_end(
            cur_id: int,
            wp_ids: list[int],
            legs: list[PathResult],
            used_edges: frozenset[int],
            used_nodes: frozenset[int],
            consec_a: float,
            dist_m: float,
        ) -> None:
            nonlocal best_for_start, best_score_so_far, best_ascent_so_far, best_dist_so_far
            # Try hill-seeking close first; if too long or missing, try direct close
            for hill_mode in (True, False):
                close_leg = constrained_astar(
                    graph,
                    cur_id,
                    end_node_id,
                    initial_consec_a_m=consec_a,
                    max_a_road_m=pass_max_a_road_m,
                    forbidden_edges=used_edges,
                    forbidden_nodes=used_nodes,
                    hill_seeking=hill_mode,
                    max_expansions=close_max_exp,
                    outside_m_by_node=outside_m_by_node,
                )
                if close_leg is None:
                    continue
                total_cand_m = dist_m + close_leg.total_distance_m
                if total_cand_m < 10.0 or total_cand_m > max_budget_m * 1.20:
                    continue
                cand = _assemble_candidate(
                    graph=graph,
                    sector_ctx=sector_ctx,
                    start_id=s_id,
                    start_label=s_label,
                    waypoint_ids=wp_ids,
                    legs=legs + [close_leg],
                    target_distance_km=target_distance_km,
                    candidate_idx=idx,
                    outside_m_by_node=outside_m_by_node,
                )
                if best_for_start is None or cand.stats.score > best_for_start.stats.score:
                    best_for_start = cand
                if cand.stats.score > best_score_so_far:
                    best_score_so_far = cand.stats.score
                    best_ascent_so_far = cand.stats.total_ascent_m
                    best_dist_so_far = cand.stats.total_distance_km

        # Depth 1..4 interior hill waypoints
        for depth in range(1, 5):
            next_beam = []
            for _bscore, cur_id, wp_ids, legs, used_edges, used_nodes, consec_a, dist_m in beam:
                cur_node = graph.nodes[cur_id]
                # Score candidate next waypoints for this partial route
                scored_wps: list[tuple[float, int]] = []
                for wid in hill_waypoints:
                    if wid in used_nodes or wid == end_node_id:
                        continue
                    w_node = graph.nodes[wid]
                    d_cw = math.hypot(w_node.x_m - cur_node.x_m, w_node.y_m - cur_node.y_m)
                    d_we = math.hypot(end_node.x_m - w_node.x_m, end_node.y_m - w_node.y_m)
                    if d_cw < 180.0:
                        continue
                    if dist_m + d_cw + d_we > max_budget_m:
                        continue
                    # Encourage progressing toward E overall while climbing high
                    progress = math.hypot(end_node.x_m - cur_node.x_m, end_node.y_m - cur_node.y_m) - d_we
                    wp_heur = (
                        (w_node.elevation_m - cur_node.elevation_m) * 4.0
                        + w_node.elevation_m * 1.5
                        + progress * 0.08
                        - abs(d_cw - max(400.0, direct_se / 4.0)) * 0.04
                    )
                    scored_wps.append((wp_heur, wid))

                scored_wps.sort(reverse=True)
                for _wh, wid in scored_wps[:6]:
                    leg = constrained_astar(
                        graph,
                        cur_id,
                        wid,
                        initial_consec_a_m=consec_a,
                        max_a_road_m=pass_max_a_road_m,
                        forbidden_edges=used_edges,
                        forbidden_nodes=used_nodes,
                        hill_seeking=True,
                        max_expansions=wp_max_exp,
                        outside_m_by_node=outside_m_by_node,
                    )
                    if leg is None:
                        continue
                    new_dist = dist_m + leg.total_distance_m
                    w_node = graph.nodes[wid]
                    d_we = math.hypot(end_node.x_m - w_node.x_m, end_node.y_m - w_node.y_m)
                    if new_dist + d_we > max_budget_m * 1.15:
                        continue

                    new_edges = used_edges | frozenset(e.edge_id for e in leg.edges)
                    new_nodes = used_nodes | frozenset(leg.nodes)
                    new_wps = wp_ids + [wid]
                    new_legs = legs + [leg]

                    # Compute partial ascent for beam ranking
                    part_nodes = [new_legs[0].nodes[0]]
                    for l_item in new_legs:
                        part_nodes.extend(l_item.nodes[1:])
                    part_asc, _ = calculate_ascent_descent(
                        [graph.nodes[n].elevation_m for n in part_nodes]
                    )
                    beam_score = part_asc * 12.0 - new_dist * 0.05
                    next_beam.append(
                        (
                            beam_score,
                            wid,
                            new_wps,
                            new_legs,
                            new_edges,
                            new_nodes,
                            leg.end_consec_a_road_m,
                            new_dist,
                        )
                    )

                    # Close routes with 2, 3, or 4 waypoints (and 1 if target distance is short)
                    if depth >= 2 or target_m < geom.r_max_m * 1.35:
                        try_close_to_end(
                            wid,
                            new_wps,
                            new_legs,
                            new_edges,
                            new_nodes,
                            leg.end_consec_a_road_m,
                            new_dist,
                        )

            if not next_beam:
                break
            next_beam.sort(key=lambda item: item[0], reverse=True)
            beam = next_beam[:4]

        # Fallback: direct or 1-waypoint if 2+ waypoints didn't yield a closed route
        if best_for_start is None:
            try_close_to_end(s_id, [], [], frozenset(), frozenset({s_id}), 0.0, 0.0)

        if best_for_start is not None:
            all_candidates.append((s_id, best_for_start))

        if progress_cb is not None:
            await progress_cb(idx, total_starts, best_ascent_so_far, best_dist_so_far)

    return all_candidates, sampled_start_latlons


async def solve_sector_routes(
    graph: RoutingGraph,
    sector_ctx: SectorContext,
    target_distance_km: Optional[float] = None,
    max_a_road_m: float = MAX_CONSECUTIVE_A_ROAD_METERS,
    progress_cb: Optional[Callable[[int, int, Optional[float], Optional[float]], Awaitable[None]]] = None,
    warning_cb: Optional[Callable[[str], Awaitable[None]]] = None,
) -> tuple[list[RouteCandidate], list[LatLon], list[str]]:
    """
    Execute the multi-waypoint hill-hunting beam search across sampled start nodes
    along the outer arc and return the winning route + 2-3 diverse alternatives.
    Treats the <= 250m consecutive A-road rule as an ideal: if no route satisfies it,
    falls back to minimizing A-road usage and emits a warning instead of failing.
    """
    geom = sector_ctx.geometry
    end_node_id = find_nearest_node(
        graph, geom.end_point.lat, geom.end_point.lon, prefer_tiers={1, 2}
    )
    if end_node_id is None:
        raise RuntimeError("No routable OSM ways found near End Point E inside the sector.")

    outside_m_by_node: dict[int, float] = {}
    for nid, node in graph.nodes.items():
        if sector_ctx.prepared_buffered_m.covers(Point(node.x_m, node.y_m)):
            outside_m_by_node[nid] = 0.0
        else:
            outside_m_by_node[nid] = sector_ctx.distance_outside_sector_xy(node.x_m, node.y_m)

    warnings: list[str] = []
    all_candidates, sampled_start_latlons = await _run_arc_search(
        graph=graph,
        sector_ctx=sector_ctx,
        end_node_id=end_node_id,
        target_distance_km=target_distance_km,
        pass_max_a_road_m=max_a_road_m,
        outside_m_by_node=outside_m_by_node,
        progress_cb=progress_cb,
    )

    if not all_candidates:
        warn_msg = (
            f"Warning: No valid route could be found satisfying the sector boundary and "
            f"<= {max_a_road_m:.0f}m A-road ideal; minimizing A-road usage instead."
        )
        warnings.append(warn_msg)
        if warning_cb is not None:
            await warning_cb(warn_msg)

        all_candidates, sampled_start_latlons = await _run_arc_search(
            graph=graph,
            sector_ctx=sector_ctx,
            end_node_id=end_node_id,
            target_distance_km=target_distance_km,
            pass_max_a_road_m=None,
            outside_m_by_node=outside_m_by_node,
            progress_cb=progress_cb,
        )

    if not all_candidates:
        raise RuntimeError(
            "No routable path could be found inside the search sector to End Point E."
        )

    # Sort all valid routes by score descending
    all_candidates.sort(key=lambda pair: pair[1].stats.score, reverse=True)

    # Pick winner + up to 3 runner-ups from distinct positions along the arc
    selected_routes: list[RouteCandidate] = []
    selected_starts_xy: list[tuple[float, float]] = []
    min_sep_m = max(350.0, geom.r_max_m * 0.14)

    for s_id, cand in all_candidates:
        s_node = graph.nodes[s_id]
        if not selected_routes:
            cand.rank = 1
            selected_routes.append(cand)
            selected_starts_xy.append((s_node.x_m, s_node.y_m))
            continue

        is_distinct = all(
            math.hypot(s_node.x_m - ox, s_node.y_m - oy) >= min_sep_m
            for ox, oy in selected_starts_xy
        )
        if is_distinct:
            cand.rank = len(selected_routes) + 1
            selected_routes.append(cand)
            selected_starts_xy.append((s_node.x_m, s_node.y_m))
        if len(selected_routes) >= 4:
            break

    # If very narrow sector left < 3 distinct routes, fill remaining slots from distinct start nodes
    if len(selected_routes) < 3:
        used_ids = {r.id for r in selected_routes}
        for _s_id, cand in all_candidates:
            if cand.id not in used_ids:
                cand.rank = len(selected_routes) + 1
                selected_routes.append(cand)
                used_ids.add(cand.id)
                if len(selected_routes) >= 3:
                    break

    return selected_routes, sampled_start_latlons, warnings
