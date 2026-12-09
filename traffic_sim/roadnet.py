"""Road network model, loaded from CityFlow-format roadnet JSON."""
from .geometry import Polyline, bezier, offset, trim

TURN_SPEED = 8.33  # m/s (~19 mph) cap on turning movements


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
        self.closed = False

    def leads_to(self, road):
        return any(ll.end.road is road and ll.usable for ll in self.links)


class LaneLink(Drivable):
    """Path through an intersection from one lane to another."""
    is_link = True

    def __init__(self, road_link, start, end, turn_speed=TURN_SPEED):
        h0 = start.poly.at(start.length)[2]
        h1 = end.poly.at(0)[2]
        pts = bezier(start.poly.pts[-1], h0, end.poly.pts[0], h1)
        speed = start.max_speed if road_link.type == "go_straight" else min(start.max_speed, turn_speed)
        super().__init__(f"{start.id}->{end.id}", pts, speed)
        self.road_link, self.start, self.end = road_link, start, end
        self.covers = ()  # closed lanes this link stands in for (see Engine.close_lanes)

    @property
    def usable(self):
        return all(lane.closed for lane in self.covers)


class RoadLink:
    def __init__(self, index, type, start_road, end_road, intersection):
        self.index, self.type = index, type
        self.start_road, self.end_road, self.intersection = start_road, end_road, intersection
        self.lane_links = []


class Road:
    def __init__(self, id, start, end, points):
        self.id, self.start, self.end, self.points = id, start, end, points
        self.lanes = []


class Intersection:
    def __init__(self, d):
        self.id = d["id"]
        self.point = (d["point"]["x"], d["point"]["y"])
        self.width = d.get("width", 0)
        self.virtual = d.get("virtual", False)
        tl = d.get("trafficLight") or {}
        self.phases = [] if self.virtual else [
            (float(p["time"]), set(p.get("availableRoadLinks", []))) for p in tl.get("lightphases", [])]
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
            acc = 0.0
            for i, ld in enumerate(d["lanes"]):
                w = ld.get("width", 4.0)
                lane_pts = trim(offset(pts, acc + w / 2), s.width, e.width)
                acc += w
                road.lanes.append(Lane(road, i, lane_pts, w, ld.get("maxSpeed", 16.67)))
            self.roads[road.id] = road

        self.lanes = [l for r in self.roads.values() for l in r.lanes]
        self.links = []
        self.next_roads = {rid: {} for rid in self.roads}  # road id -> {next road id: RoadLink}
        for d in data["intersections"]:
            inter = self.intersections[d["id"]]
            for k, rd in enumerate(d.get("roadLinks", [])):
                rl = RoadLink(k, rd["type"], self.roads[rd["startRoad"]], self.roads[rd["endRoad"]], inter)
                for ld in rd.get("laneLinks", []):
                    ll = LaneLink(rl, rl.start_road.lanes[ld["startLaneIndex"]], rl.end_road.lanes[ld["endLaneIndex"]], turn_speed)
                    ll.start.links.append(ll)
                    ll.end.in_links.append(ll)
                    rl.lane_links.append(ll)
                    self.links.append(ll)
                inter.road_links.append(rl)
                self.next_roads[rl.start_road.id][rl.end_road.id] = rl
