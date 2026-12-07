
"""
Export optimized supplemental OSM GeoJSON files for Leaflet.

Project:
    AllTrails Connected
    City of Los Angeles

Source:
    data/source/la_citywide_osm_supplemental.gpkg

Output:
    data/geojson/citywide_supplemental_web/

The original supplemental GeoPackage, acquisition checkpoints,
manifest, and full-resolution GeoJSON exports are not modified.
"""

from pathlib import Path
import logging
import os

import geopandas as gpd
import pandas as pd
import pyogrio


# ============================================================================
# PROJECT CONFIGURATION
# ============================================================================

ROOT = Path(__file__).resolve().parents[1]

SOURCE_GPKG = (
    ROOT
    / "data"
    / "source"
    / "la_citywide_osm_supplemental.gpkg"
)

OUTPUT_DIR = (
    ROOT
    / "data"
    / "geojson"
    / "citywide_supplemental_web"
)

WORKING_CRS = "EPSG:26911"
OUTPUT_CRS = "EPSG:4326"

# Geometry optimization
LINE_SIMPLIFY_TOLERANCE_M = 2.0
POLYGON_SIMPLIFY_TOLERANCE_M = 2.0

# Coordinate precision in the final GeoJSON.
COORDINATE_PRECISION = 6

# Preserve all records. This script filters attributes, not features.
DROP_NULL_ATTRIBUTES = True


# ============================================================================
# LAYER CONFIGURATION
# ============================================================================

# Each layer retains:
#   element, id
#   Relevant classification and accessibility attributes.
#
# Missing optional fields are simply skipped.
# The source GeoPackage remains unchanged.

EXPORT_LAYERS = {
    "osm_barriers": {
        "filename": "osm_barriers.geojson",
        "fields": [
            "element",
            "id",
            "barrier",
            "access",
            "access:conditional",
            "foot",
            "bicycle",
            "horse",
            "wheelchair",
            "motor_vehicle",
            "motorcar",
            "locked",
            "opening_hours",
            "width",
            "height",
            "maxheight",
            "maxwidth",
            "maxweight",
            "operator",
            "material",
            "fence_type",
            "entrance",
            "highway",
            "name",
            "ref",
            "description",
            "source",
        ],
    },

    "osm_entrances": {
        "filename": "osm_entrances.geojson",
        "fields": [
            "element",
            "id",
            "entrance",
            "access",
            "access:conditional",
            "foot",
            "bicycle",
            "wheelchair",
            "barrier",
            "width",
            "height",
            "locked",
            "opening_hours",
            "level",
            "indoor",
            "name",
            "ref",
            "description",
            "source",
        ],
    },

    "osm_crossings_controls": {
        "filename": "osm_crossings_controls.geojson",
        "fields": [
            "element",
            "id",
            "highway",
            "crossing",
            "crossing:signals",
            "crossing:island",
            "crossing:markings",
            "traffic_signals",
            "traffic_signals:direction",
            "button_operated",
            "tactile_paving",
            "kerb",
            "kerb:height",
            "kerb:lowered",
            "wheelchair",
            "bicycle",
            "foot",
            "ref",
            "name",
            "description",
            "source",
        ],
    },
}


# ============================================================================
# LOGGING
# ============================================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

LOG = logging.getLogger(__name__)


# ============================================================================
# ATTRIBUTE FILTERING
# ============================================================================

def select_attributes(gdf, requested_fields):
    """
    Keep only requested attributes that actually exist in the source.

    Geometry is preserved separately by GeoPandas.
    """

    geometry_column = gdf.geometry.name

    available_fields = [
        field
        for field in requested_fields
        if field in gdf.columns and field != geometry_column
    ]

    missing_fields = [
        field
        for field in requested_fields
        if field not in gdf.columns
    ]

    if missing_fields:
        LOG.info(
            "Optional source fields not present: %s",
            ", ".join(missing_fields),
        )

    if not {"element", "id"}.issubset(available_fields):
        raise ValueError(
            "Required OSM identifier fields element and id "
            "are missing."
        )

    result = gdf[available_fields + [geometry_column]].copy()

    return result, available_fields


# ============================================================================
# ATTRIBUTE CLEANUP
# ============================================================================

def clean_attributes(gdf, fields):
    """
    Convert unsupported or missing property values into
    GeoJSON-compatible values.
    """

    for field in fields:

        if field not in gdf.columns:
            continue

        # Convert pandas nullable values to ordinary Python-compatible
        # missing values before writing GeoJSON.
        if pd.api.types.is_object_dtype(gdf[field]):
            gdf[field] = gdf[field].where(
                gdf[field].notna(),
                None,
            )

        if DROP_NULL_ATTRIBUTES:
            # Individual null properties are retained as null by default.
            # Removing entire features with null attributes is prohibited.
            pass

    return gdf


