"""Refuse tool inputs that no tool would read.

Tools read their inputs by name and ignore the rest. A sizing sweep called with
``constraints={"max_displacement_mm": 0.05}`` ran without any limit and still
reported success.
"""
from __future__ import annotations

import difflib
from typing import Any

# Read by some tools but left out of their schemas to keep the definitions short.
UNLISTED_INPUTS = frozenset({
    "action_type", "approved", "claims_advanced", "content", "converter_id", "element_order", "extra_status",
    "input_path", "metric", "min_share_fraction", "model_id", "out_path", "overwrite", "overwrite_existing",
    "package_path", "path", "redistribute_force_n", "refresh_field_summary", "refresh_preprocessing_summary",
    "retry_from_run_id", "runtime_mode",
    "target_ids", "threshold_percentile", "timeout", "use_frame",
})


def _plain(name: str) -> str:
    """The same text for ``feature_id`` and ``featureId``."""
    return name.replace("_", "").lower()


# Takes any dimension of the chosen template by name.
_OPEN_TOOLS = frozenset({"cad.plan_build123d_skill"})
_UNLISTED_PLAIN = frozenset(map(_plain, UNLISTED_INPUTS))


def check_inputs(
    tool_name: str, args: dict[str, Any], schema: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """``(args with listed spellings, None)``, or ``(args, error)`` for an unknown name."""
    listed = schema.get("properties") or {}
    if not listed or tool_name in _OPEN_TOOLS:
        return args, None
    by_plain = {_plain(name): name for name in listed}
    checked: dict[str, Any] = {}
    unknown = []
    for name, value in args.items():
        target = name if name in listed else by_plain.get(_plain(name), name)
        if target != name and target in args:
            target = name  # both spellings given: which one counts is not ours to choose
            unknown.append(name)
        elif target not in listed and _plain(name) not in _UNLISTED_PLAIN and not name.startswith("_"):
            unknown.append(name)
        checked[target] = value
    if not unknown:
        return checked, None
    hints = []
    for name in unknown:
        close = difflib.get_close_matches(_plain(name), by_plain, n=1, cutoff=0.7)
        hints.append(repr(name) + (f" (did you mean {by_plain[close[0]]!r}?)" if close else ""))
    return args, {
        "status": "error",
        "code": "invalid_input",
        "tool": tool_name,
        "message": f"{tool_name} has no input {', '.join(hints)}. Nothing was run. "
                   f"Its inputs are: {', '.join(listed)}.",
    }
