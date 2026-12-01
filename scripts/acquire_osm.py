from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import truststore

# Initialize the platform trust store before importing OSMnx or acquisition code.
truststore.inject_into_ssl()

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from alltrails_connected.acquisition import acquire_osm_pilot

import fiona
import geopandas as gpd


CONFIG_PATH = ROOT / "config" / "project_config.json"

OUTPUT_NAMES = {
    "trails_and_paths": "osm_paths.geojson",
    "streets": "osm_streets.geojson",
    "parks": "osm_parks.geojson",
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
LOG = logging.getLogger("acquire_osm_geojson")


def export_gpkg_to_geojson() -> None:
    """Export the configured GeoPackage layers for the Leaflet frontend."""
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"Project config not found: {CONFIG_PATH}")

    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        config = json.load(file)

    gpkg_path = ROOT / config.get(
        "output_gpkg", "data/processed/la_river_osm.gpkg"
    )
    output_dir = ROOT / config.get(
        "web_geojson_dir", "frontend/public/data/geojson"
    )
    layer_config = config.get("layers", {})

    if not gpkg_path.exists():
        raise FileNotFoundError(
            f"Acquisition completed, but GeoPackage was not found: {gpkg_path}"
        )

    available_layers = set(fiona.listlayers(gpkg_path))
    output_dir.mkdir(parents=True, exist_ok=True)

    LOG.info("Reading newly created GeoPackage: %s", gpkg_path)
    LOG.info("Writing frontend GeoJSON files to: %s", output_dir)
    LOG.info("GeoPackage layers found: %s", sorted(available_layers))

    for config_key, output_name in OUTPUT_NAMES.items():
        layer_name = layer_config.get(config_key)

        if not layer_name:
            raise KeyError(
                f"Missing config entry config['layers']['{config_key}']"
            )

        if layer_name not in available_layers:
            raise ValueError(
                f"Expected GeoPackage layer '{layer_name}' for "
                f"'{config_key}' was not found. "
                f"Available layers: {sorted(available_layers)}"
            )

        output_path = output_dir / output_name
        gdf = gpd.read_file(gpkg_path, layer=layer_name)

        if gdf.crs is None:
            raise ValueError(
                f"Layer '{layer_name}' has no CRS; cannot export safely."
            )

        # GeoJSON uses WGS 84 longitude/latitude coordinates.
        gdf = gdf.to_crs("EPSG:4326")

        if gdf.empty:
            # Write a valid FeatureCollection even when a source layer is empty.
            output_path.write_text(
                json.dumps(
                    {"type": "FeatureCollection", "features": []},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        else:
            gdf.to_file(
                output_path,
                driver="GeoJSON",
                index=False,
                encoding="utf-8",
            )

        LOG.info(
            "Exported %s features from '%s' to: %s",
            len(gdf),
            layer_name,
            output_path,
        )

    LOG.info("All three GeoJSON exports completed successfully.")


def main() -> None:
    """Acquire OSM data, then export its GeoPackage layers for Leaflet."""
    LOG.info("Starting AllTrails Connected OSM acquisition.")

    # Step 1: Download/process OSM data and write the GeoPackage.
    result = acquire_osm_pilot()
    LOG.info("OSM acquisition completed. Result: %s", result)

    # Step 2: Export the GeoPackage produced by the acquisition step.
    LOG.info("Starting GeoPackage-to-GeoJSON export.")
    export_gpkg_to_geojson()

    LOG.info("Acquisition and GeoJSON export workflow completed successfully.")


if __name__ == "__main__":
    main()
