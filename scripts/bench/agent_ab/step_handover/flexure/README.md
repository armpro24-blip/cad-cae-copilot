# Where should a compressor suspension flexure gain stock?

**Keep R22 on hold.** Fixed guards closed the coverage gap. Both shoulders still exceed the integration-point drift limit.

## Do the R22 high-stress regions move?

The broad regions stabilize as the mesh refines. The peak jumps are consistent with near ties. **The hottest core remains mesh sensitive.** On the densest sampling grid, each shoulder retained at least 99.24% of its peak stress at every other mesh’s winning grid location. The +x peak moved 0.818 mm from seed to final while the centroid above 130 MPa moved 0.058 mm.

For each fixed stress cutoff, overlap is the volume common to both meshes divided by their union. The columns give +x / −x. Mesh targets are 2.65, 1.113 and 0.6625 mm.

| Cutoff (MPa) | Seed to middle overlap | Middle to final overlap | Middle to final centroid shift (mm) | Final volume (mm³) |
| ---: | ---: | ---: | ---: | ---: |
| 123 | 91.5% / 90.7% | 96.5% / 96.7% | 0.004 / 0.005 | 17.428 / 17.410 |
| 130 | 83.7% / 84.5% | 94.1% / 93.5% | 0.004 / 0.014 | 5.248 / 5.254 |
| 135 | 54.5% / 56.2% | 84.2% / 81.3% | 0.028 / 0.057 | 0.727 / 0.736 |

[Region replay](regions.py) evaluates von Mises stress from the curved quadratic displacement gradient at fixed cell centers. Each shoulder spans z = 19–28 mm, the full 4 mm thickness and 1.6 mm horizontally inward from the exact profile. This change of coordinates preserves volume. Both boxes together contain all 116, 768 and 2,908 eligible competitors. Every grid point had element support. The outermost samples along the artificial cuts stayed below 119 MPa. At competing integration points, recovered tensor components differed from solver prints by at most 0.073 MPa.

The cutoffs probe roughly 90%, 95% and 99% of the 137 MPa surface peak. Starting at 0.1 × 0.25 × 0.25 mm in depth, y and z, we halved each spacing twice (9,216, 73,728 and 589,824 points per shoulder). Across all mesh pairs at 135 MPa, the largest overlap change fell from 5.99 to 2.03 percentage points. The last halving changed volumes by up to 1.46% relative to the densest estimate. At 123 and 130 MPa the last changes stayed below 0.29 points and 0.20%. These differences measure sampling sensitivity. They do not bound field error. Peak positions are particularly sensitive: the +x seed-to-final jump was 0.281 mm on the middle sampling grid.

In [controls](test_regions.py) with the same 4 mm peak jump, translation gave zero overlap, 4 mm centroid motion and 60% reciprocal peak retention. Switching between near ties gave full overlap, zero centroid motion and 99% retention. Sparse probes outside the translating region saw no change. The original integration-point drift gate still fails.

Run `python /path/to/flexure/regions.py` beside the guarded R22 result, INP, DAT and FRD files with the surface verification environment. JSON rows compare zero-based mesh levels. The winner stress array indexes evaluation mesh, source mesh and shoulder. Run `python -m pytest -q /path/to/flexure` for controls. Replay used no new solves.

## R22 with fixed guards

The planner first covers seed points at or above 90% of peak. For points within one drift limit of the core boundary, it uses spare balls to extend coverage. Starting with the least margin, it offsets a new center one drift limit from the nearest original center toward the exposed point. It skips points already protected and guards that would touch another site. The 16-ball and four-site caps still apply. All centers stay fixed for both refinements. Older competing recipes require a fresh trial.

The [tensor audit](audit.py) reproduced the earlier miss. That point lies 4.039 mm from its seed center and 3.378 mm from a new guard, inside the unchanged 3.975 mm radius. A new three-solve trial reproduced the seed stress print byte for byte. Across five balls on +x and three on −x, the median longest edge fell at least 40% per refinement. The audit checked fixed centers, disjoint sample ownership and every eligible integration point.

| Target (mm) | Missed / competing | +x / −x peak (MPa) | Loaded-face bound (mm) |
| ---: | ---: | ---: | ---: |
| 2.65 | 0 / 116 | 132.72 / 132.52 | 0.218359 |
| 1.113 | 0 / 768 | 135.21 / 134.91 | 0.218358 |
| 0.6625 | 0 / 2,908 | 135.74 / 135.92 | 0.218360 |

