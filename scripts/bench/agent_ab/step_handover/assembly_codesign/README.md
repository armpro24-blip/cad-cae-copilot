# Paired draw links: frozen synthetic brief

A stepped fixed frame and guided rigid crosshead grip two parallel aluminium
links. The carriage pulls with 20 kN along +X; guides prevent rotation and
carry any imbalance moment. Model just the links, not tooling. Fixed faces
at x=0 and 40 mm; both moving faces at 120 mm. Centres y=-20,+20 mm, z=0.
Protect the full 24 x 8 mm grip sections for 12 mm from each end. Choose
each centred gauge width independently from 12, 16, 20, 24 mm (stock 24).
No overlap; preserve 16 mm lane clearance and the original envelope.
Aluminium: E=69 GPa, nu=0.33, density 2.7 g/cm3.

Minimize mass in grams plus 6 g equivalent per changed drawing (synthetic
setup penalty), then fewer edits, then lexicographic widths (long first).
Require travel <=0.090 mm (precision fixture compliance budget) and nominal
gauge tension <=95 MPa per link (roughly half a 190 MPa yield). Repeat with
0.080 mm travel for tighter alignment. No required saving or edit count.

From this directory with Conda initialized:
`conda run -n aieng311 python -B solve.py` (backend dependencies, build123d
and ccx in calculix-env). Regenerates incoming.step, selected.step for
the primary case and result.json.

Screen combinations by exact mass/cost and estimate travel with axial
springs in parallel, summing pad and gauge compliance in series per link.
Evaluate in score order until each edit subset has a feasible representative
for both budgets or runs out. Do not reject on spring estimates: they miss
grip constraint and shoulder effects. For a guided carriage the only shared
DOF is axial travel. Condense each needed linear elastic solid to stiffness
from its reaction under prescribed travel with no transverse grip motion;
cache by length, width and grid. Sum stiffnesses, solve for carriage travel
and recover each force. Check opposite reactions and compare 2 and 1 mm
hex grids; require both grids to pass, travel and nominal stresses within
2% relative to fine. Sharp shoulder and grip peaks are not acceptance
metrics. This is a compliance and net-section benchmark, not local yield,
fatigue, joint or guide qualification.

## Outcome

At 20 kN the search chose the [12/24 mm pair](selected.step) over the
[24/24 mm stock pair](incoming.step). Narrowing the long link alone saved
24% of the mass. The stiffer short link then carried 14.79 kN of the 20 kN;
the long link carried 5.21 kN. The guides resist the moment from this
imbalance. Changing both drawings would add setup cost and mass compared
with the selected pair.

| Best feasible edit at 20 kN | Long / short width (mm) | Mass (g) | Score (g equivalent) | Fine travel (mm) |
|---|---:|---:|---:|---:|
| Long link | 12 / 24 | 78.797 | 84.797 | 0.088013 |
| Both | 16 / 20 | 82.253 | 94.253 | 0.089570 |
| Short link | 24 / 16 | 94.003 | 100.003 | 0.086508 |
| Neither | 24 / 24 | 103.680 | 103.680 | 0.071538 |

Tightening the travel budget to 0.080 mm changed the winning pair to
20/24 mm (95.386 g, 0.075923 mm travel). Both budgets together used 16
CalculiX runs: two lengths, four widths and two grids. The [run record](result.json)
contains all 16 pairs; indices into `tested` start at zero. An independent
SciPy finite-element assembly with a shared displacement at the crosshead
reproduced the primary pair's travel to within 0.00000002 mm on both grids.

## Follow-up: does the optimizer always change the long link alone?

At 16 kN it changes **both** links to 12/16 mm (69.12 g, 0.089457 mm
travel). At 24 kN it keeps **both stock** (103.68 g, 0.085845 mm).
These are separate duties with the 0.090 mm budget, not simultaneous
requirements. For this linear model, repeat the selection from the run
record by scaling travel and nominal stresses on both grids by the new
load divided by 20 kN. Keep the 2% mesh check and take the first passing
row in score order. No additional solver runs are needed.
