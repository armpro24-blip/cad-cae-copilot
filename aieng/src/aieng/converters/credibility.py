"""V&V-40-inspired credibility tiering — ONE classifier for every advisory/result output.

ASME V&V-40 / NAFEMS principle: *model credibility must be commensurate with the
risk of the decision it informs.* The workbench already carries real honesty
signals (`solver_executed`, `is_solver_evidence`, `contact_physics_modeled`,
`bolt_preload_modeled`, `production_ready`, `uncertainty_std`) but they were
scattered and inconsistent across modules. This module consolidates them behind
a single, ordered credibility classification that every result-bearing output
can stamp, so the user and downstream agents read one legible tier instead of
re-deriving trust from a grab-bag of booleans.

Pure and dependency-free so both the `aieng` core converters and the
`aieng-ui` backend can import it.
"""

from __future__ import annotations

from typing import Any

# Ordered low → high credibility. Rank is ``index + 1``; a result that claims a
# tier its honesty flags do not support is downgraded to ``unverified`` (rank 0).
CREDIBILITY_TIERS: tuple[str, ...] = (
    "critique_finding",
    "surrogate_prediction",
    "proxy_assembly_result",
    "executed_solver_result",
)

_TIER_META: dict[str, dict[str, Any]] = {
    "critique_finding": {
        "rank": 1,
        "label": "Critique finding",
        "evidence_basis": (
            "deterministic geometric / manufacturability heuristic; no physics simulated"
        ),
    },
    "surrogate_prediction": {
        "rank": 2,
        "label": "Surrogate prediction",
        "evidence_basis": (
            "data-driven surrogate estimate with an uncertainty band; not solver evidence"
        ),
    },
    "proxy_assembly_result": {
        "rank": 3,
        "label": "Proxy-assembly result",
        "evidence_basis": (
            "simplified proxy model; contact physics and bolt preload not modeled"
        ),
    },
    "executed_solver_result": {
        "rank": 4,
        "label": "Executed-solver result",
        "evidence_basis": "result from an executed FEA solver run",
    },
}

_UNVERIFIED: dict[str, Any] = {
    "rank": 0,
    "label": "Unverified",
    "evidence_basis": "no executed evidence; setup or draft only",
}

# Producer-supplied ``evidence_kind`` aliases → canonical tier.
_KIND_TO_TIER: dict[str, str] = {
    "critique": "critique_finding",
    "critique_finding": "critique_finding",
    "design_rule": "critique_finding",
    "geometry": "critique_finding",
    "surrogate": "surrogate_prediction",
    "surrogate_prediction": "surrogate_prediction",
    "proxy_assembly": "proxy_assembly_result",
    "proxy_assembly_result": "proxy_assembly_result",
    "assembly_proxy": "proxy_assembly_result",
    "solver": "executed_solver_result",
    "executed_solver": "executed_solver_result",
    "executed_solver_result": "executed_solver_result",
}


def credibility_rank(tier: str) -> int:
    """Rank of a tier (higher = more credible). Unknown / unverified → 0."""
    meta = _TIER_META.get(tier)
    return int(meta["rank"]) if meta else int(_UNVERIFIED["rank"])


def unconverged_mesh_qualification(mesh_convergence: Any) -> str | None:
    """The qualification for a mesh-convergence study that did not converge.

    A `not_converged` study is a positive finding about the discretisation, but
    it QUALIFIES the claim rather than downgrading it (owner decision,
    2026-10-27): on the cold-agent bracket trial the study scattered by about
    6 % on stress and 3 % on displacement, and `unverified` would put that solve
    on the same rank as "no solver ran". It used to do neither — the tier read
    `executed_solver_result` with `qualifications: []` beside a study that had
    just said `not_converged`. A study of ANOTHER geometry revision says nothing
    about this one and is ignored; one that records no revision may apply and
    says so.
    """
    if not isinstance(mesh_convergence, dict):
        return None
    verdicts = mesh_convergence.get("verdicts")
    # Per metric, not only overall: the runner rolls a study with one
    # `not_converged` and one `indeterminate` metric up to `indeterminate`.
    metric_unconverged = bool(mesh_convergence.get("unconverged_metrics")) or (
        isinstance(verdicts, dict)
        and any("not_converged" in str(verdict) for verdict in verdicts.values())
    )
    if mesh_convergence.get("verdict") != "not_converged" and not metric_unconverged:
        return None
    applies = mesh_convergence.get("applies")
    if applies is False:
        return None
    detail = (
        "; ".join(f"{metric}: {verdict}" for metric, verdict in sorted(verdicts.items()))
        if isinstance(verdicts, dict) and verdicts
        else "not_converged"
    )
    scope = (
        "on this geometry"
        if applies is True
        else "that does not record which geometry revision it ran on"
    )
    return (
        f"a mesh-convergence study {scope} did NOT converge ({detail}): the value "
        "carries discretisation uncertainty the study could not bound. Treat it as "
        "an estimate, not a converged result; refine the mesh (smaller mesh sizes) "
        "and re-run cae.mesh_convergence before relying on it"
    )


