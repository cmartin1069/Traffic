"""Bring a small OpenStreetMap file (openstreetmap.org, Export) in as a road design. See design.py for what a design is.

The map gives each road's shape, name and type, and often its lanes, speed limit, lights and stop signs. What it leaves out is guessed from
the type of road, and marked: "guess" on a piece or road lists which of its settings are guesses.
"""
import math
import xml.etree.ElementTree as ET

from . import design as D

BIG = 30_000_000  # characters; of the file
# type of road -> (how important it is, mph, lanes each way, vehicles an hour for each lane coming onto the map)
TYPES = {"motorway": (8, 65, 3, 1000), "trunk": (7, 50, 2, 500), "primary": (6, 45, 2, 400), "secondary": (5, 40, 2, 300), "tertiary": (4, 35, 1, 250),
         "unclassified": (3, 30, 1, 100), "residential": (2, 25, 1, 60), "living_street": (1, 15, 1, 30)}
MAIN = 4  # the least important road that's still one of the "bigger roads"
NEAR = 130.0  # ft; lights and stop signs mapped this close to an intersection are that intersection's
STUBBY = 300.0  # ft; dead ends shorter than this are left out
LEAD_IN = 500.0  # ft; from the edge of the map to the first intersection, at least
AIM = 150.0  # ft; an intersection's roads are pointed at where they are this far out
CLOSE = 10.0  # ft; how closely a road follows the shape on the map
TURN = 8.0  # m; the inside of a bend is at least this far from what it turns round
STEP = 90.0  # ft; between the points a winding road goes through


class MapError(ValueError):
    """The file can't be used. Its text says why, for the person who picked it."""


def read(text, bigger_only=False):
    """An OpenStreetMap file's text -> (design, [what to know about how it came in])."""
    nodes, ways, box = parse(text)
    ways = [w for w in ways if not bigger_only or w["rank"] >= MAIN]
    if not any(not w["link"] for w in ways):
        raise MapError("There are no " + ("bigger " if bigger_only else "") + "roads in that file.")
    g = Graph(nodes, [w for w in ways if not w["link"]], box)
    g.simplify()
    if not g.edges:
        raise MapError("There are no roads long enough to use in that file.")
    n = len({v for e in g.edges for v in (e["a"], e["b"])})
    if n > 200 or len(g.edges) > 400:
        raise MapError(f"That area is too big: it needs {n} pieces and {len(g.edges)} roads, and a design can have 200 and 400. "
                       "Export a smaller area" + ("." if bigger_only else ", or bring in only the bigger roads."))
    d = D.clean(g.design())
    links = sum(w["link"] for w in ways)
    kinds = [p["type"] for p in d["pieces"]]
    say = [f"Came in: {some(kinds.count('cross'), 'intersection')}, {some(kinds.count('round'), 'roundabout')} and {some(len(d['roads']), 'road')}."]
    lanes, mph = (sum(k in r.get("guess", ()) for r in d["roads"]) for k in ("lanes", "mph"))
    control = sum("control" in p.get("guess", ()) for p in d["pieces"])
    if lanes or mph or control:
        say.append(f"Guessed, as the map doesn't say: lanes on {some(lanes, 'road')}, the speed limit on {mph}, and lights or stop signs at "
                   f"{some(control, 'intersection')}. Click one to check it.")
    say.append("The map has no traffic counts, so the vehicles an hour at every map edge are guesses.")
    if links:
        say.append(f"Left out: ramps and separate turning lanes ({links} on the map).")
    if g.dead:
        say.append(f"Left out: {some(g.dead, 'dead end')} shorter than {STUBBY:.0f} feet.")
    if g.loops:
        say.append(f"Left out: {some(g.loops, 'loop')} leading back to the same intersection.")
    if g.extra:
        say.append(f"Left out: {some(g.extra, 'road')} where too many meet in one place.")
    return d, say


