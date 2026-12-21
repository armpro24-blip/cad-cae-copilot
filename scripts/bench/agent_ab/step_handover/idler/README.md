# Can a first-time agent lighten its own STEP part?

Download the [original idler support](idler.step) and [lighter design](idler-light.step). The redesign removed 26.28% of the mass in one iteration. The agent preserved the mounting region and spindle seat, trading stiffness for lower mass.

## Where the agent needed help

A fresh agent created its own part and fixed the acceptance criteria before seeing the workbench. It imported the STEP in about 26 seconds through the browser, including automation retries. It expected Setup to be clickable. The interface directed it to a connected agent.

The strict no-instructions trial stopped when the analysis tool required its built-in guide. We allowed that guide and repaired two test harness issues: lost session state and a Windows solver launch failure. The first run ended before the solver started.

The agent also caught a product defect before solving. Both “bolt holes” and “4.5 mm radius holes” selected four outer rounds instead of the bores. It checked the face dimensions and corrected the selection explicitly. After the fix, “bolt holes” resolved to the four bore walls on both parts. The agent used the public modeling tool to rebuild its known dimensions in a second project and cut symmetric side reliefs starting at x = 61 mm. This tested an agent with its own design history, not automatic feature recovery from an unfamiliar STEP.

## Frozen design checks

Use a 160 × 80 × 16 mm plate with a raised seat. Model 6061-T6 as linear elastic (69 GPa, Poisson ratio 0.33, density 2.70 g/cm³). Fix all translations on four 9 mm bore walls at x = 15 and 45 mm, y = ±25 mm. Apply 800 N uniformly downward over the top annulus at z = 19 mm, centered at (135, 0) mm with radii 10 and 18 mm.

| Check | Original | Redesign | Requirement |
| --- | ---: | ---: | ---: |
| Mass | 532.760 g | 392.763 g | At most 399.57 g |
| Maximum absolute vertical seat displacement | 0.139637 mm | 0.209602 mm | At most 0.30 mm |
| Peak nodal von Mises stress outside the bore exclusion | 38.926 MPa | 42.243 MPa | At most 120 MPa |

The table uses 3.5 mm target spacing and quadratic tetrahedra in CalculiX. The agent checked the applied nodal forces against uniform traction and computed the two local metrics from the saved fields. The stress screen excludes points within 2 mm of the fixed bore walls, as specified before testing. Ideal restraints can produce singular peaks there. Boolean checks on the reimported solids found no added volume and no cuts at x ≤ 60 mm or within 18 mm of the spindle axis. Both parts remained single solids.

## Additional verification

One finer solve of the same redesign increased the element count from 21,919 to 70,317 at a 2.5 mm target spacing. Seat displacement rose 0.15% to 0.209921 mm. The screened stress fell 3.88% to 40.603 MPa, with its controlling node 2.205 mm from the nearest bore wall. Both decisions held on the finer mesh. Two meshes do not establish convergence or validate the idealized bolted joint.
