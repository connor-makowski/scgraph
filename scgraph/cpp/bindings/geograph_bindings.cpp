// Bindings of the kernels that read the arrays of a GeoGraph.
// They read the points of the nodes and the shapes of the edges (NodePoints, EdgeShapes).
// They also give the snapping index, the selection of node modes, the weights of a metric,
// the Pareto paths between two sets of nodes, on the network or on a reduction, the edge ids of
// a path, and the edges with a reversed shape of a write.
// NB_MODULE in graph_bindings.cpp calls bind_geograph.
#include <nanobind/nanobind.h>
#include <nanobind/ndarray.h>
#include <nanobind/stl/optional.h>
#include <nanobind/stl/pair.h>
#include <nanobind/stl/tuple.h>
#include <nanobind/stl/unique_ptr.h>
#include <nanobind/stl/vector.h>
#include <chrono>
#include <functional>
#include <memory>
#include <optional>
#include <span>
#include <stdexcept>
#include <tuple>
#include <utility>
#include <vector>
#include "../src/coordinates.hpp"
#include "../src/snap_index.hpp"
#include "../src/edge_ids_of_path.hpp"
#include "../src/edge_selection.hpp"
#include "../src/kept_node_graph.hpp"
#include "../src/metric_weights.hpp"
#include "../src/pareto_gaps.hpp"
#include "../src/reversed_shapes.hpp"
#include "ndarray_types.hpp"

namespace nb = nanobind;

// Returns the function raise_if_interrupted that a search of Pareto paths calls from time to time.
// Such a search can take minutes, and Python does not see Ctrl+C while C++ code runs. So this
// function asks Python, with PyErr_CheckSignals, whether the user pressed Ctrl+C. If so, it throws
// the KeyboardInterrupt of Python, and the search stops.
// The search runs without the GIL, the lock of Python, so that other threads of Python can run. The
// function needs this lock to ask Python. The search calls it very often, so it takes the lock ten
// times a second at most.
static std::function<void()> make_raise_if_interrupted() {
    using clock = std::chrono::steady_clock;
    return [last_check = clock::now()]() mutable {
        if (clock::now() - last_check < std::chrono::milliseconds(100)) return;
        nb::gil_scoped_acquire gil;
        if (PyErr_CheckSignals() != 0) throw nb::python_error();
        last_check = clock::now();
    };
}

// Returns a new Python tuple (latitude, longitude): a point is immutable, so a route, its
// legs and the other routes of a result can share it.
static PyObject* make_point(double latitude, double longitude) {
    PyObject* a = PyFloat_FromDouble(latitude);
    PyObject* b = PyFloat_FromDouble(longitude);
    PyObject* pair = a && b ? PyTuple_Pack(2, a, b) : nullptr;
    Py_XDECREF(a);
    Py_XDECREF(b);
    if (!pair) throw nb::python_error();
    return pair;
}

// Returns the points of the nodes in `ids`, as a list of (latitude, longitude) in
// degrees. One C loop builds the list, for NodePoints.take. `node_points` holds the
// latitude, then the longitude, of each node.
template <typename T>
static nb::object take_points(CoordinateArray<T> node_points, nb::list ids) {
    const T* point = node_points.data();
    const Py_ssize_t n = (Py_ssize_t)node_points.shape(0) / 2;
    if (node_points.shape(0) % 2)
        throw std::invalid_argument("node_points must hold a latitude and a longitude per node");
    const Py_ssize_t count = PyList_Size(ids.ptr());
    nb::object result = nb::steal(PyList_New(count));
    if (!result.is_valid()) throw nb::python_error();
    for (Py_ssize_t k = 0; k < count; ++k) {
        Py_ssize_t i = PyNumber_AsSsize_t(PyList_GetItem(ids.ptr(), k), PyExc_IndexError);
        if (i == -1 && PyErr_Occurred()) throw nb::python_error();
        if (i < 0) i += n;
        if (i < 0 || i >= n) throw nb::index_error("node index out of range");
        PyList_SetItem(result.ptr(), k, make_point(degrees(point[2 * i]), degrees(point[2 * i + 1])));
    }
    return result;
}

