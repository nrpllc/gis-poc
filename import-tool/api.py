"""FastAPI server exposing the import tool as a REST API."""

import json
import os
import traceback

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import core

app = FastAPI(title="GIS Import API", docs_url="/api/docs", openapi_url="/api/openapi.json")

SERVICES_FILE = os.path.join(os.path.dirname(__file__), "services.json")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class DiscoverRequest(BaseModel):
    service_url: str

class ImportRequest(BaseModel):
    service_url: str
    layer_ids: list[int]
    workspace: str = "arcgis_import"
    bbox: list[float] = None  # [xmin, ymin, xmax, ymax] spatial filter
    name: str = None  # override layer name


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/services")
def list_services():
    """Return known ArcGIS services."""
    with open(SERVICES_FILE) as f:
        return json.load(f)


@app.post("/api/discover")
def discover(req: DiscoverRequest):
    """Enumerate layers in an ArcGIS REST service."""
    try:
        layers = core.discover_layers(req.service_url)
        return {"service_url": req.service_url, "layers": layers}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@app.post("/api/import")
def import_layers(req: ImportRequest):
    """Import selected layers into PostGIS + GeoServer."""
    try:
        results = core.import_layers(req.service_url, req.layer_ids, req.workspace,
                                      bbox=req.bbox, name_suffix=req.name)
        return {"results": results}
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/layers")
def get_layers(workspace: str = None):
    """Return all successfully imported layers."""
    try:
        layers = core.get_imported_layers(workspace)
        return {"layers": layers}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/import-basemap")
def import_basemap():
    """Download Natural Earth raster basemap and import into GeoServer.

    This gives you a proper local basemap without depending on Esri.
    Downloads the 50m Natural Earth II with shaded relief (~85MB).
    """
    import subprocess, os, zipfile, glob

    workspace = "arcgis_import"
    name = "natural_earth"
    tiff_path = "/data/imports/natural_earth.tif"
    zip_path = "/data/imports/ne_basemap.zip"
    extract_dir = "/data/imports/ne_extract"

    # Download if not already cached
    if not os.path.exists(tiff_path):
        url = "https://naciscdn.org/naturalearth/50m/raster/NE2_50M_SR_W.zip"
        try:
            import requests as req
            resp = req.get(url, stream=True, timeout=120)
            resp.raise_for_status()
            with open(zip_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    f.write(chunk)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Download failed: {exc}")

        # Extract
        os.makedirs(extract_dir, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(extract_dir)
        os.unlink(zip_path)

        # Find the .tif
        tifs = glob.glob(extract_dir + "/**/*.tif", recursive=True)
        if not tifs:
            raise HTTPException(status_code=500, detail="No TIFF found in Natural Earth zip")

        # Convert to GeoTIFF with proper CRS
        cmd = ["gdal_translate", "-of", "GTiff", "-co", "TILED=YES",
               "-co", "COMPRESS=JPEG", "-co", "JPEG_QUALITY=90",
               tifs[0], tiff_path]
        result = subprocess.run(cmd, capture_output=True, text=True)
        # Cleanup extract
        subprocess.run(["rm", "-rf", extract_dir])
        if result.returncode != 0:
            raise HTTPException(status_code=500, detail=f"gdal_translate failed: {result.stderr}")

    # Ensure workspace
    core.ensure_workspace(workspace)

    # Upload to GeoServer
    with open(tiff_path, "rb") as f:
        r = core._gs_rest(
            "PUT",
            f"/workspaces/{workspace}/coveragestores/{name}/file.geotiff",
            data=f,
            headers={"Content-Type": "image/tiff"},
            timeout=120,
        )
    if r.status_code not in (200, 201):
        raise HTTPException(status_code=500, detail=f"GeoServer upload failed: {r.status_code} {r.text}")

    # Register in layer_registry
    conn = core._db_conn()
    conn.autocommit = True
    cur = conn.cursor()
    core._register_layer(cur, "natural_earth", 0, "Natural Earth Basemap", "raster",
                          workspace, name, "imported", {"basemap": True})
    cur.close()
    conn.close()

    return {
        "status": "imported",
        "name": name,
        "message": "Natural Earth basemap imported",
        "wms_url": f"/geoserver/{workspace}/wms",
        "wms_layer": f"{workspace}:{name}",
    }


@app.get("/api/health")
def health():
    return {"status": "ok"}
