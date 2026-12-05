import json
import unittest
from pathlib import Path

from supplier.domain.routing import route_shipments
from supplier.domain.scheduling import RouteEvaluator


ROOT = Path(__file__).resolve().parents[1]


def load_example(filename):
    return json.loads((ROOT / "examples" / filename).read_text(encoding="utf-8"))


def simple_scenario(couriers, shipments, travel):
    return {
        "format_version": 1,
        "scenario_id": "routing-test",
        "version": 1,
        "depot_id": "depot",
        "points": [
            {"point_id": "depot", "name": "Учебное депо"},
            {"point_id": "a", "name": "Точка А"},
            {"point_id": "b", "name": "Точка Б"},
        ],
        "couriers": couriers,
        "shipments": shipments,
        "travel_times": [
            {"from_point_id": source, "to_point_id": target, "minutes": minutes}
            for source, target, minutes in travel
        ],
    }


def courier(courier_id, capacity=10000, available=True, shift_end=900):
    return {
        "courier_id": courier_id,
        "name": courier_id,
        "available": available,
        "shift_start": 480,
        "shift_end": shift_end,
        "capacity_g": capacity,
    }


def shipment(shipment_id, point_id, mass=100, window_start=480, window_end=800, service=0):
    return {
        "shipment_id": shipment_id,
        "point_id": point_id,
        "mass_g": mass,
        "window_start": window_start,
        "window_end": window_end,
        "service_minutes": service,
    }


def complete_travel(overrides=None):
    defaults = {
        ("depot", "depot"): 0,
        ("depot", "a"): 10,
        ("depot", "b"): 10,
        ("a", "depot"): 10,
        ("a", "a"): 0,
        ("a", "b"): 10,
        ("b", "depot"): 10,
        ("b", "a"): 10,
        ("b", "b"): 0,
    }
    defaults.update(overrides or {})
    return [(source, target, minutes) for (source, target), minutes in defaults.items()]


