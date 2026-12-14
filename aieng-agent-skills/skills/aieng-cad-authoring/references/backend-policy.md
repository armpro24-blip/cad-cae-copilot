# Backend selection

## Available backends

- `fake` — pure Python, generates a placeholder STEP. Deterministic. `fake` does not produce real CAD geometry. Use for CI, dry-runs, and package-skeleton inspection only.

The `freecad` backend came from the FreeCAD adapter, which was removed in the 2026-12 trim (#579). Real geometry now comes from the workbench: `cad.execute_build123d` over MCP (build123d/OpenCASCADE). Other backends can still register through the `aieng.backends` entry-point group.

## Decision tree

1. Real STEP / real CAD geometry requested → use the workbench (`cad.execute_build123d`), or a registered real backend if the user names one.
2. Neither is available and the user requested real geometry → do not automatically fall back to `fake`. Explain the unavailability. Offer the user two options: (a) run with `fake` to produce a package skeleton / placeholder artifact, or (b) start the workbench or configure a real backend and retry.
3. CI / dry run / package-skeleton inspection → `fake`, labeled clearly in the response.

## Using `fake`

- Use `fake` only when the user explicitly accepts a skeleton, when the task is a dry run, or when running in CI / sandbox.
- Do not present a `fake` STEP as real geometry. Label it as a placeholder in every response where it appears.

## MCP and transport

MCP is one possible transport for a backend; it is not an architecture boundary. The skill addresses backends by their `backend_id` (`fake`, …) — not by transport. Future backends may run in-process, via subprocess, via MCP, or via remote APIs.

## Future backends

Discovered via `aieng.backends` entry points and the dotted-path fallback. Do not hardcode a list. If an unknown `backend_id` is passed, the CLI surfaces the error; relay it to the user and ask for a supported id.
