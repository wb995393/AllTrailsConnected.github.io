"""
AllTrails Connected — LA Metro GTFS processor.

Reads:
  config/project_config.json
  data/processed/gtfs_manifest.json
  data/staging/gtfs/bus/*.txt
  data/staging/gtfs/rail/*.txt

Writes:
  data/processed/gtfs/transit.sqlite
  data/geojson/metro_bus_stops.geojson
  data/geojson/metro_rail_stops.geojson
  data/geojson/metro_bus_routes.geojson
  data/geojson/metro_rail_routes.geojson

Standard-library only. stop_times.txt is streamed in batches; it is never
loaded in full into memory. GTFS values are stored as TEXT to preserve IDs,
dates, and times beyond 24:00:00.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

LOGGER = logging.getLogger("process_gtfs")
DEFAULT_BATCH_SIZE = 25_000

# Superset of the supplied Bus and Rail headers. Feed-specific fields are
# retained in the common tables; fields absent from a feed are stored empty.
SCHEMA = {
    "agency": [
        "agency_id", "agency_name", "agency_url", "agency_timezone",
        "agency_lang", "agency_phone",
    ],
    "calendar": [
        "service_id", "monday", "tuesday", "wednesday", "thursday",
        "friday", "saturday", "sunday", "start_date", "end_date",
    ],
    "calendar_dates": ["service_id", "date", "exception_type"],
    "fare_attributes": [
        "fare_id", "price", "currency_type", "payment_method",
        "transfers", "transfer_duration", "fare_note",
    ],
    "fare_rules": ["route_id", "fare_id", "route_id_base"],
    "feed_info": [
        "feed_id", "feed_publisher_name", "feed_publisher_url", "feed_lang",
        "feed_version", "feed_license", "feed_contact_email",
        "feed_contact_url", "feed_start_date", "feed_end_date",
    ],
    "routes": [
        "route_id", "route_short_name", "route_long_name", "route_desc",
        "route_type", "route_color", "route_text_color", "route_url",
        "agency_id", "route_sort_order", "continuous_pickup",
        "continuous_drop_off",
    ],
    "shapes": [
        "shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence",
        "shape_dist_traveled",
    ],
    "stop_times": [
        "trip_id", "arrival_time", "departure_time", "stop_id",
        "stop_sequence", "stop_headsign", "pickup_type", "drop_off_type",
        "trip_id_event", "route_code", "destination_code", "timepoint",
        "bay_num", "continuous_pickup", "continuous_drop_off",
        "shape_dist_traveled",
    ],
    "stops": [
        "stop_id", "stop_code", "stop_name", "stop_desc", "stop_lat",
        "stop_lon", "stop_url", "location_type", "parent_station",
        "tpis_name", "zone_id", "stop_timezone", "wheelchair_boarding",
        "level_id", "platform_code",
    ],
    "trips": [
        "route_id", "service_id", "trip_id", "trip_headsign",
        "direction_id", "block_id", "shape_id", "trip_id_event",
        "trip_short_name", "wheelchair_accessible", "bikes_allowed",
    ],
}

CORE_FILES = {
    "agency": "agency.txt",
    "routes": "routes.txt",
    "trips": "trips.txt",
    "stops": "stops.txt",
    "stop_times": "stop_times.txt",
    "shapes": "shapes.txt",
}


def log_setup(verbose=False):
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def read_json(path):
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def project_path(root, configured):
    path = Path(configured)
    return path if path.is_absolute() else root / path


def qi(name):
    """Quote a SQLite identifier."""
    return '"' + name.replace('"', '""') + '"'


def validate_manifest(manifest):
    for feed in ("bus", "rail"):
        item = manifest.get("feeds", {}).get(feed)
        if not isinstance(item, dict) or item.get("status") != "success":
            raise ValueError(
                f"Manifest must report successful acquisition for '{feed}'."
            )


def create_schema(conn):
    conn.execute("""
        CREATE TABLE processing_metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    for table, columns in SCHEMA.items():
        definitions = ["feed_type TEXT NOT NULL"]
        definitions.extend(f"{qi(c)} TEXT" for c in columns)
        conn.execute(
            f"CREATE TABLE {qi(table)} ({', '.join(definitions)})"
        )
    conn.commit()


