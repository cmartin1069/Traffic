"""Road designs made of pieces joined by roads: checking them, turning them into a road network, saving and loading.

A design is {"name", "pieces", "roads"}, in feet, x to the east and y to the north. Directions are 0 east, 1 north, 2 west,
3 south. Each piece has ports, where roads join it:
- edge: where traffic comes onto and leaves the map (vph: vehicles an hour coming in; popular: its share of the traffic going out).
  Port "0".
- cross: an intersection. arms: the direction of each of its ports "0", "1"... in degrees, counterclockwise from east (the usual four if
  it's not given). control: "lights", "all" (all-way stop), "ns" or "ew" (that street stops; of streets at other angles, "ew" is the
  one nearest to east-west, and "ns" the rest).
- bridge: two roads cross without meeting. over: 0 if the east-west one is on top, 1 if the north-south one. Ports "0".."3".
- round: a roundabout, driven counterclockwise. diameter: across the circle, to its outside edge; ring: lanes round it (1 or 2).
  Ports "0".."7", every 45 degrees from due east, counterclockwise; any two or more may be used.
- off, on, pair: ramps on a highway, both ways of which run through the piece. Facing dir, with the "outer" port behind and the
  "inner" port (RAMP_LONG ahead) in front: "off" has an off-ramp on the right, for traffic going that way (port "off");
  "on" has an on-ramp on the left, for traffic coming the other way (port "on"), with a merge lane merge feet long; "pair" has both.
Where two roads (or a road and a ramp piece) cross without a piece between them, there's a bridge. "over" says which is on top, as
[id on top, id below] pairs; for a pair that isn't listed, it's the later one in the design, pieces coming before roads.
Each road is {"id", "a": [piece, port], "b": [piece, port], "kind", "lanes" (each way), "mph", "oneway" (from a to b), "via" (the
points it winds through, in order from a to b)}. Roads are two-way unless oneway; ramps always go one way.
A design that came from a map (see osm.py) also has "credit", whose map it is, and maybe "lines", only to look at: [{"name", "pts"}], streets
with no traffic, which nothing else here takes any notice of. Its roads may have a "name", and its pieces and roads a
"guess": which of their settings the map didn't give.
"""
import json
import math
import os
import re

from .geometry import offset, trim
from .roadnet import into_lanes, turn_lanes

FT, MPH = 0.3048, 0.44704
LANE = 4.0  # m
STUB = 100.0  # ft; the ports of an intersection or bridge are this far from its middle
RAMP_LONG, RAMP_OUT = 800.0, 100.0  # ft; a ramp's own first or last stretch: along the highway, and out from the middle of it
TAPER = 300.0  # ft; a merge lane narrows to nothing over this far
SIDEWAYS = 3.0  # m/s^2; the sideways pull drivers accept in a bend
SLANT = 0.5  # sine of the sharpest angle at which one road can go over another
SHARPEST = 30.0  # degrees; the least there can be between two roads at an intersection
WIDEST = 45.0  # m; from the middle of an intersection to its stop lines, where roads meet at a slant
SHORTEST = 30.0  # m; of any road, between intersections
LINES, LINE = 300, 200  # the most streets that are only drawn, and points in each
FOLDER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "designs")
PORTS = {"edge": ["0"], "cross": list("012345"), "bridge": list("0123"), "round": list("01234567"), "off": ["outer", "inner", "off"],
         "on": ["outer", "inner", "on"], "pair": ["outer", "inner", "off", "on"]}
WAY = [(1, 0), (0, 1), (-1, 0), (0, -1)]
WAY8 = [(1, 0), (R2 := math.sqrt(0.5), R2), (0, 1), (-R2, R2), (-1, 0), (-R2, -R2), (0, -1), (R2, -R2)]


# ------------------------------------------------------------ checking what the page sends
def clean(d):
    """A copy of design d with only what belongs in one, each number held to its range. ValueError if it makes no sense."""
    def num(v, lo, hi):
        v = float(v)
        if not math.isfinite(v):
            raise ValueError("not a number")
        return min(hi, max(lo, v))

    def ident(v):
        if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9]{1,20}", v):
            raise ValueError("bad id")
        return v

    if not isinstance(d, dict) or len(d.get("pieces", [])) > 200 or len(d.get("roads", [])) > 400:
        raise ValueError("not a design")
    pieces, roads, kinds = [], [], {}
    for p in d.get("pieces", []):
        kind = p["type"]
        if kind not in PORTS or p["id"] in kinds:
            raise ValueError("bad piece")
        q = {"id": ident(p["id"]), "type": kind, "x": num(p["x"], -1e5, 1e5), "y": num(p["y"], -1e5, 1e5)}
        if kind == "edge":
            q.update(vph=num(p.get("vph", 300), 0, 9000), popular=num(p.get("popular", 10), 0, 100))
        elif kind == "cross":
            q["control"] = p.get("control") if p.get("control") in ("lights", "all", "ns", "ew") else "lights"
            arms = [num(a, -1e4, 1e4) % 360 for a in p.get("arms") or (0, 90, 180, 270)]
            if not 2 <= len(arms) <= 6:
                raise ValueError("bad arms")
            q["arms"] = arms
        elif kind == "bridge":
            q["over"] = int(num(p.get("over", 0), 0, 1))
        elif kind == "round":
            q.update(diameter=num(p.get("diameter", 180), 120, 400), ring=int(num(p.get("ring", 2), 1, 2)))
        else:
            q["dir"] = int(num(p.get("dir", 0), 0, 3))
            if kind != "off":
                q["merge"] = num(p.get("merge", 1000), 200, 2000)
        kinds[q["id"]] = kind
        pieces.append({**q, **marks(p, ("control", "vph"))})
    ids = set()
    for r in d.get("roads", []):
        ends = [[ident(e[0]), str(e[1])] for e in (r["a"], r["b"])]
        if r["id"] in ids or any(p not in kinds or port not in PORTS[kinds[p]] for p, port in ends):
            raise ValueError("bad road")
        ids.add(ident(r["id"]))
        arms = {p["id"]: len(p["arms"]) for p in pieces if p["type"] == "cross"}
        if any(int(port) >= arms[p] for p, port in ends if p in arms) or len(r.get("via") or []) > 60:
            raise ValueError("bad road")
        roads.append({"id": r["id"], "a": ends[0], "b": ends[1], "kind": road_kind(ends, r.get("kind")),
                      "lanes": int(num(r.get("lanes", 2), 1, 4)), "mph": num(r.get("mph", 40), 10, 80),
                      "oneway": bool(r.get("oneway")) and not {ends[0][1], ends[1][1]} & {"off", "on", "inner", "outer"},
                      "via": [[num(x, -1e5, 1e5), num(y, -1e5, 1e5)] for x, y in r.get("via") or []],
                      **({"name": str(r["name"])[:60]} if r.get("name") else {}), **marks(r, ("lanes", "mph"))})
    over = {}
    for a, b in d.get("over", [])[:1000]:
        if isinstance(a, str) and isinstance(b, str) and a != b and {a, b} <= ids | set(kinds):
            over[frozenset((a, b))] = [a, b]
    lines = [{"name": str(l["name"])[:60], "pts": [[num(x, -1e5, 1e5), num(y, -1e5, 1e5)] for x, y in l["pts"][:LINE]]} for l in (d.get("lines") or [])[:LINES]]
    return {"name": str(d.get("name", ""))[:60], "pieces": pieces, "roads": roads, "over": list(over.values()), **({"lines": lines} if lines else {}),
            **({"credit": "OpenStreetMap"} if d.get("credit") == "OpenStreetMap" else {})}


