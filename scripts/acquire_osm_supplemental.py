from __future__ import annotations

import hashlib
import json
import logging
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import pandas as pd
import truststore

# Initialize Windows/platform trust before importing OSMnx.
truststore.inject_into_ssl()

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from alltrails_connected.config import PROJECT_ROOT, load_project_config
from alltrails_connected.acquisition import (
    _manifest_path,
    _query_osm_in_chunks,
    _safe_write_layer,
)

LOG = logging.getLogger("acquire_osm_supplemental")


def _write_geojson(
    gdf: gpd.GeoDataFrame,
    output_path: Path,
    working_crs: str,
    simplify_tolerance_m: float,
) -> dict:
    """Write a compact WGS84 GeoJSON file using an atomic temporary file."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_suffix(output_path.suffix + ".tmp")

    export_gdf = gdf.copy()

    if not export_gdf.empty:
        if export_gdf.crs is None:
            raise ValueError(
                f"Cannot export {output_path.name}: source layer has no CRS."
            )

        export_gdf = export_gdf.to_crs(working_crs)

        if simplify_tolerance_m > 0:
            export_gdf.geometry = export_gdf.geometry.simplify(
                tolerance=simplify_tolerance_m,
                preserve_topology=True,
            )

        export_gdf = export_gdf.to_crs("EPSG:4326")

    with temporary_path.open(
        "w",
        encoding="utf-8",
        newline="\n",
    ) as output_file:
        output_file.write(
            '{"type":"FeatureCollection","features":['
        )

        first_feature = True

        if not export_gdf.empty:
            for feature in export_gdf.iterfeatures(
                na="drop",
                drop_id=True,
            ):
                if not first_feature:
                    output_file.write(",")

                json.dump(
                    feature,
                    output_file,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                first_feature = False

        output_file.write("]}")

    temporary_path.replace(output_path)

    return {
        "feature_count": len(gdf),
        "output_file": _manifest_path(output_path),
        "crs": "EPSG:4326",
        "simplify_tolerance_m": simplify_tolerance_m,
    }


def main() -> None:
    cfg = load_project_config()

    study_cfg = cfg["study_area"]
    boundary_gpkg = PROJECT_ROOT / study_cfg["boundary_gpkg"]
    analysis_layer = study_cfg["analysis_area_layer"]
    working_crs = study_cfg.get(
        "working_crs",
        cfg.get("working_crs", "EPSG:26911"),
    )

    if not boundary_gpkg.exists():
        raise FileNotFoundError(
            f"Citywide boundary GeoPackage not found: {boundary_gpkg}"
        )

    # All supplemental outputs are deliberately separate from the
    # established citywide baseline and its 97 completed checkpoints.
    output_gpkg = (
        PROJECT_ROOT
        / "data"
        / "source"
        / "la_citywide_osm_supplemental.gpkg"
    )
    manifest_path = (
        PROJECT_ROOT
        / "data"
        / "processed"
        / "citywide_supplemental_acquisition_manifest.json"
    )
    checkpoint_dir = (
        PROJECT_ROOT
        / "data"
        / "processed"
        / "osm_checkpoints"
        / "citywide_supplemental"
    )
    geojson_dir = (
        PROJECT_ROOT
        / "data"
        / "geojson"
        / "citywide_supplemental"
    )

    # Query all barrier and entrance values, plus mapped pedestrian
    # crossing and traffic-control highway features.
    #
    # OSMnx treats this dictionary as OR conditions across keys.
    # Other tags attached to matching features are retained automatically.
    tags = {
        "barrier": True,
        "entrance": True,
        "highway": [
            "crossing",
            "traffic_signals",
            "stop",
            "give_way",
        ],
    }

    osm_cfg = cfg["osm"]
    grid_size_m = float(
        osm_cfg.get("query_grid_size_meters", 5000)
    )
    max_retries = int(
        osm_cfg.get("query_max_retries", 6)
    )
    retry_delay_seconds = float(
        osm_cfg.get("query_retry_delay_seconds", 15)
    )
    min_cell_size_m = float(
        osm_cfg.get("query_min_cell_size_meters", 1000)
    )
    timeout_seconds = int(
        osm_cfg.get("timeout_seconds", 300)
    )
    simplify_tolerance_m = float(
        cfg.get("web_export", {}).get("simplify_tolerance_m", 2.0)
    )

    if simplify_tolerance_m < 0:
        raise ValueError("GeoJSON simplification tolerance cannot be negative.")

    import osmnx as ox

    # Use an alternate Overpass instance for supplemental acquisition only.
    # OSMnx automatically appends /interpreter to this base URL.
    ox.settings.overpass_url = "https://overpass.private.coffee/api"

    ox.settings.timeout = timeout_seconds
    ox.settings.use_cache = True
    ox.settings.log_console = False

    LOG.info(
        "Using Overpass API endpoint: %s",
        ox.settings.overpass_url,
    )

    LOG.info("=" * 72)
    LOG.info("CITYWIDE SUPPLEMENTAL OSM ACQUISITION")
    LOG.info("=" * 72)
    LOG.info("Study area: %s", study_cfg["name"])
    LOG.info("Boundary GeoPackage: %s", boundary_gpkg)
    LOG.info("Analysis layer: %s", analysis_layer)
    LOG.info("Supplemental GeoPackage: %s", output_gpkg)
    LOG.info("Checkpoint directory: %s", checkpoint_dir)
    LOG.info("Tags: %s", tags)

    # Read the same authoritative analysis geometry as the baseline.
    analysis_gdf = gpd.read_file(
        boundary_gpkg,
        layer=analysis_layer,
    )

    if analysis_gdf.empty or analysis_gdf.crs is None:
        raise ValueError(
            f"Analysis layer '{analysis_layer}' is empty or has no CRS."
        )

    if (
        analysis_gdf.geometry.is_empty.any()
        or not analysis_gdf.geometry.is_valid.all()
    ):
        raise ValueError(
            f"Analysis layer '{analysis_layer}' contains invalid geometry."
        )

    analysis_gdf = analysis_gdf.to_crs(working_crs)
    analysis_geometry = analysis_gdf.geometry.union_all()

    if analysis_geometry.is_empty:
        raise ValueError("The citywide analysis geometry is empty.")

    # A unique signature prevents these queries from ever reusing the
    # baseline checkpoint files or checkpoints from a different query.
    signature_settings = {
        "purpose": "citywide_supplemental_barriers_entrances_crossings",
        "tags": tags,
        "working_crs": str(working_crs),
        "grid_size_m": grid_size_m,
        "min_cell_size_m": min_cell_size_m,
    }

    signature_hash = hashlib.sha256()
    signature_hash.update(analysis_geometry.wkb)
    signature_hash.update(
        json.dumps(
            signature_settings,
            sort_keys=True,
        ).encode("utf-8")
    )
    checkpoint_signature = signature_hash.hexdigest()

    LOG.info("Supplemental checkpoint signature: %s", checkpoint_signature)
    LOG.info(
        "Querying the analysis area using %.0f-meter grid cells.",
        grid_size_m,
    )

    features = _query_osm_in_chunks(
        corridor_projected=analysis_geometry,
        tags=tags,
        metric_crs=working_crs,
        grid_size_m=grid_size_m,
        max_retries=max_retries,
        retry_delay_seconds=retry_delay_seconds,
        min_cell_size_m=min_cell_size_m,
        checkpoint_dir=checkpoint_dir,
        checkpoint_signature=checkpoint_signature,
    )

    if features.empty:
        raise RuntimeError(
            "The supplemental OSM query returned no features. "
            "Check Overpass availability and the analysis boundary."
        )

    features = features.reset_index()

    if "element" not in features.columns:
        features["element"] = "unknown"

    # Create separate thematic layers. A single OSM element can appear in
    # more than one thematic layer if it carries multiple relevant tags.
    if "barrier" in features.columns:
        barriers = features.loc[features["barrier"].notna()].copy()
    else:
        barriers = features.iloc[0:0].copy()

    if "entrance" in features.columns:
        entrances = features.loc[features["entrance"].notna()].copy()
    else:
        entrances = features.iloc[0:0].copy()

    control_values = [
        "crossing",
        "traffic_signals",
        "stop",
        "give_way",
    ]

    if "highway" in features.columns:
        crossings_controls = features.loc[
            features["highway"].isin(control_values)
        ].copy()
    else:
        crossings_controls = features.iloc[0:0].copy()

    # Count unique source OSM features separately from thematic memberships.
    counts = {
        "osm_supplemental_all": len(features),
        "osm_barriers": len(barriers),
        "osm_entrances": len(entrances),
        "osm_crossings_controls": len(crossings_controls),
    }

    LOG.info("Supplemental feature counts: %s", counts)

    # Build in temporary locations. The final supplemental outputs are
    # promoted only after all GeoPackage and GeoJSON writes succeed.
    output_gpkg.parent.mkdir(parents=True, exist_ok=True)
    geojson_dir.mkdir(parents=True, exist_ok=True)

    temporary_gpkg = output_gpkg.with_name(
        output_gpkg.stem + ".building.gpkg"
    )
    temporary_geojson_dir = geojson_dir / ".supplemental_building"

    if temporary_gpkg.exists():
        temporary_gpkg.unlink()

    if temporary_geojson_dir.exists():
        shutil.rmtree(temporary_geojson_dir)

    temporary_geojson_dir.mkdir(parents=True, exist_ok=True)

    gpkg_layers = {
        "osm_supplemental_all": features,
        "osm_barriers": barriers,
        "osm_entrances": entrances,
        "osm_crossings_controls": crossings_controls,
    }

    for layer_name, layer_gdf in gpkg_layers.items():
        if layer_gdf.empty:
            LOG.warning(
                "No features returned for supplemental layer %s.",
                layer_name,
            )
            continue

        _safe_write_layer(
            layer_gdf,
            temporary_gpkg,
            layer_name,
        )

    geojson_exports = {}

    export_layers = {
        "osm_barriers.geojson": barriers,
        "osm_entrances.geojson": entrances,
        "osm_crossings_controls.geojson": crossings_controls,
    }

    for filename, layer_gdf in export_layers.items():
        geojson_exports[filename] = _write_geojson(
            layer_gdf,
            temporary_geojson_dir / filename,
            working_crs,
            simplify_tolerance_m,
        )

    manifest = {
        "project": cfg["project_name"],
        "study_area": study_cfg["name"],
        "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
        "source": "OpenStreetMap via OSMnx features_from_polygon",
        "attribution": "© OpenStreetMap contributors",
        "boundary_source_geopackage": _manifest_path(boundary_gpkg),
        "analysis_area_source_layer": analysis_layer,
        "working_crs": str(working_crs),
        "query_tags": tags,
        "query_strategy": {
            "method": "projected grid cells with recursive HTTP 413 subdivision",
            "initial_grid_size_meters": grid_size_m,
            "minimum_subdivision_size_meters": min_cell_size_m,
            "max_retries_per_request": max_retries,
            "retry_delay_seconds": retry_delay_seconds,
            "failed_requests": "fatal; acquisition stops rather than silently omitting areas",
            "checkpoint_signature": checkpoint_signature,
            "checkpoint_directory": _manifest_path(checkpoint_dir),
        },
        "output_geopackage": _manifest_path(output_gpkg),
        "geojson_directory": _manifest_path(geojson_dir),
        "feature_counts": counts,
        "geojson_exports": geojson_exports,
        "caveats": [
            "OSM feature coverage and tagging may be incomplete.",
            "Entrance values include all mapped entrance types; some may not be public pedestrian access points.",
            "Barrier features do not by themselves establish whether a route is impassable.",
            "Crossing and traffic-control features must be spatially associated with the street/path network before connectivity conclusions are made.",
            "A feature may appear in more than one thematic layer.",
            "These supplemental outputs do not modify the established citywide baseline GeoPackage or its checkpoints.",
        ],
    }

    # Promote completed supplemental outputs.
    temporary_gpkg.replace(output_gpkg)

    for temporary_file in temporary_geojson_dir.iterdir():
        if temporary_file.is_file():
            temporary_file.replace(geojson_dir / temporary_file.name)

    temporary_geojson_dir.rmdir()

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_manifest = manifest_path.with_suffix(
        manifest_path.suffix + ".tmp"
    )
    temporary_manifest.write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )
    temporary_manifest.replace(manifest_path)

    LOG.info("=" * 72)
    LOG.info("SUPPLEMENTAL OSM ACQUISITION COMPLETE")
    LOG.info("GeoPackage: %s", output_gpkg)
    LOG.info("GeoJSON directory: %s", geojson_dir)
    LOG.info("Manifest: %s", manifest_path)
    LOG.info("Feature counts: %s", counts)
    LOG.info("=" * 72)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )
    main()
