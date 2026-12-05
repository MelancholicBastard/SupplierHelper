import copy
import unittest

from supplier.domain.scheduling import RouteEvaluator, RouteViolationCode, evaluate_route
from test_stage2_validation import load_example


class RouteSchedulingTests(unittest.TestCase):
    def codes(self, result):
        return {violation.code for violation in result.violations}

    def test_empty_route_has_zero_duration_and_returns_at_shift_start(self):
        scenario = load_example("scenario-feasible.v1.json")
        result = evaluate_route(scenario, "courier-1", [])
        self.assertTrue(result.feasible)
        self.assertEqual(result.stops, ())
        self.assertEqual(result.total_mass_g, 0)
        self.assertEqual(result.return_minute, 480)
        self.assertEqual(result.duration_minutes, 0)

    def test_empty_route_state_has_empty_early_and_late_caches(self):
        scenario = load_example("scenario-feasible.v1.json")
        state = RouteEvaluator(scenario).evaluate_state("courier-1", [])
        self.assertEqual(state.shipment_ids, ())
        self.assertEqual(state.total_mass_g, 0)
        self.assertEqual(state.early_service_starts, ())
        self.assertEqual(state.late_service_starts, ())
        self.assertEqual(state.return_minute, 480)
        self.assertEqual(state.duration_minutes, 0)

    def test_route_state_caches_early_and_late_service_starts(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["shipments"][0]["window_end"] = 700
        scenario["shipments"][1]["window_end"] = 700
        evaluator = RouteEvaluator(scenario)
        state = evaluator.evaluate_state("courier-1", ["parcel-1", "parcel-2"])
        full_schedule = evaluator.evaluate("courier-1", ["parcel-1", "parcel-2"])

        self.assertTrue(state.schedule.feasible)
        self.assertEqual(state.shipment_ids, ("parcel-1", "parcel-2"))
        self.assertEqual(state.total_mass_g, 2000)
        self.assertEqual(state.early_service_starts, tuple(stop.service_start_minute for stop in full_schedule.stops))
        self.assertEqual(state.early_service_starts, (495, 517))
        # The last stop is capped by shift_end; the previous stop is constrained by
        # the complete suffix, including service and the directed north-to-south travel.
        self.assertEqual(state.late_service_starts, (668, 690))
        self.assertEqual(state.return_minute, full_schedule.return_minute)
        self.assertEqual(state.duration_minutes, full_schedule.duration_minutes)

    def test_early_arrival_waits_until_window_opens(self):
        scenario = load_example("scenario-waiting.v1.json")
        result = evaluate_route(scenario, "courier-2", ["parcel-wait"])
        self.assertTrue(result.feasible)
        stop = result.stops[0]
        self.assertEqual(stop.arrival_minute, 490)
        self.assertEqual(stop.service_start_minute, 540)
        self.assertEqual(stop.waiting_minutes, 50)
        self.assertEqual(stop.service_end_minute, 545)
        self.assertEqual(result.return_minute, 555)
        self.assertEqual(result.duration_minutes, 75)

    def test_service_start_at_inclusive_window_end_is_allowed(self):
        scenario = load_example("scenario-waiting.v1.json")
        scenario["shipments"][0].update(window_start=490, window_end=490)
        result = evaluate_route(scenario, "courier-2", ["parcel-wait"])
        self.assertTrue(result.feasible)
        self.assertEqual(result.stops[0].service_start_minute, 490)

    def test_late_arrival_is_infeasible(self):
        scenario = load_example("scenario-waiting.v1.json")
        scenario["shipments"][0].update(window_start=480, window_end=489)
        result = evaluate_route(scenario, "courier-2", ["parcel-wait"])
        self.assertFalse(result.feasible)
        self.assertIn(RouteViolationCode.TIME_WINDOW_MISSED, self.codes(result))

    def test_service_may_end_after_window_when_return_is_on_time(self):
        scenario = load_example("scenario-waiting.v1.json")
        scenario["shipments"][0].update(window_start=490, window_end=490, service_minutes=15)
        result = evaluate_route(scenario, "courier-2", ["parcel-wait"])
        self.assertTrue(result.feasible)
        self.assertEqual(result.stops[0].service_end_minute, 505)
        self.assertEqual(result.return_minute, 515)

    def test_return_exactly_at_shift_end_is_allowed(self):
        scenario = load_example("scenario-waiting.v1.json")
        scenario["couriers"][0]["shift_end"] = 505
        scenario["shipments"][0].update(window_start=480, window_end=500)
        result = evaluate_route(scenario, "courier-2", ["parcel-wait"])
        self.assertTrue(result.feasible)
        self.assertEqual(result.return_minute, 505)

    def test_return_one_minute_after_shift_end_is_rejected(self):
        scenario = load_example("scenario-waiting.v1.json")
        scenario["couriers"][0]["shift_end"] = 505
        scenario["shipments"][0].update(window_start=480, window_end=500)
        scenario["travel_times"] = [
            {**arc, "minutes": 11} if arc["from_point_id"] == "east" and arc["to_point_id"] == "depot" else arc
            for arc in scenario["travel_times"]
        ]
        result = evaluate_route(scenario, "courier-2", ["parcel-wait"])
        self.assertFalse(result.feasible)
        self.assertEqual(result.return_minute, 506)
        self.assertIn(RouteViolationCode.SHIFT_END_EXCEEDED, self.codes(result))

    def test_unavailable_courier_cannot_receive_shipments(self):
        scenario = load_example("scenario-waiting.v1.json")
        scenario["couriers"][0]["available"] = False
        result = evaluate_route(scenario, "courier-2", ["parcel-wait"])
        self.assertIn(RouteViolationCode.NO_AVAILABLE_COURIER, self.codes(result))

    def test_mass_equal_to_capacity_is_allowed_and_excess_is_rejected(self):
        scenario = load_example("scenario-waiting.v1.json")
        scenario["couriers"][0]["capacity_g"] = 500
        self.assertTrue(evaluate_route(scenario, "courier-2", ["parcel-wait"]).feasible)
        scenario["shipments"][0]["mass_g"] = 501
        result = evaluate_route(scenario, "courier-2", ["parcel-wait"])
        self.assertIn(RouteViolationCode.CAPACITY_EXCEEDED, self.codes(result))

    def test_two_shipments_at_same_point_remain_separate_stops(self):
        scenario = load_example("scenario-feasible.v1.json")
        second = copy.deepcopy(scenario["shipments"][0])
        second["shipment_id"] = "parcel-1b"
        scenario["shipments"].append(second)
        result = evaluate_route(scenario, "courier-1", ["parcel-1", "parcel-1b"])
        self.assertTrue(result.feasible)
        self.assertEqual([stop.shipment_id for stop in result.stops], ["parcel-1", "parcel-1b"])
        self.assertEqual([stop.point_id for stop in result.stops], ["north", "north"])

    def test_asymmetric_travel_times_are_used_in_the_requested_direction(self):
        scenario = load_example("scenario-feasible.v1.json")
        forward = evaluate_route(scenario, "courier-1", ["parcel-1", "parcel-2"])
        reverse = evaluate_route(scenario, "courier-1", ["parcel-2", "parcel-1"])
        self.assertEqual(forward.stops[1].arrival_minute, 517)
        self.assertEqual(reverse.stops[1].arrival_minute, 527)
        self.assertNotEqual(forward.return_minute, reverse.return_minute)

    def test_entire_route_is_rechecked_after_preceding_stop_changes_timing(self):
        scenario = load_example("scenario-feasible.v1.json")
        scenario["points"].append({"point_id": "detour", "name": "Промежуточная точка"})
        scenario["shipments"] = [
            {"shipment_id": "existing", "point_id": "north", "mass_g": 100, "window_start": 495, "window_end": 500, "service_minutes": 0},
            {"shipment_id": "inserted", "point_id": "detour", "mass_g": 100, "window_start": 480, "window_end": 600, "service_minutes": 10},
        ]
        scenario["travel_times"].extend(
            [
                {"from_point_id": "depot", "to_point_id": "detour", "minutes": 5},
                {"from_point_id": "detour", "to_point_id": "depot", "minutes": 5},
                {"from_point_id": "detour", "to_point_id": "north", "minutes": 10},
                {"from_point_id": "north", "to_point_id": "detour", "minutes": 10},
                {"from_point_id": "detour", "to_point_id": "south", "minutes": 10},
                {"from_point_id": "south", "to_point_id": "detour", "minutes": 10},
                {"from_point_id": "detour", "to_point_id": "detour", "minutes": 0},
            ]
        )
        result = evaluate_route(scenario, "courier-1", ["inserted", "existing"])
        self.assertIn(RouteViolationCode.TIME_WINDOW_MISSED, self.codes(result))
        violation = next(v for v in result.violations if v.code == RouteViolationCode.TIME_WINDOW_MISSED)
        self.assertEqual(violation.shipment_id, "existing")


if __name__ == "__main__":
    unittest.main()
