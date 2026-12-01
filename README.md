
# AllTrails Connected — Los Angeles River pilot

A starter geospatial engineering project for identifying opportunities to connect fragmented recreational trail networks through existing and potential pedestrian, bicycle, and street infrastructure.

## Architecture

- **Development:** PyCharm + Jupyter
- **Environment:** Conda (`environment.yml`)
- **Spatial storage:** PostgreSQL + PostGIS (optional in the first acquisition run)
- **Processing:** Python, GeoPandas, Shapely, OSMnx, NetworkX, Pandas
- **Initial application direction:** FastAPI + React (scaffolded as a future phase)
- **Pilot:** Los Angeles River corridor

## Important scope and data caveats

This starter acquires a reproducible **OSM-based pilot extract** and creates a local GeoPackage. It does not yet build a fully integrated multimodal graph, certify legal access, or establish that geometrically nearby networks are physically connected. Those are later analysis stages.

OpenStreetMap data is community-maintained and may be incomplete or incorrectly tagged. Review access restrictions, crossings, bridges, private property, vertical separation, and field conditions before treating any candidate as a valid route. Check source-specific licensing and attribution requirements before redistributing data or using it in a commercial product. Do not scrape or reuse proprietary AllTrails data without authorization.

## Quick start

1. Install Miniconda or Anaconda.
2. From this project directory:

   ```bash
   conda env create -f environment.yml
   conda activate alltrails-connected
   python -m pip install -e .
   ```

3. Copy `.env.example` to `.env` and fill in PostGIS connection values if using a database.
4. Run the acquisition script:

   ```bash
   python scripts/acquire_osm_geojson.py
   ```

5. Open `notebooks/01_data_acquisition_and_inventory.ipynb` in Jupyter or PyCharm.

The first run downloads OSM data for a named corridor using OSMnx and writes a GeoPackage under `data/processed/`. The script also writes a run manifest. Network access and the Overpass service are required.

## PostGIS setup

Create a database and enable PostGIS:

```sql
CREATE DATABASE alltrails_connected;
\c alltrails_connected
CREATE EXTENSION postgis;
\i sql/00_initialize_postgis.sql
```

Set `DATABASE_URL` in `.env`, for example:

```text
postgresql+psycopg://postgres:YOUR_PASSWORD@localhost:5432/alltrails_connected
```

Then upload the GeoPackage layers:

```bash
python scripts/load_to_postgis.py
```

The loader is deliberately separate from acquisition so the project can be explored without PostgreSQL installed. Run `sql/00_initialize_postgis.sql` while connected to the database first; it creates the project schemas.

## Project layout

```text
AllTrailsConnected/
├── config/
├── data/
│   ├── raw/
│   ├── staging/
│   └── processed/
├── notebooks/
├── scripts/
├── src/alltrails_connected/
├── api/
├── app/frontend/
├── tests/
└── docs/
```

## Initial layers

The OSM acquisition script requests:
- recreational paths and trails (`highway=path/track/footway/...`, with tags retained)
- streets and roads (for later pedestrian/bicycle filtering)
- bicycle infrastructure (`highway=cycleway`, plus bicycle-related tags)
- parks and green spaces (`leisure=park`, `landuse=grass/recreation_ground`, `boundary=protected_area` where mapped)

These are raw candidate features, not authoritative access determinations. The notebook inventories tags and geometry types before any network construction.

## Reproducibility

- All geographic outputs use EPSG:4326 in the initial GeoPackage to preserve OSM coordinates.
- Metric calculations must reproject to a suitable local projected CRS. The pilot configuration uses EPSG:26911 (NAD83 / UTM zone 11N) as a working CRS for the Los Angeles area.
- Each acquisition run records timestamp, boundary, source, and feature counts in `data/processed/acquisition_manifest.json`.
- Do not commit `.env`, large raw data, credentials, or local database dumps.

## Next implementation milestones

1. Validate and refine the pilot boundary and OSM extract.
2. Add LA River Trail official GIS service ingestion after inspecting its current schema and terms.
3. Standardize trail, pedestrian, bicycle, and street edges into separate layers.
4. Build graph topology with explicit transfer nodes; do not connect networks solely by proximity.
5. Generate candidate connections and quantify component/mileage changes.
6. Expose precomputed results through FastAPI and build the React map UI.
