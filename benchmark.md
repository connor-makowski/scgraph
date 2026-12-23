# scgraph Benchmark Results

- **Environment**: Python 3.14.5 (Linux x86_64), AMD Ryzen Threadripper 3970X 32-Core Processor
- **Backend**: C++
- **scgraph**: 4.0.0
- **Date**: 2026-12-23
- **Total Suite Execution Time**: 26.41s
- **Protocol**: one run; each value is one reading, or the mean over the pairs of the row (the cached tree hit: over 100 calls), after one untimed call; a query row of snap times 200 queries and reports the time of 1,000. Compare only with runs on the same machine.

## 1. Built-in GeoGraph Loading

| Network | Nodes | Edges | Load (ms) | Index in Load (ms) | First query (ms) | Peak (MiB) | Load with Reduction (ms) |
|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | 10,661 | 25,036 | 1.06 | 0.33 | 0.663 | 48 | 6.30 |
| `north_america_rail` | 9,929 | 28,915 | 0.768 | 0.284 | 0.522 | 65 | 9.12 |
| `marnet` | 11,062 | 34,698 | 0.839 | 0.332 | 0.187 | 68 | 11.4 |
| `us_freeway` | 14,591 | 44,232 | 0.921 | 0.412 | 1.02 | 104 | 10.3 |
| `world_highways_and_marnet` | 572,009 | 1,689,541 | 21.0 | 16.1 | 19.5 | 148 | 149 |

## 2. Graph Preparation

| Network | State | Kept nodes | Kept edges | Node reduction % | Reduce (ms) | Added (MiB) | Peak (MiB) | CH Prep (ms) | TNR Prep (ms) |
|---|---|---|---|---|---|---|---|---|---|
| `oak_ridge_maritime` | Not Reduced | 10,661 | 25,036 | 0.0% |  |  |  | 46.9 | 60.0 |
| `oak_ridge_maritime` | Pass-Through (Full) | 900 | 4,334 | 91.6% | 3.98 | -6 | 45 | 27.5 | 30.8 |
| `oak_ridge_maritime` | Star-Triangle (Full) | 621 | 3,670 | 94.2% | 3.98 | 0 | 45 | 22.9 | 25.3 |
| `oak_ridge_maritime` | Star-Mesh (Full) | 404 | 3,110 | 96.2% | 5.56 | 0 | 46 | 19.4 | 21.1 |
| `oak_ridge_maritime` | Star-Mesh, 2 Levels (Full) | 35 |  | 99.7% | 8.79 | 0 | 46 | 0.179 | 0.369 |
| `oak_ridge_maritime` | Star-Mesh, Automatic Levels (Full) | 85 |  | 99.2% | 9.27 | 0 | 46 | 1.53 | 2.42 |
| `north_america_rail` | Not Reduced | 9,929 | 28,915 | 0.0% |  |  |  | 78.4 | 94.6 |
| `north_america_rail` | Pass-Through (Full) | 4,687 | 14,552 | 52.8% | 4.25 | -10 | 45 | 59.0 | 66.0 |
| `north_america_rail` | Star-Triangle (Full) | 1,997 | 9,094 | 79.9% | 4.76 | 0 | 46 | 51.1 | 55.8 |
| `north_america_rail` | Star-Mesh (Full) | 768 | 5,620 | 92.3% | 8.26 | 0 | 47 | 40.0 | 43.0 |
| `north_america_rail` | Star-Mesh, 2 Levels (Full) | 55 |  | 99.4% | 19.1 | 0 | 47 | 1.40 | 1.72 |
| `north_america_rail` | Star-Mesh, Automatic Levels (Full) | 138 |  | 98.6% | 16.5 | 0 | 47 | 9.30 | 10.4 |
| `marnet` | Not Reduced | 11,062 | 34,698 | 0.0% |  |  |  | 237 | 261 |
| `marnet` | Pass-Through (Full) | 5,551 | 23,202 | 49.8% | 4.59 | -11 | 46 | 209 | 215 |
| `marnet` | Star-Triangle (Full) | 4,883 | 21,720 | 55.9% | 4.44 | 0 | 46 | 195 | 201 |
| `marnet` | Star-Mesh (Full) | 2,448 | 16,820 | 77.9% | 10.1 | 0 | 47 | 154 | 158 |
| `marnet` | Star-Mesh, 2 Levels (Full) | 140 |  | 98.7% | 37.9 | 0 | 49 | 7.95 | 9.57 |
| `marnet` | Star-Mesh, Automatic Levels (Full) | 84 |  | 99.2% | 42.0 | 0 | 49 | 3.43 | 4.33 |
| `us_freeway` | Not Reduced | 14,591 | 44,232 | 0.0% |  |  |  | 42.4 | 51.4 |
| `us_freeway` | Pass-Through (Full) | 1,464 | 4,790 | 90.0% | 3.83 | 0 | 46 | 16.3 | 19.5 |
| `us_freeway` | Star-Triangle (Full) | 869 | 4,062 | 94.0% | 5.05 | 0 | 47 | 13.0 | 16.3 |
| `us_freeway` | Star-Mesh (Full) | 259 | 2,036 | 98.2% | 9.52 | 0 | 48 | 7.04 | 8.10 |
| `us_freeway` | Star-Mesh, 2 Levels (Full) | 3 |  | 100.0% | 10.0 | 0 | 48 | 6.74 | 8.52 |
| `us_freeway` | Star-Mesh, Automatic Levels (Full) | 54 |  | 99.6% | 9.39 | 0 | 47 | 0.721 | 1.12 |
| `world_highways_and_marnet` | Pass-Through (Full) | 377,115 | 1,262,790 | 34.1% | 161 | 73 | 179 |  |  |
| `world_highways_and_marnet` | Star-Triangle (Full) | 151,770 | 687,790 | 73.5% | 119 | 16 | 163 |  |  |
| `world_highways_and_marnet` | Star-Mesh (Full) | 52,330 | 400,058 | 90.9% | 132 | 1 | 154 |  |  |
| `world_highways_and_marnet` | Star-Mesh, 2 Levels (Full) | 4,920 |  | 99.1% | 1,065 | 28 | 229 |  |  |
| `world_highways_and_marnet` | Star-Mesh, Automatic Levels (Full) | 2,067 |  | 99.6% | 1,412 | 2 | 219 | 787 | 791 |
| 50x50 Open Grid | Not Reduced |  |  |  |  |  |  | 2.63 | 9.69 |
| world_highways_and_marnet, Western Europe | Star-Mesh (Full) | 7,199 | 57,824 | 93.5% | 90.1 | 0 |  | 671 | 681 |
| world_highways_and_marnet, Western Europe | Star-Mesh, 2 Levels (Full) | 553 |  | 99.5% | 222 | 1 |  |  |  |
| world_highways_and_marnet, Western Europe | Star-Mesh, Automatic Levels (Full) | 149 |  | 99.9% | 254 | 0 |  | 16.5 | 17.9 |

