"""JSON Schemas for high-frequency runtime tools.

Hand-written so MCP clients (Claude Code, Cursor, Cline, etc.) and the
in-process agent harness can produce valid tool calls. Schemas follow JSON
Schema draft-7 + the MCP convention of returning a single object at the
top level.

A tool not listed here falls back to a permissive ``{"type": "object"}``
schema in ``runtime.list_tools_for_mcp()``.

Adding a new schema is a one-line entry in ``TOOL_SCHEMAS``; keep schemas
minimal and pragmatic — describe the parameters the LLM actually needs to
get right, not every internal flag.
"""

from __future__ import annotations

from typing import Any

MAX_BODY_PAIRS = 16


def _project_id_schema(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reusable schema for tools that only need a project_id."""
    schema: dict[str, Any] = {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {
                "type": "string",
                "description": "Workbench project ID (UUID-style).",
            },
        },
        "additionalProperties": True,
    }
    if extra:
        schema["properties"].update(extra.get("properties", {}))
        schema["required"] = list(set(schema["required"] + (extra.get("required") or [])))
    return schema


_CHECK_MARGIN = {
    "type": "boolean",
    "default": False,
    "description": (
        "Authorize one extra solve of the nominal winner on the same mesh at 110% load "
        "rotated 5 degrees. Supply stress_limit or displacement_limit. For DOE leave one "
        "budget slot after screening and convergence. Failed or unknown checks block "
        "recommendation and application. This is a sensitivity test."
    ),
}


_VERIFY_CONVERGENCE = {
    "type": "boolean",
    "default": False,
    "description": (
        "Verify only the screening winner against each supplied stress or displacement "
        "limit. Requires at least one limit. Up to three additional refinement solves "
        "(90000 elements per refinement). Withhold recommendation and application "
        "unless each constrained metric passes the mesh convergence and margin checks."
    ),
}


_CNC_ACCESS = {
    "type": ["object", "null"],
    "description": (
        "Optional sampled CNC access screen before meshing. Only clear candidates may "
        "solve or win; clear is not proof of manufacturability. Null disables screening."
    ),
    "required": ["tool_diameter_mm", "directions"],
    "additionalProperties": False,
    "properties": {
        "tool_diameter_mm": {"type": "number", "exclusiveMinimum": 0},
        "directions": {
            "type": "array", "minItems": 1, "maxItems": 16,
            "description": "Finite nonzero model-space vectors from surface toward spindle; normalized internally.",
            "items": {
                "type": "array", "minItems": 3, "maxItems": 3,
                "items": {"type": "number"}, "not": {"const": [0, 0, 0]},
            },
        },
    },
}


_FACE_WORDS = {"type": ["string", "array"], "items": {"type": "string"}}
_SUPPORT_PROPERTIES = {
    "at": {**_FACE_WORDS, "description": "Where, in the same words."},
    "type": {
        "type": "string", "enum": ["fixed", "sliding", "symmetry", "hinge"],
        "description": (
            "sliding: free to move along the face, held normal to it (on a cylinder: free to turn and "
            "slide along the axis). symmetry: cut plane of a half model; give the load that acts on the "
            "modelled half. hinge: a bore on a pin, free to turn, held radially and along the axis."
        ),
    },
}
#: One load; the keys used say which kind it is.
_LOAD_PROPERTIES = {
    "at": {**_FACE_WORDS, "description": "Same vocabulary as `fix`. Not used by gravity."},
    "force_n": {
        "type": "number",
        "description": (
            "TOTAL force in newtons across the named face(s) — not per node. "
            "0 is refused: it would solve an unloaded model."
        ),
    },
    "direction": {
        "description": (
            "Vector like [0, 0, -1], or a word: \"-Z\" / \"down\" / \"向下\". Defaults to -Z. "
            "For torque: the axis it turns about (right-hand rule), required."
        ),
    },
    "type": {
        "type": "string", "enum": ["force", "pressure", "gravity", "torque", "remote_force", "bearing"],
        "description": (
            "Needed for gravity and bearing; otherwise the keys tell. bearing: a pin or shaft pressing "
            "force_n onto a cylindrical face, on the side it pushes against. gravity: self-weight of the "
            "whole part, or any steady acceleration."
        ),
    },
    "torque_n_m": {"type": "number", "description": "Total torque in N·m on the face(s)."},
    "pressure_mpa": {"type": "number", "description": "Normal pressure; positive pushes into the face."},
    "point_mm": {
        "type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
        "description": "With force_n: the force acts at this point (model coordinates) and reaches the "
                       "face(s) as force plus moment. The point does not follow later edits.",
    },
    "acceleration_g": {
        "type": "number",
        "description": "Gravity in multiples of 9.80665 m/s² (default 1). direction is the way the part is "
                       "pulled, which is opposite to the way a machine accelerates it.",
    },
}


_RIM_CENTER = {
    "type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
    "description": "through_bore: required rim center in finite world XYZ mm. Centers must be distinct; either order.",
}

_FIT_POINT_PROPERTIES = {
    "fit_point_mm": {
        "type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
        "description": "radial_fit_within: required finite [x,y,z] mm in fit_point_frame. The point must lie strictly inside both cylinder envelopes and their shared axial span.",
    },
    "fit_point_frame": {
        "type": "string",
        "enum": ["world", "part_a_center", "part_b_center"],
        "default": "world",
        "description": "radial_fit_within: world uses absolute coordinates. Part frames offset from the selected exact solid's current axis-aligned bounding box center along world axes, without rotation.",
    },
}


TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "cae.export_recipe": {
        "type": "object",
        "properties": {
            "project_id": {"type": "string"},
            "token": {"type": "string", "description": "Current saved multi-load preview token."},
            "evidence_run_id": {"type": "string", "pattern": "^[0-9a-f]{32}$",
                                "description": "Include this matching retained trial or replay. Review raw solver metadata before sharing."},
            "replay_thickness_mm": {"type": "number", "exclusiveMinimum": 0},
        },
        "required": ["project_id", "token"],
        "additionalProperties": False,
    },
    # ── agent onboarding ──────────────────────────────────────────────────────
    "aieng.list_projects": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
        "description": "No parameters required. Returns all known projects.",
    },
    "aieng.create_project": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Human-readable project name (optional). Defaults to 'Untitled project' if omitted or empty.",
            },
        },
        "additionalProperties": False,
        "description": "Create a new empty project and return its id, name, and status. Use this when the user wants to start modeling from scratch and no suitable project exists yet.",
    },
    "aieng.agent_readme": {
        "type": "object",
        "properties": {
            "detail": {
                "type": "string",
                "enum": ["quickstart", "full"],
                "description": "Return compact onboarding by default; use full only when the canonical complete guide is required.",
            },
            "include_package": {
                "type": "boolean",
                "description": "Quickstart only: add the package contract for mixed package/CAD/CAE tasks (default false).",
            },
            "part": {
                "type": "integer",
                "minimum": 1,
                "description": "For the full guide only: which part to return (default 1). Part 1 contains both contracts; the response gives parts_total and the next_call.",
            },
        },
        "additionalProperties": False,
        "description": "No parameters required. Returns compact onboarding; detail=full returns canonical AGENTS.md.",
    },
    "aieng.guide": {
        "type": "object",
        "required": ["topic"],
        "properties": {
            "topic": {
                "type": "string",
                "enum": ["cad", "cad-reference", "cad-helpers", "cad-modes", "cae", "cae-reference", "cae-assembly", "pointers", "tools", "review", "workflows", "design-study", "package", "fallback", "frontend", "approvals", "operators", "full"],
                "description": "Guide topic to read from the canonical AGENTS.md.",
            },
            "part": {
                "type": "integer",
                "minimum": 1,
                "description": "For the full guide only: which part to return (default 1). Part 1 contains both contracts; the response gives parts_total and the next_call.",
            },
        },
        "additionalProperties": False,
        "description": "Return one detailed guide topic without loading the full AGENTS.md.",
    },
    "aieng.delete_project": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string", "description": "Project id to permanently delete."},
        },
        "additionalProperties": True,
        "description": "Permanently delete a project (its directory + chat sessions). Approval required.",
    },
    "aieng.apply_shape_ir_patch": {
        "type": "object",
        "required": ["project_id", "patch"],
        "properties": {
            "project_id": {"type": "string"},
            "patch": {
                "type": "object",
                "description": (
                    "Shape IR patch: {operations: [...]}. Each op has 'op' (set_parameter | "
                    "move_control_point | add_node | remove_node | replace_node | connect | "
                    "disconnect | change_representation_backend) plus its fields (target, "
                    "parameter, path, value/delta, node, connection, value) and optional 'reason'. "
                    "Applied atomically against geometry/shape_ir.json; on success the package is "
                    "recompiled through runtime routing."
                ),
            },
            "dry_run": {
                "type": "boolean",
                "description": "Validate + report the patch without writing or recompiling (default false).",
            },
        },
        "additionalProperties": True,
        "description": "Apply a surgical patch to a project's Shape IR (atomic, validated, recompiled).",
    },
    "opt.run_topology_optimization": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "problem": {
                "type": "object",
                "description": (
                    "Topology optimization problem: grid {nelx, nely}, volfrac, penalty, rmin, "
                    "max_iters, bcs {preset: cantilever|mbb_beam, OR supports/loads cell lists}, "
                    "optional design_space_node. For optimizer=precomputed, pass a 2D 'density' "
                    "grid. Omit problem (or set auto_derive) to derive it from the CAE setup."
                ),
            },
            "auto_derive": {
                "type": "boolean",
                "description": (
                    "Derive supports/loads/design-space from the project's CAE setup + geometry "
                    "(via opt.derive_problem_from_cae) before solving. Implied when problem is omitted; "
                    "any provided problem fields override the derived ones."
                ),
            },
            "design_space_node": {
                "type": "string",
                "description": (
                    "Body to optimize when deriving (default: the largest single solid). Pass "
                    "'whole_model' for the envelope spanning every body — needed when the load "
                    "enters through a different part than the one being optimized. A refusal "
                    "lists the valid names in design_space_candidates."
                ),
            },
            "dimension": {
                "type": "string",
                "enum": ["2d", "3d"],
                "description": (
                    "Problem dimension for auto_derive (default 2d). 3d uses the experimental "
                    "structured-voxel simp_3d optimizer and a full-3D derivation (no projection); "
                    "if BCs can't be safely mapped it returns status=needs_user_input. Implied 3d "
                    "when optimizer=simp_3d."
                ),
            },
            "optimizer": {
                "type": "string",
                "description": (
                    "Optimizer backend (default simp_2d, or simp_3d when dimension=3d). simp_3d is "
                    "experimental/structured-voxel/not-production. Unknown names fall back to simp_2d."
                ),
            },
        },
        "additionalProperties": True,
        "description": (
            "Run topology optimization (built-in self-contained 2D SIMP, compliance "
            "minimization). Writes analysis/topology_optimization.json. No external solver."
        ),
    },
    "opt.cae_evaluate_candidate": {
        "type": "object",
        "required": ["project_id", "candidate_id"],
        "properties": {
            "project_id": {"type": "string"},
            "candidate_id": {"type": "string", "description": "An executed design-study candidate (run opt.run_candidates first)."},
            "allow_solver_execution": {"type": "boolean", "description": "When true, compile the candidate geometry and run the real static solver (Gmsh + CalculiX). Default false = normalize existing candidate-local metrics only."},
            "allow_ranking_refresh": {"type": "boolean", "description": "Re-rank candidates after this evaluation (default false)."},
            "mesh_size_mm": {"type": "number", "description": "Gmsh target element size for the candidate solve (mm); defaults to the CAE setup value."},
            "timeout": {"type": "integer", "description": "Solver timeout in seconds (default 180)."},
        },
        "additionalProperties": False,
        "description": (
            "[APPROVAL REQUIRED] CAE-evaluate ONE design-study candidate with the REAL static "
            "solver. Derives candidate-local CAE setup from the baseline, and when "
            "allow_solver_execution=true compiles the candidate geometry on a throwaway copy "
            "and solves it (Gmsh + CalculiX), writing candidate-local computed_metrics + a "
            "candidate evaluation whose honesty.solver_executed reflects reality. The baseline "
            "is NEVER modified; no candidate is accepted/promoted. Degrades honestly (no fake "
            "success) when tools are unavailable or the candidate topology is stale. With "
            "allow_solver_execution=false it only normalizes existing candidate-local metrics."
        ),
    },
    "cae.mesh_convergence": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "auto_local": {
                "type": "boolean",
                "default": True,
                "description": "Allow up to two local solves for unresolved stress within the six-solve budget. Disable to solve only the requested grids in a standard study.",
            },
            "auto_order": {
                "type": "boolean",
                "default": False,
                "description": "Displacement only. Use 3 to 6 mesh sizes. Choose the initial tetrahedron order from geometry, loading and cost before solving. Refine, stop or switch once from linear to quadratic. At most 6 solves total and 90000 tetrahedra per solve.",
            },
            "mesh_sizes": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Gmsh target element sizes (mm) to solve at — 3+ progressively finer (smaller) sizes recommended for a Grid Convergence Index; 2-6 allowed. Omit to study the current mesh: its size becomes the finest level, with two coarser ones at a ratio of sqrt(2).",
            },
            "metrics": {
                "type": "array",
                "items": {"type": "string", "enum": ["max_von_mises_stress", "max_displacement"]},
                "description": "Metrics to assess (default both, max_displacement only with auto_order).",
            },
            "safety_factor": {"type": "number", "description": "GCI factor of safety (default 1.25, per ASME V&V-20 for >=3 grids)."},
            "converged_gci_percent": {"type": "number", "description": "Finest-grid GCI threshold (%) for the converged verdict (default 5)."},
            "timeout": {"type": "integer", "description": "Per-solve timeout in seconds (default 180)."},
        },
        "additionalProperties": False,
        "description": (
            "[APPROVAL REQUIRED] Mesh-convergence study: solve the project's current static "
            "geometry at each mesh size and report, per metric, the apparent order of "
            "convergence, the Richardson-extrapolated mesh-independent value, and the Grid "
            "Convergence Index (ASME V&V-20 discretization uncertainty) with a converged / "
            "not-converged verdict. Saves a report in the package. Stress studies may "
            "compare local peak and surrounding stress changes separately from the global GCI. "
            "Inspect local_probe, stress_diagnosis and region_strength before suggesting changes. "
            "Map editable faces with role analysis_region and supply explicit material limits. "
            "The GCI is discretization uncertainty for these "
            "metrics on this geometry only - not model validity or certification."
        ),
    },
    "opt.sizing_sweep": {
        "type": "object",
        "required": ["project_id", "featureId", "parameterName"],
        "properties": {
            "cnc_access": _CNC_ACCESS,
            "check_margin": _CHECK_MARGIN,
            "verify_convergence": _VERIFY_CONVERGENCE,
            "verify_edits": {
                "type": "boolean",
                "default": False,
                "description": "Review mass-reduction edits against the baseline. Supply density, mesh_size_mm, stress_limit, displacement_limit and cnc_access. Leave apply_winner, verify_convergence and refine_boundary off. Never promotes a design.",
            },
            "project_id": {"type": "string"},
            "featureId": {"type": "string", "description": "Feature id carrying the editable parameter (from cad.list_editable_parameters / feature_graph)."},
            "parameterName": {"type": "string", "description": "Parameter name on that feature (its UPPER_SNAKE_CASE constant is what gets swept)."},
            "values": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Explicit list of dimension values to try (max 25). Mutually exclusive with range.",
            },
            "range": {
                "type": "object",
                "required": ["min", "max"],
                "properties": {
                    "min": {"type": "number", "description": "Start value (inclusive)."},
                    "max": {"type": "number", "description": "End value (inclusive)."},
                    "steps": {"type": "integer", "minimum": 2, "maximum": 25, "description": "Number of evenly spaced values to generate (e.g. steps=5 for 2/3/4/5/6)."},
                    "step": {"type": "number", "exclusiveMinimum": 0, "description": "Fixed increment between values (max 25 generated)."},
                },
                "additionalProperties": False,
                "description": "Range-based sweep specification. Mutually exclusive with values. Values are clamped to the parameter's declared min/max.",
            },
            "objective": {
                "type": "string",
                "enum": ["min_mass", "min_displacement", "min_stress"],
                "description": "What to minimize among feasible variants (default min_mass; mass is proportional to solid volume for a single material).",
            },
            "stress_limit": {"type": "number", "description": "Allowable-stress numerator, e.g. material yield (MPa). Constraint: max_von_mises_stress <= stress_limit / safety_factor."},
            "safety_factor": {"type": "number", "description": "Divides stress_limit to set the allowable stress (default 1.0)."},
            "displacement_limit": {"type": "number", "description": "Optional max-displacement constraint (mm)."},
            "mesh_size_mm": {"type": "number", "description": "Gmsh target element size (mm); defaults to the CAE setup value, else a size scaled to the part (about 60,000 elements, never below 2.5 mm)."},
            "density": {"type": "number", "description": "Optional material density in kg/m^3 (e.g. 2700 for Al6061-T6) -> mass in kg; omitted -> mass ranks by solid volume in mm^3 (equivalent for one material)."},
            "timeout": {"type": "integer", "description": "Per-variant solver timeout in seconds (default 180)."},
            "apply_winner": {"type": "boolean", "default": False, "description": "If true, apply the recommended value to the baseline through the audited cad.edit_parameter path (still one approval; reports regression_diff). Only a safe_to_apply recommendation is applied. Default false = recommend-only."},
            "refine_boundary": {"type": "boolean", "default": False, "description": "If true, spend ONE extra solve at the interpolated constraint boundary (boundary_estimate, rounded toward the feasible side) between the recommended value and its infeasible neighbour. The extra variant is ranked like any other: it is recommended only if it actually solves feasible."},
        },
        "additionalProperties": False,
        "description": (
            "[APPROVAL REQUIRED] Parametric sizing sweep: vary ONE editable dimension across values "
            "or a {min,max,steps/step} range, solve eligible variants with the real static solver "
            "(Gmsh + CalculiX), and rank by objective subject to a stress/displacement constraint. "
            "Baseline is never modified unless apply_winner=true, in which case the winning value "
            "is applied through the approval-gated cad.edit_parameter path."
        ),
    },

    "opt.doe_sizing_study": {
        "type": "object",
        "required": ["project_id", "parameters"],
        "properties": {
            "cnc_access": _CNC_ACCESS,
            "check_margin": _CHECK_MARGIN,
            "verify_convergence": _VERIFY_CONVERGENCE,
            "project_id": {"type": "string"},
            "parameters": {
                "type": "array",
                "minItems": 2,
                "items": {
                    "type": "object",
                    "required": ["featureId", "parameterName"],
                    "properties": {
                        "featureId": {"type": "string", "description": "Feature id carrying the editable parameter."},
                        "parameterName": {"type": "string", "description": "Parameter name on that feature (its UPPER_SNAKE_CASE constant is swept)."},
                        "values": {
                            "type": "array",
                            "items": {"type": "number"},
                            "description": "Explicit list of values for this parameter (max 25). Mutually exclusive with range.",
                        },
                        "range": {
                            "type": "object",
                            "required": ["min", "max"],
                            "properties": {
                                "min": {"type": "number"},
                                "max": {"type": "number"},
                                "steps": {"type": "integer", "minimum": 2, "maximum": 25},
                                "step": {"type": "number", "exclusiveMinimum": 0},
                            },
                            "additionalProperties": False,
                            "description": "Range specification; provide steps or step. Values clamped to declared parameter bounds.",
                        },
                    },
                    "additionalProperties": False,
                },
                "description": "List of 2+ editable parameters to vary jointly.",
            },
            "method": {
                "type": "string",
                "enum": ["full_factorial", "lhs"],
                "default": "full_factorial",
                "description": "Design-point generation strategy. full_factorial enumerates the Cartesian product of each parameter's values (must fit inside budget). lhs draws a Latin hypercube of exactly `budget` points over each parameter's range {min, max} (one point per stratum in every parameter; steps/step unused; an explicit values list is refused for lhs).",
            },
            "budget": {"type": "integer", "minimum": 2, "maximum": 64, "default": 64, "description": "full_factorial: maximum number of design points; lhs: the number of points drawn. With verify_convergence, reserve three of 64 runs and screen at most 61 points."},
            "objective": {"type": "string", "enum": ["min_mass", "min_displacement", "min_stress"], "default": "min_mass"},
            "stress_limit": {"type": "number"},
            "safety_factor": {"type": "number", "default": 1.0},
            "displacement_limit": {"type": "number"},
            "mesh_size_mm": {"type": "number"},
            "timeout": {"type": "integer", "default": 180},
            "density": {"type": "number", "description": "Optional material density in kg/m^3 -> mass in kg; omitted -> mass ranks by solid volume in mm^3."},
            "seed": {"type": "integer", "description": "Random seed for lhs. Omitted -> one is drawn and reported as `seed`, so every run is reproducible."},
        },
        "additionalProperties": False,
        "description": (
            "[APPROVAL REQUIRED] Multi-parameter DOE sizing study: jointly vary 2+ editable "
            "parameters, solve eligible design points with the real static solver (Gmsh + CalculiX), "
            "and rank by objective subject to stress/displacement constraints. Baseline is never "
            "modified; recommendation is applied through approval-gated cad.edit_parameter. "
            "Budget capped at 64 solver executions."
        ),
    },

    "opt.derive_problem_from_cae": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "dimension": {"type": "string", "enum": ["2d", "3d"],
                          "description": "2d (default) projects to a plane; 3d builds a structured voxel grid (no projection). 3d returns status=needs_user_input if BCs can't be safely mapped."},
            "resolution": {"type": "integer", "description": "2D: cells along the longest design-space axis (default 48)."},
            "resolution_3d": {"type": "integer", "description": "3D: voxels along the longest axis (default 16) — keep small."},
            "volfrac": {"type": "number", "description": "Target volume fraction (default 0.5; 0.3 for 3d)."},
            "penalty": {"type": "number", "description": "SIMP penalization exponent (default 3.0)."},
            "rmin": {"type": "number", "description": "Sensitivity filter radius in cells (default 1.5)."},
            "max_iters": {"type": "integer", "description": "Optimizer iteration cap (default 200, 2d and 3d). The result reports converged / final_change / max_iters_reached, so a truncated run is visible."},
            "design_space_node": {"type": "string", "description": "Body to optimize (default: the largest single solid). Pass 'whole_model' for the envelope spanning every body — needed when the load enters through a different part. A refusal lists the valid names in design_space_candidates."},
        },
        "additionalProperties": True,
        "description": (
            "Derive a topology-optimization problem (grid + supports + loads + design space) from "
            "the project's CAE setup + geometry. dimension=2d (default) projects to a plane; 3d "
            "keeps the full 3D layout. Read-only; returns problem + derivation (or needs_user_input)."
        ),
    },
    "opt.writeback_to_shape_ir": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "method": {
                "type": "string",
                "enum": ["contour", "voxels", "surface", "smooth_mesh", "marching_cubes"],
                "description": (
                    "Geometry for the optimized body. 2D: 'contour' (default) = smooth "
                    "marching-squares boundary, extruded; 'voxels' = blocky cells. 3D: "
                    "'surface'/'smooth_mesh'/'marching_cubes' (default) = smooth marching-cubes "
                    "mesh proxy (a smooth_mesh_proxy node); 'voxels' = blocky voxel union. 3D "
                    "outputs are mesh / lossy / preview-only / not production CAD (no B-Rep)."
                ),
            },
            "boundary": {
                "type": "string",
                "enum": ["spline", "polygon"],
                "description": (
                    "For method=contour, how boundary loops are interpreted: 'spline' "
                    "(default) = closed periodic spline (CAD-friendly curve / clean NURBS "
                    "edge in B-Rep, densified smooth polygon in mesh); 'polygon' = straight "
                    "segments."
                ),
            },
            "representation": {
                "type": "string",
                "description": (
                    "Compile target for the optimized body. Default brep_build123d -> "
                    "analytic faces an engineer can pick / export to STEP / feed back into "
                    "CAD/CAE; manifold_mesh -> watertight mesh (also the auto-fallback if "
                    "the B-Rep build fails to execute)."
                ),
            },
            "cell_size": {
                "type": "array",
                "items": {"type": "number"},
                "description": "In-plane voxel cell size [sx, sy] in mm (default [1, 1]).",
            },
            "thickness": {"type": "number", "description": "Extrusion depth in Z (default = larger cell edge)."},
            "origin": {"type": "array", "items": {"type": "number"}, "description": "Field origin [x, y, z]."},
            "node_id": {"type": "string", "description": "Override the generated Shape IR node id."},
        },
        "additionalProperties": True,
        "description": (
            "Author the topology-optimization result back into geometry/shape_ir.json as one "
            "density_voxels node and recompile. Run opt.run_topology_optimization first."
        ),
    },
    "opt.topology_to_sizing": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
        },
        "additionalProperties": False,
        "description": (
            "Bridge a 2D contour topology writeback to a sizing study. Verifies the "
            "project has a 2D topology result and a contour writeback (extruded_region), "
            "auto-parameterizes the recovered thickness, and writes the full optimization-"
            "study envelope plus a chain-linkage decision-log entry. Refuses 3D / voxel "
            "inputs with needs_user_input. Run opt.writeback_to_shape_ir (method=contour) first."
        ),
    },
    "opt.design_study_summary": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
        },
        "additionalProperties": False,
        "description": (
            "Read-only design-study artifact envelope for external agents. Reports "
            "whether ranking, recommendation, optimization report, surrogate proposals, "
            "and convergence artifacts exist, with per-artifact unavailable reasons. "
            "Does NOT validate, execute, evaluate, rank, accept, run CAE, or modify "
            "the baseline; artifact presence does not mean a candidate was accepted."
        ),
    },
    "opt.propose_candidates": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "algorithm": {
                "type": "string",
                "enum": ["grid", "random", "latin_hypercube", "lhs"],
                "description": "Sampling algorithm (default: read from optimization_study.json or 'grid').",
            },
            "count": {
                "type": "integer", "minimum": 1,
                "description": "Number of candidates to generate (for random/LHS; auto-computed for grid).",
            },
            "seed": {
                "type": "integer",
                "description": "Random seed for reproducibility (default: 0 or from study config).",
            },
            "max_candidates": {
                "type": "integer", "minimum": 1,
                "description": "Hard cap on emitted candidates (default: 50 or from study).",
            },
            "overwrite": {
                "type": "boolean",
                "description": "Overwrite existing candidate patches with the same IDs (default: false).",
            },
        },
        "additionalProperties": False,
        "description": (
            "Generate candidate parameter sets from optimization variables. "
            "Reads analysis/optimization_variables.json and optionally "
            "analysis/optimization_study.json, runs the sampler, and writes "
            "candidates to patches/design_candidates/<cid>.json. Does NOT "
            "execute candidates, recompile geometry, run CAE, or modify baseline."
        ),
    },
    "opt.run_candidates": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "candidate_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Explicit, ordered candidate ids to execute. Omit to run all "
                    "candidates discovered in the package."
                ),
            },
            "compile": {
                "type": "boolean",
                "description": (
                    "Recompile each candidate in a throwaway copy (default true). "
                    "false applies the patch only, with honestly partial evaluation."
                ),
            },
            "max_candidates": {
                "type": "integer", "minimum": 0,
                "description": "Hard cap on candidates executed this call; remainder is reported as skipped.",
            },
        },
        "additionalProperties": False,
        "description": (
            "Execute proposed design-study candidates into derived workspaces "
            "(candidates/<cid>/). Applies each patch to a DERIVED copy of the "
            "baseline Shape IR, optionally recompiling in a throwaway copy. "
            "Failures are recorded per-candidate and the batch continues. Does "
            "NOT run CAE, accept any candidate, or modify the baseline."
        ),
    },
    "opt.evaluate_candidates": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "candidate_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Explicit, ordered candidate ids to evaluate. Omit to evaluate "
                    "all executed candidates (those with a derived workspace)."
                ),
            },
            "cae": {
                "type": "boolean",
                "description": (
                    "Derive each candidate's CAE setup and normalize CAE evidence "
                    "before evaluating (default false). Solver execution stays "
                    "disabled unless allow_solver_execution is set."
                ),
            },
            "mode": {
                "type": "string",
                "description": "CAE evaluation mode (forwarded when cae=true; e.g. prepare_only).",
            },
            "allow_solver_execution": {
                "type": "boolean",
                "description": "Permit candidate-local solver execution when cae=true (best-effort/skipped in v0).",
            },
            "max_candidates": {
                "type": "integer", "minimum": 0,
                "description": "Hard cap on candidates evaluated this call; remainder is reported as skipped.",
            },
        },
        "additionalProperties": False,
        "description": (
            "Evaluate executed design-study candidates from candidate-local "
            "evidence. Normalizes mass / volume / max_stress / max_deflection / "
            "min_safety_factor, evaluates constraints, and classifies feasibility. "
            "Missing CAE metrics are recorded honestly as unknown. Writes "
            "candidates/<cid>/analysis/evaluation.json. Does NOT accept any "
            "candidate or modify the baseline."
        ),
    },
    "opt.rank_candidates": {
        "type": "object",
        "required": ["project_id"],
        "properties": {"project_id": {"type": "string"}},
        "additionalProperties": False,
        "description": (
            "Rank evaluated design-study candidates (advisory). Classifies "
            "feasibility, scores against the objective + constraints, and writes "
            "analysis/design_study_candidate_ranking.json. best_candidate_id is set "
            "only for a feasible, improving, high-confidence candidate. Does NOT "
            "accept a candidate, run CAE, or modify the baseline."
        ),
    },
    "opt.explain_recommendation": {
        "type": "object",
        "required": ["project_id"],
        "properties": {"project_id": {"type": "string"}},
        "additionalProperties": False,
        "description": (
            "Explain the candidate ranking as an advisory, reason-coded "
            "recommendation. Reads the ranking (run opt.rank_candidates first) and "
            "writes analysis/optimization_recommendation.json. Advisory only — does "
            "NOT accept a candidate, run CAE, or modify the baseline."
        ),
    },
    "opt.accept_candidate": {
        "type": "object",
        "required": ["project_id", "candidate_id"],
        "properties": {
            "project_id": {"type": "string"},
            "candidate_id": {"type": "string"},
            "accepted_by": {
                "type": "string",
                "description": "Who is accepting (recorded in provenance; default 'agent').",
            },
            "reasoning": {
                "type": "string",
                "description": "Optional human-readable rationale recorded with the acceptance.",
            },
            "override_unsafe": {
                "type": "boolean",
                "description": (
                    "Force acceptance of a candidate that is not best_candidate_id or "
                    "not safe_to_accept (default false). Recorded as a warning."
                ),
            },
        },
        "additionalProperties": False,
        "description": (
            "[APPROVAL REQUIRED] Accept one ranked design-study candidate into a "
            "derived accepted workspace (accepted/<cid>/). Eligible only when feasible "
            "and best_candidate_id + safe_to_accept, unless override_unsafe is set. "
            "Does NOT overwrite baseline geometry, auto-promote, or claim production "
            "approval."
        ),
    },
    "opt.write_report": {
        "type": "object",
        "required": ["project_id"],
        "properties": {"project_id": {"type": "string"}},
        "additionalProperties": False,
        "description": (
            "Aggregate the optimization study into diagnostics/optimization_report.json "
            "from existing package artifacts (problem, variables/objectives/constraints, "
            "candidates + metrics, ranking, failed candidates, recommendation, "
            "acceptance, decision log). Read-only with respect to engineering state; "
            "does NOT execute/evaluate/rank/accept candidates, run CAE, or modify the "
            "baseline."
        ),
    },
    "opt.propose_next": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "algorithm": {"type": "string", "enum": ["trust_region", "slsqp", "bayesian", "genetic"],
                          "description": "Proposer algorithm: trust_region (default), slsqp, bayesian, or genetic."},
            "count": {"type": "integer", "minimum": 1,
                      "description": "Number of candidates to propose this round (default 4)."},
            "shrink": {"type": "number", "exclusiveMinimum": 0, "maximum": 1,
                       "description": "Trust-region radius shrink factor per iteration (default 0.5)."},
            "seed": {"type": "integer", "description": "Random seed for reproducibility (default 0)."},
        },
        "additionalProperties": False,
        "description": (
            "Propose the next batch of candidates by trust-region local refinement, "
            "SLSQP local step, Bayesian surrogate, or genetic algorithm. Writes candidate patches; does NOT run/evaluate/"
            "accept candidates or modify the baseline."
        ),
    },
    "opt.check_convergence": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "evaluations_total": {"type": "integer", "minimum": 0,
                                  "description": "Override the total-evaluations count (default: candidate count)."},
            "failures_this_round": {"type": "integer", "minimum": 0,
                                    "description": "Number of failed candidates this round (default 0)."},
            "had_success": {"type": "boolean",
                            "description": "Whether this round produced any successful candidate (default true)."},
            "proposer_exhausted": {"type": "boolean",
                                   "description": "Signal that the proposer cannot suggest a new point (default false)."},
        },
        "additionalProperties": False,
        "description": (
            "Record the current iteration's incumbent into "
            "analysis/optimization_iterations.json and return a deterministic, advisory "
            "convergence verdict. Advisory only — never accepts a candidate, runs CAE, "
            "or modifies the baseline."
        ),
    },
    "opt.select_optimizer": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "optimizer": {
                "type": "string",
                "enum": ["trust_region", "slsqp", "bayesian", "genetic"],
                "description": (
                    "Optional explicit override. When omitted the chooser reads "
                    "optimization_variables.json + optimization_study.json and picks "
                    "deterministically."
                ),
            },
        },
        "additionalProperties": False,
        "description": (
            "Deterministically select an optimizer for the design study and append a "
            "reason-coded entry to analysis/optimization_decision_log.json. Chooses "
            "trust_region (default), slsqp, bayesian, or genetic based on variable types, "
            "dimensionality, and CAE-availability. Honors explicit optimizer override. "
            "No search runs inside the call."
        ),
    },
    "opt.run_assembly_topology_optimization": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "optimizer": {
                "type": "string",
                "description": "Optimizer backend. Defaults to simp_2d or simp_3d from the derived problem dimension.",
            },
            "writeback": {
                "type": "boolean",
                "description": "Write a selected-part derived optimized Shape IR artifact when safe (default true).",
            },
            "method": {
                "type": "string",
                "enum": ["contour", "voxels", "surface", "smooth_mesh", "marching_cubes"],
                "description": "Selected-part writeback geometry method. Defaults to contour for 2D and smooth_mesh for 3D.",
            },
            "representation": {
                "type": "string",
                "description": "Selected-part derived Shape IR representation. Defaults to brep_build123d for 2D and manifold_mesh for 3D.",
            },
            "boundary": {
                "type": "string",
                "enum": ["spline", "polygon"],
                "description": "2D contour boundary style for selected-part writeback (default spline).",
            },
        },
        "additionalProperties": True,
        "description": (
            "Explicitly run assembly-aware topology optimization for one selected design part. "
            "Consumes analysis/assembly_topopt_problem.json and analysis/topology_optimization_problem.json, "
            "calls the existing optimizer, writes assembly diagnostics/provenance, and creates selected-part "
            "derived artifacts without overwriting package-level geometry or reference parts."
        ),
    },
    "cae.map_results": {
        "type": "object",
        "required": ["project_id"],
        "properties": {"project_id": {"type": "string"}},
        "additionalProperties": True,
        "description": (
            "Map CAE results (computed_metrics + field_regions) back to topology "
            "entities, object_registry objects, and source_ir_node. Writes "
            "analysis/cae_result_map.json. Read-only analysis (no solver)."
        ),
    },
    "aieng.find_projects_by_part": {
        "type": "object",
        "required": ["query"],
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Substring matched case-insensitively against named-part labels, "
                    "e.g. 'optimus', 'bracket', 'mounting_hole'."
                ),
            },
        },
        "additionalProperties": True,
        "description": "Find projects whose geometry contains a named part matching the query.",
    },

    # ── read-only inspection ──────────────────────────────────────────────────
    "aieng.inspect_package": _project_id_schema({"properties": {
        "compare_step_to": {
            "type": "object", "additionalProperties": False,
            "required": ["project_id", "reference_member"],
            "properties": {
                "project_id": {"type": "string", "description": "Project containing the delivered STEP."},
                "reference_member": {"type": "string", "enum": ["source", "generated"]},
                "delivered_member": {"type": "string", "enum": ["source", "generated"], "default": "source"},
                "body_map": {
                    "type": "object", "additionalProperties": False,
                    "required": ["reference_sha256", "delivered_sha256", "pairs"],
                    "properties": {
                        "reference_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                        "delivered_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
                        "pairs": {
                            "type": "array", "minItems": 1, "maxItems": MAX_BODY_PAIRS,
                            "items": {
                                "type": "object", "additionalProperties": False,
                                "required": ["reference", "delivered"],
                                "properties": {
                                    "reference": {"type": "string", "pattern": "^body_[0-9]{3}$"},
                                    "delivered": {"type": "string", "pattern": "^body_[0-9]{3}$"},
                                },
                            },
                        },
                    },
                },
            },
            "description": (
                "Compare the primary project's reference_member to delivered_member for added/removed volumes "
                "and bounds in global mm without alignment. For the same project_id, explicitly select source "
                "and generated in either order. Only across projects does delivered_member default to source. "
                "Source does not establish a previous revision. One solid each unless "
                "body_map supplied: use face_query.step_member on each selected member "
                "for both sha256 values and pair every local body_id exactly once on each side. "
                "Exclusive of all other inspection options."
            ),
        },
        "compare_step_pair": {
            "type": "boolean", "enum": [True],
            "description": (
                "Compare geometry/source.step to geometry/generated.step (one solid each): "
                "SHA256, volumes and added/removed XYZ bounds in mm. Exclusive of face_query and displacement_peak_run."
            ),
        },
        "displacement_peak_run": {
            "type": "string",
            "description": (
                "Exact directory ID under simulation/runs from summary members (e.g. run_001), "
                "not a path. Returns peak evidence from that run's single static DISP field "
                "in outputs/result.frd, including ties, plus static_forces evidence when available. Cannot combine with face_query."
            ),
        },
        "face_query": {
            "type": "object",
            "description": (
                "Omit for full inspection. Use {} to page through all stored faces or "
                '{"surface_type":"cylinder"} for cylinders. Follow next_offset until null; '
                "recheck geometry_id and revision_id for stored faces or member and sha256 for STEP. "
                "Cylinders do not prove "
                "hole intent or full depth. axis_point is not a trim endpoint; use bounding_box "
                "for axis-aligned checks and watch for partial or interrupted cylinders."
            ),
            "additionalProperties": False,
            "properties": {
                "step_member": {
                    "type": "string", "enum": ["source", "normalized", "generated"],
                    "description": (
                        "Instead of stored faces, independently read geometry/source.step, geometry/normalized.step or "
                        "geometry/generated.step (one root, one or more closed solids, global mm). "
                        "Import topology uses normalized. On a byte mismatch warning, measure source and normalized "
                        "separately; withhold project acceptance if measurements conflict pending clarification. "
                        "Filter by body_id. IDs are inspection-only, not project selections. No fit check."
                    ),
                },
                "surface_type": {
                    "type": "string", "minLength": 1,
                    "description": "Exact surface type, e.g. plane or cylinder.",
                },
                "body_id": {"type": "string", "minLength": 1},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
            },
        },
    }}),
    "aieng.agent_context": _project_id_schema(),
    "aieng.read_audit_log": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 500,
                "description": "Max number of audit entries to return (default 50).",
            },
        },
        "additionalProperties": True,
    },
    "aieng.validate": _project_id_schema(),
    "aieng.write_completeness_report": _project_id_schema(),
    "cad.export_step": {
        "type": "object",
        "required": ["project_id", "output_path"],
        "properties": {
            "project_id": {"type": "string"},
            "output_path": {"type": "string"},
            "overwrite": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
    "cad.generate_drawing": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "title": {"type": "string", "description": "Default: the project name."},
            "drawing_number": {"type": "string"},
            "drawn_by": {"type": "string"},
            "general_tolerance": {"type": "string", "description": "As the user states it, e.g. ISO 2768-mK."},
            "material": {"type": "string", "description": "Default: the material recorded in the project."},
            "sheet": {"type": "string", "enum": ["A4", "A3", "A2", "A1"], "description": "Default A3."},
            "projection": {
                "type": "string",
                "enum": ["first_angle", "third_angle"],
                "description": "Default first_angle (ISO, Europe and China). third_angle for the US and Japan.",
            },
        },
    },
    "report.generate": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "load_envelope": {
                "type": "object",
                "description": "Check selected archived runs. For coverage, include ALL requested load_cases_n, even missing cases. target_element_size_mm requires load_cases_n.",
                "dependentRequired": {"target_element_size_mm": ["load_cases_n"]},
                "required": ["run_ids", "component", "limit_mm"],
                "additionalProperties": False,
                "properties": {
                    "run_ids": {
                        "type": "array", "minItems": 1, "uniqueItems": True,
                        "items": {"type": "string", "pattern": "^run_[0-9]{3}$"},
                    },
                    "component": {"type": "string", "enum": ["Ux", "Uy", "Uz"]},
                    "limit_mm": {"type": "number", "exclusiveMinimum": 0},
                },
            },
            "format": {
                "type": "string",
                "enum": ["html", "pdf"],
                "description": (
                    "html (default) or pdf. pdf writes the PDF beside the HTML, printed by the "
                    "Chrome, Edge or Chromium on this machine."
                ),
            },
            "include_html": {
                "type": "boolean",
                "description": (
                    "Also return the HTML inline (~60 KB). Default false: the report is "
                    "written to <project>/reports/ and its path returned."
                ),
            },
        },
        "additionalProperties": True,
        "description": (
            "Engineering report export. Assembles existing project/package evidence "
            "into self-contained HTML, writes it to the project's reports/ folder "
            "(never into the .aieng package) and returns the path plus a summary, "
            "without running CAD builds, meshers, solvers or post-processing tools. "
            "Optional cad_review rechecks explicit CAD targets at the starting pose only."
        ),
    },
    "aieng.value_demo_check": {
        "type": "object",
        "properties": {
            "project_id": {
                "type": "string",
                "description": "Workbench project ID whose current .aieng package should be checked.",
            },
            "package_path": {
                "type": "string",
                "description": "Optional explicit .aieng package path for local/offline checks.",
            },
        },
        "additionalProperties": True,
        "description": (
            "Read-only issue #368 value-demo evidence checker. Accepts project_id "
            "or package_path and reports pass/warn/fail evidence checks without "
            "running CAD, meshing, solver, post-processing, report generation, or writes."
        ),
    },
    "aieng.update_validation_status": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "status": {
                "type": "object",
                "description": "Per-category validation status fields to merge.",
            },
        },
        "additionalProperties": True,
    },

    # ── conversion ────────────────────────────────────────────────────────────
    "aieng.convert": {
        "type": "object",
        "required": ["project_id", "sourcePath"],
        "properties": {
            "project_id": {"type": "string"},
            "sourcePath": {
                "type": "string",
                "description": "Absolute path to .step, .stp, .FCStd, .shape.json, .shape_ir.json or a local .aieng package (empty project only, 512 MiB each compressed and expanded, 10000 entries maximum).",
            },
            "newRevision": {
                "type": "boolean",
                "default": False,
                "description": (
                    "For a project with an active package, import a STEP/STP sourcePath (even a "
                    "same-name file) as a new active revision without overwriting originals. "
                    "Omit outPath, overwrite and custom converter options. Then check geometry "
                    "in aieng.agent_context and revalidate conditions."
                ),
            },
            "executeShapeIr": {
                "type": "boolean",
                "description": "For Shape IR sources, execute the generated build123d source and publish a viewer preview (default true).",
            },
        },
        "additionalProperties": True,
    },

    # ── CAD generation (agent writes the code, we execute) ───────────────────
    "cad.confirm_modeling_plan": {
        "type": "object",
        "required": ["project_id", "summary", "steps"],
        "properties": {
            "project_id": {"type": "string"},
            "summary": {
                "type": "string",
                "description": "Concise user-facing summary of the proposed modeling plan.",
            },
            "steps": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "string"},
                "description": "Ordered CAD creation/edit and review steps covered by this approval.",
            },
            "assumptions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Important dimensions, defaults, and interpretation assumptions.",
            },
            "scope": {
                "type": "string",
                "description": "Boundary of the approved work; material scope changes require another confirmation.",
            },
        },
        "additionalProperties": False,
    },
    "cad.execute_build123d": {
        "type": "object",
        "required": ["project_id", "code"],
        "properties": {
            "project_id": {"type": "string"},
            "expected_revision_id": {
                "type": "string",
                "pattern": "^(0|[1-9][0-9]*)$",
                "description": (
                    "Optional revision_id from cad.get_source for replace or append. "
                    "Omit for a new model. On stale_revision, reread cad.get_source and review the edit."
                ),
            },
            "name": {
                "type": "string",
                "description": (
                    "Optional human-recognizable project name (e.g. 'Optimus + Bumblebee'). "
                    "Set this so the project is findable in list_projects instead of staying "
                    "the default 'STEP workbench project'. If omitted, a placeholder-named "
                    "project is auto-named from its part labels."
                ),
            },
            "code": {
                "type": "string",
                "description": (
                    "Full build123d Python script. Must bind the final model to a "
                    "variable named `result`. Do NOT include export calls — the runner "
                    "adds them. To name parts so you can reference them later, set "
                    "`.label` on shapes and combine with Compound, e.g. "
                    "`fl = Cylinder(3, 30); fl.label = 'motor_pod_FL'; "
                    "result = Compound(children=[body, fl])` — labels appear as named "
                    "parts in topology_map and feature_graph. "
                    "For persistent concentric + flush mates, after labeling shapes use "
                    "`washer = mate_concentric_flush(washer, plate, moving_radius=BORE_R, "
                    "fixed_radius=HOLE_R, moving_normal=(0,0,-1), fixed_normal=(0,0,1))` "
                    "then `result = Compound(children=[plate, washer])`. Returns a moved copy. "
                    "Each radius must select one cylindrical face by default. Directional selection "
                    "requires exactly two cylindrical faces of the requested radius on every rebuild. Use "
                    "fixed_axis_side='+X' or moving_axis_side='-X' (+X/-X/+Y/-Y/+Z/-Z) to select "
                    "the unique extreme axis along that world direction projected into the seat plane "
                    "before mating. Ties and directions along the axis fail. The selected cylinder "
                    "must share a seat edge; use the same seat radius to reference its rim. Each outward "
                    "normal (defaults shown, world coordinates before mating) selects planes perpendicular "
                    "to that axis. Optionally add moving_seat_radius=FLANGE_R and/or fixed_seat_radius=RIM_R "
                    "to require a shared edge with that cylinder. Exactly one plane per part must remain. "
                    "Use UPPER_SNAKE_CASE dimensions and hole positions "
                    "for cad.edit_parameter to rebuild both constraints. No fit or collision check. "
                    "Also set `.color = Color(r, g, b)` (RGB in 0..1) on each part — "
                    "colors render in the multi-view thumbnail AND travel through to "
                    "the GLB that the UI viewer shows, so a user looking at the model "
                    "sees the colors you assigned. "
                    "In mode=append, the previous model is available as `previous_result`."
                ),
            },
            "mode": {
                "type": "string",
                "enum": ["replace", "append"],
                "description": (
                    "replace (default): the script defines the whole model. "
                    "append: requires cad.get_source has_base=true. The existing model "
                    "(including an imported STEP) is available as `previous_result`. "
                    "Assign the edited model to `result`, e.g. `result = previous_result - cutter` "
                    "or `result = Compound(children=[previous_result, new_part])`. "
                    "Do not replace an imported base first."
                ),
            },
            "write_files": {
                "type": "boolean",
                "description": "Write artifacts into the .aieng package (default true).",
            },
            "model_kind": {
                "type": "string",
                "enum": ["auto", "organic", "mechanical"],
                "description": (
                    "Gates the feature-graph heuristics (default auto). "
                    "'mechanical' runs bolt-pattern + base-plate detection; "
                    "'organic' skips them (use for characters/vehicles/products, "
                    "where those heuristics mislabel limb cylinders as mounting holes). "
                    "'auto' infers from part labels and whether the organic helpers "
                    "(lofted_stack/capsule/…) are used."
                ),
            },
            "timeout": {
                "type": "integer",
                "minimum": 1,
                "maximum": 600,
                "description": "Subprocess timeout in seconds (default 60).",
            },
            "thumbnail": {
                "type": "boolean",
                "description": (
                    "Return a rendered PNG so you can visually verify the geometry "
                    "(default true). The image is a 2x2 contact sheet with four "
                    "labelled views: front, side, top, iso — each catches problems "
                    "the others hide (alignment in front, depth in side, layout in "
                    "top, overall form in iso). Per-part `.color` values applied to "
                    "build123d shapes are honored. The MCP client receives this as an "
                    "image content block. Set false to skip rendering."
                ),
            },
            "response_detail": {
                "type": "string",
                "enum": ["full", "compact"],
                "description": (
                    "Response verbosity. full (default) returns the full geometry_report "
                    "and thumbnail unless thumbnail=false. compact returns a one-line "
                    "geometry_report summary, omits the feature graph and keeps the thumbnail "
                    "(pass thumbnail=false to skip it); "
                    "use compact for iterative MCP loops to reduce tokens."
                ),
            },
        },
        "additionalProperties": True,
    },

    # ── CAD skill planner (read-only, agent-orchestrated) ───────────────────
    "cad.plan_build123d_skill": {
        "type": "object",
        "required": ["project_id", "message"],
        "properties": {
            "project_id": {"type": "string"},
            "message": {
                "type": "string",
                "description": "Natural-language CAD request to route through a deterministic CAD skill template.",
            },
            "outer_diameter_mm": {
                "type": "number",
                "description": "Optional explicit flange outside diameter override.",
            },
            "thickness_mm": {
                "type": "number",
                "description": "Optional explicit flange thickness override.",
            },
            "center_bore_diameter_mm": {
                "type": "number",
                "description": "Optional explicit center bore diameter override.",
            },
            "bolt_circle_diameter_mm": {
                "type": "number",
                "description": "Optional explicit bolt pitch-circle diameter override.",
            },
            "bolt_hole_diameter_mm": {
                "type": "number",
                "description": "Optional explicit bolt through-hole diameter override.",
            },
            "bolt_hole_count": {
                "type": "integer",
                "minimum": 2,
                "maximum": 16,
                "description": "Optional explicit bolt-hole count override.",
            },
        },
        "additionalProperties": True,
    },

    # ── Reference image attach (per-project, used by thumbnails) ─────────────
    "cad.set_reference_image": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "image_url": {
                "type": "string",
                # Machine-checkable half of the runtime contract, so a client can
                # reject `file://` before the call rather than after. The rest of
                # it — exactly one source, and a destination that is not
                # loopback/private/link-local — is not expressible here: the
                # first needs `not`/`oneOf`, which no other tool schema in this
                # file uses and which LLM tool binders handle unevenly, and the
                # second needs DNS. Both are enforced at runtime and stated
                # below. Case-insensitive by character class: JSON Schema
                # patterns carry no flags field, and the runtime lowercases.
                # The leading `\s*` mirrors the runtime's `.strip()`, because a
                # schema stricter than the runtime it advertises is its own
                # defect — it would refuse a padded URL the tool then accepts.
                "pattern": r"^\s*[Hh][Tt][Tt][Pp][Ss]?://",
                "description": (
                    "http:// or https:// URL of a reference image "
                    "(jpg/png/webp). Fetched server-side, downscaled to fit "
                    "800x800, and stored as geometry/reference.png in the "
                    ".aieng package. Other schemes are refused, as is a host "
                    "that resolves to a loopback/private/link-local address — "
                    "use image_path for a file on this host. Pass exactly one "
                    "of image_url / image_path."
                ),
            },
            "image_path": {
                "type": "string",
                "description": (
                    "Local file path to a reference image, when it is on the "
                    "workbench host (e.g. /tmp/optimus_ref.jpg). Pass exactly "
                    "one of image_url / image_path — giving both is refused "
                    "rather than resolved by precedence. Either source is "
                    "capped at 25 MB and 80 megapixels."
                ),
            },
            "description": {
                "type": "string",
                "description": "Short caption for the reference, stored in geometry/reference.json.",
            },
        },
        "additionalProperties": True,
    },

    "cad.search_reference_image": {
        "type": "object",
        "required": ["project_id", "query"],
        "properties": {
            "project_id": {"type": "string"},
            "query": {
                "type": "string",
                "description": (
                    "Free-text image search, e.g. 'Boeing 747 side view' or "
                    "'Eames lounge chair'. Searched against Wikimedia Commons; "
                    "the best-ranked raster match is fetched and attached as "
                    "the project's reference image."
                ),
            },
            "source": {
                "type": "string",
                "description": "Reference source; only 'wikimedia' is supported (default).",
            },
            "description": {
                "type": "string",
                "description": "Optional caption override stored in geometry/reference.json.",
            },
        },
        "additionalProperties": True,
    },

    # ── Critique: deterministic engineering audit (read-only) ───────────────
    "cad.critique": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "mode": {
                "type": "string",
                "enum": ["auto", "engineering", "geometry"],
                "description": (
                    "auto (default): geometry sanity + engineering audit when the "
                    "model has canonically-labelled engineering features (rib/"
                    "base_plate/mounting_hole/...). engineering: force the "
                    "manufacturing audit. geometry: only basic sanity checks "
                    "(component counts, floating components)."
                ),
            },
            "process": {
                "type": "string",
                "enum": ["cnc", "sheet_metal", "fdm", "sla"],
                "description": (
                    "Target manufacturing process rule pack. cnc (default) uses "
                    "3mm wall / 2mm corner / standard drill checks. sheet_metal "
                    "uses 2mm / 0.5mm / standard drills. fdm and sla relax wall "
                    "and corner limits and skip standard-hole checking."
                ),
            },
            "min_wall_mm": {
                "type": "number",
                "description": "Override the selected process rule pack's min wall thickness.",
            },
            "min_corner_radius_mm": {
                "type": "number",
                "description": "Override the selected process rule pack's min internal corner radius.",
            },
        },
        "additionalProperties": True,
    },

    # ── Design review: critique + structure + fix targets (read-only) ───────
    "cad.design_review": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "mode": {
                "type": "string",
                "enum": ["auto", "engineering", "geometry"],
                "description": "Forwarded to cad.critique (default auto).",
            },
            "min_wall_mm": {
                "type": "number",
                "description": "Forwarded to cad.critique (default 3mm = CNC aluminium).",
            },
            "min_corner_radius_mm": {
                "type": "number",
                "description": "Forwarded to cad.critique (default 2mm).",
            },
            "response_detail": {
                "type": "string",
                "enum": ["compact", "full"],
                "description": (
                    "compact: prioritized actions + summary only. full (default): "
                    "also includes every enriched finding."
                ),
            },
        },
        "additionalProperties": True,
    },

    "cad.tolerance_stackup": {
        "type": "object",
        "required": ["contributors"],
        "properties": {
            "contributors": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["nominal", "plus", "minus"],
                    "properties": {
                        "name": {"type": "string", "description": "Human-readable label for this contributor (e.g. \"wall_a\", \"bolt_spacing\")."},
                        "nominal": {"type": "number", "description": "Central dimension value."},
                        "plus": {"type": "number", "description": "Upper-side tolerance (added to nominal)."},
                        "minus": {"type": "number", "description": "Lower-side tolerance. May be positive (subtracted from nominal) or negative (interpreted as a magnitude)."},
                        "distribution": {"type": "string", "enum": ["normal", "uniform"], "description": "Distribution assumption for RSS (default normal)."},
                    },
                    "additionalProperties": False,
                },
                "description": "Ordered 1D dimension chain. Each contributor contributes its nominal and tolerance to the stack-up.",
            },
            "confidence_level": {
                "type": "number",
                "minimum": 0.5,
                "maximum": 0.9999,
                "default": 0.95,
                "description": "Confidence level for the RSS band (default 0.95).",
            },
        },
        "additionalProperties": False,
        "description": (
            "Read-only 1D tolerance stack-up: given an ordered chain of dimensions "
            "with tolerances, compute worst-case (arithmetic) and statistical RSS "
            "min/max. Reports controlling contributors and honesty notes about "
            "independence and the +/- 3-sigma assumption. No geometry mutation, no solver."
        ),
    },

    "cad.validate_subpart": {
        "type": "object",
        "required": ["code"],
        "properties": {
            "code": {
                "type": "string",
                "description": (
                    "A build123d fragment to run in isolation. Assign the final shape to "
                    "`result` to validate it; leave no result variable to inspect instead "
                    "(e.g. import_step and print face information). No export calls. "
                    "High-level helpers are available. Returns stdout up to 12,000 characters "
                    "on success or failure, with stdout_truncated and stdout_chars (full "
                    "length) when truncated; this is not a subprocess memory bound."
                ),
            },
            "timeout": {
                "type": "integer",
                "minimum": 1,
                "maximum": 600,
                "description": "Subprocess timeout in seconds (default 60).",
            },
            "project_id": {
                "type": "string",
                "description": (
                    "Optional. Supply for imported_step(sha256) in your fragment to load the "
                    "original packaged STEP, not the current edited model. See cad.get_source for the digest."
                ),
            },
        },
        "additionalProperties": False,
        "description": (
            "Read-only: execute a build123d fragment in an isolated subprocess (no "
            "package write, no project mutation) and return stdout. If execution leaves "
            "no result variable, mode=inspect skips export and makes no validity claim. "
            "Errors remain errors. With result, report whether it builds into a "
            "usable solid — build success or the exact error, a non-empty-solid check, "
            "solid/face counts, per-part + total volume/area, and the union bounding "
            "box. Use it to verify a sub-structure (a sketch->solid, a boolean, one "
            "sub-assembly) BEFORE committing it via cad.execute_build123d or "
            "cad.replace_part, instead of one-shotting a whole complex model. "
            "'valid' means it builds into a non-empty solid — NOT a manifold/watertight "
            "or manufacturability guarantee."
        ),
    },

    # ── Assembly authoring (write parts/mates into Assembly IR v0) ───────────
    "cad.define_part": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "part_id": {"type": "string", "description": "Stable id for the part; defaults to geometry_ref, then name."},
            "name": {"type": "string", "description": "Human-readable part name."},
            "role": {
                "type": "string",
                "enum": ["design_part", "reference_part", "fixture", "load_source", "fastener", "external_context"],
                "description": "Assembly role (default design_part).",
            },
            "geometry_ref": {
                "type": "string",
                "description": (
                    "Named part label (.label in the CAD Compound) to link this assembly part to. "
                    "Verified against the model topology when present; an unresolved ref is reported "
                    "honestly (geometry_ref_known=false), never fabricated."
                ),
            },
            "transform": {
                "type": "object",
                "additionalProperties": True,
                "description": "Optional placement, e.g. {\"translation\": [x,y,z], \"rotation_euler_deg\": [rx,ry,rz]}.",
            },
            "material": {"description": "Material name or reference."},
            "editable": {"type": "boolean", "description": "Whether this part is editable (defaults by role)."},
        },
        "additionalProperties": False,
        "description": (
            "Author one part into the project's Assembly IR v0 (assembly/assembly_ir.json), "
            "initialising the IR if absent and refreshing the derived registry / connection "
            "graph / CAE setup draft. Link it to a named CAD part via geometry_ref. "
            "Representation + validation only — no contact physics, no preload, no solver."
        ),
    },
    "cad.define_mate": {
        "type": "object",
        "required": ["project_id", "connection_type", "part_a", "part_b"],
        "properties": {
            "project_id": {"type": "string"},
            "connection_type": {
                "type": "string",
                "enum": ["rigid_tie", "bonded", "bolted_proxy", "welded_proxy", "contact_proxy", "spring_proxy", "unknown"],
                "description": (
                    "Connection (mate) type. rigid_tie/bonded are exact ties; *_proxy types model "
                    "SIMPLIFIED physics and automatically carry honest limitations."
                ),
            },
            "part_a": {"type": "string", "description": "id of the first part — must already be defined via cad.define_part."},
            "part_b": {"type": "string", "description": "id of the second part — must already be defined."},
            "connection_id": {"type": "string", "description": "Stable id; derived from the parts + type if omitted."},
            "interface_a": {"type": "string", "description": "Optional interface id on part_a."},
            "interface_b": {"type": "string", "description": "Optional interface id on part_b."},
            "behavior": {"description": "One value or a list from {load_transfer, positioning_only, preserve_interface}."},
            "parameters": {"type": "object", "additionalProperties": True, "description": "Optional simplified parameters (e.g. stiffness)."},
            "confidence": {"description": "high | medium | low or a number (default low)."},
            "limitations": {
                "type": "array",
                "items": {"type": "string"},
                "description": "What the simplified proxy does NOT capture; auto-filled with an honest default for proxy types if omitted.",
            },
            "mate_predicate": {
                "type": "string",
                "enum": ["concentric", "tangent", "coincident", "clearance"],
                "description": (
                    "Optional engineering relationship to VERIFY against the resolved interface "
                    "geometry: concentric (shaft-in-bore coaxial), tangent (gear pitch circles "
                    "mesh), coincident (mating faces flush), clearance (a target gap). Requires "
                    "interface_a/interface_b. A violated predicate marks the connection geometry invalid."
                ),
            },
            "mate_tolerance_mm": {"type": "number", "description": "Tolerance for the mate predicate (mm)."},
            "expected_clearance_mm": {"type": "number", "description": "Target gap for the 'clearance' predicate (mm)."},
        },
        "additionalProperties": False,
        "description": (
            "Author one connection (mate) between two already-defined assembly parts in the "
            "Assembly IR. Refuses dangling connections (both parts must exist — call cad.define_part "
            "first) and never records a proxy connection without limitations. v0 proxy honesty: "
            "positioning + simplified load transfer only; no contact mechanics, no bolt preload, no solver."
        ),
    },

    "cad.define_interface": {
        "type": "object",
        "required": ["project_id", "part_id", "semantic_role"],
        "properties": {
            "project_id": {"type": "string"},
            "part_id": {"type": "string", "description": "id of the part (must be defined via cad.define_part) the interface belongs to."},
            "semantic_role": {
                "type": "string",
                "enum": ["mounting_face", "bolt_hole", "contact_face", "weld_face", "load_face", "support_face"],
                "description": "What the interface region is for.",
            },
            "interface_id": {"type": "string", "description": "Stable id; auto-generated from part + role if omitted."},
            "face_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "B-Rep face ids (e.g. face_013 from the brep graph / agent_context) this interface binds to. Verified against the model topology.",
            },
            "edge_ids": {"type": "array", "items": {"type": "string"}, "description": "Optional B-Rep edge ids."},
            "vertex_ids": {"type": "array", "items": {"type": "string"}, "description": "Optional B-Rep vertex ids."},
        },
        "additionalProperties": False,
        "description": (
            "Author one interface that binds an assembly part to specific B-Rep entities "
            "(@face:*). This is what makes a mate geometric: once both parts carry interfaces, a "
            "cad.define_mate that references interface_a/interface_b is resolved to world "
            "coordinates and gets a geometry_status (plausible / warning / invalid). Face refs are "
            "verified against the model topology and reported honestly (face_ids_known true/false/"
            "null), never fabricated. Geometry validation only — no contact, no preload, no solver."
        ),
    },

    "cad.validate_targets": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "expected_motion_id": {
                "type": "string", "pattern": "^[0-9a-f]{64}$", "maxLength": 64,
                "description": "Reviewed saved motion_id. Requires explicit ordered saved targets and "
                               "expected_acceptance_id. Adds continuous moving-to-clearance checks only.",
            },
            "expected_acceptance_id": {
                "type": "string",
                "description": "Prior acceptance_id (64 lowercase SHA-256 hex digits). Must match exactly; use the same ordered targets.",
            },
            "targets": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["kind"],
                    "properties": {
                        "kind": {
                            "type": "string",
                            "enum": [
                                "named_part_present", "feature_present", "part_count",
                                "overall_size", "part_size", "part_center",
                                "no_floating_parts", "no_deep_overlap", "through_bore",
                                "no_interference", "coaxial_within", "faces_flush_within", "clearance_within",
                                "radial_fit_within",
                            ],
                            "description": "The last five require part_a and part_b for exact checks. radial_fit_within accepts either order and requires fit_point_mm and min_clearance_mm.",
                        },
                        "id": {
                            "type": "string",
                            "description": "Label only, not evidence. For report_generate cad_review or "
                                           "cad_save_acceptance, omit or choose a unique, stable, nonblank ID "
                                           "before validation (e.g. shaft_fit; max 128 characters, letters, "
                                           "numbers, spaces or _ . ( ) + - only).",
                        },
                        "start_mm": _RIM_CENTER,
                        "end_mm": _RIM_CENTER,
                        "diameter_mm": {"type": "number", "exclusiveMinimum": 0, "description": "through_bore: required nominal hole diameter."},
                        "part_a": {"type": "string"},
                        "part_b": {"type": "string"},
                        "angle_tolerance_deg": {"type": "number", "description": "coaxial_within (default 1)."},
                        "face_a": {
                            "type": "string",
                            "description": (
                                "faces_flush_within: omit both selectors for the best facing pair. "
                                "Use max_z or min_x for the outermost plane, :N for zero-based inward "
                                "height rank (max_z:1), or @ for location (max_z@-30,0). "
                                "Coordinates are world mm in XYZ order excluding the normal axis."
                            ),
                        },
                        "face_b": {
                            "type": "string",
                            "description": (
                                "As face_a. Use @ on both or neither. Pair max_z@-30,0 with min_z@-30,0 "
                                "(same point and axis, opposite outward normals: max positive, min negative). "
                                "Projection must be strictly inside exactly one trimmed planar face per side "
                                "or the result is unknown, without fallback."
                            ),
                        },
                        "min_plane_distance_mm": {
                            "type": "number", "minimum": 0,
                            "description": (
                                "faces_flush_within: inclusive minimum signed gap between opposing planar "
                                "faces with overlapping projections. Requires face_a, face_b and explicit "
                                "tolerance_mm as inclusive maximum. Both bounds must be finite and nonnegative. "
                                "Check no_interference separately."
                            ),
                        },
                        **_FIT_POINT_PROPERTIES,
                        "min_clearance_mm": {
                            "type": "number",
                            "description": "clearance_within: minimum whole-solid distance (zero for touching parts). radial_fit_within: required finite nonnegative lower bound on local signed clearance (bore radius minus pin radius minus axis offset).",
                        },
                        "max_clearance_mm": {"type": "number", "description": "clearance_within: upper bound on whole-solid distance. radial_fit_within: optional upper bound on the widest gap (bore radius minus pin radius plus axis offset), at least min_clearance_mm."},
                        "part": {"type": "string", "description": "through_bore: optional exact, case-sensitive current leaf solid ID (omit only for a single solid). For named_part_present / part_size / part_center: named part."},
                        "feature_type": {"type": "string", "description": "Feature type for feature_present (e.g. mounting_hole_pattern, fillet)."},
                        "size_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3, "description": "[x,y,z] expected size."},
                        "center_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3, "description": "[x,y,z] expected center."},
                        "tolerance_mm": {"type": "number", "description": "Size/position tolerance (default 1mm). radial_fit_within: optional finite nonnegative maximum axis offset; no default limit."},
                        "count": {"type": "integer"},
                        "min": {"type": "integer"},
                        "max": {"type": "integer"},
                        "max_overlap_fraction": {"type": "number", "description": "no_deep_overlap threshold (default 0.5)."},
                    },
                    "if": {"properties": {"kind": {"const": "through_bore"}}},
                    "then": {
                        "required": ["start_mm", "end_mm", "diameter_mm"],
                        "properties": {"part": {"pattern": r"\S"}},
                        "propertyNames": {"enum": ["kind", "id", "part", "start_mm", "end_mm", "diameter_mm"]},
                    },
                    "additionalProperties": True,
                },
                "description": "Geometry targets to verify (the modeling brief's promises).",
            },
        },
        "additionalProperties": False,
        "description": (
            "Read-only deterministic geometry target validator (#291): check the exact "
            "geometric promises of a build against its topology + feature graph — named parts "
            "present, feature present, part count, overall/part bbox size + center within "
            "tolerance, no floating parts, no deep bbox overlap. Each target returns pass / "
            "fail / unknown (unknown = data absent, never guessed) with measured vs expected. "
            "radial_fit_within checks one unambiguous local full parallel pin/bore cylinder "
            "pair, not assembly interference or whole-solid clearance. "
            "Not a GD&T solver; mutates nothing."
        ),
    },

    "cad.author_brief": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "reuse_targets_from": {
                "type": "object",
                "required": ["project_id", "targets_id"],
                "properties": {
                    "project_id": {"type": "string", "minLength": 1},
                    "targets_id": {"type": "string", "pattern": "^[0-9a-f]{64}$", "maxLength": 64},
                },
                "additionalProperties": False,
                "description": (
                    "With permission, read another local project via cad.get_brief and review which checks "
                    "apply. Reuse copies all targets in order into a variant with no brief and matching "
                    "units and coordinate convention. Specify new requirements separately and revalidate."
                ),
            },
            "request": {"type": "string", "description": "The user's modeling request (recorded verbatim)."},
            "units": {"type": "string", "description": "mm (default) / cm / inch / m."},
            "coordinate_convention": {"type": "string", "description": "e.g. z_up (default)."},
            "model_type": {
                "type": "string",
                "enum": ["single_part", "assembly", "product", "organic", "fixture"],
                "description": "Inferred from part count if omitted.",
            },
            "parts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["name"],
                    "properties": {
                        "name": {"type": "string"},
                        "role": {"type": "string"},
                        "size_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
                        "key_dimensions": {"type": "object", "additionalProperties": True},
                    },
                    "additionalProperties": True,
                },
                "description": "Planned named parts; each yields a named_part_present (and part_size if size_mm) target.",
            },
            "overall_size_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
            "key_dimensions": {"type": "object", "additionalProperties": True},
            "tolerance_mm": {"type": "number", "description": "Default tolerance for derived size targets (1mm)."},
            "validation_targets": {
                "type": "array",
                "items": {"type": "object", "properties": _FIT_POINT_PROPERTIES, "additionalProperties": True},
                "description": "Optional explicit targets (cad.validate_targets kinds), merged with the derived ones.",
            },
            "assumptions": {"type": "array", "items": {"type": "string"}},
        },
        "additionalProperties": False,
        "description": (
            "Author the pre-code CAD brief + validation-target list (#290): declare units, "
            "model type, parts, and key dimensions BEFORE cad.execute_build123d. Stored as a "
            "project sidecar; auto-derives validation_targets from what you declare — "
            "named_part_present and part_count always, part_size/overall_size from the "
            "sizes you give, and no_floating_parts for any multi-body model that is not "
            "organic — that cad.validate_targets then checks "
            "the built model against — closing the plan→build→verify loop. A brief is a plan, "
            "not a guarantee."
        ),
    },
    "cad.get_brief": _project_id_schema(),
    "cad.diagnose": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "max_brep_interference_pairs": {
                "type": "integer", "minimum": 0, "maximum": 1000,
                "description": "Hard limit on automatic STEP interference pairs, including zero. Omit for bounded adaptive checks. Inspect coverage before claiming the assembly is clear.",
            },
            "request_is_real_target": {
                "type": "boolean",
                "description": "Set true when the user asked for an accurate representation of a real product/character/vehicle (adds a risk trigger).",
            },
        },
        "additionalProperties": False,
        "description": (
            "Read-only diagnostic snapshot + repair verdict (#293): composes design_review "
            "(critique + symmetry + modeling fidelity + fix targets), structural geometry "
            "checks (no floating / no deep overlap), and the CAD brief's validation_targets "
            "into ONE snapshot with risk triggers, a ready / needs_repair verdict, and a "
            "prioritized repair_actions list. Repair-loop contract: for a high-risk build, fix "
            "every blocking issue and re-diagnose until 'ready' before presenting. Mutates nothing."
        ),
    },

    # ── CAD source readback (read-only) ──────────────────────────────────────
    "cad.get_source": _project_id_schema(),
    "cad.list_editable_parameters": _project_id_schema(),

    # ── Snapshots / undo (list read-only, restore approval-gated) ────────────
    "cad.list_snapshots": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "limit": {
                "type": "integer",
                "description": "Max snapshots to return, newest first (default 20).",
            },
        },
        "additionalProperties": True,
    },
    "cad.undo": {
        "type": "object",
        "required": ["project_id", "expected_revision_id"],
        "properties": {
            "project_id": {"type": "string"},
            "expected_revision_id": {"type": "string", "pattern": "^(0|[1-9][0-9]*)$"},
            "redo": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
    "cad.restore_snapshot": {
        "type": "object",
        "required": ["project_id", "snapshot_id"],
        "properties": {
            "project_id": {"type": "string"},
            "snapshot_id": {
                "type": "string",
                "description": "Snapshot to restore (e.g. 'snap_0003'), from cad.list_snapshots.",
            },
        },
        "additionalProperties": True,
    },
    "cad.get_named_part_bbox": {
        "type": "object",
        "required": ["project_id", "part_name"],
        "properties": {
            "project_id": {"type": "string"},
            "part_name": {
                "type": "string",
                "description": "Exact current solid name or ID from topology.entities.",
            },
        },
        "additionalProperties": True,
    },
    "cad.insert_fasteners": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "hole_feature_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Explicit hole feature IDs to populate. Required unless auto_select_holes is true. "
                    "Each ID must match a feature in graph/feature_graph.json that carries hole_metadata."
                ),
            },
            "auto_select_holes": {
                "type": "boolean",
                "default": False,
                "description": (
                    "When true, select every feature in the feature graph that carries hole_metadata. "
                    "Equivalent to passing all such feature IDs in hole_feature_ids."
                ),
            },
            "material": {
                "type": "string",
                "default": "Steel-1045",
                "description": "Material name for inserted fasteners (default Steel-1045).",
            },
            "overwrite_existing": {
                "type": "boolean",
                "default": False,
                "description": "Allow re-inserting fasteners for holes that already have inserted features.",
            },
        },
        "additionalProperties": True,
    },
    "cad.refine": {
        "type": "object",
        "required": ["project_id", "feedback"],
        "properties": {
            "project_id": {"type": "string"},
            "feedback": {
                "type": "string",
                "description": "Natural-language change request, e.g. 'move thigh_L down by 20mm'.",
            },
            "write_files": {
                "type": "boolean",
                "description": "Write refined geometry/source/topology artifacts back into the package (default true).",
            },
            "timeout": {
                "type": "integer",
                "minimum": 1,
                "maximum": 600,
                "description": "Subprocess timeout in seconds for the refined build123d execution (default 60).",
            },
        },
        "additionalProperties": True,
    },

    # ── CAD edit (approval-gated) ────────────────────────────────────────────
    "cad.propose_edit_parameter": {
        "type": "object",
        "required": ["project_id", "featureId", "parameterName", "newValue"],
        "properties": {
            "project_id": {"type": "string"},
            "featureId": {
                "type": "string",
                "description": "Feature ID carrying the editable parameter (from cad.list_editable_parameters / feature_graph).",
            },
            "parameterName": {
                "type": "string",
                "description": "Parameter name on the feature (its UPPER_SNAKE_CASE constant is what gets edited).",
            },
            "newValue": {
                "type": ["number", "string", "boolean"],
                "description": "Proposed replacement value. Primitive only: number, string, or boolean.",
            },
            "reason": {
                "type": "string",
                "description": "Optional human-readable reason for the proposed change.",
            },
            "timeout": {"type": "integer", "minimum": 1, "maximum": 600},
        },
        "additionalProperties": False,
    },
    "cad.edit_parameter": {
        "type": "object",
        "required": ["project_id", "featureId", "parameterName", "newValue"],
        "properties": {
            "project_id": {"type": "string"},
            "expected_revision_id": {"type": "string", "pattern": "^(0|[1-9][0-9]*)$"},
            "featureId": {
                "type": "string",
                "description": "Feature ID (matches @feature: pointers, e.g. 'feat_hole_pattern_001').",
            },
            "parameterName": {
                "type": "string",
                "description": "Parameter name on the feature, e.g. 'hole_diameter_mm'.",
            },
            "newValue": {
                "description": "Replacement value. Type follows the parameter's declared schema (number, string, bool).",
            },
            "proposal_id": {
                "type": "string",
                "description": "Optional proposal_id from cad.propose_edit_parameter. If supplied, it must resolve to a persisted proposal whose target, new value, and old/current value still match the live model.",
            },
            "confirmScopeRisk": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Required for global/unscoped parameters whose edit may ripple across "
                    "multiple parts or unbound geometry. Leave false for ordinary local edits."
                ),
            },
            "timeout": {"type": "integer", "minimum": 1, "maximum": 600},
            "thumbnail": {
                "type": "boolean",
                "description": "Return a rendered PNG thumbnail. Defaults to true in full responses and false in compact responses.",
            },
            "response_detail": {
                "type": "string",
                "enum": ["full", "compact"],
                "description": "full (default) returns the full geometry_report and feature graph; compact returns a one-line geometry summary without the feature graph. The thumbnail is included either way unless thumbnail=false.",
            },
        },
        "additionalProperties": True,
    },
    "cad.edit_parameters": {
        "type": "object",
        "required": ["project_id", "featureId", "expected_revision_id", "edits"],
        "additionalProperties": False,
        "properties": {
            "project_id": {"type": "string"},
            "featureId": {"type": "string"},
            "expected_revision_id": {"type": "string", "pattern": "^(0|[1-9][0-9]*)$"},
            "edits": {
                "type": "array", "minItems": 2,
                "items": {
                    "type": "object",
                    "required": ["parameterName", "newValue"],
                    "additionalProperties": False,
                    "properties": {
                        "parameterName": {"type": "string", "minLength": 1},
                        "newValue": {"type": "number"},
                    },
                },
            },
            "confirmScopeRisk": {
                "type": "boolean", "default": False,
                "description": "Set true only when the approved group accepts global or unscoped effects.",
            },
        },
    },
    "cad.remove_part": {
        "type": "object",
        "required": ["project_id", "label"],
        "properties": {
            "project_id": {"type": "string"},
            "label": {
                "type": "string",
                "description": "build123d .label of the named part to remove (e.g. 'chest_plate').",
            },
            "timeout": {"type": "integer", "minimum": 1, "maximum": 600},
            "thumbnail": {
                "type": "boolean",
                "description": "Return a rendered PNG thumbnail. Defaults to true in full responses and false in compact responses.",
            },
            "response_detail": {
                "type": "string",
                "enum": ["full", "compact"],
                "description": "full (default) returns the full geometry_report and feature graph; compact returns a one-line geometry summary without the feature graph. The thumbnail is included either way unless thumbnail=false.",
            },
        },
        "additionalProperties": True,
    },
    "cad.replace_part": {
        "type": "object",
        "required": ["project_id", "label"],
        "description": "Supply exactly one of code, translation_mm or rotation.",
        "properties": {
            "project_id": {"type": "string"},
            "label": {
                "type": "string",
                "description": "build123d .label of the part to move or replace (e.g. 'head').",
            },
            "translation_mm": {
                "type": "array",
                "items": {"type": "number"},
                "minItems": 3,
                "maxItems": 3,
                "description": "World XYZ delta [dx,dy,dz] in mm, not an absolute position. Omit code.",
            },
            "rotation": {
                "type": "object",
                "description": "Right-hand rotation about a world axis through pivot_mm. Use finite numbers.",
                "additionalProperties": False,
                "required": ["pivot_mm", "axis", "angle_deg"],
                "properties": {
                    "pivot_mm": {
                        "type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
                        "description": "World pivot [x,y,z] in mm.",
                    },
                    "axis": {
                        "type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
                        "description": "Nonzero world direction [x,y,z]; need not be normalized.",
                    },
                    "angle_deg": {"type": "number", "description": "Signed angle in degrees."},
                },
            },
            "code": {
                "type": "string",
                "description": (
                    "Replacement build123d code. Must reassign `result` to the new "
                    "part and set its .label (normally back to the same name). "
                    "Omit export calls. The high-level helpers (lofted_stack, capsule, "
                    "etc.) are available."
                ),
            },
            "timeout": {"type": "integer", "minimum": 1, "maximum": 600},
            "thumbnail": {
                "type": "boolean",
                "description": "Return a rendered PNG thumbnail. Defaults to true in full responses and false in compact responses.",
            },
            "response_detail": {
                "type": "string",
                "enum": ["full", "compact"],
                "description": "full (default) returns the full geometry_report and feature graph; compact returns a one-line geometry summary without the feature graph. The thumbnail is included either way unless thumbnail=false.",
            },
        },
        "additionalProperties": True,
    },

    # ── CAE setup / solver pipeline ──────────────────────────────────────────
    "cae.apply_setup_patch": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Apply incremental patches to the project's CAE setup artifacts "
            "(solver settings, materials, boundary conditions, loads, and the face-to-NSET mapping). "
            "Each patch specifies an action_type and a target path within the package. "
            "For a linear-static solve: create simulation/solver_settings.json "
            "({solver: CalculiX, analysis_type: linear_static}), set materials in "
            "simulation/cae_imports/parsed_materials.json, and write boundary conditions/loads "
            "to simulation/setup.yaml (preferred) or simulation/cae_imports/parsed_boundary_conditions.json "
            "and simulation/cae_imports/parsed_loads.json. Load/BC targets must be NSET names such as "
            "'FIXED_BASE' or 'LOAD_TOP', not @face: pointers. Bind those NSETs to actual faces by "
            "writing simulation/cae_mapping.json, then call cae.generate_solver_input."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "patches": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "description": (
                        "A single patch operation. Required fields: "
                        "action_type (create_file|replace_json|merge_object|append_array_item|delete_file), "
                        "path (allowed target file path in the package, e.g. "
                        "'simulation/cae_imports/parsed_materials.json'), and value "
                        "(payload, content, or value are accepted aliases: payload/content for "
                        "create_file; value/content/payload for JSON operations; delete_file takes none "
                        "and removes the member, e.g. a stale simulation/setup.yaml, which outranks "
                        "simulation/cae_imports/ at deck generation). "
                        "Example material patch: "
                        '{"action_type": "merge_object", '
                        '"path": "simulation/cae_imports/parsed_materials.json", '
                        '"content": {"materials": [{"name": "aluminum_6061", '
                        '"density_kg_m3": 2700, "youngs_modulus_pa": 69e9, '
                        '"poisson_ratio": 0.33, "yield_strength_pa": 276e6}]}}. '
                        "Example boundary-condition patch (target is an NSET name): "
                        '{"action_type": "create_file", '
                        '"path": "simulation/cae_imports/parsed_boundary_conditions.json", '
                        '"content": {"boundary_conditions": [{"id": "bc_001", "type": "fixed", '
                        '"target": "FIXED_BASE", "dof_start": 1, "dof_end": 3, "value": 0}]}}. '
                        "Example face-to-NSET mapping patch: "
                        '{"action_type": "create_file", '
                        '"path": "simulation/cae_mapping.json", '
                        '"content": {"schema_version": "0.1", "mappings": [{"cae_entity": "FIXED_BASE", '
                        '"maps_to": {"role": "fixed_support", "target_pointers": ["@face:face_003"]}, '
                        '"face_ids": ["face_003"]}]}}. '
                        "Use NSET names for load/BC targets; @face: pointers belong only inside cae_mapping.json."
                    ),
                },
                "description": (
                    "Preferred input. Array of CAE setup patch operations. "
                    "Either 'patches' or 'patch' must be provided."
                ),
            },
            "patch": {
                "type": "object",
                "description": (
                    "Legacy compatibility input. Either one CAE setup patch object, or "
                    "a map of operation-name keys to patch objects. Prefer 'patches'. "
                    "Either 'patches' or 'patch' must be provided."
                ),
            },
        },
        "additionalProperties": True,
    },
    "cae.prepare_solver_run": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Inspect a .aieng package and return a reviewable solver-run preflight plan. "
            "Checks mesh, solver settings, load case, input deck, and CalculiX availability. "
            "No solver is executed. The response includes recommended_next_calls so an "
            "external agent knows exactly which cae.* tool to call next."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "run_id": {"type": "string", "description": "Solver run id, default run_001."},
            "load_case_id": {"type": "string", "description": "Load case id, default load_case_001."},
            "input_deck_path": {"type": "string", "description": "Optional external input deck path."},
            "extract_results": {"type": "boolean", "description": "Plan computed_metrics extraction."},
            "refresh_summary": {"type": "boolean", "description": "Plan result/evidence summary refresh."},
            "solver": {"type": "string", "description": "Solver name, default CalculiX."},
        },
        "additionalProperties": True,
    },
    "cae.generate_solver_input": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Generate a runnable CalculiX linear-static solver input deck from existing "
            ".aieng setup artifacts. Typical input: {project_id, run_id: 'run_001', overwrite: false}."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "run_id": {"type": "string", "description": "Solver run id, default run_001."},
            "retry_from_run_id": {
                "type": "string",
                "description": "Copy a failed run's verified input byte-for-byte. Requires an explicit unused run_id and overwrite false.",
            },
            "overwrite": {"type": "boolean", "description": "Overwrite an existing input deck."},
        },
        "additionalProperties": True,
    },
    "cae.run_solver": {
        "type": "object",
        "required": ["project_id", "input_deck_path"],
        "description": (
            "[APPROVAL REQUIRED] Execute an external CalculiX solver run on an existing input deck. "
            "Typical input: {project_id, run_id: 'run_001', load_case_id: 'load_case_001', "
            "input_deck_path: 'simulation/runs/run_001/solver_input.inp', overwrite: false, timeout_seconds: 120}."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "run_id": {"type": "string", "description": "Solver run id, default run_001."},
            "load_case_id": {"type": "string", "description": "Load case id, default load_case_001."},
            "input_deck_path": {"type": "string", "description": "Relative path to the .inp file inside the package."},
            "solver": {"type": "string", "description": "Solver name, default CalculiX."},
            "extract_results": {"type": "boolean", "description": "Extract metrics after a successful run."},
            "refresh_summary": {"type": "boolean", "description": "Refresh result summaries after a successful run."},
            "overwrite": {"type": "boolean", "description": "Set false for a fresh run to protect existing run artifacts. Defaults to true."},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 3600, "description": "Solver timeout in seconds."},
            "auto_import_evidence": {"type": "boolean", "description": "Import .dat evidence after a successful run."},
        },
        "additionalProperties": True,
    },
    "cae.author_load_case": {
        "type": "object",
        "required": ["project_id", "name", "material", "fix"],
        "description": (
            "Record a load case as a requirement, in engineering language, before meshing or "
            "solving. Phrases are resolved against the current geometry at authoring time and "
            "nothing is stored if they cannot be pinned to faces. Acceptance criteria go into "
            "the package's task/design_targets.yaml for the normal pass/fail comparison. "
            "Example: {project_id, name: \"motor_thrust\", material: \"Al6061-T6\", "
            "fix: \"底面\", load: {at: \"rib_main top\", force_n: 500, direction: \"-Z\"}, "
            "acceptance: {min_safety_factor: 2}}."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "name": {
                "type": "string",
                "description": "Short identifier a result can cite, e.g. \"motor_thrust\". Re-authoring the same name revises it.",
            },
            "description": {"type": "string", "description": "Optional prose for a reviewer."},
            "material": {
                "type": ["string", "object"],
                "description": "Library material name (e.g. \"Al6061-T6\") or explicit properties.",
            },
            "fix": {
                "type": ["string", "array", "object"],
                "items": {"type": ["string", "object"]},
                "description": "Where the part is held — same vocabulary as cae.setup_static.",
            },
            "load": {
                "type": ["object", "array"],
                "description": "What it carries, as in cae.setup_static: one load or a list acting together. Omit for an unloaded analysis type.",
                "properties": _LOAD_PROPERTIES,
                "items": {"type": "object"},
                "minItems": 1,
            },
            "acceptance": {
                "type": "object",
                "description": (
                    "What the part must survive. Supported: min_safety_factor, max_stress_mpa, "
                    "max_displacement_mm, max_mass_kg, loaded_face_nodal_displacement. "
                    "Nonempty acceptance replaces this case's packaged targets. "
                    "The nodal criterion has no automatic verdict."
                ),
                "properties": {
                    "min_safety_factor": {"type": "number"},
                    "max_stress_mpa": {"type": "number"},
                    "max_displacement_mm": {"type": "number"},
                    "max_mass_kg": {"type": "number"},
                    "loaded_face_nodal_displacement": {
                        "type": "object",
                        "description": (
                            "Requires a face load. Limit the maximum absolute global displacement "
                            "component at nodes on each loaded face separately, in mm. Requirement "
                            "only; neither global magnitude nor a continuous whole-face bound. "
                            "Older package validators reject this optional target."
                        ),
                        "required": ["component", "max_abs_mm"],
                        "properties": {
                            "component": {"type": "string", "enum": ["Ux", "Uy", "Uz"]},
                            "max_abs_mm": {"type": "number", "exclusiveMinimum": 0},
                        },
                        "additionalProperties": False,
                    },
                },
            },
            "analysis_type": {
                "type": "string",
                "enum": ["static", "modal", "frequency", "buckling", "buckle", "thermal", "heat_transfer", "thermal_structural", "thermal_stress"],
                "description": (
                    "Default \"static\". Constrained on purpose: it was free text, so \"fatigue\" was accepted, silently aliased to static, emitted as a *STATIC step and returned stamped executed_solver_result while the package still said \"fatigue\". Deck generation now refuses an unrecognized value; this enum refuses it one step earlier, at the interface."
                ),
            },
            "mesh_size_mm": {"type": "number", "exclusiveMinimum": 0},
        },
        "additionalProperties": True,
    },
    "cae.apply_load_case": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Materialise a recorded load case into the CAE setup. Pass `name`, or omit it when "
            "only one case exists; several cases with no name is refused rather than guessed."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "name": {"type": "string", "description": "Which recorded load case to apply."},
        },
        "additionalProperties": True,
    },
    "cae.setup_static": {
        "type": "object",
        "required": ["project_id", "material", "fix"],
        "description": (
            "Author a static or modal CAE setup in one engineering-language call. Replaces "
            "hand-writing four JSON patches: it resolves the material from the library, "
            "resolves 'where it is held' and 'where the load acts' from ordinary engineering "
            "words to real topology faces, writes every setup artifact in the shape the deck "
            "generator reads, and echoes back what it bound. Ambiguous wording and a zero "
            "force are refused, never guessed. Example: "
            "{project_id, material: \"Al6061-T6\", fix: \"bottom\", "
            "load: {at: \"rib_main top\", force_n: 500, direction: \"-Z\"}}."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "material": {
                "description": (
                    "Library material name (e.g. \"Al6061-T6\" — see aieng.list_materials), or "
                    "an explicit property object {name, youngs_modulus_pa (or youngs_modulus_mpa), "
                    "poisson_ratio, density_kg_m3, yield_strength_pa (or yield_strength_mpa)}. "
                    "The canonical {elastic: {youngs_modulus (MPa), poisson_ratio}} form is also read. "
                    "A dict with no recognised modulus is refused (material_incomplete)."
                ),
                "type": ["string", "object"],
            },
            "fix": {
                "description": (
                    "Where the part is held. Engineering words: \"bottom\", \"top\", \"left\", "
                    "\"+X\", \"largest flat face\", \"bolt holes\" (Chinese aliases work too: "
                    "\"底面\", \"螺栓孔\"), optionally scoped to a part name (\"base_plate bottom\"), "
                    "\"outermost top\" / \"largest top\" when the outermost and the largest "
                    "top-facing faces differ, or an explicit \"@face:face_005\" pointer. A list "
                    "binds several faces. Words alone mean fully fixed; for another support, or several "
                    "different ones, pass {at, type} or a list of them, e.g. "
                    "[{at: \"left\", type: \"symmetry\"}, {at: \"bolt holes\", type: \"fixed\"}]."
                ),
                "type": ["string", "array", "object"],
                "properties": _SUPPORT_PROPERTIES,
                "items": {"type": ["string", "object"], "properties": _SUPPORT_PROPERTIES},
            },
            "load": {
                # One force, or a list acting together in this one load case.
                "type": ["object", "array"],
                "description": (
                    "Where the load acts and how big it is: {at, force_n, direction}, or a LIST of "
                    "them acting together (e.g. axial + lateral on a column). Forces on the same "
                    "faces are summed into their resultant. Other loads use other keys: torque "
                    "{at, torque_n_m, direction}, pressure {at, pressure_mpa}, a force acting away from the "
                    "part {at, force_n, direction, point_mm}, a pin load {type: \"bearing\", at, force_n, "
                    "direction}, self-weight {type: \"gravity\"}. Another load case is another setup "
                    "and run. Omit for an unloaded analysis type."
                ),
                "properties": _LOAD_PROPERTIES,
                "items": {"type": "object", "properties": _LOAD_PROPERTIES},
                "minItems": 1,
            },
            "analysis_type": {
                "type": "string",
                "enum": ["static", "modal", "frequency", "buckling", "buckle", "thermal", "heat_transfer", "thermal_structural", "thermal_stress"],
                "description": (
                    "Default \"static\". For modal or frequency, supply material density and "
                    "supports (fix), omit load and optionally set num_modes. Use cae.apply_setup_patch for thermal."
                ),
            },
            "num_modes": {
                "type": "integer", "minimum": 1, "maximum": 100,
                "description": "Number of natural frequencies to request for modal or frequency only (default 10).",
            },
            "mesh_size_mm": {
                "type": "number",
                "exclusiveMinimum": 0,
                "description": "Optional target element size recorded for the later cae.generate_mesh.",
            },
        },
        "additionalProperties": True,
    },
    "cae.generate_mesh": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Mesh the project's STEP geometry in-process with Gmsh and persist the FE mesh "
            "(simulation/mesh/mesh.inp + simulation/mesh/mesh_metadata.json) into the .aieng package. "
            "Produces only the mesh — does not bind loads/BCs, assemble a solver deck, or run a solver. "
            "Emits QUADRATIC tetrahedra (C3D10) by default: linear tets shear-lock in bending and "
            "under-predict stress (measured 48% of the analytical root stress on the reference "
            "cantilever). The response and metadata carry an `accuracy` block (band "
            "reliable/marginal/unreliable + elements across the thinnest extent) — read it before "
            "quoting a stress. Typical input: {project_id, mesh_size_mm: 2.5}."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "mesh_size_mm": {
                "type": "number",
                "exclusiveMinimum": 0,
                "description": "Target element size (mm). Defaults to the package's configured size, else a size scaled to the part: about 60,000 elements, never below 2.5 mm. The response's size_basis says which.",
            },
            "element_order": {
                "type": "integer",
                "enum": [1, 2],
                "description": (
                    "FE element order: 2 = quadratic C3D10 (default, accurate in bending), "
                    "1 = linear C3D4 (cheaper/coarser; the accuracy block will then report "
                    "the result as untrustworthy for bending)."
                ),
            },
        },
        "additionalProperties": True,
    },
    "cae.mesh_diagnostics": {
        "type": "object",
        "description": (
            "Read-only tetrahedral quality and CAE set coverage for the current project mesh. "
            "With run_id, inspect only that archived solver_input.inp for element quality "
            "(including sampled C3D10 Jacobians), not current set coverage or run validation. "
            "No fallback, solver execution, writes or claim advancement."
        ),
        "properties": {
            "run_id": {
                "type": "string",
                "pattern": "^[a-zA-Z0-9_-]{1,64}$",
                "description": "Select simulation/runs/<run_id>/solver_input.inp and report its SHA-256. "
                "Requires a matching deck provenance digest.",
            },
            "project_id": {
                "type": "string",
                "description": "Workbench project ID. Preferred for active projects.",
            },
            "package_path": {
                "type": "string",
                "description": "Optional explicit .aieng package path when no project_id is available.",
            },
        },
        "additionalProperties": True,
    },
    "cae.write_mesh_handoff": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Write a mesh handoff contract (simulation/mesh_handoff_contract.json) into a .aieng package. "
            "Typical input: {project_id, handoff_id: 'mesh_handoff_001', overwrite: false}."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "handoff_id": {"type": "string", "description": "Handoff identifier, default mesh_handoff_001."},
            "overwrite": {"type": "boolean", "description": "Overwrite an existing handoff contract."},
        },
        "additionalProperties": True,
    },
    "cae.import_solver_evidence": {
        "type": "object",
        "required": ["project_id", "result_file"],
        "description": (
            "Import an external solver result file as evidence into a .aieng package. "
            "Scans the file for known numeric observations and appends them to results/evidence_index.json. "
            "Does not auto-advance claim status."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "result_file": {"type": "string", "description": "Absolute path to the external solver result file."},
            "result_format": {"type": "string", "description": "Result format, default calculix_dat."},
            "producer_tool": {"type": "string", "description": "Tool that produced the result, default calculix."},
            "claim_support": {"type": "array", "items": {"type": "string"}, "description": "Claim IDs this evidence may support."},
            "verification_status": {"type": "string", "description": "Evidence verification status, default unverified."},
            "evidence_id": {"type": "string", "description": "Optional explicit evidence id."},
            "auto_scaffold": {"type": "boolean", "description": "Auto-create evidence scaffold if missing."},
        },
        "additionalProperties": True,
    },
    "cae.extract_solver_results": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Parse a CalculiX FRD result file and write computed_metrics.json into a .aieng package. "
            "frd_path is OPTIONAL: omit it and the package's own newest solver output "
            "(simulation/runs/*/outputs/*.frd, narrowed by run_id when given) is used and "
            "reported back as frd_source=package. Pass frd_path only for an externally "
            "produced .frd. "
            "Pass package_path/project_id and frd_path."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "frd_path": {"type": "string", "description": "Absolute path to the CalculiX .frd file."},
            "run_id": {
                "type": "string",
                "description": (
                    "Read THIS run's result (e.g. 'run_002'). Without it the "
                    "package's newest .frd is used, which after a re-solve is a "
                    "different run than you may mean. A named run that has no "
                    "result is refused rather than answered with another run's."
                ),
            },
            "load_case_id": {"type": "string", "description": "Load case id, default load_case_001."},
            "software": {"type": "string", "description": "Solver software, default CalculiX."},
            "overwrite": {"type": "boolean", "description": "Overwrite existing computed_metrics.json."},
            "refresh_result_summary": {"type": "boolean", "description": "Refresh the human-readable result summary."},
        },
        "additionalProperties": True,
    },
    "aieng.write_evidence_scaffold": {
        "type": "object",
        "description": (
            "Write a results/evidence_index.json scaffold into a .aieng package. "
            "Required before importing external solver or mesh evidence; creates and "
            "advances no claim map."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "package_path": {"type": "string", "description": "Explicit .aieng path instead of project_id."},
            "overwrite": {"type": "boolean", "description": "Replace an existing scaffold (default false)."},
        },
        "additionalProperties": True,
    },
    "cae.compare_runs": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Read-only load_envelope review or, by default, before/after comparison of two solver runs. "
            "Each side's numbers are re-derived from THAT run's own "
            "simulation/runs/<run_id>/outputs/*.frd, not from the shared "
            "results/computed_metrics.json (which holds only the latest extraction), "
            "and each is reported with the geometry revision its deck was built for. "
            "Defaults to the oldest and newest runs that have a result. Runs nothing "
            "and writes nothing."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "package_path": {"type": "string", "description": "Explicit .aieng path instead of project_id."},
            "baseline_run": {
                "type": "string",
                "description": (
                    "The 'before' run id (e.g. 'run_001'). A named run with no result "
                    "is refused, never replaced by another run's result."
                ),
            },
            "current_run": {"type": "string", "description": "The 'after' run id (e.g. 'run_002')."},
            "load_case_id": {"type": "string", "description": "Compare only this load case."},
            # Accepted for existing clients. Prefer the documented snake_case keys.
            "packagePath": {"type": "string"},
            "baselineRun": {"type": "string"},
            "currentRun": {"type": "string"},
            "loadCaseId": {"type": "string"},
            "load_envelope": {
                "type": "object",
                "description": (
                    "Use with project_id only, no path or comparison options. Check absolute displacement over static loaded "
                    "FE faces. Defaults to all archived runs unless redistribute_force_n is set. "
                    "Report scope, exclusions and limitations."
                ),
                "required": ["component", "limit_mm"],
                "properties": {
                    "component": {"type": "string", "enum": ["Ux", "Uy", "Uz"]},
                    "limit_mm": {"type": "number", "exclusiveMinimum": 0},
                    "run_ids": {
                        "type": "array", "minItems": 1, "uniqueItems": True,
                        "items": {"type": "string", "pattern": "^run_[0-9]{3}$", "maxLength": 7},
                    },
                    "redistribute_force_n": {
                        "type": "array", "minItems": 3, "maxItems": 3,
                        "items": {"type": "number"},
                        "description": (
                            "By default predict all nonnegative shares between two loaded faces for a signed total "
                            "[Fx, Fy, Fz] in N, exactly one nonzero global component (e.g. [0, 0, -90]). "
                            "Requires two distinct run_ids with independent splits on the same mesh. No new solves."
                        ),
                    },
                    "min_share_fraction": {
                        "type": "number", "minimum": 0, "maximum": 0.5,
                        "description": (
                            "Only with redistribute_force_n and an explicit engineering guarantee: minimum "
                            "fraction of total force carried by EACH face. Never infer; omit for unrestricted shares."
                        ),
                    },
                },
                "if": {"required": ["redistribute_force_n"]},
                "then": {
                    "required": ["run_ids"],
                    "properties": {"run_ids": {"minItems": 2, "maxItems": 2}},
                },
                "else": {"not": {"required": ["min_share_fraction"]}},
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    },
    "cae.extract_field_regions": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "field": {
                "type": "string",
                "enum": ["stress", "displacement"],
                "description": "Field to cluster (default 'stress').",
            },
            "frd_path": {
                "type": "string",
                "description": (
                    "Optional FRD source: an absolute filesystem path or a "
                    "package-relative member path (e.g. "
                    "'simulation/runs/run_001/outputs/result.frd'). When "
                    "omitted, the newest simulation/runs/*.frd inside the "
                    "package is used."
                ),
            },
            "max_clusters": {"type": "integer", "minimum": 1, "maximum": 64},
        },
        "additionalProperties": True,
    },

    # ── AI preprocessing ─────────────────────────────────────────────────────
    "ai_preprocessing.run_ai_preprocessing": {
        "type": "object",
        "required": ["project_id", "task_description"],
        "description": (
            "AI-driven FEA preprocessing setup generator. Reads geometry from the project's "
            ".aieng package, calls Claude to decide material, boundary conditions, loads, and "
            "mesh strategy, then writes simulation/setup.yaml and simulation/cae_mapping.json "
            "into the package atomically. Use this to recover from stale CAE topology references "
            "after a CAD edit, or to set up a first analysis."
        ),
        "properties": {
            "project_id": {"type": "string", "description": "Workbench project ID (UUID-style)."},
            "task_description": {
                "type": "string",
                "description": (
                    "Natural-language description of the load case and support conditions, "
                    "e.g. 'Bracket bolted at 4 corner holes, 500 N downward load at the end face.'"
                ),
            },
            "material_hint": {
                "type": "string",
                "description": "Preferred material name or description (optional).",
            },
            "mesh_hint": {
                "type": "string",
                "enum": ["coarse", "medium", "fine"],
                "description": "Desired mesh density (optional).",
            },
            "write_files": {
                "type": "boolean",
                "description": "Write artifacts to package (default true). Pass false for a dry-run preview.",
            },
            "write_brep_graph": {
                "type": "boolean",
                "description": "Write B-Rep digest artifacts to package (default true).",
            },
            "use_brep_graph": {
                "type": "boolean",
                "description": "Include B-Rep graph context for face selection (default true).",
            },
            "api_key": {
                "type": "string",
                "description": "Optional explicit Anthropic API key. Falls back to persisted settings.",
            },
            "llm_config": {
                "type": "object",
                "description": "Optional LLM provider/model overrides.",
            },
        },
        "additionalProperties": True,
    },

    # ── simulation pipeline ──────────────────────────────────────────────────
    "cae.analyze_step": {
        "type": "object",
        "required": ["step_path"],
        "description": (
            "[APPROVAL REQUIRED] Analyse an existing STEP part in one call: import, static setup "
            "from engineering words, mesh, CalculiX solve, results. Supply material, fix and either load "
            "or load_cases. For planar contact supply contact and mesh_size_mm instead."
        ),
        "properties": {
            "step_path": {"type": "string", "description": "Absolute path of the .step/.stp file to analyse."},
            "contact": {
                "type": "object", "additionalProperties": False,
                "description": ("Frictionless planar pairs in mm STEP. Prescribe motions restraining each solid "
                                "independently except bolt axial translation. No force loads."),
                "required": ["type", "max_gap_mm", "penalty_n_mm3", "materials", "motions"],
                "properties": {
                    "type": {"type": "string", "enum": ["frictionless"]},
                    "bonded_pairs": {
                        "description": "Explicit [slave part, master part] ties across the search gap. Remaining pairs slide.",
                        "type": "array", "minItems": 1,
                        "items": {"type": "array", "minItems": 2, "maxItems": 2,
                                  "items": {"type": "integer", "minimum": 1}},
                    },
                    "bolt_preload": {
                        "description": "Locked contraction of one Z through-bolt with integral head and nut.",
                        "type": "object", "additionalProperties": False,
                        "required": ["part", "shrink_strain"],
                        "properties": {"part": {"type": "integer", "minimum": 1},
                                       "shrink_strain": {"type": "number", "exclusiveMinimum": 0}},
                    },
                    "max_gap_mm": {"type": "number", "minimum": 0},
                    "penalty_n_mm3": {"type": "number", "exclusiveMinimum": 0},
                    "materials": {
                        "description": "One elastic material per solid in STEP traversal order, starting at part 1.",
                        "type": "array", "minItems": 2,
                        "items": {"type": "object", "additionalProperties": False,
                                  "required": ["young_mpa", "nu"],
                                  "properties": {"young_mpa": {"type": "number"}, "nu": {"type": "number"}}},
                    },
                    "motions": {
                        "type": "array", "minItems": 2,
                        "description": "Select by part number, outward unit normal and point on plane. Global XYZ displacement, null frees a component.",
                        "items": {"type": "object", "additionalProperties": False,
                                  "required": ["part", "normal", "point_mm", "u_mm"],
                                  "properties": {
                                      "part": {"type": "integer", "minimum": 1},
                                      **{k: {"type": "array", "minItems": 3, "maxItems": 3,
                                             "items": {"type": ["number", "null"] if k == "u_mm" else "number"}}
                                         for k in ("normal", "point_mm", "u_mm")},
                                  }},
                    },
                },
            },
            "material": {"type": ["string", "object"],
                         "description": "Library material name (e.g. \"Al6061-T6\") or explicit properties, as in cae.setup_static."},
            "fix": {"type": ["string", "array", "object"],
                    "description": "Where the part is held, as in cae.setup_static: \"bottom\", \"-X\", \"bolt holes\", an @face: pointer."},
            "load": {"type": ["object", "array"], "items": {"type": "object"}, "minItems": 1,
                     "description": ("Where the load acts and how big it is, as in cae.setup_static: "
                                     "{at, force_n, direction}, or a non-empty list of them acting together.")},
            "load_cases": {
                "type": "array", "minItems": 1,
                "description": ("Independent named cases. Each load uses the same object or simultaneous array "
                                "as load. Requires expected_cases, regions, allowable_mpa and displacement_limit_mm."),
                "items": {"type": "object", "required": ["name", "load"], "additionalProperties": False,
                          "properties": {"name": {"type": "string", "minLength": 1},
                                         "load": {"type": ["object", "array"], "minItems": 1,
                                                  "items": {"type": "object"}}}},
            },
            "expected_cases": {"type": "array", "items": {"type": "string"}, "uniqueItems": True, "minItems": 1,
                               "description": "All required case names, including any not supplied."},
            "regions": {"type": "array", "minItems": 1,
                        "description": "Closed axis-aligned boxes in undeformed STEP coordinates (mm).",
                        "items": {"type": "object", "required": ["name", "min_mm", "max_mm"],
                                  "properties": {"name": {"type": "string"},
                                                 **{k: {"type": "array", "minItems": 3, "maxItems": 3,
                                                        "items": {"type": "number"}} for k in ("min_mm", "max_mm")}}}},
            "allowable_mpa": {"type": "number", "exclusiveMinimum": 0, "description": "Allowable von Mises stress."},
            "displacement_limit_mm": {"type": "number", "exclusiveMinimum": 0, "description": "Displacement magnitude limit."},
            "mesh_size_mm": {"type": "number", "description": "Target element size (mm); default as in cae.run_simulation_pipeline."},
            "name": {"type": "string", "description": "Project name for a new project (default: the STEP file name)."},
            "project_id": {"type": "string", "description": "Import into this existing project instead of creating one."},
        },
    },
    "cae.run_simulation_pipeline": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "[APPROVAL REQUIRED] Run the full CAE simulation pipeline in one call: "
            "optional AI preprocessing, mesh generation, solver deck assembly, CalculiX "
            "execution, result extraction, and summary refresh. Pass task_description to "
            "auto-derive the setup; omit it when simulation/setup.yaml already exists."
        ),
        "properties": {
            "project_id": {"type": "string", "description": "Workbench project ID (UUID-style)."},
            "task_description": {
                "type": "string",
                "description": (
                    "Natural-language load case and support description. When provided, "
                    "ai_preprocessing.run_ai_preprocessing is invoked first to write "
                    "simulation/setup.yaml and simulation/cae_mapping.json."
                ),
            },
            "material_hint": {"type": "string", "description": "Optional material hint for AI preprocessing."},
            "mesh_hint": {"type": "string", "enum": ["coarse", "medium", "fine"], "description": "Optional mesh hint for AI preprocessing."},
            "mesh_size_mm": {"type": "number", "exclusiveMinimum": 0, "description": "Target element size (mm). Triggers mesh generation."},
            "run_id": {"type": "string", "description": "Solver run id; default: the next free run_NNN, so an earlier run is never reused."},
            "load_case_id": {"type": "string", "description": "Load case id, default load_case_001."},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 3600, "description": "Solver timeout in seconds (default 180)."},
            "overwrite": {"type": "boolean", "description": "Overwrite an existing run's deck and artifacts (default false: an earlier result is never destroyed)."},
        },
        "additionalProperties": True,
    },

    # ── post-processing ──────────────────────────────────────────────────────
    "postprocess.generate_computed_metrics": {
        "type": "object",
        "required": ["project_id", "inputPath"],
        "properties": {
            "project_id": {"type": "string"},
            "inputPath": {
                "type": "string",
                "description": "Absolute path to a CSV or JSON file with the computed metrics.",
            },
            "loadCaseId": {"type": "string"},
            "software": {"type": "string"},
        },
        "additionalProperties": True,
    },
    "postprocess.refresh_cae_summary": _project_id_schema(),

    # ── preview / runtime introspection ──────────────────────────────────────
    "aieng.generate_preview": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "format": {"type": "string", "enum": ["glb", "stl"]},
        },
        "additionalProperties": True,
    },
    "aieng.refresh_semantics": _project_id_schema(),

    # ── materials ─────────────────────────────────────────────────────────────
    "list_materials": {
        "type": "object",
        "properties": {
            "category": {
                "type": "string",
                "description": "Filter by material category, e.g. 'Aluminum Alloy', 'Stainless Steel', 'Engineering Plastic'.",
            },
            "query": {
                "type": "string",
                "description": "Search query matched against material names and descriptions (case-insensitive).",
            },
        },
        "additionalProperties": False,
        "description": "List available engineering materials with optional category or search filter.",
    },
    "get_material_details": {
        "type": "object",
        "required": ["material_name"],
        "properties": {
            "material_name": {
                "type": "string",
                "description": "Exact material name, e.g. 'Al6061-T6' or 'Steel-316L'.",
            },
        },
        "additionalProperties": False,
        "description": "Return full properties for a specific material (E, nu, density, yield, ultimate, thermal expansion).",
    },
    "compare_materials": {
        "type": "object",
        "required": ["material_names"],
        "properties": {
            "material_names": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 2,
                "description": "List of material names to compare, e.g. ['Al6061-T6', 'Steel-316L', 'Ti-6Al-4V'].",
            },
        },
        "additionalProperties": False,
        "description": "Compare properties of two or more materials side by side with normalized scores.",
    },

    # ── standard parts ────────────────────────────────────────────────────────
    "list_standard_parts": {
        "type": "object",
        "properties": {
            "category": {
                "type": "string",
                "enum": ["fastener", "bearing", "shaft", "structural_profile", "hole"],
                "description": "Filter by standard part category.",
            },
        },
        "additionalProperties": False,
        "description": "List available standard part categories and types (fasteners, bearings, shafts, profiles, holes).",
    },
    "get_standard_part_specs": {
        "type": "object",
        "required": ["part_type"],
        "properties": {
            "part_type": {
                "type": "string",
                "description": "Standard part type identifier, e.g. 'hex_bolt', 'deep_groove_ball_bearing', 'i_beam_profile'.",
            },
            "preset_name": {
                "type": "string",
                "description": "Optional preset name (e.g. 'M8', '6204') to return preset parameters.",
            },
        },
        "additionalProperties": False,
        "description": "Return Shape IR spec and available presets for a standard part type.",
    },
    "insert_standard_part": {
        "type": "object",
        "required": ["project_id", "part_type", "parameters"],
        "properties": {
            "project_id": {"type": "string"},
            "part_type": {
                "type": "string",
                "description": "Standard part type, e.g. 'hex_bolt', 'socket_head_cap_screw', 'deep_groove_ball_bearing'.",
            },
            "parameters": {
                "type": "object",
                "description": "Part-specific parameters dict. Use get_standard_part_specs to discover editable parameters.",
            },
            "position": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Optional [x, y, z] translation applied to the generated Shape IR node.",
            },
            "orientation": {
                "type": "array",
                "items": {"type": "number"},
                "description": "Optional [rx, ry, rz] rotation in degrees applied to the generated Shape IR node.",
            },
            "part_name": {
                "type": "string",
                "description": "Optional human-readable name for the inserted part (sets node id and name).",
            },
            "preset_name": {
                "type": "string",
                "description": "Optional preset to use as base parameters (e.g. 'M8', '6204'). Caller parameters override preset values.",
            },
        },
        "additionalProperties": True,
        "description": "Insert a standard part into the current project as Shape IR. Recompiles the package on success.",
    },
    "set_part_material": {
        "type": "object",
        "required": ["project_id", "part_name", "material_name"],
        "properties": {
            "project_id": {"type": "string"},
            "part_name": {
                "type": "string",
                "description": "Exact named-part label from the feature graph / topology map.",
            },
            "material_name": {
                "type": "string",
                "description": "Material name, e.g. 'Al6061-T6'. Must be a known material from list_materials.",
            },
            "override_properties": {
                "type": "object",
                "description": "Optional dict of property overrides to store alongside the material assignment.",
            },
        },
        "additionalProperties": False,
        "description": "Assign a material to a named part in the current project. Updates graph/feature_graph.json.",
    },
    "generate_bom": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "format": {
                "type": "string",
                "enum": ["json", "markdown", "csv", "xlsx"],
                "description": "Output format. Structured `items` are always returned; markdown adds a table string, csv adds an ERP-style line-item CSV (result.csv), json adds a serialized ERP line-item document (result.json), and xlsx adds a base64-encoded minimal workbook (result.xlsx_base64).",
            },
        },
        "additionalProperties": False,
        "description": "Generate a Bill of Materials from the current project parts, including standard parts and quantities.",
    },
}


_positive = {"type": "number", "exclusiveMinimum": 0}
_face_id = {"type": "string", "pattern": "^[A-Za-z0-9_.:-]+$", "maxLength": 128}
_envelope = TOOL_SCHEMAS["cae.compare_runs"]["properties"]["load_envelope"]["properties"]
_static_fields = {
    "max_mass_g": _positive,
    "isotropic_material": {
        "type": "object", "additionalProperties": False,
        "required": ["youngs_modulus_mpa", "poisson_ratio", "density_kg_m3"],
        "properties": {
            "youngs_modulus_mpa": _positive,
            "poisson_ratio": {"type": "number", "exclusiveMinimum": -1, "exclusiveMaximum": 0.5},
            "density_kg_m3": _positive,
        },
    },
    "fully_fixed_faces": {
        "type": "array", "minItems": 1, "maxItems": 64, "uniqueItems": True, "items": _face_id,
    },
    "load_cases_n": {
        "description": "Separate cases. Each maps topology face IDs to simultaneous nonzero total "
                       "[Fx,Fy,Fz] N in global axes, uniformly distributed over each face.",
        "type": "array", "minItems": 1, "maxItems": 32, "uniqueItems": True,
        "items": {
            "type": "object", "minProperties": 1, "maxProperties": 64, "propertyNames": _face_id,
            "additionalProperties": {
                "type": "array", "minItems": 3, "maxItems": 3,
                "items": {"type": "number"}, "not": {"const": [0, 0, 0]},
            },
        },
    },
    "gravity": {"type": "boolean", "const": False},
    "loaded_whole_face_max_abs": {
        "type": "object", "additionalProperties": False, "required": ["component", "limit_mm"],
        "properties": {k: _envelope[k] for k in ("component", "limit_mm")},
    },
    "target_mesh_sizes_mm": {
        "type": "array", "minItems": 2, "maxItems": 2, "items": _positive,
        "description": "Strictly decreasing: coarse then fine.",
    },
    "max_relative_change": {
        "type": "number", "minimum": 0, "maximum": 1,
        "description": "For each case and each loaded face separately: abs(fine - coarse) / coarse "
                       "for the specified whole-face maximum absolute displacement component.",
    },
    "require_force_and_moment_balance": {"type": "boolean", "const": True},
}
TOOL_SCHEMAS["report.generate"]["properties"]["load_envelope"]["properties"].update(
    load_cases_n=_static_fields["load_cases_n"], target_element_size_mm=_positive,
)
_xyz = {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}}
_body_ids = {
    "type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string", "minLength": 1},
}
_motion_fields = {
    "axis_origin_mm": _xyz,
    "axis_direction": {**_xyz, "not": {"const": [0, 0, 0]}},
    "travel_deg": {"type": "number", "minimum": -360, "maximum": 360, "not": {"const": 0}},
    "moving_body_ids": _body_ids,
    "fixed_body_ids": _body_ids,
    "clearance_body_ids": {**_body_ids, "description": "Subset of fixed_body_ids."},
    "min_clearance_mm": {
        "type": "number", "minimum": 0,
        "description": "Required throughout between every moving body and each clearance body.",
    },
}
_validation = TOOL_SCHEMAS["cad.validate_targets"]["properties"]
_targets = _validation["targets"]
TOOL_SCHEMAS["cad.save_acceptance"] = {
    "type": "object",
    "required": ["project_id", "targets", "expected_acceptance_id"],
    "properties": {
        "project_id": _validation["project_id"],
        "motion_criteria": {
            "type": "object", "additionalProperties": False,
            "description": "Unverified requirement: one continuous rigid rotation from stored pose (0) "
                           "to signed travel_deg, right-hand rule about the given global axis. Use finite "
                           "numbers. Partition all exact current leaf solid IDs into disjoint moving and "
                           "fixed sets. No positive-volume interference between any bodies at any point.",
            "required": list(_motion_fields), "properties": _motion_fields,
        },
        "static_criteria": {
            "type": "object", "additionalProperties": False,
            "description": "Explicit linear static review requirements only. Never infer from results. "
                           "Not checked by acceptance_id. Resupply to replace a copy containing them.",
            "required": list(_static_fields), "properties": _static_fields,
        },
        "expected_acceptance_id": {**_validation["expected_acceptance_id"], "pattern": "^[0-9a-f]{64}$", "maxLength": 64},
        "replace_existing": {
            "type": "boolean",
            "description": "Only with explicit permission replace prior checks in the new copy, never the original.",
        },
        "targets": {**_targets, "maxItems": 128, "uniqueItems": True,
                    "items": {**_targets["items"], "additionalProperties": False}},
    },
    "additionalProperties": False,
}


_acceptance = TOOL_SCHEMAS["cad.save_acceptance"]["properties"]
_validation["preview_motion"] = _acceptance["motion_criteria"]
TOOL_SCHEMAS["report.generate"]["properties"]["cad_review"] = {
    "type": "object",
    "additionalProperties": False,
    "description": "Recheck the ordered cad_validate_targets inputs and matching ID. Starting pose only.",
    "required": ["targets", "expected_acceptance_id"],
    "properties": {key: _acceptance[key] for key in ("targets", "expected_acceptance_id")},
}


def get_schema(tool_name: str) -> dict[str, Any] | None:
    """Lookup helper; returns None if no curated schema exists for the tool."""
    return TOOL_SCHEMAS.get(tool_name)
