# The demo parts

These files hold the inputs and results behind the README's crank arm, and behind parts 1, 2 and the beam in [demo/index.html](../../../demo/index.html). The gripper has [its own record](../agent_ab/step_handover/robot_plate/README.md).

| File | Holds |
| :--- | :--- |
| [recording.json](recording.json) | Each sentence, the tool calls chosen for it, their times and results |
| [record.py](record.py) | Runs the same calls again: `python scripts/bench/demo/record.py WORK_DIR` |
| [render.py](render.py) | Redraws the pictures from that run: `python scripts/bench/demo/render.py WORK_DIR` |
| [readme_gif.py](readme_gif.py) | Joins those pictures into `docs/assets/images/say-it.gif`, in English and Chinese |
| [crank.py](crank.py) | Runs the crank arm's calls: `python scripts/bench/demo/crank.py WORK_DIR` |
| [crank.json](crank.json) | Masses, both meshes' results and call times from that run |
| [crank_film.py](crank_film.py) | Draws the README animation from that run: `python scripts/bench/demo/crank_film.py WORK_DIR en OUT.webp`, or `zh` |
| [report.html](../../../demo/report.html) | The report the bracket job wrote |
| [workbench.webp](../../../demo/workbench.webp) | A screenshot of the workbench after the bracket job, showing movement. The goal in the text box was typed for the picture and was not run |

`WORK_DIR` must not exist yet. The run needs the CAD extras and CalculiX and took under four minutes. Drawing also needs PyVista.

The sentences were written for the demo. Claude chose the tool calls, and the script repeats them without an agent.

## Crank arm

Al 6061-T6, 170 mm between the axle and the pedal, 14 mm thick. The axle hole is fixed. A rider pushes down with 1,500 N on the middle of the pedal, 50 mm outside the arm, so the arm bends and twists. The metal yields at 276 MPa. The printed arm is AlSi10Mg after T6 heat treatment, with a yield strength of 228 MPa. Excerpts from the EOS and GKN data sheets give 228 to 250 MPa, and the lowest is used. Confirm the value with your print supplier.

| Shape | Mass | Mesh size | Elements | Peak stress | Peak displacement | Verdict |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| Original | 219.4 g | 3 mm | 122,015 | 174 MPa | 1.21 mm | Holds |
| Slot, 104 × 13 mm | 169.7 g | 3 mm | 54,497 | 655 MPa | 3.14 mm | Yields |
| | | 2 mm | 77,311 | 667 MPa | 3.14 mm | Yields |
| To mill: both faces 2 mm lower | 184.7 g | 3 mm | 78,467 | 218 MPa | 1.70 mm | Holds |
| | | 2 mm | 96,869 | 218 MPa | 1.71 mm | Holds |
| To print: 108 × 20 × 9 mm cavity with powder holes | 166.1 g | 3 mm | 98,259 | 187 MPa | 1.37 mm | Holds |
| | | 2 mm | 108,167 | 185 MPa | 1.37 mm | Holds |

The animation shows the 2 mm results and draws movement 6 times larger. The axle, the pedal and the camera were added to the picture.

Claude tried other slots, pockets and cavities before choosing these two, and the film leaves those out. The cutter check found an approach to every sampled point of the milled arm for a 12 mm tool. A sealed hollow arm failed that check. The printed arm's cavity opens through two 5 mm holes at the axle and one 4 mm hole at the pedal, so loose powder can leave. Print supports, distortion and finishing of the two holes were not checked. The check covers one static push. A real crank also needs a fatigue check.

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
