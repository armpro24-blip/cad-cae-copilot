import { expect, it } from "vitest";

import type { BrepGraphSnapshot } from "../appTypes";
import type { FieldRegionsDocument, ProjectSummary } from "../types";
import { parseBrepGraphSnapshot } from "../appUtils";
import { agentTaskText } from "./agentTask";
import { hotspotItems, partNodes, setupFromSummary, setupItems } from "./modelTree";

const brep = {
  faces: {
    f1: { id: "f1", body_id: "body_1", surface_type: "plane", normal: [0, 0, 1], center: [0, 0, 8], area_mm2: 9600 },
    f2: { id: "f2", body_id: "body_1", surface_type: "cylinder", radius_mm: 5 },
    f3: { id: "f3", body_id: "body_2", surface_type: "plane", normal: [1, 0, 0] },
  },
  groups: { feat_1: { id: "feat_1", label: "base_plate", members: ["f1", "f2"] } },
  featureFaces: {},
} as unknown as BrepGraphSnapshot;
const cae = {
  loads: [{ id: "load_001", type: "force", value_n: 500, direction: [0, 0, -1], target: "@face:f1", target_selector: "top" }],
  boundary_conditions: [{ id: "bc_001", type: "fixed", target: "@face:gone", target_selector: "bolt holes" }],
  mapping: null,
} as unknown as ProjectSummary["cae"];

it("names a solid only when a group holds exactly its faces", () => {
  expect(partNodes(brep).map(({ item }) => [item.label, item.pointer, item.faceIds])).toEqual([
    ["base_plate", "@group:feat_1", ["f1", "f2"]],
    ["body_2", "body_2", ["f3"]],
  ]);
});

it("names faces by shape, largest first", () => {
  const face = (id: string, surface_type: string, area_mm2: number, more = {}) => ({ id, surface_type, area_mm2, body_id: "b", ...more });
  const faces = [
    face("f1", "cylinder", 50, { radius_mm: 4.25 }), face("f2", "plane", 900, { normal: [0, 0, -1] }),
    face("f3", "plane", 400, { normal: [0.6, 0, 0.8] }), face("f4", "bspline", 60), face("f5", "sdf_surface", 10),
  ];
  const [part] = partNodes(parseBrepGraphSnapshot({ entities: { faces } }));
  expect(part.faces.map((item) => [item.label, item.pointer])).toEqual([
    ["Plane −Z", "@face:f2"], ["Plane", "@face:f3"], ["Curved face", "@face:f4"], ["Cylinder Ø8.5", "@face:f1"], ["f5", "@face:f5"],
  ]);
});

it("shows the size of a load that came without a label", () => {
  const [load] = setupItems({ available: true, loads: [{ id: "load_001", type: "force", value_n: 100, direction: [0, 0, -1] }] });
  expect(load.label).toBe("100 N −Z");
});

it("does not name a solid after a guess that it is hollow", () => {
  const guessed = parseBrepGraphSnapshot({
    entities: { faces: [{ id: "f1", body_id: "body_1" }] },
    selection_groups: [{ id: "h", label: "Hollow body body_1", feature_type: "hollow_body", members: ["f1"], source: "feature_graph" }],
  });
  expect(partNodes(guessed)[0].item).toMatchObject({ label: "body_1", pointer: "body_1" });
});

it("places setup_static loads on their faces and marks a face that no longer exists", () => {
  const setup = setupFromSummary(cae, brep)!;
  expect(setup.loads![0]).toMatchObject({ magnitude_n: 500, face_ids: ["f1"], faces: [{ center_mm: [0, 0, 8], stale: false }] });
  expect(setup.constraints![0].faces).toMatchObject([{ face_id: "gone", stale: true }]);
  expect(setupItems(setup).map((item) => [item.kind, item.label])).toEqual([["load", "500 N −Z"], ["support", "fixed"]]);
  expect(setupFromSummary({ ...cae!, loads: [], boundary_conditions: [] }, brep)).toBeNull();
});

it("states each kind of load in its own unit", () => {
  const face = { target: "@face:f1", direction: [0, 0, -1] };
  const loads = [
    { type: "torque", torque_n_m: 0.25, ...face }, { type: "pressure", pressure_mpa: 0.05, target: "@face:f1" },
    { type: "gravity", acceleration_mm_s2: 9806.65, direction: [0, 0, -1], target: "EALL", id: "load_003" },
    { type: "remote_force", total_force_n: 1500, ...face }, { type: "bearing", total_force_n: 2000, ...face },
  ];
  const items = setupItems(setupFromSummary({ ...cae, loads, boundary_conditions: [] } as unknown as ProjectSummary["cae"], brep));
  expect(items.map((item) => item.label)).toEqual([
    "torque 0.25 N·m −Z", "pressure 0.05 MPa", "gravity 1 g −Z", "remote force 1500 N −Z", "bearing 2000 N −Z",
  ]);
  expect(items[2].detail).toBe("whole part · load_003");
});

