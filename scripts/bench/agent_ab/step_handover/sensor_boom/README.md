# Optical sensor boom: a blind design trial

Could an AI designer make an optical head fit its support and keep it steady under a 30 N load? A separate agent supplied the [brief](brief.md) and [incoming assembly](incoming.step). The designer received those inputs and access to engineering tools, with the input generator and expected faults withheld by instruction.

The designer found that the locating hole was 0.35 mm off centre. The boss cut into the wall by 0.20 mm, and the arm bent almost six times the limit. The [revised assembly](final.step) moves the bore onto the boss axis and thickens the arm from 6 to 12.5 mm. The head stays in place.

| Check | Incoming | Revised | Requirement |
|---|---:|---:|---:|
| Minimum radial gap (mm) | -0.20 | 0.15 | at least 0.10 |
| Overlap (mm³) | 3.614 | 0 | 0 |
| Arm mass (g) | 77.255 | 160.948 | at most 165 |
| Maximum displacement (mm) | 0.95646 | 0.10687 | at most 0.16 |
| Peak von Mises stress (MPa) | 22.09 | 5.41 | at most 90 |

The arm gains 83.7 g to meet the stiffness requirement. The table uses the finer revised mesh. At 5 and 3.5 mm target sizes, CalculiX gave 0.10675 and 0.10687 mm, respectively. Peak stress near the clamp rose from 5.12 to 5.41 MPa. Both meshes pass; the local peak could still change with refinement. The model prescribes pressure on the seating footprint and excludes contact and head stiffness.

## Reproduce the checks

In a disposable checkout, run `conda run -n aieng311 python -B solve.py` from this folder with Conda initialized (`CONDA_EXE` set). The environment needs build123d 0.10.0, Gmsh, NumPy and the repository backend dependencies, with `ccx` in `calculix-env`. This regenerates the revised STEP and [results](result.json).

The AI chose the dimensions during the trial. [The replay](solve.py) checks that fixed choice using the project's B-rep checks, solid intersections and three C3D10 solves. It does not repeat the design search or establish minimum mass.
