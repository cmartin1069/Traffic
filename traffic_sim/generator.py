"""Build CityFlow-format grid road networks and random car/truck demand."""
import math
import random

from .engine import CAR, TRUCK
from .roadnet import TAPER, into_lanes, turn_lanes

DIRS = [(1, 0), (0, 1), (-1, 0), (0, -1)]  # E, N, W, S
MEDIAN = 8.0  # m (26 ft) wide: room for a 13 ft turn lane each way, back to back at a U-turn opening


def grid(rows=3, cols=3, spacing=300.0, lanes=3, speed=16.67, green=30, left_green=15, yellow=3,
         turn_lanes_at=(), turn_lane=61.0, stops=None, no_left=None, medians=(), bay=30.5):
    """rows x cols signalised grid, ringed by virtual (entry/exit) intersections.

    lanes: each way, on every street, or (east-west streets, north-south streets).
    turn_lanes_at: ids of intersections where every road gets an added left-turn lane, turn_lane metres long.
    stops: {intersection id: "all" for an all-way stop, or the axis whose traffic stops (two-way stop)}, in place of lights.
    no_left: {intersection id: axes (0 east-west, 1 north-south) whose traffic may not turn left there}.
    medians: axes whose streets have a median (a lane wide). Cut bay metres into it before each intersection is a lane
    for left turns, and halfway along each block is an opening for U-turns, with its own bay.
    """
    stops, no_left = stops or {}, no_left or {}
    ways = lanes if isinstance(lanes, (tuple, list)) else (lanes, lanes)  # by axis: 0 east-west, 1 north-south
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
                    "lanes": [{"width": 4.0, "maxSpeed": speed} for _ in range(ways[d % 2])],
                    "startIntersection": name(i, j), "endIntersection": name(*k),
                })

    openings = []  # U-turn openings halfway along blocks with a median
    for r in [r for r in roads if r["_dir"] % 2 in medians and not is_virtual(*r["_from"]) and not is_virtual(*r["_to"])]:
        if r["_dir"] >= 2:
            continue  # each block once, from its eastbound or northbound road
        back = next(b for b in roads if b["_from"] == r["_to"] and b["_to"] == r["_from"])
        (i, j), (k, l) = r["_from"], r["_to"]
        mid, at = f"opening_{i}_{j}_{r['_dir']}", {"x": (i + k) / 2 * spacing, "y": (j + l) / 2 * spacing}
        for x in (r, back):
            first = {**x, "id": x["id"] + "a", "_to": mid, "points": [x["points"][0], at], "lanes": [dict(d) for d in x["lanes"]],
                     "endIntersection": mid}
            x.update(id=x["id"] + "b", _from=mid, points=[at, x["points"][1]], startIntersection=mid)
            roads.append(first)
        openings.append((mid, at, r, back))
    turn_lane = min(turn_lane, (spacing - 40) / 2 - TAPER)
    for r in roads:
        if r["_dir"] % 2 in medians:  # bays cut into the median, before intersections and U-turn openings
            r["median"] = MEDIAN / 2
            r["_extra"] = int(r["_to"] in nodeset and not is_virtual(*r["_to"]) or r["_to"] in [o[0] for o in openings])
            if r["_extra"]:
                r["lanes"].insert(0, {"width": 4.0, "maxSpeed": speed, "pocket": bay})
            continue
        ends = [turn_lane if name(*r[k]) in turn_lanes_at else 0.0 for k in ("_from", "_to")]
        r["_extra"] = int(ends[1] > 0)
        if any(ends):
            r["widen"] = ends
        if r["_extra"]:
            r["lanes"].insert(0, {"width": 4.0, "maxSpeed": speed, "pocket": turn_lane})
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
                    banned = a["_dir"] % 2 in no_left.get(name(i, j), ())
                    if t == "turn_left" and banned:
                        continue
                    n = ways[a["_dir"] % 2] + a["_extra"]
                    rules = {"go_straight": list(range(n)), "turn_right": [n - 1]} if banned else turn_lanes(n)  # no lane kept for lefts
                    if t:
                        links.append({"type": t, "startRoad": a["id"], "endRoad": b["id"], "_axis": a["_dir"] % 2,
                                      "laneLinks": [{"startLaneIndex": s, "endLaneIndex": e, "points": []}
                                                    for s in rules[t]
                                                    for e in (e + b["_extra"] for e in into_lanes(ways[b["_dir"] % 2])[t])
                                                    if t != "go_straight"  # no changing lanes while crossing
                                                    or s - a["_extra"] == e - b["_extra"]]})
        phases = []
        if links and name(i, j) not in stops:
            for axis in (0, 1):  # 0 = east-west, 1 = north-south
                # right turns share the straight-ahead light; only left turns have their own
                # (with one lane and no added left-turn lane, everyone shares one light)
                one = ways[axis] == 1 and name(i, j) not in turn_lanes_at and axis not in medians
                shared = ("go_straight", "turn_right") + (("turn_left",) if one else ())
                for role, (moves, dur) in enumerate(((shared, green), (("turn_left",), left_green))[:1 if one else 2]):
                    sel = [k for k, l in enumerate(links) if l["_axis"] == axis and l["type"] in moves]
                    if sel:  # role: which light it is, 0 east-west green, 1 its left arrow, 2 north-south green, 3 its arrow
                        phases.append({"time": dur, "availableRoadLinks": sel, "role": 2 * axis + role})
                        phases.append({"time": yellow, "availableRoadLinks": []})
        for l in links:
            del l["_axis"]
        inters.append({
            "id": name(i, j), "point": {"x": i * spacing, "y": j * spacing}, "width": 0 if v else 20,
            "roads": [r["id"] for r in inc + out], "roadLinks": links,
            "trafficLight": {"lightphases": phases}, "virtual": v, **({"stop": stops[name(i, j)]} if name(i, j) in stops else {}),
        })
    for mid, at, r, back in openings:  # straight on, or U-turn from the bay (yielding to oncoming traffic)
        ins = {x["id"]: x for x in roads if x["_to"] == mid}
        outs = {x["_dir"]: x for x in roads if x["_from"] == mid}
        links = []
        for a in ins.values():
            n = len(a["lanes"]) - 1  # less the bay
            b = outs[a["_dir"]]
            links.append({"type": "go_straight", "startRoad": a["id"], "endRoad": b["id"],
                          "laneLinks": [{"startLaneIndex": s + 1, "endLaneIndex": s + b["_extra"], "points": []} for s in range(n)]})
            u = outs[(a["_dir"] + 2) % 4]
            links.append({"type": "turn_left", "startRoad": a["id"], "endRoad": u["id"], "yield": True, "uturn": True,
                          "laneLinks": [{"startLaneIndex": 0, "endLaneIndex": u["_extra"], "points": []}]})
        inters.append({"id": mid, "point": at, "width": 2.0, "roads": [*ins, *(x["id"] for x in outs.values())],
                       "roadLinks": links, "trafficLight": {"lightphases": []}, "virtual": False, "opening": True})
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
    taper = 91.4  # m (300 ft, as is usual in the US); after its full width, the merge lane narrows to nothing over this far
    merge_lane = max(60.0, min(merge_lane, spacing - 2 * half - 150 - taper))
    length = 2 * lead + (interchanges - 1) * spacing
    edge = -w * lanes  # right edge of the eastbound lanes
    nodes, roads, links = {}, [], {}

    def node(id, x, y, virtual=False, width=5.0):
        nodes[id] = {"id": id, "point": {"x": x, "y": y}, "width": 0 if virtual else width, "roads": [],
                     "roadLinks": [], "trafficLight": {"lightphases": []}, "virtual": virtual}
        return id

    def road(id, a, b, pts, n, top, narrows=0.0):  # narrows: the last lane tapers off over this far at the end
        roads.append({"id": id, "kind": "ramp" if id.startswith("ramp_") else "highway",
                      "points": [{"x": x, "y": y} for x, y in pts], "startIntersection": a, "endIntersection": b,
                      "lanes": [{"width": w, "maxSpeed": top, **({"taper": narrows} if narrows and k == n - 1 else {})}
                                for k in range(n)]})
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
            diverge, merge, ends = node(f"{d}_diverge{i + 1}", *at(xd)), node(f"{d}_merge{i + 1}", *at(xm)), node(f"{d}_ends{i + 1}", *at(xm + merge_lane + taper))
            before = road(f"{d}_{i}a", prev, diverge, [at(px), at(xd)], lanes, speed)
            if prev_road:
                link(prev, "go_straight", prev_road, before, straight)
            between = road(f"{d}_{i}b", diverge, merge, [at(xd), at(xm)], lanes, speed)
            link(diverge, "go_straight", before, between, straight)
            joined = road(f"{d}_{i}c", merge, ends, [at(xm), at(xm + merge_lane + taper)], lanes + 1, speed, taper)  # added lane last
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
            prev, prev_road, px = ends, joined, xm + merge_lane + taper
        end = node(f"{d}_end", *at(length), virtual=True)
        last = road(f"{d}_{interchanges}a", prev, end, [at(px), at(length)], lanes, speed)
        link(prev, "go_straight", prev_road, last, straight)
    return {"intersections": list(nodes.values()), "roads": roads}


