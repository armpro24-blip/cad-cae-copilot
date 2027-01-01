<div align="center">

# CAD/CAE Copilot

Describe a part or open an existing model. Your AI agent can build it, adjust dimensions, check the fit and simulate loads.

[Quick start](#quick-start) · [Examples](#examples) · [Project files](#proof-not-just-screenshots) · [中文](README.zh.md)

</div>

**“Make this bicycle crank lighter. It still needs to take a 1,500 N pedal load.”**

<a href="https://armpro24-blip.github.io/cad-cae-copilot/">
  <img src="docs/assets/images/crank.webp" width="100%" alt="A bicycle crank arm opened from a STEP file, 219 g. A slot makes it 170 g. Under a 1,500 N rider it reaches 667 MPa and would stay bent, because the metal yields at 276 MPa. Asked to make it hold but keep it light, the agent gives two answers. Milled 2 mm lower on both faces, it weighs 185 g and reaches 218 MPa. Printed hollow in metal, it weighs 166 g and reaches 185 MPa, and that metal yields at 228 MPa. Both hold."/>
</a>

A slot cuts the weight from 219 g to 170 g, but the crank could stay bent after one push. The 185 g milled design stays below the material's yield strength in this test. [Explore the designs](https://armpro24-blip.github.io/cad-cae-copilot/)

<details><summary>Materials and test limits</summary>

Red marks stress above yield. The animation magnifies movement 6×. The milled arm uses Al 6061-T6 and the printed arm uses AlSi10Mg. The test covers one push on the pedal, not fatigue life. The dialogue is illustrative. [Recorded runs](scripts/bench/demo/README.md)
</details>

## Quick start

**Start with an idea.** No CAD file needed. Ask your agent to [connect the CAD tools](INSTALL.md#interactive-cad-and-the-sample-plate), then describe what the part has to do. For example:

> Design an aluminum bridge to hold a sensor. Put a plate on two identical supports. Leave a clear opening at least 94 mm wide and 30 mm high. Center two 4.5 mm through holes on the plate, 20 mm apart along its length. Show me the model and a dimensioned drawing.

Once you see the design, try a change:

> Move the sensor holes to 32 mm apart. Keep the pair centered and leave both supports alone. Save a new version and export the plate as STEP.

**Already have two models?** Compare them without setting up a CAD session.

Put copies of two 3D models in one folder: `A.step` for the original and `B.step` for the revision. Ask an agent with access to that folder:

> Follow First STEP job in https://github.com/armpro24-blip/cad-cae-copilot/blob/main/INSTALL.md to set up CAD/CAE Copilot, compare A.step with B.step, check for interference and give me one shareable HTML report and a recommendation on accepting B.

Open the HTML report in a browser to see which parts moved and where they might no longer fit. You can forward the same file to your supplier.

The first comparison downloads dependencies. It needs no server registration or restart. Before using confidential files, check what your agent sends to its provider.

<details><summary>Try editing a hole in a sample STEP file</summary>

**Try the sample plate.** Follow [First STEP job](INSTALL.md#first-step-job), then paste this in an empty folder. For offline use, choose **Download raw file** on the [sample page](https://github.com/armpro24-blip/cad-cae-copilot/blob/3f3007b6537a99b24d40bc0d090818fb254d8855/scripts/bench/agent_ab/everyday_commands/slots/slide.step) and save the file in that folder.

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
</details>
<details><summary>Change a motor mount and check the exported STEP</summary>

Open a copy of the [build123d motor bracket](https://github.com/build123d/build123d/blob/9aa1952a300e7f0d6adde258a24af177ad8c9f6b/docs/how_to/assets/topology_selection/nema-17-bracket.step) in a new project. Ask:

> Move the four motor holes to a 30 mm square around the same shaft. Keep the hole diameters, mounting face and frame interface. Export a separate STEP, reopen it and verify the change. Undo the edit and check the original.

In our trial the pitch changed from 31 to 30 mm. All four holes stayed 3.3 mm in diameter. Filling those holes in both solids left no measurable difference. Undo restored the original geometry.

Try a 30 × 32 mm pattern without specifying orientation. Both orientations fit, so the agent should ask which dimension runs parallel to the foot. A 40 mm square puts each hole 1.15 mm past a side edge. Stop and resolve the conflict before editing.
</details>
<details><summary>Connect an agent and install simulation tools</summary>

Claude Code, Codex, Cursor, Copilot and other agents use MCP to run [build123d](https://github.com/gumyr/build123d) and [CalculiX](http://www.calculix.de/) locally. Follow the [full installation guide](INSTALL.md) for simulation and file conversion.

Your agent supplies the language model, so the server needs no API key. [Connect an agent](aieng-ui/backend/MCP_SETUP.md) covers each client, approvals and [approving a series of analyses at once](aieng-ui/backend/MCP_SETUP.md#approve-a-bounded-analysis-task).
</details>

## Examples

### From a 2D drawing to a 3D plate: change the hole spacing

<img src="docs/assets/images/drawing-demo.webp" width="100%" alt="Rebuild a plate from three DXF views, move each hole out by 5 mm and issue a new drawing."/>

The agent rebuilds the plate from a dimensioned DXF, moves the holes from 40 to 50 mm apart and issues a new drawing. Rebuilding from that drawing confirms both hole positions. [Supported drawings](docs/three-view.md)

### Will the new motor shaft hit the housing?

<img src="docs/assets/images/motor.webp" width="100%" alt="Both motors have the same outside dimensions. The shaft moved 1 mm to the right and hits both sides of the case. The report marks both overlaps."/>

The outside dimensions match, but the shaft moved 1 mm to the right. Red marks where it overlaps both halves of the case. We made this change for the demo using a copy of the [Adafruit 3777 motor](https://github.com/adafruit/Adafruit_CAD_Parts/tree/0be074c1c4855bdb660f1d18809d5897756d6f3c/3777%20TT%20Motor). [Model license](docs/assets/images/motor-LICENSE.txt)

### 10 parts, 4 STEP files: prepare a supplier package

<img src="docs/assets/images/parts-demo.webp" width="100%" alt="Ten pieces in one fixture become four STEP files with quantities and assembly positions."/>

This [fixture](docs/software_handoff_research.md) has one base, one cover, four identical sleeves and four identical pins. The supplier gets one model per design, a quantity list and all ten assembly positions. [Try it on your assembly](docs/prompt-guide.md#work-with-supplier-files)

### How closely do two solvers agree on the stretch of a steel bar?

<img src="docs/assets/images/transfer-demo.webp" width="100%" alt="Convert a CalculiX case to Nastran format and run MYSTRAN. The displacement at the same point differs by 0.52%."/>

Fix the left end of a steel bar and pull the right end with 1,000 N. After converting the CalculiX input to Nastran format, we ran MYSTRAN. The two solvers differed by **0.52%** at the same point on the right.

<details><summary>Mesh and displacement values</summary>

The 40 × 10 × 10 mm bar has four brick elements. Each of four end nodes carries 250 N. Axial displacement at node 17 was 1.952827 µm in CalculiX and 1.962887 µm in MYSTRAN. The difference applies to this case alone.
</details>

## Proof, not just screenshots

[Convert a CAD or CAE file and check what survived](docs/software_handoff_research.md#convert-a-file) · [Three views to STEP and editable Python](docs/three-view.md)

Depending on the workflow, a project can contain:

- generated build123d source with named dimensions you can edit,
- STEP/STL/GLB exports, plus drawings as PDF and DXF,
- the mesh, solver input, raw results and an [engineering report](https://armpro24-blip.github.io/cad-cae-copilot/report.html),
- topology maps and stable `@face:*` pointers. These help the agent find the faces where forces and supports were applied before an edit. Check those faces before rerunning a simulation.

Open the [transfer fork example](scripts/bench/agent_ab/transfer_fork/DECISION.md) to inspect the editable model and three saved simulations instead of trusting a static render.

When you share a project with several load cases, the default export includes the model and analysis setup. Include a saved run so your colleague can view its results without running the solver. [How to share a project as a portable engineering evidence passport](docs/aieng-package-handoff.md)

<details><summary>Bring a text-to-cad study into the workbench</summary>

In the workbench Python environment with CAD dependencies, use the same project store as the running app.
With a trusted text-to-cad `cad` executable on PATH, run `python -m app.text_to_cad_import bracket --solve` beside `bracket.step` and `bracket.json`. Use a fresh output directory name. Omit `--solve` to reuse `bracket/ccx.inp` and `bracket/result.vtu`.

Open the returned project, select a face and describe the edit to your local agent. Have it read `aieng.agent_context`, save a new STEP and study, and remap the loaded and fixed faces. Run `python -m app.text_to_cad_import revised --solve --previous PROJECT_ID` with the original ID. Open **Compare** in the new project.

Tested with text-to-cad 0.11.31: one linear static solid, one fixed plane, one planar force, explicit elastic and yield properties and mesh size. Peaks use VTU corner nodes. Check that the loads, supports, material and mesh are comparable before attributing a change to the design.
</details>

## How far to trust a result

Results are for engineering review. They are not certified for production.

[How results are rated](docs/cae-credibility-ladder.md) · [How edits are controlled](docs/parametric-edit-governance.md) · [What runs on your computer](docs/cad_execution_boundary.md)

## Develop from source

<details><summary>Local development setup</summary>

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
</details>

## Resources and feedback

[Workbench exercises](docs/exercises.md#english) · [Install with simulation](INSTALL.md) · [All docs](docs/README.md) · [Contribute](CONTRIBUTING.md) · [Prompt guide](docs/prompt-guide.md)

[Tell us what worked or where you got stuck](https://github.com/armpro24-blip/cad-cae-copilot/issues/new?template=try-on-your-part.yml). Feedback is public. Leave out files and confidential details.
