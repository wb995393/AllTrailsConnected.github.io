from __future__ import annotations

import logging
import sys
from pathlib import Path

import truststore

# Initialize the platform trust store before importing OSMnx/acquisition code.
truststore.inject_into_ssl()

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from alltrails_connected.acquisition import acquire_osm_pilot


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
LOG = logging.getLogger("acquire_osm")


def main() -> None:
    """Run acquisition; GeoJSON export is handled once inside acquisition.py."""
    LOG.info("Starting AllTrails Connected OSM acquisition.")
    result = acquire_osm_pilot()
    LOG.info("Acquisition and web GeoJSON export completed successfully.")
    LOG.info("GeoPackage: %s", result.get("output_geopackage"))
    LOG.info("Web GeoJSON directory: %s", result.get("web_geojson_directory"))
    LOG.info("Feature counts: %s", result.get("feature_counts"))


if __name__ == "__main__":
    main()
