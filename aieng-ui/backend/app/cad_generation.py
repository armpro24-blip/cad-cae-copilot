"""build123d text-to-CAD backend for aieng-ui.

Implements TextToCadBackend (from aieng.modeling.text_to_cad).
Calls Claude to generate build123d Python code, executes it in a
subprocess to produce a STEP file and topology_map.json, applies
heuristics to build feature_graph.json, then writes all artifacts
into the project's .aieng package.
"""
from __future__ import annotations

import ast
import contextvars
import copy
import hashlib
import importlib.metadata as importlib_metadata
import importlib.util as importlib_util
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from aieng.replace_file import replace_file
from aieng.zip_copy import copy_member, read_raw, write_raw
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from filelock import FileLock

from .config import ensure_aieng_on_path
from .made_by import judge_edit, recall
from .part_constants import constants_by_part
from .snapshots import before_edit, record_undo
from . import warm_python
from .process_limits import MemoryCapExceeded, contain, memory_cap_message, run_limited

if TYPE_CHECKING:
    from .package_inspection import PackageReadCache

ensure_aieng_on_path()
from aieng.converters.critique_engine import (
    assess_modeling_fidelity as _assess_modeling_fidelity,
    critique_geometry,
    is_named_part_feature as _is_named_part_feature,
)
from aieng.package import (
    build_manifest as _build_aieng_manifest,
    upgrade_manifest as _upgrade_aieng_manifest,
)

LOGGER = logging.getLogger(__name__)


def _fidelity_brief(topology_map: dict[str, Any], feature_graph: dict[str, Any]) -> dict[str, Any] | None:
    """Compact modeling-fidelity verdict for build/edit responses, so an agent sees
    'crude' vs 'designed' immediately without a separate cad.design_review call.
    Best-effort: never breaks a build."""
    try:
        fid = _assess_modeling_fidelity(
            topology_map,
            feature_graph,
            model_kind=feature_graph.get("model_kind"),
        )
    except Exception:
        return None
    return {
        "level": fid.get("level"),
        "score": fid.get("score"),
        "findings": [f.get("rule") for f in (fid.get("findings") or [])][:4],
    }


def _editable_parameters_brief(feature_graph: dict[str, Any]) -> dict[str, Any] | None:
    """Compact editable-parameter count for build/edit responses.

    A model whose dimensions are literals has NO editable parameters, which
    silently dead-ends the two things a user asks for next: the fast
    ``cad.edit_parameter`` resize and ``opt.sizing_sweep`` optimization (both
    address a named constant). Surfacing the count at build time lets the agent
    self-correct immediately instead of discovering it one user request later.

    Same index as ``cad.list_editable_parameters`` (single source). Best-effort:
    never breaks a build.
    """
    try:
        from .agent_autopilot.parameter_binding import (
            build_parameter_index,
            summarize_parameter_index,
        )

        summary = summarize_parameter_index(build_parameter_index(feature_graph))
    except Exception:
        return None
    brief: dict[str, Any] = {
        "total": summary["total"],
        "by_scope": summary["by_scope"],
    }
    if not summary["total"]:
        brief["hint"] = (
            "No dimension is editable: cad.edit_parameter and opt.sizing_sweep "
            "cannot target this model. Declare dimensions as UPPER_SNAKE_CASE "
            "constants (e.g. WALL_THICKNESS = 3.0) and rebuild to unlock the "
            "fast-edit and sizing-optimization paths."
        )
    return brief


def _standard_fastener_plan_from_feature_graph(feature_graph: dict[str, Any] | None) -> dict[str, Any]:
    """Return advisory hole-to-fastener plans for design_review.

    This is intentionally read-only. It does not insert hardware, update BOM
    artifacts, or claim that a bolt exists in the CAD package.
    """
    if not isinstance(feature_graph, dict):
        return {
            "status": "unavailable",
            "reason": "feature_graph_missing",
            "advisory_only": True,
            "mutates_geometry": False,
            "plan_count": 0,
            "matched_count": 0,
        }

    features = feature_graph.get("features")
    if not isinstance(features, list):
        return {
            "status": "unavailable",
            "reason": "feature_graph_has_no_features",
            "advisory_only": True,
            "mutates_geometry": False,
            "plan_count": 0,
            "matched_count": 0,
        }

    try:
        from aieng.standards import plan_fasteners_for_features

        raw_plans = plan_fasteners_for_features(features)
    except Exception as exc:  # noqa: BLE001 - advisory evidence must not break review
        return {
            "status": "unavailable",
            "reason": "planner_failed",
            "message": f"{exc}",
            "advisory_only": True,
            "mutates_geometry": False,
            "plan_count": 0,
            "matched_count": 0,
        }

    plans: list[dict[str, Any]] = []
    for plan in raw_plans[:20]:
        entry = {
            "feature_id": plan.get("feature_id"),
            "feature_type": plan.get("feature_type"),
            "status": plan.get("status"),
            "mode": plan.get("mode"),
            "reasons": list(plan.get("reasons") or []),
        }
        if isinstance(plan.get("fastener_spec"), dict):
            entry["fastener_spec"] = dict(plan["fastener_spec"])
        if isinstance(plan.get("candidates"), list):
            entry["candidates"] = list(plan["candidates"])
        if isinstance(plan.get("observed"), dict):
            entry["observed"] = dict(plan["observed"])
        plans.append(entry)

    matched_count = sum(1 for plan in raw_plans if plan.get("status") == "matched")
    return {
        "status": "ok",
        "advisory_only": True,
        "mutates_geometry": False,
        "plan_count": len(raw_plans),
        "matched_count": matched_count,
        "omitted_count": max(0, len(raw_plans) - len(plans)),
        "plans": plans,
        "next_action": (
            "Review matched hole features and, if desired, call the approval-gated "
            "cad.insert_fasteners flow; this plan does not insert hardware or update BOM."
        ),
    }


def _compact_standard_fastener_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": plan.get("status"),
        "reason": plan.get("reason"),
        "advisory_only": True,
        "mutates_geometry": False,
        "plan_count": int(plan.get("plan_count") or 0),
        "matched_count": int(plan.get("matched_count") or 0),
    }


# ── AGENTS.md resolution (single source of truth for build123d capabilities) ──

def _resolve_agents_md_path() -> Path | None:
    """Find AGENTS.md in the workspace or backend root."""
    backend_root = Path(__file__).resolve().parents[1]  # aieng-ui/backend
    workspace_root = backend_root.parents[1]  # workspace root
    candidates = [
        workspace_root / "AGENTS.md",
        backend_root / "AGENTS.md",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def _load_agents_md() -> str | None:
    """Read AGENTS.md content, or None if not found / unreadable."""
    path = _resolve_agents_md_path()
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return None


# ── CAD execution resource limits (#182) ────────────────────────────────────────
# User/agent-supplied build123d code already runs in a separate subprocess, so it
# gets process isolation and a parent-side wall-clock timeout. On POSIX we
# additionally cap address space, CPU time, and output file size via
# ``resource.setrlimit`` inside the child, so a runaway or hostile script cannot
# exhaust host memory/CPU or fill the disk. On Linux all three are OS-enforced;
# macOS can reject the address-space cap (the child then runs without it, as the
# preamble ignores the error), so there the memory cap is best-effort. On platforms without the ``resource`` module (Windows) they are a
# no-op and the wall-clock timeout remains the only guard. This is NOT a full
# untrusted-code sandbox — see docs/cad_execution_boundary.md for the honest
# boundary, threat model, and non-goals.

# Generous defaults: large enough for real OCP/build123d models, small enough to
# protect a shared host. Operators tune via the AIENG_CAD_MAX_* env vars; set any
# to 0 (or a negative value) to disable that particular cap.
_CAD_DEFAULT_MAX_MEMORY_MB = 4096
_CAD_DEFAULT_MAX_FILE_MB = 512
# Headroom added to the wall-clock timeout for the default CPU cap, so the
# wall-clock timeout (which also catches sleeps / blocking IO) normally fires
# first and the CPU cap is a hard backstop for pure-CPU spins.
_CAD_CPU_HEADROOM_S = 30


@dataclass(frozen=True)
class CadResourceLimits:
    """OS-enforced resource caps applied inside the CAD execution subprocess.

    A value of ``0`` means "do not set this limit" (leave it at the inherited /
    unlimited value).
    """

    max_memory_mb: int
    max_cpu_seconds: int
    max_file_mb: int


def _cad_env_limit(name: str, default: int) -> int:
    """Read a positive integer limit from the environment.

    Returns ``default`` when unset or unparseable; returns ``0`` (disabled) when
    the operator explicitly sets a value <= 0.
    """
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else 0


def _resource_limits_from_env(timeout: int) -> CadResourceLimits:
    """Resolve the resource caps for one CAD execution from env + the timeout."""
    default_cpu = max(1, int(timeout)) + _CAD_CPU_HEADROOM_S
    return CadResourceLimits(
        max_memory_mb=_cad_env_limit("AIENG_CAD_MAX_MEMORY_MB", _CAD_DEFAULT_MAX_MEMORY_MB),
        max_cpu_seconds=_cad_env_limit("AIENG_CAD_MAX_CPU_SECONDS", default_cpu),
        max_file_mb=_cad_env_limit("AIENG_CAD_MAX_FILE_MB", _CAD_DEFAULT_MAX_FILE_MB),
    )


def _build_resource_limit_preamble(limits: CadResourceLimits) -> str:
    """Python source prepended to the runner so the child caps its own resources.

    Runs before any heavy import (build123d / OCP) so the caps apply to the whole
    process. Degrades to a silent no-op where ``resource`` or a given RLIMIT is
    unavailable (Windows, restricted platforms).
    """
    return (
        "# --- aieng resource limits (auto-injected, see docs/cad_execution_boundary.md) ---\n"
        "try:\n"
        "    import resource as _aieng_resource\n"
        "except Exception:\n"
        "    _aieng_resource = None\n"
        "if _aieng_resource is not None:\n"
        "    def _aieng_set_limit(_res, _soft):\n"
        "        try:\n"
        "            _hard = _aieng_resource.getrlimit(_res)[1]\n"
        "            if _hard != _aieng_resource.RLIM_INFINITY and _soft > _hard:\n"
        "                _soft = _hard\n"
        "            _aieng_resource.setrlimit(_res, (_soft, _hard))\n"
        "        except Exception:\n"
        "            pass\n"
        f"    _aieng_mem_mb = {int(limits.max_memory_mb)}\n"
        f"    _aieng_cpu_s = {int(limits.max_cpu_seconds)}\n"
        f"    _aieng_file_mb = {int(limits.max_file_mb)}\n"
        "    if _aieng_mem_mb > 0 and hasattr(_aieng_resource, 'RLIMIT_AS'):\n"
        "        _aieng_set_limit(_aieng_resource.RLIMIT_AS, _aieng_mem_mb * 1024 * 1024)\n"
        "    if _aieng_cpu_s > 0 and hasattr(_aieng_resource, 'RLIMIT_CPU'):\n"
        "        _aieng_set_limit(_aieng_resource.RLIMIT_CPU, _aieng_cpu_s)\n"
        "    if _aieng_file_mb > 0 and hasattr(_aieng_resource, 'RLIMIT_FSIZE'):\n"
        "        _aieng_set_limit(_aieng_resource.RLIMIT_FSIZE, _aieng_file_mb * 1024 * 1024)\n"
        "# --- end aieng resource limits ---\n"
    )


# ── build123d runner template ──────────────────────────────────────────────────
# Placeholder __AIENG_GENERATED_CODE__ is replaced (not .format()-substituted)
# so all { } inside this string are literal Python syntax.

_RUNNER_PREFIX = """\
import sys
import json
import re
from pathlib import Path
import build123d as _aieng_build123d
from build123d import *

# Compatibility shim for agent-authored code. In build123d, `Compound([a, b])`
# can create a compound whose `.children` are empty, losing `.label` names that
# downstream MCP tools rely on. Prefer `Compound(children=[...])`, but preserve
# labels for the common positional-list form too. Patch the module before the
# generated code runs so a later `from build123d import *` in that code imports
# the shim as well.
_AIENG_ORIGINAL_COMPOUND = Compound

# build123d writes part names byte by byte, so the "ä" of "Träger" reached the STEP
# file, and other CAD, as two wrong letters. The second argument reads UTF-8.
import build123d.exporters3d as _aieng_exporters
_aieng_extended_string = _aieng_exporters.TCollection_ExtendedString
_aieng_exporters.TCollection_ExtendedString = lambda text: _aieng_extended_string(text, True)


class Compound(_AIENG_ORIGINAL_COMPOUND):
    def __new__(cls, *args, **kwargs):
        if "children" not in kwargs and len(args) == 1:
            candidate = args[0]
            if isinstance(candidate, (list, tuple)) or type(candidate).__name__ == "ShapeList":
                return _AIENG_ORIGINAL_COMPOUND(children=list(candidate), **kwargs)
        return _AIENG_ORIGINAL_COMPOUND(*args, **kwargs)


# build123d 0.10 keeps `topo_parent` when a body is cut or moved, so `fillet(edge)`
# then works on the body as it was before: the cut vanished, or no radius fitted.
# Forget a parent that no longer holds the body before listing its faces and edges.
_AIENG_SHAPE_LIST = _aieng_build123d.Shape.get_shape_list


def _aieng_shape_list(shape, entity_type):
    parent = shape.topo_parent
    if parent is not None and shape.wrapped is not None and shape._dim == 3:
        if not any(held.IsSame(shape.wrapped) for held in parent.entities(shape.shape_type)):
            shape.topo_parent = None
    return _AIENG_SHAPE_LIST(shape, entity_type)


_aieng_build123d.Shape.get_shape_list = staticmethod(_aieng_shape_list)


_aieng_build123d.Compound = Compound


# ── bd_warehouse standard parts (ISO/DIN/ANSI fasteners, bearings, gears, …) ──
# Pre-bind the standard-parts modules so agent code can produce spec-compliant
# parts — e.g. ``fastener.SocketHeadCapScrew("M6-1", length=10)`` — instead of
# approximating with primitives, and so the geometry is semantically a screw/
# bearing/gear rather than an anonymous cylinder. Guarded per-module: a missing
# or broken submodule is skipped and never breaks a build. Agent code may also
# ``from bd_warehouse.fastener import SocketHeadCapScrew`` (the package is installed).
import importlib as _aieng_importlib
for _aieng_bdw_mod in ("fastener", "bearing", "gear", "thread", "pipe", "flange", "sprocket"):
    try:
        globals()[_aieng_bdw_mod] = _aieng_importlib.import_module("bd_warehouse." + _aieng_bdw_mod)
    except Exception:
        pass


def _aieng_designation_from_text(text):
    if not text:
        return None
    match = re.search(r"\\bM\\d+(?:[-xX]\\d+(?:\\.\\d+)?)?\\b", str(text))
    return match.group(0) if match else None


def _aieng_standard_part_canonical(module, class_name, label):
    class_text = str(class_name or "").lower()
    for needle, canonical in (
        ("washer", "washer"),
        ("nut", "nut"),
        ("screw", "screw"),
        ("bolt", "bolt"),
        ("bearing", "bearing"),
        ("gear", "gear"),
        ("thread", "thread"),
    ):
        if needle in class_text:
            return canonical
    text = f"{module} {class_name} {label}".lower()
    if "washer" in text:
        return "washer"
    if "nut" in text:
        return "nut"
    if "bolt" in text:
        return "bolt"
    if "screw" in text:
        return "screw"
    if ".fastener" in module or "fastener" in text:
        return "fastener"
    if ".bearing" in module or "bearing" in text:
        return "bearing"
    if ".gear" in module or "gear" in text:
        return "gear"
    if ".thread" in module or "thread" in text:
        return "thread"
    if ".flange" in module or "flange" in text:
        return "flange"
    return "unknown_standard_part"


def _aieng_standard_part_metadata(part, name):
    module = str(getattr(type(part), "__module__", "") or "")
    if not module.startswith("bd_warehouse."):
        return None
    class_name = str(getattr(type(part), "__name__", "") or "")
    object_label = str(getattr(part, "label", "") or "")
    label = object_label or str(name or "")
    designation = None
    for attr in (
        "screw_size", "thread_size", "bearing_size", "gear_size",
        "part_number", "size", "nominal_size", "fastener_type",
    ):
        try:
            value = getattr(part, attr)
        except Exception:
            continue
        if value not in (None, ""):
            designation = str(value)
            break
    if designation is None:
        designation = _aieng_designation_from_text(label)
    metadata = {
        "standard_part": True,
        "source_library": "bd_warehouse",
        "source_module": module,
        "source_class": class_name,
        "canonical_type": _aieng_standard_part_canonical(module, class_name, label),
        "object_label": object_label or None,
        "original_label": object_label or str(name or "") or None,
        "designation": designation,
        "detection_method": "bd_warehouse_type",
        "confidence": "high",
    }
    return {k: v for k, v in metadata.items() if v not in (None, "")}


# ── aieng high-level modelling helpers ──────────────────────────────────────
# Injected into the runner namespace so agent-authored code can produce smooth,
# designed forms with one call instead of stacking primitives. Each helper wraps
# the error-prone build123d boilerplate (BuildSketch/Plane/loft/sweep) that LLMs
# routinely get wrong, so the result is both more organic AND more reliable.
# Validated against build123d 0.10.0.

def _aieng_finish(part, label=None, color=None):
    if label is not None:
        part.label = label
    if color is not None:
        if isinstance(color, Color):
            part.color = color
        elif isinstance(color, (list, tuple)) and len(color) >= 3:
            part.color = Color(float(color[0]), float(color[1]), float(color[2]))
    return part


# Every place a helper builds something other than what was literally asked
# for (a clamped radius, a skipped fillet, a degraded blend) is recorded here
# and returned to the caller as ``helper_adjustments`` -- a substitute that is
# not reported is indistinguishable from the requested geometry.
_AIENG_HELPER_ADJUSTMENTS = []


def _aieng_adjusted(helper, label, parameter, requested, applied, reason):
    _AIENG_HELPER_ADJUSTMENTS.append({
        "helper": helper,
        "label": label,
        "parameter": parameter,
        "requested": requested,
        "applied": applied,
        "reason": reason,
    })


# An agent asked for letters 8 mm high, wrote font_size=8, got 5.8 mm and reported 8.
_aieng_text_init = Text.__init__


def _aieng_text(self, *args, **kwargs):
    _aieng_text_init(self, *args, **kwargs)
    try:
        size = float(self.font_size)
        high = Compound.make_text("H", size).bounding_box().size.Y
        if all(note["helper"] != "Text" or note["requested"] != size for note in _AIENG_HELPER_ADJUSTMENTS):
            _aieng_adjusted("Text", str(getattr(self, "txt", "")), "font_size", size, round(high, 2),
                            "font_size is not the letter height: these capitals are " + str(round(high, 2)) + " mm high. For capitals "
                            + str(round(size, 2)) + " mm high use font_size=" + str(round(size * size / high, 2)) + ".")
    except Exception:  # only a remark; the text itself is built
        pass


Text.__init__ = _aieng_text


def _aieng_require_positive(helper, **values):
    # Refuse a non-positive / non-finite dimension by NAME instead of letting
    # OCCT raise an anonymous Standard_ConstructionError -- or, worse, build a
    # zero-volume or inside-out solid that looks like a result.
    for _name, _value in values.items():
        try:
            _v = float(_value)
        except (TypeError, ValueError):
            raise ValueError(helper + ": " + _name + " must be a number, got " + repr(_value))
        if not (0.0 < _v < float("inf")):
            raise ValueError(helper + ": " + _name + " must be > 0, got " + repr(_value))


def _aieng_require_non_negative(helper, **values):
    for _name, _value in values.items():
        try:
            _v = float(_value)
        except (TypeError, ValueError):
            raise ValueError(helper + ": " + _name + " must be a number, got " + repr(_value))
        if not (0.0 <= _v < float("inf")):
            raise ValueError(helper + ": " + _name + " must be >= 0, got " + repr(_value))


def lofted_stack(sections, label=None, color=None, ruled=False):
    \"\"\"Loft a smooth solid through cross-sections stacked along Z.

    Each section is a tuple, read by length:
      (z, radius)            -> circle
      (z, width, depth)      -> rounded rectangle (auto corner = 20% of min side)
      (z, width, depth, r)   -> rounded rectangle with corner radius r (r=0 -> sharp)
    Sections must be ordered by increasing z. Use for torsos, vehicle cabs,
    fuselages, helmet crowns -- anything tapered. Replaces stacked boxes.
    \"\"\"
    secs = list(sections)
    if len(secs) < 2:
        raise ValueError("lofted_stack needs >= 2 sections")
    zs = [float(sec[0]) for sec in secs]
    if any(z1 <= z0 for z0, z1 in zip(zs, zs[1:])):
        raise ValueError("lofted_stack: section z values must be strictly increasing, got " + repr(zs))
    for i, sec in enumerate(secs):
        if len(sec) == 2:
            _aieng_require_positive("lofted_stack", **{"section[%d] radius" % i: sec[1]})
        else:
            _aieng_require_positive("lofted_stack", **{
                "section[%d] width" % i: sec[1], "section[%d] depth" % i: sec[2]})
            if len(sec) > 3:
                _aieng_require_non_negative("lofted_stack", **{"section[%d] corner_r" % i: sec[3]})
    with BuildPart() as _bp:
        for i, sec in enumerate(secs):
            z = float(sec[0])
            with BuildSketch(Plane.XY.offset(z)):
                if len(sec) == 2:
                    Circle(float(sec[1]))
                elif len(sec) == 3:
                    w, d = float(sec[1]), float(sec[2])
                    cr = min(w, d) * 0.2
                    RectangleRounded(w, d, max(0.01, min(cr, min(w, d) / 2 - 0.01)))
                else:
                    w, d, cr = float(sec[1]), float(sec[2]), float(sec[3])
                    if cr > 0:
                        cr_applied = min(cr, min(w, d) / 2 - 0.01)
                        if cr_applied < cr:
                            _aieng_adjusted("lofted_stack", label, "section[%d] corner_r" % i, cr,
                                            cr_applied, "corner radius must be < half the smaller side")
                        RectangleRounded(w, d, cr_applied)
                    else:
                        Rectangle(w, d)
        loft(ruled=ruled)
    return _aieng_finish(_bp.part, label, color)


def rounded_box(length, width, height, radius, label=None, color=None, edges="all"):
    \"\"\"A box with filleted edges -- the default block for *designed* enclosures
    and bodies instead of a hard-edged Box. ``edges`` is "all" or "vertical".
    \"\"\"
    _aieng_require_positive("rounded_box", length=length, width=width, height=height, radius=radius)
    limit = (min(length, width) if edges == "vertical" else min(length, width, height)) / 2 - 0.01
    r = max(0.01, min(float(radius), limit))
    if r != float(radius):
        _aieng_adjusted("rounded_box", label, "radius", float(radius), r,
                        "fillet radius must be < half the smallest filleted dimension")
    with BuildPart() as _bp:
        Box(length, width, height)
        try:
            if edges == "vertical":
                fillet(_bp.edges().filter_by(Axis.Z), radius=r)
            else:
                fillet(_bp.edges(), radius=r)
        except Exception:
            r_v = min(r, min(length, width) / 2 - 0.01)
            fillet(_bp.edges().filter_by(Axis.Z), radius=r_v)
            _aieng_adjusted("rounded_box", label, "edges", edges, "vertical",
                            "filleting every edge failed; only the vertical edges were rounded (r=%g)" % r_v)
    return _aieng_finish(_bp.part, label, color)


def capsule(radius, length, axis="Z", label=None, color=None):
    \"\"\"A cylinder with hemispherical caps -- limbs, arms, legs, rounded pins.
    ``length`` is the cylindrical span; total length = length + 2*radius.
    ``axis`` in {"X","Y","Z"}.
    \"\"\"
    _aieng_require_positive("capsule", radius=radius, length=length)
    part = Cylinder(radius, length) + Sphere(radius).moved(Location((0, 0, length / 2))) \\
        + Sphere(radius).moved(Location((0, 0, -length / 2)))
    if isinstance(part, (list, tuple)) or type(part).__name__ == "ShapeList":
        part = Compound(children=list(part))
    a = str(axis).upper()
    if a == "X":
        part = part.rotate(Axis.Y, 90)
    elif a == "Y":
        part = part.rotate(Axis.X, 90)
    return _aieng_finish(part, label, color)


def tapered_cylinder(bottom_radius, top_radius, height, axis="Z", label=None, color=None):
    \"\"\"A truncated cone (different top/bottom radii) -- necks, nozzles, legs.
    ``axis`` in {"X","Y","Z"}.
    \"\"\"
    _aieng_require_non_negative("tapered_cylinder", bottom_radius=bottom_radius, top_radius=top_radius)
    _aieng_require_positive("tapered_cylinder", height=height)
    if float(bottom_radius) == 0 and float(top_radius) == 0:
        raise ValueError("tapered_cylinder: bottom_radius and top_radius cannot both be 0")
    if float(bottom_radius) == float(top_radius):
        # OCCT refuses a cone with two identical radii; that shape is a cylinder.
        part = Cylinder(bottom_radius, height)
    else:
        part = Cone(bottom_radius, top_radius, height)
    a = str(axis).upper()
    if a == "X":
        part = part.rotate(Axis.Y, 90)
    elif a == "Y":
        part = part.rotate(Axis.X, 90)
    return _aieng_finish(part, label, color)


def swept_tube(path_points, radius, label=None, color=None):
    \"\"\"Sweep a circular profile of ``radius`` along a smooth spline through
    ``path_points`` (list of (x,y,z)). Pipes, handles, exhausts, cable runs.
    \"\"\"
    pts = [tuple(float(c) for c in p) for p in path_points]
    if len(pts) < 2:
        raise ValueError("swept_tube needs >= 2 path points")
    _aieng_require_positive("swept_tube", radius=radius)
    with BuildPart() as _bp:
        with BuildLine() as _ln:
            if len(pts) == 2:
                Line(pts[0], pts[1])
            else:
                Spline(*pts)
        with BuildSketch(Plane(origin=_ln.line @ 0, z_dir=_ln.line % 0)):
            Circle(float(radius))
        sweep()
    return _aieng_finish(_bp.part, label, color)


def revolved_profile(profile_points, label=None, color=None, degrees=360):
    \"\"\"Revolve a 2D profile around the Z axis. ``profile_points`` is a list of
    (r, z) with r>=0 (distance from the Z axis); auto-closed to the axis.
    Bottles, vases, bell housings, wheels -- anything axisymmetric.
    \"\"\"
    pts = [(float(r), float(z)) for r, z in profile_points]
    if len(pts) < 2:
        raise ValueError("revolved_profile needs >= 2 points")
    for i, (r, _z) in enumerate(pts):
        _aieng_require_non_negative("revolved_profile", **{"profile_points[%d] r" % i: r})
    if not (0.0 < float(degrees) <= 360.0):
        raise ValueError("revolved_profile: degrees must be in (0, 360], got " + repr(degrees))
    if pts[0][0] != 0:
        pts.insert(0, (0.0, pts[0][1]))
    if pts[-1][0] != 0:
        pts.append((0.0, pts[-1][1]))
    with BuildPart() as _bp:
        with BuildSketch(Plane.XZ):
            with BuildLine():
                Polyline(*pts, close=True)
            make_face()
        revolve(axis=Axis.Z, revolution_arc=float(degrees))
    return _aieng_finish(_bp.part, label, color)


def organic_blend(solids, radius, label=None, color=None):
    \"\"\"Fuse solids and fillet the resulting edges so the join reads as one
    smooth body instead of glued primitives. Falls back to smaller radii (then
    no fillet) if the requested radius is geometrically infeasible; any such
    fallback is reported in the response's ``helper_adjustments``.
    \"\"\"
    items = list(solids)
    if not items:
        raise ValueError("organic_blend needs >= 1 solid")
    _aieng_require_positive("organic_blend", radius=radius)
    fused = items[0]
    for s in items[1:]:
        fused = fused + s
    if isinstance(fused, (list, tuple)) or type(fused).__name__ == "ShapeList":
        fused = Compound(children=list(fused))
    applied = None
    for rr in (float(radius), float(radius) * 0.5, float(radius) * 0.25):
        try:
            fused = fillet(fused.edges(), radius=rr)
            applied = rr
            break
        except Exception:
            continue
    if applied != float(radius):
        _aieng_adjusted(
            "organic_blend", label, "radius", float(radius), applied,
            "requested blend radius was geometrically infeasible; "
            + ("fell back to a smaller radius" if applied else "the join was left UNFILLETED"),
        )
    return _aieng_finish(fused, label, color)


# ── domain primitives (common engineering / vehicle shapes) ──────────────────
# Higher-level than the generic helpers above: one call for a shape that would
# otherwise take a fragile hand-rolled sketch. Same _aieng_finish(label, color)
# contract; each returns a labelled, colourable Part.

def naca_airfoil(chord, thickness, span=None, label=None, color=None):
    \"\"\"A symmetric NACA-4-digit airfoil section extruded into a 3D wing solid.

    ``chord`` = chord length (mm) along +X (leading edge at X=0), ``thickness``
    = max thickness (mm, symmetric about Z=0), ``span`` = extrusion length along
    +Y from Y=0 (default = chord). Wings, fins, blades, struts.

    Profile: the NACA 4-digit half-thickness equation (Abbott & von Doenhoff,
    *Theory of Wing Sections*, 1959) with the standard open-trailing-edge
    coefficient -0.1015, so the trailing edge is a short flat of height
    0.021 * thickness (also kinder to a mesher than a knife edge). Upper and
    lower surfaces are each one spline through 61 cosine-spaced ordinates
    (dense at the leading edge; see NASA TM-4741, Ladson et al. 1996, for the
    same equation). For a tapered/swept wing, build two and ``loft`` them.
    \"\"\"
    import math as _m
    _aieng_require_positive("naca_airfoil", chord=chord, thickness=thickness)
    if span is not None:
        _aieng_require_positive("naca_airfoil", span=span)
    c = float(chord)
    if float(thickness) >= c:
        raise ValueError("naca_airfoil: thickness must be < chord, got thickness="
                         + repr(thickness) + " chord=" + repr(chord))
    tf = float(thickness) / c
    sp = float(span) if span is not None else c
    n = 60
    # Cosine spacing clusters ordinates at the leading edge, where the sqrt
    # term makes curvature unbounded; uniform spacing chopped the nose off.
    xs = [0.5 * (1.0 - _m.cos(_m.pi * i / n)) for i in range(n + 1)]

    def _yt(x):
        return 5 * tf * c * (
            0.2969 * x ** 0.5 - 0.1260 * x - 0.3516 * x ** 2
            + 0.2843 * x ** 3 - 0.1015 * x ** 4
        )

    upper = [(x * c, _yt(x)) for x in xs]
    lower = [(x * c, -_yt(x)) for x in xs]
    # One spline per surface, LE -> TE, closed by the trailing-edge flat. With
    # cosine spacing the two natural end tangents at the nose meet within ~1
    # degree of vertical. Deliberately NOT a single spline around the nose:
    # that builds the same shape but OCCT's default mass-property integration
    # then under-reports its volume by ~9% (measured), and topology volumes
    # feed regression_diff and the BOM.
    with BuildPart() as _bp:
        with BuildSketch(Plane.XZ):
            with BuildLine():
                Spline(*upper)
                Line(upper[-1], lower[-1])
                Spline(*reversed(lower))
            make_face()
        extrude(amount=sp)
    # Plane.XZ's normal is -Y; shift so the span runs +Y from 0 as documented.
    part = _bp.part.moved(Location((0, sp, 0)))
    return _aieng_finish(part, label, color)


def fuselage_profile(length, max_diameter, nose_frac=0.2, tail_frac=0.3, label=None, color=None):
    \"\"\"A revolved fuselage: rounded nose, constant mid-body, tapered tail.

    ``length`` axial span (mm) along Z, ``max_diameter`` the max body diameter;
    ``nose_frac`` / ``tail_frac`` are the fractions of length spent on the nose
    and tail tapers. Aircraft/rocket bodies, pods, bottles.
    \"\"\"
    _aieng_require_positive("fuselage_profile", length=length, max_diameter=max_diameter)
    _aieng_require_non_negative("fuselage_profile", nose_frac=nose_frac, tail_frac=tail_frac)
    if float(nose_frac) + float(tail_frac) > 1.0:
        raise ValueError("fuselage_profile: nose_frac + tail_frac must be <= 1, got "
                         + repr(float(nose_frac) + float(tail_frac)))
    L = float(length)
    R = float(max_diameter) / 2.0
    nose = float(nose_frac) * L
    tail = float(tail_frac) * L
    pts = []
    ns = 6
    for i in range(ns + 1):
        f = i / ns
        pts.append((R * (f ** 0.5), f * nose))
    pts.append((R, max(nose, L - tail)))
    ts = 6
    for i in range(1, ts + 1):
        f = i / ts
        pts.append((R * (1 - f), (L - tail) + f * tail))
    return revolved_profile(pts, label=label, color=color)


def wheel(rim_radius, tire_radius, width, label=None, color=None):
    \"\"\"A wheel disc (axis along Z) with a central axle bore.

    Outer radius = ``rim_radius`` + ``tire_radius``; ``width`` is the axial
    thickness. The bore is 30% of ``rim_radius``. Vehicle wheels, pulleys,
    rollers, gear blanks.
    \"\"\"
    _aieng_require_positive("wheel", rim_radius=rim_radius, width=width)
    _aieng_require_non_negative("wheel", tire_radius=tire_radius)
    rr = float(rim_radius)
    outer = rr + float(tire_radius)
    bore = max(0.001, rr * 0.3)
    with BuildPart() as _bp:
        Cylinder(outer, float(width))
        Cylinder(bore, float(width), mode=Mode.SUBTRACT)
    return _aieng_finish(_bp.part, label, color)


def ribbed_plate(length, width, thickness, rib_count=2, rib_height=None, label=None, color=None):
    \"\"\"A flat plate with parallel stiffening ribs on top, running along length.

    ``rib_count`` evenly-spaced ribs across the width; ``rib_height`` defaults to
    3x ``thickness``; rib thickness is ~0.8x plate ``thickness``. Brackets, base
    plates, structural panels. The plate bottom sits at Z=0.
    \"\"\"
    _aieng_require_positive("ribbed_plate", length=length, width=width, thickness=thickness)
    if rib_height is not None:
        _aieng_require_positive("ribbed_plate", rib_height=rib_height)
    if int(rib_count) < 1:
        raise ValueError("ribbed_plate: rib_count must be >= 1, got " + repr(rib_count))
    L = float(length)
    W = float(width)
    t = float(thickness)
    n = int(rib_count)
    rh = float(rib_height) if rib_height is not None else t * 3.0
    rt = max(1.0, t * 0.8)
    ys = [(-W / 2 + W * (i + 0.5) / n) for i in range(n)]
    with BuildPart() as _bp:
        Box(L, W, t, align=(Align.CENTER, Align.CENTER, Align.MIN))
        with Locations(*[(0, y, t) for y in ys]):
            Box(L, rt, rh, align=(Align.CENTER, Align.CENTER, Align.MIN))
    return _aieng_finish(_bp.part, label, color)


# ── mechanical / engineering helper family ───────────────────────────────────
# Common manufacturable primitives the engineering audience reaches for, in the
# same _aieng_finish(label, color) contract. Template-driven generation is the
# most reliable execution pattern (fewer LLM build failures) — these wrap the
# boilerplate for hollow sections, hex stock, chamfered enclosures, and L-brackets.

def tube(outer_radius, inner_radius, length, axis="Z", label=None, color=None):
    \"\"\"A hollow cylinder (pipe / bushing / sleeve / standoff). ``axis`` in
    {"X","Y","Z"}; the bore runs the full ``length``. inner_radius must be < outer_radius.\"\"\"
    _aieng_require_positive("tube", outer_radius=outer_radius, inner_radius=inner_radius, length=length)
    outer = float(outer_radius)
    inner = float(inner_radius)
    if inner >= outer:
        raise ValueError("tube needs 0 < inner_radius < outer_radius, got inner_radius="
                         + repr(inner_radius) + " outer_radius=" + repr(outer_radius))
    with BuildPart() as _bp:
        Cylinder(outer, float(length))
        Cylinder(inner, float(length), mode=Mode.SUBTRACT)
    part = _bp.part
    a = str(axis).upper()
    if a == "X":
        part = part.rotate(Axis.Y, 90)
    elif a == "Y":
        part = part.rotate(Axis.X, 90)
    return _aieng_finish(part, label, color)


def hex_prism(across_flats, height, axis="Z", label=None, color=None):
    \"\"\"A hexagonal prism (nut blank, hex standoff, hex stock). ``across_flats`` is
    the wrench size (distance between opposite flats); ``axis`` in {"X","Y","Z"}.\"\"\"
    _aieng_require_positive("hex_prism", across_flats=across_flats, height=height)
    af = float(across_flats)
    with BuildPart() as _bp:
        with BuildSketch():
            RegularPolygon(af / 2.0, 6, major_radius=False)
        extrude(amount=float(height))
    part = _bp.part
    a = str(axis).upper()
    if a == "X":
        part = part.rotate(Axis.Y, 90)
    elif a == "Y":
        part = part.rotate(Axis.X, 90)
    return _aieng_finish(part, label, color)


def spur_gear(module, teeth, width, bore=0, key_width=0, key_depth=0, pressure_angle=20, shift=0, label=None, color=None):
    \"\"\"An involute spur gear on Z, bottom at Z=0, with a tooth on +X: tip radius module * (teeth / 2 + 1),
    root module * (teeth / 2 - 1.25), no backlash. ``key_depth`` is the keyway in the hub (DIN 6885 t2), on +X.

    Two gears mesh at module * (teeth_1 + teeth_2) / 2 along X; turn the second one by 180 / teeth_2 degrees if
    its number of teeth is even. ``shift`` is the profile shift factor x. Below the base circle the flank is radial.\"\"\"
    import math as _m
    _aieng_require_positive("spur_gear", module=module, width=width, pressure_angle=pressure_angle)
    _aieng_require_non_negative("spur_gear", bore=bore, key_width=key_width, key_depth=key_depth)
    if int(teeth) != teeth or teeth < 6:
        raise ValueError("spur_gear: teeth must be a whole number of 6 or more, got " + repr(teeth))
    if bool(key_width) != bool(key_depth) or key_width and not bore:
        raise ValueError("spur_gear: a keyway needs bore, key_width and key_depth")
    z, m, alpha = int(teeth), float(module), _m.radians(pressure_angle)
    pitch_r = m * z / 2
    base, tip, root = pitch_r * _m.cos(alpha), pitch_r + m * (1 + shift), pitch_r - m * (1.25 - shift)
    if max(_m.hypot(bore / 2 + key_depth, key_width / 2) if key_width else 0, bore / 2) >= root:
        raise ValueError("spur_gear: bore and keyway must stay inside the root radius of " + repr(round(root, 3)) + " mm")
    start = max(base, root)

    def _half(r):  # half the angle of a tooth at this radius
        a = _m.acos(min(1.0, base / r))
        return (_m.pi / 2 + 2 * shift * _m.tan(alpha)) / z + _m.tan(alpha) - alpha - _m.tan(a) + a

    def _at(r, angle):
        return Vector(r * _m.cos(angle), r * _m.sin(angle))

    if _half(tip) <= 0:
        raise ValueError("spur_gear: the teeth would end in a point; use less shift")
    low, high = (_m.sqrt(max((r / base) ** 2 - 1, 0)) for r in (start, tip))
    radii = [base * _m.sqrt(1 + (low + (high - low) * i / 6) ** 2) for i in range(7)]
    step, edges = 2 * _m.pi / z, []
    for mid in (i * step for i in range(z)):
        up = [_at(r, mid - _half(r)) for r in radii]
        down = [_at(r, mid + _half(r)) for r in reversed(radii)]
        foot = _half(start)
        if start - root > 1e-6:
            edges.append(Edge.make_line(_at(root, mid - foot), up[0]))
        edges += [Edge.make_spline(up), Edge.make_three_point_arc(up[-1], _at(tip, mid), down[0]), Edge.make_spline(down)]
        if start - root > 1e-6:
            edges.append(Edge.make_line(down[-1], _at(root, mid + foot)))
        edges.append(Edge.make_three_point_arc(_at(root, mid + foot), _at(root, mid + step / 2), _at(root, mid + step - foot)))
    part = extrude(Face(Wire(edges)), amount=float(width))
    through = (Align.MIN, Align.CENTER, Align.CENTER)
    if bore:
        part -= Cylinder(bore / 2, 3 * width)
    if key_width:
        part -= Box(bore / 2 + key_depth, key_width, 3 * width, align=through)
    return _aieng_finish(part, label, color)


def chamfered_box(length, width, height, chamfer_size, edges="all", label=None, color=None):
    \"\"\"A box with chamfered edges -- machined enclosures / housings with broken
    edges (the angular counterpart to ``rounded_box``). ``edges`` is "all" or
    "vertical". Degrades to vertical-only / smaller chamfer if the size is tight.
    (Parameter is ``chamfer_size`` so it does not shadow build123d's ``chamfer``.)\"\"\"
    _aieng_require_positive("chamfered_box", length=length, width=width, height=height,
                            chamfer_size=chamfer_size)
    limit = (min(length, width) if edges == "vertical" else min(length, width, height)) / 2 - 0.01
    c = max(0.01, min(float(chamfer_size), limit))
    if c != float(chamfer_size):
        _aieng_adjusted("chamfered_box", label, "chamfer_size", float(chamfer_size), c,
                        "chamfer must be < half the smallest chamfered dimension")
    with BuildPart() as _bp:
        Box(length, width, height)
        try:
            if edges == "vertical":
                chamfer(_bp.edges().filter_by(Axis.Z), length=c)
            else:
                chamfer(_bp.edges(), length=c)
        except Exception:
            c_v = min(c, min(length, width) / 2 - 0.01)
            chamfer(_bp.edges().filter_by(Axis.Z), length=c_v)
            _aieng_adjusted("chamfered_box", label, "edges", edges, "vertical",
                            "chamfering every edge failed; only the vertical edges were chamfered (c=%g)" % c_v)
    return _aieng_finish(_bp.part, label, color)


def l_bracket(length, width, height, thickness, fillet_radius=0, label=None, color=None):
    \"\"\"An L-shaped mounting bracket: a base plate (length x width x thickness, in
    +X) joined to a vertical wall (thickness x width x height, rising in +Z) at the
    X=0 edge. Optional ``fillet_radius`` rounds the interior corner; it is
    best-effort and skipped if geometrically infeasible. Base bottom sits at Z=0.\"\"\"
    _aieng_require_positive("l_bracket", length=length, width=width, height=height, thickness=thickness)
    _aieng_require_non_negative("l_bracket", fillet_radius=fillet_radius)
    L = float(length)
    W = float(width)
    H = float(height)
    t = float(thickness)
    if t >= L or t >= H:
        raise ValueError("l_bracket needs 0 < thickness < length and < height")
    with BuildPart() as _bp:
        Box(L, W, t, align=(Align.MIN, Align.CENTER, Align.MIN))
        Box(t, W, H, align=(Align.MIN, Align.CENTER, Align.MIN))
        r = float(fillet_radius)
        if r > 0:
            r_applied = min(r, t - 0.01, H - t - 0.01, L - t - 0.01)
            try:
                # The concave interior edge runs along Y at (x=t, z=t).
                inner = _bp.edges().filter_by(Axis.Y).group_by(Axis.Z)[1].sort_by(Axis.X)[1]
                fillet(inner, radius=r_applied)
                if r_applied != r:
                    _aieng_adjusted("l_bracket", label, "fillet_radius", r, r_applied,
                                    "interior fillet must be < thickness and < the free leg lengths")
            except Exception as _e:
                _aieng_adjusted("l_bracket", label, "fillet_radius", r, 0.0,
                                "interior fillet failed (" + type(_e).__name__ + "); corner left sharp")
    return _aieng_finish(_bp.part, label, color)


def housing(length, width, height, wall=3.0, fillet_radius=None, open_top=True,
            floor=True, label=None, color=None):
    \"\"\"A designed enclosure shell -- the counterpart to a raw ``Box - Box``.

    Outer box hollowed to ``wall``-thick walls with BROKEN (filleted) outer
    vertical edges, so it reads as a designed housing instead of a crude box.
    ``open_top`` leaves the top open (a removable cover mates there); ``floor``
    keeps a solid bottom. ``fillet_radius`` rounds the outer vertical edges
    (default ~min(2*wall, 12% of the smaller plan dimension)); the cavity's
    corners follow at ``fillet_radius - wall`` so the wall is ``wall`` thick
    everywhere, corners included. Bottom sits at Z=0.
    Use this for gearbox/pump bodies, electronics enclosures, valve bodies.\"\"\"
    _aieng_require_positive("housing", length=length, width=width, height=height, wall=wall)
    if fillet_radius is not None:
        _aieng_require_non_negative("housing", fillet_radius=fillet_radius)
    L, W, H = float(length), float(width), float(height)
    t = float(wall)
    if 2 * t >= min(L, W) or t >= H:
        raise ValueError("housing needs 0 < wall, 2*wall < length & width, and wall < height")
    fr_req = min(2.0 * t, min(L, W) * 0.12) if fillet_radius is None else float(fillet_radius)
    fr = max(0.0, min(fr_req, min(L, W) / 2.0 - t - 0.01))
    if fillet_radius is not None and fr != fr_req:
        _aieng_adjusted("housing", label, "fillet_radius", fr_req, fr,
                        "outer corner radius must leave room for the wall inside it")
    cz = t if floor else -1.0
    top = (H + 1.0) if open_top else (H - t)
    cavity_h = top - cz
    if cavity_h <= 0:
        raise ValueError("housing cavity has no height; reduce wall or increase height")
    with BuildPart() as _bp:
        Box(L, W, H, align=(Align.CENTER, Align.CENTER, Align.MIN))
        if fr > 0:
            try:
                fillet(_bp.edges().filter_by(Axis.Z), radius=fr)
            except Exception as _e:
                if fillet_radius is not None:
                    _aieng_adjusted("housing", label, "fillet_radius", fr_req, 0.0,
                                    "outer fillet failed (" + type(_e).__name__ + "); corners left sharp")
                fr = 0.0
        # The cavity's vertical corners are the outer corners offset inward by
        # the wall: radius fr - wall. A sharp cavity corner under a rounded outer
        # corner thins the wall there to fr - sqrt(2)*(fr - wall) (1.76 mm for
        # the default 3 mm wall) and leaves an internal corner no cutter can make.
        inner_r = fr - t
        with BuildSketch(Plane.XY.offset(cz)):
            if inner_r > 0.01:
                RectangleRounded(L - 2 * t, W - 2 * t, inner_r)
            else:
                Rectangle(L - 2 * t, W - 2 * t)
        extrude(amount=cavity_h, mode=Mode.SUBTRACT)
    return _aieng_finish(_bp.part, label, color)


def boss(diameter, height, hole_dia=0.0, axis="Z", label=None, color=None):
    \"\"\"A cylindrical boss with an optional concentric bore -- the engineering
    detail a raw box/housing is usually missing. Use it as a BEARING SEAT (place
    on a housing wall, bore = shaft/bearing OD), a screw/insert boss (bore = tap
    drill), or a standoff. Base sits at the origin along ``axis`` ("X"/"Y"/"Z").
    Union it onto a wall (or `organic_blend` it) so it reads as integral.\"\"\"
    _aieng_require_positive("boss", diameter=diameter, height=height)
    _aieng_require_non_negative("boss", hole_dia=hole_dia)
    d = float(diameter); h = float(height); hd = float(hole_dia)
    if hd >= d:
        raise ValueError("boss hole_dia must be < diameter")
    with BuildPart() as _bp:
        Cylinder(d / 2.0, h, align=(Align.CENTER, Align.CENTER, Align.MIN))
        if hd > 0:
            Cylinder(hd / 2.0, h * 3, align=(Align.CENTER, Align.CENTER, Align.CENTER), mode=Mode.SUBTRACT)
    part = _bp.part
    a = str(axis).upper()
    if a == "X":
        part = part.rotate(Axis.Y, 90)
    elif a == "Y":
        part = part.rotate(Axis.X, 90)
    return _aieng_finish(part, label, color)


def rib(length, height, thickness, fillet_radius=0.0, label=None, color=None):
    \"\"\"A triangular stiffening rib / gusset in the X-Z plane (thickness along Y,
    centred on Y): right angle at the origin, one leg ``length`` along +X, the
    other ``height`` along +Z. Place it where a wall meets a plate to stiffen the
    join. Optional ``fillet_radius`` breaks the through-thickness edges.\"\"\"
    _aieng_require_positive("rib", length=length, height=height, thickness=thickness)
    _aieng_require_non_negative("rib", fillet_radius=fillet_radius)
    L = float(length); H = float(height); t = float(thickness)
    with BuildPart() as _bp:
        with BuildSketch(Plane.XZ):
            with BuildLine():
                Polyline((0, 0), (L, 0), (0, H), close=True)
            make_face()
        extrude(amount=t / 2.0, both=True)
        r = float(fillet_radius)
        if r > 0:
            r_applied = min(r, t / 2.0 - 0.01)
            try:
                fillet(_bp.edges().filter_by(Axis.Y), radius=r_applied)
                if r_applied != r:
                    _aieng_adjusted("rib", label, "fillet_radius", r, r_applied,
                                    "corner fillet is capped below half the rib thickness")
            except Exception as _e:
                _aieng_adjusted("rib", label, "fillet_radius", r, 0.0,
                                "corner fillet failed (" + type(_e).__name__ + "); corners left sharp")
    return _aieng_finish(_bp.part, label, color)


def mounting_tab(length, width, thickness, hole_dia, fillet_radius=None, label=None, color=None):
    \"\"\"A flat mounting foot/tab: a plate (``length`` x ``width`` x ``thickness``,
    bottom at Z=0) with rounded outer corners and a central bolt hole
    (``hole_dia``). Place several around a housing base as mounting feet.
    ``fillet_radius`` defaults to ~25% of the smaller plan dimension.\"\"\"
    _aieng_require_positive("mounting_tab", length=length, width=width, thickness=thickness)
    _aieng_require_non_negative("mounting_tab", hole_dia=hole_dia)
    if fillet_radius is not None:
        _aieng_require_non_negative("mounting_tab", fillet_radius=fillet_radius)
    L = float(length); W = float(width); t = float(thickness); hd = float(hole_dia)
    if hd >= min(L, W):
        # Used to drop the hole silently: a tab with no bolt hole is not a tab.
        raise ValueError("mounting_tab: hole_dia must be < min(length, width), got hole_dia="
                         + repr(hole_dia) + " for a " + repr(L) + " x " + repr(W) + " tab")
    fr_req = min(L, W) * 0.25 if fillet_radius is None else float(fillet_radius)
    fr = max(0.0, min(fr_req, min(L, W) / 2.0 - 0.01))
    if fillet_radius is not None and fr != fr_req:
        _aieng_adjusted("mounting_tab", label, "fillet_radius", fr_req, fr,
                        "corner radius must be < half the smaller plan dimension")
    with BuildPart() as _bp:
        Box(L, W, t, align=(Align.CENTER, Align.CENTER, Align.MIN))
        if fr > 0:
            try:
                fillet(_bp.edges().filter_by(Axis.Z), radius=fr)
            except Exception as _e:
                _aieng_adjusted("mounting_tab", label, "fillet_radius", fr_req, 0.0,
                                "corner fillet failed (" + type(_e).__name__ + "); corners left sharp")
        if hd > 0:
            Cylinder(hd / 2.0, t * 3, align=(Align.CENTER, Align.CENTER, Align.CENTER), mode=Mode.SUBTRACT)
    return _aieng_finish(_bp.part, label, color)


# ── source-level positioning helpers ─────────────────────────────────────────
# Place a part RELATIVE to another instead of guessing raw Location(x, y, z) —
# the #1 cause of parts that look close but aren't actually mated. All are
# bounding-box based (robust, no face selection) and return the moved part; pair
# them with the cad.define_mate predicates (these ACHIEVE the relationship, the
# predicates VALIDATE it). Then re-`.label`/`.color` the result as usual.

def _aieng_center_of(obj):
    bb = obj.bounding_box()
    return ((bb.min.X + bb.max.X) / 2.0, (bb.min.Y + bb.max.Y) / 2.0, (bb.min.Z + bb.max.Z) / 2.0)


def centered_on(part, ref, axes="xyz", label=None, color=None):
    \"\"\"Move ``part`` so its bbox center coincides with ``ref``'s, on the chosen
    ``axes`` (subset of "xyz"). Default centers on all three.\"\"\"
    pc, rc = _aieng_center_of(part), _aieng_center_of(ref)
    ax = str(axes).lower()
    d = (rc[0] - pc[0] if "x" in ax else 0.0,
         rc[1] - pc[1] if "y" in ax else 0.0,
         rc[2] - pc[2] if "z" in ax else 0.0)
    return _aieng_finish(part.moved(Location(d)), label, color)


def offset_from(part, ref, dx=0.0, dy=0.0, dz=0.0, label=None, color=None):
    \"\"\"Place ``part``'s center at ``ref``'s center + (dx, dy, dz).\"\"\"
    pc, rc = _aieng_center_of(part), _aieng_center_of(ref)
    d = (rc[0] + float(dx) - pc[0], rc[1] + float(dy) - pc[1], rc[2] + float(dz) - pc[2])
    return _aieng_finish(part.moved(Location(d)), label, color)


def coaxial(part, ref, axis="Z", label=None, color=None):
    \"\"\"Align ``part`` coaxially with ``ref`` about ``axis`` ("X"/"Y"/"Z"): match the
    two CROSS-axis center coordinates to ref (keeps part's position along ``axis``).
    Use for shaft-in-bore / boss-on-hole; validate with a `concentric` mate.\"\"\"
    a = str(axis).upper()
    pc, rc = _aieng_center_of(part), _aieng_center_of(ref)
    d = (0.0 if a == "X" else rc[0] - pc[0],
         0.0 if a == "Y" else rc[1] - pc[1],
         0.0 if a == "Z" else rc[2] - pc[2])
    return _aieng_finish(part.moved(Location(d)), label, color)


def _aieng_seat(part, radius, normal, seat_radius, axis_side):
    _aieng_require_positive("mate_concentric_flush", radius=radius)
    direction = Vector(normal).normalized()
    faces = part.faces()
    def cylinder(r, side=None):
        matches = [f for f in faces.filter_by(GeomType.CYLINDER) if abs(f.radius - r) <= 1e-7]
        if side is not None:
            if side not in ("+X", "-X", "+Y", "-Y", "+Z", "-Z"):
                raise ValueError("mate_concentric_flush: axis_side must be +X, -X, +Y, -Y, +Z or -Z")
            if len(matches) != 2:
                raise ValueError(f"mate_concentric_flush: {part.label!r} axis_side needs exactly two cylinders "
                                 f"of radius {r} (found {len(matches)})")
            world = {"X": Vector(1, 0, 0), "Y": Vector(0, 1, 0), "Z": Vector(0, 0, 1)}[side[1]]
            lateral = world - direction * world.dot(direction)
            if lateral.length <= 1e-7:
                raise ValueError("mate_concentric_flush: axis_side cannot point along the seat normal")
            lateral = lateral.normalized() * (1 if side[0] == "+" else -1)
            # Compare parallel axes where they cross a common plane parallel to the seat.
            scores = []
            for face in matches:
                axis = face.axis_of_rotation
                if axis.direction.cross(direction).length > 1e-7:
                    raise ValueError("mate_concentric_flush: candidate axes must be perpendicular to seat")
                point = axis.position - axis.direction * (axis.position.dot(direction) / axis.direction.dot(direction))
                scores.append(point.dot(lateral))
            best = max(scores)
            matches = [f for f, score in zip(matches, scores) if best - score <= 1e-7]
        if len(matches) != 1:
            raise ValueError(f"mate_concentric_flush: {part.label!r} needs exactly one cylinder "
                             f"of radius {r} (found {len(matches)})")
        return matches[0]

    selected = cylinder(radius, axis_side)
    axis = selected.axis_of_rotation
    planes = [f for f in faces.filter_by(GeomType.PLANE) if (f.normal_at() - direction).length <= 1e-7]
    if seat_radius is not None:
        _aieng_require_positive("mate_concentric_flush", seat_radius=seat_radius)
        rim = (selected if axis_side is not None and abs(selected.radius - seat_radius) <= 1e-7
               else cylinder(seat_radius)).edges()
        planes = [f for f in planes if any(e.is_same(r) for e in f.edges() for r in rim)]
    if len(planes) != 1:
        raise ValueError(f"mate_concentric_flush: {part.label!r} needs exactly one plane "
                         f"with outward normal {normal}, seat_radius={seat_radius} (found {len(planes)})")
    n = planes[0].normal_at()
    if axis.direction.cross(n).length > 1e-7:
        raise ValueError(f"mate_concentric_flush: {part.label!r} axis must be perpendicular to seat")
    if axis_side is not None and not any(e.is_same(r) for e in planes[0].edges() for r in selected.edges()):
        raise ValueError("mate_concentric_flush: axis_side cylinder must share an edge with the seat")
    # Project the cylinder axis origin onto the seat, not the face centroid onto the part.
    return axis.position + n * (planes[0].center() - axis.position).dot(n), n


_aieng_mates = []


def _aieng_brep_signature(part):
    # Copy to ignore ownership flags changed by insertion into a Compound.
    import hashlib, io
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.BinTools import BinTools
    stream = io.BytesIO()
    BinTools.Write_s(BRepBuilderAPI_Copy(part.wrapped).Shape(), stream)
    return hashlib.sha256(stream.getvalue()).hexdigest()


def mate_concentric_flush(moving, fixed, *, moving_radius, fixed_radius,
                          moving_normal=(0, 0, -1), fixed_normal=(0, 0, 1),
                          moving_seat_radius=None, fixed_seat_radius=None,
                          moving_axis_side=None, fixed_axis_side=None):
    '''Mate axes and opposed seats; signed world sides select a unique extremum of exactly two matching cylinders.'''
    src, src_n = _aieng_seat(moving, moving_radius, moving_normal, moving_seat_radius, moving_axis_side)
    dst, dst_n = _aieng_seat(fixed, fixed_radius, fixed_normal, fixed_seat_radius, fixed_axis_side)
    source = Plane(origin=src, z_dir=src_n).location
    target = Plane(origin=dst, z_dir=-dst_n).location
    placed = moving.moved(target * source.inverse())
    try:
        import hashlib
        inputs = (_aieng_brep_signature(moving), moving_radius, fixed_radius,
                  moving_seat_radius, fixed_seat_radius, tuple(src_n), tuple(dst_n))
        if moving_axis_side is not None or fixed_axis_side is not None:
            inputs += (moving_axis_side, fixed_axis_side)
        signature = hashlib.sha256(repr(inputs).encode()).hexdigest()
        _aieng_mates.append((placed, fixed, _aieng_brep_signature(placed),
                             _aieng_brep_signature(fixed), signature, list(dst)))
    except Exception:
        pass  # Optional diff evidence must not prevent a valid placement.
    return placed


def stack_on(part, ref, gap=0.0, center=True, label=None, color=None):
    \"\"\"Sit ``part`` on top of ``ref`` (+Z): part's bottom at ref's top + ``gap``.
    Centers in X/Y by default. Use for a cover on a housing; validate with a
    `coincident` mate.\"\"\"
    pbb, rbb = part.bounding_box(), ref.bounding_box()
    dz = (rbb.max.Z + float(gap)) - pbb.min.Z
    dx = dy = 0.0
    if center:
        pc, rc = _aieng_center_of(part), _aieng_center_of(ref)
        dx, dy = rc[0] - pc[0], rc[1] - pc[1]
    return _aieng_finish(part.moved(Location((dx, dy, dz))), label, color)


# ── design-rule assertions ───────────────────────────────────────────────────
# Let authored code embed design constraints that deterministically FAIL the
# build (verified by construction) instead of being hoped for. A failed
# require() — or a bare `assert` — is caught and surfaced to the parent process
# as a single clean marker line, which the tool layer turns into a structured
# `design_rule_violation` error rather than a raw traceback.

class _AiengDesignRuleError(Exception):
    pass


def require(condition, message="design-rule assertion failed"):
    \"\"\"Fail the build if `condition` is falsy.

    Example: require(WALL_THICKNESS >= 3, "wall below 3mm CNC minimum").
    A passing require() is a no-op; a failing one stops the build with a clean,
    structured design-rule error in the tool response.
    \"\"\"
    if not condition:
        raise _AiengDesignRuleError(str(message))


def imported_step(sha256):
    \"\"\"The STEP file this project was imported from, as a shape.\"\"\"
    import hashlib

    path = Path(__file__).with_name("imported.step")
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
        raise RuntimeError(
            "The STEP file this model was imported from is missing or changed. "
            "imported_step checks the digest against one current packaged STEP source; "
            "it does not search import history."
        )
    return _step_shape(path)


def _step_shape(path):
    shape = import_step(str(path))
    solids = shape.solids()
    if len(solids) == 1:
        solids[0].label = ""  # a STEP product name is not a part label
        return solids[0]
    return shape


_AIENG_PREV_EXCEPTHOOK = sys.excepthook


def _aieng_excepthook(_etype, _exc, _tb):
    if isinstance(_exc, (_AiengDesignRuleError, AssertionError)):
        _msg = str(_exc) or "design-rule assertion failed"
        print("__AIENG_DESIGN_RULE_VIOLATION__ " + _msg.replace(chr(10), " "),
              file=sys.stderr)
    _AIENG_PREV_EXCEPTHOOK(_etype, _exc, _tb)


sys.excepthook = _aieng_excepthook


def _aieng_bbox_contains(outer, inner, tol=1e-4):
    \"\"\"Return True if ``inner`` bounding box is contained within ``outer``.\"\"\"
    return (
        outer.min.X <= inner.min.X + tol
        and outer.min.Y <= inner.min.Y + tol
        and outer.min.Z <= inner.min.Z + tol
        and outer.max.X >= inner.max.X - tol
        and outer.max.Y >= inner.max.Y - tol
        and outer.max.Z >= inner.max.Z - tol
    )


def _aieng_bbox_overlap(a, b):
    \"\"\"Volume shared by two bounding boxes, as a fraction of the volume they span.\"\"\"
    shared = 1.0
    volumes = [1.0, 1.0]
    for axis in "XYZ":
        lows = [getattr(box.min, axis) for box in (a, b)]
        highs = [getattr(box.max, axis) for box in (a, b)]
        shared *= max(0.0, min(highs) - max(lows))
        volumes = [v * (high - low) for v, low, high in zip(volumes, lows, highs)]
    both = sum(volumes) - shared
    return shared / both if both > 0 else 0.0


def _aieng_extract_color_local(part):
    \"\"\"Normalize a build123d color attribute to an RGB float triplet.\"\"\"
    try:
        c = getattr(part, "color", None)
        if c is None:
            return None
        if isinstance(c, (tuple, list)) and len(c) >= 3:
            return [float(c[0]), float(c[1]), float(c[2])]
        # Prefer tuple() over the deprecated to_tuple() for build123d Color.
        try:
            t = tuple(c)
            if len(t) >= 3:
                return [float(t[0]), float(t[1]), float(t[2])]
        except Exception:
            pass
        if hasattr(c, "r") and hasattr(c, "g") and hasattr(c, "b"):
            return [float(c.r), float(c.g), float(c.b)]
        return None
    except Exception:
        return None


def _aieng_recover_boolean_labels(result):
    \"\"\"Recover labels/colors lost by build123d boolean or list-like results.

    When ``result`` is a Compound/Shape that has lost per-child metadata, attempt
    to match each solid to a labeled operand still present in ``globals()`` by
    bounding-box containment. Matched solids keep (or recover) their label and
    color so ``_collect_parts`` can enumerate them by name and the thumbnail
    renderer can tint them correctly.

    For Compound results the original hierarchy is preserved; only the leaf
    solids are annotated. Non-Compound results (single solids from booleans,
    ShapeLists, etc.) are wrapped into a new Compound so downstream topology
    collection sees discrete, named parts.
    \"\"\"
    try:
        def _collect_candidate(_value, _label):
            try:
                _bbox = _value.bounding_box()
            except Exception:
                return None
            if _bbox is None:
                return None
            _color = _aieng_extract_color_local(_value)
            _cvolume = (
                (_bbox.max.X - _bbox.min.X)
                * (_bbox.max.Y - _bbox.min.Y)
                * (_bbox.max.Z - _bbox.min.Z)
            )
            return (_label, _bbox, _color, _cvolume)

        # Collect labeled candidate operands from the user's namespace.
        _candidates = []
        _previous = []
        _assembly_labels = {""}
        for _name, _value in list(globals().items()):
            if _name.startswith("_") or _name in ("result", "build123d", "__builtins__") or isinstance(_value, type):
                continue
            _hint = _AIENG_SOURCE_LABEL_HINTS.get(_name, {})
            _label = getattr(_value, "label", "") or _hint.get("label") or ""
            _color_hint = _hint.get("color")
            _children = list(getattr(_value, "children", None) or [])
            if any(getattr(_c, "label", "") for _c in _children):
                _assembly_labels.add(getattr(_value, "label", "") or "")
                _label = _color_hint = None  # The assembly's name is not a part's name.
            if _name != "previous_result":
                _children = []
            if _label or _color_hint:
                _cand = _collect_candidate(_value, _label)
                if _cand is not None:
                    if _cand[2] is None and _color_hint is not None:
                        _cand = (_cand[0], _cand[1], _color_hint, _cand[3])
                    _candidates.append(_cand)
                    if _name == "previous_result" and _label:
                        _previous.append(_cand)
            # ``previous_result`` is injected by append-mode execution; STEP import
            # preserves labels on immediate children but loses labels on leaf solids.
            # Use those labeled children as tight candidates instead of the aggregate.
            for _child in _children:
                _clabel = getattr(_child, "label", "") or ""
                if _clabel:
                    _ccand = _collect_candidate(_child, _clabel)
                    if _ccand is not None:
                        _candidates.append(_ccand)
                        _previous.append(_ccand)
        if not _candidates:
            return result

        def _match_solid(_solid):
            \"\"\"Return the tightest (label, color) match for a solid, or None.\"\"\"
            try:
                _sbbox = _solid.bounding_box()
            except Exception:
                return None
            if _sbbox is None:
                return None
            _best_match = None
            _best_volume = float("inf")
            for _clabel, _cbbox, _ccolor, _cvolume in _candidates:
                if _aieng_bbox_contains(_cbbox, _sbbox):
                    if _cvolume < _best_volume:
                        _best_volume = _cvolume
                        _best_match = (_clabel, _ccolor)
            if _best_match is None and _previous:
                # A part that grew is no longer inside its old box, but still mostly fills it.
                _overlap, _index = max((_aieng_bbox_overlap(_c[1], _sbbox), _i) for _i, _c in enumerate(_previous))
                if _overlap > 0.5:
                    _best_match = (_previous[_index][0], _previous[_index][2])
            return _best_match

        def _annotate_solid(_solid):
            \"\"\"Best-effort label/color restore for one leaf solid.\"\"\"
            _match = _match_solid(_solid)
            if _match is None:
                return False
            _clabel, _ccolor = _match
            _changed = False
            # build123d's `+` gives the solid the name of the assembly it came from.
            if (getattr(_solid, "label", "") or "") in _assembly_labels:
                _solid.label = _clabel
                _changed = True
            if _ccolor is not None and getattr(_solid, "color", None) is None:
                _solid.color = Color(float(_ccolor[0]), float(_ccolor[1]), float(_ccolor[2]))
                _changed = True
            return _changed

        def _recover_node(_node):
            \"\"\"Recursively annotate leaf solids; preserve Compound hierarchy.\"\"\"
            _children = list(getattr(_node, "children", None) or [])
            if _children:
                _changed = False
                for _c in _children:
                    if _recover_node(_c):
                        _changed = True
                return _changed
            return _annotate_solid(_node)

        # Detect Compound results by the presence of children rather than
        # ``isinstance`` because the runner template's Compound shim returns an
        # instance of the original Compound class, so ``isinstance(result, Compound)``
        # is False even for genuine Compound results.
        _result_children = list(getattr(result, "children", None) or [])
        if _result_children:
            _recover_node(result)
            return result

        # No accessible children: flatten to discrete solids so boolean/list-like
        # results (e.g. ``a + b``) become separate named parts even when the
        # wrapper Compound hides them from ``.children``.
        _solids = list(result.solids()) if hasattr(result, "solids") else []

        # A single solid can keep the result-level label if there is one.
        if len(_solids) <= 1:
            _annotate_solid(result)
            return result

        _child_labels = set()
        for _solid in _solids:
            _annotate_solid(_solid)
            _l = getattr(_solid, "label", "") or ""
            if _l:
                _child_labels.add(_l)

        _new_result = Compound(children=_solids)
        _top_label = getattr(result, "label", "") or ""
        if _top_label and _top_label not in _child_labels:
            _new_result.label = _top_label
        return _new_result
    except Exception:
        return result


_AIENG_SOURCE_LABEL_HINTS = __AIENG_SOURCE_LABEL_HINTS__


def _aieng_previous_step(result):
    \"\"\"The model an appended step starts from, with the part names it can still trace.

    Names are recovered from the step before, so a step that loses them would
    leave every later one without any.
    \"\"\"
    result = result.part if hasattr(result, "part") else result
    if isinstance(result, (list, tuple)):
        return result
    named = _aieng_recover_boolean_labels(result)
    return named if any(c.label for c in named.children) else result


# ---- aieng generated code ----
__AIENG_GENERATED_CODE__
# ---- end generated code ----

# normalise: BuildPart context → Part
if hasattr(result, "part"):
    result = result.part

# normalise: build123d's `+` can yield a ShapeList (e.g. Solid + Cylinder) which
# has no single `.wrapped` and fails to export. Wrap any list-like result in a
# Compound so the exporters always receive a single shape.
if isinstance(result, (list, tuple)) or type(result).__name__ == "ShapeList":
    _items = list(result)
    if len(_items) == 1:
        result = _items[0]
    elif _items:
        result = Compound(children=_items)


result = _aieng_recover_boolean_labels(result)


def _solid_bounds(bb):
    return [bb.min.X, bb.min.Y, bb.min.Z, bb.max.X, bb.max.Y, bb.max.Z]


def _bbox_list(bb):
    return [round(x, 4) for x in _solid_bounds(bb)]


def _face_entity(face, fid, body_id):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder

    fbb = face.bounding_box()
    data = {
        "id": fid,
        "type": "face",
        "area": round(face.area, 4),
        "bounding_box": _bbox_list(fbb),
        "center": [
            round((fbb.min.X + fbb.max.X) / 2, 4),
            round((fbb.min.Y + fbb.max.Y) / 2, 4),
            round((fbb.min.Z + fbb.max.Z) / 2, 4),
        ],
        "body_id": body_id,
    }
    adaptor = BRepAdaptor_Surface(face.wrapped)
    surf_type = adaptor.GetType()
    surf_name = str(surf_type).lower()
    if surf_type == GeomAbs_Plane:
        data["surface_type"] = "plane"
        try:
            n = face.normal_at(0.5, 0.5)
            data["normal"] = [round(n.X, 6), round(n.Y, 6), round(n.Z, 6)]
        except Exception:
            data["normal"] = [0.0, 0.0, 1.0]
    elif surf_type == GeomAbs_Cylinder:
        data["surface_type"] = "cylinder"
        cyl = adaptor.Cylinder()
        data["radius"] = round(cyl.Radius(), 4)
        # Axis (direction + a point on it) so downstream mate predicates can check
        # concentric (shaft-in-bore) / tangent (gear mesh) relationships.
        try:
            ax = cyl.Axis()
            d, p = ax.Direction(), ax.Location()
            data["axis"] = [round(d.X(), 6), round(d.Y(), 6), round(d.Z(), 6)]
            data["axis_point"] = [round(p.X(), 4), round(p.Y(), 4), round(p.Z(), 4)]
            # The oriented normal points away from the axis on an integral
            # boss and toward it in a bore, independent of the part's pose.
            from OCP.BRepGProp import BRepGProp_Face
            from OCP.gp import gp_Pnt, gp_Vec

            u0, u1 = adaptor.FirstUParameter(), adaptor.LastUParameter()
            data["sweep_radians"] = u1 - u0
            v = (adaptor.FirstVParameter() + adaptor.LastVParameter()) / 2
            point, normal = gp_Pnt(), gp_Vec()
            BRepGProp_Face(face.wrapped).Normal((u0 + u1) / 2, v, point, normal)
            radial = gp_Vec(p, point).Dot(normal.Normalized())
            if abs(radial) > 0.5 * cyl.Radius():
                data["cylinder_facing"] = "outward" if radial > 0 else "inward"
        except Exception:
            pass
    else:
        # Free-form face (loft / sweep / sphere / spline) from the high-level
        # helpers. Still record a PROXY normal + true face centre so the face is
        # usable for face-picking and approximate CAE binding — downstream code
        # only had a plane/cylinder path and fell back to a broken axis-aligned
        # heuristic when neither was present. The proxy is the surface normal at
        # the UV midpoint; `freeform: true` flags that it is an approximation.
        if "bspline" in surf_name:
            data["surface_type"] = "bspline"
        elif "bezier" in surf_name:
            data["surface_type"] = "bezier"
        elif "sphere" in surf_name:
            data["surface_type"] = "sphere"
        elif "cone" in surf_name:
            data["surface_type"] = "cone"
        elif "torus" in surf_name:
            data["surface_type"] = "torus"
        elif "revolution" in surf_name:
            data["surface_type"] = "surface_of_revolution"
        elif "extrusion" in surf_name:
            data["surface_type"] = "surface_of_extrusion"
        else:
            data["surface_type"] = "freeform"
        data["freeform"] = True
        try:
            data["uv_bounds"] = [
                round(float(adaptor.FirstUParameter()), 6),
                round(float(adaptor.LastUParameter()), 6),
                round(float(adaptor.FirstVParameter()), 6),
                round(float(adaptor.LastVParameter()), 6),
            ]
        except Exception:
            pass
        try:
            n = face.normal_at(0.5, 0.5)
            data["normal"] = [round(n.X, 6), round(n.Y, 6), round(n.Z, 6)]
            data["proxy_normal"] = data["normal"]
        except Exception:
            pass
        try:
            c = face.center()
            data["center"] = [round(c.X, 4), round(c.Y, 4), round(c.Z, 4)]
        except Exception:
            pass
    return data


def _sample_edge(edge):
    \"\"\"Return the geometric key and unrounded measurements in traversal order.\"\"\"
    try:
        p0, p1, pm = edge @ 0, edge @ 1, edge @ 0.5
        length = edge.length

        def _r(v):
            return (round(v.X, 3), round(v.Y, 3), round(v.Z, 3))

        sig = (tuple(sorted((_r(p0), _r(p1)))), _r(pm), round(length, 3))
        return sig, p0, p1, length
    except Exception:
        return None


def _edge_entity(edge, eid, body_id, p0, p1, length):
    data = {"id": eid, "type": "edge", "body_id": body_id}
    try:
        data["bounding_box"] = _bbox_list(edge.bounding_box())
    except Exception:
        pass
    data["length"] = round(length, 4)
    data["start"] = [round(p0.X, 4), round(p0.Y, 4), round(p0.Z, 4)]
    data["end"] = [round(p1.X, 4), round(p1.Y, 4), round(p1.Z, 4)]
    try:
        from OCP.BRepAdaptor import BRepAdaptor_Curve
        from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line

        ct = BRepAdaptor_Curve(edge.wrapped).GetType()
        data["curve_type"] = "line" if ct == GeomAbs_Line else ("circle" if ct == GeomAbs_Circle else "curve")
    except Exception:
        data["curve_type"] = "curve"
    return data


def _has_labeled_descendant(node):
    for c in (getattr(node, "children", None) or []):
        if (getattr(c, "label", "") or "") or _has_labeled_descendant(c):
            return True
    return False


def _collect_parts(shape, include_assemblies=False):
    # Returns [(name_or_None, part_shape, is_assembly), ...]. A labelled leaf is
    # a named part. A labelled Compound that also has labelled descendants is an
    # assembly label: include it when topology asks for assemblies, then keep
    # descending so child labels remain referenceable. Mesh export leaves those
    # parents out to avoid duplicate triangles/z-fighting in thumbnails.
    # A child's location is relative to its parent, so parts under a placed
    # parent come back as copies moved to where they are in the model.
    out = []

    def _walk(node, placement=None):
        def _placed():
            return node if placement is None or placement == Location() else node.moved(placement)

        def _walk_children():
            inner = node.location if placement is None else placement * node.location
            for c in children:
                _walk(c, inner)

        label = (getattr(node, "label", "") or "")
        children = list(getattr(node, "children", None) or [])
        labeled_descendants = bool(children) and _has_labeled_descendant(node)
        if label and len(children) == 1 and not children[0].children and children[0].label in ("SOLID", "COMPOUND"):
            # Open CASCADE's own word for a shape without a name: the parent names the part.
            labeled_descendants = False
        if label:
            is_assembly = labeled_descendants
            if include_assemblies or not is_assembly:
                out.append((label, _placed(), is_assembly))
            if is_assembly:
                _walk_children()
            return
        # Without any label the solids are still separate parts, as in an import.
        if labeled_descendants or len(children) > 1:
            _walk_children()
            return
        out.append((None, _placed(), False))

    _walk(shape)
    return out


"""

_PRODUCTION_CODE = """\
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepBndLib import BRepBndLib
from OCP.Bnd import Bnd_Box
from OCP.BRepCheck import BRepCheck_Analyzer as _AiengBRepCheck

_aieng_bool_op = _aieng_build123d.Shape._bool_op
_aieng_changed_operand = None
_aieng_cutters = {}  # box of a cutter -> the box of what it was cut from, or None once it took something away


def _aieng_watch_cut(args, tools, value):
    # Six holes drawn beside the web of a pulley vanish without a word. The same hole may miss one plate and meet another.
    def box(shapes):
        found = Bnd_Box()
        for shape in shapes:
            BRepBndLib.Add_s(shape.wrapped, found, False)
        return () if found.IsVoid() else tuple(round(v, 1) for v in found.Get())

    try:
        args, tools = [a for a in args if a.wrapped], [t for t in tools if t.wrapped]
        if not args or not 0 < len(tools) <= 200 or any(a._dim != 3 for a in args):
            return
        before = sum(a.volume for a in args)
        left = [value] if isinstance(value, _aieng_build123d.Shape) else list(value or [])
        taken = before - sum(v.volume for v in left if v.wrapped) > 1e-9 * before
        body = box(args)
        for cutter in (box([t]) for t in tools):
            beside = any(cutter[i + 3] <= body[i] or body[i + 3] <= cutter[i] for i in range(3))
            if taken and not beside:
                _aieng_cutters[cutter] = None
            else:
                _aieng_cutters.setdefault(cutter, body)
    except Exception:  # a note is never worth a build
        pass


def _aieng_observe_boolean(self, args, tools, operation):
    # OCCT may raise operand tolerances. Observe, don't change the operation:
    # stored scripts rely on its original geometry, including later comparisons.
    global _aieng_changed_operand
    current = globals().get("result")
    wrapped = current.wrapped if isinstance(current, _aieng_build123d.Shape) else None
    args, tools = list(args), list(tools)
    cuts = isinstance(operation, BRepAlgoAPI_Cut)
    if wrapped is None:
        value = _aieng_bool_op(self, args, tools, operation)
        if cuts:
            _aieng_watch_cut(args, tools, value)
        return value

    # Subtraction unwraps the right operand into fresh top-level shapes.
    operands = set(args + tools)
    involved = current in operands or (
        isinstance(current, _AIENG_ORIGINAL_COMPOUND)
        and not operands.isdisjoint(current.get_top_level_shapes())
    )
    invalid = involved and not _AiengBRepCheck(wrapped).IsValid()
    value = _aieng_bool_op(self, args, tools, operation)
    if cuts:
        _aieng_watch_cut(args, tools, value)
    if invalid and _AiengBRepCheck(wrapped).IsValid():
        _aieng_changed_operand = wrapped
    return value


_aieng_build123d.Shape._bool_op = _aieng_observe_boolean
__AIENG_GENERATED_CODE__
_aieng_build123d.Shape._bool_op = _aieng_bool_op
# Check before label recovery can repackage a compound.
_aieng_validity_changed = (
    _aieng_changed_operand is not None and isinstance(result, _aieng_build123d.Shape)
    and result.wrapped is not None and _aieng_changed_operand.IsSame(result.wrapped)
)
"""

_RUNNER_TEMPLATE = _RUNNER_PREFIX.replace("__AIENG_GENERATED_CODE__", _PRODUCTION_CODE) + """\
def _aieng_verified_mates(shape):
    evidence = {}
    if not _aieng_mates:
        return evidence
    leaves = {id(part): name for name, part, assembly in _collect_parts(shape, True)
              if name and not assembly}
    for placed, fixed, placed_sig, fixed_sig, signature, seat in _aieng_mates:
        if id(placed) not in leaves or id(fixed) not in leaves:
            continue
        try:
            if (_aieng_brep_signature(placed) == placed_sig
                    and _aieng_brep_signature(fixed) == fixed_sig):
                evidence[id(placed)] = {"fixed": leaves[id(fixed)], "inputs": signature, "seat": seat}
        except Exception:
            continue  # No credit for unverifiable final geometry.
    return evidence


def _aieng_joined_parts(parts):
    \"\"\"For each part, the parts of the step before that were joined into it.

    A part counts when over half its material lies inside the new one, so a
    removed part never does.
    \"\"\"
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopTools import TopTools_ListOfShape

    def shared(a, b):
        args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
        args.Append(a.wrapped)
        tools.Append(b.wrapped)
        common, props = BRepAlgoAPI_Common(), GProp_GProps()
        common.SetArguments(args)
        common.SetTools(tools)
        common.SetNonDestructive(True)  # The model is still to be exported.
        common.Build()
        BRepGProp.VolumeProperties_s(common.Shape(), props)
        return abs(props.Mass())

    def shape_key(part):
        return _bbox_list(part.bounding_box()), round(part.volume, 4)

    try:
        before = [(part, shape_key(part)) for _, part, _ in _collect_parts(previous_result)]
        now = [shape_key(part) for part in parts]
        changed = [item for item in before if item[1] not in now]
        joined = []
        for part, key in zip(parts, now):
            into = [] if len(changed) < 2 or any(key == item[1] for item in before) else [
                {"bounding_box": box, "volume": volume}
                for old, (box, volume) in changed
                if _aieng_bbox_overlap(old.bounding_box(), part.bounding_box()) > 0
                and shared(old, part) > 0.5 * volume
            ]
            joined.append(into if len(into) > 1 else [])
        return joined
    except Exception:  # No step before, or no answer: the setup then asks for its faces again.
        return [[] for _ in parts]


def _extract_topology(shape):
    entities = []
    joined_parts = iter(_aieng_joined_parts([part for _, part, assembly in _collect_parts(shape) if not assembly]))
    face_counter = 0
    edge_counter = 0
    for pi, (name, part, is_assembly) in enumerate(_collect_parts(shape, include_assemblies=True)):
        body_id = f"body_{pi + 1:03d}"
        body = {"id": body_id, "type": "solid", "bounding_box": _solid_bounds(part.bounding_box())}
        # Volume + surface area let the regression diff catch internal-feature
        # edits (e.g. a bore/hole radius change) that leave the part bounding
        # box unchanged. Best-effort: not every shape exposes these cleanly.
        try:
            body["volume"] = round(float(part.volume), 4)
        except Exception:
            pass
        try:
            body["area"] = round(float(part.area), 4)
        except Exception:
            pass
        # A solid has one outer shell. Every further shell bounds a sealed cavity.
        cavities = sum(len(solid.shells()) - 1 for solid in part.solids())
        if cavities:
            body["closed_cavities"] = cavities
        if name:
            body["name"] = name
        standard_part = _aieng_standard_part_metadata(part, name)
        if standard_part:
            body.update(standard_part)
            body["standard_part_metadata"] = dict(standard_part)
        if not is_assembly and (joined := next(joined_parts, None)):
            body["joined_from"] = joined
        if is_assembly:
            body["assembly"] = True
        elif id(part) in _aieng_mate_evidence:
            body["mate_concentric_flush"] = _aieng_mate_evidence[id(part)]
        entities.append(body)
        if is_assembly:
            continue
        # Faces + edges. Edges are gathered per-face and deduped by geometry so a
        # shared edge becomes ONE entity carrying both adjacent face ids — that is
        # what lets @edge:* pointers resolve and drives face_has_edge /
        # face_adjacent_face relations in the brep graph (#287).
        edge_index = {}  # signature -> {"entity": {...}, "faces": [fid, ...]}
        # build123d edges compare by OCCT IsSame (TShape + location, not
        # orientation). Keep the first face's endpoint order, as before.
        by_edge = {}
        for face in part.faces():
            face_counter += 1
            fid = f"face_{face_counter:03d}"
            entities.append(_face_entity(face, fid, body_id))
            try:
                face_edges = list(face.edges())
            except Exception:
                face_edges = []
            for edge in face_edges:
                rec = by_edge.get(edge)
                if rec is None:
                    sample = _sample_edge(edge)
                    if sample is None:
                        continue
                    sig, p0, p1, length = sample
                    rec = edge_index.get(sig)
                    if rec is None:
                        edge_counter += 1
                        rec = edge_index[sig] = {
                            "entity": _edge_entity(edge, f"edge_{edge_counter:03d}", body_id, p0, p1, length),
                            "faces": [],
                        }
                    by_edge[edge] = rec
                if fid not in rec["faces"]:
                    rec["faces"].append(fid)
        for rec in edge_index.values():
            ent = rec["entity"]
            ent["adjacent_faces"] = rec["faces"]
            entities.append(ent)
    # "0.1.0", not "0.1": topology_map.schema.json pins the full triple, and
    # a truncated string failed it on every package ever written (#513).
    return {"format_version": "0.1.0", "entities": entities}



out_step = Path(sys.argv[1])
out_topo = Path(sys.argv[2])
out_stl = Path(sys.argv[3])
out_glb = Path(sys.argv[4])


def _export(kind, obj, path, **kwargs):
    # build123d <0.9 exposed export_* as Shape methods; 0.9+ moved them to
    # module-level free functions. Support both so the runner is version-robust.
    method = getattr(obj, "export_" + kind, None)
    if callable(method):
        return method(str(path), **kwargs)
    import build123d as _b123d
    fn = getattr(_b123d, "export_" + kind, None)
    if fn is None:
        raise RuntimeError("build123d has no export_" + kind)
    return fn(obj, str(path), **kwargs)


_aieng_mate_evidence = _aieng_verified_mates(result)
_export("step", result, out_step)
_aieng_step = out_step.read_bytes()
if not _aieng_step.isascii():
    # Letters outside ASCII in the notation every STEP edition has (ISO 10303-21).
    out_step.write_bytes(re.sub(
        "[\\x80-\\ud7ff\\ue000-\\uffff]+",
        lambda run: "\\\\X2\\\\" + run[0].encode("utf-16-be").hex().upper() + "\\\\X0\\\\",
        _aieng_step.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape"))
del _aieng_step

# Same rule and reasons as select_triangulation in providers/build123d_preview.py.
import os as _aieng_os
_aieng_os.environ["CSF_MeshAlgo"] = (
    "delabella" if any(len(_f.inner_wires()) > 100 for _f in result.faces()) else "watson")

# Per-body STL export — concatenate into the combined STL while recording each
# body's triangle range + color, so the thumbnail renderer can colorize parts.
# Falls back to whole-result STL if any per-body export fails (mesh_meta empty).
import struct as _aieng_struct
import tempfile as _aieng_tempfile

_aieng_collected = _collect_parts(result)
_aieng_mesh_meta = {"bodies": []}
_aieng_combined_tris: list[bytes] = []
_aieng_combined_count = 0
_aieng_use_combined = True

def _aieng_extract_color(part):
    # Accept build123d Color, tuple/list, or anything exposing .r/.g/.b in 0..1.
    try:
        c = getattr(part, "color", None)
        if c is None:
            return None
        if isinstance(c, (tuple, list)) and len(c) >= 3:
            return [float(c[0]), float(c[1]), float(c[2])]
        # Prefer tuple() over the deprecated to_tuple() for build123d Color.
        try:
            t = tuple(c)
            if len(t) >= 3:
                return [float(t[0]), float(t[1]), float(t[2])]
        except Exception:
            pass
        if hasattr(c, "r") and hasattr(c, "g") and hasattr(c, "b"):
            return [float(c.r), float(c.g), float(c.b)]
        return None
    except Exception:
        return None

with _aieng_tempfile.TemporaryDirectory() as _aieng_td:
    for _aieng_bi, (_aieng_pname, _aieng_ppart, _aieng_is_assembly) in enumerate(_aieng_collected):
        _aieng_body_id = f"body_{_aieng_bi + 1:03d}"
        _aieng_col = _aieng_extract_color(_aieng_ppart)
        _aieng_tris = 0
        try:
            _aieng_bstl = Path(_aieng_td) / (_aieng_body_id + ".stl")
            _export("stl", _aieng_ppart, _aieng_bstl)
            _aieng_raw = _aieng_bstl.read_bytes()
            if len(_aieng_raw) >= 84:
                _aieng_tris = _aieng_struct.unpack("<I", _aieng_raw[80:84])[0]
                _aieng_combined_tris.append(_aieng_raw[84:84 + _aieng_tris * 50])
                _aieng_combined_count += _aieng_tris
        except Exception as _aieng_ee:
            print(f"[runner] per-body STL export failed for {_aieng_body_id}: {_aieng_ee}", file=sys.stderr)
            _aieng_use_combined = False
        _aieng_mesh_meta["bodies"].append({
            "body_id": _aieng_body_id,
            "name": _aieng_pname,
            "color": _aieng_col,
            "triangle_count": _aieng_tris,
        })

if _aieng_use_combined and _aieng_combined_count > 0:
    _aieng_hdr = b"aieng-stl".ljust(80, b" ")
    out_stl.write_bytes(_aieng_hdr + _aieng_struct.pack("<I", _aieng_combined_count) + b"".join(_aieng_combined_tris))
else:
    # Per-body path failed for at least one part — write whole-result STL and
    # keep a fallback mesh_meta with body names/colors so the thumbnail can still
    # pick a reasonable tint instead of falling back to the generic palette.
    _export("stl", result, out_stl)
    _aieng_fallback_bodies = []
    for _aieng_fbi, (_aieng_fpname, _aieng_fpart, _aieng_fisasm) in enumerate(_aieng_collected):
        _aieng_fallback_bodies.append({
            "body_id": f"body_{_aieng_fbi + 1:03d}",
            "name": _aieng_fpname,
            "color": _aieng_extract_color(_aieng_fpart),
            "triangle_count": 0,
        })
    _aieng_total_tris = 0
    try:
        _aieng_fallback_raw = out_stl.read_bytes()
        if len(_aieng_fallback_raw) >= 84:
            _aieng_total_tris = _aieng_struct.unpack("<I", _aieng_fallback_raw[80:84])[0]
    except Exception:
        pass
    _aieng_mesh_meta = {
        "bodies": _aieng_fallback_bodies,
        "fallback": True,
        "total_triangles": _aieng_total_tris,
    }

# mesh_meta.json is the runner's only non-geometry side channel back to the
# parent (returned explicitly, never persisted into topology_map), so helper
# substitutions ride on it to reach the tool response.
if _AIENG_HELPER_ADJUSTMENTS:
    _aieng_mesh_meta["helper_adjustments"] = _AIENG_HELPER_ADJUSTMENTS
if _aieng_missed := [[cutter, body] for cutter, body in _aieng_cutters.items() if body]:
    _aieng_mesh_meta["missed_cuts"] = _aieng_missed
_aieng_apart = {
    name: len(part.solids()) for name, part, _ in _collect_parts(result)
    if name and len(part.solids()) > 1 and not _aieng_standard_part_metadata(part, name)}
if _aieng_apart:
    _aieng_mesh_meta["parts_in_pieces"] = _aieng_apart
if not _AiengBRepCheck(result.wrapped).IsValid():
    _aieng_base = getattr(globals().get("previous_result"), "wrapped", None)
    _aieng_mesh_meta["invalid_solid"] = (
        "inherited" if _aieng_base is not None and not _AiengBRepCheck(_aieng_base).IsValid() else "new")
elif _aieng_validity_changed:
    _aieng_mesh_meta["boolean_validity_changed"] = True
(out_stl.with_name("mesh_meta.json")).write_text(json.dumps(_aieng_mesh_meta, indent=2))

try:
    _export("gltf", result, out_glb, binary=True)
except Exception as _e:
    print(f"[runner] GLB export failed: {_e}", file=sys.stderr)
topo = _extract_topology(result)
out_topo.write_text(json.dumps(topo, indent=2))
"""

_RUNNER_TEMPLATE_SHA256 = hashlib.sha256(_RUNNER_TEMPLATE.encode("utf-8")).hexdigest()


# ── helpers ────────────────────────────────────────────────────────────────────

_EXPORT_CALL_RE = re.compile(
    r"^\s*(export_step|export_stl|export_gltf|result\.export_|\.export_step|\.export_stl|\.export_gltf)",
    re.MULTILINE,
)


def _coerce_code(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:python)?\s*\n?", "", stripped, flags=re.MULTILINE)
        stripped = re.sub(r"\n?```\s*$", "", stripped)
    return stripped.strip()


def _check_code_contract(code: str) -> str | None:
    """Return an error message if the code violates the runner contract, else None.

    Checks:
    - Code must assign to ``result`` (the model variable the runner exports).
    - Code must NOT contain export calls (the runner adds them; duplicates cause errors).
    """
    if not re.search(r"\bresult\s*=", code):
        return (
            "Code contract violation: the script must assign the final model to a "
            "variable named `result` (e.g. `result = Box(100, 50, 10)`). "
            "For print-only inspection without a result, use cad.validate_subpart."
        )
    if _EXPORT_CALL_RE.search(code):
        return (
            "Code contract violation: the script must NOT include export calls "
            "(export_step, export_stl, export_gltf). "
            "The runner adds them automatically."
        )
    return None


def _load_stl_triangles(stl_bytes: bytes) -> tuple[Any, Any] | tuple[None, None]:
    """Best-effort STL loader returning (triangles, unit normals) as numpy arrays.

    Reads the two STL layouts directly: importing trimesh for it cost the first
    build of every server 1.3 s.
    """
    import numpy as np

    triangles = None
    stripped = stl_bytes.lstrip()
    if stripped[:5].lower() == b"solid" and b"facet" in stripped:
        text = stl_bytes.decode("utf-8", errors="ignore")
        vertices = re.findall(
            r"vertex\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)",
            text,
        )
        if len(vertices) >= 3 and len(vertices) % 3 == 0:
            triangles = np.asarray(vertices, dtype=float).reshape((-1, 3, 3))
    if triangles is None and len(stl_bytes) >= 84:
        count = int.from_bytes(stl_bytes[80:84], "little")
        if 0 < count <= (len(stl_bytes) - 84) // 50:
            facet = np.dtype([("normal", "<f4", 3), ("vertices", "<f4", (3, 3)), ("attribute", "<u2")])
            triangles = np.frombuffer(stl_bytes, facet, count, 84)["vertices"].astype(float)
    if triangles is None:
        return None, None

    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    return triangles, normals / np.where(lengths == 0, 1.0, lengths)


def _encode_rgb_png(width: int, height: int, pixels: bytes) -> bytes:
    import struct
    import zlib

    def _chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    scanlines = b"".join(
        b"\x00" + pixels[y * width * 3 : (y + 1) * width * 3]
        for y in range(height)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(scanlines, 9))
        + _chunk(b"IEND", b"")
    )


def _render_mesh_thumbnail_basic(triangles: Any, size: int) -> str | None:
    """Dependency-free orthographic fallback that returns a valid PNG."""
    try:
        import base64

        import numpy as np

        tris = np.asarray(triangles, dtype=float)
        if tris.size == 0:
            return None
        pts = tris[:, :, :2].reshape((-1, 2))
        mins = pts.min(axis=0)
        maxs = pts.max(axis=0)
        span = float((maxs - mins).max()) or 1.0
        margin = max(8, size // 24)

        def project(point: Any) -> tuple[int, int]:
            x = (float(point[0]) - float(mins[0])) / span
            y = (float(point[1]) - float(mins[1])) / span
            px = int(margin + x * (size - 2 * margin))
            py = int(size - margin - y * (size - 2 * margin))
            return max(0, min(size - 1, px)), max(0, min(size - 1, py))

        bg = [246, 249, 252]
        fill = [92, 128, 196]
        edge = [27, 43, 74]
        pixels = bytearray(bg * size * size)

        def set_px(x: int, y: int, color: list[int]) -> None:
            if 0 <= x < size and 0 <= y < size:
                idx = (y * size + x) * 3
                pixels[idx : idx + 3] = bytes(color)

        def draw_line(a: tuple[int, int], b: tuple[int, int], color: list[int]) -> None:
            x0, y0 = a
            x1, y1 = b
            dx = abs(x1 - x0)
            dy = -abs(y1 - y0)
            sx = 1 if x0 < x1 else -1
            sy = 1 if y0 < y1 else -1
            err = dx + dy
            while True:
                set_px(x0, y0, color)
                if x0 == x1 and y0 == y1:
                    break
                e2 = 2 * err
                if e2 >= dy:
                    err += dy
                    x0 += sx
                if e2 <= dx:
                    err += dx
                    y0 += sy

        for tri in tris:
            p0, p1, p2 = [project(p) for p in tri]
            min_x = max(0, min(p0[0], p1[0], p2[0]))
            max_x = min(size - 1, max(p0[0], p1[0], p2[0]))
            min_y = max(0, min(p0[1], p1[1], p2[1]))
            max_y = min(size - 1, max(p0[1], p1[1], p2[1]))
            denom = ((p1[1] - p2[1]) * (p0[0] - p2[0]) + (p2[0] - p1[0]) * (p0[1] - p2[1])) or 1
            for y in range(min_y, max_y + 1):
                for x in range(min_x, max_x + 1):
                    a = ((p1[1] - p2[1]) * (x - p2[0]) + (p2[0] - p1[0]) * (y - p2[1])) / denom
                    b = ((p2[1] - p0[1]) * (x - p2[0]) + (p0[0] - p2[0]) * (y - p2[1])) / denom
                    c = 1 - a - b
                    if a >= 0 and b >= 0 and c >= 0:
                        set_px(x, y, fill)
            draw_line(p0, p1, edge)
            draw_line(p1, p2, edge)
            draw_line(p2, p0, edge)

        return base64.b64encode(_encode_rgb_png(size, size, bytes(pixels))).decode("ascii")
    except Exception:
        return None


# Four review views: front, side, top, iso. Tiled into a 2x2 contact sheet so the
# agent can judge silhouette + alignment + proportion at once, not just the iso.
# (elev, azim, label) — matplotlib 3D convention.
_REVIEW_VIEWS: tuple[tuple[float, float, str], ...] = (
    (10.0, -90.0, "front"),
    (10.0, 0.0, "side"),
    (89.0, -90.0, "top"),
    (25.0, -50.0, "iso"),
)

# Distinct mid-saturation palette for parts that didn't set an explicit .color.
# Mid-value tones so Lambert shading still reads; ordered for high contrast
# between adjacent parts.
_DEFAULT_PART_PALETTE: tuple[tuple[float, float, float], ...] = (
    (0.40, 0.55, 0.85),  # blue
    (0.85, 0.40, 0.35),  # red
    (0.40, 0.75, 0.50),  # green
    (0.90, 0.70, 0.30),  # amber
    (0.60, 0.45, 0.75),  # purple
    (0.45, 0.75, 0.80),  # teal
    (0.85, 0.55, 0.70),  # pink
    (0.65, 0.65, 0.65),  # neutral grey
)


def _build_face_colors_from_mesh_meta(mesh_meta: Any) -> Any:
    """Expand per-body colors from mesh_meta into a per-triangle RGB array.

    Bodies that supplied an explicit `.color` use that RGB; bodies without a
    color get a cycling palette entry so part boundaries are still visible.
    When ``mesh_meta`` carries a fallback marker (per-body STL export failed),
    the whole mesh is tinted with the first available body color instead of
    defaulting to the generic palette.
    Returns None when mesh_meta is missing or invalid — caller then falls back
    to the default uniform tint inside render_mesh_thumbnail.
    """
    if not isinstance(mesh_meta, dict):
        return None
    bodies = mesh_meta.get("bodies")
    if not isinstance(bodies, list) or not bodies:
        return None
    try:
        import numpy as np

        # Fallback path: per-body STL export failed, but we still have body colors.
        if mesh_meta.get("fallback"):
            total_tris = int(mesh_meta.get("total_triangles", 0) or 0)
            if total_tris <= 0:
                return None
            for body in bodies:
                raw_color = body.get("color")
                if (
                    isinstance(raw_color, (list, tuple))
                    and len(raw_color) >= 3
                    and all(isinstance(x, (int, float)) for x in raw_color[:3])
                ):
                    color = [float(raw_color[0]), float(raw_color[1]), float(raw_color[2])]
                    return np.asarray([color] * total_tris, dtype=float)
            return None

        rows: list[list[float]] = []
        palette_idx = 0
        for body in bodies:
            tris = int(body.get("triangle_count", 0) or 0)
            if tris <= 0:
                continue
            raw_color = body.get("color")
            if (
                isinstance(raw_color, (list, tuple))
                and len(raw_color) >= 3
                and all(isinstance(x, (int, float)) for x in raw_color[:3])
            ):
                color = [float(raw_color[0]), float(raw_color[1]), float(raw_color[2])]
            else:
                color = list(_DEFAULT_PART_PALETTE[palette_idx % len(_DEFAULT_PART_PALETTE)])
                palette_idx += 1
            rows.extend([color] * tris)
        if not rows:
            return None
        return np.asarray(rows, dtype=float)
    except Exception:
        return None


def render_mesh_thumbnail(
    stl_bytes: bytes,
    size: int = 480,
    face_colors: Any = None,
    reference_image_bytes: bytes | None = None,
    *,
    projections: dict | None = None,
) -> str | None:
    """Render an STL mesh as a multi-view contact sheet PNG (base64, headless).

    Gives an agent driving CAD a visual feedback loop with four review angles
    (front / side / top / iso) so silhouette and alignment can be judged at once.
    When ``reference_image_bytes`` is supplied, the contact sheet expands to a
    2x3 layout with the reference image in the rightmost column spanning both
    rows — the agent compares its build against the reference at every iteration.

    Uses matplotlib's 3D toolkit (Agg backend) because trimesh's GL-based
    ``save_image`` requires pyglet/OpenGL, which is unavailable headless on Windows.

    Args:
        stl_bytes: binary STL data.
        size: final contact-sheet edge length in pixels.
        face_colors: optional per-triangle RGB array, shape ``(n_triangles, 3)``,
            values in 0..1. When None, all triangles share a default blue and a
            simple Lambert shading is applied. When provided, the colors are
            modulated by the same Lambert term so part boundaries stay readable.
        reference_image_bytes: optional encoded image (PNG/JPEG) to display in
            the rightmost column for side-by-side comparison. Decoded via PIL.
        projections: optional output for the full renderer's final view transforms.

    Returns None on any failure — a thumbnail is best-effort and must never break
    the build.
    """
    if not stl_bytes:
        return None
    triangles, normals = _load_stl_triangles(stl_bytes)
    if triangles is None or normals is None or len(triangles) == 0:
        return None
    try:
        import base64
        import io

        import numpy as np
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.gridspec import GridSpec
        from matplotlib.collections import PolyCollection
        from mpl_toolkits.mplot3d import proj3d

        verts = np.asarray(triangles).reshape((-1, 3))

        # Two-light (key + fill) shading with a strong ambient floor so the form
        # reads CLEARLY and BRIGHTLY — an agent (and the user) must be able to see
        # the model to judge it. A single light floored at 0.25 left faces facing
        # away nearly black; key+fill+ambient keeps every face well-lit while still
        # conveying 3D shape. Clarity over photorealism.
        normals_arr = np.asarray(normals, dtype=float)
        key = np.array([0.4, 0.5, 0.8]); key = key / np.linalg.norm(key)
        fill = np.array([-0.5, -0.3, 0.5]); fill = fill / np.linalg.norm(fill)
        diffuse = 0.6 * np.clip(normals_arr @ key, 0.0, 1.0) + 0.25 * np.clip(normals_arr @ fill, 0.0, 1.0)
        intensity = np.clip(0.5 + diffuse, 0.55, 1.0)

        if face_colors is not None:
            colors_arr = np.asarray(face_colors, dtype=float)
            if colors_arr.shape == (len(triangles), 3):
                facecolors = np.clip(intensity[:, None] * colors_arr, 0.0, 1.0)
            else:
                # Length mismatch: fall back to default rather than crash.
                base_color = np.array([0.40, 0.55, 0.85])
                facecolors = np.clip(intensity[:, None] * base_color, 0.0, 1.0)
        else:
            base_color = np.array([0.40, 0.55, 0.85])
            facecolors = np.clip(intensity[:, None] * base_color, 0.0, 1.0)

        mins = verts.min(axis=0)
        maxs = verts.max(axis=0)
        center = (mins + maxs) / 2
        span = float((maxs - mins).max()) / 2 or 1.0

        # Try to decode the reference image first; if it fails, fall back to the
        # plain 2x2 layout rather than crashing the build.
        ref_image = None
        if reference_image_bytes:
            try:
                from PIL import Image

                ref_image = np.asarray(Image.open(io.BytesIO(reference_image_bytes)).convert("RGB"))
            except Exception:
                ref_image = None

        has_ref = ref_image is not None

        # Layout: 2x2 without reference, 2x3 with reference (last column = ref).
        # Wider figure when reference is present so each tile keeps roughly its
        # original size instead of squeezing.
        if has_ref:
            fig_w, fig_h = (size * 1.5) / 100, size / 100
            gs = GridSpec(2, 3, figure=plt.figure(figsize=(fig_w, fig_h), dpi=100))
            fig = plt.gcf()
        else:
            fig = plt.figure(figsize=(size / 100, size / 100), dpi=100)
            gs = GridSpec(2, 2, figure=fig)

        class ShadedTriangles(PolyCollection):
            """Poly3DCollection's picture, projected and depth-sorted as one array."""

            def do_3d_projection(self) -> float:
                x, y, depth = (np.asarray(c).reshape(-1, 3)
                               for c in proj3d.proj_transform(*verts.T, self.axes.M))
                farthest_first = np.argsort(-depth.mean(axis=1), kind="stable")
                self.set_verts(np.stack([x, y], axis=2)[farthest_first])
                self.set_facecolor(facecolors[farthest_first])
                return float(depth.min())

        for i, (elev, azim, label) in enumerate(_REVIEW_VIEWS):
            row, col = divmod(i, 2)
            ax = fig.add_subplot(gs[row, col], projection="3d")
            ax.add_collection(ShadedTriangles([], edgecolors=(0, 0, 0, 0.08), linewidths=0.12), autolim=False)
            ax.set_xlim(center[0] - span, center[0] + span)
            ax.set_ylim(center[1] - span, center[1] + span)
            ax.set_zlim(center[2] - span, center[2] + span)
            ax.set_box_aspect((1, 1, 1))
            ax.view_init(elev=elev, azim=azim)
            ax.set_axis_off()
            # Tile label in the top-left corner — agent uses it to map findings
            # to a specific view ("right shoulder misaligned in front view").
            ax.text2D(
                0.03, 0.95, label,
                transform=ax.transAxes,
                fontsize=9,
                color=(0.15, 0.20, 0.35),
                family="monospace",
                weight="bold",
            )

        if has_ref:
            ax_ref = fig.add_subplot(gs[:, 2])
            ax_ref.imshow(ref_image)
            ax_ref.set_axis_off()
            ax_ref.text(
                0.03, 0.97, "reference",
                transform=ax_ref.transAxes,
                fontsize=10,
                color=(0.6, 0.15, 0.15),  # red so it pops vs the blue view labels
                family="monospace",
                weight="bold",
                verticalalignment="top",
            )

        fig.patch.set_facecolor("white")
        fig.subplots_adjust(left=0, right=1, top=1, bottom=0, wspace=0, hspace=0)

        buf = io.BytesIO()
        fig.savefig(buf, format="png", facecolor="white")
        if projections is not None:
            for (_, _, label), ax in zip(_REVIEW_VIEWS, fig.axes):
                projections[label] = ax.M, ax.transData.frozen()
        plt.close(fig)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return _render_mesh_thumbnail_basic(triangles, size)


# Canonical engineering labels (from feature_graph.schema.json) — their presence
# signals a mechanical part where bolt-pattern / base-plate heuristics are wanted.
_ENGINEERING_LABEL_HINTS: tuple[str, ...] = (
    "base_plate", "back_plate", "mount_plate", "mounting_hole", "rib", "boss",
    "flange", "interface_face", "load_interface", "wall", "cover", "lid",
    "shell", "bracket", "housing", "manifold", "fixture", "frame", "mount",
    "chassis", "plate", "bearing", "bolt", "gusset",
)

# Organic/industrial-design helper calls in the source — their presence signals
# a character/vehicle/product where the mechanical heuristics misfire (they tag
# limb cylinders as "mounting_hole_pattern" and the bottom face as "base_plate").
_ORGANIC_HELPER_HINTS: tuple[str, ...] = (
    "lofted_stack(", "capsule(", "swept_tube(", "revolved_profile(",
    "organic_blend(", "tapered_cylinder(",
    "naca_airfoil(", "fuselage_profile(", "wheel(",
)

# Cylindrical features at or below this radius are treated as bolt/screw holes
# (mounting candidates); larger ones are bores (bearing seats / pilot / register /
# clearance bores), not mounting holes (#289). ~8mm radius ≈ an M16 clearance hole.
_MOUNTING_HOLE_MAX_RADIUS_MM = 8.0


def _infer_model_kind(named_solids: list[dict[str, Any]], source_code: str | None) -> str:
    """Decide whether a model is 'organic' or 'mechanical' for heuristic gating.

    Mechanical wins if any named part uses a canonical engineering label.
    Otherwise, using the organic helper functions (loft/capsule/sweep/…) marks
    the model organic. Default when neither signal fires: mechanical (preserves
    prior behaviour for plain primitive parts).
    """
    names = " ".join(str(b.get("name") or "").lower() for b in named_solids)
    if any(h in names for h in _ENGINEERING_LABEL_HINTS):
        return "mechanical"
    if source_code and any(h in source_code for h in _ORGANIC_HELPER_HINTS):
        return "organic"
    return "mechanical"


_STANDARD_PART_CANONICAL_TYPES = {
    "fastener",
    "bearing",
    "gear",
    "thread",
    "flange",
    "washer",
    "nut",
    "screw",
    "bolt",
    "unknown_standard_part",
}

_STANDARD_PART_METADATA_FIELDS = (
    "standard_part",
    "source_library",
    "source_module",
    "source_class",
    "canonical_type",
    "designation",
    "original_label",
    "object_label",
    "detection_method",
    "confidence",
)

_STANDARD_PART_SOURCE_HINTS = (
    "bd_warehouse",
    "fastener.",
    "bearing.",
    "gear.",
    "thread.",
    "flange.",
)


# Nouns that mark a MACHINED FEATURE which holds/relates to a standard part rather
# than being the off-the-shelf part itself (e.g. "bearing_boss", "bearing_seat",
# "gear_housing"). Matched as whole underscore/space tokens so "mounting_bolt" stays
# a bolt. These must not collide with the standard-part nouns below.
_MACHINED_FEATURE_NOUNS = frozenset(
    {"boss", "seat", "housing", "saddle", "gusset", "web", "carrier", "support", "pad", "lug"}
)


def _canonical_standard_type_from_text(text: str) -> str | None:
    lower = text.lower()
    # A label naming a machined feature describes geometry that HOLDS a standard part,
    # not the part itself — do not classify it as a standard part. Token match (not
    # substring) so e.g. "mounting_bolt_M6" is unaffected.
    if {tok for tok in re.split(r"[^a-z0-9]+", lower) if tok} & _MACHINED_FEATURE_NOUNS:
        return None
    checks = (
        ("washer", "washer"),
        ("nut", "nut"),
        ("bolt", "bolt"),
        ("screw", "screw"),
        ("fastener", "fastener"),
        ("bearing", "bearing"),
        ("gear", "gear"),
        ("thread", "thread"),
    )
    for needle, canonical in checks:
        if needle in lower:
            return canonical
    return None


def _designation_from_text(text: str) -> str | None:
    match = re.search(r"\bM\d+(?:[-xX]\d+(?:\.\d+)?)?\b", text)
    return match.group(0) if match else None


def _clean_standard_part_metadata(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for key in _STANDARD_PART_METADATA_FIELDS:
        value = raw.get(key)
        if key == "standard_part" and value is False:
            continue
        if value in (None, ""):
            continue
        out[key] = value
    if not out and not raw.get("standard_part"):
        return None
    canonical = str(out.get("canonical_type") or "unknown_standard_part")
    if canonical not in _STANDARD_PART_CANONICAL_TYPES:
        canonical = "unknown_standard_part"
    out["standard_part"] = True
    out["canonical_type"] = canonical
    out.setdefault("detection_method", "topology_metadata")
    out.setdefault("confidence", "medium")
    return out


def _standard_part_metadata_for_body(
    body: dict[str, Any],
    source_code: str | None,
) -> dict[str, Any] | None:
    raw: dict[str, Any] = {}
    nested = body.get("standard_part_metadata")
    if isinstance(nested, dict):
        raw.update(nested)
    for field in _STANDARD_PART_METADATA_FIELDS:
        if field in body:
            raw[field] = body[field]
    from_topology = _clean_standard_part_metadata(raw)
    if from_topology:
        return from_topology

    name = str(body.get("name") or "")
    source_text = source_code or ""
    source_lower = source_text.lower()
    source_known = any(hint in source_lower for hint in _STANDARD_PART_SOURCE_HINTS)
    canonical = _canonical_standard_type_from_text(name)
    if canonical is None:
        return None
    metadata = {
        "standard_part": True,
        "canonical_type": canonical,
        # Designation comes from the part NAME only — scanning the whole source
        # scraped unrelated M-numbers from comments (e.g. a tap-drill note) into a
        # bogus designation. Real standard parts carry explicit metadata (handled
        # above via _clean_standard_part_metadata). Underscores → spaces so the
        # word-boundary match fires on names like "mounting_bolt_M6".
        "designation": _designation_from_text(name.replace("_", " ")),
        "original_label": name,
        "object_label": name,
        "detection_method": "source_and_label_heuristic" if source_known else "label_heuristic",
        "confidence": "medium" if source_known else "low",
    }
    if source_known:
        metadata["source_library"] = "bd_warehouse"
    return {k: v for k, v in metadata.items() if v not in (None, "")}


def _standard_part_bom_summary(features: list[dict[str, Any]]) -> dict[str, Any] | None:
    items: list[dict[str, Any]] = []
    by_type: dict[str, int] = {}
    for feat in features:
        if feat.get("type") != "standard_part" or not feat.get("standard_part"):
            continue
        canonical = str(feat.get("canonical_type") or "unknown_standard_part")
        by_type[canonical] = by_type.get(canonical, 0) + 1
        item = {
            "feature_id": feat.get("id"),
            "name": feat.get("name"),
            "canonical_type": canonical,
        }
        for key in ("designation", "source_library", "confidence"):
            if feat.get(key):
                item[key] = feat[key]
        items.append(item)
    if not items:
        return None
    return {
        "count": len(items),
        "by_canonical_type": by_type,
        "items": items,
        "source": "feature_graph_standard_part_detection",
        "limitations": "Best-effort semantic recognition; not a supplier BOM or validation claim.",
    }


def _is_quarter_round_fillet(face: dict[str, Any]) -> bool:
    """True if a cylinder face is a quarter-round edge fillet, not a hole/bore.

    Adjacency-free signal (works on real OCC topology, which carries no
    adjacent_entity_ids): a quarter-round fillet's cross-section perpendicular to
    its axis spans ~1 radius, whereas a hole/bore spans ~2 radii (its diameter).
    Used to keep edge fillets out of the bolt-pattern cylinder grouping.
    """
    if face.get("surface_type") != "cylinder":
        return False
    radius = face.get("radius")
    bbox = face.get("bounding_box")
    if not isinstance(radius, (int, float)) or radius <= 0:
        return False
    if not (isinstance(bbox, list) and len(bbox) == 6):
        return False
    dims = [abs(bbox[3] - bbox[0]), abs(bbox[4] - bbox[1]), abs(bbox[5] - bbox[2])]
    axis = face.get("axis")
    if isinstance(axis, list) and len(axis) == 3 and max(abs(float(a)) for a in axis) >= 0.5:
        axis_idx = max(range(3), key=lambda i: abs(float(axis[i])))
        cross = [d for i, d in enumerate(dims) if i != axis_idx]
    else:
        cross = sorted(dims)[:2]
    # Quarter-round: both cross extents ~1 radius. A hole/bore spans ~2 radii and
    # is intentionally NOT matched here.
    return all(0.4 * radius <= c <= 1.6 * radius for c in cross)


def _is_convex_outer_cylinder(face: dict[str, Any], body_bbox_by_id: dict[str, list[float]]) -> bool:
    """True if a cylinder face is a boss/pin/shaft OUTER surface, not a hole.

    A hole is concave — a small cylinder cut into a much larger body. A boss/pin is
    convex — the body IS essentially that cylinder, so the body's cross-section
    perpendicular to the cylinder axis is ~the cylinder diameter. Adjacency-free,
    works on real OCC topology. Keeps boss/pin outer faces out of the bolt-pattern
    grouping while leaving genuine holes (body cross-section >> diameter) untouched.
    """
    radius = face.get("radius")
    bbox = body_bbox_by_id.get(str(face.get("body_id")))
    if not isinstance(radius, (int, float)) or radius <= 0:
        return False
    if not (isinstance(bbox, list) and len(bbox) == 6):
        return False
    dims = [abs(bbox[3] - bbox[0]), abs(bbox[4] - bbox[1]), abs(bbox[5] - bbox[2])]
    axis = face.get("axis")
    if isinstance(axis, list) and len(axis) == 3 and max(abs(float(a)) for a in axis) >= 0.5:
        axis_idx = max(range(3), key=lambda i: abs(float(axis[i])))
        cross = [d for i, d in enumerate(dims) if i != axis_idx]
    else:
        cross = sorted(dims)[:2]
    diameter = 2.0 * radius
    # Body cross-section ~ the cylinder diameter -> the body is that cylinder (boss/pin).
    return all(abs(c - diameter) <= 0.25 * diameter for c in cross)


def _topology_to_feature_graph(
    topo: dict[str, Any],
    source_code: str | None = None,
    model_kind: str = "auto",
) -> dict[str, Any]:
    """Heuristic: derive a feature_graph.json from extracted topology.

    When ``source_code`` is provided (the build123d script that produced this
    topology), scan it for UPPER_SNAKE_CASE named constants and attach them as
    editable parameters to the matching features. This is what makes
    ``cad.edit_parameter`` a fast text-replacement instead of an LLM round-trip.

    ``model_kind`` gates the mechanical heuristics (bolt patterns, base plate):
    ``"mechanical"`` runs them, ``"organic"`` skips them, ``"auto"`` (default)
    infers from labels + helper usage. On a character/vehicle the bolt-pattern
    heuristic otherwise mislabels limb cylinders as "mounting_hole_pattern" and
    the bottom face as a "base_plate" — noise that pollutes the feature graph.
    """
    entities = topo.get("entities", [])
    faces = [e for e in entities if e.get("type") == "face"]
    solid = next((e for e in entities if e.get("type") == "solid"), None)
    bbox = solid.get("bounding_box", [0] * 6) if solid else [0] * 6

    features: list[dict[str, Any]] = []
    feat_counter = 0

    # named parts — surface agent-supplied build123d labels as first-class features
    # so later calls can reference them (e.g. "enlarge motor_pod_FL"). The feature
    # id is derived from the body id so it stays stable across rebuilds.
    named_solids = [
        e for e in entities if e.get("type") == "solid" and e.get("name")
    ]
    for body in named_solids:
        body_faces = [f["id"] for f in faces if f.get("body_id") == body["id"]]
        standard_part = _standard_part_metadata_for_body(body, source_code)
        feature = {
            "id": f"feat_{body['id']}",
            "type": "standard_part" if standard_part else "named_part",
            "name": body["name"],
            "geometry_refs": {"body": body["id"], "faces": body_faces},
            "parameters": {},
            "intent": {"role": "standard_part" if standard_part else "named_component"},
        }
        if standard_part:
            feature.update(standard_part)
            feature["recognition"] = {
                "method": standard_part.get("detection_method", "topology_metadata"),
                "confidence": standard_part.get("confidence", "medium"),
            }
            feature["intent"] = {
                "role": "standard_part",
                "canonical_type": standard_part.get("canonical_type", "unknown_standard_part"),
            }
        features.append(feature)

    resolved_kind = model_kind if model_kind in ("organic", "mechanical") else _infer_model_kind(named_solids, source_code)
    run_mechanical_heuristics = resolved_kind != "organic"

    # Run the core topology-only recognizer once up front so its edge-blend
    # signals are available before the cylinder-grouping heuristic. A quarter-round
    # fillet is a cylinder face; without this its faces would be swept into a
    # mounting_hole/bore pattern (#297 Phase 2). Best-effort — never fail the build.
    core_graph: dict[str, Any] = {}
    core_blend_faces: set[str] = set()
    try:
        from aieng.graph.feature_recognition import RuleBasedFeatureRecognizer

        core_graph = RuleBasedFeatureRecognizer().recognize(topo)
        for core_feature in core_graph.get("features", []):
            if core_feature.get("type") in {"fillet", "chamfer"}:
                refs = core_feature.get("geometry_refs") or {}
                core_blend_faces.update(refs.get("faces") or [])
    except Exception:
        core_graph = {}
        core_blend_faces = set()

    # Body bounding boxes, so the bolt-pattern grouping can tell a concave hole from a
    # convex boss/pin/shaft outer cylinder (whose body IS the cylinder).
    _body_bbox: dict[str, list[float]] = {}
    for _e in entities:
        if _e.get("type") == "solid":
            _bb = _e.get("bounding_box")
            if isinstance(_bb, list) and len(_bb) == 6:
                _body_bbox[str(_e.get("id"))] = _bb

    if run_mechanical_heuristics:
        # bolt pattern detection — group cylinders by radius (±8% tolerance).
        # Reject outer cylinders and short blends as in the core recognizer.
        # Keep the bbox checks for legacy maps without oriented surface data.
        cylinders = [
            f for f in faces
            if f.get("surface_type") == "cylinder" and f.get("radius")
            and f.get("cylinder_facing") != "outward"
            and (not isinstance(f.get("sweep_radians"), (int, float))
                 or f["sweep_radians"] >= math.pi - 1e-6)
            and str(f.get("id")) not in core_blend_faces
            and not _is_quarter_round_fillet(f)
            and (f.get("cylinder_facing") == "inward" or not _is_convex_outer_cylinder(f, _body_bbox))
        ]
        # A complete inward wall needs no second cylinder to corroborate it.
        full_bores = {
            f["id"] for f in cylinders if f.get("cylinder_facing") == "inward"
            and isinstance(f.get("sweep_radians"), (int, float))
            and f["sweep_radians"] >= math.tau - 1e-6
        }
        radius_groups: dict[float, list[str]] = {}
        for face in cylinders:
            r = float(face["radius"])
            matched = next(
                (kr for kr in radius_groups if abs(r - kr) / max(r, kr) < 0.08),
                None,
            )
            if matched is None:
                radius_groups[r] = [face["id"]]
            else:
                radius_groups[matched].append(face["id"])

        for radius, face_ids in radius_groups.items():
            if len(face_ids) < 2 and face_ids[0] not in full_bores:
                continue
            feat_counter += 1
            if radius <= _MOUNTING_HOLE_MAX_RADIUS_MM:
                ftype = "mounting_hole_pattern" if len(face_ids) >= 4 else "mounting_hole"
                features.append({
                    "id": f"feat_{feat_counter:03d}",
                    "type": ftype,
                    "name": (f"Hole r={radius:.1f}mm" if len(face_ids) == 1
                             else f"Hole pattern r={radius:.1f}mm ({len(face_ids)} holes)"),
                    "geometry_refs": {"faces": face_ids},
                    "parameters": {"hole_diameter_mm": round(radius * 2, 2), "count": len(face_ids)},
                    "intent": {"role": "mounting_candidate"},
                })
            else:
                # Large cylindrical features are BORES — bearing seats, pilot/register
                # bores, clearance bores — not bolt holes. Labelling them
                # mounting_hole(_pattern) mis-advised CAE/BOM and tripped the
                # standard-drill DfM check (#289). Tag them as bores instead.
                features.append({
                    "id": f"feat_{feat_counter:03d}",
                    "type": "bore",
                    "name": f"Bore r={radius:.1f}mm ({len(face_ids)})",
                    "geometry_refs": {"faces": face_ids},
                    "parameters": {"bore_diameter_mm": round(radius * 2, 2), "count": len(face_ids)},
                    "intent": {"role": "feature_reference"},
                })

        # base plate — largest planar face in the bottom 20% of Z range.
        # Skip the heuristic entirely for degenerate Z extents (flat shells / no
        # Z thickness) so we never advertise a 0 mm-thick "base plate" feature.
        planes = [f for f in faces if f.get("surface_type") == "plane"]
        z_range = bbox[5] - bbox[2]
        bottom_planes: list[dict[str, Any]] = []
        if z_range > 1e-6:
            z_threshold = bbox[2] + z_range * 0.2
            bottom_planes = [
                f for f in planes
                if f.get("normal") and f["normal"][2] < -0.8
                and (f.get("center", [0, 0, 0])[2]) <= z_threshold
            ]
        if bottom_planes:
            base = max(bottom_planes, key=lambda f: f.get("area", 0.0))
            bb = base.get("bounding_box", [0] * 6)
            feat_counter += 1
            features.append({
                "id": f"feat_{feat_counter:03d}",
                "type": "base_plate",
                "name": "Base face",
                "geometry_refs": {"faces": [base["id"]]},
                "parameters": {
                    "length_mm": round(bb[3] - bb[0], 2),
                    "width_mm": round(bb[4] - bb[1], 2),
                    "thickness_mm": round(z_range, 2),
                },
                "intent": {"role": "structural_base"},
            })

        # Hollow body / shell detection — candidate-level recognition for
        # enclosures and housings. This uses the solid volume against its bbox
        # volume, so it only fires when the topology carries real volume
        # evidence; source helper usage can raise confidence but cannot invent
        # the feature on its own.
        source_lower = (source_code or "").lower()
        for body in [e for e in entities if e.get("type") == "solid" and not e.get("assembly")]:
            if body.get("standard_part"):
                continue
            fill_ratio = _solid_fill_ratio(body)
            if fill_ratio is None or fill_ratio >= 0.60:
                continue
            body_faces = [f["id"] for f in faces if f.get("body_id") == body["id"]]
            if len(body_faces) < 6:
                continue
            name_text = str(body.get("name") or body.get("id") or "").lower()
            source_hint = any(token in source_lower for token in ("housing(", "shell(", "thicken(", "offset("))
            name_hint = any(token in name_text for token in ("housing", "shell", "enclosure", "case"))
            feat_counter += 1
            confidence = "high" if source_hint or name_hint else "medium"
            features.append({
                "id": f"feat_{feat_counter:03d}",
                "type": "hollow_body",
                "name": f"Hollow body {body.get('name') or body['id']}",
                "geometry_refs": {"body": body["id"], "faces": body_faces},
                "parameters": {
                    "bbox_fill_ratio": round(fill_ratio, 3),
                    "face_count": len(body_faces),
                },
                "intent": {"role": "shell", "manufacturing_note": "candidate hollow enclosure/housing"},
                "recognition": {
                    "method": "bbox_volume_fill_ratio",
                    "confidence": confidence,
                    "limitations": (
                        "Heuristic candidate only; wall thickness/open-face status "
                        "requires explicit geometry validation."
                    ),
                },
            })

    # ── Merge topology-only heuristics from the core recognizer (#297).
    # The workbench runtime already handles named parts, bolt patterns, base plate,
    # and hollow_body; here we pull in slot / pocket / rib / fillet / chamfer
    # candidates that do not overlap with any of those existing features.
    used_face_ids: set[str] = set()
    for feature in features:
        refs = feature.get("geometry_refs") or {}
        if isinstance(refs, dict):
            used_face_ids.update(refs.get("faces") or [])

    try:
        for core_feature in core_graph.get("features", []):
            ftype = core_feature.get("type")
            if ftype not in {"slot", "pocket", "rib", "fillet", "chamfer"}:
                continue
            refs = core_feature.get("geometry_refs") or {}
            face_ids = set(refs.get("faces") or [])
            if face_ids & used_face_ids:
                continue
            # Re-id to fit the workbench sequence and avoid collisions.
            feat_counter += 1
            core_feature["id"] = f"feat_{feat_counter:03d}"
            features.append(core_feature)
            used_face_ids.update(face_ids)
    except Exception:
        # Best-effort: do not fail CAD execution if heuristic merge fails.
        pass

    # Threads are ADDITIVE annotations on a tapped hole (a tap-drill diameter): they
    # reference faces already claimed by a mounting_hole, so they bypass the dedup
    # guard above and never consume faces. Surfacing them lets cad.critique recognize
    # the tapped hole and stop advising "round to a standard drill" on a tap-drill
    # diameter — advice that would destroy the thread (#323). Restricted to recognized
    # mounting-hole faces so a large bore is never mislabeled a thread. Dogfood finding.
    try:
        mounting_hole_faces: set[str] = set()
        for feature in features:
            if feature.get("type") in {"mounting_hole", "mounting_hole_pattern"}:
                refs = feature.get("geometry_refs") or {}
                if isinstance(refs, dict):
                    mounting_hole_faces.update(refs.get("faces") or [])
        for core_feature in core_graph.get("features", []):
            if core_feature.get("type") != "thread":
                continue
            refs = core_feature.get("geometry_refs") or {}
            face_ids = set(refs.get("faces") or [])
            if not (face_ids & mounting_hole_faces):
                continue
            feat_counter += 1
            core_feature["id"] = f"feat_{feat_counter:03d}"
            features.append(core_feature)
    except Exception:
        pass

    feature_graph = {"format_version": "0.1.0", "features": features, "model_kind": resolved_kind}
    standard_part_summary = _standard_part_bom_summary(features)
    if standard_part_summary:
        feature_graph["metadata"] = {"standard_parts": standard_part_summary}
    if source_code:
        feature_graph = _enrich_feature_graph_with_source_params(source_code, feature_graph)
    return feature_graph


def _named_parts_from_feature_graph(feature_graph: dict[str, Any]) -> list[str]:
    """Extract the ordered list of named-part labels from a feature graph."""
    return [
        f["name"]
        for f in (feature_graph or {}).get("features", [])
        if _is_named_part_feature(f)
    ]


def _slim_feature_graph_for_response(feature_graph: dict[str, Any]) -> dict[str, Any]:
    """Return a token-lean copy of the feature graph for tool responses.

    The full graph (with every per-feature BREP face id) is persisted to
    ``graph/feature_graph.json`` and is reachable via aieng.agent_context /
    aieng.inspect_package. Echoing all of those face ids back on *every* build is
    the dominant token cost of a cad.execute_build123d response, and the agent
    never needs the raw face lists to decide the next step. This keeps what the
    agent actually uses — feature id/type/name, editable ``parameters``, intent,
    and the ``body`` ref — and collapses each ``geometry_refs.faces`` array to a
    ``face_count``. Does not mutate the input.
    """
    if not isinstance(feature_graph, dict):
        return feature_graph
    slim: dict[str, Any] = {k: v for k, v in feature_graph.items() if k != "features"}
    slim_features: list[Any] = []
    for feat in feature_graph.get("features", []) or []:
        if not isinstance(feat, dict):
            slim_features.append(feat)
            continue
        new_feat = {k: v for k, v in feat.items() if k != "geometry_refs"}
        refs = feat.get("geometry_refs")
        if isinstance(refs, dict):
            slim_refs = {k: v for k, v in refs.items() if k != "faces"}
            faces = refs.get("faces")
            if isinstance(faces, list):
                slim_refs["face_count"] = len(faces)
            new_feat["geometry_refs"] = slim_refs
        slim_features.append(new_feat)
    slim["features"] = slim_features
    return slim


def _available_named_parts_from_topology(topology_map: dict[str, Any]) -> list[str]:
    """Return all named solid/body labels in topology order."""
    return [
        str(entity["name"])
        for entity in (topology_map or {}).get("entities", [])
        if entity.get("type") == "solid" and entity.get("name")
    ]


# ── quantitative geometry report ───────────────────────────────────────────────
# The agent judges form badly from a blurry thumbnail but reasons well over
# numbers. This report converts "does it look right?" into deterministic signals
# the agent can self-correct against: part proportions, symmetry residuals, and
# a contact/gap matrix. Returned alongside the thumbnail on every build.

# Name-token pairs that signal a left/right mirror partner. Checked longest-first
# so `_fl`/`_fr` win over `_l`/`_r`.
_MIRROR_TOKEN_PAIRS: tuple[tuple[str, str], ...] = (
    ("_fl", "_fr"), ("_bl", "_br"),
    ("_lf", "_rf"), ("_lb", "_rb"),
    ("left", "right"),
    ("_l", "_r"),
)


def _mirror_partner_name(name: str) -> str | None:
    """Return the expected mirror-partner name for a part, or None.

    e.g. motor_pod_FL → motor_pod_FR, left_arm → right_arm.
    Direction-agnostic: maps either side to the other.
    """
    low = name.lower()
    for a, b in _MIRROR_TOKEN_PAIRS:
        if low.endswith(a):
            return name[: len(name) - len(a)] + b
        if low.endswith(b):
            return name[: len(name) - len(b)] + a
        # also handle mid-name "left"/"right"
        if a == "left" and "left" in low:
            return low.replace("left", "right")
        if a == "left" and "right" in low:
            return low.replace("right", "left")
    return None


def _bbox_metrics(bb: list[float]) -> tuple[tuple[float, float, float], tuple[float, float, float], float]:
    """Return (center, size, max_dim) for a 6-element bbox."""
    center = ((bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2)
    size = (bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2])
    return center, size, max(size)


def _bbox_volume(bb: list[float]) -> float:
    if len(bb) < 6:
        return 0.0
    return max(0.0, bb[3] - bb[0]) * max(0.0, bb[4] - bb[1]) * max(0.0, bb[5] - bb[2])


def _union_solid_bbox(topology_map: dict[str, Any]) -> list[float] | None:
    """Union AABB over ALL solids — the whole-model bounding box (#285).

    `topology_summary.bounding_box` previously used only the first solid, which
    under-reported any multi-body model (e.g. an L-bracket whose tall part is a
    later body). This returns the union so the summary reflects the entire model.
    """
    boxes = [
        e["bounding_box"]
        for e in (topology_map or {}).get("entities", [])
        if e.get("type") == "solid"
        and isinstance(e.get("bounding_box"), list)
        and len(e["bounding_box"]) == 6
    ]
    if not boxes:
        return None
    return [min(b[i] for b in boxes) for i in range(3)] + [max(b[i + 3] for b in boxes) for i in range(3)]


def _bbox_contains(outer: list[float], inner: list[float], tol: float = 1.0) -> bool:
    if len(outer) < 6 or len(inner) < 6:
        return False
    return (
        outer[0] - tol <= inner[0]
        and outer[1] - tol <= inner[1]
        and outer[2] - tol <= inner[2]
        and outer[3] + tol >= inner[3]
        and outer[4] + tol >= inner[4]
        and outer[5] + tol >= inner[5]
    )


def _bbox_relationship(bb1: list[float], bb2: list[float], tol: float = 0.5) -> dict[str, Any]:
    """Return conservative AABB spatial metrics for two solids."""
    axis_gaps: list[float] = []
    overlaps: list[float] = []
    for ax in range(3):
        lo1, hi1 = bb1[ax], bb1[ax + 3]
        lo2, hi2 = bb2[ax], bb2[ax + 3]
        if hi1 < lo2:
            axis_gaps.append(lo2 - hi1)
            overlaps.append(0.0)
        elif hi2 < lo1:
            axis_gaps.append(lo1 - hi2)
            overlaps.append(0.0)
        else:
            axis_gaps.append(0.0)
            overlaps.append(max(0.0, min(hi1, hi2) - max(lo1, lo2)))
    gap = sum(g * g for g in axis_gaps) ** 0.5
    overlap_volume = overlaps[0] * overlaps[1] * overlaps[2]
    vol1 = _bbox_volume(bb1)
    vol2 = _bbox_volume(bb2)
    smaller = min(v for v in (vol1, vol2) if v > 0) if vol1 > 0 or vol2 > 0 else 0.0
    ratio = overlap_volume / smaller if smaller > 0 else 0.0
    return {
        "gap_mm": gap,
        "axis_gaps": axis_gaps,
        "overlap_depths": overlaps,
        "overlap_volume": overlap_volume,
        "overlap_ratio_of_smaller": ratio,
        "deep_overlap": overlap_volume > 0 and ratio >= 0.10 and min(overlaps) > tol,
        "contains_1_in_2": _bbox_contains(bb2, bb1, tol=tol),
        "contains_2_in_1": _bbox_contains(bb1, bb2, tol=tol),
    }


def _solid_fill_ratio(entity: dict[str, Any]) -> float | None:
    bb = entity.get("bounding_box") if isinstance(entity, dict) else None
    volume = entity.get("volume") if isinstance(entity, dict) else None
    if not isinstance(bb, list) or not isinstance(volume, (int, float)):
        return None
    bvol = _bbox_volume(bb)
    if bvol <= 0:
        return None
    return max(0.0, min(1.0, float(volume) / bvol))


def _is_hollow_container(entity: dict[str, Any]) -> bool:
    ratio = _solid_fill_ratio(entity)
    return ratio is not None and ratio < 0.6


def _prioritize_geometry_rows(
    rows: list[dict[str, Any]],
    max_rows: int,
    preferred_parts: set[str],
    *,
    key: str,
) -> list[dict[str, Any]]:
    if len(rows) <= max_rows or not preferred_parts:
        return rows[:max_rows]

    preferred_lower = {p.lower() for p in preferred_parts if p}

    def row_matches(row: dict[str, Any]) -> bool:
        value = row.get(key)
        if isinstance(value, str):
            return value.lower() in preferred_lower
        if isinstance(value, list):
            return any(str(part).lower() in preferred_lower for part in value)
        return False

    selected: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for row in rows:
        if row_matches(row):
            selected.append(row)
            seen_ids.add(id(row))
            if len(selected) >= max_rows:
                return selected
    for row in rows:
        if id(row) in seen_ids:
            continue
        selected.append(row)
        if len(selected) >= max_rows:
            break
    return selected


# Solid bounding boxes are stored rounded to 4 decimals (_bbox_list in the runner).
_BBOX_ROUNDING_MM = 1e-4


def _compute_geometry_report(
    topology_map: dict[str, Any],
    max_parts: int = 14,
    preferred_parts: list[str] | set[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Produce a deterministic, agent-readable geometry report from topology.

    Sections:
      overall_bbox / overall_proportions  — model size + normalized H:W:D
      parts            — per-named-part dims, max-dim, ratio to largest part
      symmetry         — for detected left/right name pairs, size + mirror residual
      gaps             — each part's nearest-neighbour gap (touching vs floating)
    Every number is in millimetres unless noted. Designed to be small enough to
    travel in the MCP text response so the agent can cite specifics like
    "arm_len/torso_len = 0.42, too short".
    """
    preferred_part_names = {
        name
        for raw in (preferred_parts or [])
        if raw is not None and (name := str(raw).strip())
    }
    entities = (topology_map or {}).get("entities", [])
    solids = [
        e for e in entities
        if e.get("type") == "solid" and isinstance(e.get("bounding_box"), list)
        and len(e["bounding_box"]) == 6
    ]
    if not solids:
        return {"available": False, "reason": "no solids with bounding boxes in topology"}

    # Overall bbox (union of all solids)
    xs = [s["bounding_box"] for s in solids]
    ov = [
        min(b[0] for b in xs), min(b[1] for b in xs), min(b[2] for b in xs),
        max(b[3] for b in xs), max(b[4] for b in xs), max(b[5] for b in xs),
    ]
    ov_center, ov_size, ov_max = _bbox_metrics(ov)
    ov_max = ov_max or 1.0

    def _r(x: float, n: int = 2) -> float:
        return round(float(x), n)

    report: dict[str, Any] = {
        "available": True,
        "units": "mm",
        "part_count": len(solids),
        "overall_bbox": [_r(v) for v in ov],
        "overall_size": {"x": _r(ov_size[0]), "y": _r(ov_size[1]), "z": _r(ov_size[2])},
        "overall_proportions": {
            "x": _r(ov_size[0] / ov_max, 3),
            "y": _r(ov_size[1] / ov_max, 3),
            "z": _r(ov_size[2] / ov_max, 3),
            "note": "normalized so the largest overall dimension = 1.0",
        },
    }

    # Per-part metrics
    part_recs: list[dict[str, Any]] = []
    named: list[
        tuple[str, str, list[float], tuple[float, float, float], tuple[float, float, float], float, dict[str, Any]]
    ] = []
    largest_part_dim = max(_bbox_metrics(s["bounding_box"])[2] for s in solids) or 1.0
    for s in solids:
        name = s.get("name") or s.get("id")
        c, sz, mx = _bbox_metrics(s["bounding_box"])
        named.append((str(name), str(s.get("id") or name), s["bounding_box"], c, sz, mx, s))
        part_recs.append({
            "name": name,
            "size": {"x": _r(sz[0]), "y": _r(sz[1]), "z": _r(sz[2])},
            "max_dim": _r(mx),
            "ratio_to_largest": _r(mx / largest_part_dim, 3),
        })
    report["parts"] = _prioritize_geometry_rows(
        part_recs, max_parts, preferred_part_names, key="name"
    )
    if len(part_recs) > max_parts:
        report["parts_truncated"] = len(part_recs) - max_parts

    # Symmetry: match left/right name pairs, report size + mirror residuals.
    name_to_idx = {n.lower(): i for i, (n, *_rest) in enumerate(named)}
    symmetry: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for name, _body_id, _bb, c, sz, _mx, _entity in named:
        partner = _mirror_partner_name(name)
        if not partner:
            continue
        pidx = name_to_idx.get(partner.lower())
        if pidx is None:
            symmetry.append({
                "part": name,
                "expected_partner": partner,
                "status": "missing_partner",
                "note": (
                    f"{name}: guessed label '{partner}' not found. Verify design intent and "
                    "existing labels; the name alone does not establish a missing part."
                ),
            })
            continue
        key = tuple(sorted((name.lower(), partner.lower())))
        if key in seen_pairs:
            continue
        seen_pairs.add(key)
        _pn, _pbody_id, _pbb, pc, psz, _pmx, _pentity = named[pidx]
        # Size residual — mirror parts should be the same size.
        size_res = max(abs(sz[0] - psz[0]), abs(sz[1] - psz[1]), abs(sz[2] - psz[2]))
        # Mirror axis = the axis along which the two centers are most separated
        # (the symmetry plane is normal to it). Robust to a skewed global center
        # because it only looks at the pair. For a true mirror, the OTHER two
        # axes should align — that misalignment is the residual.
        seps = [abs(c[ax] - pc[ax]) for ax in range(3)]
        mirror_ax = max(range(3), key=lambda ax: seps[ax])
        align_res = max(seps[o] for o in range(3) if o != mirror_ax)
        # Tolerances are purely relative (2%) so the verdict does not depend on
        # the unit scale of the model; the old 1 mm floor accepted a 20%
        # mismatch on a 5 mm part. The tiny floor is only the 1e-4 mm rounding
        # quantum of the stored bounding boxes (below it residuals are noise).
        # Size and coincidence are judged against the PAIR's own size: the
        # largest part in the model let a 10 mm / 20 mm pair pass on a 1 m
        # model, and called two 10 mm parts 15 mm apart "coincident".
        # Alignment stays model-relative (where the pair sits in the model).
        pair_dim = max(_mx, _pmx)
        size_tol = max(_BBOX_ROUNDING_MM, pair_dim * 0.02)
        align_tol = max(_BBOX_ROUNDING_MM, ov_max * 0.02)
        coincident_tol = max(_BBOX_ROUNDING_MM, pair_dim * 0.02)
        rec = {
            "pair": [name, named[pidx][0]],
            "size_residual_mm": _r(size_res),
            "mirror_axis": "xyz"[mirror_ax],
            "mirror_separation_mm": _r(seps[mirror_ax]),
            "align_residual_mm": _r(align_res),
            "ok": bool(size_res < size_tol and align_res < align_tol),
        }
        if seps[mirror_ax] <= coincident_tol:
            # A pair sitting on top of each other has align_residual 0 on every
            # axis, which used to read as a perfect mirror. It is the classic
            # copy-paste typo (the side's coordinate was never negated).
            rec["ok"] = False
            rec["status"] = "coincident"
            rec["note"] = "left/right parts occupy the same place — mirror offset missing"
        symmetry.append(rec)
    if symmetry:
        report["symmetry"] = symmetry

    # Gap matrix: each part's nearest-neighbour approximate gap. Negative ⇒
    # overlapping/touching (good for an assembly); large positive ⇒ floating.
    if len(named) >= 2:
        gap_recs: list[dict[str, Any]] = []
        spatial_recs: list[dict[str, Any]] = []
        mean_size = sum(row[5] for row in named) / len(named)
        # Scale-invariant: "floating" = further from every other part than a
        # typical part is big. The former 50 mm floor meant no detached part of
        # a model under ~50 mm could ever be flagged, and the same geometry
        # changed verdict when expressed 10x larger.
        gap_threshold = mean_size
        contact_tol = max(2 * _BBOX_ROUNDING_MM, ov_max * 1e-6)
        for i, (name, _body_id, bb1, _c1, _s1, _m1, entity1) in enumerate(named):
            min_gap = float("inf")
            nearest = None
            for j, (n2, _body_id2, bb2, _c2, _s2, _m2, entity2) in enumerate(named):
                if i == j:
                    continue
                rel = _bbox_relationship(bb1, bb2)
                gap = rel["gap_mm"]
                if gap < min_gap:
                    min_gap = gap
                    nearest = n2
                if i < j:
                    container = None
                    relationship = None
                    if rel["contains_2_in_1"]:
                        container = entity1
                        relationship = f"{name} contains {n2}"
                    elif rel["contains_1_in_2"]:
                        container = entity2
                        relationship = f"{n2} contains {name}"
                    if relationship is not None and container is not None:
                        fill_ratio = _solid_fill_ratio(container)
                        hollow_known = _is_hollow_container(container)
                        spatial_recs.append({
                            "parts": [name, n2],
                            "status": "contained_in_hollow" if hollow_known else "contained",
                            "relationship": relationship,
                            "overlap_ratio_of_smaller": _r(rel["overlap_ratio_of_smaller"], 3),
                            "container_fill_ratio": _r(fill_ratio, 3) if fill_ratio is not None else None,
                            "note": (
                                "Contained inside a known hollow body; verify intentional internal packaging."
                                if hollow_known
                                else "One part is inside another solid's bounding box; likely buried or mispositioned."
                            ),
                        })
                    elif rel["deep_overlap"]:
                        spatial_recs.append({
                            "parts": [name, n2],
                            "status": "deep_overlap",
                            "overlap_ratio_of_smaller": _r(rel["overlap_ratio_of_smaller"], 3),
                            "overlap_depths_mm": [_r(v) for v in rel["overlap_depths"]],
                            "note": (
                                "Bounding boxes overlap in all axes; separate parts may be interpenetrating "
                                "or should be intentionally boolean-unioned/mated."
                            ),
                        })
            status = "touching" if min_gap <= contact_tol else ("floating" if min_gap > gap_threshold else "near")
            gap_recs.append({
                "part": name,
                "nearest": nearest,
                "gap_mm": _r(min_gap),
                "status": status,
            })
        report["gaps"] = _prioritize_geometry_rows(
            gap_recs, max_parts, preferred_part_names, key="part"
        )
        if len(gap_recs) > max_parts:
            report["gaps_truncated"] = len(gap_recs) - max_parts
        floating = [g["part"] for g in gap_recs if g["status"] == "floating"]
        # Always-present contact summary over ALL parts (not just the truncated
        # gaps list above) so the agent can confirm "everything touches / N
        # floating" even on large models where the per-part gaps are clipped.
        report["gaps_summary"] = {
            "touching": sum(1 for g in gap_recs if g["status"] == "touching"),
            "near": sum(1 for g in gap_recs if g["status"] == "near"),
            "floating": len(floating),
            "total": len(gap_recs),
        }
        if floating:
            report["floating_parts"] = floating
        if spatial_recs:
            report["spatial_relationships"] = _prioritize_geometry_rows(
                spatial_recs, max_parts, preferred_part_names, key="parts"
            )
            if len(spatial_recs) > max_parts:
                report["spatial_relationships_truncated"] = len(spatial_recs) - max_parts
        report["spatial_summary"] = {
            "deep_overlaps": sum(1 for r in spatial_recs if r["status"] == "deep_overlap"),
            "containments": sum(1 for r in spatial_recs if r["status"] == "contained"),
            "contained_in_hollow": sum(1 for r in spatial_recs if r["status"] == "contained_in_hollow"),
            "total": len(spatial_recs),
        }

    return report


# Response detail and exact build123d execution cache helpers.

def _normalize_response_detail(value: Any) -> str:
    detail = str(value or "full").strip().lower()
    return detail if detail in {"compact", "full"} else "full"


def _should_render_thumbnail(payload_or_flag: Any, response_detail: str) -> bool:
    """Render the 4-view contact sheet unless the caller passed `thumbnail: false`.

    Compact responses keep it too. The image is the agent's only way to SEE the
    geometry and costs ~300 image tokens at 480 px, less than the slim feature
    graph compact mode drops. Compact used to omit it, and since agents follow
    the advice to iterate in compact mode, measured trials never received one.
    External ablations put the visual check among the largest single gains in
    agentic CAD (CADSmith arXiv 2603.26512; arXiv 2605.17448, 0 -> 7 views).
    """
    if isinstance(payload_or_flag, dict) and "thumbnail" in payload_or_flag:
        return bool(payload_or_flag.get("thumbnail"))
    if isinstance(payload_or_flag, bool):
        return payload_or_flag
    return True


def _feature_graph_field(feature_graph: dict[str, Any], response_detail: str) -> dict[str, Any]:
    """The `feature_graph` entry of a CAD response: absent in compact mode.

    Even slimmed it was the largest field of a compact build/edit response
    (~5.7k characters on the bracket). It is persisted and served by
    cad.list_editable_parameters and aieng.agent_context, and the response keeps
    its `editable_parameters` summary; every verdict field stays.
    """
    if response_detail == "compact":
        return {}
    return {"feature_graph": _slim_feature_graph_for_response(feature_graph)}


def _symmetry_advisories(report: dict[str, Any]) -> list[str]:
    return [
        item["note"] for item in report.get("symmetry", [])
        if item.get("status") == "missing_partner"
    ]


def _geometry_report_summary(report: dict[str, Any]) -> str:
    if not report or not report.get("available"):
        reason = report.get("reason", "no report") if isinstance(report, dict) else "no report"
        return f"geometry unavailable: {reason}"
    size = report.get("overall_size") if isinstance(report.get("overall_size"), dict) else {}
    proportions = report.get("overall_proportions") if isinstance(report.get("overall_proportions"), dict) else {}
    gaps = report.get("gaps_summary") if isinstance(report.get("gaps_summary"), dict) else {}
    spatial = report.get("spatial_summary") if isinstance(report.get("spatial_summary"), dict) else {}
    symmetry_issues = sum(item.get("ok") is False for item in report.get("symmetry", []))
    advisories = _symmetry_advisories(report)
    # A pin seated in its bore overlaps by box too, so this is a prompt to check, not a defect.
    bbox_overlaps = spatial.get("deep_overlaps", 0) + spatial.get("containments", 0)
    return (
        "geometry: "
        f"{report.get('part_count', 0)} part(s), "
        f"size={size.get('x', '?')}x{size.get('y', '?')}x{size.get('z', '?')} mm, "
        f"proportions={proportions.get('x', '?')}/{proportions.get('y', '?')}/{proportions.get('z', '?')}, "
        f"floating={gaps.get('floating', 0)}, "
        f"symmetry_issues={symmetry_issues}, "
        f"bbox_overlaps={bbox_overlaps}"
        + (" (boxes only; cad.validate_targets no_interference tests the shapes)" if bbox_overlaps else "")
        + (" Advisory: " + " ".join(advisories) if advisories else "")
    )


def _geometry_report_for_response(report: dict[str, Any], response_detail: str) -> dict[str, Any] | str:
    if response_detail == "compact":
        return _geometry_report_summary(report)
    return report


def _drop_edit_repeats(result: dict[str, Any]) -> dict[str, Any]:
    """Return a compact edit response that states each verdict and count once.

    ``last_edit_diff`` is stored with the verdicts the response also carries, and
    ``geometry_verification`` holds the counts of ``topology_change``. Only equal
    values go, so a survival check of the referenced faces stays. Parts that
    changed alike share one ``changed`` record, with their names in ``parts``.
    """
    if result.get("response_detail") != "compact":
        return result
    out = dict(result)
    verification = result.get("geometry_verification")
    if isinstance(verification, dict):
        change = verification.get("topology_change") or {}
        repeats = set()
        if change and change == result.get("topology_change"):
            repeats.add("topology_change")
        if verification.get("face_edge_survival") == change.get("entity_id_changes"):
            repeats.add("face_edge_survival")
        out["geometry_verification"] = {k: v for k, v in verification.items() if k not in repeats}
    diff = result.get("last_edit_diff")
    if isinstance(diff, dict):
        shown = ("regression_diff", "critique_diff", "geometry_verification")
        out["last_edit_diff"] = {
            k: v for k, v in diff.items() if not (k in shown and v == result.get(k))
        }
    regression = result.get("regression_diff")
    if isinstance(regression, dict) and regression.get("changed"):
        out["regression_diff"] = _group_changed_parts(regression)
        collateral = regression.get("collateral_parts")
        if collateral and isinstance(diff, dict) and diff.get("unexpected_parts") == collateral:
            out["last_edit_diff"].pop("unexpected_parts")
    return out


def _group_changed_parts(regression: dict[str, Any]) -> dict[str, Any]:
    """Name parts that changed by the same amounts together, and collateral parts once."""
    groups: dict[str, tuple[list[str], dict[str, Any]]] = {}
    for record in regression["changed"]:
        amounts = {k: v for k, v in record.items() if k != "part"}
        groups.setdefault(json.dumps(amounts, sort_keys=True), ([], amounts))[0].append(record["part"])
    out = {**regression, "changed": [
        {"part": parts[0], **amounts} if len(parts) == 1 else {"parts": parts, **amounts}
        for parts, amounts in groups.values()
    ]}
    collateral = regression.get("collateral_parts") or []
    if len(collateral) > 1:
        out["headline"] = str(regression.get("headline", "")).replace(
            f": {', '.join(collateral)}.", " (see collateral_parts).")
    return out


_BUILD123D_CACHE_FORMAT_VERSION = "6"
def _parse_cache_env(key: str, default: int) -> int:
    try:
        return int(os.environ[key])
    except (ValueError, KeyError):
        return default


_BUILD123D_CACHE_MAX_ENTRIES = _parse_cache_env("AIENG_CACHE_MAX_ENTRIES", 64)
_BUILD123D_CACHE_MAX_BYTES = _parse_cache_env("AIENG_CACHE_MAX_BYTES", 512 * 1024 * 1024)
# Grace seconds added to FileLock timeout so followers can wait through the
# build + post-build work (feature graph, geometry report, cache write/prune)
# that the lock holder performs after _execute_build123d_code returns.
_BUILD123D_CACHE_LOCK_GRACE_SECONDS = 30


def _package_version(name: str) -> str:
    try:
        return importlib_metadata.version(name)
    except importlib_metadata.PackageNotFoundError:
        return "not-installed"
    except Exception:
        return "unknown"


def _build123d_cache_versions() -> dict[str, str]:
    return {
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "build123d": _package_version("build123d"),
        "ocp": _package_version("ocp"),
        "cadquery-ocp": _package_version("cadquery-ocp"),
    }


_STEP_LABELS_SURVIVE_ROUNDTRIP: bool | None = None


def _step_roundtrip_preserves_labels() -> bool:
    """Check whether build123d preserves part labels and colors through STEP export/import.

    Cached per-process so the probe runs at most once. Returns ``False`` when
    build123d is unavailable or the roundtrip drops either labels or colors,
    because append-mode STEP prefix-reuse must not silently lose per-body color.
    """
    global _STEP_LABELS_SURVIVE_ROUNDTRIP
    if _STEP_LABELS_SURVIVE_ROUNDTRIP is not None:
        return _STEP_LABELS_SURVIVE_ROUNDTRIP
    try:
        import build123d as b3d
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "probe.step"
            left = b3d.Box(10, 10, 10)
            left.label = "aieng_probe_left"
            left.color = b3d.Color(1, 0, 0)
            right = b3d.Box(10, 10, 10)
            right = right.translate((20, 0, 0))
            right.label = "aieng_probe_right"
            right.color = b3d.Color(0, 1, 0)
            probe = b3d.Compound(children=[left, right])
            b3d.export_step(probe, str(path))
            imported = b3d.import_step(str(path))
            imported_children = list(getattr(imported, "children", None) or [])
            imported_labels = {getattr(child, "label", "") for child in imported_children}
            labels_ok = {
                "aieng_probe_left",
                "aieng_probe_right",
            }.issubset(imported_labels)

            def _color_of(part):
                c = getattr(part, "color", None)
                if c is None:
                    return None
                if isinstance(c, (tuple, list)) and len(c) >= 3:
                    return tuple(round(float(c[i]), 3) for i in range(3))
                try:
                    t = tuple(c)
                    if len(t) >= 3:
                        return tuple(round(float(t[i]), 3) for i in range(3))
                except Exception:
                    pass
                return None

            imported_colors = {
                getattr(child, "label", ""): _color_of(child)
                for child in imported_children
            }
            colors_ok = (
                imported_colors.get("aieng_probe_left") == (1.0, 0.0, 0.0)
                and imported_colors.get("aieng_probe_right") == (0.0, 1.0, 0.0)
            )
            _STEP_LABELS_SURVIVE_ROUNDTRIP = labels_ok and colors_ok
    except Exception:
        _STEP_LABELS_SURVIVE_ROUNDTRIP = False
    return _STEP_LABELS_SURVIVE_ROUNDTRIP


def _build123d_cache_key(*, code: str, mode: str, model_kind: str) -> tuple[str, dict[str, Any]]:
    material = {
        "cache_format_version": _BUILD123D_CACHE_FORMAT_VERSION,
        "executor": "build123d_streaming",
        "mode": mode,
        "model_kind": model_kind,
        "code_sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
        # The injected helpers live in the runner template, so the same user code
        # builds different geometry when a helper changes. Without this, a cache
        # entry written by an older helper is served as current indefinitely.
        "runner_template_sha256": _RUNNER_TEMPLATE_SHA256,
        "versions": _build123d_cache_versions(),
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest(), material


def _build123d_cache_root(settings: Any) -> Path:
    return Path(settings.data_root) / "cache" / "build123d"


def _ensure_build123d_cache_root(settings: Any) -> Path:
    root = _build123d_cache_root(settings)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _cache_entry_size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def _prune_build123d_cache(root: Path) -> None:
    try:
        entries = [p for p in root.iterdir() if p.is_dir() and not p.name.endswith(".tmp")]
    except OSError:
        return
    if not entries:
        return
    sized = [(p, _cache_entry_size(p)) for p in entries]
    total = sum(size for _p, size in sized)
    if len(sized) <= _BUILD123D_CACHE_MAX_ENTRIES and total <= _BUILD123D_CACHE_MAX_BYTES:
        return

    def _mtime(path: Path) -> float:
        marker = path / ".complete"
        try:
            return marker.stat().st_mtime
        except OSError:
            pass
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    for entry, size in sorted(sized, key=lambda item: _mtime(item[0])):
        if len(sized) <= _BUILD123D_CACHE_MAX_ENTRIES and total <= _BUILD123D_CACHE_MAX_BYTES:
            break
        shutil.rmtree(entry, ignore_errors=True)
        total -= size
        sized = [(p, s) for p, s in sized if p != entry]


_CACHE_REQUIRED_FILES = {
    "metadata.json",
    "generated.step",
    "preview.stl",
    "topology_map.json",
    "feature_graph.json",
    "geometry_report.json",
}


def _read_build123d_cache(settings: Any, cache_key: str) -> dict[str, Any] | None:
    """Read a cached build123d result, validating integrity.

    Verifies that all required artifact files exist and that the metadata
    cache_key and cache_format_version match. Incomplete or corrupt entries
    are treated as misses and removed so they do not poison future lookups.
    """
    entry = _build123d_cache_root(settings) / cache_key
    if not (entry / ".complete").exists():
        return None
    try:
        # Integrity: every required file must be present and readable.
        missing = [name for name in _CACHE_REQUIRED_FILES if not (entry / name).is_file()]
        if missing:
            shutil.rmtree(entry, ignore_errors=True)
            return None

        meta = json.loads((entry / "metadata.json").read_text(encoding="utf-8"))
        if meta.get("cache_key") != cache_key:
            shutil.rmtree(entry, ignore_errors=True)
            return None
        if meta.get("cache_format_version") != _BUILD123D_CACHE_FORMAT_VERSION:
            shutil.rmtree(entry, ignore_errors=True)
            return None

        return {
            "step_bytes": (entry / "generated.step").read_bytes(),
            "stl_bytes": (entry / "preview.stl").read_bytes(),
            "glb_bytes": (entry / "preview.glb").read_bytes() if (entry / "preview.glb").exists() else b"",
            "topology_map": json.loads((entry / "topology_map.json").read_text(encoding="utf-8")),
            "feature_graph": json.loads((entry / "feature_graph.json").read_text(encoding="utf-8")),
            "geometry_report": json.loads((entry / "geometry_report.json").read_text(encoding="utf-8")),
            "mesh_meta": (
                json.loads((entry / "mesh_meta.json").read_text(encoding="utf-8"))
                if (entry / "mesh_meta.json").exists()
                else None
            ),
        }
    except Exception:
        shutil.rmtree(entry, ignore_errors=True)
        return None


def _write_build123d_cache(
    settings: Any,
    cache_key: str,
    key_material: dict[str, Any],
    *,
    step_bytes: bytes,
    stl_bytes: bytes,
    glb_bytes: bytes,
    topology_map: dict[str, Any],
    feature_graph: dict[str, Any],
    geometry_report: dict[str, Any],
    mesh_meta: Any,
    _already_locked: bool = False,
) -> None:
    """Write a build123d result to the cache with per-key locking and atomic promotion.

    Uses filelock so concurrent identical requests serialize writes. Writes to a
    temporary directory first, then renames atomically so readers never observe
    partial artifacts.

    Pass ``_already_locked=True`` when the caller already holds the per-key lock
    (e.g. inside ``_execute_build123d_cached``) to avoid reentrant-deadlock.
    """
    if not step_bytes:
        return
    root = _ensure_build123d_cache_root(settings)
    entry = root / cache_key

    def _do_write() -> None:
        if (entry / ".complete").exists():
            return
        # Atomic write: build in a temp sibling directory, then rename.
        tmp_entry = root / (cache_key + ".tmp")
        shutil.rmtree(tmp_entry, ignore_errors=True)
        tmp_entry.mkdir(parents=True, exist_ok=True)

        metadata = {
            "cache_key": cache_key,
            "cache_format_version": _BUILD123D_CACHE_FORMAT_VERSION,
            "created_at": time.time(),
            "key_material": key_material,
        }
        (tmp_entry / "metadata.json").write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
        (tmp_entry / "generated.step").write_bytes(step_bytes)
        (tmp_entry / "preview.stl").write_bytes(stl_bytes or b"")
        if glb_bytes:
            (tmp_entry / "preview.glb").write_bytes(glb_bytes)
        (tmp_entry / "topology_map.json").write_text(json.dumps(topology_map, indent=2), encoding="utf-8")
        (tmp_entry / "feature_graph.json").write_text(json.dumps(feature_graph, indent=2), encoding="utf-8")
        (tmp_entry / "geometry_report.json").write_text(json.dumps(geometry_report, indent=2), encoding="utf-8")
        if mesh_meta is not None:
            (tmp_entry / "mesh_meta.json").write_text(json.dumps(mesh_meta, indent=2), encoding="utf-8")
        (tmp_entry / ".complete").write_text("ok", encoding="utf-8")

        replace_file(tmp_entry, entry)
        _prune_build123d_cache(root)

    try:
        if _already_locked:
            _do_write()
        else:
            lock_path = str(entry) + ".lock"
            with FileLock(lock_path, timeout=30):
                _do_write()
    except Exception:
        # Only clean up the temp directory; do NOT delete a finalized entry
        # that may have been valid before this write attempt.
        shutil.rmtree(root / (cache_key + ".tmp"), ignore_errors=True)


def _execute_build123d_cached(
    settings: Any,
    code: str,
    *,
    mode: str = "replace",
    model_kind: str = "auto",
    timeout: int = 60,
    **inputs: Any,
) -> dict[str, Any]:
    """Execute build123d code with exact-content caching (shared by all mutation paths).

    Checks the content-addressed cache first; on a miss, runs the non-streaming
    executor, computes the feature graph and geometry report, writes the result
    to cache, and returns everything the caller needs.

    Returns a dict with keys:
      step_bytes, stl_bytes, glb_bytes, topo, feature_graph, geometry_report,
      mesh_meta, cache_hit
    """
    cache_key, cache_key_material = _build123d_cache_key(
        code=code, mode=mode, model_kind=model_kind,
    )
    cached = _read_build123d_cache(settings, cache_key)
    if cached is not None:
        topo = cached["topology_map"]
        mesh_meta = topo.pop("_mesh_meta", None) if isinstance(topo, dict) else None
        # Restore mesh_meta from cache if it was stored separately.
        if mesh_meta is None and cached.get("mesh_meta") is not None:
            mesh_meta = cached["mesh_meta"]
        return {
            "step_bytes": cached["step_bytes"],
            "stl_bytes": cached["stl_bytes"],
            "glb_bytes": cached["glb_bytes"],
            "topo": topo,
            "feature_graph": cached["feature_graph"],
            # Recomputed, not read back: it is a cheap pure function of topo, and
            # a stored copy is frozen at whatever the report logic was then.
            "geometry_report": _compute_geometry_report(topo),
            "mesh_meta": mesh_meta,
            "cache_hit": True,
        }

    # Double-checked locking: acquire per-key lock and re-check cache so only
    # one thread pays the build123d execution cost for a given cache key.
    root = _ensure_build123d_cache_root(settings)
    entry = root / cache_key
    lock_path = str(entry) + ".lock"
    with FileLock(lock_path, timeout=timeout + _BUILD123D_CACHE_LOCK_GRACE_SECONDS):
        cached = _read_build123d_cache(settings, cache_key)
        if cached is not None:
            topo = cached["topology_map"]
            mesh_meta = topo.pop("_mesh_meta", None) if isinstance(topo, dict) else None
            if mesh_meta is None and cached.get("mesh_meta") is not None:
                mesh_meta = cached["mesh_meta"]
            return {
                "step_bytes": cached["step_bytes"],
                "stl_bytes": cached["stl_bytes"],
                "glb_bytes": cached["glb_bytes"],
                "topo": topo,
                "feature_graph": cached["feature_graph"],
                # Recomputed, not read back: it is a cheap pure function of topo, and
            # a stored copy is frozen at whatever the report logic was then.
            "geometry_report": _compute_geometry_report(topo),
                "mesh_meta": mesh_meta,
                "cache_hit": True,
            }

        step_bytes, stl_bytes, glb_bytes, topo, mesh_meta = _execute_build123d_code(
            code, timeout=timeout, **inputs,
        )
        feature_graph = _topology_to_feature_graph(
            topo, source_code=code, model_kind=model_kind,
        )
        geometry_report = _compute_geometry_report(topo)
        _write_build123d_cache(
            settings,
            cache_key,
            cache_key_material,
            step_bytes=step_bytes,
            stl_bytes=stl_bytes or b"",
            glb_bytes=glb_bytes or b"",
            topology_map=topo,
            feature_graph=feature_graph,
            geometry_report=geometry_report,
            mesh_meta=mesh_meta,
            _already_locked=True,
        )
    return {
        "step_bytes": step_bytes,
        "stl_bytes": stl_bytes,
        "glb_bytes": glb_bytes,
        "topo": topo,
        "feature_graph": feature_graph,
        "geometry_report": geometry_report,
        "mesh_meta": mesh_meta,
        "cache_hit": False,
    }


_INVALID_SOLID_WARNINGS = {
    "new": (
        "This change left an invalid solid (OpenCASCADE check). It may have removed or added the wrong "
        "material, even if meshing succeeds. Undo it, then try another position, size or construction "
        "until this warning is gone."
    ),
    "inherited": (
        "The solid is invalid (OpenCASCADE check), and it already was before this change. Later cuts, "
        "joins and meshes may be wrong. Repair the original part or undo the change that broke it."
    ),
}


def _add_build_notes(result: dict[str, Any], mesh_meta: Any) -> None:
    """Report what the runner recorded about this build beside the geometry.

    Helper substitutions (clamped radius, skipped fillet, degraded blend) say what
    was built instead of what was asked. An invalid solid is a warning.
    """
    if not isinstance(mesh_meta, dict):
        return
    adjustments = mesh_meta.get("helper_adjustments")
    if isinstance(adjustments, list) and (adjustments := [a for a in adjustments if isinstance(a, dict)]):
        result["helper_adjustments"] = adjustments
    if isinstance(apart := mesh_meta.get("parts_in_pieces"), dict) and apart:
        shown = ", ".join(f"{name} ({count} solids)" for name, count in list(apart.items())[:6])
        result["warnings"] = [
            *(result.get("warnings") or []),
            f"In several separate pieces: {shown}{' and more' if len(apart) > 6 else ''}. Where one piece is meant, a cut "
            "went right through or the shapes do not overlap: fix it, or the part falls apart when it is made."]
    if isinstance(missed := mesh_meta.get("missed_cuts"), list) and missed:
        def reach(box: list[float]) -> str:
            return ", ".join(f"{axis} {box[i]:g} to {box[i + 3]:g}" for i, axis in enumerate("XYZ"))

        cutter, body = missed[0]
        result["warnings"] = [
            *(result.get("warnings") or []),
            f"{len(missed)} cut{'s' if len(missed) > 1 else ''} took nothing away, so a hole or pocket is probably missing. "
            f"The {'first ' if len(missed) > 1 else ''}cutter reaches {reach(cutter)}; it was cut from a body within {reach(body)}. Correct its place."]
    if warning := _INVALID_SOLID_WARNINGS.get(mesh_meta.get("invalid_solid")):
        result["warnings"] = [*(result.get("warnings") or []), warning]
    elif mesh_meta.get("boolean_validity_changed"):
        result["warnings"] = [
            *(result.get("warnings") or []),
            "The result failed the OpenCASCADE validity check before a Boolean operation but passes "
            "now. The operation may have widened tolerances without repairing the geometry. "
            "Check the material added or removed before relying on this result.",
        ]


def _finish_execute_build123d_response(
    *,
    settings: Any,
    project_id: str,
    project: dict[str, Any],
    payload: dict[str, Any],
    code: str,
    mode: str,
    used_base: bool,
    prior_named_parts: list[str],
    step_bytes: bytes,
    stl_bytes: bytes,
    glb_bytes: bytes,
    topo: dict[str, Any],
    feature_graph: dict[str, Any],
    mesh_meta: Any,
    geometry_report_full: dict[str, Any],
    write_files: bool,
    response_detail: str,
    cache_hit: bool,
    emit: Callable[[dict[str, Any]], None],
    pkg_path: Path | None,
    check_revision: Callable[[], dict[str, str] | None],
    critique_diff: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from .project_io import resolve_project_path

    face_count = sum(1 for e in topo.get("entities", []) if e.get("type") == "face")
    feature_count = len(feature_graph.get("features", []))
    written: list[str] = []
    if write_files and step_bytes:
        emit({"phase": "writing"})
        if pkg_path is None:
            from .main import project_dir, save_project as _save_project

            pkg_name = f"{project_id}.aieng"
            pkg_path = project_dir(settings, project_id) / pkg_name
            project["aieng_file"] = pkg_name
            _save_project(settings, project)

        with FileLock(str(pkg_path) + ".lock", timeout=30):
            if error := check_revision():
                return error
            snapshot_record = before_edit(settings, project_id, "cad.execute_build123d")
            previous, handoff_warnings = _write_cad_artifacts(
                aieng_root=settings.aieng_root,
                edit_tool="cad.execute_build123d",
                pkg_path=pkg_path,
                step_bytes=step_bytes,
                stl_bytes=stl_bytes or b"",
                topology_map=topo,
                feature_graph=feature_graph,
                generated_code=code,
                glb_bytes=glb_bytes,
            )
            edit_diff = _write_last_edit_diff(
                pkg_path, tool="cad.execute_build123d", previous=previous, topology=topo,
                critique_diff=critique_diff,
            )
            record_undo(settings, project_id, snapshot_record)

        try:
            from .main import save_project as _save_project2, now_iso as _now_iso

            project["status"] = "viewer_ready_glb" if glb_bytes else "viewer_ready_stl"
            req_name = str(payload.get("name") or "").strip()
            if req_name:
                project["name"] = req_name
            project["updated_at"] = _now_iso()
            _save_project2(settings, project)
        except Exception:
            pass

        _publish_preview_to_viewer(settings, project_id, project, glb_bytes, stl_bytes)
        written = [
            "geometry/generated.step",
            "geometry/preview.stl",
            "geometry/topology_map.json",
            "graph/feature_graph.json",
            "geometry/source.py",
        ]
        if glb_bytes:
            written.append("geometry/preview.glb")

    solid = next((e for e in topo.get("entities", []) if e.get("type") == "solid"), None)
    named_parts = _named_parts_from_feature_graph(feature_graph)
    parts_added = [p for p in named_parts if p not in prior_named_parts]
    geometry_report_for_response = (
        _compute_geometry_report(topo, preferred_parts=parts_added)
        if parts_added else geometry_report_full
    )
    assembly_feedback = (
        _start_assembly_feedback(settings, project_id, topo, step_bytes) if written else None
    )
    result: dict[str, Any] = {
        "status": "ok",
        "schema_version": "0.1",
        "project_id": project_id,
        "backend": "build123d",
        "mode": mode,
        "used_base": used_base,
        "cache_hit": cache_hit,
        "response_detail": response_detail,
        "named_parts": named_parts,
        "parts_added": parts_added,
        **_parts_joined(topo, prior_named_parts),
        "topology_summary": {
            "face_count": face_count,
            "feature_count": feature_count,
            "bounding_box": _union_solid_bbox(topo),
        },
        **_feature_graph_field(feature_graph, response_detail),
        "geometry_report": _geometry_report_for_response(geometry_report_for_response, response_detail),
        "geometry_report_summary": _geometry_report_summary(geometry_report_for_response),
        "modeling_fidelity": _fidelity_brief(topo, feature_graph),
        "editable_parameters": _editable_parameters_brief(feature_graph),
        "written_artifacts": written,
        **({"warnings": handoff_warnings} if written and handoff_warnings else {}),
        **({"last_edit_diff": edit_diff} if written else {}),
        "write_files": write_files,
        "preview_url": f"/api/projects/{project_id}/cad-preview" if written else None,
        "preview_format": ("glb" if glb_bytes else "stl") if written else None,
        "mesh_meta": mesh_meta,
    }
    if critique_diff is not None:
        result["critique_diff"] = critique_diff
    _add_build_notes(result, mesh_meta)
    if _should_render_thumbnail(payload, response_detail):
        face_colors = _build_face_colors_from_mesh_meta(mesh_meta)
        ref_aieng_file = project.get("aieng_file")
        ref_pkg = resolve_project_path(settings, project_id, ref_aieng_file) if ref_aieng_file else None
        thumb = render_mesh_thumbnail(
            stl_bytes or b"",
            face_colors=face_colors,
            reference_image_bytes=_read_reference_image_bytes(ref_pkg),
        )
        if thumb:
            result["thumbnail_png_base64"] = thumb
    if not written and not result.get("thumbnail_png_base64"):
        result["preview_note"] = "No proposal image was generated. The saved model is unchanged."
    if assembly_feedback:
        result.update(assembly_feedback())
    return result


# Geometry regression diff: a parametric edit or rebuild is supposed to change
# one thing. Compare before/after topology by named part so collateral changes
# are visible instead of silently shipping.
def _solids_by_name(topology_map: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Collect per-part signals, falling back to solid ID for unnamed solids."""
    face_boxes: dict[str, list[tuple[float, ...]]] = {}
    for face in (topology_map or {}).get("entities", []):
        if face.get("type") != "face" or not face.get("body_id"):
            continue
        box = face.get("bounding_box")
        if isinstance(box, list) and len(box) == 6 and all(
            isinstance(v, (int, float)) and math.isfinite(v) for v in box
        ):
            face_boxes.setdefault(face["body_id"], []).append(tuple(box))

    out: dict[str, dict[str, Any]] = {}
    for e in (topology_map or {}).get("entities", []):
        if e.get("type") != "solid":
            continue
        bb = e.get("bounding_box")
        if not isinstance(bb, list) or len(bb) != 6:
            continue
        key = e.get("name") or e.get("id")
        if key:
            vol = e.get("volume")
            area = e.get("area")
            out[str(key)] = {
                "bbox": bb,
                "face_boxes": face_boxes.get(e.get("id"), []),
                "volume": float(vol) if isinstance(vol, (int, float)) else None,
                "area": float(area) if isinstance(area, (int, float)) else None,
            }
    return out


def _face_layout_changed(
    before: list[tuple[float, ...]], after: list[tuple[float, ...]], eps_mm: float
) -> bool:
    # Missing or differently split faces alone aren't evidence of relocation.
    if not before or len(before) != len(after):
        return False

    # Compare both ways without relying on face IDs or sorting nearly tied
    # coordinates. Exact matches need no tolerance search on stable rebuilds.
    a, b = set(before), set(after)
    for source, target in ((a, b), (b, a)):
        for box in source - target:
            if not any(
                all(abs(x - y) <= eps_mm for x, y in zip(box, candidate))
                for candidate in target
            ):
                return True
    return False


def _mate_links(topology: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Keep only unambiguous named leaves, including potential drivers."""
    links = {}
    seen = set()
    for body in topology.get("entities", []):
        if body.get("type") != "solid":
            continue
        name = body.get("name") or body.get("id")
        if name in seen:
            links.pop(name, None)
        elif body.get("name") and not body.get("assembly"):
            mate = body.get("mate_concentric_flush")
            links[name] = mate if isinstance(mate, dict) else {}
        seen.add(name)
    return links


def _verified_follow(old: dict, new: dict, a: dict, b: dict) -> bool:
    signature = old.get("inputs")
    if not isinstance(signature, str) or not re.fullmatch("[0-9a-f]{64}", signature):
        return False
    if new.get("inputs") != signature or old.get("fixed") != new.get("fixed"):
        return False
    seats = old.get("seat"), new.get("seat")
    for seat in seats:
        if not isinstance(seat, list) or len(seat) != 3 or not all(
            isinstance(v, (int, float)) and math.isfinite(v) for v in seat
        ):
            return False
    delta = [y - x for x, y in zip(*seats)]
    if not all(a[k] is not None and a[k] == b[k] for k in ("area", "volume")):
        return False
    if not a["face_boxes"] or len(a["face_boxes"]) != len(b["face_boxes"]):
        return False
    # Cross-check the evidence against the saved topology, rounded to four
    # decimal places. A changed face order is conservatively unverified.
    return max(map(abs, delta)) > 1e-4 and all(
        abs(y - x - d) <= 0.00011
        for left, right in zip([a["bbox"], *a["face_boxes"]], [b["bbox"], *b["face_boxes"]])
        for x, y, d in zip(left, right, delta * 2)
    )


def _diff_topology(
    before: dict[str, Any],
    after: dict[str, Any],
    expected_parts: set[str] | None = None,
    eps_mm: float = 0.05,
    rel_eps_pct: float = 0.5,
    *,
    parameter_edit: bool = False,
) -> dict[str, Any]:
    """Diff two topology maps by named part.

    Reports, per named part: bbox size delta (per axis), center shift, volume /
    surface-area relative deltas, and whether it changed. Parts present only
    before/after are listed as removed/added.

    In addition to bbox size/center changes beyond ``eps_mm``, check volume
    and area changes beyond ``rel_eps_pct`` and face relocations beyond
    ``eps_mm`` where available. Moving holes can preserve all solid metrics.

    ``expected_parts`` is the set of part names the caller intended to affect
    (e.g. the edited feature's part, or all parts for a global constant). Any
    changed part NOT in that set is flagged as `collateral` — a likely
    regression. Parameter edits also allow verified translations following
    changed expected parts. With no expected set, no collateral judgment is made.
    """
    def _parts(topology: dict[str, Any]) -> dict[str, dict[str, Any]]:
        # An assembly changes with each of its parts, so it is no part of its own here.
        assemblies = {e.get("name") for e in (topology or {}).get("entities", []) if e.get("assembly")}
        return {name: record for name, record in _solids_by_name(topology).items()
                if name not in assemblies or name in (expected_parts or ())}

    a, b = _parts(before), _parts(after)

    def _r(x: float) -> float:
        return round(float(x), 2)

    def _rel_pct(va: float | None, vb: float | None) -> float | None:
        """Absolute percent change of vb vs va, or None if either is missing."""
        if va is None or vb is None:
            return None
        return abs(vb - va) / max(abs(va), 1e-9) * 100.0

    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))

    changed: list[dict[str, Any]] = []
    unchanged: list[str] = []
    internal_only: list[str] = []
    for name in sorted(set(a) & set(b)):
        rec_a, rec_b = a[name], b[name]
        box_a, box_b = rec_a["bbox"], rec_b["bbox"]
        _ca, sa, _ma = _bbox_metrics(box_a)
        _cb, sb, _mb = _bbox_metrics(box_b)
        size_delta = (sb[0] - sa[0], sb[1] - sa[1], sb[2] - sa[2])
        center_shift = (
            (box_b[0] + box_b[3]) / 2 - (box_a[0] + box_a[3]) / 2,
            (box_b[1] + box_b[4]) / 2 - (box_a[1] + box_a[4]) / 2,
            (box_b[2] + box_b[5]) / 2 - (box_a[2] + box_a[5]) / 2,
        )
        bbox_change = max(abs(v) for v in (*size_delta, *center_shift))

        vol_delta_pct = _rel_pct(rec_a.get("volume"), rec_b.get("volume"))
        area_delta_pct = _rel_pct(rec_a.get("area"), rec_b.get("area"))
        internal_change = bool(
            (vol_delta_pct is not None and vol_delta_pct > rel_eps_pct)
            or (area_delta_pct is not None and area_delta_pct > rel_eps_pct)
            or (bbox_change <= eps_mm and _face_layout_changed(
                rec_a["face_boxes"], rec_b["face_boxes"], eps_mm
            ))
        )

        if bbox_change <= eps_mm and not internal_change:
            unchanged.append(name)
            continue
        rec: dict[str, Any] = {
            "part": name,
            "size_delta_mm": {"x": _r(size_delta[0]), "y": _r(size_delta[1]), "z": _r(size_delta[2])},
            "center_shift_mm": {"x": _r(center_shift[0]), "y": _r(center_shift[1]), "z": _r(center_shift[2])},
            "max_change_mm": _r(bbox_change),
        }
        if vol_delta_pct is not None:
            rec["volume_delta_pct"] = _r(vol_delta_pct)
        if area_delta_pct is not None:
            rec["area_delta_pct"] = _r(area_delta_pct)
        if bbox_change <= eps_mm and internal_change:
            rec["internal_feature_change"] = True
            internal_only.append(name)
        if expected_parts is not None:
            rec["expected"] = name in expected_parts
        changed.append(rec)

    if parameter_edit and expected_parts and changed:
        old, new = _mate_links(before), _mate_links(after)
        pending = {c["part"]: c for c in changed if c["part"] in old and c["part"] in new}
        drivers = expected_parts.intersection(pending)
        while drivers:
            followers = set()
            for name, record in pending.items():
                fixed = old[name].get("fixed")
                if record["expected"] or not isinstance(fixed, str) or fixed not in drivers:
                    continue
                if _verified_follow(old[name], new[name], a[name], b[name]):
                    record["expected"] = True
                    followers.add(name)
            drivers = followers

    collateral = (
        [c["part"] for c in changed if c.get("expected") is False]
        if expected_parts is not None else []
    )

    summary: dict[str, Any]
    if not changed and not added and not removed:
        verdict = "identical"
        headline = (
            "No change detected in any part's bounding box, position, face layout, volume, or "
            "surface area. If you intended an edit, re-check the constant name and "
            "value (a no-op value, or a change to a constant the geometry doesn't "
            "use, reads as identical)."
        )
    elif collateral:
        verdict = "collateral_change"
        headline = (
            f"WARNING: {len(collateral)} unrelated part(s) also changed: "
            f"{', '.join(collateral)}. The edit likely affected geometry it "
            "shouldn't have — verify the constant isn't shared across parts."
        )
    elif added or removed:
        verdict = "topology_changed"
        headline = (
            f"Part set changed (added: {added or '—'}, removed: {removed or '—'}). "
            "A dimensional edit normally preserves the part set; review if unexpected."
        )
    else:
        verdict = "clean"
        headline = (
            f"{len(changed)} part(s) changed as expected; "
            f"{len(unchanged)} unchanged."
        )
        if internal_only:
            headline += (
                f" {len(internal_only)} via an internal feature "
                f"(bounding box unchanged): "
                f"{', '.join(internal_only)}."
            )

    return {
        "verdict": verdict,
        "headline": headline,
        "changed": changed,
        "added": added,
        "removed": removed,
        "unchanged_count": len(unchanged),
        "internal_feature_parts": internal_only,
        "collateral_parts": collateral,
    }


def _topology_change_summary(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Return a compact topology-drift summary between two topology maps.

    Compares solid/face/edge entity id sets and reports counts, samples, and
    whether any entity type changed. Reuses ``_topology_entity_ids`` so the id
    extraction logic is not duplicated.
    """
    entity_id_changes: dict[str, Any] = {}
    changed = False
    for entity_type in ("solid", "face", "edge"):
        before_ids = _topology_entity_ids(before, entity_type)
        after_ids = _topology_entity_ids(after, entity_type)
        added = sorted(after_ids - before_ids)
        removed = sorted(before_ids - after_ids)
        survived = before_ids & after_ids
        type_changed = bool(added or removed)
        changed = changed or type_changed
        entity_id_changes[entity_type] = {
            "before_count": len(before_ids),
            "after_count": len(after_ids),
            "survived_count": len(survived),
            "added_count": len(added),
            "removed_count": len(removed),
            "sample_added": added[:8],
            "sample_removed": removed[:8],
        }

    return {
        "topology_changed": changed,
        "entity_id_changes": entity_id_changes,
        "stale_reference_risk": changed,
        "message": (
            "Topology entity IDs changed; face/edge-scoped CAE or assembly references may be stale."
            if changed else
            "Topology entity IDs were preserved for solids, faces, and edges."
        ),
    }


def _with_persisted_face_ids(
    before_topo: dict[str, Any], after_topo: dict[str, Any]
) -> dict[str, Any] | None:
    """A copy of ``after_topo`` carrying the face ids the package write will persist.

    A rebuild comes back with faces numbered by OCCT enumeration order, so an
    edit that keeps the face COUNT returns the same id set ``face_001..N`` even
    when those ids now denote different faces. ``_write_cad_artifacts`` then
    re-identifies faces against the package and renames the ones that moved.
    Comparing the raw enumeration reported "face 16/16 survived,
    stale_reference_risk: false" on a plate-thickness edit whose write retired
    every bound face id. The re-identification is deterministic, so applying it
    to a copy here predicts exactly what will be persisted. ``None`` when the
    prediction fails: the raw ids prove nothing, so survival is then unknown.
    """
    try:
        from .topology_identity import stabilize_topology_face_ids

        predicted = copy.deepcopy(after_topo)
        stabilize_topology_face_ids(before_topo, predicted)
        return predicted
    except Exception as exc:  # noqa: BLE001 - a report must never block an edit
        LOGGER.warning("face-id prediction failed; face-id survival unknown: %s", exc)
        return None


def _unknown_face_survival(
    before_topo: dict[str, Any],
    after_topo: dict[str, Any],
    referenced_ids: list[str] | None,
) -> dict[str, Any]:
    """Face survival when the persisted ids could not be predicted: unknown, per face."""
    out: dict[str, Any] = {
        "status": "unknown",
        "before_count": len(_topology_entity_ids(before_topo, "face")),
        "after_count": len(_topology_entity_ids(after_topo, "face")),
    }
    if referenced_ids is not None:
        out["referenced"] = [{"id": str(rid), "status": "unknown"} for rid in referenced_ids]
    return out


def _parts_joined(topology: dict[str, Any], prior_names: list[str]) -> dict[str, Any]:
    """``{"parts_joined": {part: the parts this edit joined into it}}``, when there are any."""
    joined = {
        str(solid.get("name") or solid.get("id")): names
        for solid in topology.get("entities") or [] if solid.get("type") == "solid"
        if len(names := sorted({e["name"] for e in solid.get("joined_from") or [] if e.get("name") in prior_names})) > 1
    }
    return {"parts_joined": joined} if joined else {}


def _topology_entity_ids(topology_map: dict[str, Any], entity_type: str) -> set[str]:
    """Return the set of string ids for a given entity type in a topology map."""
    return {
        str(e.get("id"))
        for e in (topology_map or {}).get("entities", [])
        if isinstance(e, dict) and e.get("type") == entity_type and e.get("id")
    }


def _entity_survival_summary(
    before_topo: dict[str, Any],
    after_topo: dict[str, Any],
    entity_type: str,
    referenced_ids: list[str] | None = None,
    sample_limit: int = 8,
) -> dict[str, Any]:
    """Report how many ids of ``entity_type`` survived an edit/rebuild.

    ``referenced_ids`` are checked individually and reported as
    ``survived`` / ``lost`` / ``new`` / ``unknown``.  Unknown is used when
    the referenced id was not present in either topology, keeping the result
    honest rather than defaulting to false.
    """
    before_ids = _topology_entity_ids(before_topo, entity_type)
    after_ids = _topology_entity_ids(after_topo, entity_type)
    added = sorted(after_ids - before_ids)
    removed = sorted(before_ids - after_ids)
    survived = before_ids & after_ids

    summary: dict[str, Any] = {
        "before_count": len(before_ids),
        "after_count": len(after_ids),
        "survived_count": len(survived),
        "added_count": len(added),
        "removed_count": len(removed),
        "sample_added": added[:sample_limit],
        "sample_removed": removed[:sample_limit],
    }

    if referenced_ids is not None:
        referenced_statuses: list[dict[str, str]] = []
        for rid in referenced_ids:
            in_before = rid in before_ids
            in_after = rid in after_ids
            if in_before and in_after:
                status = "survived"
            elif in_before:
                status = "lost"
            elif in_after:
                status = "new"
            else:
                status = "unknown"
            referenced_statuses.append({"id": str(rid), "status": status})
        summary["referenced"] = referenced_statuses

    return summary


def _feature_reference_ids(feature: dict[str, Any], entity_kind: str) -> list[str] | None:
    """Extract referenced topology ids from feature-graph variants.

    Older and hand-authored feature graphs may expose ``face_ids`` / ``edge_ids``
    directly, while generated feature graphs use ``geometry_refs.faces`` and
    ``geometry_refs.edges``. Return ``None`` when the feature has no authoritative
    references so callers can distinguish "not checked" from an empty list.
    """
    if entity_kind not in {"face", "edge"}:
        return None

    direct_key = f"{entity_kind}_ids"
    refs_key = f"{entity_kind}s"
    candidates: list[Any] = []
    if isinstance(feature.get(direct_key), list):
        candidates.extend(feature[direct_key])

    geometry_refs = feature.get("geometry_refs")
    if isinstance(geometry_refs, dict):
        if isinstance(geometry_refs.get(refs_key), list):
            candidates.extend(geometry_refs[refs_key])
        if isinstance(geometry_refs.get("entities"), list):
            prefix = f"{entity_kind}_"
            candidates.extend(
                ref for ref in geometry_refs["entities"] if str(ref).startswith(prefix)
            )

    if not candidates:
        return None

    seen: set[str] = set()
    ids: list[str] = []
    for candidate in candidates:
        value = str(candidate)
        if value and value not in seen:
            seen.add(value)
            ids.append(value)
    return ids


def _geometry_verification(
    before_topo: dict[str, Any],
    after_topo: dict[str, Any],
    step_bytes: bytes | None = None,
    stl_bytes: bytes | None = None,
    glb_bytes: bytes | None = None,
    referenced_face_ids: list[str] | None = None,
    referenced_edge_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Return a structured topology/export survival block for CAD edit flows.

    This is evidence, not certification: full BRep validity is reported as
    ``unknown`` because the current execution pipeline only checks build
    success, non-empty solids, and export sanity.
    """
    predicted = _with_persisted_face_ids(before_topo, after_topo)
    face_ids_known = predicted is not None
    if face_ids_known:
        after_topo = predicted
    topology_change = _topology_change_summary(before_topo, after_topo)
    if not face_ids_known:
        # Raw enumeration ids match by name whatever they denote, so a fallback
        # comparison could again report "preserved". Every face verdict says
        # "unknown" instead; a solid/edge change still counts as a change.
        changes = topology_change["entity_id_changes"]
        changes["face"] = {
            "status": "unknown",
            "before_count": changes["face"]["before_count"],
            "after_count": changes["face"]["after_count"],
        }
        other_changed = any(
            changes[kind]["added_count"] or changes[kind]["removed_count"]
            for kind in ("solid", "edge")
        )
        topology_change["topology_changed"] = True if other_changed else None
        topology_change["stale_reference_risk"] = True if other_changed else None
        topology_change["face_ids_verified"] = False
        topology_change["message"] = (
            "Face-id survival is unknown: the ids the package write will persist "
            "could not be predicted. Read diagnostics/topology_id_stability.json "
            "after the write before relying on any @face: reference."
        )
    step_ok = bool(step_bytes)
    stl_ok = bool(stl_bytes)
    glb_ok = bool(glb_bytes)

    if step_ok and stl_ok:
        export_status = "pass"
        export_detail = "STEP and STL exports produced."
    elif step_ok or stl_ok:
        export_status = "warn"
        export_detail = "Only one export format produced; preview/secondary workflows may be degraded."
    else:
        export_status = "fail"
        export_detail = "No STEP or STL export produced; the rebuild did not yield usable geometry artifacts."

    return {
        "topology_preserved": (
            None if topology_change["topology_changed"] is None
            else not topology_change["topology_changed"]
        ),
        "stale_reference_risk": topology_change["stale_reference_risk"],
        "topology_change": topology_change,
        "face_edge_survival": {
            "solid": _entity_survival_summary(before_topo, after_topo, "solid"),
            "face": (
                _entity_survival_summary(
                    before_topo, after_topo, "face", referenced_ids=referenced_face_ids
                )
                if face_ids_known
                else _unknown_face_survival(before_topo, after_topo, referenced_face_ids)
            ),
            "edge": _entity_survival_summary(
                before_topo, after_topo, "edge", referenced_ids=referenced_edge_ids
            ),
        },
        "brep_validity": {
            "status": "unknown",
            "detail": (
                "Full BRep validity (self-intersection / watertightness via BRepCheck) is not "
                "verified by the edit pipeline; 'builds + non-empty solid + successful export' "
                "is a sanity proxy, not a manifold guarantee."
            ),
        },
        "export_sanity": {
            "step_exported": step_ok,
            "stl_exported": stl_ok,
            "glb_exported": glb_ok,
            "status": export_status,
            "detail": export_detail,
        },
    }


def _diff_critique(
    before_topo: dict[str, Any],
    before_fg: dict[str, Any],
    after_topo: dict[str, Any],
    after_fg: dict[str, Any],
    *,
    mode: str = "auto",
    process: str = "cnc",
) -> dict[str, Any]:
    """Engineering-diagnostics diff: did this edit make the part less manufacturable?

    Runs the deterministic critique (``critique_geometry``) on the before and
    after geometry and diffs the violation counts by severity. Where
    ``_diff_topology`` only catches *where* geometry moved, this catches an edit
    that quietly introduces a manufacturability violation — a new floating part,
    a wall driven below the minimum, a hole off a standard size, a broken mirror
    pair.

    Verdict:
      - ``fail``     — high-severity violations increased.
      - ``warn``     — medium/low violations increased (no new high).
      - ``improved`` — violations decreased and none increased.
      - ``clean``    — no change in violation counts.
      - ``skipped``  — either side lacks solids or could not be critiqued.

    Pure and read-only: it executes no CAD and mutates nothing. Critique failures
    degrade to ``skipped`` so a best-effort diff never breaks the driving edit.
    """
    def _crit(topo: dict[str, Any], fg: dict[str, Any]) -> dict[str, Any]:
        try:
            if not any(e.get("type") == "solid" for e in (topo or {}).get("entities", [])):
                return {}
            return critique_geometry(
                topo,
                fg or {},
                mode=mode,
                process=process,
            )
        except Exception:  # noqa: BLE001 - best-effort evidence, never break the edit
            return {}

    before = _crit(before_topo, before_fg)
    after = _crit(after_topo, after_fg)

    def _counts(c: dict[str, Any]) -> dict[str, int]:
        sev = (c.get("summary") or {}).get("by_severity") or {}
        return {k: int(sev.get(k, 0)) for k in ("high", "medium", "low")}

    # Auto may skip engineering but still provide comparable geometry findings.
    # Missing evidence, unlike a successful empty audit, has no severity counts.
    before_counts = _counts(before) if before else {}
    after_counts = _counts(after) if after else {}
    if not before or not after:
        return {
            "verdict": "skipped",
            "headline": "Manufacturability diff skipped: both critiques are required.",
            "before_counts": before_counts, "after_counts": after_counts,
            "delta": {}, "introduced": [], "introduced_count": 0, "resolved_count": 0,
        }
    delta = {k: after_counts[k] - before_counts[k] for k in ("high", "medium", "low")}

    def _sig(f: dict[str, Any]) -> tuple[str, str]:
        return (str(f.get("rule")), str(f.get("feature")))

    before_sigs = Counter(_sig(f) for f in (before.get("findings") or []))
    after_sigs = Counter(_sig(f) for f in (after.get("findings") or []))

    introduced: list[dict[str, Any]] = []
    seen: Counter = Counter()
    for f in (after.get("findings") or []):
        sig = _sig(f)
        seen[sig] += 1
        if seen[sig] > before_sigs.get(sig, 0):
            introduced.append({
                "rule": f.get("rule"),
                "severity": f.get("severity"),
                "category": f.get("category"),
                "feature": f.get("feature"),
                "feature_id": f.get("feature_id"),
                "observation": f.get("observation"),
                "suggested_fix": f.get("suggested_fix"),
            })
    resolved_count = sum(
        max(0, before_sigs[s] - after_sigs.get(s, 0)) for s in before_sigs
    )

    if delta["high"] > 0:
        verdict = "fail"
        headline = (
            f"WARNING: this edit introduced {delta['high']} new high-severity "
            "manufacturability violation(s). Review before trusting the result."
        )
    elif delta["medium"] > 0 or delta["low"] > 0:
        verdict = "warn"
        headline = (
            f"This edit introduced {max(0, delta['medium'])} medium / "
            f"{max(0, delta['low'])} low new manufacturability finding(s)."
        )
    elif delta["high"] < 0 or delta["medium"] < 0 or delta["low"] < 0:
        verdict = "improved"
        headline = (
            f"This edit resolved {resolved_count} manufacturability finding(s)."
        )
    else:
        verdict = "clean"
        headline = "Manufacturability violations unchanged by this edit."

    return {
        "verdict": verdict,
        "headline": headline,
        "before_counts": before_counts,
        "after_counts": after_counts,
        "delta": delta,
        "introduced": introduced[:8],
        "introduced_count": len(introduced),
        "resolved_count": resolved_count,
    }


# ── parametric editing: extract editable parameters from source.py ─────────────

_PARAM_ASSIGNMENT_RE = re.compile(r"^([ \t]*)([A-Z][A-Z0-9_]*)([ \t]*=[ \t]*)(.+)$")
_SAFE_MATH_FUNCS: dict[str, Callable[..., float]] = {
    name: value
    for name, value in vars(math).items()
    if not name.startswith("_") and callable(value)
}
_SAFE_MATH_CONSTS: dict[str, float] = {
    name: float(value)
    for name, value in vars(math).items()
    if not name.startswith("_") and isinstance(value, (int, float)) and not callable(value)
}


def _split_rhs_comment(rhs: str) -> tuple[str, str, str]:
    """Split ``expr  # comment`` while ignoring ``#`` inside string literals."""
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(rhs):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            continue
        if ch == "#":
            expr_with_spacing = rhs[:idx]
            expr = expr_with_spacing.rstrip()
            spacing = expr_with_spacing[len(expr):]
            return expr, spacing, rhs[idx:]
    return rhs.strip(), "", ""


def _safe_eval_param_expression(expr: str, constants: dict[str, float] | None = None) -> float | None:
    """Evaluate simple numeric CAD parameter expressions without executing code."""
    constants = constants or {}
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError("non-numeric constant")
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id in constants:
                return float(constants[node.id])
            if node.id in _SAFE_MATH_CONSTS:
                return float(_SAFE_MATH_CONSTS[node.id])
            raise ValueError(f"unknown name {node.id}")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = _eval(node.operand)
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.FloorDiv):
                return left // right
            if isinstance(node.op, ast.Mod):
                return left % right
            if isinstance(node.op, ast.Pow):
                return left ** right
            raise ValueError("unsupported operator")
        if isinstance(node, ast.Call) and not node.keywords:
            func: Callable[..., float] | None = None
            if isinstance(node.func, ast.Name):
                func = _SAFE_MATH_FUNCS.get(node.func.id)
            elif (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "math"
            ):
                func = _SAFE_MATH_FUNCS.get(node.func.attr)
            if func is None:
                raise ValueError("unsupported call")
            return float(func(*[_eval(arg) for arg in node.args]))
        raise ValueError("unsupported expression")

    try:
        return _eval(tree)
    except Exception:
        return None


def _validate_cad_parameter_rhs(expr: str) -> None:
    """Validate a replacement RHS as a restricted numeric/arithmetic expression."""
    value = _safe_eval_param_expression(expr, {})
    if value is not None:
        if not math.isfinite(value):
            raise ValueError("CAD parameter must be finite")
        return
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"invalid Python expression: {exc.msg}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id in _SAFE_MATH_CONSTS or node.id in _SAFE_MATH_FUNCS:
                continue
            if re.fullmatch(r"[A-Z][A-Z0-9_]*", node.id):
                continue
            raise ValueError(f"unsupported name in expression: {node.id}")
        if isinstance(node, ast.Attribute):
            if not (
                isinstance(node.value, ast.Name)
                and node.value.id == "math"
                and (node.attr in _SAFE_MATH_FUNCS or node.attr in _SAFE_MATH_CONSTS)
            ):
                raise ValueError("only math.<function/constant> attributes are supported")
        if isinstance(node, ast.Call):
            if node.keywords:
                raise ValueError("keyword arguments are not supported in parameter expressions")
            if isinstance(node.func, ast.Name) and node.func.id in _SAFE_MATH_FUNCS:
                continue
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "math"
                and node.func.attr in _SAFE_MATH_FUNCS
            ):
                continue
            raise ValueError("only safe math function calls are supported")
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError("parameter expressions must be numeric")
        if not isinstance(
            node,
            (
                ast.Expression,
                ast.BinOp,
                ast.UnaryOp,
                ast.Constant,
                ast.Name,
                ast.Load,
                ast.Call,
                ast.Attribute,
                ast.Add,
                ast.Sub,
                ast.Mult,
                ast.Div,
                ast.FloorDiv,
                ast.Mod,
                ast.Pow,
                ast.UAdd,
                ast.USub,
            ),
        ):
            raise ValueError(f"unsupported expression syntax: {type(node).__name__}")


def _cad_parameter_rhs_source(new_value: Any) -> str:
    if isinstance(new_value, bool):
        raise ValueError("boolean values are not valid CAD parameter expressions")
    if isinstance(new_value, int):
        return str(new_value)
    if isinstance(new_value, float):
        if not math.isfinite(new_value):
            raise ValueError("CAD parameter must be finite")
        return repr(new_value)
    if isinstance(new_value, str):
        expr = new_value.strip()
        if not expr:
            raise ValueError("parameter expression cannot be empty")
        _validate_cad_parameter_rhs(expr)
        return expr
    raise ValueError(f"unsupported CAD parameter value type: {type(new_value).__name__}")


def _replace_cad_parameter_assignment(source_code: str, cad_parameter_name: str, rhs_source: str) -> tuple[str, bool]:
    pattern = rf'^([ \t]*)({re.escape(cad_parameter_name)})([ \t]*=[ \t]*)(.*)$'
    modified_lines: list[str] = []
    found = False
    for line in source_code.splitlines():
        m = re.match(pattern, line)
        if not m:
            modified_lines.append(line)
            continue
        expr, spacing, comment = _split_rhs_comment(m.group(4))
        if not expr:
            modified_lines.append(line)
            continue
        modified_lines.append(f"{m.group(1)}{m.group(2)}{m.group(3)}{rhs_source}{spacing}{comment}")
        found = True
    return "\n".join(modified_lines), found


def _infer_param_name(const_name: str) -> str:
    """Infer a human-friendly parameter name from a UPPER_SNAKE_CASE constant."""
    lower = const_name.lower()
    # Dimensional suffixes take priority
    for suffix, unit in [
        ("_radius_mm", "radius_mm"),
        ("_diameter_mm", "diameter_mm"),
        ("_height_mm", "height_mm"),
        ("_length_mm", "length_mm"),
        ("_width_mm", "width_mm"),
        ("_depth_mm", "depth_mm"),
        ("_thickness_mm", "thickness_mm"),
        ("_offset_mm", "offset_mm"),
        ("_angle_deg", "angle_deg"),
        ("_radius", "radius_mm"),
        ("_diameter", "diameter_mm"),
        ("_height", "height_mm"),
        ("_length", "length_mm"),
        ("_width", "width_mm"),
        ("_depth", "depth_mm"),
        ("_thickness", "thickness_mm"),
        ("_offset", "offset_mm"),
        ("_angle", "angle_deg"),
    ]:
        if lower.endswith(suffix):
            return unit
    # Content-based inference
    if "radius" in lower:
        return "radius_mm"
    if "diameter" in lower:
        return "diameter_mm"
    if "height" in lower:
        return "height_mm"
    if "length" in lower:
        return "length_mm"
    if "width" in lower:
        return "width_mm"
    if "depth" in lower:
        return "depth_mm"
    if "thickness" in lower:
        return "thickness_mm"
    if "fillet" in lower:
        return "fillet_radius_mm"
    if "offset" in lower:
        return "offset_mm"
    if "angle" in lower:
        return "angle_deg"
    if lower.endswith("_count") or lower == "count" or "count" in lower:
        return "count"
    return lower + "_mm"


def _match_constant_to_feature(const_name: str, feature_name: str) -> bool:
    """Determine whether a named constant likely belongs to a given feature.

    Matching rules (all case-insensitive):
    1. The constant's first word appears in the feature name.
       e.g. MOTOR_POD_RADIUS → motor_pod_FL (motor matches).
    2. The feature's first word appears in the constant name.
       e.g. BODY_LENGTH → body (body matches).
    3. Global / shared prefixes.
       e.g. FILLET_RADIUS, GLOBAL_WALL, DEFAULT_…
    4. The constant contains the feature name verbatim.
       e.g. FUSELAGE_LENGTH → fuselage
    """
    c_parts = const_name.lower().split("_")
    f_parts = feature_name.lower().replace("-", "_").split("_")
    c0 = c_parts[0]
    f0 = f_parts[0]

    if c0 in f_parts:
        return True
    if f0 in c_parts:
        return True
    if c0 in ("global", "default", "fillet", "chamfer"):
        return True
    if feature_name.lower() in const_name.lower():
        return True
    return False


def _detect_advanced_features(features: list[dict[str, Any]], source_code: str) -> None:
    """Tag advanced modelling operations (loft / revolve / sweep / fillet / mirror)
    and quality-helper usage onto ``features`` from source-code patterns, so the
    feature graph reflects industrial-design intent (and the modeling-fidelity
    check credits it). Independent of declared constants; mutates ``features`` in place.
    """
    src = source_code.lower()
    counter = {"n": 0}

    def _add(
        ftype: str,
        name: str,
        params: dict[str, Any],
        role: str,
        recognition: dict[str, Any] | None = None,
    ) -> None:
        counter["n"] += 1
        feature = {
            "id": f"feat_{ftype}_{counter['n']:03d}",
            "type": ftype, "name": name, "parameters": params, "intent": {"role": role},
            "geometry_refs": {},  # Source patterns do not identify topology entities.
        }
        if recognition:
            feature["recognition"] = recognition
        features.append(feature)

    def _source_recognition(patterns: list[str]) -> dict[str, Any]:
        return {
            "method": "source_pattern",
            "confidence": "medium",
            "matched_patterns": patterns,
            "limitations": (
                "Source-intent signal only; topology-level feature validation is not implied."
            ),
        }

    def _add_source_feature(
        ftype: str,
        name: str,
        role: str,
        patterns: list[str],
        params: dict[str, Any] | None = None,
    ) -> None:
        _add(ftype, name, params or {}, role, _source_recognition(patterns))

    loft_count = src.count("loft(")
    if loft_count > 0:
        _add("loft", f"Loft ({loft_count} operation{'s' if loft_count > 1 else ''})", {}, "tapered_body")
    revolve_count = src.count("revolve(")
    if revolve_count > 0:
        _add("revolve", f"Revolve ({revolve_count} operation{'s' if revolve_count > 1 else ''})", {}, "axisymmetric_body")
    sweep_count = src.count("sweep(")
    if sweep_count > 0:
        _add("sweep", f"Sweep ({sweep_count} operation{'s' if sweep_count > 1 else ''})", {}, "path_extrusion")

    _fillet_radii: list[float] = []
    for _fm in re.finditer(r'fillet\s*\([^)]*radius\s*=\s*([0-9]+\.?[0-9]*)', source_code, re.IGNORECASE):
        try:
            _fillet_radii.append(float(_fm.group(1)))
        except ValueError:
            pass
    if _fillet_radii:
        _add(
            "fillet",
            f"Fillet ({len(_fillet_radii)} operation{'s' if len(_fillet_radii) > 1 else ''}, "
            f"r={min(_fillet_radii):.1f}–{max(_fillet_radii):.1f}mm)",
            {"fillet_radius_mm": round(sum(_fillet_radii) / len(_fillet_radii), 2)},
            "edge_rounding",
        )
    elif "fillet(" in src:
        # The radius regex misses the common nested-paren form
        # `fillet(bp.edges().filter_by(Axis.Z), radius=N)`; still credit the
        # edge-breaking by presence so a filleted model isn't mislabelled crude.
        _add("fillet", "Fillet (edge-breaking)", {}, "edge_rounding")
    if "chamfer(" in src:
        _add("chamfer", "Chamfer (edge-breaking)", {}, "edge_rounding")

    mirror_count = src.count("mirror(")
    if mirror_count > 0:
        _add("mirror", f"Mirror symmetry ({mirror_count} operation{'s' if mirror_count > 1 else ''})", {}, "symmetric_copy")

    # Quality helpers imply finishing / shaped bodies even when the user's source
    # never literally calls fillet()/loft() — the operation lives inside the helper.
    # Credit them so the modeling-fidelity check reflects the actual intent.
    _finish_helpers = ("rounded_box(", "chamfered_box(", "housing(", "mounting_tab(")
    _shaped_helpers = (
        "lofted_stack(", "capsule(", "tapered_cylinder(", "revolved_profile(",
        "swept_tube(", "organic_blend(", "fuselage_profile(", "naca_airfoil(",
    )
    if not _fillet_radii and any(h in src for h in _finish_helpers):
        _add("fillet", "Edge-breaking via high-level helper", {}, "edge_rounding")
    if loft_count == 0 and revolve_count == 0 and sweep_count == 0 and any(h in src for h in _shaped_helpers):
        _add("loft", "Shaped body via high-level helper", {}, "tapered_body")

    rib_patterns = [p for p in ("rib(", "gusset(") if p in src]
    if rib_patterns:
        _add_source_feature(
            "rib",
            f"Rib/gusset source intent ({', '.join(rib_patterns)})",
            "stiffener",
            rib_patterns,
        )

    boss_patterns = [p for p in ("boss(", "boss_") if p in src]
    if boss_patterns:
        _add_source_feature(
            "boss",
            f"Boss source intent ({', '.join(boss_patterns)})",
            "mounting_boss",
            boss_patterns,
        )

    slot_patterns = [
        p for p in ("slot(", "slotoverall", "slotcenter", "slotarc", "slot_")
        if p in src
    ]
    if slot_patterns:
        _add_source_feature(
            "slot",
            f"Slot source intent ({', '.join(slot_patterns)})",
            "slotted_feature",
            slot_patterns,
        )

    pocket_patterns = [
        p for p in ("pocket(", "pocket_", "recess(", "recess_", "counterbore", "countersink")
        if p in src
    ]
    if "mode.subtract" in src and any(p in src for p in ("pocket", "recess")):
        pocket_patterns.append("Mode.SUBTRACT")
    # Use a stable, de-duplicated list so tests and serialized feature graphs are deterministic.
    pocket_patterns = list(dict.fromkeys(pocket_patterns))
    if pocket_patterns:
        _add_source_feature(
            "pocket",
            f"Pocket/recess source intent ({', '.join(pocket_patterns)})",
            "material_removal",
            pocket_patterns,
        )

    thread_patterns = [
        p for p in ("thread.", "thread(", "isothread", "metricthread", "threaded")
        if p in src
    ]
    if thread_patterns:
        _add_source_feature(
            "thread",
            f"Thread source intent ({', '.join(thread_patterns)})",
            "threaded_interface",
            thread_patterns,
        )


def _predicate_reads(node: ast.AST) -> set[ast.Name]:
    """Ignore arithmetic checks, but not dimensions passed to constructors inside require."""
    if isinstance(node, ast.Name):
        return {node}
    if isinstance(node, ast.Call) and not (
        isinstance(node.func, ast.Name) and node.func.id in {"abs", "min", "max", "round"}
    ):
        return set()
    return set().union(*(_predicate_reads(child) for child in ast.iter_child_nodes(node)))


def _placement_parameters(source: str) -> tuple[set[str], set[str]]:
    """Find constants used exclusively as placement coordinates or rotation angles."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set(), set()
    coordinates = set()
    angles = set()
    checks = set()
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
        if isinstance(call.func, ast.Name) and name == "require":
            condition = call.args[0] if call.args else next(
                (k.value for k in call.keywords if k.arg == "condition"), None
            )
            if condition is not None:
                checks.update(_predicate_reads(condition))
        if name == "Pos":
            coordinates.update(call.args)
            coordinates.update(k.value for k in call.keywords if k.arg in ("X", "Y", "Z"))
        if name in ("Pos", "Location", "Locations"):
            for arg in call.args if name == "Locations" else call.args[:1]:
                if isinstance(arg, (ast.List, ast.Tuple)):
                    coordinates.update(arg.elts)
        if isinstance(call.func, ast.Attribute) and name == "rotate":
            angle = call.args[1] if len(call.args) == 2 else next(
                (k.value for k in call.keywords if k.arg == "angle"), None
            )
            if (isinstance(angle, ast.BinOp) and isinstance(angle.op, (ast.Add, ast.Sub))
                    and isinstance(angle.right, ast.Constant) and type(angle.right.value) in (int, float)):
                angle = angle.left
            if isinstance(angle, ast.Name):
                angles.add(angle)

    reads = {n for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)} - checks
    coordinate_names = {n.id for n in coordinates if isinstance(n, ast.Name)
                        and re.search(r"(?:^|_)[XYZ](?:_MM)?$", n.id)}
    return (coordinate_names - {n.id for n in reads - coordinates},
            {n.id for n in angles} - {n.id for n in reads - angles})


def _source_parameter_values(source_code: str) -> dict[str, float]:
    constants: dict[str, float] = {}
    for line in source_code.splitlines():
        m = _PARAM_ASSIGNMENT_RE.match(line)
        if m:
            name = m.group(2)
            expr, _, _ = _split_rhs_comment(m.group(4))
            val = _safe_eval_param_expression(expr, constants)
            if val is not None and math.isfinite(val):
                constants[name] = val

    return constants


def _enrich_feature_graph_with_source_params(
    source_code: str,
    feature_graph: dict[str, Any],
) -> dict[str, Any]:
    """Scan source.py for UPPER_SNAKE_CASE constants and attach them as editable
    parameters to the feature-graph features they likely belong to.

    This is what makes ``cad.edit_parameter`` work: the feature graph now carries
    ``parameters`` entries with ``cad_parameter_name`` pointing back to a named
    constant in source.py, so editing can be a deterministic text replacement
    instead of an LLM round-trip.
    """
    # 1. Extract named constants. Numeric literals and safe arithmetic expressions
    # are evaluated to expose current_value, while the stored source expression is
    # preserved for cad.edit_parameter replacement.
    constants = _source_parameter_values(source_code)

    features = feature_graph.get("features", [])
    # Advanced-feature + quality-helper detection is independent of declared
    # constants — run it BEFORE the no-constants early return so a model built
    # purely from helpers (housing(), rounded_box(), lofted_stack(), ...) is still
    # credited for edge-breaking / shaped bodies by the modeling-fidelity check.
    _detect_advanced_features(features, source_code)

    if not constants:
        return feature_graph

    coordinates, angles = _placement_parameters(source_code)

    def _param_name(cname: str) -> str:
        inferred = _infer_param_name(cname)
        if cname not in angles or inferred == "angle_deg":
            return inferred
        return cname.lower() if cname.endswith("_DEG") else "angle_deg"

    def _param_entry(cval: float, cname: str) -> dict[str, Any]:
        signed = cname in coordinates or cname in angles
        upper = max((abs(cval) if signed else cval) * 5.0, 1000.0)
        return {
            "current_value": cval,
            **({"unit": "deg"} if cname in angles else {}),
            "cad_parameter_name": cname,
            "type": "number",
            "min_value": -upper if signed else max(0.01, cval * 0.05),
            "max_value": upper,
        }

    def _attach(feature: dict[str, Any], params: dict[str, Any]) -> None:
        existing = feature.get("parameters") or {}
        if isinstance(existing, dict):
            # Source-derived params win over topology-derived heuristics because
            # they are the ground truth the user can actually edit.
            for key, value in params.items():
                target = key
                # Keep an existing rotation binding and its bounds even under a legacy key.
                cname = value["cad_parameter_name"]
                if cname in angles:
                    target = next((k for k, p in existing.items()
                                   if isinstance(p, dict) and p.get("cad_parameter_name") == cname), key)
                if (
                    target in existing
                    and isinstance(existing.get(target), dict)
                    and isinstance(value, dict)
                    and existing[target].get("cad_parameter_name") != value.get("cad_parameter_name")
                ):
                    target = str(value.get("cad_parameter_name") or key).lower()
                    suffix = 2
                    base = target
                    while target in existing:
                        target = f"{base}_{suffix}"
                        suffix += 1
                previous = existing.get(target)
                if isinstance(previous, dict) and previous.get("cad_parameter_name") == value["cad_parameter_name"]:
                    for bound in ("min_value", "max_value"):
                        if bound in previous:
                            value[bound] = previous[bound]
                existing[target] = value
            feature["parameters"] = existing
        elif isinstance(existing, list):
            for k, v in params.items():
                cname = v["cad_parameter_name"]
                if cname in angles and any(
                    isinstance(p, dict) and p.get("cad_parameter_name") == cname for p in existing
                ):
                    continue
                existing.append({"name": k, **v})

    # Source-usage binding (#288): which part(s) actually use each constant.
    const_to_labels = constants_by_part(source_code, constants)
    # A constant used by 2+ labelled parts is shared — treat it like a global so it
    # lands in Global Parameters (shared_dimensions) instead of being mis-attributed
    # to one part (this is what split the gearbox's GEAR_WIDTH from per-gear dims).
    shared_by_usage = {c for c, labels in const_to_labels.items() if len(labels) > 1}

    # Global / shared constants get their own feature regardless of part matching.
    # With a single part there is nothing to share them with.
    single_part = sum(map(_is_named_part_feature, features)) == 1
    global_consts = {
        k: v
        for k, v in constants.items()
        if (k.split("_")[0].lower() in ("global", "default", "fillet", "chamfer", "wall") and not single_part)
        or k in shared_by_usage
    }

    attached: set[str] = set(global_consts)

    # 2. Attach matched constants to the feature whose name they relate to.
    #    Source-usage binding wins (precise: the part whose code uses the constant);
    #    name-token matching is the fallback only when no usage was resolved.
    for feature in features:
        fname = feature.get("name", "")
        if not fname:
            continue
        matched: dict[str, Any] = {}
        for cname, cval in constants.items():
            if cname in global_consts:
                continue
            usage = const_to_labels.get(cname)
            if usage:
                # bound to exactly one part by usage → attach only to that part
                if fname not in usage:
                    continue
            elif not _match_constant_to_feature(cname, fname):
                continue
            pname = _param_name(cname)
            if pname in matched:
                # Same inferred name from two constants — key the 2nd by its
                # constant name so both stay addressable instead of dropping one.
                pname = cname.lower()
            matched[pname] = _param_entry(cval, cname)
            attached.add(cname)
        if matched:
            _attach(feature, matched)

    # 3. Surface global constants as a synthetic "global_params" feature so
    #    agents can edit shared dims (wall thickness, default fillet).
    if global_consts and not any(f.get("type") == "global_params" for f in features):
        gparams: dict[str, Any] = {}
        for k, v in global_consts.items():
            pname = _param_name(k)
            if pname in gparams:
                pname = k.lower()
            gparams[pname] = _param_entry(v, k)
        features.insert(0, {
            "id": "feat_global_params",
            "type": "global_params",
            "name": "Global Parameters",
            "geometry_refs": {},
            "parameters": gparams,
            "intent": {"role": "shared_dimensions"},
        })

    # 3b. Fallback so EVERY declared constant is editable. Constants that matched
    #     no part name and aren't global would otherwise be unreachable by
    #     cad.edit_parameter. If there's exactly one named part, they belong to
    #     it (and collateral detection still works); otherwise collect them in a
    #     generic model_params bucket.
    leftover = {k: v for k, v in constants.items() if k not in attached}
    if leftover:
        named_parts = [f for f in features if _is_named_part_feature(f)]
        params: dict[str, Any] = {}
        for k, v in leftover.items():
            pname = _param_name(k)
            if pname in params:
                pname = k.lower()
            params[pname] = _param_entry(v, k)
        if len(named_parts) == 1:
            _attach(named_parts[0], params)
        elif not any(f.get("type") == "model_params" for f in features):
            features.insert(0, {
                "id": "feat_model_params",
                "type": "model_params",
                "name": "Model Parameters",
                "geometry_refs": {},
                "parameters": params,
                "intent": {"role": "unscoped_dimensions"},
            })

    # (Advanced-feature / quality-helper detection now runs at the top via
    # _detect_advanced_features, so it is not skipped when there are no constants.)
    return feature_graph


# ── LLM API calls ──────────────────────────────────────────────────────────────

def _merge_llm_config(
    llm_config: dict[str, Any] | None,
    *,
    api_key: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    config = dict(llm_config or {})
    if not config:
        config = {
            "provider": "anthropic",
            "model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6"),
            "base_url": os.environ.get("ANTHROPIC_BASE_URL") or None,
        }
    if model:
        config["model"] = model
    if api_key:
        config["api_key"] = api_key
    return config


def _generate_llm_text(
    settings: Any,
    *,
    llm_config: dict[str, Any] | None,
    system_prompt: str,
    user_prompt: str,
    api_key: str | None = None,
    model: str | None = None,
) -> str:
    from . import agent_engine

    provider = agent_engine._build_provider(
        settings,
        _merge_llm_config(llm_config, api_key=api_key, model=model),
    )
    try:
        return provider.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=False,
        )
    except TypeError:
        # Test doubles and older local providers may not expose json_mode yet.
        return provider.generate(system_prompt=system_prompt, user_prompt=user_prompt)


# ── build123d subprocess execution ────────────────────────────────────────────

_DESIGN_RULE_MARKER = "__AIENG_DESIGN_RULE_VIOLATION__"


class DesignRuleViolation(RuntimeError):
    """A build failed because an authored require()/assert design rule failed.

    Distinct from a generic build error so the tool layer can surface it as a
    structured ``design_rule_violation`` rather than ``execution_failed``.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.design_rule_message = message


def _extract_design_rule_violation(stderr_text: str | None) -> str | None:
    """Return the design-rule message emitted by the runner, or None.

    Pure: scans subprocess stderr for the marker line the runner's excepthook
    prints when a require()/assert fails.
    """
    if not stderr_text:
        return None
    for line in stderr_text.splitlines():
        stripped = line.strip()
        if stripped.startswith(_DESIGN_RULE_MARKER):
            msg = stripped[len(_DESIGN_RULE_MARKER):].strip()
            return msg or "design-rule assertion failed"
    return None


def _extract_source_label_map(source_code: str) -> dict[str, dict[str, Any]]:
    """Extract explicit variable `.label` / `.color` assignments from build123d code."""
    import ast

    def _rgb(node: ast.AST) -> list[float] | None:
        if isinstance(node, (ast.Tuple, ast.List)):
            values = list(node.elts)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Color"
        ):
            values = list(node.args)
        else:
            return None
        if len(values) < 3:
            return None
        rgb: list[float] = []
        for value in values[:3]:
            if not isinstance(value, ast.Constant) or not isinstance(value.value, (int, float)):
                return None
            rgb.append(float(value.value))
        return rgb

    try:
        tree = ast.parse(source_code)
    except SyntaxError:
        return {}

    hints: dict[str, dict[str, Any]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if not (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.attr in {"label", "color"}
            ):
                continue
            name = target.value.id
            if target.attr == "label":
                if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                    hints.setdefault(name, {})["label"] = node.value.value
            else:
                rgb = _rgb(node.value)
                if rgb is not None:
                    hints.setdefault(name, {})["color"] = rgb
    return hints


def _runner_subprocess_env() -> dict[str, str]:
    """Explicit environment for CAD runner subprocesses.

    On Windows, in-process gmsh use corrupts the NATIVE Win32 environment block
    that a child inherits when ``env=None`` (PATH loses even System32) while
    Python's ``os.environ`` stays intact — the same failure class fixed for the
    solver launches in simulation_runner (#467). Every CAD runner spawn hands
    the child a snapshot of ``os.environ`` so a prior in-process mesh (or the
    MCP server's gmsh preload) can never poison the build subprocess.

    Every runner spawn must ALSO pass ``stdin=subprocess.DEVNULL``: under the
    MCP stdio server the parent's stdin is the JSON-RPC protocol pipe, and on
    Windows a child that inherits it blocks at interpreter startup and never
    executes at all (measured 2026-08-10 — even ``python -c "print('hi')"``
    hangs until its timeout; with DEVNULL it returns instantly).
    """
    env = dict(os.environ)
    if sys.platform == "linux":
        # BLAS thread stacks can exhaust the CAD address-space limit during preview.
        env.setdefault("OPENBLAS_NUM_THREADS", "1")
    return env


_IMPORTED_STEP = "geometry/source.step"


def stored_source(archive: zipfile.ZipFile | PackageReadCache) -> str | None:
    """The model's build123d source. An imported STEP is its own one-line base."""
    names = set(archive.namelist())
    if "geometry/source.py" in names:
        return archive.read("geometry/source.py").decode("utf-8")
    if _IMPORTED_STEP not in names or names & {"geometry/generated.step", "geometry/shape_ir.json"}:
        return None
    digest = hashlib.sha256(archive.read(_IMPORTED_STEP)).hexdigest()
    return (
        "from build123d import *\n"
        "# The part as imported. Change it with mode=append, starting from previous_result.\n"
        f'result = imported_step("{digest}")\n'
    )


def imported_step_input(package: Path | None, code: str) -> dict[str, bytes]:
    """Executor argument carrying the packaged import, when ``code`` builds on it."""
    if "imported_step(" not in code or package is None or not package.exists():
        return {}
    return _packaged_step_input(package)


def _packaged_step_input(package: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(package) as archive:
        return {"imported_step": archive.read(_IMPORTED_STEP)} if _IMPORTED_STEP in archive.namelist() else {}


# Stored sources carry this line, so it stays plain build123d; the runner swaps it.
_APPEND_BOUNDARY = "previous_result = result.part if hasattr(result, 'part') else result\n"


def _build_build123d_runner_script(code: str, timeout: int, template: str | None = None) -> str:
    source_hints = json.dumps(_extract_source_label_map(code), sort_keys=True)
    return (
        _build_resource_limit_preamble(_resource_limits_from_env(timeout))
        + (template if template is not None else _RUNNER_TEMPLATE)
        .replace("__AIENG_GENERATED_CODE__",
                 code.replace(_APPEND_BOUNDARY, "previous_result = _aieng_previous_step(result)\n"))
        .replace("__AIENG_SOURCE_LABEL_HINTS__", source_hints)
    )


def _execute_build123d_code(
    code: str,
    timeout: int = 60,
    *,
    stdout_sink: list[str] | None = None,
    runner_template: str | None = None,
    imported_step: bytes | None = None,
    generated_step: bytes | None = None,
) -> tuple[bytes, bytes, bytes, dict[str, Any], Any]:
    """Execute build123d code in a subprocess (blocking).

    Returns ``(step_bytes, stl_bytes, glb_bytes, topology_map, mesh_meta)``.
    ``mesh_meta`` carries per-body color/triangle metadata for the thumbnail
    renderer; it is returned explicitly so it cannot leak into persisted
    topology maps. Used by the non-streaming code path; the streaming variant
    ``_execute_build123d_code_streaming`` runs a near-identical subprocess but
    yields periodic heartbeats so the SSE client sees progress during a long
    build123d invocation.

    An optional ``stdout_sink`` receives captured stdout on completion, failure
    or timeout without changing the tuple API.
    """
    runner_script = _build_build123d_runner_script(code, timeout, runner_template)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        runner_path = tmp / "runner.py"
        runner_path.write_text(runner_script, encoding="utf-8")
        if imported_step is not None:
            (tmp / "imported.step").write_bytes(imported_step)
        if generated_step is not None:
            (tmp / "generated.step").write_bytes(generated_step)
        out_step = tmp / "result.step"
        out_topo = tmp / "topology.json"
        out_stl = tmp / "result.stl"
        out_glb = tmp / "result.glb"

        try:
            proc = run_limited(
                [sys.executable, str(runner_path), str(out_step), str(out_topo), str(out_stl), str(out_glb)],
                memory_mb=_resource_limits_from_env(timeout).max_memory_mb,
                label="build123d execution",
                capture_output=True,
                text=True,
                timeout=timeout,
                env=_runner_subprocess_env(),
                stdin=subprocess.DEVNULL,
                popen=warm_python.builds.popen,
            )
            warm_python.builds.prepare(_runner_subprocess_env())
        except (subprocess.TimeoutExpired, MemoryCapExceeded) as exc:
            if stdout_sink is not None:
                output = exc.stdout or ""
                stdout_sink.append(output.decode("utf-8", "replace") if isinstance(output, bytes) else output)
            if isinstance(exc, MemoryCapExceeded):
                raise
            # Match the streaming path's failure mode: surface a clean RuntimeError
            # instead of letting a raw TimeoutExpired propagate to callers.
            raise RuntimeError(
                f"build123d execution timed out after {timeout}s"
            ) from exc

        if stdout_sink is not None:
            stdout_sink.append(proc.stdout or "")
        if proc.returncode != 0:
            drv = _extract_design_rule_violation(proc.stderr)
            if drv is not None:
                raise DesignRuleViolation(drv)
            stderr_excerpt = proc.stderr[-2000:] if proc.stderr else "(no stderr)"
            raise RuntimeError(
                f"build123d execution failed (exit {proc.returncode}):\n{stderr_excerpt}"
            )

        step_bytes = out_step.read_bytes() if out_step.exists() else b""
        stl_bytes = out_stl.read_bytes() if out_stl.exists() else b""
        glb_bytes = out_glb.read_bytes() if out_glb.exists() else b""
        topo: dict[str, Any] = (
            json.loads(out_topo.read_text(encoding="utf-8"))
            if out_topo.exists()
            else {}
        )
        # mesh_meta.json is best-effort: when present, it carries per-body color
        # and triangle counts for the thumbnail renderer. Return it explicitly so
        # transient thumbnail metadata never leaks into persisted topology maps.
        mesh_meta: Any = None
        mesh_meta_path = out_stl.with_name("mesh_meta.json")
        if mesh_meta_path.exists():
            try:
                mesh_meta = json.loads(mesh_meta_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return step_bytes, stl_bytes, glb_bytes, topo, mesh_meta


# PIRA: response-only cap; subprocess output is still fully captured in memory.
_PRINTED_OUTPUT_MAX_CHARS = 12_000


def _printed_output(printed: list[str]) -> dict[str, Any]:
    text = "".join(printed)
    if not text:
        return {}
    if len(text) <= _PRINTED_OUTPUT_MAX_CHARS:
        return {"stdout": text}
    return {"stdout": text[:_PRINTED_OUTPUT_MAX_CHARS], "stdout_truncated": True, "stdout_chars": len(text)}


def _shapelist_volume_hint(error: str) -> str:
    if not error.rstrip().endswith("\nAttributeError: 'ShapeList' object has no attribute 'volume'"):
        return ""
    return (
        " A boolean can return a shape or a ShapeList. Sum disjoint solids "
        "(empty difference = 0) and check both directions for a and b:\n"
        "from build123d import ShapeList\n"
        "def solid_volume(x):\n"
        "    shapes = x if isinstance(x, ShapeList) else [x]\n"
        "    return sum(s.volume for shape in shapes for s in shape.solids())\n"
        "print(solid_volume(a - b), solid_volume(b - a))"
    )


# Package topology records selectable groups, not physical bodies. Share the
# runner's normalization and label recovery, then measure the actual BRep.
_VALIDATION_PREFIX = """\
import sys
# Flush newline checkpoints before a timeout can kill the validation process.
sys.stdout.reconfigure(line_buffering=True)
"""

_VALIDATION_RUNNER_TEMPLATE = _VALIDATION_PREFIX + """
# OCCT can widen operand tolerances during a comparison, hiding a defect
# from the final BRepCheck. Keep build123d's Boolean dispatch and cleanup.
from build123d import Shape as _PreviewShape
_preview_bool_op = _PreviewShape._bool_op


def _preview_non_destructive(self, args, tools, operation):
    operation.SetNonDestructive(True)
    return _preview_bool_op(self, args, tools, operation)


_PreviewShape._bool_op = _preview_non_destructive
""" + _RUNNER_PREFIX + """
def _validation_summary(shape):
    names = {}
    for name, part, _ in _collect_parts(shape):
        if not name:
            continue
        for solid in part.solids():
            names[solid] = name

    bodies = []
    for i, solid in enumerate(shape.solids(), 1):
        bodies.append({
            "type": "solid", "id": f"body_{i:03d}", "name": names.get(solid),
            "bounding_box": _solid_bounds(solid.bounding_box()),
            "volume": float(solid.volume),
            "area": float(solid.area),
        })
    try:
        from OCP.BRepCheck import BRepCheck_Analyzer
        brep_valid = BRepCheck_Analyzer(shape.wrapped).IsValid()
    except Exception:
        # Preserve build measurements if native analysis is unavailable.
        brep_valid = None
    return {"entities": bodies, "face_count": len(shape.faces()), "brep_valid": brep_valid}


_preview_summary = _validation_summary(result)
# __PREVIEW_WALLS__
Path(sys.argv[2]).write_text(json.dumps(_preview_summary), encoding="utf-8")
"""

# Mesh the same normalized result in the runner's disposable directory.
_VALIDATION_THUMBNAIL = """
if _preview_summary["brep_valid"] is not False and _preview_summary["entities"]:
    try:
        from build123d import export_stl as _preview_stl
        _preview_stl(result, sys.argv[3])
    except Exception:
        # Optional mesh unavailable; retain the measurements.
        Path(sys.argv[3]).unlink(missing_ok=True)
"""


_PREVIEW_GENERATED_STEP = """
def generated_step(sha256):
    import hashlib

    path = Path(__file__).with_name("generated.step")
    if not path.is_file() or type(sha256) is not str or hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
        raise RuntimeError(
            "geometry/generated.step is missing or changed. Use project_id and the exact sha256 "
            "from aieng.inspect_package face_query step_member=generated."
        )
    return _step_shape(path)
"""


# Snapshot only a digest-checked import actually used by the fragment, before
# in-place moves or other edits. Never replay the code to recover the baseline.
_PREVIEW_IMPORT = """
_preview_original = None
_checked_import = imported_step
def imported_step(sha256):
    global _preview_original
    shape = _checked_import(sha256)
    if _preview_original is None:
        try:
            from copy import deepcopy
            _preview_original = deepcopy(shape)
        except Exception:
            pass
    return shape
"""

_PREVIEW_WALLS = """
if (_preview_original is not None and _preview_summary["brep_valid"] is True
        and len(_preview_summary["entities"]) == 1):
    try:
        from build123d import GeomType
        from OCP.BRepCheck import BRepCheck_Analyzer
        def _preview_cylinders(shape):
            return {str(i): _face_entity(f, str(i), "body_001")
                    for i, f in enumerate(shape.solids()[0].faces().filter_by(GeomType.CYLINDER))}

        if len(_preview_original.solids()) == 1 and BRepCheck_Analyzer(_preview_original.wrapped).IsValid():
            _preview_summary["walls"] = [_preview_cylinders(s) for s in (_preview_original, result)]
    except Exception:
        pass  # Optional annotation; keep the ordinary preview.
"""


def _bore_caption(before: dict, after: dict, baseline: str) -> tuple[list[str], str, list] | None:
    from .cylinder_changes import cylinder_changes

    changes = [c for c in cylinder_changes("", before, after)
               if c["kind"] == "diameter" and not c.get("surface")]
    if len(changes) != 1 or changes[0]["count"] != 1:
        return None
    change = changes[0]
    face = after[change["face_ids"][0]]
    axis = list(map(abs, face["axis"]))
    if axis.count(0) != 2 or 1 not in axis:
        return None
    i = axis.index(1)
    box = face["bounding_box"]
    # A full sweep alone doesn't rule out a wall interrupted by a cross-cut.
    for wall in (*before.values(), *after.values()):
        if wall.get("cylinder_facing") != "inward" or not math.isclose(
                wall["sweep_radians"], math.tau, abs_tol=1e-6):
            continue
        if list(map(abs, wall["axis"])) != axis:
            continue
        low, high = wall["bounding_box"][i::3]
        if not math.isclose(wall["area"], math.tau * wall["radius"] * (high - low), abs_tol=0.0001):
            return None

    def mm(value):
        return f"{value or 0:.4f}".rstrip("0").rstrip(".")

    center = ", ".join(f"{a}={mm(face['center'][j])}" for j, a in enumerate("XYZ") if j != i)
    return [
        f"{baseline} STEP to preview: bore diameter {mm(change['before'])} to {mm(change['after'])} mm",
        f"{'XYZ'[i]} axis at {center}; {'XYZ'[i]}={mm(box[i])} to {mm(box[i+3])} mm",
        "One measured wall only; not a fit check or full diff.",
    ], ("side", "front", "top")[i], box


def _caption_preview(image: str, lines: list[str], view: str, box: list, projections: dict) -> str:
    import base64
    import io
    from PIL import Image, ImageDraw, ImageFont

    mesh = Image.open(io.BytesIO(base64.b64decode(image)))
    size = mesh.width // 36
    detail = ImageFont.load_default(size=size)
    headline = ImageFont.load_default(size=size * 3 // 2)
    baseline, result = lines[0].split(": ", 1)
    rows = []
    y = size // 2
    for line, font, color in (
        (result.capitalize(), headline, "#72e6d4"),
        (baseline, detail, "white"),
        (lines[1], detail, "white"),
        (lines[2], detail, "#cad8e6"),
    ):
        row = ""
        for word in line.split():
            candidate = f"{row} {word}".strip()
            if row and font.getlength(candidate) > mesh.width - 2 * size:
                rows.append((y, row, font, color))
                y += font.size + size // 3
                row = word
            else:
                row = candidate
        rows.append((y, row, font, color))
        y += font.size + size // 3

    header = y + size // 2
    canvas = Image.new("RGB", (mesh.width, mesh.height + header), "#15283c")
    canvas.paste(mesh, (0, header))
    draw = ImageDraw.Draw(canvas)
    for y, row, font, color in rows:
        draw.text((size, y), row, font=font, fill=color)
    # The axis view can superimpose opposite walls; iso shows their depth.
    for label in (view, "iso"):
        if label not in projections:
            continue
        from itertools import product
        from mpl_toolkits.mplot3d import proj3d

        # Frame the whole wall, including depth in the slightly tilted views.
        matrix, transform = projections[label]
        corners = product(*zip(box[:3], box[3:]))
        xs, ys = zip(*(transform.transform(proj3d.proj_transform(*p, matrix)[:2]) for p in corners))
        for x, dx in ((min(xs), -1), (max(xs), 1)):
            for y, dy in ((canvas.height - max(ys), -1), (canvas.height - min(ys), 1)):
                u, v = round(x) + 5 * dx, round(y) + 5 * dy
                for color, width in (("white", 5), ("#b92332", 3)):
                    draw.line([(u - 6 * dx, v), (u, v), (u, v - 6 * dy)], fill=color, width=width)
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


_PREVIEW_MEMBERS = {"imported_step": _IMPORTED_STEP, "generated_step": "geometry/generated.step"}


def _preview_step_inputs(package: Path, helpers: set[str]) -> dict[str, bytes]:
    if "generated_step" not in helpers:
        return _packaged_step_input(package)

    # Match face_query's bounded validation and read both inputs from the same snapshot.
    from .runtime_registry.aieng import _copy_valid_package

    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "snapshot.aieng"
        _copy_valid_package(package, snapshot)
        with zipfile.ZipFile(snapshot) as archive:
            return {key: archive.read(member) for key, member in _PREVIEW_MEMBERS.items()
                    if key in helpers and member in archive.namelist()}


def _preview_step_usage(code: str) -> tuple[set[str], bool]:
    """Detect packaged helper reads and direct build123d STEP calls, respectively."""
    if "import_step" not in code and not any(key in code for key in _PREVIEW_MEMBERS):
        return set(), False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set(), False  # Let the runner report the fragment error.
    modules = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
               for alias in node.names if alias.name == "build123d"}
    packaged = set()
    external = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _PREVIEW_MEMBERS and isinstance(node.ctx, ast.Load):
            packaged.add(node.id)
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == "import_step":
                external = True
            elif (isinstance(fn, ast.Attribute) and fn.attr == "import_step"
                  and isinstance(fn.value, ast.Name) and fn.value.id in modules):
                external = True
    return packaged, external


def validate_subpart(settings: Any, inp: dict[str, Any]) -> dict[str, Any]:
    """Run an isolated fragment, returning stdout and optional solid validation.

    Runs the fragment through the same sandboxed subprocess as
    ``cad.execute_build123d`` but in a throwaway temp dir — **no project is
    modified and no package artifact is written**. It answers "would this
    sub-structure build into a usable solid?" so an agent can verify a sketch->
    solid, a boolean, or one sub-assembly *before* committing it to a complex
    model, instead of one-shotting the whole script and hoping.

    A native BRepCheck failure vetoes build sanity for the whole preview.
    Without native evidence, valid reports non-empty build sanity alone.
    If execution leaves no ``result`` variable, return ``mode: inspect`` without
    a validity claim or geometry export. Errors never count as inspections.
    Returned stdout is capped at 12,000 characters, not subprocess capture memory.
    """
    code = str(inp.get("code") or "").strip()
    if not code:
        return {
            "status": "error",
            "code": "missing_code",
            "message": "code is required (a build123d fragment to inspect or validate).",
        }
    timeout = inp.get("timeout", 60)
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        timeout = 60
    timeout = max(1, min(timeout, 600))

    # Test the executed namespace, not assignment-looking text: comments,
    # annotations and conditional/dynamic bindings must follow Python semantics.
    inspection_exit = (
        '\nif "result" not in globals():\n'
        '    import pathlib as _aieng_inspect_pathlib, sys as _aieng_inspect_sys\n'
        '    _aieng_inspect_pathlib.Path(_aieng_inspect_sys.argv[2]).write_text('
        '\'{"_aieng_inspect": true}\', encoding="utf-8")\n'
        '    raise SystemExit(0)\n'
    )
    inputs = {}
    project_id = inp.get("project_id")
    helpers, uses_external_step = _preview_step_usage(code)
    if project_id and helpers:
        from .project_io import require_project_package

        try:
            inputs = _preview_step_inputs(require_project_package(settings, project_id), helpers)
        except (HTTPException, OSError, TypeError, ValueError, zipfile.BadZipFile, RuntimeError):
            return {"status": "error", "code": "package_unavailable",
                    "message": "Cannot read the project's .aieng package for STEP preview."}

    thumbnail = inp.get("thumbnail") is True
    runner = _VALIDATION_RUNNER_TEMPLATE + (_VALIDATION_THUMBNAIL if thumbnail else "")
    prelude = _PREVIEW_GENERATED_STEP if "generated_step" in helpers else ""
    # No single baseline for a fragment referencing both packaged members.
    compare = thumbnail and len(helpers) == 1 and bool(inputs) and not uses_external_step
    if compare:
        helper, = helpers
        prelude += _PREVIEW_IMPORT.replace("imported_step", helper)
        runner = runner.replace("# __PREVIEW_WALLS__", _PREVIEW_WALLS)
    runner = runner.replace("__AIENG_GENERATED_CODE__", prelude + "__AIENG_GENERATED_CODE__")
    printed: list[str] = []
    try:
        _step, stl, _glb, topo, _mesh_meta = _execute_build123d_code(
            code + inspection_exit, timeout=timeout, stdout_sink=printed,
            runner_template=runner, **inputs,
        )
    except DesignRuleViolation as exc:
        return {
            "status": "invalid",
            "code": "design_rule_violation",
            "valid": False,
            "executed": True,
            "checks": [{"name": "design_rules", "status": "fail", "detail": str(exc)}],
            "message": f"A require()/assert design rule failed: {exc}",
            "honesty": "Read-only build-sanity check on an isolated fragment. No project was modified.",
            **_printed_output(printed),
        }
    except RuntimeError as exc:
        if str(exc) == f"build123d execution timed out after {timeout}s":
            message = (
                "Preview timed out. Geometry remains unverified. Isolate the slow operation. "
                "If fusion stalls at exactly matching split faces, remove both internal caps "
                "at each joint and try Solid(Shell(exterior_faces)). "
                "Verify one valid solid, expected volume and clear openings before committing."
            )
        else:
            message = "The fragment did not build. Fix the error before committing it."
            message += _shapelist_volume_hint(str(exc))
        return {
            "status": "invalid",
            "code": "build_failed",
            "valid": False,
            "executed": False,
            "checks": [{"name": "builds", "status": "fail", "detail": str(exc)[-1500:]}],
            "message": message,
            "honesty": "Read-only build-sanity check on an isolated fragment. No project was modified.",
            **_printed_output(printed),
        }

    if isinstance(topo, dict) and topo.get("_aieng_inspect") is True:
        return {
            "status": "ok",
            "mode": "inspect",
            "executed": True,
            **_printed_output(printed),
            "honesty": "Executed without a result variable; no solid validation or geometry export. No project was modified.",
        }

    ents = topo.get("entities", []) if isinstance(topo, dict) else []
    solids = [e for e in ents if e.get("type") == "solid"]
    faces = [e for e in ents if e.get("type") == "face"]

    boxes = [
        e["bounding_box"] for e in solids
        if isinstance(e.get("bounding_box"), list) and len(e["bounding_box"]) == 6
    ]
    union_bbox = None
    if boxes:
        union_bbox = [min(b[i] for b in boxes) for i in range(3)] + [
            max(b[i + 3] for b in boxes) for i in range(3)
        ]
    vols = [e.get("volume") for e in solids if isinstance(e.get("volume"), (int, float))]
    areas = [e.get("area") for e in solids if isinstance(e.get("area"), (int, float))]
    total_vol = round(sum(vols), 4) if vols else None
    total_area = round(sum(areas), 4) if areas else None
    non_empty = bool(total_vol and total_vol > 1e-9)
    brep_valid = topo.get("brep_valid")
    brep_status = "pass" if brep_valid is True else "fail" if brep_valid is False else "unknown"

    checks: list[dict[str, Any]] = [
        {"name": "builds", "status": "pass", "detail": "Fragment executed and produced geometry."},
        {
            "name": "non_empty_solid",
            "status": "pass" if non_empty else "fail",
            "detail": (
                f"total solid volume {total_vol} mm^3"
                if non_empty
                else "no solid with positive volume — the fragment produced an empty/degenerate shape."
            ),
        },
        {
            "name": "body_count",
            "status": "pass" if len(solids) == 1 else ("warn" if len(solids) > 1 else "fail"),
            "detail": (
                f"{len(solids)} solid bod{'y' if len(solids) == 1 else 'ies'}. "
                "Multiple bodies are expected for a sub-assembly; 0 means nothing solid was built."
            ),
        },
        {
            "name": "brep_validity",
            "status": brep_status,
            "detail": f"OCP BRepCheck_Analyzer on the whole normalized preview result: {brep_status}.",
        },
    ]

    valid = non_empty and len(solids) >= 1 and brep_valid is not False
    if valid and uses_external_step:
        checks.append({
            "name": "step_portability",
            "status": "warn",
            "detail": (
                "import_step depends on a local path; the external file is not packaged. "
                "For a portable rebuild, import one combined STEP with separate solids "
                "and load it with imported_step(digest)."
            ),
        })
    response = {
        "status": "ok",
        "valid": valid,
        "executed": True,
        "solid_count": len(solids),
        "face_count": topo.get("face_count", len(faces)),
        "named_parts": [e.get("name") for e in solids if e.get("name")],
        "total_volume_mm3": total_vol,
        "total_area_mm2": total_area,
        "bounding_box": union_bbox,
        "parts": [
            {
                "name": e.get("name") or e.get("id"),
                "volume_mm3": round(e["volume"], 4) if e.get("volume") is not None else None,
                "area_mm2": round(e["area"], 4) if e.get("area") is not None else None,
                "bounding_box": e.get("bounding_box"),
            }
            for e in solids
        ],
        "checks": checks,
        **_printed_output(printed),
        "honesty": (
            "Read-only preview only. No project was modified or saved geometry validated. "
            "'valid' requires a non-empty solid and no reported BRep failure; unknown means "
            "build sanity only. No guarantee of watertightness, freedom from self-intersections "
            "or manufacturability."
        ),
        "next": (
            "Fix the preview geometry and validate again." if not valid else
            "Native validity is unknown; verify the preview geometry separately." if brep_valid is not True else
            "Commit via cad.execute_build123d (mode=append) or cad.replace_part only within "
            "your approved modeling plan."
        ),
    }
    if thumbnail and valid:
        projections = {}
        image = render_mesh_thumbnail(stl, projections=projections) if compare else render_mesh_thumbnail(stl)
        if image:
            if compare and brep_valid is True and len(solids) == 1 and topo.get("walls"):
                try:
                    baseline = "Saved" if helper == "generated_step" else "Original"
                    caption = _bore_caption(*topo["walls"], baseline)
                    if caption and inputs == _preview_step_inputs(require_project_package(settings, project_id), helpers):
                        image = _caption_preview(image, *caption, projections)
                except Exception:
                    pass  # Unsupported measurements or rendering must not break validation.
            response["thumbnail_png_base64"] = image
        else:
            response["preview_note"] = "No proposal image was generated. The saved model is unchanged."
    return response


def _resolve_package_for_assembly(settings: Any, project_id: str) -> tuple[Any, dict[str, Any] | None]:
    """Resolve a project's .aieng package path, or return an error dict."""
    from .project_io import get_project, resolve_project_path

    try:
        project = get_project(settings, project_id)
    except Exception:
        project = None
    if not project:
        return None, {"status": "error", "code": "project_not_found",
                      "message": f"project {project_id} not found."}
    pkg = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if not pkg or not Path(pkg).exists():
        return None, {"status": "error", "code": "package_not_found",
                      "message": (f"No .aieng package for project {project_id}. Build geometry first "
                                  "with cad.execute_build123d before authoring an assembly.")}
    return pkg, None


def define_assembly_part(settings: Any, project_id: str, inp: dict[str, Any]) -> dict[str, Any]:
    """Add/update one part in the project's assembly IR (authoring into Assembly IR v0)."""
    from aieng.converters import assembly_ir as _air

    pkg, err = _resolve_package_for_assembly(settings, project_id)
    if err is not None:
        return err
    return _air.define_assembly_part(
        pkg,
        part_id=inp.get("part_id"),
        name=inp.get("name"),
        role=str(inp.get("role") or "design_part"),
        geometry_ref=inp.get("geometry_ref"),
        transform=inp.get("transform"),
        material=inp.get("material"),
        editable=inp.get("editable"),
    )


def define_assembly_mate(settings: Any, project_id: str, inp: dict[str, Any]) -> dict[str, Any]:
    """Add/update one connection (mate) between two defined parts in the assembly IR."""
    from aieng.converters import assembly_ir as _air

    pkg, err = _resolve_package_for_assembly(settings, project_id)
    if err is not None:
        return err
    return _air.define_assembly_mate(
        pkg,
        connection_type=str(inp.get("connection_type") or inp.get("type") or ""),
        part_a=str(inp.get("part_a") or ""),
        part_b=str(inp.get("part_b") or ""),
        connection_id=inp.get("connection_id"),
        interface_a=inp.get("interface_a"),
        interface_b=inp.get("interface_b"),
        behavior=inp.get("behavior"),
        parameters=inp.get("parameters"),
        confidence=inp.get("confidence", "low"),
        limitations=inp.get("limitations"),
        mate_predicate=inp.get("mate_predicate"),
        mate_tolerance_mm=inp.get("mate_tolerance_mm"),
        expected_clearance_mm=inp.get("expected_clearance_mm"),
    )


def define_assembly_interface(settings: Any, project_id: str, inp: dict[str, Any]) -> dict[str, Any]:
    """Add/update one interface (part ↔ @face binding) in the assembly IR."""
    from aieng.converters import assembly_ir as _air

    pkg, err = _resolve_package_for_assembly(settings, project_id)
    if err is not None:
        return err
    return _air.define_assembly_interface(
        pkg,
        part_id=str(inp.get("part_id") or ""),
        semantic_role=str(inp.get("semantic_role") or inp.get("role") or ""),
        interface_id=inp.get("interface_id"),
        face_ids=inp.get("face_ids"),
        edge_ids=inp.get("edge_ids"),
        vertex_ids=inp.get("vertex_ids"),
    )


def _assembly_step(archive: zipfile.ZipFile, topo: dict[str, Any]) -> bytes | None:
    """Use the current build, or the matching STEP pair from a direct import."""
    names = set(archive.namelist())
    if "geometry/generated.step" in names:
        return archive.read("geometry/generated.step")
    # Edited builds may retain the original import as a construction input.
    if names & {"geometry/source.py", "geometry/shape_ir.json"}:
        return None
    normalized = "geometry/normalized.step"
    metadata = topo.get("metadata") or {}
    if (not {_IMPORTED_STEP, normalized} <= names
            or metadata.get("source_geometry") != normalized
            or metadata.get("real_step_parsing") is not True):
        return None
    # The importer copies source verbatim; topology is extracted from normalized.
    step = archive.read(normalized)
    return step if step and step == archive.read(_IMPORTED_STEP) else None


def _inspection_fidelity() -> dict[str, Any]:
    return {
        "level": None, "score": None, "findings": [],
        "note": "Modeling style is not assessed during direct STEP inspection.",
    }


def _query_solids(topology: dict[str, Any]) -> list[dict[str, Any]]:
    entities = topology.get("entities") if isinstance(topology, dict) else None
    if not isinstance(entities, list):
        return []
    return [e for e in entities if isinstance(e, dict) and e.get("type") == "solid"]


def _solid_query_box(solid: dict[str, Any]) -> list[float] | None:
    box = solid.get("bounding_box")
    if not isinstance(box, list) or len(box) != 6:
        return None
    try:
        if not all(type(v) in (int, float) and math.isfinite(v) for v in box):
            return None
    except OverflowError:
        return None
    return box if all(box[i] < box[i + 3] for i in range(3)) else None


def _part_reference_hint(solids: list[dict[str, Any]]) -> dict[str, Any]:
    candidates = []
    truncated = False
    for solid in solids:
        item = {}
        for key in ("id", "name"):
            value = solid.get(key)
            if isinstance(value, str) and value.strip():
                if len(value) <= 128 and value.isprintable():
                    item[key] = value
                else:
                    truncated = True  # Never present a shortened reference as exact.
        if not item:
            continue
        if len(candidates) == 12:
            truncated = True
            break
        box = _solid_query_box(solid)
        if box is not None:
            item["bounding_box_mm"] = box
        candidates.append(item)
    return {
        "candidates": candidates,
        "truncated": truncated,
        "guidance": "Use an exact unique solid id or name for part_name or part_a and part_b. "
                    "Boxes are for orientation only; exact checks require a unique STEP match. "
                    "See aieng_inspect_package topology.entities for all solids (geometry/topology_map.json).",
    }


def _validation_model(zf: zipfile.ZipFile) -> tuple[dict, dict, bytes | None]:
    def document(name: str) -> dict:
        return json.loads(zf.read(name).decode("utf-8")) if name in zf.namelist() else {}

    topo = document("geometry/topology_map.json")
    fg = document("graph/feature_graph.json")
    return topo, fg, _assembly_step(zf, topo)


def _validation_ids(topo: dict, fg: dict, step_bytes: bytes | None, targets: list) -> tuple[str | None, str]:
    from .project_io import compute_topology_hash

    geometry_id = compute_topology_hash(topo)
    identity = {
        "version": 1,
        "geometry_id": geometry_id,
        "feature_graph": fg,
        "step_sha256": hashlib.sha256(step_bytes).hexdigest() if step_bytes is not None else None,
        "targets": targets,
    }
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    acceptance_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return geometry_id, acceptance_id


def validate_targets(settings: Any, project_id: str, inp: dict[str, Any]) -> dict[str, Any]:
    """Read-only: check declared geometry targets against the built model (#291, #296).

    Verifies the exact geometric promises (named parts present, overall/part bbox
    size + center within tolerance, part count, no floating/deep-overlap) from the
    package's topology + feature graph. Exact B-Rep checks (interference,
    coaxiality, flushness, clearance) run in a sandboxed subprocess on the STEP
    geometry. The acceptance ID identifies these inputs, not approval of the
    design, brief prose, CAE results or requirements outside the target list.
    """
    from aieng.converters.geometry_targets import (
        BREP_TARGET_KINDS,
        needs_step_bounds,
        validate_geometry_targets,
    )
    from .brep_geometry_checks import run_brep_checks

    expected = inp.get("expected_acceptance_id")
    if "expected_acceptance_id" in inp and (
        not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)
    ):
        return {"status": "error", "code": "invalid_acceptance_id",
                "message": "expected_acceptance_id must be 64 lowercase hexadecimal characters."}

    targets = inp.get("targets")
    motion_id = inp.get("expected_motion_id")
    preview = "preview_motion" in inp
    if "expected_motion_id" in inp:
        if preview:
            return {"status": "error", "code": "conflicting_motion_inputs",
                    "message": "Do not combine preview_motion with expected_motion_id."}
        if not isinstance(motion_id, str) or not re.fullmatch(r"[0-9a-f]{64}", motion_id):
            return {"status": "error", "code": "invalid_motion_id",
                    "message": "expected_motion_id must be 64 lowercase hexadecimal characters."}
    if (preview or motion_id is not None) and (expected is None or not isinstance(targets, list) or not targets):
        return {"status": "error", "code": "missing_motion_inputs",
                "message": "Pass explicit ordered targets and expected_acceptance_id for travel clearance."}

    targets_source = "explicit"
    if not isinstance(targets, list) or not targets:
        # fall back to the CAD brief's targets (#290) — closes the plan→verify loop
        brief, err = _checked_cad_brief(settings, project_id)
        if err:
            return err
        targets = brief["validation_targets"] if brief else []
        targets_source = "cad_brief"
        if not targets:
            return {"status": "error", "code": "missing_targets",
                    "message": "Pass a non-empty targets list, or author a CAD brief first "
                               "(cad.author_brief) so its validation_targets are used."}
    pkg, err = _resolve_package_for_assembly(settings, project_id)
    if err is not None:
        return err
    motion = None
    try:
        with zipfile.ZipFile(pkg, "r") as zf:
            if preview:
                from .cad_acceptance import _check_preview

                motion = inp["preview_motion"]
                try:
                    topo, fg, step_bytes = _check_preview(zf, targets, expected, motion)
                except Exception:
                    return {"status": "error", "code": "invalid_motion_preview",
                            "message": "Check current targets, ID and motion groups. Stop on invalid saved checks; "
                                       "use expected_motion_id for reviewed saved motion instead."}
            elif motion_id is None:
                topo, fg, step_bytes = _validation_model(zf)
            else:
                from .cad_acceptance import _check_model, _read_record

                try:
                    record = _read_record(zf)
                    if record.get("motion_id") != motion_id or record["acceptance_id"] != expected:
                        raise ValueError("Mismatched saved IDs")
                    topo, fg, step_bytes = _check_model(zf, record)
                    motion = record["motion_criteria"]
                except Exception:
                    return {"status": "error", "code": "motion_mismatch",
                            "message": "Missing, invalid or mismatched saved motion checks. Stop and review."}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "code": "package_read_error", "message": f"{type(exc).__name__}: {exc}"}
    if not topo.get("entities"):
        return {"status": "error", "code": "no_geometry",
                "message": "No geometry to validate — build the model with cad.execute_build123d first."}

    geometry_id, acceptance_id = _validation_ids(topo, fg, step_bytes, targets)
    if expected is not None and expected != acceptance_id:
        return {"status": "error", "code": "acceptance_mismatch",
                "message": "Current validation inputs do not match expected_acceptance_id."}

    brep_results: dict[str, Any] | None = None
    brep_error: str | None = None
    measure_bounds = needs_step_bounds(topo, targets)
    step_bounds = {} if measure_bounds else None
    needs_brep = any(
        isinstance(t, dict) and t.get("kind") in BREP_TARGET_KINDS for t in targets
    )
    travel = None
    if needs_brep or measure_bounds or motion is not None:
        if step_bytes is None:
            brep_error = "No current STEP geometry; exact B-Rep checks unavailable"
        else:
            with tempfile.TemporaryDirectory() as tmpdir:
                step_path = Path(tmpdir) / "generated.step"
                step_path.write_bytes(step_bytes)
                try:
                    brep_timeout = max(1, min(int(inp.get("brep_timeout", 120)), 600))
                except (TypeError, ValueError):
                    brep_timeout = 120
                try:
                    brep_report = run_brep_checks(
                        step_path,
                        targets,
                        topology_map=topo,
                        timeout=brep_timeout,
                        measure_bounds=measure_bounds,
                        **({"motion_criteria": motion} if motion is not None else {}),
                    )
                except Exception as exc:
                    if motion is None:
                        raise
                    brep_report = {"error": f"B-Rep checker failed: {exc}"}
                if motion is not None:
                    if not isinstance(brep_report, dict):
                        brep_report = {"error": "Missing B-Rep report"}
                    travel = brep_report.get("travel_clearance")
                if measure_bounds:
                    step_bounds = brep_report.get("step_bounds", {})
                brep_results = brep_report.get("results")
                brep_error = brep_report.get("error")

    report = validate_geometry_targets(topo, fg, targets, brep_results=brep_results, step_bounds=step_bounds)
    out: dict[str, Any] = {"status": "ok", "project_id": project_id,
                           "geometry_id": geometry_id, "acceptance_id": acceptance_id,
                           "targets_source": targets_source, **report}
    if motion is not None:
        if (brep_error is not None or not isinstance(travel, dict)
                or travel.get("verdict") not in ("pass", "fail", "unknown")
                or not isinstance(travel.get("detail"), str)
                or type(travel.get("evaluations")) is not int or travel["evaluations"] < 0):
            travel = {"verdict": "unknown", "evaluations": 0,
                      "detail": brep_error or "Missing or invalid travel clearance result."}
        out["summary_scope"] = "Starting pose targets only"
        out["travel_clearance"] = {
            **travel,
            "scope": "Continuous rigid rotation: moving vs clearance bodies only. "
                     "No other pairs, general interference check or motion approval.",
        }
        if preview:
            out["motion_source"] = "preview"
            out["travel_clearance"].pop("motion_id", None)
        else:
            out["travel_clearance"]["motion_id"] = motion_id
        if travel["verdict"] == "fail" or (travel["verdict"] == "unknown" and out["verdict"] != "fail"):
            out["verdict"] = travel["verdict"]
    if brep_error:
        out["brep_honesty"] = f"Exact B-Rep checks could not run: {brep_error}"
    if any(t["kind"] in BREP_TARGET_KINDS and t["status"] == "unknown"
           and t["detail"].startswith(("part_a ", "part_b ")) for t in report["targets"]):
        out["part_reference_hint"] = _part_reference_hint(_query_solids(topo))
    return out


def _cad_brief_path(settings: Any, project_id: str) -> Path | None:
    from .main import project_dir

    try:
        return project_dir(settings, project_id) / "cad_brief.json"
    except Exception:
        return None


def load_cad_brief(settings: Any, project_id: str) -> dict[str, Any] | None:
    """Read a project's CAD brief sidecar (project dir, not the .aieng package, so
    it persists across rebuilds and is authorable before geometry exists).
    Return None for absence, an empty dict for an unreadable or non-object brief.
    """
    p = _cad_brief_path(settings, project_id)
    if p is None:
        return None
    try:
        brief = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return {}
    return brief if isinstance(brief, dict) else {}


def _brief_target_problem(targets: Any) -> str | None:
    from aieng.converters.geometry_targets import TARGET_KINDS

    if not isinstance(targets, list):
        return "validation_targets must be a list of target objects."
    for i, target in enumerate(targets):
        if not isinstance(target, dict):
            return f"validation_targets[{i}] must be a target object with a kind."
        kind = target.get("kind")
        if kind not in TARGET_KINDS:
            return f"validation_targets[{i}].kind is invalid ({kind!r}); use one of: {', '.join(TARGET_KINDS)}."
    return None


def _checked_cad_brief(settings: Any, project_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    brief = load_cad_brief(settings, project_id)
    if brief is None:
        return None, None
    warnings = brief.get("warnings", [])
    if not brief:
        problem = "Unreadable or empty cad_brief.json."
    elif not isinstance(warnings, list) or not all(isinstance(w, str) for w in warnings):
        problem = "Malformed warnings in cad_brief.json."
    elif any(w.startswith("dropped invalid validation_target:") for w in warnings):
        problem = "A previous save dropped one or more validation targets."
    else:
        problem = _brief_target_problem(brief.get("validation_targets"))
    if problem:
        return None, {"status": "error", "code": "invalid_cad_brief",
                      "message": f"{problem} Confirm the original requirements before restoring the complete "
                                 "validation_targets list with cad.author_brief."}
    return brief, None


def _project_not_found_with_create_hint(
    project_id: str,
    *,
    payload: dict[str, Any] | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    name = str((payload or {}).get("name") or "").strip()
    create_input: dict[str, Any] = {}
    if name:
        create_input["name"] = name
    return {
        "status": "error",
        "code": "project_not_found",
        "message": message or f"project {project_id} not found.",
        "recommended_next_calls": [
            {
                "tool": "aieng.create_project",
                "input": create_input,
                "reason": (
                    "No project with this id exists yet. Create one, then retry "
                    "cad.execute_build123d with the returned project_id."
                ),
            }
        ],
    }


def _local_brief_path(settings: Any, project_id: str) -> Path | None:
    """Require a real local project, not an alias or a detached sidecar."""
    from .project_io import get_project

    path = _cad_brief_path(settings, project_id)
    if path is None:
        return None
    try:
        root = settings.projects_root.resolve(strict=True)
        directory = root / project_id
        if path.parent.resolve(strict=True) != directory:
            return None
        metadata = directory / "metadata.json"
        if metadata.resolve(strict=True) != metadata or not metadata.is_file() or metadata.stat().st_nlink != 1:
            return None
        if path.resolve() != directory / path.name or path.is_symlink():
            return None
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            return None
        if get_project(settings, project_id).get("id") != project_id:
            return None
    except (HTTPException, OSError, RuntimeError, TypeError, ValueError):
        return None
    return directory / path.name


def _targets_id(brief: dict[str, Any]) -> str:
    identity = {key: brief.get(key) for key in ("units", "coordinate_convention", "validation_targets")}
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _reuse_brief_targets(settings: Any, project_id: str, inp: dict[str, Any], brief: dict[str, Any]) -> None:
    from aieng.converters.cad_brief import _UNITS

    ref = inp["reuse_targets_from"]
    if (not isinstance(ref, dict) or set(ref) != {"project_id", "targets_id"}
            or not isinstance(ref["project_id"], str) or not isinstance(ref["targets_id"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", ref["targets_id"])):
        raise ValueError("reuse_targets_from requires project_id and a 64-character lowercase hex targets_id.")
    source_id = ref["project_id"]
    if source_id == project_id or _local_brief_path(settings, source_id) is None:
        raise ValueError("Choose a different existing local source project.")
    source, err = _checked_cad_brief(settings, source_id)
    if err or not source or not source["validation_targets"]:
        raise ValueError("Source CAD brief must have valid, nonempty validation_targets.")
    if _targets_id(source) != ref["targets_id"]:
        raise ValueError("Source targets_id changed; review cad.get_brief again.")
    units = inp.get("units", "mm")
    convention = inp.get("coordinate_convention", "z_up")
    if (not isinstance(units, str) or units.strip().lower() not in _UNITS
            or not isinstance(convention, str) or not convention.strip()
            or any(source.get(k) != brief[k] for k in ("units", "coordinate_convention"))):
        raise ValueError("Valid matching units and coordinate_convention are required.")

    targets = source["validation_targets"].copy()
    for target in brief["validation_targets"]:
        if target not in targets:
            targets.append(target)
    # Geometry validation also assigns IDs to unnamed checks by their final index.
    seen = set()
    for index, target in enumerate(targets):
        target_id = target.get("id", f"target_{index:03d}")
        if not isinstance(target_id, str) or not target_id.strip() or target_id in seen:
            raise ValueError("Invalid or duplicate validation target id.")
        seen.add(target_id)
    brief["validation_targets"] = targets


def author_brief(settings: Any, project_id: str, inp: dict[str, Any]) -> dict[str, Any]:
    """Author/normalize a CAD brief + validation targets BEFORE building (#290).

    Stores it as a project-dir sidecar (cad_brief.json). The derived
    validation_targets are auto-used by cad.validate_targets after the build,
    closing the plan→build→verify loop. Pure planning artifact — no geometry, no
    guarantee the built model meets it.
    """
    from aieng.converters.cad_brief import normalize_cad_brief

    path = _local_brief_path(settings, project_id)
    if path is None:
        return {"status": "error", "code": "project_not_found", "message": f"project {project_id} not found."}

    problem = _brief_target_problem(inp.get("validation_targets", []))
    if problem:
        return {"status": "error", "code": "invalid_validation_targets", "message": problem}
    reuse = "reuse_targets_from" in inp
    try:
        brief = normalize_cad_brief(inp)
        if reuse:
            _reuse_brief_targets(settings, project_id, inp, brief)
        content = json.dumps(brief, indent=2, sort_keys=True, allow_nan=not reuse) + "\n"
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        return {"status": "error", "code": "invalid_cad_brief", "message": str(exc)}
    try:
        with path.open("x" if reuse else "w", encoding="utf-8") as stream:
            stream.write(content)
    except FileExistsError:
        return {"status": "error", "code": "brief_exists", "message": "Destination already has a CAD brief."}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "code": "brief_write_error", "message": f"{type(exc).__name__}: {exc}"}
    return {"status": "ok", "project_id": project_id, "stored_at": "cad_brief.json", **brief}


def get_brief(settings: Any, project_id: str, _inp: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read-only: return the project's CAD brief (or a not-found status)."""
    if _local_brief_path(settings, project_id) is None:
        return {"status": "not_found", "project_id": project_id, "message": "Local project not found."}
    brief, err = _checked_cad_brief(settings, project_id)
    if err:
        return err
    if brief is None:
        return {"status": "not_found", "project_id": project_id,
                "message": "No CAD brief authored yet — call cad.author_brief first."}
    try:
        targets_id = _targets_id(brief)
    except (ValueError, RecursionError):
        return {"status": "error", "code": "invalid_cad_brief", "message": "Invalid CAD brief target data."}
    return {**brief, "status": "ok", "project_id": project_id, "targets_id": targets_id}


def _expect_assembly_feedback(project: dict[str, Any]) -> None:
    """Load the check's process while an edited assembly rebuilds.

    Starting it takes about 0.6 s, the check itself about 0.05 s.
    """
    if len(project.get("named_parts") or []) > 1:
        warm_python.checks.prepare(_runner_subprocess_env())


def _assembly_feedback(
    settings: Any, project_id: str, topo: dict[str, Any], step_bytes: bytes,
) -> dict[str, Any]:
    # Only committed assemblies: previews must never report the prior package checks.
    leaves = sum(e.get("type") == "solid" and e.get("assembly") is not True
                 for e in topo.get("entities", []))
    if leaves < 2:
        return {}
    try:
        report = diagnose(settings, project_id, expected_step=step_bytes)
        if report.get("status") == "ok":
            snapshot = report["snapshot"]
            return {"assembly_diagnosis": {
                "verdict": report["verdict"],
                "interference": snapshot["interference"],
                "brep_pair_coverage": snapshot["brep_pair_coverage"],
                "blocking_issues": report["blocking_issues"],
                "honesty": report["honesty"],
            }}
    except Exception as exc:
        # The edit already succeeded; never suggest retrying the mutation.
        LOGGER.warning("Assembly diagnosis failed: %s", type(exc).__name__)
    return {"assembly_diagnosis": {
        "verdict": "needs_repair",
        "interference": {"status": "incomplete", "complete": False},
        "brep_pair_coverage": None,
        "blocking_issues": ["Assembly check unavailable. Run cad.diagnose before presenting."],
    }}


def _start_assembly_feedback(*args: Any) -> Callable[[], dict[str, Any]]:
    """Run ``_assembly_feedback`` beside the caller; call the result to collect it.

    The check waits on its own process, long enough to draw the picture meanwhile.
    """
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(contextvars.copy_context().run, _assembly_feedback, *args)
    pool.shutdown(wait=False)
    return future.result


def _assembly_checks(
    project_id: str, topo: dict[str, Any], fg: dict[str, Any], step_bytes: bytes | None,
    brief_targets: list[dict[str, Any]], max_pairs: int | str, inp: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    from aieng.converters.geometry_targets import validate_geometry_targets
    from .brep_geometry_checks import run_brep_checks

    solids = [e for e in topo.get("entities", []) if isinstance(e, dict) and e.get("type") == "solid"]
    part_count = len(solids)
    explicit_results = None

    # Run exact B-Rep interference checks for multi-part models (#296).
    brep_struct_targets: list[dict[str, Any]] = []
    brep_results: dict[str, Any] | None = None
    brep_honesty: str | None = None
    brep_pair_coverage: dict[str, Any] | None = None
    if part_count >= 2:
        leaf_count = sum(s.get("assembly") is not True for s in solids)
        total_pairs = leaf_count * (leaf_count - 1) // 2
        filtered = unchecked = reused = 0
        if total_pairs and step_bytes is not None:
            try:
                brep_timeout = max(1, min(int(inp.get("brep_timeout", 120)), 600))
            except (TypeError, ValueError):
                brep_timeout = 120
            with tempfile.TemporaryDirectory() as tmpdir:
                step_path = Path(tmpdir) / "generated.step"
                step_path.write_bytes(step_bytes)
                # Standalone brief checks use 120s. Keep unlike budgets isolated.
                brep_report = run_brep_checks(
                    step_path,
                    brief_targets if brep_timeout == 120 else [],
                    topology_map=topo,
                    timeout=brep_timeout,
                    assembly_pair_limit=max_pairs,
                    project_id=project_id,
                )
                brep_honesty = brep_report.get("error")
                if not brep_honesty and "candidates" in brep_report:
                    if brep_timeout == 120:
                        explicit_results = brep_report.get("explicit_results")
                    brep_results = brep_report["results"]
                    brep_struct_targets = brep_report["targets"]
                    reused = brep_report.get("reused_pairs", 0)
                    filtered = total_pairs - brep_report["candidates"]
                    unchecked = brep_report["candidates"] - len(brep_struct_targets)
        elif total_pairs:
            brep_honesty = "No current STEP geometry; exact B-Rep interference checks unavailable"

        exact = sum(r.get("status") in ("pass", "fail") for r in (brep_results or {}).values())
        unknown = total_pairs - filtered - exact - unchecked
        brep_pair_coverage = {
            "leaf_parts": leaf_count,
            "total_possible_pairs": total_pairs,
            "filtered_pairs": filtered,
            "checked_pairs": exact,
            "exact_pairs": exact,
            "reused_pairs": reused,
            "fresh_pairs": exact - reused,
            "unchecked_pairs": unchecked,
            "unknown_pairs": unknown,
            "capped": unchecked > 0,
        }
        if unchecked or unknown:
            brep_honesty = brep_honesty or (
                f"Incomplete interference coverage: {unchecked} pair(s) beyond budget, "
                f"{unknown} unknown"
            )

    # AABB overlap is only a hint unless explicitly required by the brief.
    # Keep it out of the structural tally even when STEP checks are incomplete.
    struct_targets = [{"kind": "no_floating_parts"}, *brep_struct_targets]
    struct = validate_geometry_targets(topo, fg, struct_targets, brep_results=brep_results)
    collisions = [
        t["detail"] for t in struct["targets"]
        if t["kind"] == "no_interference" and t["status"] == "fail"
    ]

    snapshot: dict[str, Any] = {}
    if brep_honesty:
        snapshot["brep_honesty"] = brep_honesty
    if brep_pair_coverage:
        snapshot["brep_pair_coverage"] = brep_pair_coverage
        if total_pairs:
            snapshot["interference"] = {
                "status": "collision" if collisions else "incomplete" if brep_honesty else "no_interference",
                "complete": not brep_honesty,
                "collision_count": len(collisions),
                "examples": collisions[:3],
            }
    return snapshot, struct, explicit_results


def _fit_onto(settings: Any, project_id: str, onto: str, step: bytes | None, solids: list[dict]) -> dict[str, Any]:
    """Check this project's part against a part of its own, or against everything in another project."""
    from .fit_check import check_fit

    solids = [body for body in solids if not body.get("assembly")]
    names = {str(body.get("name") or body["id"]) for body in solids}
    if onto in names:
        other_step = step
        other = [{**body, "chosen": str(body.get("name") or body["id"]) == onto} for body in solids]
        solids = [{**body, "chosen": not chosen["chosen"]} for body, chosen in zip(solids, other)]
        if len(names) < 2:
            return {"status": "error", "code": "nothing_to_fit", "message": f"{onto} is the only part of this project."}
    else:
        pkg, err = _resolve_package_for_assembly(settings, onto)
        if err is not None:
            return {"status": "error", "code": "fits_onto_not_found",
                    "message": f"fits_onto {onto!r} is neither another project_id nor a part here: {', '.join(sorted(names))}."}
        with zipfile.ZipFile(pkg) as archive:
            topology = json.loads(archive.read("geometry/topology_map.json")) if "geometry/topology_map.json" in archive.namelist() else {}
            if onto == project_id:  # the part was built in place of the one that was imported
                members, topology = archive.namelist(), {}
                other_step = archive.read(_IMPORTED_STEP) if {_IMPORTED_STEP, "geometry/generated.step"} <= set(members) else None
            else:
                other_step = _assembly_step(archive, topology)
        other = None if onto == project_id else [e for e in topology.get("entities", [])
                 if isinstance(e, dict) and e.get("type") == "solid" and not e.get("assembly")]
    if not step or not other_step:
        return {"verdict": "unknown", "reason": "No STEP geometry to compare: this project needs a built part, the other a STEP."}
    return check_fit(step, other_step, solids, other)


def diagnose(
    settings: Any, project_id: str, inp: dict[str, Any] | None = None,
    *, expected_step: bytes | None = None,
) -> dict[str, Any]:
    """Read-only diagnostic snapshot + repair verdict for a build (#293, #296).

    Composes the verification signals (design_review = critique + symmetry +
    fidelity + fix targets; structural geometry checks including exact B-Rep
    interference; the CAD brief's validation_targets) into ONE snapshot,
    classifies the build's risk triggers, and returns a ``ready`` /
    ``needs_repair`` verdict + prioritized repair actions. The repair-loop
    contract: for a high-risk build, fix every blocking issue and re-diagnose
    until ``ready`` before presenting. Mutates nothing.
    """
    from aieng.converters.geometry_targets import validate_geometry_targets

    from .fit_check import problems as fit_problems_of

    inp = inp or {}
    # Defer the sweep to combine it with the brief's targets and diagnosis budget.
    dr = design_review(settings, project_id, {"response_detail": "full"}, None)
    if dr.get("status") != "ok":
        return dr

    pkg, err = _resolve_package_for_assembly(settings, project_id)
    if err is not None:
        return err
    topo: dict[str, Any] = {}
    fg: dict[str, Any] = {}
    members: set[str] = set()
    step_bytes: bytes | None = None
    try:
        with zipfile.ZipFile(pkg, "r") as zf:
            members = set(zf.namelist())
            if "geometry/topology_map.json" in members:
                topo = json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
            if "graph/feature_graph.json" in members:
                fg = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
            step_bytes = _assembly_step(zf, topo)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "code": "package_read_error", "message": f"{type(exc).__name__}: {exc}"}

    solids = [e for e in topo.get("entities", []) if isinstance(e, dict) and e.get("type") == "solid"]
    part_count = len(solids)

    if expected_step is not None and step_bytes != expected_step:
        return {"status": "error", "code": "assembly_changed"}

    brief, err = _checked_cad_brief(settings, project_id)
    if err:
        return err
    brief_targets = brief["validation_targets"] if brief else []
    max_pairs = "auto"
    if "max_brep_interference_pairs" in inp:
        try:
            max_pairs = max(0, int(inp["max_brep_interference_pairs"]))
        except (TypeError, ValueError, OverflowError):
            max_pairs = 10

    evidence, struct, explicit_results = _assembly_checks(
        project_id, topo, fg, step_bytes, brief_targets, max_pairs, inp,
    )
    fit = None
    if inp.get("fits_onto"):
        fit = _fit_onto(settings, project_id, str(inp["fits_onto"]), step_bytes, solids)
        if fit.get("status") == "error":
            return fit
    brep_honesty = evidence.get("brep_honesty")
    brep_pair_coverage = evidence.get("brep_pair_coverage")
    collisions = evidence.get("interference", {}).get("examples", [])

    tv = None
    brief_results = []
    unresolved_kinds = []
    if brief_targets:
        if explicit_results is not None:
            tv = validate_geometry_targets(topo, fg, brief_targets, brep_results=explicit_results)
        else:
            tv = validate_targets(settings, project_id, {})
        brief_results = tv.get("targets") or []
        if brief_results:
            unresolved_kinds = [t.get("kind") for t in brief_results if t.get("status") == "unknown"]
        else:
            # Validation can fail before producing any per-target evidence.
            unresolved_kinds = [t.get("kind") for t in brief_targets if isinstance(t, dict)]
    target_fail = [t for t in brief_results if t.get("status") == "fail"]

    fidelity = dr.get("fidelity") or {}
    direct_import = step_bytes is not None and "geometry/generated.step" not in members
    inspection = direct_import and "geometry/reference.png" not in members and not inp.get("request_is_real_target")
    if inspection:
        fidelity = _inspection_fidelity()
    fid_level = fidelity.get("level")
    floating = dr["summary"].get("floating_parts") or []
    broken_sym = dr["summary"].get("broken_symmetry") or []
    has_ref = "geometry/reference.png" in members
    accurate_requested = bool(inp.get("request_is_real_target"))

    triggers: list[str] = []
    if part_count >= 2:
        triggers.append("multi_part")
    if floating:
        triggers.append("floating_parts")
    if collisions:
        triggers.append("brep_interference")
    if broken_sym:
        triggers.append("broken_symmetry")
    if fid_level in ("crude", "basic"):
        triggers.append(f"fidelity_{fid_level}")
    if target_fail:
        triggers.append("brief_targets_failing")
    if has_ref:
        triggers.append("reference_image")
    if accurate_requested:
        triggers.append("accurate_representation_requested")
    high_risk = bool(triggers)

    blocking: list[str] = []
    if floating:
        blocking.append(f"{len(floating)} floating part(s): {floating}")
    if broken_sym:
        blocking.append(f"broken symmetry: {broken_sym}")
    if brep_honesty:
        blocking.append(brep_honesty)
    blocking_checks = {
        "no_interference": "interference",
        "clearance_within": "clearance",
        "radial_fit_within": "radial fit",
    }
    unresolved_brief = [
        f"brief {label} check unresolved"
        for kind, label in blocking_checks.items()
        if kind in unresolved_kinds
    ]
    if direct_import:
        unresolved_brief.extend(
            f"brief {kind or 'target'} check unresolved"
            for kind in unresolved_kinds if kind not in blocking_checks
        )
        if len(brief_results) != len(brief_targets) and not unresolved_brief:
            unresolved_brief.append("brief target validation incomplete")
    blocking.extend(unresolved_brief)
    if collisions:
        blocking.append(f"exact B-Rep interference detected: {collisions[:3]}")
    if target_fail:
        blocking.append(f"{len(target_fail)} brief target(s) failing: {[t.get('detail') for t in target_fail][:3]}")
    if dr.get("critique_verdict") == "fails_audit":
        blocking.append("manufacturability audit fails (high-severity findings)")
    if part_count >= 2 and fid_level == "crude":
        blocking.append("modeling fidelity is 'crude' on a multi-part model")

    fit_problems = fit_problems_of(fit) if fit else []
    blocking.extend(fit_problems)

    verdict = "needs_repair" if blocking else "ready"

    spatial_ids = {
        f["id"] for f in dr.get("findings", [])
        if f.get("id") and f.get("rule") in {"bbox_interference", "contained_part"}
    }
    repair_actions = [
        action for action in (dr.get("actions") or [])
        if action.get("finding_id") not in spatial_ids
    ]
    repair_actions.extend({
        "source": "fit_check", "issue": issue,
        "fix": "Move the part or its holes, then re-run cad.diagnose with the same fits_onto. A gap the user wants is fine: say so.",
    } for issue in fit_problems)
    for issue in unresolved_brief:
        repair_actions.append({
            "source": "validate_targets",
            "issue": issue,
            "fix": "Check topology and STEP availability, target IDs, part references and bounds, then re-run cad.validate_targets.",
        })
    for t in target_fail:
        repair_actions.append({
            "source": "validate_targets", "issue": t.get("detail"),
            "fix": (
                "Check the imported revision, part references and requirement before proposing changes."
                if inspection else
                "Review the brief's explicit bounding-box constraint and meet it before re-diagnosing. "
                "This constraint is not proof of physical interference."
                if t.get("kind") == "no_deep_overlap" else
                "adjust geometry (cad.execute_build123d / cad.edit_parameter / positioning helpers) to meet the target, then re-diagnose"
            ),
        })
    if brep_honesty and brep_pair_coverage:
        required = brep_pair_coverage["total_possible_pairs"] - brep_pair_coverage["filtered_pairs"]
        fix = "Inspect unresolved STEP checks or split the assembly for further analysis."
        if brep_pair_coverage["unchecked_pairs"] and required <= 1000:
            if max_pairs == "auto":
                # Fixed mode can have more candidates without oriented bounds.
                fix = "If budget permits, increase brep_timeout or set max_brep_interference_pairs up to 1000."
            else:
                fix = f"Re-run cad.diagnose with max_brep_interference_pairs={required} if budget permits."
        repair_actions.append({
            "source": "brep_geometry_checks",
            "issue": brep_honesty,
            "fix": fix + " Incomplete checks alone do not justify geometry changes.",
        })
    if collisions:
        repair_actions.append({
            "source": "brep_geometry_checks",
            "issue": "solids physically intersect: " + "; ".join(collisions[:3]),
            "fix": (
                "Verify the imported revision and assembly positions. Locate the overlap before proposing changes."
                if inspection else
                "reposition parts or subtract overlapping material; re-run cad.diagnose to verify"
            ),
        })
    if part_count >= 2 and fid_level in ("crude", "basic"):
        for f in (fidelity.get("findings") or []):
            repair_actions.append({"source": "fidelity", "issue": f.get("rule"), "fix": f.get("suggested_fix")})
    if verdict == "ready":
        repair_actions = [{**action, "optional": True} for action in repair_actions]

    snapshot: dict[str, Any] = {
        "part_count": part_count,
        "critique_verdict": dr.get("critique_verdict"),
        "modeling_fidelity": fidelity if inspection else dr["summary"].get("modeling_fidelity"),
        "floating_parts": floating,
        "broken_symmetry": broken_sym,
        "symmetry_advisories": dr["summary"].get("symmetry_advisories", []),
        "structural": struct["summary"],
        "brief_targets": (tv.get("summary") if isinstance(tv, dict) else None),
        "reference_image": has_ref,
        **({"fit": fit} if fit else {}),
    }
    snapshot.update(evidence)
    if "interference" in evidence:
        snapshot["bbox_advisory"] = dr["summary"].get("spatial_summary") or {}

    return {
        "status": "ok",
        "project_id": project_id,
        "high_risk": high_risk,
        "triggers": triggers,
        "verdict": verdict,
        "blocking_issues": blocking,
        "repair_actions": repair_actions,
        "snapshot": snapshot,
        "contract": (
            "Read-only STEP inspection: 'ready' means no blockers in the checks performed, "
            "not design acceptance. Report limitations and findings without changing the import."
            if inspection else
            "Repair-loop contract: for a high-risk build, fix every blocking issue and re-run "
            "cad.diagnose until verdict='ready' before presenting the result as done. Fixes go "
            "through the approval-gated edit path; cad.diagnose itself mutates nothing."
        ),
        "honesty": (
            "Disjoint STEP bounds establish separation for filtered pairs. Automatic interference "
            "checks test common volume, not minimum clearance. clearance_within measures the minimum "
            "distance between whole solids. radial_fit_within checks one local pin/bore pair only. "
            "Unchecked or unknown pairs are unresolved. "
            "Topology bounding-box overlap alone does not justify geometry changes."
        ),
    }


def _execute_build123d_code_streaming(
    code: str,
    timeout: int = 60,
    heartbeat_interval_s: float = 2.0,
    *,
    imported_step: bytes | None = None,
) -> Iterator[dict[str, Any]]:
    """Execute build123d code as a subprocess, yielding heartbeat dicts while it runs.

    Yields:
      ``{"kind": "heartbeat", "elapsed_s": int}`` every ``heartbeat_interval_s``
      until completion. The final yield is exactly one of:
        - ``{"kind": "result", "step_bytes": bytes, "stl_bytes": bytes, "glb_bytes": bytes, "topo": dict, "mesh_meta": Any}``
        - ``{"kind": "error", "error": str}``

    The subprocess is always reaped before the generator returns, even when the
    caller stops consuming early (e.g. client disconnect).
    """
    runner_script = _build_build123d_runner_script(code, timeout)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        runner_path = tmp / "runner.py"
        runner_path.write_text(runner_script, encoding="utf-8")
        if imported_step is not None:
            (tmp / "imported.step").write_bytes(imported_step)
        out_step = tmp / "result.step"
        out_topo = tmp / "topology.json"
        out_stl = tmp / "result.stl"
        out_glb = tmp / "result.glb"

        proc = warm_python.builds.popen(
            [
                sys.executable,
                str(runner_path),
                str(out_step),
                str(out_topo),
                str(out_stl),
                str(out_glb),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_runner_subprocess_env(),
            stdin=subprocess.DEVNULL,
        )
        memory_mb = _resource_limits_from_env(timeout).max_memory_mb
        job = contain(proc, memory_mb)
        start = time.monotonic()
        timed_out = False
        # Emit an initial heartbeat immediately so the UI's building stage gets a
        # progress event even when the build finishes in under heartbeat_interval_s.
        try:
            yield {"kind": "heartbeat", "elapsed_s": 0}
            while True:
                # Returns as soon as the build ends, and drains the pipes meanwhile:
                # a script that prints more than a pipe holds would otherwise block.
                try:
                    stdout, stderr = proc.communicate(timeout=heartbeat_interval_s)
                    break
                except subprocess.TimeoutExpired:
                    elapsed = time.monotonic() - start
                    if elapsed > timeout:
                        timed_out = True
                        job.close()
                        proc.kill()
                        stdout, stderr = proc.communicate()
                        break
                yield {"kind": "heartbeat", "elapsed_s": int(elapsed)}
            if not timed_out:
                warm_python.builds.prepare(_runner_subprocess_env())
            if timed_out:
                yield {
                    "kind": "error",
                    "error": f"build123d execution timed out after {timeout}s",
                }
                return
            if proc.returncode != 0 and job.cap_hit():
                yield {
                    "kind": "error",
                    "error": memory_cap_message(
                        "build123d execution", memory_mb, returncode=proc.returncode,
                        stdout=stdout, stderr=stderr,
                    ),
                }
                return
            if proc.returncode != 0:
                drv = _extract_design_rule_violation(stderr)
                if drv is not None:
                    yield {
                        "kind": "error",
                        "error": f"Design rule failed: {drv}",
                        "design_rule_message": drv,
                    }
                    return
                stderr_excerpt = stderr[-2000:] if stderr else "(no stderr)"
                yield {
                    "kind": "error",
                    "error": (
                        f"build123d execution failed (exit {proc.returncode}):\n"
                        f"{stderr_excerpt}"
                    ),
                }
                return

            step_bytes = out_step.read_bytes() if out_step.exists() else b""
            stl_bytes = out_stl.read_bytes() if out_stl.exists() else b""
            glb_bytes = out_glb.read_bytes() if out_glb.exists() else b""
            topo: dict[str, Any] = (
                json.loads(out_topo.read_text(encoding="utf-8"))
                if out_topo.exists()
                else {}
            )
            mesh_meta: Any = None
            mesh_meta_path = out_stl.with_name("mesh_meta.json")
            if mesh_meta_path.exists():
                try:
                    mesh_meta = json.loads(mesh_meta_path.read_text(encoding="utf-8"))
                except Exception:
                    pass
            yield {
                "kind": "result",
                "step_bytes": step_bytes,
                "stl_bytes": stl_bytes,
                "glb_bytes": glb_bytes,
                "topo": topo,
                "mesh_meta": mesh_meta,
            }
        finally:
            job.close()
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass


# ── package write ──────────────────────────────────────────────────────────────


def _new_package_manifest(pkg_path: Path) -> bytes:
    """The manifest a NEW .aieng package starts with.

    Built by the format library rather than hand-rolled here. The hand-rolled
    version was `{"schema_version": "0.1"}` — which the format's own schema
    rejects twice over: it omits `model_id`, `format_version`, `units` and
    `created_by`, and `schema_version` is not a declared property at all. Every
    package the agent CAD path produced therefore failed `aieng.validate`, and
    the library's own AI summary writer reported each one as `unknown_model`
    (#513).
    """
    manifest = _build_aieng_manifest(pkg_path.stem).to_dict()
    return _manifest_bytes(manifest)


def _manifest_bytes(manifest: dict[str, Any]) -> bytes:
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _matches_legacy_step_report(archive: zipfile.ZipFile, path: str) -> bool:
    from aieng.validation.completeness_writer import build_completeness_report

    # enrich_imported_package wrote completeness before status, summaries or CAE.
    # Reproduce that inventory, not the contents of the now-solved package.
    inventory = {_IMPORTED_STEP, "geometry/normalized.step", "geometry/topology_map.json",
                 "graph/aag.json", "graph/feature_graph.json"}
    names = set(archive.namelist())
    if len(names) != len(archive.infolist()) or not inventory.union({path, "manifest.json"}) <= names:
        return False
    try:
        manifest = json.loads(archive.read("manifest.json"))
        if (manifest["source_mode"] != "step"
                or manifest["resources"]["validation"]["completeness_report"] != path):
            return False
        raw = archive.read(path)
        timestamp = json.loads(raw)["generated_at_utc"]
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        expected = build_completeness_report(
            manifest, inventory, topology_map=json.loads(archive.read("geometry/topology_map.json")),
        )
        expected["generated_at_utc"] = datetime.strptime(timestamp, fmt).strftime(fmt)
        return raw == _manifest_bytes(expected)
    except (KeyError, TypeError, ValueError, RecursionError):
        return False


def _stale_step_derivatives(archive: zipfile.ZipFile) -> set[str]:
    from .aieng_bridge import _HANDOFF_HASHES, owned_handoff_paths

    validation = {"validation/completeness_report.json", "validation/status.yaml"}
    stale = {"geometry/normalized.step", "graph/aag.json"}
    if _HANDOFF_HASHES not in archive.namelist():
        report = "validation/completeness_report.json"
        if _matches_legacy_step_report(archive, report):
            stale.add(report)
        return stale
    try:
        stale.update(validation & owned_handoff_paths(archive))
    except ValueError:
        pass  # Preserve ambiguous validation files; the refresh reports malformed tracking.
    return stale


def _refresh_cad_handoff(package: Path, aieng_root: Path | None) -> list[str]:
    from . import aieng_bridge

    try:
        with zipfile.ZipFile(package) as archive:
            names = set(archive.namelist())
            if aieng_bridge._HANDOFF_HASHES not in names:
                if names.intersection(aieng_bridge._HANDOFF_PATHS):
                    return ["Untracked AI handoff preserved; it may be outdated."]
                return []
        if aieng_root is None:
            from .config import Settings

            aieng_root = Settings.from_env().aieng_root
        aieng_bridge.refresh_solver_handoff(package, aieng_root=aieng_root)
    except Exception as exc:
        LOGGER.warning("AI handoff may be outdated: %s", exc)
        return [f"AI handoff may be outdated: {exc}"]
    return []


def _remove_resource_paths(resources: dict[str, Any], paths: set[str]) -> None:
    """Resource paths may occur in nested groups or lists, including aliases."""
    for key, value in list(resources.items()):
        if isinstance(value, dict):
            _remove_resource_paths(value, paths)
        elif isinstance(value, list):
            resources[key] = [v for v in value if not isinstance(v, str) or v not in paths]
        elif isinstance(value, str) and value in paths:
            del resources[key]


def _upgraded_package_manifest(pkg_path: Path, drop: set[str] | None = None) -> bytes | None:
    """Upgrade legacy manifests and unindex retired artifacts without changing provenance."""
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            if "manifest.json" not in zf.namelist():
                return _new_package_manifest(pkg_path)
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    except Exception:  # noqa: BLE001 - an unreadable manifest is not a build failure
        return None
    if not isinstance(manifest, dict):
        return None
    if not manifest.get("model_id"):
        manifest = _upgrade_aieng_manifest(manifest, pkg_path.stem)
    elif not drop:
        return None
    if drop and isinstance(manifest.get("resources"), dict):
        _remove_resource_paths(manifest["resources"], drop)
    return _manifest_bytes(manifest)


def _carry_interface_faces(previous_graph, feature_graph, previous_topology, topology_map):
    """Keep authored face features only where stabilization preserved every face."""
    def face_ids(topology):
        return {e["id"] for e in topology["entities"] if e.get("type") == "face"}

    surviving = face_ids(previous_topology) & face_ids(topology_map)
    generated = {f["id"] for f in feature_graph["features"]}
    for feature in previous_graph["features"]:
        if feature.get("type") != "interface_face" or feature["id"] in generated:
            continue
        refs = feature.get("geometry_refs")
        faces = refs.get("faces") if isinstance(refs, dict) else None
        if isinstance(faces, list) and faces and surviving.issuperset(faces):
            feature_graph["features"].append(feature)


def _write_cad_artifacts(
    pkg_path: Path,
    step_bytes: bytes,
    stl_bytes: bytes,
    topology_map: dict[str, Any],
    feature_graph: dict[str, Any],
    generated_code: str,
    glb_bytes: bytes | None = None,
    edit_tool: str | None = None,
    aieng_root: Path | None = None,
) -> tuple[tuple[dict[str, Any] | None, int], list[str]]:
    handoff_warnings = []
    previous_topology = None
    previous_revision = 0
    drop: set[str] = set()
    # Stable face identity across rebuilds. Face ids come from enumeration
    # order, and a topology-CHANGING edit (e.g. cutting a hole) re-enumerates:
    # measured on the reference beam, face_002 (the +X load face) came back
    # denoting the -Y side face. Every downstream binding — CAE mappings,
    # @face: pointers, assembly interfaces — depends on these ids, so
    # previously-known faces are re-identified against the package's prior
    # topology and keep their ids; only genuinely new faces get new ids.
    # MUTATES topology_map/feature_graph in place ON PURPOSE: the caller's
    # response and the persisted package must never disagree about face_002.
    id_stability: dict[str, Any] | None = None
    if pkg_path.exists():
        try:
            from .part_materials import carry_assignments
            from .topology_identity import (
                referenced_face_ids, stabilize_topology_face_ids, trace_joined_solids,
            )

            with zipfile.ZipFile(pkg_path, "r") as _prev_zf:
                _names = set(_prev_zf.namelist())
                referenced_ids = referenced_face_ids(_prev_zf)
                # Keep the original STEP for replay, not its superseded geometry or assessments.
                if _IMPORTED_STEP in _names:
                    drop.update(_stale_step_derivatives(_prev_zf))
                previous_topology = (
                    json.loads(_prev_zf.read("geometry/topology_map.json"))
                    if "geometry/topology_map.json" in _names
                    else None
                )
                previous_graph = None
                if "graph/feature_graph.json" in _names:
                    previous_graph = json.loads(_prev_zf.read("graph/feature_graph.json"))
                    carry_assignments(previous_graph, feature_graph)
            id_stability = stabilize_topology_face_ids(
                previous_topology, topology_map, feature_graph, referenced_ids
            )
            trace_joined_solids(previous_topology, topology_map)
            if previous_graph and id_stability["preserved"]:
                _carry_interface_faces(previous_graph, feature_graph, previous_topology, topology_map)
        except Exception as _stab_exc:  # noqa: BLE001 - never block a CAD write
            id_stability = {"applied": False, "error": f"{type(_stab_exc).__name__}: {_stab_exc}"}
            LOGGER.warning("face-id stabilization failed for %s: %s", pkg_path, _stab_exc)

    artifacts: dict[str, bytes] = {
        "geometry/generated.step": step_bytes,
        "geometry/preview.stl": stl_bytes,
        "geometry/topology_map.json": json.dumps(topology_map, indent=2).encode(),
        "graph/feature_graph.json": json.dumps(feature_graph, indent=2).encode(),
        "geometry/source.py": generated_code.encode(),
    }
    if glb_bytes:
        artifacts["geometry/preview.glb"] = glb_bytes
    if edit_tool:
        # Commit the revision in the same zip replacement as its geometry.
        from .project_io import REVALIDATION_STATUS_PATH

        previous_revision, status = _cad_write_status(pkg_path, edit_tool)
        artifacts[REVALIDATION_STATUS_PATH] = json.dumps(status, indent=2).encode()
    if id_stability is not None:
        artifacts["diagnostics/topology_id_stability.json"] = json.dumps(
            id_stability, indent=2, sort_keys=True
        ).encode()

    # Regenerate the symbolic B-Rep graph from the FRESH topology. Without this,
    # the zip-rewrite below copies a previously-persisted graph/brep_graph.json
    # forward unchanged (it isn't in `artifacts`), so after an incremental edit
    # the viewer's pick/highlight reads a stale, partial face list (e.g. only the
    # parts that existed at the first explicit build). Primitives for the newly
    # added parts then have no matching face and fall back to the nearest stale
    # face — selecting a face on the wrong part. Rebuilding here keeps the graph
    # consistent with the geometry on every execute/edit/replace/remove. If the
    # rebuild fails, DROP the stale artifacts so the serving path rebuilds them
    # on demand from topology instead of trusting an outdated file.
    try:
        from .brep_graph import (
            BREP_DIGEST_MEMBER,
            BREP_GRAPH_MEMBER,
            ENTITY_INDEX_MEMBER,
            build_brep_graph_from_topology,
        )

        _bg = build_brep_graph_from_topology(topology_map, feature_graph=feature_graph)
        artifacts[BREP_GRAPH_MEMBER] = json.dumps(_bg["brep_graph"], indent=2, ensure_ascii=False).encode()
        artifacts[ENTITY_INDEX_MEMBER] = json.dumps(_bg["entity_index"], indent=2, ensure_ascii=False).encode()
        artifacts[BREP_DIGEST_MEMBER] = _bg["digest"].encode("utf-8")
    except Exception as _bg_err:  # noqa: BLE001
        print(f"[cad] brep_graph regen failed, invalidating stale copy: {_bg_err}", file=sys.stderr)
        drop.update({"graph/brep_graph.json", "graph/entity_index.json", "ai/brep_digest.md"})

    pkg_path.parent.mkdir(parents=True, exist_ok=True)

    if pkg_path.exists():
        upgraded = _upgraded_package_manifest(pkg_path, drop)
        if upgraded is not None:
            artifacts["manifest.json"] = upgraded

        tmp = pkg_path.with_suffix(".tmp.aieng")
        try:
            with (
                zipfile.ZipFile(pkg_path, "r") as src,
                zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst,
            ):
                for item in src.infolist():
                    if item.filename not in artifacts and item.filename not in drop:
                        copy_member(dst, item, src)
                for name, data in artifacts.items():
                    dst.writestr(name, data)
            handoff_warnings = _refresh_cad_handoff(tmp, aieng_root)
            replace_file(tmp, pkg_path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    else:
        with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", _new_package_manifest(pkg_path))
            for name, data in artifacts.items():
                zf.writestr(name, data)

    # Any CAD write creates a new topology, so existing CAE face references are
    # no longer trustworthy until AI preprocessing refreshes them.
    _mark_cae_mapping_stale(pkg_path)
    names = {e.get("id"): e.get("name") or e.get("id") for e in (previous_topology or {}).get("entities") or []}
    for merged in (id_stability or {}).get("merged_solids", {}).values():
        handoff_warnings.append(
            f"This change merged {len(merged)} separate parts into one: {', '.join(names[m] for m in merged)}. "
            "Adding a shape to the whole model fuses the parts it holds. If they should stay separate, undo it, "
            "change only the part you mean, and set result = Compound(children=[...]) with every part."
        )
    return (previous_topology, previous_revision), handoff_warnings


# Project names default to a UI placeholder ("STEP workbench project"); without
# auto-naming, list_projects shows a wall of identical rows (the discoverability
# pain). Agent builds derive a recognizable name from their part labels instead.
_PLACEHOLDER_PROJECT_NAMES = {"", "untitled project", "step workbench project"}


def _is_placeholder_project_name(name: Any) -> bool:
    return str(name or "").strip().lower() in _PLACEHOLDER_PROJECT_NAMES


def _derive_project_name(named_parts: list[str], limit: int = 3) -> str | None:
    """Derive a human-recognizable name from part labels.

    Groups by the token before the first underscore — parts in an assembly share a
    prefix (``optimus_torso`` / ``bee_torso`` -> "Optimus + Bee"); labels without
    an underscore are used whole. Returns None when nothing usable is present.
    """
    parts = [str(p) for p in (named_parts or []) if str(p).strip()]
    if not parts:
        return None
    prefixes: list[str] = []
    for p in parts:
        token = p.split("_", 1)[0].strip()
        if token and token not in prefixes:
            prefixes.append(token)
    # Clean assembly case: a few shared prefixes (optimus_*/bee_* -> "Optimus + Bee").
    # When labels are flat with no shared scheme, prefix-joining is noisy, so fall
    # back to a plain count — agents should pass an explicit `name` for these.
    if 1 <= len(prefixes) <= limit:
        return " + ".join(t[:1].upper() + t[1:] for t in prefixes)
    return f"{len(parts)}-part model"


def _named_parts_from_package(pkg_path: Path) -> list[str]:
    """Read named-part labels from a package's feature graph (fallback topology)."""
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = set(zf.namelist())
            if "graph/feature_graph.json" in names:
                parts = _named_parts_from_feature_graph(json.loads(zf.read("graph/feature_graph.json")))
                if parts:
                    return parts
            if "geometry/topology_map.json" in names:
                return _available_named_parts_from_topology(json.loads(zf.read("geometry/topology_map.json")))
    except Exception:
        pass
    return []


def _publish_preview_to_viewer(
    settings: Any,
    project_id: str,
    project: dict[str, Any],
    glb_bytes: bytes | None,
    stl_bytes: bytes | None,
) -> None:
    """Copy the freshly-built preview to ``viewer/model.{glb,stl}`` and point the
    project's ``web_asset`` at it.

    The frontend's primary viewer URL (``projectViewerUrl``) resolves to
    ``/assets/projects/{id}/{web_asset}`` — so without a populated ``web_asset``
    an agent-built model never appears in the UI viewer even though the package
    holds a valid preview. Mirrors the ``aieng.generate_preview`` publish step so
    every agent build (execute / edit / replace / remove) shows up immediately.
    Best-effort: never raises into the build.
    """
    try:
        from .main import project_dir as _project_dir, save_project as _save_project
        from .project_io import project_relpath as _project_relpath

        data, fmt = (glb_bytes, "glb") if glb_bytes else (stl_bytes, "stl")
        if not data:
            return
        viewer_root = _project_dir(settings, project_id) / "viewer"
        viewer_root.mkdir(parents=True, exist_ok=True)
        asset_path = viewer_root / f"model.{fmt}"
        asset_path.write_bytes(data)
        project["web_asset"] = _project_relpath(settings, project_id, asset_path)
        project["web_asset_format"] = fmt
        # Discoverability: stash the named parts on project metadata and auto-name
        # placeholder projects from their parts, so list_projects / part search are
        # meaningful. Best-effort — never blocks publishing the preview.
        try:
            from .project_io import resolve_project_path as _resolve_path
            pkg_path = _resolve_path(settings, project_id, project.get("aieng_file"))
            if pkg_path and pkg_path.exists():
                parts = _named_parts_from_package(pkg_path)
                if parts:
                    project["named_parts"] = parts
                    project["part_count"] = len(parts)
                    if _is_placeholder_project_name(project.get("name")):
                        derived = _derive_project_name(parts)
                        if derived:
                            project["name"] = derived
        except Exception:
            pass
        _save_project(settings, project)
        # Notify the live UI that a new preview is available.  This matches the
        # publish step in /api/agent/invoke-tool so that Autopilot-driven builds
        # (which bypass that endpoint and call runtime.invoke_tool directly) still
        # trigger the viewer refresh.
        try:
            from . import agent_activity

            preview_url = f"/api/projects/{project_id}/cad-preview"
            agent_activity.publish({
                "type": "project_changed",
                "project_id": project_id,
                "source": "cad_generation.preview_published",
                "status": "ok",
                "preview_url": preview_url,
                "preview_format": fmt,
            })
            agent_activity.publish({
                "type": "viewer_asset_changed",
                "project_id": project_id,
                "source": "cad_generation.preview_published",
                "preview_url": preview_url,
                "preview_format": fmt,
            })
        except Exception:
            pass
    except Exception:
        pass


def _cad_write_status(pkg_path: Path, tool: str) -> tuple[int, dict[str, Any]]:
    """Creation is revision zero; every subsequent CAD write advances it."""
    from aieng.revalidation_status import (
        REVALIDATION_STATUS_PATH, default_revalidation_status, record_geometry_edit_status,
    )

    prior = {}
    names = set()
    if pkg_path.exists():
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = set(zf.namelist())
            if REVALIDATION_STATUS_PATH in names:
                prior = json.loads(zf.read(REVALIDATION_STATUS_PATH))
    revision = prior.get("current_geometry_revision")
    if revision is None:
        revision = 0
    if type(revision) is not int or revision < 0:
        raise ValueError("Invalid current_geometry_revision in revalidation status")

    # Keep the parameter edit audit contract. A CAD-only rebuild has no
    # results to invalidate, but rebuilding must never clear prior staleness.
    if (tool == "cad.edit_parameter" or prior.get("requires_revalidation")
            or prior.get("last_validated_geometry_revision") is not None
            or any(name.startswith(("results/", "simulation/mesh/", "cae/"))
                   and not name.endswith("/") for name in names)
            or "analysis/field_regions.json" in names):
        return revision, record_geometry_edit_status(
            prior, triggering_tool=tool, affected_artifacts=[
                "results/computed_metrics.json",
                "results/result_summary.json",
                "simulation/mesh/mesh_metadata.json",
                "cae/*",
                "analysis/field_regions.json",
            ],
        )
    status = default_revalidation_status()
    if prior or names & {"geometry/source.py", "geometry/generated.step", "geometry/source.step",
                         "geometry/topology_map.json"}:
        status.update(current_geometry_revision=revision + 1, triggering_tool=tool)
    return revision, status


_LAST_EDIT_DIFF_MEMBER = "state/last_edit_diff.json"


def _geometry_revision(pkg_path: Path) -> int:
    from .project_io import _read_revalidation_status

    status = _read_revalidation_status(pkg_path)
    revision = status.get("current_geometry_revision") if isinstance(status, dict) else None
    return revision if type(revision) is int else 0


def _write_last_edit_diff(
    pkg_path: Path,
    *,
    tool: str,
    previous: tuple[dict[str, Any] | None, int] | None = None,
    topology: dict[str, Any] | None = None,
    regression_diff: dict[str, Any] | None = None,
    critique_diff: dict[str, Any] | None = None,
    geometry_verification: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Persist the most recent edit's diffs to ``state/last_edit_diff.json``.

    The ``regression_diff`` (topology drift), ``critique_diff``
    (manufacturability), and ``geometry_verification`` (topology/export survival)
    verdicts live in the mutation tool's response, which the connecting agent sees
    but the web viewer never does. Persisting the latest one lets the UI re-surface
    it as a first-class "this edit changed X" diff (#226, #311) and lets
    ``observe_cad_state`` report it. Best-effort: never breaks the edit.
    """
    if not pkg_path.exists():
        return
    if topology is None and regression_diff is None and critique_diff is None and geometry_verification is None:
        return
    from .last_edit_diff import compute_last_edit_diff

    before, revision = previous or (None, 0)
    payload = compute_last_edit_diff(
        before, topology, tool=tool,
        from_revision_id=revision, to_revision_id=_geometry_revision(pkg_path),
        regression_diff=regression_diff, critique_diff=critique_diff,
        geometry_verification=geometry_verification,
    )
    try:
        data = json.dumps(payload, indent=2).encode("utf-8")
        tmp = pkg_path.with_suffix(".editdiff.tmp.aieng")
        try:
            with (
                zipfile.ZipFile(pkg_path, "r") as src,
                zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst,
            ):
                for item in src.infolist():
                    if item.filename != _LAST_EDIT_DIFF_MEMBER:
                        copy_member(dst, item, src)
                dst.writestr(_LAST_EDIT_DIFF_MEMBER, data)
            replace_file(tmp, pkg_path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    except Exception as exc:
        LOGGER.warning("Could not persist last edit diff: %s", exc)
    return payload


def _build_executed_object_registry(
    topology_map: dict[str, Any],
    feature_graph: dict[str, Any],
) -> dict[str, Any]:
    """Object registry indexed against REAL executed topology/feature entities.

    The Shape IR converter emits a registry keyed by its projected slug ids
    (``body_<slug>`` / ``feat_<slug>``). Once the generated source is executed
    those ids no longer exist (the real extractor uses ``body_001`` / ``feat_*``),
    so the projected registry dangles. This rebuilds it from the executed
    artifacts.
    """
    fmt = str(topology_map.get("format_version") or "0.1")
    objects: list[dict[str, Any]] = []
    relationships: list[dict[str, Any]] = []
    for entity in topology_map.get("entities", []) or []:
        eid = entity.get("id")
        if not eid:
            continue
        objects.append({
            "id": eid,
            "kind": "topology_entity",
            "type": str(entity.get("type", "")),
            "name": str(entity.get("name") or eid),
            "defined_in": "geometry/topology_map.json",
            "referenced_by": ["geometry/topology_map.json", "graph/feature_graph.json"],
            "roles": ["executed_geometry"],
            "status": "compiled_and_executed",
        })
    for feature in feature_graph.get("features", []) or []:
        fid = feature.get("id")
        if not fid:
            continue
        objects.append({
            "id": fid,
            "kind": "feature",
            "type": str(feature.get("type", "")),
            "name": str(feature.get("name") or fid),
            "defined_in": "graph/feature_graph.json",
            "referenced_by": ["graph/feature_graph.json"],
            "roles": ["executed_feature"],
            "status": "compiled_and_executed",
        })
        refs = feature.get("geometry_refs") or {}
        for entity_id in (refs.get("entities") or refs.get("faces") or []):
            relationships.append({
                "from": fid,
                "to": entity_id,
                "type": "references_topology",
                "source_file": "graph/feature_graph.json",
            })
    return {
        "format": "aieng.object_registry",
        "format_version": fmt,
        "source_files": ["geometry/source.py", "geometry/topology_map.json", "graph/feature_graph.json"],
        "objects": objects,
        "relationships": relationships,
        "notes": [
            "Rebuilt from executed build123d geometry after Shape IR compilation.",
            "Supersedes the converter's projected (pre-execution) registry.",
        ],
    }


# Canonical mapping representation -> representation_kind (mirrors
# shape_ir_verification._REPR_KIND so the manifest agrees with verification).
_REPRESENTATION_KIND = {
    "brep_build123d": "brep",
    "nurbs_brep": "nurbs_brep",
    "manifold_mesh": "mesh",
    "implicit_sdf": "implicit_field",
}
# Geometry artifacts a compile/recompile may produce (manifest lists those present).
_GEOMETRY_ARTIFACTS = (
    "geometry/source.py",
    "geometry/manifold_source.py",
    "geometry/sdf_source.py",
    "geometry/generated.step",
    "geometry/preview.glb",
    "geometry/preview.stl",
    "geometry/topology_map.json",
    "geometry/mesh_topology_map.json",
)
# Real-geometry artifacts: at least one must exist for executed:true to be honest.
_REAL_GEOMETRY_ARTIFACTS = ("geometry/generated.step", "geometry/preview.glb", "geometry/preview.stl")


def _utc_now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def build_geometry_execution_record(
    names: set[str],
    shape_ir: dict[str, Any] | None,
    topology_map: dict[str, Any] | list | None,
    *,
    representation: str,
    requested_runtime: str,
    actual_runtime: str,
    executed: bool,
    geometry_kind: str,
    fallback_used: bool = False,
    fallback_reason: str | None = None,
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
    executed_at: str | None = None,
) -> dict[str, Any]:
    """Build the normalized ``geometry_execution`` record — the backend source of
    truth for what geometry was generated, by which runtime/representation, and
    which artifacts exist. Honesty guards: ``executed`` is only true when a real
    geometry artifact is present, and ``geometry_kind`` is forced to ``none`` when
    not executed (never report mesh/brep without geometry)."""
    repr_kind = _REPRESENTATION_KIND.get(str(representation), "unknown")
    artifacts = [a for a in _GEOMETRY_ARTIFACTS if a in names]
    has_real = any(a in names for a in _REAL_GEOMETRY_ARTIFACTS)
    executed = bool(executed and has_real)
    gk = str(geometry_kind) if executed else "none"

    nodes = []
    if isinstance(shape_ir, dict):
        nodes = shape_ir.get("parts") or shape_ir.get("components") or []
    node_ids = [str(n.get("id") or n.get("name")) for n in nodes if isinstance(n, dict) and (n.get("id") or n.get("name"))]
    ents = []
    if isinstance(topology_map, dict):
        ents = topology_map.get("entities") or []
    elif isinstance(topology_map, list):
        ents = topology_map
    mapped = sorted({str(e.get("source_ir_node")) for e in ents
                     if isinstance(e, dict) and e.get("source_ir_node")})

    return {
        "executed": executed,
        "requested_runtime": str(requested_runtime),
        "actual_runtime": str(actual_runtime),
        "backend": str(actual_runtime),          # back-compat: verification reads .backend
        "representation": str(representation),    # back-compat
        "representation_kind": repr_kind,         # brep | nurbs_brep | mesh | implicit_field | unknown
        "geometry_kind": gk,                      # brep | mesh | none
        "real_geometry": executed,
        "source_shape_ir": "geometry/shape_ir.json",
        "source_ir_node_coverage": {
            "mapped": len(mapped), "total": len(node_ids),
            "mapped_node_ids": mapped, "node_ids": node_ids,
        },
        "artifacts": artifacts,
        "fallback": {"used": bool(fallback_used), "reason": fallback_reason},
        "warnings": list(warnings or []),
        "errors": list(errors or []),
        "executed_at_utc": executed_at or _utc_now_iso(),
    }


def write_geometry_execution_manifest(
    pkg_path: Path,
    *,
    representation: str,
    requested_runtime: str,
    actual_runtime: str,
    executed: bool,
    geometry_kind: str,
    fallback_used: bool = False,
    fallback_reason: str | None = None,
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
) -> None:
    """Create-or-update ``provenance/conversion_manifest.json`` with a normalized
    ``geometry_execution`` record (reads shape_ir + topology from the package for
    coverage/artifacts). Used by the failure/skip paths and any recompile that did
    not go through ``reconcile_shape_ir_provenance``. Best-effort; never raises."""
    if not Path(pkg_path).exists():
        return
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = set(zf.namelist())
            shape_ir = {}
            topo: dict[str, Any] | list = {}
            if "geometry/shape_ir.json" in names:
                try:
                    shape_ir = json.loads(zf.read("geometry/shape_ir.json"))
                except Exception:
                    shape_ir = {}
            for tm in ("geometry/topology_map.json", "geometry/mesh_topology_map.json"):
                if tm in names:
                    try:
                        topo = json.loads(zf.read(tm))
                        break
                    except Exception:
                        pass
            manifest: dict[str, Any] = {}
            if "provenance/conversion_manifest.json" in names:
                try:
                    manifest = json.loads(zf.read("provenance/conversion_manifest.json"))
                except Exception:
                    manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        manifest.setdefault("format", "aieng.conversion_manifest")
        manifest.setdefault("converter", "shape_ir_recompile")
        manifest["geometry_execution"] = build_geometry_execution_record(
            names, shape_ir, topo, representation=representation,
            requested_runtime=requested_runtime, actual_runtime=actual_runtime,
            executed=executed, geometry_kind=geometry_kind, fallback_used=fallback_used,
            fallback_reason=fallback_reason, warnings=warnings, errors=errors)
        _replace_member(pkg_path, "provenance/conversion_manifest.json",
                        (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    except Exception as exc:  # noqa: BLE001 - manifest write is best-effort
        print(f"[shape_ir] geometry_execution manifest write failed: {exc}", file=sys.stderr)


def reconcile_shape_ir_provenance(
    pkg_path: Path,
    topology_map: dict[str, Any],
    feature_graph: dict[str, Any],
    *,
    executed_at: str | None = None,
    representation: str = "brep_build123d",
    backend: str = "build123d",
    geometry_kind: str = "brep",
    requested_runtime: str | None = None,
    fallback_used: bool = False,
    fallback_reason: str | None = None,
    warnings: list[str] | None = None,
    errors: list[str] | None = None,
) -> None:
    """Reconcile a Shape-IR package's provenance after its source was executed.

    Executing the converter-generated ``source.py`` overwrites topology_map.json /
    feature_graph.json with REAL build123d geometry, but the converter's
    ``objects/object_registry.json`` and ``provenance/conversion_manifest.json``
    still describe the PROJECTED (pre-execution) entities — leaving dangling ids
    and a manifest that claims geometry is projected-only. This:

      1. rebuilds the object registry against the executed entities, and
      2. stamps the conversion manifest with a ``geometry_execution`` record so
         the package honestly reflects that real geometry now exists.

    Best-effort and idempotent-ish: skips silently if the package or members are
    absent, never raises into the caller.
    """
    if not pkg_path.exists():
        return
    if executed_at is None:
        executed_at = _utc_now_iso()
    try:
        registry = _build_executed_object_registry(topology_map, feature_graph)
        replacements: dict[str, bytes] = {
            "objects/object_registry.json": (json.dumps(registry, indent=2, sort_keys=True) + "\n").encode(),
        }
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = set(zf.namelist())
            shape_ir: dict[str, Any] = {}
            if "geometry/shape_ir.json" in names:
                try:
                    shape_ir = json.loads(zf.read("geometry/shape_ir.json"))
                except Exception:
                    shape_ir = {}
            manifest: dict[str, Any] = {}
            if "provenance/conversion_manifest.json" in names:
                try:
                    manifest = json.loads(zf.read("provenance/conversion_manifest.json"))
                except Exception:
                    manifest = {}
        # Create-or-update the conversion manifest with the normalized
        # geometry_execution record (the source of truth verification/registry read).
        if not isinstance(manifest, dict):
            manifest = {}
        manifest.setdefault("format", "aieng.conversion_manifest")
        manifest.setdefault("converter", "shape_ir_recompile")
        manifest["geometry_execution"] = build_geometry_execution_record(
            names, shape_ir, topology_map, representation=representation,
            requested_runtime=requested_runtime or backend, actual_runtime=backend,
            executed=True, geometry_kind=geometry_kind, fallback_used=fallback_used,
            fallback_reason=fallback_reason, warnings=warnings, errors=errors,
            executed_at=executed_at)
        replacements["provenance/conversion_manifest.json"] = (
            json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        ).encode()
        tmp = pkg_path.with_suffix(".tmp.aieng")
        try:
            with (
                zipfile.ZipFile(pkg_path, "r") as src,
                zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst,
            ):
                for item in src.infolist():
                    if item.filename not in replacements:
                        copy_member(dst, item, src)
                for name, data in replacements.items():
                    dst.writestr(name, data)
            replace_file(tmp, pkg_path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    except Exception as exc:  # noqa: BLE001 - provenance reconcile is best-effort
        print(f"[shape_ir] provenance reconcile failed: {exc}", file=sys.stderr)


# ── implicit SDF runner (Shape IR representation: implicit_sdf) ──────────────
# Executes fogleman/sdf source (binds `f`), meshes via marching cubes, exports
# STL + GLB, and projects a region-level mesh topology. Runs in the backend's
# interpreter (aieng311, where `sdf` + scikit-image are installed); under any
# interpreter without `sdf` the subprocess fails and the caller reports honestly.
_SDF_RUNNER_TEMPLATE = r'''
import sys, json

out_stl = sys.argv[1]
out_glb = sys.argv[2]
out_topo = sys.argv[3]
samples = int(sys.argv[4]) if len(sys.argv) > 4 else 2 ** 18

# --- user SDF source (must bind `f`) ---
__AIENG_SDF_CODE__
# --- end user source ---

if "f" not in globals() or globals()["f"] is None:
    raise RuntimeError("SDF source must bind a variable named `f`")

f.save(out_stl, samples=samples)

import trimesh
mesh = trimesh.load(out_stl, file_type="stl", force="mesh")
mesh.export(out_glb, file_type="glb")

b = mesh.bounds
bbox = [float(b[0][0]), float(b[0][1]), float(b[0][2]),
        float(b[1][0]), float(b[1][1]), float(b[1][2])]
body = {
    "id": "body_001", "type": "solid", "name": "sdf_body",
    "bounding_box": bbox, "area": float(mesh.area),
    "triangle_count": int(len(mesh.faces)), "face_ids": ["face_001"],
}
try:
    if mesh.is_volume:
        body["volume"] = float(mesh.volume)
except Exception:
    pass
topo = {
    "format_version": "0.1",
    "metadata": {
        "extractor": "SDFRunner", "extraction_backend": "sdf",
        "extraction_mode": "marching_cubes_mesh", "representation": "implicit_sdf",
        "real_step_parsing": False,
        "limitations": [
            "Mesh from SDF marching cubes; faces are region-level, not analytic B-Rep faces.",
            "Booleans fuse into one field, so individual Shape IR part identity is not preserved.",
        ],
    },
    "entities": [
        body,
        {"id": "face_001", "type": "face", "body_id": "body_001",
         "surface_type": "freeform", "freeform": True, "name": "sdf_surface",
         "bounding_box": bbox, "area": float(mesh.area)},
    ],
}
with open(out_topo, "w") as fh:
    json.dump(topo, fh, indent=2)
'''


def _execute_sdf_code(
    code: str, timeout: int = 120, samples: int = 2 ** 18,
) -> tuple[bytes, bytes, dict[str, Any]]:
    """Run SDF source in a subprocess; return (stl_bytes, glb_bytes, topology_map).

    Raises RuntimeError on failure (including a missing `sdf` runtime, which
    surfaces as a non-zero exit) so the caller can report it honestly.
    """
    runner = _SDF_RUNNER_TEMPLATE.replace("__AIENG_SDF_CODE__", code)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        runner_path = tmp / "sdf_runner.py"
        runner_path.write_text(runner, encoding="utf-8")
        out_stl, out_glb, out_topo = tmp / "result.stl", tmp / "result.glb", tmp / "topology.json"
        try:
            proc = run_limited(
                [sys.executable, str(runner_path), str(out_stl), str(out_glb), str(out_topo), str(samples)],
                memory_mb=_resource_limits_from_env(timeout).max_memory_mb, label="SDF execution",
                capture_output=True, text=True, timeout=timeout,
                env=_runner_subprocess_env(), stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"SDF execution timed out after {timeout}s") from exc
        if proc.returncode != 0:
            raise RuntimeError(
                f"SDF execution failed (exit {proc.returncode}):\n{(proc.stderr or '(no stderr)')[-2000:]}"
            )
        stl_bytes = out_stl.read_bytes() if out_stl.exists() else b""
        glb_bytes = out_glb.read_bytes() if out_glb.exists() else b""
        topo: dict[str, Any] = json.loads(out_topo.read_text(encoding="utf-8")) if out_topo.exists() else {}
        return stl_bytes, glb_bytes, topo


def _mesh_feature_graph(topology_map: dict[str, Any]) -> dict[str, Any]:
    """Minimal feature graph for a mesh body (one named_part per solid).

    Backend-agnostic: representation/recognizer are read from the topology
    metadata the runner wrote (SDF or Manifold), so the same builder serves both.
    """
    meta = topology_map.get("metadata", {}) or {}
    representation = str(meta.get("representation") or "mesh")
    recognizer = str(meta.get("extractor") or "MeshRunner")
    features: list[dict[str, Any]] = []
    for entity in topology_map.get("entities", []) or []:
        if entity.get("type") != "solid":
            continue
        bid = entity["id"]
        features.append({
            "id": f"feat_{bid}",
            "type": "named_part",
            "name": entity.get("name") or bid,
            "geometry_refs": {
                "entities": [bid, *(entity.get("face_ids") or [])],
                "faces": list(entity.get("face_ids") or []),
            },
            "parameters": {},
            "intent": {"role": "mesh_body"},
            "recognition": {"method": representation, "confidence": "low"},
        })
    return {
        "format_version": "0.1",
        "features": features,
        "metadata": {
            "recognizer": recognizer,
            "representation": representation,
            "model_kind": "organic",
            "limitations": [
                "Single fused mesh body; individual Shape IR part identity is not preserved.",
            ],
        },
    }


def _write_mesh_artifacts(
    pkg_path: Path,
    stl_bytes: bytes,
    glb_bytes: bytes,
    topology_map: dict[str, Any],
    feature_graph: dict[str, Any],
) -> None:
    """Write executed mesh artifacts into the package (no STEP / build123d
    source.py — mesh backends are mesh-only). Regenerates the brep graph from the
    mesh topology so face pick/highlight still resolves (region-level). Shared by
    the SDF and Manifold runners."""
    artifacts: dict[str, bytes] = {
        "geometry/preview.stl": stl_bytes,
        "geometry/topology_map.json": json.dumps(topology_map, indent=2).encode(),
        "graph/feature_graph.json": json.dumps(feature_graph, indent=2).encode(),
    }
    if glb_bytes:
        artifacts["geometry/preview.glb"] = glb_bytes
    try:
        from .brep_graph import (
            BREP_DIGEST_MEMBER,
            BREP_GRAPH_MEMBER,
            ENTITY_INDEX_MEMBER,
            build_brep_graph_from_topology,
        )
        _bg = build_brep_graph_from_topology(topology_map, feature_graph=feature_graph)
        artifacts[BREP_GRAPH_MEMBER] = json.dumps(_bg["brep_graph"], indent=2, ensure_ascii=False).encode()
        artifacts[ENTITY_INDEX_MEMBER] = json.dumps(_bg["entity_index"], indent=2, ensure_ascii=False).encode()
        artifacts[BREP_DIGEST_MEMBER] = _bg["digest"].encode("utf-8")
    except Exception as _bg_err:  # noqa: BLE001
        print(f"[sdf] brep_graph regen failed: {_bg_err}", file=sys.stderr)

    if not pkg_path.exists():
        return
    tmp = pkg_path.with_suffix(".tmp.aieng")
    try:
        with (
            zipfile.ZipFile(pkg_path, "r") as src,
            zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst,
        ):
            for item in src.infolist():
                if item.filename not in artifacts:
                    copy_member(dst, item, src)
            for name, data in artifacts.items():
                dst.writestr(name, data)
        replace_file(tmp, pkg_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


# ── manifold mesh runner (Shape IR representation: manifold_mesh) ────────────
# Executes manifold3d source (binds `result`), converts the manifold to a
# trimesh, exports STL + GLB, and projects a region-level mesh topology. Runs in
# the backend interpreter (aieng311, where `manifold3d` + trimesh are installed).
_MANIFOLD_RUNNER_TEMPLATE = r'''
import sys, json

out_stl = sys.argv[1]
out_glb = sys.argv[2]
out_topo = sys.argv[3]

# --- user manifold source (must bind `result`) ---
__AIENG_MANIFOLD_CODE__
# --- end user source ---

if "result" not in globals() or globals()["result"] is None:
    raise RuntimeError("manifold source must bind a variable named `result`")

import numpy as np
import trimesh
mesh = result.to_mesh()
verts = np.asarray(mesh.vert_properties)[:, :3]
faces = np.asarray(mesh.tri_verts).reshape(-1, 3)
tm = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
tm.export(out_stl)
tm.export(out_glb)

b = tm.bounds
bbox = [float(b[0][0]), float(b[0][1]), float(b[0][2]),
        float(b[1][0]), float(b[1][1]), float(b[1][2])]
body = {
    "id": "body_001", "type": "solid", "name": "manifold_body",
    "bounding_box": bbox, "area": float(tm.area),
    "triangle_count": int(len(tm.faces)), "face_ids": ["face_001"],
}
try:
    if tm.is_volume:
        body["volume"] = float(tm.volume)
except Exception:
    pass
topo = {
    "format_version": "0.1",
    "metadata": {
        "extractor": "ManifoldRunner", "extraction_backend": "manifold",
        "extraction_mode": "manifold_csg_mesh", "representation": "manifold_mesh",
        "real_step_parsing": False,
        "limitations": [
            "Mesh from manifold3d CSG; faces are region-level, not analytic B-Rep faces.",
            "Booleans fuse into one solid, so individual Shape IR part identity is not preserved.",
        ],
    },
    "entities": [
        body,
        {"id": "face_001", "type": "face", "body_id": "body_001",
         "surface_type": "mesh_region", "freeform": True, "name": "manifold_surface",
         "bounding_box": bbox, "area": float(tm.area)},
    ],
}
with open(out_topo, "w") as fh:
    json.dump(topo, fh, indent=2)
'''


def _execute_manifold_code(
    code: str, timeout: int = 120,
) -> tuple[bytes, bytes, dict[str, Any]]:
    """Run manifold3d source in a subprocess; return (stl_bytes, glb_bytes, topology_map).

    Raises RuntimeError on failure (including a missing `manifold3d` runtime).
    """
    runner = _MANIFOLD_RUNNER_TEMPLATE.replace("__AIENG_MANIFOLD_CODE__", code)
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        runner_path = tmp / "manifold_runner.py"
        runner_path.write_text(runner, encoding="utf-8")
        out_stl, out_glb, out_topo = tmp / "result.stl", tmp / "result.glb", tmp / "topology.json"
        try:
            proc = run_limited(
                [sys.executable, str(runner_path), str(out_stl), str(out_glb), str(out_topo)],
                memory_mb=_resource_limits_from_env(timeout).max_memory_mb, label="Manifold execution",
                capture_output=True, text=True, timeout=timeout,
                env=_runner_subprocess_env(), stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Manifold execution timed out after {timeout}s") from exc
        if proc.returncode != 0:
            raise RuntimeError(
                f"Manifold execution failed (exit {proc.returncode}):\n{(proc.stderr or '(no stderr)')[-2000:]}"
            )
        stl_bytes = out_stl.read_bytes() if out_stl.exists() else b""
        glb_bytes = out_glb.read_bytes() if out_glb.exists() else b""
        topo: dict[str, Any] = json.loads(out_topo.read_text(encoding="utf-8")) if out_topo.exists() else {}
        return stl_bytes, glb_bytes, topo


def _replace_member(pkg_path: Path, name: str, data: bytes) -> None:
    """Atomically write/replace a single member in a .aieng zip."""
    if not pkg_path.exists():
        return
    tmp = pkg_path.with_suffix(".tmp.aieng")
    try:
        with (
            zipfile.ZipFile(pkg_path, "r") as src,
            zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst,
        ):
            for item in src.infolist():
                if item.filename != name:
                    copy_member(dst, item, src)
            dst.writestr(name, data)
        replace_file(tmp, pkg_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _run_mesh_analysis_chain(package_path: Path) -> dict[str, Any]:
    """Region graph + fits + readiness for a MESH package. Returns summary keys.

    A mesh result only stays referenceable downstream through
    ``graph/mesh_region_graph.json`` and the fit/readiness artifacts built on
    top of it. This must therefore run on EVERY path that lands a mesh in a
    package — including a GeometryCache HIT, which restores the binary
    artifacts but used to return before this chain, silently yielding a
    package with no regions. Whether a topology-optimization writeback
    produced a usable result then depended on whether that geometry hash had
    been seen before.
    """
    out: dict[str, Any] = {}
    try:
        from aieng.converters.mesh_region_segmentation import write_mesh_region_graph
        rg = write_mesh_region_graph(package_path)
        out["mesh_region_count"] = len(rg.get("regions") or [])
        from aieng.converters.mesh_surface_fitting import write_mesh_surface_fit
        sf = write_mesh_surface_fit(package_path)
        out["mesh_plane_fit_count"] = len(sf.get("surfaces") or [])
        # Freeform/NURBS surface fitting evidence v0 (evidence-only; no B-Rep/STEP).
        from aieng.converters.mesh_freeform_surface_fitting import write_freeform_surface_fit
        ff = write_freeform_surface_fit(package_path)
        out["mesh_freeform_fit_count"] = len(ff.get("surfaces") or [])
        # Freeform readiness scoring v0 (advisory; does NOT generate B-Rep faces/STEP).
        from aieng.converters.mesh_freeform_surface_readiness import write_freeform_readiness
        fr = write_freeform_readiness(package_path)
        out["mesh_freeform_readiness"] = fr.get("status")
        # Freeform B-Rep FACE candidate generation v0 (candidate-only; no stitch/solid/STEP).
        from aieng.converters.mesh_freeform_brep_face_generation import write_freeform_brep_faces
        fbf = write_freeform_brep_faces(package_path)
        out["mesh_freeform_face_candidate_count"] = (fbf.get("summary") or {}).get("generated_face_count", 0)
        # Freeform face TRIMMING readiness v0 (diagnostic-only; no trimming/stitch/STEP).
        from aieng.converters.mesh_freeform_face_trimming_readiness import write_freeform_trimming_readiness
        ftr = write_freeform_trimming_readiness(package_path)
        out["mesh_freeform_trimming_readiness"] = ftr.get("status")
        from aieng.converters.mesh_reconstruction_readiness import write_mesh_reconstruction_readiness
        rr = write_mesh_reconstruction_readiness(package_path)
        out["reconstruction_next_action"] = (rr.get("readiness") or {}).get("recommended_next_action")
        # Partial B-Rep PLANNING: accepted fits -> face candidates (no stitching/solid/STEP).
        from aieng.converters.mesh_brep_reconstruction import write_partial_brep_plan
        bp = write_partial_brep_plan(package_path)
        out["brep_face_candidate_count"] = (bp.get("summary") or {}).get("candidate_face_count", 0)
        # Generate + validate real OCC faces from the candidates (no stitch/solid/STEP).
        from aieng.converters.mesh_brep_face_generation import write_brep_faces
        gf = write_brep_faces(package_path)
        out["brep_generated_face_count"] = (gf.get("summary") or {}).get("generated_face_count", 0)
        # Stitching readiness + edge matching (plan only; no sewing/shell/STEP).
        from aieng.converters.mesh_brep_stitching import write_brep_stitching_plan
        sp = write_brep_stitching_plan(package_path)
        out["brep_matched_edge_pairs"] = (sp.get("summary") or {}).get("matched_edge_pair_count", 0)
        # Conservative mesh-to-CAD continuation: sew candidate faces, create/export
        # STEP only if OCC validates a closed solid, then roundtrip-verify.
        from aieng.converters.mesh_brep_solidification import reconstruct_brep_step
        br = reconstruct_brep_step(package_path)
        out["brep_shell_type"] = ((br.get("sewing") or {}).get("summary") or {}).get("shell_type")
        out["brep_step_exported"] = bool((br.get("step_export") or {}).get("step_exported"))
        out["brep_roundtrip_status"] = (br.get("roundtrip_verification") or {}).get("status")
        # Mesh-to-CAD reconstruction STATUS AGGREGATOR v0 (diagnostic summary only).
        from aieng.converters.mesh_to_cad_reconstruction_status import write_mesh_to_cad_reconstruction_status
        rs = write_mesh_to_cad_reconstruction_status(package_path)
        out["mesh_to_cad_status"] = rs.get("status")
        out["mesh_to_cad_next_action"] = rs.get("recommended_next_action")
        # Mesh region SEGMENTATION QUALITY + re-segmentation hints v0 (advisory only).
        from aieng.converters.mesh_segmentation_quality import write_segmentation_quality
        sq, sh = write_segmentation_quality(package_path)
        out["mesh_segmentation_quality"] = sq.get("status")
        out["mesh_segmentation_quality_score"] = (sq.get("summary") or {}).get("overall_quality_score")
        out["mesh_resegmentation_next_action"] = sh.get("recommended_next_action")
    except Exception as _mesh_exc:  # noqa: BLE001 - mesh analysis is best-effort
        # Best-effort, but NEVER silent: this chain builds the region
        # graph a mesh result needs to stay referenceable downstream
        # (and every fit/readiness step after it). Swallowing without a
        # record left an optimized mesh with no regions, no counts, and
        # no reason — invisible to the user and undiagnosable from a
        # failing test.
        out["mesh_analysis_error"] = f"{type(_mesh_exc).__name__}: {_mesh_exc}"
        LOGGER.warning(
            "mesh analysis chain failed for %s: %s",
            package_path, out["mesh_analysis_error"], exc_info=True,
        )
    return out


def recompile_shape_ir_package(package_path: Path, *, timeout: int = 120, use_cache: bool = True) -> dict[str, Any]:
    """Recompile + re-execute a package whose geometry/shape_ir.json changed.

    Routes by the representation's runtime (build123d / sdf / manifold), writes
    the compiled source + regenerated artifacts, reconciles provenance, and
    refreshes shape_ir_verification + object_registry. Returns a summary. Reused
    by the Shape IR patch apply path so an edit re-runs the full pipeline.

    Args:
        package_path: Path to the .aieng package file.
        timeout: Subprocess timeout in seconds.
        use_cache: When ``True`` (default), check the ``GeometryCache`` before
            recompiling. Cache hits skip compilation and return the cached summary.
    """
    from aieng.converters.shape_ir import compile_shape_ir
    from aieng.converters.shape_ir_object_registry import write_shape_ir_object_registry
    from aieng.converters.shape_ir_verification import write_shape_ir_verification

    package_path = Path(package_path)
    with zipfile.ZipFile(package_path, "r") as zf:
        payload = json.loads(zf.read("geometry/shape_ir.json").decode("utf-8"))

    # ── GeometryCache integration ───────────────────────────────────────────
    if use_cache:
        try:
            from aieng.cache.geometry_cache import GeometryCache, compute_shape_ir_hash
            from aieng.cache.metrics import get_default_metrics

            cache = GeometryCache()
            metrics = get_default_metrics()
            h = compute_shape_ir_hash(payload)
            cached = cache.get(h)
            if cached is not None and _cached_geometry_has_real_artifacts(cached):
                metrics.record_hit()
                # Re-write cached artifacts into the package so the package stays consistent
                _write_cached_artifacts_to_package(package_path, cached)
                representation = str(cached.metadata.get("representation", "brep_build123d"))
                runtime = str(cached.metadata.get("runtime", "build123d"))
                geometry_kind = str(cached.metadata.get("geometry_kind", "brep"))
                topo = cached.topology_map or cached.metadata.get("topology_map")
                feature_graph = cached.feature_graph or cached.metadata.get("feature_graph")
                if isinstance(topo, dict) and isinstance(feature_graph, dict):
                    reconcile_shape_ir_provenance(
                        package_path,
                        topo,
                        feature_graph,
                        representation=representation,
                        backend=runtime,
                        geometry_kind=geometry_kind,
                        requested_runtime=runtime,
                    )
                else:
                    # Older cache entries may not carry semantic maps. Still
                    # restore an honest normalized execution record from the
                    # binary artifacts that were written back into the package.
                    write_geometry_execution_manifest(
                        package_path,
                        representation=representation,
                        requested_runtime=runtime,
                        actual_runtime=runtime,
                        executed=True,
                        geometry_kind=geometry_kind,
                    )
                for refresh in (write_shape_ir_verification, write_shape_ir_object_registry):
                    try:
                        refresh(package_path)
                    except Exception:  # noqa: BLE001 - cache restore remains best-effort
                        pass
                cached_summary: dict[str, Any] = {
                    "representation": representation,
                    "runtime": runtime,
                    "executed": True,
                    "geometry_kind": geometry_kind,
                    "cached": True,
                    "cache_hit": True,
                    "source_path": cached.metadata.get("source_path", "geometry/source.py"),
                }
                # A cache hit restores the binary artifacts but NOT the derived
                # mesh analysis, so the region graph (and every fit/readiness
                # artifact built on it) has to be rebuilt here too — otherwise a
                # mesh result is referenceable or not depending purely on
                # whether its geometry hash had been seen before.
                if geometry_kind == "mesh":
                    cached_summary.update(_run_mesh_analysis_chain(package_path))
                return cached_summary
            metrics.record_miss()
        except Exception:
            # Cache failure is non-fatal; fall through to normal compilation
            pass

    compiled = compile_shape_ir(payload, use_cache=use_cache)
    representation, runtime, source = compiled["representation"], compiled["runtime"], compiled["source"]
    _replace_member(package_path, compiled["source_path"], source.encode())

    # The compiler may fall back to build123d for an unknown/failed representation.
    fallback_used = bool(compiled.get("fallback"))
    fallback_reason = (f"requested representation '{payload.get('representation')}' fell back to "
                       f"{representation}") if fallback_used else None
    summary: dict[str, Any] = {"representation": representation, "runtime": runtime, "executed": False}
    try:
        if runtime == "build123d":
            step, stl, glb, topo, _mesh_meta = _execute_build123d_code(source, timeout=timeout)
            fg = _topology_to_feature_graph(topo, source_code=source, model_kind=str(payload.get("model_kind") or "auto"))
            _write_cad_artifacts(package_path, step_bytes=step, stl_bytes=stl, topology_map=topo,
                                 feature_graph=fg, generated_code=source, glb_bytes=glb)
            # ── Write to GeometryCache ──────────────────────────────────────────
            if use_cache:
                try:
                    from aieng.cache.geometry_cache import CachedGeometry, GeometryCache, compute_shape_ir_hash
                    from aieng.cache.metrics import get_default_metrics

                    cache = GeometryCache()
                    metrics = get_default_metrics()
                    h = compute_shape_ir_hash(payload)
                    cg = CachedGeometry(
                        shape_ir_hash=h,
                        metadata={
                            "representation": representation,
                            "runtime": runtime,
                            "source": source,
                            "source_path": compiled["source_path"],
                            "geometry_kind": "brep",
                            "step_bytes": step,
                            "stl_bytes": stl,
                            "glb_bytes": glb,
                            "topology_map": topo,
                            "feature_graph": fg,
                        },
                    )
                    cg.topology_map = topo
                    cg.feature_graph = fg
                    cache.set(h, cg)
                    metrics.record_set()
                except Exception:
                    pass
            reconcile_shape_ir_provenance(package_path, topo, fg, representation=representation,
                                          backend="build123d", geometry_kind="brep",
                                          requested_runtime=runtime, fallback_used=fallback_used,
                                          fallback_reason=fallback_reason)
            summary.update(executed=True, geometry_kind="brep")
        elif runtime in ("sdf", "manifold"):
            runner = _execute_sdf_code if runtime == "sdf" else _execute_manifold_code
            stl, glb, topo = runner(source, timeout=timeout)
            fg = _mesh_feature_graph(topo)
            _write_mesh_artifacts(package_path, stl, glb, topo, fg)
            # ── Write to GeometryCache ──────────────────────────────────────────
            if use_cache:
                try:
                    from aieng.cache.geometry_cache import CachedGeometry, GeometryCache, compute_shape_ir_hash
                    from aieng.cache.metrics import get_default_metrics

                    cache = GeometryCache()
                    metrics = get_default_metrics()
                    h = compute_shape_ir_hash(payload)
                    cg = CachedGeometry(
                        shape_ir_hash=h,
                        metadata={
                            "representation": representation,
                            "runtime": runtime,
                            "source": source,
                            "source_path": compiled["source_path"],
                            "geometry_kind": "mesh",
                            "stl_bytes": stl,
                            "glb_bytes": glb,
                            "topology_map": topo,
                            "feature_graph": fg,
                        },
                    )
                    cg.topology_map = topo
                    cg.feature_graph = fg
                    cache.set(h, cg)
                    metrics.record_set()
                except Exception:
                    pass
            reconcile_shape_ir_provenance(package_path, topo, fg, representation=representation,
                                          backend=runtime, geometry_kind="mesh",
                                          requested_runtime=runtime, fallback_used=fallback_used,
                                          fallback_reason=fallback_reason)
            summary.update(executed=True, geometry_kind="mesh")
            # Mesh outputs get a solver-neutral region graph + analytic plane fits for
            # planar_candidate regions (observational mesh analysis; not B-Rep).
            summary.update(_run_mesh_analysis_chain(package_path))
        else:
            summary["skipped"] = True
            # Honest record: representation emitted source but no runner is wired.
            write_geometry_execution_manifest(
                package_path, representation=representation, requested_runtime=runtime,
                actual_runtime=runtime, executed=False, geometry_kind="none",
                fallback_used=fallback_used, fallback_reason=fallback_reason,
                warnings=[f"runtime '{runtime}' is not wired; no executed geometry produced"])
    except Exception as exc:  # noqa: BLE001 - report, don't raise into the patch flow
        summary["error"] = f"{type(exc).__name__}: {exc}"
        # Honest record: execution failed, so no real geometry exists.
        write_geometry_execution_manifest(
            package_path, representation=representation, requested_runtime=runtime,
            actual_runtime=runtime, executed=False, geometry_kind="none",
            fallback_used=fallback_used, fallback_reason=fallback_reason,
            errors=[summary["error"]])
    # Refresh diagnostics from the (re)generated package regardless of outcome.
    for refresh in (write_shape_ir_verification, write_shape_ir_object_registry):
        try:
            refresh(package_path)
        except Exception:  # noqa: BLE001
            pass
    # Optional Assembly IR v0: if the package carries assembly/assembly_ir.json, refresh its
    # registry / connection graph / validation / CAE draft. Gated on presence — single-part
    # packages are untouched. Best-effort; never raises, never runs a solver.
    try:
        from aieng.converters.assembly_ir import process_assembly_package
        asm = process_assembly_package(package_path)
        if asm.get("assembly_present"):
            summary["assembly_validation_status"] = asm.get("validation_status")
            summary["assembly_part_count"] = asm.get("part_count")
            # Resolve interfaces against part topology + validate connection geometry.
            from aieng.converters.assembly_interface_resolution import (
                resolve_and_validate_assembly_geometry,
            )
            geo = resolve_and_validate_assembly_geometry(package_path)
            if geo.get("assembly_present"):
                summary["assembly_geometry_summary"] = geo.get("geometry_summary")
                summary["assembly_cae_model_status"] = geo.get("assembly_cae_model_status")
                summary["assembly_solver_deck_status"] = geo.get("solver_deck_status")
                summary["assembly_solver_execution_status"] = geo.get("solver_execution_status")
                summary["assembly_result_mapping_status"] = geo.get("assembly_result_mapping_status")
    except Exception:  # noqa: BLE001 - assembly processing is best-effort
        pass
    # Optional design study v0: if the package carries analysis/design_study_problem.json,
    # validate the problem + any candidate patches (contract + validation ONLY — never applies a
    # patch, never recompiles geometry, never runs CAE). Gated on presence; best-effort.
    try:
        from aieng.converters.design_study import process_design_study_package
        ds = process_design_study_package(package_path)
        if ds.get("design_study_present"):
            summary["design_study_problem_status"] = ds.get("problem_status")
            summary["design_study_candidate_count"] = ds.get("candidate_count")
    except Exception:  # noqa: BLE001 - design-study processing is best-effort
        pass
    return summary


def make_candidate_recompiler(baseline_package_path: Path) -> Any:
    """Build a recompiler for design-study candidate execution that compiles a candidate's
    DERIVED Shape IR in a THROWAWAY copy of the baseline package — the baseline is never touched.

    The returned callable matches the contract expected by
    ``design_study_execution.execute_design_study_candidate``:
    ``(candidate_shape_ir: dict, context: dict) -> dict``.
    """
    baseline_package_path = Path(baseline_package_path)

    def _recompiler(candidate_shape_ir: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        sid = context.get("candidate_id", "candidate")
        tmp = baseline_package_path.with_suffix(f".dscand_{sid}.tmp.aieng")
        try:
            # Baseline topology for the regression diff (before the edit).
            baseline_topo: dict[str, Any] | None = None
            try:
                with zipfile.ZipFile(baseline_package_path, "r") as zf:
                    if "geometry/topology_map.json" in zf.namelist():
                        baseline_topo = json.loads(zf.read("geometry/topology_map.json"))
            except Exception:  # noqa: BLE001 - diff is best-effort evidence
                baseline_topo = None

            # throwaway copy with geometry/shape_ir.json swapped for the candidate's derived IR
            with (
                zipfile.ZipFile(baseline_package_path, "r") as src,
                zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst,
            ):
                for item in src.infolist():
                    if item.filename != "geometry/shape_ir.json":
                        copy_member(dst, item, src)
                dst.writestr("geometry/shape_ir.json",
                             json.dumps(candidate_shape_ir).encode())
            summary = recompile_shape_ir_package(tmp)
            ge, verification, metrics = {}, None, {}
            feature_graph: dict[str, Any] | None = None
            candidate_topo: dict[str, Any] | None = None
            with zipfile.ZipFile(tmp, "r") as zf:
                names = set(zf.namelist())
                if "provenance/conversion_manifest.json" in names:
                    ge = (json.loads(zf.read("provenance/conversion_manifest.json"))
                          .get("geometry_execution") or {})
                if "diagnostics/shape_ir_verification.json" in names:
                    verification = json.loads(zf.read("diagnostics/shape_ir_verification.json"))
                if "geometry/topology_map.json" in names:
                    candidate_topo = json.loads(zf.read("geometry/topology_map.json"))
                if "graph/feature_graph.json" in names:
                    feature_graph = json.loads(zf.read("graph/feature_graph.json"))
            executed = bool(ge.get("executed"))

            # Regression diff: compare before/after topology by named part.
            selected_part_id = context.get("selected_part_id")
            expected_parts = {str(selected_part_id)} if selected_part_id else None
            regression_diff: dict[str, Any] | None = None
            if isinstance(baseline_topo, dict) and isinstance(candidate_topo, dict):
                regression_diff = _diff_topology(
                    baseline_topo, candidate_topo, expected_parts=expected_parts
                )

            compile_status = "compile_succeeded" if executed else "compile_failed"
            errors: list[str] = list(ge.get("errors") or [])
            if summary.get("error"):
                errors.append(summary["error"])
            if regression_diff is not None and regression_diff.get("verdict") == "collateral_change":
                compile_status = "compile_failed"
                collateral = regression_diff.get("collateral_parts") or []
                errors.append(
                    f"regression_diff flagged collateral_change on {collateral!r}; "
                    "candidate rejected to protect baseline geometry."
                )

            metrics = {"executed": executed, "geometry_kind": ge.get("geometry_kind"),
                       "representation_kind": ge.get("representation_kind"),
                       "artifacts": ge.get("artifacts")}
            return {
                "compile_status": compile_status,
                "geometry_execution": ge or None,
                "verification": verification,
                "metrics": metrics,
                "topology_map": candidate_topo,
                "feature_graph": feature_graph,
                "errors": errors,
                "warnings": list(ge.get("warnings") or []),
                "regression_diff": regression_diff,
            }
        except Exception as exc:  # noqa: BLE001
            return {"compile_status": "compile_failed", "errors": [f"{type(exc).__name__}: {exc}"]}
        finally:
            tmp.unlink(missing_ok=True)

    return _recompiler


# ── backend class ─────────────────────────────────────────────────────────────

class Build123dBackend:
    def __init__(self, settings: Any) -> None:
        self._settings = settings

    @property
    def name(self) -> str:
        return "build123d"

    def can_generate(self) -> bool:
        # Look, do not import: the build runs in its own process, and loading the
        # library here made the first build of a session wait for more than 2 s.
        if "build123d" in sys.modules:
            return sys.modules["build123d"] is not None
        return importlib_util.find_spec("build123d") is not None


# ── caller-supplied code execution (no LLM) ──────────────────────────────────

def _source_revision_stamp(
    settings: Any, project_id: str, package: Path | None, expected: str,
) -> tuple[int, int] | None:
    """Verify the active source revision and detect package replacements even at the same revision."""
    from .project_io import require_project_package

    try:
        if package is None or require_project_package(settings, project_id) != package:
            return None
        stat = package.stat()
        if read_cad_source(settings, project_id).get("revision_id") != expected:
            return None
        return stat.st_ino, stat.st_mtime_ns
    except (HTTPException, OSError, TypeError, ValueError):
        # A missing, corrupt or inaccessible base cannot authorize an overwrite.
        return None


def execute_build123d_code(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
    on_progress: "Callable[[dict[str, Any]], None] | None" = None,
) -> dict[str, Any]:
    """Execute caller-supplied build123d code — no LLM involved.

    This is the entry point an external agent (Claude Code, Codex, Copilot)
    uses to drive CAD modelling without our backend needing an API key: the
    agent writes the build123d source itself and we run it deterministically,
    writing geometry/source.py, generated.step, preview.stl/.glb,
    topology_map.json, and feature_graph.json into the .aieng package.

    Payload:
        code (str, required): the full build123d script. The script must build
            a result object exposing ``export_step`` / ``export_stl`` /
            ``export_gltf`` — i.e. the same contract the LLM-generated code
            obeys. The variable bound to the model must be named ``result``.
        write_files (bool, optional): write artifacts to the package (default true).
        expected_revision_id (str, optional): require this cad.get_source revision before build and save.
        timeout (int, optional): subprocess timeout in seconds (default 60).
        name (str, optional): a human-recognizable project name (e.g. "Optimus +
            Bumblebee"). When given it is set on the project; otherwise a
            placeholder-named project is auto-named from its part labels.

    Args:
        on_progress: optional callback invoked with progress dicts as the build
            runs — used by the live-UI bridge to stream build heartbeats to
            subscribers. Shapes:
              {"phase": "building", "elapsed_s": int}
              {"phase": "writing"}
            Never raises into the caller; exceptions in the callback are
            swallowed so a slow UI can't break the build.

    Returns:
        On success, ``status: "ok"`` with the build summary: ``named_parts``,
        ``parts_added``, ``topology_summary``, ``geometry_report``,
        ``modeling_fidelity``, ``editable_parameters``, ``written_artifacts``,
        ``preview_url`` and related fields. ``feature_graph`` is included only
        when ``response_detail`` is ``"full"`` (the default); compact responses
        omit it on both the fresh-build and the cache-hit path.

        On failure, ``status: "error"`` with ``code`` and ``message`` and none
        of the build fields (e.g. ``missing_code``, ``build123d_unavailable``,
        ``append_without_base``, ``execution_failed``); ``design_rule_violation``
        also carries ``design_rule``.
    """
    from .project_io import get_project, resolve_project_path

    def _emit(evt: dict[str, Any]) -> None:
        if on_progress is None:
            return
        try:
            on_progress(evt)
        except Exception:
            pass

    code = str(payload.get("code") or "").strip()
    if not code:
        return {"status": "error", "code": "missing_code", "message": "code is required (build123d source)."}

    expected = payload.get("expected_revision_id")
    if "expected_revision_id" in payload and (
        not isinstance(expected, str) or not re.fullmatch(r"0|[1-9][0-9]*", expected)
    ):
        return {"status": "error", "code": "invalid_request",
                "message": "Pass expected_revision_id as the decimal string returned by cad.get_source."}

    write_files = bool(payload.get("write_files", True))
    timeout = int(payload.get("timeout", 60))
    response_detail = _normalize_response_detail(payload.get("response_detail"))
    model_kind = str(payload.get("model_kind", "auto"))

    code = _coerce_code(code)
    contract_error = _check_code_contract(code)
    if contract_error:
        return {"status": "error", "code": "contract_violation", "message": contract_error}

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return _project_not_found_with_create_hint(
            project_id,
            payload=payload,
            message=f"{exc}",
        )

    backend = Build123dBackend(settings)
    if not backend.can_generate():
        return {
            "status": "error",
            "code": "build123d_unavailable",
            "message": "build123d is not installed in the backend Python — cannot execute CAD code.",
        }

    # Incremental modeling: in "append" mode, run the previously-stored source
    # first, expose its result as `previous_result`, then run the new code on top.
    # The combined script is what we store, so successive appends accumulate.
    mode = str(payload.get("mode") or "replace").lower()
    used_base = False
    prior_named_parts: list[str] = []
    # Before-state for the engineering-diagnostics diff (#216 follow-up).
    prior_topo: dict[str, Any] = {}
    prior_feature_graph: dict[str, Any] = {}
    storage_code = code  # what we persist in geometry/source.py
    execution_code = code  # what we actually run
    prior_step_path: str | None = None
    append_step_cache = bool(payload.get("append_step_cache", False))
    existing_pkg = project.get("aieng_file")
    stale = {
        "status": "error",
        "code": "stale_revision",
        "message": (
            "Cannot verify the starting CAD revision. Reread cad.get_source and compare the "
            "current model with the one you used. If the requested change is already present, "
            "verify it and stop. If someone changed the same target differently or the impact "
            "is unclear, stop and ask the user which change to keep before writing. "
            "For unrelated changes, preserve them and reapply your edit to the latest source "
            "with its expected_revision_id."
        ),
    }
    try:
        pkg = resolve_project_path(settings, project_id, existing_pkg) if existing_pkg else None
    except (HTTPException, OSError, TypeError, ValueError):
        if expected is not None:
            return stale
        raise
    if expected is not None:
        starting_stamp = _source_revision_stamp(settings, project_id, pkg, expected)
        if starting_stamp is None:
            return stale

    def check_revision() -> dict[str, str] | None:
        if expected is not None and _source_revision_stamp(settings, project_id, pkg, expected) != starting_stamp:
            return stale
        return None

    if mode == "replace" and pkg is not None and pkg.exists() and recall(pkg.parent):
        # A rewrite of the whole script is also an edit once the process is known.
        with zipfile.ZipFile(pkg, "r") as zf:
            names = zf.namelist()
            if "geometry/topology_map.json" in names:
                prior_topo = json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
            if "graph/feature_graph.json" in names:
                prior_feature_graph = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))

    if mode == "append":
        prior_source: str | None = None
        prior_step_bytes: bytes | None = None
        if pkg is not None and pkg.exists():
            try:
                with zipfile.ZipFile(pkg, "r") as zf:
                    names = zf.namelist()
                    prior_source = stored_source(zf)
                    if "graph/feature_graph.json" in names:
                        prior_fg = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
                        prior_named_parts = _named_parts_from_feature_graph(prior_fg)
                        prior_feature_graph = prior_fg
                    if "geometry/topology_map.json" in names:
                        prior_topo = json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
                    if "geometry/generated.step" in names:
                        prior_step_bytes = zf.read("geometry/generated.step")
            except Exception:
                prior_source = None
                prior_step_bytes = None
        if not prior_source:
            if expected is not None:
                return stale
            return {
                "status": "error",
                "code": "append_without_base",
                "message": (
                    "mode=append requires an existing model or an imported STEP. "
                    "Run once with mode=replace (the default) first."
                ),
            }
        used_base = True
        storage_code = (
            prior_source
            + "\n\n# --- aieng append: previous step exposed as `previous_result` ---\n"
            + _APPEND_BOUNDARY
            + "# --- new code (must reassign `result`) ---\n"
            + code
        )
        # Prefix-reuse optimization: import prior STEP instead of re-executing
        # the full accumulated script. Only when labels survive roundtrip.
        if append_step_cache and prior_step_bytes and _step_roundtrip_preserves_labels():
            try:
                import tempfile as _tmpf
                prior_step_path = _tmpf.NamedTemporaryFile(suffix=".step", delete=False).name
                Path(prior_step_path).write_bytes(prior_step_bytes)
                execution_code = (
                    "previous_result = _aieng_build123d.import_step("
                    + repr(prior_step_path)
                    + ")\n"
                    + "if hasattr(previous_result, 'part'):\n"
                    + "    previous_result = previous_result.part\n"
                    + "if isinstance(previous_result, (list, tuple)) or type(previous_result).__name__ == 'ShapeList':\n"
                    + "    _items = list(previous_result)\n"
                    + "    if len(_items) == 1:\n"
                    + "        previous_result = _items[0]\n"
                    + "    elif _items:\n"
                    + "        previous_result = Compound(children=_items)\n"
                    + "# --- aieng append: new code (must reassign `result`) ---\n"
                    + code
                )
            except Exception:
                execution_code = storage_code
                prior_step_path = None
        else:
            execution_code = storage_code

    if mode == "append" and execution_code != storage_code and prior_step_bytes is not None:
        # Custom cache key for prefix-reuse: stable across temp-file paths.
        prior_step_hash = hashlib.sha256(prior_step_bytes).hexdigest()
        new_code_hash = hashlib.sha256(code.encode("utf-8")).hexdigest()
        storage_code_hash = hashlib.sha256(storage_code.encode("utf-8")).hexdigest()
        cache_key_material = {
            "cache_format_version": _BUILD123D_CACHE_FORMAT_VERSION,
            "executor": "build123d_streaming",
            "mode": mode,
            "model_kind": model_kind,
            "prior_step_sha256": prior_step_hash,
            "new_code_sha256": new_code_hash,
            "storage_code_sha256": storage_code_hash,
            "prefix_reuse": True,
            "runner_template_sha256": _RUNNER_TEMPLATE_SHA256,
            "versions": _build123d_cache_versions(),
        }
        encoded = json.dumps(cache_key_material, sort_keys=True, separators=(",", ":")).encode("utf-8")
        cache_key = hashlib.sha256(encoded).hexdigest()
    else:
        cache_key, cache_key_material = _build123d_cache_key(code=execution_code, mode=mode, model_kind=model_kind)

    cached = _read_build123d_cache(settings, cache_key)
    if cached is not None:
        try:
            return _finish_execute_build123d_response(
                settings=settings,
                project_id=project_id,
                pkg_path=pkg,
                check_revision=check_revision,
                project=project,
                payload=payload,
                code=storage_code,
                mode=mode,
                used_base=used_base,
                prior_named_parts=prior_named_parts,
                step_bytes=cached["step_bytes"],
                stl_bytes=cached["stl_bytes"],
                glb_bytes=cached["glb_bytes"],
                topo=cached["topology_map"],
                feature_graph=cached["feature_graph"],
                mesh_meta=cached.get("mesh_meta"),
                geometry_report_full=_compute_geometry_report(cached["topology_map"]),
                write_files=write_files,
                response_detail=response_detail,
                cache_hit=True,
                emit=_emit,
                critique_diff=judge_edit(
                    pkg, prior_topo, prior_feature_graph,
                    cached["topology_map"], cached["feature_graph"], cached["stl_bytes"],
                ) if prior_topo else None,
            )
        finally:
            if prior_step_path:
                try:
                    os.unlink(prior_step_path)
                except Exception:
                    pass

    # Drain the streaming executor; forward heartbeats to on_progress so a
    # subscribed UI sees the build advance in real time.
    last_error: str | None = None
    design_rule_message: str | None = None
    result_evt: dict[str, Any] | None = None
    for evt in _execute_build123d_code_streaming(
        execution_code, timeout=timeout, **imported_step_input(pkg, execution_code),
    ):
        kind = evt.get("kind")
        if kind == "heartbeat":
            _emit({"phase": "building", "elapsed_s": evt.get("elapsed_s", 0)})
        elif kind == "error":
            last_error = str(evt.get("error") or "build123d execution failed")
            design_rule_message = evt.get("design_rule_message") or design_rule_message
        elif kind == "result":
            result_evt = evt

    if prior_step_path:
        try:
            os.unlink(prior_step_path)
        except OSError:
            pass

    if result_evt is None:
        if design_rule_message:
            return {
                "status": "error",
                "code": "design_rule_violation",
                "message": f"Design rule failed: {design_rule_message}",
                "design_rule": {"message": design_rule_message},
            }
        message = last_error or "build123d produced no result"
        if not write_files and message == f"build123d execution timed out after {timeout}s":
            message += (
                ". For an isolated geometry check, use cad.validate_subpart with explicit inputs "
                "and print the measurements you need. It does not load previous_result or saved edits "
                "automatically. With project_id, imported_step(sha256) from cad.get_source reads "
                "only the original STEP, not the edited model."
            )
        return {
            "status": "error",
            "code": "execution_failed",
            "message": message + _shapelist_volume_hint(message),
        }

    step_bytes = result_evt["step_bytes"]
    stl_bytes = result_evt["stl_bytes"]
    glb_bytes = result_evt["glb_bytes"]
    topo = result_evt["topo"]
    mesh_meta = result_evt.get("mesh_meta")
    feature_graph = _topology_to_feature_graph(
        topo, source_code=storage_code, model_kind=model_kind,
    )
    geometry_report_full = _compute_geometry_report(topo)
    # Append-mode engineering-diagnostics diff (#216), reused for the response and
    # the persisted last-edit diff (#226).
    append_critique_diff = judge_edit(
        pkg, prior_topo, prior_feature_graph, topo, feature_graph, stl_bytes
    ) if prior_topo else None
    _write_build123d_cache(
        settings,
        cache_key,
        cache_key_material,
        step_bytes=step_bytes,
        stl_bytes=stl_bytes or b"",
        glb_bytes=glb_bytes or b"",
        topology_map=topo,
        feature_graph=feature_graph,
        geometry_report=geometry_report_full,
        mesh_meta=mesh_meta,
    )
    face_count = sum(1 for e in topo.get("entities", []) if e.get("type") == "face")
    feature_count = len(feature_graph.get("features", []))

    written: list[str] = []
    if write_files and step_bytes:
        _emit({"phase": "writing"})
        pkg_path = pkg
        if pkg_path is None:
            from .main import project_dir, save_project as _save_project
            pkg_name = f"{project_id}.aieng"
            pkg_path = project_dir(settings, project_id) / pkg_name
            project["aieng_file"] = pkg_name
            _save_project(settings, project)

        with FileLock(str(pkg_path) + ".lock", timeout=30):
            if error := check_revision():
                return error
            snapshot_record = before_edit(settings, project_id, "cad.execute_build123d")
            previous, handoff_warnings = _write_cad_artifacts(
                aieng_root=settings.aieng_root,
                edit_tool="cad.execute_build123d",
                pkg_path=pkg_path,
                step_bytes=step_bytes,
                stl_bytes=stl_bytes or b"",
                topology_map=topo,
                feature_graph=feature_graph,
                generated_code=storage_code,
                glb_bytes=glb_bytes,
            )
            from .topology_identity import same_shape_and_names

            if mode == "append" and previous[0] and same_shape_and_names(previous[0], topo):
                handoff_warnings.append(
                    "This change left every face as it was, so the shape is the same. If it should have "
                    "changed, check that the cut or added shape reaches the part and that `result` holds the "
                    "changed part."
                )
            edit_diff = _write_last_edit_diff(
                pkg_path, tool="cad.execute_build123d", previous=previous, topology=topo,
                critique_diff=append_critique_diff,
            )
            record_undo(settings, project_id, snapshot_record)

        # Mark the project as having viewable geometry and bump updated_at so the
        # UI project list reflects the new model (not stuck at status "empty").
        try:
            from .main import save_project as _save_project2, now_iso as _now_iso
            project["status"] = "viewer_ready_glb" if glb_bytes else "viewer_ready_stl"
            # An explicit caller-supplied name wins; otherwise _publish_preview_to_viewer
            # auto-derives one for placeholder-named projects from the part labels.
            req_name = str(payload.get("name") or "").strip()
            if req_name:
                project["name"] = req_name
            project["updated_at"] = _now_iso()
            _save_project2(settings, project)
        except Exception:
            pass

        # Publish the preview to viewer/model.* + set web_asset so the UI viewer
        # actually loads it (the frontend resolves /assets/projects/{id}/{web_asset}).
        _publish_preview_to_viewer(settings, project_id, project, glb_bytes, stl_bytes)

        written = [
            "geometry/generated.step",
            "geometry/preview.stl",
            "geometry/topology_map.json",
            "graph/feature_graph.json",
            "geometry/source.py",
        ]
        if glb_bytes:
            written.append("geometry/preview.glb")

    solid = next((e for e in topo.get("entities", []) if e.get("type") == "solid"), None)

    # Named-part summary so the agent gets text-side feedback even if its client
    # drops the thumbnail image block. parts_added is what this step introduced:
    # in append mode, current minus the prior step's parts; in replace, all of them.
    named_parts = _named_parts_from_feature_graph(feature_graph)
    parts_added = [p for p in named_parts if p not in prior_named_parts]
    geometry_report_for_response = (
        _compute_geometry_report(topo, preferred_parts=parts_added)
        if parts_added else geometry_report_full
    )

    assembly_feedback = (
        _start_assembly_feedback(settings, project_id, topo, step_bytes) if written else None
    )
    result: dict[str, Any] = {
        "status": "ok",
        "schema_version": "0.1",
        "project_id": project_id,
        "backend": "build123d",
        "mode": mode,
        "used_base": used_base,
        "cache_hit": False,
        "response_detail": response_detail,
        "named_parts": named_parts,
        "parts_added": parts_added,
        **_parts_joined(topo, prior_named_parts),
        "topology_summary": {
            "face_count": face_count,
            "feature_count": feature_count,
            "bounding_box": _union_solid_bbox(topo),
        },
        **_feature_graph_field(feature_graph, response_detail),
        "geometry_report": _geometry_report_for_response(geometry_report_for_response, response_detail),
        "geometry_report_summary": _geometry_report_summary(geometry_report_for_response),
        "modeling_fidelity": _fidelity_brief(topo, feature_graph),
        "editable_parameters": _editable_parameters_brief(feature_graph),
        "written_artifacts": written,
        **({"warnings": handoff_warnings} if written and handoff_warnings else {}),
        **({"last_edit_diff": edit_diff} if written else {}),
        "write_files": write_files,
        "preview_url": f"/api/projects/{project_id}/cad-preview" if written else None,
        "preview_format": ("glb" if glb_bytes else "stl") if written else None,
        "mesh_meta": mesh_meta,
    }

    # Append-mode engineering-diagnostics diff (#216 follow-up): flag when this
    # additive step worsened manufacturability vs the prior model.
    if append_critique_diff is not None:
        result["critique_diff"] = append_critique_diff
    _add_build_notes(result, mesh_meta)

    # Visual feedback loop: render a 4-view contact sheet so an agent can judge
    # silhouette and alignment, not just face/bbox numbers. When per-body
    # mesh_meta is available, colorize each part by its build123d `.color` so
    # parts can be distinguished visually. When a reference image is attached
    # to the project, tile it next to the views for side-by-side comparison.
    # Opt out with {"thumbnail": false}; compact mode keeps it (see _should_render_thumbnail).
    if _should_render_thumbnail(payload, response_detail):
        face_colors = _build_face_colors_from_mesh_meta(mesh_meta)
        # Resolve the project package via `project.get("aieng_file")` — after a
        # write_files run, that pointer is up-to-date; before any build it
        # already points at the package set by cad.set_reference_image.
        ref_aieng_file = project.get("aieng_file")
        ref_pkg = (
            resolve_project_path(settings, project_id, ref_aieng_file)
            if ref_aieng_file else None
        )
        ref_bytes = _read_reference_image_bytes(ref_pkg)
        thumb = render_mesh_thumbnail(
            stl_bytes or b"",
            face_colors=face_colors,
            reference_image_bytes=ref_bytes,
        )
        if thumb:
            result["thumbnail_png_base64"] = thumb
    if not written and not result.get("thumbnail_png_base64"):
        result["preview_note"] = "No proposal image was generated. The saved model is unchanged."
    if assembly_feedback:
        result.update(assembly_feedback())

    return result


# ── iterative refinement ──────────────────────────────────────────────────────

def call_claude_for_build123d_refinement(
    existing_code: str,
    feedback: str,
    api_key: str | None = None,
    model: str | None = None,
    settings: Any | None = None,
    llm_config: dict[str, Any] | None = None,
) -> str:
    """Call the configured LLM to refine existing build123d code."""
    if settings is None:
        raise HTTPException(status_code=503, detail="LLM settings are required for CAD refinement")

    ensure_aieng_on_path()
    from aieng.modeling.text_to_cad import (
        BUILD123D_SYSTEM_PROMPT,
        build_build123d_refine_prompt,
        build_system_prompt,
    )

    user_prompt = build_build123d_refine_prompt(existing_code, feedback)

    # Inject AGENTS.md as the single source of truth for build123d capabilities.
    agents_md = _load_agents_md()
    system_prompt = build_system_prompt(agents_md)

    raw = _generate_llm_text(
        settings,
        llm_config=llm_config,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        api_key=api_key,
        model=model,
    )
    return _coerce_code(raw)


def refine_cad_generation(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Refine an existing CAD model based on natural-language engineer feedback.

    Reads geometry/source.py from the package, sends existing code + feedback
    to Claude, re-executes the refined code, and updates all CAD artifacts.
    """
    from .project_io import get_project, resolve_project_path

    feedback = str(payload.get("feedback") or "").strip()
    if not feedback:
        raise HTTPException(status_code=400, detail="feedback is required")

    write_files = bool(payload.get("write_files", True))
    timeout = int(payload.get("timeout", 60))
    api_key = payload.get("api_key")
    llm_config = payload.get("llm_config") if isinstance(payload.get("llm_config"), dict) else None

    project = get_project(settings, project_id)
    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package_path is None or not package_path.exists():
        raise HTTPException(status_code=404, detail=".aieng package not found")

    existing_code: str | None = None
    prior_named_parts: list[str] = []
    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            if "geometry/source.py" in zf.namelist():
                existing_code = zf.read("geometry/source.py").decode()
            if "graph/feature_graph.json" in zf.namelist():
                prior_fg = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
                prior_named_parts = _named_parts_from_feature_graph(prior_fg)
    except Exception:
        pass

    if not existing_code:
        raise HTTPException(status_code=404, detail="No CAD source code found — generate a model first")

    backend = Build123dBackend(settings)
    if not backend.can_generate():
        raise HTTPException(status_code=503, detail="build123d is not installed")

    refined_code = call_claude_for_build123d_refinement(
        existing_code,
        feedback,
        api_key=api_key,
        settings=settings,
        llm_config=llm_config,
    )

    try:
        step_bytes, stl_bytes, glb_bytes, topo, _mesh_meta = _execute_build123d_code(refined_code, timeout=timeout)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Refined CAD execution failed: {exc}")

    feature_graph = _topology_to_feature_graph(topo, source_code=refined_code)
    named_parts = _named_parts_from_feature_graph(feature_graph)
    parts_added = [part for part in named_parts if part not in prior_named_parts]

    written: list[str] = []
    if write_files:
        with FileLock(str(package_path) + ".lock", timeout=30):
            snapshot_record = before_edit(settings, project_id, "cad.refine")
            previous, handoff_warnings = _write_cad_artifacts(
                aieng_root=settings.aieng_root,
                edit_tool="cad.refine",
                pkg_path=package_path,
                step_bytes=step_bytes,
                stl_bytes=stl_bytes,
                topology_map=topo,
                feature_graph=feature_graph,
                generated_code=refined_code,
                glb_bytes=glb_bytes or None,
            )
            edit_diff = _write_last_edit_diff(package_path, tool="cad.refine", previous=previous, topology=topo)
            record_undo(settings, project_id, snapshot_record)
        written = [
            "geometry/generated.step",
            "geometry/preview.stl",
            "geometry/topology_map.json",
            "graph/feature_graph.json",
            "geometry/source.py",
        ]
        if glb_bytes:
            written.append("geometry/preview.glb")

        # _write_cad_artifacts already marks any existing CAE mapping stale.
        written.append("simulation/cae_mapping.json")

    solid = next(
        (e for e in topo.get("entities", []) if e.get("type") == "solid"),
        None,
    )
    face_count = sum(1 for e in topo.get("entities", []) if e.get("type") == "face")

    return {
        "status": "ok",
        "schema_version": "0.1",
        "project_id": project_id,
        "mode": "refine",
        "feedback": feedback,
        "backend": "build123d",
        "refined_code": refined_code,
        "named_parts": named_parts,
        "parts_added": parts_added,
        "topology_summary": {
            "face_count": face_count,
            "feature_count": len(feature_graph.get("features", [])),
            "bounding_box": _union_solid_bbox(topo),
        },
        "feature_graph": _slim_feature_graph_for_response(feature_graph),
        "written_artifacts": written,
        **({"last_edit_diff": edit_diff} if written else {}),
        **(_assembly_feedback(settings, project_id, topo, step_bytes) if written else {}),
        "write_files": write_files,
        "preview_url": f"/api/projects/{project_id}/cad-preview",
        "preview_format": "glb" if glb_bytes else "stl",
        "warnings": handoff_warnings if written else [],
    }


def get_named_part_bbox(
    settings: Any,
    project_id: str,
    part_name: str,
) -> dict[str, Any]:
    """Return bbox + center for one exact solid name or ID."""
    from .project_io import get_project, resolve_project_path

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package_path is None or not package_path.exists():
        return {"status": "error", "code": "package_not_found", "message": ".aieng package not found"}

    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            if "geometry/topology_map.json" not in zf.namelist():
                return {
                    "status": "error",
                    "code": "topology_missing",
                    "message": "geometry/topology_map.json not found in package",
                    "available_parts": [],
                }
            topology_map = json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
    except Exception as exc:
        return {"status": "error", "code": "topology_read_failed", "message": f"{exc}"}

    solids = _query_solids(topology_map)
    hint = _part_reference_hint(solids)
    available_parts = [s.get("name") or s["id"] for s in hint["candidates"]]
    matches = [
        s for s in solids if isinstance(part_name, str) and part_name.strip()
        and part_name in (s.get("name"), s.get("id"))
    ]
    if len(matches) != 1:
        return {
            "status": "error",
            "message": f"part '{part_name}' is ambiguous" if matches else f"part '{part_name}' not found",
            "available_parts": available_parts,
            "part_reference_hint": hint,
        }

    bbox = _solid_query_box(matches[0])
    if bbox is None:
        return {
            "status": "error",
            "code": "bbox_missing",
            "message": f"part '{part_name}' does not have a valid bounding_box",
            "available_parts": available_parts,
            "part_reference_hint": hint,
        }

    center = [
        round(bbox[i] / 2 + bbox[i + 3] / 2, 4) for i in range(3)
    ]
    return {
        "status": "ok",
        "project_id": project_id,
        "part_name": part_name,
        "bounding_box": bbox,
        "center": center,
        "available_parts": available_parts,
        **({"part_reference_hint": hint} if hint["truncated"] else {}),
    }


def insert_fasteners(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Insert semantic standard-part fasteners for selected hole features.

    Wraps ``aieng.standards.fastener_insertion.insert_fasteners_for_holes`` so
    agents can populate recognized holes with matched screws/nuts through the MCP
    runtime. The call rewrites the .aieng package atomically and records an
    insertion report; it does not rebuild CAD geometry or claim B-Rep solids exist.
    """
    from aieng.standards import insert_fasteners_for_holes
    from .project_io import get_project, resolve_project_path

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    package_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if package_path is None or not package_path.exists():
        return {"status": "error", "code": "package_not_found", "message": ".aieng package not found"}

    auto_select = bool(payload.get("auto_select_holes"))
    material = str(payload.get("material") or "Steel-1045")
    overwrite_existing = bool(payload.get("overwrite_existing"))
    hole_feature_ids = payload.get("hole_feature_ids")

    if not auto_select and (not isinstance(hole_feature_ids, list) or not hole_feature_ids):
        return {
            "status": "error",
            "code": "missing_hole_feature_ids",
            "message": "Provide hole_feature_ids or set auto_select_holes=true.",
        }

    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            if "graph/feature_graph.json" not in zf.namelist():
                return {
                    "status": "error",
                    "code": "feature_graph_missing",
                    "message": "graph/feature_graph.json not found in package",
                }
            feature_graph = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
    except Exception as exc:
        return {"status": "error", "code": "feature_graph_read_failed", "message": f"{exc}"}

    if auto_select:
        features = feature_graph.get("features", []) if isinstance(feature_graph, dict) else []
        selected = [
            str(f.get("id"))
            for f in features
            if isinstance(f, dict) and f.get("id") and isinstance(f.get("hole_metadata"), dict)
        ]
        if not selected:
            return {
                "status": "error",
                "code": "no_holes_found",
                "message": "auto_select_holes found no features carrying hole_metadata.",
            }
        hole_feature_ids = selected

    if not isinstance(hole_feature_ids, list) or not hole_feature_ids:
        return {
            "status": "error",
            "code": "bad_hole_feature_ids",
            "message": "hole_feature_ids must be a non-empty list.",
        }

    lock_path = str(package_path) + ".lock"
    try:
        with FileLock(lock_path, timeout=30):
            report = insert_fasteners_for_holes(
                package_path,
                [str(item) for item in hole_feature_ids],
                material=material,
                overwrite_existing=overwrite_existing,
            )
    except TimeoutError:
        return {
            "status": "error",
            "code": "package_lock_timeout",
            "message": "Could not acquire package lock within 30 seconds.",
        }
    except Exception as exc:
        return {"status": "error", "code": "insertion_failed", "message": f"{exc}"}

    return {"status": "ok", "project_id": project_id, **report}


# ── Stale mapping marker ──────────────────────────────────────────────────────

def _mark_cae_mapping_stale(pkg_path: Path) -> None:
    """If the package contains a cae_mapping.json, mark it stale atomically.

    Records the topology hash of the geometry that made the mapping stale so
    downstream validators can report exactly when the drift occurred.
    """
    from .project_io import compute_topology_hash

    if not pkg_path.exists():
        return
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            if "simulation/cae_mapping.json" not in zf.namelist():
                return
            raw = zf.read("simulation/cae_mapping.json")
            topo_raw = zf.read("geometry/topology_map.json") if "geometry/topology_map.json" in zf.namelist() else None
    except Exception:
        return

    try:
        data = json.loads(raw)
    except Exception:
        return

    data["stale"] = True
    data["stale_reason"] = (
        "Geometry changed after these faces were bound. cae.run_simulation_pipeline binds them again "
        "and reports any face it cannot find."
    )
    from datetime import datetime, timezone
    data["stale_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if topo_raw is not None:
        try:
            topo = json.loads(topo_raw)
            current_hash = compute_topology_hash(topo)
            if current_hash:
                data["topology_hash_at_stale"] = current_hash
        except Exception:
            pass

    tmp = pkg_path.with_suffix(".tmp.aieng")
    try:
        with zipfile.ZipFile(pkg_path, "r") as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                if item.filename == "simulation/cae_mapping.json":
                    dst.writestr(item, json.dumps(data, indent=2).encode())
                else:
                    copy_member(dst, item, src)
        replace_file(tmp, pkg_path)
    except Exception:
        tmp.unlink(missing_ok=True)


# ── CAD source readback ──────────────────────────────────────────────────────

def _read_reference_image_bytes(pkg_path: Path | None) -> bytes | None:
    """Read geometry/reference.png from a project package, if present.

    Returns the raw PNG bytes for rendering. None when no package, no
    reference set, or any read error — best-effort, never blocks the build.
    """
    if pkg_path is None or not pkg_path.exists():
        return None
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            if "geometry/reference.png" in zf.namelist():
                return zf.read("geometry/reference.png")
    except Exception:
        return None
    return None


class _ReferenceRedirectGuard(urllib.request.HTTPRedirectHandler):
    """Re-check every redirect hop, not just the URL the caller passed.

    Validating only the first host is the classic bypass: a public URL that
    302s to `127.0.0.1` reaches it anyway.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, D102
        refusal = _reference_url_refusal(newurl)
        if refusal is not None:
            raise urllib.error.HTTPError(
                newurl, code, f"redirect refused: {refusal['message']}", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _reference_url_refusal(image_url: str) -> dict[str, Any] | None:
    """Why this URL may not be fetched, or None if it may.

    `urlopen` also speaks file:// and ftp://, so without a scheme check the
    parameter reads any local file the backend can — while its own docstring and
    error message promise HTTP(S). A contract a tool states and does not enforce
    is worse than no contract, and this one is reached from
    `cad.search_reference_image`, whose URLs come from a web search.

    The address check is the other half. The response body never reaches the
    caller (it must decode as an image or the call fails), but the *error code*
    does, and `fetch_failed` vs `invalid_image` distinguishes a closed port from
    an open one — a port-scanning oracle aimed at whatever the backend can
    reach. Refusing loopback / private / link-local destinations removes it,
    including the cloud metadata address.
    """
    from urllib.parse import urlsplit

    parts = urlsplit(image_url)
    if parts.scheme.lower() not in ("http", "https"):
        return {
            "status": "error",
            "code": "unsupported_scheme",
            "message": (
                f"image_url must be http:// or https:// (got "
                f"{parts.scheme + ':' if parts.scheme else 'no scheme'}). "
                "Use image_path for a local file."
            ),
        }
    if not parts.hostname:
        return {
            "status": "error",
            "code": "unsupported_scheme",
            "message": "image_url has no host. Use image_path for a local file.",
        }
    return _blocked_address_refusal(parts.hostname)


def _blocked_address_refusal(hostname: str) -> dict[str, Any] | None:
    """Refuse a host that resolves anywhere but the public internet.

    Honest boundary: this resolves the name and checks the addresses it gets,
    which does NOT close DNS rebinding — a name may resolve differently between
    this check and the connection. It removes the straightforward cases (an
    explicit `127.0.0.1`, `169.254.169.254`, an internal hostname) and is not a
    substitute for network policy on a deployment that cares.
    """
    import ipaddress
    import socket

    try:
        resolved = socket.getaddrinfo(hostname, None)
    except OSError as exc:
        return {
            "status": "error",
            "code": "fetch_failed",
            "message": f"Could not resolve {hostname}: {exc}",
        }

    for _family, _type, _proto, _canon, sockaddr in resolved:
        try:
            address = ipaddress.ip_address(sockaddr[0])
        except ValueError:  # pragma: no cover - getaddrinfo returned a non-IP
            continue
        if (address.is_private or address.is_loopback or address.is_link_local
                or address.is_reserved or address.is_multicast
                or address.is_unspecified):
            return {
                "status": "error",
                "code": "blocked_address",
                "message": (
                    f"image_url resolves to {address}, which is not a public "
                    "internet address. Use image_path for a file on this host."
                ),
            }
    return None


#: Cap on the bytes a reference image may occupy before decoding. Generous for
#: a photo or drawing (the stored copy is downscaled to fit 800x800), and small
#: enough that a mistyped URL cannot read an unbounded body into memory.
_REFERENCE_IMAGE_MAX_BYTES = 25 * 1024 * 1024

#: Cap on the DECODED size, which the byte cap does not bound: a highly
#: compressible image is small on the wire and enormous in memory. 80 MP is far
#: above any photo or drawing a reference would be.
_REFERENCE_IMAGE_MAX_PIXELS = 80_000_000


def set_reference_image(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Attach a reference image to a project for side-by-side thumbnails.

    The image (from URL or local path) is decoded, downscaled to fit within
    800x800 to keep the package small, re-encoded as PNG, and stored as
    geometry/reference.png plus geometry/reference.json metadata in the
    project's .aieng package. Subsequent cad.execute_build123d thumbnails
    will tile the reference in a rightmost column for visual comparison.

    Payload keys (exactly one of image_url / image_path is required):
        image_url:   http:// or https:// URL to fetch, resolving to a public
                     address (timeout 15s)
        image_path:  local file path (a regular file)
        description: optional caption stored in reference.json

    Either source is capped at 25 MB on the wire and 80 megapixels decoded.
    """
    from .project_io import get_project, resolve_project_path

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    image_url = payload.get("image_url")
    image_path_str = payload.get("image_path")
    description = (payload.get("description") or "").strip()

    if not image_url and not image_path_str:
        return {
            "status": "error",
            "code": "missing_input",
            "message": "Provide either image_url (HTTP/HTTPS) or image_path (local file).",
        }
    if image_url and image_path_str:
        # Refuse rather than pick. Silently preferring the URL discarded a
        # perfectly good local path and reported a DNS failure for it.
        return {
            "status": "error",
            "code": "ambiguous_input",
            "message": (
                "Provide image_url OR image_path, not both — it is not clear "
                "which one you meant to attach."
            ),
        }
    if image_url:
        image_url = str(image_url).strip()
        refusal = _reference_url_refusal(image_url)
        if refusal is not None:
            return refusal

    # Fetch raw image bytes
    raw_bytes: bytes
    source_descriptor: str
    try:
        if image_url:
            import urllib.request

            # Identifying UA — Wikimedia and others reject generic urllib UAs.
            req = urllib.request.Request(
                image_url,
                headers={
                    "User-Agent": (
                        "aieng-workbench/1.0 (CAD reference fetch; "
                        "https://github.com/armpro24-blip/cad-cae-copilot)"
                    ),
                    "Accept": "image/*",
                },
            )
            opener = urllib.request.build_opener(_ReferenceRedirectGuard)
            with opener.open(req, timeout=15) as resp:
                # Bounded read: the response is an arbitrary remote body, and
                # the downscale that keeps the package small happens only AFTER
                # decoding. `read(n + 1)` so an exactly-at-limit body still
                # succeeds while a larger one is detectably truncated.
                raw_bytes = resp.read(_REFERENCE_IMAGE_MAX_BYTES + 1)
            if len(raw_bytes) > _REFERENCE_IMAGE_MAX_BYTES:
                return {
                    "status": "error",
                    "code": "image_too_large",
                    "message": (
                        f"Reference image exceeds "
                        f"{_REFERENCE_IMAGE_MAX_BYTES // (1024 * 1024)} MB. "
                        "Attach a smaller image, or downscale it first."
                    ),
                }
            source_descriptor = f"url:{image_url}"
        else:
            p = Path(image_path_str)
            if not p.exists():
                return {
                    "status": "error",
                    "code": "file_not_found",
                    "message": f"Local file not found: {image_path_str}",
                }
            if not p.is_file():
                # A FIFO reports st_size 0 and then blocks forever on read; a
                # directory raises something unhelpful. Neither is an image.
                return {
                    "status": "error",
                    "code": "not_a_file",
                    "message": f"Not a regular file: {image_path_str}",
                }
            # Bounded even though the size is checked below: stat and read are
            # separate syscalls, and the file can grow between them.
            with p.open("rb") as handle:
                raw_bytes = handle.read(_REFERENCE_IMAGE_MAX_BYTES + 1)
            if len(raw_bytes) > _REFERENCE_IMAGE_MAX_BYTES:
                return {
                    "status": "error",
                    "code": "image_too_large",
                    "message": (
                        f"Reference image exceeds "
                        f"{_REFERENCE_IMAGE_MAX_BYTES // (1024 * 1024)} MB. "
                        "Attach a smaller image, or downscale it first."
                    ),
                }
            source_descriptor = f"path:{p.name}"
    except Exception as exc:
        return {
            "status": "error",
            "code": "fetch_failed",
            "message": f"Could not load reference image: {exc}",
        }

    # Decode, downscale, re-encode as PNG so the package stays compact
    try:
        from PIL import Image
        import io as _io

        img = Image.open(_io.BytesIO(raw_bytes))
        pixels = img.size[0] * img.size[1]
        if pixels > _REFERENCE_IMAGE_MAX_PIXELS:
            # `Image.open` is lazy, so the dimensions are known before any
            # allocation. The byte cap does not bound this: a 25 MB PNG of flat
            # colour decodes to gigapixels.
            return {
                "status": "error",
                "code": "image_too_large",
                "message": (
                    f"Reference image is {img.size[0]}x{img.size[1]} "
                    f"({pixels / 1e6:.0f} MP), over the "
                    f"{_REFERENCE_IMAGE_MAX_PIXELS // 10 ** 6} MP decode limit. "
                    "Downscale it first."
                ),
            }
        img = img.convert("RGB")
        max_dim = 800
        if max(img.size) > max_dim:
            img.thumbnail((max_dim, max_dim), Image.LANCZOS)
        buf = _io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        png_bytes = buf.getvalue()
        width, height = img.size
    except Exception as exc:
        return {
            "status": "error",
            "code": "invalid_image",
            "message": f"Image decode/resize failed: {exc}",
        }

    # Resolve / create the package
    existing_pkg = project.get("aieng_file")
    pkg_path = resolve_project_path(settings, project_id, existing_pkg) if existing_pkg else None
    if pkg_path is None:
        from .main import project_dir, save_project as _save_project

        pkg_name = f"{project_id}.aieng"
        pkg_path = project_dir(settings, project_id) / pkg_name
        project["aieng_file"] = pkg_name
        _save_project(settings, project)
    pkg_path.parent.mkdir(parents=True, exist_ok=True)

    reference_meta = {
        "source": source_descriptor,
        "description": description,
        "width": width,
        "height": height,
        "byte_size": len(png_bytes),
    }
    artifacts: dict[str, bytes] = {
        "geometry/reference.png": png_bytes,
        "geometry/reference.json": json.dumps(reference_meta, indent=2).encode(),
    }

    # Merge into existing zip if present; otherwise create a minimal package
    if pkg_path.exists():
        tmp = pkg_path.with_suffix(".tmp.aieng")
        try:
            with (
                zipfile.ZipFile(pkg_path, "r") as src,
                zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst,
            ):
                for item in src.infolist():
                    if item.filename not in artifacts:
                        copy_member(dst, item, src)
                for name, data in artifacts.items():
                    dst.writestr(name, data)
            replace_file(tmp, pkg_path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    else:
        with zipfile.ZipFile(pkg_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", _new_package_manifest(pkg_path))
            for name, data in artifacts.items():
                zf.writestr(name, data)

    return {
        "status": "ok",
        "project_id": project_id,
        "source": source_descriptor,
        "description": description,
        "width": width,
        "height": height,
        "byte_size_kb": round(len(png_bytes) / 1024, 1),
        "message": (
            "Reference image attached. Future cad.execute_build123d thumbnails "
            "will include it in a right-hand column for side-by-side comparison."
        ),
    }


# ── reference image search (Wikimedia Commons) ───────────────────────────────

_WIKIMEDIA_API = "https://commons.wikimedia.org/w/api.php"
_REFERENCE_SEARCH_UA = (
    "aieng-workbench/1.0 (CAD reference search; "
    "https://github.com/armpro24-blip/cad-cae-copilot)"
)


def _search_wikimedia_images(
    query: str, *, limit: int = 10, thumb_width: int = 1024
) -> list[dict[str, Any]]:
    """Query Wikimedia Commons for File-namespace images matching ``query``.

    Returns candidates ranked by Wikimedia's search relevance, each as
    ``{title, url, width, height, mime, page_url}``. SVG and result rows
    without a usable raster URL are filtered out (set_reference_image needs
    raster bytes that PIL can decode). Raises on network/parse failure so the
    caller can shape the error response.
    """
    import urllib.parse
    import urllib.request

    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": "6",  # File: namespace
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|size|mime",
        "iiurlwidth": str(thumb_width),
    }
    url = f"{_WIKIMEDIA_API}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": _REFERENCE_SEARCH_UA, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    pages = ((data.get("query") or {}).get("pages") or {})
    # generator=search annotates each page with `index` = search rank (1-based).
    ranked = sorted(pages.values(), key=lambda p: p.get("index", 1_000_000))
    candidates: list[dict[str, Any]] = []
    for page in ranked:
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = str(info.get("mime") or "")
        if not mime.startswith("image/") or mime == "image/svg+xml":
            continue
        # Prefer the scaled thumb (smaller download); fall back to the full url.
        img_url = info.get("thumburl") or info.get("url")
        if not img_url:
            continue
        candidates.append(
            {
                "title": page.get("title"),
                "url": img_url,
                "width": info.get("thumbwidth") or info.get("width"),
                "height": info.get("thumbheight") or info.get("height"),
                "mime": mime,
                "page_url": info.get("descriptionurl"),
            }
        )
    return candidates


def search_reference_image(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Search Wikimedia Commons for a reference image and attach the best match.

    A convenience wrapper around :func:`set_reference_image`: it resolves a
    free-text query (e.g. ``"Boeing 747 side view"``) to a real image URL from
    Wikimedia Commons, then delegates to ``set_reference_image`` to fetch,
    downscale, and store it. The matched ``page_url`` is returned so the user
    can verify the source and its license before relying on it. Degrades
    gracefully: when nothing usable is found it returns ``status="no_results"``
    and the caller proceeds without a reference instead of failing the build.

    Payload keys:
        query:       required free-text search string.
        source:      optional; only "wikimedia" is supported (default).
        description: optional caption override stored with the reference.
    """
    query = (payload.get("query") or "").strip()
    if not query:
        return {
            "status": "error",
            "code": "missing_query",
            "message": "query is required (e.g. 'Boeing 747 side view').",
        }

    source = str(payload.get("source") or "wikimedia").strip().lower()
    if source != "wikimedia":
        return {
            "status": "error",
            "code": "unsupported_source",
            "message": (
                f"Unsupported reference source '{source}'. "
                "Only 'wikimedia' is supported."
            ),
        }

    try:
        candidates = _search_wikimedia_images(query)
    except Exception as exc:
        return {
            "status": "error",
            "code": "search_failed",
            "message": f"Wikimedia search failed: {exc}",
        }

    if not candidates:
        return {
            "status": "no_results",
            "project_id": project_id,
            "query": query,
            "source": source,
            "message": (
                f"No usable Wikimedia Commons image found for '{query}'. "
                "Proceed without a reference, or attach one manually with "
                "cad.set_reference_image."
            ),
        }

    # Try candidates in rank order; the first that set_reference_image can
    # actually fetch + decode wins (guards against dead thumbs / odd formats).
    last_error: str | None = None
    caption = (payload.get("description") or "").strip() or f"{query} (Wikimedia Commons)"
    for cand in candidates:
        attached = set_reference_image(
            settings,
            project_id,
            {"image_url": cand["url"], "description": caption},
        )
        if attached.get("status") == "ok":
            return {
                "status": "ok",
                "project_id": project_id,
                "query": query,
                "source": source,
                "attached": True,
                "matched_url": cand["url"],
                "page_url": cand.get("page_url"),
                "title": cand.get("title"),
                "width": attached.get("width"),
                "height": attached.get("height"),
                "byte_size_kb": attached.get("byte_size_kb"),
                "candidates_considered": len(candidates),
                "message": (
                    f"Attached a Wikimedia Commons reference for '{query}'. "
                    "Verify the source/license at page_url. Future "
                    "cad.execute_build123d thumbnails will tile it for "
                    "side-by-side comparison."
                ),
            }
        last_error = attached.get("message")

    return {
        "status": "error",
        "code": "attach_failed",
        "project_id": project_id,
        "query": query,
        "source": source,
        "message": (
            f"Found {len(candidates)} candidate(s) but none could be "
            f"fetched/decoded. Last error: {last_error}"
        ),
    }


# ── critique: deterministic engineering audit ────────────────────────────────


def _measured_walls(package: Path, topology: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The thinnest wall of each solid, under the id and name the topology map gives that solid."""
    from .wall_thickness import thinnest_walls

    try:
        with zipfile.ZipFile(package) as archive:
            step = _assembly_step(archive, topology)
        found = thinnest_walls(step) if step else None
    except Exception:  # noqa: BLE001 - the other checks still hold without it, and the reply says nothing was measured
        return None
    solids = [e for e in topology.get("entities", []) if e.get("type") == "solid" and len(e.get("bounding_box") or []) == 6]
    walls = []
    for number, wall in enumerate(found or [], 1):
        solid = min(solids, key=lambda e: math.dist(e["bounding_box"], wall["box"]), default={})
        walls.append({"body": solid.get("id"), "name": solid.get("name") or f"part {number}",
                      "thinnest_mm": wall["thinnest_mm"], "at_mm": wall["at_mm"]})
    return walls


def critique(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Run a deterministic engineering critique against the project's geometry.

    Reads ``geometry/topology_map.json`` and ``graph/feature_graph.json`` from
    the project's ``.aieng`` package and delegates the audit to the shared
    ``critique_engine``. Returns structured findings with severity, category,
    the affected feature/body id, what was observed, and a suggested fix.

    Payload (all optional):
        mode: "auto" (default) | "engineering" | "geometry"
        process: the project's recorded process, else "cnc" (default) | "sheet_metal" | "casting" | "fdm" | "sla" | "metal_print";
            common aliases such as "machining", "additive manufacturing",
            "3d printing", and "resin" resolve to explicit rule packs.
        min_wall_mm: float, override the selected rule pack's min wall.
        min_corner_radius_mm: float, override the selected rule pack's min corner radius.

    Use this AFTER cad.execute_build123d to validate engineering parts before
    user review or simulation handoff.
    """
    from .project_io import get_project, resolve_project_path

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if pkg_path is None or not pkg_path.exists():
        return {
            "status": "error",
            "code": "no_package",
            "message": "No .aieng package; build a model with cad.execute_build123d first.",
        }

    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = zf.namelist()
            topo: dict[str, Any] = (
                json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
                if "geometry/topology_map.json" in names else {}
            )
            fg: dict[str, Any] = (
                json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
                if "graph/feature_graph.json" in names else {}
            )
    except Exception as exc:
        return {"status": "error", "code": "read_failed", "message": f"{exc}"}

    process = payload.get("process") or (recall(pkg_path.parent) or {}).get("process")
    result = critique_geometry(
        topo,
        fg,
        walls=_measured_walls(pkg_path, topo) if process else None,
        mode=str(payload.get("mode", "auto")),
        process=str(process or "cnc"),
        min_wall_mm=payload.get("min_wall_mm"),
        min_corner_radius_mm=payload.get("min_corner_radius_mm"),
    )
    result["project_id"] = project_id
    return result


# ── design review: critique + structure + concrete fix targets (read-only) ───

# Extra dimension keywords per critique rule, unioned with the finding's feature
# name to bind it to a concrete editable parameter. critique itself only knows
# the body id; design_review resolves the parameter the agent would actually edit.
_REVIEW_RULE_KEYWORDS: dict[str, str] = {
    "min_wall_thickness": "wall thickness",
    "standard_hole_size": "hole diameter",
    "min_corner_radius": "fillet corner radius",
}


def _verdict_from_counts(counts: dict[str, int], critique_verdict: str) -> str:
    if counts.get("high", 0) > 0:
        return "fails_audit"
    if critique_verdict == "skipped":
        return "skipped"
    if counts.get("medium", 0) > 0:
        return "passes_with_warnings"
    if counts.get("low", 0) > 0:
        return "passes_with_notes"
    return "passes"


def _symmetry_findings(geometry_report: dict[str, Any]) -> list[dict[str, Any]]:
    """Only measured pair mismatches are structural findings."""
    out: list[dict[str, Any]] = []
    symmetry = geometry_report.get("symmetry") if isinstance(geometry_report, dict) else None
    if not isinstance(symmetry, list):
        return out
    counter = 0
    for item in symmetry:
        if not isinstance(item, dict):
            continue
        if item.get("ok") is False:
            counter += 1
            pair = item.get("pair") or []
            pair_label = " / ".join(str(p) for p in pair) if pair else "<pair>"
            residual = item.get("align_residual_mm")
            axis = item.get("mirror_axis", "?")
            residual_txt = f"{residual}mm" if residual is not None else "non-zero"
            observation = (
                f"{pair_label}: mirror pair is not symmetric across {axis} "
                f"(alignment residual {residual_txt}) — likely a coordinate typo."
            )
            if item.get("status") == "coincident":
                observation = (
                    f"{pair_label}: both sides occupy the same place "
                    f"(separation {item.get('mirror_separation_mm')}mm) — the mirror "
                    "offset was never applied."
                )
            out.append({
                "id": f"sym_{counter:03d}",
                "severity": "medium",
                "category": "structure",
                "rule": "broken_symmetry",
                "feature": pair_label,
                "feature_id": None,
                "observation": observation,
                "suggested_fix": (
                    f"Re-derive one side by mirroring the other "
                    f"(mirror(part, about=Plane.{str(axis).upper()}Z)) so the pair matches."
                ),
            })
    return out


def _spatial_findings(geometry_report: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn bbox overlap/containment signals into design-review findings."""
    out: list[dict[str, Any]] = []
    relationships = geometry_report.get("spatial_relationships") if isinstance(geometry_report, dict) else None
    if not isinstance(relationships, list):
        return out
    counter = 0
    for item in relationships:
        if not isinstance(item, dict):
            continue
        status = item.get("status")
        if status == "contained_in_hollow":
            continue
        parts = item.get("parts") if isinstance(item.get("parts"), list) else []
        label = " / ".join(str(p) for p in parts) if parts else str(item.get("relationship") or "<parts>")
        counter += 1
        if status == "deep_overlap":
            out.append({
                "id": f"spatial_{counter:03d}",
                "severity": "high",
                "category": "structure",
                "rule": "bbox_interference",
                "feature": label,
                "feature_id": None,
                "observation": (
                    f"{label}: bounding boxes deeply overlap "
                    f"(overlap_ratio_of_smaller={item.get('overlap_ratio_of_smaller')}) - "
                    "parts may be interpenetrating or incorrectly placed."
                ),
                "suggested_fix": (
                    "Re-check the shared coordinate landmarks. If these are one physical body, "
                    "boolean-union them; if they are separate parts, move them to touch/clear "
                    "or define validated assembly interfaces/mates."
                ),
            })
        elif status == "contained":
            out.append({
                "id": f"spatial_{counter:03d}",
                "severity": "medium",
                "category": "structure",
                "rule": "contained_part",
                "feature": label,
                "feature_id": None,
                "observation": (
                    f"{item.get('relationship') or label}: one solid is inside another solid's "
                    "bounding box and may be hidden, buried, or mispositioned."
                ),
                "suggested_fix": (
                    "Confirm this is intentional internal packaging. If not, expose the part, "
                    "open/section the container, or move/resize the child part."
                ),
            })
    return out


def _drill_candidates(
    finding: dict[str, Any], index: list[dict[str, Any]], features: list[dict[str, Any]],
    topology: dict[str, Any], source: str,
) -> list[dict[str, Any]]:
    """Only offer a unique local diameter tied to the observed inward face and live cut."""
    holes = [f for f in features if f.get("type") == "mounting_hole" and f.get("name") == finding["feature"]]
    if len(holes) != 1:
        return []
    hole = holes[0]
    params = hole.get("parameters") or {}
    diameter = params.get("hole_diameter_mm", params.get("diameter_mm"))
    faces = (hole.get("geometry_refs") or {}).get("faces") or []
    if len(faces) != 1 or not isinstance(diameter, (int, float)):
        return []
    # Critique and review read the package separately. Reject a changed measurement.
    if not finding["observation"].startswith(f"{hole['name']}: hole diameter {diameter:.2f}mm "):
        return []
    walls = [e for e in topology.get("entities", []) if e.get("id") == faces[0]]
    if (len(walls) != 1 or walls[0].get("cylinder_facing") != "inward"
            or walls[0].get("radius") != diameter / 2):
        return []
    candidates = [p for p in index if p["current_value"] == diameter and "diameter" in p["search_tokens"]]
    if len(candidates) != 1 or candidates[0]["scope"] != "local":
        return []
    entry = candidates[0]
    owners = [f for f in features if f.get("type") == "named_part" and f.get("id") == entry["feature_id"]]
    if len(owners) != 1:
        return []
    refs = owners[0].get("geometry_refs") or {}
    if not refs.get("body") or refs["body"] != walls[0].get("body_id") or faces[0] not in refs.get("faces", []):
        return []

    # A same-valued constant on the right part can still control another dimension.
    # PIRA: recognize direct cylinder cuts only; more complex builds need provenance.
    name = entry["cad_parameter_name"]
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return []
    # One definition and one use: shared or reassigned dimensions are advisory.
    if sum(isinstance(n, ast.Name) and n.id == name for n in ast.walk(tree)) != 2:
        return []
    current = None
    cut_part = None
    for node in tree.body:
        match node:
            case ast.Assign(targets=[ast.Name(id=constant)], value=ast.Constant(value=value)) if constant == name:
                current = value
            case ast.Assign(targets=[ast.Name(id=part)], value=ast.BinOp(
                op=ast.Sub(), right=ast.Call(func=ast.Name(id="Cylinder"), args=[
                    ast.BinOp(left=ast.Name(id=constant), op=ast.Div(), right=ast.Constant(value=2)), *_
                ])
            )) if constant == name and current == diameter:
                cut_part = part
            case ast.Assign(targets=[ast.Attribute(value=ast.Name(id=var), attr="label")],
                            value=ast.Constant(value=label)) if var == cut_part and label == entry["feature_name"]:
                return candidates
    return []


def _bind_finding_to_parameter(
    finding: dict[str, Any], index: list[dict[str, Any]] | None,
    *, features: list[dict[str, Any]] | None = None, topology: dict[str, Any] | None = None,
    source: str | None = None,
) -> dict[str, Any] | None:
    """Resolve the concrete editable parameter a finding points at, or None.

    Reuses parameter_binding's token-overlap matcher (and its honesty rules:
    no index → unverified, no overlap → not found, tie → ambiguous). The slot
    query unions the finding's feature name with rule-specific dimension words.
    """
    from .agent_autopilot.parameter_binding import bind_parameter_slots

    if finding.get("rule") == "standard_hole_size":
        if not (index and features and topology and source):
            return None
        index = _drill_candidates(finding, index, features, topology, source)
    keywords = _REVIEW_RULE_KEYWORDS.get(str(finding.get("rule") or ""), "")
    query = f"{finding.get('feature') or ''} {keywords}".strip()
    if not query:
        return None
    binding = bind_parameter_slots([{"name": query, "value": None, "unit": None}], index)[0]
    known = binding.get("known")
    if known is True:
        return {
            "known": True,
            "feature_id": binding["feature_id"],
            "parameter_name": binding["parameter_name"],
            "cad_parameter_name": binding["cad_parameter_name"],
            "current_value": binding["current_value"],
            "min_value": binding["min_value"],
            "max_value": binding["max_value"],
            "match_score": binding["match_score"],
        }
    if binding.get("candidates"):
        return {"known": False, "reason": binding.get("reason"), "candidates": binding["candidates"]}
    # No overlap / no index: stay quiet rather than emit a noisy "not found" per
    # finding — the absence of a target already says "no fast parametric fix".
    return None


def design_review(
    settings: Any,
    project_id: str,
    payload: dict[str, Any],
    _pair_limit: int | str | None = "auto",
) -> dict[str, Any]:
    """Read-only self-review: critique + structural checks + concrete fix targets.

    Synthesizes existing deterministic signals into one prioritized, actionable
    report so an agent can self-correct before presenting a result, instead of
    only fixing what the user explicitly points out. It:

      1. runs ``critique`` (manufacturing rules, floating components, ...),
      2. adds symmetry checks and resolves box warnings with complete STEP evidence,
      3. binds each fixable finding to the concrete ``cad.edit_parameter``
         target the agent would edit (featureId / parameterName / range).

    It changes NOTHING: it never calls ``cad.edit_parameter`` /
    ``cad.execute_build123d``. Applying a fix still goes through the normal
    approved modeling-plan path. ``response_detail: "compact"`` returns the prioritized
    actions + summary only; ``"full"`` (default) also returns every finding.

    Payload (all optional): ``mode`` / ``min_wall_mm`` / ``min_corner_radius_mm``
    (forwarded to critique), ``response_detail`` ("compact" | "full").
    """
    from .project_io import get_project, resolve_project_path

    detail = _normalize_response_detail(payload.get("response_detail"))
    evidence: dict[str, Any] = {}
    step: bytes | None = None
    check_assembly = False
    inspection = False

    crit = critique(settings, project_id, payload)
    if crit.get("status") != "ok":
        return crit

    # Load topology + feature graph once for the structural + parameter signals.
    geometry_report: dict[str, Any] = {}
    feature_graph: dict[str, Any] | None = None
    topo: dict[str, Any] = {}
    source_code: str | None = None
    parameter_index: list[dict[str, Any]] | None = None
    try:
        project = get_project(settings, project_id)
        pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
        if pkg_path is not None and pkg_path.exists():
            with zipfile.ZipFile(pkg_path, "r") as zf:
                names = zf.namelist()
                if "geometry/topology_map.json" in names:
                    topo = json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
                    geometry_report = _compute_geometry_report(topo)
                    check_assembly = _pair_limit is not None and sum(
                        e.get("type") == "solid" and e.get("assembly") is not True
                        for e in topo.get("entities", []) if isinstance(e, dict)
                    ) >= 2
                    # With a deferred sweep, diagnose applies the policy to its own STEP read.
                    inspect_candidate = (
                        _pair_limit is not None and "geometry/generated.step" not in names
                        and "geometry/reference.png" not in names and not payload.get("request_is_real_target")
                    )
                    if check_assembly or inspect_candidate:
                        step = _assembly_step(zf, topo)
                        inspection = inspect_candidate and step is not None
                if "graph/feature_graph.json" in names:
                    from .agent_autopilot.parameter_binding import build_parameter_index

                    feature_graph = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
                    # Scope enrichment is a bonus, so its failure must not cost
                    # the review its graph-based edit targets — an undecodable
                    # source.py would otherwise raise into the outer handler and
                    # leave parameter_index None.
                    try:
                        source_code = zf.read("geometry/source.py").decode("utf-8")
                    except Exception:  # noqa: BLE001
                        source_code = None
                    parameter_index = build_parameter_index(feature_graph, source_code)
    except Exception:
        # Preserve any structural signals already loaded.
        pass

    if check_assembly and _pair_limit is not None:
        try:
            evidence, _, _ = _assembly_checks(project_id, topo, feature_graph or {}, step, [], _pair_limit, {})
            # A concurrent rebuild must not let old STEP results clear warnings.
            if step is not None:
                project = get_project(settings, project_id)
                current_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
                with zipfile.ZipFile(current_path) as current:
                    if (_assembly_step(current, topo) != step
                            or json.loads(current.read("geometry/topology_map.json")) != topo):
                        evidence = {
                            "interference": {"status": "incomplete", "complete": False},
                            "brep_honesty": "Assembly changed during review; re-run cad.design_review.",
                        }
        except Exception as exc:
            evidence = {
                "interference": {"status": "incomplete", "complete": False},
                "brep_honesty": f"STEP checks unavailable: {type(exc).__name__}",
            }

    standard_fastener_plan = _standard_fastener_plan_from_feature_graph(feature_graph)

    findings = list(crit.get("findings") or []) + _symmetry_findings(geometry_report)
    interference = evidence.get("interference", {})
    if not interference.get("complete"):
        findings.extend(_spatial_findings(geometry_report))
    for i, observation in enumerate(interference.get("examples", [])):
        findings.append({
            "id": f"collision_{i:03d}",
            "severity": "high",
            "category": "structure",
            "rule": "brep_interference",
            "feature": observation,
            "feature_id": None,
            "observation": observation,
            "suggested_fix": "Reposition parts or subtract overlapping material; re-run cad.diagnose.",
        })

    # Bind fix targets and build the prioritized, actionable subset.
    severity_rank = {"high": 0, "medium": 1, "low": 2}
    actions: list[dict[str, Any]] = []
    for finding in findings:
        if finding.get("rule") in {"bbox_interference", "contained_part", "brep_interference"}:
            continue  # Pair labels do not identify a safe edit parameter.
        target = _bind_finding_to_parameter(
            finding, parameter_index, features=(feature_graph or {}).get("features"),
            topology=topo, source=source_code,
        )
        if target is not None:
            finding["parameter_target"] = target
            if target.get("known") is True:
                actions.append({
                    "finding_id": finding.get("id"),
                    "severity": finding.get("severity"),
                    "category": finding.get("category"),
                    "observation": finding.get("observation"),
                    "suggested_fix": finding.get("suggested_fix"),
                    "parameter_target": target,
                })
    actions.sort(key=lambda a: severity_rank.get(a.get("severity"), 9))

    severity_counts = {
        sev: sum(1 for f in findings if f.get("severity") == sev)
        for sev in ("high", "medium", "low")
    }
    verdict = _verdict_from_counts(severity_counts, crit["verdict"])
    floating_parts = geometry_report.get("floating_parts") or []
    spatial_summary = geometry_report.get("spatial_summary") if isinstance(geometry_report, dict) else {}
    if not isinstance(spatial_summary, dict):
        spatial_summary = {}
    broken_symmetry = [
        f["feature"] for f in findings if f.get("rule") == "broken_symmetry"
    ]
    spatial_issues = [
        f["feature"] for f in findings
        if f.get("rule") in {"bbox_interference", "contained_part", "brep_interference"}
    ]

    # Modeling fidelity is a separate axis (crude vs designed) — kept out of the
    # DfM verdict, but surfaced so the agent self-corrects crude output too.
    fidelity = _inspection_fidelity() if inspection else crit.get("fidelity") or {}
    fidelity_level = fidelity.get("level")
    fidelity_findings = fidelity.get("findings") or []

    if inspection:
        recommendation = "Review the reported findings." if findings else "No issues found in the checks performed."
        if verdict == "skipped":
            recommendation = "Engineering audit skipped."
    elif actions:
        recommendation = (
            f"{len(actions)} finding(s) map to a fast cad.edit_parameter fix; "
            "start with the highest-severity targets, then re-run cad.design_review. "
            "Issues without a parameter target need a geometry edit "
            "(cad.execute_build123d / replace_part)."
        )
    elif evidence.get("brep_honesty"):
        recommendation = "Run cad.diagnose to resolve incomplete STEP checks before editing."
    elif findings:
        recommendation = (
            "No finding maps to a single editable parameter — address them with a "
            "geometry edit (cad.execute_build123d / cad.replace_part) and re-review."
        )
    elif verdict == "skipped":
        recommendation = "Engineering audit skipped."
    else:
        recommendation = "No issues found by the manufacturability/structural review."

    if interference.get("collision_count"):
        recommendation += " Exact B-Rep interference detected; inspect the reported pairs."
    if evidence.get("brep_honesty"):
        recommendation += " Interference checks incomplete; bounding boxes alone do not justify edits."

    if fidelity_level in ("crude", "basic"):
        fixes = "; ".join(f.get("suggested_fix", "") for f in fidelity_findings if f.get("suggested_fix"))
        recommendation += (
            f" Modeling fidelity is '{fidelity_level}' (score {fidelity.get('score')}/100): the model "
            "is structurally valid but reads as primitive/unfinished. Improve it with a geometry edit "
            f"(cad.execute_build123d / cad.replace_part) — {fixes}"
        )
    elif fidelity_level == "designed":
        recommendation += f" Modeling fidelity is 'designed' (score {fidelity.get('score')}/100)."

    fastener_matches = int(standard_fastener_plan.get("matched_count") or 0)
    if fastener_matches and not inspection:
        recommendation += (
            f" Standard fastener planner matched {fastener_matches} hole feature(s); "
            "review standard_fastener_plan and use the approval-gated cad.insert_fasteners "
            "flow only if hardware insertion is desired."
        )

    result: dict[str, Any] = {
        "status": "ok",
        "project_id": project_id,
        "verdict": verdict,
        "critique_verdict": crit.get("verdict"),
        "summary": {
            "findings_count": len(findings),
            "by_severity": severity_counts,
            "actionable_count": len(actions),
            "floating_parts": floating_parts,
            "broken_symmetry": broken_symmetry,
            "symmetry_advisories": _symmetry_advisories(geometry_report),
            "spatial_issues": spatial_issues,
            **evidence,
            "spatial_summary": spatial_summary,
            "modeling_fidelity": {"level": fidelity_level, "score": fidelity.get("score")},
            "standard_fastener_matches": fastener_matches,
            "standard_fastener_plan_count": standard_fastener_plan.get("plan_count", 0),
        },
        "actions": actions,
        "standard_fastener_plan": (
            standard_fastener_plan
            if detail != "compact"
            else _compact_standard_fastener_plan(standard_fastener_plan)
        ),
        "credibility": crit.get("credibility"),
        "fidelity": fidelity,
        "recommendation": recommendation,
        "message": (
            "Read-only STEP inspection. Report findings without changing the import."
            if inspection else
            "Read-only review — nothing was changed. Apply any fix through the "
            "modeling-plan-approved cad.edit_parameter (parameter targets) or "
            "cad.execute_build123d / cad.replace_part path."
        ),
    }
    if detail != "compact":
        result["findings"] = findings
    return result


def read_cad_source(settings: Any, project_id: str) -> dict[str, Any]:
    """Return the accumulated build123d source plus a structured state summary.

    Read-only. Lets an agent decide replace vs append, see which named parts
    already exist, and avoid re-adding prior logic. Shape:
        {status, project_id, mode, source, named_parts, has_base, revision_id}
    ``has_base`` is True when a source or an imported STEP exists (append is possible).
    """
    from .model_identity import model_snapshot
    from .package_inspection import PackageReadCache
    from .project_io import get_project, resolve_project_path

    empty = {
        "status": "ok",
        "project_id": project_id,
        "mode": "build123d",
        "source": None,
        "named_parts": [],
        "has_base": False,
        "revision_id": None,
    }
    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    pkg = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if pkg is None or not pkg.exists():
        return empty

    source: str | None = None
    named_parts: list[str] = []
    try:
        with PackageReadCache(pkg) as reader:
            source = stored_source(reader)
            revision_id = model_snapshot(reader)[0]["revision_id"] if source else None
            if reader.has_member("graph/feature_graph.json"):
                fg = json.loads(reader.read("graph/feature_graph.json").decode("utf-8"))
                named_parts = _named_parts_from_feature_graph(fg)
    except Exception as exc:
        return {"status": "error", "code": "read_failed", "message": f"{exc}"}

    return {
        "status": "ok",
        "project_id": project_id,
        "mode": "build123d",
        "source": source,
        "named_parts": named_parts or _named_parts_from_package(pkg),
        "has_base": bool(source),
        "revision_id": revision_id,
    }


# ── CAD preview (serve STL from package) ─────────────────────────────────────

def serve_cad_preview(settings: Any, project_id: str) -> tuple[bytes, str]:
    """Extract the best available CAD preview from the .aieng package.

    Returns (content, format) where format is 'glb' or 'stl'.
    GLB is preferred for richer rendering; STL is the fallback.
    """
    from .project_io import get_project, resolve_project_path

    project = get_project(settings, project_id)
    pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))

    if pkg_path is None or not pkg_path.exists():
        raise HTTPException(status_code=404, detail="Package not found")

    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = zf.namelist()
            if "geometry/preview.glb" in names:
                return zf.read("geometry/preview.glb"), "glb"
            if "geometry/preview.stl" in names:
                return zf.read("geometry/preview.stl"), "stl"
            # Restored imports lack an embedded preview. Never render an
            # edited model's original base STEP or reuse outgoing viewer files.
            imported = {"geometry/source.step", "geometry/normalized.step"}.issubset(names)
            generated = "geometry/source.py" in names or "geometry/generated.step" in names
            source = zf.read("geometry/source.step") if imported and not generated else None
        if source:
            from .project_io import convert_stl_to_glb
            from .services.platform_logic import _step_to_stl_via_build123d

            # Use the same GLB frame as the original import.
            with tempfile.TemporaryDirectory() as folder:
                step = Path(folder) / "model.step"
                stl, glb = step.with_suffix(".stl"), step.with_suffix(".glb")
                step.write_bytes(source)
                result = _step_to_stl_via_build123d(step, stl)
                if result["status"] == "ok" and (result.get("glb_path") or convert_stl_to_glb(stl, glb)["ok"]):
                    return glb.read_bytes(), "glb"
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    raise HTTPException(status_code=404, detail="No CAD preview in package — generate a model first")


# ── parametric edit: fast text replacement in source.py ────────────────────────

def _constant_is_shared_in_source(pkg_path: Any, constant_name: str) -> bool:
    """Does this constant dimension more than one NAMED part in the live source?

    The scope-risk gate otherwise trusts the stored feature graph's attachment,
    which can be older than the binder. Best-effort: a package without a
    readable `geometry/source.py` answers False and the gate behaves as before.
    """
    if not constant_name:
        return False
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            source_code = zf.read("geometry/source.py").decode("utf-8")
    except Exception:  # noqa: BLE001 - never fail an edit on this check
        return False
    from .agent_autopilot.parameter_binding import scopes_from_source

    return scopes_from_source(source_code, {constant_name}).get(constant_name) == "global"


def _parameter_scope_risk(
    pkg_path: Path, edited_feature: dict[str, Any], cad_parameter_name: str, *, shared_in_graph: bool,
) -> dict[str, Any] | None:
    feature_type = str(edited_feature.get("type") or "")
    return _parameter_scope_risk_details(
        feature_type, edited_feature.get("name"), cad_parameter_name,
        shared_in_graph=shared_in_graph,
        shared_in_source=feature_type not in ("global_params", "model_params")
        and _constant_is_shared_in_source(pkg_path, cad_parameter_name),
    )


def _parameter_scope_risk_details(
    feature_type: str, feature_name: str | None, cad_parameter_name: str, *, shared_in_source: bool,
    shared_in_graph: bool,
) -> dict[str, Any] | None:
    """Describe the edit gate using either a single edit check or the listing's batch analysis."""
    scope_risk: dict[str, Any] | None = None
    if feature_type == "global_params":
        scope_risk = {
            "scope": "global",
            "reason": "parameter belongs to shared/global dimensions and may affect multiple parts",
            "confirmation_field": "confirmScopeRisk",
        }
    elif feature_type == "model_params":
        scope_risk = {
            "scope": "unscoped",
            "reason": "parameter could not be bound to one named part",
            "confirmation_field": "confirmScopeRisk",
        }
    elif shared_in_source:
        # The two checks above read the STORED feature graph, which can predate
        # the binder that wrote it. Measured on a bracket built before the
        # constant→part fix of 2026-08-11: PLATE_THICKNESS dimensions the plate
        # AND positions the rib, yet the graph still attached it to `rib_main` as
        # a named_part — so this gate saw "local", asked for no confirmation, and
        # editing "the rib's thickness" resized the plate. regression_diff still
        # reported `collateral_change`, but afterwards. Constant→part binding is
        # pure text analysis, so the live answer is available right here.
        scope_risk = {
            "scope": "global",
            "reason": (
                f"{cad_parameter_name} is used by more than one named part in the current "
                f"source, despite being listed under '{feature_name or feature_type}'"
            ),
            "confirmation_field": "confirmScopeRisk",
            "detected_from": "source_usage",
        }
    elif shared_in_graph:
        scope_risk = {
            "scope": "global",
            "reason": f"{cad_parameter_name} is indexed under multiple named parts.",
            "confirmation_field": "confirmScopeRisk",
            "detected_from": "feature_graph",
        }
    return scope_risk


def _compute_parameter_edit_preview(
    settings: Any,
    pkg_path: Path,
    contract: dict[str, Any],
    new_value: Any,
    *,
    timeout: int = 120,
    group_edits: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute the modified source in memory and return diffs/metadata.

    This is the shared core of ``preview_build123d_parameter_edit`` and
    ``edit_build123d_parameter``. It does NOT write to the package, so a failed
    preview leaves the project untouched.
    """
    param_info = contract["parameter"]
    cad_parameter_name = param_info.get("cad_parameter_name") or contract.get("parameter_name", "")
    previous_value = param_info.get("current_value")
    edited_feature = contract.get("feature") or {}

    # Read source.py + the BEFORE topology/feature graph (for regression diff)
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = zf.namelist()
            source_code = zf.read("geometry/source.py").decode("utf-8")
            before_topo: dict[str, Any] = (
                json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
                if "geometry/topology_map.json" in names
                else {}
            )
            before_fg: dict[str, Any] = (
                json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
                if "graph/feature_graph.json" in names
                else {}
            )
    except Exception as exc:
        return {
            "status": "error",
            "code": "read_failed",
            "message": f"Failed to read source.py from package: {exc}",
        }

    # Text replacement: find `CONSTANT_NAME = <expression>` and replace only
    # the RHS. Preserve indentation and inline comments, then parse the full
    # source before executing so syntax failures never corrupt the package.
    edits = group_edits or [{
        "cad_parameter_name": cad_parameter_name,
        "previous_value": previous_value,
        "new_value": new_value,
    }]
    if group_edits:
        # The single-edit replacer rewrites every matching assignment. Do not
        # widen a group approval to another definition or a stale graph value.
        values = _source_parameter_values(source_code)
        assignments = [match.group(2) for line in source_code.splitlines()
                       if (match := _PARAM_ASSIGNMENT_RE.match(line))]
        for edit in edits:
            name = edit["cad_parameter_name"]
            if assignments.count(name) != 1 or name not in values or values[name] != edit["previous_value"]:
                return {"status": "error", "code": "invalid_contract",
                        "message": f"Expected one current source assignment for {name!r}."}

    modified_source = source_code
    for edit in edits:
        name = edit["cad_parameter_name"]
        try:
            rhs_source = _cad_parameter_rhs_source(edit["new_value"])
        except ValueError as exc:
            return {"status": "error", "code": "invalid_parameter_expression",
                    "message": str(exc), **edit}
        modified_source, found = _replace_cad_parameter_assignment(modified_source, name, rhs_source)
        if not found:
            return {
                "status": "error",
                "code": "parameter_not_found_in_source",
                "message": (
                    f"Named constant '{name}' not found in source.py. "
                    f"Ensure the CAD code declares parameters as UPPER_SNAKE_CASE constants "
                    f"(e.g. {name} = {edit['previous_value']})."
                ),
                "previous_value": edit["previous_value"],
            }

    edit_details = {"edits": edits} if group_edits else edits[0]
    try:
        ast.parse(modified_source)
    except SyntaxError as exc:
        return {
            "status": "error",
            "code": "invalid_modified_source",
            "message": f"Parameter edit produced invalid Python syntax: {exc.msg}",
            **edit_details,
        }

    backend = Build123dBackend(settings)
    if not backend.can_generate():
        return {
            "status": "error",
            "code": "build123d_unavailable",
            "message": "build123d is not installed — cannot re-execute CAD code.",
        }

    try:
        cached_result = _execute_build123d_cached(
            settings,
            modified_source,
            mode="replace",
            model_kind=contract.get("model_kind", "auto"),
            timeout=timeout,
            **imported_step_input(pkg_path, modified_source),
        )
    except DesignRuleViolation as exc:
        return {
            "status": "error",
            "code": "design_rule_violation",
            "message": f"Design rule failed: {exc.design_rule_message}",
            "design_rule": {"message": exc.design_rule_message},
            **edit_details,
        }
    except Exception as exc:
        return {
            "status": "error",
            "code": "execution_failed",
            "message": (
                f"Combined parameter edit failed to build: {exc}" if group_edits else
                f"Parameter edit caused build failure — the value {new_value} may be "
                f"geometrically invalid for this feature. Error: {exc}"
            ),
            **edit_details,
        }

    topo = cached_result["topo"]
    feature_graph = cached_result["feature_graph"]
    geometry_report_full = cached_result["geometry_report"]

    before_names = set(_solids_by_name(before_topo))
    if edited_feature.get("type") == "global_params":
        expected_parts: set[str] | None = None
    elif edited_feature.get("name") in before_names:
        expected_parts = {edited_feature["name"]}
    else:
        expected_parts = None
    regression_diff = _diff_topology(before_topo, topo, expected_parts=expected_parts, parameter_edit=True)
    critique_diff = judge_edit(pkg_path, before_topo, before_fg, topo, feature_graph, cached_result["stl_bytes"])

    referenced_face_ids = (
        _feature_reference_ids(edited_feature, "face")
        if isinstance(edited_feature, dict) else None
    )
    referenced_edge_ids = (
        _feature_reference_ids(edited_feature, "edge")
        if isinstance(edited_feature, dict) else None
    )
    geometry_verification = _geometry_verification(
        before_topo,
        topo,
        step_bytes=cached_result["step_bytes"],
        stl_bytes=cached_result["stl_bytes"],
        glb_bytes=cached_result["glb_bytes"],
        referenced_face_ids=referenced_face_ids,
        referenced_edge_ids=referenced_edge_ids,
    )
    # The same summary, on the ids the write will persist (see
    # `_with_persisted_face_ids`), so preview and receipt cannot disagree.
    topology_change = geometry_verification["topology_change"]

    return {
        "status": "ok",
        **edit_details,
        "modified_source": modified_source,
        "cached_result": cached_result,
        "before_topo": before_topo,
        "before_fg": before_fg,
        "topology": topo,
        "feature_graph": feature_graph,
        "geometry_report_full": geometry_report_full,
        "regression_diff": regression_diff,
        "topology_change": topology_change,
        "critique_diff": critique_diff,
        "geometry_verification": geometry_verification,
        "before_volume_mm3": _total_solid_volume(before_topo),
        "after_volume_mm3": _total_solid_volume(topo),
    }


def preview_build123d_parameter_edit(
    settings: Any,
    project_id: str,
    feature_id: str,
    parameter_name: str,
    new_value: Any,
    timeout: int = 120,
) -> dict[str, Any]:
    """Preview a parametric edit without writing to the package.

    Returns the geometry/topology diffs and volume estimates that a user should
    review before approving the edit. The package is not modified, so rejected
    previews leave no side effects.
    """
    from .project_io import (
        _validate_cad_parameter_edit_contract,
        get_project,
        resolve_project_path,
    )

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if pkg_path is None or not pkg_path.exists():
        return {
            "status": "error",
            "code": "package_not_found",
            "message": ".aieng package not found — generate a model first",
        }

    try:
        contract = _validate_cad_parameter_edit_contract(
            pkg_path, feature_id, parameter_name, new_value
        )
    except ValueError as exc:
        return {"status": "error", "code": "invalid_contract", "message": str(exc)}
    # The caller may have named the part label and constant; continue with the
    # graph's own ids so responses, proposals and the audit log stay canonical.
    feature_id = str(contract["feature"].get("id") or feature_id)
    parameter_name = str(contract["parameter"].get("name") or parameter_name)

    preview = _compute_parameter_edit_preview(
        settings, pkg_path, contract, new_value, timeout=timeout
    )
    if preview.get("status") != "ok":
        return preview

    return {
        "status": "ok",
        "feature_id": feature_id,
        "parameter_name": parameter_name,
        "cad_parameter_name": preview["cad_parameter_name"],
        "previous_value": preview["previous_value"],
        "new_value": preview["new_value"],
        "topology_changed": preview["topology_change"]["topology_changed"],
        "topology_change": preview["topology_change"],
        "regression_diff": preview["regression_diff"],
        "critique_diff": preview["critique_diff"],
        "geometry_verification": preview["geometry_verification"],
        "before_volume_mm3": preview["before_volume_mm3"],
        "after_volume_mm3": preview["after_volume_mm3"],
        "geometry_report": _geometry_report_for_response(
            preview["geometry_report_full"], "full"
        ),
        "geometry_report_summary": _geometry_report_summary(preview["geometry_report_full"]),
    }


def edit_build123d_parameter(
    settings: Any,
    project_id: str,
    feature_id: str,
    parameter_name: str,
    new_value: Any,
    timeout: int = 120,
    response_detail: str = "full",
    thumbnail: bool | None = None,
    confirm_scope_risk: bool = False,
    proposal_id: str | None = None,
    expected_revision_id: str | None = None,
) -> dict[str, Any]:
    """Apply a parametric edit by replacing a named constant in source.py.

    Workflow:
        1. Validate the edit contract against graph/feature_graph.json.
        2. Read geometry/source.py from the .aieng package.
        3. Locate the UPPER_SNAKE_CASE constant and replace its value.
        4. Re-execute build123d with the modified source.
        5. Record a pre-edit package snapshot (restore point).
        6. Write new geometry/topology/feature_graph back into the package.
        7. Mark downstream CAE evidence stale and append an audit entry.
        8. Return a thumbnail so the caller can visually verify the change.

    This is deterministic and fast (sub-second to a few seconds) because it
    bypasses the LLM entirely — only a text substitution + rebuild.
    """
    return _apply_parameter_edits(
        settings, project_id, feature_id, [(parameter_name, new_value)],
        timeout, response_detail, thumbnail, confirm_scope_risk, proposal_id=proposal_id,
        expected_revision_id=expected_revision_id,
    )


def edit_build123d_parameters(
    settings: Any, project_id: str, feature_id: str, edits: list[dict[str, Any]],
    expected_revision_id: str, *, confirm_scope_risk: bool = False, timeout: int = 120,
    response_detail: str = "full", thumbnail: bool | None = None,
) -> dict[str, Any]:
    """Apply one approved group of numeric edits to one feature at a given revision."""
    if not (
        isinstance(project_id, str) and project_id.strip()
        and isinstance(feature_id, str) and feature_id.strip()
        and isinstance(expected_revision_id, str) and re.fullmatch(r"0|[1-9][0-9]*", expected_revision_id)
        and isinstance(confirm_scope_risk, bool)
        and isinstance(edits, list) and len(edits) >= 2
    ):
        return {"status": "error", "code": "invalid_request",
                "message": "Provide project_id, featureId, decimal expected_revision_id, two or more edits and optional boolean confirmScopeRisk."}
    targets = []
    for edit in edits:
        if not (
            isinstance(edit, dict) and set(edit) == {"parameterName", "newValue"}
            and isinstance(edit["parameterName"], str) and edit["parameterName"].strip()
            and type(edit["newValue"]) in (int, float)
            and -math.inf < edit["newValue"] < math.inf
        ):
            return {"status": "error", "code": "invalid_request",
                    "message": "Each edit requires only parameterName and a finite numeric newValue."}
        targets.append((edit["parameterName"], edit["newValue"]))
    return _apply_parameter_edits(
        settings, project_id, feature_id, targets, timeout, response_detail, thumbnail,
        confirm_scope_risk, expected_revision_id=expected_revision_id,
    )


def _parameter_edit_stamp(settings: Any, project_id: str, pkg_path: Path) -> tuple[int, int, str] | None:
    """Detect package replacement during parameter preview or application."""
    from .model_identity import model_identity
    from .project_io import get_project, resolve_project_path

    try:
        project = get_project(settings, project_id)
        if resolve_project_path(settings, project_id, project.get("aieng_file")) != pkg_path:
            return None
        stat = pkg_path.stat()
        return stat.st_ino, stat.st_mtime_ns, model_identity(pkg_path)["revision_id"]
    except (OSError, ValueError, zipfile.BadZipFile):
        return None


def _apply_parameter_edits(
    settings: Any, project_id: str, feature_id: str, targets: list[tuple[str, Any]],
    timeout: int, response_detail: str, thumbnail: bool | None, confirm_scope_risk: bool,
    *, proposal_id: str | None = None, expected_revision_id: str | None = None,
) -> dict[str, Any]:
    from .project_io import (
        _validate_cad_parameter_edit_contract,
        get_project,
        resolve_project_path,
    )
    from .snapshots import _cad_digest, history_flags, record_snapshot

    response_detail = _normalize_response_detail(response_detail)

    # 1. Load project & package
    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}

    pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if pkg_path is None or not pkg_path.exists():
        return {
            "status": "error",
            "code": "package_not_found",
            "message": ".aieng package not found — generate a model first",
        }

    grouped = len(targets) > 1
    guarded = expected_revision_id is not None
    starting_package = pkg_path.stat() if guarded or proposal_id else None

    def stale() -> bool:
        return _parameter_edit_stamp(settings, project_id, pkg_path) != (
            starting_package.st_ino, starting_package.st_mtime_ns, expected_revision_id,
        )

    stale_error = {"status": "error", "code": "stale_revision",
                   "message": ("Cannot verify the CAD revision. Create a fresh preview before applying."
                               if proposal_id else "Cannot verify the starting CAD revision. Reread cad.get_source and reconsider the edit.")}
    if guarded and stale():
        return stale_error

    # Resolve all aliases, bounds and live-source risk against the starting package.
    changes = []
    seen = set()
    for name, value in targets:
        try:
            resolved = _validate_cad_parameter_edit_contract(pkg_path, feature_id, name, value)
        except ValueError as exc:
            return {"status": "error", "code": "invalid_contract", "message": str(exc)}
        feature = resolved["feature"]
        parameter = resolved["parameter"]
        constant = resolved["cad_parameter_name"]
        risk = _parameter_scope_risk(pkg_path, feature, constant, shared_in_graph=resolved["shared_in_graph"])
        if constant in seen:
            return {"status": "error", "code": "duplicate_parameter",
                    "message": f"Multiple edits target {constant!r}."}
        seen.add(constant)
        if not changes:
            contract = resolved
            scope_risk = risk
        if grouped and (
            feature_id not in (feature.get("id"), feature.get("name"))
            or feature.get("id") != contract["feature"].get("id")
            or (risk or {}).get("scope") != (scope_risk or {}).get("scope")
        ):
            return {"status": "error", "code": "scope_mismatch",
                    "message": "All edits must target the specified feature and share one scope."}
        changes.append({
            "parameter_name": str(parameter.get("name") or name),
            "cad_parameter_name": constant,
            "previous_value": parameter.get("current_value"),
            "new_value": value,
        })

    feature_id = str(contract["feature"].get("id") or feature_id)
    parameter_name = changes[0]["parameter_name"]
    cad_parameter_name = changes[0]["cad_parameter_name"]
    previous_value = changes[0]["previous_value"]
    new_value = changes[0]["new_value"]

    if proposal_id:
        from . import parametric_edit_proposal as _pep

        proposal = _pep.load_parametric_edit_proposal(settings, project_id, proposal_id)
        if proposal is None:
            return {
                "status": "error",
                "code": "proposal_not_found",
                "message": f"Parametric edit proposal {proposal_id!r} was not found.",
                "proposal_id": proposal_id,
            }
        proposal_target = proposal.get("target") if isinstance(proposal, dict) else {}
        proposal_change = proposal.get("change") if isinstance(proposal, dict) else {}
        proposed_feature = str((proposal_target or {}).get("feature_id") or "")
        proposed_parameter = str((proposal_target or {}).get("parameter_name") or "")
        proposed_cad_parameter = str((proposal_target or {}).get("cad_parameter_name") or "")
        proposed_old_value = (proposal_change or {}).get("old_value")
        proposed_new_value = (proposal_change or {}).get("new_value")
        target_matches = (
            proposed_feature == feature_id
            and proposed_parameter == parameter_name
            and (not proposed_cad_parameter or proposed_cad_parameter == cad_parameter_name)
        )
        if not target_matches or not _cad_parameter_values_equal(proposed_new_value, new_value):
            return {
                "status": "error",
                "code": "proposal_target_mismatch",
                "message": (
                    "The proposal no longer matches the requested feature, parameter, "
                    "or value; create a fresh proposal before applying."
                ),
                "proposal_id": proposal_id,
                "proposal_target": proposal_target,
                "requested": {
                    "feature_id": feature_id,
                    "parameter_name": parameter_name,
                    "cad_parameter_name": cad_parameter_name,
                    "new_value": new_value,
                },
            }
        if not _cad_parameter_values_equal(proposed_old_value, previous_value):
            return {
                "status": "error",
                "code": "stale_parametric_edit_proposal",
                "message": (
                    "The CAD parameter value has changed since this proposal was created; "
                    "create a fresh proposal against the current model before applying."
                ),
                "proposal_id": proposal_id,
                "cad_parameter_name": cad_parameter_name,
                "proposal_old_value": proposed_old_value,
                "current_value": previous_value,
                "new_value": new_value,
            }

        # Older proposals only recorded values. Check those first to retain
        # the specific stale-value diagnosis, then guard both build and save.
        if "revision_id" in proposal:
            if guarded and expected_revision_id != proposal["revision_id"]:
                return stale_error
            expected_revision_id = proposal["revision_id"]
            guarded = True
            if stale():
                return stale_error

    if scope_risk and confirm_scope_risk is not True:
        return {
            "status": "error",
            "code": "scope_risk_confirmation_required",
            "message": (
                f"Editing {cad_parameter_name!r} is a {scope_risk['scope']} parameter edit; "
                "set confirmScopeRisk=true only after the approved modeling plan explicitly "
                "accepts that the edit may affect multiple or unscoped geometry."
            ),
            "previous_value": previous_value,
            "new_value": new_value,
            "cad_parameter_name": cad_parameter_name,
            "scope_risk": scope_risk,
            "proposal_id": proposal_id,
        }

    _expect_assembly_feedback(project)
    # 3. Preview / build the modified geometry in memory (package not touched)
    preview = _compute_parameter_edit_preview(
        settings, pkg_path, contract, new_value, timeout=timeout, group_edits=changes if grouped else None
    )
    if preview.get("status") != "ok":
        # Preserve prior package state on failure.
        return {**preview, "proposal_id": proposal_id}

    cached_result = preview["cached_result"]
    step_bytes = cached_result["step_bytes"]
    stl_bytes = cached_result["stl_bytes"]
    glb_bytes = cached_result["glb_bytes"]
    topo = preview["topology"]
    feature_graph = preview["feature_graph"]
    geometry_report_full = preview["geometry_report_full"]
    mesh_meta = cached_result.get("mesh_meta")
    regression_diff = preview["regression_diff"]
    topology_change = preview["topology_change"]
    critique_diff = preview["critique_diff"]
    geometry_verification = preview["geometry_verification"]
    modified_source = preview["modified_source"]

    with FileLock(str(pkg_path) + ".lock", timeout=30):
        if guarded and stale():
            return stale_error
        if grouped:
            # A copied package alone is not enough: native undo must be able
            # to read the pre-edit CAD, including the STEP and preview.
            try:
                _cad_digest(pkg_path)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile):
                return {"status": "error", "code": "snapshot_failed",
                        "message": "Current CAD is not recoverable by native undo."}
        # 4. Record a pre-edit snapshot (restore point) before mutating the package.
        snapshot_record = record_snapshot(settings, project_id, "cad.edit_parameter")

        if grouped and not (snapshot_record and snapshot_record.get("snapshot_id")):
            return {"status": "error", "code": "snapshot_failed", "message": "Cannot save recovery point."}

        # 5. Write artifacts back into the package atomically
        previous, handoff_warnings = _write_cad_artifacts(
            aieng_root=settings.aieng_root,
            edit_tool="cad.edit_parameter",
            pkg_path=pkg_path,
            step_bytes=step_bytes,
            stl_bytes=stl_bytes or b"",
            topology_map=topo,
            feature_graph=feature_graph,
            generated_code=modified_source,
            glb_bytes=glb_bytes,
        )
        edit_diff = _write_last_edit_diff(
            pkg_path, tool="cad.edit_parameter", previous=previous, topology=topo,
            regression_diff=regression_diff, critique_diff=critique_diff,
            geometry_verification=geometry_verification,
        )
        for change in changes:
            _append_parametric_edit_audit_log(
                pkg_path, project_id=project_id, feature_id=feature_id, **change,
                proposal_id=proposal_id,
                snapshot_id=snapshot_record.get("snapshot_id") if snapshot_record else None,
            )
        record_undo(settings, project_id, snapshot_record)
        if grouped:
            can_undo = history_flags(settings, project_id)["can_undo"]

    # 6. Mark project as updated
    try:
        from .main import save_project as _save_project, now_iso as _now_iso
        project["status"] = "viewer_ready_glb" if glb_bytes else "viewer_ready_stl"
        project["updated_at"] = _now_iso()
        _save_project(settings, project)
    except Exception:
        pass
    _publish_preview_to_viewer(settings, project_id, project, glb_bytes, stl_bytes)

    assembly_feedback = _start_assembly_feedback(settings, project_id, topo, step_bytes)
    # 7. Render thumbnail so the caller can verify visually
    thumb = None
    if _should_render_thumbnail(thumbnail, response_detail):
        face_colors = _build_face_colors_from_mesh_meta(mesh_meta)
        ref_bytes = None
        try:
            with zipfile.ZipFile(pkg_path, "r") as zf:
                if "geometry/reference.png" in zf.namelist():
                    ref_bytes = zf.read("geometry/reference.png")
        except Exception:
            pass
        thumb = render_mesh_thumbnail(
            stl_bytes or b"",
            face_colors=face_colors,
            reference_image_bytes=ref_bytes,
        )

    result = {
        "status": "ok",
        "schema_version": "0.1",
        "project_id": project_id,
        "proposal_id": proposal_id,
        "snapshot_id": snapshot_record.get("snapshot_id") if snapshot_record else None,
        "response_detail": response_detail,
        "feature_id": feature_id,
        **({"edits": changes} if grouped else changes[0]),
        "topology_summary": {
            "face_count": sum(
                1 for e in topo.get("entities", []) if e.get("type") == "face"
            ),
            "feature_count": len(feature_graph.get("features", [])),
            "bounding_box": _union_solid_bbox(topo),
        },
        **_feature_graph_field(feature_graph, response_detail),
        "geometry_report": _geometry_report_for_response(geometry_report_full, response_detail),
        "geometry_report_summary": _geometry_report_summary(geometry_report_full),
        "modeling_fidelity": _fidelity_brief(topo, feature_graph),
        "editable_parameters": _editable_parameters_brief(feature_graph),
        "topology_changed": topology_change["topology_changed"],
        "topology_change": topology_change,
        **assembly_feedback(),
        "geometry_verification": geometry_verification,
        "scope_risk": scope_risk,
        "confirm_scope_risk": confirm_scope_risk,
        "last_edit_diff": edit_diff,
        **({"warnings": handoff_warnings} if handoff_warnings else {}),
        "regression_diff": regression_diff,
        "critique_diff": critique_diff,
        "written_artifacts": [
            "geometry/generated.step",
            "geometry/preview.stl",
            "geometry/topology_map.json",
            "graph/feature_graph.json",
            "geometry/source.py",
        ] + (["geometry/preview.glb"] if glb_bytes else []),
        "preview_url": f"/api/projects/{project_id}/cad-preview",
        "preview_format": "glb" if glb_bytes else "stl",
        "thumbnail_png_base64": thumb,
    }
    if grouped:
        result["revision_id"] = str(previous[1] + 1)
        result["can_undo"] = can_undo
        result["affected_parts_basis"] = (
            "Named parts detected as changed, added or removed by regression_diff; "
            "changes below its tolerances or outside its measured geometry may be missed."
        )
        result["affected_parts"] = sorted(
            {row["part"] for row in regression_diff["changed"]}
            | set(regression_diff["added"]) | set(regression_diff["removed"])
        )
    if not thumb:
        result.pop("thumbnail_png_base64", None)
    # An edit whose value a helper clamped reads as `identical` in the diff;
    # this says why.
    _add_build_notes(result, mesh_meta)
    return _drop_edit_repeats(result)


def _cad_parameter_values_equal(left: Any, right: Any) -> bool:
    """Compare proposal/edit values without false negatives from int/float shape."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9)
    return left == right


def _total_solid_volume(topo: dict[str, Any]) -> float | None:
    """Sum volume of all solid entities in a topology map, if available."""
    total = 0.0
    has_any = False
    if not isinstance(topo, dict):
        return None
    for entity in topo.get("entities", []):
        if isinstance(entity, dict) and entity.get("type") == "solid":
            vol = entity.get("volume")
            if isinstance(vol, (int, float)) and vol is not None:
                total += float(vol)
                has_any = True
    return total if has_any else None


def _append_parametric_edit_audit_log(
    pkg_path: Path,
    *,
    project_id: str,
    feature_id: str,
    parameter_name: str,
    cad_parameter_name: str,
    previous_value: Any,
    new_value: Any,
    proposal_id: str | None,
    snapshot_id: str | None,
) -> None:
    """Append a reversible-change audit entry to the package audit log."""
    _AUDIT_LOG_MEMBER = "audit_log.jsonl"
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            members = [
                (info, read_raw(zf, info))
                for info in zf.infolist()
                if info.filename != _AUDIT_LOG_MEMBER
            ]
            existing_log = (
                zf.read(_AUDIT_LOG_MEMBER).decode("utf-8")
                if _AUDIT_LOG_MEMBER in zf.namelist()
                else ""
            )
    except Exception:
        return

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tool": "cad.edit_parameter",
        "project_id": project_id,
        "feature_id": feature_id,
        "parameter_name": parameter_name,
        "cad_parameter_name": cad_parameter_name,
        "previous_value": previous_value,
        "new_value": new_value,
        "proposal_id": proposal_id,
        "snapshot_id": snapshot_id,
        "action": "accepted_parametric_edit",
    }
    new_log = existing_log + json.dumps(entry) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".aieng", dir=pkg_path.parent) as tmp:
            tmp_path = Path(tmp.name)
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as out_zf:
            seen: set[str] = set()
            for info, data in members:
                if info.filename in seen:
                    continue
                seen.add(info.filename)
                write_raw(out_zf, info, data)
            out_zf.writestr(_AUDIT_LOG_MEMBER, new_log)
        replace_file(tmp_path, pkg_path)
    except Exception as exc:
        LOGGER.warning("Failed to append parametric edit audit log: %s", exc)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()


# ── part-level edits: remove / replace a named part (F2) ──────────────────────
# append-mode can only ADD geometry; to refine a character/product the agent
# also needs to drop or swap a single part by label without resubmitting the
# whole script. Both operations transform source.py so it stays self-consistent
# (the stored script still rebuilds the current model), then re-execute + diff.

# Snippet appended after the prior source to drop the named child(ren). Robust to
# a single-body result (no children) — it treats the whole result as one part.
_REMOVE_PART_SNIPPET = """

# --- aieng remove_part: drop '{label}' ---
_aieng_prev = result.part if hasattr(result, 'part') else result
_aieng_children = list(getattr(_aieng_prev, 'children', None) or [])
if not _aieng_children:
    _aieng_children = [_aieng_prev]
_aieng_kept = [c for c in _aieng_children if (getattr(c, 'label', '') or '') != '{label}']
result = Compound(children=_aieng_kept)
"""

# Snippet that drops the old child(ren) then appends the caller's replacement
# code (which must reassign `result` to the new part and set its `.label`).
_REPLACE_PART_HEAD = """

# --- aieng replace_part: swap '{label}' ---
_aieng_prev = result.part if hasattr(result, 'part') else result
_aieng_children = list(getattr(_aieng_prev, 'children', None) or [])
if not _aieng_children:
    _aieng_children = [_aieng_prev]
_aieng_kept = [c for c in _aieng_children if (getattr(c, 'label', '') or '') != '{label}']
previous_result = _aieng_prev
# --- replacement code (reassigns `result` to the new part) ---
"""

_REPLACE_PART_TAIL = """
# --- aieng replace_part: recombine ---
_aieng_repl = result.part if hasattr(result, 'part') else result
result = Compound(children=_aieng_kept + [_aieng_repl])
"""


def _rebuild_after_part_edit(
    settings: Any,
    project_id: str,
    project: dict[str, Any],
    pkg_path: Path,
    new_source: str,
    before_topo: dict[str, Any],
    *,
    action: str,
    label: str,
    expected_parts: set[str] | None,
    ref_bytes: bytes | None,
    timeout: int,
    response_detail: str = "full",
    thumbnail: bool | None = None,
) -> dict[str, Any]:
    """Execute ``new_source``, write artifacts, and assemble the response with a
    regression diff. Shared by remove_part / replace_part."""
    # Preserve the original model_kind so cache key + heuristics stay consistent.
    model_kind = "auto"
    before_fg: dict[str, Any] = {}
    with zipfile.ZipFile(pkg_path, "r") as zf:
        if "graph/feature_graph.json" in zf.namelist():
            before_fg = json.loads(zf.read("graph/feature_graph.json").decode("utf-8"))
            model_kind = before_fg.get("model_kind", "auto")

    _expect_assembly_feedback(project)
    try:
        cached_result = _execute_build123d_cached(
            settings,
            new_source,
            mode="replace",
            model_kind=model_kind,
            timeout=timeout,
            **imported_step_input(pkg_path, new_source),
        )
    except DesignRuleViolation as exc:
        return {
            "status": "error",
            "code": "design_rule_violation",
            "message": f"Design rule failed: {exc.design_rule_message}",
            "design_rule": {"message": exc.design_rule_message},
            "label": label,
        }
    except Exception as exc:
        return {
            "status": "error",
            "code": "execution_failed",
            "message": f"{action} for '{label}' failed to rebuild: {exc}",
            "label": label,
        }

    step_bytes = cached_result["step_bytes"]
    stl_bytes = cached_result["stl_bytes"]
    glb_bytes = cached_result["glb_bytes"]
    topo = cached_result["topo"]
    feature_graph = cached_result["feature_graph"]
    regression_diff = _diff_topology(before_topo, topo, expected_parts=expected_parts)
    critique_diff = judge_edit(pkg_path, before_topo, before_fg, topo, feature_graph, stl_bytes)
    geometry_verification = _geometry_verification(
        before_topo,
        topo,
        step_bytes=step_bytes,
        stl_bytes=stl_bytes,
        glb_bytes=glb_bytes,
    )

    with FileLock(str(pkg_path) + ".lock", timeout=30):
        snapshot_record = before_edit(settings, project_id, f"cad.{action}")
        previous, handoff_warnings = _write_cad_artifacts(
            aieng_root=settings.aieng_root,
            edit_tool=f"cad.{action}",
            pkg_path=pkg_path,
            step_bytes=step_bytes,
            stl_bytes=stl_bytes or b"",
            topology_map=topo,
            feature_graph=feature_graph,
            generated_code=new_source,
            glb_bytes=glb_bytes,
        )
        edit_diff = _write_last_edit_diff(
            pkg_path, tool=f"cad.{action}", previous=previous, topology=topo,
            regression_diff=regression_diff, critique_diff=critique_diff,
            geometry_verification=geometry_verification,
        )
        record_undo(settings, project_id, snapshot_record)

    try:
        from .main import save_project as _save_project, now_iso as _now_iso
        project["status"] = "viewer_ready_glb" if glb_bytes else "viewer_ready_stl"
        project["updated_at"] = _now_iso()
        _save_project(settings, project)
    except Exception:
        pass
    _publish_preview_to_viewer(settings, project_id, project, glb_bytes, stl_bytes)

    response_detail = _normalize_response_detail(response_detail)
    # mesh_meta is returned explicitly by _execute_build123d_cached.
    mesh_meta = cached_result.get("mesh_meta")
    assembly_feedback = _start_assembly_feedback(settings, project_id, topo, step_bytes)
    thumb = None
    if _should_render_thumbnail(thumbnail, response_detail):
        thumb = render_mesh_thumbnail(
            stl_bytes or b"",
            face_colors=_build_face_colors_from_mesh_meta(mesh_meta),
            reference_image_bytes=ref_bytes,
        )
    solid = next((e for e in topo.get("entities", []) if e.get("type") == "solid"), None)
    named_parts = _named_parts_from_feature_graph(feature_graph)
    # geometry_report_full already computed by _execute_build123d_cached.
    geometry_report_full = cached_result.get("geometry_report") or _compute_geometry_report(topo)

    result = {
        "status": "ok",
        "schema_version": "0.1",
        "project_id": project_id,
        "response_detail": response_detail,
        **assembly_feedback(),
        "action": action,
        "label": label,
        "named_parts": named_parts,
        "topology_summary": {
            "face_count": sum(1 for e in topo.get("entities", []) if e.get("type") == "face"),
            "feature_count": len(feature_graph.get("features", [])),
            "bounding_box": _union_solid_bbox(topo),
        },
        **_feature_graph_field(feature_graph, response_detail),
        "geometry_report": _geometry_report_for_response(geometry_report_full, response_detail),
        "geometry_report_summary": _geometry_report_summary(geometry_report_full),
        "modeling_fidelity": _fidelity_brief(topo, feature_graph),
        "editable_parameters": _editable_parameters_brief(feature_graph),
        "geometry_verification": geometry_verification,
        "last_edit_diff": edit_diff,
        **({"warnings": handoff_warnings} if handoff_warnings else {}),
        "regression_diff": regression_diff,
        "critique_diff": critique_diff,
        "written_artifacts": [
            "geometry/generated.step",
            "geometry/preview.stl",
            "geometry/topology_map.json",
            "graph/feature_graph.json",
            "geometry/source.py",
        ] + (["geometry/preview.glb"] if glb_bytes else []),
        "preview_url": f"/api/projects/{project_id}/cad-preview",
        "preview_format": "glb" if glb_bytes else "stl",
        "thumbnail_png_base64": thumb,
    }
    if not thumb:
        result.pop("thumbnail_png_base64", None)
    _add_build_notes(result, mesh_meta)
    return _drop_edit_repeats(result)


def _read_source_and_state(
    settings: Any, project_id: str,
) -> tuple[dict[str, Any], Path, str, dict[str, Any], bytes | None] | dict[str, Any]:
    """Resolve project + package and read source.py / topology / reference image.
    Returns (project, pkg_path, source, before_topo, ref_bytes) or an error dict."""
    from .project_io import get_project, resolve_project_path

    try:
        project = get_project(settings, project_id)
    except Exception as exc:
        return {"status": "error", "code": "project_not_found", "message": f"{exc}"}
    pkg_path = resolve_project_path(settings, project_id, project.get("aieng_file"))
    if pkg_path is None or not pkg_path.exists():
        return {"status": "error", "code": "package_not_found", "message": ".aieng package not found — build a model first"}
    try:
        with zipfile.ZipFile(pkg_path, "r") as zf:
            names = zf.namelist()
            source = stored_source(zf)
            if source is None:
                return {"status": "error", "code": "no_source", "message": "No geometry/source.py — generate a model first"}
            ref_bytes = zf.read("geometry/reference.png") if "geometry/reference.png" in names else None
            before_topo = (
                json.loads(zf.read("geometry/topology_map.json").decode("utf-8"))
                if "geometry/topology_map.json" in names else {}
            )
    except Exception as exc:
        return {"status": "error", "code": "read_failed", "message": f"{exc}"}
    return project, pkg_path, source, before_topo, ref_bytes


def remove_build123d_part(
    settings: Any,
    project_id: str,
    label: str,
    timeout: int = 120,
    response_detail: str = "full",
    thumbnail: bool | None = None,
) -> dict[str, Any]:
    """Remove a named part from the model by its build123d ``.label``.

    Appends a filter step to source.py (keeping the script self-consistent) and
    re-executes. The regression diff lists the dropped part under ``removed``.
    """
    label = str(label or "").strip()
    if not label:
        return {"status": "error", "code": "missing_label", "message": "label is required"}

    state = _read_source_and_state(settings, project_id)
    if isinstance(state, dict):
        return state
    project, pkg_path, source, before_topo, ref_bytes = state

    if label not in _solids_by_name(before_topo):
        return {
            "status": "error",
            "code": "part_not_found",
            "message": f"No named part '{label}' in the current model.",
            "available_parts": sorted(_solids_by_name(before_topo)),
        }

    new_source = source + _REMOVE_PART_SNIPPET.format(label=label)
    return _rebuild_after_part_edit(
        settings, project_id, project, pkg_path, new_source, before_topo,
        action="remove_part", label=label, expected_parts={label},
        ref_bytes=ref_bytes, timeout=timeout,
        response_detail=response_detail,
        thumbnail=thumbnail,
    )


_MOVE_PART = """

# --- aieng replace_part: move in world coordinates ---
_aieng_root = result.part if hasattr(result, 'part') else result
_aieng_children = list(_aieng_root.children)
if _aieng_children and _aieng_root.location != Location():
    raise ValueError("Cannot move a child of a transformed compound")
_aieng_matches = [p for p in (_aieng_children or [_aieng_root]) if p.label == {label!r}]
if len(_aieng_matches) == 1 and _aieng_children and _aieng_matches[0].children and len(_aieng_matches[0].solids()) == 1:
    # An import can wrap one solid in a compound that carries the name.
    _aieng_wrapper = _aieng_matches[0]
    _aieng_solid = _aieng_wrapper.solids()[0]
    _aieng_solid.label, _aieng_solid.color = _aieng_wrapper.label, _aieng_wrapper.color
    _aieng_children = [_aieng_solid if p is _aieng_wrapper else p for p in _aieng_children]
    _aieng_matches = [_aieng_solid]
if len(_aieng_matches) != 1 or _aieng_matches[0].children:
    raise ValueError("Placement requires one top-level leaf part with the requested label")
_aieng_target = _aieng_matches[0]
_aieng_target.location = {transform} * _aieng_target.location
if _aieng_children:
    # Refresh the compound's wrapped geometry after changing the child placement.
    _aieng_root.children = _aieng_children
result = _aieng_root
"""


def _finite_number(value: Any) -> bool:
    return type(value) in (int, float) and abs(value) <= sys.float_info.max


def _finite_xyz(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 3 and all(map(_finite_number, value))


def replace_build123d_part(
    settings: Any,
    project_id: str,
    label: str,
    code: str | None = None,
    timeout: int = 120,
    response_detail: str = "full",
    thumbnail: bool | None = None,
    *,
    translation_mm: list[float] | None = None,
    rotation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Translate or rotate a named part in world coordinates, or replace it with code.

    The replacement ``code`` must reassign ``result`` to the new part and set its
    ``.label`` (normally back to the same name). The old part is dropped and the
    new one combined in; everything else is preserved. The regression diff should
    show ``clean`` (only ``label`` changed) when the swap is well-scoped.
    """
    label = str(label or "").strip()
    if not label:
        return {"status": "error", "code": "missing_label", "message": "label is required"}
    if rotation is not None:
        if (code is not None or translation_mm is not None or not isinstance(rotation, dict)
                or rotation.keys() != {"pivot_mm", "axis", "angle_deg"}
                or not _finite_xyz(rotation["pivot_mm"]) or not _finite_xyz(rotation["axis"])
                or not any(rotation["axis"]) or not _finite_number(rotation["angle_deg"])):
            return {"status": "error", "code": "invalid_rotation",
                    "message": "Supply rotation alone with finite XYZ pivot_mm, nonzero XYZ axis and finite angle_deg."}
        pivot = tuple(map(float, rotation["pivot_mm"]))
        # Scale before build123d normalizes the direction to avoid overflow/underflow.
        scale = max(map(abs, rotation["axis"]))
        axis = tuple(v / scale for v in rotation["axis"])
        angle = float(rotation["angle_deg"])
        transform = (f"Location({pivot}) * Location((0, 0, 0), {axis}, {angle})"
                     f" * Location({tuple(-v for v in pivot)})")
        edit = _MOVE_PART.format(label=label, transform=transform)
    elif translation_mm is not None:
        if code is not None or not _finite_xyz(translation_mm):
            return {"status": "error", "code": "invalid_translation",
                    "message": "Supply three finite numbers in translation_mm and omit code."}
        edit = _MOVE_PART.format(label=label, transform=f"Location({tuple(map(float, translation_mm))})")
    elif not (code := _coerce_code(str(code or ""))):
        return {"status": "error", "code": "missing_code", "message": "Supply code, translation_mm or rotation."}
    elif not re.search(r"\bresult\s*=", code):
        return {
            "status": "error",
            "code": "contract_violation",
            "message": "Replacement code must assign the new part to `result` (and set result.label).",
        }
    elif _EXPORT_CALL_RE.search(code):
        return {"status": "error", "code": "contract_violation", "message": "Replacement code must not include export calls."}
    else:
        edit = _REPLACE_PART_HEAD.format(label=label) + code + _REPLACE_PART_TAIL

    state = _read_source_and_state(settings, project_id)
    if isinstance(state, dict):
        return state
    project, pkg_path, source, before_topo, ref_bytes = state

    if label not in _solids_by_name(before_topo):
        return {
            "status": "error",
            "code": "part_not_found",
            "message": f"No named part '{label}' in the current model.",
            "available_parts": sorted(_solids_by_name(before_topo)),
        }

    if translation_mm is not None or rotation is not None:
        matches = [e for e in before_topo.get("entities", [])
                   if e.get("type") == "solid" and e.get("name") == label]
        if len(matches) != 1 or matches[0].get("assembly"):
            return {"status": "error", "code": "invalid_rotation" if rotation is not None else "invalid_translation",
                    "message": "Placement requires a unique named part, not an assembly."}
    new_source = source + edit
    # Both the old and new part carry `label`, so the diff's expected set is {label}.
    return _rebuild_after_part_edit(
        settings, project_id, project, pkg_path, new_source, before_topo,
        action="replace_part", label=label, expected_parts={label},
        ref_bytes=ref_bytes, timeout=timeout,
        response_detail=response_detail,
        thumbnail=thumbnail,
    )


def _write_cached_artifacts_to_package(
    package_path: Path,
    cached: "aieng.cache.geometry_cache.CachedGeometry",
) -> None:
    """Write cached geometry artifacts back into an .aieng package.

    Used by ``recompile_shape_ir_package`` on cache hit so the package stays
    consistent even when compilation is skipped.
    """
    import zipfile

    meta = cached.metadata
    # Re-write source.py if available
    source = meta.get("source")
    source_path = meta.get("source_path", "geometry/source.py")
    if source:
        _replace_member(package_path, source_path, source.encode("utf-8"))

    # Re-write binary artifacts
    step_bytes = meta.get("step_bytes")
    if step_bytes:
        _replace_member(package_path, "geometry/generated.step", step_bytes)
    stl_bytes = meta.get("stl_bytes")
    if stl_bytes:
        _replace_member(package_path, "geometry/preview.stl", stl_bytes)
    glb_bytes = meta.get("glb_bytes")
    if glb_bytes:
        _replace_member(package_path, "geometry/preview.glb", glb_bytes)

    # Re-write topology_map.json and feature_graph.json
    topo = cached.topology_map or meta.get("topology_map")
    if topo:
        _replace_member(
            package_path,
            "geometry/topology_map.json",
            (json.dumps(topo, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
    fg = cached.feature_graph or meta.get("feature_graph")
    if fg:
        _replace_member(
            package_path,
            "graph/feature_graph.json",
            (json.dumps(fg, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )


def _cached_geometry_has_real_artifacts(
    cached: "aieng.cache.geometry_cache.CachedGeometry",
) -> bool:
    """Return whether a cache entry can replace geometry execution.

    ``compile_shape_ir`` also uses ``GeometryCache`` for source-only entries.
    Those entries may skip source generation, but they must never make
    ``recompile_shape_ir_package`` skip the runtime that produces real geometry.
    """
    meta = cached.metadata
    if not meta.get("source"):
        return False
    return any(
        bool(value)
        for value in (
            meta.get("step_bytes"),
            meta.get("stl_bytes"),
            meta.get("glb_bytes"),
            cached.step_path,
            cached.stl_path,
            cached.glb_path,
        )
    )
