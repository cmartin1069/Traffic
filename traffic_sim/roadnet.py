"""Road network model, loaded from CityFlow-format roadnet JSON."""
import math

from .geometry import Polyline, bezier, offset, trim, widened

TAPER = 20.0  # m; how gradually a road widens for a left-turn lane
UTURN_SPEED = 4.5  # m/s (10 mph) round a U-turn
BRUSH = 3.0  # m; vehicles whose middles pass closer than this would touch
TURN_SPEED = 8.33  # m/s (~19 mph) cap on turning movements


def turn_lanes(n):
    """Which of n lanes (0 = leftmost) each movement may use at an intersection."""
    if n == 1:
        return {"turn_left": [0], "go_straight": [0], "turn_right": [0]}
    return {"turn_left": [0], "go_straight": list(range(1, n)), "turn_right": [n - 1]}


def into_lanes(n):
    """Which of n lanes each movement may turn into. Left and right turns never share one if n > 1."""
    return {"turn_left": [0], "go_straight": list(range(n)), "turn_right": list(range(1, n)) or [0]}


class Drivable:
    is_link = False

    def __init__(self, id, points, max_speed):
        self.id = id
        self.poly = Polyline(points)
        self.length = self.poly.length
        self.max_speed = max_speed


class Lane(Drivable):
    def __init__(self, road, index, points, width, max_speed):
        super().__init__(f"{road.id}_{index}", points, max_speed)
        self.road, self.index, self.width = road, index, width
        self.links = []  # outgoing LaneLinks
        self.in_links = []  # incoming LaneLinks (merge points)
        self.pocket = 0.0  # length of an added left-turn lane, which only exists for the last part of the block
        self.blocks = []  # closed stretches: (start, end) metres along the lane
        self.moves = None  # movements allowed at the end, if changed by a closure

    @property
    def place(self):
        """Place from the left, not counting an added left-turn lane (which is -1)."""
        return self.index - bool(self.road.lanes[0].pocket)

    def own_blocks(self):
        if self.taper:  # where it's narrowed to less than a car's width, no one can drive
            return [(self.length - self.taper / 2, self.length)]
        return [(0.0, self.length - self.pocket)] if self.pocket else []

    def allows(self, link):
        return not link.extra if self.moves is None else link.road_link.type in self.moves

    def refresh(self):
        """Work out where this lane leads. Call after its links, moves or blocks change."""
        ok = [ll for ll in self.links if self.allows(ll)]
        self.exits = {ll.end.road for ll in ok}
        self.left_only = {ll.road_link.type for ll in ok} == {"turn_left"}


class LaneLink(Drivable):
    """Path through an intersection from one lane to another."""
    is_link = True

    def __init__(self, road_link, start, end, turn_speed=TURN_SPEED):
        h0 = start.poly.at(start.length)[2]
        h1 = end.poly.at(0)[2]
        pts = bezier(start.poly.pts[-1], h0, end.poly.pts[0], h1)
        turn = road_link.type in ("turn_left", "turn_right")
        speed = min(start.max_speed, turn_speed) if turn else min(start.max_speed, end.max_speed)
        super().__init__(f"{start.id}->{end.id}", pts, speed)
        self.road_link, self.start, self.end = road_link, start, end
        self.wait_at = None  # for a left turn: how far in to wait for a gap (worked out by Engine._wait_at)
        self.extra = False  # only for use while another lane is closed (see Engine.set_barriers)


class RoadLink:
    def __init__(self, index, type, start_road, end_road, intersection):
        self.index, self.type = index, type
        self.start_road, self.end_road, self.intersection = start_road, end_road, intersection
        self.lane_links = []
        self.oncoming = []  # for a left turn: the movements coming the other way that it crosses
        self.crossed_by = []  # for those: the left turn
        self.clash = None  # the movements it crosses or joins, where they're listed (a design's); None: go by the roads' directions
        self.brush = []  # of those, left turns from the other side that only pass too close to it
        self.give_way = []  # the movements it yields to, joining the same road (entering a roundabout: those going round)


