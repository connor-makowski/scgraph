"""Read the hub tables.

A hub is a place where goods change from one kind of transport to another: a port, an
airport or a rail terminal. A hub table is one of the four CSV files that a multimodal
pipeline reads. `ports`, `airports` and `rail_terminals` have one row for each hub.
`flights` has one row for each pair of airports with regular flights.
`step2_hub_connectors` joins the networks at the hubs.

WHERE THE TABLES ARE
    The four tables are files of the folder `hub_tables/` of the scgraph repository.
    The package does not contain them. `hub_tables/README.md` gives the columns, the
    source and the licence of each table. It also says how to add a hub.

    A pipeline puts the rows of `HUB_SOURCE_TABLE` in its `SOURCE_TABLE`. The runner
    of the pipelines then downloads each table, as it downloads every other source.
    The `url` of a row names the file at one commit of the repository,
    `HUB_TABLES_COMMIT`. So one version of scgraph reads the same hubs on every
    machine.

WHAT A READER RETURNS
    Each reader takes the path of one downloaded table. `read_ports`, `read_airports`
    and `read_rail_terminals` return one `Hub` for each row. `read_flights` returns
    the two airport ids of each row.

    Example: the row `30260,Arhus,56.15,10.216667,Coastal (Breakwater),1` of the
    ports table gives one `Hub`. Its node mode is `port`, its id is 30260 and its
    point is [56.15, 10.216667]. Its last column is 1, so a railway serves the port.
    This hub can join the road, sea and rail networks.
"""

import csv
import os
from collections.abc import Iterator

from scgraph.network_assembly.network_joining import NODE_MODES_JOINED_BY_HUB
from scgraph.pipelines.steps.step2_hub_connectors import Hub

# HUB_TABLES_COMMIT is the id of a commit of the scgraph repository. A build downloads
# the hub tables of this commit. So a changed table has no effect before this id
# changes, and the commit must stay in the history of `dev`. The docstring of
# `utils/build_hub_tables.py` gives the procedure to change it.
HUB_TABLES_COMMIT = "4245f949d89c20b85da9f0f76926d2e0f8910e30"


def _describe_table(
    name: str, credit: str, license: str, license_url: str, version: str
):
    return {
        "name": name,
        "url": (
            "https://raw.githubusercontent.com/connor-makowski/scgraph/"
            f"{HUB_TABLES_COMMIT}/hub_tables/{name}.csv"
        ),
        "credit": credit,
        "license": license,
        "license_url": license_url,
        "version": version,
    }


# The sources of the hub tables: rows of the `SOURCE_TABLE` of a pipeline
HUB_SOURCE_TABLE = [
    _describe_table(
        "ports",
        "National Geospatial-Intelligence Agency, World Port Index (Pub. 150)",
        "LicenseRef-US-Government-Work",
        "https://msi.nga.mil/Publications/WPI",
        "UpdatedPub150.csv, SHA-256 315644f1e7796629",
    ),
    _describe_table(
        "airports",
        "OurAirports",
        "LicenseRef-public-domain",
        "https://ourairports.com/data/",
        "airports.csv at commit 1cdbf9cbed1e47bed8f115ec173b91aeb999e44f",
    ),
    _describe_table(
        "flights",
        "The OpenSky Network, flight list (Strohmeier et al., Earth Syst. Sci. "
        "Data 13, 357-366, 2021); US Bureau of Transportation Statistics, "
        "T-100 Segment; Eurostat, air transport routes (avia_par, avia_gor)",
        "CC-BY-4.0",
        "https://zenodo.org/records/5815448",
        "flights of 2021: OpenSky v21.12; T-100 and Eurostat read on 2026-11-17",
    ),
    _describe_table(
        "rail_terminals",
        "Wikidata",
        "CC0-1.0",
        "https://www.wikidata.org/wiki/Wikidata:Licensing",
        "query of 2026-11-16",
    ),
]


def _read_rows(filename: str | os.PathLike) -> Iterator[dict]:
    with open(filename, newline="", encoding="utf-8") as file:
        yield from csv.DictReader(file)


def _get_point(row: dict) -> list[float]:
    return [float(row["latitude"]), float(row["longitude"])]


def read_ports(filename: str | os.PathLike) -> list[Hub]:
    """The ports of a ports table; a port served by rail also joins the rail network.

    Two rows of the table can have the same number. The place then tells whether they are
    the same port:

    | Number | Names of the two rows           | Places    | The function returns  |
    |--------|---------------------------------|-----------|-----------------------|
    | 400    | Seydhisfjordhur, Seydisfjordur  | the same  | one port, the 1st row |
    | 46135  | Escravos Oil Terminal, Lekki    | different | two ports             |
    """
    first_row_of_each_port = {}
    for row in _read_rows(filename):
        port = row["id"], row["latitude"], row["longitude"]
        first_row_of_each_port.setdefault(port, row)
    return [
        Hub(
            "port",
            int(row["id"]),
            _get_point(row),
            (*NODE_MODES_JOINED_BY_HUB["port"], "sea")
            + (("rail",) if row["rail"] == "1" else ()),
            row["harbor_type"] == "Open Roadstead",
        )
        for row in first_row_of_each_port.values()
    ]


def read_airports(filename: str | os.PathLike) -> list[Hub]:
    """The airports of an airports table; an airport joins the road network."""
    return [
        Hub(
            "airport",
            int(row["id"]),
            _get_point(row),
            NODE_MODES_JOINED_BY_HUB["airport"],
        )
        for row in _read_rows(filename)
    ]


def read_rail_terminals(filename: str | os.PathLike) -> list[Hub]:
    """The terminals of a rail terminals table; a terminal joins the road and rail
    networks."""
    return [
        Hub(
            "rail_terminal",
            int(row["id"]),
            _get_point(row),
            NODE_MODES_JOINED_BY_HUB["rail_terminal"],
        )
        for row in _read_rows(filename)
    ]


def read_flights(filename: str | os.PathLike) -> list[tuple[int, int]]:
    """The two airport ids of each pair of airports with regular flights."""
    return [
        (int(row["airport_a"]), int(row["airport_b"]))
        for row in _read_rows(filename)
    ]
