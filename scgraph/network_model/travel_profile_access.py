"""The travel profiles that may take each edge of a network.

This module is internal. `network_file` checks a file with its rules. `select`,
`join` and the edges of a `GeoGraph` read the access of each edge with it.

WORDS

- A "travel profile" is the rules of one kind of traffic on the roads, such as
  `car` or `foot`.
  The "travel profile table" of a network holds one row for each travel profile: a
  dict that starts with the `name` of the profile. The table has 1 to 8 rows. The
  "travel profile id" of a profile is the position of its row in the table.
- The "access" of an edge is one byte. Its bit i is set when the travel profile i
  may take the edge, in the direction of the edge. The array
  `edge_travel_profile_access` holds the access of each edge, by edge id.
- An edge without access data has the access 255 (`OPEN_TO_EVERY_TRAVEL_PROFILE`):
  every travel profile may take it. An edge that an edit adds gets this access. A
  connector gets it when it serves every travel profile
  (`scgraph.network_assembly.network_joining`).

EXAMPLE

A street is two-way for a person on foot, and one-way for a car:

    travel_profile_table = [{"name": "car"}, {"name": "foot"}]
    access of the edge 0 -> 1 = 0b11 = 3    car and foot
    access of the edge 1 -> 0 = 0b10 = 2    foot only

With two rows, a valid access is 1, 2, 3 or 255. An access of 0 would be an edge
that no travel profile may take, and an access of 4 names a third row that the table
does not have. With 8 rows, an edge open to all eight has the access 255: the same
value with the same meaning.

HOW A TRANSLATION GIVES NEW TRAVEL PROFILE IDS

A join and a selection give new ids to the travel profiles. A "translation" is 256
bytes for `bytes.translate`: the new access of each access, so that one pass in C
changes the array. A translation moves the bit of each travel profile to its new id.
It drops the bit of a travel profile that has no new id. The access 255 stays 255.

Example: the join of the tables [car, foot] and [foot, bike] gives the table
[car, foot, bike]. The translation of the second table moves bit 0 to bit 1, and bit
1 to bit 2. Its access 0b01 (foot) becomes 0b010. `select(travel_profiles=["foot"])`
on the first table moves bit 1 to bit 0, and drops bit 0. Its access 3 becomes 1, and
its access 1 (car) becomes 0: the selection drops this edge.
"""

from array import array
from collections.abc import Sequence
from itertools import pairwise

# One bit of a byte for each travel profile
MAX_TRAVEL_PROFILE_COUNT = 8
# The access of an edge without access data. Every travel profile may take it.
OPEN_TO_EVERY_TRAVEL_PROFILE = 255
# The travel profile of a query that names none, on a network that has it. A read
# of OpenStreetMap that names no travel profile reads the roads for it.
DEFAULT_TRAVEL_PROFILE = "car"


def get_default_travel_profile(travel_profiles: Sequence[str]) -> str | None:
    """Return the travel profile of a query that names none:
    DEFAULT_TRAVEL_PROFILE when the network has it, otherwise the only travel
    profile of the network, otherwise None.

    Example: `["bike", "car"]` gives `"car"`, `["bike"]` gives `"bike"`, and
    `["bike", "foot"]` gives None.

    Args:
        travel_profiles: The names of the travel profiles of the network.
    """
    if DEFAULT_TRAVEL_PROFILE in travel_profiles:
        return DEFAULT_TRAVEL_PROFILE
    return travel_profiles[0] if len(travel_profiles) == 1 else None


def check_travel_profile_table(travel_profile_table: object) -> None:
    """Refuse a table that is not a travel profile table.

    Raises:
        ValueError: The table is not a list of 1 to 8 rows, a row is not a dict with
            a string `name`, or two rows have the same name.
    """
    if not (
        isinstance(travel_profile_table, list)
        and 1 <= len(travel_profile_table) <= MAX_TRAVEL_PROFILE_COUNT
        and all(
            isinstance(row, dict) and isinstance(row.get("name"), str)
            for row in travel_profile_table
        )
    ):
        raise ValueError(
            "A travel profile table is a list of 1 to "
            f"{MAX_TRAVEL_PROFILE_COUNT} rows, each a dict with a string name: "
            f"got {travel_profile_table!r}"
        )
    names = [row["name"] for row in travel_profile_table]
    if len(set(names)) != len(names):
        raise ValueError(f"Two travel profiles have the same name: {names}")


