"""Polar search sector derivation, geodesic math, and metric buffering."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional

from pyproj import CRS, Geod, Transformer
from shapely.geometry import LineString, Point, Polygon
from shapely.prepared import prep

from backend.config import (
    AUTO_DISTANCE_MAX_MULT,
    AUTO_DISTANCE_MIN_MULT,
    END_POINT_BUFFER_METERS,
    MAX_OUTSIDE_SECTOR_METERS,
    SECTOR_BUFFER_METERS,
)
from backend.models import GeocodedLocation, LatLon, SectorGeometry

_GEOD = Geod(ellps="WGS84")


@dataclass
class SectorContext:
    """Fast local-projection geometry helper for point-in-sector and polar queries."""

    geometry: SectorGeometry
    to_local: Transformer
    to_wgs84: Transformer
    sector_poly_m: Polygon | LineString
    buffered_poly_m: Polygon
    prepared_buffered_m: object
    relaxed_poly_m: Polygon
    prepared_relaxed_m: object
    end_lat: float
    end_lon: float

    def latlon_to_xy(self, lat: float, lon: float) -> tuple[float, float]:
        x, y = self.to_local.transform(lon, lat)
        return float(x), float(y)

    def contains_latlon(self, lat: float, lon: float) -> bool:
        x, y = self.to_local.transform(lon, lat)
        return bool(self.prepared_buffered_m.covers(Point(x, y)))

    def contains_relaxed_latlon(self, lat: float, lon: float) -> bool:
        x, y = self.to_local.transform(lon, lat)
        return bool(self.prepared_relaxed_m.covers(Point(x, y)))

    def distance_outside_sector_xy(self, x_m: float, y_m: float) -> float:
        """Metric distance (m) outside the unbuffered sector polygon (0.0 if inside)."""
        return float(self.sector_poly_m.distance(Point(x_m, y_m)))

    def polar_from_xy(self, x: float, y: float) -> tuple[float, float]:
        """Return (radius_m, compass_bearing_deg) from origin E=(0,0) in local AEQD."""
        r = math.hypot(x, y)
        # Compass bearing: 0=North (+y), 90=East (+x)
        bearing = math.degrees(math.atan2(x, y)) % 360.0
        return r, bearing


def geodesic_distance_and_bearing(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> tuple[float, float]:
    """Compute WGS84 geodesic distance (meters) and initial forward bearing (deg in [0, 360))."""
    if abs(lat1 - lat2) < 1e-12 and abs(lon1 - lon2) < 1e-12:
        return 0.0, 0.0
    az12, _az21, dist = _GEOD.inv(lon1, lat1, lon2, lat2)
    return float(dist), float(az12 % 360.0)


def geodesic_destination(
    lat: float, lon: float, bearing_deg: float, distance_m: float
) -> tuple[float, float]:
    """Compute WGS84 destination (lat, lon) from origin, compass bearing, and distance (m)."""
    if distance_m <= 0.0:
        return lat, lon
    lon2, lat2, _back_az = _GEOD.fwd(lon, lat, bearing_deg, distance_m)
    return float(lat2), float(lon2)


def shortest_angular_sweep(
    theta1_deg: float, theta2_deg: float
) -> tuple[float, float, float]:
    """
    Compute the shortest clockwise angular sweep delta_theta in [0, 180] degrees
    between two compass bearings, handling 0/360 degree wrap-around.

    Returns (theta_start_deg, theta_end_deg, delta_theta_deg) where sweeping
    clockwise from theta_start_deg by delta_theta_deg arrives at theta_end_deg.
    """
    t1 = theta1_deg % 360.0
    t2 = theta2_deg % 360.0
    diff = (t2 - t1) % 360.0
    if diff <= 180.0:
        return t1, t2, diff
    return t2, t1, 360.0 - diff


def is_bearing_in_sweep(
    bearing_deg: float,
    theta_start_deg: float,
    delta_theta_deg: float,
    tolerance_deg: float = 0.0,
) -> bool:
    """Check whether bearing_deg lies within [theta_start - tol, theta_start + delta + tol] mod 360."""
    rel = (bearing_deg - theta_start_deg + tolerance_deg) % 360.0
    return rel <= (delta_theta_deg + 2.0 * tolerance_deg + 1e-9)


def derive_sector(
    end_point: GeocodedLocation,
    start1: GeocodedLocation,
    start2: GeocodedLocation,
    target_distance_km: Optional[float] = None,
    sector_buffer_m: float = SECTOR_BUFFER_METERS,
    end_buffer_m: float = END_POINT_BUFFER_METERS,
    max_outside_m: float = MAX_OUTSIDE_SECTOR_METERS,
) -> SectorContext:
    """
    Derive the polar Search Sector Polygon centered at End Point E from S1 and S2,
    project the closer start's ray out to R_max, and apply metric perimeter buffers.
    """
    r1_m, theta1_deg = geodesic_distance_and_bearing(
        end_point.lat, end_point.lon, start1.lat, start1.lon
    )
    r2_m, theta2_deg = geodesic_distance_and_bearing(
        end_point.lat, end_point.lon, start2.lat, start2.lon
    )

    if r1_m < 10.0 or r2_m < 10.0:
        raise ValueError("Start points S1 and S2 must be distinct from End Point E (>= 10m away).")

    r_max_m = max(r1_m, r2_m)
    r_min_m = min(r1_m, r2_m)

    if r1_m <= r2_m:
        closer_label = "S1"
        theta_closer = theta1_deg
    else:
        closer_label = "S2"
        theta_closer = theta2_deg

    theta_start_deg, theta_end_deg, delta_theta_deg = shortest_angular_sweep(
        theta1_deg, theta2_deg
    )

    # Project ray from E along closer start's bearing out to R_max
    int_lat, int_lon = geodesic_destination(
        end_point.lat, end_point.lon, theta_closer, r_max_m
    )

    # Sample outer arc points along R_max from theta_start_deg to theta_start_deg + delta_theta_deg
    n_arc_steps = max(48, int(math.ceil(delta_theta_deg)) + 1)
    arc_latlon: list[tuple[float, float]] = []
    for i in range(n_arc_steps + 1):
        frac = i / n_arc_steps
        b = (theta_start_deg + frac * delta_theta_deg) % 360.0
        alat, alon = geodesic_destination(end_point.lat, end_point.lon, b, r_max_m)
        arc_latlon.append((alat, alon))

    # Local Azimuthal Equidistant projection centered at E for exact metric buffering
    aeqd_crs = CRS.from_proj4(
        f"+proj=aeqd +lat_0={end_point.lat} +lon_0={end_point.lon} +datum=WGS84 +units=m +no_defs"
    )
    wgs84_crs = CRS.from_epsg(4326)
    to_local = Transformer.from_crs(wgs84_crs, aeqd_crs, always_xy=True)
    to_wgs84 = Transformer.from_crs(aeqd_crs, wgs84_crs, always_xy=True)

    arc_xy = [to_local.transform(alon, alat) for alat, alon in arc_latlon]
    origin_xy = (0.0, 0.0)

    if delta_theta_deg < 0.1:
        # Degenerate collinear case: treat as ray segment from E to R_max
        sector_poly_m: Polygon | LineString = LineString([origin_xy, arc_xy[-1]])
        sector_latlon = [[end_point.lat, end_point.lon], [arc_latlon[-1][0], arc_latlon[-1][1]]]
    else:
        ring_xy = [origin_xy] + arc_xy + [origin_xy]
        sector_poly_m = Polygon(ring_xy)
        if not sector_poly_m.is_valid:
            sector_poly_m = sector_poly_m.buffer(0)
        sector_latlon = (
            [[end_point.lat, end_point.lon]]
            + [[alat, alon] for alat, alon in arc_latlon]
            + [[end_point.lat, end_point.lon]]
        )

    buffered_sector_m = sector_poly_m.buffer(sector_buffer_m, quad_segs=16)
    end_circle_m = Point(0.0, 0.0).buffer(end_buffer_m, quad_segs=16)
    buffered_poly_m = buffered_sector_m.union(end_circle_m)

    relaxed_eff = max(sector_buffer_m, max_outside_m)
    relaxed_poly_m = sector_poly_m.buffer(relaxed_eff, quad_segs=16).union(
        Point(0.0, 0.0).buffer(max(end_buffer_m, relaxed_eff), quad_segs=16)
    )

    def _ring_to_latlon_and_bbox(poly: Polygon) -> tuple[list[list[float]], tuple[float, float, float, float]]:
        pts: list[list[float]] = []
        mn_lat, mn_lon = 90.0, 180.0
        mx_lat, mx_lon = -90.0, -180.0
        for bx, by in poly.exterior.coords:
            blon, blat = to_wgs84.transform(bx, by)
            pts.append([float(blat), float(blon)])
            if blat < mn_lat:
                mn_lat = float(blat)
            if blat > mx_lat:
                mx_lat = float(blat)
            if blon < mn_lon:
                mn_lon = float(blon)
            if blon > mx_lon:
                mx_lon = float(blon)
        return pts, (mn_lat, mn_lon, mx_lat, mx_lon)

    buffered_latlon, nominal_bbox = _ring_to_latlon_and_bbox(buffered_poly_m)
    relaxed_latlon, relaxed_bbox = _ring_to_latlon_and_bbox(relaxed_poly_m)

    r_max_km = r_max_m / 1000.0
    auto_min_km = round(r_max_km * AUTO_DISTANCE_MIN_MULT, 2)
    auto_max_km = round(r_max_km * AUTO_DISTANCE_MAX_MULT, 2)

    geometry = SectorGeometry(
        end_point=end_point,
        start1=start1,
        start2=start2,
        r1_m=round(r1_m, 2),
        theta1_deg=round(theta1_deg, 2),
        r2_m=round(r2_m, 2),
        theta2_deg=round(theta2_deg, 2),
        r_min_m=round(r_min_m, 2),
        r_max_m=round(r_max_m, 2),
        theta_start_deg=round(theta_start_deg, 2),
        theta_end_deg=round(theta_end_deg, 2),
        delta_theta_deg=round(delta_theta_deg, 2),
        arc_ray_intersection=LatLon(lat=int_lat, lon=int_lon),
        closer_start_label=closer_label,
        sector_polygon=sector_latlon,
        buffered_polygon=buffered_latlon,
        relaxed_polygon=relaxed_latlon,
        bbox=nominal_bbox,
        relaxed_bbox=relaxed_bbox,
        auto_distance_min_km=auto_min_km,
        auto_distance_max_km=auto_max_km,
        target_distance_km=target_distance_km,
    )

    return SectorContext(
        geometry=geometry,
        to_local=to_local,
        to_wgs84=to_wgs84,
        sector_poly_m=sector_poly_m,
        buffered_poly_m=buffered_poly_m,
        prepared_buffered_m=prep(buffered_poly_m),
        relaxed_poly_m=relaxed_poly_m,
        prepared_relaxed_m=prep(relaxed_poly_m),
        end_lat=end_point.lat,
        end_lon=end_point.lon,
    )
