// Problems of a layout, for the list under the plan and the red outlines: the
// quick in-browser check (web/geometry.js), then the server's diagnostics
// (schema, then MuJoCo) once they cover the layout on screen.

import { el } from "./dom.js";
import { checkLayout } from "./geometry.js";

const EDGE_NAMES = { north: "北", south: "南", east: "東", west: "西" };
const GROUP_LABELS = {
  outside: "環境の外にはみ出しています",
  overlap: "部品同士が重なっています",
  below_terrain: "地面にめり込んでいます",
};

function problem(kind, line, ids = [], depthMm = null) {
  return { kind, line, ids, depthMm };
}

// {outside: Set, overlapping: Set, lines: [text]} from the quick check (flat
// ground, roads left out: approximate until the server answers).
export function quickProblems(views, area) {
  const check = checkLayout(views, area);
  const entries = [
    ...check.outside.map((id) => problem("outside", `${id} が環境の外にはみ出しています`, [id])),
    ...check.overlaps.map((pair) => problem("overlap",
      `${pair.a} と ${pair.b} が ${Math.round(pair.depth * 1000)} mm 重なっています`,
      [pair.a, pair.b], Math.round(pair.depth * 1000))),
  ];
  return {
    outside: new Set(check.outside), overlapping: new Set(check.overlaps.flatMap((pair) => [pair.a, pair.b])),
    entries, lines: entries.map((entry) => entry.line),
  };
}

// The object an objects[i] path points at (diagnostics use the Recipe's paths).
export function objectAt(objects, path) {
  const match = /^objects\[(\d+)\]/.exec(path || "");
  return match ? objects[Number(match[1])] : null;
}

// The same shape from the server's answer ({stage, diagnostics}).
export function fromServer(result, objects) {
  const outside = new Set();
  const overlapping = new Set();
  const entries = result.diagnostics.filter((item) => item.severity !== "warning").map((item) => {
    const obj = objectAt(objects, item.path);
    const other = objectAt(objects, item.related?.[0]);
    const depth = (value) => Math.round(value * 1000);
    if (item.code === "overlap" && obj && other) {
      overlapping.add(obj.id).add(other.id);
      const depthMm = depth(item.actual);
      return problem(item.code, `${obj.id} と ${other.id} が ${depthMm} mm 重なっています`,
        [obj.id, other.id], depthMm);
    }
    if (item.code === "outside" && obj) {
      outside.add(obj.id);
      const depthMm = depth(item.actual.depth_m);
      return problem(item.code,
        `${obj.id} が${EDGE_NAMES[item.actual.edge] || item.actual.edge}の端から ${depthMm} mm はみ出しています`,
        [obj.id], depthMm);
    }
    if (item.code === "below_terrain" && obj) {
      overlapping.add(obj.id);
      const depthMm = depth(item.actual);
      return problem(item.code, `${obj.id} が地面に ${depthMm} mm めり込んでいます`, [obj.id], depthMm);
    }
    if (obj) overlapping.add(obj.id);
    return problem(item.code || "other", `${item.path}: ${item.reason}`, obj ? [obj.id] : []);
  });
  return { outside, overlapping, entries, lines: entries.map((entry) => entry.line), stage: result.stage };
}

// Turn individual diagnostics into one closed row per kind. Kept independent
// of the DOM so the grouping can be checked with Node.js too.
export function groupProblems(problems) {
  const grouped = new Map();
  for (const entry of problems.entries || []) {
    if (!grouped.has(entry.kind)) grouped.set(entry.kind, {
      kind: entry.kind,
      label: GROUP_LABELS[entry.kind] || `検査結果（${entry.kind}）`,
      entries: [],
      maxMm: null,
    });
    const group = grouped.get(entry.kind);
    group.entries.push(entry);
    if (Number.isFinite(entry.depthMm)) group.maxMm = Math.max(group.maxMm ?? -Infinity, entry.depthMm);
  }
  return [...grouped.values()];
}

function selectableRow(entry, onSelect) {
  const attributes = entry.ids.length && onSelect ? {
    class: "problem-row", role: "button", tabindex: "0",
    onclick: () => onSelect(entry.ids),
    onkeydown: (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      onSelect(entry.ids);
    },
  } : {};
  return el("li", attributes, entry.line);
}

// The list: a verdict (by whom it was checked), then one collapsible row per
// problem kind. Opening it reveals the original, unchanged diagnostic lines.
export function renderProblems(host, problems, byServer, hasObjects, onSelect = null) {
  const source = byServer ? (problems.stage === "schema" ? "スキーマ" : "MuJoCo") : "簡易チェック・MuJoCo 検証中";
  const groups = groupProblems(problems).map((group) => {
    const maximum = group.maxMm === null ? "" : `（最大 ${group.maxMm} mm）`;
    const title = `${group.label} ${group.entries.length} 件${maximum}`;
    return el("li", { class: "problem-group" }, el("details", {},
      el("summary", {}, title),
      el("ul", {}, group.entries.map((entry) => selectableRow(entry, onSelect)))));
  });
  const summary = groups.length
    ? el("li", { class: "summary" }, `NG（${source}）`)
    : el("li", { class: "ok" }, hasObjects ? `OK：重なり・はみ出し・地面へのめり込みはありません（${source}）` : "");
  host.replaceChildren(summary, ...groups);
}
