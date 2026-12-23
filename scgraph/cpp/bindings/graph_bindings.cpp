#include <nanobind/nanobind.h>
#include <cmath>
#include <nanobind/stl/vector.h>
#include <nanobind/stl/pair.h>
#include <nanobind/stl/unordered_map.h>
#include <nanobind/stl/set.h>
#include <nanobind/stl/optional.h>
#include <nanobind/stl/variant.h>
#include <nanobind/stl/function.h>
#include <nanobind/stl/string.h>
#include <nanobind/stl/tuple.h>
#include <nanobind/ndarray.h>
#include <nanobind/stl/shared_ptr.h>
#include <nanobind/stl/unique_ptr.h>
#include <nanobind/operators.h>
#include <algorithm>
#include <span>
#include <string>
#include <stdexcept>
#include <memory>
#include <type_traits>
#include <typeinfo>
#include <tuple>
#include "../src/graph.hpp"
#include "../src/contraction_hierarchies.hpp"
#include "../src/transit_node_routing.hpp"
#include "ndarray_types.hpp"

namespace nb = nanobind;
using namespace nb::literals;

// A search takes an origin of three kinds: a node id, a set of node ids, or a dict of
// node ids and start distances. The caster of std::variant reads the dict {0: 5} as
// the set {0}, because its first pass refuses the int 5 as a double. The start
// distance is then lost. This caster chooses the kind from the Python type, as the
// pure-Python check does. A node id is any integer with __index__, such as a numpy
// integer, and a set may be a frozenset.
namespace nanobind::detail {
template <> struct type_caster<NodeIdVariant> {
    NB_TYPE_CASTER(NodeIdVariant, union_name(make_caster<int>::Name,
                                             make_caster<std::unordered_map<int, double>>::Name,
                                             make_caster<std::set<int>>::Name))

    template <typename T>
    bool load_as(handle src, uint32_t flags, cleanup_list* cleanup) {
        make_caster<T> caster;
        if (!caster.from_python(src, flags_for_local_caster<T>(flags), cleanup)) return false;
        value = caster.operator cast_t<T>();
        return true;
    }

    bool from_python(handle src, uint32_t flags, cleanup_list* cleanup) noexcept {
        if (PyIndex_Check(src.ptr())) return load_as<int>(src, flags, cleanup);
        if (PyDict_Check(src.ptr())) return load_as<std::unordered_map<int, double>>(src, flags, cleanup);
        if (PyAnySet_Check(src.ptr())) return load_as<std::set<int>>(src, flags, cleanup);
        return false;
    }

    static handle from_cpp(const NodeIdVariant& node_ids, rv_policy policy, cleanup_list* cleanup) noexcept {
        return std::visit([&](const auto& v) {
            return make_caster<std::decay_t<decltype(v)>>::from_cpp(v, policy, cleanup);
        }, node_ids);
    }
};
}  // namespace nanobind::detail

// A file name is a str or an os.PathLike, as in the pure-Python build. os.fspath raises
// a TypeError for any other type.
static std::string read_file_name(const nb::object& path) {
    return nb::cast<std::string>(nb::module_::import_("os").attr("fspath")(path));
}

// Warn that `name`, a dict of extra arguments, is deprecated and has no effect, if the
// caller gave it. The pure-Python class gives the same warning.
static void warn_deprecated_kwargs(const char* name, nb::handle value) {
    if (value.is_none()) return;
    std::string message = std::string("`") + name +
        "` is deprecated. It has no effect. Pass `settled_limit` and `heuristic_fn`.";
    if (PyErr_WarnEx(PyExc_DeprecationWarning, message.c_str(), 1) < 0)
        throw nb::python_error();
}

static std::pair<int, std::optional<int>> read_hierarchy_options(
    nb::handle settled_limit,
    nb::handle heuristic_fn,
    nb::handle lazy,
    std::optional<nb::handle> num_transit_nodes = std::nullopt) {
    nb::object check = nb::module_::import_("scgraph.search.graph_utils").attr("check_hierarchy_options");
    nb::tuple counts = num_transit_nodes
        ? nb::cast<nb::tuple>(check(settled_limit, heuristic_fn, lazy, *num_transit_nodes))
        : nb::cast<nb::tuple>(check(settled_limit, heuristic_fn, lazy));
    int limit = nb::cast<int>(counts[0]);
    std::optional<int> transit = counts[1].is_none()
        ? std::nullopt
        : std::optional<int>(nb::cast<int>(counts[1]));
    return {limit, transit};
}

static nb::object read_graph_targets(nb::handle targets, const char* allowed_targets_name) {
    nb::module_ graph_utils = nb::module_::import_("scgraph.search.graph_utils");
    return graph_utils.attr("read_target_names")(targets, graph_utils.attr(allowed_targets_name));
}

template <typename Fn>
static decltype(auto) run_with_heuristic_error_check(Fn&& fn) {
    try {
        return fn();
    } catch (const std::bad_cast&) {
        throw nb::type_error("heuristic_fn must return a number.");
    }
}

static HeuristicCallback read_heuristic_callback(nb::handle heuristic_fn) {
    if (heuristic_fn.is_none()) {
        return HeuristicCallback{};
    }
    if (!PyCallable_Check(heuristic_fn.ptr())) {
        throw nb::type_error("heuristic_fn must be callable or None.");
    }
    HeuristicCallback cb;
    cb.call = nb::cast<std::function<double(CHGraph*, int)>>(heuristic_fn);
    // Non-owning pointer kept alive by `cb.call`'s pyfunc_wrapper, used for
    // cyclic GC traversal and Python equality comparison.
    cb.handle = heuristic_fn.ptr();
    cb.equals = [](void* a, void* b) -> bool {
        int equal = PyObject_RichCompareBool(static_cast<PyObject*>(a), static_cast<PyObject*>(b), Py_EQ);
        if (equal < 0) {
            throw nb::python_error();
        }
        return equal == 1;
    };
    // The heuristic gets a raw pointer, so the Python object that it may keep does not own
    // the hierarchy. When such an object exists, it receives a copy of the shared pointer,
    // deleted with the object, as the shared_ptr caster of nanobind does for a new object.
    cb.share_built_hierarchy = [](const std::shared_ptr<CHGraph>& hierarchy) {
        // Every build runs inside a bound call, which holds the GIL. Taking it again costs
        // nothing, and keeps this function right if a build ever runs without it.
        nb::gil_scoped_acquire gil;
        nb::object received_hierarchy = nb::find(hierarchy.get());
        if (received_hierarchy.is_valid()) {
            nb::keep_alive_cb(received_hierarchy, new std::shared_ptr<CHGraph>(hierarchy),
                              [](void* share) noexcept { delete static_cast<std::shared_ptr<CHGraph>*>(share); });
        }
    };
    return cb;
}

static int graph_tp_traverse(PyObject* self, visitproc visit, void* arg) {
    Py_VISIT(Py_TYPE(self));
    if (nb::inst_ready(self)) {
        Graph* g = nb::inst_ptr<Graph>(self);
        if (void* p = g->get_ch_heuristic_handle()) {
            Py_VISIT(static_cast<PyObject*>(p));
        }
        if (void* p = g->get_tnr_heuristic_handle()) {
            Py_VISIT(static_cast<PyObject*>(p));
        }
    }
    return 0;
}

static int graph_tp_clear(PyObject* self) {
    if (nb::inst_ready(self)) {
        Graph* g = nb::inst_ptr<Graph>(self);
        g->remove_contraction_hierarchy();
        g->remove_tnr_hierarchy();
    }
    return 0;
}

static PyType_Slot graph_slots[] = {
    {Py_tp_traverse, reinterpret_cast<void*>(graph_tp_traverse)},
    {Py_tp_clear, reinterpret_cast<void*>(graph_tp_clear)},
    {0, nullptr},
};

// Helper function to convert GraphResult to dict
static nb::dict graph_result_to_dict(const GraphResult& r) {
    nb::dict d;
    d["path"] = r.path.empty() ? nb::object(nb::list()) : nb::cast(r.path);
    d["weight"] = r.weight;
    return d;
}

// Returns an array.array of Python with the values. type_code is "i" for int, "d" for double.
template <class T>
static nb::object make_python_array(const char* type_code, const std::vector<T>& values) {
    nb::object python_array = nb::module_::import_("array").attr("array")(type_code);
    python_array.attr("frombytes")(nb::steal(PyMemoryView_FromMemory(
        const_cast<char*>(reinterpret_cast<const char*>(values.data())),
        static_cast<Py_ssize_t>(values.size() * sizeof(T)), PyBUF_READ)));
    return python_array;
}

// Helper function to convert TreeData to dict
static nb::dict tree_data_to_dict(const TreeData& t) {
    nb::dict d;
    d["origin_id"] = t.origin_id;
    d["predecessors"] = make_python_array("i", t.predecessors);
    d["weights"] = make_python_array("d", t.weights);
    return d;
}

// Returns the values of a tree of the caller, read in place. A tree that comes from a JSON file
// holds lists: they are copied into an array first.
template <class ValueArray>
static ValueArray read_values_of_tree(const nb::dict& tree_data, const char* key, const char* type_code) {
    ValueArray values;
    const nb::object given = tree_data[key];
    if (!nb::try_cast(given, values, false)) {
        std::vector<std::remove_const_t<typename ValueArray::Scalar>> numbers;
        if (!nb::try_cast(given, numbers)) {
            throw nb::type_error("The predecessors of a tree must be integers, and its weights must be numbers");
        }
        values = nb::cast<ValueArray>(make_python_array(type_code, numbers));
    }
    return values;
}

// Helper function to convert dict to TreeData
static TreeData dict_to_tree_data(const nb::dict& d) {
    const auto predecessors = read_values_of_tree<Int32Array>(d, "predecessors", "i");
    const auto weights = read_values_of_tree<DoubleArray>(d, "weights", "d");
    return TreeData{
        nb::cast<NodeIdVariant>(d["origin_id"]),
        std::vector<int>(predecessors.data(), predecessors.data() + predecessors.size()),
        std::vector<double>(weights.data(), weights.data() + weights.size())
    };
}

// Returns true if a TreeData entry is the default-constructed sentinel (not yet computed)
static bool is_empty_tree_data(const TreeData& t) {
    return t.predecessors.empty();
}

