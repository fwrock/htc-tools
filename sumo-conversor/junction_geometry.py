"""Import physical SUMO internal paths without guessing a lane-changing policy."""
from collections import defaultdict
import math


def read_internal_paths(records):
    lanes, continuations = {}, defaultdict(list)
    for element in records:
        if element.tag == "edge" and element.get("function") == "internal":
            for lane in element.findall("lane"):
                lanes[lane.get("id")] = dict(lane.attrib, edge=element.get("id"))
        elif element.tag == "connection" and element.get("from", "").startswith(":"):
            continuations[(element.get("from"), element.get("fromLane"))].append(dict(element.attrib))
    return lanes, continuations


def movement_geometry(connection, lanes, continuations):
    via, path, seen = connection.get("via"), [], set()
    while via:
        if via in seen or via not in lanes:
            raise ValueError(f"Invalid internal junction path at {via}")
        seen.add(via)
        lane = lanes[via]
        path.append(lane)
        onward = [c for c in continuations[(lane["edge"], lane["index"])]
                  if c["to"] == connection["to"] and c["toLane"] == connection["toLane"]]
        if len(onward) != 1:
            raise ValueError(f"Ambiguous or disconnected internal junction path at {via}")
        via = onward[0].get("via")
    if not path:
        return None
    length = sum(float(lane["length"]) for lane in path)
    speeds = [float(lane["speed"]) for lane in path]
    points = []
    for lane in path:
        shape = [tuple(map(float, point.split(",")[:2])) for point in lane.get("shape", "").split()]
        if len(shape) < 2:
            raise ValueError(f"Missing metric shape for internal lane {lane['id']}")
        if points and math.dist(points[-1], shape[0]) > 0.1:
            raise ValueError(f"Disconnected internal lane shape at {lane['id']}")
        for point in shape:
            if not points or point != points[-1]:
                points.append(point)
    if (not math.isfinite(length) or length <= 0 or
            any(not math.isfinite(v) or v <= 0 for v in speeds) or
            any(not math.isfinite(v) for p in points for v in p)):
        raise ValueError("Invalid internal junction dimensions")
    return {"lengthMeters": length, "speedLimitMps": min(speeds),
            "shape": [{"x": x, "y": y} for x, y in points],
            "hasMetricExtent": len(points) >= 2 and
                sum(math.dist(a, b) for a, b in zip(points, points[1:])) > 0,
            "sourceLanes": [lane["id"] for lane in path],
            "segmentSpeeds": speeds}


def endpoint_position(value, length, vehicle_length, departure=False):
    if departure and value == "base":
        # SUMO's front-bumper insertion offset includes POSITION_EPS (0.1 m).
        return min(length, vehicle_length + 0.1)
    if not departure and value == "max":
        return length
    try:
        position = float(value)
    except ValueError:
        raise ValueError(f"Unsupported {'departure' if departure else 'arrival'} position {value!r}; "
                         "resolve stochastic/free insertion positions before conversion") from None
    if not math.isfinite(position):
        raise ValueError("Trip endpoint position must be finite")
    return max(0.0, min(length, length + position if position < 0 else position))
