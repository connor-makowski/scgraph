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

## Order of the merges

No two of these pull requests change the same lines in a different way, so Git merges them without a conflict. Three of them are built on another one: #589 on #584, #588 on #586, and #591 on #588.

1. [#581](https://github.com/connor-makowski/scgraph/pull/581), [#582](https://github.com/connor-makowski/scgraph/pull/582) and [#587](https://github.com/connor-makowski/scgraph/pull/587), in any order
2. [#584](https://github.com/connor-makowski/scgraph/pull/584), then [#589](https://github.com/connor-makowski/scgraph/pull/589)
3. [#586](https://github.com/connor-makowski/scgraph/pull/586), then [#588](https://github.com/connor-makowski/scgraph/pull/588), then [#591](https://github.com/connor-makowski/scgraph/pull/591)

#587 and #589 both set `PIPELINE_VERSION` to 9 in two pipelines. One new version is enough for release 4.1. A developer who builds a network between the two merges must build it again after the second one.
