"""Regression tests for narrow-apex sector connectivity widening in the pipeline."""

from io import BytesIO
import numpy as np
from PIL import Image
import pytest

from backend.geometry import geodesic_destination
from backend.models import GeocodedLocation
import backend.pipeline as pipeline_mod


def _make_blank_terrarium_png() -> bytes:
    arr = np.zeros((256, 256, 3), dtype=np.uint8)
    arr[:, :] = [128, 150, 0]
    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_pipeline_widens_buffer_when_narrow_apex_disconnects_end_point(
    tmp_path, monkeypatch
):
    """
    Reproduces a narrow-wedge bottleneck near E where a footway steps ~260m outside
    the unbuffered sector (beyond the 150m buffer) before returning inside to the arc.
    Verifies the pipeline widens the buffer automatically and emits a warning.
    """
    end_lat, end_lon = 52.6109, -0.2684
    s1_lat, s1_lon = geodesic_destination(end_lat, end_lon, 286.0, 2000.0)
    s2_lat, s2_lon = geodesic_destination(end_lat, end_lon, 270.0, 2000.0)

    # Node 1 at E (with local street 1b), Node 2 at r=600m stepped 260m north of the 286 deg ray
    # (outside 150m buffer, inside 350m buffer), Nodes 3, 4 back inside the wedge toward S1/S2.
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
    assert any("widened perimeter buffer" in w for w in result.warnings)
