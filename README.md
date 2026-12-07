# ClimbArc

Self-contained local web and CLI application in Python (`FastAPI` + `Leaflet.js` + `Chart.js`) that generates elevation-maximizing trail running routes within a geometrically derived search sector using OpenStreetMap (OSM) and AWS Terrarium Digital Elevation Model (DEM) tiles.

## Features

- **Polar Search Sector Geometry:** Derives a bounded search wedge from an End Point (`E`) and two Start Points (`S1`, `S2`) with geodesic distances, `0/360°` wrap-around handling, arc-ray projection, and metric perimeter buffers (`150m` sector buffer, `250m` end-point buffer).
- **Zero-API-Key Data:** UK postcode geocoding via `postcodes.io` (with OSM Nominatim fallback), OSM road/trail network via Overpass API (disk-cached), and zoom-14 AWS Terrarium elevation tiles (disk-cached).
- **Strict Trail & Crossing Rules:** Prefers trails/rights-of-way (Tier 1), allows B/minor roads as connectors (Tier 2), strictly excludes motorways and private/no-foot ways, and enforces a hard `<= 250m` consecutive cap on A-road crossings (Tier 3).
- **Elevation-Maximizing Search:** Samples arc/band start candidates and chains interior ridge/peak waypoints via constraint-aware A* with simple-path enforcement.
- **Real-Time SSE Progress & Interactive UI:** Live 6-stage progress streaming (`GET /api/generate-route-stream`), tier-colored Leaflet map, synchronized Chart.js elevation profile, runner-up alternatives, and GPX export.
- **CLI Support:** Headless route generation via `python -m backend.cli`.

## Quick Start

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
uvicorn backend.main:app --reload
```

Open `http://127.0.0.1:8000` in your browser.

## CLI Usage

```powershell
.\.venv\Scripts\python.exe -m backend.cli `
  --end "53.3474, -1.7418" `
  --start1 "53.3585, -1.8415" `
  --start2 "53.3852, -1.7875" `
  --distance auto `
  --output route.gpx
```

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```

## Hosting Under a Sub-URL (e.g. `/ElevArc`) & Docker

ClimbArc supports hosting under any sub-URL prefix in two ways:

1. **App-served prefix (`BASE_PATH`)** — when the reverse proxy forwards `/ElevArc/...` as-is (or when running standalone):
   ```powershell
   $env:BASE_PATH="/ElevArc"
   .\.venv\Scripts\uvicorn.exe backend.main:app --host 0.0.0.0 --port 8000
   ```
   The UI, static assets, SSE stream, and GPX export are served under `/ElevArc/` (and `/api/health` remains active for container healthchecks).
2. **Prefix-stripping reverse proxy (`X-Forwarded-Prefix` / `--root-path`)** — leave `BASE_PATH=""` and have Nginx/Traefik strip `/ElevArc` and forward `X-Forwarded-Prefix: /ElevArc` (or run `uvicorn --root-path /ElevArc`). ClimbArc injects `<base href="/ElevArc/" />` and resolves all `static/...` and `api/...` requests relative to it.

### Docker & Docker Compose

```bash
docker compose up --build -d
```

With the default [docker-compose.yaml](docker-compose.yaml), ClimbArc runs on port `8000` with `BASE_PATH=/ElevArc` (`http://localhost:8000/ElevArc`) and persists map/DEM caches in `./data/cache`.

