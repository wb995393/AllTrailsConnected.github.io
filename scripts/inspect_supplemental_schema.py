
from pathlib import Path

import geopandas as gpd


ROOT = Path(__file__).resolve().parents[1]

FILES = [
    (
        ROOT / "data/source/la_citywide_osm.gpkg",
        "osm_trails_paths",
    ),
    (
        ROOT / "data/source/la_citywide_osm_supplemental.gpkg",
        "osm_supplemental_all",
    ),
    (
        ROOT / "data/source/la_citywide_osm_supplemental.gpkg",
        "osm_barriers",
    ),
    (
        ROOT / "data/source/la_citywide_osm_supplemental.gpkg",
        "osm_entrances",
    ),
    (
        ROOT / "data/source/la_citywide_osm_supplemental.gpkg",
        "osm_crossings_controls",
    ),
]


def main():
    print("=" * 75)
    print("OSM ATTRIBUTE SCHEMA INSPECTION")
    print("=" * 75)

    for gpkg, layer in FILES:
        print(f"\n{'-' * 75}")
        print(f"Layer: {layer}")
        print(f"File: {gpkg.name}")

        gdf = gpd.read_file(gpkg, layer=layer, rows=5)

        print("\nColumns:")
        for column in gdf.columns:
            print(f"  {column}")

        print("\nSample attributes:")
        candidate_columns = [
            col for col in gdf.columns
            if col.lower() in {
                "osmid", "osm_id", "id", "element_type",
                "source_fid", "highway", "barrier", "entrance",
            }
        ]

        if candidate_columns:
            print(gdf[candidate_columns].to_string(index=False))
        else:
            print(gdf.drop(columns="geometry").to_string(index=False))

    print("\n" + "=" * 75)
    print("SCHEMA INSPECTION COMPLETE")
    print("=" * 75)


if __name__ == "__main__":
    main()
