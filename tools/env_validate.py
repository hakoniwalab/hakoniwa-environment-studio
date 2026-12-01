#!/usr/bin/env python3
"""Check an Environment Recipe as a physical world with MuJoCo (#6).

The validation world (env_generate.environment_mjcf(validation=True): objects
as free bodies, fixed boundary boxes just outside the edges) is compiled and
evaluated once with mj_forward, and its contacts are read:

  object - object     overlap        two objects penetrate each other
  object - boundary   outside        an object reaches outside the environment
  object - terrain    below_terrain  an object reaches into the ground; for a road_ribbon,
                                     the ground stands above its driving surface (a ribbon's
                                     columns are slabs, and ground inside a slab under its top
                                     is not a defect a vehicle meets)
  compile failure     compile_error  MuJoCo cannot load the generated world

A contact up to the tolerance (1 mm) is touching, which is fine. Problems come
back as diagnostics (env_diagnostics.py): path objects[i], the depth in metres
as `actual`, and for an overlap the other object in `related`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import env_generate  # noqa: E402
import env_rules  # noqa: E402
import env_schema  # noqa: E402
from env_diagnostics import Collector, DiagnosticError  # noqa: E402

TOLERANCE_M = env_rules.TOLERANCE_M  # see env_rules.py
EPSILON_M = env_rules.EPSILON_M


def _mujoco():
    import mujoco  # imported here so the schema tools work without MuJoCo

    return mujoco


def available() -> bool:
    try:
        _mujoco()
    except ModuleNotFoundError:
        return False
    return True


def _cross(u, v):
    return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])


def _segment_distance(point, a, b) -> float:
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    u = 0.0 if length2 < 1e-30 else max(0.0, min(1.0, ((point[0] - ax) * dx + (point[1] - ay) * dy) / length2))
    return ((point[0] - ax - u * dx) ** 2 + (point[1] - ay - u * dy) ** 2) ** 0.5


def solid_top_at(solid, x: float, y: float, rim_m: float = 0.5) -> float | None:
    """The top of a convex solid (object frame) right above (x, y).

    The top is made of the faces that look up (unit normal z > 0.3); the one whose outline
    holds (x, y) seen from above gives the height. Within rim_m outside the top, the nearest
    top face's plane is read; farther out, None."""
    vertices, faces = solid.vertices, solid.faces
    if not vertices or not faces:
        return None
    centre = tuple(sum(v[k] for v in vertices) / len(vertices) for k in range(3))
    heights = []
    nearest = None  # (how far outside, height on the triangle's plane)
    for face in faces:
        for i in range(1, len(face) - 1):
            a, b, c = (vertices[index] for index in (face[0], face[i], face[i + 1]))
            normal = _cross(tuple(b[k] - a[k] for k in range(3)), tuple(c[k] - a[k] for k in range(3)))
            if sum(normal[k] * (centre[k] - a[k]) for k in range(3)) > 0:
                normal = tuple(-value for value in normal)
            length = sum(value * value for value in normal) ** 0.5
            if length < 1e-15 or normal[2] / length <= 0.3:
                continue
            # barycentric coordinates of (x, y) in the triangle seen from above
            det = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
            if abs(det) < 1e-15:
                continue
            l1 = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / det
            l2 = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / det
            l3 = 1 - l1 - l2
            height = l1 * a[2] + l2 * b[2] + l3 * c[2]
            if min(l1, l2, l3) >= -1e-6:
                heights.append(height)
            else:
                # A contact sits midway between two surfaces, so on a column's rim it can fall
                # just outside the top seen from above: read the nearest top face's plane there.
                outside = max(_segment_distance((x, y), a, b), 0.0)
                outside = min(outside, _segment_distance((x, y), b, c), _segment_distance((x, y), c, a))
                if nearest is None or outside < nearest[0]:
                    nearest = (outside, height)
    if heights:
        return max(heights)
    if nearest is not None and nearest[0] <= rim_m:
        return nearest[1]
    return None


def ribbon_ground_rise(solid, contact_xyz, depth: float) -> float | None:
    """How far the ground stands above a road_ribbon column's top at a terrain contact.

    The contact point is midway between the two penetrating surfaces, so the ground's surface
    is depth / 2 above it. Negative or zero: the ground stays inside the slab, under the driving
    surface. None when the column's top cannot be found (the plain depth then applies)."""
    top = solid_top_at(solid, contact_xyz[0], contact_xyz[1])
    if top is None:
        return None
    return contact_xyz[2] + depth / 2 - top


