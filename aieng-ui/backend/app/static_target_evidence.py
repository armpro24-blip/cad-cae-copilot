"""Review one authored static case, with or without an embedded recipe."""

import hashlib
import json
import math
import tempfile
import zipfile
from pathlib import Path

from .cae_load_cases import NODAL_METRICS, target_source
from .project_io import _RUN_ID_PATTERN, compute_topology_hash

# One immutable entry; concurrent readers can replace it but never mutate a shared result.
_last_nodal: tuple[bytes, bytes, bytes] | None = None


def static_target_evidence(package: Path, targets: list[dict], metrics: dict | None) -> tuple[dict | None, dict]:
    """Keep recipe acceptance evidence separate from archive-only comparisons by ID."""
    nodal = [t for t in targets if t.get("metric") in NODAL_METRICS.values()]
    if not nodal:
        return None, {}
    embedded = True
    try:
        with zipfile.ZipFile(package) as archive:
            embedded = "engineering_context/multi_load.json" in archive.namelist()
            # Bound work before invoking the core readers, including archived runs
            # inspected for ambiguous deck headings.
            if len(nodal) != 1 or not metrics or sum(m.file_size for m in archive.infolist()) > 256 * 1024**2:
                return ({} if embedded else None), {}
            digest = None
            if not embedded:
                # Hash this open archive before review, not a possibly replaced file at the same path.
                archive.fp.seek(0)
                digest = hashlib.file_digest(archive.fp, "sha256").digest()
            readings = _readings(package, archive, targets, metrics, nodal[0], digest)
            return (readings, {}) if embedded else (None, readings)
    except Exception:  # Optional OCC/core capabilities or malformed package: no claims.
        return ({} if embedded else None), {}