def marks(x, allowed):
    """Which of a piece's or road's settings are guesses."""
    guess = [k for k in allowed if k in (x.get("guess") or ())]
    return {"guess": guess} if guess else {}


def road_kind(ends, wanted):
    ports = {port for _, port in ends}
    return "ramp" if ports & {"off", "on"} else "highway" if ports & {"inner", "outer"} else "highway" if wanted == "highway" else "street"


# ------------------------------------------------------------ shapes, in feet
def outer(p):
    """How far behind a ramp piece's middle its outer port is."""
    return 0.0 if p["type"] == "off" else p["merge"] + TAPER


def spot(p, along, right=0.0):
    """The point this far ahead of, and to the right of, the middle of a piece that faces p["dir"]."""
    fx, fy = WAY[p["dir"]]
    return p["x"] + fx * along + fy * right, p["y"] + fy * along - fx * right


def port(p, key):
    """(where the port is, which way it faces), the latter None for a map edge: whichever way suits its road."""
    if p["type"] == "edge":
        return (p["x"], p["y"]), None
    if p["type"] in ("cross", "bridge"):
        w = way(p["arms"][int(key)]) if p["type"] == "cross" else WAY[int(key)]
        return (p["x"] + w[0] * STUB, p["y"] + w[1] * STUB), w
    if p["type"] == "round":
        w, r = WAY8[int(key)], p["diameter"] / 2 + 50
        return (p["x"] + w[0] * r, p["y"] + w[1] * r), w
    f = WAY[p["dir"]]
    if key == "outer":
        return spot(p, -outer(p)), (-f[0], -f[1])
    return spot(p, RAMP_LONG, {"inner": 0.0, "off": RAMP_OUT, "on": -RAMP_OUT}[key]), f


def way(degrees):
    """A step of 1 in this direction."""
    return WAY[int(degrees // 90) % 4] if degrees % 90 == 0 else (math.cos(math.radians(degrees)), math.sin(math.radians(degrees)))


def winding(a, ha, b, hb, via):
    """As curve, but through each of the points in via on the way."""
    pts = [a, *map(tuple, via), b]
    pts = [q for i, q in enumerate(pts) if not i or math.dist(q, pts[i - 1]) > 1]
    if len(pts) < 3 or not via:
        return curve(a, ha, b, hb)
    out = [a]
    for i, (p, q) in enumerate(zip(pts, pts[1:])):
        def heading_at(k):  # through a point, along the line from the one before to the one after
            (x, y), (u, w) = pts[k - 1], pts[k + 1]
            n = math.hypot(u - x, w - y) or 1.0
            return (u - x) / n, (w - y) / n
        h = heading_at(i) if i else ha
        g = tuple(-c for c in heading_at(i + 1)) if i + 2 < len(pts) else hb
        out += curve(p, h, q, g, 12)[1:]
    return out


def curve(a, ha, b, hb, n=24):
    """Points from a to b, leaving a in direction ha and reaching b from the side it faces, hb. Straight if they line up."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    far = math.hypot(dx, dy)
    if not far:
        return [a, b]
    lined = lambda h, s: h is None or abs(h[0] * dy - h[1] * dx) < 1e-6 * far and s * (h[0] * dx + h[1] * dy) > 0
    if lined(ha, 1) and lined(hb, -1):
        return [a, b]
    k = 0.4 * far

    def handle(p, h, other):  # an end that faces no particular way aims at the other end's handle
        if h is None:
            d = math.hypot(other[0] - p[0], other[1] - p[1]) or 1.0
            h = (other[0] - p[0]) / d, (other[1] - p[1]) / d
        return p[0] + h[0] * k, p[1] + h[1] * k
    c = handle(a, ha, b) if ha else None
    d = handle(b, hb, c or a)
    c = c or handle(a, None, d)
    out = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        out.append(tuple(u ** 3 * p + 3 * u * u * t * q + 3 * u * t * t * r + t ** 3 * s for p, q, r, s in zip(a, c, d, b)))
    return out


def tightest(pts):
    """Radius of the tightest bend in a line of points; infinite if it's straight."""
    best = math.inf
    for (ax, ay), (bx, by), (cx, cy) in zip(pts, pts[1:], pts[2:]):
        area = abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax))
        if area > 1e-9:
            best = min(best, math.dist((ax, ay), (bx, by)) * math.dist((bx, by), (cx, cy)) * math.dist((ax, ay), (cx, cy)) / (2 * area))
    return best


def slows(pts, wide, limit):
    """The bends to slow down for along a line of points: [[from, to, metres along it, speed]]. wide: from the line to the road's inside edge."""
    out, s = [], 0.0
    for a, b, c in zip(pts, pts[1:], pts[2:]):
        s += math.dist(a, b)
        top = math.sqrt(SIDEWAYS * max(tightest([a, b, c]) - wide, 0.1))
        if top < limit:
            start, end = s - math.dist(a, b) / 2, s + math.dist(b, c) / 2
            if out and start - out[-1][1] < 0.1 and abs(top - out[-1][2]) < 0.15 * out[-1][2]:
                out[-1][1:] = end, min(top, out[-1][2])
            else:
                out.append([start, end, top])
    return out


