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
APART = 150.0  # ft; the two sides of a divided road are no farther apart than this
MERGE = 150.0  # ft; intersections closer together than this are really one
WIDE = 220.0  # ft; what's made into one intersection is no farther across than this
ROOM = 270.0  # ft; there has to be this much from one intersection to the next
LEAST_IN = 200.0  # ft; a road off the map with less than this, and no room for more, is left out
STEP = 90.0  # ft; between the points a winding road goes through


class MapError(ValueError):
    """The file can't be used. Its text says why, for the person who picked it."""


def read(text, bigger_only=False):
    """An OpenStreetMap file's text -> (design, [what to know about how it came in])."""
    nodes, ways, box = parse(text)
    drawn = [w for w in ways if "line" in w]
    ways = [w for w in ways if "line" not in w]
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
    lines = [] if bigger_only else outlines(nodes, drawn, box) + g.left
    d = D.clean({**g.design(), "lines": tidied(lines)})
    links = sum(w["link"] for w in ways)
    kinds = [p["type"] for p in d["pieces"]]
    say = [f"Came in: {some(kinds.count('cross'), 'intersection')}, {some(kinds.count('round'), 'roundabout')} and {some(len(d['roads']), 'road')}."]
    lanes, mph = (sum(k in r.get("guess", ()) for r in d["roads"]) for k in ("lanes", "mph"))
    control = sum("control" in p.get("guess", ()) for p in d["pieces"])
    if lanes or mph or control:
        say.append(f"Guessed, as the map doesn't say: lanes on {some(lanes, 'road')}, the speed limit on {mph}, and lights or stop signs at "
                   f"{some(control, 'intersection')}. Click one to check it.")
    say.append("The map has no traffic counts, so the vehicles an hour at every map edge are guesses.")
    if d.get("lines"):
        say.append(f"Only drawn, as thin lines with no traffic: {some(len({l['name'] for l in d['lines']}), 'named street')} (private streets, service roads and short dead ends).")
    if links:
        say.append(f"Left out: ramps and separate turning lanes ({links} on the map).")
    if g.divided:
        say.append("Divided roads come in as one road without the strip down the middle: " + listed(g.divided) + ". "
                   "So cars can turn left across them where the real strip may stop them.")
    if g.merged:
        say.append(f"Made one intersection of several very close together, in {some(g.merged, 'place')}.")
    if g.wrong:
        say.append("The map has both sides of a stretch of " + listed(g.wrong) + " going the same way. That looks like a mistake, so it's two-way here.")
    if g.dead:
        say.append(f"Left out: {some(g.dead, 'dead end')} shorter than {STUBBY:.0f} feet.")
    if g.loops:
        say.append(f"Left out: {some(g.loops, 'loop')} leading back to the same intersection.")
    if g.scraps:
        say.append(f"Left out: {some(g.scraps, 'road')} cut off by the edge of the map right after an intersection, with no room to make {'it' if g.scraps == 1 else 'them'} longer.")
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
    used = [spots[n] for w in ways if "line" not in w for n in w["nodes"]] or list(spots.values())
    x0, y0, x1, y1 = box or (min(s[0] for s in used), min(s[1] for s in used), max(s[0] for s in used), max(s[1] for s in used))
    if not all(map(math.isfinite, (x0, y0, x1, y1))) or not -85 < y0 <= y1 < 85 or not all(math.isfinite(c) for s in used for c in s[:2]):
        raise MapError("That file is damaged.")
    mx, my, up = (x0 + x1) / 2, (y0 + y1) / 2, 111_320 / D.FT  # feet in a degree north
    flat = lambda x, y: ((x - mx) * up * math.cos(math.radians(my)), (y - my) * up)
    if max(flat(x1, y1)) > 50_000:
        raise MapError("That area is too big. Export one a few miles across at most.")
    return {k: (*flat(x, y), t) for k, (x, y, t) in spots.items()}, ways, (*flat(x0, y0), *flat(x1, y1)) if box else None


