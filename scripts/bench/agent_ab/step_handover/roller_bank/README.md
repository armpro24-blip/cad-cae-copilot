# Roller bank: 26-part assembly regression

Run from the repository root with CadQuery 2.7, build123d and OCP installed:

```sh
python -IB scripts/bench/agent_ab/step_handover/roller_bank/check.py
```

The generator builds a temporary STEP and calculates reference distances and
intersection volumes from dimensions. The check runs the B-Rep engine, not the
entire desktop workflow.

## Replay consecutive design edits

Run `python -B scripts/bench/agent_ab/step_handover/roller_bank/iterate.py`
from the repository root. The replay starts with four collisions and seven
failed fit checks. It adjusts the roller heights, liner radius, axle alignment
and seating dimensions over four revisions. After the third edit the collision
count reaches zero, but an axle end still misses its seat.

The replay compares a single STEP load for all 24 fit checks and the
interference sweep with separate calls on the same STEP. Both paths use
independent incremental caches. Each revision alternates which path runs
first and checks both against the design dimensions. The combined and split
times include process startup. The totals add the same measured geometry
generation and topology mapping time to both paths. They exclude agent
reasoning and desktop overhead.

## How the default budget works

Omit `max_brep_interference_pairs` in `cad.diagnose` for automatic checks.
The checker excludes separated bounding boxes, then tests up to ten
candidate pairs. It continues one pair at a time, up to 128, while the
remaining time exceeds the slowest check so far plus one second. An explicit
limit, including zero, stays fixed. Check coverage before declaring clearance.

On this assembly, both automatic and full checks needed 62 exact tests to
cover all four interferences. Neither reported an extra collision. The
automatic run improved coverage over the old limit of ten, but did not
reduce the number of exact tests here.

## What the blind run found

The designer froze the reference before a separate reviewer ran the checker
on the STEP and constraints. On 93560e25, the full sweep found all four
interferences and no extra pairs. Bounds excluded 263 of 325 pairs. A budget
of 10 checked only 10 of 62 candidates and found one interference. The other
52 candidates were unchecked, not clear.

Of 24 explicit checks, 18 matched both distance and verdict. Three aligned
axle ends were incorrectly rejected, one rejection used the wrong distance,
and two seats returned unknown. The checker had chosen opposing planes
without respecting the requested faces.

## How to specify the planes

For `faces_flush_within`, provide both `face_a` and `face_b` on the same global
axis. For example, `min_z` on both parts compares bottom levels. Plain
`min_x`, `max_y`, etc. require a flat face at the solid extreme. With a rank,
`max_z:0` selects the highest upward-facing planar level and `max_z:1` the
next one down. A missing or ambiguous face yields unknown.

The post-fix regression uses explicit geometry for eight named seats:
`min_z:1` for the underside of an axle head and `max_z:1` for a pillar shoulder.
These declarations come from the design, not automatic interpretation of
feature names. Recheck ranks after geometry changes.

Same-facing planes measure alignment. Opposing seats also require overlapping
projected area. Both use absolute offset, so check interference separately.
The radial gap equals the whole-solid minimum distance in these particular
axle and liner pairs. This equivalence need not hold on other assemblies.
