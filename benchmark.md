# scgraph Benchmark Results

- **Environment**: Python 3.14.5 (Linux x86_64), AMD Ryzen Threadripper 3970X 32-Core Processor
- **Backend**: C++
- **scgraph**: 4.0.0.dev0
- **Date**: 2026-12-09
- **Total Suite Execution Time**: 18.62s
- **Protocol**: one run; each value is one reading, or the mean over the pairs of the row (the cached tree hit: over 100 calls), after one untimed call; a query row of snap times 200 queries and reports the time of 1,000. Compare only with runs on the same machine.

## 1. Built-in GeoGraph Loading

| Network | Nodes | Edges | Load (ms) | Index in Load (ms) | First query (ms) | Peak (MiB) | Load with Reduction (ms) |
|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | 10,661 | 25,036 | 0.934 | 0.37 | 0.791 | 43 | 6.67 |
| `north_america_rail` | 9,929 | 28,915 | 0.662 | 0.286 | 0.571 | 45 | 9.65 |
| `marnet` | 11,062 | 34,698 | 0.725 | 0.343 | 0.19 | 45 | 10.8 |
| `us_freeway` | 14,591 | 44,232 | 0.808 | 0.429 | 1.12 | 69 | 10.4 |
| `world_highways_and_marnet` | 572,009 | 1,689,541 | 23.1 | 18.5 | 19.9 | 103 | 162 |

## 2. Graph Preparation

| Network | State | Kept nodes | Kept edges | Node reduction % | Reduce (ms) | Added (MiB) | Peak (MiB) | CH Prep (ms) | TNR Prep (ms) |
|---|---|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | Pass-Through (Full) | 900 | 4,334 | 91.6% | 4.01 | 2 | 44 |  |  |
| `oak_ridge_maritime` | Star-Triangle (Full) | 621 | 3,670 | 94.2% | 5.20 | 0 | 44 |  |  |
| `oak_ridge_maritime` | Star-Mesh (Full) | 404 | 3,110 | 96.2% | 6.31 | 0 | 45 |  |  |
| `oak_ridge_maritime` | Star-Mesh, 2 Levels (Full) | 35 |  | 99.7% | 11.2 | 1 | 45 |  |  |
| `north_america_rail` | Pass-Through (Full) | 4,687 | 14,552 | 52.8% | 3.26 | 1 | 44 |  |  |
| `north_america_rail` | Star-Triangle (Full) | 1,997 | 9,094 | 79.9% | 5.48 | 0 | 45 |  |  |
| `north_america_rail` | Star-Mesh (Full) | 768 | 5,620 | 92.3% | 9.02 | 1 | 45 |  |  |
| `north_america_rail` | Star-Mesh, 2 Levels (Full) | 55 |  | 99.4% | 21.7 | 1 | 46 |  |  |
| `marnet` | Not Reduced | 11,062 | 34,698 | 0.0% |  |  |  | 272 | 280 |
| `marnet` | Pass-Through (Full) | 5,551 | 23,202 | 49.8% | 4.28 | -4 | 44 | 244 | 248 |
| `marnet` | Star-Triangle (Full) | 4,883 | 21,720 | 55.9% | 4.65 | 0 | 45 | 235 | 238 |
| `marnet` | Star-Mesh (Full) | 2,448 | 16,820 | 77.9% | 10.2 | 0 | 46 | 203 | 206 |
| `marnet` | Star-Mesh, 2 Levels (Full) | 140 |  | 98.7% | 39.3 | 0 | 49 | 20.0 | 21.2 |
| `us_freeway` | Not Reduced | 14,591 | 44,232 | 0.0% |  |  |  | 38.7 | 45.6 |
| `us_freeway` | Pass-Through (Full) | 1,464 | 4,790 | 90.0% | 4.29 | -4 | 44 | 17.5 | 19.2 |
| `us_freeway` | Star-Triangle (Full) | 869 | 4,062 | 94.0% | 4.89 | 0 | 46 | 17.7 | 19.1 |
| `us_freeway` | Star-Mesh (Full) | 259 | 2,036 | 98.2% | 9.40 | 0 | 47 | 8.66 | 9.70 |
| `us_freeway` | Star-Mesh, 2 Levels (Full) | 3 |  | 100.0% | 11.7 | 0 | 47 | 8.83 | 9.81 |
| `world_highways_and_marnet` | Pass-Through (Full) | 377,115 | 1,262,790 | 34.1% | 164 | 79 | 183 |  |  |
| `world_highways_and_marnet` | Star-Triangle (Full) | 151,770 | 687,790 | 73.5% | 150 | 7 | 165 |  |  |
| `world_highways_and_marnet` | Star-Mesh (Full) | 52,330 | 400,058 | 90.9% | 148 | -13 | 155 |  |  |
| `world_highways_and_marnet` | Star-Mesh, 2 Levels (Full) | 4,895 |  | 99.1% | 1,583 | 195 | 403 |  |  |
| 50x50 Open Grid | Not Reduced |  |  |  |  |  |  | 355 | 360 |
| world_highways_and_marnet, Western Europe | Star-Mesh (Full) | 7,199 | 57,824 | 93.5% | 88.8 | 0 |  | 847 | 853 |
| world_highways_and_marnet, Western Europe | Star-Mesh, 2 Levels (Full) | 553 |  | 99.5% | 231 | 1 |  |  |  |

