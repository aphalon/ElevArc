"""Tests for GPX generation with elevation tags and API/CLI helpers."""

from fastapi.testclient import TestClient
import gpxpy
import pytest
import re

from backend.gpx import build_gpx_xml
from backend.main import app
from backend.pipeline import parse_distance_input


def test_build_gpx_xml_contains_valid_trackpoints_with_elevation():
    pts = [
        [53.3500, -1.7500, 185.4],
        [53.3550, -1.7600, 260.8],
        [53.3600, -1.7700, 412.2],
    ]
    xml_str = build_gpx_xml(pts, route_name="Peak Test")

    assert "<ele>185.4</ele>" in xml_str
    assert "<ele>260.8</ele>" in xml_str
    assert "<ele>412.2</ele>" in xml_str

    parsed = gpxpy.parse(xml_str)
    assert parsed.name == "Peak Test"
    assert len(parsed.tracks) == 1
    assert len(parsed.tracks[0].segments) == 1
    tp = parsed.tracks[0].segments[0].points
    assert len(tp) == 3
    assert tp[0].latitude == pytest.approx(53.3500)
    assert tp[1].longitude == pytest.approx(-1.7600)
    assert tp[2].elevation == pytest.approx(412.2)


def test_parse_distance_input():
    assert parse_distance_input(None) is None
    assert parse_distance_input("auto") is None
    assert parse_distance_input("15km") == pytest.approx(15.0)
    assert parse_distance_input("10mi") == pytest.approx(16.093, abs=0.002)
    assert parse_distance_input("12.5") == pytest.approx(12.5)


def test_fastapi_health_and_export_gpx():
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    home = client.get("/")
    assert home.status_code == 200
    assert "ElevArc" in home.text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    css_resp = client.get("/static/styles.css")
    assert css_resp.status_code == 200

    gpx_resp = client.post(
        "/api/export-gpx",
        json={
            "name": "Test Export",
            "track_points": [[53.35, -1.75, 210.5], [53.36, -1.76, 320.0]],
        },
    )
    assert gpx_resp.status_code == 200
    assert "application/gpx+xml" in gpx_resp.headers["content-type"]
    assert re.fullmatch(
        r'attachment; filename="Test_Export_\d{14}\.gpx"',
        gpx_resp.headers["content-disposition"],
    )
    parsed = gpxpy.parse(gpx_resp.text)
    assert len(parsed.tracks[0].segments[0].points) == 2
    assert parsed.tracks[0].segments[0].points[0].elevation == pytest.approx(210.5)
