"""Points and lines on the Earth: the storage of a coordinate as an integer, the
distance between two points and its units, the Hilbert order of points, an
index of near nodes, and the simplification of lines."""

from scgraph.geometry.hilbert import get_hilbert_order

__all__ = ["get_hilbert_order"]
