# scgraph Benchmark Results

- **Environment**: Python 3.14.5 (Linux x86_64), AMD Ryzen Threadripper 3970X 32-Core Processor
- **Backend**: C++
- **scgraph**: 4.0.0.dev0
- **Date**: 2026-12-10
- **Total Suite Execution Time**: 14.85s
- **Protocol**: one run; each value is one reading, or the mean over the pairs of the row (the cached tree hit: over 100 calls), after one untimed call; a query row of snap times 200 queries and reports the time of 1,000. Compare only with runs on the same machine.

## 1. Built-in GeoGraph Loading

| Network | Nodes | Edges | Load (ms) | Index in Load (ms) | First query (ms) | Peak (MiB) | Load with Reduction (ms) |
|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | 10,661 | 25,036 | 0.967 | 0.371 | 0.764 | 42 | 6.46 |
| `north_america_rail` | 9,929 | 28,915 | 0.716 | 0.284 | 0.55 | 61 | 9.41 |
| `marnet` | 11,062 | 34,698 | 0.752 | 0.325 | 0.155 | 70 | 10.8 |
| `us_freeway` | 14,591 | 44,232 | 0.826 | 0.428 | 1.11 | 86 | 10.5 |
| `world_highways_and_marnet` | 572,009 | 1,689,541 | 20.5 | 16.1 | 19.5 | 121 | 153 |

## 2. Graph Preparation

| Network | State | Kept nodes | Kept edges | Node reduction % | Reduce (ms) | Added (MiB) | Peak (MiB) | CH Prep (ms) | TNR Prep (ms) |
|---|---|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | Not Reduced | 10,661 | 25,036 | 0.0% |  |  |  | 43.0 | 56.0 |
| `oak_ridge_maritime` | Star-Mesh (L1) | 404 | 3,110 | 96.2% | 6.18 | -5 | 44 | 18.3 | 20.4 |
| `oak_ridge_maritime` | Star-Mesh (L-1) | 85 |  | 99.2% | 9.11 | 0 | 44 | 1.52 | 2.29 |
| `north_america_rail` | Not Reduced | 9,929 | 28,915 | 0.0% |  |  |  | 75.3 | 86.8 |
| `north_america_rail` | Star-Mesh (L1) | 768 | 5,620 | 92.3% | 9.00 | -5 | 45 | 39.6 | 42.8 |
| `north_america_rail` | Star-Mesh (L-1) | 138 |  | 98.6% | 17.1 | 0 | 45 | 8.56 | 10.1 |
| `marnet` | Not Reduced | 11,062 | 34,698 | 0.0% |  |  |  | 222 | 249 |
| `marnet` | Star-Mesh (L1) | 2,448 | 16,820 | 77.9% | 11.7 | -10 | 46 | 154 | 158 |
| `marnet` | Star-Mesh (L-1) | 84 |  | 99.2% | 41.4 | 0 | 48 | 3.34 | 4.29 |
| `us_freeway` | Not Reduced | 14,591 | 44,232 | 0.0% |  |  |  | 41.4 | 52.1 |
| `us_freeway` | Star-Mesh (L1) | 259 | 2,036 | 98.2% | 9.55 | 0 | 47 | 6.59 | 8.16 |
| `us_freeway` | Star-Mesh (L-1) | 54 |  | 99.6% | 9.72 | 0 | 46 | 0.708 | 1.04 |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 400,058 | 90.9% | 157 | 33 | 151 |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 |  | 99.6% | 1,426 | 72 | 217 | 822 | 833 |
| 50x50 Open Grid | Not Reduced |  |  |  |  |  |  | 2.57 | 9.26 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 57,824 | 93.5% | 89.3 | 0 |  | 661 | 668 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 149 |  | 99.9% | 249 | 0 |  | 15.8 | 17.9 |

## 3. Shortest Path Queries on GeoGraphs

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | BMSSP (ms) | CH (ms) | TNR (ms) | Pareto Paths (ms) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.611 | 0.51 | 0.271 | 0.232 | 0.205 | 9.45 | 0.0412 | 0.0252 |  |
| `marnet` | Star-Mesh (L1) | 2,448 | 0.185 | 0.191 | 0.0987 | 0.118 | 0.0924 | 2.54 | 0.0402 | 0.0323 |  |
| `marnet` | Star-Mesh (L-1) | 84 | 0.0398 | 0.0296 | 0.0309 | 0.0267 | 0.0259 | 0.288 | 0.0276 | 0.0227 |  |
| `us_freeway` | Not Reduced | 14,591 | 0.692 | 0.751 | 0.579 | 0.329 | 0.357 | 14.8 | 0.0533 | 0.0484 | 7.80 |
| `us_freeway` | Star-Mesh (L1) | 259 | 0.0692 | 0.0631 | 0.058 | 0.0473 | 0.0476 | 0.461 | 0.0411 | 0.036 | 7.67 |
| `us_freeway` | Star-Mesh (L-1) | 54 | 0.0563 | 0.0465 | 0.0477 | 0.0409 | 0.0447 | 0.16 | 0.0414 | 0.0374 | 6.23 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 36.7 | 31.1 | 11.2 | 13.6 | 11.5 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 5.03 | 3.96 | 1.53 | 2.02 | 1.86 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 | 0.547 | 0.242 | 0.17 | 0.261 | 0.231 |  | 0.163 | 0.167 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 1.11 | 0.969 | 0.807 | 0.518 | 0.476 | 8.16 | 0.105 | 0.0677 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 149 | 0.148 | 0.0928 | 0.0886 | 0.0913 | 0.0895 | 0.791 | 0.0886 | 0.0729 |  |

