"""Microscopic traffic engine (IDM car-following, fixed-time or external signals).

API mirrors CityFlow's `cityflow.Engine` where it overlaps.
"""
import heapq
import json
import math
import os
import random
from types import SimpleNamespace
from collections import Counter, defaultdict, deque

from .roadnet import TAPER, LaneLink, RoadNet, turn_lanes

CAR = dict(length=4.5, width=1.9, maxPosAcc=3.0, maxNegAcc=6.0, usualPosAcc=2.0,
           usualNegAcc=3.0, minGap=2.5, maxSpeed=20.0, headwayTime=1.5)
TRUCK = dict(length=12.0, width=2.5, maxPosAcc=1.2, maxNegAcc=4.0, usualPosAcc=0.8,
             usualNegAcc=2.0, minGap=3.5, maxSpeed=15.0, headwayTime=2.2)
REACTION = {"car": 1.0, "truck": 1.5}  # s; typical reaction time. Each driver's is half to one and a half times this
DISTRACTED = 0.1  # share of starts where the driver isn't paying attention...
DISTRACTION = 1.0, 4.0  # s; ...and how much longer that takes
TURNS = {"turn_left": 1, "go_straight": 2, "turn_right": 3, "exit": 4, "enter": 5}  # exit: onto an off-ramp; enter: from an on-ramp
STOPPED = 0.1  # m/s; below this a vehicle counts as waiting (CityFlow convention)
LOOKAHEAD = 250.0
RECENT = 300.0  # s; live averages cover the last 5 minutes so they react to changes
# lane changing, metres
POCKET = 50 * 0.3048  # a left-turn lane is left-only for this far before the intersection
LANE_BY = 100 * 0.3048  # no changing lanes this close to an intersection, except to get round a barrier
OBSTRUCTION = 50 * 0.3048
RUN_IN = 150 * 0.3048  # a block-long closure starts this far in, so vehicles merge at the barrier
NEAREST = 30.0  # an obstruction can't be closer than this to the start of the block
WEAVE = 25.0  # room a vehicle needs to swing between barriers in neighbouring lanes
MERGE_AHEAD = 1000.0  # start looking for a gap this far before a turn (so: straight after the last intersection)...
MERGE_AT = 60.0  # ...and this far before a barrier
INTO_POCKET = 5.0  # m; drivers can slip into a left-turn lane until this close to its end
MERGE_HELP = 200.0  # m; this close to where a driver must be in its lane, it and those beside it adjust speed to fit it in
EASE = 0.5  # how hard it brakes to do so, as a share of normal braking
CLEAR = 6.0  # s; a turn that must yield needs the other traffic at least this far off
WORTH_IT = 5.0  # m; a line must be this much shorter for a driver to move over to it
WORTH_REROUTING = 20.0  # s; a driver goes another way if it looks this much quicker
RUDE = 8.0  # s; after this long blocking a green light to get into another lane, a driver goes where the lane goes
PATIENCE = 45.0  # s; after this long in the wrong lane a driver gives up on the turn, or at a barrier gets let in next
# highway driving (on roads whose kind is "highway")
SLOWER = 2.5  # m/s (about 5 mph); a driver held this far below the speed it wants pulls out to pass
KEEPS_RIGHT = 0.5  # share of car drivers who move back right once the way is clear; truck drivers all do
ROOM_FOR_RAMP = 0.5  # share of drivers in the right lane who move left to make room for traffic coming up an on-ramp
EXIT_PREP = 1600.0  # m (about a mile); drivers taking an off-ramp head for the right lane from this far before it
HIGHWAY_HELP = 500.0  # m; on a highway, MERGE_HELP is this far
# roundabouts
GAP_BEFORE = 2.0  # s; a driver entering lets anyone going round who'd reach the join less than this before it go first...
GAP_AFTER = 1.0  # s; ...and goes only if the next one gets there at least this long after it, plus however long its own length takes
SPARE = 15.0  # m; and only if the circle would still have this much room to move, or everyone on it could end up stuck
LOOKING = 4.5  # m/s (10 mph); drivers come up to the yield line no faster than this, looking for a gap...
EASE_IN = 0.2  # ...slowing down for it at this share of their normal braking, from well back
# left turns that share the main green
SIDE_BY_SIDE = 2.6  # m; a driver waiting in the intersection to turn left stays this far from the oncoming traffic's path
# stop signs
PAST = 0.5  # a driver at a stop sign goes once anyone crossing its way is this far through the intersection


def vehicle_type(params):
    return params.get("type") or ("truck" if params.get("length", 5) >= 8 else "car")


class Vehicle:
    def __init__(self, vid, num, params, route, t):
        self.id, self.num = vid, num
        self.p = {**(TRUCK if vehicle_type(params) == "truck" else CAR), **params}
        self.type = vehicle_type(params)
        self.length = self.p["length"]
        self.route, self.ri = route, 0
        self.d, self.pos, self.speed, self.plan = None, 0.0, 0.0, []
        self.created = t
        self.pace = 1.0  # how fast this driver likes to go, as a multiple of the usual driver's speed
        self.speed_cap = None
        self.changed, self.stuck, self.rude, self.waited, self.gave = -9.0, 0.0, 0.0, 0.0, None  # lane changing
        self.side = {}  # place in route -> whether v should go straight from the right lane there
        self.react, self.ready = None, None  # driver's reaction time; when it'll have reacted to being able to start
        self.queued_at = 0.0  # when it first stood still in the lane it last did
        self.stopped_for = None  # link v has stopped at a red light for
        self.habits = None  # on a highway: (moves back right after passing, moves over for on-ramp traffic)
        self.queued = None  # lane v has had to stop on: it's in that lane's line until it leaves the lane
        self.slower = SLOWER  # on a highway: how far below the speed it wants it'll be held before it pulls out to pass
        self.last_acc = None  # what it was doing a moment ago (for Engine.sluggish)
        self.out = None  # link where v has pulled out, or is about to, to wait for a gap to turn left
        self.stop_since = None  # when it stopped at the stop sign it's waiting at