def leads(r, end):
    """Does road r lead (into, out of) the piece at this end of it?"""
    far = (r["b"] if r["a"] == list(end) else r["a"])[1]
    if r["kind"] == "ramp":
        return far != "on", far != "off"
    return (r["b"] == list(end), r["a"] == list(end)) if r["oneway"] else (True, True)


def half(r):
    """Half of road r's width, m."""
    return LANE * r["lanes"] / (2 if r["oneway"] or r["kind"] == "ramp" else 1)


def size(p, at):
    """How far it is from the middle of intersection p to its stop lines, m: the sharper its roads meet, the farther."""
    roads = sorted((a, half(at[p["id"], str(k)]), at[p["id"], str(k)]) for k, a in enumerate(p["arms"]) if (p["id"], str(k)) in at) \
        if len(p["arms"]) == len(set(p["arms"])) else []
    out = max([12.0, *(LANE * r["lanes"] + 8.0 if not r["oneway"] else h + 8.0 for _, h, r in roads)])
    for (a, one, _), (b, two, _) in zip(roads, roads[1:] + roads[:1]):
        gap = math.radians((b - a) % 360)
        if 0 < gap < math.pi / 2:
            out = max(out, (max(one, two) + min(one, two) * math.cos(gap)) / math.sin(gap) + 2)
    return out


