# scgraph Benchmark Results

- **Environment**: Python 3.14.5 (Linux x86_64), AMD Ryzen Threadripper 3970X 32-Core Processor
- **Backend**: C++
- **scgraph**: 4.0.0.dev0
- **Date**: 2026-12-10
- **Total Suite Execution Time**: 15.08s
- **Protocol**: one run; each value is one reading, or the mean over the pairs of the row (the cached tree hit: over 100 calls), after one untimed call; a query row of snap times 200 queries and reports the time of 1,000. Compare only with runs on the same machine.

## 1. Built-in GeoGraph Loading

| Network | Nodes | Edges | Load (ms) | Index in Load (ms) | First query (ms) | Peak (MiB) | Load with Reduction (ms) |
|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | 10,661 | 25,036 | 0.961 | 0.371 | 0.789 | 42 | 6.48 |
| `north_america_rail` | 9,929 | 28,915 | 0.664 | 0.282 | 0.573 | 59 | 9.65 |
| `marnet` | 11,062 | 34,698 | 0.755 | 0.323 | 0.179 | 62 | 11.1 |
| `us_freeway` | 14,591 | 44,232 | 0.806 | 0.424 | 1.13 | 76 | 10.4 |
| `world_highways_and_marnet` | 572,009 | 1,689,541 | 23.0 | 18.4 | 19.3 | 114 | 152 |

## 2. Graph Preparation

| Network | State | Kept nodes | Kept edges | Node reduction % | Reduce (ms) | Added (MiB) | Peak (MiB) | CH Prep (ms) | TNR Prep (ms) |
|---|---|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | Not Reduced | 10,661 | 25,036 | 0.0% |  |  |  | 42.0 | 53.9 |
| `oak_ridge_maritime` | Star-Mesh (L1) | 404 | 3,110 | 96.2% | 6.34 | -3 | 44 | 17.7 | 19.8 |
| `oak_ridge_maritime` | Star-Mesh (L-1) | 22 |  | 99.8% | 9.41 | 0 | 44 | 1.42 | 2.25 |
| `north_america_rail` | Not Reduced | 9,929 | 28,915 | 0.0% |  |  |  | 73.1 | 82.6 |
| `north_america_rail` | Star-Mesh (L1) | 768 | 5,620 | 92.3% | 9.16 | -5 | 45 | 39.4 | 42.5 |
| `north_america_rail` | Star-Mesh (L-1) | 41 |  | 99.6% | 19.2 | 0 | 45 | 0.667 | 0.822 |
| `marnet` | Not Reduced | 11,062 | 34,698 | 0.0% |  |  |  | 220 | 227 |
| `marnet` | Star-Mesh (L1) | 2,448 | 16,820 | 77.9% | 11.1 | -3 | 46 | 147 | 150 |
| `marnet` | Star-Mesh (L-1) | 20 |  | 99.8% | 42.6 | 0 | 47 | 3.10 | 4.04 |
| `us_freeway` | Not Reduced | 14,591 | 44,232 | 0.0% |  |  |  | 40.2 | 48.9 |
| `us_freeway` | Star-Mesh (L1) | 259 | 2,036 | 98.2% | 9.66 | 0 | 47 | 6.27 | 7.70 |
| `us_freeway` | Star-Mesh (L-1) | 54 |  | 99.6% | 9.47 | 0 | 46 | 0.739 | 1.04 |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 400,058 | 90.9% | 155 | 33 | 153 |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 |  | 99.6% | 1,428 | 70 | 217 | 1,264 | 1,275 |
| 50x50 Open Grid | Not Reduced |  |  |  |  |  |  | 2.55 | 9.05 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 57,824 | 93.5% | 91.0 | 0 |  | 836 | 846 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 51 |  | 100.0% | 254 | 1 |  | 1.62 | 1.96 |

## 3. Shortest Path Queries on GeoGraphs

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | BMSSP (ms) | CH (ms) | TNR (ms) | Pareto Paths (ms) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.634 | 0.529 | 0.289 | 0.263 | 0.218 | 9.37 | 0.0477 | 0.0404 |  |
| `marnet` | Star-Mesh (L1) | 2,448 | 0.196 | 0.202 | 0.109 | 0.13 | 0.107 | 2.52 | 0.0546 | 0.0366 |  |
| `marnet` | Star-Mesh (L-1) | 20 | 0.0532 | 0.0405 | 0.0422 | 0.0402 | 0.037 | 0.0807 | 0.0422 | 0.0324 |  |
| `us_freeway` | Not Reduced | 14,591 | 0.709 | 0.754 | 0.594 | 0.351 | 0.358 | 14.4 | 0.0612 | 0.0538 | 8.01 |
| `us_freeway` | Star-Mesh (L1) | 259 | 0.0829 | 0.0715 | 0.0723 | 0.0578 | 0.0654 | 0.463 | 0.052 | 0.0489 | 7.83 |
| `us_freeway` | Star-Mesh (L-1) | 54 | 0.0669 | 0.0588 | 0.0567 | 0.0546 | 0.0509 | 0.17 | 0.0542 | 0.0484 | 6.34 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 36.0 | 30.9 | 11.0 | 13.6 | 11.5 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 5.11 | 3.89 | 1.51 | 2.05 | 1.79 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 | 0.558 | 0.26 | 0.188 | 0.28 | 0.247 |  | 0.192 | 0.251 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 1.12 | 0.968 | 0.835 | 0.526 | 0.466 | 8.04 | 0.113 | 0.117 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 51 | 0.16 | 0.113 | 0.118 | 0.112 | 0.108 | 0.298 | 0.114 | 0.111 |  |

## 4. GridGraph Pathfinding & Obstacles

| Configuration | Nodes | Creation (ms) | Dijkstra (ms) | A* Manhattan (ms) | Buckets (ms) | BiBuckets (ms) |
|---|---|---|---|---|---|---|
| 50x50 Open Grid | 2,500 | 8.24 | 0.163 | 0.156 | 0.0704 | 0.0641 |
| 100x100 Open Grid | 10,000 | 36.5 | 0.645 | 0.616 | 0.254 | 0.226 |
| 200x200 Open Grid | 40,000 | 166 | 2.75 | 2.76 | 1.07 | 0.92 |
| 100x100 L-Barrier & Shape | 10,000 | 27.1 | 0.626 | 0.612 | 0.288 | 0.279 |

## 5. Specialized Features & Operations

| Feature / Operation | Input | Time (ms) |
|---|---|---|
| Distance Matrix (10x10 = 100 points) | us_freeway | 78.4 |
| Cached Shortest Path (Tree Build) | us_freeway | 0.907 |
| Cached Shortest Path (Tree Hit) | us_freeway | 0.0561 |
| Create Metric (one weight per km) | us_freeway | 0.289 |
| Shortest Path by a Metric | us_freeway | 0.499 |
| Visvalingam Line Simplification | 10,000 coordinates | 26.7 |

## 6. Snapping Index against GeoKDTree on world_highways

| Measure | GeoKDTree 1.3.0 | OrderedSnapIndex | OrderedSnapIndex against GeoKDTree |
|---|---|---|---|
| Build (ms) | 297 | 18.5 | ×16 faster |
| Memory added by the build (MiB) | 90 | 8 | ×12 less |
| 1,000 queries per quadrant, Europe (ms) | 23.9 | 2.40 | ×10.0 faster |
| 1,000 queries per quadrant, Antarctic (ms) | 1,141 | 2.57 | ×444 faster |
| 1,000 queries closest node, Europe (ms) | 0.751 | 0.471 | ×1.6 faster |