The 150 MPa and 0.4 mm checks passed on every mesh. The global stress span was 2.35% against 5% allowed. The displacement span stayed below 0.001% against 1% allowed. Recovered surface peaks on the finest mesh were 137.37 and 137.52 MPa.

The 22.05 mm global jump reflects a switch from +x to −x. Within the shoulders, peak drift reached 1.055 and 0.687 mm against 0.6625 mm allowed. All three over-limit paths retained at least 99.23% of each mesh's site peak at every probe. All 38 fixed locations had support and stress spans below 0.85%. Ten per side stayed near peak. This supports hopping between near ties. The moving-load control instead showed reciprocal losses. The drift gate remains failed, so local convergence is unresolved.

## Earlier R22 transition after the R13 surface check

Increasing the shoulder radius from 13 to 22 mm spreads the 5 mm change in half-width over 13.96 mm instead of 10.25 mm. Both arcs start at z = 12 mm and meet the 22 mm web tangentially. Screening with two brick layers through half the thickness reduced the estimated peak on each shoulder from 149.71 to 136.97 MPa. This warranted fresh tetrahedral meshes and three finer brick solves.

The reimported STEP is one valid 32 × 4 × 140 mm solid by bounding box. Mass rose from 34.211 to 34.353 g at 2,700 kg/m³. All three verified Al6061-T6 decks held the 128 mm² base fixed and applied 9,600 N uniformly in +Z over the 80 mm² end. Reaction imbalance stayed below 0.000007 N.

| C3D10 target (mm) | Elements | Loaded-face displacement bound (mm) | Peak integration stress at z ≥ 8 mm (MPa) | +x surface (MPa) | −x surface (MPa) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2.65 | 3,782 | 0.218359 | 132.72 | 137.45 | 137.52 |
| 1.113 | 5,428 | 0.218359 | 134.85 | 137.77 | 137.65 |
| 0.6625 | 10,630 | 0.218360 | 135.99 | 137.52 | 137.50 |

Compared with R13, the final displacement bound fell from 0.219291 mm and the integration peak from 147.76 MPa. All measured values clear the 0.4 mm and 150 MPa limits. The displacement and stress spans divided by final values were below 0.001% and 2.41%, within the 1% and 5% thresholds.

The raw tensor audit found 0/116, 0/769 and 1/2,926 competitors outside the fixed cores. The missed point reached 123.22 MPa near (−11.68, 1.90, 20.22) mm. This blocked the trial, so the spans are diagnostic only. The leading integration point switched shoulders and moved 22.05 mm. Even separately, +x and −x peaks moved 2.00 and 1.79 mm against 0.6625 mm allowed. Recheck coverage and localization on both shoulders before release, along with clearance and compliance.

Surface peaks moved 0.98 and 0.36 mm. Recovered integration-point components differed from solver prints by at most 0.052 MPa in shoulder-face elements and 6.43 MPa overall on the seed near z = 89.4 mm. The independent C3D20R half models balanced 4,800 N each. With 3, 5 and 7 layers, both surface peaks reached 137.150, 137.314 and 137.263 MPa. The finest brick estimate fell from 150.306 MPa on R13. Its agreement within 0.26 MPa of both tetrahedral estimates supports the improvement without bounding discretization error.

Using the environment below, run `run.py --r22`, `audit.py` and `surface.py --r22` in one empty scratch directory. The last command reports the trial status alongside the diagnostic. Run `bricks.py --radius 22` in another empty directory.

## R13 baseline

**Hold release of the [R13 taper](tapered.step).** It meets the integration-point and displacement limits on all three meshes with less stock than the [first revision](edited.step). Peak locations still move too far, and an independent surface check puts both shoulders just above 150 MPa.

## Adaptive comparison

Both [revisions](redesign.py) preserve the end faces, 4 mm thickness, material, support, load and [limits](brief.md). The first replaced the 12 mm waist with a 25 mm web and 5 mm shoulder radii, adding 16.6% mass. Its coarse stress passed but both shoulders exceeded 150 MPa under refinement. The second uses a 13 mm radius to spread the transition, shortens the full-width base to 12 mm and tapers a 22 mm web to the 20 mm end. Mass rises 8.7% over the original. Check clearance and suspension compliance before adopting the stiffer profile.

