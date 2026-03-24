"""Redis-backed tile caching proxy for GeoServer and ArcGIS.

Sits between nginx and upstream tile services. Separate toggles for
GeoServer and ArcGIS caching. WMTS/TMS tile pyramid URLs cache perfectly
since {z}/{y}/{x} coordinates are fixed and repeatable.

Toggle via /api/cache/* endpoints.
"""

import hashlib
import os
from urllib.parse import parse_qs, urlencode

import httpx
import redis.asyncio as redis
from fastapi import FastAPI, Request
from fastapi.responses import Response

app = FastAPI(title="GIS Tile Cache Proxy")

GEOSERVER_URL = os.environ.get("GEOSERVER_URL", "http://geoserver:8080/geoserver")
REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379")
CACHE_TTL = int(os.environ.get("CACHE_TTL", "300"))

# Separate toggle state for each upstream
gs_cache_enabled = False
arc_cache_enabled = False
redis_pool = None
http_client = None


@app.on_event("startup")
async def startup():
    global redis_pool, http_client
    redis_pool = redis.from_url(REDIS_URL, decode_responses=False)
    http_client = httpx.AsyncClient(timeout=60.0, follow_redirects=True)


@app.on_event("shutdown")
async def shutdown():
    if redis_pool:
        await redis_pool.close()
    if http_client:
        await http_client.aclose()


# ---------------------------------------------------------------------------
# Cache key / cacheability
# ---------------------------------------------------------------------------

def _cache_key(prefix: str, path: str, query_string: str) -> str:
    """Normalized cache key. WMTS/TMS paths are the key (fixed tile grid).
    WMS uses sorted query params."""
    if "/wmts/rest/" in path or "/tms/" in path or "/tile/" in path:
        raw = path
    else:
        params = parse_qs(query_string, keep_blank_values=True)
        normalized = {k.lower(): (v[0] if v else "") for k, v in params.items()}
        sorted_qs = urlencode(sorted(normalized.items()))
        raw = f"{path}?{sorted_qs}"
    return f"{prefix}:" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def _is_cacheable_request(path: str, query_string: str) -> tuple[bool, str]:
    """Detect cacheable requests. Returns (cacheable, type).
    type is 'tile' for raster tiles or 'vector' for WFS responses."""
    # WMTS REST, TMS, XYZ tiles — always cacheable as tiles
    if "/wmts/rest/" in path or "/tms/" in path or "/tile/" in path:
        return True, "tile"
    params = parse_qs(query_string, keep_blank_values=True)
    lower_params = {k.lower(): v for k, v in params.items()}
    req = lower_params.get("request", [""])[0].lower()
    if req in ("getmap", "gettile"):
        return True, "tile"
    if req == "getfeature":
        return True, "vector"
    # WFS with outputFormat=json (non-KVP style)
    if "wfs" in path.lower() and "outputformat" in lower_params:
        return True, "vector"
    return False, ""


# ---------------------------------------------------------------------------
# Shared cache logic
# ---------------------------------------------------------------------------

VECTOR_CACHE_TTL = int(os.environ.get("VECTOR_CACHE_TTL", "120"))
VECTOR_MAX_SIZE = 5 * 1024 * 1024  # Don't cache vector responses over 5MB


async def _proxy_with_cache(upstream_url: str, cache_on: bool,
                             key_prefix: str, path: str, qs: str,
                             request: Request) -> Response:
    """Proxy a request, optionally caching in Redis.
    Caches both raster tiles and WFS vector responses."""
    cacheable, req_type = _is_cacheable_request(path, qs)

    # Pass through if cache off, not cacheable, or not GET
    if request.method != "GET" or not cache_on or not cacheable:
        resp = await http_client.request(
            request.method, upstream_url,
            headers={k: v for k, v in request.headers.items()
                     if k.lower() not in ("host", "connection", "accept-encoding")},
            content=await request.body() if request.method in ("POST", "PUT") else None,
        )
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            headers={"X-Cache": "BYPASS"},
            media_type=resp.headers.get("content-type"),
        )

    key = _cache_key(key_prefix, path, qs)

    # Cache lookup
    try:
        cached = await redis_pool.hgetall(key)
    except Exception:
        cached = {}

    if cached and b"body" in cached:
        cache_type = cached.get(b"type", b"tile").decode()
        return Response(
            content=cached[b"body"],
            status_code=200,
            headers={"X-Cache": "HIT", "X-Cache-Type": cache_type},
            media_type=cached.get(b"ct", b"application/json").decode(),
        )

    # Cache miss — fetch from upstream
    resp = await http_client.get(upstream_url)
    cache_header = "MISS"

    if resp.status_code == 200:
        ct = resp.headers.get("content-type", "image/png")
        body = resp.content
        ttl = CACHE_TTL

        if req_type == "vector":
            ttl = VECTOR_CACHE_TTL
            # Skip caching very large vector responses to protect Redis memory
            if len(body) > VECTOR_MAX_SIZE:
                cache_header = "MISS-TOO-LARGE"
            else:
                try:
                    await redis_pool.hset(key, mapping={
                        "body": body, "ct": ct.encode(), "type": b"vector"})
                    await redis_pool.expire(key, ttl)
                except Exception:
                    pass
        else:
            try:
                await redis_pool.hset(key, mapping={
                    "body": body, "ct": ct.encode(), "type": b"tile"})
                await redis_pool.expire(key, ttl)
            except Exception:
                pass
    else:
        cache_header = "MISS-ERR"

    return Response(
        content=resp.content,
        status_code=resp.status_code,
        headers={"X-Cache": cache_header, "X-Cache-Type": req_type},
        media_type=resp.headers.get("content-type"),
    )


