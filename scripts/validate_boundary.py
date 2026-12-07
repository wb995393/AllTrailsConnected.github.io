
from pathlib import Path
import geopandas as gpd

# ---------------------------------------------------------
# PROJECT PATHS
# ---------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]

boundary_path = (
    PROJECT_ROOT
    / "data"
    / "source"
    / "boundaries"
    / "la_city_boundary.geojson"
)

print("Project root:", PROJECT_ROOT)
print("Boundary file:", boundary_path)

# ---------------------------------------------------------
# VALIDATE FILE
# ---------------------------------------------------------

if not boundary_path.exists():
    raise FileNotFoundError(
        f"City boundary GeoJSON was not found:\n{boundary_path}\n\n"
        "Confirm that the boundary download completed successfully."
    )

print("\nReading City of Los Angeles boundary...")

city = gpd.read_file(boundary_path)

# ---------------------------------------------------------
# INSPECT GEOMETRY
# ---------------------------------------------------------

print("\n" + "=" * 55)
print("CITY OF LOS ANGELES BOUNDARY VALIDATION")
print("=" * 55)

print("\nFeature count:", len(city))
print("CRS:", city.crs)

print(
    "\nGeometry types:",
    city.geom_type.value_counts().to_dict()
)

print(
    "\nGeometry valid:",
    city.geometry.is_valid.all()
)

print("\nBounds:", city.total_bounds)

print("\nColumns:", city.columns.tolist())

if city.crs is not None:
    city_projected = city.to_crs("EPSG:26911")

    print(
        "\nArea (square miles):",
        round(city_projected.area.sum() / 2589988.11, 2)
    )
else:
    print("\nWARNING: Source CRS is undefined.")
    print("Area calculation skipped.")

print("\nBoundary validation inspection complete.")