def ingest_csv(conn, feed, table, path, batch_size):
    columns = SCHEMA[table]
    insert_columns = ["feed_type"] + columns
    sql = (
        f"INSERT INTO {qi(table)} "
        f"({', '.join(qi(c) for c in insert_columns)}) "
        f"VALUES ({', '.join('?' for _ in insert_columns)})"
    )
    total = 0
    batch = []

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        source_columns = reader.fieldnames or []
        if not source_columns:
            raise ValueError(f"Missing CSV header: {path}")

        unknown = [c for c in source_columns if c not in columns]
        if unknown:
            raise ValueError(
                f"Unexpected source columns in {path}: {unknown}. "
                "Update SCHEMA rather than silently dropping source data."
            )

        for row in reader:
            batch.append(
                tuple([feed] + [(row.get(c) or "").strip() for c in columns])
            )
            if len(batch) >= batch_size:
                conn.executemany(sql, batch)
                total += len(batch)
                batch.clear()
                if total % (batch_size * 10) == 0:
                    LOGGER.info(
                        "%s %s: %s rows loaded",
                        feed.upper(), table, f"{total:,}",
                    )

        if batch:
            conn.executemany(sql, batch)
            total += len(batch)

    LOGGER.info(
        "%s: %s rows loaded from %s",
        feed.upper(), f"{total:,}", path.name,
    )
    return total


def create_indexes(conn):
    indexes = [
        ("idx_stops_feed_stop", "stops", "feed_type, stop_id"),
        ("idx_stops_feed_parent", "stops", "feed_type, parent_station"),
        ("idx_routes_feed_route", "routes", "feed_type, route_id"),
        ("idx_trips_feed_trip", "trips", "feed_type, trip_id"),
        ("idx_trips_feed_route", "trips", "feed_type, route_id"),
        ("idx_trips_feed_service", "trips", "feed_type, service_id"),
        ("idx_trips_feed_shape", "trips", "feed_type, shape_id"),
        ("idx_stop_times_trip", "stop_times", "feed_type, trip_id"),
        ("idx_stop_times_stop", "stop_times", "feed_type, stop_id"),
        (
            "idx_stop_times_trip_sequence", "stop_times",
            "feed_type, trip_id, stop_sequence",
        ),
        ("idx_calendar_service", "calendar", "feed_type, service_id"),
        (
            "idx_calendar_dates_service_date", "calendar_dates",
            "feed_type, service_id, date",
        ),
        (
            "idx_shapes_shape_sequence", "shapes",
            "feed_type, shape_id, shape_pt_sequence",
        ),
    ]
    for name, table, columns in indexes:
        conn.execute(
            f"CREATE INDEX {qi(name)} ON {qi(table)} ({columns})"
        )
    conn.commit()


def table_counts(conn):
    result = {}
    for table in SCHEMA:
        rows = conn.execute(
            f"SELECT feed_type, COUNT(*) FROM {qi(table)} GROUP BY feed_type"
        ).fetchall()
        result[table] = {feed: count for feed, count in rows}
    return result


def save_metadata(conn, metadata):
    conn.executemany(
        "INSERT OR REPLACE INTO processing_metadata (key, value) VALUES (?, ?)",
        [(k, json.dumps(v, ensure_ascii=False)) for k, v in metadata.items()],
    )
    conn.commit()


def process_feed(conn, feed, staging_root, manifest_feed, batch_size):
    folder = staging_root / feed
    if not folder.is_dir():
        raise FileNotFoundError(f"GTFS staging folder not found: {folder}")

    for table, filename in CORE_FILES.items():
        if not (folder / filename).is_file():
            raise FileNotFoundError(f"Required GTFS file missing: {folder / filename}")

    if not (folder / "calendar.txt").is_file() and not (
        folder / "calendar_dates.txt"
    ).is_file():
        raise FileNotFoundError(
            f"{feed} feed must contain calendar.txt or calendar_dates.txt"
        )

    counts = {}
    for table, filename in CORE_FILES.items():
        counts[table] = ingest_csv(
            conn, feed, table, folder / filename, batch_size
        )

    for table, filename in {
        "calendar": "calendar.txt",
        "calendar_dates": "calendar_dates.txt",
        "fare_attributes": "fare_attributes.txt",
        "fare_rules": "fare_rules.txt",
        "feed_info": "feed_info.txt",
    }.items():
        path = folder / filename
        if path.is_file():
            counts[table] = ingest_csv(conn, feed, table, path, batch_size)

    LOGGER.info(
        "%s source archive SHA-256: %s",
        feed.upper(), manifest_feed.get("sha256", "not recorded"),
    )
    return counts