## 3. Shortest Path Queries on GeoGraphs

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | CH (ms) | TNR (ms) | BMSSP (ms) | Pareto Paths (ms) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.635 | 0.529 | 0.283 | 0.245 | 0.214 | 0.0457 | 0.037 | 14.4 |  |
| `marnet` | Pass-Through (Full) | 5,551 | 0.342 | 0.305 | 0.17 | 0.141 | 0.125 | 0.0539 | 0.0388 | 8.99 |  |
| `marnet` | Star-Triangle (Full) | 4,883 | 0.302 | 0.278 | 0.154 | 0.134 | 0.115 | 0.0514 | 0.0363 | 7.92 |  |
| `marnet` | Star-Mesh (Full) | 2,448 | 0.192 | 0.198 | 0.108 | 0.114 | 0.0903 | 0.0479 | 0.0366 | 5.92 |  |
| `marnet` | Star-Mesh, 2 Levels (Full) | 140 | 0.0456 | 0.0419 | 0.0365 | 0.0341 | 0.0309 | 0.0312 | 0.0269 | 1.10 |  |
| `marnet` | Star-Mesh, Automatic Levels (Full) | 84 | 0.0451 | 0.0376 | 0.0365 | 0.0321 | 0.0305 | 0.0364 | 0.0282 | 0.855 |  |
| `us_freeway` | Not Reduced | 14,591 | 0.684 | 0.734 | 0.605 | 0.341 | 0.365 | 0.0545 | 0.0548 | 21.4 | 8.38 |
| `us_freeway` | Pass-Through (Full) | 1,464 | 0.14 | 0.136 | 0.127 | 0.0809 | 0.0859 | 0.0478 | 0.0458 | 3.74 | 7.45 |
| `us_freeway` | Star-Triangle (Full) | 869 | 0.116 | 0.111 | 0.0992 | 0.0695 | 0.0705 | 0.0457 | 0.0397 | 2.57 | 7.19 |
| `us_freeway` | Star-Mesh (Full) | 259 | 0.0712 | 0.0604 | 0.0589 | 0.0495 | 0.0489 | 0.0428 | 0.0406 | 0.935 | 7.21 |
| `us_freeway` | Star-Mesh, 2 Levels (Full) | 3 | 0.0748 | 0.0632 | 0.0631 | 0.0616 | 0.0572 | 0.0449 | 0.0396 | 0.385 | 7.07 |
| `us_freeway` | Star-Mesh, Automatic Levels (Full) | 54 | 0.0587 | 0.0452 | 0.0481 | 0.042 | 0.0417 | 0.0431 | 0.0402 | 0.364 | 7.25 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 37.6 | 31.5 | 11.2 | 13.8 | 11.8 |  |  |  |  |
| `world_highways_and_marnet` | Pass-Through (Full) | 377,115 | 26.1 | 21.5 | 8.75 | 9.89 | 8.47 |  |  |  |  |
| `world_highways_and_marnet` | Star-Triangle (Full) | 151,770 | 12.2 | 9.91 | 3.82 | 4.27 | 3.57 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (Full) | 52,330 | 5.22 | 4.13 | 1.54 | 1.98 | 1.67 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh, 2 Levels (Full) | 4,920 | 1.06 | 0.611 | 0.274 | 0.387 | 0.339 |  |  |  |  |
| `world_highways_and_marnet` | Star-Mesh, Automatic Levels (Full) | 2,067 | 0.559 | 0.247 | 0.172 | 0.234 | 0.189 | 0.17 | 0.17 |  |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (Full) | 7,199 | 1.13 | 0.983 | 0.822 | 0.484 | 0.425 | 0.102 | 0.0776 | 22.4 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh, 2 Levels (Full) | 553 | 0.229 | 0.171 | 0.15 | 0.121 | 0.123 |  |  | 5.03 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh, Automatic Levels (Full) | 149 | 0.159 | 0.103 | 0.101 | 0.0896 | 0.0911 | 0.0939 | 0.0828 | 2.33 |  |

