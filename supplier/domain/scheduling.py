"""Feasibility and schedule calculation for a single ordered courier route."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from supplier.domain.validation import validate_scenario


class RouteViolationCode(StrEnum):
    NO_AVAILABLE_COURIER = "NO_AVAILABLE_COURIER"
    CAPACITY_EXCEEDED = "CAPACITY_EXCEEDED"
    TIME_WINDOW_MISSED = "TIME_WINDOW_MISSED"
    SHIFT_END_EXCEEDED = "SHIFT_END_EXCEEDED"


@dataclass(frozen=True, slots=True)
class RouteViolation:
    code: RouteViolationCode
    message: str
    shipment_id: str | None = None


@dataclass(frozen=True, slots=True)
class StopSchedule:
    shipment_id: str
    point_id: str
    arrival_minute: int
    service_start_minute: int
    service_end_minute: int
    waiting_minutes: int


@dataclass(frozen=True, slots=True)
class RouteSchedule:
    courier_id: str
    stops: tuple[StopSchedule, ...]
    total_mass_g: int
    return_minute: int
    duration_minutes: int
    violations: tuple[RouteViolation, ...]

    @property
    def feasible(self) -> bool:
        return not self.violations


class RouteEvaluator:
    """Evaluate many route candidates against one already-validated scenario."""

    def __init__(self, scenario: Any):
        validate_scenario(scenario)
        self._depot_id = scenario["depot_id"]
        self._courier_by_id = {courier["courier_id"]: courier for courier in scenario["couriers"]}
        self._shipment_by_id = {shipment["shipment_id"]: shipment for shipment in scenario["shipments"]}
        self._travel_minutes = {
            (item["from_point_id"], item["to_point_id"]): item["minutes"]
            for item in scenario["travel_times"]
        }

    def evaluate(self, courier_id: str, shipment_ids: tuple[str, ...] | list[str]) -> RouteSchedule:
        """Compute and check a courier's complete route in the provided stop order.

        IDs passed for the courier and stops must refer to existing records; duplicate stop IDs
        are rejected as a caller error.
        """

        if courier_id not in self._courier_by_id:
            raise ValueError(f"Неизвестный курьер: {courier_id!r}.")
        if len(shipment_ids) != len(set(shipment_ids)):
            raise ValueError("Один shipment_id не может повторяться в одном маршруте.")
        unknown_shipments = [shipment_id for shipment_id in shipment_ids if shipment_id not in self._shipment_by_id]
        if unknown_shipments:
            raise ValueError(f"Неизвестные отправления: {', '.join(unknown_shipments)}.")

        courier = self._courier_by_id[courier_id]
        stops: list[StopSchedule] = []
        violations: list[RouteViolation] = []
        total_mass_g = 0
        previous_point_id = self._depot_id
        previous_service_end = courier["shift_start"]

        if shipment_ids and not courier["available"]:
            violations.append(
                RouteViolation(
                    RouteViolationCode.NO_AVAILABLE_COURIER,
                    f"Курьер {courier_id!r} недоступен и не может получить отправления.",
                )
            )

        for shipment_id in shipment_ids:
            shipment = self._shipment_by_id[shipment_id]
            point_id = shipment["point_id"]
            arrival = previous_service_end + self._travel_minutes[(previous_point_id, point_id)]
            service_start = max(arrival, shipment["window_start"])
            service_end = service_start + shipment["service_minutes"]
            waiting = service_start - arrival
            total_mass_g += shipment["mass_g"]
            stops.append(
                StopSchedule(
                    shipment_id=shipment_id,
                    point_id=point_id,
                    arrival_minute=arrival,
                    service_start_minute=service_start,
                    service_end_minute=service_end,
                    waiting_minutes=waiting,
                )
            )
            if service_start > shipment["window_end"]:
                violations.append(
                    RouteViolation(
                        RouteViolationCode.TIME_WINDOW_MISSED,
                        f"Начало обслуживания {service_start} позже конца окна {shipment['window_end']}.",
                        shipment_id,
                    )
                )
            previous_point_id = point_id
            previous_service_end = service_end

        if total_mass_g > courier["capacity_g"]:
            violations.append(
                RouteViolation(
                    RouteViolationCode.CAPACITY_EXCEEDED,
                    f"Масса маршрута {total_mass_g} г превышает вместимость {courier['capacity_g']} г.",
                )
            )

        if shipment_ids:
            return_minute = previous_service_end + self._travel_minutes[(previous_point_id, self._depot_id)]
        else:
            return_minute = courier["shift_start"]
        if return_minute > courier["shift_end"]:
            violations.append(
                RouteViolation(
                    RouteViolationCode.SHIFT_END_EXCEEDED,
                    f"Возвращение в {return_minute} позже конца смены {courier['shift_end']}.",
                )
            )

        return RouteSchedule(
            courier_id=courier_id,
            stops=tuple(stops),
            total_mass_g=total_mass_g,
            return_minute=return_minute,
            duration_minutes=return_minute - courier["shift_start"],
            violations=tuple(violations),
        )


def evaluate_route(scenario: Any, courier_id: str, shipment_ids: tuple[str, ...] | list[str]) -> RouteSchedule:
    """Validate a scenario and evaluate a single ordered courier route."""

    return RouteEvaluator(scenario).evaluate(courier_id, shipment_ids)
