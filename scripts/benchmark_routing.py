"""Reproducible synthetic timing of route_shipments (no HTTP or disk I/O)."""

from __future__ import annotations

import argparse
import json
import statistics
import time

from supplier.domain.routing import route_shipments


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
    args = parser.parse_args()
    if any(size < 0 for size in args.sizes) or args.couriers < 1 or args.repeats < 1:
        parser.error("sizes must be nonnegative; couriers and repeats must be positive")
    for size in args.sizes:
        scenario = make_scenario(size, args.couriers)
        route_shipments(scenario)  # one unmeasured warm-up
        samples = []
        for _ in range(args.repeats):
            start = time.perf_counter_ns()
            result = route_shipments(scenario)
            samples.append((time.perf_counter_ns() - start) / 1_000_000)
            assert sum(len(route.stops) for route in result.routes) + len(result.unassigned) == size
        print(json.dumps({
            "shipments": size, "couriers": args.couriers,
            "points": size + 1, "directed_matrix_edges": (size + 1) ** 2,
            "repeats": args.repeats, "samples_ms": [round(t, 3) for t in samples],
            "median_ms": round(statistics.median(samples), 3),
            "min_ms": round(min(samples), 3), "max_ms": round(max(samples), 3),
        }))


if __name__ == "__main__":
    main()
