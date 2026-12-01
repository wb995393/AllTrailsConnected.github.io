from __future__ import annotations

import json
import logging
from pathlib import Path

import fiona
import geopandas as gpd


ROOT = Path(__file__).resolve().parents[1]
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
LOG = logging.getLogger("export_osm_geojson")


def main() -> None:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"Project config not found: {CONFIG_PATH}")

    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        config = json.load(file)

    gpkg_path = ROOT / config.get("output_gpkg", "data/processed/la_river_osm.gpkg")
    output_dir = ROOT / config.get(
        "web_geojson_dir", "frontend/public/data/geojson"
    )
    layer_config = config.get("layers", {})

    if not gpkg_path.exists():
        raise FileNotFoundError(f"GeoPackage not found: {gpkg_path}")

    available_layers = set(fiona.listlayers(gpkg_path))
    output_dir.mkdir(parents=True, exist_ok=True)
    LOG.info("Reading existing GeoPackage: %s", gpkg_path)
    LOG.info("Writing frontend GeoJSON to: %s", output_dir)
    LOG.info("GeoPackage layers found: %s", sorted(available_layers))

    for config_key, output_name in OUTPUT_NAMES.items():
        layer_name = layer_config.get(config_key)
        if not layer_name:
            raise KeyError(
                f"Missing config entry config['layers']['{config_key}']"
            )

        output_path = output_dir / output_name
        if layer_name not in available_layers:
            raise ValueError(
                f"Expected layer '{layer_name}' for '{config_key}' was not found. "
                f"Available layers: {sorted(available_layers)}"
            )

        gdf = gpd.read_file(gpkg_path, layer=layer_name)
        if gdf.crs is None:
            raise ValueError(f"Layer '{layer_name}' has no CRS; cannot export safely.")

        # GeoJSON coordinates should be longitude/latitude (WGS 84).
        gdf = gdf.to_crs("EPSG:4326")
        if gdf.empty:
            # Preserve a valid, readable GeoJSON output for an empty layer.
            output_path.write_text(
                json.dumps({"type": "FeatureCollection", "features": []}),
                encoding="utf-8",
            )
        else:
            gdf.to_file(output_path, driver="GeoJSON", index=False)

        LOG.info(
            "Exported %s features from layer '%s' to %s",
            len(gdf),
            layer_name,
            output_path,
        )

    LOG.info("All three GeoJSON exports completed successfully.")


if __name__ == "__main__":
    main()

