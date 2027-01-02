# The changes of scgraph 4.1, one notebook for each pull request

Each notebook shows one problem, the same example on scgraph 4.0.0 and on the branch, the idea of the answer, and some questions on it.

| Notebook | What it shows |
|---|---|
| [pr_584_checks_of_a_network.ipynb](pr_584_checks_of_a_network.ipynb) | The checks of a network see trucks, bikes and every hub that has a road |
| [pr_586_speed_limits.ipynb](pr_586_speed_limits.ipynb) | The load of OpenStreetMap roads reads the speed limit of each road |
| [pr_588_hours_from_speed_limits.ipynb](pr_588_hours_from_speed_limits.ipynb) | A lesson on the hours of a truck, a car and a bike. A query takes the roads of its vehicle (#625), and the speeds come from the limits, the classes and the vehicle (#588). A route tells its km with a known limit (#626). The built and the released networks get the limits (#591, #619) |
| [pr_589_sea_lanes_around_the_land.ipynb](pr_589_sea_lanes_around_the_land.ipynb) | The sea lanes go around the land, and the build stops when the source of the lanes changes |
| [pr_594_faster_select.ipynb](pr_594_faster_select.ipynb) | `select` and `get_nodes` give the same result sooner (#594, #595), and `select` warns when the classes cut the ports from the roads (#596) |
| [pr_601_contract_after_derivation.ipynb](pr_601_contract_after_derivation.ipynb) | A derived file that lost its streets keeps no useless junction, and a query point can start at another node |
| [pr_605_front_between_continents.ipynb](pr_605_front_between_continents.ipynb) | `get_pareto_routes` gives every trade-off between hours and CO2 from Chicago to Lyon, by plane and by ship (#605, #611) |
| [pr_607_zones_when_needed.ipynb](pr_607_zones_when_needed.ipynb) | A route of a truck through Europe reads 26 of the 230 zones of the network, and an area loads alone (#603, #607, #609, #617, #632). It reads local files until a published network has zones |
| [pr_613_edge_modes.ipynb](pr_613_edge_modes.ipynb) | The key `edge_modes` tells which kinds of transport a route uses, such as the road and the air, and filters the routes without a plane |
| [pr_615_network_region_by_region.ipynb](pr_615_network_region_by_region.ipynb) | A network built in two regions, then merged, gives the routes of one build (#615). The network of every street of the world keeps the service roads that lead to a ferry (#630) |
| [pr_620_failed_save.ipynb](pr_620_failed_save.ipynb) | A save that fails no longer destroys the previous file |
| [pr_621_two_points_on_one_node.ipynb](pr_621_two_points_on_one_node.ipynb) | The route between two points of one node is the straight line |
| [pr_622_climb_on_flat_ground.ipynb](pr_622_climb_on_flat_ground.ipynb) | A street on flat ground climbs less, and some short steep streets are missed |
| [pr_623_hubs_without_a_round_trip.ipynb](pr_623_hubs_without_a_round_trip.ipynb) | Of the 13 ports, airports and stations without a round trip by road, ten should get one at the next build (#623, #599), and three keep a known fault |
| [pr_628_reference_tables.ipynb](pr_628_reference_tables.ipynb) | The hours and the CO2 of freight come from published tables, and no longer from numbers typed by hand |
| [pr_641_first_route_by_zones.ipynb](pr_641_first_route_by_zones.ipynb) | The first route by zones takes half the time in Europe, and an eighth of the time from Paris to Lyon with every street (#637, #639, #641). It shows how scgraph leaves out the parts of the world that a route cannot cross |

On 31 December 2026, four pull requests were opened again under a new number: #581 is now #620, #582 is #621, #587 is #622 and #598 is #623.

One pull request has no notebook: [#634](https://github.com/connor-makowski/scgraph/pull/634) changes the address of one file, the OpenStreetMap data of the world.

## Order of the merges

Most pull requests are built on another one. In each line below, merge from left to right. The lines are independent, so their order does not matter, except for the lines 6 and 7.

1. Alone, in any order: [#613](https://github.com/connor-makowski/scgraph/pull/613), [#620](https://github.com/connor-makowski/scgraph/pull/620), [#621](https://github.com/connor-makowski/scgraph/pull/621), [#622](https://github.com/connor-makowski/scgraph/pull/622), [#623](https://github.com/connor-makowski/scgraph/pull/623) and [#634](https://github.com/connor-makowski/scgraph/pull/634)
2. The checks and the hubs: [#584](https://github.com/connor-makowski/scgraph/pull/584), [#589](https://github.com/connor-makowski/scgraph/pull/589), [#599](https://github.com/connor-makowski/scgraph/pull/599)
3. The approximate front: [#605](https://github.com/connor-makowski/scgraph/pull/605), [#611](https://github.com/connor-makowski/scgraph/pull/611)
4. The speed limits and the hours: [#586](https://github.com/connor-makowski/scgraph/pull/586), [#625](https://github.com/connor-makowski/scgraph/pull/625), [#588](https://github.com/connor-makowski/scgraph/pull/588), [#591](https://github.com/connor-makowski/scgraph/pull/591), [#619](https://github.com/connor-makowski/scgraph/pull/619), [#626](https://github.com/connor-makowski/scgraph/pull/626), [#628](https://github.com/connor-makowski/scgraph/pull/628)
5. The parts and the zones of a network: [#594](https://github.com/connor-makowski/scgraph/pull/594), [#595](https://github.com/connor-makowski/scgraph/pull/595), [#596](https://github.com/connor-makowski/scgraph/pull/596), [#603](https://github.com/connor-makowski/scgraph/pull/603), [#607](https://github.com/connor-makowski/scgraph/pull/607), [#609](https://github.com/connor-makowski/scgraph/pull/609), [#617](https://github.com/connor-makowski/scgraph/pull/617)
6. The build by regions: [#601](https://github.com/connor-makowski/scgraph/pull/601), [#615](https://github.com/connor-makowski/scgraph/pull/615)
7. After all the others: [#632](https://github.com/connor-makowski/scgraph/pull/632), [#630](https://github.com/connor-makowski/scgraph/pull/630), [#635](https://github.com/connor-makowski/scgraph/pull/635). #632 holds the commits of all the lines above, so it comes after them. Its base is `integration/all-of-4-1`: change it to `dev` first, [#637](https://github.com/connor-makowski/scgraph/pull/637), [#639](https://github.com/connor-makowski/scgraph/pull/639), [#641](https://github.com/connor-makowski/scgraph/pull/641)

**The conflicts.** No pull request has a conflict with its base today. The lines 2 to 6 change some of the same lines, so a pull request can get a conflict after the merge of another line. `git merge-tree`, run on the last branches of these lines on 1 January 2027, finds six such pairs. #619 and #611 both change `geograph_metrics.py`. #619 and #617 change `guides/public_api.md`. #611, #617 and #615 change `DEVELOPMENT.md`. #615 also has conflicts with #599, #619 and #617, in four files, so merge it after them. The branch `integration/all-of-4-1` already holds the answer to each conflict.

**The version of the pipelines.** #589, #615, #619, #622 and #623 each set `PIPELINE_VERSION` to 9 for one pipeline or more. One new version is enough for release 4.1. A developer who builds a network between these merges must build it again after the last one.