# ============================================================================
# GEOMETRY OPTIMIZATION
# ============================================================================

def optimize_geometries(gdf):
    """
    Simplify only line and polygon geometries in metric CRS.

    Point geometries are retained.

    Topology preservation is enabled for line and polygon simplification.
    """

    geom_types = gdf.geometry.geom_type

    line_mask = geom_types.isin([
        "LineString",
        "MultiLineString",
    ])

    polygon_mask = geom_types.isin([
        "Polygon",
        "MultiPolygon",
    ])

    line_count = int(line_mask.sum())
    polygon_count = int(polygon_mask.sum())
    point_count = int(geom_types.isin(["Point", "MultiPoint"]).sum())

    LOG.info(
        "Geometry counts before optimization: "
        "points=%s, lines=%s, polygons=%s",
        f"{point_count:,}",
        f"{line_count:,}",
        f"{polygon_count:,}",
    )

    if LINE_SIMPLIFY_TOLERANCE_M > 0 and line_count:

        gdf.loc[line_mask, "geometry"] = (
            gdf.loc[line_mask, "geometry"].simplify(
                LINE_SIMPLIFY_TOLERANCE_M,
                preserve_topology=True,
            )
        )

    if POLYGON_SIMPLIFY_TOLERANCE_M > 0 and polygon_count:

        gdf.loc[polygon_mask, "geometry"] = (
            gdf.loc[polygon_mask, "geometry"].simplify(
                POLYGON_SIMPLIFY_TOLERANCE_M,
                preserve_topology=True,
            )
        )

    return gdf


# ============================================================================
# EXPORT AND VALIDATION
# ============================================================================

def export_layer(source_layer, config):
    """
    Export one optimized supplemental OSM layer.

    The temporary file is validated before replacing the final file.
    """

    LOG.info("=" * 75)
    LOG.info("Processing: %s", source_layer)

    output_path = OUTPUT_DIR / config["filename"]

    temporary_path = OUTPUT_DIR / (
        output_path.stem + ".tmp.geojson"
    )

    # ------------------------------------------------------------------------
    # Read source
    # ------------------------------------------------------------------------

    LOG.info("Reading source layer.")

    gdf = gpd.read_file(
        SOURCE_GPKG,
        layer=source_layer,
        engine="pyogrio",
    )

    source_count = len(gdf)

    LOG.info("Source features: %s", f"{source_count:,}")

    if source_count == 0:
        raise ValueError(
            f"Source layer is empty: {source_layer}"
        )

    if gdf.crs is None:
        raise ValueError(
            f"Missing source CRS: {source_layer}"
        )

    if gdf.crs.to_epsg() != 4326:
        raise ValueError(
            f"Unexpected source CRS for {source_layer}: {gdf.crs}"
        )

    # ------------------------------------------------------------------------
    # Validate source identifiers and geometries
    # ------------------------------------------------------------------------

    if not {"element", "id"}.issubset(gdf.columns):
        raise ValueError(
            f"Missing OSM identifiers in {source_layer}"
        )

    if gdf[["element", "id"]].isna().any(axis=1).any():
        raise ValueError(
            f"Missing OSM identifiers in {source_layer}"
        )

    if gdf.geometry.isna().any():
        raise ValueError(
            f"Null geometries found in {source_layer}"
        )

    if gdf.geometry.is_empty.any():
        raise ValueError(
            f"Empty geometries found in {source_layer}"
        )

    source_ids = set(
        zip(
            gdf["element"].astype(str),
            gdf["id"].astype(str),
        )
    )

    if len(source_ids) != source_count:
        raise ValueError(
            f"Duplicate OSM identifiers in source layer: "
            f"{source_layer}"
        )

    # ------------------------------------------------------------------------
    # Select attributes
    # ------------------------------------------------------------------------

    gdf, retained_fields = select_attributes(
        gdf,
        config["fields"],
    )

    LOG.info(
        "Retained attributes (%s): %s",
        len(retained_fields),
        ", ".join(retained_fields),
    )

    gdf = clean_attributes(
        gdf,
        retained_fields,
    )

    # ------------------------------------------------------------------------
    # Project to metric CRS
    # ------------------------------------------------------------------------

    gdf = gdf.to_crs(WORKING_CRS)

    # ------------------------------------------------------------------------
    # Simplify geometries
    # ------------------------------------------------------------------------

    gdf = optimize_geometries(gdf)

    # ------------------------------------------------------------------------
    # Return to WGS84
    # ------------------------------------------------------------------------

    gdf = gdf.to_crs(OUTPUT_CRS)

    # ------------------------------------------------------------------------
    # Write temporary GeoJSON
    # ------------------------------------------------------------------------

    if temporary_path.exists():
        temporary_path.unlink()

    LOG.info("Writing optimized temporary GeoJSON.")

    gdf.to_file(
        temporary_path,
        driver="GeoJSON",
        engine="pyogrio",
        index=False,
        RFC7946="YES",
        COORDINATE_PRECISION=COORDINATE_PRECISION,
    )

    if not temporary_path.exists():
        raise RuntimeError(
            f"Temporary export was not created: {temporary_path}"
        )

    # ------------------------------------------------------------------------
    # Validate exported GeoJSON
    # ------------------------------------------------------------------------

    LOG.info("Validating temporary GeoJSON.")

    check = gpd.read_file(
        temporary_path,
        engine="pyogrio",
    )

    if len(check) != source_count:
        raise ValueError(
            f"Feature count mismatch: {source_layer}. "
            f"Source={source_count:,}; "
            f"Export={len(check):,}"
        )

    if check.crs is None or check.crs.to_epsg() != 4326:
        raise ValueError(
            f"Export CRS validation failed: {source_layer}"
        )

    if check[["element", "id"]].isna().any(axis=1).any():
        raise ValueError(
            f"Exported OSM identifiers are missing: {source_layer}"
        )

    if check.geometry.isna().any() or check.geometry.is_empty.any():
        raise ValueError(
            f"Exported geometry validation failed: {source_layer}"
        )

    exported_ids = set(
        zip(
            check["element"].astype(str),
            check["id"].astype(str),
        )
    )

    if exported_ids != source_ids:
        raise ValueError(
            f"OSM identifier mismatch after export: {source_layer}"
        )

    # ------------------------------------------------------------------------
    # Replace output only after validation
    # ------------------------------------------------------------------------

    os.replace(
        temporary_path,
        output_path,
    )

    file_size_mb = output_path.stat().st_size / (1024 * 1024)

    # ------------------------------------------------------------------------
    # Attribute completeness report
    # ------------------------------------------------------------------------

    attribute_counts = {}

    for field in retained_fields:

        attribute_counts[field] = int(
            gdf[field].notna().sum()
        )

    LOG.info("Export successful: %s", output_path.name)
    LOG.info("Feature count: %s", f"{source_count:,}")
    LOG.info("File size: %.2f MB", file_size_mb)

    return {
        "layer": source_layer,
        "filename": output_path.name,
        "features": source_count,
        "size_mb": round(file_size_mb, 2),
        "retained_fields": retained_fields,
        "attribute_counts": attribute_counts,
        "status": "PASS",
    }


