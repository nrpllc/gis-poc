-- PostGIS extensions
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_topology;
CREATE EXTENSION IF NOT EXISTS postgis_raster;

-- Import schema
CREATE SCHEMA IF NOT EXISTS arcgis_import;

-- Layer registry
CREATE TABLE IF NOT EXISTS arcgis_import.layer_registry (
    id                    SERIAL PRIMARY KEY,
    source_service_url    TEXT NOT NULL,
    source_layer_id       INTEGER NOT NULL,
    source_layer_name     TEXT,
    layer_type            TEXT,
    geoserver_workspace   TEXT,
    geoserver_layer_name  TEXT,
    import_status         TEXT DEFAULT 'pending',
    imported_at           TIMESTAMP,
    metadata              JSONB,
    UNIQUE (source_service_url, source_layer_id)
);
