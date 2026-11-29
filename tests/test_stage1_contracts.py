import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]


class StageOneContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenario_schema = json.loads((ROOT / "schemas/scenario.v1.schema.json").read_text(encoding="utf-8"))
        cls.plan_schema = json.loads((ROOT / "schemas/plan.v1.schema.json").read_text(encoding="utf-8"))
        cls.error_schema = json.loads((ROOT / "schemas/error.v1.schema.json").read_text(encoding="utf-8"))

    def test_valid_scenario_examples_match_schema(self):
        for name in ("scenario-feasible.v1.json", "scenario-waiting.v1.json", "scenario-unassigned.v1.json"):
            with self.subTest(example=name):
                instance = json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))
                Draft202012Validator(self.scenario_schema).validate(instance)

    def test_invalid_example_has_stable_field_path(self):
        instance = json.loads((ROOT / "examples/scenario-invalid.v1.json").read_text(encoding="utf-8"))
        errors = list(Draft202012Validator(self.scenario_schema).iter_errors(instance))
        self.assertTrue(errors)
        self.assertEqual(list(errors[0].absolute_path), ["shipments", 0, "mass_g"])

    def test_plan_and_error_schemas_are_valid_json_schemas(self):
        Draft202012Validator.check_schema(self.scenario_schema)
        Draft202012Validator.check_schema(self.plan_schema)
        Draft202012Validator.check_schema(self.error_schema)

    def test_empty_plan_shape_matches_schema(self):
        empty_plan = {
            "format_version": 1,
            "plan_id": "plan-empty",
            "scenario_id": "demo-empty",
            "scenario_version": 1,
            "algorithm_version": "greedy-insertion-v1",
            "status": "project",
            "routes": [],
            "unassigned": [],
        }
        Draft202012Validator(self.plan_schema).validate(empty_plan)

    def test_domain_package_import_does_not_load_fastapi(self):
        import sys

        import supplier.domain

        self.assertNotIn("fastapi", sys.modules)
        self.assertTrue(supplier.domain.__doc__)


if __name__ == "__main__":
    unittest.main()