def way(ids, t):
    """What matters about one of the map's ways, or None if it isn't a road for this. "line": it's only to be drawn."""
    kind = t.get("highway", "")
    link, kind = kind.endswith("_link"), kind.removesuffix("_link")
    ids = [n for i, n in enumerate(ids) if not i or n != ids[i - 1]]
    if kind not in TYPES and kind != "service" or len(ids) < 2 or t.get("area") == "yes":
        return None
    if kind == "service" or t.get("access") in ("no", "private"):
        return {"nodes": ids, "name": t["name"][:60], "line": True} if t.get("name") and not link else None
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
        self.left = []  # [(name, points)]: what's left out of the roads that have names
        self.scraps = 0  # roads the edge of the map leaves too little of
        self.divided, self.merged, self.wrong = set(), 0, set()  # names of divided roads; intersections made one; roads mapped the wrong way
        home = self.rings(nodes, [w for w in ways if w["ring"]], box)
        ways = [w for w in ways if not w["ring"]]
        uses = {}
        for w in ways:
            for k, n in enumerate(w["nodes"]):
                uses[n] = uses.get(n, 0) + (2 if k in (0, len(w["nodes"]) - 1) else 1)
        for w in ways:
            run = None  # the edge being followed
            ids = w["nodes"]
            clips = dips([nodes[n][:2] for n in ids], box)
            for k, (m, n) in enumerate(zip(ids, ids[1:])):
                q, part = nodes[n], clips[k]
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
        self.tidy()
        self.across()
        self.gather()
        self.tidy()
        self.nip()
        self.gather()
        self.tidy()
        self.make_room()
        while self.lead_in():
            self.tidy()
        used = {e[k] for e in self.edges for k in "ab"}
        self.merged = sum(k in used and s["kind"] == "cross" and "all" in s and len(self.at(k)) > 1 for k, s in self.spots.items())

    def tidy(self):
        while True:
            n = len(self.edges)
            for e in [e for e in self.edges if e["a"] == e["b"]]:
                self.edges = [x for x in self.edges if x is not e]
                if e["one"] and thin_loop(e["pts"]):
                    self.fold(e)
                else:
                    self.loops += 1
                    self.leave(e)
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
                    self.leave(e)
                    for k in (e["a"], e["b"]):
                        ends[k] -= 1
            for id in [k for k, s in self.spots.items() if ends.get(k) == 2 and s["kind"] == "cross"]:
                self.join(id)
            for id in [k for k in self.spots if ends.get(k, 0) > 6]:
                most = 6 if self.spots[id]["kind"] == "cross" else 8
                for e in sorted(self.at(id), key=lambda e: -main(e)["rank"])[most:]:
                    self.edges.remove(e)
                    self.extra += 1
                    self.leave(e)
            if len(self.edges) == n:
                return

    def leave(self, e):
        """Road e is being left out: keep the line of each stretch of it that has a name."""
        at, k = 0.0, length(e["pts"]) / (sum(n for n, _ in e["parts"]) or 1.0)  # (the road may have been moved since its parts were measured)
        for n, w in e["parts"] if k > 0.7 else [(at + length(e["pts"]) / k, main(e))]:  # (a divided road has the parts of both its sides)
            if w["name"] and n * k > 1:
                self.left.append((w["name"], stretch(e["pts"], at, at + n * k)))
            at += n * k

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
            for o in list(self.edges):
                if not (e["one"] and o is not e and self.has(e) and self.has(o) and {o["a"], o["b"]} == {e["a"], e["b"]}):
                    continue
                same = o["a"] == e["a"]  # both the same way
                n = max(13, round(length(e["pts"]) / 60) + 1)
                a, b = evenly(e["pts"], n), evenly(o["pts"], n)[::1 if same else -1]
                if max(map(math.dist, a, b)) >= APART:
                    continue
                if not o["one"]:  # a turning lane, say, beside the road itself
                    self.edges = [x for x in self.edges if x is not e]
                    break
                was = o
                if same:
                    # both sides of a road that's two-way before and after it, but marked as going the same way: a mistake on the map
                    if not all(any(not x["one"] for x in self.at(k)) for k in (e["a"], e["b"])) or main(e)["name"] != main(o)["name"]:
                        continue
                    self.wrong.add(main(e)["name"])
                    o = turned(o)
                long = length(e["pts"])
                e["layers"] = [layer_at(e, (k + 0.5) / (n - 1) * long) for k in range(n - 1)]
                e["pts"] = [((x + u) / 2, (y + w) / 2) for (x, y), (u, w) in zip(a, b)]
                e["one"] = False
                e["parts"] = e["parts"] + o["parts"]
                if long > 2 * STUBBY:  # (shorter ones only go round an island)
                    self.divided.add(main(e)["name"])
                e["signs"] += [(length(o["pts"]) - f, t) for f, t in o["signs"]]
                self.edges = [x for x in self.edges if x is not was]

    def fold(self, e):
        """A one-way loop that goes out and comes back beside itself is a divided road with a dead end."""
        long = length(e["pts"])
        n = 2 * max(6, round(long / 120))
        pts = evenly(e["pts"], n + 1)
        mid = [((x + u) / 2, (y + w) / 2) for (x, y), (u, w) in zip(pts[:n // 2 + 1], pts[:n // 2 - 1:-1])]
        id = f"d{len(self.spots)}"
        self.spots[id] = {"at": mid[-1], "kind": "cross", "tags": {}}
        self.divided.add(main(e)["name"])
        self.edges.append({**e, "b": id, "pts": mid, "layers": [layer_at(e, (k + 0.5) * long / n) for k in range(n // 2)], "one": False,
                           "signs": [(min(f, long - f), t) for f, t in e["signs"]]})

    def has(self, e):
        return any(x is e for x in self.edges)

    def across(self):
        """Where something meets one side of a divided road, have it meet the other side too."""
        same = {}  # spots that are to be one -> [spots]
        for e in [e for e in self.edges if e["one"] and main(e)["kind"] != "motorway"]:  # (the sides of a highway stay apart)
            for k in "ab":
                s = self.spots[e[k]]
                if s["kind"] == "round":
                    continue
                best = None
                for o in self.edges:
                    if o["one"] and o is not e and e[k] not in (o["a"], o["b"]) and main(o)["name"] == main(e)["name"]:
                        off, far = nearest(s["at"], o["pts"])
                        if off < APART and (not best or off < best[0]):
                            long = length(e["pts"])
                            one, two = bearing(e["pts"], 0.0 if k == "a" else long), bearing(o["pts"], far)
                            if one[0] * two[0] + one[1] * two[1] < -0.7:
                                best = off, far, o
                if not best:
                    continue
                _, far, o = best
                long = length(o["pts"])
                end = "a" if far < long / 2 else "b"
                if min(far, long - far) < 80 or s["kind"] == "cut":
                    if self.spots[o[end]]["kind"] == s["kind"] and math.dist(s["at"], self.spots[o[end]]["at"]) < 1.5 * APART:
                        same.setdefault(e[k], []).append(o[end])
                    continue
                id = f"m{len(self.spots)}"
                self.spots[id] = {"at": along(o["pts"], far), "kind": "cross", "tags": {}}
                self.edges = [x for x in self.edges if x is not o] + split(o, far, id)
                same.setdefault(e[k], []).append(id)
        for one, others in same.items():
            for two in others:
                self.unite(one, two)
        self.settle()

    def nip(self):
        """Where the two sides of a divided road part right at the edge of the map, beside an intersection, they part at the intersection."""
        for e in list(self.edges):
            for k, o in ("ab", "ba"):
                if self.spots[self.root(e[k])]["kind"] == "cut" and self.spots[self.root(e[o])]["kind"] == "cross" and length(e["pts"]) < MERGE \
                        and len(self.at(e[k])) > 1:
                    self.unite(e[o], e[k])
        self.settle()

    def gather(self):
        """Make one intersection of those that are too close together to be more."""
        for e in sorted(self.edges, key=lambda e: length(e["pts"])):
            if length(e["pts"]) < MERGE and self.spots[self.root(e["a"])]["kind"] == self.spots[self.root(e["b"])]["kind"] == "cross":
                self.unite(e["a"], e["b"])
        self.settle()

    def root(self, id):
        while "in" in self.spots[id]:
            id = self.spots[id]["in"]
        return id

    def unite(self, one, two):
        one, two = self.root(one), self.root(two)
        if one == two:
            return
        s, o = self.spots[one], self.spots[two]
        all_ = s.get("all", [s["at"]]) + o.get("all", [o["at"]])
        if max(math.dist(p, q) for p in all_ for q in all_) > (WIDE if s["kind"] == "cross" else 1.5 * APART):
            return
        s["all"], o["in"] = all_, one
        s["tags"] = min((s["tags"], o["tags"]), key=lambda t: ("lights", "stop", None).index(sign(t)))

    def settle(self):
        """Move the roads of the spots that have been made one to its middle, and take out what's now inside it."""
        for s in self.spots.values():
            if "all" in s and "in" not in s:
                s["at"] = tuple((min(c) + max(c)) / 2 for c in zip(*s["all"]))
        keep = []
        for e in self.edges:
            ends = [self.root(e[k]) for k in "ab"]
            if ends[0] == ends[1] != e["a"] or ends[0] == ends[1] != e["b"]:
                if length(e["pts"]) < 2 * STUBBY:
                    if any(t == "lights" for _, t in e["signs"]):
                        self.spots[ends[0]]["tags"] = {"highway": "traffic_signals"}
                    continue
            for k, id in zip("ab", ends):
                s = self.spots[id]
                if s["at"] != e["pts"][0 if k == "a" else -1]:
                    e = shifted(e, k, s["at"], max((math.dist(s["at"], q) for q in s.get("all", ())), default=0.0) + 20)
                e = {**e, k: id}
            keep.append(e)
        self.edges = keep

    def make_room(self):
        """Move intersections that are only just too close together, or too close to a bridge, apart."""
        inner = lambda id: self.spots[id]["kind"] != "cut" and len(self.at(id)) > 1
        was = {id: s["at"] for id, s in self.spots.items()}
        over = [(id, at, need) for id, at, need in self.beside_bridges() if inner(id)]
        for _ in range(60):
            done = True
            for e in self.edges:
                p, q = (self.spots[e[k]]["at"] for k in "ab")
                gap = math.dist(p, q)
                if e["a"] != e["b"] and inner(e["a"]) and inner(e["b"]) and 1 < gap < ROOM - 1 and length(e["pts"]) < ROOM + 40:
                    done = False
                    by = (ROOM - gap) / 2 / gap
                    for k, s in (("a", -by), ("b", by)):
                        x, y = self.spots[e[k]]["at"]
                        self.spots[e[k]]["at"] = x + (q[0] - p[0]) * s, y + (q[1] - p[1]) * s
            for id, at, need in over:
                x, y = self.spots[id]["at"]
                gap = math.dist((x, y), at)
                if 1 < gap < need - 1:
                    done = False
                    self.spots[id]["at"] = at[0] + (x - at[0]) * need / gap, at[1] + (y - at[1]) * need / gap
            if done:
                break
        for i, e in enumerate(self.edges):
            for k, o in ("ab", "ba"):  # a road that soon leaves the map goes along with its intersection
                if self.spots[e[k]]["kind"] == "cut" and length(e["pts"]) < LEAD_IN and len(self.at(e[k])) == 1:
                    dx, dy = (c - d for c, d in zip(self.spots[e[o]]["at"], was[e[o]]))
                    e = {**e, "pts": [(x + dx, y + dy) for x, y in e["pts"]]}
                    self.spots[e[k]]["at"] = e["pts"][0 if k == "a" else -1]
            for k in "ab":
                at = self.spots[e[k]]["at"]
                if at != e["pts"][0 if k == "a" else -1]:
                    e = shifted(e, k, at, math.dist(at, e["pts"][0 if k == "a" else -1]) + 20)
            self.edges[i] = e

    def beside_bridges(self):
        """Where one road crosses another near an intersection of either: [(the intersection, where they cross, how far apart those must be)]."""
        out = []
        wide = lambda e: D.half(road(e)) / D.FT
        for i, e in enumerate(self.edges):
            for o in self.edges[i + 1:]:
                if {e["a"], e["b"]} & {o["a"], o["b"]}:
                    continue
                for at, f, g, u, v in D.crossings(e["pts"], o["pts"]):
                    sin, cos = abs(u[0] * v[1] - u[1] * v[0]), abs(u[0] * v[0] + u[1] * v[1])
                    if sin < D.SLANT:
                        continue
                    top, low = (e, o) if layer_at(e, f) > layer_at(o, g) else (o, e)
                    reach = (wide(low) + wide(top) * cos) / sin + 4 / D.FT
                    for id in {e["a"], e["b"], o["a"], o["b"]}:
                        if self.spots[id]["kind"] == "cross" and math.dist(self.spots[id]["at"], at) > ROOM / 4:
                            size = max(12.0, *(D.LANE * main(x)["lanes"] + 8 for x in self.at(id))) / D.FT
                            out.append((id, at, reach + size + 10))
        return out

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
        """Lengthen the roads that leave the map right after an intersection, so there's room for a line of traffic. Leave out those there's no
        room for. -> were there any?"""
        gone = []
        for e in self.edges:
            for end, i, j in (("a", 0, 1), ("b", -1, -2)):
                inner, long = e["b" if end == "a" else "a"], length(e["pts"])
                more = LEAD_IN - long
                if self.spots[e[end]]["kind"] != "cut" or self.spots[inner]["kind"] == "cut" or more <= 0:
                    continue
                (x, y), (u, w) = e["pts"][i], e["pts"][j]
                far = math.dist((x, y), (u, w)) or 1.0
                rest = [o["pts"] for o in self.edges if inner not in (o["a"], o["b"]) and not any(o is x for x in gone)]
                beside = [o["pts"] for o in self.edges if inner in (o["a"], o["b"]) and o is not e and not any(o is x for x in gone)]
                # as far as it can go without running into another road; or even back a little, if they'd meet just off the map; or else turned a bit
                ways = [(step, 0) for step in (more, more * 0.75, more * 0.5, more * 0.25, 0.0, -50.0, -100.0)]
                if long + more * 0.25 < LEAST_IN + 50:
                    ways[3:] = [(step, turn) for turn in (15, -15, 30, -30, 45, -45) for step in (more, more * 0.75, more * 0.5)] + ways[3:]
                for step, turn in ways:
                    if step < 0 and far + step < 50 or long + step < LEAST_IN:
                        continue
                    c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
                    dx, dy = (x - u) / far * (far + step), (y - w) / far * (far + step)
                    new = u + dx * c - dy * s, w + dx * s + dy * c
                    line = [new, (u, w)]
                    if not any(D.crossings(line, o) or D.beside(line, o, 80) for o in rest) and not (turn and any(D.from_line(new, o) < 150 for o in beside)):
                        e["pts"][i] = self.spots[e[end]]["at"] = new
                        if end == "a":
                            e["signs"] = [(f + step, t) for f, t in e["signs"]]
                        break
                else:
                    if long < LEAST_IN:
                        gone.append(e)
                        self.leave(e)
        self.edges = [e for e in self.edges if not any(e is x for x in gone)]
        self.scraps += len(gone)
        return bool(gone)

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
        rounded = []
        for _ in range(12):
            out = out[:1] + [tuple((a + 2 * b + c) / 4 for a, b, c in zip(*q)) for q in zip(out, out[1:], out[2:])] + out[-1:]
            rounded.append(out)
        need, best = D.LANE * main(e)["lanes"] + TURN, None
        for spare in (0, 40, 80, 120, 160):  # if it's still too tight for a road this wide: more rounding, then more room to turn at its ends
            for out in rounded[1:]:
                bent = [k for k in range(1, n) if D.from_line(out[k], [out[max(0, k - 2)], out[min(n, k + 2)]]) > 0.5]
                near = {j for k in bent for j in (k - 1, k, k + 1) if 0 < j < n}
                via = [[round(c, 1) for c in out[k]] for k in sorted(near)
                       if clear[0] + spare * bool(clear[0]) < total * k / n < total - clear[1] - spare * bool(clear[1])]
                room = D.tightest(D.winding(*ports[0], *ports[1], via)) * D.FT
                if room > need:
                    return via
                if spare == 0 or room > best[0] * 1.1:
                    best = room, via
        return best[1]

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


def listed(names):
    names = sorted(n for n in names if n) or ["a road with no name"]
    return ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")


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


def road(e):
    """As much of road e's settings as its width depends on."""
    w = main(e)
    return {"lanes": w["lanes"], "oneway": e["one"], "kind": "street"}


def turned(e):
    long = length(e["pts"])
    return {**e, "a": e["b"], "b": e["a"], "pts": e["pts"][::-1], "layers": e["layers"][::-1], "parts": e["parts"][::-1],
            "signs": [(long - f, t) for f, t in e["signs"]]}


# ------------------------------------------------------------ shapes
def thin_loop(pts):
    """Does this loop only go out and back alongside itself?"""
    a = evenly(pts, 41)
    return length(pts) > 2 * STUBBY and max(map(math.dist, a[:21], a[:19:-1])) < APART


def nearest(p, pts):
    """(how far p is from a line of points, how far along it the nearest place is)"""
    best, s = (math.inf, 0.0), 0.0
    for a, b in zip(pts, pts[1:]):
        n = math.dist(a, b)
        t = min(1.0, max(0.0, ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / (n * n))) if n else 0.0
        best = min(best, (math.dist(p, (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)), s + t * n))
        s += n
    return best


def bearing(pts, far):
    """The way a line of points is going round about here."""
    p, q = along(pts, max(0.0, far - 60)), along(pts, min(length(pts), far + 60))
    n = math.dist(p, q) or 1.0
    return (q[0] - p[0]) / n, (q[1] - p[1]) / n


def split(e, far, id):
    """Road e, cut in two at a new spot this far along it."""
    s, k = 0.0, 0
    while k < len(e["pts"]) - 2 and s + math.dist(*e["pts"][k:k + 2]) < far:
        s += math.dist(*e["pts"][k:k + 2])
        k += 1
    at = along(e["pts"], far)
    long, parts, s = length(e["pts"]), ([], []), 0.0
    for n, w in e["parts"]:
        for side, had in zip(parts, (min(s + n, far) - s, s + n - max(s, far))):
            if had > 0:
                side.append((had, w))
        s += n
    last = [e["parts"][-1]]
    return [{**e, "b": id, "pts": e["pts"][:k + 1] + [at], "layers": e["layers"][:k + 1], "parts": parts[0] or last, "signs": [x for x in e["signs"] if x[0] <= far]},
            {**e, "a": id, "pts": [at] + e["pts"][k + 1:], "layers": e["layers"][k:], "parts": parts[1] or last, "signs": [(f - far, t) for f, t in e["signs"] if f > far]}]


def shifted(e, k, at, clear):
    """Road e with this end of it moved, and none of its points within clear of the new end."""
    if k == "b":
        return turned(shifted(turned(e), "a", at, clear))
    pts, was = e["pts"], length(e["pts"])
    i = 1
    while i < len(pts) - 1 and math.dist(pts[i], at) < clear:
        i += 1
    new = [at] + pts[i:]
    by = length(new) - was
    return {**e, "pts": new, "layers": e["layers"][i - 1:], "signs": [(max(0.0, f + by), t) for f, t in e["signs"]]}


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


def stretch(pts, a, b):
    """The part of a line of points from this far along it to that far."""
    out, s = [along(pts, a)], 0.0
    for p, q in zip(pts, pts[1:]):
        s += math.dist(p, q)
        if a < s < b:
            out.append(q)
    return out + [along(pts, b)]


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


def dips(pts, box):
    """clip, for each stretch of a line of points; but where it leaves the map and soon comes back, it's as if it had stayed."""
    out, left = [clip(p, q, box) for p, q in zip(pts, pts[1:])], None  # left: (the stretch in which it left, how far it's been since)
    for k, (p, q) in enumerate(zip(pts, pts[1:])):
        part = out[k]
        if left and part:
            far = left[1] + math.dist(p, part[0][0])
            if far < STUBBY:
                for j in range(left[0], k + 1):
                    out[j] = (out[j][0] if j == left[0] else (pts[j], False)), (part[1] if j == k else (pts[j + 1], False))
            left = None
        elif left:
            left = left[0], left[1] + math.dist(p, q)
        if out[k] and out[k][1][1]:
            left = k, math.dist(out[k][1][0], q)
    return out


def outlines(nodes, ways, box):
    """The parts on the map of roads that are only drawn: [(name, points)]."""
    out = []
    for w in ways:
        pts, run = [nodes[n][:2] for n in w["nodes"]], []
        for part in [*(clip(p, q, box) for p, q in zip(pts, pts[1:])), None]:
            if part and run and run[-1] == part[0][0]:
                run.append(part[1][0])
                continue
            if run:
                out.append((w["name"], run))
            run = [part[0][0], part[1][0]] if part else []
    return out


def tidied(lines):
    """As a design has them: the longest first, if there are too many, and with no more points than they need."""
    out = []
    for name, pts in sorted(lines, key=lambda l: -length(l[1]))[:D.LINES]:
        close = CLOSE / 2
        while len(few := thin(pts, close)) > D.LINE:
            close *= 2
        out.append({"name": name, "pts": [[round(c, 1) for c in q] for q in few]})
    return out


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