| Design | Mass (g) | Peak MPa at 2.65, 1.113, 0.6625 mm targets | Final loaded-face displacement bound (mm) | Peak span / final | Peak drift (mm) |
| --- | ---: | --- | ---: | ---: | ---: |
| Original | 31.476 | 236.91 → 311.33 → 371.54 | 0.254310 | 36.24% | 66.43 |
| First (R5) | 36.708 | 145.46 → 152.35 → 156.28 | 0.205589 | 6.92% | 2.55 |
| Tapered (R13) | 34.211 | 143.43 → 146.72 → 147.76 | 0.219291 | 2.93% | 21.89 |

All displacement bounds stayed stable below 0.4 mm. Only R13 met the 5% stress-span gate. Its two shoulder peaks reached 147.58 and 147.76 MPa. Even tracking each separately, drift reached 1.04 and 2.19 mm against 0.6625 mm allowed. Both trends remain inconclusive.

The original maximum moved from waist to shoulder. Automation flagged the positive-x sharp shoulder as a suspected singularity and left the other three sites inconclusive because of drift. The two waist means stayed above 189 MPa. The final waist-band maximum fell from 242.81 to 107.33 MPa on R5 and 111.57 MPa on R13.

The competing recipe places a ball on the strongest uncovered seed sample until it covers all points at or above 90% of peak or uses 16 balls. Touching balls form one region. Up to four disjoint regions stay fixed for the two local meshes. Overlaps count once in each volume-weighted mean. Every ball must refine, and every mesh must cover all competitors. The original used seven balls and each revision two. Raw tensor checks reproduced all regional maxima and found zero missed competitors.

The [recorded studies](adaptive.json) used 151,596, 106,467 and 99,795 cumulative free degrees of freedom in 19.39, 13.98 and 12.99 seconds respectively. Two preliminary attempts brought the total to eleven. One launcher returned code 16 without results. The other seed stopped before the next solve when the far count dropped 11.4%. Disabling boundary size propagation on all three competing meshes kept the far counts within 2% of each seed. The 10% gate stayed fixed. Earlier saved competing recipes require a fresh trial.

## Why did the R13 peak move?

The [replay of three saved fields](localization.json) shows a rank switch. The positive-x shoulder led by 1.017 MPa on the seed. The negative-x shoulder then led by 0.405 and 0.176 MPa. This explains the 21.89 mm global jump. An exact tie has no unique winner.

Within each shoulder, the diagnostic compares every pair of meshes. When the sampled peaks differ by more than the 0.6625 mm drift limit, it probes both endpoints and the straight line between them at equal intervals no longer than that limit. At each probe it takes the highest stress within one drift limit on each mesh and divides by that mesh's shoulder peak.

Four of six comparisons exceeded the drift limit. All four retained at least 95.44% at every probe on both meshes, consistent with sampling a broad near-tie. The diagnostic uses the existing 5% stress band. A localization shift requires each mesh to fall below 95% at the other peak. Missing samples and mixed patterns remain unresolved. A moving normal line load in the Flamant half-plane solution produced reciprocal losses in all three pairs.

Those probes can overlap and select different integration points on each mesh. The next check holds the physical locations fixed.

## Does stress change at fixed shoulder locations?

The [fixed profiles](fixed_profiles.json) support a broad near-tie. All 30 seed locations had support on both refined meshes. The largest three-mesh stress range divided by the final value was 1.57% on the positive-x shoulder and 1.63% on the negative-x shoulder. Six of 15 locations on the first shoulder and four of 15 on the second stayed within 5% of their own shoulder peak on every mesh. On each shoulder these locations spanned 3.45 mm of the 4 mm thickness.

The recipe selects seed integration points within 5% of each site's maximum, strongest first, skipping points within the drift limit of a previous selection. On each refined mesh it uses an exact match or linearly interpolates von Mises stress inside a local Delaunay tetrahedron of same-site samples within one target mesh size. Missing support stays unresolved. The moving-load control was unstable at the original peak, where stress fell to 1/17 of the moving maximum.