def roundabout(legs=4, diameter=42.7, approach=305.0, speed=13.41, lanes=1, ring_lanes=1):
    """A roundabout, counterclockwise, with legs roads in and out, evenly spaced from due east.

    diameter: across the circle, to its outside edge. Each leg is a two-way road, approach metres long, lanes lanes in
    (and as many out as that or the circle has, whichever is more). The circle has ring_lanes lanes (lane 0 inside).
    As a US two-lane roundabout is marked: the right lane in joins the outside lane, which must leave at the next exit;
    other lanes in join the inside lane, which may leave at any exit. Lanes in beyond the circle's end before it.
    At each leg, going round: the exit leaves the circle (node rdiverge{i}), then the entry joins it (node rmerge{i}),
    and those entering yield to traffic already on the circle. Road ids: in{i}, out{i}, ring{i}a (exit to entry),
    ring{i}b (entry to the next leg's exit).
    """
    w = 4.0
    outs = max(lanes, ring_lanes)
    side = 5.0 + w * outs / 2  # m round the circle each side of a leg, to where its exit leaves and its entry joins
    # middle of the outside lane; big enough to fit the legs round it, and the inside lane not too tight
    rc = max(diameter / 2 - 3, 2 * legs * side / math.pi, 10 + w * (ring_lanes - 1))
    gap = min(side / rc, math.pi / (2 * legs))  # (radians)
    edge = rc - w * (ring_lanes - 0.5)  # inside edge of the circle's lanes
    tops = [math.sqrt(3.0 * (edge + w * (k + 0.5))) for k in range(ring_lanes)]  # what each bend allows: ~3 m/s^2 sideways
    nodes, roads = {}, []

    def node(id, angle, r, virtual=False):
        nodes[id] = {"id": id, "point": {"x": r * math.cos(angle), "y": r * math.sin(angle)}, "width": 0 if virtual else 3.0,
                     "roads": [], "roadLinks": [], "trafficLight": {"lightphases": []}, "virtual": virtual}
        return id

    def road(id, a, b, pts, tops, keep=False):
        roads.append({"id": id, "points": [{"x": x, "y": y} for x, y in pts], "startIntersection": a,
                      "endIntersection": b, "lanes": [{"width": w, "maxSpeed": t} for t in tops], "keepLanes": keep})
        nodes[a]["roads"].append(id)
        nodes[b]["roads"].append(id)
        return id

    def arc(a0, a1):  # the circle's road line, its inside edge (its lanes are to the right of travel, outwards)
        n = max(2, int((a1 - a0) * rc / 2) + 1)
        return [(edge * math.cos(a0 + (a1 - a0) * k / n), edge * math.sin(a0 + (a1 - a0) * k / n)) for k in range(n + 1)]

    def link(at, kind, a, b, pairs, give_way=False):
        nodes[at]["roadLinks"].append({"type": kind, "startRoad": a, "endRoad": b, "yield": give_way, "laneLinks": [
            {"startLaneIndex": s, "endLaneIndex": e, "points": []} for s, e in pairs]})

    last = ring_lanes - 1  # entries: the right lane in joins the outside lane, the next one the inside lane
    ins = [(0, k) for k in sorted({0, last})] if lanes == 1 else [(lanes - 1, last)] + ([(lanes - 2, 0)] if last else [])

    step = 2 * math.pi / legs
    near, far = rc + 2.0, rc + 2.0 + approach  # where the legs start and end, from the middle (less 3 m, for the join)
    for i in range(legs):
        t = i * step
        node(f"end{i}", t, far, virtual=True)
        node(f"rdiverge{i}", t - gap, rc)
        node(f"rmerge{i}", t + gap, rc)
        ray = lambda r: (r * math.cos(t), r * math.sin(t))
        road(f"in{i}", f"end{i}", f"rmerge{i}", [ray(far), ray(near)], [speed] * lanes)
        road(f"out{i}", f"rdiverge{i}", f"end{i}", [ray(near), ray(far)], [speed] * outs)
    for i in range(legs):
        t, nxt = i * step, (i + 1) % legs
        road(f"ring{i}a", f"rdiverge{i}", f"rmerge{i}", arc(t - gap, t + gap), tops, keep=True)
        road(f"ring{i}b", f"rmerge{i}", f"rdiverge{nxt}", arc(t + gap, t + step - gap), tops, keep=True)
    for i in range(legs):
        prev = f"ring{(i - 1) % legs}b"
        link(f"rdiverge{i}", "go_straight", prev, f"ring{i}a", [(0, 0)])  # only the inside lane goes on past an exit
        link(f"rdiverge{i}", "turn_right", prev, f"out{i}", [(k, outs - ring_lanes + k) for k in range(ring_lanes)])
        link(f"rmerge{i}", "go_straight", f"ring{i}a", f"ring{i}b", [(0, 0)])
        link(f"rmerge{i}", "turn_right", f"in{i}", f"ring{i}b", ins, give_way=True)
    return {"intersections": list(nodes.values()), "roads": roads}


