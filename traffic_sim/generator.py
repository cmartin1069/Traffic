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


def highway(lanes=3, interchanges=2, spacing=1524.0, merge_lane=305.0, speed=29.06, ramp_speed=20.12):
    """A straight highway, both ways, with an off-ramp and an on-ramp at each interchange.

    Eastbound, at each interchange: the off-ramp leaves the right lane, the on-ramp joins an added merge lane,
    and that lane ends merge_lane metres on. Ramps begin and end in the open (there's no cross street yet).
    Each ramp is in two parts: the half nearer the highway is driven at highway speed, the far half at ramp_speed.
    Westbound is the same, turned around. Road ids: e_/w_ highway, e_off1a (fast part), ramp_e_off1b (slow part)...
    """
    w, lead, half = 4.0, 800.0, 250.0  # lane width; highway before the first interchange; off-ramp to on-ramp / 2
    merge_lane = max(60.0, min(merge_lane, spacing - 2 * half - 150))
    length = 2 * lead + (interchanges - 1) * spacing
    edge = -w * lanes  # right edge of the eastbound lanes
    nodes, roads, links = {}, [], {}

    def node(id, x, y, virtual=False, width=5.0):
        nodes[id] = {"id": id, "point": {"x": x, "y": y}, "width": 0 if virtual else width, "roads": [],
                     "roadLinks": [], "trafficLight": {"lightphases": []}, "virtual": virtual}
        return id

    def road(id, a, b, pts, n, top):
        roads.append({"id": id, "points": [{"x": x, "y": y} for x, y in pts], "startIntersection": a,
                      "endIntersection": b, "lanes": [{"width": w, "maxSpeed": top} for _ in range(n)]})
        nodes[a]["roads"].append(id)
        nodes[b]["roads"].append(id)
        return id

    def link(at, kind, a, b, pairs):
        nodes[at]["roadLinks"].append({"type": kind, "startRoad": a, "endRoad": b,
                                       "laneLinks": [{"startLaneIndex": s, "endLaneIndex": e, "points": []} for s, e in pairs]})

    for d in "ew":
        flip = (lambda x, y: (x, y)) if d == "e" else (lambda x, y: (length - x, -y))  # westbound: turned around
        at = lambda x, y=0.0: flip(x, y)
        prev = node(f"{d}_start", *at(0), virtual=True)
        prev_road, px = None, 0.0  # px: where prev is, measured eastbound
        straight = list(zip(range(lanes), range(lanes)))
        for i in range(interchanges):
            xc = lead + i * spacing
            xd, xm = xc - half, xc + half
            diverge, merge, ends = node(f"{d}_diverge{i + 1}", *at(xd)), node(f"{d}_merge{i + 1}", *at(xm)), node(f"{d}_ends{i + 1}", *at(xm + merge_lane))
            before = road(f"{d}_{i}a", prev, diverge, [at(px), at(xd)], lanes, speed)
            if prev_road:
                link(prev, "go_straight", prev_road, before, straight)
            between = road(f"{d}_{i}b", diverge, merge, [at(xd), at(xm)], lanes, speed)
            link(diverge, "go_straight", before, between, straight)
            joined = road(f"{d}_{i}c", merge, ends, [at(xm), at(xm + merge_lane)], lanes + 1, speed)  # the added lane is the last
            link(merge, "go_straight", between, joined, straight)
            # off-ramp, from the right lane
            bend = node(f"{d}_offbend{i + 1}", *at(xd + 180, edge - 30), width=3.0)
            off_end = node(f"{d}_offend{i + 1}", *at(xc - 15, edge - 150), virtual=True)
            off_a = road(f"{d}_off{i + 1}a", diverge, bend, [at(xd, edge), at(xd + 110, edge - 6), at(xd + 180, edge - 30)], 1, speed)
            off_b = road(f"ramp_{d}_off{i + 1}b", bend, off_end, [at(xd + 180, edge - 30), at(xc - 25, edge - 80), at(xc - 15, edge - 150)], 1, ramp_speed)
            link(diverge, "exit", before, off_a, [(lanes - 1, 0)])
            link(bend, "go_straight", off_a, off_b, [(0, 0)])
            # on-ramp, into the added lane
            on_start = node(f"{d}_onstart{i + 1}", *at(xc + 15, edge - 150), virtual=True)
            bend = node(f"{d}_onbend{i + 1}", *at(xm - 180, edge - 30), width=3.0)
            on_a = road(f"ramp_{d}_on{i + 1}a", on_start, bend, [at(xc + 15, edge - 150), at(xc + 25, edge - 80), at(xm - 180, edge - 30)], 1, ramp_speed)
            on_b = road(f"{d}_on{i + 1}b", bend, merge, [at(xm - 180, edge - 30), at(xm - 110, edge - 6), at(xm, edge)], 1, speed)
            link(bend, "go_straight", on_a, on_b, [(0, 0)])
            link(merge, "enter", on_b, joined, [(0, lanes)])
            prev, prev_road, px = ends, joined, xm + merge_lane
        end = node(f"{d}_end", *at(length), virtual=True)
        last = road(f"{d}_{interchanges}a", prev, end, [at(px), at(length)], lanes, speed)
        link(prev, "go_straight", prev_road, last, straight)
    return {"intersections": list(nodes.values()), "roads": roads}