These interior samples do not bound the surface stress. To replay both diagnostics, run `audit.py` beside the saved result.json and three DAT files. Checking the probe ratios and recomputing interpolation weights by direct linear solves took 1.33 seconds including startup, with no additional CalculiX calls.

## What happens at the R13 free surfaces?

The [surface check](surface.json) differentiates the solved quadratic displacement field on each shoulder face using scikit-fem 11.0.0. It applies the deck's linear elastic law to the symmetric gradient and computes von Mises stress at 45 points per face, including edges and vertices. Each element contributes its own value at shared points. The recovery uses neither integration-point stress interpolation nor nodal stress averaging.

| Target (mm) | Highest integration-point stress (MPa) | +x surface peak (MPa) | −x surface peak (MPa) |
| --- | ---: | ---: | ---: |
| 2.65 | 143.43 | 151.31 | 150.53 |
| 1.113 | 146.72 | 151.42 | 150.86 |
| 0.6625 | 147.76 | 150.92 | 150.77 |

Both surface peaks moved up to 1.09 mm across meshes. At the final +x peak, six adjacent faces gave 149.48–150.92 MPa at the same vertex. At the −x peak all six gave 150.51–150.77 MPa. Traction magnitudes at the two maxima were 0.89 and 0.18 MPa on nominally traction-free faces. These discrepancies indicate discretization sensitivity. They are not error bounds. The measured exceedances warrant checking both shoulders on an independently refined mesh before release. The original 150 MPa test still applies to integration points, and the drift hold remains.

Analytic pure bending and uniform tension on curved elements checked the recovery. Across all three meshes, the largest component discrepancy against CalculiX at integration points in shoulder-face elements was 0.0471 MPa or less. The whole-model maximum was 2.37 MPa on the seed at z = 96.56 mm, away from the shoulders. The check uses rounded displacement output.

The earlier archive lacked displacements. Three serial solves reproduced the archived stress prints byte for byte in 13.11 seconds of level time. Surface analysis took 1.84 seconds including startup.

## Does an independent mesh confirm the surface exceedance?

Both shoulders again exceed 150 MPa. The [brick check](bricks.py) rebuilds the R13 profile from its dimensions, models both sides and uses symmetry at mid-thickness. The bonded base and 120 MPa tensile traction give a measured axial reaction of −4,800 N on the half model at every level. CalculiX 2.23 solves the same elastic law with structured quadratic bricks (C3D20R).

For each shoulder face, trilinear extrapolation from eight integration points gives six stress components at each corner. The von Mises norm of this bilinear face field reaches its maximum at a corner by convexity along each coordinate. Adjacent elements retain separate traces.

| Bricks | Through half thickness | Outer shoulder layer IP peak, both sides (MPa) | +x surface (MPa) | −x surface (MPa) | Traction magnitude at either peak (MPa) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2,160 | 3 | 145.878 | 150.032 | 150.032 | 0.295 |
| 5,440 | 5 | 147.631 | 150.236 | 150.236 | 0.114 |
| 9,450 | 7 | 148.404 | 150.306 | 150.306 | 0.061 |

Near the peak, thickness spacing fell from 0.667 to 0.286 mm and axial spacing from 0.583 to 0.250 mm. All grids share the winning location at y = 0, z = 20.498 mm. The mirrored meshes explain the matching sides. At each peak the lower adjacent trace rose from 149.993 to 150.304 MPa.

The last peak change fell to 0.070 MPa from 0.204 MPa. This supports a small exceedance, but the finest tetrahedral and brick estimates differ by 0.46–0.61 MPa, more than the brick margin. Neither the increments nor the traction residuals bound the true error. Keep release on hold. The original integration-point screen and drift requirement remain unchanged.

To reproduce the three solves, run `python /path/to/flexure/bricks.py` from empty scratch with NumPy and `ccx` on PATH. Run `python -m pytest -q /path/to/flexure/test_bricks.py` for the extrapolation controls.

## Earlier blind assessment

A fresh reviewer recommended widening the waist and blending the shoulders from the [brief](brief.md), [STEP](spring.step) and [first workflow result](blind.json) after automated refinement stopped.

## Independent reference

The [answer key](key.txt) was frozen before solving (SHA-256 `62aa989e550b41a6dce769f4a295e980261e2e63f4d19b83a5eebe66a51a5233`). It stayed outside the review directory until the first verdict was recorded.

