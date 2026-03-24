"""Core import logic shared by CLI and API.

All functions return structured data (dicts/lists) — no Rich console output here.
"""

import json
import os
import subprocess
import tempfile

import psycopg2
import requests

# ---------------------------------------------------------------------------
# Config from environment
# ---------------------------------------------------------------------------

GEOSERVER_URL = os.environ.get("GEOSERVER_URL", "http://geoserver:8080/geoserver")
GEOSERVER_USER = os.environ.get("GEOSERVER_USER", "admin")
GEOSERVER_PASS = os.environ.get("GEOSERVER_PASS", "geoserver")
GS_AUTH = (GEOSERVER_USER, GEOSERVER_PASS)

PG = dict(
    host=os.environ.get("PGHOST", "postgis"),
    port=os.environ.get("PGPORT", "5432"),
    dbname=os.environ.get("PGDATABASE", "gisdata"),
    user=os.environ.get("PGUSER", "gis"),
    password=os.environ.get("PGPASSWORD", "gis"),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_json(url, params=None):
    params = params or {}
    params.setdefault("f", "json")
    resp = requests.get(url, params=params, timeout=120)
    resp.raise_for_status()
    return resp.json()


def _gs_rest(method, path, **kwargs):
    url = f"{GEOSERVER_URL}/rest{path}"
    kwargs.setdefault("auth", GS_AUTH)
    kwargs.setdefault("timeout", 30)
    return requests.request(method, url, **kwargs)


def _db_conn():
    return psycopg2.connect(**PG)


def _register_layer(cur, service_url, layer_id, layer_name, layer_type,
                     workspace, gs_name, status, metadata=None):
    cur.execute("""
        INSERT INTO arcgis_import.layer_registry
            (source_service_url, source_layer_id, source_layer_name,
             layer_type, geoserver_workspace, geoserver_layer_name,
             import_status, imported_at, metadata)
        VALUES (%s, %s, %s, %s, %s, %s, %s, NOW(), %s)
        ON CONFLICT (source_service_url, source_layer_id)
        DO UPDATE SET import_status = EXCLUDED.import_status,
                      geoserver_layer_name = EXCLUDED.geoserver_layer_name,
                      imported_at   = NOW(),
                      metadata      = EXCLUDED.metadata
    """, (service_url, layer_id, layer_name, layer_type,
          workspace, gs_name, status,
          json.dumps(metadata) if metadata else None))


# ---------------------------------------------------------------------------
# Discover
# ---------------------------------------------------------------------------

def _fetch_wms_layer_map(service_url):
    """Fetch WMS GetCapabilities and return {title: wms_id} mapping.

    ArcGIS REST and WMS often use different layer orderings, so we need
    to resolve the correct WMS layer ID by title/name matching.
    """
    import xml.etree.ElementTree as ET
    wms_url = service_url.replace("/rest/", "/") + "/WMSServer"
    try:
        resp = requests.get(wms_url, params={"service": "WMS", "request": "GetCapabilities"}, timeout=15)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        ns = root.tag.split('}')[0] + '}' if '}' in root.tag else ''
        mapping = {}
        for layer in root.iter(ns + 'Layer'):
            name_el = layer.find(ns + 'Name')
            title_el = layer.find(ns + 'Title')
            if name_el is not None and title_el is not None:
                mapping[title_el.text.strip()] = name_el.text.strip()
        return mapping
    except Exception:
        return {}


def discover_layers(service_url):
    """Return list of layer dicts from an ArcGIS REST service."""
    service_url = service_url.rstrip("/")
    info = _get_json(service_url)

    # Detect pre-rendered tile caches (basemap services like World_Topo_Map)
    is_tiled_cache = info.get("singleFusedMapCache", False)

    layers = info.get("layers", [])
    results = []

    # For tile cache services, add a raster export option at the top
    if is_tiled_cache:
        svc_name = info.get("documentInfo", {}).get("Title") or info.get("mapName") or "TileCache"
        results.append({
            "id": -1,
            "name": f"{svc_name} (full raster export)",
            "type": "raster_tilecache",
            "geometryType": None,
            "fieldCount": 0,
            "wmsLayerId": "0",
            "note": "Pre-rendered tile cache — exports as raster GeoTIFF",
        })

    # Resolve WMS layer IDs (REST and WMS often differ)
    wms_map = _fetch_wms_layer_map(service_url)

    for lyr in layers:
        lid = lyr["id"]
        try:
            detail = _get_json(f"{service_url}/{lid}")
            geom_type = detail.get("geometryType", "")
            ltype = "vector" if geom_type else "raster"
            fields = detail.get("fields", [])
            layer_name = detail.get("name", lyr.get("name", "unknown"))
            # Look up the WMS ID by matching the layer name/title
            wms_id = wms_map.get(layer_name, str(lid))
            results.append({
                "id": lid,
                "name": layer_name,
                "type": ltype,
                "geometryType": geom_type or None,
                "fieldCount": len(fields),
                "wmsLayerId": wms_id,
            })
        except Exception as exc:
            results.append({
                "id": lid,
                "name": lyr.get("name", "unknown"),
                "type": "error",
                "geometryType": None,
                "fieldCount": 0,
                "error": str(exc),
            })
    return results


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def ensure_workspace(workspace):
    """Create GeoServer workspace if it doesn't exist."""
    resp = _gs_rest("GET", f"/workspaces/{workspace}.json")
    if resp.status_code == 404:
        r = _gs_rest("POST", "/workspaces.json",
                     json={"workspace": {"name": workspace}},
                     headers={"Content-Type": "application/json"})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Failed to create workspace: {r.status_code} {r.text}")
        return "created"
    return "exists"


def ensure_datastore(workspace, ds_name="postgis"):
    """Create PostGIS datastore if it doesn't exist."""
    resp = _gs_rest("GET", f"/workspaces/{workspace}/datastores/{ds_name}.json")
    if resp.status_code == 404:
        ds_body = {
            "dataStore": {
                "name": ds_name,
                "type": "PostGIS",
                "connectionParameters": {
                    "entry": [
                        {"@key": "host", "$": PG["host"]},
                        {"@key": "port", "$": PG["port"]},
                        {"@key": "database", "$": PG["dbname"]},
                        {"@key": "user", "$": PG["user"]},
                        {"@key": "passwd", "$": PG["password"]},
                        {"@key": "dbtype", "$": "postgis"},
                        {"@key": "schema", "$": "arcgis_import"},
                    ]
                },
            }
        }
        r = _gs_rest("POST", f"/workspaces/{workspace}/datastores.json",
                     json=ds_body,
                     headers={"Content-Type": "application/json"})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Failed to create datastore: {r.status_code} {r.text}")
        return "created"
    return "exists"


def import_layer(service_url, layer_id, workspace="arcgis_import", ds_name="postgis",
                  wms_map=None, layer_type_hint=None, bbox=None, name_suffix=None):
    """Import a single layer. Returns a result dict."""
    service_url = service_url.rstrip("/")

    # Detect tile-cache services at the service level
    try:
        svc_info = _get_json(service_url)
    except Exception as exc:
        return {"layer_id": layer_id, "status": "error", "error": str(exc)}

    is_tiled_cache = svc_info.get("singleFusedMapCache", False)

    if is_tiled_cache or layer_type_hint == "raster_tilecache" or layer_id == -1:
        # This is a basemap tile cache — export full extent as raster
        svc_name = svc_info.get("documentInfo", {}).get("Title") or svc_info.get("mapName") or f"tilecache_{layer_id}"
        safe_name = svc_name.lower().replace(" ", "_").replace("-", "_").replace(".", "_")
        wms_layer_id = "0"
        ltype = "raster_tilecache"

        conn = _db_conn()
        conn.autocommit = True
        cur = conn.cursor()
        try:
            ok, msg = _import_tilecache_raster(service_url, safe_name, workspace, svc_info)
            status = "imported" if ok else "error"
            _register_layer(cur, service_url, layer_id, svc_name, ltype,
                            workspace, safe_name, status,
                            {"wmsLayerId": wms_layer_id, "tileCache": True})
            result = {
                "layer_id": layer_id, "name": svc_name, "safe_name": safe_name,
                "type": ltype, "status": status, "workspace": workspace, "message": msg,
            }
            if ok:
                result["endpoints"] = {
                    "wms": f"{GEOSERVER_URL}/{workspace}/wms?service=WMS&request=GetMap&layers={workspace}:{safe_name}",
                    "wmts": f"{GEOSERVER_URL}/gwc/service/wmts",
                }
            return result
        finally:
            cur.close()
            conn.close()

    # Regular layer import
    try:
        detail = _get_json(f"{service_url}/{layer_id}")
    except Exception as exc:
        return {"layer_id": layer_id, "status": "error", "error": str(exc)}

    layer_name = detail.get("name", f"layer_{layer_id}")
    safe_name = layer_name.lower().replace(" ", "_").replace("-", "_")
    if name_suffix:
        safe_name = name_suffix.lower().replace(" ", "_").replace("-", "_")
    geom_type = detail.get("geometryType", "")
    ltype = "vector" if geom_type else "raster"

    # Resolve WMS layer ID (REST and WMS often use different ordering)
    wms_map = wms_map or {}
    wms_layer_id = wms_map.get(layer_name, str(layer_id))

    conn = _db_conn()
    conn.autocommit = True
    cur = conn.cursor()

    try:
        if ltype == "vector":
            ok, msg = _import_vector(service_url, layer_id, safe_name, workspace, ds_name, bbox=bbox)
        else:
            ok, msg = _import_raster(service_url, layer_id, safe_name, workspace)

        status = "imported" if ok else "error"
        meta = {"geometryType": geom_type, "wmsLayerId": wms_layer_id} if geom_type else {"wmsLayerId": wms_layer_id}
        _register_layer(cur, service_url, layer_id, layer_name, ltype,
                        workspace, safe_name, status, meta)

        result = {
            "layer_id": layer_id,
            "name": layer_name,
            "safe_name": safe_name,
            "type": ltype,
            "status": status,
            "workspace": workspace,
            "message": msg,
        }
        if ok:
            result["endpoints"] = {
                "wms": f"{GEOSERVER_URL}/{workspace}/wms?service=WMS&request=GetMap&layers={workspace}:{safe_name}",
                "wfs": f"{GEOSERVER_URL}/{workspace}/wfs?service=WFS&request=GetFeature&typeName={workspace}:{safe_name}",
                "wmts": f"{GEOSERVER_URL}/gwc/service/wmts",
            }
        return result
    finally:
        cur.close()
        conn.close()


def import_layers(service_url, layer_ids, workspace="arcgis_import", bbox=None, name_suffix=None):
    """Import multiple layers. Returns list of result dicts."""
    ensure_workspace(workspace)
    ensure_datastore(workspace)
    wms_map = _fetch_wms_layer_map(service_url)
    results = []
    for lid in layer_ids:
        results.append(import_layer(service_url, lid, workspace, wms_map=wms_map,
                                     bbox=bbox, name_suffix=name_suffix))
    return results


def _import_vector(service_url, lid, safe_name, workspace, ds_name, bbox=None):
    """Download vector features and load into PostGIS + GeoServer.

    bbox: optional [xmin, ymin, xmax, ymax] in EPSG:4326 to spatially filter.
    """
    all_features = []
    offset = 0
    batch_size = 1000

    while True:
        params = {
            "where": "1=1",
            "outFields": "*",
            "f": "geojson",
            "outSR": "4326",
            "resultOffset": offset,
            "resultRecordCount": batch_size,
        }
        if bbox:
            params["geometry"] = f"{bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]}"
            params["geometryType"] = "esriGeometryEnvelope"
            params["inSR"] = "4326"
            params["spatialRel"] = "esriSpatialRelIntersects"
        try:
            data = _get_json(f"{service_url}/{lid}/query", params=params)
        except Exception as exc:
            if not all_features:
                return False, f"Query failed: {exc}"
            break

        features = data.get("features", [])
        if not features:
            break
        all_features.extend(features)
        if len(features) < batch_size:
            break
        offset += batch_size

    if not all_features:
        return False, "No features returned"

    geojson = {"type": "FeatureCollection", "features": all_features}
    with tempfile.NamedTemporaryFile(mode="w", suffix=".geojson", delete=False) as f:
        json.dump(geojson, f)
        geojson_path = f.name

    pg_conn = (f"PG:host={PG['host']} port={PG['port']} dbname={PG['dbname']} "
               f"user={PG['user']} password={PG['password']} "
               f"active_schema=arcgis_import")
    cmd = [
        "ogr2ogr", "-f", "PostgreSQL", pg_conn, geojson_path,
        "-nln", safe_name, "-overwrite", "-lco", "GEOMETRY_NAME=geom",
        "-lco", "FID=ogc_fid", "-lco", "PRECISION=NO",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    os.unlink(geojson_path)

    if result.returncode != 0:
        return False, f"ogr2ogr failed: {result.stderr}"

    ft_body = {
        "featureType": {
            "name": safe_name,
            "nativeName": safe_name,
            "title": safe_name,
            "srs": "EPSG:4326",
            "enabled": True,
        }
    }

    # Check if featuretype already exists — update instead of create
    check = _gs_rest("GET",
                     f"/workspaces/{workspace}/datastores/{ds_name}/featuretypes/{safe_name}.json")
    if check.status_code == 200:
        r = _gs_rest("PUT",
                     f"/workspaces/{workspace}/datastores/{ds_name}/featuretypes/{safe_name}.json",
                     json=ft_body,
                     headers={"Content-Type": "application/json"})
        if r.status_code not in (200, 201):
            return False, f"GeoServer update failed: {r.status_code} {r.text}"
    else:
        r = _gs_rest("POST",
                     f"/workspaces/{workspace}/datastores/{ds_name}/featuretypes.json",
                     json=ft_body,
                     headers={"Content-Type": "application/json"})
        if r.status_code not in (200, 201):
            return False, f"GeoServer publish failed: {r.status_code} {r.text}"

    return True, f"Imported {len(all_features)} features"


def _import_raster(service_url, lid, safe_name, workspace):
    """Export raster from ArcGIS and upload to GeoServer."""
    try:
        info = _get_json(f"{service_url}/{lid}")
        extent = info.get("extent", {})
        bbox = (f"{extent.get('xmin', -180)},{extent.get('ymin', -90)},"
                f"{extent.get('xmax', 180)},{extent.get('ymax', 90)}")
        sr = extent.get("spatialReference", {}).get("wkid", 4326)
    except Exception:
        bbox = "-180,-90,180,90"
        sr = 4326

    params = {
        "bbox": bbox, "bboxSR": sr, "imageSR": 4326,
        "format": "tiff", "size": "4096,4096", "f": "image",
    }
    try:
        resp = requests.get(f"{service_url}/export", params=params, timeout=120, stream=True)
        resp.raise_for_status()
    except Exception as exc:
        return False, f"Export failed: {exc}"

    tiff_path = f"/data/imports/{safe_name}.tif"
    with open(tiff_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)

    with open(tiff_path, "rb") as f:
        r = _gs_rest(
            "PUT",
            f"/workspaces/{workspace}/coveragestores/{safe_name}/file.geotiff",
            data=f,
            headers={"Content-Type": "image/tiff"},
        )
    if r.status_code not in (200, 201):
        return False, f"GeoServer upload failed: {r.status_code} {r.text}"

    return True, "Raster uploaded"


def _import_tilecache_raster(service_url, safe_name, workspace, svc_info):
    """Export a tile-cache basemap service as a raster GeoTIFF.

    These services (World_Topo_Map, World_Imagery, etc.) don't have queryable
    features — they're pre-rendered tile pyramids. We export a region via
    the /export endpoint and upload as a GeoServer coverage.
    """
    # Get the full extent from the service info
    extent = svc_info.get("fullExtent") or svc_info.get("initialExtent", {})
    sr = extent.get("spatialReference", {}).get("wkid", 4326)

    # For world-scale basemaps, crop to a useful region (full world at 4096px
    # would be very low resolution). Use US bounds as default for the POC.
    xmin = extent.get("xmin", -180)
    ymin = extent.get("ymin", -90)
    xmax = extent.get("xmax", 180)
    ymax = extent.get("ymax", 90)

    # If extent is in web mercator, use reasonable US bounds in that CRS
    if sr in (102100, 3857):
        # Crop to continental US in web mercator
        xmin, ymin, xmax, ymax = -14000000, 2800000, -7000000, 6400000

    bbox = f"{xmin},{ymin},{xmax},{ymax}"

    params = {
        "bbox": bbox, "bboxSR": sr, "imageSR": 4326,
        "format": "tiff", "size": "4096,4096", "f": "image",
    }

    try:
        resp = requests.get(f"{service_url}/export", params=params, timeout=180, stream=True)
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "")
        if "json" in content_type or "xml" in content_type:
            body = resp.text[:500]
            return False, f"Export returned error: {body}"
    except Exception as exc:
        return False, f"Tile cache export failed: {exc}"

    raw_path = f"/data/imports/{safe_name}_raw"
    tiff_path = f"/data/imports/{safe_name}.tif"
    total = 0
    with open(raw_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)
            total += len(chunk)

    if total < 1000:
        return False, f"Export too small ({total} bytes) — likely an error response"

    # ArcGIS often returns PNG/JPEG even when tiff is requested.
    # Use gdal_translate to convert to a proper georeferenced GeoTIFF.
    # The export was requested in EPSG:4326 with a known bbox.
    if sr in (102100, 3857):
        geo_xmin, geo_ymin, geo_xmax, geo_ymax = -130.0, 24.0, -65.0, 50.0
    else:
        geo_xmin = float(xmin)
        geo_ymin = float(ymin)
        geo_xmax = float(xmax)
        geo_ymax = float(ymax)

    cmd = [
        "gdal_translate", "-of", "GTiff",
        "-a_srs", "EPSG:4326",
        "-a_ullr", str(geo_xmin), str(geo_ymax), str(geo_xmax), str(geo_ymin),
        raw_path, tiff_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    os.unlink(raw_path)
    if result.returncode != 0:
        return False, f"gdal_translate failed: {result.stderr}"

    # Upload to GeoServer as coverage store
    with open(tiff_path, "rb") as f:
        r = _gs_rest(
            "PUT",
            f"/workspaces/{workspace}/coveragestores/{safe_name}/file.geotiff",
            data=f,
            headers={"Content-Type": "image/tiff"},
            timeout=120,
        )
    if r.status_code not in (200, 201):
        return False, f"GeoServer upload failed: {r.status_code} {r.text}"

    return True, f"Tile cache exported as raster ({total // 1024}KB)"


# ---------------------------------------------------------------------------
# Query imported layers
# ---------------------------------------------------------------------------

def get_imported_layers(workspace=None):
    """Return all successfully imported layers from the registry."""
    conn = _db_conn()
    cur = conn.cursor()
    try:
        sql = """
            SELECT id, source_service_url, source_layer_id, source_layer_name,
                   layer_type, geoserver_workspace, geoserver_layer_name,
                   import_status, imported_at, metadata
            FROM arcgis_import.layer_registry
            WHERE import_status = 'imported'
        """
        params = []
        if workspace:
            sql += " AND geoserver_workspace = %s"
            params.append(workspace)
        sql += " ORDER BY imported_at DESC"
        cur.execute(sql, params)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        results = []
        for row in rows:
            entry = dict(zip(cols, row))
            ws = entry["geoserver_workspace"]
            ln = entry["geoserver_layer_name"]
            entry["imported_at"] = entry["imported_at"].isoformat() if entry["imported_at"] else None
            entry["metadata"] = entry["metadata"] if entry["metadata"] else {}
            entry["endpoints"] = {
                "wms_url": f"/geoserver/{ws}/wms",
                "wms_layer": f"{ws}:{ln}",
                "wfs_url": f"/geoserver/{ws}/wfs",
                "wfs_type": f"{ws}:{ln}",
                "tile_url": f"/geoserver/gwc/service/tms/1.0.0/{ws}:{ln}@EPSG:900913@png/{{z}}/{{x}}/{{y}}.png",
            }
            results.append(entry)
        return results
    finally:
        cur.close()
        conn.close()
