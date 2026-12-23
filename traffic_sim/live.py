"""Live mode: a web page of sliders that change the traffic while it runs.

The page drives the clock: it asks for the next few seconds of traffic and sends the slider
positions along, so closing or pausing the page pauses the simulation.
"""
import copy
import heapq
import json
import math
import random
import threading
import webbrowser
from collections import Counter, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import design as designs
from . import osm
from . import settings as S
from .engine import REACTION, RECENT, SLOWER, STOPPED, Engine, Vehicle
from .generator import grid
from .generator import circle, highway, roundabout
from .roadnet import UTURN_SPEED, RoadNet
from . import editor
from .viewer import CANVAS

# settings section, key, label, min, max, step, unit, group
SLIDERS = [
    ("traffic", "vehicles_per_hour_per_entry", "Vehicles per hour, per entry road", 0, 1200, 10, "", "Traffic"),
    ("traffic", "truck_percent", "Trucks (new arrivals)", 0, 100, 1, "%", "Traffic"),
    ("traffic", "right_lane_straight_percent", "Straight traffic using the right lane (3-4 lanes)", 0, 100, 1, "%", "Traffic"),
    ("signals", "through_green_seconds", "Green light", 10, 90, 1, " sec", "Traffic lights"),
    ("signals", "left_turn_green_seconds", "Left-turn arrow", 5, 40, 1, " sec", "Traffic lights"),
    ("signals", "left_turn_timing", "Left-turn timing", 0, 2, 1, "", "Left-turn timing (restarts the traffic)"),
    ("map", "layout", "Layout", 0, 4, 1, "", "Layout"),  # shown as a menu, not a slider
    ("highway", "vehicles_per_hour", "Vehicles per hour, coming on at each end", 0, 7000, 50, "", "Highway traffic"),
    ("highway", "ramp_vehicles_per_hour", "Vehicles per hour, each on-ramp", 0, 1500, 25, "", "Highway traffic"),
    ("highway", "exit_percent", "Traffic taking each off-ramp", 0, 50, 1, "%", "Highway traffic"),
    ("highway", "speed_limit_mph", "Highway speed limit", 45, 80, 1, " mph", "Highway traffic"),
    ("highway", "ramp_speed_mph", "Ramp speed limit", 20, 60, 1, " mph", "Highway traffic"),
    ("highway", "lanes_per_direction", "Lanes each way", 2, 4, 1, "", "Highway roads (restarts the traffic)"),
    ("highway", "interchanges", "Interchanges", 1, 4, 1, "", "Highway roads (restarts the traffic)"),
    ("highway", "interchange_spacing_feet", "Distance between interchanges", 3000, 10000, 100, " ft", "Highway roads (restarts the traffic)"),
    ("highway", "merge_lane_feet", "Merge lane after each on-ramp", 200, 2000, 50, " ft", "Highway roads (restarts the traffic)"),
    ("roundabout", "vehicles_per_hour_per_entry", "Vehicles per hour, coming in on each road", 0, 1500, 25, "", "Roundabout traffic"),
    ("roundabout", "speed_limit_mph", "Speed limit on the roads in", 20, 55, 1, " mph", "Roundabout traffic"),
    ("roundabout", "legs", "Roads in and out", 3, 6, 1, "", "Roundabout roads (restarts the traffic)"),
    ("roundabout", "lanes", "Lanes on each road in", 1, 3, 1, "", "Roundabout roads (restarts the traffic)"),
    ("roundabout", "ring_lanes", "Lanes around the circle", 1, 2, 1, "", "Roundabout roads (restarts the traffic)"),
    ("roundabout", "diameter_feet", "Circle, across", 100, 300, 5, " ft", "Roundabout roads (restarts the traffic)"),
    ("roundabout", "road_length_feet", "Length of each road in", 300, 3000, 50, " ft", "Roundabout roads (restarts the traffic)"),
    ("circle", "speed_limit_mph", "Speed limit", 20, 70, 1, " mph", "Circle drivers"),
    ("circle", "driver_differences_percent", "How different drivers are", 0, 50, 1, "%", "Circle drivers"),
    ("circle", "pedal_wobble_mph_per_sec", "Unsteady feet on the pedals", 0, 3, 0.1, " mph per sec", "Circle drivers"),
    ("circle", "cars", "Cars", 1, 300, 1, "", "Circle (restarts the traffic)"),
    ("circle", "lanes", "Lanes", 1, 4, 1, "", "Circle (restarts the traffic)"),
    ("circle", "around_feet", "Distance round", 500, 5000, 50, " ft", "Circle (restarts the traffic)"),
    ("map", "yellow_at_stopped", "Yellow from", 1, 100, 1, " stopped", "Intersection colors"),
    ("map", "red_at_stopped", "Red from", 1, 100, 1, " stopped", "Intersection colors"),
    ("roads", "speed_limit_mph", "Speed limit", 20, 60, 1, " mph", "Driving"),
    ("cars", "acceleration_mph_per_sec", "Acceleration", 1, 12, 0.1, " mph per sec", "Cars"),
    ("cars", "following_time_seconds", "Following gap", 0.8, 3, 0.1, " sec", "Cars"),
    ("trucks", "acceleration_mph_per_sec", "Acceleration", 0.5, 6, 0.1, " mph per sec", "Trucks"),
    ("trucks", "following_time_seconds", "Following gap", 1, 4, 0.1, " sec", "Trucks"),
    ("roads", "lanes_per_direction", "Lanes each way, east-west streets", 1, 4, 1, "", "Roads (restarts the traffic)"),
    ("roads", "lanes_north_south", "Lanes each way, north-south streets", 1, 4, 1, "", "Roads (restarts the traffic)"),
    ("roads", "grid_rows", "Grid size", 1, 5, 1, "", "Roads (restarts the traffic)"),
    ("roads", "medians", "Medians", 0, 3, 1, "", "Roads (restarts the traffic)"),
    ("roads", "median_turn_lane_feet", "Turn lane cut into the median", 50, 300, 10, " ft", "Roads (restarts the traffic)"),
    ("roads", "block_length_feet", "Block length", 500, 2000, 50, " ft", "Roads (restarts the traffic)"),
]


def with_sliders(cfg, values):
    """Copy of cfg with slider positions {"section.key": number} applied, held to each slider's range."""
    cfg = copy.deepcopy(cfg)
    for sec, key, _, lo, hi, step, _, _ in SLIDERS:
        val = values.get(f"{sec}.{key}")
        if val is not None:
            val = min(hi, max(lo, float(val)))
            cfg[sec][key] = int(val) if step >= 1 else val
            if key == "grid_rows":
                cfg[sec]["grid_cols"] = cfg[sec][key]
    return cfg

SHORTEST_LIGHT = 5  # s; however far down its dial is turned
STOP_KINDS = {1: "all", 2: 1, 3: 0}  # page's code -> generator.grid's: all-way; two-way, north-south stops; east-west stops
GUESS = 0.2  # how far off a driver's guess can be of the time each stretch of road takes
NO_LEFT = {1: (0,), 2: (1,), 3: (0, 1)}  # page's code -> axes with no left turn: from east-west, north-south, both


