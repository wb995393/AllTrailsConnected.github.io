from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import osmnx as ox
import pandas as pd

from .config import PROJECT_ROOT, load_project_config

LOG = logging.getLogger(__name__)


def _manifest_path(path: Path) -> str:
    """Return a project-relative path when possible, otherwise an absolute path."""
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def _query_osm_polygon_with_retry(
    polygon,
    tags: dict,
    metric_crs,
    *,
    max_retries: int = 3,
    retry_delay_seconds: float = 5.0,
    min_cell_size_m: float = 1000.0,
) -> list[gpd.GeoDataFrame]:
    """
    Query one projected polygon. Retry transient failures and recursively
    subdivide polygons when Overpass rejects a request with HTTP 413.

    Returns a list because a large polygon may need to be split into
    multiple successful Overpass requests.
    """
    import time
    from shapely.geometry import box
    from osmnx._errors import InsufficientResponseError

    polygon_wgs84 = (
        gpd.GeoSeries([polygon], crs=metric_crs)
        .to_crs("EPSG:4326")
        .iloc[0]
    )

    for attempt in range(1, max_retries + 1):
        try:
            result = ox.features_from_polygon(
                polygon_wgs84,
                tags=tags
            )
            return [result] if result is not None and not result.empty else []

        except InsufficientResponseError:
            LOG.info(
                "No matching OSM features in this query cell. "
                "Recording an empty result and continuing."
            )
            return []

        except Exception as exc:
            error_text = str(exc)
            is_payload_too_large = (
                "413" in error_text
                or "Request Entity Too Large" in error_text
            )

            if is_payload_too_large:
                minx, miny, maxx, maxy = polygon.bounds
                width = maxx - minx
                height = maxy - miny

                if max(width, height) <= min_cell_size_m:
                    raise RuntimeError(
                        "Overpass returned HTTP 413 even after reducing "
                        f"the query polygon to approximately {max(width, height):.0f} m. "
                        "Reduce the initial grid size or use another Overpass endpoint."
                    ) from exc

                midx = (minx + maxx) / 2
                midy = (miny + maxy) / 2
                bounds = [
                    (minx, miny, midx, midy),
                    (midx, miny, maxx, midy),
                    (minx, midy, midx, maxy),
                    (midx, midy, maxx, maxy),
                ]

                LOG.warning(
                    "Overpass rejected a query with HTTP 413. "
                    "Subdividing this cell and querying smaller pieces."
                )

                pieces = []
                for bounds_tuple in bounds:
                    piece = polygon.intersection(box(*bounds_tuple))
                    if not piece.is_empty and piece.area > 0:
                        pieces.extend(
                            _query_osm_polygon_with_retry(
                                piece,
                                tags,
                                metric_crs,
                                max_retries=max_retries,
                                retry_delay_seconds=retry_delay_seconds,
                                min_cell_size_m=min_cell_size_m,
                            )
                        )
                return pieces

            if attempt == max_retries:
                raise RuntimeError(
                    f"OSM query failed after {max_retries} attempts: {exc}"
                ) from exc

            wait_seconds = retry_delay_seconds * attempt
            LOG.warning(
                "OSM query failed (attempt %s/%s): %s. Retrying in %.1f seconds.",
                attempt,
                max_retries,
                exc,
                wait_seconds,
            )
            time.sleep(wait_seconds)

    return []