## 4. Distance-Only Queries on GeoGraphs (weight_only=True)

| Graph | State | Kept nodes | Dijkstra (ms) | BiDijkstra (ms) | A* Haversine (ms) | Buckets (ms) | BiBuckets (ms) | CH (ms) | TNR (ms) | BMSSP (ms) |
|---|---|---|---|---|---|---|---|---|---|---|
| `marnet` | Not Reduced | 11,062 | 0.604 | 0.533 | 0.269 | 0.214 | 0.191 | 0.0357 | 0.011 | 14.3 |
| `marnet` | Pass-Through (Full) | 5,551 | 0.309 | 0.3 | 0.153 | 0.124 | 0.116 | 0.0397 | 0.0134 | 8.88 |
| `marnet` | Star-Triangle (Full) | 4,883 | 0.265 | 0.274 | 0.138 | 0.121 | 0.108 | 0.039 | 0.0132 | 7.85 |
| `marnet` | Star-Mesh (Full) | 2,448 | 0.164 | 0.176 | 0.0917 | 0.0835 | 0.0767 | 0.0309 | 0.0151 | 4.79 |
| `marnet` | Star-Mesh, 2 Levels (Full) | 140 | 0.022 | 0.0248 | 0.0237 | 0.0186 | 0.0191 | 0.0201 | 0.0149 | 0.83 |
| `marnet` | Star-Mesh, Automatic Levels (Full) | 84 | 0.0208 | 0.0226 | 0.023 | 0.0191 | 0.0201 | 0.0204 | 0.0206 | 0.729 |
| `us_freeway` | Not Reduced | 14,591 | 0.642 | 0.739 | 0.585 | 0.321 | 0.34 | 0.0196 | 0.0103 | 21.2 |
| `us_freeway` | Pass-Through (Full) | 1,464 | 0.0948 | 0.105 | 0.0915 | 0.0496 | 0.0507 | 0.0166 | 0.0111 | 3.63 |
| `us_freeway` | Star-Triangle (Full) | 869 | 0.0753 | 0.0763 | 0.0702 | 0.0393 | 0.0407 | 0.017 | 0.0116 | 2.48 |
| `us_freeway` | Star-Mesh (Full) | 259 | 0.0306 | 0.0339 | 0.0294 | 0.0205 | 0.0215 | 0.0149 | 0.0103 | 0.892 |
| `us_freeway` | Star-Mesh, 2 Levels (Full) | 3 | 0.034 | 0.0287 | 0.0315 | 0.0283 | 0.0276 | 0.0146 | 0.0101 | 0.343 |
| `us_freeway` | Star-Mesh, Automatic Levels (Full) | 54 | 0.0154 | 0.0161 | 0.0186 | 0.0137 | 0.0176 | 0.014 | 0.0117 | 0.314 |
| `world_highways_and_marnet` | Not Reduced | 572,009 | 36.6 | 31.1 | 11.2 | 13.2 | 11.3 |  |  |  |
| `world_highways_and_marnet` | Pass-Through (Full) | 377,115 | 25.9 | 21.8 | 8.36 | 10.0 | 8.19 |  |  |  |
| `world_highways_and_marnet` | Star-Triangle (Full) | 151,770 | 11.6 | 9.73 | 3.66 | 4.00 | 3.47 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh (Full) | 52,330 | 4.57 | 4.00 | 1.44 | 1.92 | 1.55 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh, 2 Levels (Full) | 4,920 | 0.624 | 0.539 | 0.217 | 0.33 | 0.278 |  |  |  |
| `world_highways_and_marnet` | Star-Mesh, Automatic Levels (Full) | 2,067 | 0.239 | 0.182 | 0.107 | 0.172 | 0.131 | 0.103 | 0.0836 |  |
| world_highways_and_marnet, Western Europe | Star-Mesh (Full) | 7,199 | 1.02 | 0.936 | 0.755 | 0.423 | 0.354 | 0.0559 | 0.0147 | 23.4 |
| world_highways_and_marnet, Western Europe | Star-Mesh, 2 Levels (Full) | 553 | 0.147 | 0.155 | 0.137 | 0.0801 | 0.0783 |  |  | 4.51 |
| world_highways_and_marnet, Western Europe | Star-Mesh, Automatic Levels (Full) | 149 | 0.0577 | 0.0529 | 0.0508 | 0.0418 | 0.041 | 0.0434 | 0.0344 | 2.72 |