class GreedyInsertionTests(unittest.TestCase):
    def test_cached_insertion_check_matches_full_evaluation_for_every_position(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["shipments"].append(
            {
                "shipment_id": "parcel-3",
                "point_id": "north",
                "mass_g": 900,
                "window_start": 500,
                "window_end": 610,
                "service_minutes": 4,
            }
        )
        scenario["couriers"][0]["capacity_g"] = 2500
        evaluator = RouteEvaluator(scenario)

        # Compare the cache-based decision with the independent complete schedule
        # for every insertion into several feasible accepted-route shapes.
        for existing_ids in ((), ("parcel-1",), ("parcel-2",), ("parcel-1", "parcel-2"), ("parcel-2", "parcel-1")):
            with self.subTest(existing_ids=existing_ids):
                state = evaluator.evaluate_state("courier-1", existing_ids)
                self.assertTrue(state.schedule.feasible)
                for shipment_id in ("parcel-1", "parcel-2", "parcel-3"):
                    if shipment_id in existing_ids:
                        continue
                    for insertion_index in range(len(existing_ids) + 1):
                        candidate_ids = list(existing_ids)
                        candidate_ids.insert(insertion_index, shipment_id)
                        expected = evaluator.evaluate("courier-1", candidate_ids)
                        actual = evaluator.check_insertion(
                            "courier-1", state, shipment_id, insertion_index
                        )
                        self.assertEqual(actual.feasible, expected.feasible)
                        if expected.feasible:
                            self.assertEqual(
                                evaluator.insertion_return_minute(
                                    "courier-1", state, shipment_id, insertion_index
                                ),
                                expected.return_minute,
                            )

    def test_exact_suffix_cost_accounts_for_waiting_that_absorbs_added_travel(self):
        scenario = simple_scenario(
            [courier("courier-1")],
            [
                shipment("late-a", "a", window_start=600, window_end=700),
                shipment("early-b", "b", window_start=480, window_end=700),
            ],
            complete_travel({
                ("depot", "a"): 10,
                ("a", "depot"): 10,
                ("depot", "b"): 10,
                ("b", "a"): 10,
            }),
        )
        evaluator = RouteEvaluator(scenario)
        state = evaluator.evaluate_state("courier-1", ["late-a"])
        check = evaluator.check_insertion("courier-1", state, "early-b", 0)
        self.assertTrue(check.feasible)
        self.assertEqual(
            evaluator.insertion_return_minute("courier-1", state, "early-b", 0),
            610,
        )
        full = evaluator.evaluate("courier-1", ["early-b", "late-a"])
        self.assertEqual(full.return_minute, 610)
        self.assertEqual(full.duration_minutes - state.duration_minutes, 0)

    def test_suffix_rejection_due_to_shift_is_not_mislabeled_as_window_failure(self):
        scenario = simple_scenario(
            [courier("courier-1", shift_end=500)],
            [
                shipment("last-a", "a", window_start=480, window_end=700),
                shipment("inserted-b", "b", window_start=480, window_end=700),
            ],
            complete_travel({
                ("depot", "a"): 10,
                ("a", "depot"): 10,
                ("depot", "b"): 10,
                ("b", "a"): 5,
            }),
        )
        evaluator = RouteEvaluator(scenario)
        state = evaluator.evaluate_state("courier-1", ["last-a"])
        check = evaluator.check_insertion("courier-1", state, "inserted-b", 0)
        self.assertFalse(check.feasible)
        self.assertEqual(check.violations, ())
        self.assertTrue(check.unclassified_suffix_failure)

    def test_empty_scenario_returns_no_routes_or_unassigned_shipments(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["couriers"] = []
        scenario["shipments"] = []
        result = route_shipments(scenario)
        self.assertEqual(result.routes, ())
        self.assertEqual(result.unassigned, ())
        self.assertEqual(result.decisions, ())

    def test_no_available_couriers_leaves_each_shipment_unassigned(self):
        scenario = load_example("scenario-unassigned.v1.json")
        result = route_shipments(scenario)
        self.assertEqual([item.shipment_id for item in result.unassigned], ["parcel-unassigned"])
        self.assertEqual(result.unassigned[0].violation_codes, ("NO_AVAILABLE_COURIER",))
        self.assertIn("нет доступного курьера", result.unassigned[0].reason.lower())
        self.assertEqual(result.routes[0].stops, ())

    def test_minimum_added_duration_can_insert_before_an_existing_stop(self):
        scenario = simple_scenario(
            [courier("courier-1", shift_end=700)],
            [shipment("first-a", "a"), shipment("second-b", "b")],
            complete_travel({
                ("depot", "a"): 10,
                ("a", "depot"): 10,
                ("depot", "b"): 5,
                ("b", "depot"): 5,
                ("a", "b"): 100,
                ("b", "a"): 1,
            }),
        )
        result = route_shipments(scenario)
        self.assertEqual([stop.shipment_id for stop in result.routes[0].stops], ["second-b", "first-a"])
        self.assertEqual(result.decisions[0].insertion_index, 0)
        self.assertEqual(result.decisions[0].duration_increase_minutes, 20)
        self.assertEqual(result.decisions[1].duration_increase_minutes, -4)

    def test_equal_position_costs_keep_the_lowest_insertion_index(self):
        scenario = simple_scenario(
            [courier("courier-1")],
            [shipment("first-a", "a"), shipment("second-b", "b")],
            complete_travel({
                ("depot", "a"): 5,
                ("a", "depot"): 5,
                ("depot", "b"): 5,
                ("b", "depot"): 5,
                ("a", "b"): 5,
                ("b", "a"): 5,
            }),
        )
        result = route_shipments(scenario)
        self.assertEqual(result.decisions[1].insertion_index, 0)
        self.assertEqual([stop.shipment_id for stop in result.routes[0].stops], ["second-b", "first-a"])

    def test_equal_courier_costs_keep_courier_input_order(self):
        scenario = simple_scenario(
            [courier("courier-z"), courier("courier-a")],
            [shipment("only-shipment", "a")],
            complete_travel(),
        )
        result = route_shipments(scenario)
        self.assertEqual(result.decisions[0].courier_id, "courier-z")
        self.assertEqual([route.courier_id for route in result.routes], ["courier-z", "courier-a"])

    def test_unassigned_summary_reports_all_observed_failure_reasons(self):
        scenario = simple_scenario(
            [courier("small", capacity=99), courier("late", capacity=10000, shift_end=500)],
            [shipment("too-heavy-and-late", "a", mass=100, window_end=489)],
            complete_travel({
                ("depot", "a"): 20,
                ("a", "depot"): 20,
            }),
        )
        result = route_shipments(scenario)
        unassigned = result.unassigned[0]
        self.assertEqual(unassigned.shipment_id, "too-heavy-and-late")
        self.assertEqual(
            set(unassigned.violation_codes),
            {"CAPACITY_EXCEEDED", "TIME_WINDOW_MISSED", "SHIFT_END_EXCEEDED"},
        )
        self.assertIn("вместимость", unassigned.reason)
        self.assertIn("временное окно", unassigned.reason)
        self.assertIn("смену", unassigned.reason)

    def test_valid_but_infeasible_shipment_is_not_a_scenario_error(self):
        scenario = simple_scenario(
            [courier("courier-1", shift_end=500)],
            [shipment("missed-window", "a", window_end=489)],
            complete_travel({
                ("depot", "a"): 20,
                ("a", "depot"): 20,
            }),
        )
        result = route_shipments(scenario)
        self.assertFalse(result.routes[0].stops)
        self.assertEqual(result.unassigned[0].violation_codes, ("SHIFT_END_EXCEEDED", "TIME_WINDOW_MISSED"))

    def test_input_shipment_order_is_processed_and_not_retried_after_the_pass(self):
        scenario = simple_scenario(
            [courier("courier-1", shift_end=500)],
            [shipment("a-alone-infeasible", "a"), shipment("b-feasible", "b")],
            complete_travel({
                ("depot", "a"): 10,
                ("a", "depot"): 100,
                ("depot", "b"): 5,
                ("b", "depot"): 5,
                ("a", "b"): 0,
                ("b", "a"): 0,
            }),
        )
        result = route_shipments(scenario)
        self.assertEqual([item.shipment_id for item in result.unassigned], ["a-alone-infeasible"])
        self.assertEqual([stop.shipment_id for stop in result.routes[0].stops], ["b-feasible"])
        self.assertEqual(result.decisions[0].shipment_id, "b-feasible")

    def test_each_valid_shipment_appears_exactly_once(self):
        scenario = load_example("scenario-feasible.v1.json")
        result = route_shipments(scenario)
        assigned_ids = [stop.shipment_id for route in result.routes for stop in route.stops]
        unassigned_ids = [item.shipment_id for item in result.unassigned]
        self.assertCountEqual(assigned_ids + unassigned_ids, [item["shipment_id"] for item in scenario["shipments"]])
        self.assertEqual(len(assigned_ids + unassigned_ids), len(set(assigned_ids + unassigned_ids)))
        self.assertTrue(all(route.feasible for route in result.routes))
        for route in result.routes:
            self.assertEqual(route.duration_minutes, route.return_minute - next(
                item["shift_start"]
                for item in scenario["couriers"]
                if item["courier_id"] == route.courier_id
            ))
            self.assertEqual(route.total_mass_g, sum(
                item["mass_g"]
                for stop in route.stops
                for item in scenario["shipments"]
                if item["shipment_id"] == stop.shipment_id
            ))

    def test_same_input_produces_the_same_routing_result(self):
        scenario = load_example("scenario-feasible.v1.json")
        self.assertEqual(route_shipments(scenario), route_shipments(scenario))


if __name__ == "__main__":
    unittest.main()
