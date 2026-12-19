"""Check the frozen gripper STEP through the sizing mesher in an empty directory."""
import argparse
import json
from unittest.mock import patch as intercept
import zipfile

import yaml
from pathlib import Path

import numpy as np

from app import simulation_runner as sr
import check
import design

HERE = Path(__file__).resolve().parent
SIZES = (6, 6.5, 7, 5.25)


def topology():
    entities, mappings = [], []
    for i, (x, y, radius) in enumerate(design.BORES):
        fid = f"face_{i}"
        entities.append(dict(id=fid, type="face", surface_type="cylinder",
                             radius=radius, area=24*np.pi*radius, axis=[0, 0, 1], axis_point=[x, y, 0],
                             bounding_box=[x-radius, y-radius, 0, x+radius, y+radius, 12]))
        mappings.append(dict(cae_entity=f"RING_{i}", face_ids=[fid], maps_to=dict(
            feature_id=f"bore_{i}", role="load_application" if i else "fixed_support")))
    return dict(entities=entities), dict(mappings=mappings)


def shape_samples():
    # Eight subdivisions per triangle edge, including all six nodes.
    a, b = np.array([(i, j) for i in range(9) for j in range(9-i)]).T / 8
    c = 1-a-b
    return np.column_stack([a*(2*a-1), b*(2*b-1), c*(2*c-1), 4*a*b, 4*b*c, 4*c*a])


def interfaces(path):
    nodes = sr._parse_inp_nodes(path)
    text = path.read_text()
    groups = sr._surface_element_sets(text)
    elements = sr._parse_inp_elements(path)
    assert len(groups) == 13 and elements and all(e["type"]=="C3D10" for e in elements)
    rows = np.array([e["nodes"] for e in elements])
    rows[:, [8, 9]] = rows[:, [9, 8]]  # CalculiX to Gmsh
    skin = check.boundary(rows.tolist())
    published = [tuple(sorted(t)) for group in groups.values() for t in group]
    assert sorted(published) == sorted(tuple(sorted(t)) for t in skin)
    methods = {}
    mapped = sr._build_nsets(nodes, *topology(), text, methods)
    surfaces = {}
    for key, group in groups.items():
        xyz = np.array([[nodes[i] for i in tri] for tri in group])
        surfaces[key] = (group, xyz)
    walls = []
    for i, (x, y, r) in enumerate(design.BORES + design.WINDOWS):
        def error(points):
            return abs(np.linalg.norm(points[..., :2]-[x,y], axis=-1)-r)
        # Identify faces by their CORNERS so a displaced midside cannot disappear.
        tag, = [k for k, (_, p) in surfaces.items() if error(p[:, :3]).max() < 1e-6]
        group, p = surfaces.pop(tag)
        assert abs(p[:,:,2].min()) < 1e-7 and abs(p[:,:,2].max()-12) < 1e-7
        wall = dict(center=[x,y], radius=r, nodes=len(np.unique(group)),
                    max_node_mm=float(error(p).max()),
                    max_sample_mm=float(error(shape_samples() @ p).max()))
        if i < len(design.BORES):
            name = f"RING_{i}"
            wall.update(binding=methods[name], exact_set=bool(np.array_equal(mapped[name],np.unique(group))))
        walls.append(wall)
    # Includes the two mounting planes and their intersections with each bore.
    planes = {}
    for axis, targets in enumerate(((-82,82),(-54,54),(0,12))):
        for target in targets:
            tag, = [k for k, (_, p) in surfaces.items()
                    if np.max(abs(p[:,:3,axis]-target)) < 1e-6]
            _, p = surfaces.pop(tag)
            planes[f"{'xyz'[axis]}={target}"] = float(abs(p[:,:,axis]-target).max())
    assert not surfaces
    return dict(walls=walls, planes_mm=planes, nodes=len(nodes), tets=len(elements))


def run(solve):
    report = []
    for h in SIZES:
        work = Path(str(h))
        work.mkdir()
        patch = sr._SizingPatch()
        context = sr._SolveMesh(*topology())
        path = sr._mesh_with_gmsh(HERE/"final.step", work, h, sizing_patch=patch,
                                 solve_mesh=context)
        quality = context.quality
        sr._build_nsets(sr._parse_inp_nodes(path), *topology(), path.read_text(),
                        original_surfaces=context.original_surfaces)
        evidence = interfaces(path)
        assert max(evidence["planes_mm"].values()) < 1e-6
        assert all(w["max_node_mm"] < 1e-6 and w.get("exact_set",True)
                   for w in evidence["walls"])
        assert all(w["binding"] == "mesh_surface" for w in evidence["walls"][:5])
        assert quality["inverted_element_count"] == 0 and quality["min_scaled_jacobian"] >= .1
        if h == 5.25:
            assert patch.report["status"] == "repaired"
        else:
            assert context.original_surfaces and all(context.original_surfaces.values())
            assert quality["curvature_retry"]["initial_inverted_element_count"] > 0
        report.append(dict(target_mm=h, **evidence, quality=quality, patch=patch.report))
    result = {"meshes": report}
    if solve:
        result["solve"] = verify_package()
    with Path("fidelity.json").open("x") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)