## 5. GridGraph Pathfinding & Obstacles

| Configuration | Nodes | Creation (ms) | Dijkstra (ms) | A* Manhattan (ms) | Buckets (ms) | BiBuckets (ms) |
|---|---|---|---|---|---|---|
| 50x50 Open Grid | 2,500 | 7.40 | 0.163 | 0.153 | 0.0673 | 0.0632 |
| 100x100 Open Grid | 10,000 | 32.7 | 0.61 | 0.61 | 0.261 | 0.234 |
| 200x200 Open Grid | 40,000 | 164 | 2.81 | 2.91 | 1.06 | 0.955 |
| 100x100 L-Barrier & Shape | 10,000 | 27.7 | 0.619 | 0.598 | 0.248 | 0.267 |

## 6. Specialized Features & Operations

| Feature / Operation | Input | Time (ms) |
|---|---|---|
| Weight Matrix (10x10 = 100 points) | us_freeway | 5.68 |
| Cached Shortest Path (Tree Build) | us_freeway | 0.886 |
| Cached Shortest Path (Tree Hit) | us_freeway | 0.0447 |
| Create Metric (one weight per km) | us_freeway | 0.386 |
| Shortest Path by a Metric | us_freeway | 0.512 |
| Visvalingam Line Simplification | 10,000 coordinates | 27.7 |
| Weight Matrix (10x10 = 100 points, Automatic Levels) | world_highways_and_marnet, Western Europe | 6.94 |
| Cached Shortest Path (Tree Build, Automatic Levels) | world_highways_and_marnet, Western Europe | 1.65 |
| Cached Shortest Path (Tree Hit, Automatic Levels) | world_highways_and_marnet, Western Europe | 0.0545 |
| Cached Shortest Path of Graph (Tree Hit, Weight Only, Automatic Levels) | world_highways_and_marnet, Western Europe | 0.000956 |
| Weight Matrix in Another Metric (10x10 = 100 points, Automatic Levels) | world_highways_and_marnet, Western Europe | 470 |

## 7. Snapping Index against GeoKDTree on world_highways

| Measure | GeoKDTree 1.3.0 | OrderedSnapIndex | OrderedSnapIndex against GeoKDTree |
|---|---|---|---|
| Build (ms) | 304 | 18.7 | ×16 faster |
| Memory added by the build (MiB) | 90 | 8 | ×12 less |
| 1,000 queries per quadrant, Europe (ms) | 24.7 | 2.45 | ×10 faster |
| 1,000 queries per quadrant, Antarctic (ms) | 1,126 | 2.67 | ×422 faster |
| 1,000 queries closest node, Europe (ms) | 0.768 | 0.482 | ×1.6 faster |