def export_stops(conn, feed, output_path):
    cursor = conn.execute(
        """
        SELECT stop_id, stop_code, stop_name, stop_desc, stop_lat, stop_lon,
               stop_url, location_type, parent_station, tpis_name
        FROM stops
        WHERE feed_type = ?
          AND stop_lat IS NOT NULL AND stop_lat != ''
          AND stop_lon IS NOT NULL AND stop_lon != ''
        """,
        (feed,),
    )
    count = 0
    with output_path.open("w", encoding="utf-8") as out:
        out.write('{"type":"FeatureCollection","features":[')
        first = True
        for row in cursor:
            try:
                lat, lon = float(row[4]), float(row[5])
            except (TypeError, ValueError):
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue

            props = {
                "feed_type": feed,
                "stop_id": row[0],
                "stop_code": row[1] or None,
                "stop_name": row[2] or None,
                "stop_desc": row[3] or None,
                "stop_url": row[6] or None,
                "location_type": row[7] or None,
                "parent_station": row[8] or None,
                "tpis_name": row[9] or None,
            }
            props = {k: v for k, v in props.items() if v is not None}
            feature = {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": props,
            }
            if not first:
                out.write(",")
            json.dump(feature, out, ensure_ascii=False, separators=(",", ":"))
            first = False
            count += 1
        out.write("]}")

    LOGGER.info(
        "%s: exported %s stop features to %s",
        feed.upper(), f"{count:,}", output_path.name,
    )
    return count


def export_shapes(conn, feed, output_path):
    # Associate each shape with all route IDs/names and directions that use it.
    associations = defaultdict(
        lambda: {
            "route_ids": set(),
            "route_short_names": set(),
            "route_long_names": set(),
            "direction_ids": set(),
        }
    )
    rows = conn.execute(
        """
        SELECT DISTINCT t.shape_id, r.route_id, r.route_short_name,
                        r.route_long_name, t.direction_id
        FROM trips t
        LEFT JOIN routes r
          ON r.feed_type = t.feed_type AND r.route_id = t.route_id
        WHERE t.feed_type = ? AND t.shape_id IS NOT NULL AND t.shape_id != ''
        """,
        (feed,),
    )
    for shape_id, route_id, short_name, long_name, direction in rows:
        item = associations[shape_id]
        if route_id:
            item["route_ids"].add(route_id)
        if short_name:
            item["route_short_names"].add(short_name)
        if long_name:
            item["route_long_names"].add(long_name)
        if direction not in (None, ""):
            item["direction_ids"].add(direction)

    shape_rows = conn.execute(
        """
        SELECT shape_id, shape_pt_lat, shape_pt_lon
        FROM shapes
        WHERE feed_type = ?
        ORDER BY shape_id, CAST(shape_pt_sequence AS INTEGER)
        """,
        (feed,),
    )

    def write_feature(out, shape_id, coords, first):
        if not shape_id or len(coords) < 2:
            return first, 0
        item = associations.get(shape_id, {})
        feature = {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": coords},
            "properties": {
                "feed_type": feed,
                "shape_id": shape_id,
                "route_ids": sorted(item.get("route_ids", set())),
                "route_short_names": sorted(item.get("route_short_names", set())),
                "route_long_names": sorted(item.get("route_long_names", set())),
                "direction_ids": sorted(item.get("direction_ids", set())),
            },
        }
        if not first:
            out.write(",")
        json.dump(feature, out, ensure_ascii=False, separators=(",", ":"))
        return False, 1

    count = 0
    current_id = None
    coords = []
    with output_path.open("w", encoding="utf-8") as out:
        out.write('{"type":"FeatureCollection","features":[')
        first = True
        for shape_id, lat_value, lon_value in shape_rows:
            if shape_id != current_id:
                first, written = write_feature(out, current_id, coords, first)
                count += written
                current_id = shape_id
                coords = []
            try:
                lat, lon = float(lat_value), float(lon_value)
            except (TypeError, ValueError):
                continue
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                coords.append([lon, lat])

        first, written = write_feature(out, current_id, coords, first)
        count += written
        out.write("]}")

    LOGGER.info(
        "%s: exported %s route shapes to %s",
        feed.upper(), f"{count:,}", output_path.name,
    )
    return count