class Engine:
    def __init__(self, config_file=None, *, roadnet=None, flows=None, interval=1.0, seed=0,
                 rl_traffic_light=False, turn_speed=8.33, record=True, right_on_red=True,
                 right_straight=None, reroute=True, reactions=True):
        if config_file:
            with open(config_file) as f:
                cfg = json.load(f)
            base = os.path.join(os.path.dirname(os.path.abspath(config_file)), cfg.get("dir", ""))
            if not os.path.isdir(base):
                base = cfg.get("dir", "")
            with open(os.path.join(base, cfg["roadnetFile"])) as f:
                roadnet = json.load(f)
            with open(os.path.join(base, cfg["flowFile"])) as f:
                flows = json.load(f)
            interval = cfg.get("interval", interval)
            seed = cfg.get("seed", seed)
            rl_traffic_light = cfg.get("rlTrafficLight", rl_traffic_light)
            turn_speed = cfg.get("turnSpeed", turn_speed)
            right_on_red = cfg.get("rightOnRed", False)  # not in CityFlow, so off for its files
            right_straight = cfg.get("rightLaneStraight")  # nor are these
            reroute = cfg.get("reroute", False)
            reactions = cfg.get("reactionTimes", False)
        self.net = RoadNet(roadnet, turn_speed)
        self.flow_data = flows or []
        self.interval, self.seed = float(interval), seed
        self.rl = rl_traffic_light
        self.right_on_red = right_on_red  # and left on a red arrow
        self.right_straight = right_straight  # share of straight-ahead traffic using the right lane; None = whatever happens
        self.reroute = reroute  # may drivers go another way when the line for their turn is long?
        self.reactions = reactions  # do drivers take a moment to react to lights?
        self.wobble = 0.0  # m/s^2; how unsteady drivers' feet are on the pedals (spread of a random push each second)
        self.sluggish = False  # do drivers react a moment late to what's ahead, not just when moving off from a stop?
        self.safe_entry = False  # do those coming onto the map on a street wait for a safe gap behind the one ahead? (elsewhere they do)
        self.record = record
        self.reset()

    # ------------------------------------------------------------------ setup
    def reset(self, seed=False):
        self.time = 0.0
        self.rng = random.Random(self.seed)
        self.moods = random.Random(f"drivers {self.seed}")  # not the same numbers the routes use
        self.vehicles = {}
        self.pending = defaultdict(deque)  # first road id -> queued vehicles
        self.finished = Counter()
        self.travel_time = Counter()
        self.frames = []
        self.missed_turns = 0
        self.crossings = deque()  # (time, intersection) for each vehicle that got through one lately
        self.on_red = deque()  # (time, road id and lane) for each vehicle that turned on red lately
        self.red_turns = Counter()  # the same, counted up by lane
        self.stopped = deque()  # for each step of the last minute: intersection -> vehicles stopped there
        self._num, self._clearing = 0, {}
        self._hops, self._ways, self._queues = {}, {}, {}  # how long it takes to get places now
        self.fastest = False  # do drivers judge by speed limits, stop signs and slow traffic too, not just the lines at the lights?
        self._gaps = {}  # lane at a stop sign -> [usual seconds between vehicles leaving a line there, when one last left, was one right behind?]
        self._first = {}  # and [usual seconds the first in line stands there, when that was last seen]
        self._occ, self._giving, self._easing = {}, {}, {}
        self.right_lane = defaultdict(lambda: [0, 0])  # road id -> vehicles going straight [from the right lane, from any lane]
        for inter in self.net.intersections.values():
            inter.phase, inter.elapsed = 0, 0.0
        self._out, self._behind = set(), set()  # who has pulled out into an intersection to turn left, and hasn't left it yet
        self.flows = []
        for i, f in enumerate(self.flow_data):
            self.flows.append(dict(f, _i=i, _n=0, _next=float(f.get("startTime", 0)),
                                   _route=self._resolve(f["route"])))
        self._spawn()
        if self.record:
            self._record()

    def _shortest(self, a, b, hop=None):
        """Shortest path from road a to road b, picked at random among equally short ones.

        Shortest in distance, or by what hop(a, b) says it takes from each road to the next."""
        tol = 1e-6  # m; summed lane lengths differ by rounding noise
        dist, prev, ways, pq = {a: 0.0}, {a: []}, {}, [(0.0, a)]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist[u] or u in ways:
                continue
            ways[u] = sum(ways[p] for p in prev[u]) or 1  # number of shortest paths to u
            if u == b:
                break
            for w in self.net.next_roads[u]:
                nd = d + (hop(u, w) if hop else self.net.roads[w].length)
                if nd < dist.get(w, math.inf) - tol:
                    dist[w], prev[w] = nd, [u]
                    heapq.heappush(pq, (nd, w))
                elif nd <= dist[w] + tol and w not in ways:
                    prev[w].append(u)
        if b not in ways:
            raise ValueError(f"no path from {a} to {b}")
        path = [b]
        while path[-1] != a:
            opts = prev[path[-1]]
            path += self.rng.choices(opts, [ways[p] for p in opts])
        return path[::-1]

    def _resolve(self, route):
        """Fill gaps between listed roads with shortest paths (as CityFlow does)."""
        full = [route[0]]
        for nxt in route[1:]:
            full += [nxt] if nxt in self.net.next_roads[full[-1]] else self._shortest(full[-1], nxt)[1:]
        return [self.net.roads[r] for r in full]

    # ------------------------------------------------------------ routing
    def _line(self, lane, pos=-1.0):
        """Length in metres of the line of vehicles in lane, ahead of pos, when they're stopped."""
        return sum(u.length + u.p["minGap"] for u in self._occ.get(lane, ()) if u.pos > pos)

    def _lane_cost(self, lane, v, k, pos=-1.0):
        """Lower is better: first lanes that suit v's next turn, or are near one that does; then the shortest line."""
        off = 0 if self._suits(lane, v, k) else min(
            (abs(l.index - lane.index) for l in lane.road.lanes if self._suits(l, v, k)), default=1)
        later = 0
        if k + 2 < len(v.route) and self._move(v, k) == "go_straight":
            # between equal lines: v will still be in this lane after the intersection, so think ahead to the turn after it
            later = min((abs(l.place - lane.place) for l in v.route[k + 1].lanes if v.route[k + 2] in l.exits), default=0)
        return off, self._line(lane, pos), later, lane.index

    def _move(self, v, k):
        """What v does at the end of the k-th road of its route: go_straight, turn_left..., or None if it leaves there."""
        return self.net.next_roads[v.route[k].id][v.route[k + 1].id].type if 0 <= k < len(v.route) - 1 else None

    def _suits(self, lane, v, k):
        """Is lane, on the k-th road of v's route, a good one for v's turn at the end of it?"""
        if k + 1 >= len(v.route):
            return True
        if v.route[k + 1] not in lane.exits:
            return False
        nr = v.route[k + 1]
        if nr.keep and not any(self._suits(ll.end, v, k + 1) for ll in lane.links if ll.end.road is nr and lane.allows(ll)):
            return False  # no changing lanes on the next road, so this lane must lead to one that suits the turn after
        if lane.road.end.opening and nr.start is lane.road.end and self._move(v, k) == "go_straight":
            # past a gap in the median the block goes on: already be as near the lane for the next turn as can be
            good = [l for l in nr.lanes if self._suits(l, v, k + 1)]
            gap = lambda l: min(abs(l.index - g.index) for g in good)
            ahead = [ll.end for ll in lane.links if ll.end.road is nr]
            if good and ahead and gap(ahead[0]) > min(gap(ll.end) for o in lane.road.open for ll in o.links if ll.end.road is nr):
                return False
        side = v.side.get(k)
        return side is None or (lane is lane.road.open[-1]) == side

    def _share_right_lane(self, v, k):
        """If v goes straight at the end of the k-th road of its route, decide whether it does so from
        the right lane, holding up right turns, so that `right_straight` of such vehicles do."""
        if self.right_straight is None or v.route[k].kind != "street" or k in v.side or self._move(v, k) != "go_straight" or len(v.route[k].open) < 3 \
                or v.route[k].end.opening \
                or sum(v.route[k + 1] in l.exits for l in v.route[k].open) < 2:  # (straight on past a gap in the median: any lane)
            return
        count = self.right_lane[v.route[k].id]
        if count[1] > 40:  # go by recent traffic
            count[:] = [n / 2 for n in count]
        short = self.right_straight * (count[1] + 1) - count[0]  # how many more should have used the right lane
        if 0 < self.right_straight < 1:  # it's likeliest to if it turns right next, and least likely if left
            short += {"turn_right": 2, "turn_left": -2}.get(self._move(v, k + 1), 0)
        v.side[k] = short > 0
        count[0] += v.side[k]
        count[1] += 1

    def _first_lane(self, v):
        self._share_right_lane(v, 0)
        lanes = [l for l in v.route[0].lanes if not l.pocket and not self._truck_free(l, v)] or v.route[0].lanes
        if v.route[0].kind == "highway":  # not into a lane closed too soon to stop for at highway speed
            lanes = [l for l in lanes if not any(a < 150 for a, _ in l.blocks)] or lanes
        return min([l for l in lanes if self._space(l, v)] or lanes, key=lambda l: self._lane_cost(l, v, 0))

    def _space(self, lane, v):
        """Is there space for v to enter the map on this lane?"""
        occ = self._occ.get(lane)
        if not occ:
            return True
        need = v.p["minGap"] + 1.0
        if self.safe_entry or lane.road.kind != "street":  # room to come on at the speed of the one ahead, a safe gap behind it
            need = max(need, v.p["minGap"] + v.p["headwayTime"] * min(v.p["maxSpeed"], lane.max_speed, occ[0].speed))
        return occ[0].pos - occ[0].length >= need

    def _suit_speed(self, v, road):
        """Have v want to go the speed its driver likes on this road."""
        if road.tops:
            v.p["maxSpeed"] = road.tops[v.type] * v.pace

    def _plan(self, v):
        """Lane link and target lane for v's next turn, or [] while it's in a lane that doesn't allow it."""
        if v.ri + 1 >= len(v.route):
            return []
        nr = v.route[v.ri + 1]
        self._share_right_lane(v, v.ri + 1)
        opts = [ll for ll in v.d.links if ll.end.road is nr and v.d.allows(ll) and (not nr.keep or self._suits(ll.end, v, v.ri + 1))]
        if not opts:
            return []
        ll = min(opts, key=lambda ll: self._lane_cost(ll.end, v, v.ri + 1))
        return [ll, ll.end]

    def _wait(self, road, nr, v=None, k=0, pos=-1.0):
        """Seconds it takes to get past the light at the end of road and into nr, judging by the lines there now.

        For v, on the k-th road of its route: from pos on."""
        inter = road.end
        if not inter.phases and not (self.fastest and self._stops_at_end(road)):
            # no stop here, but a turn off a street that doesn't stop still takes slowing down for, and a left turn a gap to go in
            turn = self.net.next_roads[road.id][nr.id].type if self.fastest and inter.stop is not None else None
            return {"turn_left": 4.0, "turn_right": 0.0}[turn] + 0.25 * self._free_speed(road) if turn in ("turn_left", "turn_right") else 0.0
        lanes = [l for l in road.lanes if nr in l.exits]
        if v and nr is v.route[k + 1]:
            lanes = [l for l in lanes if self._suits(l, v, k)] or lanes
        elif len(road.open) > 2 and len(lanes) > 1 and self.right_straight is not None and road.kind == "street":
            lanes = [l for l in lanes if l is not road.open[-1]]  # most go straight from a center lane
        if not inter.phases:
            free = self._free_speed(road)
            roll = (road.length - max(pos, 0.0)) / free  # the line shrinks while v rolls up to it
            wait = min((max(0.0, sum(u.pos > pos for u in self._occ.get(l, ())) * self._gap_at(l) - roll) + self._first_waits(l)
                        for l in lanes), default=0.0)
            wait += 5.0 * (self.net.next_roads[road.id][nr.id].type == "turn_left")  # it's the slowest to get a gap for
            return wait + 0.45 * free  # and the time lost slowing down and speeding up
        cycle, best = sum(t for t, _ in inter.phases), math.inf
        for lane in lanes:
            ahead = sum(u.pos > pos for u in self._occ.get(lane, ()))
            if lane not in self._queues:
                self._queues[lane] = self._greens_each(lane, self._occ.get(lane, [])[::-1], self._red_turns(lane))
            each = self._queues[lane]
            greens = None if each is None else each[min(ahead, len(each)) - 1] if ahead and each else 0.0
            rl = self.net.next_roads[road.id][nr.id]
            green = sum(t for t, ok in inter.phases if rl.index in ok)
            if greens is not None and green:
                red = cycle - green
                best = min(best, red * red / (2 * cycle) + greens * green + int(greens) * red)
        return best

    def _stops_at_end(self, road):
        """Must traffic at the end of road stop for a stop sign?"""
        return road.end.stop == "all" or road.end.stop is not None and road.end.stop == road.axis

    def _free_speed(self, road):
        """How fast an empty road can be driven."""
        return min(road.limit or math.inf, road.lanes[0].max_speed)

    def _gap_at(self, lane):
        """Seconds between vehicles leaving the line at this lane's stop sign, going by recent ones."""
        gap, last, behind = self._gaps.get(lane, (4.0, self.time, False))
        return max(gap, self.time - last) if behind else gap

    def _first_waits(self, lane):
        """Seconds the first in line stands at this lane's stop sign, going by recent ones: less and less so as time goes by."""
        secs, seen = self._first.get(lane, (1.0, self.time))
        return 1.0 + (secs - 1.0) * 0.5 ** ((self.time - seen) / 600)

    def _left_stop(self, lane, v):
        """The first vehicle in lane has gone from its stop sign."""
        gap, last, behind = self._gaps.get(lane, (4.0, self.time, False))
        if behind:
            gap += 0.2 * (min(60.0, self.time - last) - gap)
        stood = min(120.0, self.time - max(last, v.queued_at)) if v.queued is lane else 1.0
        self._first[lane] = [0.7 * self._first_waits(lane) + 0.3 * stood, self.time]
        occ = self._occ.get(lane, ())
        self._gaps[lane] = [gap, self.time, len(occ) > 1 and occ[-1].pos - occ[-2].pos < 20]

    def _secs_along(self, road):
        """Seconds it takes to drive road now, not counting any wait at the end."""
        if not self.fastest:
            return road.length / road.lanes[0].max_speed
        speed = self._free_speed(road)
        if not road.end.phases and not self._stops_at_end(road):  # (lines at those are counted in _wait)
            on = [u.speed for l in road.lanes for u in self._occ.get(l, ())]
            if len(on) > 2:
                speed = min(speed, max(1.5, sum(on) / len(on)))
        return road.length / speed + sum((b - a) * max(0.0, 1 / top - 1 / speed) for a, b, top in road.slows)

    def _hop(self, a, b):
        """Seconds it takes to get from the start of the road with id a to the start of road b, judging by the lines now."""
        if (a, b) not in self._hops:
            road = self.net.roads[a]
            self._hops[a, b] = self._secs_along(road) + self._wait(road, self.net.roads[b])
        return self._hops[a, b]

    def _quickest(self, a, b):
        """(seconds, road ids) of the quickest way from road a to road b, judging by the lines now."""
        if (a, b) not in self._ways:
            try:
                path = self._shortest(a, b, self._hop)
                self._ways[a, b] = sum(map(self._hop, path, path[1:])), path
            except ValueError:
                self._ways[a, b] = math.inf, None
        return self._ways[a, b]

    def _reconsider(self, v, k, pos):
        """Have v, on the k-th road of its route, go another way if the lines now make that quicker."""
        road, goal = v.route[k], v.route[-1]
        if not self.reroute or road is goal or road.keep:  # (going round a roundabout, the lane settles it)
            return
        if not (road.end.phases or self.fastest and (len(self.net.next_roads[road.id]) > 1 or v.route[k + 1].keep)):
            return
        ids = [r.id for r in v.route[k + 1:]]
        now = self._wait(road, v.route[k + 1], v, k, pos) + sum(map(self._hop, ids, ids[1:]))
        best, way = now - WORTH_REROUTING, None
        for nr in sorted({ll.end.road for l in road.lanes for ll in l.links}, key=lambda r: r.id):
            secs, path = self._quickest(nr.id, goal.id)
            if secs < best:
                secs += self._wait(road, nr, v, k, pos)
                if secs < best:
                    best, way = secs, path
        if way:
            v.route = v.route[:k + 1] + [self.net.roads[r] for r in way]
            v.side = {}
            self._share_right_lane(v, k)
            if v.d:
                v.plan = self._plan(v)

    def _miss(self, v):
        """v couldn't get into the lane for its turn: take a turn this lane allows and re-route."""
        best = None
        exits = v.d.exits
        if v.ri + 1 < len(v.route) and v.route[v.ri + 1].keep:  # no changing lanes ahead: leave where this lane first can
            lane, way = v.d, []
            while len(way) < 50 and lane.links:
                lane = min((ll.end for ll in lane.links if lane.allows(ll)), key=lambda l: l.road.keep)
                way.append(lane.road)
                if not lane.road.keep:
                    break
            exits = {way[-1]} if way else exits
        for nr in sorted(exits, key=lambda r: r.id):
            try:
                if self.fastest:
                    secs, path = self._quickest(nr.id, v.route[-1].id)
                    if not path:
                        raise ValueError
                    rank = (0, secs)
                else:
                    path = [nr.id] if nr is v.route[-1] else self._shortest(nr.id, v.route[-1].id)
                    rank = (0, len(path))
            except ValueError:  # this way leads off the map: leave there instead
                path, rank = self._way_off(nr, v.route[-1]), (1, 0)
            if best is None or rank < best[0]:
                best = (rank, path)
        if best:
            if exits is not v.d.exits:  # the roads round to it
                best = (best[0], [r.id for r in way[:-1]] + best[1])
            v.route = v.route[:v.ri + 1] + [self.net.roads[r] for r in best[1]]
            v.side = {}
            v.plan, v.stuck = self._plan(v), 0.0
            self.missed_turns += 1

    def _way_off(self, road, goal):
        """The ids of the roads a driver on road takes once there's no way left to goal."""
        return [road.id]

    # ------------------------------------------------------------ lane changing
    def set_barriers(self, barriers):
        """Close stretches of lane: exactly these [(lane, start)], replacing any set before.

        start is metres along the lane for a 50 ft obstruction, or None to close the whole block.
        Returns the ones accepted as [(lane, start, from, to)]; one that would leave vehicles no
        way past is refused. Vehicles already inside a closed stretch drive on out.
        """
        for lane in self.net.lanes:
            lane.blocks, lane.moves, lane.road.open = lane.own_blocks(), None, lane.road.lanes
        accepted = []
        for lane, start in barriers:
            if any(rl.start_road.keep or rl.end_road.keep for n in (lane.road.start, lane.road.end) for rl in n.road_links):
                continue  # ponytail: none on a roundabout's roads yet (no changing lanes round it to get past one)
            if start is None:
                a, b = min(RUN_IN, lane.length / 2), lane.length
            else:
                a = max(0.0, min(max(start, NEAREST), lane.length - OBSTRUCTION))
                b = a + OBSTRUCTION
            lane.blocks.append((a, b))
            if not all(self._way_past(l, x) for l in lane.road.lanes for x, _ in l.blocks[len(l.own_blocks()):]):
                lane.blocks.pop()
                continue
            accepted.append((lane, start, a, b))
        for road in {lane.road.id: lane.road for lane, *_ in accepted}.values():
            at_light = [l for l in road.lanes if not any(b > l.length - WEAVE for _, b in l.blocks)]
            if len(at_light) == len(road.lanes):
                continue
            road.open = at_light
            n = len(at_light)  # the lanes still open share out the turns (on a highway, the right one takes the off-ramp)
            rules = turn_lanes(n) if road.end.phases or road.end.stop is not None else {"go_straight": list(range(n)), "exit": [n - 1]}
            for k, lane in enumerate(at_light):
                lane.moves = {move for move, lanes in rules.items() if k in lanes}
                for rl in road.end.road_links:
                    if rl.start_road is not road or rl.type not in lane.moves or any(ll.road_link is rl for ll in lane.links):
                        continue
                    for end in rl.end_road.lanes if rl.type == "go_straight" else dict.fromkeys(ll.end for ll in rl.lane_links):
                        if rl.type == "go_straight" and end.place != lane.place:
                            continue
                        ll = LaneLink(rl, lane, end, self.net.turn_speed)
                        ll.extra = True
                        lane.links.append(ll)
                        end.in_links.append(ll)
                        rl.lane_links.append(ll)
                        self.net.links.append(ll)
        for lane in self.net.lanes:
            lane.refresh()
        for v in self.vehicles.values():
            if not v.d.is_link and (not v.plan or not v.d.allows(v.plan[0])):
                v.plan = self._plan(v)
        return accepted

    def _reach(self, lane, a, b):
        """Lanes a vehicle between a and b metres along `lane` can slide over to, plus lane itself."""
        lanes, out = lane.road.lanes, [lane]
        for side in (lanes[:lane.index][::-1], lanes[lane.index + 1:]):
            for l in side:
                if any(x < b and y > a for x, y in l.blocks):
                    break
                out.append(l)
        return out

    def _way_past(self, lane, start):
        """Is there a way round a barrier that starts here?"""
        return any(not any(a < start + WEAVE and b > start - WEAVE for a, b in l.blocks)
                   for l in self._reach(lane, start - WEAVE, start) if not l.pocket)

    def _lane_wanted(self, v):
        """(neighbouring lane v needs to move toward, distance left to do it) or None."""
        lane, lanes = v.d, v.d.road.lanes
        if len(lanes) == 1:
            return None
        lanes = self._reach(lane, v.pos - v.length, v.pos + 1)

        def clear(l):  # distance to l's next closed stretch, from v
            return min((a - v.pos for a, b in l.blocks if b > v.pos - v.length), default=math.inf)

        left = min((a - v.pos for a, _ in lane.blocks if a >= v.pos), default=math.inf)
        if left <= MERGE_AT:
            good = [l for l in lanes if clear(l) > left + WEAVE and (not l.pocket or self._suits(l, v, v.ri))]
        elif not self._suits(lane, v, v.ri):
            to_end = lane.length - v.pos
            left = max(0.0, to_end - self._lane_by(lane))
            good = [l for l in lanes if v.route[v.ri + 1] in l.exits and clear(l) > to_end]
            good = [l for l in good if self._suits(l, v, v.ri)] or good
            if not good and self._turn_pocket(v) and lane.index > 1:
                good = [l for l in lanes if l.index == 1]  # get beside the left-turn lane, ready for where it starts
            if good and left > MERGE_AHEAD * min(abs(l.index - lane.index) for l in good):
                return None
        else:
            return None
        if not good:
            return None
        turn = v.route[v.ri + 1] if v.ri + 1 < len(v.route) else None
        goal = min(good, key=lambda l: (abs(l.index - lane.index), turn not in l.exits))
        if goal is lane:
            return None
        return lane.road.lanes[lane.index + (1 if goal.index > lane.index else -1)], left

    def _shorter_line(self, v):
        """A neighbouring lane that also suits v, where the line is shorter, if v is rolling up to a line."""
        if v.speed < 2 or v.ri + 1 >= len(v.route) or not any(u.pos > v.pos and u.speed < 2 for u in self._occ[v.d]):
            return None
        near = [l for l in v.d.road.lanes if abs(l.index - v.d.index) == 1 and self._suits(l, v, v.ri) and not self._truck_free(l, v)
                and not any(b > v.pos - v.length for _, b in l.blocks)]
        best = min(near, key=lambda l: self._lane_cost(l, v, v.ri, v.pos), default=None)
        if best and self._line(best, v.pos) + WORTH_IT < self._line(v.d, v.pos):
            return best

    def _turn_pocket(self, v):
        """The added left-turn lane v still has to get into, or None."""
        first = v.d.road.lanes[0] if not v.d.is_link and not v.plan and v.ri + 1 < len(v.route) else None
        return first if first and first.pocket and first is not v.d and v.route[v.ri + 1] in first.exits else None

    def _change_lanes(self):
        """Move vehicles that need another lane, one at a time, front of the queue first."""
        self._giving = {}  # vehicles letting another in: vehicle -> (gap, speed) to follow
        self._easing = {}  # vehicles trying to get in behind another: the same
        for lane, lst in list(self._occ.items()):
            if lane.is_link:
                continue
            highway = lane.road.kind == "highway"
            for v in reversed(list(lst)):
                if self._wrong_lane(v) and lane.length - v.pos <= (INTO_POCKET if self._turn_pocket(v) else self._lane_by(lane)):
                    self._miss(v)  # too late to change lanes
                wrong = self._wrong_lane(v)
                if not (wrong or lane.blocks):
                    v.stuck = 0.0
                    if self.time - v.changed >= 3:
                        want = self._lane_wanted(v)  # could use a better lane, but won't wait for it
                        want = want[0] if want else self._shorter_line(v) or lane.road.kind != "street" and self._pull_over(v, lst)
                        if want:
                            self._move_over(v, want, 0.5 if highway else 1.0)  # by choice: only into a roomy gap
                    continue
                if v.d is not lane or self.time - v.changed < 3:
                    continue
                want = self._lane_wanted(v)
                if want and self._move_over(v, want[0]):
                    continue
                i = lst.index(v)
                first = i + 1 == len(lst) or (want and lst[i + 1].pos - lst[i + 1].length > v.pos + want[1])
                helped = HIGHWAY_HELP if highway else MERGE_HELP  # on a highway, others make room from farther back
                if want and (want[1] < helped if wrong else first and want[1] < 15 and v.speed < 5):
                    v.waited += self.interval
                    self._ask_in(v, want[0])
                    if wrong:
                        self._fall_in(v, want[0])
                holding_up = i + 1 == len(lst) or lst[i + 1].pos - lst[i + 1].length - v.pos > 12  # open road ahead
                if wrong and v.speed < 0.3 and holding_up:
                    v.stuck += self.interval
                    inter = lane.road.end
                    if inter.phases and any(inter.is_green(ll.road_link) or ll.road_link.type == "turn_left" and
                                            self._across(ll.road_link) for ll in v.d.links if v.d.allows(ll)):
                        v.rude += self.interval  # holding up a lane that could be going
                    # no point waiting if a barrier is in the way
                    if v.stuck > PATIENCE or v.rude > RUDE or not (want or self._turn_pocket(v)):
                        self._miss(v)
                else:
                    v.stuck = v.rude = 0.0
            if lst and lst[-1].plan and not self._room(lst[-1].plan[-1], lst[-1]):
                v = lst[-1]  # exit lane is full: use another if one has room
                for ll in v.d.links:
                    if ll.end.road is v.route[v.ri + 1] and v.d.allows(ll) and self._room(ll.end, v) and self._suits(ll.end, v, v.ri + 1):
                        v.plan = [ll, ll.end]
                        break

    def _pull_over(self, v, lst):
        """On a highway, the lane next door a driver moves to by choice: left to pass someone slower,
        back right once the way is clear, or left to make room for traffic coming up an on-ramp. None to stay."""
        lane, lanes = v.d, v.d.road.lanes
        if v.habits is None:
            v.habits = (v.type == "truck" or self.moods.random() < KEEPS_RIGHT, self.moods.random() < ROOM_FOR_RAMP)
        ok = lambda l: (not any(b > v.pos - v.length and a < v.pos + 100 for a, b in l.blocks) and self._suits(l, v, v.ri)
                        and not self._truck_free(l, v))
        left = lanes[lane.index - 1] if lane.index > 0 and ok(lanes[lane.index - 1]) else None
        right = lanes[lane.index + 1] if lane.index + 1 < len(lanes) and ok(lanes[lane.index + 1]) else None
        want = min(v.p["maxSpeed"], lane.max_speed)

        def ahead(l, far):  # the slowest speed within far metres ahead in lane l
            return min((u.speed for u in self._occ.get(l, ()) if v.pos < u.pos - u.length < v.pos + far), default=math.inf)

        if self._exit_ahead(v) < EXIT_PREP or self._truck_free(lane, v):  # off-ramp ahead, or a truck in the left lane
            return right
        far = 30 + 3 * v.speed
        slow = ahead(lane, far)
        if left and slow < want - v.slower and ahead(left, far) > slow + v.slower:
            return left
        if right and v.habits[0] and slow >= want - SLOWER and ahead(right, 2 * far) >= want - SLOWER:
            return right
        if left and v.habits[1] and not right and v.ri + 2 < len(v.route) and lane.length - v.pos < 250:
            merge = self.net.next_roads[lane.road.id].get(v.route[v.ri + 1].id)
            ramps = [rl for rl in lane.road.end.road_links if rl.type == "enter" and rl.end_road is v.route[v.ri + 1]]
            if merge and any(u for rl in ramps for ll in rl.lane_links for u in self._occ.get(ll.start, ())
                             if ll.start.length - u.pos < 250) and ahead(left, far) > want - SLOWER:
                return left
        return None

    def _truck_free(self, lane, v):
        """Is lane closed to v by choice? On a highway with 3 or more through lanes, trucks keep out of the left one
        (unless a barrier forces them there)."""
        return lane.road.kind == "highway" and v.type == "truck" and lane.index == 0 and sum(1 for l in lane.road.lanes if l.links) >= 3

    def _exit_ahead(self, v):
        """Metres from v to the off-ramp it takes, or infinity."""
        dist = v.d.length - v.pos
        for k in range(v.ri, len(v.route) - 1):
            if self._move(v, k) == "exit":
                return dist
            dist += v.route[k + 1].length
            if dist > EXIT_PREP:
                break
        return math.inf

    def _move_over(self, v, lane, care=1.0):
        """Move v sideways into lane if there's a safe gap and it's far enough from an intersection.

        The gap is safe if neither v nor the one behind it has to brake harder than care x its usual braking."""
        if v.d.road.keep:
            return False
        ends = not v.d.links  # a merge lane: no way on but to move over, right to its end
        by = INTO_POCKET if lane.pocket else self._lane_by(v.d)
        if not v.d.road.seamless and (v.d.length - v.pos <= by and not ends or v.pos < min(LANE_BY, v.d.length / 4)) and not any(
                b > v.pos and a - v.pos <= MERGE_AT for a, b in v.d.blocks):
            return False
        pos = v.pos * lane.length / v.d.length
        rear = pos - v.length
        if rear < 0.5 or any(a < pos + 1 and b > rear for a, b in lane.blocks):
            return False
        lst = self._occ[lane]
        i = sum(u.pos < pos for u in lst)
        if i < len(lst):
            u = lst[i]
            gap = u.pos - u.length - pos
            if gap < 1 or self._follow(v, gap, u.speed) < -v.p["usualNegAcc"] * care:
                return False
        behind = [(rear - lst[i - 1].pos, lst[i - 1])] if i else [
            (rear + ll.length - u.pos, u) for ll in lane.in_links for u in self._occ.get(ll, ())[-1:]]
        for gap, u in behind:
            if gap < 1 or self._follow(u, gap, v.speed) < -u.p["usualNegAcc"] * care:
                return False
        self._occ[v.d].remove(v)
        lst.insert(i, v)
        v.d, v.pos, v.changed, v.waited = lane, pos, self.time, 0.0
        v.plan = self._plan(v)
        return True

    def _fall_in(self, v, lane):
        """Have v ease off to slip in behind the vehicle it's beside in lane, if that one's moving."""
        for u in self._occ.get(lane, ()):
            if u.pos > v.pos and u.speed > 2 and (u.pos - u.length > v.pos or u.speed > v.speed - 2):
                self._easing[v] = (u.pos - u.length - v.pos, u.speed)
                return

    def _ask_in(self, v, lane):
        """Get a vehicle behind v in lane to hold back and let v in (each does so once per block, unless v is stuck)."""
        rear = v.pos - v.length
        for u in reversed(self._occ.get(lane, ())):
            gap = rear - u.pos
            # it must be able to stop far enough back to leave v room, or neither could move;
            # on a highway, just to ease off and drop in behind v
            if lane.road.kind == "highway" and v.speed > 5.0:
                if gap < 1 or self._follow(u, gap, v.speed) < -u.p["usualNegAcc"]:
                    continue
            elif gap - u.speed ** 2 / (2 * u.p["usualNegAcc"]) < 0.9 * u.p["minGap"]:
                continue
            if u.gave is None or u.gave[0] is not lane.road or v.waited > PATIENCE:
                u.gave = (lane.road, v.num)
            if u.gave[1] == v.num:
                self._giving[u] = (gap, v.speed)
                return

    def _wrong_lane(self, v):
        """Is v in a lane that doesn't allow its next turn?"""
        return not v.d.is_link and not v.plan and v.ri + 1 < len(v.route)

    def _lane_by(self, lane):
        """How far before the intersection lane changes end, so a driver must be in the lane for its turn."""
        return 0.0 if lane.road.seamless else min(LANE_BY, lane.length / 2, (lane.road.lanes[0].pocket or math.inf) / 2)

    def _stop_gap(self, v):
        """Distance to the next barrier, or to the end of a lane that doesn't allow v's turn; None if clear."""
        brake = v.speed ** 2 / (2 * v.p["maxNegAcc"])
        gaps, dist = [], -v.pos
        for d in [v.d, *v.plan]:
            if not d.is_link:
                gaps += [dist + a for a, _ in d.blocks if dist + a >= 0 and brake <= dist + a + 0.5]
            dist += d.length
        if self._wrong_lane(v):
            to_end = v.d.length - v.pos
            # in a merge lane, drivers keep up speed while looking for a gap, until it's time to brake for its end
            if v.d.links or to_end < 1.2 * v.speed ** 2 / (2 * v.p["usualNegAcc"]) + 15:
                gaps.append(to_end)
        return min(gaps, default=None)

    # ------------------------------------------------------------ dynamics
    def _spawn(self):
        for f in self.flows:
            end = f.get("endTime", -1)
            while f["_next"] <= self.time + 1e-9 and (end < 0 or f["_next"] <= end):
                v = Vehicle(f"flow_{f['_i']}_{f['_n']}", self._num, f["vehicle"], f["_route"], f["_next"])
                self._num += 1
                f["_n"] += 1
                self.pending[v.route[0].id].append(v)
                f["_next"] = f["_next"] + f["interval"] if f.get("interval", 0) > 0 else math.inf
        for q in self.pending.values():
            while q:
                v = q[0]
                if not any(self._space(l, v) for l in v.route[0].lanes if not l.pocket):
                    break
                self._reconsider(v, 0, -1.0)
                lane = self._first_lane(v)
                occ = self._occ.setdefault(lane, [])
                last = occ[0] if occ else None
                if not self._space(lane, v):
                    break
                q.popleft()
                v.d, v.pos = lane, 0.0
                v.speed = min(v.p["maxSpeed"], lane.max_speed)
                if last:
                    gap = last.pos - last.length
                    v.speed = min(v.speed, last.speed + gap / 4)
                    if self.safe_entry or lane.road.kind != "street":  # come on no faster than the one ahead, unless it's well ahead
                        v.speed = min(v.speed, last.speed + max(0.0, gap - v.p["minGap"] - v.p["headwayTime"] * last.speed) / 10)
                v.plan = self._plan(v)
                stop = self._stop_gap(v)
                if stop is not None:
                    v.speed = min(v.speed, math.sqrt(2 * v.p["usualNegAcc"] * stop))
                occ.insert(0, v)
                self.vehicles[v.id] = v

    def _leader(self, v, lst, i):
        """(gap to obstacle ahead, its speed) or (None, None) if road is clear."""
        if i + 1 < len(lst):
            ld = lst[i + 1]
            return ld.pos - ld.length - v.pos, ld.speed
        dist, pulling = v.d.length - v.pos, None
        if v.out and v.out is v.d:  # waiting in the intersection to turn left
            if not self._can_finish(v):
                return max(0.0, self._wait_at(v.d) - v.pos) + v.p["minGap"], 0.0
            v.out = None
        elif not v.d.is_link:
            pulling, v.out = v.out, None
        for k, nd in enumerate(v.plan):
            if k == 0 and nd.is_link and (
                    not self._may_go(v, nd, dist) or not v.d.road.keep and not self._room(nd.end, v)):  # (going round, just follow on)
                # red light or blocked exit ("don't block the box"): stop at the line,
                # unless too close to stop safely (dilemma zone)
                if self._pull_out(v, nd, dist):
                    v.out = nd
                    return dist + self._wait_at(nd) + v.p["minGap"], 0.0
                if v.speed ** 2 / (2 * v.p["maxNegAcc"]) <= dist + 0.5:
                    return dist, 0.0
                if nd is pulling:  # on its way out when the light changed
                    v.out = nd
                    return dist + self._wait_at(nd) + v.p["minGap"], 0.0
            best = None
            occ = self._occ.get(nd)
            if occ:
                ld = occ[0]
                best = (dist + ld.pos - ld.length, ld.speed)
            if not nd.is_link and len(nd.in_links) > 1:
                # merge: yield to vehicles on other links that are closer to the merge point
                mine = v.d if v.d.is_link else v.plan[0]
                for other in nd.in_links:
                    if other is mine:
                        continue
                    for u in self._occ.get(other, ()):
                        if u.out is other:
                            continue  # it's waiting there to turn left, and will come in behind v
                        theirs = other.length - u.pos
                        if theirs < dist or (theirs == dist and u.num < v.num):
                            g = dist - theirs - u.length
                            if best is None or g < best[0]:
                                best = (g, u.speed)
            if best:
                return best
            dist += nd.length
            if dist > LOOKAHEAD:
                break
        # round a roundabout, the stretch from one road to the next can be shorter than a car: look on past it
        if v.plan and v.plan[-1].road.keep:
            gap, speed = self._farther_round(v, v.plan[-1], v.ri + 1, dist)
            # (but someone farther on only matters once it's time to brake for them)
            if gap is not None and gap < max(0.0, v.speed ** 2 - speed ** 2) / (2 * v.p["usualNegAcc"]) + v.speed * self.interval + v.p["minGap"]:
                return gap, speed
        return None, None

    def _farther_round(self, v, lane, k, dist):
        """(gap to whoever is next ahead of v beyond lane, their speed) or (None, None), going round a roundabout.

        lane: on the k-th road of v's route; dist: metres from v to its end."""
        while lane.road.keep and dist <= LOOKAHEAD and k + 1 < len(v.route):
            nxt = [ll for ll in lane.links if ll.end.road is v.route[k + 1]]
            if not nxt:
                break
            for d in (nxt[0], nxt[0].end):
                occ = self._occ.get(d)
                if occ:
                    return dist + occ[0].pos - occ[0].length, occ[0].speed
                dist += d.length
            lane, k = nxt[0].end, k + 1
        return None, None

    def _may_go(self, v, link, dist):
        """Does the light, plus any traffic v must yield to, let it through?"""
        rl = link.road_link
        inter = rl.intersection
        if inter.stop is not None:
            return self._stop_sign(v, link, dist)
        if self._out and self._in_the_way(rl):
            return False
        if rl.give_way and not (self._gap(v, link, dist) and self._space_round(v, link)):
            return False
        if rl.type != "turn_left" or not inter.phases:
            if not inter.is_green(rl) and not self._slow_to_see_yellow(v, rl, dist):
                return self._right_on_red(v, link, dist)
            return not any(u.out is not ll for left in rl.crossed_by for ll in left.lane_links for u in self._occ.get(ll, ()))  # let it finish its turn
        if self._brushing(v, rl) or any(u.out is ll for ll in rl.lane_links for u in self._occ.get(ll, ())):  # (someone's out there waiting already)
            return False
        across = self._across(rl)
        # where a closure leaves one lane for every direction, left turns needn't stop first on the main green
        shared = link.start.moves and len(link.start.moves) > 1
        # during the main green: 0 flashing red (stop first, then yield), 1 no left turns, 2 flashing yellow (just yield)
        timing = getattr(self, "left_timing", 0)
        if not (inter.is_green(rl) or across and (shared or timing == 2 or timing == 0 and self.right_on_red and self._stopped(v, link, dist))):
            return False
        if not self._time_to_turn(v, link, dist):
            return False
        clear = max(CLEAR, math.sqrt(60 / v.p["usualPosAcc"]))  # s; to get across from a stop, which takes trucks longer
        return not across or not any(
            self._coming(ll, clear) for o in rl.oncoming for ll in o.lane_links)

    def _wait_at(self, link):
        """How far along link, a left turn, its driver can wait without being in the oncoming traffic's way."""
        if link.wait_at is None:
            theirs = [ll.poly.at(s)[:2] for o in link.road_link.oncoming for ll in o.lane_links for s in range(int(ll.length) + 1)]
            s = 0.0
            while s < link.length and all(math.dist(link.poly.at(s)[:2], q) > SIDE_BY_SIDE for q in theirs):
                s += 0.5
            link.wait_at = max(0.0, s - 0.5)
        return link.wait_at

    def _pull_out(self, v, link, dist):
        """May v pull out into the intersection to wait there for a gap to turn left? Only on a green it shares with the oncoming
        traffic, one at a time, and if it can still stop there."""
        rl = link.road_link
        return (rl.type == "turn_left" and rl.intersection.phases and rl.intersection.is_green(rl) and self._across(rl)
                and self._wait_at(link) > 2 and not any(self._occ.get(ll) for ll in rl.lane_links)
                and v.speed ** 2 / (2 * v.p["usualNegAcc"]) <= dist + self._wait_at(link)
                and not self._in_the_way(rl) and not self._brushing(v, rl) and self._room(link.end, v))

    def _can_finish(self, v):
        """v has pulled out to turn left: is there a gap, or has the light changed and the oncoming traffic stopped?"""
        rl = v.d.road_link
        inter = rl.intersection
        clear = max(CLEAR, math.sqrt(60 / v.p["usualPosAcc"]))
        for o in rl.oncoming:
            for ll in o.lane_links:
                if self._coming(ll, clear):
                    return False
                if not inter.is_green(o):  # someone too close to stop, or who hasn't seen the yellow yet?
                    u = (self._occ.get(ll.start) or [None])[-1]
                    left = ll.start.length - u.pos if u else 0.0
                    if u and u.plan and u.plan[0] is ll and u.speed > 1.0 and (
                            u.speed ** 2 / (2 * u.p["maxNegAcc"]) > left - 1 or self._slow_to_see_yellow(u, o, left)):
                        return False
        if inter.is_green(rl):
            return True
        return not any(self._occ.get(ll) for o in inter.road_links if o not in rl.oncoming and self._conflict(rl, o) for ll in o.lane_links)

    def _in_the_way(self, rl):
        """Is someone who pulled out to turn left still in the intersection, across movement rl's path?"""
        # (while they're waiting, the oncoming traffic can pass them, and so can anyone turning right on red)
        return any(u.d.road_link.intersection is rl.intersection and u.d.road_link is not rl and self._conflict(rl, u.d.road_link)
                   and not (u.out and (rl in u.d.road_link.oncoming or not rl.intersection.is_green(rl))) for u in self._out)

    def _brushing(self, v, left):
        """Must v let someone turning left from the other side go first, as there's no room to pass each other?"""
        for ll in (ll for o in left.brush for ll in o.lane_links):
            first = (self._occ.get(ll.start) or [None])[-1]
            if self._occ.get(ll) or first and first.num < v.num and first.plan and first.plan[0] is ll and first.d.length - first.pos < 15:
                return True
        return False

    @staticmethod
    def _conflict(a, b):
        """Do movements a and b (road links at one intersection) cross or join? A right turn only meets what turns into
        the same road; from opposite sides, two going straight or two turning left pass each other."""
        if a.clash is not None:
            return b in a.clash
        if a.start_road is b.start_road:
            return False
        if a.end_road is b.end_road:
            return True
        if "turn_right" in (a.type, b.type):
            return False
        return not (a.start_road.axis == b.start_road.axis and a.type == b.type)

    def _stop_sign(self, v, link, dist):
        """At a stop sign: stop at the line, then go in turn (all-way) or when the main street is clear (two-way).
        On the main street at a two-way stop: go, but a left turn waits for a gap in oncoming traffic."""
        rl, inter = link.road_link, link.road_link.intersection
        if any(self._conflict(rl, ll.road_link) and u.pos < PAST * ll.length
               for o in inter.road_links for ll in o.lane_links for u in self._occ.get(ll, ())):
            return False  # someone's crossing in front, and isn't yet past v's way
        stops = inter.stop == "all" or rl.start_road.axis == inter.stop
        clear = max(CLEAR, math.sqrt(60 / v.p["usualPosAcc"]))  # s; to get across from a stop
        if not stops:
            return rl.type != "turn_left" or not self._brushing(v, rl) and not any(self._coming(ll, clear) for o in rl.oncoming for ll in o.lane_links)
        if not self._stopped(v, link, dist):
            return False
        if v.stop_since is None:
            v.stop_since = self.time
        for lane in {ll.start for o in inter.road_links for ll in o.lane_links}:  # whoever stopped first, and would cross v's way, goes first
            u = (self._occ.get(lane) or [None])[-1]
            if u and u is not v and u.stop_since is not None and u.plan and u.plan[0].road_link.intersection is inter \
                    and (u.stop_since, u.num) < (v.stop_since, v.num) and self._conflict(rl, u.plan[0].road_link):
                return False
        if inter.stop == "all":
            return True
        # two-way: the main street must be clear far enough back for v to get across
        return not any(self._coming(ll, clear) for o in inter.road_links if o.start_road.axis != inter.stop
                       and self._conflict(rl, o) for ll in o.lane_links)

    def _gap(self, v, link, dist):
        """Is there a gap in the traffic link yields to (going round a roundabout) for v to join it?"""
        top = link.end.max_speed
        mine = self._turn_secs(v.p, v.speed, dist, link) + (self._reaction(v) if self.reactions and v.speed < 1.0 else 0.0)
        until = mine + GAP_AFTER + v.length / top
        road = link.end.road
        todo = [(ll, 0.0) for o in link.road_link.give_way for ll in o.lane_links]  # (lane or link, metres from its end to the join)
        seen = set()
        while todo:
            d, behind = todo.pop()
            if d in seen or behind > top * until + 10:
                continue
            seen.add(d)
            for u in self._occ.get(d, ()):
                far = behind + d.length - u.pos
                if road in u.route[u.ri:u.ri + 4] and mine - GAP_BEFORE < self._secs_to(u, far, top) < until:
                    return False
            if not d.is_link:
                todo += [(ll, behind + d.length) for ll in d.in_links]
            elif not d.road_link.give_way:  # those waiting to come in at the last entry yield too
                todo.append((d.start, behind + d.length))
        return True

    def _space_round(self, v, link):
        """Would the roundabout still have room to move with v on it? If a lane of it filled up all the way round, no one could get out."""
        first = link.end
        if not hasattr(first, "loop"):  # that lane all the way round: [lanes and links], or [] if it leaves before then
            first.loop, d = [], first
            while d and (d is not first or not first.loop):
                on = next((ll for ll in d.links if ll.end.road.keep), None)
                first.loop += [d, on]
                d = on and on.end
            if not d:
                first.loop = []
        if not first.loop:
            return True
        there = {u for d in first.loop for w in (d, *(() if d.is_link else d.in_links)) for u in self._occ.get(w, ())} - {v}
        return sum(u.length + u.p["minGap"] for u in (v, *there)) + SPARE <= sum(d.length for d in first.loop)

    @staticmethod
    def _secs_to(u, far, top):
        """Seconds for u to go far metres, speeding up to top if it's slower."""
        speed, acc = u.speed, u.p["usualPosAcc"]
        if speed >= top:
            return far / max(speed, 0.1)
        run = (top ** 2 - speed ** 2) / (2 * acc)
        return (math.sqrt(speed ** 2 + 2 * acc * far) - speed) / acc if far < run else (top - speed) / acc + (far - run) / top

    def _reaction(self, v):
        """v's driver's usual reaction time."""
        if v.react is None:
            v.react = REACTION[v.type] * self.moods.uniform(0.5, 1.5)
        return v.react

    def _slow_to_see_yellow(self, v, rl, dist):
        """Has the light just turned yellow, and v's driver, who can beat the red, not reacted yet?"""
        inter = rl.intersection
        return (self.reactions and not self.rl and v.speed > 1.0 and rl.index in inter.phases[inter.phase - 1][1]
                and inter.elapsed < min(1.0, self._reaction(v))
                and dist < v.speed * (inter.phases[inter.phase][0] - inter.elapsed - self.interval))

    def _start_up(self, v, acc, now, delay):
        """acc, held back if v is stopped and its driver hasn't reacted to being able to go yet."""
        if not self.reactions or v.speed >= STOPPED or acc < 0.4 * v.p["usualPosAcc"]:  # less than that is just inching forward
            v.ready = None
            return acc
        if v.ready is None:
            v.ready = now + delay()
        return acc * max(0.0, min(1.0, (now + self.interval - v.ready) / self.interval))

    def _start_delay(self, v, first):
        secs = self._reaction(v)
        if self.moods.random() < DISTRACTED:
            secs += self.moods.uniform(*DISTRACTION)
        return secs if first else max(0.0, secs - self.interval)  # seeing the one ahead move takes a step already

    def _time_to_turn(self, v, link, dist):
        """Can v finish turning left before the cross street's light turns green?"""
        rl, inter = link.road_link, link.road_link.intersection
        if self._turn_secs(v.p, v.speed, dist, link) <= self._until_cross(rl, inter.phase, inter.elapsed):
            return True
        # one too slow to ever make it goes while its own light is green, or it would never go
        rest = self._turn_secs(v.p, 0.0, v.p["minGap"], link) + (self._reaction(v) + self.interval if self.reactions else 0.0)
        return inter.is_green(rl) and rest > self._until_cross(rl, inter.phase)

    def _turn_secs(self, p, speed, dist, link):
        """How long it takes to get dist metres to the stop line and then along link."""
        top, acc, far = min(link.max_speed, p["maxSpeed"]), p["usualPosAcc"], dist + link.length
        if speed >= top:
            return 2 * dist / (speed + top) + link.length / top
        run = (top ** 2 - speed ** 2) / (2 * acc)  # m; to get up to speed
        if far < run:
            return (math.sqrt(speed ** 2 + 2 * acc * far) - speed) / acc
        return (top - speed) / acc + (far - run) / top

    def _until_cross(self, left, phase, elapsed=0.0):
        """Seconds until the street a left turn crosses has a green light. No limit if it goes at the same time, or lights are run by hand."""
        inter = left.intersection
        ours = {left.start_road, *(o.start_road for o in left.oncoming)}
        cross = {o.index for o in inter.road_links if o.start_road not in ours and o.type != "turn_right"}
        if self.rl or inter.phases[phase][1] & cross:
            return math.inf
        secs = -elapsed
        for k in range(len(inter.phases)):
            t, links = inter.phases[(phase + k) % len(inter.phases)]
            if links & cross:
                return secs
            secs += t
        return math.inf

    def _across(self, left):
        """Is the main light green, for a left turn to slip through a gap in the oncoming traffic?"""
        return any(left.intersection.is_green(o) for o in left.oncoming if o.type == "go_straight")

    def _coming(self, link, within=CLEAR):
        """Is anyone on this path through the intersection, or about to be?"""
        if any(u.out is not link for u in self._occ.get(link, ())):  # (not someone waiting there to turn left)
            return True
        if not link.road_link.intersection.is_green(link.road_link):
            return False
        for u in reversed(self._occ.get(link.start, ())):
            if link.start in self._behind and u.speed < 3.0:  # stuck behind someone waiting to turn left
                return False
            reach = min(u.speed * within + u.p["usualPosAcc"] * within ** 2 / 2, link.start.max_speed * within)
            if (not u.plan or u.plan[0] is link) and link.start.length - u.pos < reach and (
                    u.speed > 3.0 or self._room(link.end, u)):
                return True
            if u.speed < 1.0:  # standing there, so it's holding up everyone behind it
                return False
        return False

    def _right_on_red(self, v, link, dist):
        """May v turn right on red now? It must stop at the line first, then wait until it's clear."""
        if not self.right_on_red or link.road_link.type != "turn_right" or not self._stopped(v, link, dist):
            return False
        if link.road_link.clash and any(o.end_road is not link.end.road for o in link.road_link.clash):
            return False  # it's not the first road on the right, so there's traffic to cut across
        return not any(self._coming(other) for lane in link.end.road.lanes for other in lane.in_links
                       if other.road_link.type == "go_straight"  # left turns matter only in a lane v would cross or enter
                       or other.road_link is not link.road_link and lane.index >= link.end.index)

    def _stopped(self, v, link, dist):
        """Has v come to a stop at the line before turning on red?"""
        if v.stopped_for is not link.road_link and dist <= 6 and v.speed <= 0.5:
            v.stopped_for = link.road_link
        return v.stopped_for is link.road_link

    def _room(self, lane, v):
        """True if `lane` has space for v after the vehicles already heading into it."""
        need = v.length + v.p["minGap"]
        occ = self._occ.get(lane) or []
        tail = occ[0] if occ else None
        if occ and occ[0].speed > 3.0:  # moving away: they'll all have to fit behind whoever has stopped farther on
            tail = next((u for u in occ if u.speed < 1.0), None)
            if not tail:
                return True
            need += sum(u.length + u.p["minGap"] for u in occ if u.pos < tail.pos)
        for ll in lane.in_links:
            for u in self._occ.get(ll, ()):
                need += u.length + u.p["minGap"]
        if not lane.road.end.phases:  # no light to get stuck under: a short stretch (round a roundabout) needn't fit all of v
            need = min(need, lane.length)
        return (tail.pos - tail.length if tail else lane.length) >= need

    def _accel(self, v, lst, i):
        p, s = v.p, v.speed
        v0 = min(p["maxSpeed"], v.d.max_speed)
        if v.speed_cap is not None:
            v0 = min(v0, v.speed_cap)
        dist = v.d.length - v.pos
        far = -v.pos
        for d in (v.d, *v.plan):  # slow down for bends
            if not d.is_link:
                for a, b, top in d.slows:
                    if far + b > 0:
                        v0 = min(v0, math.sqrt(top ** 2 + p["usualNegAcc"] * max(far + a - 0.5 * s, 0.0)))  # (easing off in good time)
            far += d.length
        for nd in v.plan:  # slow down ahead of turns, and gently, from farther back, to look for a gap coming up to a roundabout
            if nd.is_link and nd.road_link.give_way:
                v0 = min(v0, math.sqrt(min(nd.max_speed, LOOKING) ** 2 + 2 * EASE_IN * p["usualNegAcc"] * max(dist, 0.0)))
            else:
                v0 = min(v0, math.sqrt(nd.max_speed ** 2 + 2 * p["usualNegAcc"] * max(dist, 0.0)))
            dist += nd.length
        ahead = [self._leader(v, lst, i), (self._stop_gap(v), 0.0)]
        if i + 1 == len(lst) and v.plan and not v.d.is_link and v.d.road.keep:  # whoever's going another way, but not clear of v's lane yet
            for ll in v.d.links:
                for d, back in ((ll, 0.0), (ll.end, ll.length)):
                    occ = self._occ.get(d)
                    if ll is not v.plan[0] and occ and back + occ[0].pos < occ[0].length:
                        ahead.append((v.d.length - v.pos + back + occ[0].pos - occ[0].length, occ[0].speed))
        if i + 1 == len(lst) and self._out:  # someone ahead has pulled out to turn left, and isn't clear of this lane yet
            ahead += [(v.d.length - v.pos + u.pos - u.length, u.speed) for u in self._out
                      if u.d.start is v.d and u.pos - u.length < self._wait_at(u.d)]
        ahead = [x for x in ahead if x[0] is not None]
        gap = min((g for g, _ in ahead), default=None)
        if v in self._giving:
            ahead.append(self._giving[v])
        pocket = self._turn_pocket(v)
        if pocket and v.d.index == 1 and self._occ.get(pocket):  # line up behind those already in the left-turn lane
            last = self._occ[pocket][0]
            if last.pos - last.length > v.pos:
                ahead.append((last.pos - last.length - v.pos, last.speed))
        acc = min([self._follow(v, g, ls, v0) for g, ls in ahead], default=p["usualPosAcc"] * (1 - (s / max(v0, 0.1)) ** 4))
        if v in self._easing:  # gently
            acc = min(acc, max(-p["usualNegAcc"] * EASE, self._follow(v, *self._easing[v], v0)))
        acc = max(-p["maxNegAcc"], min(p["maxPosAcc"], acc))
        first = i + 1 == len(lst)
        # someone watching for a gap, to turn on red, is ready to go
        if not v.d.is_link and not (first and v.plan and not v.plan[0].road_link.intersection.is_green(v.plan[0].road_link)):
            acc = self._start_up(v, acc, self.time, lambda: self._start_delay(v, first))
        return acc, gap

    def _follow(self, v, gap, lead_speed, v0=None):
        """Acceleration behind something `gap` metres ahead (Intelligent Driver Model)."""
        p, s = v.p, v.speed
        if lead_speed > s:  # it's pulling away: don't wait for the gap to open up, move off with it
            gap += (lead_speed - s) * p["headwayTime"]
        if v0 is None:
            v0 = min(p["maxSpeed"], v.d.max_speed)
        a, b = p["usualPosAcc"], p["usualNegAcc"]
        s_star = p["minGap"] + max(0.0, s * p["headwayTime"] + s * (s - lead_speed) / (2 * math.sqrt(a * b)))
        return a * (1 - (s / max(v0, 0.1)) ** 4) - a * (s_star / max(gap, 0.1)) ** 2

    def _human(self, v, acc):
        """Make v's acceleration less than perfect: it acts partly on what it saw a moment ago (more so the slower it is
        to react), and its foot isn't steady on the pedal."""
        if self.sluggish:
            was, v.last_acc = v.last_acc, acc
            if was is not None:
                late = min(1.0, self._reaction(v) / (4 * self.interval))  # a 1 s reaction: a quarter of last second's
                acc = late * was + (1 - late) * acc
        if self.wobble and v.speed > 1.0:
            acc += self.moods.gauss(0.0, self.wobble)
        return max(-v.p["maxNegAcc"], min(v.p["maxPosAcc"], acc))

    def _build_occ(self):
        occ = defaultdict(list)
        for v in self.vehicles.values():
            occ[v.d].append(v)
        for lst in occ.values():
            lst.sort(key=lambda v: v.pos)
        self._occ = occ
        self._behind = {v.d.start for v in self._out if v.out is v.d}  # lanes blocked by someone who has pulled out to turn left

    def next_step(self):
        dt = self.interval
        if not self.rl:
            for inter in self.net.intersections.values():
                inter.tick(dt)
        self._build_occ()
        if round(self.time / dt) % 10 == 0:
            self._hops, self._ways, self._queues = {}, {}, {}
        for v in self.vehicles.values():  # every so often, those in a long line think again
            if (round(self.time / dt) + v.num) % 10 == 0 and not v.d.is_link and v.ri + 1 < len(v.route):
                if v.d.length - v.pos > 2 * LANE_BY and self._suits(v.d, v, v.ri) and v.d.road.end.phases:
                    if self._line(v.d, v.pos) > 40:
                        self._reconsider(v, v.ri, v.pos)
                elif self.fastest and not v.d.road.end.phases and v.d.length - v.pos > (2 * LANE_BY if self._line(v.d, v.pos) > 40 else 400):
                    self._reconsider(v, v.ri, v.pos)  # (with nothing much ahead, only while there's plenty of road left to change lanes on)
        self._change_lanes()
        updates = [(v, *self._accel(v, lst, i)) for lst in self._occ.values() for i, v in enumerate(lst)]
        if self.wobble or self.sluggish:
            updates = [(v, self._human(v, acc), gap) for v, acc, gap in updates]
        entered = []  # vehicles starting a new block
        for v, acc, gap in updates:
            ns = max(0.0, v.speed + acc * dt)
            travel = (v.speed + ns) / 2 * dt
            if gap is not None and travel > gap - 0.5:  # hard no-collision guard
                travel = max(0.0, gap - 0.5)
                ns = min(ns, travel / dt)
            v.speed = ns
            v.pos += travel
            if ns < STOPPED and not v.d.is_link:
                if v.queued is not v.d:
                    v.queued_at = self.time
                v.queued = v.d
            while v.pos >= v.d.length:
                if not v.plan:
                    self._finish(v)
                    break
                v.pos -= v.d.length
                was, v.d = v.d, v.plan.pop(0)
                if v.d.is_link:
                    rl = v.d.road_link
                    if v.out is v.d:
                        self._out.add(v)
                    if self.fastest and was.road.end.stop is not None:
                        self._left_stop(was, v)
                    if v.stopped_for is rl and not rl.intersection.is_green(rl):
                        self.on_red.append((self.time + dt, (was.road.id, was.place)))
                        self.red_turns[was.road.id, was.place] += 1
                else:
                    self.crossings.append((self.time + dt, v.d.road.start))
                    self._out.discard(v)
                    v.out = None
                    v.ri += 1
                    v.stop_since = None
                    self._suit_speed(v, v.d.road)
                    v.plan = self._plan(v)
                    entered.append(v)
        self.time += dt
        while self.crossings and self.crossings[0][0] <= self.time - RECENT:
            self.crossings.popleft()
        while self.on_red and self.on_red[0][0] <= self.time - RECENT:
            self.red_turns[self.on_red.popleft()[1]] -= 1
        self.stopped.append(Counter(v.d.road_link.intersection if v.d.is_link else v.d.road.end
                                    for v in self.vehicles.values() if v.speed < STOPPED))
        while len(self.stopped) * dt > 60:
            self.stopped.popleft()
        self._build_occ()
        for v in entered:
            if v.id in self.vehicles and not v.d.is_link:
                self._reconsider(v, v.ri, v.pos)
        self._spawn()
        if self.record:
            self._record()

    def _finish(self, v):
        del self.vehicles[v.id]
        self.finished[v.type] += 1
        self.travel_time[v.type] += self.time + self.interval - v.created

    # ------------------------------------------------------------ replay
    def frame(self):
        """Snapshot of the current moment for the viewer."""
        vs = []
        for v in self.vehicles.values():
            x, y, a = v.d.poly.at(max(v.pos - v.length / 2, 0.0))
            # last number: 1 for a truck, plus twice what it's about to do (see TURNS; 0 if it's leaving the map)
            vs += [v.num, round(x, 1), round(y, 1), round(a, 2), v.length,
                   (v.type == "truck") + 2 * TURNS.get(self._move(v, v.ri), 0)]
        st = self.get_stats()
        return [round(self.time, 2),
                [st["running"], st["waiting"], st["finished"], st["avg_speed"], st["avg_travel_time"]],
                [i.phase for i in self._controlled()], vs, self.per_minute(), self.avg_stopped(), *self.lines()]

    def _record(self):
        self.frames.append(self.frame())

    def _shown(self):
        """Intersections drawn on the map."""
        return [i for i in self.net.intersections.values() if not i.virtual and not i.opening and not i.hidden and i.road_links]

    def per_minute(self):
        """Vehicles per minute through each intersection on the map, over the last 5 minutes."""
        count = Counter(inter for _, inter in self.crossings)
        minutes = min(max(self.time, 60.0), RECENT) / 60  # in the first minute: the count so far
        return [round(count[i] / minutes) for i in self._shown()]

    def avg_stopped(self):
        """Vehicles stopped at each intersection on the map, or on the blocks leading to it: last minute's average."""
        total = sum(self.stopped, Counter())
        return [round(total[i] / max(1, len(self.stopped))) for i in self._shown()]

    def lines(self):
        """For each lane that leads to a light: [vehicles in line on it], [greens it takes to clear them].

        The line reaches back to the last vehicle that has had to stop, even if it's rolling again by now."""
        counts, greens = [], []
        for lane in self._light_lanes():
            lst = self._occ.get(lane, [])
            line = lst[next((i for i, v in enumerate(lst) if v.queued is lane), len(lst)):]
            counts.append(len(line))
            greens.append(self._greens_needed(lane, line[::-1], self._red_turns(lane)) if line else 0)
        return counts, greens

    def _red_turns(self, lane):
        """How many vehicles have been turning on red from lane, per light cycle."""
        cycle = sum(t for t, _ in lane.road.end.phases)
        return round(self.red_turns[lane.road.id, lane.place] * cycle / min(RECENT, max(self.time, cycle)))

    def _greens_needed(self, lane, queue, on_red):
        """Green lights it takes to get queue (front first) past the stop line: 0.5 = half of one green.

        Assumes the way ahead is clear, and that on_red vehicles turn on red each cycle, as they have lately.
        None if this lane's light never turns green."""
        each = self._greens_each(lane, queue, on_red)
        return each and max(round(each[-1], 1), 1.1 if each[-1] > 1 else 0.1)

    def _greens_each(self, lane, queue, on_red):
        """The same, for each vehicle in the queue."""
        links = [v.plan[0] if v.plan else next(ll for ll in lane.links if lane.allows(ll)) for v in queue]
        inter = lane.road.end
        green = min((sum(t for t, ok in inter.phases if ll.road_link.index in ok) for ll in links), default=1)
        if not green:
            return None
        until = {ll: self._until_cross(ll.road_link, next(k for k, (_, ok) in enumerate(inter.phases) if ll.road_link.index in ok))
                 if ll.road_link.type == "turn_left" else math.inf for ll in set(links)}
        queue = [(lane.max_speed, ll, until[ll], v.type, *(v.p[k] for k in (
            "length", "minGap", "maxSpeed", "usualPosAcc", "usualNegAcc", "maxPosAcc", "maxNegAcc", "headwayTime")))
            for v, ll in zip(queue, links)]
        key = green, on_red, *queue
        if key not in self._clearing:
            if len(self._clearing) > 5000:
                self._clearing.clear()
            n, each = 0, []
            while queue:
                times = self._cross_times(queue, green)
                gone = len(times) if len(times) == len(queue) else max(1, len(times)) + on_red
                each += [n + min(1.0, times[i] / green) if i < len(times) else n + 1 for i in range(len(queue[:gone]))]
                n, queue = n + 1, queue[gone:]
            self._clearing[key] = each
        return self._clearing[key]

    def _cross_times(self, queue, green):
        """When each vehicle of a stopped queue crosses the stop line, for those that do on a light green this
        many seconds, or are too close to stop when it turns yellow."""
        names = "length", "minGap", "maxSpeed", "usualPosAcc", "usualNegAcc", "maxPosAcc", "maxNegAcc", "headwayTime"
        cars, at = [], 0.0
        for limit, link, until, kind, *vals in queue:
            p = dict(zip(names, vals))
            if self._turn_secs(p, 0.0, p["minGap"], link) + (REACTION[kind] + self.interval if self.reactions else 0.0) > until:
                until = math.inf  # as in _time_to_turn
            cars.append(SimpleNamespace(p=p, pos=at - p["minGap"], speed=0.0, limit=min(limit, p["maxSpeed"]), link=link, until=until, ready=None,
                                        react=REACTION[kind] if self.reactions else 0.0))
            at = cars[-1].pos - p["length"]
        times, t, dt = [], 0.0, self.interval
        while len(times) < len(cars):
            front = cars[len(times)]
            late = t >= green + (min(1.0, front.react) if front.link.road_link.type != "turn_left" else 0) or self._turn_secs(front.p, front.speed, -front.pos, front.link) > front.until - t
            if late and front.speed ** 2 / (2 * front.p["maxNegAcc"]) <= 0.5 - front.pos:
                break
            accs = {}
            for i in range(max(0, len(times) - 2), len(cars)):  # as in _accel
                c = cars[i]
                if i and c.speed == 0 == cars[i - 1].speed:
                    break  # nobody from here back has moved yet
                v0 = min(c.limit, math.sqrt(c.link.max_speed ** 2 + 2 * c.p["usualNegAcc"] * max(-c.pos, 0.0)))
                lead = cars[i - 1] if i - 1 in accs else SimpleNamespace(pos=1e6, speed=c.speed, p={"length": 0.0})
                acc = self._follow(c, lead.pos - lead.p["length"] - c.pos, lead.speed, v0)
                acc = max(-c.p["maxNegAcc"], min(c.p["maxPosAcc"], acc))
                delay = max(0.0, c.react + DISTRACTED * sum(DISTRACTION) / 2 - (dt if i else 0.0))  # on average
                accs[i] = self._start_up(c, acc, t, lambda: delay)
            for i, acc in accs.items():
                c = cars[i]
                speed = max(0.0, c.speed + acc * dt)
                move = (c.speed + speed) / 2 * dt
                if c.pos < 0 <= c.pos + move:
                    times.append(t + dt * -c.pos / move)
                c.pos, c.speed = c.pos + move, speed
            t += dt
        return times

    def _controlled(self):
        return [i for i in self.net.intersections.values() if i.phases]

    def _light_lanes(self):
        return [l for l in self.net.lanes if l.road.end.phases and l.links]

    def signals(self):
        """Stop lines for the viewer: which lights each lane obeys."""
        idx = {i.id: k for k, i in enumerate(self._controlled())}
        out = []
        for lane in self._light_lanes():
            x, y, a = lane.poly.at(lane.length)
            out.append([idx[lane.road.end.id], round(x, 2), round(y, 2), round(a, 3), lane.width,
                        sorted({ll.road_link.index for ll in lane.links if lane.allows(ll)})])
        return out

    @staticmethod
    def _full_width(lane):
        """lane's points after the first, as far as it's full width."""
        if not lane.taper:
            return lane.poly.pts[1:]
        s = lane.length - lane.taper
        return [p for p, c in zip(lane.poly.pts[1:], lane.poly.cum[1:]) if c < s] + [lane.poly.at(s)[:2]]

    @staticmethod
    def _wedge(lane):
        """The corners of the stretch where a merge lane narrows to nothing, along its left edge."""
        x0, y0, a0 = lane.poly.at(lane.length - lane.taper)
        x1, y1, a1 = lane.poly.at(lane.length)
        h = lane.width / 2
        return [(x0 - h * math.sin(a0), y0 + h * math.cos(a0)), (x0 + h * math.sin(a0), y0 - h * math.cos(a0)),
                (x1 - h * math.sin(a1), y1 + h * math.cos(a1))]

    def replay_data(self):
        r = lambda pts: [round(c, 2) for p in pts for c in p]
        ctrl = self._controlled()
        return {
            "interval": self.interval,
            "lanes": [[l.width] + r(([l.poly.at(l.length - l.pocket - TAPER)[:2]] if l.pocket else l.poly.pts[:1])
                                    + self._full_width(l)) for l in self.net.lanes],
            "tapers": [r(self._wedge(l)) for l in self.net.lanes if l.taper],
            "links": [r(l.poly.pts) for l in self.net.links],
            "intersections": [[*i.point, i.width] for i in self._shown()],
            # gaps in a median: [x, y, half as long, east-west (0) or north-south (1), half as wide as the street]
            "openings": [[*i.point, i.width, r.axis, r.median + sum(l.width for l in r.lanes if not l.pocket)]
                         for i in self.net.intersections.values() if i.opening for r in [i.road_links[0].start_road]],
            "roles": [[r for r in i.roles if r is not None] for i in self._shown()],
            "phases": [[sorted(p[1]) for p in i.phases] for i in ctrl],
            "signals": self.signals(),
            "frames": self.frames,
        }

    def save_replay_html(self, path):
        from .viewer import write_html
        write_html(self.replay_data(), path)

    # ------------------------------------------------------------ CityFlow-style API
    def get_current_time(self):
        return self.time

    def get_vehicle_count(self):
        return len(self.vehicles)

    def get_vehicles(self, include_waiting=False):
        ids = list(self.vehicles)
        if include_waiting:
            ids += [v.id for q in self.pending.values() for v in q]
        return ids

    def _lane_vehicles(self):
        out = {l.id: [] for l in self.net.lanes}
        for v in self.vehicles.values():
            if not v.d.is_link:
                out[v.d.id].append(v)
        return out

    def get_lane_vehicles(self):
        return {k: [v.id for v in vs] for k, vs in self._lane_vehicles().items()}

    def get_lane_vehicle_count(self):
        return {k: len(vs) for k, vs in self._lane_vehicles().items()}

    def get_lane_waiting_vehicle_count(self):
        return {k: sum(v.speed < STOPPED for v in vs) for k, vs in self._lane_vehicles().items()}

    def get_vehicle_speed(self):
        return {k: v.speed for k, v in self.vehicles.items()}

    def get_vehicle_info(self, vehicle_id):
        v = self.vehicles[vehicle_id]
        return {"running": True, "type": v.type, "speed": v.speed, "distance": v.pos,
                "drivable": v.d.id, "road": v.route[v.ri].id,
                "intersection": v.d.road_link.intersection.id if v.d.is_link else "",
                "route": " ".join(r.id for r in v.route[v.ri:])}

    def get_average_travel_time(self):
        """Mean travel time of finished + running vehicles (CityFlow definition)."""
        n = sum(self.finished.values()) + len(self.vehicles)
        total = sum(self.travel_time.values()) + sum(self.time - v.created for v in self.vehicles.values())
        return total / n if n else 0.0

    def set_tl_phase(self, intersection_id, phase_id):
        inter = self.net.intersections[intersection_id]
        inter.phase, inter.elapsed = phase_id, 0.0

    def set_vehicle_speed(self, vehicle_id, speed):
        self.vehicles[vehicle_id].speed_cap = speed

    def get_stats(self):
        speeds = [v.speed for v in self.vehicles.values()]
        queued = sum(len(q) for q in self.pending.values())
        return {
            "time": self.time,
            "running": len(speeds),
            "waiting": sum(s < STOPPED for s in speeds) + queued,
            "finished": sum(self.finished.values()),
            "avg_speed": round(sum(speeds) / len(speeds), 2) if speeds else 0.0,
            "avg_travel_time": round(self.get_average_travel_time(), 1),
            "by_type": {t: {"finished": self.finished[t],
                            "avg_travel_time": round(self.travel_time[t] / self.finished[t], 1) if self.finished[t] else None,
                            "running": sum(v.type == t for v in self.vehicles.values())}
                        for t in ("car", "truck")},
        }
