"""Scenario schema and cross-record validation for format version 1."""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from supplier.domain.errors import ScenarioValidationError, ValidationIssue, json_pointer


_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "scenario.v1.schema.json"


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    with _SCHEMA_PATH.open(encoding="utf-8") as schema_file:
        schema = json.load(schema_file)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate_scenario(scenario: Any) -> None:
    """Raise ScenarioValidationError unless the complete scenario is structurally and semantically valid.

    The function intentionally does not decide whether an otherwise valid shipment is routable.
    """

    schema_errors = sorted(
        _validator().iter_errors(scenario),
        key=lambda error: (json_pointer(error.absolute_path), error.validator or "", error.message),
    )
    if schema_errors:
        raise ScenarioValidationError(
            tuple(
                ValidationIssue(
                    code="SCHEMA_VALIDATION_FAILED",
                    path=json_pointer(error.absolute_path),
                    message=f"Значение не соответствует схеме сценария v1: {error.message}",
                )
                for error in schema_errors
            )
        )

    issues: list[ValidationIssue] = []
    collections = (
        ("points", "point_id"),
        ("couriers", "courier_id"),
        ("shipments", "shipment_id"),
    )
    ids_by_collection: dict[str, set[str]] = {}

    for collection_name, id_field in collections:
        ids: set[str] = set()
        for index, record in enumerate(scenario[collection_name]):
            record_id = record[id_field]
            if record_id in ids:
                issues.append(
                    ValidationIssue(
                        "DUPLICATE_ID",
                        json_pointer((collection_name, index, id_field)),
                        f"Идентификатор {record_id!r} уже использован в {collection_name}.",
                    )
                )
            else:
                ids.add(record_id)
        ids_by_collection[collection_name] = ids

    point_ids = ids_by_collection["points"]
    if scenario["depot_id"] not in point_ids:
        issues.append(
            ValidationIssue(
                "UNKNOWN_REFERENCE",
                "/depot_id",
                f"Пункт отправления {scenario['depot_id']!r} отсутствует в points.",
            )
        )

    for index, courier in enumerate(scenario["couriers"]):
        if courier["shift_start"] > courier["shift_end"]:
            issues.append(
                ValidationIssue(
                    "INVALID_TIME_ORDER",
                    json_pointer(("couriers", index, "shift_end")),
                    "Конец смены должен быть не раньше её начала.",
                )
            )

    for index, shipment in enumerate(scenario["shipments"]):
        if shipment["point_id"] not in point_ids:
            issues.append(
                ValidationIssue(
                    "UNKNOWN_REFERENCE",
                    json_pointer(("shipments", index, "point_id")),
                    f"Точка отправления {shipment['point_id']!r} отсутствует в points.",
                )
            )
        if shipment["window_start"] > shipment["window_end"]:
            issues.append(
                ValidationIssue(
                    "INVALID_TIME_ORDER",
                    json_pointer(("shipments", index, "window_end")),
                    "Конец окна обслуживания должен быть не раньше его начала.",
                )
            )

    travel_pairs: dict[tuple[str, str], int] = {}
    for index, travel in enumerate(scenario["travel_times"]):
        from_id = travel["from_point_id"]
        to_id = travel["to_point_id"]
        for field_name, point_id in (("from_point_id", from_id), ("to_point_id", to_id)):
            if point_id not in point_ids:
                issues.append(
                    ValidationIssue(
                        "UNKNOWN_REFERENCE",
                        json_pointer(("travel_times", index, field_name)),
                        f"Точка {point_id!r} отсутствует в points.",
                    )
                )
        pair = (from_id, to_id)
        if pair in travel_pairs:
            issues.append(
                ValidationIssue(
                    "DUPLICATE_ID",
                    json_pointer(("travel_times", index)),
                    f"Переезд {from_id!r} → {to_id!r} уже задан.",
                )
            )
        else:
            travel_pairs[pair] = travel["minutes"]
        if from_id == to_id and travel["minutes"] != 0:
            issues.append(
                ValidationIssue(
                    "INVALID_RANGE",
                    json_pointer(("travel_times", index, "minutes")),
                    "Время переезда из точки в неё же должно быть равно 0.",
                )
            )

    ordered_point_ids = sorted(point_ids)
    for from_id in ordered_point_ids:
        for to_id in ordered_point_ids:
            if (from_id, to_id) not in travel_pairs:
                issues.append(
                    ValidationIssue(
                        "INCOMPLETE_TRAVEL_MATRIX",
                        "/travel_times",
                        f"В матрице отсутствует направленный переезд {from_id!r} → {to_id!r}.",
                    )
                )

    if issues:
        issues.sort(key=lambda issue: (issue.path, issue.code, issue.message))
        raise ScenarioValidationError(tuple(issues))
