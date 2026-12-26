# The browser demo's bracket and beam

These files hold the inputs and results behind parts 1, 2 and the beam in [demo/index.html](../../../demo/index.html). The gripper has [its own record](../agent_ab/step_handover/robot_plate/README.md).

| File | Holds |
| :--- | :--- |
| [recording.json](recording.json) | Each sentence, the tool calls chosen for it, their times and results |
| [record.py](record.py) | Runs the same calls again: `python scripts/bench/demo/record.py WORK_DIR` |
| [render.py](render.py) | Redraws the pictures from that run: `python scripts/bench/demo/render.py WORK_DIR` |
| [readme_gif.py](readme_gif.py) | Joins those pictures into the README animations, in English and Chinese |
| [report.html](../../../demo/report.html) | The report the bracket job wrote |
| [workbench.webp](../../../demo/workbench.webp) | A screenshot of the workbench after the bracket job, showing movement. The goal in the text box was typed for the picture and was not run |

`WORK_DIR` must not exist yet. The run needs the CAD extras and CalculiX and took under four minutes. Drawing also needs PyVista.

The sentences were written for the demo. Claude chose the tool calls, and the script repeats them without an agent.

## Bracket

Al 6061-T6 (69 GPa, Poisson ratio 0.33). The four hole walls are fixed. 800 N pulls the top edge in −X. The limit is 0.08 mm of displacement.

| Wall | Mesh size | Elements | Peak displacement | Verdict |
| ---: | ---: | ---: | ---: | :--- |
| 8 mm | 4 mm | 15,180 | 0.1015 mm | Fails |
| 12 mm | 4 mm | 16,825 | 0.0673 mm | Passes |
| 12 mm | 3 mm | 56,663 | 0.0676 mm | Passes |

Reactions balanced the load in all three runs. Two meshes do not bound the error. The rib meets the wall at a sharp corner, so the stress there is not a reliable number. Strength was not judged.

## Beam

A 100 × 20 mm Al 6061-T6 beam, fixed at one end, with 100 N down at the other. The limit is 0.58 mm.

| Thickness | Load | Peak displacement | Verdict |
| ---: | :--- | ---: | :--- |
| 7 mm | As given | 0.8317 mm | Fails |
| 8 mm | As given | 0.5580 mm | Passes, lightest tried |
| 9 mm | As given | 0.3928 mm | Passes |
| 10 mm | As given | 0.2872 mm | Passes |
| 8 mm | 10% more, turned 5° | 0.6115 mm | Fails, recommendation withdrawn |

The 100 N case is the design brief. The solver ran one extra check on the 8 mm beam to assess its margin. Force and direction changed together, so this check cannot isolate the effect of tilt. Confirm the service loads before choosing a thickness.
