import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from supplier.application.service import (
    ApplicationError,
    ApplicationService,
    PlanStateError,
    ScenarioVersionConflict,
)
from supplier.domain.routing import ALGORITHM_VERSION
from supplier.storage.json_store import JsonStore


ROOT = Path(__file__).resolve().parents[1]


def example_scenario():
    return json.loads((ROOT / "examples" / "scenario-feasible.v1.json").read_text(encoding="utf-8"))


class Stage4ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = JsonStore(self.temp_dir.name)
        self.service = ApplicationService(self.store)
        self.service.create_scenario(example_scenario())

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_project_approval_export_and_edit_stale_transitions(self):
        project = self.service.calculate()
        self.assertEqual(project["status"], "project")
        with self.assertRaises(PlanStateError) as error:
            self.service.export_plan(project["plan_id"])
        self.assertEqual(error.exception.code, "PLAN_NOT_APPROVED")

        approved = self.service.approve_plan(project["plan_id"])
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(self.service.export_plan(project["plan_id"]), approved)

        scenario = self.service.get_scenario()
        scenario["points"][0]["name"] = "Переименованное учебное депо"
        edited = self.service.edit_scenario(scenario, expected_version=1)
        self.assertEqual(edited["version"], 2)
        self.assertEqual(self.service.get_plan(project["plan_id"])["status"], "stale")
        with self.assertRaises(PlanStateError) as error:
            self.service.approve_plan(project["plan_id"])
        self.assertEqual(error.exception.code, "PLAN_STALE")
        with self.assertRaises(PlanStateError):
            self.service.export_plan(project["plan_id"])

        second = self.service.calculate()
        self.assertNotEqual(second["plan_id"], project["plan_id"])
        self.assertEqual(second["status"], "project")

    def test_edit_rejects_stale_expected_version(self):
        scenario = self.service.get_scenario()
        with self.assertRaises(ScenarioVersionConflict) as error:
            self.service.edit_scenario(scenario, expected_version=9)
        self.assertEqual((error.exception.expected, error.exception.actual), (9, 1))
        self.assertEqual(self.service.get_scenario()["version"], 1)

    def test_calculation_detects_edit_while_calculator_is_running(self):
        started = threading.Event()
        continue_calculation = threading.Event()
        from supplier.domain.routing import route_shipments

        def delayed_calculator(scenario):
            started.set()
            self.assertTrue(continue_calculation.wait(3))
            return route_shipments(scenario)

        service = ApplicationService(self.store, calculator=delayed_calculator)
        failures = []

        def calculate():
            try:
                service.calculate()
            except Exception as exc:  # captured from the worker thread for assertion below
                failures.append(exc)

        worker = threading.Thread(target=calculate)
        worker.start()
        self.assertTrue(started.wait(3))
        scenario = service.get_scenario()
        scenario["points"][0]["name"] = "Изменено во время расчёта"
        service.edit_scenario(scenario, expected_version=1)
        continue_calculation.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ScenarioVersionConflict)
        with self.assertRaises(ApplicationError):
            service.get_plan()

    def test_atomic_save_failure_keeps_previous_state_and_cleans_temp_file(self):
        previous = self.store.load()
        with patch("supplier.storage.json_store.os.replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                self.store.save({**previous, "sentinel": "new"})
        self.assertEqual(self.store.load(), previous)
        self.assertEqual(sorted(path.name for path in Path(self.temp_dir.name).iterdir()), ["state.json"])

    def test_scenario_and_plan_state_survive_service_restart(self):
        project = self.service.calculate()
        approved = self.service.approve_plan(project["plan_id"])
        restarted = ApplicationService(JsonStore(self.temp_dir.name))
        self.assertEqual(restarted.get_scenario(), self.service.get_scenario())
        self.assertEqual(restarted.get_plan(project["plan_id"]), approved)
        self.assertEqual(restarted.export_plan(project["plan_id"]), approved)

    def test_new_calculation_persists_algorithm_version_without_rewriting_old_plans(self):
        old_plan = self.service.calculate()
        self.assertEqual(old_plan["algorithm_version"], ALGORITHM_VERSION)

        persisted = self.store.load()
        persisted_old_plan = next(
            plan for plan in persisted["plans"] if plan["plan_id"] == old_plan["plan_id"]
        )
        persisted_old_plan["algorithm_version"] = "greedy-insertion-v1"
        self.store.save(persisted)

        restarted = ApplicationService(JsonStore(self.temp_dir.name))
        new_plan = restarted.calculate()
        self.assertEqual(new_plan["algorithm_version"], ALGORITHM_VERSION)
        self.assertEqual(
            restarted.get_plan(old_plan["plan_id"])["algorithm_version"],
            "greedy-insertion-v1",
        )

    def test_scenario_export_is_separate_from_plan_approval(self):
        expected = self.service.get_scenario()
        self.assertEqual(self.service.export_scenario(), expected)
        with self.assertRaises(ApplicationError):
            self.service.export_plan()


if __name__ == "__main__":
    unittest.main()
