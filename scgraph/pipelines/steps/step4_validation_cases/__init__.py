"""
Internal step that checks a built network against known routes of the real world.

Each built-in case is one row of a CSV file in `cases/`. A file of cases with two points has the
columns `id`, `origin_lat`, `origin_lon`, `destination_lat`, `destination_lon`,
`reference`, `source`, `tolerance` and `tolerance_reason`. `source` says where
the reference comes from. A kind adds the columns that its rule reads:
`reference_back` (road_distances), `landmass` (coverage), `passage` and the four
`box_` columns (passages), `hub_kind` (hubs). The optional column `travel_profile`
names the travel profile that the case checks, such as `truck`. The other columns of a
file describe the case for a reader. A row is disabled when its id starts with `#`.

Most cases compare the route between two points with a reference. A row without
coordinates checks a property of the whole network:

- `every_hub.csv`: each hub with a road connector has a round trip by road to the largest
  component of roads around it;
- `every_sea_lane.csv`: no sea lane crosses land.

The file `steps/accepted_exceptions.csv` lists the places that these two cases accept. Its
column `kind` gives the kind of the case. A place is a correct lane, such as a canal, or a
hub with a known fault. The column `reason` says which, with the cause. A lane has its two
ends. A hub has its point in `start_lat` and `start_lon`, with 5 decimals, and no end.

A pipeline lists the cases for its network in `VALIDATION = {"cases": [...]}`.
An entry of this list is one of:

- the id of a case;
- the name of a kind, which means all the cases of that kind;
- the name of a kind, a colon and a travel profile, such as `coverage:truck`: the cases
  of that kind that name no travel profile, for this travel profile;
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
