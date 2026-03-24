# GIS POC — ArcGIS to GeoServer Migration Proof of Concept

## Business Context

This POC proves to leadership and a customer (~1000 ArcGIS seats) that GeoServer + PostGIS
is a viable, API-compatible replacement for Esri ArcGIS Enterprise.

**Customer pain points:**
- Poor Esri service quality and support responsiveness
- Licensing costs: ArcGIS Enterprise runs $2–5M/year for 1000 seats
- Vendor lock-in with proprietary APIs

**Proposed alternative:**
- GeoServer + PostGIS open-source stack
- Enterprise support via GeoSolutions (geosolutions.it) with SLAs
- Estimated total cost: $100–350K/year (infra + support contracts)

**What this POC demonstrates:**
1. **Automated migration** — The import tool pulls layers from any ArcGIS REST service and publishes them to GeoServer via PostGIS, fully automated
2. **API-level compatibility** — Side-by-side UI shows tile rendering from both platforms simultaneously, proving visual parity
3. **Standard protocols** — GeoServer supports WMS, WMTS, WFS, TMS — all OGC standards that ArcGIS also supports
4. **Request logging** — The UI logs every tile request showing response times from both services

## Architecture

- **PostGIS 16 + PostGIS 3.4** — Spatial database storing imported vector/raster data
- **GeoServer 2.25** (Kartoza image) — OGC-compliant map server publishing WMS/WMTS/WFS
- **Import Tool** — Python CLI using GDAL/ogr2ogr for data conversion, GeoServer REST API for publishing
- **Web UI** — Leaflet.js split-screen comparison with synchronized maps

## Key Files

- `import-tool/import_arcgis.py` — CLI with discover, import, compare commands
- `web-ui/public/index.html` — Self-contained comparison UI
- `scripts/init-db.sql` — PostGIS schema setup
- `docker-compose.yml` — Full service orchestration

## Public Test Endpoints (no auth)

- `https://sampleserver6.arcgisonline.com/arcgis/rest/services/USA/MapServer` — Vector layers
- `https://services.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer` — Topo tiles
- `https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer` — Imagery tiles

## Development Commands

```bash
# Start everything
./start.sh

# Rebuild single service
docker compose build import-tool && docker compose up -d import-tool

# View logs
docker compose logs -f geoserver

# Run import tool interactively
docker exec -it gis-import-tool bash

# Stop everything
docker compose down

# Stop and remove volumes
docker compose down -v
```