def has_valid_travel_profile_access(
    edge_travel_profile_access: bytes | memoryview, travel_profile_count: int
) -> bool:
    """Return whether each access names travel profiles of the table only, and at
    least one of them, or is OPEN_TO_EVERY_TRAVEL_PROFILE. `translate` deletes
    the valid values in one pass in C: a byte that is left is not valid.

    Args:
        edge_travel_profile_access: The access of each edge.
        travel_profile_count: The count of the rows of the travel profile table.
    """
    valid = bytes(
        {*range(1, 2**travel_profile_count), OPEN_TO_EVERY_TRAVEL_PROFILE}
    )
    return not bytes(edge_travel_profile_access).translate(None, valid)


def flag_edges_open_to(
    travel_profile_id: int,
    edge_travel_profile_access: bytes | array | memoryview,
) -> bytes:
    """Return one byte for each edge: 1 when the travel profile may take the edge, 0
    otherwise. The access OPEN_TO_EVERY_TRAVEL_PROFILE has every bit.

    Example: the accesses 1, 2 and 255 give 0, 1 and 1 for the travel profile 1.
    """
    return bytes(edge_travel_profile_access).translate(
        bytes(access >> travel_profile_id & 1 for access in range(256))
    )


def flag_nodes_with_an_open_edge(
    node_first_edge_ids: array | memoryview, edge_is_open: bytes | memoryview
) -> bytes:
    """Return one byte for each node: 1 when an open edge leaves it, 0 otherwise.
    `scgraph/cpp/src/edge_selection.hpp` explains the C++ version, which returns the same
    bytes, with an example.

    Args:
        node_first_edge_ids: The edges of the node u have the ids node_first_edge_ids[u] to
            node_first_edge_ids[u + 1] - 1.
        edge_is_open: One byte for each edge, as `flag_edges_open_to` returns them.
    """
    return bytes(
        edge_is_open.find(1, first, last) >= 0
        for first, last in pairwise(node_first_edge_ids)
    )


def build_access_translation(new_ids: Sequence[int | None]) -> bytes:
    """Return the translation that moves the bit of the travel profile i to the
    bit `new_ids[i]`, and drops it when `new_ids[i]` is None. The access
    OPEN_TO_EVERY_TRAVEL_PROFILE stays the same.

    Example: `new_ids = [None, 0]` gives the access 1 to the access 2 and 3, and
    0 to the access 1.
    """
    return bytes(
        sum(
            1 << new_id
            for travel_profile_id, new_id in enumerate(new_ids)
            if new_id is not None and access >> travel_profile_id & 1
        )
        for access in range(OPEN_TO_EVERY_TRAVEL_PROFILE)
    ) + bytes([OPEN_TO_EVERY_TRAVEL_PROFILE])


def join_travel_profile_tables(
    travel_profile_tables: Sequence[Sequence[dict]],
) -> tuple[list[dict], list[bytes]]:
    """Return the travel profile table of a join of networks, and the translation of
    the access of each network. Rows of the same name are one travel profile, in the
    order of their first row.

    Args:
        travel_profile_tables: The travel profile table of each network, in the
            order of the join. A network without a table gives an empty table: its
            edges have the access OPEN_TO_EVERY_TRAVEL_PROFILE.

    Returns:
        `(travel_profile_table, access_translations)`. The table is empty when no
        network has a table.

    Raises:
        ValueError: The joined table has more than 8 rows.
    """
    joined = {}  # the row of each name, in the order of the first row
    for travel_profile_table in travel_profile_tables:
        for row in travel_profile_table:
            joined.setdefault(row["name"], dict(row))
    if joined:
        check_travel_profile_table(list(joined.values()))
    names = list(joined)
    return list(joined.values()), [
        build_access_translation([names.index(row["name"]) for row in table])
        for table in travel_profile_tables
    ]


def select_travel_profiles(
    travel_profile_table: list[dict] | None, travel_profiles: Sequence[str]
) -> tuple[list[dict], bytes]:
    """Return the rows of some travel profiles, in the order of the table, and the
    translation that gives each access the bits of these rows only.

    Args:
        travel_profile_table: The travel profile table of the network, or None for a
            network without one.
        travel_profiles: The names of the travel profiles to keep.

    Raises:
        ValueError: `travel_profiles` is empty, or a name of `travel_profiles` is
            not in the table. A network without a table has no travel profile.
    """
    names = [row["name"] for row in travel_profile_table or ()]
    if not travel_profiles or not set(travel_profiles) <= set(names):
        raise ValueError(
            f"travel_profiles must name travel profiles of the network, "
            f"{names}: got {list(travel_profiles)}"
        )
    kept_names = [name for name in names if name in travel_profiles]
    kept_rows = [
        row for row in travel_profile_table if row["name"] in kept_names
    ]
    return kept_rows, build_access_translation(
        [
            kept_names.index(name) if name in kept_names else None
            for name in names
        ]
    )
