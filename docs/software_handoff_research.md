# Exporting to other CAD and CAE programs: what exists

Checked on 2026-12-31. The question was whether an existing converter could replace our own export code, and how to test an export without a commercial licence.

## Convert a file

Ask your local agent: **Convert this part to STEP. Tell me which solids touch and which ones have a gap.** For an analysis: **Convert this input to Nastran. Keep my supports and loads. Stop and tell me if anything would be dropped.**

The agent calls `aieng.convert_file` with an absolute `source_path` and a `target`. Read the returned target, file list and warnings. The [delivery tests](../aieng-ui/backend/tests/test_analysis_convert.py) check that each result and its README go into a new folder beside the source. If asked, choose the load case or decide whether to omit the named items. Never approve omissions automatically.

| Goal | Use and limits | Check |
|---|---|---|
| Exchange solids | Target `step`. Built-in IGES (.igs/.iges), BREP (.brep/.brp, mm assumed) and FreeCAD (.FCStd). Only an unreadable FreeCAD input can try cadmpeg as a fallback. | [Reader and STEP tests](../aieng-ui/backend/tests/test_cad_convert.py), [six real parts](https://github.com/armpro24-blip/cad-cae-copilot/pull/1270) |
| Keep simple dimensions editable | Target `freecad`, source .step/.stp. The tool looks for one FreeCADCmd in standard installation locations. For multiple, missing or uncertain installations, set `FREECAD_CMD` to the absolute path of a trusted FreeCADCmd executable. System add-ons can load during startup. The tool builds new box and cut features, up to 32 vertical cylindrical through holes. Hole locations are absolute. If only checked STEP is available, the returned target is `step`; see the first warning. | [FreeCAD 1.1 edit and blind-hole tests](../aieng-ui/backend/tests/test_freecad_editable.py), [reopening results](https://github.com/armpro24-blip/cad-cae-copilot/pull/1276) |
| Move a solid analysis | Targets `abaqus`, `ansys`, `calculix` or `nastran`. The Ansys handoff uses a flat input deck. Check separate mesh pieces, bonds, material, forces and restraints. Confirm source units. | [Mesh, bonded interfaces and readback](../aieng-ui/backend/tests/test_analysis_convert.py) |
| Locate a loaded or held region | Read `surface_checks` for node bounds and approximate mesh area in squared source units. A nodal force does not identify a face. | [Patch checks](https://github.com/armpro24-blip/cad-cae-copilot/pull/1272): cube faces at Z=0 and Z=10, area 100 each. MYSTRAN rejected the cube pressure syntax. |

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

### Compare S3 and S6 in CalculiX

The first `aieng.convert_file` call with target `calculix` writes the linear file without running a solver. If `s6_proposal` is present, explain its reason and ask its question in chat. Only after the user confirms the clamped edge interpretation and both local solves, repeat the request with `confirm_s6` set to the proposal digest. A changed input or case needs a fresh proposal. Approval to omit data is separate.

The screen covers a convex planar plate with a uniform section, zero offset, uniform normal pressure and a fully clamped straight side or perimeter. The minimum width to thickness ratio of 20 is a screening heuristic. The comparison accepts up to 512 triangles and source IDs through 4096. Each solve has a 20-second limit. Unsupported comparisons leave the ordinary conversion available.

The new folder contains the unchanged S3 deck, a second deck with shared edge midpoints and a comparison at the same original node. Zero response or a normal force imbalance above 0.1% stops the comparison. On the [256-triangle test](#quadratic-triangle-trial), original node 153 gave 3.194161 with S3 and 420.9016 with S6. The difference calls for a refinement study before using the displacement for design.

### Experimental shell transfer: unresolved bending error

**Do not rely on equivalent bending response.** Three public inputs previously refused produced decks after selecting the static load case and consenting to named omissions. The displacement check failed on the triangle. All three are separate from the fixed input set.

| Source and case | Vertical displacement, original to converted | Total vertical reaction |
|---|---|---|
| [MYSTRAN quadrilateral](https://github.com/MystranSolver/MYSTRANSolver/blob/85e09fd15e681d9927b0f092197a3b7eded2daa1/Build_Test_Cases/statics/cquad4_pshell_center.bdf), case 2, node 1013 | 1010.090 to 966.798 in CalculiX (−4.29%) | −2750 to −2749.994 |
| [MYSTRAN triangle](https://github.com/MystranSolver/MYSTRANSolver/blob/85e09fd15e681d9927b0f092197a3b7eded2daa1/Build_Test_Cases/statics/ctria3_pshell_center.bdf), case 2, node 1013 | 832.3859 to 254.632 in CalculiX (−69.41%) | −1375 to −1375.0005 |
| [CalculiX quadrilateral](https://github.com/SteveDoyle2/pyNastran/blob/dbe448e325e528121f875010b7b8ec9c0b2a41fd/pyNastran/converters/abaqus/models/force_cquad4.inp), nodes 2 and 3 | 0.00267289 to 0.002812544 in MYSTRAN (+5.22%) | −2 in both |

The first two linear tests have one element each and deflections larger than the span. They test translation between solvers, not a physical design. The triangle discrepancy persists when both solvers bypass the converter (see below). A separate unit square with 12 by 12 quadrilaterals, clamped edges, thickness 0.04, modulus 1e7, Poisson ratio 0.3 and pressure −1 gave centre deflections of −2.18422e−5 (CalculiX) and −2.215088e−5 (MYSTRAN), versus −2.149875e−5 from thin plate theory.

Scope: static isotropic shells with ordered nodes, thickness, offset, uniform face pressure, point forces and zero restraints on degrees of freedom 1 to 6. S3/S4 map to CTRIA3/CQUAD4 and SHELL181. CalculiX S8 maps to SHELL281 without reducing the order. The converter asks before omitting unused thermal data, stress allowables or nonstructural mass. It refuses mixed solids, laminates and unsupported loads. No commercial solver was run.

#### Why the triangle differs

The discrepancy follows the solver for this single-element clamp. Rewriting the original pressure deck for MYSTRAN preserved the tip displacement. An independently written CalculiX deck reproduced the converted result. Replacing pressure with identical nodal forces in both solvers preserved the gap.

| Case 2 input | Solver | Tip displacement along Z | Total support reaction along Z |
|---|---|---:|---:|
| Original PLOAD2 | MYSTRAN 20.0.0 | 832.3859 | −1375 |
| Converter PLOAD4 | MYSTRAN | 832.3859 | −1375 |
| Independent FORCE | MYSTRAN | 832.3859 | −1375 |
| Converted pressure | CalculiX 2.24 | 254.632 | −1375.00048 |
| Handwritten pressure | CalculiX | 254.632 | −1375.00048 |
| Independent CLOAD | CalculiX | 254.632 | −1375.00067 |

To reproduce, use the linked triangle deck above, load 1993. The ordered XY vertices are (0, 0), (50, 0) and (50, 50) at Z = 0. Clamp all six degrees of freedom at the first two vertices. Use thickness 0.1, zero offset, elastic modulus 1e7 and Poisson ratio 0.25. Pressure 1.1 along +Z acts over area 1250. For the nodal controls replace pressure with 1375/3 along +Z at **each** vertex, including the two supports. Subtract the applied share at the supports from their summed CalculiX FORC to recover the reaction. Both faces at the free vertex had the same vertical displacement.

The [CalculiX manual, section 6.2.11](https://www.dhondt.de/ccx_2.24.pdf#page=104) describes expansion of S3 into a wedge. [MYSTRAN has separate triangular shell bending routines](https://github.com/MystranSolver/MYSTRANSolver/blob/85e09fd15e681d9927b0f092197a3b7eded2daa1/Source/EMG/EMG4/TRIANGULAR_SHELL_ELEMENTS.f03#L155-L174). The test isolates a difference in the discrete response of the element and its supports. It does not identify a specific internal mechanism or establish which displacement is more accurate. Check mesh convergence before relying on bending results.

#### Matched mesh refinement

The two solvers did not converge together through 1,024 triangles. The table gives vertical tip displacement at (50, 50) in source length units. Changes use the previous mesh for each solver. The absolute gap uses MYSTRAN as the denominator, not as ground truth.

| Triangles | MYSTRAN CTRIA3 | Change | CalculiX S3 | Change | Gap |
|---:|---:|---:|---:|---:|---:|
| 1 | 832.3859 | — | 254.632 | — | 69.41% |
| 4 | 540.6908 | -35.04% | 15.9695 | -93.73% | 97.05% |
| 16 | 459.3186 | -15.05% | 1.2271 | -92.32% | 99.73% |
| 64 | 436.649 | -4.94% | 0.905917 | -26.17% | 99.79% |
| 256 | 430.2874 | -1.46% | 3.19416 | +252.59% | 99.26% |
| 1024 | 428.3999 | -0.44% | 11.8977 | +272.48% | 97.22% |

For case 2 above, divide each leg into 1, 2, 4, 8, 16 and 32 equal intervals. Split grid squares along the southwest to northeast diagonal and orient all faces toward +Z. Clamp all six degrees of freedom along Y = 0. Keep thickness and pressure unchanged. The converter wrote the CalculiX inputs from the corresponding MYSTRAN meshes. Checks covered node positions, ordered connectivity, material, offset, pressure and restraints. Total reaction balanced the applied 1375 within 0.001 at every level.

The diagnostic required both absolute changes and the gap below 1% on two consecutive refinements. No level met all three conditions. MYSTRAN met its own change criterion once. CalculiX reached its lowest sampled displacement at 64 triangles and then rose sharply. An independent 64-triangle CalculiX input using equivalent nodal forces reproduced 0.905917 without conversion.

At 4,096 triangles MYSTRAN failed to allocate memory during factorization under a 2 GiB process limit. There is no paired result at that level. This test establishes neither a common limit nor a physically accurate deflection.

#### Quadratic triangle trial

At 561 input nodes, 256 CalculiX S6 elements gave a tip displacement of 420.902. With the same node positions, 1,024 MYSTRAN CTRIA3 elements gave 428.3999 and 1,024 CalculiX S3 elements gave 11.8977. S6 needed fewer elements for close agreement in this case. Equal input node counts do not imply equal computational cost.

These are direct [CalculiX 2.24 S6](https://www.dhondt.de/ccx_2.24.pdf#page=104) runs, separate from the converter. The gap uses the same saved MYSTRAN value of 428.3999 throughout. Change is relative to the preceding S6 mesh.

| S6 elements | Input nodes | Tip displacement | Change | Absolute gap |
|---:|---:|---:|---:|---:|
| 1 | 6 | 404.218 | — | 5.645% |
| 4 | 15 | 358.128 | -11.402% | 16.403% |
| 16 | 45 | 365.121 | +1.953% | 14.771% |
| 64 | 153 | 398.239 | +9.070% | 7.040% |
| 256 | 561 | 420.902 | +5.691% | 1.750% |
| 1024 | 2145 | 425.202 | +1.022% | 0.746% |
| 4096 | 8385 | 426.487 | +0.302% | 0.447% |

Only the last valid refinement met both 1% thresholds. The preceding change was 1.022%, so the two-successive-refinement test remains open. At 16,384 elements the solver reported completion but returned zero vertical displacements, zero vertical forces and a zero clamp total under nonzero pressure. We rejected that run. Reported peak job memory was 2,468 MiB despite a configured 2,048 MiB limit. The cause is unknown.

To reproduce, retain the previous plate and pressure, share the exact midpoints of edges 12, 23 and 31, and clamp the midside nodes along Y = 0 as well. For N intervals per leg, subtract the pressure share 1375/(3N) from the solver's clamp force total in the DAT file. All seven accepted reactions balanced the load within 0.006. At 16 elements, replacing pressure with consistent nodal forces gave 365.119 versus 365.121. These linear results exceed the plate span and serve only as a numerical comparison.

### If the material is missing

The agent asks before exporting a mesh without material data. After confirmation, retry `aieng.convert_file` with `mesh_only=true`. The output cannot be solved directly. Assign the material in the destination program. The converter reads back connectivity, named sets, links, supports and loads. It refuses a transfer that would discard an existing material or a set the target cannot represent.

Three Ansys archives that used to stop at the missing material now produce files. The sector mesh retained its 25-node REFINE set in Abaqus format. The Bazis hex went to CalculiX and the four-element stetoskop mesh went to Nastran. None had loads or supports. A separate 24-element test retained five sets, nine held nodes, one equation and a total force of (0, 0, −15). These are file checks, not solver results.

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
