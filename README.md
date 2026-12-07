# ClimbArc

Self-contained local web and CLI application in Python (`FastAPI` + `Leaflet.js` + `Chart.js`) that generates elevation-maximizing trail running routes within a geometrically derived search sector using OpenStreetMap (OSM) and AWS Terrarium Digital Elevation Model (DEM) tiles.

## Features

- **Polar Search Sector Geometry:** Derives a bounded search wedge from an End Point (`E`) and two Start Points (`S1`, `S2`) with geodesic distances, `0/360°` wrap-around handling, arc-ray projection, and metric perimeter buffers (`150m` sector buffer, `250m` end-point buffer).
- **Zero-API-Key Data:** UK postcode geocoding via `postcodes.io` (with Nominatim fallback), OSM road/trail network via Overpass API, and zoom-14 AWS Terrarium elevation tiles.
- **Strict Trail & Crossing Rules:** Prefers trails/rights-of-way (Tier 1), allows B/minor roads as connectors (Tier 2), strictly excludes motorways and private/no-foot ways, and enforces a hard `<= 250m` consecutive cap on A-road crossings (Tier 3).
- **Elevation-Maximizing Search:** Samples arc/band start candidates and chains interior ridge/peak waypoints via constraint-aware A* with simple-path enforcement.
- **Real-Time SSE Progress & Interactive UI:** Live progress streaming across 6 stages, tier-colored Leaflet map, synchronized Chart.js elevation profile, alternative routes, and GPX export.
- **CLI Support:** Headless route generation via `python -m backend.cli`.

## Quick Start

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn backend.main:app --reload
```

Open `http://127.0.0.1:8000` in your browser.
