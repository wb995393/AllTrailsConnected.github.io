
from alltrails_connected.config import load_project_config

def test_project_config_has_los_angeles_river_pilot():
    cfg = load_project_config()
    assert "Los Angeles River" in cfg["pilot_name"]
    assert cfg["working_crs"] == "EPSG:26911"