// `coordinates` (one per node of `path`) with the shape of each edge of the path between them.
// An edge with a reversed shape reads the shape of its reverse edge backwards
// (reversed_shapes.hpp).
template <typename T>
static nb::object shape_path(Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids, Int32Array edge_first_shape_point_ids,
                             Uint8Array edge_has_reversed_shape, CoordinateArray<T> shape_points, nb::list path, nb::list coordinates) {
    const int32_t* off = node_first_edge_ids.data();
    const int32_t* destination_id = edge_destination_node_ids.data();
    const int32_t* start = edge_first_shape_point_ids.data();
    const T* point = shape_points.data();
    const int64_t n = (int64_t)node_first_edge_ids.shape(0) - 1;
    const int64_t m = (int64_t)edge_destination_node_ids.shape(0);
    const int64_t k = (int64_t)shape_points.shape(0) / 2;
    if ((int64_t)edge_first_shape_point_ids.shape(0) != m + 1 || (int64_t)edge_has_reversed_shape.shape(0) != m)
        throw std::invalid_argument("one first shape point id per edge, plus one, and one flag per edge expected");
    const uint8_t* has_reversed_shape = edge_has_reversed_shape.data();
    const Py_ssize_t count = PyList_Size(path.ptr());
    if (PyList_Size(coordinates.ptr()) != count)
        throw std::invalid_argument("one point per path node expected");
    nb::object result = nb::steal(PyList_New(0));
    if (!result.is_valid()) throw nb::python_error();
    auto append = [&](PyObject* item) {
        if (PyList_Append(result.ptr(), item) < 0) throw nb::python_error();
    };
    if (count == 0) return result;
    append(PyList_GetItem(coordinates.ptr(), 0));
    Py_ssize_t origin = PyNumber_AsSsize_t(PyList_GetItem(path.ptr(), 0), PyExc_IndexError);
    if (origin == -1 && PyErr_Occurred()) throw nb::python_error();
    for (Py_ssize_t i = 1; i < count; ++i) {
        Py_ssize_t destination = PyNumber_AsSsize_t(PyList_GetItem(path.ptr(), i), PyExc_IndexError);
        if (destination == -1 && PyErr_Occurred()) throw nb::python_error();
        // Nodes added after loading (add_coord_node) have no shapes
        if (origin >= 0 && origin < n) {
            const int64_t first_edge = off[origin], last_edge = off[origin + 1];
            if (first_edge < 0 || first_edge > last_edge || last_edge > m)
                throw std::invalid_argument("invalid node_first_edge_ids");
            for (int64_t edge = first_edge; edge < last_edge; ++edge) {
                if (destination_id[edge] != destination) continue;
                int64_t first = start[edge], last = start[edge + 1];
                const bool is_reversed = has_reversed_shape[edge];
                if (is_reversed)
                    std::tie(first, last) = find_shape_of_reverse_edge({off, (size_t)n + 1}, {destination_id, (size_t)m}, {start, (size_t)m + 1}, origin, edge);
                if (first < 0 || first > last || last > k)
                    throw std::invalid_argument("invalid edge_first_shape_point_ids");
                for (int64_t i = 0; i < last - first; ++i) {
                    const int64_t p = is_reversed ? last - 1 - i : first + i;
                    PyObject* pair = make_point(degrees(point[2 * p]), degrees(point[2 * p + 1]));
                    int failed = PyList_Append(result.ptr(), pair);
                    Py_DECREF(pair);
                    if (failed < 0) throw nb::python_error();
                }
                break;
            }
        }
        append(PyList_GetItem(coordinates.ptr(), i));
        origin = destination;
    }
    return result;
}

template <typename T>
static nb::tuple bind_remove_reversed_shapes(Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids,
                                                Int32Array edge_first_shape_point_ids, CoordinateArray<T> shape_points) {
    StoredShapes<T> stored = remove_reversed_shapes<T>(
        {node_first_edge_ids.data(), node_first_edge_ids.shape(0)}, {edge_destination_node_ids.data(), edge_destination_node_ids.shape(0)},
        {edge_first_shape_point_ids.data(), edge_first_shape_point_ids.shape(0)}, {shape_points.data(), shape_points.shape(0)});
    return nb::make_tuple(owned_view(std::move(stored.edge_first_shape_point_ids)), owned_view(std::move(stored.edge_has_reversed_shape)),
                          owned_view(std::move(stored.shape_points)));
}

