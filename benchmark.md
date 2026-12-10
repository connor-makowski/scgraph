# scgraph Benchmark Results

- **Environment**: Python 3.14.5 (Linux x86_64), AMD Ryzen Threadripper 3970X 32-Core Processor
- **Backend**: C++
- **scgraph**: 4.0.0.dev0
- **Date**: 2026-12-10
- **Total Suite Execution Time**: 16.08s
- **Protocol**: one run; each value is one reading, or the mean over the pairs of the row (the cached tree hit: over 100 calls), after one untimed call; a query row of snap times 200 queries and reports the time of 1,000. Compare only with runs on the same machine.

## 1. Built-in GeoGraph Loading

| Network | Nodes | Edges | Load (ms) | Index in Load (ms) | First query (ms) | Peak (MiB) | Load with Reduction (ms) |
|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | 10,661 | 25,036 | 0.95 | 0.369 | 0.753 | 42 | 6.26 |
| `north_america_rail` | 9,929 | 28,915 | 0.646 | 0.282 | 0.556 | 56 | 9.20 |
| `marnet` | 11,062 | 34,698 | 0.736 | 0.329 | 0.171 | 62 | 11.0 |
| `us_freeway` | 14,591 | 44,232 | 0.835 | 0.462 | 1.09 | 74 | 10.3 |
| `world_highways_and_marnet` | 572,009 | 1,689,541 | 22.7 | 18.6 | 19.3 | 109 | 152 |

## 2. Graph Preparation

| Network | State | Kept nodes | Kept edges | Node reduction % | Reduce (ms) | Added (MiB) | Peak (MiB) | CH Prep (ms) | TNR Prep (ms) |
|---|---|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | Not Reduced | 10,661 | 25,036 | 0.0% |  |  |  | 42.5 | 51.7 |
| `oak_ridge_maritime` | Star-Mesh (L1) | 404 | 3,110 | 96.2% | 6.46 | -6 | 44 | 17.8 | 19.9 |
| `oak_ridge_maritime` | Star-Mesh (L-1) | 85 |  | 99.2% | 9.03 | 0 | 44 | 1.46 | 2.25 |
| `north_america_rail` | Not Reduced | 9,929 | 28,915 | 0.0% |  |  |  | 74.0 | 81.6 |
| `north_america_rail` | Star-Mesh (L1) | 768 | 5,620 | 92.3% | 9.70 | -4 | 45 | 40.3 | 43.3 |
| `north_america_rail` | Star-Mesh (L-1) | 138 |  | 98.6% | 16.6 | 0 | 45 | 8.59 | 10.3 |
| `marnet` | Not Reduced | 11,062 | 34,698 | 0.0% |  |  |  | 221 | 229 |
| `marnet` | Star-Mesh (L1) | 2,448 | 16,820 | 77.9% | 11.0 | -7 | 46 | 149 | 153 |
| `marnet` | Star-Mesh (L-1) | 84 |  | 99.2% | 41.2 | 0 | 48 | 3.11 | 4.11 |
| `us_freeway` | Not Reduced | 14,591 | 44,232 | 0.0% |  |  |  | 40.3 | 50.1 |
| `us_freeway` | Star-Mesh (L1) | 259 | 2,036 | 98.2% | 10.3 | -6 | 47 | 6.15 | 7.79 |
| `us_freeway` | Star-Mesh (L-1) | 54 |  | 99.6% | 9.28 | 0 | 46 | 0.708 | 0.996 |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 400,058 | 90.9% | 155 | 34 | 152 |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 |  | 99.6% | 1,410 | 72 | 217 | 1,311 | 1,310 |
| 50x50 Open Grid | Not Reduced |  |  |  |  |  |  | 2.62 | 8.79 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 57,824 | 93.5% | 91.2 | 0 |  | 857 | 866 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 149 |  | 99.9% | 247 | 0 |  | 16.0 | 18.0 |

## 3. Shortest Path Queries on GeoGraphs

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | BMSSP (ms) | CH (ms) | TNR (ms) | Pareto Paths (ms) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.617 | 0.524 | 0.274 | 0.231 | 0.207 | 9.58 | 0.0417 | 0.0287 |  |
| `marnet` | Star-Mesh (L1) | 2,448 | 0.187 | 0.192 | 0.103 | 0.115 | 0.0927 | 2.56 | 0.0374 | 0.025 |  |
| `marnet` | Star-Mesh (L-1) | 84 | 0.0431 | 0.0297 | 0.0308 | 0.0265 | 0.0262 | 0.286 | 0.0281 | 0.0219 |  |
| `us_freeway` | Not Reduced | 14,591 | 0.691 | 0.733 | 0.569 | 0.328 | 0.349 | 14.7 | 0.049 | 0.0432 | 7.75 |
| `us_freeway` | Star-Mesh (L1) | 259 | 0.0706 | 0.0582 | 0.0569 | 0.0462 | 0.047 | 0.448 | 0.0446 | 0.0357 | 7.75 |
| `us_freeway` | Star-Mesh (L-1) | 54 | 0.0558 | 0.0455 | 0.0461 | 0.0396 | 0.0406 | 0.157 | 0.0415 | 0.0369 | 6.29 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 36.6 | 30.3 | 10.9 | 13.9 | 11.5 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 5.12 | 3.92 | 1.51 | 2.05 | 1.93 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 | 0.552 | 0.246 | 0.169 | 0.274 | 0.231 |  | 0.17 | 0.216 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 1.09 | 0.961 | 0.813 | 0.522 | 0.472 | 8.18 | 0.115 | 0.104 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 149 | 0.144 | 0.0916 | 0.0929 | 0.0894 | 0.0935 | 0.787 | 0.0829 | 0.0861 |  |

