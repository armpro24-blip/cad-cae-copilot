"""Simulation setup helpers for .aieng packages."""

# Where a package keeps the geometry to mesh: the CAD path writes generated.step;
# a STEP import (aieng.convert) writes normalized.step, which its topology map
# was extracted from, beside the untouched source.step.
GEOMETRY_STEP_MEMBERS = ("geometry/generated.step", "geometry/model.step", "geometry/part.step",
                         "geometry/normalized.step", "geometry/source.step")