// Builds an OrderedSnapIndex on the points of the nodes, without a copy. The points are float64
// degrees or int32 units of 1e-7 degree. The index keeps a reference to the array, so
// the array lives as long as the index.
template <typename T>
static std::unique_ptr<OrderedSnapIndex> snap_index_from_array(CoordinateArray<T> node_points) {
    if (node_points.shape(0) % 2)
        throw std::invalid_argument("node_points must hold a latitude and a longitude per node");
    auto owner = std::make_shared<decltype(node_points)>(node_points);
    return std::make_unique<OrderedSnapIndex>(node_points.data(), int(node_points.shape(0) / 2), owner);
}

// A [latitude, longitude] pair read without nanobind's generic conversion (snapping is called
// once per point, so reading the point is a visible part of its cost). Functions of the
// limited API only: the module is built with the stable ABI
static inline bool read_double(PyObject* o, double& out) {
    if (PyFloat_Check(o) || PyLong_Check(o)) {
        out = PyFloat_AsDouble(o);
        return !(out == -1.0 && PyErr_Occurred());
    }
    return false;
}

static inline std::pair<double, double> read_point(nb::handle h) {
    PyObject* o = h.ptr();
    PyObject *a = nullptr, *b = nullptr;
    if (PyList_Check(o) && PyList_Size(o) == 2) {
        a = PyList_GetItem(o, 0);
        b = PyList_GetItem(o, 1);
    } else if (PyTuple_Check(o) && PyTuple_Size(o) == 2) {
        a = PyTuple_GetItem(o, 0);
        b = PyTuple_GetItem(o, 1);
    }
    double la, lo;
    if (a && b && read_double(a, la) && read_double(b, lo)) return {la, lo};
    PyErr_Clear();
    return nb::cast<std::pair<double, double>>(h);
}

static nb::dict quadrant_dict(const int out[4]) {
    nb::dict d;
    static const char* keys[4] = {"ne", "nw", "se", "sw"};
    for (int t = 0; t < 4; ++t) {
        if (out[t] >= 0) d[keys[t]] = out[t];
        else d[keys[t]] = nb::none();
    }
    return d;
}

