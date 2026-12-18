> **Experimental pre-release.** Follows `v0.1.0-alpha.4` (2026-08-12). The Python
> packages carry version `0.1.0a4`. Advisory and evidence-recording, **not
> engineering-certified**, with no stability guarantee.

## In one line

Your agent can now take a STEP file to a CalculiX verdict in **one call**, and
every number it hands back says when it should not be trusted.

## STEP in, verdict out

```text
cae.analyze_step {
  step_path: "C:/parts/bracket.step",
  material:  "Al6061-T6",
  fix:  "bottom",
  load: [{ at: "top", force_n: 4000, direction: "-Z" },
         { at: "top", force_n: 500,  direction: "+X" }]
}
```

One call imports the STEP, binds the setup in ordinary words, meshes with
quadratic tetrahedra, solves with CalculiX and returns the metrics, the mesh
accuracy band, the stress-peak check and what it bound (#590). Several forces
can act together in one load case (#593). A refusal leaves the project in
place; calling again with the same `project_id` reuses the import when that is
safe, and says why when it is not (#599).

On a STEP cantilever this one call lands **within 5 % of beam theory**, and the
real-CalculiX CI gate checks that whenever a pull request touches the solver
and V&V paths its workflow lists (#596).

## Numbers that say when not to trust them

- **Singular peaks are flagged.** A peak stress within one element of a sharp
  re-entrant edge or of a fully fixed face is marked not quotable. At a sharp
  edge refining the mesh only raises it; at a fixed face it may be finite, so it
  is withheld for investigation rather than quoted (#565, #592).
- **Downgraded, not hidden.** A result from a too-coarse mesh, from before the
  last edit, or with no completed solver run carries a lower credibility tier; an
  unjudged mesh or an unconverged mesh study qualifies the claim (#539, #558).
- **Stale inputs are refused.** A mesh or deck built for an earlier geometry is
  refused instead of re-solving old numbers as new ones (#537, #540).
- **Wrong faces are refused.** On an imported pylon, "top" used to bind the
  floor of a bore 336 mm below the top, and the solve reported a near-rigid part
  with no warning. Such a phrase is now refused with both candidate faces (#597).

## Numbers that are right

- Post-processing read the FRD stress block by position and swapped two shear
  components; eigenmodes were reported as mm and MPa; the convergence index
  called a diverging series converged. All fixed and checked against unedited
  CalculiX output (#545).
- Face loads use the traction-consistent nodal split (the equal split put a
  patch test's peak stress at +295 %), faces bind exactly to their mesh
  surfaces, pressure loads work, and inverted quadratic elements are repaired
  or refused (#546).
- Independent cross-validation of real C3D10 solves with scikit-fem (#561);
  sizing sweeps and DOE studies match beam theory (#548); topology optimization
  is a sparse top88-style SIMP that reports whether it converged (#544).

## Edits keep their analysis

Setups survive edits that move the faces they named, including bolt-hole
patterns (#535, #536, #553). After an edit, `cae.run_simulation_pipeline`
re-meshes, solves a new run and returns the before/after (#533);
`report.generate` writes the HTML report to the project folder (#560).

## Smaller and easier to drive

The default tool list went from 98 to 77: experimental tools are listed only on
request, and unused subsystems (the in-app chat, the intent planner, REST-only
CAD routes, FreeCAD preview, `legacy/`) were removed (#580–#589). The server
runs on MCP SDK 1.x and 2.x (#508), and writing tools are no longer labelled
read-only (#564).

## Measured, including where it did not win

A trap benchmark of confidently wrong answers (#585, #586) and an external
benchmark, Hephaestus-CCX (#591, #594, #597), are in
[`scripts/bench/agent_ab`](https://github.com/armpro24-blip/cad-cae-copilot/tree/v0.1.0-alpha.5/scripts/bench/agent_ab).
With a shell available, a strong model scored the same with and without the
workbench on those tasks. The expected advantage is in clients that only call
MCP tools, and in the reviewable record of every setup, mesh and run.

## Install

Docker image, or `uvx` from the tag pin; see
[`MCP_SETUP.md`](https://github.com/armpro24-blip/cad-cae-copilot/blob/v0.1.0-alpha.5/aieng-ui/backend/MCP_SETUP.md).
PyPI publication is not planned.

## Honesty boundaries (unchanged)

Linear static, modal, buckling and steady-state thermal only: no fatigue,
transient, nonlinear contact or bolt preload, and no loads or restraints on
edges or points. Manufacturability checks are heuristic rules, not
certification. Every output is review material for a qualified engineer.
