"""Tests for hosting ClimbArc under a sub-URL (e.g. /ElevArc) via BASE_PATH or proxy headers."""

from fastapi.testclient import TestClient

from backend.config import normalize_base_path
from backend.main import create_app


def test_normalize_base_path():
    assert normalize_base_path("") == ""
    assert normalize_base_path("/") == ""
    assert normalize_base_path("ElevArc") == "/ElevArc"
    assert normalize_base_path("/ElevArc/") == "/ElevArc"
    assert normalize_base_path(" /nested/ElevArc/ ") == "/nested/ElevArc"


def test_subpath_base_path_serves_ui_static_and_api():
    sub_app = create_app(base_path="/ElevArc")
    client = TestClient(sub_app)

    # Both /ElevArc and /ElevArc/ serve index.html with <base href="/ElevArc/" />
    for path in ("/ElevArc", "/ElevArc/"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert '<base href="/ElevArc/" />' in resp.text
        assert 'href="static/styles.css"' in resp.text
        assert 'src="static/app.js"' in resp.text

    # Static assets mounted under /ElevArc/static
    assert client.get("/ElevArc/static/styles.css").status_code == 200
    assert client.get("/ElevArc/static/app.js").status_code == 200

    # API routes available under /ElevArc/api/...
    health = client.get("/ElevArc/api/health")
    assert health.status_code == 200
    assert health.json()["base_path"] == "/ElevArc"

    # Root /api/health remains available for container healthchecks
    root_health = client.get("/api/health")
    assert root_health.status_code == 200

    gpx = client.post(
        "/ElevArc/api/export-gpx",
        json={"name": "Subpath", "track_points": [[53.35, -1.75, 200.0]]},
    )
    assert gpx.status_code == 200
    assert "<ele>200.0</ele>" in gpx.text


def test_x_forwarded_prefix_injects_base_href():
    root_app = create_app(base_path="")
    client = TestClient(root_app)

    resp = client.get("/", headers={"X-Forwarded-Prefix": "/ElevArc"})
    assert resp.status_code == 200
    assert '<base href="/ElevArc/" />' in resp.text
