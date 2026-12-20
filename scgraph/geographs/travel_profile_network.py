"""What the searches of one travel profile read in a `GeoGraph`.

This module is internal. `GeoGraph._travel_profile_networks` holds one
`TravelProfileNetwork` for each travel profile that a query has named, by travel profile
id. A geograph of one travel profile or none has one such object, with the id None: every
edge is open to its queries.

The arrays of the edges stay in the geograph, and every travel profile shares them. An edge
that is closed to a travel profile has the weight infinity in the records of this travel
profile. The settings of the reduction and of the hierarchies, and the definitions of the
metrics, also stay in the geograph, because they serve every travel profile.

A query builds the object of its own travel profile, and no other one. So its routes do not
depend on the queries before it, and a travel profile that no query names takes no memory.

Example. A network has the travel profiles car and foot, and the metric `hours`. After one
query by car, the object of the id 0 holds the weights of `length` and of `hours` for a
car, one reduction of the edges that are open to a car, and the snapping index of the road
nodes where a car may start. The network holds nothing for foot.
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING

from scgraph.metrics.metric import Metric
from scgraph.snapping.node_snapping import SnapIndexes

if TYPE_CHECKING:  # annotations only
    from scgraph.search.graph_reduction import GraphReduction


class TravelProfileNetwork:
    """The part of the network that is open to one travel profile."""

    def __init__(self, travel_profile_id: int | None):
        # The id in `travel_profile_table`, or None when every edge is open
        self.travel_profile_id = travel_profile_id
        # The record of each metric, `length` included, by name. With the id
        # None, it stays empty: a search reads the records of the geograph.
        self.metrics: dict[str, Metric] = {}
        # `scgraph/geographs/geograph_reduction.py` explains these three
        self.reduction: "GraphReduction | None" = None
        self.reduction_metrics: Sequence[Metric] = ()
        self.kept_node_graph: tuple | None = None
        self.snap_indexes = SnapIndexes(travel_profile_id)
