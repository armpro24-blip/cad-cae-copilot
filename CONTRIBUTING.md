# Improving and testing the workbench

Before changing behavior, write three lines in the issue or PR:

- **Risk:** What could the agent get wrong, or where does it waste time?
- **Acceptance:** What observable result would show the change helped? For a speed improvement, record a baseline and repeat the same workload after the change.
- **Smallest sufficient check:** Choose the first level below that can actually expose the failure. Escalate when the next boundary is at risk.

| Change or question | Evidence to collect |
| --- | --- |
| Status, diagnostic, or decision logic | Exercise the caller-visible response with controlled inputs. For a bug, see it fail on the old behavior, then pass after the fix. Keep a success case. |
| CAD-to-mesh-to-solver wiring or edit/re-solve | Run one real representative part through the affected boundary. Check the actual load, geometry revision, and result, not just a success flag. |
| Mesh, loads, units, element ordering, solver, or stress extraction | Check the affected quantity against an analytical or independently computed reference. Run the full real-solver gate for shared numerical changes, dependency changes, or unclear impact. A skipped solver test is not a pass. |
| Does the tool make an agent more effective? | Compare matched tasks, model, and budget. Record errors, interventions, time, and cost. Reserve this for a model change, major capability, or an external claim; it is not routine PR CI. |

Use the repository's existing tests before adding another. For example, a solver launch failure must make the pipeline report failure and retain the solver reason. Check that cheaply by feeding a failed solver outcome through the pipeline. A second beam solve would not exercise that branch.

From the repository root, run a focused test with `conda run -n aieng311 python -m pytest PATH_TO_TEST -q`. For full numerical verification, use `conda run -n aieng311 python scripts/run_real_ccx_verification_gate.py` if `ccx` is on PATH. With CalculiX in a separate Windows conda environment, append `--ccx-cmd "conda run -n calculix-env ccx"` to that gate command. This keeps the solver selection local to the gate. See [core contributor notes](aieng/CONTRIBUTING.md) for setup.

In the PR, give the command, outcome (including skips), and what remains untested. Stop when the acceptance check and affected regressions pass; do not lower a tolerance to make them pass. If a necessary check fails, report it and keep the change unverified.

When a task is finished, check whether it is worth a release: see [When an agent releases](aieng/docs/release/v0.1.0-alpha_publish_runbook.md#when-an-agent-releases).

For the next five PRs, record time from push to first actionable CI result and any defect first found after merge. Review the pair together: remove repeated work when feedback is slow, and strengthen the cheapest relevant check when a defect escapes.