# ------------------------------------------------------------ reading the file
def parse(text):
    """-> ({node id: (x, y, tags)}, [ways], (x0, y0, x1, y1) or None), in feet from the middle of the map."""
    if len(text) > BIG:
        raise MapError("That file is too big. Export a smaller area.")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:  # (never in a real one; they can be made to blow up)
        raise MapError("That isn't an OpenStreetMap file.")
    try:
        root = ET.fromstring(text.encode())
    except (ET.ParseError, ValueError):
        raise MapError("That isn't an OpenStreetMap file, or it's damaged. It should be the .osm file the site's Export button gives you.") from None
    if root.tag != "osm":
        raise MapError("That isn't an OpenStreetMap file. It should be the .osm file the site's Export button gives you.")
    try:
        tags = lambda e: {t.get("k", ""): t.get("v", "") for t in e.iter("tag")}
        spots = {n.get("id"): (float(n.get("lon")), float(n.get("lat")), tags(n)) for n in root.iter("node")
                 if n.get("lat") is not None and n.get("lon") is not None}
        if not spots:
            raise MapError("There are no roads in that file.")
        b = root.find("bounds")
        box = [float(b.get(k)) for k in ("minlon", "minlat", "maxlon", "maxlat")] if b is not None else None
        ways = [w for w in (way([n.get("ref") for n in e.iter("nd") if n.get("ref") in spots], tags(e)) for e in root.iter("way")) if w]
    except (TypeError, ValueError) as e:
        raise e if isinstance(e, MapError) else MapError("That file is damaged.") from None
    used = [spots[n] for w in ways for n in w["nodes"]] or list(spots.values())
    x0, y0, x1, y1 = box or (min(s[0] for s in used), min(s[1] for s in used), max(s[0] for s in used), max(s[1] for s in used))
    if not all(map(math.isfinite, (x0, y0, x1, y1))) or not -85 < y0 <= y1 < 85 or not all(math.isfinite(c) for s in used for c in s[:2]):
        raise MapError("That file is damaged.")
    mx, my, up = (x0 + x1) / 2, (y0 + y1) / 2, 111_320 / D.FT  # feet in a degree north
    flat = lambda x, y: ((x - mx) * up * math.cos(math.radians(my)), (y - my) * up)
    if max(flat(x1, y1)) > 50_000:
        raise MapError("That area is too big. Export one a few miles across at most.")
    return {k: (*flat(x, y), t) for k, (x, y, t) in spots.items()}, ways, (*flat(x0, y0), *flat(x1, y1)) if box else None