// Appends the edges of one node, given as a dict {destination id: weight}, in the order
// of the dict. A search visits the edges of a node in this order, as in the pure-Python class.
static void read_row(nb::handle row, std::vector<int32_t>& edge_destination_node_ids,
                     std::vector<double>& weights) {
    if (!PyDict_Check(row.ptr())) {
        throw nb::type_error("each node of a graph must be a dict {destination id: weight}");
    }
    PyObject *key, *value;
    Py_ssize_t cursor = 0;
    while (PyDict_Next(row.ptr(), &cursor, &key, &value)) {
        // An exact int key and an exact int or float weight convert without Python code.
        // Another type runs its __index__ or __float__, which can change the dict and free
        // the key or the weight. The tuple keeps both alive during the conversion, the
        // caller holds the dict, and PyDict_Next stays inside the dict that it finds.
        const bool can_run_python_code =
            !PyLong_CheckExact(key) || !(PyFloat_CheckExact(value) || PyLong_CheckExact(value));
        nb::object held;
        if (can_run_python_code) {
            held = nb::make_tuple(nb::handle(key), nb::handle(value));
        }
        const long long destination_id = PyLong_AsLongLong(key);
        const bool is_node_id = !(destination_id == -1 && PyErr_Occurred()) &&
                                destination_id >= INT32_MIN && destination_id <= INT32_MAX;
        const double weight = is_node_id ? PyFloat_AsDouble(value) : -1.0;
        if (!is_node_id || (weight == -1.0 && PyErr_Occurred())) {
            PyErr_Clear();
            throw nb::type_error("a graph maps each destination id (int) to a weight (number)");
        }
        edge_destination_node_ids.push_back(static_cast<int32_t>(destination_id));
        weights.push_back(weight);
    }
}

template <class Edges>
static nb::dict row_to_dict(const Edges& edges) {
    nb::dict row;
    for (const auto& [destination_id, weight] : edges) row[nb::int_(destination_id)] = nb::float_(weight);
    return row;
}

// This function returns a copy of `ids` as a memoryview of int32 items. Python reads it as a list of
// ints. The copy is one block of memory: a list would build one Python object for each id, and a
// search on a reduced graph reads these ids at each query.
static nb::object copy_to_memoryview(const std::vector<int32_t>& ids) {
    const nb::bytes copy(reinterpret_cast<const char*>(ids.data()), ids.size() * sizeof(int32_t));
    return nb::steal(PyMemoryView_FromObject(copy.ptr())).attr("cast")("i");
}

static nb::list rows_to_list(const CsrGraph& g) {
    nb::list rows;
    for (int u = 0; u < g.size(); ++u) rows.append(row_to_dict(g[u]));
    return rows;
}

// Reads forward_graph or backward_graph of a CHGraph from a Python list of dicts
// {destination id: weight}, and keeps the order of each dict.
static CsrGraph read_csr_graph(nb::handle rows) {
    if (!PySequence_Check(rows.ptr()) || PyUnicode_Check(rows.ptr()) || PyBytes_Check(rows.ptr())) {
        throw nb::type_error("forward_graph and backward_graph must each be a list of dicts {destination id: weight}");
    }
    std::vector<int32_t> node_first_edge_ids{0};
    std::vector<int32_t> edge_destination_node_ids;
    std::vector<double> weights;
    for (nb::handle row : rows) {
        read_row(row, edge_destination_node_ids, weights);
        check_edge_count(edge_destination_node_ids.size());
        node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
    }
    return CsrGraph(std::move(node_first_edge_ids), std::move(edge_destination_node_ids), std::move(weights));
}

// Reads forward_graph or backward_graph of a saved CHGraph from a JSON list of dicts that map a
// destination id, written as a string, to a weight.
static CsrGraph read_json_csr_graph(nb::list raw_graph) {
    std::vector<int32_t> node_first_edge_ids{0};
    node_first_edge_ids.reserve(raw_graph.size() + 1);
    std::vector<int32_t> edge_destination_node_ids;
    std::vector<double> weights;
    for (auto item : raw_graph) {
        nb::dict row = nb::cast<nb::dict>(item);
        for (auto [k, v] : row) {
            double weight;
            if (!nb::try_cast<double>(v, weight)) {
                throw nb::type_error("a graph maps each destination id (int) to a weight (number)");
            }
            edge_destination_node_ids.push_back(static_cast<int32_t>(std::stoi(nb::cast<std::string>(k))));
            weights.push_back(weight);
        }
        check_edge_count(edge_destination_node_ids.size());
        node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
    }
    return CsrGraph(std::move(node_first_edge_ids), std::move(edge_destination_node_ids), std::move(weights));
}

// Reads a JSON list of dicts that map a node id, written as a string, to a number: the
// original_graph of a saved CHGraph, or the access nodes of a saved TNRGraph.
static std::vector<std::unordered_map<int, double>> read_json_node_maps(nb::list raw_graph) {
    std::vector<std::unordered_map<int, double>> graph;
    graph.reserve(raw_graph.size());
    for (auto item : raw_graph) {
        nb::dict row = nb::cast<nb::dict>(item);
        std::unordered_map<int, double> node_map;
        for (auto [k, v] : row) {
            double weight;
            if (!nb::try_cast<double>(v, weight)) {
                throw nb::type_error("a graph maps each destination id (int) to a weight (number)");
            }
            node_map[std::stoi(nb::cast<std::string>(k))] = weight;
        }
        graph.push_back(std::move(node_map));
    }
    return graph;
}

// A Graph from edges stored by origin. The graph reads the three arrays in place and keeps
// them alive.
static std::unique_ptr<Graph> csr_graph(Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids, DoubleArray weights) {
    if (node_first_edge_ids.shape(0) < 1 || edge_destination_node_ids.shape(0) != weights.shape(0)) {
        throw std::invalid_argument("expected one first edge id per node plus one and one weight per edge");
    }
    std::shared_ptr<const void> owner =
        std::make_shared<std::tuple<Int32Array, Int32Array, DoubleArray>>(node_first_edge_ids, edge_destination_node_ids, weights);
    auto graph = std::make_unique<Graph>();
    graph->load_csr(node_first_edge_ids.data(), edge_destination_node_ids.data(), weights.data(),
                    (int)node_first_edge_ids.shape(0) - 1, (int64_t)edge_destination_node_ids.shape(0), owner);
    return graph;
}

// The edges by origin (node_first_edge_ids, edge_destination_node_ids, weights), in the order searches visit them, as
// read-only memoryviews of the graph's own arrays: the capsule's copy of the handle keeps
// them alive after the graph is edited or deleted. With an order (order[new] = old), the
// rows of the nodes in that order, edge_destination_node_ids renumbered, in one new copy
static nb::tuple graph_csr(const Graph& graph, std::optional<std::vector<int32_t>> order) {
    auto* edges = new CsrGraph(graph.edges());
    nb::capsule owner(edges, [](void* edges) noexcept { delete static_cast<CsrGraph*>(edges); });
    if (order) {
        const int n = edges->size();
        std::vector<int32_t> new_id(n, -1), node_first_edge_ids{0}, edge_destination_node_ids;
        std::vector<double> weights;
        if (order->size() != static_cast<size_t>(n)) throw nb::index_error("order must list every node once");
        for (int32_t i = 0; i < n; ++i) {
            const int32_t old = (*order)[i];
            if (old < 0 || old >= n || new_id[old] != -1) throw nb::index_error("order must list every node once");
            new_id[old] = i;
        }
        edge_destination_node_ids.reserve(edges->edges());
        weights.reserve(edges->edges());
        for (int32_t old : *order) {
            for (const auto& [destination_id, weight] : (*edges)[old]) {
                edge_destination_node_ids.push_back(new_id[destination_id]);
                weights.push_back(weight);
            }
            // At most the graph's edge count, which fits in int32 (CsrGraph)
            node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
        }
        *edges = CsrGraph(std::move(node_first_edge_ids), std::move(edge_destination_node_ids), std::move(weights));
    }
    auto view = [&](auto values) {
        using Value = typename decltype(values)::element_type;
        return nb::ndarray<nb::memview, Value, nb::ndim<1>>(values.data(), {values.size()}, owner);
    };
    return nb::make_tuple(view(edges->all_node_first_edge_ids()), view(edges->all_edge_destination_node_ids()), view(edges->all_weights()));
}

// GraphAttribute gives an id to each attribute of a Graph that returns a view. A view is an object
// of the class NodeEdges, ReductionMarks or ReducedNodeChainIds of scgraph/network_model/array_views.py. The view
// passes this id to the method _read_item at each read of an item.
enum class GraphAttribute {
    GRAPH, INVERSE_GRAPH, SEARCH_GRAPH, SEARCH_INVERSE_GRAPH, REDUCED_GRAPH, REDUCED_INVERSE_GRAPH,
    IS_REDUCED, REDUCED_NODE_CHAIN_IDS
};

// This function returns the view of the attribute `attribute` of the Graph `graph`. The class of
// the view says what an item is: the marks of the reduction, the chain ids, or the edges of a node.
static nb::object build_view_of(nb::handle graph, GraphAttribute attribute) {
    const char* class_name = "NodeEdges";
    if (attribute == GraphAttribute::IS_REDUCED) {
        class_name = "ReductionMarks";
    } else if (attribute == GraphAttribute::REDUCED_NODE_CHAIN_IDS) {
        class_name = "ReducedNodeChainIds";
    }
    return nb::module_::import_("scgraph.network_model.array_views").attr(class_name)(graph, static_cast<int>(attribute));
}

// This function returns the getter of an attribute of the reduction. A getter is the function that
// Python calls at each read of the attribute. The getter returns None when the graph has no
// reduction. Otherwise it returns the view of the attribute.
static auto build_reduction_view_getter(GraphAttribute attribute) {
    return [attribute](nb::handle self) -> nb::object {
        if (!nb::cast<const Graph&>(self).get_has_reduced_graph()) {
            return nb::none();
        }
        return build_view_of(self, attribute);
    };
}

// This function returns the item of the node `node_id` in the attribute `attribute` of `graph`.
// A negative node id counts from the end, as in a list.
static nb::object read_item(Graph& graph, int attribute_id, int64_t node_id) {
    const auto attribute = static_cast<GraphAttribute>(attribute_id);
    if (node_id < 0) {
        node_id += graph.size();
    }
    if (node_id < 0 || node_id >= graph.size()) {
        throw nb::index_error("node id out of range");
    }
    const int checked_node_id = static_cast<int>(node_id);
    if (attribute == GraphAttribute::GRAPH) {
        return row_to_dict(graph.edges()[checked_node_id]);
    }
    if (attribute == GraphAttribute::INVERSE_GRAPH) {
        return row_to_dict(graph.get_inverse_graph()[checked_node_id]);
    }
    // An edit or reset_cache() removes the reduction. A read builds it again, as a search does.
    graph.ensure_reduction();
    const bool is_inverse = attribute == GraphAttribute::SEARCH_INVERSE_GRAPH ||
                            attribute == GraphAttribute::REDUCED_INVERSE_GRAPH;
    if (!graph.get_has_reduced_graph()) {
        if (attribute == GraphAttribute::SEARCH_GRAPH || attribute == GraphAttribute::SEARCH_INVERSE_GRAPH) {
            return row_to_dict(is_inverse ? graph.get_inverse_graph()[checked_node_id] : graph.edges()[checked_node_id]);
        }
        throw nb::value_error("The graph has no reduction. Read this attribute again after create_reduction().");
    }
    if (attribute == GraphAttribute::IS_REDUCED) {
        return nb::bool_(graph.get_is_reduced_internal()[checked_node_id] != 0);
    }
    if (attribute == GraphAttribute::REDUCED_NODE_CHAIN_IDS) {
        const int32_t chain_id = graph.get_reduced_node_chain_ids_internal()[checked_node_id];
        if (chain_id == -1) {
            return nb::none();
        }
        return nb::int_(chain_id);
    }
    return row_to_dict(graph.get_reduced_row(checked_node_id, is_inverse));
}