class Road:
    """One direction of a road, from one intersection to the next. Its kind sets how people drive on it: on a "highway" they
    pass slower vehicles, make room for those merging, and pick their own speed around the limit; on a "ramp" they may pass
    but keep to the ramp's limit; on a "street" they line up in the lane for their next turn."""

    def __init__(self, id, start, end, points):
        self.kind, self.limit = "street", None
        self.tops = None  # {"car": m/s, "truck": m/s}: the speed the usual driver wants to go here; None: whatever its vehicle's is
        self.id, self.start, self.end, self.points = id, start, end, points
        self.lanes, self.length = [], 0.0
        self.open = self.lanes  # lanes open at the far end (see Engine.set_barriers)


class Intersection:
    def __init__(self, d):
        self.id = d["id"]
        self.point = (d["point"]["x"], d["point"]["y"])
        self.width = d.get("width", 0)
        self.virtual = d.get("virtual", False)
        self.hidden = d.get("hidden", False)  # only joins stretches of road, so it isn't drawn or counted as an intersection
        self.vph, self.popular = d.get("vph", 0.0), d.get("popular", 0.0)  # at a map edge in a design (see design.py)
        self.opening = d.get("opening", False)  # a gap in a median, for U-turns
        tl = d.get("trafficLight") or {}
        self.phases = [] if self.virtual else [
            (float(p["time"]), set(p.get("availableRoadLinks", []))) for p in tl.get("lightphases", [])]
        self.roles = [p.get("role") for p in tl.get("lightphases", [])]  # which light each phase is (see generator.grid)
        self.stop = d.get("stop")  # stop signs instead: "all" (all-way), or the axis that stops (0 east-west, 1 north-south)
        self.road_links = []
        self.phase, self.elapsed = 0, 0.0

    def is_green(self, road_link):
        return not self.phases or road_link.index in self.phases[self.phase][1]

    def tick(self, dt):
        if not self.phases:
            return
        self.elapsed += dt
        if self.elapsed >= self.phases[self.phase][0]:
            self.elapsed = 0.0
            self.phase = (self.phase + 1) % len(self.phases)


