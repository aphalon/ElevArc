"""AWS Terrain Tiles (Terrarium PNG) elevation fetching, decoding, and deadband ascent."""

from __future__ import annotations

import asyncio
from io import BytesIO
import math
from pathlib import Path
from typing import Awaitable, Callable, Optional

import httpx
import numpy as np
from PIL import Image

from backend.config import (
    ELEVATION_DEADBAND_METERS,
    HTTP_USER_AGENT,
    TERRARIUM_CACHE_DIR,
    TERRARIUM_TILE_URL,
    TERRARIUM_ZOOM,
)
from backend.osm import RoutingGraph


def decode_terrarium_rgb(r: float | np.ndarray, g: float | np.ndarray, b: float | np.ndarray) -> float | np.ndarray:
    """Decode Terrarium RGB values into elevation in meters: (R*256 + G + B/256) - 32768."""
    return (r * 256.0 + g + b / 256.0) - 32768.0


def latlon_to_tile_xy(lat: float, lon: float, zoom: int = TERRARIUM_ZOOM) -> tuple[int, int, float, float]:
    """
    Convert WGS84 (lat, lon) to Web Mercator slippy tile indices (xtile, ytile)
    and fractional pixel coordinates (px, py) within the 256x256 tile.
    """
    lat_rad = math.radians(max(-85.05112878, min(85.05112878, lat)))
    n = 1 << zoom
    x_float = (lon + 180.0) / 360.0 * n
    y_float = (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n

    xtile = int(math.floor(x_float))
    ytile = int(math.floor(y_float))
    xtile = max(0, min(n - 1, xtile))
    ytile = max(0, min(n - 1, ytile))

    px = (x_float - xtile) * 256.0
    py = (y_float - ytile) * 256.0
    return xtile, ytile, px, py


def decode_terrarium_png_bytes(png_bytes: bytes) -> np.ndarray:
    """Decode a 256x256 Terrarium PNG into a float32 2D array of elevations (meters)."""
    with Image.open(BytesIO(png_bytes)) as img:
        rgb = np.asarray(img.convert("RGB"), dtype=np.float32)
    return decode_terrarium_rgb(rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2])


def sample_tile_bilinear(elev_grid: np.ndarray, px: float, py: float) -> float:
    """Bilinearly sample elevation from a 256x256 decoded elevation grid."""
    h, w = elev_grid.shape
    x = max(0.0, min(w - 1.0001, px))
    y = max(0.0, min(h - 1.0001, py))
    x0 = int(math.floor(x))
    y0 = int(math.floor(y))
    x1 = min(w - 1, x0 + 1)
    y1 = min(h - 1, y0 + 1)
    dx = x - x0
    dy = y - y0

    v00 = float(elev_grid[y0, x0])
    v10 = float(elev_grid[y0, x1])
    v01 = float(elev_grid[y1, x0])
    v11 = float(elev_grid[y1, x1])

    v0 = v00 * (1.0 - dx) + v10 * dx
    v1 = v01 * (1.0 - dx) + v11 * dx
    return v0 * (1.0 - dy) + v1 * dy


async def enrich_graph_elevation(
    graph: RoutingGraph,
    zoom: int = TERRARIUM_ZOOM,
    cache_dir: Path = TERRARIUM_CACHE_DIR,
    progress_cb: Optional[Callable[[int, int, int], Awaitable[None]]] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[int, int]:
    """
    Download/load cached AWS Terrarium tiles at zoom 14 for all graph nodes and
    populate node.elevation_m. Calls progress_cb(done, total, cached_count).
    Returns (total_tiles, cached_tiles).
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    if not graph.nodes:
        return 0, 0

    # Group nodes by required (x, y) tile
    tile_nodes: dict[tuple[int, int], list[tuple[int, float, float]]] = {}
    for nid, node in graph.nodes.items():
        tx, ty, px, py = latlon_to_tile_xy(node.lat, node.lon, zoom=zoom)
        tile_nodes.setdefault((tx, ty), []).append((nid, px, py))

    tiles = sorted(tile_nodes.keys())
    total_tiles = len(tiles)
    cached_count = 0
    done_count = 0

    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(
            timeout=30.0, headers={"User-Agent": HTTP_USER_AGENT}
        )

    sem = asyncio.Semaphore(8)

    async def load_and_apply(tile_xy: tuple[int, int]) -> None:
        nonlocal cached_count, done_count
        tx, ty = tile_xy
        tile_path = cache_dir / f"{zoom}_{tx}_{ty}.png"
        if tile_path.exists():
            png_bytes = tile_path.read_bytes()
            cached_count += 1
        else:
            url = TERRARIUM_TILE_URL.format(z=zoom, x=tx, y=ty)
            async with sem:
                resp = await client.get(url)
                resp.raise_for_status()
                png_bytes = resp.content
            tile_path.write_bytes(png_bytes)

        elev_grid = decode_terrarium_png_bytes(png_bytes)
        for nid, px, py in tile_nodes[tile_xy]:
            graph.nodes[nid].elevation_m = sample_tile_bilinear(elev_grid, px, py)

        done_count += 1
        if progress_cb is not None:
            await progress_cb(done_count, total_tiles, cached_count)

    try:
        await asyncio.gather(*(load_and_apply(t) for t in tiles))
    finally:
        if own_client:
            await client.aclose()

    return total_tiles, cached_count


def calculate_ascent_descent(
    elevations: list[float], deadband_m: float = ELEVATION_DEADBAND_METERS
) -> tuple[float, float]:
    """
    Calculate cumulative ascent and descent (meters) using a hysteresis deadband
    filter (default 1.5m) so DEM pixel noise does not inflate climb totals.
    """
    if len(elevations) < 2:
        return 0.0, 0.0

    ascent = 0.0
    descent = 0.0
    ref = elevations[0]

    for ele in elevations[1:]:
        diff = ele - ref
        if diff >= deadband_m:
            ascent += diff
            ref = ele
        elif diff <= -deadband_m:
            descent += -diff
            ref = ele

    return round(ascent, 1), round(descent, 1)
