# Choose a clearance under a travel limit

After approval to run local CalculiX, give the design loop candidate gaps
in preference order. The first candidate meeting the nominal mean axial
travel limit wins. The loop leaves the baseline and assembly proxies untouched.

```python
from aieng.assembly.contact import size_clearance

decision = size_clearance(
    model="guided_bars", gaps_mm=[.3, .2, .1], force_N=200, max_mean_end_mm=.15,
    revision="r1", allowance_revision="r1", gap_tolerance_mm=.01,
    load_fraction=.05, model_fraction=.25, solve_budget=5,
    bars=dict(length_mm=100, stop_length_mm=50, width_mm=10, height_mm=10,
              modulus_mpa=1000, stop_modulus_mpa=1000),
)
```

Use `selected_gap_mm` only for `status == "recommended"`. A completed
sweep can return `no_match`. A missing solver, failed solve or insufficient
budget returns `blocked` with a reason. Invalid inputs raise before launch.
Configure ccx on PATH or set AIENG_CCX_CMD. Every attempted free or contact
job consumes one slot. Each trial records elapsed seconds and deck hashes.

## Which assemblies qualify?

- `guided_bars`: two aligned rectangular bars of equal cross section,
  fixed at the outer ends. Each uses one C3D8 with zero Poisson ratio and
  transversely guided tips. A uniform axial pull on the left tip faces
  the unloaded right stop. Keep the applied stress below or at 1% of both
  moduli across the load envelope.
- `fixed_square_neck`: omit `bars` for the
  [80 x 24 x 4 mm slotted polymer strip](../scripts/bench/agent_ab/step_handover/bolted_contact/README.md).
  The left end is fixed and the right end carries up to 600 N nominal pull.
  The left slot wall faces the fixed neck. The gap including tolerance
  must stay positive and at most 1 mm. The free mesh uses 2 mm spacing
  and the contact mesh uses 1 mm spacing.

Confirm the model, load and allowances cover every candidate in the
current revision. Update the caller-supplied revision when any input changes.
Matching revision labels cannot establish physical applicability. The loop
regenerates each free model and compares maximum wall motion along +x
against the stationary target using the loaded-clearance screen.
The fractional load and model allowances multiply. Include mesh uncertainty
in the model allowance. Only strict separation skips nonlinear contact.

For borderline or closing gaps, the loop uses nominal frictionless
surface contact with a 200000 N/mm^3 linear penalty. Only a completed
contact solve reports stop reaction, from the right support. The axial
imbalance must be below 0.1% of applied load. The example should choose
0.1 mm: the free travel is 0.2 mm and hard-stop equilibrium predicts
0.1333 mm after contact. Recommendations concern nominal travel only.
Friction, pretension and fastener strength are outside scope.

## Other assemblies with two moving faces

For a design loop with its own solver, call
`aieng.assembly.contact.resolve_clearance` after each fresh stable,
linear free solve. Supply `nodes` and `motion` as node ID to global XYZ
maps in mm, both complete planar face ID sets, the A-to-B normal, gap
and allowances, case ID, source and revision labels. Verify the pairing,
units and run provenance before calling. The screen subtracts the minimum
projected B displacement from the maximum on A. The extrema can occur
at different locations, so predicted closure is a reason to solve.

Pass the approved nominal frictionless solver as `solve_contact`.
This zero-argument callback must check completion and equilibrium and
return the selected case metrics or raise RuntimeError. Set
`remaining_budget` after charging the free solve. Deduct `contact_solves`
from that balance. Use free metrics for `open`, the returned `contact`
metrics for `contact_solved`, and stop on `blocked`. Without a callback
an escalation blocks. The built-in generators cover the two models above.

## Blind check on opposed flexure jaws

An independent assembly supplied external free and contact decks for
two moving leaves. The caller ran the free decks and provided a checked
contact callback. CalculiX 2.23 ran four free and three contact jobs in
1.122 s total on the test machine. The resolver skipped one open case
and escalated both borderline cases and the predicted closure. One
borderline case remained open at nominal load.

Independent scoring of the frozen analytical and numerical predictions
confirmed all four routes with no missed engagement. Motions and guarded
approach bounds agreed within 2%, force differences were below 0.1 N
and the largest computed axial imbalance was 0.000002 N. This check
covers global response with the supplied decks and allowances.
