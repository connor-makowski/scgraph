# The changes of scgraph 4.1, one notebook for each pull request

Each notebook shows one problem, the same example on scgraph 4.0.0 and on the branch, the idea of the answer, and some questions on it.

| Notebook | What it shows |
|---|---|
| [pr_581_failed_save.ipynb](pr_581_failed_save.ipynb) | A save that fails no longer destroys the previous file |
| [pr_582_two_points_on_one_node.ipynb](pr_582_two_points_on_one_node.ipynb) | The route between two points of one node is the straight line |
| [pr_584_checks_of_a_network.ipynb](pr_584_checks_of_a_network.ipynb) | The checks of a network see trucks, bikes and every hub that has a road |
| [pr_586_speed_limits.ipynb](pr_586_speed_limits.ipynb) | The load of OpenStreetMap roads reads the speed limit of each road |
| [pr_587_climb_on_flat_ground.ipynb](pr_587_climb_on_flat_ground.ipynb) | A street on flat ground climbs less, and some short steep streets are missed |
| [pr_588_hours_from_speed_limits.ipynb](pr_588_hours_from_speed_limits.ipynb) | The hours of a car, a truck and a bike come from the speed limits (#588), also in the built network of a region (#591) |
| [pr_589_sea_lanes_around_the_land.ipynb](pr_589_sea_lanes_around_the_land.ipynb) | The sea lanes go around the land, and the build stops when the source of the lanes changes |
| [pr_594_faster_select.ipynb](pr_594_faster_select.ipynb) | `select` and `get_nodes` give the same result sooner (#594, #595), and `select` warns when the classes cut the ports from the roads (#596) |
| [pr_598_hubs_without_a_round_trip.ipynb](pr_598_hubs_without_a_round_trip.ipynb) | Of the 13 ports, airports and stations without a round trip by road, ten should get one at the next build (#598, #599), and three keep a known fault |
| [pr_605_front_between_continents.ipynb](pr_605_front_between_continents.ipynb) | `get_pareto_routes` gives every trade-off between hours and CO2 from Chicago to Lyon, by plane and by ship (#605, #611) |
| [pr_601_contract_after_derivation.ipynb](pr_601_contract_after_derivation.ipynb) | A derived file that lost its streets keeps no useless crossing, and a query point can start at another node |
| [pr_613_edge_modes.ipynb](pr_613_edge_modes.ipynb) | The key `edge_modes` tells which modes a route uses, and filters the routes without a plane |

## Order of the merges

No two of these pull requests change the same lines in a different way, so Git merges them without a conflict. Seven of them are built on another one: #589 on #584, #599 on #589, #588 on #586, #591 on #588, #595 on #594, #596 on #595, and #611 on #605.

1. [#581](https://github.com/connor-makowski/scgraph/pull/581), [#582](https://github.com/connor-makowski/scgraph/pull/582), [#587](https://github.com/connor-makowski/scgraph/pull/587), [#598](https://github.com/connor-makowski/scgraph/pull/598), [#601](https://github.com/connor-makowski/scgraph/pull/601) and [#613](https://github.com/connor-makowski/scgraph/pull/613), in any order
2. [#584](https://github.com/connor-makowski/scgraph/pull/584), then [#589](https://github.com/connor-makowski/scgraph/pull/589), then [#599](https://github.com/connor-makowski/scgraph/pull/599)
3. [#586](https://github.com/connor-makowski/scgraph/pull/586), then [#588](https://github.com/connor-makowski/scgraph/pull/588), then [#591](https://github.com/connor-makowski/scgraph/pull/591)
4. [#594](https://github.com/connor-makowski/scgraph/pull/594), then [#595](https://github.com/connor-makowski/scgraph/pull/595), then [#596](https://github.com/connor-makowski/scgraph/pull/596)
5. [#605](https://github.com/connor-makowski/scgraph/pull/605), then [#611](https://github.com/connor-makowski/scgraph/pull/611)

#587, #589 and #598 each set `PIPELINE_VERSION` to 9. One new version is enough for release 4.1. A developer who builds a network between these merges must build it again after the last one.
