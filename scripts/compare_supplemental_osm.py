
from pathlib import Path
from itertools import combinations

import geopandas as gpd


ROOT = Path(__file__).resolve().parents[1]

BASELINE = ROOT / "data/source/la_citywide_osm.gpkg"
SUPPLEMENTAL = ROOT / "data/source/la_citywide_osm_supplemental.gpkg"

BASELINE_LAYER = "osm_trails_paths"

SUPPLEMENTAL_LAYERS = [
    "osm_supplemental_all",
    "osm_barriers",
    "osm_entrances",
    "osm_crossings_controls",
]


def load_osm_ids(gpkg, layer):
    """Read OSM element type and ID without loading geometries."""
    gdf = gpd.read_file(
        gpkg,
        layer=layer,
        columns=["element", "id"],
    )

    if not {"element", "id"}.issubset(gdf.columns):
        raise ValueError(
            f"Missing OSM identifier fields in {layer}"
        )

    missing = gdf[["element", "id"]].isna().any(axis=1).sum()

    identifiers = set(
        zip(
            gdf["element"].astype(str),
            gdf["id"].astype(str),
        )
    )

    return identifiers, len(gdf), int(missing)


def main():
    print("=" * 75)
    print("SUPPLEMENTAL OSM IDENTIFIER COMPARISON")
    print("=" * 75)

    if not BASELINE.exists():
        raise FileNotFoundError(BASELINE)

    if not SUPPLEMENTAL.exists():
        raise FileNotFoundError(SUPPLEMENTAL)

    # Load the complete original acquisition.
    baseline_ids, baseline_count, baseline_missing = load_osm_ids(
        BASELINE,
        BASELINE_LAYER,
    )

    print(f"\nBASELINE: {BASELINE_LAYER}")
    print(f"Features: {baseline_count:,}")
    print(f"Unique OSM identifiers: {len(baseline_ids):,}")
    print(f"Missing identifiers: {baseline_missing:,}")

    # Load all supplemental layers.
    results = {}

    print("\n" + "=" * 75)
    print("SUPPLEMENTAL LAYER IDENTIFIERS")
    print("=" * 75)

    for layer in SUPPLEMENTAL_LAYERS:
        ids, count, missing = load_osm_ids(
            SUPPLEMENTAL,
            layer,
        )

        results[layer] = ids

        overlap = ids & baseline_ids

        print(f"\n{layer}")
        print(f"  Features: {count:,}")
        print(f"  Unique identifiers: {len(ids):,}")
        print(f"  Missing identifiers: {missing:,}")
        print(f"  Already in baseline: {len(overlap):,}")
        print(f"  Not in baseline: {len(ids - baseline_ids):,}")

        if len(ids) != count:
            print(f"  Duplicate identifiers within layer: {count - len(ids):,}")

    # Compare the three specialized layers.
    print("\n" + "=" * 75)
    print("SPECIALIZED LAYER OVERLAP")
    print("=" * 75)

    category_layers = [
        "osm_barriers",
        "osm_entrances",
        "osm_crossings_controls",
    ]

    category_union = set()

    for layer in category_layers:
        category_union.update(results[layer])

    for first, second in combinations(category_layers, 2):
        overlap = results[first] & results[second]

        print(f"\n{first} vs. {second}")
        print(f"  Shared OSM identifiers: {len(overlap):,}")

    all_ids = results["osm_supplemental_all"]

    print("\n" + "=" * 75)
    print("COMBINED LAYER RECONCILIATION")
    print("=" * 75)

    print(f"Combined layer unique IDs: {len(all_ids):,}")
    print(f"Specialized layer union: {len(category_union):,}")
    print(f"Specialized IDs absent from combined: {len(category_union - all_ids):,}")
    print(f"Combined IDs absent from specialized layers: {len(all_ids - category_union):,}")

    print("\n" + "=" * 75)
    print("COMPARISON COMPLETE - NO FILES MODIFIED")
    print("=" * 75)


if __name__ == "__main__":
    main()
