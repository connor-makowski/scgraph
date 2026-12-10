# scgraph Benchmark Results

- **Environment**: Python 3.14.5 (Linux x86_64), AMD Ryzen Threadripper 3970X 32-Core Processor
- **Backend**: C++
- **scgraph**: 4.0.0.dev0
- **Date**: 2026-12-10
- **Total Suite Execution Time**: 15.97s
- **Protocol**: one run; each value is one reading, or the mean over the pairs of the row (the cached tree hit: over 100 calls), after one untimed call; a query row of snap times 200 queries and reports the time of 1,000. Compare only with runs on the same machine.

## 1. Built-in GeoGraph Loading

| Network | Nodes | Edges | Load (ms) | Index in Load (ms) | First query (ms) | Peak (MiB) | Load with Reduction (ms) |
|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | 10,661 | 25,036 | 0.95 | 0.389 | 0.771 | 42 | 6.29 |
| `north_america_rail` | 9,929 | 28,915 | 0.675 | 0.282 | 0.554 | 56 | 9.21 |
| `marnet` | 11,062 | 34,698 | 0.714 | 0.324 | 0.203 | 62 | 10.7 |
| `us_freeway` | 14,591 | 44,232 | 0.811 | 0.423 | 1.12 | 77 | 10.4 |
| `world_highways_and_marnet` | 572,009 | 1,689,541 | 22.5 | 18.5 | 19.1 | 108 | 153 |

## 2. Graph Preparation

| Network | State | Kept nodes | Kept edges | Node reduction % | Reduce (ms) | Added (MiB) | Peak (MiB) | CH Prep (ms) | TNR Prep (ms) |
|---|---|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | Not Reduced | 10,661 | 25,036 | 0.0% |  |  |  | 42.0 | 51.4 |
| `oak_ridge_maritime` | Star-Mesh (L1) | 404 | 3,110 | 96.2% | 6.28 | -3 | 44 | 18.1 | 20.0 |
| `oak_ridge_maritime` | Star-Mesh (L-1) | 22 |  | 99.8% | 9.53 | 0 | 44 | 1.48 | 2.33 |
| `north_america_rail` | Not Reduced | 9,929 | 28,915 | 0.0% |  |  |  | 75.6 | 82.4 |
| `north_america_rail` | Star-Mesh (L1) | 768 | 5,620 | 92.3% | 8.77 | -5 | 45 | 40.2 | 43.5 |
| `north_america_rail` | Star-Mesh (L-1) | 41 |  | 99.6% | 19.3 | 0 | 45 | 0.658 | 0.85 |
| `marnet` | Not Reduced | 11,062 | 34,698 | 0.0% |  |  |  | 218 | 228 |
| `marnet` | Star-Mesh (L1) | 2,448 | 16,820 | 77.9% | 10.6 | -4 | 46 | 150 | 153 |
| `marnet` | Star-Mesh (L-1) | 20 |  | 99.8% | 41.9 | 0 | 48 | 3.09 | 4.07 |
| `us_freeway` | Not Reduced | 14,591 | 44,232 | 0.0% |  |  |  | 40.7 | 49.8 |
| `us_freeway` | Star-Mesh (L1) | 259 | 2,036 | 98.2% | 10.1 | -6 | 47 | 6.30 | 7.83 |
| `us_freeway` | Star-Mesh (L-1) | 54 |  | 99.6% | 9.53 | 0 | 46 | 0.934 | 1.08 |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 400,058 | 90.9% | 159 | 36 | 152 |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 |  | 99.6% | 1,395 | 72 | 217 | 1,299 | 1,308 |
| 50x50 Open Grid | Not Reduced |  |  |  |  |  |  | 2.51 | 8.54 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 57,824 | 93.5% | 91.2 | 0 |  | 864 | 873 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 51 |  | 100.0% | 250 | 0 |  | 1.60 | 2.18 |