## 3. Shortest Path Queries on GeoGraphs

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | BMSSP (ms) | CH (ms) | TNR (ms) | Pareto Paths (ms) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.613 | 0.521 | 0.28 | 0.255 | 0.211 | 9.48 | 0.0412 | 0.0348 |  |
| `marnet` | Pass-Through (Full) | 5,551 | 0.385 | 0.335 | 0.176 | 0.161 | 0.135 | 6.29 | 0.044 | 0.0307 |  |
| `marnet` | Star-Triangle (Full) | 4,883 | 0.368 | 0.316 | 0.17 | 0.165 | 0.139 | 5.67 | 0.0436 | 0.0305 |  |
| `marnet` | Star-Mesh (Full) | 2,448 | 0.265 | 0.223 | 0.121 | 0.146 | 0.116 | 5.20 | 0.0444 | 0.0322 |  |
| `marnet` | Star-Mesh, 2 Levels (Full) | 140 | 0.109 | 0.0771 | 0.0736 | 0.0724 | 0.0658 | 2.75 | 0.0384 | 0.0317 |  |
| `us_freeway` | Not Reduced | 14,591 | 0.716 | 0.768 | 0.579 | 0.35 | 0.357 | 14.5 | 0.0557 | 0.0548 | 8.59 |
| `us_freeway` | Pass-Through (Full) | 1,464 | 0.154 | 0.158 | 0.14 | 0.11 | 0.11 | 2.95 | 0.0515 | 0.0529 | 8.09 |
| `us_freeway` | Star-Triangle (Full) | 869 | 0.134 | 0.132 | 0.113 | 0.0917 | 0.0956 | 2.55 | 0.0529 | 0.0476 | 6.91 |
| `us_freeway` | Star-Mesh (Full) | 259 | 0.0855 | 0.0867 | 0.0743 | 0.0707 | 0.0682 | 1.90 | 0.0559 | 0.0468 | 6.52 |
| `us_freeway` | Star-Mesh, 2 Levels (Full) | 3 | 0.0921 | 0.0839 | 0.0752 | 0.0716 | 0.0663 | 0.724 | 0.052 | 0.0508 | 8.15 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 37.2 | 30.8 | 10.7 | 14.1 | 11.2 |  |  |  |  |
| `world_highways_and_marnet` | Pass-Through (Full) | 377,115 | 25.6 | 22.0 | 7.88 | 10.1 | 8.37 |  |  |  |  |
| `world_highways_and_marnet` | Star-Triangle (Full) | 151,770 | 12.5 | 10.9 | 3.88 | 5.39 | 4.51 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (Full) | 52,330 | 5.89 | 5.13 | 2.03 | 3.07 | 2.69 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh, 2 Levels (Full) | 4,895 | 0.985 | 0.755 | 0.329 | 0.686 | 0.582 |  |  |  |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (Full) | 7,199 | 1.27 | 1.14 | 0.935 | 0.733 | 0.611 | 23.9 | 0.121 | 0.0864 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh, 2 Levels (Full) | 553 | 0.3 | 0.236 | 0.204 | 0.22 | 0.199 | 6.48 |  |  |  |

## 4. GridGraph Pathfinding & Obstacles

| Configuration | Nodes | Creation (ms) | Dijkstra (ms) | A* Manhattan (ms) | Buckets (ms) | BiBuckets (ms) |
|---|---|---|---|---|---|---|
| 50x50 Open Grid | 2,500 | 7.81 | 0.167 | 0.159 | 0.0785 | 0.065 |
| 100x100 Open Grid | 10,000 | 31.6 | 0.651 | 0.656 | 0.285 | 0.224 |
| 200x200 Open Grid | 40,000 | 163 | 3.23 | 2.90 | 1.10 | 0.898 |
| 100x100 L-Barrier & Shape | 10,000 | 25.9 | 0.644 | 0.61 | 0.267 | 0.252 |

## 5. Specialized Features & Operations

| Feature / Operation | Input | Time (ms) |
|---|---|---|
| Distance Matrix (10x10 = 100 points) | us_freeway | 80.0 |
| Cached Shortest Path (Tree Build) | us_freeway | 0.93 |
| Cached Shortest Path (Tree Hit) | us_freeway | 0.0547 |
| Create Metric (one weight per km) | us_freeway | 0.297 |
| Shortest Path by a Metric | us_freeway | 0.494 |
| Visvalingam Line Simplification | 10,000 coordinates | 26.3 |

## 6. Snapping Index against GeoKDTree on world_highways

| Measure | GeoKDTree 1.3.0 | OrderedSnapIndex | OrderedSnapIndex against GeoKDTree |
|---|---|---|---|
| Build (ms) | 290 | 18.3 | ×16 faster |
| Memory added by the build (MiB) | 90 | 8 | ×12 less |
| 1,000 queries per quadrant, Europe (ms) | 17.0 | 2.37 | ×7.2 faster |
| 1,000 queries per quadrant, Antarctic (ms) | 1,038 | 2.56 | ×406 faster |
| 1,000 queries closest node, Europe (ms) | 0.757 | 0.474 | ×1.6 faster |