it("places a point force at its point, not at the middle of the face", () => {
  const load = { id: "load_001", type: "point_force", target: "@face:f1", total_force_n: 40, direction: [0, 0, -1], point_mm: [3, 4, 8], load_group: "load_001" };
  const setup = setupFromSummary({ ...cae, loads: [load], boundary_conditions: [] } as unknown as ProjectSummary["cae"], brep)!;
  expect(setup.loads![0].faces).toMatchObject([{ face_id: "f1", center_mm: [3, 4, 8] }]);
  expect(setupItems(setup)[0].label).toBe("point force 40 N −Z");
});

it("lists one load on two faces once", () => {
  const pin = { type: "bearing", total_force_n: 2000, direction: [0, 0, 1], load_group: "load_001" };
  const share = { type: "force", direction: [0, 0, -1], load_group: "load_003" };
  const loads = [
    { ...pin, id: "load_001", target: "@face:f1" }, { ...pin, id: "load_002", target: "@face:f2" },
    { ...share, id: "load_003", target: "@face:f1", value_n: 300 }, { ...share, id: "load_004", target: "@face:f2", value_n: 200 },
  ];
  const items = setupItems(setupFromSummary({ ...cae, loads, boundary_conditions: [] } as unknown as ProjectSummary["cae"], brep));
  expect(items.map((item) => [item.label, item.faceIds])).toEqual([
    ["bearing 2000 N +Z", ["f1", "f2"]], ["300 N −Z", ["f1"]], ["200 N −Z", ["f2"]],
  ]);
});

it("says whether a hot spot marks the peak or only the centre of its region", () => {
  const cluster = { id: "cluster_001", location: { x: 1, y: 2, z: 3 }, magnitude: { value: 8.7955, unit: "MPa" } };
  const items = hotspotItems({
    field: "stress", clusters: [cluster, { ...cluster, peak_location: { x: 30, y: 2.5, z: 37 } }],
  } as unknown as FieldRegionsDocument, brep);
  expect(items[0]).toMatchObject({ point: [1, 2, 3], detail: "stress region centre at (1.0, 2.0, 3.0) mm" });
  expect(items[1]).toMatchObject({ point: [30, 2.5, 37], detail: "stress peak at (30.0, 2.5, 37.0) mm" });
});

it("hands over exact objects, units, load case and limits", () => {
  const [plate] = partNodes(brep);
  const [load] = setupItems(setupFromSummary(cae, brep));
  const task = {
    projectId: "p1", projectName: "Bracket", goal: " Cut stress by 30% ", selection: [plate.item, plate.faces[0], load],
    selectionRevision: { projectId: "p1", geometryId: "g1", revisionId: "r1" },
    scope: "selection" as const, keepSetup: true, loadCase: "load_case_001",
  };
  const text = agentTaskText(task);
  expect(text).toContain("Goal: Cut stress by 30%\nProject: Bracket (project_id: p1)\nUnits: mm, N, MPa. Load case: load_case_001.");
  expect(text).toContain("- part base_plate @group:feat_1 (2 faces)");
  expect(text).toContain("- face @face:f1 (plane · 9,600 mm² · faces +Z)");
  expect(text).toContain("- load 500 N −Z load_001 (top · f1 · load_001)");
  expect(text).toContain("Scope for authorized edits: Only the selection.");
  expect(text).toContain("Keep the loads, supports and material as they are.");
  expect(text).toContain("geometry_id: g1, revision_id: r1");
  expect(text).toContain("Before resolving pointers, verify both geometry_id and revision_id against aieng_agent_context");
  expect(text).toContain("Without a live selection, matching explicit copied references may be checked for read-only measurement");
  expect(text).toContain("Follow the goal and required approvals");
  expect(text).toContain("Confirm one plan before modeling changes.");
  expect(text).toContain("read-only cad_validate_subpart (thumbnail=true) needs no plan confirmation and authorizes no changes.");

  // "Only the selection" means nothing without one.
  const open = agentTaskText({ ...task, selection: [], keepSetup: false, loadCase: null });
  expect(open).toContain("Scope for authorized edits: Anything in the model.");
  expect(open).not.toContain("Keep the loads");
  expect(open).not.toMatch(/geometry_id|revision_id|Selection at copy time/);
  expect(open).toContain("aieng_agent_readme, then aieng_list_projects, then aieng_agent_context with the project_id above");
  expect(open).not.toContain("aieng.agent_context");
});

it.each([
  null,
  { projectId: "other", geometryId: "g1", revisionId: "r1" },
  { projectId: "p1", geometryId: null, revisionId: "r1" },
  { projectId: "p1", geometryId: "g1", revisionId: "" },
])("requires clarification for unverified selection identity %j", (selectionRevision) => {
  const text = agentTaskText({
    projectId: "p1", projectName: "Bracket", goal: "Measure", selection: [partNodes(brep)[0].faces[0]],
    selectionRevision, scope: "selection", keepSetup: false, loadCase: null,
  });
  expect(text).toContain("Selection at copy time: unverified");
  expect(text).not.toMatch(/geometry_id:|revision_id:/);
  expect(text).toContain("Stop and clarify stale, unverified or conflicting targets");
});