// reduced_graph_connections or reduced_inverse_graph_connections as a list: None or
// {kept node: [hidden nodes]} per node. The edge to a kept node is the one with the smallest
// weight, the first one of two equal weights. It has an entry when it has a hidden node.
// The function reads the edges and their hidden nodes from the reduction with routes to the
// boundary (graph_reduction.hpp). So the connections and the rows of reduced_graph always
// describe the same routes.
// The keys of a dictionary are in ascending order, as in the pure-Python build.
static nb::list reduced_connections(const Graph& graph, bool inverse) {
    const CsrGraph rows = graph.get_or_build_reduced_graph_with_routes_to_the_boundary(inverse);
    const GraphReduction& reduction = graph.get_or_build_reduction_with_routes_to_the_boundary();
    const ReducedGraphArrays& arrays = inverse ? reduction.reduced_inverse_graph : reduction.reduced_graph;
    const auto node_first_edge_ids = rows.all_node_first_edge_ids();
    const auto edge_destination_node_ids = rows.all_edge_destination_node_ids();
    const auto weights = rows.all_weights();
    nb::list res;
    for (int node_id = 0; node_id < rows.size(); ++node_id) {
        nb::dict d;
        const int32_t end_edge_id = node_first_edge_ids[node_id + 1];
        for (int32_t edge_id = node_first_edge_ids[node_id]; edge_id < end_edge_id;) {
            // The edges to one kept node follow each other in a row
            const int kept_node_id = edge_destination_node_ids[edge_id];
            int32_t best_edge_id = edge_id;
            for (++edge_id; edge_id < end_edge_id && edge_destination_node_ids[edge_id] == kept_node_id; ++edge_id) {
                if (weights[edge_id] < weights[best_edge_id]) {
                    best_edge_id = edge_id;
                }
            }
            std::vector<int> hidden_node_ids;
            append_hidden_nodes(arrays, best_edge_id, hidden_node_ids);
            if (inverse) {
                std::reverse(hidden_node_ids.begin(), hidden_node_ids.end());
            }
            if (!hidden_node_ids.empty()) {
                d[nb::cast(kept_node_id)] = std::move(hidden_node_ids);
            }
        }
        if (d.size() == 0) {
            res.append(nb::none());
        } else {
            res.append(d);
        }
    }
    return res;
}

// One array of a reduction as a read-only memoryview. The Python object of the reduction
// owns the memory.
template <class T>
static nb::object view_reduction_array(std::span<const T> values, nb::handle reduction) {
    static const T no_value{};
    return nb::cast(nb::ndarray<nb::memview, const T, nb::ndim<1>>(values.empty() ? &no_value : values.data(),
                                                                  {values.size()}, reduction));
}

static nb::list view_reduction_weights(const std::vector<std::span<const double>>& weights_of_metrics,
                                       nb::handle reduction) {
    nb::list views;
    for (const auto& weights : weights_of_metrics) views.append(view_reduction_array(weights, reduction));
    return views;
}

template <class Array>
static auto as_span(const Array& values) {
    return std::span<const typename Array::Scalar>(values.data(), values.shape(0));
}

// This function converts a count to int32. A Python check has already accepted the count. The
// count is an int, or None for no value. A kernel is a C++ function that does the work of a
// reduction. In a kernel, a count above the largest int32 gives the same result as the largest
// int32. So the function returns the largest int32 for such a count.
static std::optional<int32_t> read_int32_count(nb::handle count) {
    if (count.is_none()) {
        return std::nullopt;
    }
    int overflow = 0;
    const long long value = PyLong_AsLongLongAndOverflow(count.ptr(), &overflow);
    return overflow > 0 ? INT32_MAX : static_cast<int32_t>(std::min<long long>(value, INT32_MAX));
}

// This function converts a value of the setting routes_to_the_boundary, which a Python check
// accepted, to its value in the kernel.
static RoutesToTheBoundary convert_routes_to_the_boundary(const std::string& value) {
    return value == "stored" ? RoutesToTheBoundary::STORED
           : value == "searched" ? RoutesToTheBoundary::SEARCHED
                                 : RoutesToTheBoundary::AUTO;
}

// This function reads the arguments of create_reduction() with the Python function
// scgraph.search.graph_utils.read_reduction_settings. So both builds check the arguments with one code,
// and raise the same errors. The function returns the settings in the form of the kernel.
static ReductionSettings read_reduction_settings(nb::handle iterations, nb::handle reduction_rule,
                                                 nb::handle level_count, nb::handle max_node_count_of_chain,
                                                 nb::handle routes_to_the_boundary, nb::handle lazy,
                                                 nb::handle max_edge_count_of_node_to_remove_beaten_edges) {
    const nb::object settings = nb::module_::import_("scgraph.search.graph_utils")
                                    .attr("read_reduction_settings")(iterations, reduction_rule, level_count,
                                                                     max_node_count_of_chain, routes_to_the_boundary,
                                                                     lazy, max_edge_count_of_node_to_remove_beaten_edges);
    ReductionSettings result{*read_int32_count(settings.attr("iterations")),
                             nb::cast<std::string>(settings.attr("reduction_rule")),
                             nb::cast<int>(settings.attr("level_count")),
                             {},
                             {},
                             {}};
    for (nb::handle value : settings.attr("max_node_count_of_chain_of_each_level")) {
        result.max_node_count_of_chain_of_each_level.push_back(read_int32_count(value));
    }
    for (nb::handle value : settings.attr("routes_to_the_boundary_of_each_level")) {
        result.routes_to_the_boundary_of_each_level.push_back(
            convert_routes_to_the_boundary(nb::cast<std::string>(value)));
    }
    for (nb::handle value : settings.attr("max_edge_count_of_node_to_remove_beaten_edges_of_each_level")) {
        result.max_edge_count_of_node_to_remove_beaten_edges_of_each_level.push_back(read_int32_count(value));
    }
    return result;
}

// The pipelines' kernels, in their own translation unit (pipelines_bindings.cpp)
void bind_pipelines(nb::module_& m);
// The kernels of the arrays of a GeoGraph, in their own translation unit (geograph_bindings.cpp)
void bind_geograph(nb::module_& m);

