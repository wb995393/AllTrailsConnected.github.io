
from pathlib import Path
import json

import geopandas as gpd


PROJECT_ROOT = Path(__file__).resolve().parents[1]

GPKG = (
    PROJECT_ROOT
    / "data"
    / "source"
    / "la_citywide_osm_supplemental.gpkg"
)

GEOJSON_DIR = (
    PROJECT_ROOT
    / "data"
    / "geojson"
    / "citywide_supplemental"
)

MANIFEST = (
    PROJECT_ROOT
    / "data"
    / "processed"
    / "citywide_supplemental_acquisition_manifest.json"
)

EXPECTED = {
    "osm_supplemental_all": 195304,
    "osm_barriers": 89718,
    "osm_entrances": 2288,
    "osm_crossings_controls": 103332,
}


def main():
    print("=" * 70)
    print("CITYWIDE SUPPLEMENTAL OSM VALIDATION")
    print("=" * 70)

    assert GPKG.exists(), f"Missing GeoPackage: {GPKG}"
    assert MANIFEST.exists(), f"Missing manifest: {MANIFEST}"
    assert GEOJSON_DIR.exists(), f"Missing GeoJSON directory: {GEOJSON_DIR}"

    print(f"\nGeoPackage: {GPKG}")
    print(f"Size: {GPKG.stat().st_size / (1024 * 1024):,.2f} MB")

    layers = gpd.list_layers(GPKG)
    print("\nGeoPackage layers:")
    print(layers)

    for layer, expected_count in EXPECTED.items():
        print(f"\nLayer: {layer}")

        gdf = gpd.read_file(GPKG, layer=layer)

        print(f"Features: {len(gdf):,}")
        print(f"CRS: {gdf.crs}")
        print(f"Geometry types: {gdf.geom_type.value_counts().to_dict()}")
        print(f"Null geometries: {gdf.geometry.isna().sum():,}")
        print(f"Empty geometries: {gdf.geometry.is_empty.sum():,}")

        assert len(gdf) == expected_count, (
            f"Unexpected feature count for {layer}"
        )
        assert gdf.crs is not None, f"Missing CRS for {layer}"
        assert not gdf.geometry.isna().any(), (
            f"Null geometries found in {layer}"
        )

        print("GeoPackage validation: PASS")

        geojson_path = GEOJSON_DIR / f"{layer}.geojson"

        if geojson_path.exists():
            with geojson_path.open(
                "r", encoding="utf-8"
            ) as file:
                geojson = json.load(file)

            geojson_count = len(geojson["features"])

            print(f"GeoJSON features: {geojson_count:,}")

            assert geojson_count == expected_count, (
                f"GeoJSON count mismatch for {layer}"
            )

            print("GeoJSON validation: PASS")
        else:
            print(f"WARNING: Missing GeoJSON: {geojson_path}")

    with MANIFEST.open("r", encoding="utf-8") as file:
        manifest = json.load(file)

    print("\nManifest loaded successfully.")
    print(f"Manifest keys: {list(manifest.keys())}")

    print("\n" + "=" * 70)
    print("SUPPLEMENTAL VALIDATION COMPLETE")
    print("=" * 70)


if __name__ == "__main__":
    main()
