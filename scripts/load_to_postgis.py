
from __future__ import annotations
import os
import sys
from pathlib import Path

import geopandas as gpd
from dotenv import load_dotenv
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise SystemExit("DATABASE_URL is missing. Copy .env.example to .env and configure it.")

gpkg = ROOT / "data" / "processed" / "la_river_osm.gpkg"
if not gpkg.exists():
    raise SystemExit(f"GeoPackage not found: {gpkg}. Run scripts/acquire_osm.py first.")

engine = create_engine(DATABASE_URL)

layers = {
    "osm_trails_paths": "osm_trails_paths",
    "osm_streets": "osm_streets",
    "osm_parks": "osm_parks"
}

for source_layer, table_name in layers.items():
    try:
        gdf = gpd.read_file(gpkg, layer=source_layer)
    except Exception as exc:
        print(f"Skipping {source_layer}: {exc}")
        continue
    if gdf.empty:
        print(f"Skipping empty layer: {source_layer}")
        continue
    gdf.to_postgis(
        name=table_name,
        con=engine,
        schema="source",
        if_exists="replace",
        index=False
    )
    print(f"Loaded source.{table_name}: {len(gdf):,} rows")

print("PostGIS load complete.")