def hull(pts):
    """The outline round a set of points."""
    pts, side = sorted(set(pts)), lambda a, b, c: (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    out = []
    for run in (pts, pts[::-1]):
        part = []
        for q in run:
            while len(part) > 1 and side(part[-2], part[-1], q) <= 0:
                part.pop()
            part.append(q)
        out += part[:-1]
    return out


def crossings(one, two):
    """Where two lines of points cross: [(point, how far along each line, each line's direction there)]."""
    side = lambda a, b, c: (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if max(x for x, _ in one) < min(x for x, _ in two) or max(x for x, _ in two) < min(x for x, _ in one) \
            or max(y for _, y in one) < min(y for _, y in two) or max(y for _, y in two) < min(y for _, y in one):
        return []
    out, s1 = [], 0.0
    for a, b in zip(one, one[1:]):
        s2, long1 = 0.0, math.dist(a, b)
        for c, d in zip(two, two[1:]):
            long2 = math.dist(c, d)
            p, q, u, v = side(a, b, c), side(a, b, d), side(c, d, a), side(c, d, b)
            if p != q and u != v and p * q <= 0 and u * v <= 0:
                t, w = u / (u - v), p / (p - q)
                at = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
                if not any(math.dist(at, o[0]) < 0.01 for o in out):  # (once, when they cross right at a corner of one)
                    out.append((at, s1 + t * long1, s2 + w * long2, ((b[0] - a[0]) / long1, (b[1] - a[1]) / long1),
                                ((d[0] - c[0]) / long2, (d[1] - c[1]) / long2)))
            s2 += long2
        s1 += long1
    return out


# ------------------------------------------------------------ building the road network
def movements(n, ways):
    """{movement: which of n lanes (0 = left) may make it}, for an approach where these movements (movement -> lanes on the
    road it leads to) exist. As on the grid; where there's no way straight on, all the lanes turn."""
    if "go_straight" in ways:
        rules = turn_lanes(n)
        return {"go_straight": [k for k in range(n) if n == 1 or k or "turn_left" not in ways],
                **{t: rules[t] for t in ways if t != "go_straight"}}
    if len(ways) == 2:
        if n == 1:
            return {t: [0] for t in ways}
        right = min(n - 1, ways["turn_right"])
        left = min(n - right, ways["turn_left"])
        return {"turn_left": list(range(left)), "turn_right": list(range(n - right, n))}
    return {t: list(range(min(n, m))) if t == "turn_left" else list(range(n - min(n, m), n)) for t, m in ways.items()}


def pairs(kind, lanes, n, m, straight_on):
    """[(from lane, to lane)] for a movement from these lanes, of n, into a road with m."""
    if kind == "go_straight":
        shift = max(0, max(lanes) - (m - 1))  # fewer lanes ahead: the right-hand ones go on
        return [(s, s - shift) for s in lanes if s >= shift]
    if len(lanes) == 1 and straight_on:
        return [(lanes[0], e) for e in into_lanes(m)[kind]]
    if kind == "turn_left":
        return [(s, k) for k, s in enumerate(lanes)]
    return [(s, m - 1 - k) for k, s in enumerate(reversed(lanes))]


def build(d, yellow=3.0):
    """Turn a cleaned design into (road network, problems, notes).

    problems: [{"on": id of the piece or road, "text": what's wrong, "todo": is it just not finished?}]; the network is None
    if there are any.
    notes: {road id: speed in mph its bend allows}, for roads that bend too much for their speed limit."""
    pieces = {p["id"]: p for p in d["pieces"]}
    problems, notes = [], {}
    bad = lambda on, text, todo=False: problems.append({"on": on, "text": text, **({"todo": True} if todo else {})})
    if not pieces:
        return None, [{"on": None, "text": "There's nothing here yet. Pick a piece, then click the map to place it."}], notes

    at = {}  # (piece, port) -> its road
    for r in d["roads"]:
        for end in (r["a"], r["b"]):
            if tuple(end) in at:
                bad(r["id"], "Two roads join at the same spot. Remove one of them.")
            at[tuple(end)] = r
        if r["a"][0] == r["b"][0]:
            bad(r["id"], "This road leads back to the piece it started from.")
        ports = [r["a"][1], r["b"][1]]
        if ports in (["off", "off"], ["on", "on"]):
            bad(r["id"], "Two off-ramps can't feed each other." if ports[0] == "off" else "Two on-ramps can't feed each other.")
        if "on" in ports and r["lanes"] > 1:
            bad(r["id"], "An on-ramp can have only one lane.")
    names = {"off": "off-ramp", "on": "on-ramp", "inner": "highway", "outer": "highway"}
    for p in d["pieces"]:
        used = [k for k in PORTS[p["type"]] if (p["id"], k) in at]
        if p["type"] == "edge" and not used:
            bad(p["id"], "This map edge isn't joined to a road.", True)
        elif p["type"] == "cross" and len(used) < 2:
            bad(p["id"], "This intersection needs at least two roads.", True)
        elif p["type"] == "cross":
            turns = sorted(p["arms"][int(k)] for k in used)
            if min((b - a) % 360 or 360 * (len(turns) < 2) for a, b in zip(turns, turns[1:] + turns[:1])) < SHARPEST - 0.01:
                bad(p["id"], f"Two roads meet too sharply here. There must be at least {SHARPEST:.0f} degrees between them.")
            elif size(p, at) > WIDEST:
                bad(p["id"], "Roads this wide can't meet this sharply. Give them fewer lanes, or more of an angle between them.")
        elif p["type"] == "round" and len(used) < 2:
            bad(p["id"], "This roundabout needs at least two roads.", True)
        elif p["type"] == "bridge":
            for a, b in ("02", "13"):
                if (a in used) != (b in used):
                    bad(p["id"], "A road runs onto this bridge but not off it. Join the opposite side too.", True)
            if not used:
                bad(p["id"], "This bridge isn't joined to any roads.", True)
        elif p["type"] in ("off", "on", "pair"):
            for k in PORTS[p["type"]]:
                if k not in used:
                    bad(p["id"], f"The {names[k]} here isn't joined to a road{'' if k in ('off', 'on') else ' at one end'}.", True)
            ends = [at[p["id"], k]["lanes"] for k in ("inner", "outer") if k in used]
            if len(set(ends)) > 1:
                bad(p["id"], f"The highway has {ends[0]} lanes on one side of these ramps and {ends[1]} on the other. They must match.")
        if p["type"] == "bridge":
            for a, b in ("02", "13"):
                if a in used and b in used and at[p["id"], a]["lanes"] != at[p["id"], b]["lanes"]:
                    bad(p["id"], "The road over or under this bridge has a different number of lanes on each side. They must match.")
                elif a in used and b in used and leads(at[p["id"], a], (p["id"], a)) != leads(at[p["id"], b], (p["id"], b))[::-1]:
                    bad(p["id"], "The road over or under this bridge isn't one-way the same way on each side. They must match.")
    if problems:
        return None, problems, notes

    nodes, segs = {}, []  # segs: one-way stretches of road
    lines = []  # (what it belongs to, the pieces it touches, its points, m to its left edge, m to its right edge), to see what crosses

    def node(id, xy, width=2.0, through=False, **more):  # through: only joins one stretch of road to the next
        nodes[id] = {"id": id, "point": {"x": xy[0] * FT, "y": xy[1] * FT}, "width": width, "roads": [], "roadLinks": [],
                     "trafficLight": {"lightphases": []}, "virtual": False, "hidden": True, "through": through, **more}
        return id

    def seg(id, a, b, pts, lanes, kind, mph, on, taper=0.0):
        pts = [tuple(c * FT for c in q) for i, q in enumerate(pts) if not i or math.dist(q, pts[i - 1]) > 1e-6]
        tight = tightest(pts) - LANE * lanes
        bend = math.sqrt(SIDEWAYS * max(tight, 0.1))
        if on and bend < 10 * MPH:
            bad(on, "This road bends too tightly to drive. Move the pieces farther apart, or line them up.")
        elif on and bend < mph * MPH - 0.1:  # (see slows)
            notes[on] = min(notes.get(on, 999), round(bend / MPH))
        segs.append({"id": "d_" + id, "a": a, "b": b, "pts": pts, "lanes": lanes, "kind": kind, "limit": mph * MPH, "bend": bend,
                     "on": on, "taper": taper * FT})
        return segs[-1]

    # what's inside each piece; come[piece, port] and go[piece, port]: (node traffic arrives at or leaves from, points between port and node)
    come, go = {}, {}
    for p in d["pieces"]:
        i, xy = p["id"], (p["x"], p["y"])
        if p["type"] == "edge":
            nodes[node(i, xy, 0.0, vph=p["vph"], popular=p["popular"])]["virtual"] = True
            come[i, "0"] = go[i, "0"] = (i, [xy])
        elif p["type"] == "cross":
            stop = {"all": "all", "ns": 1, "ew": 0}.get(p["control"])
            node(i, xy, size(p, at), piece=p, **({} if stop is None else {"stop": stop}))
            del nodes[i]["hidden"]
            for k in map(str, range(len(p["arms"]))):
                come[i, k] = (i, [port(p, k)[0], xy])
                go[i, k] = (i, [xy, port(p, k)[0]])
        elif p["type"] == "bridge":
            for k in range(4):  # one for each direction of travel
                if (i, str(k)) in at:
                    n = node(f"{i}_{k}", xy, through=True)
                    come[i, str((k + 2) % 4)] = (n, [port(p, str((k + 2) % 4))[0], xy])
                    go[i, str(k)] = (n, [xy, port(p, str(k))[0]])
        elif p["type"] == "round":
            segs += circle(p, {k: at[i, k] for k in PORTS["round"] if (i, k) in at}, node, come, go, bad)
        else:
            back, front = at[i, "outer"], at[i, "inner"]
            n, begin = front["lanes"], -outer(p)
            mids = [(k, spot(p, s)) for k, s in (("outer", begin), ("inner", RAMP_LONG))]
            f = WAY[p["dir"]]
            back_way = -f[0], -f[1]
            lines.append((i, {i}, [q for _, q in mids], LANE * n, LANE * n))
            # going the way the piece faces: past the off-ramp
            fin, fout = node(f"{i}_fi", mids[0][1], through=True), node(f"{i}_fo", mids[1][1], through=True)
            if p["type"] == "on":
                seg(f"{i}_f", fin, fout, [mids[0][1], mids[1][1]], n, "highway", back["mph"], None)
            else:
                split = node(f"{i}_split", spot(p, 0), 5.0)
                if begin:
                    seg(f"{i}_f0", fin, split, [mids[0][1], spot(p, 0)], n, "highway", back["mph"], None)
                else:
                    del nodes[fin]
                    fin = split
                seg(f"{i}_f", split, fout, [spot(p, 0), mids[1][1]], n, "highway", front["mph"], None)
                end = node(f"{i}_offend", port(p, "off")[0], 3.0)
                edge = LANE * n / FT
                pts = curve(spot(p, 0, edge), f, port(p, "off")[0], back_way)
                seg(f"{i}_off", split, end, pts, 1, "highway", back["mph"], None)
                lines.append((i, {i}, pts, 0.0, LANE))
                go[i, "off"] = (end, [port(p, "off")[0]])
            come[i, "outer"], go[i, "inner"] = (fin, [mids[0][1]]), (fout, [mids[1][1]])
            # and coming back: past the on-ramp
            rin = node(f"{i}_ri", mids[1][1], through=True)
            if p["type"] == "off":
                rout = node(f"{i}_ro", mids[0][1], through=True)
                seg(f"{i}_r", rin, rout, [mids[1][1], mids[0][1]], n, "highway", front["mph"], None)
            else:
                merge, rout = node(f"{i}_merge", spot(p, 0), 5.0), node(f"{i}_ends", mids[0][1], 5.0)
                seg(f"{i}_r", rin, merge, [mids[1][1], spot(p, 0)], n, "highway", front["mph"], None)
                seg(f"{i}_join", merge, rout, [spot(p, 0), mids[0][1]], n + 1, "highway", back["mph"], None, TAPER)
                start = node(f"{i}_onstart", port(p, "on")[0], 3.0)
                pts = curve(port(p, "on")[0], back_way, spot(p, 0, -LANE * n / FT), f)
                seg(f"{i}_on", start, merge, pts, 1, "highway", back["mph"], None)
                lines.append((i, {i}, pts, 0.0, LANE))
                come[i, "on"] = (start, [port(p, "on")[0]])
            come[i, "inner"], go[i, "outer"] = (rin, [mids[1][1]]), (rout, [mids[0][1]])

    for r in d["roads"]:
        a, b = tuple(r["a"]), tuple(r["b"])
        if r["kind"] == "ramp" and (a[1] == "on" or b[1] == "off"):  # one-way, from an off-ramp or to an on-ramp
            a, b = b, a
        for s, t, way in [(a, b, ">")] + ([] if r["kind"] == "ramp" or r["oneway"] else [(b, a, "<")]):
            (ps, hs), (pt, ht) = port(pieces[s[0]], s[1]), port(pieces[t[0]], t[1])
            (n0, before), (n1, after) = go[s], come[t]
            pts = before + winding(ps, hs, pt, ht, r["via"] if s == tuple(r["a"]) else r["via"][::-1]) + after
            pts = [q for i, q in enumerate(pts) if not i or math.dist(q, pts[i - 1]) > 1e-6]
            if way == ">":
                lines.append((r["id"], {s[0], t[0]}, pts, 0.0 if r["kind"] == "ramp" else half(r), LANE * r["lanes"] if r["kind"] == "ramp" else half(r)))
            if r["oneway"]:  # its lanes run down the middle
                pts = offset(pts, -half(r) / FT)
            seg(r["id"] + ("f" if way == ">" else "b"), n0, n1, pts, r["lanes"], r["kind"], r["mph"], r["id"])["to"] = t
            segs[-1]["from"] = s

    decks, flagged = bridges(d, at, lines), set()
    for on1, on2, what in decks.pop():
        if frozenset((on1, on2)) not in flagged:
            flagged.add(frozenset((on1, on2)))
            bad(on2, what)
            problems[-1]["also"] = on1
    if problems:
        return None, problems, notes

    for id in {n for n, x in nodes.items() if x["through"]} - {s[e] for s in segs for e in "ab"}:
        del nodes[id]  # (the other way across a bridge, for a one-way road)

    # join up stretches that simply run on
    for id in [n for n, x in nodes.items() if x["through"]]:
        ins, outs = [s for s in segs if s["b"] == id], [s for s in segs if s["a"] == id]
        if len(ins) != 1 or len(outs) != 1:
            return None, [{"on": id.split("_")[0], "text": "This piece isn't joined up properly."}], notes
        s, t = ins[0], outs[0]
        if s is not t and (s["lanes"], s["kind"], s["taper"], round(s["limit"], 3)) == (t["lanes"], t["kind"], 0.0, round(t["limit"], 3)):
            s.update(to=t.get("to"), pts=s["pts"] + t["pts"][1:], b=t["b"], on=s["on"] or t["on"])
            segs.remove(t)
            del nodes[id]

    into, out_of = {}, {}
    for s in segs:
        out_of.setdefault(s["a"], []).append(s)
        into.setdefault(s["b"], []).append(s)
        long = sum(map(math.dist, s["pts"], s["pts"][1:])) - nodes[s["a"]]["width"] - nodes[s["b"]]["width"]
        if long < SHORTEST and not s.get("tops"):
            bad(s["on"] or s["a"].split("_")[0], "This road is too short. Move the pieces farther apart.")
    for id, n in nodes.items():
        ins, outs = into.get(id, []), out_of.get(id, [])
        if n["virtual"]:
            continue
        if n["through"]:  # still two stretches: there's a new speed limit, say
            link(n, "go_straight", ins[0], outs[0], [(k, k) for k in range(min(ins[0]["lanes"], outs[0]["lanes"]))])
            continue
        if id.endswith(("_split", "_merge", "_ends", "_offend", "_onstart")):
            main = [s for s in ins if not s["id"].endswith("_on")]
            ramp_on = [s for s in ins if s["id"].endswith("_on") and s not in main]
            for s in main if not id.endswith("_onstart") else ins:
                for t in outs:
                    if t["id"].endswith("_off") and id.endswith("_split"):
                        link(n, "exit", s, t, [(s["lanes"] - 1, 0)])
                    elif id.endswith("_offend"):  # the ramp may widen here
                        link(n, "go_straight", s, t, [(0, k) for k in range(t["lanes"])])
                    else:
                        link(n, "go_straight", s, t, [(k, k) for k in range(min(s["lanes"], t["lanes"]))])
            if id.endswith("_merge"):
                for s in ramp_on:
                    link(n, "enter", s, outs[0], [(0, outs[0]["lanes"] - 1)])
            continue
        if id.endswith(("_leave", "_join")):  # round a roundabout, only the inside lane goes on past an exit
            for s in ins:
                for t in outs:
                    n0, n1 = s["lanes"], t["lanes"]
                    if s.get("tops") and t.get("tops"):
                        link(n, "go_straight", s, t, [(0, 0)])
                    elif s.get("tops"):
                        link(n, "turn_right", s, t, [(k, max(0, n1 - n0 + k)) for k in range(n0)])
                    else:  # the right lane in joins the outside lane, the next one the inside lane
                        link(n, "turn_right", s, t, [(0, k) for k in range(n1)] if n0 == 1 else [(n0 - 1 - k, n1 - 1 - k) for k in range(n1)])
                        n["roadLinks"][-1]["yield"] = True
            continue
        crossing(n, id, ins, outs, bad, yellow)
    if problems:
        return None, problems, notes

    roads = []
    for s in segs:
        for e in (s["a"], s["b"]):
            nodes[e]["roads"].append(s["id"])
        lanes = [{"width": LANE, "maxSpeed": s["limit"]} for _ in range(s["lanes"])]
        if s.get("tops"):
            lanes = [{"width": LANE, "maxSpeed": t} for t in s["tops"]]
        if s["taper"]:
            lanes[-1]["taper"] = s["taper"]
        # what each bend allows, where it's less than a driver might do (up to 20% over the limit)
        bends = {"bendSpeed": s["bend"]} if s.get("tops") else {"slows": slows(s["pts"], LANE * s["lanes"], s["limit"] * 1.2)}
        roads.append({"id": s["id"], "kind": s["kind"], "keepLanes": "tops" in s, "speedLimit": s["limit"], **bends, **({"axis": s["axis"]} if "axis" in s else {}), "lanes": lanes,
                      "points": [{"x": x, "y": y} for x, y in s["pts"]], "startIntersection": s["a"], "endIntersection": s["b"]})

    # can everyone get somewhere?
    after = {}
    for n in nodes.values():
        for l in n["roadLinks"]:
            after.setdefault(l["startRoad"], []).append(l["endRoad"])
    ends = {r["id"]: r["endIntersection"] for r in roads if nodes[r["endIntersection"]]["virtual"]}
    starts = [r for r in roads if nodes[r["startIntersection"]]["virtual"]]
    if not starts:
        bad(None, "No traffic can come in. Join a map edge to a road that leads into the design.")
    for r in starts:
        seen, todo = {r["id"]}, [r["id"]]
        while todo:
            for nxt in after.get(todo.pop(), []):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        if not any(e in seen and n != r["startIntersection"] for e, n in ends.items()):
            bad(r["startIntersection"], "Traffic coming in here has no way off the map. Join its road up to another map edge.")
    if problems:
        return None, problems, notes
    return {"square": {id: all(a % 90 == 0 for a in n["piece"]["arms"]) for id, n in nodes.items() if "piece" in n},
            "intersections": [{k: v for k, v in n.items() if k not in ("through", "piece")} for n in nodes.values()], "roads": roads,
            "bridges": [[[[round(c, 2) for c in q] for q in b["pts"]], b["half"] + 1] for b in decks]}, [], notes


def circle(p, legs, node, come, go, bad):
    """The stretches of road round roundabout p, joined by legs {port: its road}. Fills in come and go for them (see build).

    As generator.roundabout: at each leg, going round, traffic leaves the circle a little before the leg and joins it a little after."""
    i, n, out = p["id"], p["ring"], []
    rc = p["diameter"] * FT / 2 - 3  # m; the middle of the outside lane
    edge = rc - LANE * (n - 0.5)  # the circle's inside edge
    tops = [math.sqrt(SIDEWAYS * (edge + LANE * (k + 0.5))) for k in range(n)]
    at = lambda a, r: (p["x"] + r * math.cos(a) / FT, p["y"] + r * math.sin(a) / FT)
    side = {k: 5.0 + LANE * r["lanes"] / 2 for k, r in legs.items()}  # m round the circle, from the middle of a leg to where traffic leaves or joins
    order = sorted(legs, key=int)
    need = max((side[a] + side[b] + 10) / (((int(b) - int(a) - 1) % 8 + 1) * math.pi / 4) for a, b in zip(order, order[1:] + order[:1]))
    if need > rc + 1e-6:
        feet = math.ceil(2 * (need + 3) / FT / 10) * 10
        bad(i, f"These roads won't fit round a circle this small. Make it at least {feet} feet across, or join them farther apart.")
    ring = []  # (angle, node), going round
    for k in order:
        r, a = legs[k], int(k) * math.pi / 4
        into, out_of = leads(r, (i, k))
        stub = [port(p, k)[0], at(a, rc + 2)]
        if out_of:
            ring.append((a - side[k] / rc, node(f"{i}_{k}_leave", at(a - side[k] / rc, rc), 3.0)))
            go[i, k] = ring[-1][1], stub[::-1]
        if into:
            ring.append((a + side[k] / rc, node(f"{i}_{k}_join", at(a + side[k] / rc, rc), 3.0)))
            come[i, k] = ring[-1][1], stub
    if not any((i, k) in go for k in order):
        bad(i, "No road leads out of this roundabout. Join one that does.")
    if not any((i, k) in come for k in order):
        bad(i, "No road leads into this roundabout. Join one that does.")
    for k, ((a, one), (b, two)) in enumerate(zip(ring, ring[1:] + ring[:1])):
        b += 2 * math.pi * (b <= a)
        m = max(2, int((b - a) * rc / 2) + 1)
        pts = [tuple(c * FT for c in at(a + (b - a) * j / m, edge)) for j in range(m + 1)]
        out.append({"id": f"d_{i}_ring{k}", "a": one, "b": two, "pts": pts, "lanes": n, "kind": "street", "limit": tops[-1], "bend": tops[-1], "on": None,
                    "taper": 0.0, "tops": tops})
    return out


def from_line(q, pts):
    """How far point q is from a line of points."""
    best = math.inf
    for (x, y), (u, w) in zip(pts, pts[1:]):
        dx, dy = u - x, w - y
        t = min(1.0, max(0.0, ((q[0] - x) * dx + (q[1] - y) * dy) / (dx * dx + dy * dy or 1.0)))
        best = min(best, math.dist(q, (x + t * dx, y + t * dy)))
    return best


def bridges(d, at, lines):
    """Every bridge, in metres: {"at": its middle, "reach": from there to its ends, "pts": the line along it, "half": its road's half
    width, "top", "below": ids}. Then, last in the list, what's wrong where roads can't cross: [(id, id, text)]."""
    out, wrong = [], []
    for p in d["pieces"]:
        if p["type"] == "bridge" and all((p["id"], k) in at for k in "0123"):
            o, (x, y) = p["over"], (p["x"] * FT, p["y"] * FT)
            wide = [half(at[p["id"], k]) for k in "01"]  # of the east-west road, of the north-south one
            reach, (u, v) = wide[1 - o] + 4, WAY[o]
            out.append({"at": (x, y), "reach": reach, "pts": [(x - u * reach, y - v * reach), (x + u * reach, y + v * reach)], "half": wide[o],
                        "top": {at[p["id"], str(k)]["id"] for k in (o, o + 2)}, "below": {at[p["id"], str(k)]["id"] for k in (1 - o, 3 - o)}})
    metres = lambda pts: [(x * FT, y * FT) for x, y in pts]
    length = lambda pts: sum(map(math.dist, pts, pts[1:]))
    over = {tuple(o) for o in d.get("over", [])}
    room = {p["id"]: size(p, at)
            for p in d["pieces"] if p["type"] == "cross"}  # an intersection's own size
    spots = {p["id"]: (p["x"] * FT, p["y"] * FT) for p in d["pieces"]}
    rounds = {p["id"]: p["diameter"] / 2 * FT for p in d["pieces"] if p["type"] == "round"}
    room.update(rounds)
    for i, r in rounds.items():
        for on, near, pts, l, right in lines:
            if from_line(spots[i], metres(pts)) < (r - 2 if i in near else r + max(l, right) + 2):
                wrong.append((i, on, "This road runs across a roundabout. Move one of them."))
        wrong += [(i, j, "These roundabouts overlap. Move them apart.") for j, s in rounds.items() if i < j and math.dist(spots[i], spots[j]) < r + s]
    boxes = []  # round each line, with its width and to spare
    for _, _, pts, l, r in lines:
        (xs, ys), spare = zip(*metres(pts)), 2 * max(l, r) + 5
        boxes.append((min(xs) - spare, min(ys) - spare, max(xs) + spare, max(ys) + spare))
    for k, (on1, near1, pts1, l1, r1) in enumerate(lines):
        for j, (on2, near2, pts2, l2, r2) in enumerate(lines[k + 1:], k + 1):
            one, two = boxes[k], boxes[j]
            if on1 == on2 or one[0] > two[2] or two[0] > one[2] or one[1] > two[3] or two[1] > one[3]:
                continue
            if near1 & near2:  # they meet at a piece: do they cross anywhere else?
                a, b, h1, h2 = metres(shorter(pts1)), metres(shorter(pts2)), max(l1, r1), max(l2, r2)
                edges = []
            else:
                a, b = metres(pts1), metres(pts2)
                edges = [q for x in (-l1, r1) for y in (-l2, r2) for q in crossings(offset(a, x), offset(b, y))]
                a, b, h1, h2 = offset(a, (r1 - l1) / 2), offset(b, (r2 - l2) / 2), (l1 + r1) / 2, (l2 + r2) / 2
            here = []
            for spot, s1, s2, w1, w2 in crossings(a, b):
                sin, cos = abs(w1[0] * w2[1] - w1[1] * w2[0]), abs(w1[0] * w2[0] + w1[1] * w2[1])
                if sin < SLANT:
                    wrong.append((on1, on2, "These roads cross at too sharp an angle for a bridge. Move one so they cross more squarely."))
                    here = None
                    break
                first = (on1, on2) in over
                (ht, st, line), (hb, sb, low) = ((h1, s1, a), (h2, s2, b)) if first else ((h2, s2, b), (h1, s1, a))
                reach, under = (hb + ht * cos) / sin + 4, (ht + hb * cos) / sin + 4
                if min(st, length(line) - st) < reach or min(sb, length(low) - sb) < under \
                        or any(math.dist(spot, spots[i]) < size + reach for i, size in room.items()):
                    wrong.append((on1, on2, "These roads cross too close to an intersection, or to the end of a road, for a bridge. Move the crossing "
                                            "farther away."))
                    here = None
                    break
                here.append({"at": spot, "reach": reach, "pts": trim(line, st - reach, length(line) - st - reach), "half": ht,
                             "top": {on1 if first else on2}, "below": {on2 if first else on1}})
            if here is None:
                continue
            if not here and not near1 & near2 and beside(a, b, h1 + h2):
                wrong.append((on1, on2, "These roads overlap. Move them apart, or make one cross right over the other."))
                continue
            if any(all(math.dist(q[0], b["at"]) > math.hypot(b["reach"], b["half"]) * 1.5 for b in here) for q in edges):
                wrong.append((on1, on2, "These roads overlap. Move them apart, or make one cross right over the other."))
                continue
            out += here
    for k, one in enumerate(out):  # a road can't be over one and under another at once
        for two in out[k + 1:]:
            both = one["top"] & two["below"] or one["below"] & two["top"]
            if both and math.dist(one["at"], two["at"]) < one["reach"] + two["reach"]:
                wrong.append((min(both), min((one["top"] | one["below"] | two["top"] | two["below"]) - both),
                              "This road goes over one road and right away under another. Move the crossings farther apart, or put it over both or under both."))
    return out + [wrong]


def beside(one, two, gap):
    """Do two lines of points that don't cross come closer than this?"""
    for i in (0, 1):
        if max(q[i] for q in one) + gap < min(q[i] for q in two) or max(q[i] for q in two) + gap < min(q[i] for q in one):
            return False
    return any(from_line(q, y) < gap for x, y in ((one, two), (two, one)) for q in x)  # (lines that don't cross are nearest at a corner or end)


def shorter(pts):
    """A line of points less a few feet at each end."""
    pts = list(pts)
    for i, j in ((0, 1), (-1, -2)):
        (x, y), (u, w) = pts[i], pts[j]
        t = min(0.4, 4.0 / (math.dist(pts[i], pts[j]) or 1.0))
        pts[i] = x + (u - x) * t, y + (w - y) * t
    return pts


def link(n, kind, s, t, lanes):
    n["roadLinks"].append({"type": kind, "startRoad": s["id"], "endRoad": t["id"], "laneLinks": [
        {"startLaneIndex": a, "endLaneIndex": b, "points": []} for a, b in lanes]})


def streets(p, used):
    """[ports] of each street through intersection p: the roads that carry straight on into each other go together. The one nearest to
    east-west comes first; if there's only one and it's nearer north-south, it comes after an empty one."""
    off = lambda a, b: abs((p["arms"][int(a)] - p["arms"][int(b)]) % 360 - 180)  # how far from straight on
    left, out = sorted(used, key=int), []
    for bent, a, b in sorted((off(a, b), a, b) for a in left for b in left if a < b):
        if bent <= 45 and a in left and b in left:
            out.append([a, b])
            left = [k for k in left if k not in (a, b)]
    slope = lambda ports: abs(way(p["arms"][int(ports[0])])[1])
    out = sorted(out + [[k] for k in left], key=slope)
    return [[]] * (len(out) == 1 and slope(out[0]) > 0.7072) + out


def shares_out(n, outs):
    """Which of n lanes (0 = left) lead to each of these roads, given from left to right as (movement, lanes it has), without crossing over."""
    count = [1] * len(outs) if n >= len(outs) else None
    if not count:
        return [[k * n // len(outs)] for k in range(len(outs))]
    for k in sorted(range(len(outs)), key=lambda k: outs[k][0] != "go_straight") * n:
        if sum(count) < n and count[k] < outs[k][1]:
            count[k] += 1
    return [list(range(sum(count[:k]), sum(count[:k + 1]))) for k in range(len(outs))]


def crossing(n, id, ins, outs, bad, yellow):
    """Fill in an intersection's movements, which of them get in each other's way, and its lights."""
    p = n["piece"]
    arm = lambda k: p["arms"][int(k)]
    comes, goes = {s["to"][1]: s for s in ins}, {t["from"][1]: t for t in outs}
    groups = streets(p, set(comes) | set(goes))
    street = {k: g for g, ports in enumerate(groups) for k in ports}
    used, about = set(), []  # about: (port in, port out, movement, does it share the main green?)
    for a, s in sorted(comes.items()):
        across = next((k for k in groups[street[a]] if k != a), None)
        s["axis"] = street[a] if "stop" not in n else int(street[a] > 0) if n["stop"] == 1 else int(street[a] == 1)
        ways = []
        for b, t in goes.items():
            if b != a:
                turn = (arm(b) - arm(a)) % 360 - 180  # degrees to the left
                kind = "go_straight" if b == across or across is None and abs(turn) <= 30 else "turn_left" if turn > 0 else "turn_right"
                ways.append((-turn, b, kind, t))
        ways.sort(key=lambda w: w[0])
        if not ways:
            bad(id, "Traffic reaching this intersection from one side has nowhere to go but back. Join another road to it.")
            continue
        kinds = [w[2] for w in ways]
        if len(set(kinds)) == len(kinds):
            rules = movements(s["lanes"], {kind: t["lanes"] for _, _, kind, t in ways})
            lanes = [rules[kind] for kind in kinds]
        else:  # two roads to the left, say
            lanes = shares_out(s["lanes"], [(kind, t["lanes"]) for _, _, kind, t in ways])
        for (_, b, kind, t), mine in zip(ways, lanes):
            used.add(t["id"])
            about.append((a, b, kind, s["lanes"] == 1 or across not in comes))
            link(n, kind, s, t, pairs(kind, mine, s["lanes"], t["lanes"], "go_straight" in kinds))
    if any(t["id"] not in used for t in outs):
        bad(id, "A road leaves this intersection that no traffic can get to. Join another road that leads in.")

    # two movements cross if, going round the edge of the intersection, their ends alternate (traffic comes in on the right-hand side of each road)
    def clash(one, two):
        if one[0] == two[0]:
            return False
        if one[1] == two[1]:
            return True
        lo, hi = sorted((arm(one[0]) + 0.01, (arm(one[1]) - 0.01) % 360))
        return (lo < arm(two[0]) + 0.01 < hi) != (lo < (arm(two[1]) - 0.01) % 360 < hi)
    for k, one in enumerate(about):
        n["roadLinks"][k]["clash"] = [j for j, two in enumerate(about) if clash(one, two)]
        n["roadLinks"][k]["oncoming"] = [j for j, two in enumerate(about) if one[2] == "turn_left" and two[2] != "turn_left" and clash(one, two)
                                         and street[one[0]] == street[two[0]]]
    if "stop" in n:
        return
    phases = n["trafficLight"]["lightphases"]
    for g in range(len(groups)):  # as on the grid: each street's main green, then its left arrow, if any left turn needs one
        main = [k for k, (a, _, kind, shares) in enumerate(about) if street[a] == g and (kind != "turn_left" or shares)]
        arrow = [k for k, (a, _, kind, shares) in enumerate(about) if street[a] == g and kind == "turn_left" and not shares]
        for role, sel in enumerate((main, arrow)):
            if sel:
                phases += [{"time": 30, "availableRoadLinks": sel, "role": 2 * g + role},
                           {"time": yellow, "availableRoadLinks": []}]


# ------------------------------------------------------------ saving
def filename(name):
    """A safe file name for a design called name, or None if there's nothing left of it."""
    safe = re.sub(r"[^A-Za-z0-9 _-]", "", name).strip()[:60]
    return safe + ".json" if safe and not re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", safe) else None


def save(d, folder=None):
    """Save a cleaned design under its name, replacing any other of that name. False if the name won't do."""
    folder, file = folder or FOLDER, filename(d["name"])
    if not file:
        return False
    os.makedirs(folder, exist_ok=True)
    part = os.path.join(folder, file + ".part")
    with open(part, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(part, os.path.join(folder, file))  # all or nothing, so a crash can't leave half a design
    return True


def saved(folder=None):
    """Every design saved, by name. Files that aren't designs are left out."""
    folder, out = folder or FOLDER, []
    for file in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
        if file.endswith(".json"):
            try:
                with open(os.path.join(folder, file), encoding="utf-8") as f:
                    out.append({**clean(json.load(f)), "name": file[:-5]})
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
    return out