void bind_geograph(nb::module_& m) {
    // float64 first: an array of another dtype (e.g. numpy's) is then converted to degrees
    m.def("take_points", &take_points<double>, nb::arg("node_points"), nb::arg("ids"));
    m.def("take_points", &take_points<int32_t>, nb::arg("node_points"), nb::arg("ids"),
       "[(latitude, longitude) of node i for i in ids] in one C loop, from the points of the nodes "
       "(latitude then longitude of each node, int32 in 1e-7 degree or float64 degrees) and a list of "
       "ids (negative ids count from the end); a route's coordinates for NodePoints.take");

    m.def("select_edges", [](Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids, Uint8Array is_node_kept,
                            std::optional<Uint8Array> is_edge_kept, std::optional<Int32Array> labels,
                            std::optional<Int32Array> edge_first_shape_point_ids,
                            std::optional<Uint8Array> edge_has_reversed_shape) {
        EdgeSelection selection = select_edges(
            {node_first_edge_ids.data(), node_first_edge_ids.shape(0)}, {edge_destination_node_ids.data(), edge_destination_node_ids.shape(0)},
            {is_node_kept.data(), is_node_kept.shape(0)},
            is_edge_kept ? std::span(is_edge_kept->data(), is_edge_kept->shape(0)) : std::span<const uint8_t>(),
            labels ? std::span(labels->data(), labels->shape(0)) : std::span<const int32_t>(),
            edge_first_shape_point_ids ? std::span(edge_first_shape_point_ids->data(), edge_first_shape_point_ids->shape(0)) : std::span<const int32_t>(),
            edge_has_reversed_shape ? std::span(edge_has_reversed_shape->data(), edge_has_reversed_shape->shape(0)) : std::span<const uint8_t>());
        return nb::make_tuple(
            owned_view(std::move(selection.node_first_edge_ids)), owned_view(std::move(selection.edge_destination_node_ids)),
            edge_first_shape_point_ids ? owned_view(std::move(selection.edge_first_shape_point_ids)) : nb::none(),
            selection.node_runs, selection.edge_runs, selection.shape_point_runs,
            selection.edges_with_dropped_reverse_edge);
    }, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("is_node_kept"),
       nb::arg("is_edge_kept") = nb::none(), nb::arg("labels") = nb::none(),
       nb::arg("edge_first_shape_point_ids") = nb::none(), nb::arg("edge_has_reversed_shape") = nb::none(),
       "The flagged nodes of a network and the edges between them, as (node_first_edge_ids, edge_destination_node_ids, "
       "edge_first_shape_point_ids, node_runs, edge_runs, shape_point_runs, edges_with_dropped_reverse_edge); explained in scgraph/cpp/src/edge_selection.hpp, "
       "same result as scgraph.network_assembly.edge_selection.select_edges");

    m.def("flag_edges_between_flagged_nodes", [](Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids,
                                                 Uint8Array is_node_flagged, std::optional<Int32Array> labels) {
        return owned_view(flag_edges_between_flagged_nodes(
            {node_first_edge_ids.data(), node_first_edge_ids.shape(0)},
            {edge_destination_node_ids.data(), edge_destination_node_ids.shape(0)},
            {is_node_flagged.data(), is_node_flagged.shape(0)},
            labels ? std::span(labels->data(), labels->shape(0)) : std::span<const int32_t>()));
    }, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("is_node_flagged"),
       nb::arg("labels") = nb::none(),
       "One byte for each edge: 1 between two flagged nodes with the same label; explained in "
       "scgraph/cpp/src/edge_selection.hpp, same result as "
       "scgraph.network_assembly.edge_selection.flag_edges_between_flagged_nodes");

    m.def("compute_weights_from_km", [](Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids, DoubleArray lengths_km,
                                          Uint8Array edge_class_ids, Uint8Array node_mode_ids,
                                          DoubleArray class_weights_per_km, DoubleArray hub_weights,
                                          std::optional<Uint16Array> edge_speed_limits,
                                          std::optional<DoubleArray> weights_per_km_at_limits) {
        return owned_view(compute_weights_from_km(
            {node_first_edge_ids.data(), node_first_edge_ids.shape(0)}, {edge_destination_node_ids.data(), edge_destination_node_ids.shape(0)},
            {lengths_km.data(), lengths_km.shape(0)}, {edge_class_ids.data(), edge_class_ids.shape(0)},
            {node_mode_ids.data(), node_mode_ids.shape(0)},
            {class_weights_per_km.data(), class_weights_per_km.shape(0)},
            {hub_weights.data(), hub_weights.shape(0)},
            edge_speed_limits ? std::span(edge_speed_limits->data(), edge_speed_limits->shape(0)) : std::span<const uint16_t>(),
            weights_per_km_at_limits ? std::span(weights_per_km_at_limits->data(), weights_per_km_at_limits->shape(0))
                                     : std::span<const double>()));
    }, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("lengths_km"), nb::arg("edge_class_ids"),
       nb::arg("node_mode_ids"), nb::arg("class_weights_per_km"), nb::arg("hub_weights"),
       nb::arg("edge_speed_limits_in_hundredths_of_km_per_hour") = nb::none(), nb::arg("weights_per_km_at_limits") = nb::none(),
       "The weight of each edge from a weight per km for each class and the weight added to it at "
       "a hub; explained in scgraph/cpp/src/metric_weights.hpp, same result as "
       "scgraph.metrics.metric_weights.compute_weights_from_km");

    m.def("check_edge_weights", [](Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids, DoubleArray weights) {
        check_edge_weights({node_first_edge_ids.data(), node_first_edge_ids.shape(0)},
                           {edge_destination_node_ids.data(), edge_destination_node_ids.shape(0)},
                           {weights.data(), weights.shape(0)});
    }, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("weights"),
       "Raise ValueError when a weight is below zero or not a number; explained in "
       "scgraph/cpp/src/metric_weights.hpp, same result as "
       "scgraph.metrics.metric_weights.check_edge_weights");

    m.def("close_edges", [](DoubleArray weights, Uint8Array edge_is_open) {
        return owned_view(close_edges({weights.data(), weights.shape(0)}, {edge_is_open.data(), edge_is_open.shape(0)}));
    }, nb::arg("weights"), nb::arg("edge_is_open"),
       "The same weights, with infinity for each edge that is not open; explained in "
       "scgraph/cpp/src/metric_weights.hpp, same result as scgraph.metrics.metric_weights.close_edges");

    m.def("flag_nodes_with_an_open_edge", [](Int32Array node_first_edge_ids, Uint8Array edge_is_open) {
        return owned_view(flag_nodes_with_an_open_edge({node_first_edge_ids.data(), node_first_edge_ids.shape(0)},
                                                       {edge_is_open.data(), edge_is_open.shape(0)}));
    }, nb::arg("node_first_edge_ids"), nb::arg("edge_is_open"),
       "One byte for each node: 1 when an open edge leaves it; explained in scgraph/cpp/src/edge_selection.hpp, "
       "same result as scgraph.network_model.travel_profile_access.flag_nodes_with_an_open_edge");

    m.def("compute_weighted_sum", [](std::vector<DoubleArray> weights_of_metrics, DoubleArray coefficients) {
        std::vector<std::span<const double>> weights;
        for (const auto& metric : weights_of_metrics) weights.emplace_back(metric.data(), metric.shape(0));
        return owned_view(compute_weighted_sum(weights, {coefficients.data(), coefficients.shape(0)}));
    }, nb::arg("weights_of_metrics"), nb::arg("coefficients"),
       "The weight of each edge as the sum of its weight in each metric times the coefficient of the "
       "metric; explained in scgraph/cpp/src/metric_weights.hpp, same result as "
       "scgraph.metrics.metric_weights.compute_weighted_sum");

    m.def("find_pareto_paths_gap_by_gap", [](Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids,
                                  std::vector<DoubleArray> weights_of_metrics, std::vector<int64_t> origin_node_ids,
                                  std::vector<int64_t> destination_node_ids, int64_t max_paths, double dominance_tolerance,
                                  int64_t max_search_labels) {
        std::vector<std::span<const double>> weights;
        for (const auto& metric : weights_of_metrics) weights.emplace_back(metric.data(), metric.shape(0));
        // The search reads the arrays only: other Python threads may run
        nb::gil_scoped_release release;
        return find_pareto_paths_gap_by_gap({node_first_edge_ids.data(), node_first_edge_ids.shape(0)},
                                            {edge_destination_node_ids.data(), edge_destination_node_ids.shape(0)}, weights,
                                            origin_node_ids, destination_node_ids, max_paths, dominance_tolerance,
                                            max_search_labels, make_raise_if_interrupted());
    }, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("weights_of_metrics"),
       nb::arg("origin_node_ids"), nb::arg("destination_node_ids"), nb::kw_only(), nb::arg("max_paths"), nb::arg("dominance_tolerance"),
       nb::arg("max_search_labels"),
       "Every Pareto path between two sets of nodes, as a list of (node ids, edge ids), and the first key "
       "of the next label when the search stopped at max_search_labels (else infinity); explained in "
       "scgraph/cpp/src/pareto_gaps.hpp, same result as scgraph.search.pareto_gaps.find_pareto_paths_gap_by_gap");

    m.def("build_kept_node_graph", [](const GraphReduction& reduction) {
        auto [kept_node_ids, node_first_edge_ids, edge_destination_node_ids, edge_reduction_edge_ids] =
            build_kept_node_graph(reduction);
        return nb::make_tuple(owned_view(std::move(kept_node_ids)), owned_view(std::move(node_first_edge_ids)),
                              owned_view(std::move(edge_destination_node_ids)), owned_view(std::move(edge_reduction_edge_ids)));
    }, nb::arg("reduction"),
       "The graph of the kept nodes of a reduction, as a tuple (kept_node_ids, node_first_edge_ids, "
       "edge_destination_node_ids, edge_reduction_edge_ids); explained in scgraph/cpp/src/kept_node_graph.hpp, "
       "same result as scgraph.search.kept_node_graph.build_kept_node_graph");

    m.def("find_pareto_paths_on_reduction", [](std::tuple<Int32Array, Int32Array, Int32Array, Int32Array> kept_node_graph,
                                               const GraphReduction& reduction, std::vector<DoubleArray> weights_of_metrics,
                                               std::vector<DoubleArray> inverse_weights_of_metrics,
                                               std::tuple<Int32Array, Int32Array> network_edges,
                                               std::vector<DoubleArray> network_weights_of_metrics,
                                               std::vector<int64_t> origin_node_ids, std::vector<int64_t> destination_node_ids,
                                               int64_t max_paths, double dominance_tolerance, int64_t max_search_labels) {
        const auto& [kept_node_ids, node_first_edge_ids, edge_destination_node_ids, edge_reduction_edge_ids] = kept_node_graph;
        const KeptNodeGraph graph{{kept_node_ids.data(), kept_node_ids.shape(0)},
                                  {node_first_edge_ids.data(), node_first_edge_ids.shape(0)},
                                  {edge_destination_node_ids.data(), edge_destination_node_ids.shape(0)},
                                  {edge_reduction_edge_ids.data(), edge_reduction_edge_ids.shape(0)}};
        std::vector<std::span<const double>> weights, inverse_weights;
        for (const auto& metric : weights_of_metrics) weights.emplace_back(metric.data(), metric.shape(0));
        for (const auto& metric : inverse_weights_of_metrics) inverse_weights.emplace_back(metric.data(), metric.shape(0));
        const auto& [network_node_first_edge_ids, network_edge_destination_node_ids] = network_edges;
        GraphEdgeArrays network{{network_node_first_edge_ids.data(), network_node_first_edge_ids.shape(0)},
                                {network_edge_destination_node_ids.data(), network_edge_destination_node_ids.shape(0)},
                                {}};
        for (const auto& metric : network_weights_of_metrics) network.weights_of_metrics.emplace_back(metric.data(), metric.shape(0));
        // The search reads the arrays only: other Python threads may run
        nb::gil_scoped_release release;
        return find_pareto_paths_on_reduction(graph, reduction, weights, inverse_weights, network, origin_node_ids,
                                              destination_node_ids, max_paths, dominance_tolerance, max_search_labels,
                                              make_raise_if_interrupted());
    }, nb::arg("kept_node_graph"), nb::arg("reduction"), nb::arg("weights_of_metrics"), nb::arg("inverse_weights_of_metrics"),
       nb::arg("network_edges"), nb::arg("network_weights_of_metrics"),
       nb::arg("origin_node_ids"), nb::arg("destination_node_ids"), nb::kw_only(), nb::arg("max_paths"),
       nb::arg("dominance_tolerance"), nb::arg("max_search_labels"),
       "Every Pareto path between two sets of nodes of a reduced geograph, as node ids of the network, and the first "
       "key of the next label when the search stopped at max_search_labels (else infinity); explained in "
       "scgraph/cpp/src/kept_node_graph.hpp, same result as "
       "scgraph.search.kept_node_graph.find_pareto_paths_on_reduction");

    m.def("find_edge_ids_of_path", [](Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids,
                                      std::vector<int64_t> path) {
        return find_edge_ids_of_path({node_first_edge_ids.data(), node_first_edge_ids.shape(0)},
                                     {edge_destination_node_ids.data(), edge_destination_node_ids.shape(0)}, path);
    }, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("path"),
       "The id of the edge between each two consecutive nodes of a path, as a list; explained in "
       "scgraph/cpp/src/edge_ids_of_path.hpp, same result as "
       "scgraph.network_model.edge_ids_of_path.find_edge_ids_of_path");

    m.def("shape_path", &shape_path<double>, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("edge_first_shape_point_ids"),
          nb::arg("edge_has_reversed_shape"), nb::arg("shape_points"), nb::arg("path"), nb::arg("coordinates"));
    m.def("shape_path", &shape_path<int32_t>, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("edge_first_shape_point_ids"),
          nb::arg("edge_has_reversed_shape"), nb::arg("shape_points"), nb::arg("path"), nb::arg("coordinates"),
          "A route's coordinates with the shapes of its edges, in one C loop, from a network file's arrays "
          "(shape points int32 in 1e-7 degree or float64 degrees) and one (latitude, longitude) per path "
          "node; for EdgeShapes.coordinate_path");

    m.def("remove_reversed_shapes", &bind_remove_reversed_shapes<double>, nb::arg("node_first_edge_ids"),
          nb::arg("edge_destination_node_ids"), nb::arg("edge_first_shape_point_ids"), nb::arg("shape_points"));
    m.def("remove_reversed_shapes", &bind_remove_reversed_shapes<int32_t>, nb::arg("node_first_edge_ids"),
          nb::arg("edge_destination_node_ids"), nb::arg("edge_first_shape_point_ids"), nb::arg("shape_points"),
          "The shapes of a network file without the shape points of the edges with a reversed shape, as (edge_first_shape_point_ids, "
          "edge_has_reversed_shape, shape_points); explained in scgraph/cpp/src/reversed_shapes.hpp, same result as "
          "scgraph.network_model.reversed_shapes.remove_reversed_shapes");

    // Raised by OrderedSnapIndex when the nodes are too scattered; a ValueError for callers
    nb::exception<node_order_error>(m, "NodeOrderError", PyExc_ValueError);
    nb::class_<OrderedSnapIndex>(m, "OrderedSnapIndex",
        "Closest node of a point on the sphere, for snapping to a GeoGraph (exact, ties to the lowest id)")
        .def("__init__", [](OrderedSnapIndex* self, nb::handle points) {
            auto owned = std::make_shared<std::vector<double>>();
            nb::sequence seq = nb::borrow<nb::sequence>(points);
            size_t count = nb::len(seq);
            owned->reserve(2 * count);
            for (nb::handle point : seq) {
                // read_point raises std::bad_cast for a value that is not a pair of
                // numbers. The pure-Python index raises TypeError with this message.
                try {
                    auto [la, lo] = read_point(point);
                    owned->push_back(la);
                    owned->push_back(lo);
                } catch (const std::bad_cast&) {
                    throw nb::type_error(
                        "points must be a sequence of [latitude, longitude] pairs. "
                        "Use OrderedSnapIndex.from_array for one flat array of coordinates");
                }
            }
            new (self) OrderedSnapIndex(owned->data(), int(count), owned);
        }, nb::arg("points"), "Index the points, a sequence of [latitude, longitude] in degrees")
        // float64 first: a numpy array of another dtype is then converted to degrees
        .def_static("from_array", &snap_index_from_array<double>, nb::arg("node_points"))
        .def_static("from_array", &snap_index_from_array<int32_t>, nb::arg("node_points"),
           "The same index, from one array that holds the latitude then the longitude of each node: "
           "float64 degrees, or int32 units of 1e-7 degree as network files store them. The index "
           "reads it in place and keeps it while it lives: changing its values afterwards gives "
           "wrong answers (build a new index)")
        .def("closest_idx", [](const OrderedSnapIndex& self, nb::handle point) {
            auto [la, lo] = read_point(point);
            return self.closest_idx(la, lo);
        }, nb::arg("point"), "Id of the indexed point closest to point; point is a [latitude, longitude] pair")
        .def("closest_idx_per_quadrant", [](const OrderedSnapIndex& self, nb::handle point) {
            auto [la, lo] = read_point(point);
            int out[4];
            self.closest_idx_per_quadrant(la, lo, out);
            return quadrant_dict(out);
        }, nb::arg("point"),
           "Id of the closest indexed point in each quadrant around point, as a dict with the keys 'ne', 'nw', 'se', 'sw' (None if the quadrant is empty)");
}
