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

# JSON Schema searches rather than full-matches; Python's $ permits a final LF.
_ENVELOPE_RUN_ID = {"type": "string", "pattern": r"^[a-zA-Z0-9_-]{1,64}$(?!\n)", "maxLength": 64}


def _project_id_schema(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reusable schema for tools that only need a project_id."""
    schema: dict[str, Any] = {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {
                "type": "string",
                "description": "Project ID.",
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
        "Authorize one same-mesh winner solve (+10% load rotated 5°). Require stress or displacement "
        "limit and free DOE slot. Failure/unknown blocks recommendation and application."
    ),
}


_VERIFY_CONVERGENCE = {
    "type": "boolean",
    "default": False,
    "description": (
        "Winner only, ≥1 stress/displacement limit. Up to 3 extra refinements (90000 elements each). "
        "Require convergence and margin on all limits to recommend or apply."
    ),
}


_CNC_ACCESS = {
    "type": ["object", "null"],
    "description": (
        "Whole part including unchanged faces. Only sampled-clear candidates solve. Check local cuts separately on finished stock."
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


_MADE_BY = {
    "type": "object",
    "description": "Pass once when the user has said how the part is made, such as milled or printed. Saved: "
                   "every later edit is checked for it. For cnc add their cutter.",
    "required": ["process"],
    "properties": {
        "process": {"type": "string", "enum": ["cnc", "sheet_metal", "casting", "fdm", "sla", "metal_print"]},
        "tool_diameter_mm": {"type": "number", "exclusiveMinimum": 0},
        "directions": {"type": "array", "items": {"type": "array", "items": {"type": "number"}},
                       "description": "From the surface toward the spindle, e.g. [[0,0,1]]."},
    },
}
_FACE_WORDS = {"type": ["string", "array"], "items": {"type": "string"}}
_SUPPORT_PROPERTIES = {
    "at": {**_FACE_WORDS, "description": "Where, in the same words."},
    "type": {
        "type": "string", "enum": ["fixed", "sliding", "symmetry", "hinge"],
        "description": (
            "Sliding holds the normal only. Symmetry: cut plane, half the load. Hinge: bore "
            "free to turn, held radially and axially."
        ),
    },
    "axes": {"type": "string", "description": "Instead of type: model axes the face cannot move along, e.g. xz."},
    "temperature_c": {
        "type": "number",
        "description": "Instead of type: holds the face at this temperature (thermal or thermal_structural).",
    },
}
#: One load; the keys used say which kind it is.
_LOAD_PROPERTIES = {
    "at": {**_FACE_WORDS, "description": "Same vocabulary as `fix`. Not used by gravity."},
    "force_n": {
        "type": "number",
        "description": (
            "Nonzero total N across faces, never per node or per area."
        ),
    },
    "direction": {
        "description": (
            "Vector or direction word (down/向下, default -Z). Torque requires right-hand axis."
        ),
    },
    "type": {
        "type": "string", "enum": ["force", "pressure", "gravity", "torque", "remote_force", "point_force", "bearing", "mass", "heat", "convection"],
        "description": (
            "For bearing (pin in a bore), point_force (at point_mm on the face), gravity; else inferred."
        ),
    },
    "torque_n_m": {"type": "number", "description": "Total N·m on the face(s)."},
    "mass_kg": {"type": "number", "description": "Equipment carried by the faces, centre at point_mm. Don't model it as a part."},
    "pressure_mpa": {"type": "number", "description": "MPa, positive pushes inward. Resultant depends on meshed area."},
    "point_mm": {
        "type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
        "description": "Where force or mass acts, model coordinates, fixed through edits.",
    },
    "power_w": {"type": "number", "description": "Thermal: total heat in W into the face(s)."},
    "film_w_m2k": {"type": "number", "description": "Thermal: convection, W/(m²·K), with ambient_c. Without at: every other free face."},
    "ambient_c": {"type": "number"},
    "acceleration_g": {
        "type": "number",
        "description": "Default 1. Opposite to machine acceleration.",
    },
}


_RIM_CENTER = {
    "type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
    "description": "Distinct world rim centers, finite XYZ mm either order.",
}

_FIT_POINT_PROPERTIES = {
    "fit_point_mm": {
        "type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3,
        "description": "Required finite XYZ mm in fit_point_frame strictly inside both cylinders and "
                       "shared axial span.",
    },
    "fit_point_frame": {
        "type": "string",
        "enum": ["world", "part_a_center", "part_b_center"],
        "default": "world",
        "description": "World absolute or world-axis offset from current solid's axis-aligned box "
                       "center.",
    },
}


_DIMENSION = {
    "object": {"type": "string"},
    "property": {"type": "string"},
    "mm": {"type": "number", "exclusiveMinimum": 0},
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
                "description": "Full guide part (default 1, both contracts). Follow next_call to "
                               "parts_total.",
            },
        },
        "additionalProperties": False,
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
                "description": "Full guide part (default 1, both contracts). Follow next_call to "
                               "parts_total.",
            },
        },
        "additionalProperties": False,
    },
    "aieng.delete_project": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string", "description": "Project id to permanently delete."},
        },
        "additionalProperties": True,
    },
    "aieng.apply_shape_ir_patch": {
        "type": "object",
        "required": ["project_id", "patch"],
        "properties": {
            "project_id": {"type": "string"},
            "patch": {
                "type": "object",
                "description": (
                    "operations list: op (set_parameter, move_control_point, add_node, remove_node, "
                    "replace_node, connect, disconnect, change_representation_backend), relevant "
                    "target/parameter/path/value/delta/node/connection and optional reason."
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
                    "grid:{nelx,nely}, volfrac, penalty, rmin, max_iters, bcs (preset "
                    "cantilever/mbb_beam or supports/loads cells), optional design_space_node. "
                    "Precomputed: 2D density grid."
                ),
            },
            "auto_derive": {
                "type": "boolean",
                "description": (
                    "Derive CAE problem when enabled or problem omitted. Explicit fields override "
                    "derived values."
                ),
            },
            "design_space_node": {
                "type": "string",
                "description": (
                    "Default largest solid. Use whole_model for cross-part loads. See "
                    "design_space_candidates on refusal."
                ),
            },
            "dimension": {
                "type": "string",
                "enum": ["2d", "3d"],
                "description": (
                    "Experimental simp_3d implies unprojected 3D voxels. Unsafe BC mapping returns "
                    "needs_user_input."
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
            "Save SIMP result in analysis/topology_optimization.json."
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
                "description": "Disable local stress probes to solve requested grids only.",
            },
            "auto_order": {
                "type": "boolean",
                "default": False,
                "description": "Displacement only, 3–6 sizes, ≤6 solves of ≤90000 tets, one "
                               "linear-to-quadratic switch.",
            },
            "mesh_sizes": {
                "type": "array",
                "items": {"type": "number"},
                "description": "2–6 Gmsh sizes mm. Omit for current finest plus two coarser levels at "
                               "√2 ratio.",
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
            "[APPROVAL REQUIRED] Static mesh study. Distinguish local stress probes from global GCI. "
            "Map editable analysis_region faces and give material limits."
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
                "description": "Require density, mesh_size_mm, stress_limit, displacement_limit and "
                               "cnc_access. Disable apply_winner, verify_convergence and "
                               "refine_boundary. No promotion.",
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
                    "steps": {"type": "integer", "minimum": 2, "maximum": 25, "description": "Number of evenly spaced values (5 for 2/3/4/5/6)."},
                    "step": {"type": "number", "exclusiveMinimum": 0, "description": "Fixed increment between values (max 25 generated)."},
                },
                "additionalProperties": False,
                "description": "Instead of values. Clamped to the parameter's declared min/max.",
            },
            "objective": {
                "type": "string",
                "enum": ["min_mass", "min_displacement", "min_stress"],
                "description": "What to minimize among feasible variants (default min_mass).",
            },
            "stress_limit": {"type": "number", "description": "Allowable-stress numerator, e.g. material yield (MPa). Constraint: max_von_mises_stress <= stress_limit / safety_factor."},
            "safety_factor": {"type": "number", "description": "Divides stress_limit to set the allowable stress (default 1.0)."},
            "displacement_limit": {"type": "number", "description": "Optional max-displacement constraint (mm)."},
            "mesh_size_mm": {"type": "number", "description": "Element size (mm). Default: that of the CAE setup, else scaled to the part."},
            "density": {"type": "number", "description": "Density kg/m³ for mass in kg; default from cae.setup_static "
                                                         "(one material), else rank by volume mm³."},
            "timeout": {"type": "integer", "description": "Per-variant solver timeout in seconds (default 180)."},
            "apply_winner": {"type": "boolean", "default": False, "description": "Apply only safe_to_apply via audited cad.edit_parameter "
                                                                                 "under same approval. Default recommend only."},
            "refine_boundary": {"type": "boolean", "default": False, "description": "Spend one extra solve at interpolated boundary toward "
                                                                                    "feasible side. Rank normally, recommend only if solved "
                                                                                    "feasible."},
        },
        "additionalProperties": False,
        "description": (
            "[APPROVAL REQUIRED] Single-dimension static sizing. Only apply_winner changes baseline."
        ),
    },

    "opt.doe_sizing_study": {
        "type": "object",
        "required": ["project_id", "parameters"],
        "if": {"required": ["materials"]},
        "then": {
            "required": ["stress_limit", "displacement_limit"],
            "properties": {"method": {"const": "full_factorial"}, "density": False},
        },
        "else": {"properties": {"parameters": {"minItems": 2}}},
        "properties": {
            "cnc_access": _CNC_ACCESS,
            "check_margin": _CHECK_MARGIN,
            "verify_convergence": _VERIFY_CONVERGENCE,
            "project_id": {"type": "string"},
            "materials": {
                "type": "array", "minItems": 1, "uniqueItems": True,
                "items": {"type": "string", "pattern": r"\S"},
                "description": "Distinct library names. full_factorial only; one cae.setup_static material, "
                               "no density override. Require displacement_limit and stress_limit ≤ weakest yield.",
            },
            "parameters": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["featureId", "parameterName"],
                    "properties": {
                        "featureId": {"type": "string"},
                        "parameterName": {"type": "string", "description": "Editable parameter (UPPER_SNAKE_CASE constant)."},
                        "values": {
                            "type": "array",
                            "items": {"type": "number"},
                            "description": "Max 25; excludes range.",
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
                            "description": "Use steps or step; clamped to bounds.",
                        },
                    },
                    "additionalProperties": False,
                },
            },
            "method": {
                "type": "string",
                "enum": ["full_factorial", "lhs"],
                "default": "full_factorial",
                "description": "LHS: stratified min/max draws; no values; ignores step/steps.",
            },
            "budget": {"type": "integer", "minimum": 2, "maximum": 64, "default": 64,
                       "description": "LHS count or cap on materials × dimension combinations. Reserve 3 for verify_convergence."},
            "objective": {"type": "string", "enum": ["min_mass", "min_displacement", "min_stress"], "default": "min_mass"},
            "stress_limit": {"type": "number"},
            "safety_factor": {"type": "number", "default": 1.0},
            "displacement_limit": {"type": "number"},
            "mesh_size_mm": {"type": "number"},
            "timeout": {"type": "integer", "default": 180},
            "density": {"type": "number", "description": "kg/m³ for kg; default from single setup material, else rank by volume (mm³)."},
            "seed": {"type": "integer", "description": "LHS seed; generated and reported if omitted."},
        },
        "additionalProperties": False,
        "description": "[APPROVAL REQUIRED] DOE. Keep winning material and geometry together; baseline unchanged.",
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
            "max_iters": {"type": "integer", "description": "Iteration cap (200). Check converged, final_change and "
                                                            "max_iters_reached."},
            "design_space_node": {"type": "string", "description": "Default largest solid. Use whole_model for cross-part loads. "
                                                                   "See design_space_candidates on refusal."},
        },
        "additionalProperties": True,
        "description": (
            "Read-only CAE grid derivation: planar 2D or full 3D. May return needs_user_input."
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
                    "2D contour extrudes marching squares. 3D surface/smooth_mesh/marching_cubes gives "
                    "smooth_mesh_proxy. Voxels use block cells. All 3D lossy mesh previews, no "
                    "production B-Rep."
                ),
            },
            "boundary": {
                "type": "string",
                "enum": ["spline", "polygon"],
                "description": (
                    "Contour loops: periodic spline (smooth polygon on mesh) or straight polygon."
                ),
            },
            "representation": {
                "type": "string",
                "description": (
                    "brep_build123d for selectable STEP faces. manifold_mesh for watertight mesh, also "
                    "automatic fallback on execution failure."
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
            "Recompile density_voxels after optimization."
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
            "Map computed_metrics and field_regions without solving."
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
                "Exclusive. Compare reference_member to delivered_member volumes and bounds (global mm, "
                "no alignment). Same project: specify distinct members. Across projects delivered "
                "defaults to source. One solid each unless body_map: use both face_query.step_member "
                "hashes and pair every local body_id once per side."
            ),
        },
        "compare_step_pair": {
            "type": "boolean", "enum": [True],
            "description": (
                "Compare source/generated STEP hashes, volumes and added/removed XYZ bounds (mm). One "
                "solid each, exclusive."
            ),
        },
        "stress_peak_run": {
            "type": "string",
            "description": "Exact run ID: static FRD nodal von Mises peak (MPa), node and undeformed XYZ (mm).",
        },
        "include_static_setup": {
            "type": "boolean",
            "description": "stress_peak_run only: add available static_model and force_balance.",
        },
        "displacement_peak_run": {
            "type": "string",
            "description": (
                "Exact simulation/runs ID only. Single static FRD DISP peak including ties and "
                "available static_forces. Excludes face_query."
            ),
        },
        "face_query": {
            "type": "object",
            "description": (
                "{} for all stored faces or filter surface_type. Follow next_offset to null, recheck "
                "geometry_id/revision_id or STEP member/sha256. Cylinders cannot prove hole "
                "intent/depth. Use bounding_box for axial checks, not axis_point. Watch "
                "partial/interrupted cylinders."
            ),
            "additionalProperties": False,
            "properties": {
                "step_member": {
                    "type": "string", "enum": ["source", "normalized", "generated"],
                    "description": (
                        "Measure packaged STEP (one root, closed solids, global mm). Import uses "
                        "normalized. On byte mismatch measure source and normalized separately. "
                        "Withhold acceptance pending clarification if conflicting. body_id for "
                        "inspection only. No fit check."
                    ),
                },
                "measure_lands": {
                    "type": "boolean",
                    "description": "Requires step_member. Plane single-circle inner rims: XYZ, diameter, minimum gap to other face boundaries.",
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
    "aieng.agent_context": {
        "type": "object",
        "properties": {"project_id": {"type": "string", "description": "Default: the project on the user's screen."}},
        "additionalProperties": True,
    },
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
            "output_path": {"type": "string",
                            "description": "Full path where the user wants it, or a filename. .step or .stl."},
            "part": {"type": "string", "description": "Only this part."},
            "step_member": {"type": "string", "enum": ["current", "source", "undo"], "default": "current"},
            "expected_revision_id": {"type": "string", "pattern": "^(0|[1-9][0-9]*)$"},
            "include_changes": {"type": "boolean", "default": False},
            "overwrite": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
    "aieng.export_handoff": {
        "type": "object",
        "required": ["project_id", "target"],
        "properties": {
            "project_id": {"type": "string"},
            "target": {"type": "string", "enum": ["cad", "abaqus", "ansys", "nastran"],
                       "description": "cad: SolidWorks, Inventor, Fusion, Creo, NX, CATIA, Onshape, FreeCAD."},
            "run_id": {"type": "string", "description": "Default: the newest run."},
        },
        "additionalProperties": False,
    },
    "aieng.convert_file": {
        "type": "object",
        "required": ["source_path", "target"],
        "properties": {
            "source_path": {"type": "string", "description": "Absolute."},
            "previous_step": {"type": "string"},
            "revision": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$"},
            "supplier_parts": {"type": "array", "items": {"type": "object"},
                               "description": "parts: {name,part_number,revision,flat?,k_factor?,pdf?:{path,part_number,revision,sha256}}. Confirm PDF & K."},
            "target": {"type": "string", "enum": ["abaqus", "ansys", "nastran", "calculix", "step", "freecad", "flat", "parts", "envelope"]},
            "handoff": {"type": "string", "enum": ["catia_edit", "catia_view", "abaqus_geometry", "abaqus_analysis"]},
            "parts_projection": {"type": "string", "enum": ["first_angle", "third_angle"],
                                 "description": "Ask: draft PDF/DXF."},
            "k_factor": {"type": "number", "description": "flat: ask shop. 0–1; default 0.5."},
            "file_case": {"type": "integer", "description": "Subcase/step."},
            "mesh_only": {"type": "boolean", "description": "No material. Ask; no solve."},
            "accept_not_read": {"type": "array", "items": {"type": "string"},
                                "description": "User-approved only."},
        },
        "additionalProperties": False,
    },
    "aieng.compare_files": {
        "type": "object",
        "required": ["old_path", "new_path"],
        "properties": {
            "old_path": {"type": "string", "description": "Full path, earlier version."},
            "new_path": {"type": "string", "description": "Full path, later version."},
            "output_path": {"type": "string", "description": "User's full path, .pdf or .html."},
        },
        "additionalProperties": False,
    },
    "cad.generate_drawing": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "title": {"type": "string"},
            "drawing_number": {"type": "string"},
            "drawn_by": {"type": "string"},
            "revision": {"type": "string", "description": "e.g. B"},
            "general_tolerance": {"type": "string", "description": "e.g. ISO 2768-mK"},
            "material": {"type": "string"},
            "sheet": {"type": "string", "enum": ["A4", "A3", "A2", "A1"], "description": "Only if the user names one."},
            "projection": {
                "type": "string",
                "enum": ["first_angle", "third_angle"],
                "description": "Default first_angle.",
            },
            "units": {"type": "string", "enum": ["mm", "inch"], "description": "Tolerances too."},
            "threads": {
                "type": "array",
                "description": "Holes at tap drill; outside threads at thread size.",
                "items": {
                    "type": "object",
                    "required": ["hole_diameter_mm", "thread"],
                    "properties": {
                        "hole_diameter_mm": {"type": "number"},
                        "thread": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9 ./-]{0,19}$",
                                   "description": "M8 or M8x1.25-6H"},
                    },
                    "additionalProperties": False,
                },
            },
            "notes": {"type": "array", "items": {"type": "string"}, "description": "e.g. Raised face Ra 3.2"},
            "parts_list": {"type": "boolean", "description": "Assembly: numbered parts."},
            "part": {"type": "string", "description": "Only this part."},
            "hole_table": {"type": "string", "enum": ["lower_left", "lower_right", "upper_left", "upper_right"],
                           "description": "X/Y of holes from here, also CSV."},
            "size_table": {"type": "array", "minItems": 2, "items": {"type": "array", "items": {"type": "string"}},
                           "description": "Family sizes, header first."},
            "assembly_steps": {
                "type": "array",
                "description": "Instead: assembly instructions.",
                "items": {
                    "type": "object",
                    "required": ["parts", "text"],
                    "properties": {
                        "parts": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                        "text": {"type": "string", "description": "In the worker's language."},
                        "from": {"type": "string", "enum": ["+X", "-X", "+Y", "-Y", "+Z", "-Z"],
                                 "description": "Side it comes from."},
                    },
                },
            },
            "exploded": {"type": "boolean", "description": "One exploded page, numbered."},
            "section": {"type": "string", "description": "A-A: front, top, side or front 12.5 (mm)."},
            "inspection": {"type": ["boolean", "integer"], "minimum": 0, "maximum": 30, "description": "Numbered sizes + Excel checks for N parts."},
            "centre_of_gravity": {"type": "boolean", "description": "Marks it, for lifting."},
            "welds": {"type": "array", "description": "Weld symbols, lengths. [{throat_mm: 4}] = every joint.",
                      "items": {"type": "object", "required": ["throat_mm"], "additionalProperties": False, "properties": {
                          "throat_mm": {"type": "number", "minimum": 0, "description": "0 = not welded."},
                          "parts": {"type": "array", "items": {"type": "string"}, "description": "Joints of these."}}}},
            "k_factor": {"type": "number", "description": "Bent sheet, default 0.5."},
            "output_path": {"type": "string", "description": "The user's full path, .pdf."},
            "fits": {
                "type": "array",
                "description": "Tolerance of a diameter, width, length or hole distance (as diameter_mm).",
                "items": {
                    "type": "object",
                    "required": ["diameter_mm"],
                    "properties": {
                        "diameter_mm": {"type": "number"},
                        "tolerance": {"type": "string",
                                      "pattern": "^([A-Za-z]{1,2}[0-9]{1,2}|[±+-][0-9.±+/ -]{1,19})$",
                                      "description": "k5, H7, ±0.02, +0.14/0. None: a length only."},
                        "axis": {"type": "string", "enum": ["X", "Y", "Z"]},
                    },
                    "additionalProperties": False,
                },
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
                        "items": _ENVELOPE_RUN_ID,
                    },
                    "component": {"type": "string", "enum": ["Ux", "Uy", "Uz"]},
                    "limit_mm": {"type": "number", "exclusiveMinimum": 0},
                },
            },
            "output_path": {"type": "string", "description": "The user's full path. Replaces format. .pdf, .html or .xlsx (a worksheet of the calculation)."},
            "calculation": {"type": "string", "description": "Hand calculation as Markdown: formulas, values, result; or any other table. A line [picture] shows the model large. Needs no geometry. In .xlsx write results as formulas: =[Rate]*[@Time] with [row], [row][column], [@column] of this row, SUM([column]) above; units in a cell of their own."},
            "format": {
                "type": "string",
                "enum": ["html", "pdf"],
                "description": "pdf needs Chrome or Edge.",
            },
            "include_html": {"type": "boolean"},
        },
        "additionalProperties": True,
        "description": (
            "Pictures each overlap that cad_review finds."
        ),
    },
    "aieng.value_demo_check": {
        "type": "object",
        "properties": {
            "project_id": {"type": "string"},
            "package_path": {"type": "string"},
        },
        "additionalProperties": True,
        "description": (
            "Existing evidence only. Reports pass/warn/fail."
        ),
    },
    "aieng.update_validation_status": {
        "type": "object",
        "required": ["project_id"],
        "properties": {
            "project_id": {"type": "string"},
            "status": {
                "type": "object",
                "description": "Fields to merge.",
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
                "description": "Absolute path to .step, .stp, .igs, .iges, .brep, .FCStd, .shape.json, .shape_ir.json or a local .aieng package (empty project only, 512 MiB each compressed and expanded, 10000 entries maximum).",
            },
            "secondStepPath": {
                "type": "string",
                "description": "Fresh project: only project_id and two distinct absolute local STEP/STP paths, one solid each. imported_step(digest) uses combined geometry, not original files.",
            },
            "newRevision": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Activate new STEP/STP revision even for same filename. Preserve originals."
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
            "made_by": _MADE_BY,
            "expected_revision_id": {
                "type": "string",
                "pattern": "^(0|[1-9][0-9]*)$",
                "description": (
                    "For edits only, pass cad.get_source revision_id. Reread on stale_revision."
                ),
            },
            "name": {
                "type": "string",
                "description": (
                    "Name for list_projects. Placeholder may auto-name from part labels."
                ),
            },
            "code": {
                "type": "string",
                "description": (
                    "Bind result, no exports. Use .label, .color=Color(r,g,b) (0..1, thumbnail and GLB) "
                    "and Compound(children=[plate,washer]) for named parts. For persistent mates label "
                    "first: "
                    "washer=mate_concentric_flush(washer,plate,moving_radius=BORE_R,fixed_radius=HOLE_R,moving_normal=(0,0,-1),fixed_normal=(0,0,1)). "
                    "Returns moved copy. Use UPPER_SNAKE_CASE dimensions/positions for "
                    "cad.edit_parameter. Each radius selects one cylinder, or exactly two every rebuild "
                    "with fixed_axis_side or moving_axis_side (±X/Y/Z, e.g. '+X'). Select unique "
                    "extreme axis along world direction projected onto seat plane before mating. Ties "
                    "and axial directions fail. Selected cylinder must share seat edge. World outward "
                    "normals (defaults shown) select perpendicular planes before mating. "
                    "moving_seat_radius/fixed_seat_radius require shared edge with unique cylinder of "
                    "that radius (same for bore rim). Require one plane per part. No fit/collision "
                    "test."
                ),
            },
            "mode": {
                "type": "string",
                "enum": ["replace", "append"],
                "description": (
                    "Replace defines whole model. Append requires cad.get_source has_base=true: "
                    "result=previous_result-cutter. Never replace imported STEP base first."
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
                    "Mechanical detects bolt patterns/base plates. Organic skips these to avoid false "
                    "holes. Auto uses labels/helpers."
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
                    "PNG front/side/top/iso sheet with part colors. Inspect all four for alignment. "
                    "False skips rendering."
                ),
            },
            "response_detail": {
                "type": "string",
                "enum": ["full", "compact"],
                "description": (
                    "Full report or compact one-line summary without graph. Both keep image unless "
                    "thumbnail=false."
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
                    "Server fetches HTTP(S) jpg/png/webp. No loopback/private/link-local hosts. For "
                    "local files use image_path. Exactly one source."
                ),
            },
            "image_path": {
                "type": "string",
                "description": (
                    "Host file instead of URL. Both sources limited to 25 MB and 80 megapixels."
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
                    "Commons search terms, e.g. '747 side view'."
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
                    "Auto audits canonical engineering labels. Force engineering for manufacturing "
                    "checks or geometry for sanity only."
                ),
            },
            "process": {
                "type": "string",
                "enum": ["cnc", "sheet_metal", "casting", "fdm", "sla", "metal_print"],
                "description": (
                    "Process thresholds. Only CNC and sheet metal check standard drills."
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
            "Ordered dimension chain with worst-case and statistical bounds."
        ),
    },

    "cad.validate_subpart": {
        "type": "object",
        "required": ["code"],
        "properties": {
            "code": {
                "type": "string",
                "description": (
                    "Isolated build123d, helpers available, no exports. Assign result for validation, "
                    "omit for inspection only. stdout capped at 12000 chars even on failure "
                    "(stdout_truncated, stdout_chars), no memory bound implied."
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
                    "For original imported_step(sha256) via cad.get_source or live preview."
                ),
            },
            "thumbnail": {
                "type": "boolean",
                "description": "Show valid result as an unsaved image (include project_id for live workbench).",
            },
        },
        "additionalProperties": False,
        "description": (
            "Inspect build123d stdout or test nonempty solid without project writes."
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
                "description": "Match prior acceptance_id exactly (64 lowercase hex, same target "
                               "order).",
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
                                "no_floating_parts", "no_deep_overlap", "through_bore", "pin_passage",
                                "no_interference", "coaxial_within", "faces_flush_within", "clearance_within",
                                "radial_fit_within",
                            ],
                            "description": "Last five require both parts. Radial: either order, "
                                           "fit_point_mm and min_clearance_mm required.",
                        },
                        "id": {
                            "type": "string",
                            "description": "Label only. For report/save omit or preselect unique stable "
                                           "nonblank ID ≤128 chars (letters, digits, spaces, _.()+-).",
                        },
                        "start_mm": _RIM_CENTER,
                        "end_mm": _RIM_CENTER,
                        "diameter_mm": {"type": "number", "exclusiveMinimum": 0, "description": "Nominal hole (through_bore) or pin (pin_passage)."},
                        "part_a": {"type": "string"},
                        "part_b": {"type": "string"},
                        "angle_tolerance_deg": {"type": "number", "description": "coaxial_within (default 1)."},
                        "face_a": {
                            "type": "string",
                            "description": (
                                "Flush: omit both for best pair. Extreme max_z, inward rank max_z:1 "
                                "(zero-based) or max_z@-30,0 (world mm, XYZ omit normal)."
                            ),
                        },
                        "face_b": {
                            "type": "string",
                            "description": (
                                "As face_a. Pair @ on same point/axis with opposite normals "
                                "(+max/-min). Must project strictly inside one trimmed plane each or "
                                "unknown."
                            ),
                        },
                        "min_plane_distance_mm": {
                            "type": "number", "minimum": 0,
                            "description": (
                                "Flush signed gap for opposing overlapping planes. Require both "
                                "selectors and tolerance_mm max. Bounds finite ≥0 inclusive. Also check "
                                "no_interference."
                            ),
                        },
                        **_FIT_POINT_PROPERTIES,
                        "min_clearance_mm": {
                            "type": "number",
                            "description": "Whole-solid distance (touch=0) or required finite radial "
                                           "minimum ≥0 (bore−pin−offset).",
                        },
                        "max_clearance_mm": {"type": "number", "description": "Whole-solid max distance or widest radial gap cap ≥minimum "
                                                                              "(bore−pin+offset)."},
                        "part": {"type": "string", "description": "Bore: exact case-sensitive leaf solid ID unless single "
                                                                  "solid. Name for presence/size/center."},
                        "feature_type": {"type": "string", "description": "Feature type, e.g. fillet."},
                        "size_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3, "description": "[x,y,z] expected size."},
                        "center_mm": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3, "description": "[x,y,z] expected center."},
                        "tolerance_mm": {"type": "number", "description": "Size/position default 1 mm. Radial: optional finite axis "
                                                                          "offset cap ≥0."},
                        "count": {"type": "integer"},
                        "min": {"type": "integer"},
                        "max": {"type": "integer"},
                        "max_overlap_fraction": {"type": "number", "description": "no_deep_overlap threshold (default 0.5)."},
                    },
                    "if": {"properties": {"kind": {"enum": ["through_bore", "pin_passage"]}}},
                    "then": {
                        "required": ["start_mm", "end_mm", "diameter_mm"],
                        "properties": {"part": {"pattern": r"\S"}},
                        "propertyNames": {"enum": ["kind", "id", "part", "start_mm", "end_mm", "diameter_mm"]},
                    },
                    "additionalProperties": True,
                },
                "description": "Brief geometry checks.",
            },
        },
        "additionalProperties": False,
        "description": (
            "Geometry checks only. Unknown means missing or ambiguous evidence. Local radial fit needs "
            "a unique full parallel pin/bore pair and cannot rule out interference."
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
                    "Copies every source check in order into a variant without a brief. Match units and "
                    "coordinates."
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
            "Derives part presence/count, supplied sizes and no_floating_parts for nonorganic "
            "multi-body models."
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
                "description": "Limit on automatic STEP interference pairs. Omit for adaptive checks. Inspect coverage before claiming the assembly is clear.",
            },
            "request_is_real_target": {
                "type": "boolean",
                "description": "True when the user wants an accurate copy of a real product, character or vehicle.",
            },
            "fits_onto": {
                "type": "string",
                "description": "Project_id or part name this part mounts on: checks contact, collisions and holes.",
            },
        },
        "additionalProperties": False,
        "description": (
            "Read-only repair priorities from design review, geometry and brief."
        ),
    },

    # ── CAD source readback (read-only) ──────────────────────────────────────
    "cad.get_source": _project_id_schema(),
    "cad.list_editable_parameters": _project_id_schema({"properties": {
        "response_detail": {
            "type": "string",
            "enum": ["full", "compact"],
            "description": "compact lists each constant once, with the other parts it sets in also_sets.",
        },
    }}),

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
                    "Graph IDs with hole_metadata required unless auto_select_holes."
                ),
            },
            "auto_select_holes": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Select all features with hole_metadata."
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
            "made_by": _MADE_BY,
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
                "description": "Saved proposal must match live target, current value and requested "
                               "change.",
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
                "description": "PNG default on for full, off for compact.",
            },
            "response_detail": {
                "type": "string",
                "enum": ["full", "compact"],
                "description": "Full: report + graph. Compact: one-line summary. Thumbnail controlled "
                               "separately.",
            },
        },
        "additionalProperties": True,
    },
    "cad.document_dimension": {
        "type": "object",
        "properties": {
            "session": {"type": "string"},
            **_DIMENSION,
            "changes": {
                "type": "array", "minItems": 1, "maxItems": 12,
                "items": {"type": "object", "properties": _DIMENSION,
                          "required": list(_DIMENSION), "additionalProperties": False},
            },
        },
        "additionalProperties": False,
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
                "description": "PNG default on for full, off for compact.",
            },
            "response_detail": {
                "type": "string",
                "enum": ["full", "compact"],
                "description": "Full: report + graph. Compact: one-line summary. Thumbnail controlled "
                               "separately.",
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
                    "Assign new result and .label (normally same). Helpers available, omit exports."
                ),
            },
            "timeout": {"type": "integer", "minimum": 1, "maximum": 600},
            "thumbnail": {
                "type": "boolean",
                "description": "PNG default on for full, off for compact.",
            },
            "response_detail": {
                "type": "string",
                "enum": ["full", "compact"],
                "description": "Full: report + graph. Compact: one-line summary. Thumbnail controlled "
                               "separately.",
            },
        },
        "additionalProperties": True,
    },

    # ── CAE setup / solver pipeline ──────────────────────────────────────────
    "cae.apply_setup_patch": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Under simulation/ write solver_settings.json (CalculiX, linear_static), "
            "cae_imports/parsed_materials.json and setup.yaml for BCs/loads or "
            "cae_imports/parsed_boundary_conditions.json and parsed_loads.json. Bind NSETs via "
            "cae_mapping.json before cae.generate_solver_input."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "patches": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "description": (
                        "Require action_type and allowed package path. create_file takes "
                        "payload/content. replace_json, merge_object and append_array_item take "
                        "value/content/payload. delete_file removes member without value "
                        "(simulation/setup.yaml overrides cae_imports). Example content for "
                        "simulation/cae_imports/parsed_materials.json: "
                        "{materials:[{name:'Al',density_kg_m3:2700,youngs_modulus_pa:69e9,poisson_ratio:0.33,yield_strength_pa:276e6}]}. "
                        "Target NSET names for loads/BCs. Use @face: only in "
                        "simulation/cae_mapping.json mappings: "
                        "{cae_entity:'BASE',maps_to:{role:'fixed_support',target_pointers:['@face:face_003']},face_ids:['face_003']}."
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
                    "Legacy single patch or operation map. Supply patches (preferred) or patch."
                ),
            },
        },
        "additionalProperties": True,
    },
    "cae.prepare_solver_run": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Check CalculiX availability and package prerequisites without execution."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "run_id": {"type": "string", "description": "Solver run id, default run_001."},
            "load_case_id": {"type": "string", "description": "Default load_case_001."},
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
            "Assemble static deck. Protect prior runs with overwrite=false."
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
            "[APPROVAL REQUIRED] Run existing CalculiX deck. Use overwrite=false for fresh runs."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "run_id": {"type": "string", "description": "Solver run id, default run_001."},
            "load_case_id": {"type": "string", "description": "Default load_case_001."},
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
            "Save resolved requirement before solve. Example acceptance: {min_safety_factor:2}."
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
                    "Nonempty criteria replace case targets. No automatic nodal verdict."
                ),
                "properties": {
                    "min_safety_factor": {"type": "number"},
                    "max_stress_mpa": {"type": "number"},
                    "max_displacement_mm": {"type": "number"},
                    "max_mass_kg": {"type": "number"},
                    "loaded_face_nodal_displacement": {
                        "type": "object",
                        "description": (
                            "Requires face load. Per-face absolute global nodal component cap (mm), no "
                            "continuous bound or vector magnitude. Older validators reject."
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
                    "Default static. Unsupported analyses are refused."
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
            "Bind named case or sole case to setup."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "name": {"type": "string", "description": "Which recorded load case to apply."},
        },
        "additionalProperties": True,
    },
    "cae.setup_static": {
        "type": "object",
        "required": ["project_id"],
        "description": (
            "Bind supports and loads by phrase and save setup, e.g. fix:'bottom', "
            "load:{at:'rib_main top',force_n:500,direction:'-Z'}."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "file_case": {"type": "integer", "description": "Subcase or step of a from_file with several."},
            "accept_not_read": {
                "type": "array", "items": {"type": "string"},
                "description": "from_file.not_read of the refused call, once the user agreed to leave it out.",
            },
            "from_file": {
                "type": "string",
                "description": "Absolute path of an Abaqus/CalculiX .inp, Nastran .bdf or Ansys ds.dat/.cdb "
                               "made from this part. "
                               "Supplies material, fix and load. Else give material and fix.",
            },
            "material": {
                "description": (
                    "Library name (Al6061-T6) or "
                    "{name,youngs_modulus_pa,poisson_ratio,density_kg_m3,yield_strength_pa}. Also "
                    "accepts _mpa variants and elastic:{youngs_modulus (MPa),poisson_ratio}. Modulus "
                    "required. Thermal: {name:'Al6061-T6',thermal_conductivity_w_mk,thermal_expansion_per_k}."
                ),
                "type": ["string", "object"],
            },
            "fix": {
                "description": (
                    "Fully fixed face(s): bottom, +X, bolt holes, 底面, 螺栓孔, base_plate bottom, outermost "
                    "or largest top, @face:face_005. Or {at:'left',type:'symmetry'}. Lists accepted."
                ),
                "type": ["string", "array", "object"],
                "properties": _SUPPORT_PROPERTIES,
                "items": {"type": ["string", "object"], "description": "Words, or an object with the keys above."},
            },
            "load": {
                # One force, or a list acting together in this one load case.
                "type": ["object", "array"],
                "description": (
                    "Single or simultaneous list, same-face forces sum. Use at with force_n/direction "
                    "(optional remote point_mm or type bearing), torque_n_m/direction or pressure_mpa, "
                    "or {type:'gravity'}; thermal: power_w, film_w_m2k. One run per load case. Omit if unloaded."
                ),
                "properties": _LOAD_PROPERTIES,
                # The same keys; written once, because every default tool definition costs context.
                "items": {"type": "object", "description": "A load with the keys above."},
                "minItems": 1,
            },
            "analysis_type": {
                "type": "string",
                "enum": ["static", "modal", "frequency", "buckling", "buckle", "thermal", "heat_transfer", "thermal_structural", "thermal_stress"],
                "description": (
                    "Static default. Buckling needs a load. Modal: density, fix, at most mass_kg. thermal: fix as "
                    "{at,temperature_c} and/or load {at,power_w}, {film_w_m2k,ambient_c}. thermal_structural: those plus a support."
                ),
            },
            "reference_temperature_c": {
                "type": "number",
                "description": "Stress-free temperature, required for thermal_structural.",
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
            "Gmsh STEP mesh only. Default quadratic C3D10. Linear tets shear-lock in bending and "
            "underestimate stress. Check accuracy band and elements across thinnest extent before "
            "citing stress."
        ),
        "properties": {
            "project_id": {"type": "string"},
            "mesh_size_mm": {
                "type": "number",
                "exclusiveMinimum": 0,
                "description": "Target mm. Defaults to configured size or ~60000 elements with 2.5 mm "
                               "floor. See size_basis.",
            },
            "element_order": {
                "type": "integer",
                "enum": [1, 2],
                "description": (
                    "2 quadratic C3D10 or cheaper 1 linear C3D4 (unreliable in bending)."
                ),
            },
            "strict_jacobian": {
                "type": "boolean",
                "description": "C3D10 only: refine locally for positive minSJ or refuse (default off).",
            },
            "refine_area_mismatches": {
                "type": "string",
                "description": "Only when offered: current input_hash for one local refinement at unchanged size and order.",
            },
        },
        "additionalProperties": True,
    },
    "cae.mesh_diagnostics": {
        "type": "object",
        "description": (
            "Tet quality + current sets or run_id deck CLOAD force (N) and global-origin moment (N mm). "
            "No validation."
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
            "External Gmsh handoff only."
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
            "Import external observations without claim changes."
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
        "properties": {
            "point_query": {"type": "object", "description": "result_path+deck_path (DAT+INP/OP2+BDF), model, revision, case (int), xyz [x,y,z], axis X/Y/Z, unit mm/m/in; optional provider."},
            "project_id": {"type": "string"},
            "frd_path": {"type": "string", "description": "External FRD."},
            "run_id": {"type": "string", "description": "Pin run or use newest package FRD."},
            "load_case_id": {"type": "string", "description": "Default load_case_001."},
            "software": {"type": "string"},
            "overwrite": {"type": "boolean"},
            "refresh_result_summary": {"type": "boolean"},
        },
        "additionalProperties": True,
    },
    "aieng.write_evidence_scaffold": {
        "type": "object",
        "description": (
            "Prepare external evidence index without claims."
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
            "Compare archived runs by deck geometry revision (default oldest/newest with results) or "
            "review envelope."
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
                    "Exclusive project_id, no path. Static loaded faces, all archived runs unless "
                    "redistributing."
                ),
                "required": ["component", "limit_mm"],
                "properties": {
                    "component": {"type": "string", "enum": ["Ux", "Uy", "Uz"]},
                    "limit_mm": {"type": "number", "exclusiveMinimum": 0},
                    "run_ids": {
                        "type": "array", "minItems": 1, "uniqueItems": True,
                        "items": _ENVELOPE_RUN_ID,
                    },
                    "redistribute_force_n": {
                        "type": "array", "minItems": 3, "maxItems": 3,
                        "items": {"type": "number"},
                        "description": (
                            "Predict all nonnegative shares of global XYZ N (one nonzero axis) from two "
                            "independent same-mesh run IDs."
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
                    "Absolute or package-relative FRD. Defaults to newest package result."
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
            "project_id": {"type": "string", "description": "Project ID."},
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
            "[APPROVAL REQUIRED] Supply material, fix and load or load_cases. For contact supply "
            "contact and mesh_size_mm instead."
        ),
        "properties": {
            "step_path": {"type": "string", "description": "Absolute path of the STEP, IGES, BREP or FreeCAD file to analyse."},
            "remove_below_mm": {
                "type": "number", "exclusiveMinimum": 0,
                "description": ("Leave out holes, recesses and raised details up to this size, when meshing fails or takes "
                                "long. Details used by fix or load stay. Tell the user what `simplified` lists and every "
                                "place in stress_check.need_a_look. New project only."),
            },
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
            "[APPROVAL REQUIRED] Mesh through results. Omit task_description for existing "
            "simulation/setup.yaml."
        ),
        "properties": {
            "project_id": {"type": "string", "description": "Project ID."},
            "task_description": {
                "type": "string",
                "description": (
                    "AI load/support instructions. Writes setup.yaml and cae_mapping.json first."
                ),
            },
            "material_hint": {"type": "string", "description": "For AI setup."},
            "mesh_hint": {"type": "string", "enum": ["coarse", "medium", "fine"], "description": "For AI setup."},
            "mesh_size_mm": {"type": "number", "exclusiveMinimum": 0, "description": "Target mm. Even the same size forces remeshing. Omit to reuse a current mesh."},
            "run_id": {"type": "string", "description": "Solver run id; default: the next free run_NNN, so an earlier run is never reused."},
            "load_case_id": {"type": "string", "description": "Default load_case_001."},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 3600, "description": "Solver timeout in seconds (default 180)."},
            "overwrite": {"type": "boolean", "description": "Replace an existing run (default false)."},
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
    },
    "generate_bom": {
        "type": "object",
        "properties": {
            "project_id": {"type": "string"},
            "folder": {"type": "string",
                       "description": "Full path, no project: size, volume, weight and duplicates of each STEP file."},
            "format": {
                "type": "string",
                "enum": ["json", "markdown", "csv", "xlsx"],
            },
            "material": {"type": "string", "description": "For parts without one, e.g. S235 or NBR 1300 kg/m3. Gives the weights."},
            "output_path": {"type": "string",
                            "description": "Save it: filename or the user's full path, .xlsx or .csv. Replaces format."},
            "extra_items": {
                "type": "array",
                "description": "Bought parts: not modelled ones, or the designation of a listed part_name.",
                "items": {
                    "type": "object",
                    "required": ["part_name", "quantity"],
                    "properties": {
                        "part_name": {"type": "string"},
                        "quantity": {"type": "integer", "minimum": 1},
                        "designation": {"type": "string", "description": "e.g. ISO 4762 M6x30"},
                        "material": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
            },
        },
        "additionalProperties": False,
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
        "description": "Per case map face IDs to simultaneous nonzero global total XYZ N, uniform per "
                       "face.",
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
            "description": "Unverified continuous right-hand rotation from 0 to finite signed "
                           "travel_deg about global axis. Use finite numbers. Partition all current "
                           "leaf solid IDs into moving/fixed. No positive-volume interference "
                           "throughout.",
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