class RoadNet:
    def __init__(self, data, turn_speed=TURN_SPEED):
        self.turn_speed = turn_speed
        self.intersections = {d["id"]: Intersection(d) for d in data["intersections"]}
        self.roads = {}
        for d in data["roads"]:
            s, e = self.intersections[d["startIntersection"]], self.intersections[d["endIntersection"]]
            pts = [(p["x"], p["y"]) for p in d["points"]]
            road = Road(d["id"], s, e, pts)
            road.axis = int(abs(pts[-1][1] - pts[-2][1]) > abs(pts[-1][0] - pts[-2][0]))  # 0 east-west, 1 north-south, where it ends
            road.axis = d.get("axis", road.axis)  # (at an intersection that isn't square: which of its streets this is)
            road.slows = [tuple(x) for x in d.get("slows", [])]  # bends to slow for: (from, to, metres along the road's line; m/s)
            road.bend = d.get("bendSpeed", math.inf)  # m/s; the most its tightest bend allows
            road.kind = d.get("kind", "street")  # how people drive on it: "highway", "ramp" or "street" (see Road)
            road.limit = d.get("speedLimit")  # m/s; its own speed limit (None: the one for the whole layout)
            road.keep = d.get("keepLanes", False)  # no changing lanes on it (round a roundabout)
            road.seamless = d.get("seamless", False)  # lane changes allowed right up to its end (it just runs on)
            acc = road.median = d.get("median", 0.0)  # m; half a median down the middle of the street
            wide = d.get("widen")  # [metres at the start, metres at the end] widened for left-turn lanes
            for i, ld in enumerate(d["lanes"]):
                w = ld.get("width", 4.0)
                if ld.get("pocket"):  # an added left-turn lane runs down the middle of the widened road, or is cut into the median
                    lane_pts = trim(offset(pts, acc - w / 2) if acc else pts, s.width, e.width)
                else:
                    lane_pts = trim(offset(pts, acc + w / 2), s.width, e.width)
                    road.length = road.length or Polyline(lane_pts).length
                    if wide:
                        lane_pts = widened(trim(pts, s.width, e.width), acc + w / 2, *wide, TAPER, w / 2)
                    acc += w
                lane = Lane(road, i, lane_pts, w, ld.get("maxSpeed", 16.67))
                along = Polyline(pts).length - s.width - e.width if road.slows else 1.0
                f = lane.length / max(along, 1.0)
                lane.slows = [(max(0.0, (a - s.width) * f), (b - s.width) * f, top) for a, b, top in road.slows if b > s.width and (a - s.width) * f < lane.length]
                lane.pocket = ld.get("pocket", 0.0)
                lane.taper = ld.get("taper", 0.0)  # a merge lane narrowing to nothing over this far at its end
                lane.blocks = lane.own_blocks()
                road.lanes.append(lane)
            self.roads[road.id] = road

        # added left-turn lanes go last, so adding one doesn't renumber the others
        self.lanes = sorted((l for r in self.roads.values() for l in r.lanes), key=lambda l: l.pocket > 0)
        self.links = []
        self.next_roads = {rid: {} for rid in self.roads}  # road id -> {next road id: RoadLink}
        for d in data["intersections"]:
            inter = self.intersections[d["id"]]
            for k, rd in enumerate(d.get("roadLinks", [])):
                rl = RoadLink(k, rd["type"], self.roads[rd["startRoad"]], self.roads[rd["endRoad"]], inter)
                rl.yields = rd.get("yield", False)
                for ld in rd.get("laneLinks", []):
                    ll = LaneLink(rl, rl.start_road.lanes[ld["startLaneIndex"]], rl.end_road.lanes[ld["endLaneIndex"]], turn_speed)
                    if rd.get("uturn"):
                        ll.max_speed = min(ll.max_speed, UTURN_SPEED)
                    ll.start.links.append(ll)
                    ll.end.in_links.append(ll)
                    rl.lane_links.append(ll)
                    self.links.append(ll)
                inter.road_links.append(rl)
                self.next_roads[rl.start_road.id][rl.end_road.id] = rl
            for rl in inter.road_links:
                if rl.yields:
                    rl.give_way = [o for o in inter.road_links if o is not rl and o.end_road is rl.end_road]
                if rl.type == "turn_left":  # whoever turns right into the same road comes from straight across
                    other = [o.start_road for o in inter.road_links if o.type == "turn_right" and o.end_road is rl.end_road]
                    rl.oncoming = [o for o in inter.road_links if o.start_road in other and o.type != "turn_left"]
                    for o in rl.oncoming:
                        o.crossed_by.append(rl)
            for rl, rd in zip(inter.road_links, d.get("roadLinks", [])):
                if "clash" in rd:
                    rl.clash = [inter.road_links[k] for k in rd["clash"]]
                    rl.crossed_by = [o for o, od in zip(inter.road_links, d["roadLinks"]) if rl.index in od["oncoming"]]
                    rl.oncoming = [inter.road_links[k] for k in rd["oncoming"]]
            lefts = [rl for rl in inter.road_links if rl.clash is not None and rl.type == "turn_left"]
            for a in lefts:  # where roads meet at a slant, left turns from opposite sides may come too close to pass each other
                a.brush = [b for b in lefts if b.start_road is not a.start_road and b not in a.clash and any(
                    math.dist(p, q) < BRUSH for l in a.lane_links for m in b.lane_links for p in l.poly.pts for q in m.poly.pts)]
            for a in lefts:
                a.clash += a.brush
        for lane in self.lanes:
            lane.refresh()