def way(ids, t):
    """What matters about one of the map's ways, or None if it isn't a road for this."""
    kind = t.get("highway", "")
    link, kind = kind.endswith("_link"), kind.removesuffix("_link")
    ids = [n for i, n in enumerate(ids) if not i or n != ids[i - 1]]
    if kind not in TYPES or len(ids) < 2 or t.get("area") == "yes" or t.get("access") in ("no", "private"):
        return None
    rank, mph, lanes, _ = TYPES[kind]
    ring = t.get("junction") in ("roundabout", "circular")
    one = t.get("oneway", "yes" if ring or kind == "motorway" else "no")
    if one in ("-1", "reverse"):
        ids = ids[::-1]
    one = one in ("yes", "true", "1", "-1", "reverse")
    guess = []
    try:
        words = t.get("maxspeed", "").split()
        limit = float(words[0]) * (1 if "mph" in words else 0.621371)  # (it's km/h if it doesn't say)
        mph = 5 * round(min(80.0, max(10.0, limit)) / 5)
    except (IndexError, ValueError, OverflowError):
        guess.append("mph")
    count = lambda k: int(t[k]) if t.get(k, "").isdecimal() and len(t[k]) < 3 and int(t[k]) else None
    ways = [n for n in (count("lanes:forward"), count("lanes:backward")) if n]
    if one and count("lanes"):
        lanes = count("lanes")
    elif not one and ways:
        lanes = max(ways)
    elif not one and count("lanes"):  # an odd one is most often a turning lane down the middle
        lanes = max(1, count("lanes") // 2)
    else:
        guess.append("lanes")
    layer = t.get("layer", "")
    layer = int(layer) if layer.lstrip("-").isdecimal() and len(layer) < 4 else \
        1 if t.get("bridge", "no") != "no" else -1 if t.get("tunnel", "no") != "no" else 0
    return {"nodes": ids, "kind": kind, "rank": rank, "link": link, "ring": ring, "one": one, "mph": mph, "lanes": min(4, lanes), "guess": guess, "layer": layer,
            "name": (t.get("name") or t.get("ref") or "")[:60]}


# ------------------------------------------------------------ roads between the places where they meet
class Graph:
    """spots: {id: {"at", "kind": "cross", "round" or "cut" (where a road leaves the map), "tags"}}.
    edges: {"a", "b": spot ids, "pts", "layers": of each stretch between points, "parts": [(length, way)], "one": only from a to b,
    "signs": [(feet along it, "lights" or "stop")]}."""

    def __init__(self, nodes, ways, box):
        self.spots, self.edges, self.dead, self.loops, self.extra = {}, [], 0, 0, 0
        home = self.rings(nodes, [w for w in ways if w["ring"]], box)
        ways = [w for w in ways if not w["ring"]]
        uses = {}
        for w in ways:
            for k, n in enumerate(w["nodes"]):
                uses[n] = uses.get(n, 0) + (2 if k in (0, len(w["nodes"]) - 1) else 1)
        for w in ways:
            run = None  # the edge being followed
            ids = w["nodes"]
            for k, (m, n) in enumerate(zip(ids, ids[1:])):
                p, q = nodes[m], nodes[n]
                part = clip(p[:2], q[:2], box)
                if not part:
                    if run and run["layers"]:  # (it left the map right at m)
                        self.add(run, self.cut(run["pts"][-1]))
                    run = None
                    continue
                (u, cut0), (v, cut1) = part
                cut0 = cut0 or run is None and k > 0 and m not in home and uses[m] == 1  # it came onto the map right at m
                if run is None:
                    run = {"a": self.cut(u) if cut0 else self.spot(m, nodes, home), "pts": [u], "layers": [], "way": w, "signs": []}
                run["pts"].append(v)
                run["layers"].append(w["layer"])
                if cut1 or n in home or uses[n] > 1:
                    self.add(run, self.cut(v) if cut1 else self.spot(n, nodes, home))
                    run = None if cut1 else {"a": self.spot(n, nodes, home), "pts": [v], "layers": [], "way": w, "signs": []}
                elif sign(q[2]):
                    run["signs"].append((length(run["pts"]), sign(q[2])))

    def rings(self, nodes, ways, box):
        """Make one spot of each roundabout. -> {node id: its spot's id}, for the nodes round them."""
        groups = []
        for w in ways:
            mine, rest = (set(w["nodes"]), [w]), []
            for g in groups:
                if g[0] & mine[0]:
                    mine = g[0] | mine[0], g[1] + mine[1]
                else:
                    rest.append(g)
            groups = rest + [mine]
        home = {}
        for ids, parts in groups:
            pts = [nodes[n][:2] for n in ids]
            x, y = (sum((min(c), max(c))) / 2 for c in zip(*pts))
            if box and not (box[0] < x < box[2] and box[1] < y < box[3]):
                continue
            lanes = min(2, max(w["lanes"] if "lanes" not in w["guess"] else 1 for w in parts))
            across = 2 * (sum(math.dist(p, (x, y)) for p in pts) / len(pts) + (2 * lanes + 1) / D.FT)
            id = f"o{len(self.spots)}"
            self.spots[id] = {"at": (x, y), "kind": "round", "tags": {}, "ring": lanes, "across": across}
            home.update(dict.fromkeys(ids, id))
        return home

    def cut(self, at):
        id = f"c{len(self.spots)}"
        self.spots[id] = {"at": at, "kind": "cut", "tags": {}}
        return id

    def spot(self, n, nodes, home):
        if n in home:
            return home[n]
        self.spots.setdefault("n" + n, {"at": nodes[n][:2], "kind": "cross", "tags": nodes[n][2]})
        return "n" + n

    def add(self, run, b):
        w = run.pop("way")
        if length(run["pts"]) > 1:
            self.edges.append({**run, "b": b, "parts": [(length(run["pts"]), w)], "one": w["one"]})

    def at(self, id):
        return [e for e in self.edges if id in (e["a"], e["b"])]

    def simplify(self):
        """Take out loops and stubs, make the two halves of a road that splits round an island one, and join up roads that just run on."""
        self.pull_in()
        while True:
            n = len(self.edges)
            for e in [e for e in self.edges if e["a"] == e["b"]]:
                self.edges.remove(e)
                self.loops += 1
            self.halves()
            ends = {}
            for e in self.edges:
                for k in (e["a"], e["b"]):
                    ends[k] = ends.get(k, 0) + 1
            for e in list(self.edges):
                free = [k for k in (e["a"], e["b"]) if ends[k] == 1 and self.spots[k]["kind"] != "cut"]
                if free and length(e["pts"]) < STUBBY:
                    self.edges.remove(e)
                    self.dead += 1
                    for k in (e["a"], e["b"]):
                        ends[k] -= 1
            for id in [k for k, s in self.spots.items() if ends.get(k) == 2 and s["kind"] == "cross"]:
                self.join(id)
            for id in [k for k in self.spots if ends.get(k, 0) > 6]:
                most = 6 if self.spots[id]["kind"] == "cross" else 8
                for e in sorted(self.at(id), key=lambda e: -main(e)["rank"])[most:]:
                    self.edges.remove(e)
                    self.extra += 1
            if len(self.edges) == n:
                return

    def pull_in(self):
        """Start and end each road at the middle of a roundabout, where it joins one."""
        for e in self.edges:
            for k, i in (("a", 0), ("b", -1)):
                s = self.spots[e[k]]
                if s["kind"] == "round":
                    e["pts"].insert(0 if i == 0 else len(e["pts"]), s["at"])
                    e["layers"].insert(0 if i == 0 else len(e["layers"]), 0)
                    if i == 0:
                        e["signs"] = [(f + math.dist(*e["pts"][:2]), t) for f, t in e["signs"]]

    def halves(self):
        """Two one-way roads side by side between the same two places are one two-way road."""
        for e in list(self.edges):
            for o in self.edges:
                if e in self.edges and e["one"] and o["one"] and o is not e and (o["a"], o["b"]) == (e["b"], e["a"]):
                    a, b = evenly(e["pts"], 13), evenly(o["pts"], 13)[::-1]
                    if max(map(math.dist, a, b)) < 150:
                        e["layers"] = [layer_at(e, (k + 0.5) / 12 * length(e["pts"])) for k in range(12)]
                        e["pts"] = [((x + u) / 2, (y + w) / 2) for (x, y), (u, w) in zip(a, b)]
                        e["one"] = False
                        e["signs"] += [(length(o["pts"]) - f, t) for f, t in o["signs"]]
                        self.edges.remove(o)
                        break

    def join(self, id):
        """Make one road of the two that meet here, if traffic can just run on."""
        two = self.at(id)
        if len(two) != 2 or two[0]["one"] != two[1]["one"]:
            return
        e, o = two
        if e["b"] != id:
            e, o = (o, e) if o["b"] == id else (turned(e), o)
        if o["a"] != id:
            o = turned(o)
        if e["one"] and not (e["b"] == id == o["a"] and any(e is x for x in two) and any(o is x for x in two)):
            return  # both ways lead in, or both out
        gone = length(e["pts"])
        self.edges = [x for x in self.edges if not any(x is y for y in two)]
        self.edges.append({"a": e["a"], "b": o["b"], "pts": e["pts"] + o["pts"][1:], "layers": e["layers"] + o["layers"], "one": e["one"],
                           "parts": e["parts"] + o["parts"], "signs": e["signs"] + [(gone + f, t) for f, t in o["signs"]]})

    # -------------------------------------------------------- making pieces of them
    def design(self):
        self.lead_in()
        legs = {}  # spot -> [(road number, which end)]
        for i, e in enumerate(self.edges):
            for end in "ab":
                legs.setdefault(e[end], []).append((i, end))
        name = {id: f"p{k + 1}" for k, id in enumerate(legs)}
        pieces, roads, port = [], [], {}
        for i, e in enumerate(self.edges):
            w = main(e)
            roads.append({"id": f"r{i + 1}", "kind": "highway" if w["kind"] == "motorway" else "street", "lanes": w["lanes"], "mph": w["mph"], "oneway": e["one"],
                          "name": w["name"], "guess": w["guess"]})
        for id, mine in legs.items():
            s = self.spots[id]
            p = {"id": name[id], "x": round(s["at"][0], 1), "y": round(s["at"][1], 1)}
            pieces.append(p)
            if len(mine) == 1:
                e = self.edges[mine[0][0]]
                w = main(e)
                vph = TYPES[w["kind"]][3] * w["lanes"] / (1 if s["kind"] == "cut" else 2)  # (half as much from a dead end)
                p.update(type="edge", vph=10 * round(vph / 10), popular=min(100, max(1, round(vph / 20))), guess=["vph"])
                port[mine[0]] = "0"
                continue
            headings = [self.heading(*m, AIM) for m in mine]
            if s["kind"] == "round":
                p.update(type="round", ring=s["ring"], diameter=10 * math.ceil(min(400, max(120, s["across"])) / 10))
                for m, k in zip(mine, slots(headings)):
                    port[m] = str(k)
                continue
            p["type"] = "cross"
            at = {(p["id"], str(k)): roads[i] for k, (i, _) in enumerate(mine)}
            for least in (D.SHARPEST + 1, 38, 45, 52, 60):  # roads that meet too sharply are swung apart, as little as will do
                if least * len(mine) <= 360:
                    p["arms"] = spread(headings, least)
                    if D.size(p, at) <= D.WIDEST:
                        break
            port.update({m: str(k) for k, m in enumerate(mine)})
            self.control(p, s, mine)
        at = {p["id"]: p for p in pieces}
        for i, e in enumerate(self.edges):
            roads[i].update(a=[name[e["a"]], port[i, "a"]], b=[name[e["b"]], port[i, "b"]])
            roads[i]["via"] = self.via(e, *(D.port(at[k], j) for k, j in (roads[i]["a"], roads[i]["b"])))
        return {"name": "", "pieces": pieces, "roads": roads, "over": self.over(), "credit": "OpenStreetMap"}

    def lead_in(self):
        """Lengthen the roads that leave the map right after an intersection, so there's room for a line of traffic."""
        for e in self.edges:
            for end, i, j in (("a", 0, 1), ("b", -1, -2)):
                inner, more = e["b" if end == "a" else "a"], LEAD_IN - length(e["pts"])
                if self.spots[e[end]]["kind"] != "cut" or self.spots[inner]["kind"] == "cut" or more <= 0:
                    continue
                (x, y), (u, w) = e["pts"][i], e["pts"][j]
                far = math.dist((x, y), (u, w)) or 1.0
                rest = [o["pts"] for o in self.edges if inner not in (o["a"], o["b"])]
                # as far as it can go without running into another road; or even back a little, if they'd meet just off the map
                for step in (more, more * 0.75, more * 0.5, more * 0.25, 0.0, -50.0, -100.0):
                    if step < 0 and far + step < 50:
                        break
                    new = x + (x - u) / far * step, y + (y - w) / far * step
                    line = [new, (u, w)]
                    if not any(D.crossings(line, o) or D.beside(line, o, 80) for o in rest):
                        e["pts"][i] = self.spots[e[end]]["at"] = new
                        if end == "a":
                            e["signs"] = [(f + step, t) for f, t in e["signs"]]
                        break

    def heading(self, i, end, far):
        """The direction, in degrees, in which road i sets off from this end of it."""
        pts = self.edges[i]["pts"] if end == "a" else self.edges[i]["pts"][::-1]
        x, y = along(pts, min(far, length(pts)))
        return math.degrees(math.atan2(y - pts[0][1], x - pts[0][0])) % 360

    def control(self, p, s, mine):
        """Say who goes when at intersection p, from the map's signs or else from how important its roads are."""
        near, stops = {sign(s["tags"])}, set()
        for k, (i, end) in enumerate(mine):
            e = self.edges[i]
            long = length(e["pts"])
            for f, t in e["signs"]:
                if (f if end == "a" else long - f) <= min(NEAR, long / 2):
                    near.add(t)
                    if t == "stop":
                        stops.add(str(k))
        used = [str(k) for k in range(len(mine))]
        streets = D.streets(p, used)
        if "lights" in near:
            p["control"] = "lights"
            return
        if s["tags"].get("stop") == "all" or "stop" in near and not stops or len(stops) == len(used):
            p["control"] = "all"
            return
        rank = lambda g: max((main(self.edges[mine[int(k)][0]])["rank"], len(g)) for k in g) if g else (0, 0)
        goes = lambda g: "ns" if g == 0 else "ew"  # this street doesn't stop
        best = max(range(len(streets)), key=lambda g: rank(streets[g]))
        if stops:
            free = [g for g, ports in enumerate(streets) if ports and not stops & set(ports)]
            if len(free) == 1 and (free[0] == 0 or len(streets) == 2):
                p["control"] = goes(free[0])
                return
        p["guess"] = ["control"]
        ranks = sorted((rank(g) for g in streets if g), reverse=True)
        if len(ranks) == 1:
            p["control"] = goes(best)
        elif ranks[1][0] >= MAIN:
            p["control"] = "lights"  # two busy roads
        elif ranks[0] == ranks[1] or best and len(streets) > 2:
            p["control"] = "all"
        else:
            p["control"] = goes(best)

    def via(self, e, *ports):
        """The points road e winds through, clear of the pieces at its ends. ports: as D.port."""
        clear = []
        for end, (q, _) in zip("ab", ports):
            s = self.spots[e[end]]
            # the farther its port has been moved from where the road is on the map, the longer it takes to get back there
            clear.append(math.dist(q, s["at"]) and math.dist(q, s["at"]) + 40 + 4 * D.from_line(q, e["pts"]))
        pts = e["pts"]
        line = thin(pts, CLOSE)
        total = length(line)
        n = min(58, max(2, round(total / STEP)))  # even steps along it, with the corners rounded off
        out = [along(line, total * k / n) for k in range(n + 1)]
        for k in range(12):  # (more rounding, if it's still too tight for a road this wide)
            out = out[:1] + [tuple((a + 2 * b + c) / 4 for a, b, c in zip(*q)) for q in zip(out, out[1:], out[2:])] + out[-1:]
            if k:
                bent = [k for k in range(1, n) if D.from_line(out[k], [out[max(0, k - 2)], out[min(n, k + 2)]]) > 0.5]
                near = {j for k in bent for j in (k - 1, k, k + 1) if 0 < j < n}
                via = [[round(c, 1) for c in out[k]] for k in sorted(near) if clear[0] < total * k / n < total - clear[1]]
                if not via or D.tightest(D.winding(*ports[0], *ports[1], via)) * D.FT > D.LANE * main(e)["lanes"] + TURN:
                    break
        return via

    def over(self):
        """Which road is on top, where the map says."""
        out = []
        for i, e in enumerate(self.edges):
            for j, o in enumerate(self.edges[i + 1:], i + 1):
                for _, f, g, _, _ in D.crossings(e["pts"], o["pts"]):
                    one, two = layer_at(e, f), layer_at(o, g)
                    if one != two:
                        out.append([f"r{(i if one > two else j) + 1}", f"r{(j if one > two else i) + 1}"])
                        break
        return out


def some(n, one, more=None):
    """'1 road', '2 roads'."""
    return f"{n} {one if n == 1 else more or one + 's'}"


def sign(tags):
    return {"traffic_signals": "lights", "stop": "stop"}.get(tags.get("highway"))


def main(e):
    """The settings for most of the length of road e."""
    def most(key):
        by = {}
        for n, w in e["parts"]:
            by.setdefault(key(w), [0.0, w])[0] += n
        return max(by.values(), key=lambda x: x[0])[1]
    kind = most(lambda w: w["kind"])
    # what the map does say goes before a guess
    said = lambda k: [(n, w) for n, w in e["parts"] if k not in w["guess"]]
    out = {"kind": kind["kind"], "rank": kind["rank"], "name": most(lambda w: w["name"])["name"], "guess": []}
    for k in ("lanes", "mph"):
        by = {}
        for n, w in said(k) or [(1.0, kind)]:
            by[w[k]] = by.get(w[k], 0.0) + n
        out[k] = max(by, key=by.get)
        if not said(k):
            out["guess"].append(k)
    return out


def turned(e):
    long = length(e["pts"])
    return {**e, "a": e["b"], "b": e["a"], "pts": e["pts"][::-1], "layers": e["layers"][::-1], "signs": [(long - f, t) for f, t in e["signs"]]}


# ------------------------------------------------------------ shapes
def length(pts):
    return sum(map(math.dist, pts, pts[1:]))


def along(pts, far):
    """The point this far along a line of points."""
    for p, q in zip(pts, pts[1:]):
        n = math.dist(p, q)
        if far <= n and n:
            return p[0] + (q[0] - p[0]) * far / n, p[1] + (q[1] - p[1]) * far / n
        far -= n
    return pts[-1]


def evenly(pts, n):
    return [along(pts, length(pts) * k / (n - 1)) for k in range(n)]


def layer_at(e, far):
    for p, q, l in zip(e["pts"], e["pts"][1:], e["layers"]):
        far -= math.dist(p, q)
        if far <= 0:
            return l
    return e["layers"][-1]


def clip(p, q, box):
    """The part of the line from p to q inside box: ((start, was it cut there?), (end, was it?)), or None."""
    if not box:
        return (p, False), (q, False)
    lo, hi, dx, dy = 0.0, 1.0, q[0] - p[0], q[1] - p[1]
    for d, room in ((-dx, p[0] - box[0]), (dx, box[2] - p[0]), (-dy, p[1] - box[1]), (dy, box[3] - p[1])):
        if d == 0:
            if room < 0:
                return None
        elif d < 0:
            lo = max(lo, room / d)
        else:
            hi = min(hi, room / d)
    if lo >= hi:
        return None
    at = lambda t: (p[0] + dx * t, p[1] + dy * t)
    return (at(lo) if lo else p, lo > 0), (at(hi) if hi < 1 else q, hi < 1)


def thin(pts, close):
    """A line of points without those it would pass this close to anyway."""
    keep, todo = {0, len(pts) - 1}, [(0, len(pts) - 1)]
    while todo:
        i, j = todo.pop()
        far, k = max(((D.from_line(pts[k], [pts[i], pts[j]]), k) for k in range(i + 1, j)), default=(0, 0))
        if far > close:
            keep.add(k)
            todo += [(i, k), (k, j)]
    return [pts[k] for k in sorted(keep)]


def spread(headings, least):
    """These directions, moved as little as it takes to have this many degrees between them; near enough to square is square."""
    square = lambda a: 90.0 * round(a / 90) if abs(a - 90 * round(a / 90)) < 2 else a
    order = sorted(range(len(headings)), key=lambda k: headings[k])
    a = [headings[k] for k in order]
    n = len(a)
    for _ in range(2000):
        moved = False
        for i in range(n):
            j = (i + 1) % n
            gap = a[j] - a[i] + (360 if j == 0 else 0)
            if n > 1 and gap < least - 1e-6:
                a[i] -= (least - gap) / 2 + 1e-4
                a[j] += (least - gap) / 2 + 1e-4
                moved = True
        if not moved:
            break
    neat = [square(x) for x in a]
    if all((neat[(i + 1) % n] - neat[i] + (360 if i == n - 1 else 0)) >= least for i in range(n)):
        a = neat
    out = [0.0] * n
    for k, x in zip(order, a):
        out[k] = round(x % 360, 1) % 360
    return out


def slots(headings):
    """A roundabout's port for each of these directions: a different one each, in the same order round, as near as can be."""
    n, best = len(headings), None
    order = sorted(range(n), key=lambda k: headings[k])

    def fit(k, first, last, cost, got):
        nonlocal best
        if best and cost >= best[0]:
            return
        if k == n:
            best = cost, got
            return
        for s in range(last + 1, first + 8 if k else 8):
            off = abs((s * 45 - headings[order[k]] + 180) % 360 - 180)
            fit(k + 1, first if k else s, s, cost + off * off, got + [s % 8])
    fit(0, 0, -1, 0.0, [])
    out = [0] * n
    for k, s in zip(order, best[1]):
        out[k] = s
    return out