## 3. Shortest Path Queries on GeoGraphs

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | BMSSP (ms) | CH (ms) | TNR (ms) | Pareto Paths (ms) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.627 | 0.537 | 0.29 | 0.251 | 0.222 | 9.44 | 0.0525 | 0.0394 |  |
| `marnet` | Star-Mesh (L1) | 2,448 | 0.196 | 0.204 | 0.11 | 0.129 | 0.113 | 2.57 | 0.0498 | 0.0358 |  |
| `marnet` | Star-Mesh (L-1) | 20 | 0.0541 | 0.0404 | 0.047 | 0.0402 | 0.0374 | 0.0805 | 0.0397 | 0.033 |  |
| `us_freeway` | Not Reduced | 14,591 | 0.701 | 0.768 | 0.609 | 0.342 | 0.363 | 14.7 | 0.0655 | 0.0548 | 7.86 |
| `us_freeway` | Star-Mesh (L1) | 259 | 0.0848 | 0.0746 | 0.0724 | 0.0618 | 0.065 | 0.468 | 0.0538 | 0.0492 | 7.61 |
| `us_freeway` | Star-Mesh (L-1) | 54 | 0.0749 | 0.0582 | 0.0592 | 0.0524 | 0.053 | 0.171 | 0.0611 | 0.0511 | 6.22 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 36.2 | 30.8 | 11.3 | 13.7 | 11.2 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 5.03 | 3.85 | 1.49 | 2.04 | 1.79 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 | 0.569 | 0.272 | 0.193 | 0.291 | 0.251 |  | 0.204 | 0.243 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 1.13 | 0.954 | 0.827 | 0.529 | 0.49 | 8.10 | 0.121 | 0.116 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 51 | 0.161 | 0.113 | 0.114 | 0.109 | 0.113 | 0.306 | 0.11 | 0.109 |  |

## 4. Distance-Only Queries on GeoGraphs (totals_only=True)

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | BMSSP (ms) | CH (ms) | TNR (ms) |
|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.581 | 0.53 | 0.288 | 0.228 | 0.201 | 9.39 | 0.0421 | 0.0256 |
| `marnet` | Star-Mesh (L1) | 2,448 | 0.169 | 0.182 | 0.107 | 0.0998 | 0.0955 | 2.49 | 0.0351 | 0.0213 |
| `marnet` | Star-Mesh (L-1) | 20 | 0.0304 | 0.0297 | 0.0337 | 0.0287 | 0.0285 | 0.0718 | 0.029 | 0.0243 |
| `us_freeway` | Not Reduced | 14,591 | 0.65 | 0.709 | 0.576 | 0.314 | 0.329 | 14.5 | 0.0274 | 0.0182 |
| `us_freeway` | Star-Mesh (L1) | 259 | 0.0419 | 0.0412 | 0.038 | 0.0315 | 0.0309 | 0.43 | 0.0239 | 0.0191 |
| `us_freeway` | Star-Mesh (L-1) | 54 | 0.0287 | 0.0249 | 0.0285 | 0.0225 | 0.0236 | 0.135 | 0.0266 | 0.0202 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 35.7 | 30.6 | 10.8 | 13.2 | 11.0 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 4.59 | 3.84 | 1.43 | 1.91 | 1.66 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 | 0.236 | 0.194 | 0.115 | 0.232 | 0.189 |  | 0.127 | 0.162 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 1.02 | 0.906 | 0.734 | 0.483 | 0.416 | 7.94 | 0.0728 | 0.0547 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 51 | 0.0671 | 0.0665 | 0.0703 | 0.0642 | 0.0652 | 0.253 | 0.0679 | 0.0634 |

## 5. GridGraph Pathfinding & Obstacles

| Configuration | Nodes | Creation (ms) | Dijkstra (ms) | A* Manhattan (ms) | Buckets (ms) | BiBuckets (ms) |
|---|---|---|---|---|---|---|
| 50x50 Open Grid | 2,500 | 8.02 | 0.159 | 0.153 | 0.0696 | 0.0635 |
| 100x100 Open Grid | 10,000 | 33.4 | 0.636 | 0.603 | 0.258 | 0.229 |
| 200x200 Open Grid | 40,000 | 163 | 2.79 | 2.73 | 1.08 | 0.927 |
| 100x100 L-Barrier & Shape | 10,000 | 26.6 | 0.591 | 0.604 | 0.264 | 0.262 |

## 6. Specialized Features & Operations

| Feature / Operation | Input | Time (ms) |
|---|---|---|
| Distance Matrix (10x10 = 100 points) | us_freeway | 77.2 |
| Cached Shortest Path (Tree Build) | us_freeway | 0.917 |
| Cached Shortest Path (Tree Hit) | us_freeway | 0.0565 |
| Create Metric (one weight per km) | us_freeway | 0.29 |
| Shortest Path by a Metric | us_freeway | 0.489 |
| Visvalingam Line Simplification | 10,000 coordinates | 27.0 |

## 7. Snapping Index against GeoKDTree on world_highways

| Measure | GeoKDTree 1.3.0 | OrderedSnapIndex | OrderedSnapIndex against GeoKDTree |
|---|---|---|---|
| Build (ms) | 294 | 18.5 | ×16 faster |
| Memory added by the build (MiB) | 90 | 8 | ×12 less |
| 1,000 queries per quadrant, Europe (ms) | 18.9 | 2.38 | ×7.9 faster |
| 1,000 queries per quadrant, Antarctic (ms) | 1,118 | 2.59 | ×433 faster |
| 1,000 queries closest node, Europe (ms) | 0.843 | 0.469 | ×1.8 faster |
