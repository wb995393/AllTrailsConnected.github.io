# AllTrails Connected — update and verification report

## Files included

- `scripts/acquire_osm.py`
- `src/alltrails_connected/acquisition.py`
- `index.html`
- `config/project_config.json`

## Changes applied

1. The acquisition module now defaults to the repository-root `data/geojson/` directory, matching the root-level Leaflet page.
2. The existing OSM acquisition, retry, recursive HTTP 413 subdivision, feature preparation, and GeoPackage-writing logic has been retained.
3. The wrapper now calls `acquire_osm_pilot()` once. It no longer performs a second GeoPackage-to-GeoJSON export.
4. Leaflet now requests only `osm_paths.geojson`, `osm_streets.geojson`, and `osm_parks.geojson`. The unsupported `osm_protected_areas.geojson` request, styling branch, and legend item have been removed. Protected-area features remain in the parks export as in the original acquisition design.
5. Optional simplification is applied only to the web GeoJSON copy, in the configured projected CRS. The source GeoPackage is not simplified or rewritten by the export helper. The default tolerance is 2 metres; set `web_export.simplify_tolerance_m` to `0.0` to disable it.
6. The OSM basemap is added immediately when the map initializes.
7. Feature totals are read from each successfully loaded Leaflet layer, avoiding index misalignment if a requested GeoJSON file fails.

## Verification performed

- Python syntax compilation passed for `acquisition.py` and `acquire_osm.py`.
- `project_config.json` parsed successfully as JSON.
- Leaflet JavaScript passed `node --check`.
- Cross-file consistency checks passed: the three Leaflet filenames match the three acquisition export filenames; configured paths match the root static site; the wrapper contains no second exporter; the acquisition module has one exporter definition and one call.
- A synthetic GeoPackage test exercised the real GeoJSON export helper. It successfully produced all three FeatureCollections, retained feature counts, reprojected coordinates to WGS 84 longitude/latitude, and left the source GeoPackage present.

## Not yet verified

The full live OSM acquisition was not run. That requires your local `alltrails_env`, network access to Nominatim/Overpass, and the project environment. The Leaflet page was syntax-checked but not launched in a browser against your actual acquired GeoJSON. After replacing the files in your local project, run:

```powershell
conda activate alltrails_env
python scripts/acquire_osm.py
```

Then check:

```powershell
Get-ChildItem .\data\geojson\osm_*.geojson |
    Select-Object Name,
        @{Name="Size_MB";Expression={[math]::Round($_.Length / 1MB, 2)}}
```

Expected outputs:

- `data/geojson/osm_paths.geojson`
- `data/geojson/osm_streets.geojson`
- `data/geojson/osm_parks.geojson`

The configured source GeoPackage path is `data/source/la_river_osm.gpkg`.