NB_MODULE(cpp, m) {
    bind_pipelines(m);
    bind_geograph(m);

    // The reduction of a graph, with the names of scgraph.search.graph_reduction.GraphReduction
    nb::class_<GraphReduction>(m, "GraphReduction",
        "The reduction of a graph, for one metric or more: explained in scgraph/cpp/src/graph_reduction.hpp. "
        "Each array is a read-only memoryview")
        .def("with_metric_weights", [](std::shared_ptr<GraphReduction> self, DoubleArray reduced_graph_weights,
                                       DoubleArray reduced_inverse_graph_weights) {
            auto reduction = std::make_shared<GraphReduction>(*self);
            reduction->reduced_graph.weights_of_metrics = {as_span(reduced_graph_weights)};
            reduction->reduced_inverse_graph.weights_of_metrics = {as_span(reduced_inverse_graph_weights)};
            const auto [largest_finite_weight, median_finite_weight] =
                find_largest_and_median_finite_weight(as_span(reduced_graph_weights));
            reduction->largest_finite_weights = {largest_finite_weight};
            reduction->median_finite_weights = {median_finite_weight};
            // The new reduction reads the arrays of this one and the two buffers in place: it
            // keeps them alive
            reduction->owner = std::make_shared<std::tuple<std::shared_ptr<GraphReduction>, DoubleArray, DoubleArray>>(
                std::move(self), reduced_graph_weights, reduced_inverse_graph_weights);
            return reduction;
        }, nb::arg("reduced_graph_weights"), nb::arg("reduced_inverse_graph_weights"),
           "The same reduction with other weights as its one metric: the weight of each edge of the reduced graph, "
           "then of the reduced inverse graph. The new reduction reads the arrays of this one in place. A search on "
           "it finds the lengths of the graph when each weight is a sum of the weights of the metrics of this "
           "reduction, with coefficients above zero")
        .def_ro("node_count", &GraphReduction::node_count)
        .def_ro("kept_node_count", &GraphReduction::kept_node_count)
        .def_ro("largest_finite_weights", &GraphReduction::largest_finite_weights)
        .def_ro("median_finite_weights", &GraphReduction::median_finite_weights)
        .def_prop_ro("has_routes_to_the_boundary", &GraphReduction::has_routes_to_the_boundary,
             "False when the reduction has no routes to the boundary. A query then searches the chain of a "
             "reduced origin or destination (scgraph/cpp/src/graph_reduction.hpp)")
#define SCGRAPH_REDUCTION_ARRAY(name, member) \
        .def_prop_ro(name, [](nb::handle self) { return view_reduction_array(nb::cast<const GraphReduction&>(self).member, self); })
        SCGRAPH_REDUCTION_ARRAY("node_is_reduced", node_is_reduced)
        SCGRAPH_REDUCTION_ARRAY("node_chain_ids", node_chain_ids)
        SCGRAPH_REDUCTION_ARRAY("node_first_edge_ids", reduced_graph.node_first_edge_ids)
        SCGRAPH_REDUCTION_ARRAY("edge_destination_node_ids", reduced_graph.edge_destination_node_ids)
        SCGRAPH_REDUCTION_ARRAY("edge_nearest_hidden_node_ids", reduced_graph.edge_nearest_hidden_node_ids)
        SCGRAPH_REDUCTION_ARRAY("edge_next_expanded_edge_ids", reduced_graph.edge_next_expanded_edge_ids)
        SCGRAPH_REDUCTION_ARRAY("inverse_node_first_edge_ids", reduced_inverse_graph.node_first_edge_ids)
        SCGRAPH_REDUCTION_ARRAY("inverse_edge_destination_node_ids", reduced_inverse_graph.edge_destination_node_ids)
        SCGRAPH_REDUCTION_ARRAY("inverse_edge_nearest_hidden_node_ids", reduced_inverse_graph.edge_nearest_hidden_node_ids)
        SCGRAPH_REDUCTION_ARRAY("inverse_edge_next_expanded_edge_ids", reduced_inverse_graph.edge_next_expanded_edge_ids)
#undef SCGRAPH_REDUCTION_ARRAY
        .def_prop_ro("weights_of_metrics", [](nb::handle self) {
            return view_reduction_weights(nb::cast<const GraphReduction&>(self).reduced_graph.weights_of_metrics, self);
        })
        .def_prop_ro("inverse_weights_of_metrics", [](nb::handle self) {
            return view_reduction_weights(nb::cast<const GraphReduction&>(self).reduced_inverse_graph.weights_of_metrics, self);
        });

    m.def("build_graph_reduction", [](Int32Array node_first_edge_ids, Int32Array edge_destination_node_ids,
                                      std::vector<DoubleArray> weights_of_metrics, Uint8Array node_is_reduced,
                                      const std::string& routes_to_the_boundary, bool is_higher_level) {
        GraphEdgeArrays edges{as_span(node_first_edge_ids), as_span(edge_destination_node_ids), {}};
        for (const auto& weights : weights_of_metrics) edges.weights_of_metrics.push_back(as_span(weights));
        const RoutesToTheBoundary routes = convert_routes_to_the_boundary(routes_to_the_boundary);
        // The kernel reads the arrays only: other Python threads may run
        nb::gil_scoped_release release;
        return build_graph_reduction(edges, as_span(node_is_reduced), routes, is_higher_level);
    }, nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("weights_of_metrics"),
       nb::arg("node_is_reduced"), nb::arg("routes_to_the_boundary") = "stored",
       nb::arg("is_higher_level") = false,
       "The reduction of a graph for one metric or more, from its edges by origin, the weights of each metric by edge "
       "id and one mark per node; explained in scgraph/cpp/src/graph_reduction.hpp, same search results as "
       "scgraph.search.graph_reduction.build_graph_reduction. routes_to_the_boundary is the setting of the level: "
       "'stored', 'searched' or 'auto'. is_higher_level is true for level 2 and above of a multi-level reduction. "
       "Without routes to the boundary, the rows of the reduced nodes stay empty. The pure-Python "
       "kernel takes the same arguments, and builds the routes to the boundary of every reduced node");

    nb::exception<PathNotFoundException>(m, "PathNotFoundError", PyExc_RuntimeError);
    nb::exception<NegativeCycleException>(m, "NegativeCycleError", PyExc_RuntimeError);

    // Graph class. A weak reference to a Graph is the key of its bmssp solver in
    // scgraph/search/bmssp_search.py, because a Graph accepts no new attribute.
    nb::class_<Graph>(m, "Graph", nb::type_slots(graph_slots), nb::is_weak_referenceable())
        // Constructor
        .def("__init__", [](Graph* self, nb::handle graph, bool validate) {
            // The graph reads these arrays in place and keeps them alive
            auto arrays = std::make_shared<std::tuple<std::vector<int32_t>, std::vector<int32_t>, std::vector<double>>>();
            auto& [node_first_edge_ids, edge_destination_node_ids, weights] = *arrays;
            node_first_edge_ids.push_back(0);
            for (nb::handle row : graph) {
                read_row(row, edge_destination_node_ids, weights);
                check_edge_count(edge_destination_node_ids.size());
                node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
            }
            new (self) Graph();
            try {
                self->load_csr(node_first_edge_ids.data(), edge_destination_node_ids.data(), weights.data(),
                               static_cast<int>(node_first_edge_ids.size()) - 1,
                               static_cast<int64_t>(edge_destination_node_ids.size()), arrays);
                if (validate) self->validate();
            } catch (...) {
                self->~Graph();
                throw;
            }
        }, nb::arg("graph"), nb::arg("validate") = false,
             "Initialize a Graph object with adjacency list representation")

        // Validation and utility
        .def("validate", &Graph::validate,
             nb::arg("check_symmetry") = true, nb::arg("check_connected") = true,
             "Validate that the graph is properly formatted")
        .def_static("_reset_node_scans", &reset_node_scans,
            "Forgets the number of node scans of the last search in this thread. GeoGraph calls this method")
        .def_static("_get_last_node_scans", &get_last_node_scans,
            "Number of node scans of the last search in this thread (Dijkstra, A* and bucket searches), or None. GeoGraph calls this method")
        .def("reset_cache", [](Graph& self, nb::handle targets) {
            if (targets.is_none()) {
                self.reset_cache();
                return;
            }
            nb::object selected = read_graph_targets(targets, "GRAPH_RESET_CACHE_TARGETS");
            bool reset_reduction = false;
            bool reset_hierarchy = false;
            bool reset_shortest_path_trees = false;
            for (nb::handle item : selected) {
                const std::string name = nb::cast<std::string>(item);
                if (name == "reduction") {
                    reset_reduction = true;
                } else if (name == "hierarchy") {
                    reset_hierarchy = true;
                } else if (name == "shortest_path_trees") {
                    reset_shortest_path_trees = true;
                }
            }
            if (reset_reduction || reset_hierarchy || reset_shortest_path_trees) {
                self.reset_cache_targets(reset_reduction, reset_hierarchy, reset_shortest_path_trees);
            }
        }, nb::arg("targets").none() = nb::none(),
           "Clear built caches in memory while keeping configured reduction and hierarchy settings "
           "(targets in {'reduction', 'hierarchy', 'shortest_path_trees'}, or None for all)")
        .def("prepare", [](Graph& self, nb::handle targets) {
            if (targets.is_none()) {
                run_with_heuristic_error_check([&] { self.prepare(true, true); });
                return;
            }
            nb::object selected = read_graph_targets(targets, "GRAPH_PREPARE_TARGETS");
            bool prepare_reduction = false;
            bool prepare_hierarchy = false;
            for (nb::handle item : selected) {
                const std::string name = nb::cast<std::string>(item);
                if (name == "reduction") {
                    prepare_reduction = true;
                } else if (name == "hierarchy") {
                    prepare_hierarchy = true;
                }
            }
            run_with_heuristic_error_check([&] { self.prepare(prepare_reduction, prepare_hierarchy); });
        }, nb::arg("targets").none() = nb::none(),
           "Build configured derived structures that are not yet built (targets in {'reduction', 'hierarchy'}, or None for all)")
        .def("get", [](const Graph& self, int node_id) {
            check_node_id(node_id, self.size(), "Node");
            return row_to_dict(self.edges()[node_id]);
        }, nb::arg("node_id"),
             "Get the adjacency dictionary for a specific node")
        .def("size", &Graph::size,
             "Get the number of nodes in the graph")
        .def_prop_ro("_edit_count", &Graph::edit_count,
             "The number of calls of add_node, add_edge, remove_node and remove_edge that changed the graph. GeoGraph reads it")
        .def_prop_ro("graph", [](nb::handle self) { return build_view_of(self, GraphAttribute::GRAPH); },
             "The edges of each node, as a read-only sequence of dictionaries {destination id: weight}. A read of "
             "graph[node_id] builds the dictionary of one node from the graph as it is now. The docstring of "
             "scgraph.network_model.array_views.NodeEdges describes the view")
        .def("_read_item", &read_item, nb::arg("attribute_id"), nb::arg("node_id"),
             "The item of one node in one attribute of the graph. The views of scgraph.network_model.array_views call this method")
        .def_prop_ro("_change_count", &Graph::get_change_count,
             "A count that grows at each change of the edges or of the reduction of the graph. "
             "The views of scgraph.network_model.array_views read it")
        .def_prop_ro("unreduced_graph", [](nb::handle self) {
            if (PyErr_WarnEx(PyExc_DeprecationWarning,
                             "`Graph.unreduced_graph` is deprecated. Read `graph`, which is the same. Release 5.0 removes it.",
                             1) < 0)
                throw nb::python_error();
            return build_view_of(self, GraphAttribute::GRAPH);
        }, "Deprecated: the same as graph. Release 5.0 removes it")
        .def("_get_edge_arrays", &graph_csr, nb::arg("order") = nb::none(),
             "The graph (unreduced) as edges by origin: int32 node_first_edge_ids and edge_destination_node_ids, float64 weights, "
             "in the order searches visit them (read-only views of the graph's arrays); with an order (order[new] = old), the rows "
             "in that order, edge_destination_node_ids renumbered (one copy). GeoGraph calls this method: it is not in the public "
             "API and may change")
        .def_prop_ro("inverse_graph", [](nb::handle self) { return build_view_of(self, GraphAttribute::INVERSE_GRAPH); },
             "The inverse of the graph, every edge reversed, as a read-only sequence of dictionaries")
        .def_prop_ro("search_graph", [](nb::handle self) { return build_view_of(self, GraphAttribute::SEARCH_GRAPH); },
             "The graph searched by the algorithms, as a read-only sequence of dictionaries: reduced_graph after "
             "create_reduction(), else graph. The choice is made at each read of an item")
        .def_prop_ro("search_inverse_graph", [](nb::handle self) {
            return build_view_of(self, GraphAttribute::SEARCH_INVERSE_GRAPH);
        }, "The inverse searched by the bidirectional algorithms, as a read-only sequence of dictionaries: "
           "reduced_inverse_graph after create_reduction(), else inverse_graph")
        .def("create_reduction", [](Graph& self, nb::handle iterations, nb::handle reduction_rule,
                                    nb::handle level_count, nb::handle max_node_count_of_chain,
                                    nb::handle routes_to_the_boundary,
                                    nb::handle max_edge_count_of_node_to_remove_beaten_edges, nb::handle lazy) {
            // read_reduction_settings runs first, because it checks that lazy is a bool before
            // nb::cast<bool>(lazy) converts it.
            const ReductionSettings settings =
                read_reduction_settings(iterations, reduction_rule, level_count, max_node_count_of_chain,
                                        routes_to_the_boundary, lazy, max_edge_count_of_node_to_remove_beaten_edges);
            self.create_reduction(settings, nb::cast<bool>(lazy));
        }, nb::arg("iterations").none() = -1, nb::kw_only(), nb::arg("reduction_rule").none() = "star_mesh",
             nb::arg("level_count").none() = 1,
             nb::arg("max_node_count_of_chain").none() = "auto",
             nb::arg("routes_to_the_boundary").none() = "auto",
             nb::arg("max_edge_count_of_node_to_remove_beaten_edges").none() = "auto", nb::arg("lazy").none() = false,
             nb::sig("def create_reduction(self, iterations: int = -1, *, reduction_rule: str = 'star_mesh', "
                     "level_count: int | str = 1, max_node_count_of_chain: int | None | str | list[int | None | str] | tuple[int | None | str, ...] = 'auto', "
                     "routes_to_the_boundary: str | list[str] | tuple[str, ...] = 'auto', "
                     "max_edge_count_of_node_to_remove_beaten_edges: int | None | str | list | tuple = 'auto', "
                     "lazy: bool = False) -> None"),
             "Configure a reduction of this graph, and build it unless lazy is True. The graph keeps the settings "
             "across edits and reset_cache(). The docstring of scgraph.search.graph.Graph.create_reduction describes each "
             "setting, such as max_edge_count_of_node_to_remove_beaten_edges, and gives the rule of 'auto'")
        .def("remove_reduction", &Graph::remove_reduction,
             "Disable the reduction of this graph and clear its reduced data")
        .def("_ensure_reduction", &Graph::ensure_reduction,
             "Build the configured reduction if it is missing. Custom @Graph.algorithm methods and GeoGraph call this")
        .def("_clear_reduction_settings", &Graph::clear_reduction_settings,
             "Forget saved reduction settings without touching the built reduction. GeoGraph calls this")
        .def_prop_ro("_has_reduction_settings", &Graph::has_reduction_settings,
             "Whether create_reduction() configured a reduction on this graph")
        .def("_mark_reduced_nodes", [](Graph& self, nb::handle iterations, const std::string& reduction_rule,
                                       nb::handle max_node_count_of_chain) {
            const std::vector<uint8_t> node_is_reduced = self.mark_reduced_nodes(
                *read_int32_count(iterations), reduction_rule, read_int32_count(max_node_count_of_chain));
            return nb::bytes(node_is_reduced.data(), node_is_reduced.size());
        }, nb::arg("iterations"), nb::arg("reduction_rule"),
             nb::arg("max_node_count_of_chain").none() = DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
             "The marks of the reduction rule, one byte for each node: 1 for a node to reduce. The graph builds no "
             "reduction. GeoGraph calls this method")
        .def("_build_reduction_from_marks", [](Graph& self, Uint8Array node_is_reduced,
                                               const std::string& routes_to_the_boundary,
                                               bool is_higher_level,
                                               nb::handle max_edge_count_of_node_to_remove_beaten_edges) {
            if (node_is_reduced.shape(0) != static_cast<size_t>(self.size())) {
                throw std::invalid_argument("expected one mark per node");
            }
            return self.build_reduction_from_marks(
                as_span(node_is_reduced), convert_routes_to_the_boundary(routes_to_the_boundary), is_higher_level,
                read_int32_count(max_edge_count_of_node_to_remove_beaten_edges));
        }, nb::arg("node_is_reduced"), nb::arg("routes_to_the_boundary"), nb::arg("is_higher_level"),
           nb::arg("max_edge_count_of_node_to_remove_beaten_edges").none(),
             "The reduction of the weights of the graph, as its one metric, from the marks of a reduction rule (one "
             "byte for each node, 1 for a reduced node). The kernel build_graph_reduction chooses with "
             "routes_to_the_boundary and is_higher_level whether the reduction has routes to the boundary. "
             "The graph does not read the reduction. GeoGraph calls this method")
        .def("_add_second_level", [](Graph& self, nb::handle iterations, nb::handle max_node_count_of_chain,
                                   const std::string& routes_to_the_boundary,
                                   nb::handle max_edge_count_of_node_to_remove_beaten_edges,
                                   int min_reduction_percent) {
            self.add_second_level(*read_int32_count(iterations), *read_int32_count(max_node_count_of_chain),
                                convert_routes_to_the_boundary(routes_to_the_boundary),
                                read_int32_count(max_edge_count_of_node_to_remove_beaten_edges),
                                min_reduction_percent);
        }, nb::arg("iterations"), nb::arg("max_node_count_of_chain"), nb::arg("routes_to_the_boundary"),
           nb::arg("max_edge_count_of_node_to_remove_beaten_edges").none(),
           nb::arg("min_reduction_percent") = 0,
             "Add the next level of a multi-level reduction. Does nothing when one chain can "
             "contain every kept node of the graph, no node is marked, or the marked fraction is "
             "below min_reduction_percent. GeoGraph calls this method after _reduce_with")
        .def("_add_second_level_from_marks", [](Graph& self, Uint8Array node_is_reduced,
                                              const std::string& routes_to_the_boundary,
                                              nb::handle max_edge_count_of_node_to_remove_beaten_edges) {
            if (node_is_reduced.shape(0) != static_cast<size_t>(self.size())) {
                throw std::invalid_argument("expected one mark per node");
            }
            self.add_second_level_from_marks(as_span(node_is_reduced),
                                           convert_routes_to_the_boundary(routes_to_the_boundary),
                                           read_int32_count(max_edge_count_of_node_to_remove_beaten_edges));
        }, nb::arg("node_is_reduced"), nb::arg("routes_to_the_boundary"),
           nb::arg("max_edge_count_of_node_to_remove_beaten_edges").none(),
             "Add a second level from the marks of the second level of a graph that reads the same reduction (one byte "
             "for each node, 1 for a node that the second level reduces). No test runs. routes_to_the_boundary is the "
             "setting of the second level. GeoGraph calls this method for the graph of each metric")
        .def("_get_second_level_marks", [](const Graph& self) -> nb::object {
            const auto marks = self.get_second_level_marks();
            if (!marks) {
                return nb::none();
            }
            return nb::bytes(marks->data(), marks->size());
        }, "Return the marks of the second level as bytes (one byte for each node, 1 for a node that the second level "
           "reduces), or None when the graph has no second level")
        .def_prop_ro("_second_level_kept_node_count", &Graph::get_second_level_kept_node_count,
             "The count of the nodes that both levels keep, or None when the graph has no second level")
        .def_prop_ro("reduction_level_statistics", [](nb::handle self) {
            // The pure-Python function builds the rows, so the two builds give the same rows.
            return nb::list(nb::module_::import_("scgraph.search.graph_reducer").attr("build_reduction_level_statistics")(self));
        }, "Gives one row for each level that the reduction of this graph has built. The docstring of "
           "scgraph.search.graph.Graph.reduction_level_statistics describes the rows")
        .def_prop_ro("_second_level_graph", &Graph::get_second_level_graph,
             "The graph of the second level, or None. It holds the kept nodes of this graph (0..K-1), with the edges of the "
             "reduced graph between them, and it reads its own reduction")
        .def_prop_ro("_kept_node_ids", [](const Graph& self) {
            self.ensure_kept_graph();
            return copy_to_memoryview(self.get_kept_node_ids());
        }, "The original node id of each kept node (0..K-1), as a memoryview of int32 items")
        .def_prop_ro("_node_to_kept_id", [](const Graph& self) {
            self.ensure_kept_graph();
            return copy_to_memoryview(self.get_node_to_kept_id());
        }, "The kept node id (0..K-1) of each original node, or -1 if reduced, as a memoryview of int32 items")
        .def_prop_ro("_kept_graph", [](const Graph& self) {
            self.ensure_kept_graph();
            return rows_to_list(self.get_kept_graph());
        }, "The edges between the kept nodes, as a list of dicts {kept node id: weight}. Each read builds a new "
           "list. Graph.bmssp reads it")
        .def("_reduce_with", &Graph::reduce_with, nb::arg("reduction"), nb::arg("metric_id"),
             "Read a reduction (scgraph.cpp.GraphReduction) with the weights of its metric metric_id, in place of a "
             "reduction that create_reduction() builds. The graph keeps the reduction alive. GeoGraph calls this method")
        .def_prop_ro("_reduction", &Graph::get_reduction,
             "The reduction that the graph reads, or None")
        .def_prop_ro("reduced_graph", build_reduction_view_getter(GraphAttribute::REDUCED_GRAPH),
             "The reduced graph, as a read-only sequence of dictionaries, or None without a reduction")
        .def_prop_ro("is_reduced", build_reduction_view_getter(GraphAttribute::IS_REDUCED),
             "True for each reduced node, as a read-only sequence, or None without a reduction")
        .def_prop_ro("reduced_node_chain_ids", build_reduction_view_getter(GraphAttribute::REDUCED_NODE_CHAIN_IDS),
             "The chain id of each reduced node and None for a kept node, as a read-only sequence, or None "
             "without a reduction")
        .def("is_same_chain", &Graph::is_same_chain,
             nb::arg("origin_id"), nb::arg("destination_id") = nb::none(),
             "Check if origin and destination belong to the same reduced chain")
        .def("expand_path", [](const Graph& self, const std::vector<int>& path) { return self.expand_path(path); },
             nb::arg("path"),
             "Expand a path of reduced graph nodes")
        .def_prop_ro("reduced_graph_connections", [](const Graph& self) -> std::optional<nb::list> {
            if (!self.get_has_reduced_graph()) {
                return std::nullopt;
            }
            return reduced_connections(self, false);
        })
        .def_prop_ro("reduced_inverse_graph", build_reduction_view_getter(GraphAttribute::REDUCED_INVERSE_GRAPH),
             "The inverse of the reduced graph, as a read-only sequence of dictionaries, or None without a "
             "reduction")
        .def_prop_ro("reduced_inverse_graph_connections", [](const Graph& self) -> std::optional<nb::list> {
            if (!self.get_has_reduced_graph()) {
                return std::nullopt;
            }
            return reduced_connections(self, true);
        })

        // Cache IO
        // get_cache: returns a list matching the Python convention where uncached
        // entries are 0 (int) and cached entries are dicts
        .def("get_cache", [](Graph& self) {
            nb::list cache_list;
            for (int i = 0; i < self.size(); ++i) {
                cache_list.append(nb::int_(0));
            }
            for (const auto& [origin, tree_data] : self.materialize_cache()) {
                if (!is_empty_tree_data(tree_data)) {
                    cache_list[origin] = tree_data_to_dict(tree_data);
                }
            }
            return cache_list;
        }, "Get the cached shortest path trees")
        // set_cache: accepts a list where entries are either 0 (int) or dicts
        .def("set_cache", [](Graph& self, const nb::list& new_cache) {
            // get_cache writes each tree at its origin in a list of size() entries
            if (new_cache.size() != static_cast<size_t>(self.size())) {
                throw std::invalid_argument("Cache must be the same length as the graph");
            }
            std::unordered_map<int, TreeData> cache_map;
            for (size_t i = 0; i < new_cache.size(); ++i) {
                const auto& item = new_cache[i];
                if (!item.is_none() && !nb::isinstance<nb::int_>(item)) {
                    TreeData tree = dict_to_tree_data(nb::cast<nb::dict>(item));
                    check_tree(tree, self.size());
                    cache_map[static_cast<int>(i)] = std::move(tree);
                }
            }
            self.set_cache(std::move(cache_map));
        }, "Set the cached shortest path trees")

        // Path weight
        .def("get_path_weight", &Graph::get_path_weight,
             nb::arg("path"),
             "Sum the graph weights along a sequence of node ids")

        // Graph modification methods
        .def("add_node", [](Graph& self, nb::handle node_dict, bool symmetric) {
            std::vector<int32_t> edge_destination_node_ids;
            std::vector<double> weights;
            if (!node_dict.is_none()) read_row(node_dict, edge_destination_node_ids, weights);
            return self.add_node(edge_destination_node_ids, weights, symmetric);
        }, nb::arg("node_dict") = nb::none(),
             nb::arg("symmetric") = false,
             "Add a node to the graph")
        .def("add_edge", &Graph::add_edge,
             nb::arg("origin_id"), nb::arg("destination_id"),
             nb::arg("weight"), nb::arg("symmetric") = false,
             "Add an edge to the graph")
        .def("remove_node", &Graph::remove_node,
             "Remove the last node from the graph")
        .def("remove_edge", &Graph::remove_edge,
             nb::arg("origin_id"), nb::arg("destination_id"),
             nb::arg("symmetric") = false,
             "Remove an edge from the graph")

        // Tree algorithms
        // get_shortest_path_tree: returns a dict to match the Python API
        .def("get_shortest_path_tree", [](Graph& self,
                                          const NodeIdVariant& origin_id) -> nb::dict {
            return tree_data_to_dict(self.get_shortest_path_tree(origin_id));
        }, nb::arg("origin_id"),
           "Calculate the shortest path tree using Dijkstra's algorithm")

        // get_tree_path: accepts a dict (as returned by get_shortest_path_tree) and returns a dict
        .def("get_tree_path", [](Graph& self, const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                  const nb::dict& tree_data, bool weight_only) -> nb::dict {
            check_node_input(origin_id, self.size(), "Origin");
            check_node_input(destination_id, self.size(), "Destination");
            const auto predecessors = read_values_of_tree<Int32Array>(tree_data, "predecessors", "i");
            const auto weights = read_values_of_tree<DoubleArray>(tree_data, "weights", "d");
            check_length_of_tree(predecessors.size(), weights.size(), self.size());
            return graph_result_to_dict(self.get_tree_path(
                origin_id, destination_id, nb::cast<NodeIdVariant>(tree_data["origin_id"]),
                {predecessors.data(), predecessors.size()}, {weights.data(), weights.size()}, weight_only));
        }, nb::arg("origin_id"), nb::arg("destination_id"),
           nb::arg("tree_data"), nb::arg("weight_only") = false,
           "Get the path from origin to destination using tree data")

        // Shortest path algorithms - all return dicts
        .def("dijkstra", [](Graph& self,
                            const NodeIdVariant& origin_id,
                            const NodeIdVariant& destination_id,
                            bool weight_only) -> nb::dict {
            return graph_result_to_dict(self.dijkstra(origin_id, destination_id, weight_only));
        }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
           "Find shortest path using Dijkstra's algorithm")

        .def("bidirectional_dijkstra", [](Graph& self,
                                          const NodeIdVariant& origin_id,
                                          const NodeIdVariant& destination_id,
                                          bool weight_only) -> nb::dict {
            return graph_result_to_dict(self.bidirectional_dijkstra(origin_id, destination_id, weight_only));
        }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
           "Find shortest path using bidirectional Dijkstra's algorithm")

        .def("dijkstra_buckets", [](Graph& self,
                                    const NodeIdVariant& origin_id,
                                    const NodeIdVariant& destination_id,
                                    std::optional<double> max_edge_weight,
                                    std::optional<double> bucket_width,
                                    bool weight_only) -> nb::dict {
            return graph_result_to_dict(
                self.dijkstra_buckets(origin_id, destination_id, max_edge_weight, bucket_width, weight_only)
            );
        }, nb::arg("origin_id"), nb::arg("destination_id"),
           nb::arg("max_edge_weight") = nb::none(), nb::kw_only(), nb::arg("bucket_width") = nb::none(),
           nb::arg("weight_only") = false,
           "Find shortest path using Dijkstra with buckets")

        .def("bidirectional_buckets", [](Graph& self,
                                         const NodeIdVariant& origin_id,
                                         const NodeIdVariant& destination_id,
                                         std::optional<double> max_edge_weight,
                                         std::optional<double> bucket_width,
                                         bool weight_only) -> nb::dict {
            return graph_result_to_dict(
                self.bidirectional_buckets(origin_id, destination_id, max_edge_weight, bucket_width, weight_only)
            );
        }, nb::arg("origin_id"), nb::arg("destination_id"),
           nb::arg("max_edge_weight") = nb::none(), nb::kw_only(), nb::arg("bucket_width") = nb::none(),
           nb::arg("weight_only") = false,
           "Find shortest path using bidirectional Dijkstra with buckets")

        .def("dijkstra_negative", [](Graph& self,
                                     const NodeIdVariant& origin_id,
                                     const NodeIdVariant& destination_id,
                                     std::optional<int> cycle_check_iterations,
                                     bool weight_only) -> nb::dict {
            return graph_result_to_dict(
                self.dijkstra_negative(origin_id, destination_id, cycle_check_iterations, weight_only)
            );
        }, nb::arg("origin_id"), nb::arg("destination_id"),
           nb::arg("cycle_check_iterations") = nb::none(), nb::arg("weight_only") = false,
           "Find shortest path using Dijkstra with negative cycle detection")

        .def("a_star", [](Graph& self,
                          const NodeIdVariant& origin_id,
                          const NodeIdVariant& destination_id,
                          std::function<double(int, int)> heuristic_fn,
                          bool weight_only) -> nb::dict {
            return graph_result_to_dict(self.a_star(origin_id, destination_id, heuristic_fn, weight_only));
        }, nb::arg("origin_id"), nb::arg("destination_id"),
           nb::arg("heuristic_fn") = nullptr, nb::arg("weight_only") = false,
           "Find shortest path using A* algorithm with optional heuristic")

        .def("_a_star_great_circle", [](Graph& self,
                                       const NodeIdVariant& origin_id,
                                       const NodeIdVariant& destination_id,
                                       DoubleArray latitudes,
                                       DoubleArray longitudes,
                                       double radius,
                                       bool weight_only) -> nb::dict {
            if (latitudes.shape(0) < (size_t)self.size() || longitudes.shape(0) < (size_t)self.size()) {
                throw std::invalid_argument("latitudes and longitudes must have an entry for every graph node");
            }
            return graph_result_to_dict(
                self.a_star_great_circle(
                    origin_id, destination_id, latitudes.data(), longitudes.data(), radius, weight_only
                )
            );
        }, nb::arg("origin_id"), nb::arg("destination_id"),
           nb::arg("latitudes"), nb::arg("longitudes"), nb::arg("radius"), nb::arg("weight_only") = false,
           "A* with the great-circle distance as heuristic, computed natively from node latitudes and longitudes in radians")

        .def_static("_from_edge_arrays", &csr_graph,
           nb::arg("node_first_edge_ids"), nb::arg("edge_destination_node_ids"), nb::arg("weights"),
           "Create a Graph from its edges stored by origin (compressed sparse rows), as in a .scgraph network file. The graph reads the three arrays in place and keeps them alive. GeoGraph calls this method: it is not in the public API and may change")

        .def("bellman_ford", [](Graph& self,
                                const NodeIdVariant& origin_id,
                                const NodeIdVariant& destination_id,
                                bool weight_only) -> nb::dict {
            return graph_result_to_dict(self.bellman_ford(origin_id, destination_id, weight_only));
        }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
           "Find shortest path using Bellman-Ford algorithm")

        // Cached shortest path
        .def("cached_shortest_path", [](Graph& self,
                                        const NodeIdVariant& origin_id,
                                        const NodeIdVariant& destination_id,
                                        bool weight_only) -> nb::dict {
            return graph_result_to_dict(
                self.cached_shortest_path(origin_id, destination_id, weight_only)
            );
        }, nb::arg("origin_id"), nb::arg("destination_id"),
           nb::arg("weight_only") = false,
           "Get shortest path using cached tree if available")
        .def("_find_route_weights", &Graph::find_route_weights,
             nb::arg("origin_ids"), nb::arg("node_ids_of_each_destination"))
        .def("_find_paths_from_origin", &Graph::find_paths_from_origin,
             nb::arg("origin_id"), nb::arg("node_ids_of_each_destination"))

        // Contraction Hierarchies
        // The signatures of the two `create_` methods and of the two hierarchy classes
        // are those of the pure-Python classes: the optional arguments are passed by
        // keyword. A call then means the same in both builds.
        .def("create_contraction_hierarchy", [](Graph& self,
                                                nb::handle heuristic_fn,
                                                nb::handle ch_graph_kwargs,
                                                nb::handle settled_limit,
                                                nb::handle lazy) -> std::shared_ptr<CHGraph> {
            warn_deprecated_kwargs("ch_graph_kwargs", ch_graph_kwargs);
            auto [limit, _] = read_hierarchy_options(settled_limit, heuristic_fn, lazy);
            HeuristicCallback heuristic_callback = read_heuristic_callback(heuristic_fn);
            return run_with_heuristic_error_check([&] {
                return self.create_contraction_hierarchy(std::move(heuristic_callback), limit, nb::cast<bool>(lazy));
            });
        }, nb::kw_only(), nb::arg("heuristic_fn").none() = nb::none(),
           nb::arg("ch_graph_kwargs").none() = nb::none(), nb::arg("settled_limit").none() = DEFAULT_SETTLED_LIMIT,
           nb::arg("lazy").none() = false,
           nb::sig("def create_contraction_hierarchy(self, *, heuristic_fn: collections.abc.Callable | None = None, "
                   "ch_graph_kwargs: dict | None = None, settled_limit: int = 500, lazy: bool = False) -> CHGraph | None"),
           "Configure and optionally build a Contraction Hierarchies (CH) graph")
        .def("remove_contraction_hierarchy", &Graph::remove_contraction_hierarchy,
             "Drop the CH hierarchy of this graph and forget its settings")
        .def_prop_ro("_ch_graph", &Graph::get_ch_graph,
             "The built CHGraph, or None when not built")
        .def_prop_ro("_has_ch_settings", &Graph::has_ch_settings,
             "Whether create_contraction_hierarchy() configured CH settings on this graph")
        .def("contraction_hierarchy", [](Graph& self, const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) -> nb::dict {
            return graph_result_to_dict(run_with_heuristic_error_check([&] {
                return self.contraction_hierarchy(origin_id, destination_id, weight_only);
            }));
        }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
           "Get shortest path using Contraction Hierarchies")

        // Transit Node Routing
        .def("create_tnr_hierarchy", [](Graph& self,
                                        nb::handle num_transit_nodes,
                                        nb::handle tnr_graph_kwargs,
                                        nb::handle settled_limit,
                                        nb::handle heuristic_fn,
                                        nb::handle lazy) -> std::shared_ptr<TNRGraph> {
            warn_deprecated_kwargs("tnr_graph_kwargs", tnr_graph_kwargs);
            auto [limit, transit] = read_hierarchy_options(settled_limit, heuristic_fn, lazy, num_transit_nodes);
            HeuristicCallback heuristic_callback = read_heuristic_callback(heuristic_fn);
            return run_with_heuristic_error_check([&] {
                return self.create_tnr_hierarchy(*transit, std::move(heuristic_callback), limit, nb::cast<bool>(lazy));
            });
        }, nb::kw_only(), nb::arg("num_transit_nodes").none() = 100,
           nb::arg("tnr_graph_kwargs").none() = nb::none(), nb::arg("settled_limit").none() = DEFAULT_SETTLED_LIMIT,
           nb::arg("heuristic_fn").none() = nb::none(), nb::arg("lazy").none() = false,
           nb::sig("def create_tnr_hierarchy(self, *, num_transit_nodes: int = 100, "
                   "tnr_graph_kwargs: dict | None = None, settled_limit: int = 500, "
                   "heuristic_fn: collections.abc.Callable | None = None, lazy: bool = False) -> TNRGraph | None"),
           "Configure and optionally build a Transit Node Routing (TNR) graph")
        .def("remove_tnr_hierarchy", &Graph::remove_tnr_hierarchy,
             "Drop the TNR hierarchy of this graph and forget its settings")
        .def_prop_ro("_tnr_graph", &Graph::get_tnr_graph,
             "The built TNRGraph, or None when not built")
        .def_prop_ro("_has_tnr_settings", &Graph::has_tnr_settings,
             "Whether create_tnr_hierarchy() configured TNR settings on this graph")
        .def("tnr", [](Graph& self, const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) -> nb::dict {
            return graph_result_to_dict(run_with_heuristic_error_check([&] {
                return self.tnr(origin_id, destination_id, weight_only);
            }));
        }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
           "Get shortest path using Transit Node Routing");

    // CHGraph class
    nb::class_<CHGraph>(m, "CHGraph")
        .def("__init__", [](CHGraph* self,
                            const std::vector<std::unordered_map<int, double>>& graph,
                            nb::handle settled_limit,
                            nb::handle heuristic_fn,
                            const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph) {
            auto [limit, _] = read_hierarchy_options(settled_limit, heuristic_fn, nb::bool_(false));
            auto heuristic_callback = read_heuristic_callback(heuristic_fn).call;
            run_with_heuristic_error_check([&] {
                new (self) CHGraph(CHGraph::DeferredBuild{}, graph, limit, inverse_graph);
                nb::inst_mark_ready(nb::find(self));
                self->build_hierarchy(std::move(heuristic_callback));
            });
        },
             nb::arg("graph"), nb::kw_only(), nb::arg("settled_limit").none() = DEFAULT_SETTLED_LIMIT,
             nb::arg("heuristic_fn").none() = nb::none(), nb::arg("inverse_graph") = nb::none(),
             nb::sig("def __init__(self, graph: collections.abc.Sequence[collections.abc.Mapping[int, float]], *, "
                     "settled_limit: int = 500, heuristic_fn: collections.abc.Callable | None = None, "
                     "inverse_graph: collections.abc.Sequence[collections.abc.Mapping[int, float]] | None = None) -> None"),
             "Initialize and preprocess a read-only CHGraph")
        .def("__init__", [](CHGraph* self,
                            int nodes_count,
                            const std::vector<int>& ranks,
                            nb::handle forward_graph,
                            nb::handle backward_graph,
                            const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
                            const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
                            nb::handle settled_limit) {
            auto [limit, _] = read_hierarchy_options(settled_limit, nb::none(), nb::bool_(false));
            new (self) CHGraph(nodes_count, ranks, read_csr_graph(forward_graph), read_csr_graph(backward_graph),
                               shortcuts, original_graph, limit);
        },
             nb::arg("nodes_count"), nb::arg("ranks"), nb::arg("forward_graph"),
             nb::arg("backward_graph"), nb::arg("shortcuts"), nb::arg("original_graph"),
             nb::arg("settled_limit").none() = DEFAULT_SETTLED_LIMIT,
             // The two graphs are read as Python objects, so nanobind would show them as object
             nb::sig("def __init__(self, nodes_count: int, ranks: collections.abc.Sequence[int], "
                     "forward_graph: collections.abc.Sequence[collections.abc.Mapping[int, float]], "
                     "backward_graph: collections.abc.Sequence[collections.abc.Mapping[int, float]], "
                     "shortcuts: collections.abc.Mapping[tuple[int, int], int], "
                     "original_graph: collections.abc.Sequence[collections.abc.Mapping[int, float]] | None, "
                     "settled_limit: int = 500) -> None"),
             "Initialize a read-only CHGraph from pre-calculated data")
        .def("default_heuristic", &CHGraph::default_heuristic, nb::arg("node_id"),
           "Return the default contraction importance of a node while building the hierarchy.\n\n"
           "Raises:\n"
           "- RuntimeError: Called outside the build of the hierarchy.\n"
           "- ValueError: node_id is not in the graph.")
        .def("search", [](CHGraph& self, const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) -> nb::dict {
            return graph_result_to_dict(self.search(origin_id, destination_id, weight_only));
        }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
           "Perform a bidirectional search on the CH")
        .def("get_shortest_path", [](CHGraph& self, const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) -> nb::dict {
            return graph_result_to_dict(self.get_shortest_path(origin_id, destination_id, weight_only));
        }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
           "Wrapper for search to match scgraph naming conventions")
        .def_prop_ro("nodes_count", &CHGraph::get_nodes_count)
        .def_prop_ro("ranks", &CHGraph::get_ranks)
        .def_prop_ro("forward_graph", [](const CHGraph& self) { return rows_to_list(self.get_forward_graph()); })
        .def_prop_ro("backward_graph", [](const CHGraph& self) { return rows_to_list(self.get_backward_graph()); })
        .def_prop_ro("shortcuts", [](const CHGraph& self) {
            nb::dict d;
            for (const auto& [key, via_node_id] : self.get_shortcuts()) {
                d[nb::cast(key)] = via_node_id;
            }
            return d;
        })
        .def_prop_ro("original_graph", &CHGraph::get_original_graph)
        .def_prop_ro("graph", &CHGraph::get_original_graph)
        .def("save_as_chjson", [](const CHGraph& self, const nb::object& path) {
            std::string filename = read_file_name(path);
            if (filename.size() < 7 || filename.substr(filename.size() - 7) != ".chjson") {
                throw std::invalid_argument("Filename must end with .chjson");
            }

            nb::dict d;
            d["type"] = "CHGraph";
            d["nodes_count"] = self.get_nodes_count();
            d["ranks"] = self.get_ranks();
            d["forward_graph"] = rows_to_list(self.get_forward_graph());
            d["backward_graph"] = rows_to_list(self.get_backward_graph());
            
            nb::dict shortcuts_str;
            for (const auto& [key, via_node_id] : self.get_shortcuts()) {
                std::string key_str = "(" + std::to_string(key.first) + ", " + std::to_string(key.second) + ")";
                shortcuts_str[nb::cast(key_str)] = via_node_id;
            }
            d["shortcuts"] = shortcuts_str;
            d["original_graph"] = self.get_original_graph();

            nb::module_ json = nb::module_::import_("json");
            nb::module_ builtins = nb::module_::import_("builtins");
            nb::object f = builtins.attr("open")(filename, "w");
            json.attr("dump")(d, f);
            f.attr("close")();
        }, nb::arg("filename"), "Save the current CHGraph as a JSON file.")
        .def_static("load_from_chjson", [](const nb::object& path) {
            std::string filename = read_file_name(path);
            if (filename.size() < 7 || filename.substr(filename.size() - 7) != ".chjson") {
                throw std::invalid_argument("Filename must end with .chjson");
            }

            nb::module_ json = nb::module_::import_("json");
            nb::module_ builtins = nb::module_::import_("builtins");
            nb::object f = builtins.attr("open")(filename, "r");
            nb::dict data = nb::cast<nb::dict>(json.attr("load")(f));
            f.attr("close")();

            if (!data.contains("type") || nb::cast<std::string>(data["type"]) != "CHGraph") {
                throw std::invalid_argument("JSON file is not a valid CHGraph.");
            }

            int nodes_count = nb::cast<int>(data["nodes_count"]);
            std::vector<int> ranks = nb::cast<std::vector<int>>(data["ranks"]);
            CsrGraph forward_graph = read_json_csr_graph(nb::cast<nb::list>(data["forward_graph"]));
            CsrGraph backward_graph = read_json_csr_graph(nb::cast<nb::list>(data["backward_graph"]));

            nb::dict shortcuts_raw = nb::cast<nb::dict>(data["shortcuts"]);
            std::unordered_map<std::pair<int, int>, int, pair_hash> shortcuts;
            for (auto [key, via_node_id] : shortcuts_raw) {
                std::string key_str = nb::cast<std::string>(key);
                // Parse "(origin_id, destination_id)" or "(origin_id,destination_id)"
                size_t comma = key_str.find(',');
                int shortcut_origin_id = std::stoi(key_str.substr(1, comma - 1));
                size_t start_dest = comma + 1;
                while (start_dest < key_str.size() && (key_str[start_dest] == ' ' || key_str[start_dest] == '\t')) start_dest++;
                int shortcut_destination_id = std::stoi(key_str.substr(start_dest, key_str.size() - start_dest - 1));
                shortcuts[{shortcut_origin_id, shortcut_destination_id}] = nb::cast<int>(via_node_id);
            }

            std::optional<std::vector<std::unordered_map<int, double>>> original_graph = std::nullopt;
            if (data.contains("original_graph") && !data["original_graph"].is_none()) {
                original_graph = read_json_node_maps(nb::cast<nb::list>(data["original_graph"]));
            }

            return CHGraph(nodes_count, ranks, std::move(forward_graph), std::move(backward_graph), shortcuts, original_graph);
            }, nb::arg("filename"), "Load a CHGraph from a JSON file.");

            // TNRGraph class
            nb::class_<TNRGraph, CHGraph>(m, "TNRGraph")
                .def("__init__", [](TNRGraph* self,
                                    const std::vector<std::unordered_map<int, double>>& graph,
                                    nb::handle settled_limit,
                                    nb::handle num_transit_nodes,
                                    nb::handle heuristic_fn,
                                    const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph) {
                    auto [limit, transit] = read_hierarchy_options(settled_limit, heuristic_fn, nb::bool_(false),
                                                                   num_transit_nodes);
                    auto heuristic_callback = read_heuristic_callback(heuristic_fn).call;
                    run_with_heuristic_error_check([&] {
                        new (self) TNRGraph(CHGraph::DeferredBuild{}, graph, limit, *transit, inverse_graph);
                        nb::inst_mark_ready(nb::find(self));
                        self->build_tnr_hierarchy(*transit, std::move(heuristic_callback));
                    });
                },
                     nb::arg("graph"), nb::kw_only(), nb::arg("settled_limit").none() = DEFAULT_SETTLED_LIMIT,
                     nb::arg("num_transit_nodes").none() = 100, nb::arg("heuristic_fn").none() = nb::none(),
                     nb::arg("inverse_graph") = nb::none(),
                     nb::sig("def __init__(self, graph: collections.abc.Sequence[collections.abc.Mapping[int, float]], *, "
                             "settled_limit: int = 500, num_transit_nodes: int = 100, "
                             "heuristic_fn: collections.abc.Callable | None = None, "
                             "inverse_graph: collections.abc.Sequence[collections.abc.Mapping[int, float]] | None = None) -> None"),
                     "Initialize and preprocess a read-only TNRGraph")
                .def("__init__", [](TNRGraph* self,
                                    int nodes_count,
                                    const std::vector<int>& ranks,
                                    nb::handle forward_graph,
                                    nb::handle backward_graph,
                                    const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
                                    const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
                                    const std::set<int>& transit_nodes,
                                    const std::unordered_map<std::pair<int, int>, double, pair_hash>& distance_table,
                                    const std::vector<std::unordered_map<int, double>>& forward_access_nodes,
                                    const std::vector<std::unordered_map<int, double>>& backward_access_nodes,
                                    nb::handle settled_limit) {
                    auto [limit, _] = read_hierarchy_options(settled_limit, nb::none(), nb::bool_(false));
                    new (self) TNRGraph(nodes_count, ranks, read_csr_graph(forward_graph), read_csr_graph(backward_graph),
                                        shortcuts, original_graph, transit_nodes, distance_table,
                                        forward_access_nodes, backward_access_nodes, limit);
                },
              nb::arg("nodes_count"), nb::arg("ranks"), nb::arg("forward_graph"),
              nb::arg("backward_graph"), nb::arg("shortcuts"), nb::arg("original_graph"),
              nb::arg("transit_nodes"), nb::arg("distance_table"),
              nb::arg("forward_access_nodes"), nb::arg("backward_access_nodes"),
              nb::arg("settled_limit").none() = DEFAULT_SETTLED_LIMIT,
              // The two graphs are read as Python objects, so nanobind would show them as object
              nb::sig("def __init__(self, nodes_count: int, ranks: collections.abc.Sequence[int], "
                      "forward_graph: collections.abc.Sequence[collections.abc.Mapping[int, float]], "
                      "backward_graph: collections.abc.Sequence[collections.abc.Mapping[int, float]], "
                      "shortcuts: collections.abc.Mapping[tuple[int, int], int], "
                      "original_graph: collections.abc.Sequence[collections.abc.Mapping[int, float]] | None, "
                      "transit_nodes: collections.abc.Set[int], "
                      "distance_table: collections.abc.Mapping[tuple[int, int], float], "
                      "forward_access_nodes: collections.abc.Sequence[collections.abc.Mapping[int, float]], "
                      "backward_access_nodes: collections.abc.Sequence[collections.abc.Mapping[int, float]], "
                      "settled_limit: int = 500) -> None"),
              "Initialize a read-only TNRGraph from pre-calculated data")
            .def("search", [](TNRGraph& self, const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) -> nb::dict {
            return graph_result_to_dict(self.search(origin_id, destination_id, weight_only));
            }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
            "Perform a bidirectional search on the TNR")
            .def("get_shortest_path", [](TNRGraph& self, const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) -> nb::dict {
            return graph_result_to_dict(self.get_shortest_path(origin_id, destination_id, weight_only));
            }, nb::arg("origin_id"), nb::arg("destination_id"), nb::arg("weight_only") = false,
            "Wrapper for search to match scgraph naming conventions")
            .def_prop_ro("transit_nodes", &TNRGraph::get_transit_nodes)
            .def_prop_ro("distance_table", [](const TNRGraph& self) {
            nb::dict d;
            for (const auto& [key, dist] : self.get_distance_table()) {
                d[nb::cast(key)] = dist;
            }
            return d;
            })
            .def_prop_ro("forward_access_nodes", &TNRGraph::get_forward_access_nodes)
            .def_prop_ro("backward_access_nodes", &TNRGraph::get_backward_access_nodes)
            .def("save_as_tnrjson", [](const TNRGraph& self, const nb::object& path) {
                std::string filename = read_file_name(path);
                if (filename.size() < 8 || filename.substr(filename.size() - 8) != ".tnrjson") {
                    throw std::invalid_argument("Filename must end with .tnrjson");
                }

                nb::dict d;
                d["type"] = "TNRGraph";
                d["nodes_count"] = self.get_nodes_count();

                nb::list t_nodes;
                for (int node : self.get_transit_nodes()) {
                    t_nodes.append(node);
                }
                d["transit_nodes"] = t_nodes;

                nb::dict dist_table_str;
                for (const auto& [key, dist] : self.get_distance_table()) {
                    std::string key_str = "(" + std::to_string(key.first) + "," + std::to_string(key.second) + ")";
                    dist_table_str[nb::cast(key_str)] = dist;
                }
                d["distance_table"] = dist_table_str;

                auto convert_access_nodes = [](const std::vector<std::unordered_map<int, double>>& access_nodes) {
                    nb::list access_str;
                    for (const auto& node_map : access_nodes) {
                        nb::dict d_map;
                        for (const auto& [k, v] : node_map) {
                            d_map[nb::cast(std::to_string(k))] = v;
                        }
                        access_str.append(d_map);
                    }
                    return access_str;
                };

                d["forward_access_nodes"] = convert_access_nodes(self.get_forward_access_nodes());
                d["backward_access_nodes"] = convert_access_nodes(self.get_backward_access_nodes());

                nb::dict ch_data;
                ch_data["ranks"] = self.get_ranks();
                ch_data["forward_graph"] = rows_to_list(self.get_forward_graph());
                ch_data["backward_graph"] = rows_to_list(self.get_backward_graph());

                nb::dict shortcuts_str;
                for (const auto& [key, via_node_id] : self.get_shortcuts()) {
                    std::string key_str = "(" + std::to_string(key.first) + ", " + std::to_string(key.second) + ")";
                    shortcuts_str[nb::cast(key_str)] = via_node_id;
                }
                ch_data["shortcuts"] = shortcuts_str;
                ch_data["original_graph"] = self.get_original_graph();
                ch_data["nodes_count"] = self.get_nodes_count();

                d["ch_data"] = ch_data;

                nb::module_ json = nb::module_::import_("json");
                nb::module_ builtins = nb::module_::import_("builtins");
                nb::object f = builtins.attr("open")(filename, "w");
                json.attr("dump")(d, f);
                f.attr("close")();
            }, nb::arg("filename"), "Save the current TNRGraph as a JSON file.")
            .def_static("load_from_tnrjson", [](const nb::object& path) {
                std::string filename = read_file_name(path);
                if (filename.size() < 8 || filename.substr(filename.size() - 8) != ".tnrjson") {
                    throw std::invalid_argument("Filename must end with .tnrjson");
                }

                nb::module_ json = nb::module_::import_("json");
                nb::module_ builtins = nb::module_::import_("builtins");
                nb::object f = builtins.attr("open")(filename, "r");
                nb::dict data = nb::cast<nb::dict>(json.attr("load")(f));
                f.attr("close")();

                if (!data.contains("type") || nb::cast<std::string>(data["type"]) != "TNRGraph") {
                    throw std::invalid_argument("JSON file is not a valid TNRGraph.");
                }

                int nodes_count = nb::cast<int>(data["nodes_count"]);

                std::set<int> transit_nodes;
                for (auto item : nb::cast<nb::list>(data["transit_nodes"])) {
                    transit_nodes.insert(nb::cast<int>(item));
                }

                std::unordered_map<std::pair<int, int>, double, pair_hash> distance_table;
                for (auto [key, dist] : nb::cast<nb::dict>(data["distance_table"])) {
                    std::string key_str = nb::cast<std::string>(key);
                    size_t comma = key_str.find(',');
                    int t_f = std::stoi(key_str.substr(1, comma - 1));
                    int t_b = std::stoi(key_str.substr(comma + 1, key_str.size() - comma - 2));
                    distance_table[{t_f, t_b}] = nb::cast<double>(dist);
                }

                std::vector<std::unordered_map<int, double>> forward_access_nodes = read_json_node_maps(nb::cast<nb::list>(data["forward_access_nodes"]));
                std::vector<std::unordered_map<int, double>> backward_access_nodes = read_json_node_maps(nb::cast<nb::list>(data["backward_access_nodes"]));

                nb::dict ch_data = nb::cast<nb::dict>(data["ch_data"]);
                std::vector<int> ranks = nb::cast<std::vector<int>>(ch_data["ranks"]);
                CsrGraph forward_graph = read_json_csr_graph(nb::cast<nb::list>(ch_data["forward_graph"]));
                CsrGraph backward_graph = read_json_csr_graph(nb::cast<nb::list>(ch_data["backward_graph"]));

                nb::dict shortcuts_raw = nb::cast<nb::dict>(ch_data["shortcuts"]);
                std::unordered_map<std::pair<int, int>, int, pair_hash> shortcuts;
                for (auto [key, via_node_id] : shortcuts_raw) {
                    std::string key_str = nb::cast<std::string>(key);
                    size_t comma = key_str.find(',');
                    int shortcut_origin_id = std::stoi(key_str.substr(1, comma - 1));
                    size_t start_dest = comma + 1;
                    while (start_dest < key_str.size() && (key_str[start_dest] == ' ' || key_str[start_dest] == '\t')) start_dest++;
                    int shortcut_destination_id = std::stoi(key_str.substr(start_dest, key_str.size() - start_dest - 1));
                    shortcuts[{shortcut_origin_id, shortcut_destination_id}] = nb::cast<int>(via_node_id);
                }

                std::optional<std::vector<std::unordered_map<int, double>>> original_graph = std::nullopt;
                if (ch_data.contains("original_graph") && !ch_data["original_graph"].is_none()) {
                    original_graph = read_json_node_maps(nb::cast<nb::list>(ch_data["original_graph"]));
                }

                return TNRGraph(nodes_count, ranks, std::move(forward_graph), std::move(backward_graph), shortcuts, original_graph, transit_nodes, distance_table, forward_access_nodes, backward_access_nodes);
            }, nb::arg("filename"), "Load a TNRGraph from a JSON file.");
            }