def classify_credibility(
    evidence_kind: str,
    *,
    solver_executed: bool | None = None,
    is_solver_evidence: bool | None = None,
    contact_physics_modeled: bool | None = None,
    bolt_preload_modeled: bool | None = None,
    uncertainty_std: float | None = None,
    production_ready: bool | None = None,
    mesh_accuracy_band: str | None = None,
    mesh_accuracy_judged: bool | None = None,
    geometry_stale: bool | None = None,
    mesh_convergence: dict[str, Any] | None = None,
    large_deformation: dict[str, Any] | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Map an evidence kind + its honesty flags to ONE credibility tier.

    ``evidence_kind`` is what the producer believes it is — ``"critique"`` /
    ``"surrogate"`` / ``"proxy_assembly"`` / ``"solver"`` (aliases accepted).
    The honesty flags *downgrade* that claim when they contradict it: an
    ``evidence_kind="solver"`` output with ``solver_executed`` not ``True`` can
    never be an executed-solver result, so it falls to ``unverified``. This is
    the honesty invariant — the tier is never more credible than the evidence.

    ``mesh_accuracy_band`` extends that invariant past "did it run" to "could it
    have been right". A band of ``"unreliable"`` (too few elements across the
    thinnest section for the element order — see
    ``simulation_runner.assess_mesh_accuracy``) downgrades an executed solver
    result too: the solver ran, but on a mesh that under-predicts stress. Left
    unenforced this is exactly how a measured 48%-of-theory result came to be
    stamped ``executed_solver_result``.

    ``geometry_stale`` downgrades the same way, and for the same reason: a
    completed run whose deck was built for a geometry revision the package has
    since moved past reports the OLD model's numbers. That is a *positive*
    finding — the revision counter says the model changed.

    ``mesh_accuracy_judged=False`` deliberately does **not** downgrade. It says
    the package recorded that it could not judge this mesh at all (a hollow or
    highly non-convex body, where the bounding box is the outer envelope and not
    a wall — ``simulation_runner`` writes ``band: null`` with
    ``measured_on: "not_determined"``). Unknown is not the same fact as known-bad:
    ``unverified`` is rank 0, the same rank as "no solver ran", so downgrading an
    unjudged mesh would under-claim a real solve as hard as the original defect
    over-claimed a bad one. It is recorded as a **qualification** instead — the
    rank stands, and the stamp says what was not checked. Collapsing "nothing
    recorded" into "recorded, and it is bad" is precisely what the tri-state
    discipline elsewhere in this codebase exists to prevent.

    Returns a self-describing stamp::

        {tier, rank, label, evidence_basis, production_ready, tier_order,
         signals, [downgrade_reason], [qualifications], [notes]}

    Pure. ``production_ready`` is forced ``False`` unless explicitly ``True`` —
    the workbench never certifies production-readiness by default.
    """
    kind = (evidence_kind or "").strip().lower()
    base: str | None = _KIND_TO_TIER.get(kind)
    downgrade_reason: str | None = None

    if base == "executed_solver_result" and solver_executed is not True:
        base = None
        downgrade_reason = (
            "evidence_kind claims a solver result but solver_executed is not true"
        )
    elif base == "executed_solver_result" and geometry_stale is True:
        # The run completed, on a deck built for geometry the package has since
        # moved past. Its numbers describe the OLD model — the same wrong answer
        # the `stale_deck` refusal guards at run time, reached here for a result
        # that was already solved before the edit.
        base = None
        downgrade_reason = (
            "a solver ran, but its deck was built for a different geometry "
            "revision than the package is at now — these numbers describe the "
            "model before the edit; re-mesh, generate a new run's deck and "
            "solve again"
        )
    elif base == "executed_solver_result" and str(mesh_accuracy_band or "").lower() == "unreliable":
        # A solver DID run — but on a mesh that cannot resolve the result it was
        # asked for. Measured: linear tets with ~1.7 elements through the
        # thickness returned 48% of the analytical root stress, and the old code
        # still stamped that `executed_solver_result`. Running the solver is not
        # the same as earning the top tier, so the mesh verdict is enforced here
        # rather than left to prose in a report nobody diffs.
        base = None
        downgrade_reason = (
            "a solver ran, but the mesh accuracy band is 'unreliable' — the "
            "result is likely under-predicted (non-conservative); re-mesh "
            "(finer, or quadratic elements) before treating it as a result"
        )
    elif base == "surrogate_prediction" and is_solver_evidence is True:
        # Contradictory: a surrogate marked as solver evidence only earns the
        # solver tier if a solver actually ran; otherwise it stays a surrogate.
        base = (
            "executed_solver_result" if solver_executed is True else "surrogate_prediction"
        )

    if base is None:
        meta = _UNVERIFIED
        tier = "unverified"
    else:
        meta = _TIER_META[base]
        tier = base

    # Qualifications state what the tier does NOT rest on. They never move the
    # rank — see the docstring on `mesh_accuracy_judged`.
    qualifications: list[str] = []
    if tier == "executed_solver_result" and mesh_accuracy_judged is False:
        qualifications.append(
            "the mesh accuracy band is UNKNOWN, not good: the package records "
            "that it could not judge this mesh (a hollow or highly non-convex "
            "body has no wall its bounding box describes). The solver result "
            "stands, but nothing here says the mesh could resolve it — run "
            "cae.mesh_convergence before relying on the number"
        )
    if tier == "executed_solver_result":
        unconverged = unconverged_mesh_qualification(mesh_convergence)
        if unconverged:
            qualifications.append(unconverged)
        # Imported lazily: cae_result_summary imports this module.
        from ..cae_result_summary import large_deformation_qualification

        large = large_deformation_qualification(large_deformation)
        if large:
            qualifications.append(large)

    signals = {
        "evidence_kind": kind or None,
        "solver_executed": solver_executed,
        "is_solver_evidence": is_solver_evidence,
        "contact_physics_modeled": contact_physics_modeled,
        "bolt_preload_modeled": bolt_preload_modeled,
        "uncertainty_std": uncertainty_std,
        "mesh_accuracy_band": mesh_accuracy_band,
        "mesh_accuracy_judged": mesh_accuracy_judged,
        "geometry_stale": geometry_stale,
        "large_deformation": (
            large_deformation.get("large") if isinstance(large_deformation, dict) else None
        ),
        # Only a study that may describe THIS geometry is a signal about it.
        "mesh_convergence_verdict": (
            mesh_convergence.get("verdict")
            if isinstance(mesh_convergence, dict) and mesh_convergence.get("applies") is not False
            else None
        ),
        "mesh_convergence_applies": (
            mesh_convergence.get("applies")
            if isinstance(mesh_convergence, dict) and mesh_convergence.get("applies") is not False
            else None
        ),
    }
    signals = {k: v for k, v in signals.items() if v is not None}

    out: dict[str, Any] = {
        "tier": tier,
        "rank": int(meta["rank"]),
        "label": meta["label"],
        "evidence_basis": meta["evidence_basis"],
        "production_ready": production_ready is True,
        "tier_order": list(CREDIBILITY_TIERS),
        "signals": signals,
    }
    if downgrade_reason:
        out["downgrade_reason"] = downgrade_reason
    if qualifications:
        out["qualifications"] = qualifications
    if notes:
        out["notes"] = notes
    return out