## 4. Distance-Only Queries on GeoGraphs (totals_only=True)

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | BMSSP (ms) | CH (ms) | TNR (ms) |
|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.584 | 0.535 | 0.271 | 0.22 | 0.19 | 9.48 | 0.0296 | 0.0235 |
| `marnet` | Star-Mesh (L1) | 2,448 | 0.159 | 0.168 | 0.0876 | 0.0902 | 0.0881 | 2.48 | 0.0241 | 0.0111 |
| `marnet` | Star-Mesh (L-1) | 84 | 0.0191 | 0.0208 | 0.0206 | 0.0184 | 0.0216 | 0.273 | 0.0187 | 0.0131 |
| `us_freeway` | Not Reduced | 14,591 | 0.643 | 0.701 | 0.552 | 0.303 | 0.319 | 14.6 | 0.0169 | 0.00835 |
| `us_freeway` | Star-Mesh (L1) | 259 | 0.0283 | 0.03 | 0.0292 | 0.0192 | 0.0202 | 0.416 | 0.0131 | 0.00857 |
| `us_freeway` | Star-Mesh (L-1) | 54 | 0.0188 | 0.0184 | 0.0228 | 0.0154 | 0.018 | 0.134 | 0.0134 | 0.00968 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 37.0 | 30.4 | 11.2 | 13.3 | 11.2 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L1) | 52,330 | 4.61 | 3.86 | 1.42 | 1.95 | 1.80 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (L-1) | 2,067 | 0.22 | 0.194 | 0.103 | 0.214 | 0.169 |  | 0.104 | 0.118 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L1) | 7,199 | 1.00 | 0.903 | 0.72 | 0.469 | 0.4 | 8.05 | 0.064 | 0.0453 |
| world_highways_and_marnet, Western Europe | Star-Mesh (L-1) | 149 | 0.0538 | 0.0541 | 0.0489 | 0.0489 | 0.0497 | 0.741 | 0.0454 | 0.0388 |

## 5. GridGraph Pathfinding & Obstacles

| Configuration | Nodes | Creation (ms) | Dijkstra (ms) | A* Manhattan (ms) | Buckets (ms) | BiBuckets (ms) |
|---|---|---|---|---|---|---|
| 50x50 Open Grid | 2,500 | 8.32 | 0.164 | 0.156 | 0.0724 | 0.0653 |
| 100x100 Open Grid | 10,000 | 33.4 | 0.648 | 0.632 | 0.259 | 0.256 |
| 200x200 Open Grid | 40,000 | 165 | 2.73 | 2.73 | 1.07 | 0.925 |
| 100x100 L-Barrier & Shape | 10,000 | 26.3 | 0.625 | 0.601 | 0.264 | 0.26 |

## 6. Specialized Features & Operations

| Feature / Operation | Input | Time (ms) |
|---|---|---|
| Distance Matrix (10x10 = 100 points) | us_freeway | 77.8 |
| Cached Shortest Path (Tree Build) | us_freeway | 0.878 |
| Cached Shortest Path (Tree Hit) | us_freeway | 0.0443 |
| Create Metric (one weight per km) | us_freeway | 0.316 |
| Shortest Path by a Metric | us_freeway | 0.472 |
| Visvalingam Line Simplification | 10,000 coordinates | 26.8 |

## 7. Snapping Index against GeoKDTree on world_highways

| Measure | GeoKDTree 1.3.0 | OrderedSnapIndex | OrderedSnapIndex against GeoKDTree |
|---|---|---|---|
| Build (ms) | 295 | 18.5 | ×16 faster |
| Memory added by the build (MiB) | 90 | 8 | ×12 less |
| 1,000 queries per quadrant, Europe (ms) | 17.5 | 2.45 | ×7.1 faster |
| 1,000 queries per quadrant, Antarctic (ms) | 1,052 | 2.61 | ×404 faster |
| 1,000 queries closest node, Europe (ms) | 0.852 | 0.471 | ×1.8 faster |
