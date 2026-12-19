# Can a lighter pedestal stay within a displacement budget?

The [tapered pedestal](design.step) saves 21.1% of the [stock](stock.step) mass. Peak displacement rose 17.6% under the specified lateral force, below the 25% increase allowed in this synthetic trial.

| Part | Mass (g) | Peak displacement (mm) | Quadratic tetrahedra |
|---|---:|---:|---:|
| [Stock](stock.json) | 415.29 | 0.037213 | 29,478 |
| [Tapered](design_result.json) | 327.62 | 0.043758 | 33,969 |

## Design brief

Remove material from a solid aluminium post of radius 20 mm on a circular foot of radius 36 mm. Keep the entire foot (z = 0 to 10 mm) and top disk (z = 92 to 100 mm). Require a single solid with no enclosed voids and nominal walls and ligaments of at least 3 mm. Fully fix the underside and distribute 1,000 N in +X uniformly across the top disk. Minimize mass while keeping peak displacement within 125% of the original.

## Choosing the cuts

The design agent worked independently of the stock solve. It cut flats on opposite Y sides to preserve material far from the Y bending axis. The section stays wider near the foot where the bending moment is higher. The gap between flats narrows from 30 to 16 mm.

A beam estimate including shear predicted displacement increases of 20.9% for a constant 24 mm width, 14.9% for a 32 to 16 mm taper and 17.9% for the chosen 30 to 16 mm taper. The agent chose the lightest of these below its 20% screening target. The estimate omitted foot compliance and underestimated both absolute displacements. The relative change agreed within 0.4 percentage points in this case.

## Reproduce the geometry

With build123d 0.10.0, use unused output paths:

```sh
python build_stock.py original.step
python build_stock.py --protected interfaces.step
python build_design.py tapered.step
python ../redesign/check_removal.py original.step tapered.step interfaces.step
```

The check found no added volume or missing protected material. It does not measure minimum wall thickness.

## Reproduce the analysis

Use Copilot cae.analyze_step separately on each STEP with the material in [stock.json](stock.json), linear statics, a 3 mm target, bottom restraint and load at **outermost +Z** directed along +X. Verify z = 100 mm before solving. The [first design request](design.json) stopped before meshing because the largest upward face belongs to the foot. The [completed run](design_result.json) used explicit faces from that import via cae.setup_static and cae.run_simulation_pipeline. Resolve face IDs again on a fresh import.

Both decks fixed all 2,273 underside nodes. The applied forces matched uniform traction on 346 quadratic top triangles and totaled 1,000 N. Each part used one CalculiX 2.23 solve. Both meshes had two poor tetrahedra and no inverted elements. The displacement comparison uses one mesh per part. Peak stresses were flagged as potentially singular. Strength, mesh convergence and performance under other load directions remain unverified.

## What changes when the force can act along either axis?

The original taper removed material that resists bending under a Y load. Its peak displacement more than doubled when the force rotated from X to Y. The [new design](dual.step) keeps the circular exterior and removes material near the center. This retains bending stiffness in both directions while saving another 15.6 g.

| Design | Mass (g) | X peak (mm) | Y peak (mm) |
|---|---:|---:|---:|
| [Stock](stock.json) | 415.29 | 0.037213 | 0.037213 by symmetry |
| [Taper](design_result.json) | 327.62 | 0.043758 | [0.092611](control_y.json) |
| [Vented core](dual.json) | 312.02 | 0.045730 | 0.045704 |

Each independent 1,000 N case must stay below or at 125% of the stock peak (about 0.046516 mm). The solid reference is rotationally symmetric. We reused both earlier X results and ran three new cases: taper Y and vented core X and Y. Copilot generated the X decks. Each Y run used a separate copy of the corresponding X deck with only the load direction changed. The nodal forces matched uniform traction on the top disk. These cases do not represent simultaneous loading.

The agent screened four core profiles with a beam model. An 8.5 to 15.5 mm radius taper gave a thicker minimum radial wall than the similarly light 8 to 16 mm option. The core widens toward the top as bending moment falls. A 5 mm diameter side opening connects the cavity to the outside. The radial wall away from the opening is at least 4.5 mm. The base and cap passed the protected-volume check.

Run from this directory with build123d 0.10.0 and an unused output path:

```sh
python build_dual.py rebuilt.step
python ../redesign/check_removal.py stock.step rebuilt.step protected.step
```

The vented design saves 24.87% of the stock mass. Its worst displacement leaves 1.69% of the limit in reserve. The 3 mm target mesh had 28,414 quadratic tetrahedra, one poor element and no inverted elements. The margin is small and the mesh error is unknown. Peak stress was flagged as potentially singular. Strength and manufacturing feasibility remain open, particularly tool access to the internal taper.

## What changes with three-axis milling?

Starting from the same turned stock, the [four-flat design](cnc.step) saves 13.21% of the original mass. It weighs 360.42 g, about 48.4 g more than the vented design. The cuts are all external. Four identical tapered flats retain more material near the foot, with a 5 mm radius return under the cap.

[Two independent solves](cnc.json) gave 0.045192 mm in X and 0.045167 mm in Y under the same separate 1,000 N loads. The worst case leaves 2.84% of the displacement limit in reserve. The 3 mm target mesh contained 28,624 quadratic tetrahedra. Mesh convergence and strength remain unverified.

### What the access check establishes

The [geometry check](check_cnc_sweep.py) subtracts four ideal straight cutter envelopes from the stock and compares the remainder to the exported design in both directions. Each region opens to the exterior. Manual reorientation between cuts is allowed. The model assumes a 10 mm diameter cutter with 44 mm cutting length, shank at most 10 mm and 64 mm projection, a fixture confined to the foot and unobstructed space for the tip and holder. Nominal foot clearance is 1 mm. The check excludes fixture design, actual toolpaths, cutting forces, deflection and tolerances.

From this directory with build123d 0.10.0 and an unused output path:

```sh
python build_cnc.py stock.step rebuilt_cnc.step
python ../redesign/check_removal.py stock.step rebuilt_cnc.step protected.step
python check_cnc_sweep.py
```

The last command checks the supplied cnc.step. The project CNC rule pack does not perform this sweep.