class LiveEngine(Engine):
    """Engine whose traffic arrives as it runs and whose settings can change mid-run."""

    def __init__(self, cfg, seed=None, roadnet=None):
        """roadnet: for layout 4, the roads of a design (see design.build)."""
        self.design = roadnet
        sim, rd = cfg["simulation"], cfg["roads"]
        super().__init__(roadnet=self._roads(cfg), interval=sim["time_step_seconds"], seed=sim["random_seed"] if seed is None else seed,
                         turn_speed=rd["turn_speed_mph"] * S.MPH, record=False)
        self.layout = cfg["map"]["layout"]  # 0 grid, 1 highway, 2 roundabout, 3 circle, 4 a design; changing it means new roads, so a new engine
        self.fastest = self.layout == 4  # (on the others, distance and the lines at the lights are enough to go by)
        self.safe_entry = self.layout != 0  # (the grid's tests and timings predate this)
        self.arrivals = random.Random(f"arrivals {self.seed}")  # not the same numbers the routes use
        self.wanted, self.barriers, self.turns = [], [], []
        self.stops, self.bans = {}, {}  # by intersection, numbered as on the map: STOP_KINDS code; NO_LEFT code
        self.dials = {}  # intersection, numbered as on the map -> seconds added to its [E-W green, E-W arrow, N-S green, N-S arrow]
        self._edges()
        self.trips = deque()  # (finish time, type, seconds) for recently finished vehicles
        self.speeds = deque()  # (time, total speed, vehicles, vehicles stopped) each second, for the 5-minute averages
        self.tune(cfg)
        if self.layout == 3:
            self._fill()

    def _roads(self, cfg, turns=(), stops=None, bans=None):
        rd, sg, hw, ra = cfg["roads"], cfg["signals"], cfg["highway"], cfg["roundabout"]
        if cfg["map"]["layout"] == 4:
            return self.design
        if cfg["map"]["layout"] == 3:
            return circle(cfg["circle"]["lanes"], cfg["circle"]["around_feet"] * S.FT, 100.0)  # the limit is set in tune
        if cfg["map"]["layout"] == 2:
            return roundabout(ra["legs"], ra["diameter_feet"] * S.FT, ra["road_length_feet"] * S.FT, ra["speed_limit_mph"] * S.MPH,
                              ra["lanes"], ra["ring_lanes"])
        if cfg["map"]["layout"] == 1:
            return highway(hw["lanes_per_direction"], hw["interchanges"], hw["interchange_spacing_feet"] * S.FT,
                           hw["merge_lane_feet"] * S.FT, hw["speed_limit_mph"] * S.MPH, hw["ramp_speed_mph"] * S.MPH)
        return grid(rd["grid_rows"], rd["grid_cols"], rd["block_length_feet"] * S.FT, (rd["lanes_per_direction"], rd["lanes_north_south"]),
                    rd["speed_limit_mph"] * S.MPH, sg["through_green_seconds"], sg["left_turn_green_seconds"],
                    sg["yellow_seconds"], turns, rd["left_turn_lane_feet"] * S.FT, stops, bans,
                    [(), (0,), (1,), (0, 1)][int(rd["medians"])], rd["median_turn_lane_feet"] * S.FT)

    def _edges(self):
        self.entries = [r for r in self.net.roads.values() if r.start.virtual]
        self.exits = [r for r in self.net.roads.values() if r.end.virtual]
        self.ahead = {}  # on the highway or a design: entry road -> the exits it leads to, nearest first
        for entry in self.entries if self.layout in (1, 4) else ():
            dist, todo = {entry.id: 0.0}, [(0.0, entry.id)]
            while todo:
                d, r = heapq.heappop(todo)
                for nxt in self.net.next_roads[r]:
                    if nxt not in dist:
                        dist[nxt] = d + self.net.roads[r].length
                        heapq.heappush(todo, (dist[nxt], nxt))
            self.ahead[entry.id] = sorted((x for x in self.exits if x.id in dist), key=lambda x: dist[x.id])

    def _exit_for(self, entry):
        """Where a vehicle coming on at entry leaves the map."""
        if self.layout == 4:
            out = [x for x in self.ahead[entry.id] if x.end is not entry.start]
            weights = [x.end.popular for x in out]
            return self.arrivals.choices(out, weights if any(weights) else None)[0]
        if self.layout != 1:
            return self.arrivals.choice([x for x in self.exits if x.end is not entry.start])
        share = self.cfg["highway"]["exit_percent"] / 100
        *ramps, last = self.ahead[entry.id]  # each off-ramp it passes, then the far end of the highway
        return next((x for x in ramps if self.arrivals.random() < share), last)

    def _route_to(self, start, goal):
        """Roads from start to goal; if banned left turns cut goal off, to the reachable exit nearest it."""
        if self.fastest:
            # each driver guesses a little differently, or everyone setting off at about the same time would take the same way
            guess = lambda a, b: self._hop(a, b) * self.arrivals.uniform(1 - GUESS, 1 + GUESS)
            try:
                return [self.net.roads[r] for r in self._shortest(start.id, goal.id, guess)]
            except ValueError:
                pass
        gx, gy = goal.end.point
        for x in [goal, *sorted(self.exits, key=lambda x: (x.end.point[0] - gx) ** 2 + (x.end.point[1] - gy) ** 2)]:
            try:
                return self._resolve([start.id, x.id])
            except ValueError:
                continue
        return [start]  # ponytail: nowhere left to go, so it leaves at the end of this road

    def _way_off(self, road, goal):
        return [r.id for r in self._route_to(road, goal)] if self.layout == 4 else super()._way_off(road, goal)

    def _rate(self, entry):
        """Vehicles per second coming on at entry."""
        if self.layout == 4:
            return entry.start.vph / 3600
        if self.layout != 1:
            return self._section(self.cfg)["vehicles_per_hour_per_entry"] / 3600
        hw = self.cfg["highway"]
        return (hw["ramp_vehicles_per_hour"] if entry.kind == "ramp" else hw["vehicles_per_hour"]) / 3600

    def _limit(self, cfg):
        """The speed limit, m/s."""
        return self._section(cfg, "roads")["speed_limit_mph"] * S.MPH

    def _section(self, cfg, grid="traffic"):
        """The settings for the layout these roads were built as (on the grid: section grid)."""
        return cfg[(grid, "highway", "roundabout", "circle", grid)[self.layout]]

    def widen(self, turns, stops=None, bans=None):
        """Have left-turn lanes at exactly these intersections, stop signs ({intersection: STOP_KINDS code}) and
        left turns banned ({intersection: NO_LEFT code}), all numbered as on the map. True if that's a change.

        Builds the new roads, then moves the running traffic onto them. (A design's are changed in the editor.)"""
        if self.layout == 4:
            return False
        shown = self._shown()
        ok = lambda n: 0 <= n < len(shown)
        turns = sorted({n for n in turns if ok(n)})
        stops = {n: k for n, k in (stops or {}).items() if ok(n) and k in STOP_KINDS}
        bans = {n: k for n, k in (bans or {}).items() if ok(n) and k in NO_LEFT}
        if (turns, stops, bans) == (self.turns, self.stops, self.bans):
            return False
        self.turns, self.stops, self.bans = turns, stops, bans
        old = self.net
        self.net = net = RoadNet(self._roads(self.cfg, {shown[n].id for n in turns}, {shown[n].id: STOP_KINDS[k] for n, k in stops.items()},
                                             {shown[n].id: NO_LEFT[k] for n, k in bans.items()}), self.net.turn_speed)
        self._edges()
        self._hops, self._ways, self._queues = {}, {}, {}  # quickest ways worked out on the old roads
        inters = net.intersections
        for i in old.intersections.values():
            new = inters[i.id]
            new.phase, new.elapsed = (i.phase % len(new.phases) if new.phases else 0), i.elapsed

        def moved(d):  # the same or nearest lane or path on the new roads
            if not d.is_link:
                return min(net.roads[d.road.id].lanes, key=lambda l: abs(l.place - d.place))
            rl = net.next_roads[d.start.road.id].get(d.end.road.id)
            if rl is None:  # that turn's just been banned: finish it in the road it turns into
                return moved(d.end)
            return min(rl.lane_links, key=lambda l: (abs(l.start.place - d.start.place), abs(l.end.place - d.end.place)))

        for v in [*self.vehicles.values(), *(v for q in self.pending.values() for v in q)]:
            v.route = [net.roads[r.id] for r in v.route]
            if v.d and v.d.is_link and not moved(v.d).is_link:
                v.ri += 1  # (in the middle of a turn just banned)
            k = v.ri if v.d else 0
            if any(b.id not in net.next_roads[a.id] for a, b in zip(v.route[k:], v.route[k + 1:])):  # a turn ahead is banned
                s = k + 1 if v.d and moved(v.d).is_link else k  # mid-turn, it's already headed into the next road
                v.route = v.route[:s] + self._route_to(v.route[s], v.route[-1])
                v.side = {}
            waiting = v.out is not None and v.out is v.d  # in the middle, to turn left
            v.plan, v.gave, v.stopped_for, v.out = [], None, None, None
            if v.d:
                d = moved(v.d)
                v.pos = min(v.pos * d.length / v.d.length, d.length - 0.01)
                v.queued = d if v.queued is v.d else None
                v.d = d
                v.plan = [d.end] if d.is_link else self._plan(v)
                v.out = d if waiting and d.is_link else None
        self._out = {v for v in self._out if v.d.is_link}
        self.crossings = deque((t, inters[i.id]) for t, i in self.crossings)
        self.stopped = deque(Counter({inters[i.id]: n for i, n in c.items()}) for c in self.stopped)
        self._giving = {}
        self.on_red.clear()
        self.red_turns.clear()
        self._build_occ()
        for lst in self._occ.values():  # those from a removed lane squeeze in, backing up the ones behind
            for v, ahead in zip(lst[-2::-1], lst[:0:-1]):
                v.pos = max(0.0, min(v.pos, ahead.pos - ahead.length - 1.0))
        wanted, self.wanted = self.wanted, None
        self.place(wanted)
        self.tune(self.cfg)
        return True

    def tune(self, cfg):
        """Apply settings to the running traffic (everything except the road layout)."""
        self.cfg = cfg
        share = cfg["traffic"]["right_lane_straight_percent"] / 100
        if share != self.right_straight:
            self.right_straight = share
            self.right_lane.clear()
        limit, turn = self._limit(cfg), cfg["roads"]["turn_speed_mph"] * S.MPH
        self.params = {kind: S.vehicle_params(cfg[kind + "s"], kind) for kind in ("car", "truck")}
        for road in self.net.roads.values():  # the speed the usual driver wants to go on it
            aim = road.limit or limit
            if road.kind == "street":
                # the top speeds in the settings suit a limit of up to 37 mph: a higher one raises them, or vehicles couldn't use it
                road.tops = {kind: p["maxSpeed"] * max(1.0, aim / (37 * S.MPH)) for kind, p in self.params.items()}
            else:  # cars aim for the limit, trucks for 90% of it, each driver a little faster or slower
                road.tops = {"car": aim * 1.0, "truck": aim * 0.9}
        for lane in self.net.lanes:
            road, own = lane.road, lane.road.limit or limit
            if lane.road.keep:
                continue  # round a roundabout: what the bend allows
            if lane.road.id.startswith("circle"):
                lane.bend = getattr(lane, "bend", lane.max_speed)
                lane.max_speed = min(limit * 1.2, lane.bend)  # as on a highway, but no faster than the bend allows
                continue
            # on a highway drivers pick their own speed around the limit (see above); none go 20% over it
            lane.max_speed = (own * 1.2 if road.kind == "highway" else
                              road.limit or cfg["highway"]["ramp_speed_mph"] * S.MPH if road.kind == "ramp" else own)
            lane.max_speed = min(lane.max_speed, road.bend)
        for ll in self.net.links:
            turns = ll.road_link.type in ("turn_left", "turn_right")
            ll.max_speed = min(ll.start.max_speed, turn) if turns else min(ll.start.max_speed, ll.end.max_speed)
            if ll.road_link.give_way:  # into a roundabout: no faster than the traffic going round
                ll.max_speed = min(ll.max_speed, ll.end.max_speed)
            if ll.road_link.intersection.opening and turns:
                ll.max_speed = min(ll.max_speed, UTURN_SPEED)
        sg = cfg["signals"]
        base = [sg["through_green_seconds"], sg["left_turn_green_seconds"]] * 6  # (up to six streets, where they aren't square)
        self.left_timing = sg["left_turn_timing"]
        for n, inter in enumerate(self._shown()):  # numbered as on the map
            if not inter.phases:
                continue
            if not hasattr(inter, "plan"):  # the lights in the order generator.grid made them, each [green, yellow] per axis
                inter.plan = list(zip(inter.roles, (links for _, links in inter.phases)))
                if self.left_timing == 1:  # left arrow first, on each street
                    pairs = [inter.plan[k:k + 2] for k in range(0, len(inter.plan), 2)]
                    order = []
                    for p in pairs:
                        if p[0][0] % 2 and order and order[-1][0][0] == p[0][0] - 1:
                            order.insert(len(order) - 1, p)
                        else:
                            order.append(p)
                    inter.plan = [x for p in order for x in p]
                inter.roles = [role for role, _ in inter.plan]
            lights = [max(SHORTEST_LIGHT, b + extra) for b, extra in zip(base, [*self.dials.get(n, []), *[0] * 12])]
            inter.phases = [(sg["yellow_seconds"] if role is None else lights[role], links) for role, links in inter.plan]
        if self.layout == 3:  # on the circle drivers are only human
            self.wobble, self.sluggish = cfg["circle"]["pedal_wobble_mph_per_sec"] * S.MPH, True
        for v in [*self.vehicles.values(), *(v for q in self.pending.values() for v in q)]:
            self._adjust(v)

    def place(self, wanted):
        """Set barriers from [lane number, metres along it or None for the whole block]. True if they changed."""
        if wanted == self.wanted:
            return False
        self.wanted = wanted
        lanes = self.net.lanes
        number = {lane: i for i, lane in enumerate(lanes)}
        accepted = self.set_barriers([(lanes[i], start) for i, start in wanted
                                      if 0 <= i < len(lanes) and not lanes[i].pocket])
        self.barriers = [[number[lane], start, a, b] for lane, start, a, b in accepted]
        return True

    def _adjust(self, v):
        p = self.params[v.type]
        for k in ("usualPosAcc", "maxPosAcc", "headwayTime"):
            v.p[k] = p[k]
        if getattr(v, "traits", None):  # on the circle: each driver above or below the usual, by up to the share set
            spread = self.cfg["circle"]["driver_differences_percent"] / 100
            f = {k: 1 + spread * u for k, u in v.traits.items()}
            for k in ("usualPosAcc", "maxPosAcc", "usualNegAcc", "headwayTime", "minGap"):
                v.p[k] = p[k] * f[k if k != "maxPosAcc" else "usualPosAcc"]
            v.pace = f["maxSpeed"]
            v.react = REACTION[v.type] * f["react"]
            v.slower = SLOWER * max(0.2, 1 + 1.6 * spread * v.traits["slower"])
        self._suit_speed(v, v.route[v.ri])

    def _fill(self):
        """Spread the circle's cars evenly round its lanes, standing still: as many as fit."""
        rng, lanes = self.arrivals, len(self.net.roads["circle0"].lanes)
        roads = [self.net.roads[f"circle{i}"] for i in range(4)]
        for k in range(lanes):
            pieces = [(r.lanes[k], r.lanes[k].links[0].length) for r in roads]
            around = sum(l.length + j for l, j in pieces)
            cars = self.cfg["circle"]["cars"]
            n = min(cars // lanes + (k < cars % lanes), int(around // 8))  # 8 m each at the most: a car and the gap behind it
            for j in range(n):
                s, q = j * around / n + 5.0, 0  # (front bumpers; the first car's back at the start)
                while s >= pieces[q][0].length + pieces[q][1] and q < 3:
                    s -= pieces[q][0].length + pieces[q][1]
                    q += 1
                lane = pieces[q][0]
                v = Vehicle(f"live_{self._num}", self._num, self.params["car"], [roads[(q + m) % 4] for m in range(8)], self.time)
                v.traits = {k: rng.uniform(-1, 1) for k in ("usualPosAcc", "usualNegAcc", "headwayTime", "minGap", "maxSpeed",
                                                            "react", "slower")}
                self._adjust(v)
                self._num += 1
                v.d, v.pos, v.speed = lane, min(s, lane.length), 0.0
                v.plan = self._plan(v)
                self.vehicles[v.id] = v
        self._build_occ()

    def _round_again(self):
        """Keep the circle's cars going round: their routes never run out."""
        for v in self.vehicles.values():
            if v.ri >= 4:
                v.route, v.ri = v.route[v.ri:] + v.route[v.ri - 4:v.ri], 0

    def next_step(self):
        tr = self.cfg["traffic"]
        spread = tr["driver_speed_variation_percent"] / 100
        rng = self.arrivals
        for entry in self.entries:
            rate = self._rate(entry)
            t = rng.expovariate(rate) if rate > 0 else math.inf
            while t < self.interval:
                kind = "truck" if rng.random() * 100 < tr["truck_percent"] else "car"
                exit_ = self._exit_for(entry)
                v = Vehicle(f"live_{self._num}", self._num, self.params[kind], self._route_to(entry, exit_), self.time)
                v.pace = rng.uniform(1 - spread, 1 + spread)
                self._adjust(v)
                self._num += 1
                self.pending[entry.id].append(v)
                t += rng.expovariate(rate)
        if self.layout == 3:
            self._round_again()
        super().next_step()
        speeds = [v.speed for v in self.vehicles.values()]
        self.speeds.append((self.time, sum(speeds), len(speeds), sum(s < STOPPED for s in speeds)))
        while self.speeds[0][0] <= self.time - RECENT:
            self.speeds.popleft()

    def _finish(self, v):
        super()._finish(v)
        self.trips.append((self.time, v.type, self.time + self.interval - v.created))

    def frame(self):
        while self.trips and self.trips[0][0] < self.time - RECENT:
            self.trips.popleft()
        avg = []
        for kind in ("car", "truck"):
            secs = [s for _, k, s in self.trips if k == kind]
            avg.append(round(sum(secs) / len(secs)) if secs and self.time >= RECENT else None)  # early on, only quick trips have finished
        queued = sum(len(q) for q in self.pending.values())
        seen = self.time >= RECENT and sum(s[2] for s in self.speeds)  # every vehicle, every second, stopped ones as 0; none until 5 minutes in
        speed = round(sum(s[1] for s in self.speeds) / seen, 2) if seen else None
        stopped = round(100 * sum(s[3] for s in self.speeds) / seen) if seen else None
        demand = len(self.vehicles) if self.layout == 3 else sum(r.start.vph for r in self.entries) if self.layout == 4 else self.cfg["highway"]["vehicles_per_hour"] if self.layout == 1 else \
            self._section(self.cfg)["vehicles_per_hour_per_entry"]
        return super().frame() + [[queued, *avg, speed, demand, stopped]]


class Simulation:
    """The one running simulation behind the page."""

    def __init__(self, cfg):
        self.base, self.eng, self.sid = cfg, None, 0
        self.lock = threading.Lock()

    def start(self, req):
        cfg, roads = with_sliders(self.base, req.get("values", {})), None
        if cfg["map"]["layout"] == 4:
            roads, problems, notes = designs.build(req.get("design") or designs.clean({}), cfg["signals"]["yellow_seconds"])
            if not roads:
                return {"problems": problems, "notes": notes}
        with self.lock:
            # new traffic every start, so Restart does not replay the same vehicles
            self.eng = LiveEngine(cfg, random.randrange(2**32), roads)
            self.eng.dials = req.get("dials", {})
            self.eng.tune(self.eng.cfg)
            self.eng.widen(req.get("turns", []), req.get("stops"), req.get("bans"))
            self.eng.place(req.get("barriers", []))
            self.sid += 1
            return {"sid": self.sid, **self._map()}

    def _map(self):
        """The roads to draw, and the first two frames of traffic on them."""
        net = self.eng.replay_data()
        roads = {}  # for each lane: which road it's on, its place from the left (-1: added left-turn lane), lanes on that road
        net["barriers"], net["turns"], net["layout"] = self.eng.barriers, self.eng.turns, self.eng.layout
        net["stops"], net["bans"] = self.eng.stops, self.eng.bans
        if self.eng.layout == 4:
            kinds = {v: k for k, v in STOP_KINDS.items()}
            shown = self.eng._shown()
            net["stops"] = {n: kinds[i.stop] for n, i in enumerate(shown) if i.stop is not None}
            net["streets"] = []  # which way each street runs through each intersection, degrees counterclockwise from east (0-180)
            net["signs"], net["corners"] = [], []  # where stop signs stand; the outlines of intersections that aren't square
            for i in shown:
                ins = {l.start_road for l in i.road_links}
                runs = {road.axis: math.degrees(road.lanes[0].poly.at(1e9)[2]) % 180 for road in sorted(ins, key=lambda r: r.id)}
                net["streets"].append([round(runs.get(g, 0)) % 180 for g in range(6)])
                for road in ins:
                    if i.stop == "all" or i.stop == road.axis:
                        x, y, a = road.lanes[-1].poly.at(road.lanes[-1].length)
                        net["signs"].append([round(x + 3 * math.sin(a), 1), round(y - 3 * math.cos(a), 1)])
                edges = [(lane.poly.at(s), side * lane.width / 2) for road, s in [*((r, 1e9) for r in ins), *((r, 0) for r in {l.end_road for l in i.road_links})]
                         for lane in road.lanes for side in (-1, 1)]
                net["corners"].append(None if self.eng.design["square"][i.id] else
                                      [[round(c, 2) for c in q] for q in designs.hull([(x + d * math.sin(a), y - d * math.cos(a)) for (x, y, a), d in edges])])
            net["bridges"] = self.eng.design["bridges"]
        net["lane_road"] = [[roads.setdefault(l.road.id, len(roads)), l.place, sum(not x.pocket for x in l.road.lanes)]
                            for l in self.eng.net.lanes]
        frames = [self.eng.frame()]
        self.eng.next_step()
        return {"net": net, "frames": frames + [self.eng.frame()]}

    def step(self, req):
        with self.lock:
            if req.get("sid") != self.sid:
                return {"stale": True}
            cfg = with_sliders(self.base, req.get("values", {}))
            if cfg != self.eng.cfg or req.get("dials", {}) != self.eng.dials:
                self.eng.dials = req.get("dials", {})
                self.eng.tune(cfg)
            widened = self.eng.widen(req.get("turns", []), req.get("stops"), req.get("bans"))
            out = {"barriers": self.eng.barriers, "signals": self.eng.signals()} if self.eng.place(req.get("barriers", [])) else {}
            if widened:
                out.update(self._map())
            frames = out.pop("frames", [])
            for _ in range(min(60, max(0, req.get("n", 1)))):
                self.eng.next_step()
                frames.append(self.eng.frame())
            if not frames:  # paused: what the lights as now set mean for the lines as they stand
                out["lines"] = self.eng.lines()
            return {**out, "frames": frames}


def check(req):
    """What's wrong with the design on the page, if anything."""
    _, problems, notes = designs.build(req["design"])
    return {"problems": problems, "notes": notes}


def save(req):
    ok = designs.save(req["design"])
    return {"ok": ok, "name": (designs.filename(req["design"]["name"]) or "")[:-5], "designs": designs.saved()}


def bring_in(req):
    """A design made from the map file the page sent."""
    try:
        d, say = osm.read(req["map"], req["bigger"])
    except osm.MapError as e:
        return {"error": str(e)}
    return {"design": d, "say": say}


def make_server(cfg, port):
    sim = Simulation(cfg)
    sliders = [{"id": f"{sec}.{key}", "label": label, "min": lo, "max": hi, "step": step, "unit": unit,
                "group": group, "value": cfg[sec][key]} for sec, key, label, lo, hi, step, unit, group in SLIDERS]
    page = PAGE.replace("__CANVAS__", CANVAS).replace("__SLIDERS__", json.dumps(sliders)).replace("__SHORTEST__", str(SHORTEST_LIGHT))
    page = page.replace("__EDSTYLE__", editor.STYLE).replace("__EDPANEL__", editor.PANEL).replace("__EDITOR__", editor.SCRIPT).encode()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def reply(self, body, code=200, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if code >= 400:
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            """Only answer pages served from here, not other websites open in the same browser."""
            ok = self.headers.get("Host") in (f"localhost:{self.server.server_port}", f"127.0.0.1:{self.server.server_port}")
            if not ok:
                self.reply(b"{}", 403)
            return ok

        def do_GET(self):
            if self.local():
                self.reply(page, ctype="text/html") if self.path == "/" else self.reply(b"{}", 404)

        def do_POST(self):
            if not self.local():
                return
            action = {"/start": sim.start, "/step": sim.step, "/check": check, "/save": save, "/import": bring_in,
                      "/designs": lambda req: {"designs": designs.saved()}}.get(self.path)
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not action or size > {"/step": 10_000, "/import": 2 * osm.BIG}.get(self.path, 1_000_000) or self.headers.get("Content-Type") != "application/json":
                    return self.reply(b"{}", 400)
                req = json.loads(self.rfile.read(size))
                design = designs.clean(req["design"]) if req.get("design") is not None or self.path in ("/check", "/save") else None
                values = req.get("values", {})
                values = {k: float(v) for k, v in values.items()}
                req = {"design": design, "map": str(req.get("map", "")), "bigger": bool(req.get("bigger")), "sid": req.get("sid"), "turns": [int(n) for n in req.get("turns", [])], "n": int(req.get("n", 1)), "values": values,
                       "stops": {int(n): int(k) for n, k in req.get("stops", {}).items()},
                       "bans": {int(n): int(k) for n, k in req.get("bans", {}).items()},
                       "dials": {int(n): [float(x) for x in d] for n, d in req.get("dials", {}).items()},
                       "barriers": [(int(i), start if start is None else float(start)) for i, start in req.get("barriers", [])]}
                if not (all(start is None or math.isfinite(start) for _, start in req["barriers"])
                        and all(len(d) in range(4, 13) and all(abs(x) <= 100 for x in d) for d in req["dials"].values())):
                    return self.reply(b"{}", 400)
            except (ValueError, TypeError, AttributeError, OverflowError, LookupError):
                return self.reply(b"{}", 400)
            self.reply(json.dumps(action(req), separators=(",", ":")).encode())

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False  # on Windows, reuse would let two copies share one port
        daemon_threads = True

        def handle_error(self, request, client_address):
            import sys
            if not isinstance(sys.exc_info()[1], ConnectionError):  # browser closed the page: fine
                super().handle_error(request, client_address)

    return Server(("127.0.0.1", port), Handler)


def serve(cfg, port=8765, browser=True):
    try:
        server = make_server(cfg, port)
    except OSError:
        server = make_server(cfg, 0)  # port taken: use any free one
    url = f"http://localhost:{server.server_port}/"
    print(f"Live traffic is running at {url}\nKeep this window open. To stop, press Ctrl+C or close it.", flush=True)
    if browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Live Traffic</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:dark}*{box-sizing:border-box}[hidden]{display:none!important}
body{margin:0;background:#14171c;color:#e4e6ea;font:13px/1.45 system-ui,-apple-system,sans-serif;overflow:hidden}
#ui{position:absolute;inset:0 auto 0 0;width:290px;overflow-y:auto;background:#1a1e25;border-right:1px solid #2b3039;padding:14px 16px}
canvas{position:absolute;left:290px;top:0;width:calc(100vw - 290px);height:100vh;cursor:grab}
@media(max-width:640px){#ui{inset:45vh 0 0 0;width:auto;border-right:0;border-top:1px solid #2b3039}canvas{left:0;width:100vw;height:45vh}}
h1{font-size:15px;margin:0 0 10px}h2{font-size:12px;font-weight:600;color:#8b919c;margin:16px 0 4px}
.row{display:flex;align-items:center;gap:8px;margin:6px 0;flex-wrap:wrap}
button,select{background:#262b34;color:#e4e6ea;border:1px solid #3a404b;border-radius:6px;padding:4px 10px;font:inherit;cursor:pointer}
.s{display:block;margin:7px 0}.s span{display:flex;justify-content:space-between;gap:8px}
output{font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
input[type=range]{width:100%;margin:3px 0 0;accent-color:#4ea1ff}
table{width:100%;border-collapse:collapse;margin-top:8px}td{padding:1px 0}td:last-child{text-align:right;font-variant-numeric:tabular-nums}
.sw{display:inline-block;width:12px;height:8px;border-radius:2px;margin-right:5px;vertical-align:middle}
.muted{color:#8b919c;font-size:12px}
fieldset{border:0;padding:0;margin:8px 0}legend{padding:0;color:#8b919c;font-size:12px}fieldset label{display:block}
#chart{position:static;width:258px;height:120px;margin-top:8px;cursor:default}
#tip{position:absolute;pointer-events:none;background:#262b34;border:1px solid #3a404b;border-radius:6px;padding:3px 8px;white-space:nowrap}
#msg{background:#4a2226;border:1px solid #e5484d;border-radius:6px;padding:8px 10px;margin:8px 0}
__EDSTYLE__</style></head><body>
<canvas id="c"></canvas>
<div id="tip" hidden></div>
<div id="ui">
  <h1>Live traffic</h1>
  <div class="row"><label>Roads <select id="layout"><option value="0">City grid</option><option value="1">Highway with ramps</option><option value="2">Roundabout</option><option value="3">Circle (traffic waves)</option><option value="4">Your own design</option></select></label></div>
  <div id="msg" role="alert" hidden></div>
  __EDPANEL__
  <div id="runui">
  <div class="row"><button id="edit" hidden>Edit the design</button></div>
  <div class="row"><button id="play">Pause</button>
    <label>Speed <select id="spd"><option>1</option><option>2</option><option>5</option><option selected>10</option><option>30</option></select>x</label>
    <button id="again">Restart</button></div>
  <table id="stats"></table>
  <canvas id="chart" width="258" height="120"></canvas>
  <div class="muted"><span style="color:#4ea1ff">━</span> Average speed, last 5 min &nbsp;<span style="color:#ffa53a">━</span> <span id="demandname">Vehicles per hour, per entry road</span></div>
  <div class="row muted"><span><span class="sw" style="background:#4ea1ff"></span>Car</span>
    <span><span class="sw" style="background:#ffa53a"></span>Truck</span>
    <span><span class="sw" style="background:#e5484d"></span>Stopped</span>
    <span><span class="sw" style="background:#ff5fd2"></span>Barrier</span></div>
  <div class="row"><label><input type="checkbox" id="showturns" checked> Show where each vehicle turns next</label>
    <span class="muted"><span style="color:#ffe14d">◀</span> left &nbsp;<span style="color:#fff">▲</span> straight &nbsp;<span style="color:#3dd68c">▶</span> right &nbsp;<span style="color:#c084fc">◆</span> ramp</span></div>
  <fieldset><legend>Click the map to add or remove</legend>
    <label><input type="radio" name="kind" id="short" checked> 50 ft lane obstruction</label>
    <label><input type="radio" name="kind"> Block-long lane closure</label>
    <span id="crossings"><label><input type="radio" name="kind" id="turnlane"> Left-turn lanes at an intersection</label>
    <label><input type="radio" name="kind" id="stopsign"> Stop signs instead of lights (click again for the next kind)</label>
    <label><input type="radio" name="kind" id="noleft"> No left turns at an intersection (click again for the next kind)</label></span></fieldset>
  <button id="open" hidden></button>
  <div class="muted">Drag to pan, scroll to zoom in.<br>Veh/min: all vehicles through that intersection, averaged over the last 5 minutes.<br>Stopped: vehicles standing still there or on the blocks leading to it, averaged over the last minute. <br>Small numbers at the lights: how many vehicles are in line on each lane (each counts until it's past the light), then how many green lights it takes to clear that line. Blue: clears in one green. Red: needs more than one.<br>Dials by each intersection: seconds added to or taken off its lights. ● is the green light, ↰ the left arrow, ↔ east-west, ↕ north-south. Scroll on a dial or drag it up or down.</div>
  <div id="sliders"></div>
  <div class="row"><button id="reset">Reset sliders</button></div>
  </div>
</div>
<script>
__CANVAS__
const SL=__SLIDERS__,$=id=>document.getElementById(id);
let values={},barriers=[],turns=[],stops={},bans={},dials={},sid=null,q=[],f=0,busy=false,playing=true,last=performance.now();
const restarts=s=>s.group.includes('restarts');
const TIMING=['Arrow after green; flashing red during green (stop, then go)','Arrow before green; no lefts during green','Arrow after green; flashing yellow during green (go when clear)'];
const text=(s,v)=>s.id==='roads.medians'?['None','East-west streets','North-south streets','All streets'][v]:s.id==='roads.grid_rows'?`${v} × ${v}`:s.id==='signals.left_turn_timing'?TIMING[v]:v+s.unit;
function say(t){$('msg').textContent=t;$('msg').hidden=!t}
async function post(path,body){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!r.ok)throw Error(r.status);return r.json()}
const lost=()=>say('Lost contact with the simulator. Start it again, then refresh this page.');
let startNo=0;
async function start(){
  const me=++startNo;sid=null;hist=[];
  try{const r=await post('/start',{values,barriers,turns,stops,bans,dials,design:layout()===4?ed.d:undefined});if(me!==startNo)return;
    if(r.problems)return openEditor();  // (the editor says what's wrong)
    setNet(r.net);took(r.net);q=r.frames;f=0;sid=r.sid;say('')}catch(e){lost()}}
const ahead=()=>Math.ceil(spd.value*0.1/D.interval);  // keep little in hand so slider moves show quickly
async function more(){
  if(busy||sid===null)return;busy=true;const mine=sid,roads=D;
  try{const r=await post('/step',{sid:mine,n:ahead(),values,barriers,turns,stops,bans,dials});
    if(mine===sid){if(r.stale){sid=null;say('Live traffic was opened in another window. Press Restart to use this one.')}else if(r.net)newRoads(r);else if(roads===D){q.push(...r.frames);took(r)}}}
  catch(e){if(mine===sid){sid=null;lost()}}finally{busy=false}}
async function recount(){  // while paused, show what changing the lights does to the numbers by each lane
  if(playing||sid===null)return;const mine=sid;
  try{const r=await post('/step',{sid:mine,n:0,values,barriers,turns,stops,bans,dials});
    if(mine===sid&&!playing&&r.lines)for(const A of q.slice(0,2))[A[6],A[7]]=r.lines}catch(e){lost()}}
// --- which roads: the layout menu, and the sliders that go with each layout
const LAYOUT=SL.find(s=>s.id==='map.layout'),layout=()=>+$('layout').value;  // 0 grid, 1 highway, 2 roundabout, 3 circle, 4 a design
const ofDesign=s=>!/^(roads|highway|roundabout|circle)\.|per_entry/.test(s.id);
const only=s=>s.id.startsWith('highway.')?1:s.id.startsWith('roundabout.')?2:s.id.startsWith('circle.')?3:s.id==='traffic.truck_percent'||s.id.startsWith('trucks.')?-2:/^(roads|signals|map)\.|per_entry|right_lane/.test(s.id)?0:-1;  // -1: all
const demand=()=>layout()===4?{label:'Vehicles per hour, all ways in',max:Math.max(100,1.25*ed.d.pieces.reduce((n,p)=>n+(p.vph||0),0))}:SL.find(s=>s.id===['traffic.vehicles_per_hour_per_entry','highway.vehicles_per_hour','roundabout.vehicles_per_hour_per_entry','circle.cars'][layout()]);
function showLayout(){
  const hw=layout();
  for(const s of SL)if(s.el)s.el.hidden=hw===4?!ofDesign(s):only(s)>=0&&only(s)!==hw||only(s)===-2&&hw===3;  // -2: not on the circle (cars only)
  for(const h of $('sliders').querySelectorAll('h2'))h.hidden=SL.every(s=>s.h!==h||s.el.hidden);
  $('crossings').hidden=!!hw;if(hw&&crossMode())$('short').checked=true;
  $('demandname').textContent=demand().label}
$('layout').value=LAYOUT.value;
$('layout').onchange=()=>{values={...values,'map.layout':+$('layout').value};barriers=[];turns=[];stops={};bans={};dials={};showLayout();if(layout()===4)openEditor();else{closeEditor();start()}};
let group='',head=null;
for(const s of SL){
  if(s===LAYOUT)continue;
  if(s.group!==group){group=s.group;head=document.createElement('h2');head.textContent=group;$('sliders').append(head)}
  const l=s.el=document.createElement('label');l.className='s';s.h=head;
  l.innerHTML='<span><span></span><output></output></span><input type="range">';
  l.querySelector('span span').textContent=s.label;
  const i=s.input=l.querySelector('input'),o=s.out=l.querySelector('output');
  i.min=s.min;i.max=s.max;i.step=s.step;i.value=s.value;o.textContent=text(s,s.value);
  i.oninput=()=>{o.textContent=text(s,+i.value);values[s.id]=+i.value;recount()};
  if(restarts(s))i.onchange=()=>{barriers=[];turns=[];stops={};bans={};dials={};start()};  // new roads, so old barriers no longer fit
  $('sliders').append(l)}
showLayout();
$('reset').onclick=()=>{const re=SL.some(s=>restarts(s)&&s.id in values);  // the layout stays as it is
  values='map.layout' in values?{'map.layout':values['map.layout']}:{};dials={};
  for(const s of SL)if(s!==LAYOUT){s.input.value=s.value;s.out.textContent=text(s,s.value)}if(re){barriers=[];turns=[];stops={};bans={};start()}};
$('again').onclick=start;
const spd=$('spd');
($('showturns').onchange=()=>{showTurns=$('showturns').checked})();
// --- click a lane to add or remove a barrier
let hover=null,press=null;
const FT=0.3048;
function took(r){  // the simulator's word on which barriers are in place
  if(!r.barriers)return;
  D.barriers=r.barriers;if(r.signals)D.signals=r.signals;
  const n=r.barriers.length;$('open').hidden=!n;$('open').textContent=`Remove ${n===1?'the barrier':`all ${n} barriers`}`}
function newRoads(r){D=r.net;took(r.net);q=r.frames;f=0;hover=null}  // same traffic on altered roads: keep the view
const crossMode=()=>$('turnlane').checked||$('stopsign').checked||$('noleft').checked;  // clicks pick an intersection
const STOPS=['Traffic lights','All-way stop','Two-way stop: north-south traffic stops','Two-way stop: east-west traffic stops'];
const BANS=['Left turns allowed','No left turns from the east-west street','No left turns from the north-south street','No left turns at all'];
function nextKind(n){  // what clicking intersection n does now
  if($('turnlane').checked)return turns.includes(n)?'Remove left-turn lanes here':'Add left-turn lanes here';
  const [list,now]=$('stopsign').checked?[STOPS,stops[n]||0]:[BANS,bans[n]||0];
  return `Now: ${list[now]}. Click for: ${list[(now+1)%4]}`}
async function widen(n){  // change intersection n: left-turn lanes, stop signs or banned left turns
  if($('turnlane').checked)turns=turns.includes(n)?turns.filter(x=>x!==n):[...turns,n];
  else{const which=$('stopsign').checked?stops:bans,k=((which[n]||0)+1)%4,next={...which};if(k)next[n]=k;else delete next[n];
    if($('stopsign').checked)stops=next;else bans=next}
  const mine=sid;if(mine===null)return;
  try{const r=await post('/step',{sid:mine,n:0,values,barriers,turns,stops,bans,dials});if(mine===sid&&r.net)newRoads(r)}catch(e){lost()}}
function crossingAt(px,py){  // number of the intersection under the mouse, or -1
  return D.intersections.findIndex(p=>Math.max(Math.abs(px-X(p[0])),Math.abs(py-Y(p[1])))<Math.max(16,p[2]*scale+6))}
async function place(wanted){
  barriers=wanted;const mine=sid;if(mine===null)return;
  try{const r=await post('/step',{sid:mine,n:0,values,barriers:wanted,turns,stops,bans,dials});
    if(mine!==sid||r.stale)return;
    if(r.net)newRoads(r);
    took(r);
    if(D.barriers.length<wanted.length&&barriers===wanted){
      barriers=D.barriers.map(b=>[b[0],b[1]]);$('tip').textContent='Not here: vehicles would have no way past';hover=null}}
  catch(e){lost()}}
$('open').onclick=()=>place([]);
function laneAt(px,py){  // nearest lane within 10 pixels: {n: lane number, s: metres along it}, or null
  let best=null,bd=10;
  D.lanes.forEach((l,n)=>{if(D.lane_road[n][1]>=0)for(let i=1,m=0;i+3<l.length;i+=2){
    const x=X(l[i]),y=Y(l[i+1]),dx=X(l[i+2])-x,dy=Y(l[i+3])-y,len=Math.hypot(dx,dy),
      t=Math.max(0,Math.min(1,((px-x)*dx+(py-y)*dy)/(len*len||1))),d=Math.hypot(px-x-t*dx,py-y-t*dy);
    if(d<bd){bd=d;best={n,s:m+t*len/scale}}
    m+=len/scale}});
  return best}
const under=h=>(D.barriers||[]).find(b=>b[0]===h.n&&h.s>b[2]-6/scale-2&&h.s<b[3]+6/scale+2)
  ||!$('short').checked&&(D.barriers||[]).find(b=>b[0]===h.n&&b[1]===null);
function laneName(n){const [,k,of]=D.lane_road[n],l=D.lanes[n],e=l.length,dx=l[e-2]-l[1],dy=l[e-1]-l[2],
  way=Math.abs(dx)>Math.abs(dy)?(dx>0?'eastbound':'westbound'):(dy>0?'northbound':'southbound'),
  which=of===1?'only':of===2?['left','right'][k]:of===3?['left','middle','right'][k]:`number ${k+1} (from left)`;
  return `${way} ${which} lane`}
// --- dials by each intersection: seconds more or less than the sliders for [E-W green, E-W arrow, N-S green, N-S arrow]
const MOST=60,LEAST=__SHORTEST__;
const base=k=>+SL.find(s=>s.id===(k%2?'signals.left_turn_green_seconds':'signals.through_green_seconds')).input.value;
const dial=(n,k)=>(dials[n]||[])[k]||0;
function turnDial({n,k},v){
  const d=Array.from({length:Math.max(4,k+1,(dials[n]||[]).length)},(_,j)=>dial(n,j));d[k]=Math.round(Math.max(LEAST-base(k),Math.min(MOST,v)));
  dials={...dials,[n]:d};if(d.every(x=>!x))delete dials[n];recount()}
function dialSpots(){  // [{n: intersection, k: which dial, x, y: where on the screen}], or none if there's no room to draw them
  const I=D.intersections,far=scale<3.5,out=[];
  if(ed.on||!streets()||!D.lane_road||I.some((a,i)=>I.some((b,j)=>j<i&&Math.hypot(a[0]-b[0],a[1]-b[1])*scale<150)))return out;
  I.forEach((p,n)=>{for(let k=0;k<12;k++)if(D.roles[n].includes(k))  // no such light (no arrow, or a stop sign): no dial
    out.push({n,k,x:X(p[0]+p[2])+30+26*(k%2),y:Y(p[1]-p[2])+(far?54:30)+26*(k>>1)})});
  return out}
const dialAt=(px,py)=>dialSpots().find(d=>Math.hypot(px-d.x,py-d.y)<13);
const runs=d=>D.streets?D.streets[d.n][d.k>>1]:d.k<2?0:90;  // which way the dial's street runs, degrees from east
function dialTip(d){const b=base(d.k),v=dial(d.n,d.k),now=Math.max(LEAST,b+v);
  return `${['East-west','Northeast-southwest','North-south','Northwest-southeast'][Math.round(runs(d)/45)%4]} ${d.k%2?'left arrow':'green light'}: ${now} sec (${v<0?'−':'+'}${Math.abs(v)}). Scroll or drag up/down. Double-click: 0`}
function drawDials(){
  ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineCap='butt';
  for(const d of dialSpots()){
    const v=dial(d.n,d.k),top=-Math.PI/2;
    ctx.beginPath();ctx.arc(d.x,d.y,11,0,7);ctx.fillStyle='#1c2129';ctx.fill();ctx.lineWidth=2;ctx.strokeStyle='#4a515d';ctx.stroke();
    if(v){ctx.beginPath();ctx.arc(d.x,d.y,11,top,top+v/MOST*Math.PI*1.9,v<0);ctx.lineWidth=3;ctx.strokeStyle=v>0?'#3dd68c':'#ffd60a';ctx.stroke()}
    ctx.font='600 10px system-ui,sans-serif';ctx.fillStyle=v?'#fff':'#8b919c';ctx.fillText(v>0?'+'+v:v,d.x,d.y);
    ctx.fillStyle='#a3a9b4';ctx.font='13px system-ui,sans-serif';
    if(!(d.k%2)){ctx.save();ctx.translate(d.x-21,d.y);ctx.rotate(-runs(d)*Math.PI/180);ctx.fillText('↔',0,0);ctx.restore()}
    if(d.k<2){ctx.fillStyle='#3dd68c';ctx.font='11px system-ui,sans-serif';ctx.fillText(d.k?'↰':'●',d.x,d.y-19)}}
  ctx.textBaseline='alphabetic'}
function drawSigns(){  // stop signs at the right-hand corner of each approach that stops; banned left turns in red
  if(!streets())return;const I=D.intersections,r=Math.max(4,1.3*scale);
  ctx.textAlign='center';ctx.textBaseline='middle';
  const at=D.signs?[...D.signs]:[];
  if(!D.signs)for(const [n,k] of Object.entries(D.stops||{})){const p=I[n],w=p[2];
    for(const [dx,dy,axis] of [[1,-1,1],[-1,1,1],[-1,-1,0],[1,1,0]])if(k==1||k==2&&axis==1||k==3&&axis==0)at.push([p[0]+dx*w,p[1]+dy*w])}
  for(const q of at){const x=X(q[0]),y=Y(q[1]);ctx.beginPath();
    for(let i=0;i<8;i++){const a=Math.PI/8+i*Math.PI/4;ctx.lineTo(x+r*Math.cos(a),y+r*Math.sin(a))}
    ctx.closePath();ctx.fillStyle='#e5484d';ctx.fill();ctx.lineWidth=1;ctx.strokeStyle='#fff';ctx.stroke()}
  ctx.font='600 11px system-ui,sans-serif';ctx.fillStyle='#ff6b6b';
  for(const [n,k] of Object.entries(D.bans||{})){const p=I[n];ctx.fillText(['','no left ↔','no left ↕','no left'][k],X(p[0]),Y(p[1])-p[2]*scale-10)}
  ctx.textBaseline='alphabetic'}
let turning=null;
cv.addEventListener('wheel',e=>{const d=D&&dialAt(e.offsetX,e.offsetY);if(!d)return;
  e.preventDefault();e.stopImmediatePropagation();turnDial(d,dial(d.n,d.k)-Math.sign(e.deltaY));point(e)},{capture:true,passive:false});
cv.addEventListener('mousedown',e=>{const d=D&&dialAt(e.offsetX,e.offsetY);if(d){drag=null;turning={d,y:e.clientY,v:dial(d.n,d.k)}}});
addEventListener('mousemove',e=>{if(turning)turnDial(turning.d,turning.v+Math.round((turning.y-e.clientY)/4))},true);
addEventListener('mouseup',()=>turning=null);
cv.addEventListener('dblclick',e=>{const d=D&&dialAt(e.offsetX,e.offsetY);if(d){turnDial(d,0);point(e)}});
function point(e){
  const t=$('tip'),set=s=>{t.textContent=s;t.style.left=Math.min(e.clientX+14,innerWidth-t.offsetWidth-4)+'px';t.style.top=Math.max(4,e.clientY-30)+'px'};
  const d=D&&!drag&&(turning?turning.d:dialAt(e.offsetX,e.offsetY));
  if(d){hover=null;t.hidden=false;cv.style.cursor='ns-resize';set(dialTip(d));return}
  if(D&&crossMode()&&!drag){
    const n=crossingAt(e.offsetX,e.offsetY);hover=n<0?null:{cross:n};t.hidden=!hover;cv.style.cursor=hover?'pointer':'grab';
    if(hover)set(nextKind(n));
    return}
  hover=D&&D.lane_road&&!drag?laneAt(e.offsetX,e.offsetY):null;
  t.hidden=!hover;cv.style.cursor=drag?'grabbing':hover?'pointer':'grab';
  if(!hover)return;
  const old=under(hover);
  set(old?`Remove ${old[1]===null?'closure':'obstruction'}: ${laneName(hover.n)}`:`${$('short').checked?'Add 50 ft obstruction':'Close for the block'}: ${laneName(hover.n)}`)}
cv.addEventListener('mousemove',point);
cv.addEventListener('mouseleave',()=>{hover=null;$('tip').hidden=true});
cv.addEventListener('mousedown',e=>press=[e.clientX,e.clientY]);
cv.addEventListener('click',async e=>{
  if(!D||press&&Math.hypot(e.clientX-press[0],e.clientY-press[1])>4||dialAt(e.offsetX,e.offsetY))return;  // that was a drag, or a dial
  if(crossMode()){const n=crossingAt(e.offsetX,e.offsetY);hover=null;$('tip').hidden=true;if(n>=0)await widen(n);return}
  const h=laneAt(e.offsetX,e.offsetY);if(!h)return;
  const old=under(h);
  hover=null;$('tip').hidden=true;$('tip').textContent='';
  await place(old?barriers.filter(b=>!(b[0]===old[0]&&b[1]===old[1])):[...barriers,[h.n,$('short').checked?h.s-25*FT:null]]);
  $('tip').hidden=!$('tip').textContent.startsWith('Not here')});
$('play').onclick=()=>{playing=!playing;$('play').textContent=playing?'Pause':'Play'};
const trip=s=>s===null?'-':fmt(s);
function loop(now){
  const dt=Math.min((now-last)/1000,0.25);last=now;
  if(ed.on){drawEditor();requestAnimationFrame(loop);return}
  if(q.length>1){
    if(playing){f+=dt*spd.value/D.interval;
      while(f>=1&&q.length>2){q.shift();f-=1}
      f=Math.min(f,1);
      if(q.length<ahead()+2)more()}
    const A=q[0],st=A[1],x=A[8];
    D.colors=['yellow','red'].map(c=>+SL.find(s=>s.id===`map.${c}_at_stopped`).input.value);
    drawFrame(A,q[1],f);drawSigns();drawDials();
    if(hover&&'cross' in hover){const p=D.intersections[hover.cross],s=Math.max(12,p[2]*scale);
      ctx.strokeStyle='rgba(255,255,255,.6)';ctx.lineWidth=2;ctx.strokeRect(X(p[0])-s,Y(p[1])-s,2*s,2*s)}
    else if(hover&&hover.n<D.lanes.length){const l=D.lanes[hover.n];ctx.strokeStyle='rgba(255,255,255,.6)';
      if(under(hover)||!$('short').checked)stretch(l,0,1e9);else stretch(l,hover.s-25*FT,hover.s+25*FT)}
    $('stats').innerHTML=
      `<tr><td>Time</td><td>${fmt(A[0])}</td></tr>
       <tr><td>Vehicles on the road</td><td>${st[0]}</td></tr>
       <tr><td>Stopped</td><td>${st[1]-x[0]}</td></tr>
       <tr><td>Waiting to get in</td><td>${x[0]}</td></tr>
       <tr><td>Percent stopped, last 5 min</td><td>${x[5]===null?'-':x[5]+'%'}</td></tr>
       <tr><td>Average speed, last 5 min</td><td>${x[3]===null?'-':(x[3]*2.237).toFixed(1)+' mph'}</td></tr>
       <tr><td>Finished trips</td><td>${st[2]}</td></tr>
       <tr><td>Car trip, last 5 min</td><td>${trip(x[1])}</td></tr>
       <tr><td>Truck trip, last 5 min</td><td>${trip(x[2])}</td></tr>`;
    if(!hist.length||A[0]>=hist[hist.length-1][0]+10){hist.push([A[0],x[3]===null?null:x[3]*2.237,x[4]]);chart()}}
  requestAnimationFrame(loop)}
// --- speed and traffic over the whole run, one point every 10 seconds
let hist=[];
function chart(){
  const c=$('chart'),g=c.getContext('2d'),w=c.width,h=c.height,top=8,bot=h-16,left=26,right=w-32;
  const T=Math.max(600,hist[hist.length-1][0]),most=Math.max(40,...hist.map(p=>p[1]||0)),cars=demand().max;
  const px=t=>left+(right-left)*t/T,py=(v,m)=>bot-(bot-top)*v/m;
  g.clearRect(0,0,w,h);g.font='10px system-ui,sans-serif';g.lineWidth=1;g.strokeStyle='#2b3039';
  g.textBaseline='middle';
  for(const f of [0,.5,1]){const y=py(f,1);g.beginPath();g.moveTo(left,y);g.lineTo(right,y);g.stroke();
    g.fillStyle='#4ea1ff';g.textAlign='right';g.fillText(Math.round(most*f),left-4,y);
    g.fillStyle='#ffa53a';g.textAlign='left';g.fillText(Math.round(cars*f),right+4,y)}
  g.fillStyle='#8b919c';g.textBaseline='alphabetic';g.textAlign='left';g.fillText('0:00',left,h-2);
  g.textAlign='right';g.fillText(fmt(T),right,h-2);g.textAlign='center';g.fillText('mph  ·  time  ·  '+(layout()===3?'cars':'veh/hr'),(left+right)/2,h-2);
  for(const [k,m,color] of [[2,cars,'#ffa53a'],[1,most,'#4ea1ff']]){
    g.strokeStyle=color;g.lineWidth=1.5;g.beginPath();
    let on=false;for(const p of hist)if(p[k]!==null){on?g.lineTo(px(p[0]),py(p[k],m)):g.moveTo(px(p[0]),py(p[k],m));on=true}
    g.stroke()}}  // the speed line starts once there are 5 minutes to average
addEventListener('resize',()=>{if(ed.on)fit();else if(D)setNet(D)});  // refit the map
__EDITOR__
if(layout()===4)openEditor();else start();requestAnimationFrame(loop);
</script></body></html>
"""
