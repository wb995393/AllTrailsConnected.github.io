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
    max_retries: int = 3,
    retry_delay_seconds: float = 5.0,
    min_cell_size_m: float = 1000.0,
) -> gpd.GeoDataFrame:
    """
    Retrieve OSM features by querying a projected corridor in grid cells.

    The complete corridor is retained. If a cell still produces an HTTP 413,
    that cell is recursively subdivided. Non-413 failures are retried and
    ultimately raised rather than silently producing an incomplete dataset.
    """
    import math
    from shapely.geometry import box

    if grid_size_m <= 0:
        raise ValueError("grid_size_m must be greater than zero.")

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
            LOG.info(
                "Querying corridor grid cell %s of %s...",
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
            feature_parts.extend(parts)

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

    # Adjacent query cells can return the same OSM element. OSMnx indexes
    # elements by (element type, OSM ID), so retain one copy of each.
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

    gdf.to_file(
        output_path,
        layer=layer,
        driver="GPKG",
        mode=mode,
        index=False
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


def acquire_osm_pilot(
    config_path: str | Path | None = None
) -> dict:
    """
    Download an OSM feature inventory within a 0.5-mile
    corridor surrounding the Los Angeles River.

    Retrieve the named river geometry through Nominatim,
    buffer it in a projected CRS, and retrieve thematic
    OSM features through Overpass using OSMnx.

    This is an initial inventory extract, not a final
    routable multimodal graph.
    """

    # ------------------------------------------------------------
    # 1. Load configuration
    # ------------------------------------------------------------

    cfg = load_project_config(config_path)

    place = cfg["place_query"]

    out = PROJECT_ROOT / cfg["output_gpkg"]

    # This project serves the root-level index.html directly from GitHub Pages,
    # so its GeoJSON assets belong in the repository-root data/geojson folder.
    web_geojson_dir = PROJECT_ROOT / cfg.get(
        "web_geojson_dir",
        "data/geojson",
    )

    web_export_config = cfg.get("web_export", {})
    simplify_tolerance_m = float(
        web_export_config.get("simplify_tolerance_m", 2.0)
    )
    if not 0 <= simplify_tolerance_m < float("inf"):
        raise ValueError(
            "web_export.simplify_tolerance_m must be a finite, non-negative number."
        )
    web_export_working_crs = cfg.get("working_crs", "EPSG:26911")

    ox.settings.timeout = int(
        cfg["osm"].get("timeout_seconds", 300)
    )

    ox.settings.use_cache = True
    ox.settings.log_console = False

    # ------------------------------------------------------------
    # 2. Define search corridor
    # ------------------------------------------------------------

    BUFFER_MILES = 0.5
    BUFFER_METERS = BUFFER_MILES * 1609.344

    river_query = "Los Angeles River, California, USA"

    LOG.info(
        "Locating river geometry: %s",
        river_query
    )

    # which_result=1 selects the first Nominatim result
    # without requiring it to be a polygon.

    river_result = ox.geocode_to_gdf(
        river_query,
        which_result=1
    )

    if river_result.empty:
        raise RuntimeError(
            "Nominatim returned no results for the Los Angeles River."
        )

    # Record the geocoder result for verification.
    display_name = str(
        river_result.iloc[0].get("display_name", "")
    )

    LOG.info(
        "Nominatim result: %s",
        display_name
    )

    if "los angeles river" not in display_name.casefold():
        raise RuntimeError(
            "The first Nominatim result does not appear to be "
            "the Los Angeles River. Returned result: "
            f"{display_name}"
        )

    # ------------------------------------------------------------
    # 3. Validate river geometry
    # ------------------------------------------------------------

    river_geometry = river_result.geometry.union_all()

    if river_geometry.is_empty:
        raise RuntimeError(
            "The Los Angeles River geometry is empty."
        )

    if river_geometry.geom_type not in (
        "LineString",
        "MultiLineString"
    ):
        raise RuntimeError(
            "Expected a LineString or MultiLineString for "
            "the Los Angeles River, but received: "
            f"{river_geometry.geom_type}"
        )

    # ------------------------------------------------------------
    # 4. Project river geometry and create buffer
    # ------------------------------------------------------------

    river = gpd.GeoDataFrame(
        river_result,
        geometry="geometry",
        crs=river_result.crs
    )

    metric_crs = river.estimate_utm_crs()

    if metric_crs is None:
        raise RuntimeError(
            "Could not determine a suitable projected CRS."
        )

    LOG.info(
        "Buffering river geometry using projected CRS: %s",
        metric_crs
    )

    river_projected = river.to_crs(metric_crs)

    # Buffer each river geometry by 804.672 meters.
    # Union creates the combined search corridor.

    corridor_geometry = (
        river_projected.geometry
        .buffer(BUFFER_METERS)
        .union_all()
    )

    if corridor_geometry.is_empty:
        raise RuntimeError(
            "The resulting river buffer is empty."
        )

    # Convert corridor back to WGS84 for OSMnx.

    corridor = gpd.GeoSeries(
        [corridor_geometry],
        crs=metric_crs
    ).to_crs("EPSG:4326").iloc[0]

    LOG.info(
        "Created %.2f-mile corridor on each side of the river.",
        BUFFER_MILES
    )

    LOG.info(
        "Corridor geometry type: %s",
        corridor.geom_type
    )

    # ------------------------------------------------------------
    # 5. Define OSM feature tags
    # ------------------------------------------------------------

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
            "service"
        ],
        "leisure": [
            "park",
            "nature_reserve"
        ],
        "landuse": [
            "grass",
            "recreation_ground",
            "forest"
        ],
        "boundary": [
            "protected_area"
        ]
    }

    # ------------------------------------------------------------
    # 6. Retrieve features within corridor
    # ------------------------------------------------------------

    LOG.info(
        "Querying OpenStreetMap features within river corridor..."
    )

    # Query in projected 5 km cells to keep individual Overpass requests
    # manageable. The helper recursively subdivides any cell rejected
    # with HTTP 413 and retries transient failures.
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

    features = _query_osm_in_chunks(
        corridor_projected=corridor_geometry,
        tags=tags,
        metric_crs=metric_crs,
        grid_size_m=grid_size_m,
        max_retries=max_retries,
        retry_delay_seconds=retry_delay_seconds,
        min_cell_size_m=min_cell_size_m,
    )

    if features.empty:
        raise RuntimeError(
            "OSM query returned no features. "
            "Check the river corridor or Overpass availability."
        )

    LOG.info(
        "Retrieved %s OSM features.",
        len(features)
    )

    # ------------------------------------------------------------
    # 7. Prepare feature inventory
    # ------------------------------------------------------------

    features = features.reset_index()

    if "element" not in features.columns:
        features["element"] = "unknown"

    # ------------------------------------------------------------
    # 8. Separate thematic layers
    # ------------------------------------------------------------

    if "highway" in features.columns:

        highway = features[
            features["highway"].notna()
        ].copy()

    else:

        highway = features.iloc[0:0].copy()

    # Parks and protected areas.

    parks_mask = False

    for col, values in [
        ("leisure", ["park", "nature_reserve"]),
        ("landuse", ["grass", "recreation_ground", "forest"]),
        ("boundary", ["protected_area"])
    ]:

        if col in features.columns:
            parks_mask = (
                parks_mask | features[col].isin(values)
            )

    parks = (
        features[parks_mask].copy()
        if hasattr(parks_mask, "__array__")
        else features.iloc[0:0].copy()
    )

    # ------------------------------------------------------------
    # 9. Calculate feature counts
    # ------------------------------------------------------------

    counts = {
        "osm_all_features": len(features),
        "osm_highway_features": len(highway),
        "osm_park_features": len(parks)
    }

    # ------------------------------------------------------------
    # 10. Prepare streets convenience layer and output counts
    # ------------------------------------------------------------

    street_values = [
        "living_street",
        "residential",
        "tertiary",
        "secondary",
        "primary",
        "unclassified",
        "service"
    ]

    if not highway.empty and "highway" in highway.columns:
        streets = highway[
            highway["highway"].isin(street_values)
        ].copy()
    else:
        streets = highway.iloc[0:0].copy()

    counts["osm_trails_paths"] = len(highway)
    counts["osm_parks"] = len(parks)
    counts["osm_streets"] = len(streets)

    # ------------------------------------------------------------
    # 13. Create acquisition manifest
    # ------------------------------------------------------------

    manifest = {
        "project": cfg["project_name"],
        "pilot": cfg["pilot_name"],
        "place_query": place,
        "river_query": river_query,
        "river_geocoder_result": display_name,
        "search_area": {
            "type": "buffered river geometry",
            "buffer_miles_each_side": BUFFER_MILES,
            "buffer_meters_each_side": BUFFER_METERS,
            "total_approximate_width_miles": BUFFER_MILES * 2
        },
        "acquired_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "source": (
            "OpenStreetMap via OSMnx "
            "geocode_to_gdf and features_from_polygon"
        ),
        "attribution": "© OpenStreetMap contributors",
        "source_crs": str(features.crs),
        "working_crs": cfg["working_crs"],
        "buffer_crs": str(metric_crs),
        "osm_query_strategy": {
            "method": "projected grid cells with recursive HTTP 413 subdivision",
            "initial_grid_size_meters": grid_size_m,
            "minimum_subdivision_size_meters": min_cell_size_m,
            "max_retries_per_request": max_retries,
            "retry_delay_seconds": retry_delay_seconds,
            "failed_requests": "fatal; acquisition stops rather than silently omitting areas",
        },
        "output_geopackage": _manifest_path(out),
        "web_geojson_directory": _manifest_path(web_geojson_dir),
        "web_export": {
            "simplify_tolerance_m": simplify_tolerance_m,
            "working_crs": web_export_working_crs,
        },
        "feature_counts": counts,
        "caveats": [
            "OSM feature coverage and tagging may be incomplete.",
            "Feature proximity does not establish legal or physical connectivity.",
            "The corridor follows the geocoded river geometry returned by Nominatim.",
            "Review access, crossings, bridges, barriers, and source licensing before publication."
        ]
    }

    # ------------------------------------------------------------
    # 14. Write acquisition output
    # ------------------------------------------------------------

    manifest_path = PROJECT_ROOT / cfg["manifest_path"]

    manifest_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    # Only replace the previous GeoPackage after successful
    # retrieval and preparation of the new feature inventory.

    if out.exists():
        out.unlink()

    # Re-write layers after removing any previous GeoPackage.

    if not highway.empty:
        _safe_write_layer(
            highway,
            out,
            cfg["layers"]["trails_and_paths"]
        )

    if not parks.empty:
        _safe_write_layer(
            parks,
            out,
            cfg["layers"]["parks"]
        )

    if not streets.empty:
        _safe_write_layer(
            streets,
            out,
            cfg["layers"]["streets"]
        )

    # ------------------------------------------------------------
    # 15. Export GeoJSON for Leaflet / GitHub Pages
    # ------------------------------------------------------------

    geojson_exports = _export_gpkg_layers_to_geojson(
        gpkg_path=out,
        output_dir=web_geojson_dir,
        layer_config=cfg["layers"],
        simplify_tolerance_m=simplify_tolerance_m,
        working_crs=web_export_working_crs,
    )

    manifest["web_geojson_exports"] = geojson_exports

    LOG.info(
        "Successfully exported %s GeoJSON files for the frontend.",
        len(geojson_exports),
    )

    manifest_path.write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8"
    )

    LOG.info("Wrote GeoPackage: %s", out)
    LOG.info("Wrote web GeoJSON files to: %s", web_geojson_dir)

    LOG.info(
        "Acquisition complete. Total OSM features: %s",
        counts["osm_all_features"]
    )

    return manifest
