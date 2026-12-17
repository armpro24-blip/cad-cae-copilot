# Hephaestus-CCX pilot

**Question:** does the workbench make a CAD -> FEA design task come out better
or cheaper than a shell with the same libraries? Tracked in #579.

**Setup.** [Hephaestus-CCX](https://github.com/guijinSON/Hephaestus-CCX) (MIT):
engineering briefs graded by its own CalculiX harness and typed pass/fail
checkers. `hccx.py` renders each prompt with the benchmark's
`build_eval_prompt.py` and grades with its `grade_ccx.py`; nothing is
reimplemented. Arms: `native` = shell with cadquery, build123d, gmsh and
CalculiX; `workbench` = the same shell plus the aieng MCP server
(`run_trial.py --with-shell`). Sonnet 5.5, 1 run per kit per arm, $2 cap per trial.

```bash
export HCCX_REPO=... HCCX_PYTHON=<python with cadquery, build123d, gmsh> HCCX_CCX=<ccx launcher>
python run_trial.py --checkout ../../.. --arm workbench --index 1 --task hccx \
    --kit single/034_s3_nasa_5020b_bolted_joint --out runs/hccx --with-shell --max-budget-usd 2
```

**Protocol deviation (both arms).** The official one-shot prompt says "Do NOT
run any FEA". We replace that line so the agents may (round 1) or should
(round 2) check the requirements with FEA before submitting, because the loop
is what we want to measure. Scores compare our two arms; they are not
comparable with the paper's one-shot numbers.

**Windows notes.** The grader runs `CCX` as one executable, so CalculiX is
called through a `conda run` `.bat`. Kit `011` crashes the grader's own gmsh
HXT mesher (0xC0000374) on both arms' submissions every time, so it was
dropped. The kit reference `build.py` files are geometry stubs, not passing
answers (e.g. 011's reference passes 1 of 6).

## Results — 2026-12-15

Requirements passed, workbench / native:

| Kit | Round 1: FEA allowed | Round 2: FEA requested | Round 3: `fea_check.md` deliverable |
|---|---|---|---|
| 034 NASA-STD-5020B bolted joint | 3/6 / 3/6 | 3/6 / 3/6 | 3/6 / 3/6 |
| 038 AISC 360 steel column | 3/6 / 2/6 | 2/6 / 3/6 | 3/6 / 3/6 |
| 090 ISO 10328 prosthetic pylon | — | 2/5 / 2/5 | 2/5 / 2/5 |
| 011 aluminium frame bracket | grader crash / grader crash | — | — |

Cost: $2.59 for all 18 trials. Round 3 mean per trial: workbench $0.24,
native $0.15. No submission passed every requirement (strict pass 0 in both arms).

**What this shows.**

- **In rounds 1 and 2 no agent ran any FEA,** in either arm: 12 of 12 said so
  in their final message. Asking for the check in the prompt's constraint list
  was not enough; the deliverables listed are files, and the agents delivered
  the files.
- **The workbench arm barely used the workbench:** it created a project, read
  the guide, then wrote `build.py` in the shell. When the deliverable is a
  script, the workbench adds a detour rather than help.
- Round 3 made the check a deliverable. Then all 6 agents ran CalculiX, but
  from the shell: the workbench arm made **no** workbench CAD or CAE call and
  followed the same path as the native arm, at about 1.6x the cost (it loads
  the server and its guide, then does not use them).
- Scores are identical across arms in round 3. Against round 2, where no one
  ran FEA, the only change is one more requirement for the workbench arm on
  038 (2/6 -> 3/6), the same size as the round-to-round noise on that kit;
  most failing requirements are submitted engineering metrics and code
  checks, which FEA does not supply.

**Conclusion.** With a shell available, Sonnet 5.5 runs the CAD -> FEA loop
itself and does not pick up the workbench; in this benchmark's format (a
script deliverable plus its own FEA) the workbench added cost and no score.
The pilot stops here, by the rule set before round 3. The earlier A/B runs
(TRAPS.md) gave the workbench arm no shell, which is why it used the tools
there.

## Round 4 — with `cae.analyze_step` (STEP in, verdict out)

Built after round 3 so the workbench offers a shorter path than a hand-written
gmsh + CalculiX script: one call imports a STEP, binds the setup in
engineering words, meshes and solves. Making it work exposed three defects on
the STEP-import path, fixed with it: `aieng.convert` did not extract topology
from a STEP (the REST upload did), the core OCC extractor reported each planar
face's plane axis instead of its outward normal (both ends of a box read +X),
and the mesher and the sharp-edge check read only `generated.step`.

Same prompt as round 3, same 3 kits:

| Kit | workbench | native | workbench path |
|---|---|---|---|
| 034 bolted joint | 3/6, $0.165 | 3/6, $0.139 | `cae.analyze_step`, one call, solved first time; no shell CalculiX |
| 038 steel column | 3/6, $0.308 | 2/6, $0.304 | shell script; did not use the tool |
| 090 prosthetic pylon | 2/5, $0.292 | 2/5, $0.134 | shell script; did not use the tool |

Totals: workbench $0.77, native $0.58.

**What this shows.** When the load case fits one force on one face (034), the
agent picks the tool up from the server instructions and it works first time,
at about the cost of the native script. 038 and 090 carry combined or multiple
load cases, which `cae.setup_static` cannot express in one call, so the agent
went back to the shell. Scores still tie (038's one-point difference is within
the noise seen in rounds 1-2). Across four rounds, a shell-equipped Sonnet 5.5
did not get a better or cheaper result from the workbench on these tasks.

## Round 5 — with several forces per load case (cut short)

Run on the multi-load `cae.setup_static` / `cae.analyze_step` (a `load` list),
same prompt and kits as round 4. The account hit its 5-hour usage limit during
the second trial, so only **034 native** finished (3/6, $0.226, no CalculiX —
it hand-calculated the bolt margins). The other five ended with an API error;
the two 090 trials stopped before their first call.

The one useful observation: **034 workbench** passed both forces as a list in
one call — `[{at: top, 9800 N, +Z}, {at: top, 4000 N, +X}]` — and
`cae.analyze_step` meshed (8 717 elements) and solved first time. The limit then
stopped the agent before its answer, so its 3/6 grade measures the files it
had written, not a finished run.

The harness had stamped all six `trial_status: "scored"`. A run whose turns did
not all complete is now `incomplete` (the rule traps v2 already used, extended
to every task, the bracket task included; an H-CCX run's files are still
graded and kept), so `aggregate.py` gives it no success value. Rerunning 038 and
090 costs roughly $1; it is the only open measurement of the multi-load path.

## Round 6 — 038 and 090 rerun (2026-12-17)

The two kits round 5 lost to the usage limit, same prompt, on main after the
multi-load change. All four trials completed.

| Kit | workbench | native |
|---|---|---|
| 038 steel column | 3/6, $0.288 — `cae.setup_static` + pipeline, no shell CalculiX | 3/6, $0.767 — shell CalculiX (cost inflated by a stuck conda prompt) |
| 090 prosthetic pylon | 2/5, $0.181 — one `cae.analyze_step` call, two forces as a list | 2/5, $0.223 — shell CalculiX |

Totals: workbench $0.47, native $0.99. Scores tie again.

**What this shows.**

- **The multi-load interface is used.** On 090 the agent passed axial and
  lateral forces as one `load` list in a single `cae.analyze_step` call.
- **That call returned a wrong answer, and nothing flagged it.** `fix: "top"`
  bound the 491 mm² bore floor at z = 30 mm instead of the pylon's top at
  z = 366 mm, so the support sat 30 mm above the loaded end: 0.0069 mm and
  12.8 MPa where an axial-only estimate gives ~0.1 mm. The agent distrusted the
  numbers and fell back to a hand calculation. Cause: the resolver's
  "largest face vs. outermost face" refusal read `face.center`, which a STEP
  import does not record, so every position was unknown and the refusal never
  fired. Fixed: positions fall back to the bounding-box midpoint, and when
  several faces qualify and a position is still unknown the phrase is refused.
  On this pylon "top" now returns `ambiguous` with both faces.
- **038 reached a credible result through the workbench** (39.2 mm tip drift
  vs. 38.5 mm by hand), after two `cae.analyze_step` refusals: a material given
  as `{E_mpa, nu, ...}` was refused only after meshing, and the retry in the
  same project was refused because the STEP was already imported. The agent
  continued step by step, as the refusal says to.
- One run per cell: the cost difference is not a finding.
