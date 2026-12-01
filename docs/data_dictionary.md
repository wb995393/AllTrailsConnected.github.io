
# Initial data dictionary

## OSM source layers

The initial GeoPackage retains original OSM tags and geometry. Do not treat the convenience layer names as final semantic classifications.

- `osm_trails_paths`: OSM features with a `highway` tag selected by the acquisition query.
- `osm_streets`: provisional subset of highway features with common street classifications.
- `osm_parks`: features tagged as parks, nature reserves, selected land uses, or protected areas.

## Planned standardized network edge fields

| Field | Meaning |
|---|---|
| edge_id | Stable internal edge identifier |
| source_id | Original source feature identifier |
| network_type | trail, pedestrian, bicycle, street |
| from_node / to_node | Graph endpoint identifiers |
| length_m | Length in meters in a projected CRS |
| access_status | verified, restricted, unknown |
| source_name | Source dataset |
| data_confidence | High, medium, low |
| geometry | Line geometry |

## Planned candidate connection fields

| Field | Meaning |
|---|---|
| candidate_id | Stable candidate identifier |
| start_component_id / end_component_id | Components proposed to be connected |
| connection_type | Existing path, crossing, proposed link |
| path_length_m | Length of candidate route |
| added_trail_reach_m | Incremental reachable recreational mileage |
| feasibility_score | Preliminary model score |
| review_status | Unreviewed, verified, rejected |