def _query_osm_in_chunks(
    corridor_projected,
    tags: dict,
    metric_crs,
    *,
    grid_size_m: float = 5000.0,
    max_retries: int = 6,
    retry_delay_seconds: float = 15.0,
    min_cell_size_m: float = 1000.0,
    checkpoint_dir: Path | None = None,
    checkpoint_signature: str | None = None,
) -> gpd.GeoDataFrame:
    """Query OSM grid cells with persistent, resumable checkpoints."""

    import hashlib
    import json
    import math
    import pickle

    from shapely.geometry import box

    def save_metadata(path: Path, data: dict) -> None:
        temporary_path = path.with_suffix(".tmp")

        temporary_path.write_text(
            json.dumps(data, indent=2),
            encoding="utf-8",
        )

        temporary_path.replace(path)

    if grid_size_m <= 0:
        raise ValueError("grid_size_m must be greater than zero.")

    if max_retries < 1:
        raise ValueError("max_retries must be at least 1.")

    if retry_delay_seconds < 0:
        raise ValueError("retry_delay_seconds cannot be negative.")

    if min_cell_size_m <= 0:
        raise ValueError("min_cell_size_m must be greater than zero.")

    if checkpoint_dir is not None:
        checkpoint_dir.mkdir(parents=True, exist_ok=True)

        metadata_path = checkpoint_dir / "checkpoint_metadata.json"

        if metadata_path.exists():
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

            if metadata.get("signature") != checkpoint_signature:
                raise RuntimeError(
                    "Existing OSM checkpoints do not match the current "
                    "study area, tags, CRS, or grid settings. "
                    f"Archive or remove this checkpoint directory before "
                    f"starting a new acquisition: {checkpoint_dir}"
                )
        else:
            metadata = {
                "signature": checkpoint_signature,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "grid_size_m": grid_size_m,
                "working_crs": str(metric_crs),
                "status": "in_progress",
            }

        save_metadata(metadata_path, metadata)

    minx, miny, maxx, maxy = corridor_projected.bounds

    x_steps = math.ceil((maxx - minx) / grid_size_m)
    y_steps = math.ceil((maxy - miny) / grid_size_m)

    total_cells = x_steps * y_steps

    LOG.info(
        "Querying corridor in %s potential grid cells (%.0f m initial cell size).",
        total_cells,
        grid_size_m,
    )

    feature_parts = []
    queried_cells = 0
    completed_cells = 0
    resumed_cells = 0

    for x_index in range(x_steps):
        for y_index in range(y_steps):

            cell = box(
                minx + x_index * grid_size_m,
                miny + y_index * grid_size_m,
                min(minx + (x_index + 1) * grid_size_m, maxx),
                min(miny + (y_index + 1) * grid_size_m, maxy),
            )

            clipped_cell = cell.intersection(corridor_projected)

            if clipped_cell.is_empty or clipped_cell.area == 0:
                continue

            queried_cells += 1

            checkpoint_path = None

            if checkpoint_dir is not None:
                checkpoint_path = (
                    checkpoint_dir /
                    f"cell_{x_index:03d}_{y_index:03d}.pkl"
                )

            # Reuse a previously completed cell.
            if checkpoint_path is not None and checkpoint_path.exists():

                with checkpoint_path.open("rb") as checkpoint_file:
                    cached_parts = pickle.load(checkpoint_file)

                feature_parts.extend(cached_parts)
                resumed_cells += 1
                completed_cells += 1

                LOG.info(
                    "Resuming: skipped completed grid cell %s of %s "
                    "(%s cells restored from checkpoints).",
                    queried_cells,
                    total_cells,
                    resumed_cells,
                )

                continue

            LOG.info(
                "Querying grid cell %s of %s...",
                queried_cells,
                total_cells,
            )

            parts = _query_osm_polygon_with_retry(
                clipped_cell,
                tags,
                metric_crs,
                max_retries=max_retries,
                retry_delay_seconds=retry_delay_seconds,
                min_cell_size_m=min_cell_size_m,
            )

            # Save even empty results: an empty cell is still completed.
            if checkpoint_path is not None:
                temporary_checkpoint = checkpoint_path.with_suffix(".tmp")

                with temporary_checkpoint.open("wb") as checkpoint_file:
                    pickle.dump(parts, checkpoint_file, protocol=pickle.HIGHEST_PROTOCOL)

                temporary_checkpoint.replace(checkpoint_path)

            feature_parts.extend(parts)
            completed_cells += 1

            LOG.info(
                "Completed grid cell %s of %s. "
                "Features returned: %s. Checkpoint saved.",
                queried_cells,
                total_cells,
                sum(len(part) for part in parts),
            )

        if checkpoint_dir is not None:
            metadata_path = checkpoint_dir / "checkpoint_metadata.json"
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["status"] = "queries_complete"
            metadata["completed_cells"] = completed_cells
            metadata["resumed_cells"] = resumed_cells
            metadata["completed_at_utc"] = datetime.now(timezone.utc).isoformat()

            save_metadata(metadata_path, metadata)

    LOG.info(
        "Grid processing complete: %s cells completed; %s restored from checkpoints.",
        completed_cells,
        resumed_cells,
    )

    if not feature_parts:
        return gpd.GeoDataFrame(
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
            crs="EPSG:4326",
        )

    combined = gpd.GeoDataFrame(
        pd.concat(feature_parts, axis=0),
        geometry="geometry",
        crs=feature_parts[0].crs,
    )

    combined = combined[
        ~combined.index.duplicated(keep="first")
    ]

    LOG.info(
        "Retrieved %s unique OSM features from %s populated query results.",
        len(combined),
        len(feature_parts),
    )

    return combined


