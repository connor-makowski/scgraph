# Public API

The public names of scgraph are the names of the table below. They keep working from one release to the next, and a `DeprecationWarning` announces a change. The [API documentation](https://connor-makowski.github.io/scgraph/scgraph.html) describes each one.

| For | Public names |
|---|---|
| Routes on a network | `scgraph.GeoGraph`, its methods and its attribute `reduction_level_statistics`, `scgraph.network_distribution.network_release.TAG`. The methods `get_route`, `create_metric` and `create_hours_metric` and the attributes `classes`, `has_speed_limits`, `metadata`, `node_modes` and `travel_profiles` of the `GeoGraphByZones` that `load_geograph(name, load_zones_when_needed=True)` returns |
| Parts, joins and elevations of a network | The methods `select`, `join`, `add_elevations` and `get_node_elevations` of `scgraph.GeoGraph`, and its attributes `has_elevations` and `has_speed_limits` |
| Metrics, classes, travel profiles, node modes and edge modes of a network | The methods `create_metric`, `create_hours_metric`, `remove_metric`, `get_graph_object`, `get_nodes`, `get_edges` and `get_path_edges` of `scgraph.GeoGraph`, and its attributes `metrics`, `metric_table`, `default_metric`, `classes`, `class_table`, `travel_profiles`, `travel_profile_table`, `default_travel_profile`, `node_modes` and `node_mode_table` |
| Published values for freight | `scgraph.metrics.reference_tables`: `KM_PER_HOUR_OF_FREIGHT_2026`, `HOURS_PER_HUB_OF_FREIGHT_2022`, `KG_CO2E_PER_TONNE_KM_DESNZ_2026` |
| Your own graph or grid | `scgraph.Graph` and its attribute `reduction_level_statistics`, `scgraph.CHGraph`, `scgraph.TNRGraph`, `scgraph.GridGraph`, `scgraph.PathNotFoundError`, `scgraph.NegativeCycleError` |
| Distances | `scgraph.utils`: `haversine`, `cheap_ruler`, `distance_converter`, `has_cpp` |
| Lines and GeoJSON | `scgraph.sources.geojson`, `scgraph.geometry.visvalingam`, `scgraph.geometry.douglas_peucker` |
| Building a network | `scgraph.pipelines`: `validate_network`, `ValidationResult`, `derive_network_file`, and the command `python -m scgraph.pipelines` |
| Reading OpenStreetMap | `scgraph.sources.osm`: `MOTORWAYS`, `MAIN_ROADS`, `ROADS_BETWEEN_TOWNS`, `ALL_ROADS`, `BIKE_AND_FOOT_WAYS`, `FERRIES` and `RAILWAY_LINES`, for `GeoGraph.load_from_osm` and the OpenStreetMap pipelines |
| Snapping and node order | The method `get_closest_node_id` of `scgraph.GeoGraph`, its attribute `external_node_ids`, `scgraph.snapping.SnapIndex`, `scgraph.geometry.get_hilbert_order` |

In these modules, `__all__` lists the public names. Every other module and name is internal: it can change in any release.
