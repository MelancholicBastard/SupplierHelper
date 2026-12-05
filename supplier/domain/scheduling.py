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


@dataclass(frozen=True, slots=True)
class RouteState:
    """Per-calculation cache for one accepted route."""

    shipment_ids: tuple[str, ...]
    schedule: RouteSchedule
    total_mass_g: int
    early_service_starts: tuple[int, ...]
    late_service_starts: tuple[int, ...]
    suffix_return_offsets: tuple[int, ...]
    suffix_return_floors: tuple[int | None, ...]

    @property
    def return_minute(self) -> int:
        return self.schedule.return_minute

    @property
    def duration_minutes(self) -> int:
        return self.schedule.duration_minutes


@dataclass(frozen=True, slots=True)
class InsertionCheck:
    feasible: bool
    violations: tuple[RouteViolationCode, ...]
    unclassified_suffix_failure: bool = False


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

    def evaluate_state(self, courier_id: str, shipment_ids: tuple[str, ...] | list[str]) -> RouteState:
        """Build the initial cache for a route using the independent full evaluator."""

        shipment_ids = tuple(shipment_ids)
        schedule = self.evaluate(courier_id, shipment_ids)
        return self.state_from_schedule(courier_id, shipment_ids, schedule)

    def state_from_schedule(
        self,
        courier_id: str,
        shipment_ids: tuple[str, ...],
        schedule: RouteSchedule,
        *,
        total_mass_g: int | None = None,
    ) -> RouteState:
        """Cache an already evaluated route, calculating its latest starts in O(m)."""

        if len(shipment_ids) != len(schedule.stops) or any(
            shipment_id != stop.shipment_id for shipment_id, stop in zip(shipment_ids, schedule.stops)
        ):
            raise ValueError("Последовательность отправлений не совпадает с расписанием маршрута.")
        if schedule.courier_id != courier_id or courier_id not in self._courier_by_id:
            raise ValueError(f"Неизвестный или несовпадающий курьер: {courier_id!r}.")

        courier = self._courier_by_id[courier_id]
        late_starts = [0] * len(shipment_ids)
        return_offsets = [0] * len(shipment_ids)
        return_floors: list[int | None] = [None] * len(shipment_ids)
        if shipment_ids:
            last_id = shipment_ids[-1]
            last_shipment = self._shipment_by_id[last_id]
            last_point = last_shipment["point_id"]
            late_starts[-1] = min(
                last_shipment["window_end"],
                courier["shift_end"]
                - last_shipment["service_minutes"]
                - self._travel_minutes[(last_point, self._depot_id)],
            )
            return_offsets[-1] = (
                last_shipment["service_minutes"]
                + self._travel_minutes[(last_point, self._depot_id)]
            )

            for index in range(len(shipment_ids) - 2, -1, -1):
                shipment = self._shipment_by_id[shipment_ids[index]]
                next_shipment = self._shipment_by_id[shipment_ids[index + 1]]
                travel_to_next = self._travel_minutes[(shipment["point_id"], next_shipment["point_id"])]
                late_starts[index] = min(
                    shipment["window_end"],
                    late_starts[index + 1]
                    - shipment["service_minutes"]
                    - travel_to_next,
                )
                return_offsets[index] = (
                    shipment["service_minutes"] + travel_to_next + return_offsets[index + 1]
                )
                floor_from_waiting_at_next = (
                    next_shipment["window_start"] + return_offsets[index + 1]
                )
                next_floor = return_floors[index + 1]
                return_floors[index] = (
                    floor_from_waiting_at_next
                    if next_floor is None
                    else max(floor_from_waiting_at_next, next_floor)
                )

        mass_g = schedule.total_mass_g if total_mass_g is None else total_mass_g
        if mass_g != schedule.total_mass_g:
            raise RuntimeError("Кэш массы не совпадает с полным расчётом маршрута.")

        return RouteState(
            shipment_ids=shipment_ids,
            schedule=schedule,
            total_mass_g=mass_g,
            early_service_starts=tuple(stop.service_start_minute for stop in schedule.stops),
            late_service_starts=tuple(late_starts),
            suffix_return_offsets=tuple(return_offsets),
            suffix_return_floors=tuple(return_floors),
        )

    def check_insertion(
        self,
        courier_id: str,
        state: RouteState,
        shipment_id: str,
        insertion_index: int,
    ) -> InsertionCheck:
        """Check one insertion in O(1) from the accepted route's cached state."""

        if courier_id not in self._courier_by_id or state.schedule.courier_id != courier_id:
            raise ValueError(f"Неизвестный или несовпадающий курьер: {courier_id!r}.")
        if shipment_id not in self._shipment_by_id:
            raise ValueError(f"Неизвестное отправление: {shipment_id!r}.")
        if insertion_index < 0 or insertion_index > len(state.shipment_ids):
            raise IndexError("Индекс вставки находится вне маршрута.")

        courier = self._courier_by_id[courier_id]
        shipment = self._shipment_by_id[shipment_id]
        violations: set[RouteViolationCode] = set()
        if not courier["available"]:
            violations.add(RouteViolationCode.NO_AVAILABLE_COURIER)
        if state.total_mass_g + shipment["mass_g"] > courier["capacity_g"]:
            violations.add(RouteViolationCode.CAPACITY_EXCEEDED)

        inserted_start = self._insertion_service_start(courier_id, state, shipment, insertion_index)
        if inserted_start > shipment["window_end"]:
            violations.add(RouteViolationCode.TIME_WINDOW_MISSED)

        unclassified_suffix_failure = False
        if insertion_index < len(state.shipment_ids):
            next_id = state.shipment_ids[insertion_index]
            next_shipment = self._shipment_by_id[next_id]
            next_start = max(
                next_shipment["window_start"],
                inserted_start
                + shipment["service_minutes"]
                + self._travel_minutes[(shipment["point_id"], next_shipment["point_id"])],
            )
            suffix_feasible = next_start <= state.late_service_starts[insertion_index]
            if next_start > next_shipment["window_end"]:
                violations.add(RouteViolationCode.TIME_WINDOW_MISSED)
            elif not suffix_feasible:
                unclassified_suffix_failure = True
        else:
            return_minute = (
                inserted_start
                + shipment["service_minutes"]
                + self._travel_minutes[(shipment["point_id"], self._depot_id)]
            )
            suffix_feasible = return_minute <= courier["shift_end"]
            if return_minute > courier["shift_end"]:
                violations.add(RouteViolationCode.SHIFT_END_EXCEEDED)

        ordered_violations = tuple(sorted(violations, key=lambda violation: violation.value))
        return InsertionCheck(
            feasible=suffix_feasible and not violations,
            violations=ordered_violations,
            unclassified_suffix_failure=unclassified_suffix_failure,
        )

    def insertion_return_minute(
        self,
        courier_id: str,
        state: RouteState,
        shipment_id: str,
        insertion_index: int,
    ) -> int:
        """Return the exact post-insertion return time from the cached suffix in O(1)."""

        if courier_id not in self._courier_by_id or state.schedule.courier_id != courier_id:
            raise ValueError(f"Неизвестный или несовпадающий курьер: {courier_id!r}.")
        if shipment_id not in self._shipment_by_id:
            raise ValueError(f"Неизвестное отправление: {shipment_id!r}.")
        if insertion_index < 0 or insertion_index > len(state.shipment_ids):
            raise IndexError("Индекс вставки находится вне маршрута.")

        courier = self._courier_by_id[courier_id]
        shipment = self._shipment_by_id[shipment_id]
        inserted_start = self._insertion_service_start(courier_id, state, shipment, insertion_index)
        if insertion_index == len(state.shipment_ids):
            return (
                inserted_start
                + shipment["service_minutes"]
                + self._travel_minutes[(shipment["point_id"], self._depot_id)]
            )

        next_shipment = self._shipment_by_id[state.shipment_ids[insertion_index]]
        next_start = max(
            next_shipment["window_start"],
            inserted_start
            + shipment["service_minutes"]
            + self._travel_minutes[(shipment["point_id"], next_shipment["point_id"])],
        )
        offset = state.suffix_return_offsets[insertion_index]
        floor = state.suffix_return_floors[insertion_index]
        return max(next_start + offset, floor) if floor is not None else next_start + offset

    def _insertion_service_start(
        self,
        courier_id: str,
        state: RouteState,
        shipment: dict[str, Any],
        insertion_index: int,
    ) -> int:
        if insertion_index == 0:
            previous_point_id = self._depot_id
            previous_service_end = self._courier_by_id[courier_id]["shift_start"]
        else:
            previous_id = state.shipment_ids[insertion_index - 1]
            previous = self._shipment_by_id[previous_id]
            previous_point_id = previous["point_id"]
            previous_service_end = (
                state.early_service_starts[insertion_index - 1] + previous["service_minutes"]
            )
        arrival = previous_service_end + self._travel_minutes[(previous_point_id, shipment["point_id"])]
        return max(arrival, shipment["window_start"])


def evaluate_route(scenario: Any, courier_id: str, shipment_ids: tuple[str, ...] | list[str]) -> RouteSchedule:
    """Validate a scenario and evaluate a single ordered courier route."""

    return RouteEvaluator(scenario).evaluate(courier_id, shipment_ids)
