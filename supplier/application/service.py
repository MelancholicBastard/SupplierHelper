"""Synchronous application operations for scenarios and plans."""

from __future__ import annotations

import copy
import threading
import uuid
from dataclasses import asdict
from typing import Any, Callable

from supplier.domain.errors import ScenarioValidationError
from supplier.domain.routing import route_shipments
from supplier.domain.validation import validate_scenario
from supplier.storage.json_store import JsonStore


class ApplicationError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class ScenarioVersionConflict(ApplicationError):
    def __init__(self, expected: int, actual: int):
        self.expected = expected
        self.actual = actual
        super().__init__("SCENARIO_VERSION_CONFLICT", f"Версия сценария изменилась: ожидалась {expected}, текущая {actual}.")


class PlanStateError(ApplicationError):
    pass


class ApplicationService:
    """Coordinate domain logic and a JSON store inside one process.

    Calculation runs outside the lock against a snapshot, then performs a version check and
    persists the plan while holding the same lock used by edits and approvals.
    """

    def __init__(self, store: JsonStore, *, calculator: Callable[[Any], Any] = route_shipments):
        self._store = store
        self._calculator = calculator
        self._lock = threading.RLock()
        self._state = store.load()
        self._normalize_state()

    def _normalize_state(self) -> None:
        self._state.setdefault("scenario", None)
        self._state.setdefault("plans", [])
        self._state.setdefault("active_plan_id", None)
        # A process crash can only leave either the previous complete state or the next one.
        # On load, reject malformed links rather than silently repairing persisted data.
        plan_ids = [plan.get("plan_id") for plan in self._state["plans"]]
        if len(plan_ids) != len(set(plan_ids)):
            raise ValueError("Хранилище содержит повторяющиеся plan_id.")

    def get_scenario(self) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._state["scenario"])

    def create_scenario(self, scenario: dict[str, Any]) -> dict[str, Any]:
        candidate = copy.deepcopy(scenario)
        candidate["version"] = 1
        validate_scenario(candidate)
        with self._lock:
            if self._state["scenario"] is not None:
                raise ApplicationError("SCENARIO_ALREADY_EXISTS", "Сценарий уже создан; используйте редактирование.")
            new_state = copy.deepcopy(self._state)
            new_state["scenario"] = candidate
            self._commit(new_state)
            return copy.deepcopy(candidate)

    def edit_scenario(
        self, scenario: dict[str, Any], *, expected_version: int
    ) -> dict[str, Any]:
        candidate = copy.deepcopy(scenario)
        with self._lock:
            current = self._require_scenario()
            if current["version"] != expected_version:
                raise ScenarioVersionConflict(expected_version, current["version"])
            if candidate.get("scenario_id") != current["scenario_id"]:
                raise ApplicationError("SCENARIO_ID_IMMUTABLE", "Идентификатор сценария нельзя изменить.")
            candidate["version"] = current["version"] + 1
            validate_scenario(candidate)
            new_state = copy.deepcopy(self._state)
            new_state["scenario"] = candidate
            for plan in new_state["plans"]:
                if plan["scenario_id"] == candidate["scenario_id"]:
                    plan["status"] = "stale"
            self._commit(new_state)
            return copy.deepcopy(candidate)

    def calculate(self) -> dict[str, Any]:
        with self._lock:
            scenario = copy.deepcopy(self._require_scenario())
            source_version = scenario["version"]
        try:
            result = self._calculator(scenario)
        except ScenarioValidationError:
            raise
        plan = {
            "format_version": 1,
            "plan_id": uuid.uuid4().hex,
            "scenario_id": result.scenario_id,
            "scenario_version": result.scenario_version,
            "algorithm_version": result.algorithm_version,
            "status": "project",
            "routes": [
                {
                    "courier_id": route.courier_id,
                    "stops": [asdict(stop) for stop in route.stops],
                    "total_mass_g": route.total_mass_g,
                    "return_minute": route.return_minute,
                    "duration_minutes": route.duration_minutes,
                }
                for route in result.routes
            ],
            "unassigned": [asdict(item) for item in result.unassigned],
        }
        with self._lock:
            current = self._require_scenario()
            if current["version"] != source_version:
                raise ScenarioVersionConflict(source_version, current["version"])
            new_state = copy.deepcopy(self._state)
            new_state["plans"].append(plan)
            new_state["active_plan_id"] = plan["plan_id"]
            self._commit(new_state)
            return copy.deepcopy(plan)

    def get_plan(self, plan_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            selected_id = plan_id or self._state["active_plan_id"]
            if selected_id is None:
                raise ApplicationError("PLAN_NOT_FOUND", "Расчёт ещё не выполнен.")
            for plan in self._state["plans"]:
                if plan["plan_id"] == selected_id:
                    return copy.deepcopy(plan)
            raise ApplicationError("PLAN_NOT_FOUND", f"План {selected_id!r} не найден.")

    def approve_plan(self, plan_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            plan = self._find_plan(plan_id)
            self._assert_current(plan)
            updated = copy.deepcopy(self._state)
            for stored in updated["plans"]:
                if stored["plan_id"] == plan["plan_id"]:
                    stored["status"] = "approved"
            self._commit(updated)
            return self.get_plan(plan["plan_id"])

    def export_scenario(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._require_scenario())

    def export_plan(self, plan_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            plan = self._find_plan(plan_id)
            self._assert_current(plan)
            if plan["status"] != "approved":
                raise PlanStateError("PLAN_NOT_APPROVED", "Экспорт доступен только для утверждённого плана.")
            return copy.deepcopy(plan)

    def _require_scenario(self) -> dict[str, Any]:
        scenario = self._state["scenario"]
        if scenario is None:
            raise ApplicationError("SCENARIO_NOT_FOUND", "Сценарий ещё не загружен.")
        return scenario

    def _find_plan(self, plan_id: str | None) -> dict[str, Any]:
        selected_id = plan_id or self._state["active_plan_id"]
        for plan in self._state["plans"]:
            if plan["plan_id"] == selected_id:
                return plan
        raise ApplicationError("PLAN_NOT_FOUND", "План не найден.")

    def _assert_current(self, plan: dict[str, Any]) -> None:
        scenario = self._require_scenario()
        if plan["status"] == "stale" or plan["scenario_version"] != scenario["version"]:
            raise PlanStateError("PLAN_STALE", "План устарел и не может быть утверждён или экспортирован.")

    def _commit(self, state: dict[str, Any]) -> None:
        self._store.save(state)
        self._state = state
