#!/usr/bin/env python3
"""Verify fixed-route road/connector traversal and physical distance against HTC output."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics

from compare_outputs import event_records, input_files, read_map, read_trips


def audit(scenario, candidate, simulation_id=None):
    scenario = Path(scenario)
    reverse, expected_ids = read_map(scenario / "vehicle_map.jsonl")
    links, cars, movements = {}, {}, {}
    for pattern, destination in (("links_*.json", links), ("cars_*.json", cars)):
        for file in sorted((scenario / "data").glob(pattern)):
            for actor in json.loads(file.read_text()):
                destination[int(actor["id"])] = actor["data"]["content"]
    for file in sorted((scenario / "data").glob("nodes_*.json")):
        for actor in json.loads(file.read_text()):
            for movement in actor["data"]["content"].get("junctionMovements", []):
                movements.setdefault((movement["incomingLinkId"], movement["outgoingLinkId"], movement.get("incomingLane")), []).append(movement["connectorLinkId"])
    trips, provenance = read_trips(candidate, reverse=reverse, simulation_id=simulation_id)
    files, fmt = input_files(candidate, "auto")
    entries, exits, positions, exit_lanes = defaultdict(list), defaultdict(list), {}, defaultdict(list)
    for row in event_records(files, fmt, parquet_event_types={'enter_micro_link','leave_micro_link'}):
        if simulation_id is not None and str(row.get("simulation_id", "")) != simulation_id:
            continue
        data = row.get("data", row)
        if isinstance(data, str):
            data = json.loads(data)
        label = row.get("event_type", data.get("event_type"))
        if label not in ("enter_micro_link", "leave_micro_link"):
            continue
        car = str(data["car_id"]).removeprefix("htcaid_car_")
        if label == "enter_micro_link":
            entries[car].append(int(data["link_id"]))
            positions.setdefault(car, data["initial_position"])
        else:
            exits[car].append(int(data["link_id"]))
            exit_lanes[car].append(data.get("lane"))
    details = []
    for ident, car in sorted(cars.items()):
        route = car.get("precomputedRoute")
        if not route:
            raise ValueError("Route audit requires fixed precomputed routes")
        roads = [int(item["linkId"]) for item in route]
        physical = [roads[0]]
        road_exits = [(link,lane) for link,lane in zip(exits[str(ident)],exit_lanes[str(ident)])
                      if link in set(roads)]
        for index, (incoming, outgoing) in enumerate(zip(roads, roads[1:])):
            lane = road_exits[index][1] if index < len(road_exits) and road_exits[index][0] == incoming else None
            choices = movements.get((incoming,outgoing,lane),movements.get((incoming,outgoing,None),[]))
            if not choices and lane is None:
                alternatives = [value for (a,b,_),values in movements.items() if (a,b) == (incoming,outgoing) for value in values]
                if len(alternatives) == 1: choices = alternatives
            observed = exits[str(ident)][len(physical)] if len(exits[str(ident)]) > len(physical) else None
            connector = observed if observed in choices else next(iter(choices),None)
            if connector is not None:
                physical.append(connector)
            physical.append(outgoing)
        source_id = reverse[str(ident)]
        trip = trips.get(source_id)
        planned = sum(links[link]["length"] for link in physical) - car.get("microDepartPosition", 0.0)
        if car.get("microArrivalPosition") is not None:
            planned -= links[roads[-1]]["length"] - car["microArrivalPosition"]
        completed = trip is not None and trip["status"] == "completed"
        delta = trip["routeLength"] - planned if completed and trip["routeLength"] is not None else None
        details.append({"vehicle_id": source_id, "completed": completed,
            "entry_sequence_matches": entries[str(ident)] == physical,
            "exit_sequence_matches": exits[str(ident)] == physical,
            "departure_position_matches": positions.get(str(ident)) == car.get("microDepartPosition", 0.0),
            "planned_distance_m": planned, "reported_distance_error_m": delta})
    errors = [r["reported_distance_error_m"] for r in details if r["reported_distance_error_m"] is not None]
    valid = bool(details) and expected_ids == {r["vehicle_id"] for r in details} and all(
        r["completed"] and r["entry_sequence_matches"] and r["exit_sequence_matches"] and
        r["departure_position_matches"] and r["reported_distance_error_m"] is not None and
        abs(r["reported_distance_error_m"]) <= 1e-6 for r in details)
    return {"passed": valid, "vehicles": len(details), "physical_connectors": sum(map(len,movements.values())),
        "entry_sequence_mismatches": sum(not r["entry_sequence_matches"] for r in details),
        "exit_sequence_mismatches": sum(not r["exit_sequence_matches"] for r in details),
        "departure_position_mismatches": sum(not r["departure_position_matches"] for r in details),
        "distance_mae_m": statistics.mean(map(abs, errors)) if errors else None,
        "distance_max_absolute_error_m": max(map(abs, errors)) if errors else None,
        "interpretation": "Checks HTC traversal against imported geometry, not equivalence to SUMO lane choice or traffic rules.",
        "candidate_input": provenance, "details": details}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--scenario", required=True, type=Path)
    p.add_argument("--htc", required=True, type=Path)
    p.add_argument("--simulation-id")
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    try:
        result = audit(args.scenario, args.htc, args.simulation_id)
        with args.output.open("x") as stream:
            json.dump(result, stream, indent=2, allow_nan=False)
            stream.write("\n")
    except (ValueError, OSError) as error:
        p.exit(1, f"Route audit failed: {error}\n")
    print(json.dumps({k: v for k, v in result.items() if k not in ("details", "candidate_input")}, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
