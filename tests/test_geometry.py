"""Tests for polar sector geometry, wrap-around bearings, and arc-ray intersection."""

import math
import pytest

from backend.geometry import (
    derive_sector,
    geodesic_destination,
    geodesic_distance_and_bearing,
    is_bearing_in_sweep,
    shortest_angular_sweep,
)
from backend.models import GeocodedLocation


def _loc(label: str, lat: float, lon: float) -> GeocodedLocation:
    return GeocodedLocation(query=label, lat=lat, lon=lon, label=label, source="coordinates")


def test_shortest_angular_sweep_wraparound():
    # Across 0 / 360 North
    start, end, delta = shortest_angular_sweep(350.0, 20.0)
    assert start == pytest.approx(350.0)
    assert end == pytest.approx(20.0)
    assert delta == pytest.approx(30.0)

    # Reversed order should still produce the shortest 30 deg sweep from 350 -> 20
    start2, end2, delta2 = shortest_angular_sweep(20.0, 350.0)
    assert start2 == pytest.approx(350.0)
    assert end2 == pytest.approx(20.0)
    assert delta2 == pytest.approx(30.0)

    # Wide 175 deg sweep crossing 0
    start3, end3, delta3 = shortest_angular_sweep(275.0, 90.0)
    assert start3 == pytest.approx(275.0)
    assert end3 == pytest.approx(90.0)
    assert delta3 == pytest.approx(175.0)


def test_is_bearing_in_sweep_wraparound():
    assert is_bearing_in_sweep(0.0, 350.0, 30.0)
    assert is_bearing_in_sweep(359.5, 350.0, 30.0)
    assert is_bearing_in_sweep(15.0, 350.0, 30.0)
    assert not is_bearing_in_sweep(180.0, 350.0, 30.0)
    assert not is_bearing_in_sweep(340.0, 350.0, 30.0)


def test_derive_sector_arc_ray_intersection_and_buffers():
    end = _loc("E", 53.3500, -1.7500)
    # Place S1 at 3 km at bearing 350 deg (closer), S2 at 6 km at bearing 25 deg (further)
    s1_lat, s1_lon = geodesic_destination(end.lat, end.lon, 350.0, 3000.0)
    s2_lat, s2_lon = geodesic_destination(end.lat, end.lon, 25.0, 6000.0)
    s1 = _loc("S1", s1_lat, s1_lon)
    s2 = _loc("S2", s2_lat, s2_lon)

    ctx = derive_sector(end, s1, s2)
    g = ctx.geometry

    assert g.closer_start_label == "S1"
    assert g.r_min_m == pytest.approx(3000.0, abs=2.0)
    assert g.r_max_m == pytest.approx(6000.0, abs=2.0)
    assert g.delta_theta_deg == pytest.approx(35.0, abs=0.3)

    # Arc-ray intersection should be at R_max (6000m) along S1's bearing (~350 deg)
    int_dist, int_bearing = geodesic_distance_and_bearing(
        end.lat, end.lon, g.arc_ray_intersection.lat, g.arc_ray_intersection.lon
    )
    assert int_dist == pytest.approx(6000.0, abs=3.0)
    assert int_bearing == pytest.approx(g.theta1_deg, abs=0.2)

    # Auto distance range = 1.35x - 1.80x R_max (6 km -> 8.1 - 10.8 km)
    assert g.auto_distance_min_km == pytest.approx(8.1, abs=0.05)
    assert g.auto_distance_max_km == pytest.approx(10.8, abs=0.05)

    # Point 200m behind E (at bearing 180) is inside the 250m E buffer
    near_e_lat, near_e_lon = geodesic_destination(end.lat, end.lon, 180.0, 200.0)
    assert ctx.contains_latlon(near_e_lat, near_e_lon)

    # Point 400m behind E (outside 250m buffer) is NOT inside sector
    far_behind_lat, far_behind_lon = geodesic_destination(end.lat, end.lon, 180.0, 400.0)
    assert not ctx.contains_latlon(far_behind_lat, far_behind_lon)

    # Point 100m outside the outer arc (6100m along bearing 5 deg) is inside the 150m buffer
    buf_arc_lat, buf_arc_lon = geodesic_destination(end.lat, end.lon, 5.0, 6100.0)
    assert ctx.contains_latlon(buf_arc_lat, buf_arc_lon)

    # Point 500m outside the outer arc (6500m) is outside the buffered sector
    out_arc_lat, out_arc_lon = geodesic_destination(end.lat, end.lon, 5.0, 6500.0)
    assert not ctx.contains_latlon(out_arc_lat, out_arc_lon)