def _readings(package: Path, archive: zipfile.ZipFile, targets: list[dict], metrics: dict,
              nodal: dict, digest: bytes | None) -> dict:
    from aieng import cae_run_comparison as runs
    from aieng.simulation import deck_generator as dg
    from . import cae_recipe as recipe

    def record(path):
        return json.loads(archive.read(path), object_pairs_hook=recipe._unique)

    stored = record("results/computed_metrics.json")
    case, = stored["load_cases"]
    name = case["id"]
    source = stored["metrics_source"]
    run = source["run_id"]
    if not (_RUN_ID_PATTERN.fullmatch(run) and source == metrics["metrics_source"]
            and isinstance(name, str) and name.strip() and case.get("load_case_id", name) == name
            and nodal["source"] == target_source(name)):
        return {}
    prefix = f"simulation/runs/{run}/"
    frd = prefix + "outputs/result.frd"
    deck = record(prefix + "deck_provenance.json")
    solver = record(prefix + "solver_run.json")
    manifest = record("manifest.json")
    registered = manifest["resources"]["simulation"]["runs"][run]
    status = record(dg.REVALIDATION_STATUS_PATH)
    mesh = record(dg.MESH_METADATA_PATH)
    revision = deck["geometry_revision"]
    revisions = (revision, mesh["geometry_revision"], status["current_geometry_revision"],
                 status["last_validated_geometry_revision"])
    if not (all(type(r) is int and r == revision >= 0 for r in revisions)
            and status["validated_by_run_id"] == run and status["requires_revalidation"] is False
            and status["geometry_modified"] is False and status.get("stale_since_geometry_revision") is None
            and registered["deck_provenance"] == prefix + "deck_provenance.json"
            and registered["solver_input"] == prefix + "solver_input.inp" and manifest["units"]["mass"] == "kg"
            and archive.getinfo(frd).file_size <= 64 * 1024**2
            and source["source_files"] == [frd] and source["software"] == "CalculiX"
            and solver["analysis_type"] == "static" and stored["force_balance"]["status"] == "balanced"):
        return {}

    if digest is None:
        intent = recipe._parse_handoff(archive)
        step, topology = recipe._portable_geometry(archive)
    else:
        intent = None
        step, topology = archive.read(recipe._STEP), archive.read(recipe._TOPOLOGY)
    files = {path: archive.read(path) for path in (
        dg.MESH_METADATA_PATH, dg.SYNTH_MARKER_PATH, dg.SOURCE_DECK_PATH, "simulation/mesh/mesh.inp",
        dg.CAE_MAPPING_PATH, dg.PARSED_MATERIALS_PATH, dg.PARSED_BCS_PATH, dg.PARSED_LOADS_PATH)}
    files.update({recipe._STEP: step, recipe._TOPOLOGY: topology})
    link = dg._geometry_link(files, archive.read(prefix + "solver_input.inp").decode())
    if not (link and link == deck["geometry_link"]
            and dg.SETUP_PATH not in archive.namelist() and dg._setup_sha256(archive) == deck["setup_sha256"]
            and mesh["target_size_mm"] == deck["element_size_mm"]):
        return {}
    settings = record(dg.SOLVER_SETTINGS_PATH)
    if intent is None:
        if not (solver["run_id"] == deck["run_id"] == run and frd in solver["output_files"]
                and solver["input_files"] == [deck["solver_input"]] == [registered["solver_input"]]
                and settings["analysis_type"] == "static" and settings["solver"] == "CalculiX"):
            return {}
        return _archived_nodal(package, digest, targets, nodal, metrics, stored, deck, settings,
                               record("task/cae_load_cases.json"), record(recipe._TOPOLOGY))

    draft = intent.draft
    if not (link["step_sha256"] == intent.step_sha256
            and deck["element_size_mm"] == settings["mesh_size_mm"] == draft.mesh_size_mm
            and all(NODAL_METRICS[load.component] == nodal["metric"] for load in draft.loads)):
        return {}

    with tempfile.TemporaryDirectory() as tmp:
        staged = runs._stage_frd(archive, frd, Path(tmp))
        evidence = runs._static_run_evidence(package, archive, run, solver, staged)
    regions = evidence["load_set_displacements"]
    # Run comparison additionally resolves contributions at shared face nodes.
    balance = evidence["force_balance"]
    if not (evidence["geometry_link"]["status"] == "matched"
            and all(balance[key] == value for key, value in stored["force_balance"].items())
            and stored["load_set_displacements"] == regions):
        return {}

    properties = recipe.materials_bridge.get_material_details(draft.material)["properties"]
    material, = record(dg.PARSED_MATERIALS_PATH)["materials"]
    solved = evidence["static_model"]["material"]
    if not (intent.properties_sha256 == recipe._digest(properties) and material["name"] == draft.material
            and material["density"] == solved["density_tonne_per_mm3"] == properties["density_kg_m3"] / 1e12
            and material["elastic"]["youngs_modulus"] == solved["youngs_modulus_mpa"] == properties["youngs_modulus_mpa"]
            and material["elastic"]["poisson_ratio"] == solved["poisson_ratio"] == properties["poisson_ratio"]):
        return {}

    recipe._validated_solid(step)
    stored_topology = json.loads(topology, object_pairs_hook=recipe._unique)
    parsed = recipe._project_topology(step, stored_topology)
    if parsed != stored_topology:
        return {}
    bound, _ = recipe._bind(parsed, draft)
    faces, conflicts = _face_values(
        draft, bound, deck, record(dg.CAE_MAPPING_PATH), parsed,
        record(dg.PARSED_LOADS_PATH)["loads"], record(dg.PARSED_BCS_PATH)["boundary_conditions"],
        regions["sets"], balance["uniform_face_loads_n"])
    peak = max(faces.values())
    common = dict(run_id=run, geometry_revision=revision, step_sha256=intent.step_sha256, load_case_id=name)
    readings = {nodal["metric"]: (peak, "mm", frd, dict(
        **common, component=draft.loads[0].component, per_face_mm=faces,
        governing_face_ids=[face for face, value in faces.items() if value == peak]))}
    if draft.max_mass_g is not None:
        mass = recipe._mass_check(stored_topology, parsed, properties, draft.max_mass_g)
        readings["total_mass"] = (mass["actual"] / 1000, "kg", recipe._STEP, dict(
            **common, volume_mm3=mass["volume_mm3"], density_kg_m3=mass["density_kg_m3"], material=draft.material))

    result = {}
    ids = [t.get("target_id") or t.get("id") for t in targets]
    for target in targets:
        metric = target.get("metric")
        if metric not in readings or target.get("source") != nodal["source"]:
            continue
        value, unit, artifact, proof = readings[metric]
        key = f"{name}__{metric}"
        limit = target["value"]
        if not (target["id"] == target.get("target_id", key) == key and ids.count(key) == 1
                and target.get("load_case_id", name) == name and target["unit"] == unit
                and target["operator"] == target.get("comparator", "<=") == "<="
                and type(limit) in (float, int) and math.isfinite(limit) and limit > 0
                and target.get("threshold", limit) == limit):
            return {}
        result[key] = dict(actual=dict(value=value, unit=unit, source_artifact=artifact), evidence=proof,
                           load_case_id=name, source_artifacts=[artifact, prefix + "deck_provenance.json"],
                           notes="Current STEP solid mass." if unit == "kg" else regions["scope"])
    if conflicts:
        note = (f"Load intent conflict ({run}): " + "; ".join(conflicts)
                + ". Neither is authoritative by default. Confirm the intended load before acceptance.")
        return {key: dict(status="unknown", reason_code="load_intent_conflict", notes=note,
                          actual={"value": None}, load_case_id=name, evidence=common) for key in result}
    return result


