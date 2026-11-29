import copy
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from supplier.domain.errors import ScenarioValidationError
from supplier.domain.validation import validate_scenario


ROOT = Path(__file__).resolve().parents[1]


def load_example(filename):
    return json.loads((ROOT / "examples" / filename).read_text(encoding="utf-8"))


class ScenarioValidationTests(unittest.TestCase):
    def assert_issue(self, scenario, code, path):
        with self.assertRaises(ScenarioValidationError) as context:
            validate_scenario(scenario)
        self.assertIn((code, path), {(issue.code, issue.path) for issue in context.exception.issues})

    def test_all_valid_stage_one_scenarios_pass_semantic_validation(self):
        for name in (
            "scenario-feasible.v1.json",
            "scenario-waiting.v1.json",
            "scenario-unassigned.v1.json",
        ):
            with self.subTest(example=name):
                validate_scenario(load_example(name))

    def test_schema_error_has_stable_code_and_field_path(self):
        scenario = load_example("scenario-invalid.v1.json")
        with self.assertRaises(ScenarioValidationError) as context:
            validate_scenario(scenario)
        issue = context.exception.issues[0]
        self.assertEqual((issue.code, issue.path), ("SCHEMA_VALIDATION_FAILED", "/shipments/0/mass_g"))
        error_schema = json.loads((ROOT / "schemas/error.v1.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator(error_schema).validate(issue.to_dict())

    def test_duplicate_ids_are_rejected(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["shipments"].append(copy.deepcopy(scenario["shipments"][0]))
        self.assert_issue(scenario, "DUPLICATE_ID", "/shipments/2/shipment_id")

    def test_unknown_depot_and_shipment_point_are_rejected(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["depot_id"] = "missing"
        scenario["shipments"][0]["point_id"] = "also-missing"
        with self.assertRaises(ScenarioValidationError) as context:
            validate_scenario(scenario)
        found = {(issue.code, issue.path) for issue in context.exception.issues}
        self.assertIn(("UNKNOWN_REFERENCE", "/depot_id"), found)
        self.assertIn(("UNKNOWN_REFERENCE", "/shipments/0/point_id"), found)

    def test_shift_and_window_order_are_rejected(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["couriers"][0]["shift_start"] = 700
        scenario["couriers"][0]["shift_end"] = 600
        scenario["shipments"][0]["window_start"] = 610
        with self.assertRaises(ScenarioValidationError) as context:
            validate_scenario(scenario)
        found = {(issue.code, issue.path) for issue in context.exception.issues}
        self.assertIn(("INVALID_TIME_ORDER", "/couriers/0/shift_end"), found)
        self.assertIn(("INVALID_TIME_ORDER", "/shipments/0/window_end"), found)

    def test_missing_duplicate_and_nonzero_diagonal_travel_arcs_are_rejected(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["travel_times"].pop(1)
        scenario["travel_times"].append(copy.deepcopy(scenario["travel_times"][0]))
        scenario["travel_times"][0]["minutes"] = 1
        with self.assertRaises(ScenarioValidationError) as context:
            validate_scenario(scenario)
        codes = {issue.code for issue in context.exception.issues}
        self.assertIn("INCOMPLETE_TRAVEL_MATRIX", codes)
        self.assertIn("DUPLICATE_ID", codes)
        self.assertIn("INVALID_RANGE", codes)

    def test_reversed_time_arc_is_not_inferred_from_forward_arc(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["travel_times"] = [
            arc for arc in scenario["travel_times"]
            if not (arc["from_point_id"] == "south" and arc["to_point_id"] == "north")
        ]
        self.assert_issue(scenario, "INCOMPLETE_TRAVEL_MATRIX", "/travel_times")

    def test_zero_travel_between_distinct_points_is_valid(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["travel_times"] = [
            {**arc, "minutes": 0}
            if arc["from_point_id"] == "depot" and arc["to_point_id"] == "north"
            else arc
            for arc in scenario["travel_times"]
        ]
        validate_scenario(scenario)

    def test_empty_courier_and_shipment_lists_are_valid(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["couriers"] = []
        scenario["shipments"] = []
        validate_scenario(scenario)


if __name__ == "__main__":
    unittest.main()
