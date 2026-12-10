"""Build CityFlow-format grid road networks and random car/truck demand."""
import random

from .engine import CAR, TRUCK
from .roadnet import TAPER, into_lanes, turn_lanes

DIRS = [(1, 0), (0, 1), (-1, 0), (0, -1)]  # E, N, W, S


def grid(rows=3, cols=3, spacing=300.0, lanes=3, speed=16.67, green=30, left_green=15, yellow=3,
         turn_lanes_at=(), turn_lane=61.0):
    """rows x cols signalised grid, ringed by virtual (entry/exit) intersections.

    turn_lanes_at: ids of intersections where every road gets an added left-turn lane, turn_lane metres long.
    """
    def name(i, j):
        return f"intersection_{i}_{j}"

    def is_virtual(i, j):
        return i in (0, cols + 1) or j in (0, rows + 1)

    nodes = [(i, j) for i in range(cols + 2) for j in range(rows + 2)
             if not (i in (0, cols + 1) and j in (0, rows + 1))]
    nodeset = set(nodes)
    roads = []
    for i, j in nodes:
        for d, (dx, dy) in enumerate(DIRS):
            k = (i + dx, j + dy)
            if k in nodeset and not (is_virtual(i, j) and is_virtual(*k)):
                roads.append({
                    "id": f"road_{i}_{j}_{d}", "_dir": d, "_from": (i, j), "_to": k,
                    "points": [{"x": i * spacing, "y": j * spacing}, {"x": k[0] * spacing, "y": k[1] * spacing}],
                    "lanes": [{"width": 4.0, "maxSpeed": speed} for _ in range(lanes)],
                    "startIntersection": name(i, j), "endIntersection": name(*k),
                })

    turn_lane = min(turn_lane, (spacing - 40) / 2 - TAPER)
    for r in roads:
        ends = [turn_lane if name(*r[k]) in turn_lanes_at else 0.0 for k in ("_from", "_to")]
        r["_extra"] = int(ends[1] > 0)
        if any(ends):
            r["widen"] = ends
        if r["_extra"]:
            r["lanes"].insert(0, {"width": 4.0, "maxSpeed": speed, "pocket": turn_lane})
    end_lanes = into_lanes(lanes)
    turn = {0: "go_straight", 1: "turn_left", 3: "turn_right"}

    inters = []
    for i, j in nodes:
        v = is_virtual(i, j)
        here = (i, j)
        inc = [r for r in roads if r["_to"] == here]
        out = [r for r in roads if r["_from"] == here]
        links = []
        if not v:
            for a in inc:
                for b in out:
                    t = turn.get((b["_dir"] - a["_dir"]) % 4)
                    if t:
                        links.append({"type": t, "startRoad": a["id"], "endRoad": b["id"], "_axis": a["_dir"] % 2,
                                      "laneLinks": [{"startLaneIndex": s, "endLaneIndex": e, "points": []}
                                                    for s in turn_lanes(lanes + a["_extra"])[t]
                                                    for e in (e + b["_extra"] for e in end_lanes[t])
                                                    if t != "go_straight"  # no changing lanes while crossing
                                                    or s - a["_extra"] == e - b["_extra"]]})
        phases = []
        if links:
            for axis in (0, 1):  # 0 = east-west, 1 = north-south
                # right turns share the straight-ahead light; only left turns have their own
                # (with one lane and no added left-turn lane, everyone shares one light)
                one = lanes == 1 and name(i, j) not in turn_lanes_at
                shared = ("go_straight", "turn_right") + (("turn_left",) if one else ())
                for moves, dur in ((shared, green), (("turn_left",), left_green))[:1 if one else 2]:
                    sel = [k for k, l in enumerate(links) if l["_axis"] == axis and l["type"] in moves]
                    if sel:
                        phases.append({"time": dur, "availableRoadLinks": sel})
                        phases.append({"time": yellow, "availableRoadLinks": []})
        for l in links:
            del l["_axis"]
        inters.append({
            "id": name(i, j), "point": {"x": i * spacing, "y": j * spacing}, "width": 0 if v else 20,
            "roads": [r["id"] for r in inc + out], "roadLinks": links,
            "trafficLight": {"lightphases": phases}, "virtual": v,
        })
    for r in roads:
        del r["_dir"], r["_from"], r["_to"], r["_extra"]
    return {"intersections": inters, "roads": roads}


def random_flows(roadnet, duration=1800, demand=300, truck_share=0.15, seed=0,
                 car=None, truck=None, speed_variation=0.1):
    """Poisson arrivals: `demand` vehicles/hour per entry road, random exit road."""
    rng = random.Random(seed)
    car = {**CAR, "type": "car", **(car or {})}
    truck = {**TRUCK, "type": "truck", **(truck or {})}
    virtual = {i["id"] for i in roadnet["intersections"] if i["virtual"]}
    entries = [r for r in roadnet["roads"] if r["startIntersection"] in virtual]
    exits = [r for r in roadnet["roads"] if r["endIntersection"] in virtual]
    flows = []
    if demand <= 0:
        return flows
    for e in entries:
        t = rng.expovariate(demand / 3600)
        while t < duration:
            x = rng.choice([x for x in exits if x["endIntersection"] != e["startIntersection"]])
            params = dict(truck if rng.random() < truck_share else car)
            params["maxSpeed"] = round(params["maxSpeed"] * rng.uniform(1 - speed_variation, 1 + speed_variation), 2)
            flows.append({"vehicle": params, "route": [e["id"], x["id"]],
                          "interval": 1.0, "startTime": int(t), "endTime": int(t)})
            t += rng.expovariate(demand / 3600)
    flows.sort(key=lambda f: f["startTime"])
    return flows
