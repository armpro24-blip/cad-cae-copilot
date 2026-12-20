# Three blind design trials

Can an agent remove at least 20% of the mass and still meet a displacement limit? Three agents each received one brief, without a suggested shape or feedback from the other trials. They wrote Python against the project's CAD, meshing, solver and screening tools. **Two designs passed the displacement check. The spacer passed in a separate follow-up with quadratic elements.**

| Part | Mass, stock to design (g) | Saved | Peak displacement, stock to design (mm) | Limit (mm) | Solves |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Inspection arm](arm/result.json) | 209.95 to 118.87 | 43.4% | 0.038106 to 0.076429 | 0.10 | 4 |
| [Offset link](link/result.json) | 130.54 to 83.24 | 36.2% | 0.025940 to 0.034423 | 0.04 | 4 |
| [Compression spacer](spacer/result.json) | 311.04 to 242.61 | 22.0% | 0.001558 to 0.003150 | 0.005 | 5 |

Each row compares a single stock mesh with the finest solved design mesh in the original trial. All three designs deflected more than their baselines. Only the designs underwent mesh refinement. The pictures show stock on the left and the proposed part on the right at the same scale within each pair.

## Inspection arm · [STEP](arm/final.step)

![The arm retains both ends and gains a long through-slot between two rails.](arm/pair.png)

Keep the first and last 10 mm of a 120 × 36 × 18 mm bar intact. Fix the end at X = 0 and distribute 80 N downward over the opposite end. A 98 × 20 mm slot leaves two 8 mm rails at full depth. Adding the estimated grid error to the peak gives 0.076721 mm, below 0.10 mm.

## Offset link · [STEP](link/final.step)

![The rectangular plate becomes a skewed link with both offset holes preserved.](link/pair.png)

Start with a 96 × 52 × 10 mm plate. Keep the two 10 mm diameter through-bores at (14, −10) and (82, 10) mm, measured from the midpoint of the left edge, and preserve material out to a 10 mm radius. Fix the first bore wall and distribute 900 N along positive X on the second. The sloped edges follow the offset between bores. Peak displacement plus estimated grid error is 0.034438 mm, below 0.04 mm.

## Compression spacer · [STEP for inspection](spacer/final.step)

![Two opposing recesses narrow the middle of the spacer while preserving the end plates.](spacer/pair.png)

Keep both 6 mm end plates of a 48 × 40 × 60 mm block. Fix the base and distribute 3500 N downward over the top. Two 5.5 mm side cuts remove 22% of the mass. **Why withhold a pass at 0.003150 mm?** The first three meshes did not establish convergence. The last mesh increased the count from 34,691 to 69,112 tetrahedra, an effective spacing ratio of 1.258, below the required 1.3.

The [guarded replay](spacer/guarded.json) reused the first four solves after checking mesh counts, boundary node counts and total force. It rejected that last grid and another closely spaced grid before solving. The next mesh exceeded 90,000 elements. The replay stopped with four solves in the record and no new solver calls. The original result above remains the blind score.

### Follow-up: same spacer, quadratic elements

The [independent C3D10 series](spacer/quadratic.json) used the same STEP file, fixed base, distributed 3500 N load and 0.005 mm limit. Mesh counts guided the choice of four target sizes before solving. The check used quadratic grids alone.

| Tetrahedra | Peak displacement (mm) |
| ---: | ---: |
| 1,546 | 0.003333 |
| 5,243 | 0.003411 |
| 23,479 | 0.003499 |
| 68,759 | 0.003507 |

The last three grids passed the convergence check. The finest peak was 11.3% higher than the last linear result. Adding the estimated grid error (fine GCI 0.0686%) gives about 0.0035094 mm, below the limit. These four extra solves verify displacement for this model only. The table above the designs retains the original blind results.

To reproduce the follow-up in a separate empty directory, run `python -B SUITE/spacer/quadratic.py --solve` with the environment below. It reads the supplied STEP and writes `quadratic.json`.

### Automatic order selection under a six-solve budget

Set `auto_order: true` on `cae.mesh_convergence` to check maximum displacement alone. The tool starts with linear tetrahedra and uses actual element counts to check grid spacing. It stops on credible convergence, refines a promising series or restarts once with quadratic elements if at least three solves remain. A restart discards the linear grids from the GCI calculation. Each solve is capped at 90,000 tetrahedra. Automatic mode disables crash retries to respect the six-launch budget. The default study remains unchanged.

For the [recorded run](spacer/auto_order.json), the tool received the same size menu as the quadratic follow-up: 8, 5, 3.3 and 2.1 mm. Three linear solves showed a diverging trend. The tool switched to quadratic elements and spent its last three solves at 8, 5 and 3.3 mm. The fine GCI was 32.1751%, above 5%. **It stopped without confirming convergence.** The earlier quadratic study used a fourth grid at 2.1 mm. Starting directly with quadratic elements took fewer solves on this part.

To reproduce the automatic study, run `python -B SUITE/spacer/auto_order.py --solve` from an empty directory. It builds a temporary project from the frozen STEP, checks the applied load and writes `auto_order.json`. The two series use newly generated meshes. The report retains the missing mesh revision warning and material name normalization.

## What was checked

- One solid inside the stock, protected interfaces and mass from STEP volume. Aluminum: 2700 kg/m³, Young's modulus 69 GPa, Poisson's ratio 0.33. Linear static analysis. The arm and link use quadratic tetrahedra, the spacer uses linear tetrahedra.
- Each agent had at most five solves and 90,000 tetrahedra per solve. The link used a tighter 55,000 cap. The displacement check requires sufficiently separated grids, a converging trend in the asymptotic range, a fine-grid convergence index at most 5% and room for that estimated error within the limit.
- All three passed sampled cutter access with a 6 mm flat end mill and axis-aligned setups. The screen omits tool length, holders, fixtures, tolerances and toolpaths. Stress, fatigue and physical performance remain unverified.

## Replay one design

The scripts reproduce the selected geometries and analyses. They do not rerun the agents' design search. Use the project backend environment with Gmsh 4.15.2, build123d 0.10.0, CadQuery 2.7.0 and CalculiX available. If needed on Windows, set `AIENG_CCX_CMD` to `conda run -n calculix-env ccx`.

From an empty directory, replace `SUITE` with the absolute path to this folder. Choose `arm`, `link` or `spacer`:

```sh
python -B SUITE/arm/run.py --solve
```

Inspect `baseline.step`, `final.step` and `result.json`. Check the convergence reason separately from solver success. The current scripts share the pre-solve grid check, so compare a spacer rerun with the guarded record. Mesh counts can vary by platform.

Optional: render the pair with [preview.py](preview.py), PyVista 0.48.4, VTK 9.3.1, NumPy, Pillow and off-screen OpenGL. The camera directions for the arm, link and spacer are respectively `1 -2 2.8`, `1 -2 3.5` and `2 -1.2 1`.

```sh
python -B SUITE/preview.py baseline.step final.step pair.png --view 1 -2 2.8
```