def _safe_write_layer(
    gdf: gpd.GeoDataFrame,
    output_path: Path,
    layer: str
) -> int:
    """Write a non-empty GeoDataFrame as a GeoPackage layer."""

    if gdf is None or gdf.empty:
        LOG.warning("No features returned for layer %s", layer)
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)

    mode = "w" if not output_path.exists() else "a"

    # Work on a copy so the original GeoDataFrame is not modified.
    gdf = gdf.copy()

    # Avoid collision with the GeoPackage's internal FID primary key.
    fid_columns = [
        column
        for column in gdf.columns
        if str(column).casefold() == "fid"
    ]

    if fid_columns:
        rename_mapping = {
            column: f"source_{column}"
            for column in fid_columns
        }
        gdf = gdf.rename(columns=rename_mapping)

    # GeoPackage field names are case-insensitive.
    # Preserve duplicate OSM attributes by giving conflicting fields
    # unique names rather than dropping their values.
    used_names = set()
    unique_columns = []
    renamed_columns = []

    for column in gdf.columns:
        original_name = str(column)
        candidate = original_name
        suffix = 2

        while candidate.casefold() in used_names:
            candidate = f"{original_name}_{suffix}"
            suffix += 1

        used_names.add(candidate.casefold())
        unique_columns.append(candidate)

        if candidate != original_name:
            renamed_columns.append(
                (original_name, candidate)
            )

    if renamed_columns:
        LOG.warning(
            "Renamed duplicate fields for GeoPackage layer %s: %s",
            layer,
            renamed_columns
        )

    gdf.columns = unique_columns

    gdf.to_file(
        output_path,
        layer=layer,
        driver="GPKG",
        mode=mode,
        index=False
    )

    LOG.info(
        "Successfully wrote %s records to GeoPackage layer %s",
        len(gdf),
        layer
    )

    return len(gdf)


