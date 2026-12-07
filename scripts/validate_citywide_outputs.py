from pathlib import Path
import pyogrio

# ---------------------------------------------------------
# PROJECT PATHS
# ---------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]

GPKG_PATH = (
    PROJECT_ROOT
    / "data"
    / "source"
    / "la_citywide_osm.gpkg"
)

GEOJSON_DIR = (
    PROJECT_ROOT
    / "data"
    / "geojson"
    / "citywide"
)

EXPECTED_GPKG = {
    "osm_trails_paths": 314544,
    "osm_parks": 6080,
    "osm_streets": 174829,
}

EXPECTED_GEOJSON = {
    "osm_paths.geojson": 314544,
    "osm_streets.geojson": 174829,
    "osm_parks.geojson": 6080,
    "la_city_boundary.geojson": 1,
}

# ---------------------------------------------------------
# VALIDATE GEOPACKAGE
# ---------------------------------------------------------

print("\n" + "=" * 65)
print("CITYWIDE GEOPACKAGE VALIDATION")
print("=" * 65)

if not GPKG_PATH.exists():
    raise FileNotFoundError(GPKG_PATH)

layers = pyogrio.list_layers(GPKG_PATH)

print("\nGeoPackage:", GPKG_PATH)
print("File size (MB):", round(GPKG_PATH.stat().st_size / 1024**2, 2))

gpkg_layer_names = {layer[0] for layer in layers}

for layer_name, expected_count in EXPECTED_GPKG.items():

    if layer_name not in gpkg_layer_names:
        print(f"\nFAIL: Missing layer {layer_name}")
        continue

    info = pyogrio.read_info(
        GPKG_PATH,
        layer=layer_name
    )

    actual_count = info["features"]

    print(f"\nLayer: {layer_name}")
    print("Features:", actual_count)
    print("CRS:", info["crs"])
    print("Geometry:", info["geometry_type"])

    if actual_count == expected_count:
        print("Feature count: PASS")
    else:
        print(
            f"Feature count: FAIL "
            f"(expected {expected_count:,})"
        )

# ---------------------------------------------------------
# VALIDATE GEOJSON EXPORTS
# ---------------------------------------------------------

print("\n" + "=" * 65)
print("CITYWIDE GEOJSON VALIDATION")
print("=" * 65)

for filename, expected_count in EXPECTED_GEOJSON.items():

    path = GEOJSON_DIR / filename

    print(f"\nFile: {filename}")

    if not path.exists():
        print("FAIL: File not found")
        continue

    print("Size (MB):", round(path.stat().st_size / 1024**2, 2))

    try:
        info = pyogrio.read_info(path)

        actual_count = info["features"]

        print("Features:", actual_count)
        print("CRS:", info["crs"])
        print("Geometry:", info["geometry_type"])

        if actual_count == expected_count:
            print("Feature count: PASS")
        else:
            print(
                f"Feature count: FAIL "
                f"(expected {expected_count:,})"
            )

        if info["crs"] and "4326" in str(info["crs"]):
            print("Coordinate system: PASS")
        else:
            print("Coordinate system: CHECK")

    except Exception as exc:
        print("FAIL: Could not read file")
        print("Error:", exc)

print("\n" + "=" * 65)
print("VALIDATION COMPLETE")
print("=" * 65)
