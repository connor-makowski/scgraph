"""Published values for the metrics of goods: speeds, hours at a hub, and CO2.

No metric uses a table on its own: the caller passes it to `create_hours_metric` or
to `create_metric`. The name of a table gives its unit and the year of its newest
source. A table never changes: values of another year come in a new table.

The keys are edge modes, and node modes of hubs. No table gives the speed on a road:
it depends on the country, on the vehicle and on the rests of the driver.
"""

from scgraph.infrastructure.read_only_values import ReadOnlyDict

__all__ = [
    "HOURS_PER_HUB_OF_FREIGHT_2022",
    "KG_CO2E_PER_TONNE_KM_DESNZ_2026",
    "KM_PER_HOUR_OF_FREIGHT_2026",
]

# The speeds of goods, for `speed_kmh`. Add the speed of your trucks:
# `{"road": 60, **KM_PER_HOUR_OF_FREIGHT_2026}`.
KM_PER_HOUR_OF_FREIGHT_2026 = ReadOnlyDict(
    {
        # The median of the six large railroads of the United States: 38.4 km/h, the
        # mean of the 52 weekly reports of 2026, without the stops in terminals
        # (Surface Transportation Board, EP 724). In the European Union, many
        # international routes have 18 km/h (European Court of Auditors, special
        # report 08/2016).
        "rail": 38,
        # A container ship and a plane (Verschuur, Koks and Hall 2022, supplementary
        # table 3, cited below)
        "sea": 30,
        "air": 750,
    }
)

# The hours to load and unload goods that change from one mode to another, for
# `hours_at_hub`. They are settings of a model of world trade, which its authors took
# from earlier studies. A route adds two values at a hub: that of the mode by which it
# enters, and that of the mode by which it leaves. Their sum is the published value.
# Source: Verschuur, Koks and Hall, "Ports' criticality in international trade and
# global supply-chains", Nature Communications 13, 4351 (2022),
# https://doi.org/10.1038/s41467-022-32070-0, supplementary tables 4 and 5, licence
# CC BY 4.0. scgraph divides each published value between the two modes.
HOURS_PER_HUB_OF_FREIGHT_2022 = ReadOnlyDict(
    {
        # 16 + 34 = 50 hours between a truck or a train and a ship, 16 + 16 = 32 between
        # a truck and a train. The article adds the stay on the quay, which this table
        # omits: 3 days for a container in the richer countries, 6 days in the others.
        "port": ReadOnlyDict({"road": 16, "rail": 16, "sea": 34}),
        # 31 + 9 = 40 hours between a truck and a plane, 9 + 9 = 18 between two planes.
        # The article adds a stay, which this table omits: 4 hours in the richer
        # countries, 48 hours in the others.
        "airport": ReadOnlyDict({"road": 31, "air": 9}),
        "rail_terminal": ReadOnlyDict({"rail": 32}),
    }
)

# The kg of CO2 equivalent of 1 tonne over 1 km, for `weight_per_km`. Each value is
# the sum of two published factors: the use of the fuel, and its production.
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
        # Without RF". It omits the other effects of a plane on the climate, such as its
        # condensation trails. With them (rows "With RF"), it is 1.03455.
        "air": 0.66646,
    }
)
