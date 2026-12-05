"""Reproducible synthetic timing of route_shipments (no HTTP or disk I/O)."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import statistics
import sys
import time
from importlib.metadata import version
from pathlib import Path

from supplier.domain.routing import (
    ALGORITHM_VERSION,
    InsertionDecision,
    RoutingResult,
    UnassignedShipment,
    route_shipments,
)
from supplier.domain.scheduling import RouteEvaluator


def full_recalculation_reference(scenario: dict) -> RoutingResult:
    """Same priority and ties as v2, with a complete schedule for every candidate.

    Diagnostic messages are placeholders: only assignments, decisions and complete
    schedules participate in the comparison. This is not the historical v1 algorithm.
    """
    evaluator = RouteEvaluator(scenario)
    routes = {
        item["courier_id"]: evaluator.evaluate(item["courier_id"], [])
        for item in scenario["couriers"]
    }
    decisions = []
    unassigned = []
    for _, shipment in sorted(
        enumerate(scenario["shipments"]),
        key=lambda item: (item[1]["window_end"], item[0]),
    ):
        best = None
        for courier in scenario["couriers"]:
            if not courier["available"]:
                continue
            current = routes[courier["courier_id"]]
            for index in range(len(current.stops) + 1):
                candidate_ids = [stop.shipment_id for stop in current.stops]
                candidate_ids.insert(index, shipment["shipment_id"])
                candidate = evaluator.evaluate(courier["courier_id"], candidate_ids)
                increase = candidate.duration_minutes - current.duration_minutes
                if candidate.feasible and (best is None or increase < best[0]):
                    best = (increase, index, candidate)
        if best is None:
            unassigned.append(UnassignedShipment(
                shipment["shipment_id"], "Нет допустимой вставки (эталон).", ()
            ))
            continue
        increase, index, accepted = best
        routes[accepted.courier_id] = accepted
        decisions.append(InsertionDecision(
            shipment["shipment_id"], accepted.courier_id, index, increase
        ))
    return RoutingResult(
        scenario["scenario_id"], scenario["version"], ALGORITHM_VERSION,
        tuple(routes.values()), tuple(unassigned), tuple(decisions),
    )


def result_signature(result: RoutingResult) -> tuple:
    return (
        result.routes,
        result.decisions,
        tuple(item.shipment_id for item in result.unassigned),
    )


def source_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    files = (
        "scripts/benchmark_routing.py",
        "supplier/domain/routing.py",
        "supplier/domain/scheduling.py",
        "supplier/domain/validation.py",
        "supplier/domain/errors.py",
        "schemas/scenario.v1.schema.json",
    )
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in files}


def make_scenario(shipments: int, couriers: int) -> dict:
    point_ids = ["depot", *(f"p{i}" for i in range(shipments))]
    return {
        "format_version": 1,
        "scenario_id": f"synthetic-{shipments}-{couriers}",
        "version": 1,
        "depot_id": "depot",
        "points": [{"point_id": point_id, "name": f"Учебная точка {i}"}
                   for i, point_id in enumerate(point_ids)],
        "couriers": [
            {"courier_id": f"c{i}", "name": f"Учебный курьер {i}",
             "available": True, "shift_start": 0, "shift_end": 1439,
             "capacity_g": 100_000}
            for i in range(couriers)
        ],
        "shipments": [
            {"shipment_id": f"s{i}", "point_id": f"p{i}", "mass_g": 100,
             "window_start": 0, "window_end": 1439, "service_minutes": 1}
            for i in range(shipments)
        ],
        "travel_times": [
            {"from_point_id": source, "to_point_id": target,
             "minutes": 0 if source == target else 1 + (i * 7 + j * 11) % 7}
            for i, source in enumerate(point_ids)
            for j, target in enumerate(point_ids)
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", type=int, nargs="+", default=[10, 20, 40])
    parser.add_argument("--couriers", type=int, default=4)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument(
        "--compare-reference", action="store_true",
        help="also time full candidate recalculation with v2 priority and verify equal results",
    )
    args = parser.parse_args()
    if any(size < 0 for size in args.sizes) or args.couriers < 1 or args.repeats < 1:
        parser.error("sizes must be nonnegative; couriers and repeats must be positive")
    metadata = {
        "algorithm_version": ALGORITHM_VERSION,
        "python": sys.version,
        "platform": platform.platform(),
        "jsonschema_version": version("jsonschema"),
        "source_sha256": source_hashes(),
    }
    for size in args.sizes:
        scenario = make_scenario(size, args.couriers)
        calculators = [("optimized", route_shipments)]
        if args.compare_reference:
            calculators.append(("full-recalculation-reference", full_recalculation_reference))
        expected = None
        for implementation, calculator in calculators:
            warmup = calculator(scenario)  # one unmeasured warm-up per implementation
            signature = result_signature(warmup)
            if expected is None:
                expected = signature
            if signature != expected:
                raise RuntimeError("Reference and optimized results differ")
            samples = []
            for _ in range(args.repeats):
                start = time.perf_counter_ns()
                result = calculator(scenario)
                samples.append((time.perf_counter_ns() - start) / 1_000_000)
                if result_signature(result) != expected:
                    raise RuntimeError("A measured calculation produced a different result")
                actual_ids = [stop.shipment_id for route in result.routes for stop in route.stops]
                actual_ids.extend(item.shipment_id for item in result.unassigned)
                expected_ids = [item["shipment_id"] for item in scenario["shipments"]]
                if sorted(actual_ids) != sorted(expected_ids):
                    raise RuntimeError("Calculation lost or duplicated a shipment")
            print(json.dumps({
                **metadata, "implementation": implementation,
                "shipments": size, "couriers": args.couriers,
                "points": size + 1, "directed_matrix_edges": (size + 1) ** 2,
                "repeats": args.repeats, "samples_ms": [round(t, 3) for t in samples],
                "median_ms": round(statistics.median(samples), 3),
                "min_ms": round(min(samples), 3), "max_ms": round(max(samples), 3),
                "assigned": sum(len(route.stops) for route in result.routes),
                "unassigned": len(result.unassigned),
            }))


if __name__ == "__main__":
    main()
