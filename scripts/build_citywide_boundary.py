
from pathlib import Path

import geopandas as gpd
from shapely.geometry import mapping

# ---------------------------------------------------------
# PROJECT CONFIGURATION
# ---------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]

SOURCE_PATH = (
    PROJECT_ROOT
    / "data"
    / "source"
    / "boundaries"
    / "la_city_boundary.geojson"
)

OUTPUT_DIR = PROJECT_ROOT / "data" / "processed"

OUTPUT_GPKG = OUTPUT_DIR / "la_citywide_boundary.gpkg"

WORKING_CRS = "EPSG:26911"
BUFFER_DISTANCE_M = 804.672  # 0.5 mile

# ---------------------------------------------------------
# CHECK INPUT
# ---------------------------------------------------------

print("=" * 60)
print("CITYWIDE BOUNDARY PROCESSING")
print("=" * 60)

if not SOURCE_PATH.exists():
    raise FileNotFoundError(
        f"Source boundary not found: {SOURCE_PATH}"
    )

city = gpd.read_file(SOURCE_PATH)

if city.empty:
    raise ValueError("Source boundary contains no features.")

if city.crs is None:
    raise ValueError("Source boundary has no defined CRS.")

if not city.geometry.is_valid.all():
    raise ValueError(
        "Source boundary contains invalid geometry. "
        "Resolve this before creating the analysis area."
    )

# ---------------------------------------------------------
# PROJECT TO METRIC CRS
# ---------------------------------------------------------

print("\nProjecting boundary to", WORKING_CRS)

city_projected = city.to_crs(WORKING_CRS)

# Dissolve all source features into one city geometry.
city_geometry = city_projected.geometry.union_all()

# ---------------------------------------------------------
# CREATE BOUNDARY AND BUFFER
# ---------------------------------------------------------

print("\nCreating 0.5-mile external buffer...")

buffered_geometry = city_geometry.buffer(
    BUFFER_DISTANCE_M
)

# Keep the external ring separate from the city polygon.
buffer_ring_geometry = buffered_geometry.difference(
    city_geometry
)

# Full analysis area includes both the city and buffer.
analysis_geometry = city_geometry.union(
    buffer_ring_geometry
)

# ---------------------------------------------------------
# CREATE OUTPUT GEODATAFRAMES
# ---------------------------------------------------------

boundary_gdf = gpd.GeoDataFrame(
    {
        "name": ["City of Los Angeles"],
        "area_sqmi": [
            city_geometry.area / 2589988.110336
        ],
    },
    geometry=[city_geometry],
    crs=WORKING_CRS,
)

buffer_gdf = gpd.GeoDataFrame(
    {
        "name": ["0.5-mile external buffer"],
        "buffer_m": [BUFFER_DISTANCE_M],
        "buffer_mi": [0.5],
    },
    geometry=[buffer_ring_geometry],
    crs=WORKING_CRS,
)

analysis_gdf = gpd.GeoDataFrame(
    {
        "name": ["City boundary plus 0.5-mile buffer"],
        "buffer_m": [BUFFER_DISTANCE_M],
    },
    geometry=[analysis_geometry],
    crs=WORKING_CRS,
)

# ---------------------------------------------------------
# VALIDATE OUTPUT GEOMETRIES
# ---------------------------------------------------------

outputs = {
    "la_city_boundary": boundary_gdf,
    "la_city_buffer_ring": buffer_gdf,
    "la_city_analysis_area": analysis_gdf,
}

for layer_name, gdf in outputs.items():

    if gdf.empty or gdf.geometry.is_empty.any():
        raise ValueError(
            f"{layer_name} contains empty geometry."
        )

    if not gdf.geometry.is_valid.all():
        raise ValueError(
            f"{layer_name} contains invalid geometry."
        )

# ---------------------------------------------------------
# WRITE GEOPACKAGE
# ---------------------------------------------------------

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Remove the previous generated output only after all
# geometries have been successfully constructed and checked.
if OUTPUT_GPKG.exists():
    OUTPUT_GPKG.unlink()

for index, (layer_name, gdf) in enumerate(outputs.items()):

    gdf.to_file(
        OUTPUT_GPKG,
        layer=layer_name,
        driver="GPKG",
        mode="w" if index == 0 else "a",
        index=False,
    )

    print(f"Created layer: {layer_name}")

# ---------------------------------------------------------
# REPORT
# ---------------------------------------------------------

print("\n" + "=" * 60)
print("PROCESSING SUMMARY")
print("=" * 60)

print("\nOutput:", OUTPUT_GPKG)
print("CRS:", WORKING_CRS)
print(
    "City area (sq mi):",
    round(city_geometry.area / 2589988.110336, 2),
)

print(
    "Buffer distance (m):",
    BUFFER_DISTANCE_M,
)

print(
    "Buffer ring area (sq mi):",
    round(
        buffer_ring_geometry.area / 2589988.110336,
        2,
    ),
)

print(
    "Total analysis area (sq mi):",
    round(
        analysis_geometry.area / 2589988.110336,
        2,
    ),
)

print("\nLayer validation:")

for layer_name, gdf in outputs.items():
    print(
        f"{layer_name}: "
        f"{len(gdf)} feature(s), "
        f"{gdf.geom_type.iloc[0]}, "
        f"valid={gdf.geometry.is_valid.all()}"
    )

print("\nCitywide boundary processing complete.")
