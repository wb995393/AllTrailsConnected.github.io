
# API scaffold

FastAPI is intentionally deferred until the network analysis outputs are stable.

Planned endpoints:
- GET /health
- GET /api/networks
- GET /api/components
- GET /api/candidates
- POST /api/scenarios

The API should read precomputed, validated results from PostGIS rather than rebuild graphs for every map request.