def verify_package(*, study=None):
    """Check each actual solver input on the frozen package, including refinements."""
    package = Path("gripper.aieng")
    topo, mapping = topology()
    for doc in (topo, mapping):
        doc.update(schema_version="0.1", ai_generated=True)
    for face in topo["entities"]:
        face["body_id"] = "body_1"
    topo["entities"].insert(0, dict(id="body_1", type="solid",
                                    bounding_box=[-82,-54,0,82,54,12]))
    setup = dict(schema_version="0.1", ai_generated=True, analysis_type="static_structural",
                 material_name="Al", material_reason="gripper",
                 materials=dict(Al=dict(youngs_modulus_mpa=69000, poisson_ratio=.33,
                                        density_kg_m3=2700)),
                 boundary_conditions=[dict(id="bc_001", target_feature="bore_0",
                                           type="fixed", reason="mount")],
                 loads=[dict(id=f"load_{i}", target_feature=f"bore_{i}", type="force",
                             value_n=100. if x<0 else 200., direction=[0.,0.,-1.], reason="payload")
                        for i,(x,y,r) in enumerate(design.BORES) if i],
                 mesh=dict(target_size_mm=7, refinement_note=""), assumptions=[], warnings=[])
    with zipfile.ZipFile(package, "x") as z:
        z.writestr("manifest.json", json.dumps(dict(schema_version="0.1")))
        z.writestr("geometry/topology_map.json", json.dumps(topo))
        z.writestr("simulation/setup.yaml", yaml.dump(setup))
        z.writestr("simulation/cae_mapping.json", json.dumps(mapping))
        z.write(HERE/"final.step", "geometry/generated.step")

    run_ccx = sr._run_calculix_with_crash_retry
    readings = {}

    def inspect(deck, work, **kwargs):
        mesh = work/"mesh.inp"
        evidence = interfaces(mesh)
        assert all(w["max_node_mm"] < 1e-6 for w in evidence["walls"])
        expected = sr._build_nsets(sr._parse_inp_nodes(mesh),topo,mapping,mesh.read_text())
        cards = check.blocks(deck)
        sets = {meta["NSET"]:{int(v) for row in rows for v in row if v}
                for k,meta,rows in cards if k=="NSET"}
        nodes = {int(i):np.array(pt,float) for k,meta,rows in cards if k=="NODE" for i,*pt in rows}
        fixed = [row for k,meta,rows in cards if k=="BOUNDARY" for row in rows]
        assert fixed == [["RING_0","1","3","0.0"]]
        forces = {}
        for key,meta,rows in cards:
            if key == "CLOAD":
                for i,axis,f in rows:
                    assert int(axis)==3
                    forces[int(i)] = forces.get(int(i),0.) + float(f)
        totals = []
        for i, wall in enumerate(evidence["walls"][:5]):
            name = f"RING_{i}"
            assert wall["exact_set"] and sets[name] == set(expected[name])
            points = np.array([nodes[j] for j in sets[name]])
            radii = np.linalg.norm(points[:,:2]-wall["center"],axis=1)
            assert max(abs(radii-wall["radius"])) < 1e-6
            totals.append(sum(forces.get(j,0.) for j in sets[name]))
        assert set(forces) <= set.union(*(sets[f"RING_{i}"] for i in range(1,5)))
        assert np.allclose(totals,[0,-100,-100,-200,-200],atol=1e-4,rtol=0)
        moment = np.sum([np.cross(nodes[j],[0,0,f]) for j,f in forces.items()],axis=0)
        assert np.linalg.norm(moment-[0,14000,0]) < 1
        readings.update(loads_N=totals, moment_Nmm=moment.tolist())
        return run_ccx(deck, work, **kwargs)

    with intercept.object(sr, "_run_calculix_with_crash_retry", inspect):
        if study is not None:
            return study(package)
        solved = sr.solve_package_static(package, mesh_size_mm=7, repair_marginal_tets=True)
    assert solved["solver_executed"] and readings, solved
    peak = solved["metrics"]["max_displacement"]
    assert 0 < peak <= .10
    return dict(target_mm=7, peak_mm=peak, limit_mm=.10, **readings)


if __name__=="__main__":
    if not __debug__:
        raise RuntimeError("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--solve", action="store_true", help="Run the 7 mm sizing solve after mesh checks")
    run(parser.parse_args().solve)
