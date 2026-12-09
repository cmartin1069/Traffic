"""Microscopic traffic engine (IDM car-following, fixed-time or external signals).

API mirrors CityFlow's `cityflow.Engine` where it overlaps.
"""
import heapq
import json
import math
import os
import random
from collections import Counter, defaultdict, deque

from .roadnet import LaneLink, RoadNet

CAR = dict(length=4.5, width=1.9, maxPosAcc=3.0, maxNegAcc=6.0, usualPosAcc=2.0,
           usualNegAcc=3.0, minGap=2.5, maxSpeed=20.0, headwayTime=1.5)
TRUCK = dict(length=12.0, width=2.5, maxPosAcc=1.2, maxNegAcc=4.0, usualPosAcc=0.8,
             usualNegAcc=2.0, minGap=3.5, maxSpeed=15.0, headwayTime=2.2)
STOPPED = 0.1  # m/s; below this a vehicle counts as waiting (CityFlow convention)
LOOKAHEAD = 250.0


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
        self.speed_cap = None


class Engine:
    def __init__(self, config_file=None, *, roadnet=None, flows=None, interval=1.0, seed=0,
                 rl_traffic_light=False, turn_speed=8.33, record=True):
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
        self.net = RoadNet(roadnet, turn_speed)
        self.flow_data = flows or []
        self.interval, self.seed = float(interval), seed
        self.rl = rl_traffic_light
        self.record = record
        self.reset()

    # ------------------------------------------------------------------ setup
    def reset(self, seed=False):
        self.time = 0.0
        self.rng = random.Random(self.seed)
        self.vehicles = {}
        self.pending = defaultdict(deque)  # first road id -> queued vehicles
        self.finished = Counter()
        self.travel_time = Counter()
        self.frames = []
        self._num = 0
        self._occ = {}
        for inter in self.net.intersections.values():
            inter.phase, inter.elapsed = 0, 0.0
        self.flows = []
        for i, f in enumerate(self.flow_data):
            self.flows.append(dict(f, _i=i, _n=0, _next=float(f.get("startTime", 0)),
                                   _route=self._resolve(f["route"])))
        self._spawn()
        if self.record:
            self._record()

    def _shortest(self, a, b):
        """Shortest path from road a to road b, picked at random among equally short ones."""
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
                nd = d + self.net.roads[w].lanes[0].length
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
    def _load(self, drivable):
        return len(self._occ.get(drivable, ()))

    def _first_lane(self, v):
        road = v.route[0]
        nxt = v.route[1] if len(v.route) > 1 else None
        cands = [l for l in road.lanes if not l.closed and (nxt is None or l.leads_to(nxt))]
        return min(cands or road.lanes, key=lambda l: (self._load(l), l.index))

    def _plan(self, v):
        """Pick the lane link (and target lane) to use at the end of the current lane."""
        if v.ri + 1 >= len(v.route):
            return []
        nr = v.route[v.ri + 1]
        after = v.route[v.ri + 2] if v.ri + 2 < len(v.route) else None
        opts = [ll for ll in v.d.links if ll.end.road is nr and not ll.end.closed]
        if not opts:  # wrong lane and no lane changing: borrow any link to the next road
            opts = [ll for l in v.d.road.lanes for ll in l.links if ll.end.road is nr]
        good = [ll for ll in opts if after is None or ll.end.leads_to(after)] or opts
        ll = min(good, key=lambda ll: (self._load(ll.end), ll.end.index))
        return [ll, ll.end]

    def close_lanes(self, lanes):
        """Close exactly these lanes (reopening any others), leaving each road at least one open lane.

        Vehicles stop entering a closed lane; those already in it drive on out. If that shuts every
        lane a turn is allowed from, the nearest open lane takes the turn over.
        """
        for lane in self.net.lanes:
            lane.closed = False
        for lane in lanes:
            lane.closed = any(l is not lane and not l.closed for l in lane.road.lanes)
        for inter in self.net.intersections.values():
            for rl in inter.road_links:
                starts = list(dict.fromkeys(ll.start for ll in rl.lane_links if not ll.covers))
                if not starts or any(not ll.start.closed and ll.usable for ll in rl.lane_links):
                    continue
                lane = min((l for l in rl.start_road.lanes if not l.closed),
                           key=lambda l: min(abs(l.index - s.index) for s in starts))
                covers = [l for l in rl.start_road.lanes if l.closed]
                for end in dict.fromkeys(ll.end for ll in rl.lane_links if not ll.covers):
                    ll = LaneLink(rl, lane, end, self.net.turn_speed)
                    ll.covers = covers
                    lane.links.append(ll)
                    end.in_links.append(ll)
                    rl.lane_links.append(ll)
                    self.net.links.append(ll)
        for v in self.vehicles.values():  # change target lane if it just closed
            if not v.d.is_link and v.plan and v.plan[-1].closed:
                v.plan = self._plan(v)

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
                lane = self._first_lane(v)
                occ = self._occ.setdefault(lane, [])
                last = occ[0] if occ else None
                if last and last.pos - last.length < v.p["minGap"] + 1.0:
                    break
                q.popleft()
                v.d, v.pos = lane, 0.0
                v.speed = min(v.p["maxSpeed"], lane.max_speed)
                if last:
                    gap = last.pos - last.length
                    v.speed = min(v.speed, last.speed + gap / 4)
                v.plan = self._plan(v)
                occ.insert(0, v)
                self.vehicles[v.id] = v

    def _leader(self, v, lst, i):
        """(gap to obstacle ahead, its speed) or (None, None) if road is clear."""
        if i + 1 < len(lst):
            ld = lst[i + 1]
            return ld.pos - ld.length - v.pos, ld.speed
        dist = v.d.length - v.pos
        for k, nd in enumerate(v.plan):
            if k == 0 and nd.is_link and (not nd.road_link.intersection.is_green(nd.road_link)
                                           or not self._room(nd.end, v)):
                # red light or blocked exit ("don't block the box"): stop at the line,
                # unless too close to stop safely (dilemma zone)
                if v.speed ** 2 / (2 * v.p["maxNegAcc"]) <= dist + 0.5:
                    return dist, 0.0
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
        return None, None

    def _room(self, lane, v):
        """True if `lane` has space for v after the vehicles already heading into it."""
        occ = self._occ.get(lane)
        free = occ[0].pos - occ[0].length if occ else lane.length
        if occ and occ[0].speed > 3.0:  # queue is moving away
            return True
        for ll in lane.in_links:
            for u in self._occ.get(ll, ()):
                free -= u.length + u.p["minGap"]
        return free >= v.length + v.p["minGap"]

    def _accel(self, v, lst, i):
        p, s = v.p, v.speed
        v0 = min(p["maxSpeed"], v.d.max_speed)
        if v.speed_cap is not None:
            v0 = min(v0, v.speed_cap)
        dist = v.d.length - v.pos
        for nd in v.plan:  # slow down ahead of turns
            v0 = min(v0, math.sqrt(nd.max_speed ** 2 + 2 * p["usualNegAcc"] * max(dist, 0.0)))
            dist += nd.length
        a, b = p["usualPosAcc"], p["usualNegAcc"]
        acc = a * (1 - (s / max(v0, 0.1)) ** 4)
        gap, lead_speed = self._leader(v, lst, i)
        if gap is not None:  # Intelligent Driver Model interaction term
            s_star = p["minGap"] + max(0.0, s * p["headwayTime"] + s * (s - lead_speed) / (2 * math.sqrt(a * b)))
            acc -= a * (s_star / max(gap, 0.1)) ** 2
        return max(-p["maxNegAcc"], min(p["maxPosAcc"], acc)), gap

    def _build_occ(self):
        occ = defaultdict(list)
        for v in self.vehicles.values():
            occ[v.d].append(v)
        for lst in occ.values():
            lst.sort(key=lambda v: v.pos)
        self._occ = occ

    def next_step(self):
        dt = self.interval
        if not self.rl:
            for inter in self.net.intersections.values():
                inter.tick(dt)
        self._build_occ()
        updates = [(v, *self._accel(v, lst, i)) for lst in self._occ.values() for i, v in enumerate(lst)]
        for v, acc, gap in updates:
            ns = max(0.0, v.speed + acc * dt)
            travel = (v.speed + ns) / 2 * dt
            if gap is not None and travel > gap - 0.5:  # hard no-collision guard
                travel = max(0.0, gap - 0.5)
                ns = min(ns, travel / dt)
            v.speed = ns
            v.pos += travel
            while v.pos >= v.d.length:
                if not v.plan:
                    self._finish(v)
                    break
                v.pos -= v.d.length
                v.d = v.plan.pop(0)
                if not v.d.is_link:
                    v.ri += 1
                    v.plan = self._plan(v)
        self.time += dt
        self._build_occ()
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
            vs += [v.num, round(x, 1), round(y, 1), round(a, 2), v.length, 1 if v.type == "truck" else 0]
        st = self.get_stats()
        return [round(self.time, 2),
                [st["running"], st["waiting"], st["finished"], st["avg_speed"], st["avg_travel_time"]],
                [i.phase for i in self._controlled()], vs]

    def _record(self):
        self.frames.append(self.frame())

    def _controlled(self):
        return [i for i in self.net.intersections.values() if i.phases]

    def replay_data(self):
        r = lambda pts: [round(c, 2) for p in pts for c in p]
        ctrl = self._controlled()
        idx = {i.id: k for k, i in enumerate(ctrl)}
        signals = []
        for lane in self.net.lanes:
            inter = lane.road.end
            if inter.id in idx and lane.links:
                x, y, a = lane.poly.at(lane.length)
                signals.append([idx[inter.id], round(x, 2), round(y, 2), round(a, 3), lane.width,
                                sorted({ll.road_link.index for ll in lane.links})])
        return {
            "interval": self.interval,
            "lanes": [[l.width] + r(l.poly.pts) for l in self.net.lanes],
            "links": [r(l.poly.pts) for l in self.net.links],
            "intersections": [[*i.point, i.width] for i in self.net.intersections.values()
                              if not i.virtual and i.road_links],
            "phases": [[sorted(p[1]) for p in i.phases] for i in ctrl],
            "signals": signals,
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
