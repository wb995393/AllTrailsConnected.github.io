
"""
Export supplemental citywide OSM layers to web-ready GeoJSON.

Project: AllTrails Connected
Study area: City of Los Angeles

Source:
    data/source/la_citywide_osm_supplemental.gpkg

Outputs:
    data/geojson/citywide_supplemental/

Layers:
    osm_barriers
    osm_entrances
    osm_crossings_controls

The source GeoPackage and acquisition checkpoints are never modified.
"""

from pathlib import Path
import logging
import os

import geopandas as gpd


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
    / "citywide_supplemental"
)

WORKING_CRS = "EPSG:26911"
OUTPUT_CRS = "EPSG:4326"

SIMPLIFY_TOLERANCE_M = 2.0

# Only specialized layers are exported for the web map.
# The combined supplemental layer remains in the source GeoPackage.

EXPORT_LAYERS = {
    "osm_barriers": "osm_barriers.geojson",
    "osm_entrances": "osm_entrances.geojson",
    "osm_crossings_controls": "osm_crossings_controls.geojson",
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
# EXPORT FUNCTION
# ============================================================================

def export_layer(
    source_gpkg: Path,
    source_layer: str,
    output_path: Path,
    simplify_tolerance_m: float = 2.0,
) -> dict:
    """
    Export one supplemental GeoPackage layer to web-ready GeoJSON.

    Processing:
        1. Read the source GeoPackage layer.
        2. Validate required OSM identifiers.
        3. Validate source CRS and geometries.
        4. Reproject to the metric working CRS.
        5. Simplify geometries.
        6. Reproject to WGS84.
        7. Write GeoJSON to a temporary file.
        8. Validate the exported file.
        9. Replace the final output file.

    Returns:
        Dictionary containing export statistics.
    """

    LOG.info("-" * 75)
    LOG.info("Exporting layer: %s", source_layer)

    # ------------------------------------------------------------------------
    # Read source layer
    # ------------------------------------------------------------------------

    gdf = gpd.read_file(
        source_gpkg,
        layer=source_layer,
    )

    source_count = len(gdf)

    LOG.info("Source features: %s", f"{source_count:,}")

    if source_count == 0:
        raise ValueError(
            f"Source layer contains no features: {source_layer}"
        )

    # ------------------------------------------------------------------------
    # Validate required OSM identifier fields
    # ------------------------------------------------------------------------

    required_fields = {"element", "id"}

    missing_fields = required_fields - set(gdf.columns)

    if missing_fields:
        raise ValueError(
            f"{source_layer} is missing required fields: "
            f"{sorted(missing_fields)}"
        )

    missing_ids = int(
        gdf[["element", "id"]].isna().any(axis=1).sum()
    )

    if missing_ids:
        raise ValueError(
            f"{source_layer} contains {missing_ids:,} "
            "features with missing OSM identifiers."
        )

    # ------------------------------------------------------------------------
    # Validate source CRS
    # ------------------------------------------------------------------------

    if gdf.crs is None:
        raise ValueError(
            f"Source layer has no defined CRS: {source_layer}"
        )

    LOG.info("Source CRS: %s", gdf.crs)

    # ------------------------------------------------------------------------
    # Validate geometries
    # ------------------------------------------------------------------------

    null_geometries = int(gdf.geometry.isna().sum())

    empty_geometries = int(gdf.geometry.is_empty.sum())

    if null_geometries:
        raise ValueError(
            f"{source_layer} contains {null_geometries:,} "
            "null geometries."
        )

    if empty_geometries:
        raise ValueError(
            f"{source_layer} contains {empty_geometries:,} "
            "empty geometries."
        )

    geometry_counts = (
        gdf.geometry.geom_type.value_counts().to_dict()
    )

    LOG.info("Geometry types: %s", geometry_counts)

    # ------------------------------------------------------------------------
    # Reproject to metric working CRS
    # ------------------------------------------------------------------------

    if gdf.crs.to_string() != WORKING_CRS:
        gdf = gdf.to_crs(WORKING_CRS)

    LOG.info("Working CRS: %s", WORKING_CRS)

    # ------------------------------------------------------------------------
    # Simplify geometries
    # ------------------------------------------------------------------------

    if simplify_tolerance_m > 0:
        LOG.info(
            "Simplifying geometries with %.2f-meter tolerance.",
            simplify_tolerance_m,
        )

        gdf.geometry = gdf.geometry.simplify(
            tolerance=simplify_tolerance_m,
            preserve_topology=True,
        )

    # ------------------------------------------------------------------------
    # Reproject to WGS84
    # ------------------------------------------------------------------------

    gdf = gdf.to_crs(OUTPUT_CRS)

    LOG.info("Output CRS: %s", OUTPUT_CRS)

    # ------------------------------------------------------------------------
    # Prepare output directory
    # ------------------------------------------------------------------------

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary_path = output_path.with_name(
        output_path.stem + ".tmp.geojson"
    )

    # ------------------------------------------------------------------------
    # Write temporary GeoJSON
    # ------------------------------------------------------------------------

    LOG.info("Writing temporary GeoJSON: %s", temporary_path.name)

    if temporary_path.exists():
        temporary_path.unlink()

    gdf.to_file(
        temporary_path,
        driver="GeoJSON",
        index=False,
        engine="pyogrio",
    )

    if not temporary_path.exists():
        raise RuntimeError(
            f"Temporary GeoJSON was not created: {temporary_path}"
        )

    # ------------------------------------------------------------------------
    # Read back and validate exported GeoJSON
    # ------------------------------------------------------------------------

    check = gpd.read_file(temporary_path)

    exported_count = len(check)

    if exported_count != source_count:
        raise ValueError(
            f"Feature count mismatch for {source_layer}: "
            f"source={source_count:,}, "
            f"exported={exported_count:,}"
        )

    if check.crs is None:
        raise ValueError(
            f"Exported GeoJSON has no CRS: {source_layer}"
        )

    if check.crs.to_epsg() != 4326:
        raise ValueError(
            f"Exported GeoJSON CRS is not EPSG:4326: "
            f"{check.crs}"
        )

    exported_missing_ids = int(
        check[["element", "id"]].isna().any(axis=1).sum()
    )

    if exported_missing_ids:
        raise ValueError(
            f"Exported GeoJSON contains "
            f"{exported_missing_ids:,} missing OSM identifiers."
        )

    exported_null_geometries = int(
        check.geometry.isna().sum()
    )

    exported_empty_geometries = int(
        check.geometry.is_empty.sum()
    )

    if exported_null_geometries or exported_empty_geometries:
        raise ValueError(
            f"Invalid exported geometries in {source_layer}: "
            f"null={exported_null_geometries:,}, "
            f"empty={exported_empty_geometries:,}"
        )

    # ------------------------------------------------------------------------
    # Replace final output only after successful validation
    # ------------------------------------------------------------------------

    os.replace(
        temporary_path,
        output_path,
    )

    file_size_mb = output_path.stat().st_size / (1024 * 1024)

    LOG.info("Export successful: %s", output_path.name)
    LOG.info("Features: %s", f"{exported_count:,}")
    LOG.info("File size: %.2f MB", file_size_mb)

    return {
        "layer": source_layer,
        "output": str(output_path.relative_to(ROOT)),
        "features": exported_count,
        "file_size_mb": round(file_size_mb, 2),
        "crs": OUTPUT_CRS,
        "geometry_types": geometry_counts,
        "status": "PASS",
    }


# ============================================================================
# MAIN
# ============================================================================

def main():

    print("\n" + "=" * 75)
    print("ALLTRAILS CONNECTED")
    print("CITYWIDE SUPPLEMENTAL OSM GEOJSON EXPORT")
    print("=" * 75)

    # ------------------------------------------------------------------------
    # Validate source
    # ------------------------------------------------------------------------

    if not SOURCE_GPKG.exists():
        raise FileNotFoundError(
            f"Supplemental GeoPackage not found:\n{SOURCE_GPKG}"
        )

    LOG.info("Source GeoPackage: %s", SOURCE_GPKG)
    LOG.info("Output directory: %s", OUTPUT_DIR)

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    # ------------------------------------------------------------------------
    # Export each specialized layer
    # ------------------------------------------------------------------------

    results = []

    for source_layer, output_filename in EXPORT_LAYERS.items():

        output_path = OUTPUT_DIR / output_filename

        result = export_layer(
            source_gpkg=SOURCE_GPKG,
            source_layer=source_layer,
            output_path=output_path,
            simplify_tolerance_m=SIMPLIFY_TOLERANCE_M,
        )

        results.append(result)

    # ------------------------------------------------------------------------
    # Final summary
    # ------------------------------------------------------------------------

    total_features = sum(
        result["features"] for result in results
    )

    total_size_mb = sum(
        result["file_size_mb"] for result in results
    )

    print("\n" + "=" * 75)
    print("SUPPLEMENTAL GEOJSON EXPORT SUMMARY")
    print("=" * 75)

    for result in results:

        print(f"\n{result['layer']}")

        print(f"  Output: {result['output']}")

        print(f"  Features: {result['features']:,}")

        print(f"  Size: {result['file_size_mb']:.2f} MB")

        print(f"  CRS: {result['crs']}")

        print(f"  Status: {result['status']}")

    print("\n" + "-" * 75)

    print(f"TOTAL EXPORTED FEATURES: {total_features:,}")

    print(f"TOTAL GEOJSON SIZE: {total_size_mb:.2f} MB")

    print(f"OUTPUT DIRECTORY: {OUTPUT_DIR}")

    print("\n" + "=" * 75)
    print("SUPPLEMENTAL GEOJSON EXPORT COMPLETE")
    print("=" * 75)


if __name__ == "__main__":
    main()