def circle(lanes=1, around=610.0, speed=13.41):
    """A plain circle with no way on or off, for watching traffic jams start with no cause but the drivers.

    around: metres round the inside lane. lanes: 1-4, lane 0 inside. Drivers go counterclockwise, each lane no faster than its
    bend allows (about 3 m/s^2 of sideways pull) or speed. Four quarter-circle roads, circle0..circle3, joined end to end.
    """
    w, quarters = 4.0, 4
    r0 = around / (2 * math.pi) - w / 2  # inside edge
    nodes, roads = [], []
    for i in range(quarters):
        t = 2 * math.pi * i / quarters
        nodes.append({"id": f"cnode{i}", "point": {"x": r0 * math.cos(t), "y": r0 * math.sin(t)}, "width": 1.0,
                      "roads": [f"circle{(i - 1) % quarters}", f"circle{i}"], "trafficLight": {"lightphases": []},
                      "roadLinks": [{"type": "go_straight", "startRoad": f"circle{(i - 1) % quarters}", "endRoad": f"circle{i}",
                                     "laneLinks": [{"startLaneIndex": k, "endLaneIndex": k, "points": []} for k in range(lanes)]}]})
        a0, a1 = t, t + 2 * math.pi / quarters
        n = int(r0 * (a1 - a0) / 2) + 1
        roads.append({"id": f"circle{i}", "kind": "highway", "startIntersection": f"cnode{i}", "endIntersection": f"cnode{(i + 1) % quarters}",
                      "points": [{"x": r0 * math.cos(a0 + (a1 - a0) * k / n), "y": r0 * math.sin(a0 + (a1 - a0) * k / n)}
                                 for k in range(n + 1)],
                      "lanes": [{"width": w, "maxSpeed": min(speed, math.sqrt(3.0 * (r0 + w * (k + 0.5))))} for k in range(lanes)],
                      "seamless": True})  # changing lanes is fine right up to where one quarter meets the next
    return {"intersections": nodes, "roads": roads}