def main():
    parser = argparse.ArgumentParser(
        description="Process LA Metro Bus/Rail GTFS into SQLite and GeoJSON."
    )
    parser.add_argument(
        "--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
        help=f"SQLite insert batch size (default {DEFAULT_BATCH_SIZE:,}).",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be greater than zero.")
    log_setup(args.verbose)

    root = Path(__file__).resolve().parents[1]
    config_file = root / "config" / "project_config.json"
    if not config_file.is_file():
        raise FileNotFoundError(f"Project configuration not found: {config_file}")
    config = read_json(config_file)
    gtfs = config.get("gtfs", {})

    staging_root = project_path(
        root, gtfs.get("staging_dir", "data/staging/gtfs")
    )
    processed_dir = project_path(
        root, gtfs.get("processed_dir", "data/processed/gtfs")
    )
    manifest_path = project_path(
        root, gtfs.get("manifest_path", "data/processed/gtfs_manifest.json")
    )
    geojson_dir = project_path(
        root, gtfs.get("web_geojson_dir", "data/geojson")
    )

    if not manifest_path.is_file():
        raise FileNotFoundError(f"GTFS manifest not found: {manifest_path}")
    manifest = read_json(manifest_path)
    validate_manifest(manifest)

    processed_dir.mkdir(parents=True, exist_ok=True)
    geojson_dir.mkdir(parents=True, exist_ok=True)

    database = processed_dir / "transit.sqlite"
    building_db = processed_dir / "transit_building.sqlite"
    final_exports = {
        "bus_stops": geojson_dir / "metro_bus_stops.geojson",
        "rail_stops": geojson_dir / "metro_rail_stops.geojson",
        "bus_routes": geojson_dir / "metro_bus_routes.geojson",
        "rail_routes": geojson_dir / "metro_rail_routes.geojson",
    }
    building_exports = {
        key: path.with_name(path.stem + ".building" + path.suffix)
        for key, path in final_exports.items()
    }

    for path in [building_db, *building_exports.values()]:
        if path.exists():
            path.unlink()

    LOGGER.info("Project root: %s", root)
    LOGGER.info("Staging: %s", staging_root)
    LOGGER.info("SQLite target: %s", database)
    LOGGER.info("GeoJSON directory: %s", geojson_dir)
    LOGGER.info("Batch size: %s", f"{args.batch_size:,}")

    conn = sqlite3.connect(building_db)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA temp_store = MEMORY")
        create_schema(conn)

        ingestion_counts = {}
        for feed in ("bus", "rail"):
            LOGGER.info("========== %s feed ==========", feed.upper())
            ingestion_counts[feed] = process_feed(
                conn, feed, staging_root, manifest["feeds"][feed],
                args.batch_size,
            )
            conn.commit()

        LOGGER.info("Building SQLite indexes...")
        create_indexes(conn)
        counts = table_counts(conn)

        metadata = {
            "project_name": config.get("project_name"),
            "pilot_name": config.get("pilot_name"),
            "processed_at_utc": datetime.now(timezone.utc).isoformat(),
            "source_manifest_updated_at_utc": manifest.get(
                "manifest_updated_at_utc"
            ),
            "source_feeds": {
                feed: {
                    "name": manifest["feeds"][feed].get("name"),
                    "sha256": manifest["feeds"][feed].get("sha256"),
                    "downloaded_at_utc": manifest["feeds"][feed].get(
                        "downloaded_at_utc"
                    ),
                    "source_zip_relative_to_project":
                        manifest["feeds"][feed].get(
                            "source_zip_relative_to_project"
                        ),
                    "service_dates": manifest["feeds"][feed]
                        .get("validation", {}).get("service_dates"),
                }
                for feed in ("bus", "rail")
            },
            "ingestion_counts": ingestion_counts,
            "table_counts": counts,
        }
        save_metadata(conn, metadata)

        LOGGER.info("Exporting Leaflet layers...")
        export_stops(conn, "bus", building_exports["bus_stops"])
        export_stops(conn, "rail", building_exports["rail_stops"])
        export_shapes(conn, "bus", building_exports["bus_routes"])
        export_shapes(conn, "rail", building_exports["rail_routes"])

        conn.execute("PRAGMA optimize")
        conn.commit()
    except Exception:
        conn.close()
        for path in [building_db, *building_exports.values()]:
            if path.exists():
                path.unlink()
        raise
    else:
        conn.close()

    # Publish completed files only after database loading and all exports pass.
    os.replace(building_db, database)
    for key, temp_path in building_exports.items():
        os.replace(temp_path, final_exports[key])

    LOGGER.info("GTFS processing completed successfully.")
    LOGGER.info("SQLite database: %s", database)
    LOGGER.info("Table row counts (feed_type: count):")
    for table, by_feed in counts.items():
        LOGGER.info("  %-18s %s", table, by_feed)
    for key, path in final_exports.items():
        LOGGER.info("GeoJSON %-12s %s", key, path)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        LOGGER.exception("GTFS processing failed.")
        raise SystemExit(1)
