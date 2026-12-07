"""Unified 6-stage ClimbArc route generation pipeline with real-time progress callbacks."""

from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable, Optional

import httpx

from backend.config import (
    END_POINT_BUFFER_METERS,
    HTTP_USER_AGENT,
    SECTOR_BUFFER_METERS,
)
from backend.elevation import enrich_graph_elevation
from backend.geocoding import geocode_location
from backend.geometry import SectorContext, derive_sector
from backend.models import ProgressEvent, RouteGenerationResult
from backend.osm import RoutingGraph, build_sector_graph, fetch_overpass_data
from backend.routing import (
    find_nearest_node,
    reachable_component_from_end,
    sample_candidate_starts,
    solve_sector_routes,
)

ProgressCallback = Callable[[ProgressEvent], Awaitable[None]]


def parse_distance_input(distance_str: Optional[str]) -> Optional[float]:
    """
    Parse optional distance input such as 'auto', '', '15', '15km', '10mi'.
    Returns target distance in kilometers, or None for Auto.
    """
    if distance_str is None:
        return None
    cleaned = distance_str.strip().lower()
    if not cleaned or cleaned == "auto":
        return None
    if cleaned.endswith("mi") or cleaned.endswith("miles"):
        num = cleaned.replace("miles", "").replace("mi", "").strip()
        return round(float(num) * 1.609344, 3)
    if cleaned.endswith("km"):
        num = cleaned.replace("km", "").strip()
        return round(float(num), 3)
    return round(float(cleaned), 3)


