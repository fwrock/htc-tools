#!/usr/bin/env python3
"""SUMO-first scenario import. Never tune the reference to hide HTC differences."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import gzip
import hashlib
import heapq
import json
import math
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS / "scenario-db-converter"))
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from signal_import import native_signals
from import_clock import ImportClock
from detector_placement import read_lane_graph, connector_placements
from junction_geometry import read_internal_paths, movement_geometry, endpoint_position
from scenario_output_writer import (build_simulation_json, shard_and_write_actors,
                                    write_city_map_json, write_simulation_json)
from scenario_common.streets import write_streets_csv


def xml_records(path):
    """Yield complete root children, releasing demand records as they are consumed."""
    with (gzip.open(path, "rb") if str(path).endswith(".gz") else open(path, "rb")) as f:
        context = ET.iterparse(f, events=("start", "end"))
        _, root = next(context)
        depth = 0
        for event, element in context:
            if event == "start":
                depth += 1
            else:
                if depth == 1:
                    yield element
                    root.remove(element)
                depth -= 1


class Ids:
    def __init__(self, reference=None):
        initial = json.loads(Path(reference).read_text()) if reference else {}
        if not isinstance(initial,dict) or any(not isinstance(v,dict) for v in initial.values()):
            raise ValueError('Identity reference must map categories to source-ID dictionaries')
        values = [ident for entries in initial.values() for ident in entries.values()]
        if any(type(v) is not int or not 0 < v < 2**63-1 for v in values) or len(values) != len(set(values)):
            raise ValueError('Identity reference requires globally unique positive Long IDs')
        self.maps = defaultdict(dict,initial)
        self.next = max(values,default=0)+1

    def get(self, kind, source):
        mapping = self.maps[kind]
        if source not in mapping:
            mapping[source] = self.next
            self.next += 1
        return mapping[source]


def actor(kind, ident, content, dependencies=None):
    return {"id": ident, "typeActor": f"hybrid.actor.{kind}",
            "data": {"dataType": f"model.hybrid.entity.state.{kind}State", "content": content},
            "dependencies": dependencies or {}}


def identify(ident, kind):
    return {"id": ident, "classType": f"hybrid.actor.{kind}"}


def passenger(lane):
    allow = lane.get("allow")
    return ((allow is None or "all" in allow.split() or "passenger" in allow.split())
            and "passenger" not in lane.get("disallow", "").split()
            and "all" not in lane.get("disallow", "").split())


def read_network(path, issues):
    nodes, edges, programs, connections = {}, {}, {}, []
    location = {}
    for e in xml_records(path):
        if e.tag == "location":
            location = dict(e.attrib)
        elif e.tag == "junction" and not e.get("id", "").startswith(":"):
            nodes[e.get("id")] = dict(e.attrib)
        elif e.tag == "edge" and e.get("function", "") not in ("internal", "crossing", "walkingarea"):
            lanes = [dict(l.attrib) for l in e.findall("lane") if passenger(l)]
            if not lanes:
                continue
            lengths = [float(l["length"]) for l in lanes]
            speeds = [float(l["speed"]) for l in lanes]
            if min(lengths) <= 0 or min(speeds) <= 0:
                raise ValueError(f"Nonpositive passenger lane dimensions on {e.get('id')}")
            if max(lengths) - min(lengths) > 0.01:
                issues["edges_with_different_lane_lengths"] += 1
            edges[e.get("id")] = {**e.attrib, "lanes": lanes,
                                    "length": lengths[0], "speed": max(speeds)}
        elif e.tag == "tlLogic":
            programs.setdefault(e.get("id"), []).append(deepcopy(e))
        elif e.tag == "connection" and not e.get("from", "").startswith(":"):
            connections.append(dict(e.attrib))
    used = {e[k] for e in edges.values() for k in ("from", "to")}
    missing = used - nodes.keys()
    if missing:
        raise ValueError(f"Missing junctions: {sorted(missing)[:5]}")
    nodes = {n: nodes[n] for n in sorted(used)}
    projection = location.get("projParameter", "!")
    if projection not in ("!", "-", ".", ""):
        from pyproj import CRS, Transformer
        transform = Transformer.from_crs(CRS.from_user_input(projection), "EPSG:4326", always_xy=True)
        ox, oy = map(float, location.get("netOffset", "0,0").split(","))
        for n in nodes.values():
            n["lon"], n["lat"] = transform.transform(float(n["x"]) - ox, float(n["y"]) - oy)
    else:
        issues["local_coordinates_are_not_geographic"] += 1
        # Preserve metric coordinates in metadata; local display anchor only.
        for n in nodes.values():
            n["lon"], n["lat"] = float(n["x"]) / 111320, float(n["y"]) / 111320
    return nodes, edges, programs, connections, location


def vehicles(paths, stats):
    """Merge independently sorted route files without retaining the city demand in RAM."""
    types = {"DEFAULT_VEHTYPE": ET.Element("vType", id="DEFAULT_VEHTYPE")}

    def records(path):
        named = {}
        previous = -math.inf
        for e in xml_records(path):
            if e.tag == "vType":
                if e.get("id") in types and ET.tostring(types[e.get("id")]) != ET.tostring(e):
                    raise ValueError(f"Conflicting vType {e.get('id')}")
                types[e.get("id")] = deepcopy(e)
            elif e.tag == "route":
                named[e.get("id")] = e.get("edges", "").split()
            elif e.tag == "vehicle":
                stats["vehicles_read"] += 1
                vt = types.get(e.get("type", "DEFAULT_VEHTYPE"))
                if vt is None:
                    raise ValueError(f"Undefined vType {e.get('type')}; distributions need duarouter first")
                if vt.get("vClass", "passenger") != "passenger" or e.get("line"):
                    stats["excluded_non_passenger"] += 1
                    continue
                try:
                    depart = float(e.get("depart", ""))
                except ValueError:
                    raise ValueError(f"Vehicle {e.get('id')} needs a numeric departure") from None
                if not math.isfinite(depart) or depart < previous:
                    raise ValueError(f"Routes must have finite, sorted departures: {path}")
                previous = depart
                if e.find("stop") is not None:
                    raise ValueError(f"Passenger stops are unsupported: {e.get('id')}")
                route = e.find("route")
                route_edges = route.get("edges", "").split() if route is not None else named.get(e.get("route"))
                if not route_edges:
                    raise ValueError(f"Vehicle {e.get('id')} needs an explicit route; resolve distributions/trips with duarouter first")
                yield depart, e.get("id"), deepcopy(e), deepcopy(vt), route_edges
            elif e.tag in ("flow", "trip", "person", "personFlow", "vTypeDistribution", "routeDistribution"):
                raise ValueError(f"Unsupported demand <{e.tag}> in {path}; expand/resolve with duarouter first")
    yield from heapq.merge(*(records(p) for p in paths), key=lambda r: (r[0], r[1]))



def fixed_speed_factor(vehicle, vehicle_type):
    value = vehicle.get('speedFactor')
    if value is None:
        if float(vehicle_type.get('speedDev', '0.1')) != 0:
            return None
        value = vehicle_type.get('speedFactor', '1')
        if value.startswith(('norm(', 'normc(')):
            return None
    factor = float(value)
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError('Invalid source speedFactor')
    return factor


def set_option(root, section, name, value):
    parent = root.find(section)
    if parent is None:
        parent = ET.SubElement(root, section)
    el = parent.find(name)
    if el is None:
        el = ET.SubElement(parent, name)
    el.set("value", str(value))


def dump(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def convert(args):
    clock = ImportClock(args.tick_duration, args.micro_step)
    if args.tick_duration != 1.0 and args.simulation_mode != "MICRO":
        raise ValueError("Fractional runtime clocks require MICRO mode")
    horizon_ticks = clock.exact_ticks(args.duration, "Simulation horizon")
    if args.lane_changing is None:
        args.lane_changing = "mobil" if args.simulation_mode == "MICRO" else "disabled"
    if args.lane_changing != "disabled" and args.simulation_mode != "MICRO":
        raise ValueError("Active native lane changing requires MICRO mode")
    if args.micro_entry is None:
        args.micro_entry = "queued" if args.simulation_mode == "MICRO" else "legacy"
    if args.micro_entry == "queued" and args.simulation_mode != "MICRO":
        raise ValueError("Queued entry requires MICRO mode")
    source_cfg = args.sumocfg.resolve()
    cfg = ET.parse(source_cfg).getroot()
    base = source_cfg.parent
    configured_net, configured_routes = cfg.find("input/net-file"), cfg.find("input/route-files")
    if args.net_file is None and configured_net is None:
        raise ValueError("Configuration needs input/net-file or --net-file")
    if not args.route_files and configured_routes is None:
        raise ValueError("Configuration needs input/route-files or --route-files")
    net = (args.net_file or base / configured_net.get("value")).resolve()
    routes = args.route_files or [base / p.strip() for p in configured_routes.get("value").split(",")]
    routes = [p.resolve() for p in routes]
    for p in [net, *routes]:
        if not p.is_file():
            raise ValueError(f"Missing input: {p}")
    out = args.output.resolve()
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"Output must be empty (prevents stale shards): {out}")
    issues, stats, ids = Counter(), Counter(), Ids(args.id_map_reference)
    configured_step = cfg.find("time/step-length")
    reference_step = args.sumo_step if args.sumo_step is not None else float(configured_step.get("value") if configured_step is not None else "1")
    if args.simulation_mode == "MICRO" and not math.isclose(reference_step, args.micro_step):
        issues["sumo_and_htc_micro_integration_steps_differ"] = 1
    print(f"Reading network: {net}", flush=True)
    nodes, edges, programs, conns, location = read_network(net, issues)
    for n in nodes:
        ids.get("node", n)
    for e in sorted(edges):
        ids.get("link", e)
    nas, las = {}, []
    incoming = defaultdict(list)
    for name, e in edges.items():
        incoming[e["to"]].append(ids.get("link", name))
    for name, n in nodes.items():
        nas[name] = actor("Node", ids.get("node", name), {
            "startTick": 0, "scheduleOnTimeManager": False, "latitude": n["lat"], "longitude": n["lon"],
            "links": incoming[name], "connections": {}, "approachConnections": {}, "signals": {},
            "busStops": {}, "subwayStations": {}})
    for name in sorted(edges):
        e = edges[name]
        fr, to = ids.get("node", e["from"]), ids.get("node", e["to"])
        speed = e["speed"] * 3.6
        las.append(actor("Link", ids.get("link", name), {
            "startTick": 0, "scheduleOnTimeManager": False, "from": fr, "to": to,
            "length": e["length"], "lanes": len(e["lanes"]), "speedLimit": speed,
            "capacity": args.capacity_per_lane * len(e["lanes"]), "freeSpeed": speed,
            "currentSpeed": speed, "congestionFactor": 1.0, "registered": [],
            "simulationMode": args.simulation_mode, "microTimeStep": args.micro_step,
            "microTicksPerGlobalTick": clock.micro_steps_per_tick, "vehiclesByLane": {},
            "microEntry": {"enabled": args.micro_entry == "queued", "avoidWeavingConflicts": True},
            "laneChanging": {"model": {"mobil":"Mobil","lc2013":"Lc2013","disabled":"Disabled"}[args.lane_changing],
                "politeness": 0.5, "safeDeceleration": 4.0, "accelerationThreshold": 0.1,
                "biasToRight": 0.2, "minGapMeters": 2.0, "cooldownSeconds": 2.0,
                "strategicLookaheadMeters": 150.0, "strategicCooldownSeconds": 0.2,
                "cooperativeStrategicChanges": True},
            "laneConfigurations": [{"laneId": i, "laneType": "NORMAL", "width": float(l.get("width", "3.2")),
                                    "speedLimit": float(l["speed"]) * 3.6}
                                   for i, l in enumerate(e["lanes"])]},
            {"from_node": identify(fr, "Node"), "to_node": identify(to, "Node")}))
    roads_by_id = {a["id"]: a for a in las}
    detector_map = {}
    signals = []
    issues["sumo_unsignalized_turn_priority_not_reproduced"] = 1
    if args.micro_entry == 'queued':
        issues['queued_micro_entry_uses_native_space_and_weaving_rules'] = 1
    internal_option = cfg.find("processing/no-internal-links")
    source_has_internal = internal_option is None or internal_option.get("value", "false").lower() not in ("true", "1")
    geometry_enabled = args.simulation_mode == "MICRO" and args.junction_geometry and source_has_internal
    if args.destination_lanes == 'route' and not geometry_enabled:
        raise ValueError('Route-aware destination lanes require MICRO junction geometry')
    if args.destination_lanes == 'route':
        for node in nas.values(): node['data']['content']['routeAwareJunctionLanes'] = True
        issues['destination_lane_selection_uses_native_route_and_connector_capacity'] = 1
    if source_has_internal and not geometry_enabled:
        issues["sumo_internal_junction_geometry_not_imported"] = 1
    issues[{"mobil":"sumo_lc2013_differs_from_native_mobil", "lc2013":"native_lc2013_is_supported_subset",
            "disabled":"sumo_lane_choice_not_imported"}[args.lane_changing]] = 1
    issues["htc_capacity_is_estimated_not_calibrated"] = 1
    issues["source_lane_insertion_policy_differs"] = 1
    if args.simulation_mode == "MICRO":
        issues["htc_boundary_remainder_transfer_disabled"] = 1
        issues["htc_cross_link_following_disabled"] = 1
    if not args.precomputed_routes:
        issues["independent_htc_routing_may_change_first_last_edges_and_path"] = 1
        issues["independent_routing_geometry_covers_selected_source_movements_only"] = 1
        issues["independent_routing_source_endpoint_positions_not_applied"] = 1
    if args.simulation_mode != "MICRO":
        issues["meso_source_endpoint_positions_not_applied"] = 1
    out.mkdir(parents=True, exist_ok=True)
    data = out / "data"
    data.mkdir()
    internal_lanes, continuations = read_internal_paths(xml_records(net)) if geometry_enabled else ({}, {})
    connections_by_pair = defaultdict(list)
    for connection in conns:
        if connection["from"] in edges and connection["to"] in edges:
            permitted = {l["index"] for l in edges[connection["from"]]["lanes"]}
            destination = {l["index"] for l in edges[connection["to"]]["lanes"]}
            if connection["fromLane"] in permitted and connection["toLane"] in destination:
                connections_by_pair[(connection["from"], connection["to"])].append(connection)
                incoming_lane = next(i for i,l in enumerate(edges[connection["from"]]["lanes"]) if l["index"] == connection["fromLane"])
                outgoing_lane = next(i for i,l in enumerate(edges[connection["to"]]["lanes"]) if l["index"] == connection["toLane"])
                config = dict(outgoingLinkId=ids.get("link",connection["to"]),fromLane=incoming_lane,toLane=outgoing_lane)
                road = roads_by_id[ids.get("link",connection["from"])]["data"]["content"]
                if config not in road.setdefault("laneConnections",[]):
                    road["laneConnections"].append(config)
    imported_movements, junction_sources = set(), {}
    roads_by_id = {a["id"]: a for a in las}

    def import_movement(incoming_edge, outgoing_edge):
        pair = incoming_edge, outgoing_edge
        if not geometry_enabled or pair in imported_movements:
            return
        imported_movements.add(pair)
        candidates = sorted(connections_by_pair[pair], key=lambda c: (int(c["fromLane"]), int(c["toLane"]), c.get("via", "")))
        if not candidates:
            raise ValueError(f"No passenger lane connection for {pair}")
        by_lane = defaultdict(list)
        for candidate in candidates:
            by_lane[candidate["fromLane"]].append(candidate)
        def aspect_signature(connection):
            if not connection.get('tl'): return None
            return (connection['tl'], tuple(tuple('G' if v in 'Gg' else 'y' if v in 'yY' else 'O' if v in 'Oo' else 'r'
                for v in (phase.get('state')[int(connection['linkIndex'])] for phase in program.findall('phase')))
                for program in programs.get(connection['tl'], [])))
        for source_lane, options in by_lane.items():
            selected = options[:1]
            if args.destination_lanes == 'route':
                selected = [c for c in options if aspect_signature(c) == aspect_signature(options[0])]
                if len(selected) != len(options):
                    issues['destination_lane_signal_variants_restrict_choice'] += 1
            elif len(options) > 1:
                issues["multiple_destination_lanes_use_first_legal_target_lane"] += 1
            for candidate in selected:
                from_lane = next(i for i,l in enumerate(edges[incoming_edge]["lanes"]) if l["index"] == source_lane)
                to_lane = next(i for i,l in enumerate(edges[outgoing_edge]["lanes"]) if l["index"] == candidate["toLane"])
                geometry = movement_geometry(candidate, internal_lanes, continuations)
                if geometry is None:
                    continue
                if len(set(geometry["segmentSpeeds"])) > 1:
                    issues["internal_chain_uses_minimum_segment_speed"] += 1
                connector_id = ids.get("junction", f"{incoming_edge}:{candidate['fromLane']}->{outgoing_edge}:{candidate['toLane']}")
                incoming_id, outgoing_id = ids.get("link", incoming_edge), ids.get("link", outgoing_edge)
                node_name = edges[incoming_edge]["to"]
                node_id = ids.get("node", node_name)
                geometry_state = {k: geometry[k] for k in ("lengthMeters", "speedLimitMps", "shape")}
                geometry_state.update(nodeId=node_id, incomingLinkId=incoming_id, outgoingLinkId=outgoing_id)
                speed = geometry["speedLimitMps"] * 3.6
                connector = actor("Link", connector_id, {
                    "startTick": 0, "scheduleOnTimeManager": False, "from": node_id, "to": node_id,
                    "length": geometry["lengthMeters"], "lanes": 1, "speedLimit": speed,
                    "freeSpeed": speed, "currentSpeed": speed, "capacity": args.capacity_per_lane,
                    "registered": [], "simulationMode": "MICRO", "microTimeStep": args.micro_step,
                    "microTicksPerGlobalTick": clock.micro_steps_per_tick, "vehiclesByLane": {}},
                    {"from_node": identify(node_id, "Node"), "to_node": identify(node_id, "Node")})
                if geometry["hasMetricExtent"]:
                    connector["data"]["content"]["junctionGeometry"] = geometry_state
                else:
                    # SUMO retains nominal positive lengths for some collapsed junction shapes.
                    issues["internal_connector_metric_coordinates_unavailable"] += 1
                las.append(connector)
                connector["data"]["content"]["microEntry"] = {"enabled": args.micro_entry == "queued", "avoidWeavingConflicts": True}
                node = nas[node_name]["data"]["content"]
                node["links"].append(connector_id)
                node.setdefault("junctionMovements", []).append({"incomingLinkId": incoming_id,
                    "outgoingLinkId": outgoing_id, "connectorLinkId": connector_id,
                    "incomingLane": from_lane, "outgoingLane": to_lane,
                    **({"continuationLanes": roads_by_id[outgoing_id]["data"]["content"].get("laneConnections", [])}
                       if args.destination_lanes == 'route' else {})})
                approach = roads_by_id[incoming_id]["data"]["content"]
                limits = approach.setdefault("exitSpeedLimitsMps", {})
                if outgoing_id in limits and not math.isclose(limits[outgoing_id],geometry["speedLimitMps"]):
                    issues["lane_dependent_approach_turn_speed_uses_minimum"] += 1
                limits[outgoing_id] = min(limits.get(outgoing_id,float("inf")),geometry["speedLimitMps"])
                approach.setdefault("downstreamConnectors", {})[outgoing_id] = connector_id
                junction_sources[str(connector_id)] = {"incoming_edge": incoming_edge, "outgoing_edge": outgoing_edge,
                                                      "source_lanes": geometry["sourceLanes"], "incoming_lane": from_lane, "outgoing_lane": to_lane,
                                                      "metric_coordinates_available": geometry["hasMetricExtent"]}
    sumo = out / "sumo"
    sumo.mkdir()
    selected_types, chunk, seen = set(), [], set()
    unresolved_speed_types = set()
    if args.speed_factors == 'reference' and args.vehicle_parameters != 'source':
        raise ValueError('Reference speed factors require source vehicle parameters')
    car_files = car_count = 0
    valid_turns = {(c["from"], c["to"]) for c in conns}

    def flush():
        nonlocal car_files
        if chunk:
            with open(data / f"cars_{car_files}.json", "w") as f:
                json.dump(chunk, f)
            car_files += 1
            chunk.clear()

    with open(sumo / "selected.rou.xml", "w") as sf, open(out / "vehicle_map.jsonl", "w") as mapping:
        sf.write('<?xml version="1.0" encoding="UTF-8"?>\n<routes>\n')
        for depart, source_id, vehicle, vt, route in vehicles(routes, stats):
            if depart < args.begin or depart >= args.end:
                stats["outside_departure_window"] += 1
                continue
            digest = hashlib.sha256(f"{args.seed}:{source_id}".encode()).digest()
            if int.from_bytes(digest[:8], "big") / 2**64 >= args.sample:
                stats["sampled_out"] += 1
                continue
            if args.max_vehicles is not None and car_count >= args.max_vehicles:
                break
            if source_id in seen:
                raise ValueError(f"Duplicate selected vehicle id: {source_id}")
            seen.add(source_id)
            if any(e not in edges for e in route):
                raise ValueError(f"Vehicle {source_id} uses missing/non-passenger edges")
            if any(edges[a]["to"] != edges[b]["from"] or (a, b) not in valid_turns for a, b in zip(route, route[1:])):
                raise ValueError(f"Disconnected or illegal route: {source_id}")
            departure_tick = clock.exact_ticks(depart, f"Fractional departure for {source_id}")
            ident = ids.get("car", source_id)
            for a, b in zip(route, route[1:]):
                import_movement(a, b)
            fr, to = ids.get("node", edges[route[0]]["from"]), ids.get("node", edges[route[-1]]["to"])
            content = {"startTick": departure_tick, "scheduleOnTimeManager": True, "origin": fr,
                       "destination": to, "actorType": "Car", "size": float(vt.get("length", "5")),
                       "distance": 0, "currentSimulationMode": "MESO", "microState": None,
                       "microAcceleration": float(vt.get("accel", "2.6")),
                       "microDeceleration": float(vt.get("decel", "4.5")),
                       "microDepartPosition": endpoint_position(vehicle.get("departPos", "base"),
                            edges[route[0]]["length"], float(vt.get("length", "5")), True),
                       "microArrivalPosition": endpoint_position(vehicle.get("arrivalPos", "max"),
                            edges[route[-1]]["length"], float(vt.get("length", "5"))),
                       "precomputedRoute": [{"linkId": ids.get("link", e), "nodeId": ids.get("node", edges[e]["to"])}
                                            for e in route] if args.precomputed_routes else None}
            if args.lane_changing == 'lc2013':
                lc_fields = {'strategic':('lcStrategic',1), 'cooperative':('lcCooperative',1),
                    'speedGain':('lcSpeedGain',1), 'keepRight':('lcKeepRight',1),
                    'lookaheadLeft':('lcLookaheadLeft',2), 'speedGainRight':('lcSpeedGainRight',.1),
                    'speedGainRemainTimeSeconds':('lcSpeedGainRemainTime',20)}
                parameters={key:float(vt.get(source,str(default))) for key,(source,default) in lc_fields.items()}
                if any(not math.isfinite(value) or value<0 or (key=='lookaheadLeft' and value==0)
                       for key,value in parameters.items()):
                    raise ValueError(f'Invalid native LC2013 parameter for {source_id}')
                content['microLc2013']=parameters
            if args.driver_randomness == 'source':
                sigma = float(vt.get('sigma','0.5'))
                if not math.isfinite(sigma) or not 0 <= sigma <= 1:
                    raise ValueError(f'Invalid sigma for {source_id}')
                sigma_step = float(vt.get('sigmaStep',str(reference_step)))
                if sigma > 0 and (not math.isfinite(sigma_step) or
                        not math.isclose(sigma_step,args.micro_step,rel_tol=0,abs_tol=1e-9)):
                    raise ValueError('Driver randomness requires source sigmaStep to match the HTC physics step')
                if not -(2**63) <= args.seed < 2**63:
                    raise ValueError('Driver random seed must fit a signed 64-bit integer')
                content.update(microSigma=sigma,microRandomSeed=args.seed)
                if sigma > 0:
                    stats['htc_stochastic_cars'] += 1
            if args.vehicle_parameters == "source":
                for native, source, default in (("microMinGap", "minGap", 2.5),
                                                ("microReactionTime", "tau", 1.0),
                                                ("microMaxSpeed", "maxSpeed", 55.55)):
                    value = float(vt.get(source, str(default)))
                    if not math.isfinite(value) or value < 0 or (source != "minGap" and value == 0):
                        raise ValueError(f"Invalid {source} for {source_id}")
                    content[native] = value
                if args.speed_factors != 'legacy':
                    desired = float(vt.get('desiredMaxSpeed', '2778'))
                    if not math.isfinite(desired) or desired <= 0:
                        raise ValueError(f'Invalid desiredMaxSpeed for {source_id}')
                    content['microDesiredMaxSpeed'] = desired
                    factor = fixed_speed_factor(vehicle, vt)
                    if args.speed_factors == 'fixed' and factor is not None:
                        content['microSpeedFactor'] = factor
                        stats['htc_source_speed_factors'] += 1
                    elif args.speed_factors == 'fixed':
                        unresolved_speed_types.add(vt.get('id'))
            if not args.precomputed_routes:
                content.update(microDepartPosition=0.0, microArrivalPosition=None)
            if len(route) == 1 and args.precomputed_routes and content["microArrivalPosition"] < content["microDepartPosition"]:
                raise ValueError(f"Arrival before departure position for {source_id}")
            chunk.append(actor("Car", ident, content, {"from_node": identify(fr, "Node"), "to_node": identify(to, "Node")}))
            for key in ("microAcceleration", "microDeceleration"):
                if not math.isfinite(content[key]) or content[key] <= 0:
                    raise ValueError(f"Invalid {key} for {source_id}")
            # Preserve all source vehicle attributes, types and route children. Named routes
            # are inlined so the paired subset is self-contained.
            vehicle.attrib.pop("route", None)
            existing = vehicle.find("route")
            if existing is None:
                ET.SubElement(vehicle, "route", edges=" ".join(route))
            tid = vt.get("id")
            if tid not in selected_types:
                sf.write(ET.tostring(vt, encoding="unicode") + "\n")
                selected_types.add(tid)
                if args.lane_changing == 'lc2013':
                    if any(key.startswith('lc') and key not in {source for source,_ in lc_fields.values()} for key in vt.attrib):
                        issues['unsupported_lc2013_parameters_require_review'] += 1
                    if vt.get('laneChangeModel','LC2013') != 'LC2013':
                        issues['source_lane_change_model_differs_from_native_lc2013'] += 1
                # These are live engine defaults, not values configurable through microState.
                defaults = {} if args.driver_randomness == 'source' else {"sigma": 0.0}
                if args.vehicle_parameters == "legacy":
                    defaults.update(minGap=2.0, tau=1.0)
                sumo_defaults = {"accel": 2.6, "decel": 4.5, "minGap": 2.5, "tau": 1.0, "sigma": 0.5}
                for key, expected in defaults.items():
                    if float(vt.get(key, str(sumo_defaults[key]))) != expected:
                        issues[f"vtypes_with_unmapped_{key}"] += 1
                if (args.speed_factors == 'legacy' or args.vehicle_parameters == 'legacy') and (vt.get("speedFactor", "1") != "1" or vt.get("speedDev", "0.1") != "0"):
                    issues["vtypes_with_unmapped_speed_distribution"] += 1
                if vt.get("carFollowModel", "Krauss") != "Krauss":
                    issues["unsupported_car_following_model"] += 1
                if vt.find("carFollowing-Krauss") is not None:
                    issues["nested_car_following_parameters_require_review"] += 1
                if args.vehicle_parameters == "legacy" and vt.get("maxSpeed") is not None:
                    issues["source_vtype_max_speed_not_configurable_in_htc"] += 1
            sf.write(ET.tostring(vehicle, encoding="unicode") + "\n")
            mapping.write(json.dumps({"sumo_id": source_id, "htc_id": ident, "depart": depart,
                                      "first_edge": route[0], "last_edge": route[-1]}) + "\n")
            car_count += 1
            if len(chunk) >= args.items_per_file:
                flush()
        flush()
        sf.write("</routes>\n")
    if not car_count:
        raise ValueError("No passenger vehicles selected; change departure window/sample")
    if args.signals == "preserve":
        source_lanes,source_connections=read_lane_graph(xml_records(net))
        signals=native_signals(programs,conns,edges,nas,roads_by_id,ids,issues,actor,identify,
            seconds_per_tick=args.tick_duration,statistics=stats,detector_map=detector_map,
            source_lanes=source_lanes,source_connections=source_connections,
            internal_placements=connector_placements(junction_sources,source_lanes),
            all_links={a["id"]:a for a in las})
        if args.simulation_mode != "MICRO" and any(a["data"]["content"]["program"]["control"] == "GapActuated" for a in signals):
            raise ValueError("Native gap-actuated detector control requires MICRO mode")
    counts = shard_and_write_actors(list(nas.values()) + las + signals, data, args.items_per_file)
    city = {"directed": True, "nodes": [
        {"id": a["id"], "resourceId": a["id"], "classType": "hybrid.actor.Node",
         "latitude": a["data"]["content"]["latitude"], "longitude": a["data"]["content"]["longitude"]}
        for a in nas.values()], "edges": [
        {"source_id": a["data"]["content"]["from"], "target_id": a["data"]["content"]["to"],
         "weight": a["data"]["content"]["length"], "label": {"id": a["id"], "resourceId": a["id"],
          "classType": "hybrid.actor.Link", "length": a["data"]["content"]["length"]}}
        for a in las]}
    write_city_map_json(city, data)
    dump(out / "junction_map.json", junction_sources)
    dump(out / "detector_map.json", detector_map)
    counts["cars"] = {"files": car_files, "count": car_count, "entityLifecycle": "DYNAMIC", "loadingStrategy": "PROGRESSIVE"}
    sim = build_simulation_json(out.name, args.name, "Imported from SUMO; see parity_report.json before validation",
                                counts, str(out.parent), end_tick=horizon_ticks, tick_duration=args.tick_duration, random_seed=args.seed)
    write_simulation_json(out, sim)
    write_streets_csv(out)
    if args.htc_base:
        prefix = str(out)
        for source in sim["actorsDataSources"]:
            source["dataSource"]["info"]["path"] = source["dataSource"]["info"]["path"].replace(prefix, args.htc_base.rstrip("/"), 1)
        sim["cityMapFile"] = sim["cityMapFile"].replace(prefix, args.htc_base.rstrip("/"), 1)
        write_simulation_json(out, sim)
    # Preserve original reference options, including car physics, signal programs, seed,
    # teleports and step length. Only dataset selection, horizon and output paths change.
    paired = deepcopy(cfg)
    set_option(paired, "input", "net-file", net)
    set_option(paired, "input", "route-files", sumo / "selected.rou.xml")
    additional = paired.find("input/additional-files")
    if additional is not None:
        additional.set("value", ",".join(str((base / p.strip()).resolve()) for p in additional.get("value").split(",")))
        issues["additional_files_require_semantic_review"] += 1
    for e in list(paired.findall("output")):
        paired.remove(e)
    set_option(paired, "time", "begin", 0)
    set_option(paired, "time", "end", args.duration)
    if args.sumo_step is not None:
        set_option(paired, "time", "step-length", args.sumo_step)
    if args.signals == "off":
        set_option(paired, "processing", "tls.all-off", "true")
    set_option(paired, "output", "tripinfo-output", sumo / "tripinfo.xml")
    set_option(paired, "output", "tripinfo-output.write-unfinished", "true")
    set_option(paired, "output", "summary-output", sumo / "summary.xml")
    if args.speed_factors == 'reference':
        set_option(paired, 'output', 'precision', 12)
        issues['source_speed_factors_await_reference'] = car_count
    if unresolved_speed_types:
        issues['vtypes_with_unmapped_speed_distribution'] = len(unresolved_speed_types)
    if stats.get('htc_stochastic_cars'):
        issues['driver_randomness_uses_native_counter_stream'] = 1
    if args.fcd:
        set_option(paired, "output", "fcd-output", sumo / "fcd.xml.gz")
    ET.indent(paired)
    ET.ElementTree(paired).write(sumo / "reference.sumocfg", encoding="utf-8", xml_declaration=True)
    stats.update(nodes=len(nodes), links=len(las), road_links=len(edges), junction_connectors=len(junction_sources),
                 cars=car_count, htc_signal_controllers=len(signals),
                 source_signal_controllers=len(programs),
                 htc_signal_detectors=len({d["id"] for a in las for d in a["data"]["content"].get("detectors",[])}),
                 htc_signal_detector_placements=sum(len(a["data"]["content"].get("detectors",[])) for a in las),
                 htc_lane_changing_links=sum(a["data"]["content"].get("laneChanging",{}).get("model") in ("Mobil","Lc2013") for a in las))
    stats['htc_queued_entry_links'] = sum(a['data']['content'].get('microEntry',{}).get('enabled',False) for a in las)
    report = {"reference": "SUMO", "source_config": str(source_cfg),
              "sumo_reference_config": str(sumo / "reference.sumocfg"),
              "same_selected_vehicle_ids_departures_and_source_routes": True,
              "htc_uses_source_routes": args.precomputed_routes,
              "strict_validation_ready": not bool(issues), "differences_requiring_review": dict(issues),
              "statistics": dict(stats), "signals": args.signals,
              "time_parameters": {"sumo_step_seconds": reference_step, "htc_global_tick_seconds": args.tick_duration,
                                  "htc_micro_step_seconds": args.micro_step},
              "note": "Conversion is not calibration. Run SUMO first; resolve/quantify model gaps before treating HTC agreement as validation."}
    if args.id_map_reference:
        report['identity_reference'] = {'path': str(args.id_map_reference.resolve()),
            'sha256': hashlib.sha256(args.id_map_reference.read_bytes()).hexdigest()}
    dump(out / "parity_report.json", report)
    dump(out / "id_map.json", ids.maps)
    dump(out / "scenario_metadata.json", {"name": args.name, "source": {"sumocfg": str(source_cfg),
         "network": str(net), "route_files": [str(p) for p in routes], "location": location},
         "statistics": dict(stats), "configuration": {k: str(v) if isinstance(v, Path) else v
         for k, v in vars(args).items() if k != "route_files"}})
    (out / "GENERATION_REPORT.md").write_text(
        f"# {args.name}\n\nSUMO is the reference; {car_count:,} passenger vehicles selected.\n\n"
        "Source routes, vehicle types and departure attributes are preserved in the SUMO subset.\n"
        "HTC model differences are listed in `parity_report.json`; this package is not yet proof of parity.\n\n"
        f"Run the reference first:\n\n```sh\nsumo -c '{sumo / 'reference.sumocfg'}'\n```\n")
    print(json.dumps(report, indent=2), flush=True)
    if args.strict_parity and issues:
        raise ValueError("Strict parity failed; inspect parity_report.json (diagnostic package retained)")
    if args.run_sumo:
        from run_reference import run_reference
        run_reference(out, args.sumo_binary)
        if args.speed_factors == 'reference':
            from resolve_speed_factors import resolve
            resolve(out)
            report = json.loads((out/'parity_report.json').read_text())
    return report


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sumocfg", required=True, type=Path)
    p.add_argument("--net-file", type=Path)
    p.add_argument("--route-files", type=Path, nargs="+", help="Override demand inputs; useful for a car-only BeST baseline")
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--name", default="SUMO to HTC")
    p.add_argument("--precomputed-routes", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--begin", type=int, default=0, help="Inclusive departure filter, seconds; no time shifting")
    p.add_argument("--end", type=int, default=86400, help="Exclusive departure filter, seconds")
    p.add_argument("--duration", type=int, default=86400, help="Shared absolute simulation end, seconds")
    p.add_argument("--sample", type=float, default=1.0)
    p.add_argument("--max-vehicles", type=int)
    p.add_argument("--seed", type=int, default=42, help="Demand sampling and HTC seed; source SUMO seed is preserved")
    p.add_argument("--simulation-mode", choices=("MICRO", "MESO"), default="MICRO")
    p.add_argument("--junction-geometry", action=argparse.BooleanOptionalAction, default=True,
                   help="Import internal junction paths for selected movements in MICRO mode")
    p.add_argument("--tick-duration", type=float, default=1.0,
                   help="Physical seconds per HTC runtime tick; 0.1 enables fine boundary/signal exchange (MICRO only)")
    p.add_argument("--micro-step", type=float, default=0.1)
    p.add_argument("--sumo-step", type=float, help="Explicitly override the source SUMO step, otherwise preserve it")
    p.add_argument("--capacity-per-lane", type=float, default=1800, help="HTC-only capacity estimate (SUMO has no direct equivalent)")
    p.add_argument("--items-per-file", type=int, default=50000)
    p.add_argument("--htc-base", help="Scenario root path as mounted inside the HTC container")
    p.add_argument("--lane-changing", choices=("disabled", "mobil", "lc2013"),
                   help="Native per-Link model; default is mobil for MICRO and disabled for MESO")
    p.add_argument("--id-map-reference", type=Path,
                   help="Reserve an existing identity map so new connectors do not change driver random-stream identities")
    p.add_argument("--destination-lanes", choices=("first", "route"), default="first",
                   help="Retain the legacy first connector or select among signal-compatible connectors by next-turn lane distance")
    p.add_argument("--micro-entry", choices=("queued", "legacy"),
                   help="Preserve entry positions and prevent short-link weaving conflicts; default queued in MICRO")
    p.add_argument("--vehicle-parameters", choices=("source", "legacy"), default="source",
                   help="Import source minGap, tau and maxSpeed; legacy retains HTC defaults")
    p.add_argument('--speed-factors', choices=('legacy','fixed','reference'), default='fixed',
                   help='Import fixed source factors, or resolve recorded per-vehicle factors after the reference run')
    p.add_argument('--driver-randomness',choices=('disabled','source'),default='disabled',
                   help='Import sigma and use seeded per-physics-step dawdling; disabled preserves legacy behavior')
    p.add_argument("--signals", choices=("preserve", "off"), default="preserve")
    p.add_argument("--strict-parity", action="store_true", help="Fail if any model mismatch is detected; keep diagnostics")
    p.add_argument("--fcd", action="store_true", help="Record reference trajectories (can be large)")
    p.add_argument("--run-sumo", action="store_true", help="Run the SUMO reference after conversion")
    p.add_argument("--sumo-binary", default="sumo")
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if not (0 <= args.begin < args.end <= args.duration and 0 < args.sample <= 1):
        p.error("Require 0 <= begin < end <= duration and 0 < sample <= 1")
    if args.items_per_file < 1 or (args.max_vehicles is not None and args.max_vehicles < 1):
        p.error("Shard size and maximum vehicles must be positive")
    if not math.isfinite(args.capacity_per_lane) or args.capacity_per_lane <= 0:
        p.error("capacity-per-lane must be finite and positive")
    if args.sumo_step is not None and (not math.isfinite(args.sumo_step) or args.sumo_step <= 0):
        p.error("sumo-step must be finite and positive")
    try:
        convert(args)
    except (ValueError, OSError, RuntimeError, ET.ParseError, subprocess.CalledProcessError) as error:
        p.exit(1, f"Conversion failed: {error}\n")


if __name__ == "__main__":
    main()
