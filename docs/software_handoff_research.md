# Exporting to other CAD and CAE programs: what exists

Checked on 2026-12-31. The question was whether an existing converter could replace our own export code, and how to test an export without a commercial licence.

## Convert a file

Ask your local agent: **Convert this part to STEP. Tell me which solids touch and which ones have a gap.** For an analysis: **Convert this input to Nastran. Keep my supports and loads. Stop and tell me if anything would be dropped.**

The agent calls `aieng.convert_file` with an absolute `source_path` and a `target`. Read the returned target, file list and warnings. The [delivery tests](../aieng-ui/backend/tests/test_analysis_convert.py) check that each result and its README go into a new folder beside the source. If asked, choose the load case or decide whether to omit the named items. Never approve omissions automatically.

| Goal | Use and limits | Check |
|---|---|---|
| Exchange solids | Target `step`. Built-in IGES (.igs/.iges), BREP (.brep/.brp, mm assumed) and FreeCAD (.FCStd). Only an unreadable FreeCAD input can try cadmpeg as a fallback. | [Reader and STEP tests](../aieng-ui/backend/tests/test_cad_convert.py), [six real parts](https://github.com/armpro24-blip/cad-cae-copilot/pull/1270) |
| Keep simple dimensions editable | Target `freecad`, source .step/.stp. The tool looks for one FreeCADCmd in standard installation locations. For multiple, missing or uncertain installations, set `FREECAD_CMD` to the absolute path of a trusted FreeCADCmd executable. System add-ons can load during startup. The tool rebuilds an axis-aligned box with up to 32 parallel cylindrical through holes. For holes along X, Y or Z, change Stock.Length, Stock.Width or Stock.Height respectively. The cuts follow that dimension. Hole centres stay at absolute coordinates in the other two directions. The delivery checks identify the STEP revision by SHA-256. After reopening the new document, FreeCAD reports the centre and diameter of each through hole in mm, plus centre distance for a pair. This measures a new model, not the original design history. If FreeCAD is unavailable, the checked STEP can still report complete vertical bore walls spanning the stock. These measurements come from STEP, not a native document. If only checked STEP is available, the returned target is `step`; see the first warning. | [FreeCAD 1.1 edit and blind-hole tests](../aieng-ui/backend/tests/test_freecad_editable.py), [reopening results](https://github.com/armpro24-blip/cad-cae-copilot/pull/1276) |
| Move a solid analysis | Targets `abaqus`, `ansys`, `calculix` or `nastran`. The Ansys handoff uses a flat input deck. Check separate mesh pieces, bonds, material, forces and restraints. Confirm source units. | [Mesh, bonded interfaces and readback](../aieng-ui/backend/tests/test_analysis_convert.py) |
| Locate a loaded or held region | Read `surface_checks` for node bounds and approximate mesh area in squared source units. A nodal force does not identify a face. | [Patch checks](https://github.com/armpro24-blip/cad-cae-copilot/pull/1272): cube faces at Z=0 and Z=10, area 100 each. MYSTRAN rejected the cube pressure syntax. |

### Split a STEP assembly for supplier review

Ask: **Give me a STEP for each part, the quantities and positions, and third-angle preview drawings.** Use `target=parts`. Omit `parts_projection` for STEP only. Choose `first_angle` or `third_angle` for PDF and DXF drafts. Check the warnings and dimensions before sharing. The DXFs show drawing views, not cutting paths.

Inside `parts.zip`, match each local STEP to its quantity in `parts.csv`. The identifiers apply to this export only. Repeated references share one file. Separate definitions stay separate even if their names match. Each path in `placements.json` has a 3 × 4 matrix. Multiply it by local [x, y, z, 1] to get assembly coordinates in mm.

Use a self-contained STEP with one assembly root and explicit rigid placements. A part can contain several solids. Count instances from the manifest, not from solid bodies. For example, the [SatNOGS bearing assembly](https://github.com/Kqzz/satnogs-rotator-step/blob/b70bf14a127c930b6f97c42259fee99871e829a7/subassemblies/A1031-1_bearing_side.step) split into 8 part definitions, 27 placements and 29 solids after reassembly. Keep the CSV identifiers because individual STEP files can have generic root names.

Limits: 16 MiB input, 64 definitions, 512 occurrences, drawings for up to eight definitions. Check materials, tolerances and supplier numbers separately. The package omits mates and feature history.

The crank and vice below yielded 6 definitions in 29 positions and 10 in 16. The [FreeCAD nested assembly](https://github.com/FreeCAD/FreeCAD/blob/1a873a40628015bbe432133480b8b63f060e6f46/data/tests/Step/as1-ac-214.stp) yielded one plate, two brackets, six bolts, eight nuts and one rod. The first bolt in the second bracket mapped to (25, 75, 31.5) mm. We checked these exports with OpenCASCADE. Commercial CAD import remains untested.

### Match a supplier STEP to an existing mount

When `target=freecad` returns the checked STEP instead of an editable rebuild, inspect `checks`. Four complete, equal-diameter cylindrical bore walls with the same axial interval and axis-aligned rectangular centres give two pitches and a centre. The interval describes the measured wall, not usable thread depth. The tool does not infer a thread or choose a mounting face.

On [Pololu motor 1209](https://www.pololu.com/product/1209/resources), both ends have a 26 mm square pattern. The shaft side has 3 mm cylindrical walls, the rear 5 mm. Check the shaft, pilot and mating plane before editing the mount. Align the actual solids flush and check both the screw axes and interference. A correct pitch can still leave the pilot root touching the bore edge.

### Edit lengths and sketch constraints in an existing FreeCAD document

Use a local MCP client that asks for approval. Before starting the server, set `AIENG_FREECAD_DOCUMENT` to the absolute path of one trusted, self-contained FCStd file. Set `FREECAD_CMD` as above if needed. The desktop executable must be beside FreeCADCmd. A separate profile is not a security sandbox.

Call `cad_document_dimension` with `{}` to open a temporary copy in a new FreeCAD window. Pick positive lengths from `dimensions`. A sketch row identifies a driving distance, radius or diameter by `kind` and the exact `property` to send. Leave linked values to FreeCAD. If two rows could describe the requested hole, ask which one to change.

For a spreadsheet-driven model, look for `kind: Spreadsheet`. The alias (`name`) can point directly to the source or through one same-sheet reference (`via`). Plain numbers require a matching length target. A positive millimetre literal such as `31 mm` can also feed an expression such as half the mounting pitch. `drives` lists matching expression references, not a complete dependency graph. Submit the returned `property` (for example, `cells.J15`), never a formula or a guessed address.

Check the active configuration and the saved geometry. The tool preserves units and leaves formulas intact. It does not invert equations or update drawing notes, motor labels or unreferenced specification cells.

If recomputing the original spreadsheet model changes its solid volume, the tool stops before editing. Check the original in its authoring version. A matching volume alone does not establish that the geometry is unchanged.

Submit one batch of up to 12 distinct targets within five minutes. For example, on a plate where the listed diameter is `Constraints[15]`:

```json
{"session":"<returned session>","changes":[
  {"object":"Sketch","property":"Constraints[15]","mm":6.5},
  {"object":"Pad","property":"Length","mm":5}
]}
```

Use the indices from this inspection only. The original single-length call still works. FreeCAD recomputes, saves a separate revision and reopens it. If the sketch fails to solve, a tracked dimension is wrong or an expression changes, the tool withholds the revision. Check the resulting geometry against the request before delivery. Copy the file at `path` out of temporary storage. If a reply is lost, check with `{}` rather than repeating an edit.

Restart the server for another edit or document. Unset `AIENG_FREECAD_DOCUMENT` to remove this tool.

### Which files drove the changes?

The initial targeted sample had 14 of 25 Abaqus, 18 of 25 Nastran and 24 of 29 Ansys files blocked after case selection. The sample includes regression decks. It measures these files only. Four Abaqus files were blocked on prescribed motion alone. Rigid links in the Nastran sample occurred with other unsupported elements.

For a plain single static step, use `calculix` or `nastran` to retain prescribed translations on solid nodes. The [NovaFEA tension deck](https://github.com/ozil111/NovaFEA/blob/f44636d5d759f4b930621a0171a3fa56f33679f6/test_case/implicit/element/tet10/t03_tension/t03_tension.inp) kept one connected mesh, 125 nodes and 73 nonzero prescribed components. With displacement output requested, all nodal displacement vectors agreed at CalculiX 2.23 print precision. The maximum difference from MYSTRAN 20 was 3.81e-19 or less in source units. [Checks and limits](https://github.com/armpro24-blip/cad-cae-copilot/pull/1268). No commercial solver was used.

## Decision

- Keep `aieng.export_handoff` as our own small writer. The converters tested here lost supports and loads, or failed on our models.
- Test the Nastran export with MYSTRAN, a free solver that reads Nastran files. CI compares a static and a modal file with version 18, the newest Linux wheel on PyPI. That version stops while reading slanted supports, so those two are compared locally with version 20.
- Convert between analysis programs with `aieng.convert_file`. This search found no open-source program that turns Abaqus, Nastran and Ansys files into each other with their loads and supports.
- Use STEP for CAD programs. This search found no open-source writer for native SolidWorks, Creo or NX files.

## Converters

| Tool | Result |
|---|---|
| [meshio](https://github.com/nschloe/meshio) 5.3.5 | Carries the mesh. Material, supports and loads are lost. Writing our quadratic result mesh as Nastran failed. |
| [gmsh](https://gmsh.info) | Writes BDF, UNV and MED with the mesh only. |
| [pyNastran](https://github.com/SteveDoyle2/pyNastran) 1.4.1 | Reads our Nastran files correctly. Its Abaqus-to-Nastran converter failed on a two-material part. The release requires NumPy below 2. |
| [abq2ccx](https://github.com/sandervdbroek/abq2ccx) 1.8.1 | Converts Abaqus to CalculiX, the opposite direction. Its check of our Abaqus file gave 0 warnings. |
| [mapdl-archive](https://github.com/akaszynski/mapdl-archive) 0.5.0 | Offers functions to read Ansys CDB files and to write nodes, elements and components. Not tested with our models. |
| [FEconv](https://github.com/victorsndvg/FEconv), [unv2ccx](https://github.com/calculix/unv2ccx), [FEMIO](https://github.com/ricosjp/femio) | Not tested. The first two describe mesh and field conversion. The FEMIO release needs Python below 3.10. |

## Checks without a commercial licence

[MYSTRAN](https://github.com/MystranSolver/MYSTRANSolver) 20.0.0 (MIT licence) solved our exported Nastran files:

| Models | Agreement with CalculiX |
|---|---|
| 15 earlier static projects, 1,478 to 53,179 nodes | Largest nodal difference: 4.4e-6 of the peak displacement |
| Two-material bracket | 2.3e-6; support force 200 N |
| Hinged holes and a sliding support, 449 equations | 3.6e-6 |
| The same part, first six frequencies | Equal in all seven printed digits |

A sixteenth project had a part that nothing held, so neither solver had a valid answer. Current versions refuse that model before solving.

This confirms that the file can be read and solved by an independent program. Import into a commercial program remains untested.

## Ansys

Ansys documents [which commands its External Model system imports](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/wb_sim/ds_import_mesh_dB_load.html):

- `*BOUNDARY` and `*CLOAD` from Abaqus files are imported as supports and loads.
- `*EQUATION` is absent from that list. The export warns when a support on a slanted or curved face uses it.
- `SPC1` and `FORCE` from Nastran files are imported too, so `analysis.bdf` is a second route into Ansys.
- Step parameters are ignored. A modal analysis must be connected to a Modal system by hand.
- A flat file is required, because [parts and assemblies are not supported](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/wb_sim/ds_external_model_import_files.html). Our export is flat.

## From native CAD files to STEP

`aieng.convert_file` with the target `step` can turn a native part into a STEP file. [cadmpeg](https://github.com/cadmpeg/cadmpeg) (Apache-2.0) reads proprietary parts. It is a separate program that users install when they need it. OpenCASCADE then checks the written file:

- The file must hold closed, valid solids, and every face must be drawable. A solid that fails is repaired once.
- SolidWorks and CATIA store the shape they drew in their files. The solid must match it.
- The size, the volume, and pairs of solids that touch, overlap or almost touch are listed.

A file that fails is refused. On 2026-12-31, version 0.7.19 gave these results:

| Files | Delivered |
|---|---|
| 66 public SolidWorks parts | 62 |
| NIST test parts from SolidWorks 2018, 11 files | 11 |
| NIST test parts from NX 1980, 11 files | 11 |
| NIST test parts from Inventor 2021, 11 files | 11 |
| NIST test parts from CATIA V5, 14 files | 10 |
| NIST test parts from Creo 4 and 10, 22 files | 12 |
| Public files from Inventor, Fusion and CATIA, 55 files | 49 |

The delivered SolidWorks parts agree with the STEP files of their authors, except five. For these five, the stored shape and a second reader, [sldprt2step](https://github.com/BlinkingSun/sldprt2step), confirm the cadmpeg result. The four refused SolidWorks parts lack geometry or differ from the stored shape.

Three refused CATIA parts have the right volume, but Gmsh cannot mesh them.

### Continuing in CATIA or Abaqus

For an NX part, tell the agent what you need to do next. For example: “I want to enlarge a bore in CATIA. STEP is fine.” The agent can call `aieng.convert_file` with `target="step"` and `handoff="catia_edit"`. Use `catia_view` for inspection, `abaqus_geometry` for geometry import or `abaqus_analysis` to prepare for analysis.

`completed` means the STEP file passed local checks. The accompanying README lists what to check on import. The tool reports `target_run: false`: it did not open CATIA or Abaqus. Confirm the source if all you know is the extension: NX and Creo both use `.prt`.

- **CATIA:** Remeasure the bore after import and check that you can edit its faces. If you need a native file, evaluate an available [NX–CATIA V5 translator](https://www.3ds.com/partners/solutions/100000000000126_PDT00000000552_CATIA_V5_Unigraphics_CADverter). STEP does not restore the original feature tree.
- **Abaqus:** Check the imported geometry before meshing. If the sender uses the [NX associative interface](https://docs.software.vt.edu/abaqusv2025/English/SIMACAECAERefMap/simacae-t-dbsimportpartelysium.htm), they can also supply an Elysium Neutral file. For analysis, confirm only the missing inputs: objective, units, materials, sections, loads, supports, connections and mesh settings. The STEP file contains neither a runnable input deck nor a solved case.

### Native assemblies to STEP

Set `target=step` and give `aieng.convert_file` a `source_path` to a flat directory or ZIP containing one CATProduct and its CATParts (up to 16 part files, 64 instances and 16 MiB total). Use simple filenames and put the files at the root. The converter checks links and revision stamps, converts each part separately and places the solids in OpenCASCADE. Missing parts, conflicting revisions and nested assemblies stop delivery. Check placement in the original software. Mates and colours do not transfer.

Both inputs for the CATIA V5R20 bench vice below reproduced all 16 named placements. Across the 16 solids, the largest difference in bounding coordinates from the author's STEP was under 0.000001 mm. The neighbour check reported 11 overlaps and two gaps. Review these before treating the parts as connected.

A separate SOLIDWORKS crank trial matched all 29 placements and bounds within 0.000001 mm. The reader exposed no reliable part revision link, so the product refuses that bundle. For SOLIDWORKS, Inventor and nested products, export STEP in the originating program. These tests used no commercial application.

#### Why convert individual parts?

Direct cadmpeg 0.7.19 conversion reported success for all five assemblies below, even with `convert INPUT --reject-empty --report report.json -o out.step`. OpenCASCADE found **zero solids in every direct output**.

The linked GitHub revisions pin the inputs. We kept the native files together in their repository layout. For two assemblies we compared STEP files with the authors' exports, counting placed solids, not just distinct parts:

| Input and companion files | Author STEP → cadmpeg STEP |
|---|---|
| [Crank piston](https://github.com/Mehmoodshahidawan8/4-Cylinder-Crank-Shaft-Piston/tree/83bd7224869c4003c134161b11bc7bc27d9f8fa8): `Crank_Piston_Assembly.SLDASM`, all six named SLDPRTs | `Crank Piston Assembly.STEP`: 29 → 0 solids. All 29 placements matched by part name and transform. Instance labels differed, e.g. `NAUO1` vs `Crank_Shaft-1`. |
| [Bench vice](https://github.com/safwanenadah-eng/bench-vice-catia-v5/tree/c1813b3a93668fb861df96dca75073902131ba01): `CAD_Native/Bench Vice Assembly.CATProduct`, ten CATParts matching the ten document IDs | `CAD_STEP/Bench_Vice_Assembly.stp`: 16 → 0 solids. All 16 instance names and placements matched, but the product ID `Set Screw1.1` became `Set Screw1-2`. |

For nested assemblies we had no independent STEP reference. We compared OpenCASCADE's STEP occurrence labels and local transforms with `cadmpeg dump` of the root. This checks what survived export, not whether the reader decoded the native assembly correctly. For each reported placement match, the 3×4 matrix entries differed by less than 10⁻⁸ (translations in mm).

| Input and companion checks | What survived, without solids |
|---|---|
| [Planetary gearbox](https://github.com/alanarzamendi/planetary-gearbox-25-1/tree/3747dd246f8a575ff9c8c5340b34627d77bd8cef): `Assemblies/Planetary_Gearbox_2_stage.SLDASM`. All 40 product names matched filenames, including five subassemblies, 33 parts in `Assemblies/Parts` and the master layout in `Master_Layout`. | All 84 output occurrences had matching names and local transforms in the dump. |
| [Robotic hand](https://github.com/aditya-s3n/RoboticsHand_CAD/tree/c45166123f0d864ad6be20e174792c1ffe6547ae): `TrayAssembly.iam`. All referenced basenames present: two tray IPTs and `ServoMotorAssembly.iam` with three IPTs. Converted separately, each IPT yielded one solid. | Seven numeric instance labels matched ID suffixes and all seven transforms matched. The five servo instances had no children in the STEP. |
| [Helical gear reducer](https://github.com/StefanHoria/Helical-Gear-Reducer/tree/2643c626f15fc228df41ecaee257d343b30bbf38/cad): `cad/Ansamblu H.CATProduct`, all eight CATProducts and 41 CATParts. The eight explicit root document IDs matched five parts and three subassemblies; five other external definitions lacked IDs. | Only 19 occurrences in STEP versus 46 in the dump. All 19 had matching names and transforms. |

Companion checks establish file presence, not successful link resolution. In CATIA we searched companion bytes for the 16-byte identifier before the document ID's hyphen. The reducer's deeper matches were not always unique, so full reference completeness there remains unverified.

## From one analysis program to another

`aieng.convert_file` rewrites an Abaqus, CalculiX, Nastran or Ansys file for one of the other programs. It keeps the mesh, so it needs no CAD part and no solve. The written file is read back and compared with the source before it is delivered.

20 public files were converted for CalculiX and Nastran. Nine were written for Abaqus, six for Nastran and five by Ansys. The converted files were then solved with CalculiX and MYSTRAN, two solvers that share no code.

| Comparison | Largest difference, relative to the peak displacement |
|---|---|
| CalculiX: source and converted file, the two Abaqus files it could read as written | 0 |
| MYSTRAN: source and converted file, one Nastran file with nodal forces | 0 |
| CalculiX and MYSTRAN: seven files with tetrahedra | 1.2e-5 |
| CalculiX and MYSTRAN: four files with 20-node bricks | 0.8 % |
| CalculiX and MYSTRAN: six files with 8-node bricks, static | 15 % |

The two solvers use different brick formulations, which matters most for a thin beam with few bricks. In the modal file, the first four frequencies differ by 1.7 %. The remaining file holds a single wedge, which CalculiX cannot hold still, so it gives no comparison. MYSTRAN does not read pressure on a named element side. For this check, pressure was replaced by the equal forces on nodes.

Parts can also look joined on the screen while their meshes share no nodes. Every conversion counts the separate pieces of the mesh. It warns about nodes of different pieces at the same place and about pieces without a support.

Bonded parts are written as equations between nodes, because contact does not travel. [Ansys](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/wb_sim/ds_import_mesh_dB_contact.html) imports no contact from Nastran files, but it [imports](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/wb_sim/ds_import_mesh_dB_eq.html) `MPC` from Nastran and `*EQUATION` from Abaqus files. Each node of one surface follows the spot it touches on the other, so the two meshes need not match.

| Bonded model | Check | Largest difference |
|---|---|---|
| Two layers with different meshes, 8-node and 20-node bricks | CalculiX: its own `*TIE` and the converted file | 1e-12 |
| The same, as an Ansys contact pair and as an Abaqus `*TIE` | CalculiX, both converted | below 1e-6 |
| `Hongcheng-Gao/EngiWorld` `tie.inp`, `ozil111/NovaFEA` `s64_1.inp` | CalculiX: source and converted file | 0 |
| The two layers | CalculiX and MYSTRAN 20, run locally | 0.1 % to 1.7 % |

In a public Ansys file with 952 bricks, `eigenhari/Traslover-CFD-car` `10x5_mm_plate_solid_185.dat`, all 41 nodes of the bonded pair were connected. That file is a transient analysis, so it is refused as a whole and its result was not compared. Contact that can open or slide and bonds to shells are named as not read.

The tests repeat the comparison with a block of bricks and wedges, for edge forces, pressure and gravity. Source and converted file agree within 1e-5 in CalculiX.

Not tested: opening a converted file in Abaqus, Ansys or a commercial Nastran.

### Static connections to CalculiX

The converter needs a fully read static solid model. Use a separate free reference and at least three non-collinear, unconstrained solid nodes. Distributed loads require equal weights and a reference at the node centroid.

| Input | Tested transfer |
|---|---|
| Ansys COMBIN14 with one translational axis and constant stiffness | SPRING1 to ground. The fixed, unloaded ground node outside the solid drops out. |
| RBE2 (123), node-based kinematic coupling, rigid body with a pin node set, CERIG UXYZ or bonded rigid pilot | CalculiX rigid body |
| One-group RBE3 (123), node-based distributing coupling or APDL RBE3 with a literal node array | Three equations distribute translation. Offsets and applied moments are outside this check. |

Nine small conversions used three tetrahedra under a 12-unit force. All 18 solid displacement components matched MYSTRAN at output precision. The largest absolute difference across nine base reactions was 1.56e-15. MYSTRAN solved the Nastran controls directly. For Ansys and Abaqus the controls were equivalent Nastran models. The six public inputs with grounded springs or remote pilots still failed whole-file conversion, including beam models and a nonlinear case.

### If the material is missing

The agent asks before exporting a mesh without material data. After confirmation, retry `aieng.convert_file` with `mesh_only=true`. The output cannot be solved directly. Assign the material in the destination program. The converter reads back connectivity, named sets, links, supports and loads. It refuses a transfer that would discard an existing material or a set the target cannot represent.

Three Ansys archives that used to stop at the missing material now produce files. The sector mesh retained its 25-node REFINE set in Abaqus format. The Bazis hex went to CalculiX and the four-element stetoskop mesh went to Nastran. None had loads or supports. A separate 24-element test retained five sets, nine held nodes, one equation and a total force of (0, 0, −15). These are file checks, not solver results.

### Read displacement at the same point in two saved results

Ask “How far did the point at (40, 0, 0) move along global X in case 1?” Supply the matching result and input deck for each run. Confirm the units, revision, global frame and physical load case first. Identical node numbers do not establish that two points coincide.

Use `cae.extract_solver_results` with `point_query` alone. An empty object lists the registered readers. For example:

```json
{"point_query":{"model":"bar","revision":"A","case":1,"xyz":[40,0,0],"axis":"X","unit":"mm","result_path":"/work/bar.dat","deck_path":"/work/bar.inp"}}
```

- **CalculiX:** supply DAT and INP. The supported layout has one global node block, one static step and one all-node displacement print at increment 1, time 1.
- **MYSTRAN:** substitute the OP2 and BDF paths. Supply one real SOL 101 displacement case with GRID positions and translations in the basic frame. This reader uses an existing compatible pyNastran installation (tested with 1.4.1 and NumPy 1.24.3). If unavailable, the DAT reader still works.

Both files must be explicit local files, each at most 64 MiB. The optional `provider` restricts the reader. The query requires a unique node at the requested coordinates and returns a signed component in the declared file unit (mm, m or in). It records both file hashes but cannot prove they came from the same run. It neither rescales values nor reruns a solver.

For an INP or BDF handoff, the converter preserves explicit comments such as `** mm N MPa` or `$ m N Pa` as unverified unit information. It also recognizes `in lbf psi`. It does not scale the numbers. Conflicting recognized declarations stop conversion. A point query rejects a length unit that conflicts with a recognized declaration.

After a design change, check the held and loaded regions in `surface_checks`, force totals and connectivity against the intended revision. A valid conversion can still describe a different load case. Match physical locations across meshes, then check reactions and displacement separately.

## Reading files from other programs

Geometry: use the [conversion table](#convert-a-file) for checked STEP delivery. The earlier geometry-only import path, `aieng.convert`, reads IGES, BREP and FreeCAD. Use `aieng.convert_file` with cadmpeg for the proprietary part formats tested above.

Analysis: `cae.setup_static` with `from_file` reads the material, supports and loads of an Abaqus or CalculiX `.inp`, a Nastran `.bdf` or an Ansys `ds.dat` or `.cdb` onto the faces of the imported part.

- Six setups were exported to Abaqus and Nastran, read back and written again for CalculiX on the same mesh. Supports were identical and nodal forces agreed to 1e-8 in 11 of 12 cases. The twelfth is gravity with pressure in Nastran, which our export writes as forces on nodes. It is refused.
- Two hand-written files use other layouts: an Abaqus/CAE assembly in metres and a Nastran model with bricks and case control.
- A hand-written brick model was solved as it is and again through the workbench. The displacements agree within 3 % with each other and with beam theory.

Three documents saved by FreeCAD were read, all from its own `data/examples`:

| Document | Result |
|---|---|
| `FEMExample` | One box, at the position and size of the mesh FreeCAD stored beside it. The part is hidden there because the results are shown, so a hidden part is read when it is the only one. |
| `PartDesignExample` | One screw with 46 faces. Volume, faces and bounds equal FreeCAD's last feature. |
| `AssemblyExample` | 13 linked parts. At all 16 joints FreeCAD recorded, both parts have a cylinder axis through the joint. One link has a nearly self-touching outline, which OpenCASCADE reports as invalid after the STEP export. |

Links to other files, link arrays and scaled links are refused.

Analysis files were tested with 30 public files from GitHub, among them files written by Abaqus/CAE, Femap and Patran. For seven of them the part was rebuilt from the dimensions of the mesh. The file's setup was then read onto it and solved on the workbench's own mesh. The file's own mesh was solved with the same solver for comparison.

| File | Written by | Load | Largest displacement, file's mesh | Workbench |
|---|---|---|---|---|
| `mo-hanxuan/FEMcy` `ellip_membrane_3d.inp` (NAFEMS LE1 shape) | Abaqus/CAE | outward pressure | 0.000550 mm | 0.000551 mm |
| `JaimeCernuda/abaqus-scripting` `CantileverBeam.inp` | Abaqus/CAE | traction | 1.899 mm | 1.910 mm |
| `JaimeCernuda/abaqus-scripting` `CubeAnalysis.inp` | Abaqus/CAE | pressure | 0.004722 mm | 0.004769 mm |
| `JaimeCernuda/abaqus-scripting` `Block_FEA.inp` | Abaqus/CAE | pressure | 0.000472 mm | 0.000473 mm |
| `ishakkhanbd/FEA-Projects` `Job-1-beam.inp`, an I-beam | Abaqus/CAE | pressure and a force on one node | 58.02 mm | 59.36 mm |
| `smdogroup/tacs` `solid_beam.bdf`, subcase 1 | Femap | pressure | 1.424 mm | 1.424 mm |
| the same file, subcase 2 | Femap | gravity | 1.878 mm | 1.880 mm |
| `SteveDoyle2/pyNastran` `solid_bending.bdf` | Patran | nodal forces | 0.314 mm | 0.456 mm |

The last file uses 186 linear tetrahedra, which are too stiff in bending. Beam theory with shear gives 0.440 mm. Stresses at a clamped edge depend on the mesh and are not compared.

Forces on up to twelve single nodes are kept as forces on points. Files with large deflection, contact or shells are refused or named as not read. A face held along only some of the model axes is read as such.

Ansys files were tested with 37 public files from GitHub: 18 solver inputs from Workbench projects (`dp0/SYS*/MECH/ds.dat`) and 19 `.cdb` archives. 21 hold solid elements in a single static or modal step and were read. 16 were refused, mostly because they hold only shells, beams or plane elements. The comparison is the same as above, with CalculiX solving both meshes.

| File | Load | Largest displacement, file's mesh | Workbench |
|---|---|---|---|
| `ansys/example-data` `engineeringData/ds.dat`, a square plate | pressure | 0.015 mm | 0.015 mm |
| `gulzarali19/FEA_2D` `ds.dat`, an L-shaped plate | force | 0.234 mm | 0.233 mm |
| `Raph81477/Slicer` `cbeam.dat`, a channel | force | 0.238 mm | 0.236 mm |
| `K-Eckert15/ARES` `ds.dat`, a ring | force | 0.809 mm | 0.816 mm |

Loads on an edge, loads that vary over a face, turned coordinate systems, contact, shells and beams are named as not read.

Of an Abaqus or Ansys file with several steps, one is read as the state at its end. For Abaqus this was compared with CalculiX, which runs the steps itself. Seven two-step files changed, kept or dropped forces, pressure, gravity and supports. The displacements of both steps were equal to the last printed digits. Gravity that changes its direction in a later step is named as not read, because CalculiX adds both. The Ansys steps were checked only with hand-written files.

Not tested: a comparison with results computed by Ansys, files whose original CAD part is available, and files written by HyperMesh.