async def run_route_pipeline(
    end_query: str,
    start1_query: str,
    start2_query: str,
    target_distance_km: Optional[float] = None,
    on_progress: Optional[ProgressCallback] = None,
) -> RouteGenerationResult:
    """Execute all 6 stages of ClimbArc route generation and emit structured progress events."""
    t0 = time.perf_counter()

    async def emit(
        stage: int,
        stage_name: str,
        percent: float,
        message: str,
        best_ascent_m: Optional[float] = None,
        best_distance_km: Optional[float] = None,
        level: str = "info",
    ) -> None:
        if on_progress is not None:
            await on_progress(
                ProgressEvent(
                    stage=stage,
                    stage_name=stage_name,
                    percent=round(percent, 1),
                    message=message,
                    level=level,  # type: ignore[arg-type]
                    elapsed_s=round(time.perf_counter() - t0, 2),
                    best_ascent_m=best_ascent_m,
                    best_distance_km=best_distance_km,
                )
            )

    async with httpx.AsyncClient(
        timeout=65.0, headers={"User-Agent": HTTP_USER_AGENT}
    ) as client:
        # Stage 1: Geocoding & Sector Geometry (5%)
        await emit(
            1,
            "Geocoding & Sector Geometry",
            2.0,
            "Resolving End Point (E) and Start Points (S1, S2)...",
        )
        end_loc, s1_loc, s2_loc = await asyncio.gather(
            geocode_location(end_query, client=client),
            geocode_location(start1_query, client=client),
            geocode_location(start2_query, client=client),
        )
        sector_ctx = derive_sector(
            end_loc, s1_loc, s2_loc, target_distance_km=target_distance_km
        )
        g = sector_ctx.geometry
        await emit(
            1,
            "Geocoding & Sector Geometry",
            5.0,
            (
                f"Sector derived: R_min={g.r_min_m / 1000:.2f} km, "
                f"R_max={g.r_max_m / 1000:.2f} km, sweep={g.delta_theta_deg:.1f}°, "
                f"arc intersection=({g.arc_ray_intersection.lat:.5f}, {g.arc_ray_intersection.lon:.5f})"
            ),
        )

        # Stage 2: OSM Map Data (20%)
        await emit(
            2,
            "OSM Map Data",
            10.0,
            "Querying OpenStreetMap Overpass API (or checking local disk cache)...",
        )
        overpass_data, cache_hit = await fetch_overpass_data(g.bbox, client=client)
        src_note = "local disk cache hit" if cache_hit else "Overpass API download"
        await emit(
            2,
            "OSM Map Data",
            20.0,
            f"OSM ways fetched ({src_note}): {len(overpass_data.get('elements', []))} elements",
        )

        # Build initial sector graph and verify E connects to outer-arc start candidates
        await emit(
            3,
            "Elevation Tiles",
            23.0,
            "Building sector routing graph and verifying connectivity...",
        )

        def _is_connected(g: RoutingGraph, ctx: SectorContext) -> bool:
            eid = find_nearest_node(
                g, ctx.end_lat, ctx.end_lon, prefer_tiers={1, 2}
            )
            if eid is None:
                return False
            en = g.nodes[eid]
            if (en.x_m ** 2 + en.y_m ** 2) ** 0.5 > 500.0:
                return False
            comp = reachable_component_from_end(g, eid, max_a_road_m=None)
            starts = sample_candidate_starts(g, ctx, comp, end_node_id=eid)
            return len(starts) > 0

        connectivity_warnings: list[str] = []
        graph = build_sector_graph(overpass_data, sector_ctx)
        if not _is_connected(graph, sector_ctx):
            nominal_polygon = sector_ctx.geometry.sector_polygon
            for sb, eb in ((350.0, 450.0), (600.0, 750.0), (1200.0, 1200.0), (2000.0, 2000.0)):
                wide_ctx = derive_sector(
                    end_loc,
                    s1_loc,
                    s2_loc,
                    target_distance_km=target_distance_km,
                    sector_buffer_m=sb,
                    end_buffer_m=eb,
                )
                wide_ctx.geometry.sector_polygon = nominal_polygon
                wide_graph = build_sector_graph(overpass_data, wide_ctx)
                if not _is_connected(wide_graph, wide_ctx) and sb >= 1200.0:
                    # Fetch wider Overpass bbox only if local bbox lacked perimeter connectors
                    overpass_data, _ = await fetch_overpass_data(wide_ctx.geometry.bbox, client=client)
                    wide_graph = build_sector_graph(overpass_data, wide_ctx)
                if _is_connected(wide_graph, wide_ctx):
                    sector_ctx = wide_ctx
                    graph = wide_graph
                    warn_msg = (
                        f"Warning: Strict {SECTOR_BUFFER_METERS:.0f}m sector buffer was disconnected near "
                        f"End Point E (narrow apex or crossing bottleneck); widened perimeter buffer to "
                        f"{sb:.0f}m to restore trail connectivity."
                    )
                    connectivity_warnings.append(warn_msg)
                    await emit(3, "Elevation Tiles", 24.0, warn_msg, level="warning")
                    break

        if not graph.nodes:
            raise RuntimeError(
                "No routable trails or roads found inside the derived search sector."
            )

        await emit(
            3,
            "Elevation Tiles",
            25.0,
            "Indexing sector nodes and scheduling AWS Terrarium zoom-14 DEM tiles...",
        )

        # Stage 3: Elevation Tiles (25% -> 45%)
        last_reported = 0

        async def on_tile_progress(done: int, total: int, cached: int) -> None:
            nonlocal last_reported
            if done == total or done - last_reported >= max(1, total // 10):
                last_reported = done
                pct = 25.0 + (done / max(1, total)) * 20.0
                await emit(
                    3,
                    "Elevation Tiles",
                    pct,
                    f"Decoding DEM tiles: {done}/{total} ({cached} cached)...",
                )

        total_tiles, cached_tiles = await enrich_graph_elevation(
            graph, progress_cb=on_tile_progress, client=client
        )
        await emit(
            3,
            "Elevation Tiles",
            45.0,
            f"DEM elevation enriched across {len(graph.nodes):,} nodes ({total_tiles} tiles, {cached_tiles} cached).",
        )

        # Stage 4: Routing Graph (60%)
        await emit(
            4,
            "Routing Graph",
            60.0,
            (
                f"Active sector graph ready: {len(graph.nodes):,} nodes, "
                f"{graph.edge_count:,} edges (private/motorways excluded, <=250m A-road cap indexed)."
            ),
        )

        # Stage 5: Sector Route Search (65% -> 99%)
        await emit(
            5,
            "Sector Route Search",
            65.0,
            "Sampling arc start candidates and interior ridge waypoints...",
        )

        async def on_search_progress(
            idx: int,
            total: int,
            best_asc: Optional[float],
            best_dist: Optional[float],
        ) -> None:
            pct = 65.0 + (idx / max(1, total)) * 34.0
            if best_asc is not None and best_dist is not None:
                msg = (
                    f"Evaluating start candidate {idx}/{total} along outer arc — "
                    f"Best climb found: {best_asc:.0f}m over {best_dist:.1f} km"
                )
            else:
                msg = f"Evaluating start candidate {idx}/{total} along outer arc..."
            await emit(
                5,
                "Sector Route Search",
                min(99.0, pct),
                msg,
                best_ascent_m=best_asc,
                best_distance_km=best_dist,
            )
            await asyncio.sleep(0)

        async def on_warning(warn_msg: str) -> None:
            await emit(
                5,
                "Sector Route Search",
                65.0,
                warn_msg,
                level="warning",
            )

        routes, sampled_starts, solver_warnings = await solve_sector_routes(
            graph=graph,
            sector_ctx=sector_ctx,
            target_distance_km=target_distance_km,
            progress_cb=on_search_progress,
            warning_cb=on_warning,
        )
        all_warnings = connectivity_warnings + solver_warnings

        best = routes[0]
        # Stage 6: Finalization (100%)
        await emit(
            6,
            "Finalization",
            100.0,
            (
                f"Complete! Best route: {best.stats.total_ascent_m:.0f}m climb over "
                f"{best.stats.total_distance_km:.2f} km ({len(routes)} options ready)."
            ),
            best_ascent_m=best.stats.total_ascent_m,
            best_distance_km=best.stats.total_distance_km,
        )

        return RouteGenerationResult(
            sector=sector_ctx.geometry,
            sampled_starts=sampled_starts,
            routes=routes,
            warnings=all_warnings,
            graph_nodes_count=len(graph.nodes),
            graph_edges_count=graph.edge_count,
            tiles_total=total_tiles,
            tiles_cached=cached_tiles,
        )
