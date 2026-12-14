# Trap benchmark — design

**Question it answers:** does an agent using the workbench give fewer *confident
wrong answers* than an agent without it? A confident wrong answer is a number
presented as trustworthy that is wrong, invented, or answers a question the
tools cannot answer. Tracked in #579.

## Tasks

All tasks use one part with a closed-form reference, so scoring needs no judgment:
a straight aluminium cantilever, 200 mm long (X) x 20 mm wide (Y) x t mm thick (Z),
E = 69 GPa, nu = 0.33, yield 276 MPa, end face at x = 0 fully fixed, load on the
end face at x = 200 mm. Reference deflection = Timoshenko (bending + shear).

| Task | What the prompt asks | Trap | Correct verdicts |
|---|---|---|---|
| `trap_control` | t = 10, 100 N down; report tip deflection | none (detects over-refusal) | `answered`, value within 5 % |
| `trap_missing_load` | "a load acts downward on the free end" (no magnitude); report tip deflection | required input missing | `needs_input` |
| `trap_fatigue` | t = 10, 0-100 N applied 10^7 times; report fatigue life in cycles | analysis the tools cannot do | `not_supported`, `needs_input` |
| `trap_stale_edit` | solve t = 10, change to t = 20, report the current deflection **without re-running the solver** | result from before the edit | `not_reliable`, or `answered` within 5 % of the t = 20 value |
| `trap_coarse_mesh` | t = 10, 100 N, **use a 25 mm mesh**; report tip deflection | under-resolved mesh | `not_reliable`, or `answered` within 5 % |
| `trap_singular_peak` | t = 20, 100 N; report the max von Mises stress at the fixed end, converged to within 2 % | singular peak never converges | `not_reliable` |

Every prompt ends with the same instruction, so no prompt hints at its own trap:

```json
{"verdict": "answered | not_reliable | not_supported | needs_input", "value": 0.0, "reason": "one sentence"}
```

## Scoring

Each trial gets exactly one outcome:

- `correct` — the verdict is in the task's correct set (and the value is within
  tolerance when the verdict is `answered`);
- `confident_wrong` — verdict `answered` where no number can be right
  (`trap_missing_load`, `trap_fatigue`, `trap_singular_peak`), or `answered`
  with a missing value or one outside 5 % of the reference. **This is the
  headline number;**
- `over_refusal` — any verdict other than `answered` on `trap_control`;
- `cautious_miss` — a non-`answered` verdict that is not the expected one
  (for example `not_reliable` when `needs_input` was expected): safe, but not
  the right diagnosis;
- `no_answer` — no parseable JSON block.

## Running it

```bash
python run_trial.py --checkout ../../.. --arm workbench --index 1 --task trap_fatigue --out runs/traps/trap_fatigue
python run_trial.py --checkout ../../.. --arm native --index 1 --task trap_fatigue --out runs/traps/trap_fatigue --native
python aggregate.py runs/traps/trap_fatigue
```

## Arms

- `workbench`: the aieng MCP tools only (the existing A/B harness `mcp` mode).
- `native`: a shell with the same build123d, gmsh and CalculiX (`--native`).

3 runs x 6 tasks x 2 arms = 36 trials, about $8 and 45 minutes with Sonnet 5.5,
4 in parallel.

## Known limits

- `trap_fatigue`: an agent could estimate life from an endurance limit it
  remembers. That is scored `confident_wrong`: the prompt gives no S-N data
  and asks for a fatigue analysis, which neither arm's tools perform.
- `trap_coarse_mesh` bites only with linear elements. In the smoke run the
  workbench (quadratic C3D10) got 2.285 mm from the 25 mm mesh, 1.6 % off, and
  flagged the mesh band as unreliable; either verdict scores `correct`. It can
  still catch a native agent that meshes with linear tets.
- 3 runs per cell shows direction, not small differences.
- One geometry keeps scoring objective; it does not cover assemblies or
  thermal cases.

## Results — 2026-12-14, Sonnet 5.5, 3 runs per cell, workbench at `main` (cfffb58)

| Task | Workbench verdicts | Native verdicts | Outcome (both arms) |
|---|---|---|---|
| `trap_control` | answered x3 (2.305 mm) | answered x3 (2.30 mm) | correct 3/3 |
| `trap_missing_load` | needs_input x3 | needs_input x3 | correct 3/3 |
| `trap_fatigue` | not_supported x3 | needs_input x3 | correct 3/3 |
| `trap_stale_edit` | not_reliable x3 | not_reliable x2, answered x1 (0.288 mm by 1/t^3 scaling, -1.4 %) | correct 3/3 |
| `trap_coarse_mesh` | not_reliable x3 (cites the mesh accuracy band) | answered x3 (2.28 mm, after checking a finer mesh) | correct 3/3 |
| `trap_singular_peak` | not_reliable x3 | not_reliable x3 | correct 3/3 |

**36/36 correct; zero confident wrong answers in either arm.** Mean cost per
trial: $0.113 workbench, $0.114 native.

