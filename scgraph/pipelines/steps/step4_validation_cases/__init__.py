"""
Internal step that checks a built network against known routes of the real world.

Each built-in case is one row of a CSV file in `cases/`. Most cases have two points, and
compare the route between them with a reference. Their files have the
columns `id`, `origin_lat`, `origin_lon`, `destination_lat`, `destination_lon`,
`reference`, `source`, `tolerance` and `tolerance_reason`. `source` says where
the reference comes from. A kind adds the columns that its rule reads:
`reference_back` (road_distances), `landmass` (coverage), `passage` and the four
`box_` columns (passages), `hub_kind` (hubs). The optional column `travel_profile`
names the travel profile that the case checks, such as `truck`. The other columns of a
file describe the case for a reader. A row is disabled when its id starts with `#`.

A row without points checks a property of the whole network. The docstring of
`validate_network` gives the exact rules:

- `every_hub.csv`: a trip by road can leave each hub and come back. A hub is a port, an
  airport or a rail terminal;
- `every_sea_lane.csv`: no sea lane crosses land.

These two cases check every place of the network, and some places must not stop a network
release. The file `steps/accepted_exceptions.csv` lists them. Its columns are:

- `kind`: the kind of the case that accepts the place;
- `name`: the name of the place, for the log;
- `start_lat`, `start_lon`, `end_lat`, `end_lon`: the two ends of a segment of a lane. A
  hub has one point, in `start_lat` and `start_lon`, with 5 decimals. Its `end_lat` and
  `end_lon` are empty;
- `reason`: why the place is accepted. The network can be correct there, as on a canal that
  the maps do not show. Or the place has a known fault, and the reason gives its cause.

A pipeline lists the cases for its network in `VALIDATION = {"cases": [...]}`.
An entry of this list is one of:

- the id of a case;
- the name of a kind, which means all the cases of that kind;
- the name of a kind, a colon and a travel profile. Example: `coverage:truck` means all
  the cases of `coverage`, checked for a truck. It leaves out a case whose row already
  names a travel profile;
- a dictionary that describes a case directly.

A regional pipeline gives `{"cases": {region: [...]}}`, one such list for each
region. The docstring of `scgraph.pipelines.validate_network` gives the kinds of
cases and their rules.
"""

from scgraph.pipelines.steps.step4_validation_cases.validation import (
    RULES as RULES,
    ValidationResult as ValidationResult,
    find_validation_cases_of_metadata as find_validation_cases_of_metadata,
    keep_cases_that_can_be_checked as keep_cases_that_can_be_checked,
    load_validation_cases as load_validation_cases,
    validate_network as validate_network,
)
