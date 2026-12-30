<div align="center">

# CAD/CAE Copilot

### Say what you need. Your agent does the CAD and the simulation.

<a href="https://armpro24-blip.github.io/cad-cae-copilot/">
  <img src="docs/assets/images/say-it.gif" width="100%" alt="Five sentences build an L-bracket: make it, thicken the base, open the holes, add a rib, bolt it down and pull with 800 N. A sixth asks for a check. The top moves 0.101 mm, the agent thickens the wall, and the second check gives 0.068 mm against a 0.08 mm limit."/>
</a>

**[See it in your browser](https://armpro24-blip.github.io/cad-cae-copilot/)** · [Quick start](#quick-start) · [What to say](docs/prompt-guide.md) · [中文](README.zh.md)

</div>

You describe the part, the load or the change in plain words. Claude Code, Codex, Cursor, Copilot or another MCP agent does the modeling with [build123d](https://github.com/gumyr/build123d) and the simulation with [CalculiX](http://www.calculix.de/). You get real STEP files and solver results. CAD and simulation run locally. A cloud agent may send tool results to its provider.

<sub>The geometry and numbers above come from [recorded runs](scripts/bench/demo/README.md). The sentences were written for the demo. Movement is drawn 100 times larger.</sub>

## Quick start

**Try it without installing:** [Replay the bracket edit](https://armpro24-blip.github.io/cad-cae-copilot/#operations). Switch between the second and third sentences to see all four holes widen from 9 to 11 mm. Next, try changing one hole on the sample plate or your own STEP.

**1. Edit STEP files.** Paste this into your agent to install from `main`. The sample needs no simulation solver.

```text
Install CAD/CAE Copilot from https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md
I only need STEP editing. Use [cad] instead of [full] and omit the --with option for cad-ccx.
Pass --cad-tool-surface to aieng-workbench-mcp for both the doctor and registration.
Expect [SKIP] solver. Keep the other checks. After restart, try the README sample plate instead of the beam simulation.
```

<details>
<summary>Need simulation too? Install with CalculiX instead</summary>

```text
Install the CAD/CAE Copilot MCP server by following
https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md
```

It installs the server and the CalculiX solver, connects them to your agent, and asks before anything that needs administrator rights. You can also follow [INSTALL.md](INSTALL.md) by hand.

</details>

<details>
<summary>Already using alpha.7?</summary>

For the **Unsaved proposal** preview in step 2, use `main`. Use the install prompt on the [alpha.7 release page](https://github.com/armpro24-blip/cad-cae-copilot/releases/tag/v0.1.0-alpha.7) to open and measure STEP files without the preview. The two `.whl` files alone omit the CAD engine.

</details>

**2. Try the sample plate.** Restart your agent in an empty folder and paste this once. For offline use, choose **Download raw file** on the [sample page](https://github.com/armpro24-blip/cad-cae-copilot/blob/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step) and save the file in that folder.

```text
If slide.step is missing, download it from
https://raw.githubusercontent.com/armpro24-blip/cad-cae-copilot/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step
Never overwrite a file. Stop unless the SHA-256 of slide.step matches
67eb6df56f4a0a25f4ece43035ff521100a36ea0cd0ee6c3b69a64f1f944cac5
Import slide.step into a new project and open the workbench. Report solid count and XYZ dimensions in mm.
Preview widening just the mounting through hole at X=96 Y=22 mm to 8.6 mm.
Keep its counterbore and everything else unchanged. Do not save.
Report both diameters. Check whether an 8.6 mm pin passes through the entire part along the axis. Contact is OK.
```

Expect one solid, 120 × 72 × 8 mm. The bore widens from 8 to 8.6 mm. The counterbore stays at 14 mm. The pin passes at nominal dimensions with zero clearance.

You can read the dimensions and passage check in chat. In the workbench, look for **Unsaved proposal**. The 3D view still shows the saved part.

**3. Try your own STEP.** CAD runs locally, but your agent's provider may receive dimensions. If sharing is unclear, use the sample. Otherwise restart your agent in a new folder containing one STEP copy and send:

```text
Import the only STEP file in this folder into a new project and open the workbench.
Report the solid count and overall X, Y and Z dimensions in mm.
Leave the geometry and source file unchanged.
```

Use **one tab per project**. Another tab can change the shared selection while this tab still highlights the old hole. After a reload, select again.

Zoom in, click the inner wall and wait for **Selection shared for this project**. Keep the hole selected. In the **chat that opened the project**, describe its location and replace **4.4 mm** with your target diameter:

```text
Preview widening this through hole to 4.4 mm. Keep any counterbore and everything else unchanged.
Report the old and new diameters. Check that a pin of the new diameter passes all the way through, allowing contact.
If the selection is unclear, ask me to point again. Do not save.
```

**New chat?** Enter the request in **Goal**, click **Copy task for agent** and paste the full task into the chat. It includes the project ID and selected face.

Before saving, check that **Unsaved proposal** marks the intended hole.

To keep the change, tell your agent: "Validate the exact edit on its own, without comparison code. Stop if it fails or differs from the preview. Otherwise apply it to the project and keep the original STEP file intact."

**Hand off the saved part.** When the project contains both the original and edited STEP, choose **Export → STEP + change list (ZIP)**. Send the ZIP to your colleague. It contains the saved `model.step` and a partial comparison in `model.changes.md`. Loads and simulation results stay in the project. Check fit on the model: a wider hole can still have a narrow ledge inside.

<details>
<summary>Which simulation matches the STEP I received?</summary>

Ask for the `.aieng` project with the saved runs. Give your agent copies of the project and the separate STEP file:

> Which run matches the STEP I received? Skip solving. Compare the STEP file's SHA-256 with the record for each saved run. List the loads and restraints. If the hashes differ, remeasure key dimensions and separate confirmed differences from unresolved ones. What evidence is still missing for sign-off?

A re-export can change the hash. An exact match identifies the file used for the run, but you still need to check the load case and convergence.

</details>

<details>
<summary>Received an .aieng project and need the previous geometry?</summary>

Undo history stays in the sender's workspace. Ask your agent:

> Keep the received project intact. Show which STEP matches the revision immediately before the last edit and how you know. Check the last edit and match STEP hashes against the geometry revisions in saved solver inputs, if available. If unsure, stop and tell me what to request from the sender. Otherwise export that STEP using a new filename without a folder prefix. Verify its hash, open it in a new project and remeasure the changed dimension.

The original STEP can be several edits behind. A new STEP import recovers geometry only. Ask the sender for a saved copy of the earlier project if you also need its loads or results.

</details>

<details>
<summary>Next challenge: extend both slots on the plate</summary>

**Sample edit:** Start in an empty folder and paste the prompt below. If your agent is offline, [download slide.step](scripts/bench/agent_ab/everyday_commands/slots/slide.step) into the folder first.

```text
If slide.step is missing, download it from
https://raw.githubusercontent.com/armpro24-blip/cad-cae-copilot/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step
Import it into a new project. Preview extending both slots 14 mm toward +X.
Keep the left ends, widths, rounded ends and mounting holes unchanged.
Including counterbores, where is the thinnest wall between slots and holes
before and after? Give both thicknesses. Don't save the edit.
```

The minimum thickness drops from **6.97 mm** at the left ends to **4.76 mm** between the upper slot and the upper-right counterbore. [Try the same plate with manufacturing tolerances](scripts/bench/agent_ab/everyday_commands/slots/README.md).

</details>

<details>
<summary>Prefer a simulation? Try a beam under two loads</summary>

```text
Model a solid 6061-T6 aluminium beam, 200 mm long, 20 mm wide and 10 mm tall.
Clamp one end. Apply a total of 100 N uniformly downward across the opposite end face.
Ignore gravity. Solve and report the vertical deflection at the free end.
```

Review the modeling plan and solver permissions. Expect about **2.3 mm downward** at the free end. If you get about 0.58 mm, check whether the 20 mm side is vertical.

Then ask:

```text
Change only the total load to 80 N. Compare both runs against a 2.0 mm deflection limit and tell me which passes. Keep both results for review.
```

Check the largest downward deflection at the free end. Expect about 2.30 mm at 100 N (fails) and 1.84 mm at 80 N (passes).

</details>

Tried your own part? [Tell us what worked or where you got stuck](https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml). Feedback is public. Leave out files and confidential details.

## What you can ask for

| | Say, for example |
| :--- | :--- |
| **Model** | "Make an L-bracket, 120 × 80 × 80 mm, 8 mm thick, with four 9 mm holes." |
| **Change** | "Make the wall 12 mm thick." "Undo that." [Try moving two STEP holes](docs/prompt-guide.md#move-two-holes-on-an-imported-step) |
| **Measure a STEP file** | "Measure the diameters and center spacing of the two mounting holes on the front face. Leave the file unchanged and skip project creation." |
| **[Compare two STEP files](docs/prompt-guide.md#will-the-revised-flange-fit)** | "Will the supplier's revised flange still fit the six pins on our fixture?" |
| **[Design within limits](docs/prompt-guide.md#how-far-can-one-pin-travel-through-both-slots)** | "Can the pin move 4 mm each way? If not, show me the longest travel that fits." |
| **[Check assembly access](docs/prompt-guide.md#can-the-ring-reach-the-groove)** | "Can this ring slide into the groove? If blocked, show me the smallest cut." |
| **Standard parts** | "Insert an M8 bolt and list the parts." |
| **Simulate** | "Fix the bottom, put 25 N·m on the shaft end, include its own weight." |
| **Optimize** | "Find the lightest thickness that moves 0.58 mm at most." |
| **Hand over** | "Make a drawing and write the report." |

Ordinary words such as "bottom", "bolt holes" or "the top of the rib" are enough to say where a part is held and loaded. If two faces fit, the agent asks you which one you mean. The [phrase guide](docs/prompt-guide.md) has more examples.

## Point at what you mean

The workbench shows the model, loads and results in your browser. Three questions stay in view: did it solve, can the result be trusted, and does the design pass?

<img src="docs/assets/images/workbench.webp" width="100%" alt="The workbench with a solved bracket. Loads and supports are listed on the left, coloured movement fills the middle, the task for the agent is on the right. The bottom bar reads: solved, trusted with reservations, 1 of 1 pass."/>

Click a hole and tell your agent "make this 13 mm". The workbench marks the faces that changed and states the old and new size. You can undo the edit in the same workspace while its snapshot is available.

<table>
  <tr>
    <td width="50%"><img src="docs/assets/images/point.webp" width="100%" alt="One bolt hole of the bracket is selected and outlined in blue."/></td>
    <td width="50%"><img src="docs/assets/images/changed.webp" width="100%" alt="The hole is larger. Changed faces are tinted, and a note reads: bracket, diameter 11 to 13 mm."/></td>
  </tr>
  <tr>
    <td align="center">Select a hole</td>
    <td align="center">See what the edit changed</td>
  </tr>
</table>

## Give it a goal

> Remove 40% of the mass from this gripper plate. Under 600 N it may move 0.10 mm at most.

<table>
  <tr>
    <td width="33%"><img src="demo/before.webp" width="100%" alt="A rectangular aluminium plate drilled for four cups and a central hub."/></td>
    <td width="33%"><img src="demo/after.webp" width="100%" alt="Two diagonal arms connect opposite cup holes through the hub."/></td>
    <td width="33%"><img src="demo/field.webp" width="100%" alt="Movement rises from zero at the fixed hub to its peak at the outer edge of the more heavily loaded arms."/></td>
  </tr>
  <tr>
    <td align="center"><strong>698 g</strong><br>The drilled plate</td>
    <td align="center"><strong>399 g</strong><br>Mounting rings keep their full thickness</td>
    <td align="center"><strong>0.0841 / 0.0843 mm</strong><br>Peak displacement (coarse / fine)</td>
  </tr>
</table>

The calculation assumes a rigid hub. Strength, fatigue and mount flexibility still need review. [Check the results](scripts/bench/agent_ab/step_handover/robot_plate/README.md) or [download the solved project](https://github.com/armpro24-blip/cad-cae-copilot/raw/refs/heads/main/docs/assets/gripper/carrier.aieng).

<details>
<summary>Would it pass a tighter limit? Check without solving again</summary>

Give your connected agent access to the downloaded file and ask:

```text
Open carrier.aieng in a new project. Without solving again, check the 600 N load and the peak displacement on each saved mesh. Do both meet 0.10 mm? What if the limit were 0.0842 mm?
```

**Expected result:** Both meshes pass at 0.10 mm. At 0.0842 mm the coarse mesh passes (0.084089 mm) and the finer mesh fails (0.084302 mm). Check convergence before accepting the tighter limit.

</details>

<details>
<summary>More worked examples</summary>

- [How far can you extend two slots while keeping 4 mm of material?](scripts/bench/agent_ab/everyday_commands/slots/README.md) Try the STEP task in English or Chinese.
- [Cut 12.5% of the mass from a real STEP part](scripts/bench/agent_ab/step_handover/README.md) and check the answer with one solve.
- [Three blind design trials](scripts/bench/agent_ab/step_handover/blind_suite/README.md), including a lighter part that missed the convergence check.
- [Which load governs each side of a post?](scripts/bench/agent_ab/step_handover/case_trial/README.md)
- [Why a lighter pull fixture was rejected](scripts/bench/agent_ab/step_handover/pull_fixture/README.md), beside [a lighter tie that passed](scripts/bench/agent_ab/step_handover/edit_control/README.md).
- [Can the old bushes fit the revised plate?](scripts/bench/agent_ab/everyday_commands/bushes/README.md)
- [Why keep the original plate when a wider opening saves 10.7 g?](scripts/bench/agent_ab/step_handover/window_plate/README.md)
- [Can another engineer audit a design from its package alone?](scripts/bench/agent_ab/step_handover/package_audit/README.md)
- [A solved cantilever from start to report](docs/cad-cae-value-demo.md)

</details>

## Proof, not just screenshots

<img src="docs/assets/images/drawing.webp" width="100%" alt="An automatic A3 drawing of the bracket with three views, an isometric view, dimensions, a hole callout for four 11 mm through holes and a title block. It lists one slanted face without a dimension and says: check before manufacture."/>

The drawing comes from the model and is redrawn when the model changes. It also lists what it could not dimension. Depending on the workflow, a project can contain:

- generated build123d source with named dimensions you can edit,
- STEP/STL/GLB exports, plus drawings as PDF and DXF,
- the mesh, solver input, raw results and an [engineering report](https://armpro24-blip.github.io/cad-cae-copilot/report.html),
- topology maps and stable `@face:*` pointers, so a load stays on its face after most edits.

A full `.aieng` project can serve as a portable engineering evidence passport. Open the [transfer fork decision](scripts/bench/agent_ab/transfer_fork/DECISION.md) to check three archived runs against the editable model instead of trusting a static render.

A multi-load export carries geometry and check conditions by default. Include one retained run to let a colleague recheck the fields without solving. See [what to send and how to verify it](docs/aieng-package-handoff.md).

## How far to trust a result

Results are for engineering review. They are not certified for production.

- **Old results are marked.** After an edit, earlier results read as outdated until you solve again.
- **Weak results are flagged.** A mesh too coarse to trust lowers the rating of its result. A stress peak at a sharp corner is reported as unreliable.
- **Recommendations can be withdrawn.** The 8 mm beam passed the specified 100 N load at 0.558 mm. An extra check at 110 N tilted 5° gave 0.611 mm, above the 0.58 mm limit. The agent withdrew its recommendation pending confirmation of the service load.
- **The solver path is tested.** CI compares CalculiX results with [closed-form references](aieng/benchmarks/datasets/analytical_fea) within stated tolerances.

**Supported:** linear static, modal, linear buckling, steady-state heat and one-way thermal stress with steady or time-varying prescribed temperatures.

**Not supported:** fatigue and durability. There is nowhere to enter cycles or a required life. General assemblies use simplified joints without contact or bolt preload. 3D topology optimization is experimental, and converting meshes to CAD works best on flat and cylindrical shapes.

[How results are rated](docs/cae-credibility-ladder.md) · [How edits are controlled](docs/parametric-edit-governance.md) · [What runs on your computer](docs/cad_execution_boundary.md)

## How it works

```mermaid
flowchart TB
    you(["You"]) -->|"a sentence"| agent["Your agent"]
    agent -->|"MCP"| tools["CAD/CAE Copilot"]
    tools --> cad["build123d<br/>geometry"]
    tools --> cae["Gmsh + CalculiX<br/>simulation"]
    cad --> file[(".aieng project")]
    cae --> file
    file --> bench["Workbench"]
    bench -->|"what you click"| agent
```

Your agent supplies the language model, so the server needs no API key. [Connect an agent](aieng-ui/backend/MCP_SETUP.md) covers each client, approvals and [approving a series of analyses at once](aieng-ui/backend/MCP_SETUP.md#approve-a-bounded-analysis-task).

## Develop from source

Use this to change the workbench or the server. You need Node.js and a conda environment named `aieng311`. New simulations also need [CalculiX](INSTALL.md#3-install-the-calculix-solver-ccx). Saved results open without it.

```bash
git clone https://github.com/armpro24-blip/cad-cae-copilot.git
cd cad-cae-copilot
conda create -n aieng311 python=3.11 -y
conda activate aieng311
python -m pip install -e ./aieng -e "./aieng-ui/backend[cad]"
python scripts/dev.py
```

Open `http://localhost:5173`. The backend runs at `http://127.0.0.1:8000`, and Ctrl+C stops both. Claude Code connects through the repository's `.mcp.json`. For another environment name, see [MCP_SETUP.md](aieng-ui/backend/MCP_SETUP.md).

<details>
<summary>Other ways to start, and tests</summary>

```bash
make dev                                             # macOS, Linux, WSL
.\dev.ps1                                            # Windows PowerShell
BACKEND_PORT=8080 FRONTEND_PORT=3000 make dev        # other ports
make backend                                         # backend only
make frontend                                        # workbench only
cd aieng-ui/backend && python -m pytest              # backend tests
```

</details>

## Find your way around

| | |
| :--- | :--- |
| [Phrase guide](docs/prompt-guide.md) | Sentences that work, and a full specification to copy |
| [Connect an agent](aieng-ui/backend/MCP_SETUP.md) | Setup for Claude Code, Codex, Copilot, Cursor and Cline |
| [AGENTS.md](AGENTS.md) | The guide agents read: tools, rules and workflows |
| [Engineering scenarios](docs/canonical_engineering_scenarios.md) | Reproducible cases with commands and results |
| [Showcase](aieng/docs/showcase_gallery.md) | Topology optimization, mesh to CAD, assemblies and design studies |
| [All documentation](docs/README.md) | The full index |

`aieng-ui/` holds the backend, MCP server and workbench. `aieng/` holds the project file format and its checks. `aieng-agent-skills/` teaches agents how to use both.

Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains how to test a change.
