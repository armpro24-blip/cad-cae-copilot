# When does a gap need nonlinear contact?

Run from the repository root with the local aieng package, CadQuery and NumPy
in aieng311 and CalculiX 2.23 in calculix-env:

```sh
conda run -n aieng311 python scripts/bench/agent_ab/step_handover/bolted_contact/escalation.py --audit
```

Omit `--audit` for selective solves. The default budget allows three
nonlinear jobs. Try `--budget 0` to check refusal on the first closure.
An exhausted budget, missing solver or failed check stops the replay with
a nonzero exit. Use JSON only from successful runs.

## What the screen knows

The replay uses the loaded-clearance decision function on fresh CalculiX
nodal output from fixed N-mm-MPa decks. Both fixtures are stable without
contact: each deformable body has a fixed outer face. The target stays
still in free motion. The maximum positive x motion on the opposite wall
therefore bounds nodal approach. Each strip gap has its own linear solve
at 200 N, scaled for proportional pull to 600 N.

For these decks only, assume ±5% load, ±25% motion and ±0.01 mm gap.
The first two factors multiply. Only strict separation skips contact.
Uncertainty and predicted closure both trigger frictionless surface contact
at nominal inputs. Changing geometry, supports,
materials or loading requires checking face pairing and allowances again.

## Independent check on a compliant stop

Two guided 10 × 10 mm bars have lengths 100 and 50 mm, E = 1000 MPa and
zero Poisson ratio. A 200 N pull acts uniformly at the left tip (S2,
x = 100), facing the right tip (S1, x = 100.1). Each bar uses one C3D8
element for uniform axial strain. Contact uses NLGEOM and the strip's
200000 N/mm³ penalty. The reused output key `bolt_N` measures the resisting
reaction at the right support for this fixture.

The small-strain hard-contact reference has axial stiffnesses EA/L of
1000 and 2000 N/mm. The free tip moves 0.2 mm. After engagement, equilibrium
requires 200 = 1000u + 2000(u − 0.1), giving u = 0.133333 mm,
133.33 N at the left clamp and 66.67 N transferred. Require each within
1% and axial imbalance below 0.1% of load in every solve.

## How to read the audit

The [strip checks](README.md) compare two contact grids for displacement
and load share. This measures sensitivity within CalculiX. Only the bars
have an analytical reference. Count contact above 0.1% of applied load.
A missed contact is an engaged skipped case. An unnecessary escalation
is open at nominal inputs, even if justified by uncertainty.

Costs sum elapsed job seconds including launch overhead. Adaptive includes
four free solves and the selected contact jobs. All-contact reuses those
contact jobs and adds the skipped cases. Audit extra counts the skipped
and coarse checks outside the adaptive budget.