def _export_gpkg_layers_to_geojson(
    gpkg_path: Path,
    output_dir: Path,
    layer_config: dict,
    simplify_tolerance_m: float = 2.0,
    working_crs: str = "EPSG:26911",
) -> dict:
    """Export configured GeoPackage layers as optimized WGS84 GeoJSON.

    The source GeoPackage is never modified.

    Web export optimizations:
    - Simplifies geometries in a projected CRS.
    - Omits null-valued attributes from individual GeoJSON features.
    - Preserves all populated OSM attributes.
    - Writes features incrementally to reduce memory overhead.
    - Uses compact JSON serialization.
    """

    import fiona

    output_dir.mkdir(parents=True, exist_ok=True)

    available_layers = (
        set(fiona.listlayers(str(gpkg_path)))
        if gpkg_path.exists()
        else set()
    )

    exports = {
        "osm_paths.geojson": layer_config["trails_and_paths"],
        "osm_streets.geojson": layer_config["streets"],
        "osm_parks.geojson": layer_config["parks"],
    }

    export_manifest = {}

    for filename, gpkg_layer in exports.items():

        output_path = output_dir / filename
        temporary_path = output_path.with_suffix(
            output_path.suffix + ".tmp"
        )

        LOG.info(
            "Exporting GeoPackage layer '%s' to '%s'...",
            gpkg_layer,
            output_path,
        )

        gdf = None
        source_crs = None
        feature_count = 0

        if gpkg_layer not in available_layers:

            LOG.warning(
                "GeoPackage layer '%s' does not exist; "
                "exporting an empty FeatureCollection.",
                gpkg_layer,
            )

        else:

            gdf = gpd.read_file(
                gpkg_path,
                layer=gpkg_layer,
            )

            if gdf.crs is None:
                raise ValueError(
                    f"GeoPackage layer '{gpkg_layer}' has no "
                    "defined CRS. Cannot safely export it."
                )

            source_crs = str(gdf.crs)
            feature_count = len(gdf)

            if not gdf.empty and simplify_tolerance_m > 0:

                gdf = gdf.to_crs(working_crs)

                gdf.geometry = gdf.geometry.simplify(
                    tolerance=simplify_tolerance_m,
                    preserve_topology=True,
                )

            # Leaflet requires WGS84 longitude/latitude coordinates.
            gdf = gdf.to_crs("EPSG:4326")

        # Write the FeatureCollection incrementally.
        # na="drop" omits null properties but preserves populated OSM tags.
        with temporary_path.open(
            "w",
            encoding="utf-8",
            newline="\n",
        ) as output_file:

            output_file.write(
                '{"type":"FeatureCollection","features":['
            )

            if gdf is not None and not gdf.empty:

                first_feature = True

                for feature in gdf.iterfeatures(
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

        # Replace the existing file only after a successful export.
        temporary_path.replace(output_path)

        export_manifest[filename] = {
            "source_layer": gpkg_layer,
            "feature_count": feature_count,
            "output_file": _manifest_path(output_path),
            "crs": "EPSG:4326",
            "source_crs": source_crs,
            "simplify_tolerance_m": simplify_tolerance_m,
            "null_attributes_omitted": True,
        }

        size_mb = output_path.stat().st_size / (1024 * 1024)

        LOG.info(
            "Exported %s features to %s (%.2f MB)",
            f"{feature_count:,}",
            output_path,
            size_mb,
        )

    return export_manifest



def _export_boundary_layer_to_geojson(
    gpkg_path: Path,
    layer_name: str,
    output_path: Path,
    working_crs: str = "EPSG:26911",
) -> dict:
    """Export one boundary layer as compact WGS84 GeoJSON."""
    import fiona

    if layer_name not in set(fiona.listlayers(str(gpkg_path))):
        raise ValueError(
            f"Required boundary layer '{layer_name}' is missing from {gpkg_path}."
        )

    gdf = gpd.read_file(gpkg_path, layer=layer_name)

    if gdf.empty or gdf.crs is None:
        raise ValueError(
            f"Boundary layer '{layer_name}' is empty or has no CRS."
        )

    source_crs = str(gdf.crs)
    gdf = gdf.to_crs(working_crs).to_crs("EPSG:4326")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_suffix(output_path.suffix + ".tmp")

    with temporary_path.open("w", encoding="utf-8", newline="\n") as output_file:
        output_file.write('{"type":"FeatureCollection","features":[')
        first_feature = True

        for feature in gdf.iterfeatures(na="drop", drop_id=True):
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
        "source_layer": layer_name,
        "feature_count": len(gdf),
        "output_file": _manifest_path(output_path),
        "crs": "EPSG:4326",
        "source_crs": source_crs,
    }


