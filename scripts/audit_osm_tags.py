
from pathlib import Path

import pandas as pd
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

LAYERS = [
    "osm_trails_paths",
    "osm_parks",
]

CANDIDATE_TAGS = [
    "highway",
    "footway",
    "sidewalk",
    "sidewalk:left",
    "sidewalk:right",
    "sidewalk:both",
    "surface",
    "smoothness",
    "width",
    "incline",
    "wheelchair",
    "access",
    "foot",
    "bicycle",
    "horse",
    "lit",
    "sac_scale",
    "step_count",
    "crossing",
    "crossing:island",
    "kerb",
    "tactile_paving",
    "barrier",
    "entrance",
    "traffic_signals",
    "cycleway",
    "segregated",
    "leisure",
    "landuse",
    "boundary",
    "route",
    "network",
]


# ---------------------------------------------------------
# VALIDATION
# ---------------------------------------------------------

if not GPKG_PATH.exists():
    raise FileNotFoundError(GPKG_PATH)

print("\n" + "=" * 75)
print("CITYWIDE OSM TAG AUDIT")
print("=" * 75)

print("GeoPackage:", GPKG_PATH)
print(
    "File size:",
    round(GPKG_PATH.stat().st_size / 1024**2, 2),
    "MB",
)

for layer_name in LAYERS:

    print("\n" + "=" * 75)
    print(f"LAYER: {layer_name}")
    print("=" * 75)

    info = pyogrio.read_info(
        GPKG_PATH,
        layer=layer_name,
    )

    fields = list(info["fields"])

    print("Features:", info["features"])
    print("\nAVAILABLE ATTRIBUTE FIELDS:")

    for field in fields:
        print("  ", field)

    # Match candidate tags without assuming
    # field names have consistent capitalization.
    field_lookup = {
        str(field).casefold(): field
        for field in fields
    }

    selected_columns = [
        field_lookup[tag.casefold()]
        for tag in CANDIDATE_TAGS
        if tag.casefold() in field_lookup
    ]

    if not selected_columns:
        print("\nNo candidate tag fields found.")
        continue

    # Read attributes only, without geometries.
    df = pyogrio.read_dataframe(
        GPKG_PATH,
        layer=layer_name,
        columns=selected_columns,
        read_geometry=False,
    )

    print("\nTAG VALUE INVENTORY:")

    for column in selected_columns:

        series = df[column]

        populated = int(series.notna().sum())
        missing = int(series.isna().sum())

        print("\n" + "-" * 60)
        print(f"TAG: {column}")
        print("Populated:", f"{populated:,}")
        print("Missing:", f"{missing:,}")

        if populated == 0:
            continue

        counts = (
            series.dropna()
            .astype(str)
            .value_counts()
            .head(25)
        )

        print("Most common values:")

        for value, count in counts.items():
            print(f"  {value}: {count:,}")

print("\n" + "=" * 75)
print("OSM TAG AUDIT COMPLETE")
print("=" * 75)
