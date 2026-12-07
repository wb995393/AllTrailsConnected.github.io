"""Acquire LA Metro Bus and Rail GTFS feeds using project_config.json.

Run from the project root:
    python scripts/acquire_gtfs.py
    python scripts/acquire_gtfs.py --force
    python scripts/acquire_gtfs.py --force-extract

Uses Python's standard library. Optional truststore integration is enabled
when truststore is already installed in the active environment.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import logging
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

SCRIPT_PATH = Path(__file__).resolve()
PROJECT_ROOT = SCRIPT_PATH.parents[1]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "project_config.json"
LOG = logging.getLogger("alltrails_connected.acquire_gtfs")

CORE_FILES = {
    "agency.txt", "stops.txt", "routes.txt", "trips.txt", "stop_times.txt"
}
CALENDAR_FILES = {"calendar.txt", "calendar_dates.txt"}
CHUNK_SIZE = 1024 * 1024


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def configure_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,
    )


def inject_truststore() -> None:
    try:
        import truststore
        truststore.inject_into_ssl()
        LOG.info("Applied truststore SSL certificate integration.")
    except ImportError:
        LOG.debug("truststore not installed; using Python default SSL.")
    except Exception:
        LOG.exception("truststore injection failed; using default SSL.")


def load_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {path}")
    try:
        with path.open(encoding="utf-8") as stream:
            config = json.load(stream)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc

    gtfs = config.get("gtfs")
    if not isinstance(gtfs, dict) or not isinstance(gtfs.get("feeds"), dict):
        raise ValueError("project_config.json must contain a gtfs.feeds object.")

    for key in ("bus", "rail"):
        feed = gtfs["feeds"].get(key)
        if not isinstance(feed, dict):
            raise ValueError(f"Missing gtfs.feeds.{key} configuration.")
        for required in ("url", "source_dir", "filename"):
            if not feed.get(required):
                raise ValueError(f"gtfs.feeds.{key}.{required} is required.")
        if Path(feed["filename"]).name != feed["filename"]:
            raise ValueError(f"{key} filename must be a filename, not a path.")
    return config


def project_path(value: str | Path) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def safe_member_name(name: str) -> str:
    normalized = name.replace("\\", "/")
    member = PurePosixPath(normalized)
    if member.is_absolute() or ".." in member.parts:
        raise ValueError(f"Unsafe path in ZIP archive: {name}")
    if member.parts and ":" in member.parts[0]:
        raise ValueError(f"Drive-qualified ZIP path is not allowed: {name}")
    return normalized


def validate_gtfs_zip(path: Path) -> dict[str, Any]:
    if not path.is_file() or not zipfile.is_zipfile(path):
        raise ValueError(f"Missing or invalid ZIP archive: {path}")

    with zipfile.ZipFile(path) as archive:
        corrupt = archive.testzip()
        if corrupt:
            raise ValueError(f"ZIP integrity check failed at: {corrupt}")

        files = [item for item in archive.infolist() if not item.is_dir()]
        for item in files:
            safe_member_name(item.filename)

        basenames = {
            PurePosixPath(item.filename.replace("\\", "/")).name.lower()
            for item in files
        }
        missing = sorted(CORE_FILES - basenames)
        if missing:
            raise ValueError("Missing core GTFS files: " + ", ".join(missing))

        calendars = sorted(CALENDAR_FILES & basenames)
        if not calendars:
            raise ValueError(
                "Feed must contain calendar.txt or calendar_dates.txt."
            )

        dates = {"start_date": None, "end_date": None}
        calendar_member = next(
            (item for item in files
             if PurePosixPath(item.filename.replace("\\", "/")).name.lower()
             == "calendar.txt"),
            None,
        )
        if calendar_member:
            with archive.open(calendar_member) as raw:
                text_stream = io.TextIOWrapper(
                    raw, encoding="utf-8-sig", newline=""
                )
                reader = csv.DictReader(text_stream)
                starts, ends = [], []
                for row in reader:
                    start = (row.get("start_date") or "").strip()
                    end = (row.get("end_date") or "").strip()
                    if len(start) == 8 and start.isdigit():
                        starts.append(start)
                    if len(end) == 8 and end.isdigit():
                        ends.append(end)
                if starts:
                    dates["start_date"] = min(starts)
                if ends:
                    dates["end_date"] = max(ends)

        return {
            "valid": True,
            "zip_size_bytes": path.stat().st_size,
            "archive_file_count": len(files),
            "gtfs_files": sorted(basenames),
            "calendar_files": calendars,
            "service_dates": dates,
        }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def download_temp(url: str, folder: Path, timeout: int):
    folder.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AllTrailsConnected-GTFS-Acquisition/1.0",
            "Accept": "application/zip,application/octet-stream,*/*",
        },
    )
    fd, name = tempfile.mkstemp(
        prefix=".gtfs_download_", suffix=".zip", dir=folder
    )
    temp_path = Path(name)
    metadata = {}
    try:
        with os.fdopen(fd, "wb") as output:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                metadata = {
                    "final_url": response.geturl(),
                    "http_status": getattr(response, "status", None),
                    "last_modified": response.headers.get("Last-Modified"),
                    "etag": response.headers.get("ETag"),
                    "content_type": response.headers.get("Content-Type"),
                    "content_length_header": response.headers.get("Content-Length"),
                }
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    output.write(chunk)
        if temp_path.stat().st_size == 0:
            raise ValueError(f"Downloaded empty response from {url}")
        return temp_path, metadata
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def acquire_zip(key: str, feed: dict, timeout: int,
                download_if_missing: bool, force: bool):
    folder = project_path(feed["source_dir"])
    destination = folder / feed["filename"]
    folder.mkdir(parents=True, exist_ok=True)
    url = feed["url"]
    name = feed.get("name", key.upper())

    if destination.exists() and not force:
        LOG.info("%s: validating and reusing existing ZIP.", name)
        validation = validate_gtfs_zip(destination)
        return destination, {
            "action": "reused_existing",
            "requested_url": url,
            "downloaded_at_utc": None,
            "sha256": sha256_file(destination),
            "validation": validation,
            "http": None,
        }

    if not destination.exists() and not download_if_missing and not force:
        raise FileNotFoundError(
            f"{name}: ZIP missing and download_if_missing is false: {destination}"
        )

    LOG.info("%s: downloading %s", name, url)
    temp_path = None
    try:
        temp_path, http = download_temp(url, folder, timeout)
        validation = validate_gtfs_zip(temp_path)
        # Replace only after the downloaded archive passes all validation.
        os.replace(temp_path, destination)
        temp_path = None
        return destination, {
            "action": "downloaded",
            "requested_url": url,
            "downloaded_at_utc": utc_now(),
            "sha256": sha256_file(destination),
            "validation": validation,
            "http": http,
        }
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def extract_feed(zip_path: Path, staging: Path, force: bool):
    validation = validate_gtfs_zip(zip_path)
    if staging.exists() and not force:
        count = sum(1 for p in staging.rglob("*") if p.is_file())
        LOG.info("Retaining existing staging directory: %s", staging)
        return {
            "action": "reused_existing_staging",
            "staging_dir": str(staging),
            "extracted_file_count": count,
            "validation": validation,
        }

    staging.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(
        prefix=f".{staging.name}_extract_", dir=staging.parent
    ))
    backup = None
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for item in archive.infolist():
                normalized = safe_member_name(item.filename)
                target = (temp_dir / normalized).resolve()
                try:
                    target.relative_to(temp_dir.resolve())
                except ValueError as exc:
                    raise ValueError(
                        f"ZIP member escapes staging directory: {item.filename}"
                    ) from exc
            archive.extractall(temp_dir)

        count = sum(1 for p in temp_dir.rglob("*") if p.is_file())
        if staging.exists():
            backup = staging.with_name(f".{staging.name}_previous")
            if backup.exists():
                shutil.rmtree(backup)
            os.replace(staging, backup)

        try:
            os.replace(temp_dir, staging)
            temp_dir = None
        except Exception:
            if backup is not None and backup.exists():
                os.replace(backup, staging)
                backup = None
            raise

        if backup is not None and backup.exists():
            shutil.rmtree(backup)
            backup = None

        LOG.info("Extracted %s files to %s", count, staging)
        return {
            "action": "extracted",
            "staging_dir": str(staging),
            "extracted_file_count": count,
            "validation": validation,
        }
    finally:
        if temp_dir is not None and temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)


def read_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as stream:
            result = json.load(stream)
        return result if isinstance(result, dict) else {}
    except (OSError, json.JSONDecodeError):
        LOG.warning("Could not read prior manifest; creating a new one.")
        return {}


def write_manifest(path: Path, config: dict, results: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = read_manifest(path)
    prior_feeds = previous.get("feeds", {})
    if not isinstance(prior_feeds, dict):
        prior_feeds = {}
    combined = dict(prior_feeds)
    combined.update(results)

    manifest = {
        "project_name": config.get("project_name"),
        "pilot_name": config.get("pilot_name"),
        "manifest_updated_at_utc": utc_now(),
        "project_root": str(PROJECT_ROOT),
        "feeds": combined,
    }
    temp_path = path.with_name(path.name + ".tmp")
    try:
        with temp_path.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(manifest, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
    LOG.info("Wrote manifest: %s", path)


def acquire_gtfs(config_path: Path, force: bool = False,
                 force_extract: bool = False) -> dict[str, Any]:
    config = load_config(config_path)
    settings = config["gtfs"]
    timeout = int(settings.get("timeout_seconds", 180))
    download_if_missing = bool(settings.get("download_if_missing", True))
    force_download = force or bool(settings.get("force_download", False))
    reextract = force_extract or force_download

    staging_root = project_path(
        settings.get("staging_dir", "data/staging/gtfs")
    )
    manifest_path = project_path(
        settings.get("manifest_path", "data/processed/gtfs_manifest.json")
    )

    LOG.info("Project root: %s", PROJECT_ROOT)
    LOG.info("Configuration: %s", config_path)
    LOG.info("Staging root: %s", staging_root)

    results, failures = {}, []
    for key in ("bus", "rail"):
        feed = settings["feeds"][key]
        feed_name = feed.get("name", key.upper())
        LOG.info("=" * 64)
        LOG.info("Processing %s", feed_name)
        try:
            zip_path, acquisition = acquire_zip(
                key, feed, timeout, download_if_missing, force_download
            )
            staging = staging_root / key
            extraction = extract_feed(zip_path, staging, reextract)
            try:
                zip_relative = str(zip_path.relative_to(PROJECT_ROOT))
            except ValueError:
                zip_relative = None
            try:
                staging_relative = str(staging.relative_to(PROJECT_ROOT))
            except ValueError:
                staging_relative = None

            results[key] = {
                "name": feed_name,
                "status": "success",
                "source_zip": str(zip_path),
                "source_zip_relative_to_project": zip_relative,
                "staging_dir": str(staging),
                "staging_dir_relative_to_project": staging_relative,
                **acquisition,
                "extraction": extraction,
            }
        except Exception as exc:
            LOG.exception("%s acquisition failed.", feed_name)
            failures.append(f"{key}: {exc}")
            results[key] = {
                "name": feed_name,
                "status": "failed",
                "error": str(exc),
                "attempted_at_utc": utc_now(),
            }

    # Preserve the successful feed's metadata even if the other feed fails.
    write_manifest(manifest_path, config, results)
    if failures:
        raise RuntimeError(
            "One or more GTFS feeds failed:\n- " + "\n- ".join(failures)
        )

    LOG.info("Both GTFS feeds acquired and staged successfully.")
    LOG.info("Bus ZIP:  %s", results["bus"]["source_zip"])
    LOG.info("Rail ZIP: %s", results["rail"]["source_zip"])
    LOG.info("Manifest: %s", manifest_path)
    return results


def parse_args():
    parser = argparse.ArgumentParser(
        description="Acquire LA Metro Bus and Rail GTFS schedule feeds."
    )
    parser.add_argument(
        "--config", type=Path, default=DEFAULT_CONFIG,
        help=f"Config path (default: {DEFAULT_CONFIG})"
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Download fresh ZIPs and re-extract both feeds."
    )
    parser.add_argument(
        "--force-extract", action="store_true",
        help="Re-extract existing ZIPs without downloading them."
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="Enable debug logging."
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    configure_logging(args.verbose)
    inject_truststore()
    config_path = args.config
    if not config_path.is_absolute():
        config_path = (Path.cwd() / config_path).resolve()
    try:
        acquire_gtfs(
            config_path,
            force=args.force,
            force_extract=args.force_extract,
        )
        return 0
    except Exception as exc:
        LOG.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
