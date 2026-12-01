// Checks web/problems.js (run by tests/test_env_studio.py when Node.js is present).
import assert from "node:assert/strict";
import { fromServer, groupProblems, objectAt, quickProblems } from "../web/problems.js";

const objects = [{ id: "a" }, { id: "b" }, { id: "c" }];
assert.equal(objectAt(objects, "objects[1].pose.x_m").id, "b");
assert.equal(objectAt(objects, "size_m.east"), null);

// Server diagnostics name the objects they are about (by their objects[i] paths).
const problems = fromServer({ stage: "physics", diagnostics: [
  { severity: "error", code: "overlap", path: "objects[0]", related: ["objects[2]"], actual: 0.0213 },
  { severity: "error", code: "outside", path: "objects[1]", actual: { edge: "east", depth_m: 0.5 } },
  { severity: "error", code: "below_terrain", path: "objects[2]", actual: 0.003 },
  { severity: "warning", code: "physics_skipped", path: "" },
  { severity: "error", code: "unknown_reference", path: "objects[1].item", reason: "not an object item" },
] }, objects);
assert.deepEqual([...problems.overlapping].sort(), ["a", "b", "c"]);
assert.deepEqual([...problems.outside], ["b"]);
assert.deepEqual(problems.lines, [
  "a と c が 21 mm 重なっています",
  "b が東の端から 500 mm はみ出しています",
  "c が地面に 3 mm めり込んでいます",
  "objects[1].item: not an object item",
]);
const grouped = groupProblems(problems);
assert.deepEqual(grouped.map(({ kind, label, entries, maxMm }) => ({ kind, label, count: entries.length, maxMm })), [
  { kind: "overlap", label: "部品同士が重なっています", count: 1, maxMm: 21 },
  { kind: "outside", label: "環境の外にはみ出しています", count: 1, maxMm: 500 },
  { kind: "below_terrain", label: "地面にめり込んでいます", count: 1, maxMm: 3 },
  { kind: "unknown_reference", label: "検査結果（unknown_reference）", count: 1, maxMm: null },
]);
assert.deepEqual(grouped[0].entries[0].ids, ["a", "c"]);

// Many diagnostics of one kind become one closed row, with their largest depth.
const many = groupProblems({ entries: [
  { kind: "outside", line: "road-1 が東の端から 300 mm はみ出しています", ids: ["road-1"], depthMm: 300 },
  { kind: "outside", line: "road-2 が西の端から 2824 mm はみ出しています", ids: ["road-2"], depthMm: 2824 },
  { kind: "outside", line: "road-3 が北の端から 80 mm はみ出しています", ids: ["road-3"], depthMm: 80 },
] });
assert.equal(many.length, 1);
assert.deepEqual([many[0].entries.length, many[0].maxMm], [3, 2824]);

// The quick check leaves roads (the surface layer) out.
const box = (id, x, layer = "object") => ({ id, x, y: 0, yaw: 0, width: 1, depth: 1, layer });
const quick = quickProblems([box("a", 0), box("b", 0.5), box("road", 0.2, "surface")], { minX: -5, maxX: 5, minY: -5, maxY: 5 });
assert.deepEqual([...quick.overlapping].sort(), ["a", "b"]);
console.log("problems OK");
