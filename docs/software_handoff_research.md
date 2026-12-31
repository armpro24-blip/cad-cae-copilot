# Exporting to other CAD and CAE programs: what exists

Checked on 2026-12-31. The question was whether an existing converter could replace our own export code, and how to test an export without a commercial licence.

## Decision

- Keep `aieng.export_handoff` as our own small writer. The converters tested here lost supports and loads, or failed on our models.
- Test the Nastran export with MYSTRAN, a free solver that reads Nastran files. CI compares a static and a modal file with version 18, the newest Linux wheel on PyPI. That version stops while reading slanted supports, so those two are compared locally with version 20.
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
