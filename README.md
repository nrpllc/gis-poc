# GIS POC — ArcGIS vs GeoServer

Proof-of-concept demonstrating GeoServer + PostGIS as a drop-in replacement for Esri ArcGIS Enterprise tile services.

## Architecture

```
┌─────────────┐     ┌──────────────────┐     ┌──────────────┐
│   Web UI    │────▶│   GeoServer      │────▶│   PostGIS    │
│ (Leaflet)   │     │ WMS/WMTS/WFS/TMS │     │  16 + 3.4    │
│  :8080      │     │    :8600         │     │   :5432      │
└─────────────┘     └──────────────────┘     └──────────────┘
                           ▲
                           │
                    ┌──────┴───────┐
                    │ Import Tool  │
                    │ (Python/GDAL)│
                    └──────────────┘
                           │
                    ┌──────▼───────┐
                    │  ArcGIS REST │
                    │  Services    │
                    └──────────────┘
```

## Quick Start

```bash
git clone <repo> && cd gis-poc
chmod +x start.sh
./start.sh
```

Wait ~60–90 seconds for GeoServer to initialize, then:

| Service      | URL                                      |
|-------------|------------------------------------------|
| Web UI       | http://localhost:8080                     |
| GeoServer    | http://localhost:8600/geoserver/web/      |
| PostGIS      | localhost:5432 (user: gis, pass: gis)    |

## Import Tool

### Discover layers

```bash
docker exec gis-import-tool python3 import_arcgis.py discover \
  --service-url https://sampleserver6.arcgisonline.com/arcgis/rest/services/USA/MapServer
```

### Import layers

```bash
docker exec gis-import-tool python3 import_arcgis.py import \
  --service-url https://sampleserver6.arcgisonline.com/arcgis/rest/services/USA/MapServer \
  --layers 0,1,2
```

### Compare endpoints

```bash
docker exec gis-import-tool python3 import_arcgis.py compare \
  --service-url https://sampleserver6.arcgisonline.com/arcgis/rest/services/USA/MapServer
```

## Web UI Features

- **Split-screen maps** — Left: ArcGIS tiles, Right: GeoServer WMS, synchronized pan/zoom
- **Layer selection** — OSM baseline, ArcGIS World Topo, ArcGIS World Imagery, custom imported layers
- **Search** — Nominatim geocoding, drops pins on both maps
- **Draggable divider** — Resize the split view
- **API request log** — Timestamped tile request log with response times for both services
- **Config modal** — Set GeoServer workspace/layer, ArcGIS service URL, initial coordinates

## Endpoints After Import

Once layers are imported, GeoServer exposes them via standard OGC protocols:

| Protocol | URL Pattern |
|----------|-------------|
| WMS GetMap | `http://localhost:8600/geoserver/arcgis_import/wms?service=WMS&request=GetMap&layers=arcgis_import:LAYER&...` |
| WFS GetFeature | `http://localhost:8600/geoserver/arcgis_import/wfs?service=WFS&request=GetFeature&typeName=arcgis_import:LAYER` |
| WMTS | `http://localhost:8600/geoserver/gwc/service/wmts?REQUEST=GetCapabilities` |
| TMS | `http://localhost:8600/geoserver/gwc/service/tms/1.0.0/arcgis_import:LAYER@EPSG:900913@png/{z}/{x}/{y}.png` |

## Cost Comparison

| Item | ArcGIS Enterprise | GeoServer + PostGIS |
|------|-------------------|---------------------|
| Software licensing | $2–5M/yr (1000 seats) | $0 (open source) |
| Infrastructure | Included or additional | $50–150K/yr (cloud hosting) |
| Enterprise support | Included (variable quality) | $50–200K/yr (GeoSolutions SLA) |
| **Total** | **$2–5M/yr** | **$100–350K/yr** |
| Savings | — | **80–95%** |

## Public Test Services (no auth required)

- **Vector data**: `https://sampleserver6.arcgisonline.com/arcgis/rest/services/USA/MapServer`
  - Layer 0: States, Layer 1: Cities, Layer 2: Highways
- **Topo basemap**: `https://services.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer`
- **Satellite imagery**: `https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer`

## Tech Stack

- **PostGIS 16 + PostGIS 3.4** — Spatial database with topology and raster support
- **GeoServer 2.25.2** — OGC-compliant map server (Kartoza Docker image)
- **GDAL 3.8.4** — Geospatial data conversion (ogr2ogr)
- **Python 3** — Import tool (Click CLI, Rich output, requests, psycopg2)
- **Leaflet.js 1.9** — Interactive maps in the comparison UI
- **Nginx** — Web UI static files + GeoServer reverse proxy
- **Docker Compose** — Service orchestration with healthchecks
