"""Published values for the metrics of freight: speeds, hours at a hub, and CO2.

To compare a truck, a train, a ship and a plane, a metric needs the speed of each one,
the hours of each change at a hub, and the CO2 of each km. This module gives these
values with their sources. A hub is a port, an airport or a rail terminal.

| Table                             | The argument that takes it                      |
|-----------------------------------|-------------------------------------------------|
| `KM_PER_HOUR_OF_FREIGHT_2026`     | `speed_in_km_per_hour` of `create_hours_metric` |
| `HOURS_PER_HUB_OF_FREIGHT_2022`   | `hours_at_hub` of `create_hours_metric`         |
| `KG_CO2E_PER_TONNE_KM_DESNZ_2026` | `weight_per_km` of `create_metric`              |

No metric uses a table on its own: the caller gives it to the call. The name of a table
has its unit and the year of its newest source. The values of a table never change, so a
result stays the same after an upgrade. Values of another year come in a new table.

No table gives the speed on a road: it depends on the country, on the vehicle and on the
rests of the driver. So `KM_PER_HOUR_OF_FREIGHT_2026` has no key `road`, and the caller
adds it.
"""

from scgraph.infrastructure.read_only_values import ReadOnlyDict

__all__ = [
    "HOURS_PER_HUB_OF_FREIGHT_2022",
    "KG_CO2E_PER_TONNE_KM_DESNZ_2026",
    "KM_PER_HOUR_OF_FREIGHT_2026",
]

# The speed of freight in km/h, by edge mode, for `speed_in_km_per_hour`. Add the speed of
# your trucks: `{"road": 60, **KM_PER_HOUR_OF_FREIGHT_2026}`.
KM_PER_HOUR_OF_FREIGHT_2026 = ReadOnlyDict(
    {
        # A freight train of the United States, without its stops in terminals: 38.4 km/h.
        # Six large railroads report their speed every week. The speed of a railroad is
        # the mean of its 52 reports of 2026, and 38.4 is the median of the six speeds
        # (Surface Transportation Board, EP 724). In the European Union, many
        # international routes have 18 km/h (European Court of Auditors, special report
        # 08/2016).
        "rail": 38,
        # A container ship and a plane (Verschuur, Koks and Hall 2022, supplementary
        # table 3, cited below)
        "sea": 30,
        "air": 750,
    }
)

# The hours to unload freight and to load it again, when it changes from one edge mode to
# another at a hub, for `hours_at_hub`. The source publishes one value for each change,
# such as 50 hours from a truck to a ship. But a route adds two values at a hub: one for the
# edge that enters the hub, and one for the edge that leaves it. So scgraph divides each
# published value between the two edge modes, and their sum is the published value:
#
# | Hub           | Change         | Enters + leaves | Published value |
# |---------------|----------------|-----------------|-----------------|
# | Port          | Truck to train | 16 + 16         | 32 hours        |
# | Port          | Truck to ship  | 16 + 34         | 50 hours        |
# | Port          | Train to ship  | 16 + 34         | 50 hours        |
# | Airport       | Plane to plane | 9 + 9           | 18 hours        |
# | Airport       | Truck to plane | 31 + 9          | 40 hours        |
# | Rail terminal | Truck to train | 0 + 32          | 32 hours        |
#
# At a port, a truck and a train have the same 50 hours to a ship, so they have equal parts
# of their 32 hours: 16 each. The part of the ship is then 50 - 16 = 34. At an airport, two
# planes have equal parts of their 18 hours: 9 each. The part of the truck is then
# 40 - 9 = 31. No other division gives these sums. With 50 hours for the ship and 0 for the
# others, for example, a change from a truck to a train at a port would take 0 hours. At a
# rail terminal there is one change only, and the train has its 32 hours.
#
# The values are settings of a model of world trade. Its authors took them from earlier
# studies, and did not measure them. They do not say how much of these hours is a wait
# between the two vehicles. They also count a stay of the freight at the hub, in a table of
# its own. This stay is not in the values here.
# Source: Verschuur, Koks and Hall, "Ports' criticality in international trade and
# global supply-chains", Nature Communications 13, 4351 (2022),
# https://doi.org/10.1038/s41467-022-32070-0, supplementary tables 4 and 5, licence
# CC BY 4.0.
HOURS_PER_HUB_OF_FREIGHT_2022 = ReadOnlyDict(
    {
        # The stay that the table omits: for a container on the quay, 3 days in the
        # richer countries and 6 days in the others.
        "port": ReadOnlyDict({"road": 16, "rail": 16, "sea": 34}),
        # The stay that the table omits: 4 hours in the richer countries and 48 hours in
        # the others.
        "airport": ReadOnlyDict({"road": 31, "air": 9}),
        "rail_terminal": ReadOnlyDict({"rail": 32}),
    }
)

# The kg of CO2 equivalent of 1 tonne of freight over 1 km, by edge mode, for
# `weight_per_km`. CO2 equivalent counts CO2 and the other greenhouse gases in one number.
# Example: 10 tonnes by truck over 500 km are 10 x 500 x 0.09634 = 482 kg.
# Each value is the sum of two published factors: the use of the fuel, and its
# production. Their numbers are at the line of each value.
# Source: "Greenhouse gas reporting: conversion factors 2026", version 1.2,
# Department for Energy Security and Net Zero (DESNZ) of the United Kingdom,
# https://www.gov.uk/government/publications/greenhouse-gas-reporting-conversion-factors-2026.
# Contains public sector information licensed under the Open Government Licence v3.0.
KG_CO2E_PER_TONNE_KM_DESNZ_2026 = ReadOnlyDict(
    {
        "road": 0.09634,  # 0.07835 + 0.01799: articulated truck above 33 t, mean load
        "rail": 0.03274,  # 0.02583 + 0.00691: British trains, almost all diesel
        "sea": 0.01977,  # 0.01612 + 0.00365: container ship, mean of all sizes
        # 0.5313 + 0.13516: long flight, rows "Freight flights, Long-haul, to/from UK,
        # Without RF" of the source. RF is radiative forcing: the other effects of a plane
        # on the climate, such as its condensation trails. This value omits them. With
        # them (rows "With RF"), it is 1.03455.
        "air": 0.66646,
    }
)