def check(recipe: env_schema.Recipe, tolerance_m: float = TOLERANCE_M) -> list:
    """The physical problems of a resolved Recipe, as diagnostics."""
    mujoco = _mujoco()
    problems = Collector()
    try:
        model = mujoco.MjModel.from_xml_string(env_generate.environment_mjcf(recipe, validation=True))
    except ValueError as exc:
        problems.add("", "compile_error", f"MuJoCo cannot load the generated world: {exc}", actual=str(exc))
        return problems.items
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    index = {obj.id: position for position, obj in enumerate(recipe.objects)}
    by_id = {obj.id: obj for obj in recipe.objects}
    solids = {(obj.id, solid.name): solid for obj in recipe.objects if obj.type == "road_ribbon"
              for solid in obj.solids}
    names = [mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, geom) or "" for geom in range(model.ngeom)]
    overlaps: dict[tuple[str, str], float] = {}
    outside: dict[tuple[str, str], float] = {}
    sunk: dict[str, float] = {}
    above_surface: set[str] = set()
    for number in range(data.ncon):
        contact = data.contact[number]
        depth = -contact.dist
        if depth <= tolerance_m + EPSILON_M:
            continue
        first, second = names[contact.geom1], names[contact.geom2]
        objects = [env_generate.geom_object(name) for name in (first, second) if name.startswith(env_generate.GEOM_PREFIX)]
        others = [name for name in (first, second) if not name.startswith(env_generate.GEOM_PREFIX)]
        if len(objects) == 2:
            key = tuple(sorted(objects, key=index.get))
            overlaps[key] = max(overlaps.get(key, 0.0), depth)
        elif len(objects) == 1 and others[0].startswith(env_generate.BOUNDARY_PREFIX):
            key = (objects[0], others[0].removeprefix(env_generate.BOUNDARY_PREFIX))
            outside[key] = max(outside.get(key, 0.0), depth)
        elif len(objects) == 1 and others[0] == env_generate.TERRAIN_GEOM:
            obj = by_id.get(objects[0])
            pose = getattr(obj, "pose", None)
            if obj is not None and obj.type == "road_ribbon" and pose is not None and not any(
                    getattr(pose, key, 0.0) for key in ("x_m", "y_m", "z_m", "yaw_deg", "roll_deg", "pitch_deg")):
                geom_name = first if first.startswith(env_generate.GEOM_PREFIX) else second
                solid = solids.get((objects[0], geom_name.rsplit("/", 1)[1]))
                # MuJoCo's world is NWU (x north, y west); the ribbon's solids are Recipe ENU.
                north, west, up = (float(value) for value in contact.pos)
                rise = ribbon_ground_rise(solid, (-west, north, up), depth) if solid is not None else None
                if rise is not None:
                    if rise <= tolerance_m + EPSILON_M:
                        continue
                    depth = rise
                    above_surface.add(objects[0])
            sunk[objects[0]] = max(sunk.get(objects[0], 0.0), depth)
    # An object wholly beyond an edge touches no boundary box: its outline tells.
    half_east, half_north = recipe.terrain.half_east, recipe.terrain.half_north
    for obj in recipe.objects:
        xs, ys = zip(*env_schema.footprint(obj))
        for edge, beyond, reach in (("east", min(xs) - half_east, max(xs) - half_east),
                                    ("west", -half_east - max(xs), -half_east - min(xs)),
                                    ("north", min(ys) - half_north, max(ys) - half_north),
                                    ("south", -half_north - max(ys), -half_north - min(ys))):
            if beyond > 0:
                outside[(obj.id, edge)] = max(outside.get((obj.id, edge), 0.0), reach)
    expected = f"<= {tolerance_m} m"
    for (a, b), depth in sorted(overlaps.items(), key=lambda entry: (index[entry[0][0]], index[entry[0][1]])):
        problems.add(f"objects[{index[a]}]", "overlap", f"{a} and {b} penetrate each other by {depth * 1000:.0f} mm",
                     expected=expected, actual=round(depth, 4), related=(f"objects[{index[b]}]",))
    for (obj, edge), depth in sorted(outside.items(), key=lambda entry: index[entry[0][0]]):
        problems.add(f"objects[{index[obj]}]", "outside",
                     f"{obj} reaches {depth * 1000:.0f} mm outside the {edge} edge", expected=expected,
                     actual={"edge": edge, "depth_m": round(depth, 4)})
    for obj, depth in sorted(sunk.items(), key=lambda entry: index[entry[0]]):
        reason = (f"the ground stands {depth * 1000:.0f} mm above {obj}'s road surface" if obj in above_surface
                  else f"{obj} reaches {depth * 1000:.0f} mm into the ground")
        problems.add(f"objects[{index[obj]}]", "below_terrain", reason,
                     expected=expected, actual=round(depth, 4))
    return problems.items


def validate(recipe: env_schema.Recipe, tolerance_m: float = TOLERANCE_M) -> dict:
    diagnostics = [item.as_json() for item in check(recipe, tolerance_m)]
    return {"ok": not any(item["severity"] == "error" for item in diagnostics), "tolerance_m": tolerance_m,
            "diagnostics": diagnostics}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("recipe", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = validate(env_schema.load_recipe(args.recipe))
    except DiagnosticError as error:
        result = {"ok": False, "diagnostics": [item.as_json() for item in error.diagnostics]}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for item in result["diagnostics"]:
            print(f"NG  {item['path']}: {item['reason']}")
        if result["ok"]:
            print("OK  重なり・はみ出し・地面へのめり込みはありません（MuJoCo、許容 1 mm）")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
