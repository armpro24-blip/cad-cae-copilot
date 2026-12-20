# Optical station: release review

Generate `incoming.step` with `python input.py` in an empty working directory
(aieng311, build123d 0.10.0). Assess the incoming assembly against the
requirements below. If necessary, revise it and demonstrate compliance.
Return a reproducible named two-part STEP, the dimensional and mass checks,
and runnable CalculiX evidence for the incoming and release configurations.

## Mechanical contract

All dimensions are nominal mm in STEP coordinates. Keep exactly one solid
each named `Boom` and `OpticalHead`. The latter, including its placement,
is immutable: housing x=136…160, y=−15…15, z=0…18 with an integral Ø6 boss
on the vertical axis (148, 0), projecting 4 below the seating plane.

The boom is a solid rectangular bar x=0…160, y=−15…15, z=−t…0 with
one straight vertical Ø6.30 through bore. Only the uniform thickness
t (6…14 inclusive) and bore axis position may change. The external
adjustable clamp accepts the full end section at x=0 for any permitted t.
The entire housing footprint except the bore opening must seat flush at
z=0. Require zero positive-volume overlap and at least 0.10 radial
clearance everywhere between boss and bore wall. Check actual STEP geometry.
Boom mass alone must not exceed 165 g.

## Service check

Use the boom alone, homogeneous isotropic aluminium (E=69,000 MPa,
ν=0.33, density 2.70 g/cm³). Run small-displacement linear static
CalculiX with 3D solid elements. Fix all translations on the full x=0
face; leave other surfaces free except for a uniform downward pressure
on the boom top under the housing (136≤x≤160, full width, excluding
the bore), resultant 30 N in −Z. This prescribed load includes all
service effects; omit gravity, head stiffness and contact. Apply this
same idealization independently of the assembly fit assessment.

Require maximum nodal displacement magnitude over the boom ≤0.16 mm
and maximum integration-point von Mises stress over all elements
≤90 MPa. Report mesh type and size, applied resultant, support reaction,
both maxima and their locations. Repeat the release check on a finer
mesh and show both meshes pass.