def _archived_nodal(package, digest, targets, target, metrics, stored, deck, settings, document, topology):
    global _last_nodal
    from aieng.cae_case_evidence import _AXES, _matches_setup
    from aieng.simulation.load_envelope import review_load_envelope
    from . import cae_setup_intent as setup, materials_bridge

    case, = document["load_cases"]
    name = case["name"]
    criterion = case["acceptance"]["loaded_face_nodal_displacement"]
    component, limit = criterion["component"], criterion["max_abs_mm"]
    metric = NODAL_METRICS[component]
    key = f"{name}__{metric}"
    sizes = [deck["element_size_mm"], settings["mesh_size_mm"], case.get("mesh_size_mm", settings["mesh_size_mm"])]
    if not (document["format_version"] == "0.1" and case["analysis_type"] == "static"
            and name == stored["load_cases"][0]["id"] == target.get("load_case_id", name)
            and target["id"] == target.get("target_id", key) == key
            and sum(key in (t.get("id"), t.get("target_id")) for t in targets) == 1
            and target["metric"] == target.get("target_type", metric) == metric
            and target["operator"] == target.get("comparator", "<=") == "<=" and target["unit"] == "mm"
            and target["value"] == target.get("threshold", limit) == limit
            and all(type(x) in (float, int) and 0 < x < math.inf for x in [*sizes, limit, target["value"]])):
        return {}

    def pointer(selector, role):
        hit = setup.resolve_face_intent(topology, selector)
        face, = hit["face_ids"]
        pointer = "@face:" + face
        if hit["status"] != "ok" or case["resolved_when_authored"][role]["face_pointers"] != [pointer]:
            raise ValueError("Unverified authored face")
        return pointer

    support, = setup.parse_supports(case["fix"])
    if support["type"] != "fixed":
        return {}
    fix = pointer(support["at"], "fix")
    loads = []
    specs = setup.load_specs(case["load"])
    for i, spec in enumerate(specs):
        load = setup.parse_load(spec)
        if load["kind"] != "force" or spec.keys() - {"type", "at", "direction", "force_n"}:
            return {}
        direction, = [axis for axis, vector in _AXES.items() if vector == load["direction"]]
        at = pointer(load["at"], "load" if len(specs) == 1 else f"load[{i}]")
        loads.append(dict(at=at, direction=direction, force_n=load["size"]))
    material = case["material"]
    if isinstance(material, str):
        material = materials_bridge.get_material_details(material)["properties"]
    inputs = hashlib.sha256(json.dumps([targets, metrics, material], sort_keys=True).encode()).digest()
    cached = _last_nodal
    if cached and cached[:2] == (digest, inputs):
        return json.loads(cached[2])

    run = stored["metrics_source"]["run_id"]
    row, = review_load_envelope(package, component=component, limit_mm=limit, run_ids=[run])["runs"]
    if not row["faces"] or any(row["equilibrium"][k] != v for k, v in stored["force_balance"].items()):
        return {}
    if not _matches_setup(
        dict(material=material, fix=fix, load=loads), deck, topology["entities"],
        dict(static_model=row["static_model"], force_balance=row["equilibrium"]),
    ):
        return {}

    # Envelope status includes a continuous-face bound. This criterion samples nodes only.
    faces = []
    for face in row["faces"]:
        peak = face["sampled_max"]
        faces.append(dict(face_id=face["face_ids"][0], node=face["node"], max_abs_mm=peak,
                          within_limit=peak <= limit))
    worst = max(faces, key=lambda f: f["max_abs_mm"])
    within = worst["within_limit"]
    actual, setting, authored = sizes
    note = (f"{run}: {worst['face_id']} node {worst['node']} governs; max |global {component}| "
            f"{worst['max_abs_mm']} mm {'<=' if within else '>'} {limit} mm. "
            "Archived loaded-face nodes only; not a whole-face bound or authored acceptance.")
    if actual != setting or actual != authored:
        note += f" Mesh mismatch: run {actual} mm, setting {setting} mm."
        if "mesh_size_mm" in case:
            note += f" Authored mesh: {authored} mm."
    result = {key: dict(notes=note, archived_nodal_comparison=dict(
        run_id=run, load_case_id=name, component=component, limit_mm=limit, faces=faces,
        within_limit=within, mesh_size_mm=actual, setting_mesh_size_mm=setting,
        source_artifact=stored["metrics_source"]["source_files"][0]))}
    # The envelope reader reopens the package. Discard results if it changed during review.
    with package.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").digest() != digest:
            return {}
    payload = json.dumps(result).encode()
    if len(payload) <= 64 * 1024:
        _last_nodal = digest, inputs, payload
    return result


