
from pathlib import Path

import geopandas as gpd

ROOT = Path(__file__).resolve().parents[1]

BASELINE = ROOT / "data/source/la_citywide_osm.gpkg"
SUPPLEMENTAL = ROOT / "data/source/la_citywide_osm_supplemental.gpkg"

BASELINE_LAYERS = [
    "osm_trails_paths",
    "osm_streets",
    "osm_parks",
]

SUPPLEMENTAL_LAYERS = [
    "osm_supplemental_all",
    "osm_barriers",
    "osm_entrances",
    "osm_crossings_controls",
]


def load_ids(gpkg, layer):
    gdf = gpd.read_file(
        gpkg,
        layer=layer,
        columns=["element", "id"],
    )

    missing = int(gdf[["element", "id"]].isna().any(axis=1).sum())

    valid = gdf.dropna(subset=["element", "id"])

    identifiers = set(
        zip(
            valid["element"].astype(str),
            valid["id"].astype(str),
        )
    )

    return identifiers, len(gdf), missing


def main():
    print("=" * 75)
    print("FULL BASELINE vs. SUPPLEMENTAL OSM COMPARISON")
    print("=" * 75)

    if not BASELINE.exists():
        raise FileNotFoundError(BASELINE)

    if not SUPPLEMENTAL.exists():
        raise FileNotFoundError(SUPPLEMENTAL)

    baseline_ids = set()

    print("\nBASELINE LAYERS")
    print("-" * 75)

    for layer in BASELINE_LAYERS:
        ids, count, missing = load_ids(BASELINE, layer)
        baseline_ids.update(ids)

        print(f"\n{layer}")
        print(f"  Features: {count:,}")
        print(f"  Unique identifiers: {len(ids):,}")
        print(f"  Missing identifiers: {missing:,}")

    print("\n" + "=" * 75)
    print(f"TOTAL UNIQUE BASELINE OSM IDENTIFIERS: {len(baseline_ids):,}")
    print("=" * 75)

    supplemental_results = {}
    supplemental_union = set()

    print("\nSUPPLEMENTAL LAYERS")
    print("-" * 75)

    for layer in SUPPLEMENTAL_LAYERS:
        ids, count, missing = load_ids(SUPPLEMENTAL, layer)
        supplemental_results[layer] = ids

        if layer == "osm_supplemental_all":
            supplemental_union = ids

        overlap = ids & baseline_ids

        print(f"\n{layer}")
        print(f"  Features: {count:,}")
        print(f"  Unique identifiers: {len(ids):,}")
        print(f"  Missing identifiers: {missing:,}")
        print(f"  Already in full baseline: {len(overlap):,}")
        print(f"  New to full baseline: {len(ids - baseline_ids):,}")

    print("\n" + "=" * 75)
    print("OVERALL SUPPLEMENTAL RECONCILIATION")
    print("=" * 75)

    overlap = supplemental_union & baseline_ids
    new_ids = supplemental_union - baseline_ids

    print(f"Supplemental unique identifiers: {len(supplemental_union):,}")
    print(f"Already in full baseline: {len(overlap):,}")
    print(f"New to full baseline: {len(new_ids):,}")

    print("\n" + "=" * 75)
    print("SPECIALIZED LAYER RECONCILIATION")
    print("=" * 75)

    category_union = set()

    for layer in [
        "osm_barriers",
        "osm_entrances",
        "osm_crossings_controls",
    ]:
        category_union.update(supplemental_results[layer])

    print(f"Specialized layer union: {len(category_union):,}")
    print(
        "Specialized IDs absent from combined layer: "
        f"{len(category_union - supplemental_union):,}"
    )
    print(
        "Combined IDs absent from specialized layers: "
        f"{len(supplemental_union - category_union):,}"
    )

    print("\n" + "=" * 75)
    print("COMPARISON COMPLETE - NO FILES MODIFIED")
    print("=" * 75)


if __name__ == "__main__":
    main()