def acquire_osm_citywide(
    config_path: str | Path | None = None,
) -> dict:
    """
    Acquire OSM paths, streets, and parks across the City of Los Angeles
    plus its configured external analysis buffer.

    The official city boundary and analysis buffer are read from the
    previously validated boundary GeoPackage. OSM requests are tiled,
    retried, and recursively subdivided after HTTP 413 responses.
    """
    # ------------------------------------------------------------
    # 1. Load configuration and validate paths
    # ------------------------------------------------------------
    cfg = load_project_config(config_path)

    if "study_area" not in cfg:
        raise KeyError(
            "Missing 'study_area' configuration. Add the citywide "
            "study_area block before running this acquisition."
        )

    study_cfg = cfg["study_area"]
    boundary_gpkg = PROJECT_ROOT / study_cfg["boundary_gpkg"]
    analysis_layer = study_cfg["analysis_area_layer"]
    boundary_layer = study_cfg["boundary_layer"]
    buffer_ring_layer = study_cfg["buffer_ring_layer"]

    out = PROJECT_ROOT / cfg["output_gpkg"]
    manifest_path = PROJECT_ROOT / cfg["manifest_path"]
    web_geojson_dir = PROJECT_ROOT / cfg.get(
        "web_geojson_dir",
        "data/geojson",
    )

    working_crs = study_cfg.get(
        "working_crs",
        cfg.get("working_crs", "EPSG:26911"),
    )
    buffer_distance_m = float(study_cfg["buffer_distance_m"])

    web_export_config = cfg.get("web_export", {})
    simplify_tolerance_m = float(
        web_export_config.get("simplify_tolerance_m", 2.0)
    )

    if not 0 <= simplify_tolerance_m < float("inf"):
        raise ValueError(
            "web_export.simplify_tolerance_m must be a finite, non-negative number."
        )

    if not boundary_gpkg.exists():
        raise FileNotFoundError(
            f"City boundary GeoPackage not found: {boundary_gpkg}"
        )

    if not out.parent.exists():
        out.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------
    # 2. Read and validate the authoritative analysis geometry
    # ------------------------------------------------------------
    import fiona

    available_boundary_layers = set(fiona.listlayers(str(boundary_gpkg)))
    required_boundary_layers = {
        boundary_layer,
        buffer_ring_layer,
        analysis_layer,
    }
    missing_layers = required_boundary_layers - available_boundary_layers

    if missing_layers:
        raise ValueError(
            "Boundary GeoPackage is missing required layers: "
            + ", ".join(sorted(missing_layers))
        )

    city_boundary = gpd.read_file(
        boundary_gpkg,
        layer=boundary_layer,
    )
    buffer_ring = gpd.read_file(
        boundary_gpkg,
        layer=buffer_ring_layer,
    )
    analysis_area = gpd.read_file(
        boundary_gpkg,
        layer=analysis_layer,
    )

    for layer_name, gdf in (
        (boundary_layer, city_boundary),
        (buffer_ring_layer, buffer_ring),
        (analysis_layer, analysis_area),
    ):
        if gdf.empty or gdf.crs is None:
            raise ValueError(
                f"Boundary layer '{layer_name}' is empty or has no CRS."
            )
        if gdf.geometry.is_empty.any() or not gdf.geometry.is_valid.all():
            raise ValueError(
                f"Boundary layer '{layer_name}' contains empty or invalid geometry."
            )

    city_boundary = city_boundary.to_crs(working_crs)
    buffer_ring = buffer_ring.to_crs(working_crs)
    analysis_area = analysis_area.to_crs(working_crs)

    city_geometry = city_boundary.geometry.union_all()
    buffer_geometry = buffer_ring.geometry.union_all()
    analysis_geometry = analysis_area.geometry.union_all()

    if analysis_geometry.is_empty:
        raise ValueError("The citywide analysis geometry is empty.")

    # Confirm that the configured analysis area contains the city boundary.
    uncovered_city_area = city_geometry.difference(analysis_geometry).area
    if uncovered_city_area > 1.0:
        raise ValueError(
            "The analysis area does not fully contain the city boundary "
            f"({uncovered_city_area:.2f} square meters fall outside it)."
        )

    ox.settings.timeout = int(
        cfg["osm"].get("timeout_seconds", 300)
    )
    ox.settings.use_cache = True
    ox.settings.log_console = False

    LOG.info("Starting citywide Los Angeles OSM acquisition.")
    LOG.info("Boundary GeoPackage: %s", boundary_gpkg)
    LOG.info("Analysis layer: %s", analysis_layer)
    LOG.info("Working CRS: %s", working_crs)
    LOG.info(
        "City area: %.2f sq mi",
        city_geometry.area / 2589988.110336,
    )
    LOG.info(
        "Analysis area including buffer: %.2f sq mi",
        analysis_geometry.area / 2589988.110336,
    )
    LOG.info("Configured external buffer: %.3f meters", buffer_distance_m)

    # ------------------------------------------------------------
    # 3. Define OSM feature tags
    # ------------------------------------------------------------
    # Preserve the existing OSM tag coverage and layer semantics.
    # The trails_and_paths layer continues to contain all queried
    # highway features; the streets layer remains a subset.
    tags = {
        "highway": [
            "path",
            "track",
            "footway",
            "cycleway",
            "pedestrian",
            "steps",
            "bridleway",
            "living_street",
            "residential",
            "tertiary",
            "secondary",
            "primary",
            "unclassified",
            "service",
        ],
        "leisure": [
            "park",
            "nature_reserve",
        ],
        "landuse": [
            "grass",
            "recreation_ground",
            "forest",
        ],
        "boundary": [
            "protected_area",
        ],
    }

    # ------------------------------------------------------------
    # 4. Retrieve features in manageable projected grid cells
    # ------------------------------------------------------------
    grid_size_m = float(
        cfg["osm"].get("query_grid_size_meters", 5000)
    )
    max_retries = int(
        cfg["osm"].get("query_max_retries", 3)
    )
    retry_delay_seconds = float(
        cfg["osm"].get("query_retry_delay_seconds", 5)
    )
    min_cell_size_m = float(
        cfg["osm"].get("query_min_cell_size_meters", 1000)
    )

    LOG.info(
        "Querying OSM across the citywide analysis area using %.0f-meter cells.",
        grid_size_m,
    )

    import hashlib

    checkpoint_dir = (
            PROJECT_ROOT /
            "data" /
            "processed" /
            "osm_checkpoints" /
            "citywide"
    )

    # Identify the exact study area and query settings.
    # Hash the geometry directly to avoid creating a large WKB hex string.
    signature_settings = {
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
            "The citywide OSM query returned no features. "
            "Check Overpass availability and the analysis boundary."
        )

    LOG.info("Retrieved %s unique OSM features.", f"{len(features):,}")

    # ------------------------------------------------------------
    # 5. Prepare feature inventory and thematic layers
    # ------------------------------------------------------------
    features = features.reset_index()

    if "element" not in features.columns:
        features["element"] = "unknown"

    if "highway" in features.columns:
        highway = features.loc[features["highway"].notna()].copy()
    else:
        highway = features.iloc[0:0].copy()

    parks_mask = pd.Series(False, index=features.index)

    for column, values in (
        ("leisure", ["park", "nature_reserve"]),
        ("landuse", ["grass", "recreation_ground", "forest"]),
        ("boundary", ["protected_area"]),
    ):
        if column in features.columns:
            parks_mask |= features[column].isin(values)

    parks = features.loc[parks_mask].copy()

    street_values = [
        "living_street",
        "residential",
        "tertiary",
        "secondary",
        "primary",
        "unclassified",
        "service",
    ]

    if not highway.empty and "highway" in highway.columns:
        streets = highway.loc[
            highway["highway"].isin(street_values)
        ].copy()
    else:
        streets = highway.iloc[0:0].copy()

    counts = {
        "osm_all_features": len(features),
        "osm_highway_features": len(highway),
        "osm_trails_paths": len(highway),
        "osm_parks": len(parks),
        "osm_streets": len(streets),
    }

    LOG.info("OSM feature counts: %s", counts)

    # ------------------------------------------------------------
    # 6. Build a new GeoPackage without overwriting the pilot data
    # ------------------------------------------------------------
    # Write to a temporary GeoPackage first. The previous output is
    # replaced only after all layers and web exports have succeeded.
    temporary_gpkg = out.with_name(out.stem + ".building.gpkg")

    if temporary_gpkg.exists():
        temporary_gpkg.unlink()

    boundary_outputs = {
        boundary_layer: city_boundary,
        buffer_ring_layer: buffer_ring,
        analysis_layer: analysis_area,
    }

    for layer_name, gdf in boundary_outputs.items():
        _safe_write_layer(gdf, temporary_gpkg, layer_name)

    osm_layers = cfg["layers"]

    for key in ("trails_and_paths", "parks", "streets"):
        layer_name = osm_layers[key]
        gdf = {
            "trails_and_paths": highway,
            "parks": parks,
            "streets": streets,
        }[key]

        if not gdf.empty:
            _safe_write_layer(gdf, temporary_gpkg, layer_name)
        else:
            LOG.warning("No OSM features returned for layer %s.", layer_name)

    # ------------------------------------------------------------
    # 7. Export web GeoJSON files to a temporary directory
    # ------------------------------------------------------------
    temporary_export_dir = web_geojson_dir / ".citywide_building"

    if temporary_export_dir.exists():
        import shutil
        shutil.rmtree(temporary_export_dir)

    temporary_export_dir.mkdir(parents=True, exist_ok=True)

    geojson_exports = _export_gpkg_layers_to_geojson(
        gpkg_path=temporary_gpkg,
        output_dir=temporary_export_dir,
        layer_config=osm_layers,
        simplify_tolerance_m=simplify_tolerance_m,
        working_crs=working_crs,
    )

    boundary_export = _export_boundary_layer_to_geojson(
        gpkg_path=temporary_gpkg,
        layer_name=boundary_layer,
        output_path=temporary_export_dir / "la_city_boundary.geojson",
        working_crs=working_crs,
    )

    # ------------------------------------------------------------
    # 8. Create manifest
    # ------------------------------------------------------------
    manifest = {
        "project": cfg["project_name"],
        "study_area": study_cfg["name"],
        "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
        "source": "OpenStreetMap via OSMnx features_from_polygon",
        "attribution": "© OpenStreetMap contributors",
        "boundary_source_geopackage": _manifest_path(boundary_gpkg),
        "boundary_source_layer": boundary_layer,
        "analysis_area_source_layer": analysis_layer,
        "working_crs": working_crs,
        "study_area_metrics": {
            "city_area_sqmi": round(
                city_geometry.area / 2589988.110336, 2
            ),
            "buffer_ring_area_sqmi": round(
                buffer_geometry.area / 2589988.110336, 2
            ),
            "analysis_area_sqmi": round(
                analysis_geometry.area / 2589988.110336, 2
            ),
            "external_buffer_distance_m": buffer_distance_m,
        },
        "osm_query_strategy": {
            "method": "projected grid cells with recursive HTTP 413 subdivision",
            "initial_grid_size_meters": grid_size_m,
            "minimum_subdivision_size_meters": min_cell_size_m,
            "max_retries_per_request": max_retries,
            "retry_delay_seconds": retry_delay_seconds,
            "failed_requests": (
                "fatal; acquisition stops rather than silently omitting areas"
            ),
        },
        "output_geopackage": _manifest_path(out),
        "web_geojson_directory": _manifest_path(web_geojson_dir),
        "web_export": {
            "simplify_tolerance_m": simplify_tolerance_m,
            "working_crs": working_crs,
        },
        "feature_counts": counts,
        "web_geojson_exports": geojson_exports,
        "city_boundary_geojson_export": boundary_export,
        "caveats": [
            "OSM feature coverage and tagging may be incomplete.",
            "Feature proximity does not establish legal or physical connectivity.",
            "The analysis area includes the city boundary and configured external buffer.",
            "The trails_and_paths layer retains the existing behavior of containing all queried highway features; the streets layer is a subset.",
            "Review access, crossings, bridges, barriers, and source licensing before publication.",
        ],
    }

    # ------------------------------------------------------------
    # 9. Promote completed outputs
    # ------------------------------------------------------------
    out.parent.mkdir(parents=True, exist_ok=True)
    web_geojson_dir.mkdir(parents=True, exist_ok=True)

    # Replace the citywide GeoPackage. The original river pilot file is
    # preserved because the citywide output has a different configured path.
    temporary_gpkg.replace(out)

    for temporary_file in temporary_export_dir.iterdir():
        if temporary_file.is_file():
            temporary_file.replace(web_geojson_dir / temporary_file.name)

    temporary_export_dir.rmdir()

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )

    LOG.info("Wrote citywide GeoPackage: %s", out)
    LOG.info("Wrote web GeoJSON files to: %s", web_geojson_dir)
    LOG.info(
        "Citywide acquisition complete. Total OSM features: %s",
        f"{counts['osm_all_features']:,}",
    )

    return manifest


# Backward-compatible alias for any existing code importing the old name.
def acquire_osm_pilot(
    config_path: str | Path | None = None,
) -> dict:
    """Backward-compatible entry point; now runs citywide acquisition."""
    return acquire_osm_citywide(config_path=config_path)