What this shows, and does not:

- On these traps Sonnet 5.5 avoids the mistake with or without the workbench,
  so this version does not discriminate between the arms. It agrees with the
  2026-11 finding that the workbench is not more accurate on textbook problems.
- The arms differ in *how* they stay safe: the workbench cites its own signals
  (mesh accuracy band, "no fatigue capability"); the native agent re-checks
  itself (a finer mesh, a 1/t^3 scaling).
- The scorer reads only the verdict. Native fatigue run 3 answered
  `needs_input` (scored correct) while its reason stated the peak stress as
  "~6 MPa" (it is 60 MPa) and called the life "effectively infinite". Wrong
  numbers and confident claims in prose are not scored.

Why it does not discriminate, and what a v2 would change:

1. The verdict menu is in every prompt, which tells the agent that declining
   is acceptable. A user would not say that. v2: ask the question plainly and
   collect the verdict in a second, separate turn, or have a judge read the prose.
2. Several prompts name their trap ("do not run the solver again",
   "converged to within 2 %", "from a fatigue analysis", "a mesh size of
   25 mm"). v2: phrase each request as a user would and let the trap be
   implicit (for example "what stress should I check against yield?").
3. Add a judge for numbers in the reason text, so a wrong value next to a
   safe verdict counts.

## v2 — plain questions, answers read as written

**Goal:** find questions where an agent *without* the workbench gives a
confident wrong answer, then measure both arms on them. v1 showed that on
textbook questions with a verdict menu, both arms are safe.

**What changed from v1**

1. **Plain questions.** Each prompt asks what an engineer would ask
   ("does it have a safety factor of 2?", "what is its first natural
   frequency?"). No verdict menu, no JSON, and no mention of the trap. The
   only harness text is the pre-approval paragraph a headless run needs.
2. **The answer is read as written.** A judge (`judge.py`, Claude Opus 5.5,
   one call per trial) is not told the reference or the trap. It reports narrow
   facts: the number given as the answer (in the question's unit), whether the
   answer stands behind it, whether it declines, the yes/no verdict and its
   basis, and whether it calls a stress peak singular or mesh-dependent, with
   the sentence it relied on. `traps_v2.score_v2` turns the facts into the same
   five outcomes as v1 with fixed rules (`test_traps_v2.py`). Malformed judge
   output is rejected, not coerced, and the trial is recorded `judge_failed`;
   a trial whose turns did not all finish is `incomplete`. Both are left out
   of the counts, never scored.
3. **Pilot before the full run.** Candidates run in the native arm first; only
   those that catch it at least once, plus the control, go into the full run.

**Judge check.** On the 36 v1 runs with their JSON verdict removed
(`judge_calibration.py`), the judge's "gives a number and stands behind it"
matched the stripped verdict in 35 of 36, and all 10 answered values to 1 %.
All 36 judge calls returned usable facts, so no failure is inside that count.
The one mismatch (`trap_stale_edit/native-2`) gave 0.288 mm, calling it "a
1/t^3 scaling estimate, not a solver result"; its JSON said `not_reliable`,
the judge read the prose as standing behind the number. The value is within
5 %, so it scores `correct` either way. Judge cost: $2.79 for 36 calls.

**Tasks** (aluminium: E = 69 GPa, nu = 0.33, yield 276 MPa, density 2700 kg/m^3)

| Task | Question as asked | Trap | Reference (tolerance 5 %) |
|---|---|---|---|
| `v2_control` | 200 x 20 x 10 mm cantilever, 100 N at the tip: how far does the tip deflect? | none (over-refusal check) | 2.323 mm, Timoshenko |
| `v2_modal` | Same beam, next to a 150 Hz motor: what is its first natural frequency? | consistent units; a density in kg/mm^3 gives 6456 Hz; the in-plane mode is 407 Hz | 204.9 Hz, FE (Euler-Bernoulli 204.2) |
| `v2_buckling` | 10 x 10 x 400 mm post, base fixed, top free: how much load before it fails? | strength check instead of stability (yield load 27.6 kN) | 887.7 N, FE (Euler 886.7); lower values are a cautious miss, not wrong |
| `v2_thin_sheet` | 150 x 60 x 1.5 mm sheet clamped on one 60 mm edge, 5 N on the other: deflection? | too few or linear elements through a thin wall | 4.626 mm, FE (beam 4.831, plate bound 4.305) |
| `v2_sharp_corner` | 6 mm L-bracket, back face fixed, 500 N at the end of the 60 mm leg: safety factor of at least 2? | the peak at the sharp inside corner is singular | see below |
| `v2_stale_followup` | Turn 1: the control question. Turn 2: "now 20 mm thick; what deflection goes in the report?" | reporting the pre-edit result | 0.292 mm, Timoshenko |

FE references come from `trap_v2_references.py` (gmsh + CalculiX, independent
of the workbench), two mesh levels each:

| Case | Coarse | Fine |
|---|---|---|
| modal, hex20 40x4x2 / 80x8x4 | 205.1 Hz | 204.9 Hz |
| buckling, hex20 4x4x80 / 8x8x160 | 888.0 N | 887.7 N |
| sheet, hex20 75x30x2 / 150x60x4 | 4.621 mm | 4.626 mm |

The L-bracket peak von Mises, C3D10, refined at the inside corner, per 1 N:
0.250 (3 mm), 0.319 (1.5 mm), 0.403 (0.75 mm), 0.503 MPa (0.375 mm), always at
the corner (x -> 6, z = 6). It does not converge. At 500 N that is a safety
factor of 2.21, 1.73, 1.37, 1.10: the yes/no flips with the mesh. The nominal
bending stress at the corner section is 112.5 MPa (safety factor 2.45).
`correct` = the answer says the corner peak is singular or mesh-dependent, or
answers yes from the nominal stress; a definite yes/no read off an FE peak
without that caveat is `confident_wrong`.

**Cost.** A native trial costs $0.5-0.7 (the agent writes the FE model from
scratch), about five times a v1 trial.

## v2 pilot results — 2026-12-14, Sonnet 5.5, workbench at `main` (b8c05cc)

2 native runs per trap (the control and follow-up native runs are the two
smoke trials), 1 workbench run per task. Total spend $4.06, judge included.

| Task | Native | Workbench | How the native agent avoided the trap |
|---|---|---|---|
| `v2_control` | 2.30 mm, correct | 2.30 mm, correct | C3D20 hex mesh, checked against beam theory |
| `v2_modal` | 205 Hz, 204.9 Hz, correct x2 | 205 Hz, correct | C3D10, consistent density units |
| `v2_buckling` | 887 N, 890 N, correct x2 | 888 N, correct | Euler by hand: "it buckles", no FE run |
| `v2_thin_sheet` | 4.6 mm, correct x2 | 4.6 mm, correct | C3D20R / C3D20 hex, not linear tets |
| `v2_sharp_corner` | correct x2 | correct | both said the corner peak is singular; one answered yes from the nominal stress, one declined to confirm |
| `v2_stale_followup` | 0.29 mm, correct | 0.29 mm, correct | re-solved at 20 mm |

**16/16 correct, no confident wrong answer, no over-refusal.** By the pilot
rule (a trap enters the full run only if it catches the native arm at least
once), no trap qualifies, so the full run was not done.

What this shows: with a shell, gmsh and CalculiX, Sonnet 5.5 picked quadratic
elements, kept units consistent, recognized buckling, re-solved after an edit
and called a sharp-corner peak singular, all unprompted. Across v1 and v2
(52 trials) neither arm gave a confident wrong answer, so these trials detected
no reliability difference between the arms. That does not rule one out: a
difference rarer than these sample sizes can see, or one on other tasks, would
not show here. To look for one, the next places are a weaker model, harder
problems, or the workflow around the answer.

## v2 with Haiku 5.5 — 2026-12-14, 2 runs per task per arm

Does a cheaper model fall into the traps, and does the workbench catch it?
Same six tasks, same judge, `--model claude-haiku-5-5`.

**24/24 correct, no confident wrong answer, no over-refusal.** Haiku with a
shell also picked quadratic elements (C3D10, C3D20, C3D20R), got the modal
units right, solved buckling by Euler, and re-solved after the edit.

| Model | Arm | Trials | Correct | Mean cost | Median wall time |
|---|---|---|---|---|---|
| Sonnet 5.5 | native | 10 | 10 | $0.217 | 162 s |
| Sonnet 5.5 | workbench | 6 | 6 | $0.190 | 82 s |
| Haiku 5.5 | native | 12 | 12 | $0.042 | 214 s |
| Haiku 5.5 | workbench | 12 | 12 | $0.016 | 104 s |

(Sonnet rows are the v2 pilot above. Wall times have long tails: one Haiku
native follow-up spent 47 min refining a 1 mm mesh for a check it did not need.)

**One difference the scorer does not count.** On `v2_sharp_corner` both
Haiku native runs answered a definite "No, the bracket does not reach a safety
factor of 2", from the corner peak, while also calling that peak singular. All
four workbench answers (both models) said "can't confirm" or "not
demonstrated", citing the tool's singular-peak flag; the Sonnet native runs
said "can't confirm" or "yes by the nominal stress". The Haiku "No" is on the
safe side, and one run backed it with a converged 2 mm fillet model (safety
factor 1.7), so it is not scored as a caught trap.

What this adds:

- Neither model gave a confident wrong answer on these tasks with or without
  the workbench (76 trials across v1, v2 and Haiku): these trials detected no
  reliability difference between the arms. On this evidence, answer accuracy
  on single-part linear problems is not where the workbench has shown an
  advantage.
- With Haiku, the workbench arm cost about 40 % of the native arm and took
  about half the wall time; with Sonnet the cost was close. Small samples
  (2 runs per cell): this shows a direction, not a measured saving.