# ---------------------------------------------------------------------------
# GeoServer proxy
# ---------------------------------------------------------------------------

@app.api_route("/geoserver/{path:path}",
               methods=["GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS"])
async def proxy_geoserver(request: Request, path: str):
    qs = request.url.query or ""
    upstream_url = f"{GEOSERVER_URL}/{path}"
    if qs:
        upstream_url += f"?{qs}"
    return await _proxy_with_cache(upstream_url, gs_cache_enabled,
                                    "gs", path, qs, request)


# ---------------------------------------------------------------------------
# ArcGIS proxy — same cache logic, different upstream
# ---------------------------------------------------------------------------

ARCGIS_HOSTS = {
    "sampleserver6": "https://sampleserver6.arcgisonline.com",
    "services": "https://services.arcgisonline.com",
}

@app.api_route("/arcgis-proxy/{host}/{path:path}",
               methods=["GET", "HEAD", "OPTIONS"])
async def proxy_arcgis(request: Request, host: str, path: str):
    base = ARCGIS_HOSTS.get(host)
    if not base:
        return Response(content=b"Unknown ArcGIS host", status_code=400)
    qs = request.url.query or ""
    upstream_url = f"{base}/{path}"
    if qs:
        upstream_url += f"?{qs}"
    return await _proxy_with_cache(upstream_url, arc_cache_enabled,
                                    "arc", path, qs, request)


# ---------------------------------------------------------------------------
# Cache control API
# ---------------------------------------------------------------------------

@app.get("/api/cache/status")
async def cache_status():
    tile_keys = 0
    vector_keys = 0
    try:
        info = await redis_pool.info("memory")
        keys = await redis_pool.dbsize()
        mem = info.get("used_memory", 0)
        # Count tile vs vector keys by sampling
        cursor = 0
        while True:
            cursor, batch = await redis_pool.scan(cursor, match="*", count=200)
            for k in batch:
                try:
                    t = await redis_pool.hget(k, "type")
                    if t == b"vector":
                        vector_keys += 1
                    else:
                        tile_keys += 1
                except Exception:
                    tile_keys += 1
            if cursor == 0:
                break
    except Exception:
        keys, mem = 0, 0
    return {
        "gs_enabled": gs_cache_enabled,
        "arc_enabled": arc_cache_enabled,
        "keys": keys,
        "tile_keys": tile_keys,
        "vector_keys": vector_keys,
        "memory_bytes": mem,
    }


@app.post("/api/cache/gs/enable")
async def gs_enable():
    global gs_cache_enabled
    gs_cache_enabled = True
    return {"gs_enabled": True}

@app.post("/api/cache/gs/disable")
async def gs_disable():
    global gs_cache_enabled
    gs_cache_enabled = False
    return {"gs_enabled": False}

@app.post("/api/cache/arc/enable")
async def arc_enable():
    global arc_cache_enabled
    arc_cache_enabled = True
    return {"arc_enabled": True}

@app.post("/api/cache/arc/disable")
async def arc_disable():
    global arc_cache_enabled
    arc_cache_enabled = False
    return {"arc_enabled": False}

@app.post("/api/cache/flush")
async def cache_flush():
    try:
        await redis_pool.flushdb()
    except Exception:
        pass
    return {"flushed": True}


@app.get("/api/cache/health")
async def health():
    return {"status": "ok"}