At z = 85 mm the 12 by 4 mm section carries 9,600 N, so the mean axial stress is 200 MPa. Under plane stress, completing the square gives $\sigma_{\rm VM}^2=(\sigma_x-\sigma_z/2)^2+3\sigma_z^2/4+3\tau_{xz}^2$. Some point must therefore reach at least 173.2 MPa. This membrane lower bound exceeds the 150 MPa limit wherever the width stays below 13.856 mm, including z = 79.3 to 90.7 mm.

At $x=\pm 10$ mm and $z=20$ mm, each free shoulder has a $270^\circ$ material angle. In the [Williams elastic wedge solution](https://authors.library.caltech.edu/records/2zph7-ee089), the opening mode satisfies $\sin(3\pi\lambda/2)=\lambda$, giving $\lambda\approx 0.54448$ and stress proportional to $r^{-0.45552}$. Axial tension opens the corner. This ideal sharp-edge singularity does not determine the stress at a manufactured radius. The adjoining stem carries 120 MPa nominally.

## What the reviewer and software found

The reviewer independently computed 200 and 120 MPa, distinguished the two features and treated singularity as possible. The reviewer did not derive the exponent or locate the missed samples. The software returned four seed sites and **no trend diagnoses**. The verified deck balanced the load within 0.000006 N. The reviewer flagged the missing mesh revision and parsed support and load fallbacks recorded in the warnings.

| Paired sites | Peaks (MPa) | Volume-weighted means (MPa) |
| --- | --- | --- |
| Waist | 237.50 / 236.81 | 201.48 / 200.78 |
| Shoulders | 231.62 / 225.41 | 109.24 / 107.83 |

The original coverage error gave no location. The revised diagnostic located 11 of 129 competing samples outside the four balls, all at z = 80.54 to 89.46 mm. The largest missed stress was 224.08 MPa at (−6.06, 1.72, 88.33) mm. Each waist side spanned 8.32 mm axially among samples at or above 90% of peak, exceeding the 7.95 mm ball diameter. Recentring failed and was discarded.

## Separate uniform comparison after the verdict

The highest stress switched from the waist to a shoulder. The shoulder peak rose 21.8% while the waist peak rose 1.0%. The whole loaded-face displacement bound stayed below 0.4 mm (0.254234 and 0.254283 mm). Two meshes cannot establish convergence.

Recomputing von Mises stress from the printed tensors gave these counts above 150 MPa and band maxima. Counts describe integration points, not volume fractions.

| Band (z in mm) | 2.65 mm seed | 1.5 mm uniform |
| --- | --- | --- |
| Waist 79.3–90.7 | 727/727, 237.50 MPa | 3391/3391, 239.87 MPa |
| Stem 30–60 | 0/2951, 122.76 MPa | 0/15018, 122.80 MPa |
| Shoulder 16–24 | 68/1825, 231.62 MPa | 157/5465, 282.22 MPa |

## Reproduce

From an empty temporary directory with the backend Python environment, CadQuery, Gmsh 4.15.2 and CalculiX configured, run:

```
python /path/to/flexure/run.py
python /path/to/flexure/audit.py
```

For the R13 baseline use `run.py --tapered` instead, or `run.py --edited` for the first revision. Use a separate empty directory for each run and audit. Each run allows up to three solver attempts and saves result.json plus the raw stress prints. To regenerate both revisions, run redesign.py separately in empty scratch. For a fresh blind assessment supply only the brief, original STEP and blind.json, which omits the preview token and temporary paths.

For the surface check use the backend verification extra. After `run.py --tapered`, run `python /path/to/flexure/surface.py` in the same directory with the retained INP, FRD and DAT files. Run `python -m pytest -q /path/to/flexure/test_surface.py` for the analytic controls.

The earlier blind study used the pre-adaptive workflow at 8dc31f8. A 3.5 mm mesh failed the thickness gate before solving (0.30 s). At 2.65 mm the initial trial, discarded recentering trial and diagnostic rerun each used one solve with 4,294 C3D10 elements and 26,025 free degrees of freedom. Their level times were 3.84, 3.48 and 3.38 s respectively. The fourth solve used 18,775 elements on the uniform mesh (`run.py --uniform`).