## 4. Distance-Only Queries on GeoGraphs (totals_only=True)

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | BMSSP (ms) | CH (ms) | TNR (ms) |
|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.582 | 0.563 | 0.286 | 0.232 | 0.207 | 9.41 | 0.0339 | 0.00996 |
| `marnet` | Star-Mesh (L1) | 2,448 | 0.156 | 0.164 | 0.0861 | 0.087 | 0.0826 | 2.46 | 0.0305 | 0.0117 |
| `marnet` | Star-Mesh (L-1) | 84 | 0.0187 | 0.0208 | 0.021 | 0.0183 | 0.0179 | 0.276 | 0.0188 | 0.0161 |
| `us_freeway` | Not Reduced | 14,591 | 0.645 | 0.743 | 0.57 | 0.306 | 0.329 | 14.6 | 0.0193 | 0.00906 |
| `us_freeway` | Star-Mesh (L1) | 259 | 0.0292 | 0.0307 | 0.0286 | 0.0195 | 0.026 | 0.421 | 0.0136 | 0.00881 |
| `us_freeway` | Star-Mesh (L-1) | 54 | 0.0177 | 0.0144 | 0.0183 | 0.0121 | 0.0128 | 0.127 | 0.0131 | 0.01 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 36.2 | 30.7 | 10.9 | 13.1 | 11.3 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 4.62 | 3.90 | 1.43 | 1.96 | 1.71 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 | 0.249 | 0.187 | 0.109 | 0.199 | 0.168 |  | 0.0995 | 0.0778 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 0.993 | 0.906 | 0.727 | 0.471 | 0.405 | 8.00 | 0.0504 | 0.0128 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 149 | 0.0525 | 0.0498 | 0.047 | 0.0463 | 0.0492 | 0.737 | 0.0422 | 0.0309 |

## 5. GridGraph Pathfinding & Obstacles

| Configuration | Nodes | Creation (ms) | Dijkstra (ms) | A* Manhattan (ms) | Buckets (ms) | BiBuckets (ms) |
|---|---|---|---|---|---|---|
| 50x50 Open Grid | 2,500 | 8.14 | 0.162 | 0.153 | 0.0708 | 0.0628 |
| 100x100 Open Grid | 10,000 | 33.2 | 0.635 | 0.613 | 0.259 | 0.23 |
| 200x200 Open Grid | 40,000 | 167 | 2.74 | 2.72 | 1.18 | 0.927 |
| 100x100 L-Barrier & Shape | 10,000 | 26.6 | 0.606 | 0.635 | 0.285 | 0.263 |

## 6. Specialized Features & Operations

| Feature / Operation | Input | Time (ms) |
|---|---|---|
| Distance Matrix (10x10 = 100 points) | us_freeway | 77.6 |
| Cached Shortest Path (Tree Build) | us_freeway | 0.883 |
| Cached Shortest Path (Tree Hit) | us_freeway | 0.0436 |
| Create Metric (one weight per km) | us_freeway | 0.308 |
| Shortest Path by a Metric | us_freeway | 0.479 |
| Visvalingam Line Simplification | 10,000 coordinates | 26.8 |

## 7. Snapping Index against GeoKDTree on world_highways

| Measure | GeoKDTree 1.3.0 | OrderedSnapIndex | OrderedSnapIndex against GeoKDTree |
|---|---|---|---|
| Build (ms) | 297 | 18.8 | ×16 faster |
| Memory added by the build (MiB) | 90 | 8 | ×12 less |
| 1,000 queries per quadrant, Europe (ms) | 18.3 | 2.39 | ×7.6 faster |
| 1,000 queries per quadrant, Antarctic (ms) | 1,073 | 2.61 | ×411 faster |
| 1,000 queries closest node, Europe (ms) | 0.846 | 0.496 | ×1.7 faster |
