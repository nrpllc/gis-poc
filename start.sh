#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

# Create .env from example if missing
if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi

echo "============================================"
echo "  GIS POC — ArcGIS vs GeoServer"
echo "============================================"
echo ""
echo "Starting services..."

docker compose up -d --build

echo ""
echo "Waiting for services to become healthy..."

# Wait for GeoServer (the slowest service)
MAX_WAIT=180
ELAPSED=0
while [ $ELAPSED -lt $MAX_WAIT ]; do
  STATUS=$(docker inspect --format='{{.State.Health.Status}}' gis-geoserver 2>/dev/null || echo "starting")
  if [ "$STATUS" = "healthy" ]; then
    break
  fi
  printf "\r  GeoServer: %s (%ds / %ds)" "$STATUS" "$ELAPSED" "$MAX_WAIT"
  sleep 5
  ELAPSED=$((ELAPSED + 5))
done

echo ""

# Check all services
SERVICES=("gis-postgis" "gis-geoserver" "gis-web-ui" "gis-import-tool")
ALL_OK=true
for svc in "${SERVICES[@]}"; do
  RUNNING=$(docker inspect --format='{{.State.Running}}' "$svc" 2>/dev/null || echo "false")
  if [ "$RUNNING" = "true" ]; then
    printf "  %-20s [OK]\n" "$svc"
  else
    printf "  %-20s [FAILED]\n" "$svc"
    ALL_OK=false
  fi
done

echo ""
if [ "$ALL_OK" = true ]; then
  echo "All services are running!"
  echo ""
  echo "============================================"
  echo "  ENDPOINTS"
  echo "============================================"
  echo "  Web UI:        http://localhost:8080"
  echo "  GeoServer:     http://localhost:8600/geoserver/web/"
  echo "  PostGIS:       localhost:5432 (gis/gis)"
  echo ""
  echo "============================================"
  echo "  IMPORT TOOL USAGE"
  echo "============================================"
  echo "  # Discover layers"
  echo "  docker exec gis-import-tool python3 import_arcgis.py discover \\"
  echo "    --service-url https://sampleserver6.arcgisonline.com/arcgis/rest/services/USA/MapServer"
  echo ""
  echo "  # Import layers 0,1,2"
  echo "  docker exec gis-import-tool python3 import_arcgis.py import \\"
  echo "    --service-url https://sampleserver6.arcgisonline.com/arcgis/rest/services/USA/MapServer \\"
  echo "    --layers 0,1,2"
  echo ""
  echo "  # Compare endpoints"
  echo "  docker exec gis-import-tool python3 import_arcgis.py compare \\"
  echo "    --service-url https://sampleserver6.arcgisonline.com/arcgis/rest/services/USA/MapServer"
  echo ""
else
  echo "Some services failed to start. Check logs:"
  echo "  docker compose logs"
fi