# ============================================================================
# MAIN
# ============================================================================

def main():

    print("\n" + "=" * 75)
    print("ALLTRAILS CONNECTED")
    print("WEB-OPTIMIZED SUPPLEMENTAL OSM EXPORT")
    print("=" * 75)

    if not SOURCE_GPKG.exists():
        raise FileNotFoundError(
            f"Supplemental source GeoPackage not found:\n{SOURCE_GPKG}"
        )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    LOG.info("Source: %s", SOURCE_GPKG)
    LOG.info("Output: %s", OUTPUT_DIR)

    results = []

    for source_layer, config in EXPORT_LAYERS.items():

        result = export_layer(
            source_layer,
            config,
        )

        results.append(result)

    # ------------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------------

    total_features = sum(
        item["features"] for item in results
    )

    total_size_mb = sum(
        item["size_mb"] for item in results
    )

    print("\n" + "=" * 75)
    print("WEB EXPORT SUMMARY")
    print("=" * 75)

    for item in results:

        print(f"\n{item['layer']}")

        print(f"  File: {item['filename']}")

        print(f"  Features: {item['features']:,}")

        print(f"  Size: {item['size_mb']:.2f} MB")

        print(f"  Retained fields: {len(item['retained_fields'])}")

        print(f"  Status: {item['status']}")

        print("  Attribute completeness:")

        for field, count in item["attribute_counts"].items():

            if count:
                print(
                    f"    {field}: {count:,} "
                    f"({count / item['features'] * 100:.1f}%)"
                )

    print("\n" + "-" * 75)

    print(f"TOTAL FEATURES: {total_features:,}")

    print(f"TOTAL WEB EXPORT SIZE: {total_size_mb:.2f} MB")

    print(f"OUTPUT DIRECTORY: {OUTPUT_DIR}")

    print("\n" + "=" * 75)
    print("WEB-OPTIMIZED EXPORT COMPLETE")
    print("=" * 75)


if __name__ == "__main__":
    main()
