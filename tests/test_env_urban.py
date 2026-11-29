"""Exporting a Recipe as a hakoniwa-urban-mobility World (tools/env_urban.py):
the City World job layout, the World MJCF in the Studio and Urban's shared NWU
frame, the terrain as Urban reads it, the collider view, the
receipt, Urban's own check when Urban is next to the Studio, and registering.
Skipped without MuJoCo (the checks compile the worlds)."""

import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import env_citygml  # noqa: E402
import env_generate  # noqa: E402
import env_schema  # noqa: E402
import env_urban  # noqa: E402
import env_validate  # noqa: E402

try:
    import trimesh  # noqa: F401
    READY = env_validate.available()
except ImportError:
    READY = False

def compiled(xml: str | None = None, path: Path | None = None):
    import mujoco

    model = mujoco.MjModel.from_xml_path(str(path)) if path else mujoco.MjModel.from_xml_string(xml)
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    return model, data


def geoms(model) -> dict:
    import mujoco

    return {mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, index) or "": index for index in range(model.ngeom)}


@unittest.skipUnless(READY, "MuJoCo or trimesh is not installed")
class UrbanExportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def export(self, recipe: Path):
        result = env_urban.export(recipe, self.dir / recipe.stem)
        return result, json.loads(Path(result["receipt"]).read_text(encoding="utf-8"))

    def assert_same_world(self, recipe_path: Path, mjcf: Path):
        """Every colliding geom has the same NWU pose in standalone and Urban MJCF."""
        import numpy

        recipe = env_schema.load_recipe(recipe_path)
        studio_model, studio_data = compiled(env_generate.environment_mjcf(recipe))
        urban_model, urban_data = compiled(path=mjcf)
        theirs = geoms(urban_model)
        checked = 0
        for name, index in geoms(studio_model).items():
            if name == env_generate.TERRAIN_GEOM:
                continue
            if not (studio_model.geom_contype[index] or studio_model.geom_conaffinity[index]):
                self.assertNotIn(name, theirs)  # visual only: the GLB's
                continue
            other = theirs[name]
            self.assertTrue(numpy.allclose(studio_data.geom_xpos[index], urban_data.geom_xpos[other], atol=1e-9), name)
            self.assertTrue(numpy.allclose(studio_data.geom_xmat[index].reshape(3, 3),
                                           urban_data.geom_xmat[other].reshape(3, 3), atol=1e-9), name)
            checked += 1
        return recipe, studio_model, urban_model, checked

    def test_a_course_on_flat_ground_becomes_a_plain_world(self):
        path = ROOT / "recipes/examples/car-test-course.yaml"
        result, receipt = self.export(path)
        job = Path(result["job"])
        for part in ("build/world/city-world.xml", "build/world/city-world.glb", "build/components/terrain/terrain.hf",
                     "build/components/terrain/terrain-receipt.json", "viewer/city-world-colliders.glb",
                     "viewer/city-world-colliders-receipt.json", "viewer/city-world.glb"):
            self.assertTrue((job / part).is_file(), part)
        self.assertEqual((receipt["kind"], receipt["coordinate_frame"]["origin"]["latitude"]), ("plain", 0.0))
        self.assertNotIn("horizontal_projection", receipt["coordinate_frame"])
        self.assertEqual(receipt["coordinate_frame"]["coordinate_systems"],
                         {"mjcf": "X=North,Y=-East,Z=Up", "glb": "X=East,Y=Up,Z=-North"})
        self.assertEqual(receipt["coordinate_frame"]["half_extent_m"], {"north_south": 20.0, "east_west": 15.0})
        recipe = env_schema.load_recipe(path)
        self.assertEqual(receipt["producer"]["fingerprint"], env_generate.fingerprint(recipe))
        self.assertEqual(receipt["producer"]["recipe"], str(path))
        self.assertEqual(json.loads((job / "job.json").read_text(encoding="utf-8"))["source"]["path"], str(path))
        self.assertEqual(env_urban.exported(job.parent)[str(path)]["job"], str(job))
        # Only size / asset / worldbody, and no angle a compiler setting could read.
        root = ET.parse(job / "build/world/city-world.xml").getroot()
        self.assertEqual({element.tag for element in root}, {"asset", "worldbody"})
        self.assertFalse([element for element in root.iter() if "euler" in element.attrib or "axisangle" in element.attrib])
        self.assertFalse(list(root.iter("light")))  # the vehicles bring the lighting
        _recipe, _studio, urban_model, checked = self.assert_same_world(path, job / "build/world/city-world.xml")
        self.assertGreater(checked, 10)
        self.assertEqual(urban_model.hfield_nrow[0], 2)  # the flat ground as an hfield
        # The job was written next to its place and moved in whole; job.json names it.
        self.assertFalse(job.with_name(job.name + ".partial").exists())
        self.assertEqual(json.loads((job / "job.json").read_text(encoding="utf-8"))["title"], recipe.name)
        self.assertNotIn(".partial", (job / "build/world/city-world-receipt.json").read_text(encoding="utf-8"))
        problems = urban_contract_errors(job / "build/world/city-world-receipt.json")
        if problems is not None:  # urban-mobility's own check of the format, when it is next to the Studio
            self.assertEqual(problems, [])

    def test_receipts_follow_the_job_and_relative_recipe_after_a_move(self):
        delivery = self.dir / "delivery"
        recipe = delivery / "recipes/examples/course.yaml"
        recipe.parent.mkdir(parents=True)
        shutil.copytree(ROOT / "catalogs/starter", delivery / "catalogs/starter")
        shutil.copy2(ROOT / "recipes/examples/car-test-course.yaml", recipe)
        result = env_urban.export(Path(os.path.relpath(recipe)), delivery / "jobs/course")
        moved = delivery.rename(self.dir / "elsewhere")
        job = moved / "jobs/course"
        receipt_path = job / "build/world/city-world-receipt.json"
        terrain_receipt = job / "build/components/terrain/terrain-receipt.json"
        collider_receipt = job / "viewer/city-world-colliders-receipt.json"

        def check_file(path, value, expected, sha256=None):
            self.assertEqual(value, expected)
            self.assertFalse(Path(value).is_absolute())
            self.assertNotIn("\\", value)
            target = path.parent / value
            self.assertTrue(target.is_file(), target)
            if sha256:
                self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), sha256)
            return target

        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        self.assertEqual(receipt["world_frame"], ".")
        self.assertEqual(receipt["producer"]["fingerprint"], result["fingerprint"])
        for key, name in (("mjcf", "city-world.xml"), ("glb", "city-world.glb")):
            check_file(receipt_path, receipt[key]["path"], name, receipt[key]["sha256"])
        check_file(receipt_path, receipt["components"]["terrain_xml"], "../components/terrain/terrain.xml")
        check_file(receipt_path, receipt["producer"]["recipe"], "../../../../recipes/examples/course.yaml")
        terrain = json.loads(terrain_receipt.read_text(encoding="utf-8"))
        check_file(terrain_receipt, terrain["hfield"]["path"], "terrain.hf", terrain["hfield"]["sha256"])
        check_file(terrain_receipt, terrain["mjcf"], "terrain.xml")
        collider = json.loads(collider_receipt.read_text(encoding="utf-8"))
        check_file(collider_receipt, collider["source_mjcf"], "../build/world/city-world.xml")
        output = collider["output"]
        check_file(collider_receipt, output["path"], "city-world-colliders.glb", output["sha256"])
        info = json.loads((job / "job.json").read_text(encoding="utf-8"))
        check_file(job / "job.json", info["source"]["path"], "../../recipes/examples/course.yaml")
        self.assertEqual(env_urban.exported(job.parent)[str(moved / "recipes/examples/course.yaml")]["job"], str(job))
        self.assertTrue(env_citygml.envsim_outputs(job / "build")["terrain"]["hf"].is_file())
        compiled(path=receipt_path.parent / receipt["mjcf"]["path"])
        problems = urban_contract_errors(receipt_path)
        if problems is not None:
            self.assertEqual(problems, [])

    def test_every_urban_geom_keeps_the_current_main_branch_pose(self):
        """Golden poses generated by main@81c171e for car-test-course."""
        path = ROOT / "recipes/examples/car-test-course.yaml"
        result, _receipt = self.export(path)
        model, data = compiled(path=Path(result["job"]) / "build/world/city-world.xml")

        def stable(value):
            value = float(value)
            return 0.0 if abs(value) < 5e-10 else round(value, 9)

        poses = []
        for name, index in geoms(model).items():
            poses.append([name, *map(stable, data.geom_xpos[index]), *map(stable, data.geom_xmat[index])])
        digest = hashlib.sha256(json.dumps(poses, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(len(poses), 29)
        self.assertEqual(digest, "de893eabcd3105f8c2ef0cbdf04ce67b5441bd6f82283ffdbed5b14ab463825e")

    def test_hills_keep_their_heights_and_their_cells(self):
        import numpy

        path = ROOT / "recipes/examples/hills-field.yaml"
        result, _receipt = self.export(path)
        mjcf = Path(result["job"]) / "build/world/city-world.xml"
        recipe, studio_model, urban_model, _checked = self.assert_same_world(path, mjcf)
        # The same grid, laid out the same way (the same diagonals), as a file Urban reads.
        self.assertTrue(numpy.allclose(studio_model.hfield_data, urban_model.hfield_data, atol=1e-6))
        self.assertTrue(numpy.allclose(studio_model.hfield_size, urban_model.hfield_size))
        terrain_receipt = json.loads((Path(result["job"]) / "build/components/terrain/terrain-receipt.json").read_text(encoding="utf-8"))
        raw = (Path(result["job"]) / "build/components/terrain" / terrain_receipt["hfield"]["path"]).read_bytes()
        nrow, ncol = int.from_bytes(raw[:4], "little"), int.from_bytes(raw[4:8], "little")
        self.assertEqual((nrow, ncol), (recipe.terrain.ncol, recipe.terrain.nrow))
        self.assertAlmostEqual(terrain_receipt["maximum_altitude_m"], recipe.terrain.max_height_m, places=5)




def urban_contract_errors(receipt: Path) -> list | None:
    """urban-mobility's own check of a City World job (its tools/city_world_job.py),
    when it is next to the Studio: the format the Studio writes is urban's."""
    urban = Path(os.environ.get("HAKONIWA_URBAN_MOBILITY_ROOT", ROOT.parent / "hakoniwa-urban-mobility"))
    tools = urban / "tools"
    if not (tools / "city_world_job.py").is_file():
        return None
    sys.path.insert(0, str(tools))
    try:
        import city_world_job
    except SystemExit:  # urban-mobility needs the Business Pack Workspace
        return None
    finally:
        sys.path.remove(str(tools))
    _job, problems = city_world_job.check(receipt, workspace=ROOT.parent)
    return [problem.as_json() for problem in problems if problem.severity == "error"]

class ReceiptReadTest(unittest.TestCase):
    def test_citygml_reads_relative_and_legacy_absolute_component_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            build = Path(directory).resolve() / "build"
            world = build / "world"
            components = build / "components"
            terrain = components / "terrain"
            roads = components / "roads"
            for folder in (world, terrain, roads):
                folder.mkdir(parents=True)
            paths = (terrain / "terrain.xml", terrain / "grid.hf", roads / "roads.xml", roads / "roads.glb")
            for path in paths:
                path.write_bytes(b"fixture")
            for legacy in (False, True):
                with self.subTest(legacy=legacy):
                    def reference(path, base):
                        return str(path) if legacy else Path(os.path.relpath(path, base)).as_posix()

                    (world / "city-world-receipt.json").write_text(json.dumps({"components": {
                        "terrain_xml": reference(paths[0], world), "buildings_xml": reference(paths[2], world),
                        "extra_mjcf": [reference(paths[2], world)],
                        "glb_geometry_counts": {reference(paths[3], world): 1},
                    }}), encoding="utf-8")
                    (terrain / "terrain-receipt.json").write_text(
                        json.dumps({"hfield": {"path": reference(paths[1], terrain)}}), encoding="utf-8")
                    outputs = env_citygml.envsim_outputs(build)
                    self.assertEqual(outputs["terrain"]["hf"].resolve(), paths[1])
                    self.assertEqual(outputs["buildings_xml"].resolve(), paths[2])
                    self.assertEqual(outputs["layers"]["roads"], {"xml": paths[2], "glb": paths[3]})


class CityWorldExportTest(unittest.TestCase):
    """An Envsim City World build written to the export folder as it is (a
    small job naming the build's files), listed, and removed."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name).resolve()
        self.build = self.dir / "city-worlds/sapporo/build"
        (self.build / "world").mkdir(parents=True)
        (self.build / "world/city-world.xml").write_text("<mujoco/>", encoding="utf-8")
        (self.build / "world/city-world-receipt.json").write_text(
            json.dumps({"mjcf": {"path": str(self.build / "world/city-world.xml")}}), encoding="utf-8")
        (self.build / "city-world-lod1.json").write_text("{}", encoding="utf-8")
        (self.build.parent / "viewer").mkdir()
        (self.build.parent / "viewer/city-world-colliders.glb").write_bytes(b"glTF")
        self.exports = self.dir / "urban-studio-cities"

    def test_the_envsim_projection_is_preserved_byte_for_byte(self):
        source = self.build / "world/city-world-receipt.json"
        data = json.loads(source.read_text(encoding="utf-8"))
        data["coordinate_frame"] = {"horizontal_projection": {
            "type": "local_enu", "source_crs": "EPSG:6697",
            "semi_major_m": 6378137.0, "inverse_flattening": 298.257222101,
        }}
        source.write_text(json.dumps(data, indent=2), encoding="utf-8")
        result = env_urban.export_city_world(self.build, self.exports)
        self.assertEqual(Path(result["receipt"]).read_bytes(), source.read_bytes())

    def test_a_city_world_is_written_as_a_small_job_and_removed(self):
        result = env_urban.export_city_world(self.build, self.exports, title="札幌")
        job = self.exports / "sapporo"
        self.assertEqual((result["id"], result["job"]), ("sapporo", str(job)))
        for part in ("build/world/city-world-receipt.json", "build/city-world-lod1.json",
                     "viewer/city-world-colliders.glb", "job.json"):
            self.assertTrue((job / part).is_file(), part)
        # The receipt still names the build's MJCF: the job is small.
        receipt = json.loads((job / "build/world/city-world-receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["mjcf"]["path"], str(self.build / "world/city-world.xml"))
        self.assertFalse((job / "build/world/city-world.xml").exists())
        self.assertFalse((self.exports / "sapporo.partial").exists())
        listed = env_urban.exported(self.exports)
        self.assertEqual(listed[str(self.build)], {"id": "sapporo", "title": "札幌", "job": str(job)})
        # Written again: replaced in place.
        env_urban.export_city_world(self.build, self.exports, title="札幌 2")
        self.assertEqual(env_urban.exported(self.exports)[str(self.build)]["title"], "札幌 2")
        env_urban.remove_export(self.exports, "sapporo")
        self.assertFalse(job.exists())
        self.assertTrue((self.build / "world/city-world-receipt.json").is_file())  # the build stays
        self.assertEqual(env_urban.exported(self.exports), {})

    def test_only_a_job_this_studio_wrote_can_be_removed(self):
        (self.exports / "other").mkdir(parents=True)
        with self.assertRaisesRegex(env_urban.ExportError, "no job other"):
            env_urban.remove_export(self.exports, "other")
        self.assertTrue((self.exports / "other").is_dir())

    def test_a_build_without_a_city_world_or_collider_view_is_refused(self):
        with self.assertRaisesRegex(env_urban.ExportError, "not a City World build"):
            env_urban.export_city_world(self.dir / "city-worlds/none/build", self.exports)
        (self.build.parent / "viewer/city-world-colliders.glb").unlink()
        with self.assertRaisesRegex(env_urban.ExportError, "no collider view"):
            env_urban.export_city_world(self.build, self.exports)


@unittest.skipUnless(READY, "MuJoCo or trimesh is not installed")
class UrbanExportOfACityWorldTest(unittest.TestCase):
    """An imported City World (Envsim's outputs passed through) exports as Envsim's world."""

    def test_it_is_envsims_world_again(self):
        import numpy

        import env_citygml
        import test_env_passthrough as passthrough

        if not passthrough.READY:
            self.skipTest("hakoniwa-envsim is not available")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build, _info = passthrough.make_build(root)
            recipe_path = root / "recipes/city.yaml"
            recipe, _report = env_citygml.convert_build(build, recipe_path=recipe_path, catalog=passthrough.fixtures.CATALOG)
            env_citygml.write_recipe(recipe, recipe_path)
            definition = "+proj=tmerc +lat_0=35.689245 +lon_0=139.690808 +ellps=GRS80 +units=m"
            placement = {"east_m": 0, "north_m": 0, "yaw_deg": 0}
            recipe_path.with_suffix(".roads.json").write_text(json.dumps({
                "geo": {"provider": "OpenDRIVE", "projection": definition},
                "opendrive_import": {"source_to_environment": placement},
            }), encoding="utf-8")
            result = env_urban.export(recipe_path, root / "urban/city")
            receipt = json.loads(Path(result["receipt"]).read_text(encoding="utf-8"))
            self.assertEqual(receipt["kind"], "city")
            frame = receipt["coordinate_frame"]
            self.assertEqual(frame["horizontal_projection"], {
                "type": "local_enu", "source_crs": "EPSG:4326",
                "semi_major_m": 6378137.0, "inverse_flattening": 298.257223563,
            })
            self.assertEqual(frame["road_projection"], {
                "type": "proj4", "definition": definition, "source_to_environment": placement,
            })
            envsim_model, envsim_data = compiled(path=build / "world/city-world.xml")
            urban_model, urban_data = compiled(path=Path(result["receipt"]).parent / receipt["mjcf"]["path"])
            ours = {name.split("/", 1)[-1]: index for name, index in geoms(urban_model).items()}
            for name, index in geoms(envsim_model).items():
                other = ours[env_generate.TERRAIN_GEOM if name == "plateau_ground" else name]
                self.assertTrue(numpy.allclose(envsim_data.geom_xpos[index], urban_data.geom_xpos[other], atol=1e-9), name)
                self.assertTrue(numpy.allclose(envsim_data.geom_xmat[index], urban_data.geom_xmat[other], atol=1e-9), name)
            self.assertTrue(numpy.array_equal(envsim_model.hfield_data, urban_model.hfield_data))


@unittest.skipUnless(READY, "MuJoCo or trimesh is not installed")
class UrbanRouteTest(unittest.TestCase):
    def test_the_studio_exports_a_saved_recipe_to_its_export_folder(self):
        import env_studio

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(env_studio, "USER_RECIPES", Path(directory) / "work/recipes"):
            # Started without an export folder: nothing to write to.
            with mock.patch.object(env_studio, "EXPORT_DIR", None), self.assertRaises(env_studio.StudioError) as caught:
                env_studio.export_urban("car-test-course", {})
            self.assertIn("--export-dir", str(caught.exception))
            with mock.patch.object(env_studio, "EXPORT_DIR", Path(directory) / "exports"):
                result = env_studio.export_urban("car-test-course", {})
                job = Path(result["job"])
                self.assertEqual(job, (Path(directory) / "exports/car-test-course").resolve())
                info = json.loads((job / "job.json").read_text(encoding="utf-8"))
                source = info["source"]["path"]
                self.assertFalse(Path(source).is_absolute())
                self.assertEqual((job / source).resolve(), ROOT / "recipes/examples/car-test-course.yaml")
                with self.assertRaises(env_studio.StudioError):
                    env_studio.export_urban("no-such-recipe", {})


if __name__ == "__main__":
    unittest.main()
