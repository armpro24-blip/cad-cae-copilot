"""Which runtime tools the MCP server lists.

Two filters, applied in this order:

1. Experimental tools are hidden unless ``AIENG_MCP_EXPERIMENTAL_TOOLS=1``
   (or ``--experimental-tools``). They stay registered, so REST routes, the UI
   panels and other tools that call them internally keep working; an agent just
   does not see them by default. Every tool listed costs context in every
   session, and these families are off the core CAD -> CAE loop (#579).
2. The CAD surface (``--cad-tool-surface``) keeps everyday CAD tools only.
   The compact surface (``--compact-tool-surface`` or
   ``AIENG_MCP_COMPACT_SURFACE=1``) keeps only a curated subset, for clients
   with a small active-tool budget such as Cursor.
"""

from __future__ import annotations

import os

_CAD_CORE = frozenset({
    # Onboarding + context
    "aieng.agent_readme",
    "aieng.guide",
    "aieng.list_projects",
    "aieng.agent_context",
    "aieng.create_project",
    "aieng.inspect_package",
    "aieng.convert",
    "aieng.open_workbench",

    # CAD authoring / inspection
    "cad.confirm_modeling_plan",
    "cad.plan_build123d_skill",
    "cad.execute_build123d",
    "cad.get_source",
    "cad.list_editable_parameters",
    "cad.critique",
    "cad.design_review",
    "cad.diagnose",
    "cad.edit_parameter",
    "cad.edit_parameters",
    "cad.author_brief",
    "cad.get_brief",
})

CAD_MCP_TOOLS = _CAD_CORE | {
    "cad.propose_edit_parameter",
    "cad.get_named_part_bbox",
    "cad.validate_subpart",
    "cad.save_acceptance",
    "cad.validate_targets",
    "cad.undo",
    "cad.export_step",
    "cad.generate_drawing",
    "aieng.compare_files",
    "report.generate",
    "aieng.export_handoff",
}

# Keep the compact CAD → CAE → results workflow within Cursor-style ~40-tool caps.
ESSENTIAL_MCP_TOOLS: frozenset[str] = _CAD_CORE | {
    "aieng.value_demo_check",
    "cad.set_reference_image",
    "cad.search_reference_image",

    # CAE setup / solve / results
    "cae.setup_static",
    "cae.apply_setup_patch",
    "cae.generate_mesh",
    "cae.mesh_diagnostics",
    "cae.prepare_solver_run",
    "cae.generate_solver_input",
    "cae.run_solver",
    "cae.run_simulation_pipeline",
    "cae.analyze_step",
    "cae.extract_solver_results",
    "cae.extract_field_regions",
    "cae.mesh_convergence",
    "postprocess.refresh_cae_summary",

    # Materials + standards lookup
    "list_materials",
    "get_material_details",
    "compare_materials",
}


# Hidden from the tool list unless experimental tools are enabled. Each family
# is off the core loop; opt.sizing_sweep / opt.doe_sizing_study and single-part
# topology optimization stay listed.
EXPERIMENTAL_MCP_TOOLS: frozenset[str] = frozenset({
    # LLM-backed setup; needs an Anthropic API key. cae.setup_static covers it.
    "ai_preprocessing.run_ai_preprocessing",
    # Engineering templates
    "engineering_template.preview",
    "engineering_template.save_draft",
    "engineering_template.adopt_targets",
    "engineering_template.generate_cad_fixture",
    # Assembly IR and assembly topology optimization
    "cad.define_part",
    "cad.define_interface",
    "cad.define_mate",
    "opt.run_assembly_topology_optimization",
    # Design-study candidate loop (PR1-6)
    "opt.propose_candidates",
    "opt.run_candidates",
    "opt.evaluate_candidates",
    "opt.cae_evaluate_candidate",
    "opt.rank_candidates",
    "opt.accept_candidate",
    "opt.propose_next",
    "opt.check_convergence",
    "opt.select_optimizer",
    "opt.explain_recommendation",
    "opt.write_report",
    "opt.design_study_summary",
    "opt.topology_to_sizing",
})

EXPERIMENTAL_TOOLS_HINT = (
    "Experimental tools (design-study candidate loop, assembly IR, engineering "
    "templates, ai_preprocessing) are not listed; set "
    "AIENG_MCP_EXPERIMENTAL_TOOLS=1 to list them."
)


def experimental_tools_enabled() -> bool:
    """Return True when experimental tools should be listed."""
    return os.environ.get("AIENG_MCP_EXPERIMENTAL_TOOLS") == "1"


def is_experimental_mcp_tool(tool_name: str) -> bool:
    """Return True if ``tool_name`` is hidden unless experimental tools are on."""
    return tool_name in EXPERIMENTAL_MCP_TOOLS


def compact_surface_enabled() -> bool:
    """Return True when the compact tool surface should be exposed."""
    return os.environ.get("AIENG_MCP_COMPACT_SURFACE") == "1"


def is_essential_mcp_tool(tool_name: str) -> bool:
    """Return True if ``tool_name`` belongs to the compact surface."""
    return tool_name in ESSENTIAL_MCP_TOOLS
