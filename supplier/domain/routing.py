"""Greedy minimum-feasible-insertion assignment for one scenario."""

from dataclasses import dataclass
from typing import Any

from supplier.domain.scheduling import (
    RouteEvaluator,
    RouteSchedule,
    RouteViolationCode,
)


ALGORITHM_VERSION = "greedy-insertion-v2"

_VIOLATION_LABELS = {
    RouteViolationCode.NO_AVAILABLE_COURIER: "курьер недоступен",
    RouteViolationCode.CAPACITY_EXCEEDED: "превышена вместимость",
    RouteViolationCode.TIME_WINDOW_MISSED: "нарушено временное окно",
    RouteViolationCode.SHIFT_END_EXCEEDED: "возвращение выходит за смену",
}


@dataclass(frozen=True, slots=True)
class UnassignedShipment:
    shipment_id: str
    reason: str
    violation_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InsertionDecision:
    shipment_id: str
    courier_id: str
    insertion_index: int
    duration_increase_minutes: int


@dataclass(frozen=True, slots=True)
class RoutingResult:
    scenario_id: str
    scenario_version: int
    algorithm_version: str
    routes: tuple[RouteSchedule, ...]
    unassigned: tuple[UnassignedShipment, ...]
    decisions: tuple[InsertionDecision, ...]


def _unassigned_reason(
    codes: set[RouteViolationCode],
    has_unclassified_suffix_failure: bool = False,
) -> tuple[str, tuple[str, ...]]:
    ordered_codes = tuple(sorted((code.value for code in codes)))
    if codes == {RouteViolationCode.NO_AVAILABLE_COURIER}:
        reason = "Нет доступного курьера."
    elif codes:
        labels = ", ".join(_VIOLATION_LABELS[RouteViolationCode(code)] for code in ordered_codes)
        reason = f"Нет допустимой вставки; при проверке кандидатов выявлены ограничения: {labels}."
        if has_unclassified_suffix_failure:
            ordered_codes = tuple(sorted((*ordered_codes, "NO_FEASIBLE_INSERTION")))
            reason = (
                f"{reason} Часть позиций отклонена по общему ограничению суффикса "
                "или конца смены."
            )
    else:
        ordered_codes = ("NO_FEASIBLE_INSERTION",)
        reason = "Нет допустимой позиции вставки."
    return reason, ordered_codes


def route_shipments(scenario: Any) -> RoutingResult:
    """Assign shipments by window-end priority using the least added route duration.

    Shipments are stably ordered by window end and original input index. Every insertion
    position on every available courier route is checked. The first candidate in courier input
    order and then insertion-index order wins an exact cost tie.
    """

    evaluator = RouteEvaluator(scenario)
    couriers = scenario["couriers"]
    shipments = scenario["shipments"]
    routes_by_courier = {
        courier["courier_id"]: evaluator.evaluate_state(courier["courier_id"], [])
        for courier in couriers
    }
    unassigned: list[UnassignedShipment] = []
    decisions: list[InsertionDecision] = []
    available_couriers = [courier for courier in couriers if courier["available"]]

    ordered_shipments = sorted(
        enumerate(shipments),
        key=lambda item: (item[1]["window_end"], item[0]),
    )
    for _, shipment in ordered_shipments:
        shipment_id = shipment["shipment_id"]
        best_courier_id: str | None = None
        best_index: int | None = None
        best_increase: int | None = None
        observed_violations: set[RouteViolationCode] = set()
        has_unclassified_suffix_failure = False

        for courier in available_couriers:
            courier_id = courier["courier_id"]
            current_route = routes_by_courier[courier_id]
            current_ids = current_route.shipment_ids
            for insertion_index in range(len(current_ids) + 1):
                check = evaluator.check_insertion(
                    courier_id,
                    current_route,
                    shipment_id,
                    insertion_index,
                )
                observed_violations.update(check.violations)
                has_unclassified_suffix_failure |= check.unclassified_suffix_failure
                if not check.feasible:
                    continue

                return_minute = evaluator.insertion_return_minute(
                    courier_id,
                    current_route,
                    shipment_id,
                    insertion_index,
                )
                increase = return_minute - current_route.return_minute
                if best_increase is None or increase < best_increase:
                    best_courier_id = courier_id
                    best_index = insertion_index
                    best_increase = increase

        if best_courier_id is None:
            if not available_couriers:
                observed_violations = {RouteViolationCode.NO_AVAILABLE_COURIER}
            reason, violation_codes = _unassigned_reason(
                observed_violations,
                has_unclassified_suffix_failure,
            )
            unassigned.append(
                UnassignedShipment(
                    shipment_id=shipment_id,
                    reason=reason,
                    violation_codes=violation_codes,
                )
            )
            continue

        assert best_index is not None
        assert best_increase is not None
        accepted_ids = list(routes_by_courier[best_courier_id].shipment_ids)
        accepted_ids.insert(best_index, shipment_id)
        best_route = evaluator.evaluate(best_courier_id, accepted_ids)
        if not best_route.feasible:
            raise RuntimeError("Выбранная вставка отклонена полным пересчётом маршрута.")
        actual_increase = (
            best_route.return_minute - routes_by_courier[best_courier_id].return_minute
        )
        if actual_increase != best_increase:
            raise RuntimeError("Суффиксный кэш вернул неточный прирост длительности.")
        accepted_ids_tuple = tuple(stop.shipment_id for stop in best_route.stops)
        routes_by_courier[best_courier_id] = evaluator.state_from_schedule(
            best_courier_id,
            accepted_ids_tuple,
            best_route,
            total_mass_g=routes_by_courier[best_courier_id].total_mass_g + shipment["mass_g"],
        )
        decisions.append(
            InsertionDecision(
                shipment_id=shipment_id,
                courier_id=best_courier_id,
                insertion_index=best_index,
                duration_increase_minutes=best_increase,
            )
        )

    routes = tuple(routes_by_courier[courier["courier_id"]].schedule for courier in couriers)
    result = RoutingResult(
        scenario_id=scenario["scenario_id"],
        scenario_version=scenario["version"],
        algorithm_version=ALGORITHM_VERSION,
        routes=routes,
        unassigned=tuple(unassigned),
        decisions=tuple(decisions),
    )
    _assert_complete_assignment(result, shipments)
    return result


def _assert_complete_assignment(result: RoutingResult, shipments: list[dict[str, Any]]) -> None:
    expected_ids = [shipment["shipment_id"] for shipment in shipments]
    assigned_ids = [stop.shipment_id for route in result.routes for stop in route.stops]
    unassigned_ids = [item.shipment_id for item in result.unassigned]
    actual_ids = assigned_ids + unassigned_ids
    if len(actual_ids) != len(set(actual_ids)) or sorted(actual_ids) != sorted(expected_ids):
        raise RuntimeError("Результат маршрутизации потерял или повторно назначил отправление.")
