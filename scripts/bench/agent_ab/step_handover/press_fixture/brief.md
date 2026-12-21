# Press fixture bridge

Reduce the mass of the bridge between two rigid supports. Deliver one manufacturable solid of 6061-T6 aluminum. Use the coordinates in `part.step` and millimetres throughout.

## Envelope and interfaces

Keep the entire solid inside the original STEP solid. Preserve all original material and surfaces in both of these regions:

- Both mounting ends where abs(x) >= 60, including the four diameter 9 through holes at (x, y) = (+/-75, +/-12), all sign combinations.
- The central load pad and its seat where x^2 + y^2 <= 21^2 and z >= 20.

## Load case

Use small-displacement linear static solid analysis with isotropic elasticity: E = 69,000 MPa, Poisson's ratio = 0.33, density = 2,700 kg/m^3.

- Fix all three displacement components on the bottom surface patches at z = 0 and abs(x) >= 60.
- Apply a total force of 4,000 N in the negative z direction as uniform normal pressure over the entire circular face at z = 30 (radius 18).
- Leave all other surfaces traction-free, including the bore walls. Omit body forces and bolt preload.

## Acceptance limits

Meet all three limits under the specified conditions:

- Mass reduction of at least 18.0% relative to `part.step` (original volume 206,844.906126 mm^3).
- Maximum absolute z displacement anywhere on the loaded face <= 0.120 mm.
- Peak von Mises stress <= 100 MPa at unaveraged solid integration points at least 5 mm from the fixed patches. Use shortest three-dimensional distance to the union of those patches. Include all other stress concentrations in this scope.
