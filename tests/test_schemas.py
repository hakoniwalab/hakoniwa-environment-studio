"""The public JSON Schema 2020-12 input contracts and their loader hooks."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import env_jsonschema  # noqa: E402
import env_road_ribbon  # noqa: E402
import env_schema  # noqa: E402
import env_urban  # noqa: E402
from env_diagnostics import DiagnosticError  # noqa: E402


class SchemaDocumentTest(unittest.TestCase):
    def test_every_schema_is_valid_draft_2020_12(self):
        for path in sorted((ROOT / "schemas").glob("*.schema.json")):
            with self.subTest(schema=path.name):
                schema = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
                Draft202012Validator.check_schema(schema)

    def test_all_repository_recipe_examples_and_fixtures_match(self):
        paths = sorted((ROOT / "recipes/examples").glob("*.yaml"))
        paths += sorted((ROOT / "tests/fixtures").glob("*.yaml"))
        for path in paths:
            with self.subTest(recipe=path.name):
                env_jsonschema.validate(yaml.safe_load(path.read_text(encoding="utf-8")),
                                        "environment-recipe.schema.json")

    def test_recipe_schema_reports_the_wrong_field_path_before_parsing(self):
        path = ROOT / "recipes/examples/drone-practice-field.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["objects"][0]["pose"]["rol_deg"] = 10
        with self.assertRaises(DiagnosticError) as caught:
            env_schema.parse_recipe(data, path)
        problem = next(item for item in caught.exception.diagnostics if item.path.endswith("rol_deg"))
        self.assertEqual(problem.code, "unknown_field")


class RoadRibbonSchemaTest(unittest.TestCase):
    def ribbon(self, version: int) -> dict:
        sections = [
            {"s_m": 0, "points_m": [[-2, 0, 0], [2, 0, 0]]},
            {"s_m": 5, "points_m": [[-2, 5, 0], [2, 5, 0]]},
        ]
        data = {
            "schema": f"hakoniwa.road-ribbon/v{version}",
            "sections": sections,
            "lanes": [{"id": 1, "kind": "driving", "left_boundary": 0, "right_boundary": 1,
                       "speed_limit_kmh": 40}],
        }
        if version == 1:
            data["markings"] = ["solid", "none"]
        else:
            for section in sections:
                section["height_axis"] = [0, 0, 1]
                section["zero_width_lanes"] = []
            data["markings"] = [{
                "boundary": 0, "start_s_m": 0, "end_s_m": 5, "color": "white",
                "lines": [{"pattern": "solid", "t_offset_m": 0, "width_m": 0.12,
                           "length_m": 0, "space_m": 0, "s_offset_m": 0}],
            }]
            data["raised_markings"] = [{
                "color": "yellow", "height_m": 0.05,
                "sections": [[[-1, 0, 0], [1, 0, 0]], [[-1, 5, 0], [1, 5, 0]]],
            }]
        return data

    def test_v1_and_v2_examples_pass_schema_and_loader(self):
        for version in (1, 2):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "road.json"
                path.write_text(json.dumps(self.ribbon(version)), encoding="utf-8")
                shape = env_road_ribbon.load(path, thickness_m=0.02, color="#444444", line_color="#ffffff")
                self.assertTrue(shape.solids)

    def test_v1_rejects_v2_fields_and_reports_the_section(self):
        data = self.ribbon(1)
        data["sections"][0]["height_axis"] = [0, 0, 1]
        with self.assertRaises(DiagnosticError) as caught:
            env_jsonschema.validate(data, "road-ribbon.schema.json", path="params.ribbon_file")
        self.assertEqual((caught.exception.diagnostics[0].path, caught.exception.diagnostics[0].code),
                         ("params.ribbon_file.sections[0].height_axis", "unknown_field"))

    def test_semantic_cross_section_rules_still_run_after_schema(self):
        data = self.ribbon(2)
        data["sections"][1]["points_m"].append([3, 5, 0])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "road.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(DiagnosticError) as caught:
                env_road_ribbon.load(path, thickness_m=0.02, color="#444444", line_color="#ffffff")
        self.assertIn("every section must have the same boundary count", str(caught.exception))


class RoadsSchemaTest(unittest.TestCase):
    def data(self):
        return {
            "geo": {"provider": "OpenDRIVE", "projection": "+proj=tmerc +units=m", "query": "kept"},
            "opendrive_import": {
                "source_to_environment": {"east_m": 1, "north_m": 2, "up_m": 0, "yaw_deg": 3},
                "ground_policy": "unread-and-allowed",
            },
            "roads_recipe": {"unread": True},
        }

    def test_known_fields_are_checked_and_unread_fields_are_allowed(self):
        env_jsonschema.validate(self.data(), "roads.schema.json")
        broken = copy.deepcopy(self.data())
        broken["opendrive_import"]["source_to_environment"]["east_m"] = "one"
        with self.assertRaises(DiagnosticError) as caught:
            env_jsonschema.validate(broken, "roads.schema.json", path="roads")
        self.assertEqual(caught.exception.diagnostics[0].path,
                         "roads.opendrive_import.source_to_environment.east_m")

    def test_road_projection_reads_only_a_schema_valid_sidecar(self):
        with tempfile.TemporaryDirectory() as directory:
            recipe = Path(directory) / "sample.yaml"
            recipe.with_suffix(".roads.json").write_text(json.dumps(self.data()), encoding="utf-8")
            projection = env_urban.road_projection(recipe)
        self.assertEqual(projection["source_to_environment"]["north_m"], 2)


if __name__ == "__main__":
    unittest.main()
