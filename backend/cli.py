"""Command-line entry point for ClimbArc (`python -m backend.cli`)."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys

from backend.gpx import build_gpx_xml
from backend.models import ProgressEvent
from backend.pipeline import parse_distance_input, run_route_pipeline


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.cli",
        description="ClimbArc — Elevation-maximizing trail running route generator.",
    )
    parser.add_argument("--end", required=True, help="End point E (UK postcode, 'lat,lon', or place name)")
    parser.add_argument("--start1", required=True, help="Start point S1 (UK postcode, 'lat,lon', or place name)")
    parser.add_argument("--start2", required=True, help="Start point S2 (UK postcode, 'lat,lon', or place name)")
    parser.add_argument(
        "--distance",
        default="auto",
        help="Optional target distance (e.g. '15km', '10mi', or 'auto')",
    )
    parser.add_argument(
        "--output",
        default="route.gpx",
        help="Output GPX file path (default: route.gpx)",
    )
    return parser


async def _run_cli(args: argparse.Namespace) -> int:
    target_km = parse_distance_input(args.distance)

    async def on_progress(ev: ProgressEvent) -> None:
        bar_len = 24
        filled = int(round((ev.percent / 100.0) * bar_len))
        bar = "#" * filled + "-" * (bar_len - filled)
        print(
            f"[{ev.elapsed_s:5.1f}s] [{bar}] {ev.percent:5.1f}% | Stage {ev.stage}/6 ({ev.stage_name}): {ev.message}",
            flush=True,
        )

    result = await run_route_pipeline(
        end_query=args.end,
        start1_query=args.start1,
        start2_query=args.start2,
        target_distance_km=target_km,
        on_progress=on_progress,
    )

    best = result.routes[0]
    s = best.stats
    if result.warnings:
        print("", flush=True)
        for w in result.warnings:
            print(f"[WARNING] {w}", file=sys.stderr, flush=True)
    print("\n=== ClimbArc Best Route Summary ===", flush=True)
    print(f"Chosen Start     : {s.chosen_start_label} ({s.chosen_start_lat:.5f}, {s.chosen_start_lon:.5f})")
    print(f"Total Distance   : {s.total_distance_km:.2f} km")
    print(f"Total Ascent     : {s.total_ascent_m:.1f} m")
    print(f"Total Descent    : {s.total_descent_m:.1f} m")
    print(f"Ascent per km    : {s.ascent_per_km:.1f} m/km")
    print(f"Trail %          : {s.trail_pct:.1f}%")
    print(f"B/Minor Road %   : {s.connector_road_pct:.1f}%")
    print(f"A-Road %         : {s.a_road_pct:.1f}% (Max consecutive: {s.longest_a_road_segment_m:.1f} m)")
    print(f"Outside Sector   : max {s.max_outside_sector_m:.0f} m ({s.outside_sector_pct:.1f}% of route)")
    print(f"Score            : {s.score:.1f}")

    if len(result.routes) > 1:
        print("\n=== Runner-Up Alternatives ===", flush=True)
        for alt in result.routes[1:]:
            as_ = alt.stats
            print(
                f"  #{alt.rank} [{as_.chosen_start_label}]: "
                f"{as_.total_ascent_m:.0f}m climb, {as_.total_distance_km:.2f} km, "
                f"{as_.trail_pct:.0f}% trails, score={as_.score:.1f}"
            )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    gpx_xml = build_gpx_xml(
        best.track_points,
        route_name=f"ClimbArc {s.chosen_start_label} to {result.sector.end_point.label}",
    )
    out_path.write_text(gpx_xml, encoding="utf-8")
    print(f"\nExported GPX to: {out_path.resolve()}", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_run_cli(args))
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
