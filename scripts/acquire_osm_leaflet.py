from __future__ import annotations

import logging
import sys
from pathlib import Path

import truststore

# Use the platform trust store for HTTPS requests made by OSMnx,
# Nominatim, and Overpass. This must run before acquisition imports
# initialize their HTTP clients.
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


if __name__ == "__main__":
    result = acquire_osm_pilot()
    print(result)