def _face_values(draft, bound, deck, mapping, topology, loads, supports, sets, forces):
    from .recipe_deck import _direction

    support, = supports
    bound = {"bc_001" if role == "fix" else role: face for role, face in bound.items()}
    bindings = {key: [face["id"]] for key, face in bound.items()}
    if not (deck["setup_bindings"] == bindings and deck["setup_nsets"] == {k.upper(): [k] for k in bound}
            and mapping["topology_hash"] == compute_topology_hash(topology)
            and len(mapping["mappings"]) == len(bound)
            and support["type"] == "fixed" and support["value"] == 0
            and [support["dof_start"], support["dof_end"]] == deck["restraint_dofs"]["bc_001"] == [1, 3]):
        raise ValueError("Unverified setup")
    mapped = {m["maps_to"]["cae_target_id"]: m for m in mapping["mappings"]}
    for item, key in zip([support, *loads], bound, strict=True):
        entry = mapped[key]
        if not (item["id"] == key and item["target"] == entry["cae_entity"] == key.upper()
                and entry["mapping_status"] == "mapped" and entry["face_ids"] == bindings[key]
                and item["target_selector"] == "@face:" + bound[key]["id"]):
            raise ValueError("Inconsistent face binding")
    values, conflicts = {}, []
    axes = {tuple(_direction({"direction": d})): d for d in ("+X", "-X", "+Y", "-Y", "+Z", "-Z")}
    for item, load in zip(loads, draft.loads, strict=True):
        # Verify the setup against the solved deck independently of the draft.
        force = item["value_n"]
        direction = axes[tuple(item["direction"])]
        expected = [v * force for v in item["direction"]]
        if not (item["type"] == "force" and type(force) in (float, int) and math.isfinite(force) and force > 0
                and math.dist(forces[item["target"]], expected) <= force * 1e-7):
            raise ValueError("Inconsistent force")
        face = bound[item["id"]]["id"]
        if force != load.force_n or direction != load.direction:
            requested = str(load.force_n).removesuffix(".0")
            applied = str(force).removesuffix(".0")
            conflicts.append(f"{face} ({load.normal}): embedded draft {requested} N {load.direction}, "
                             f"verified solved load {applied} N {direction}")
        samples = sets[item["target"]][load.component]
        values[face] = max(abs(samples[k]["value"]) for k in ("min", "max"))
    return values, conflicts
