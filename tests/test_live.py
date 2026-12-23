import http.client
import json
import math
import random
import threading
import unittest
from collections import Counter

from traffic_sim import CAR, Engine, grid
from traffic_sim import settings as S
from traffic_sim.engine import Vehicle
from traffic_sim.live import SLIDERS, LiveEngine, make_server, with_sliders

DEMAND, TRUCKS = "traffic.vehicles_per_hour_per_entry", "traffic.truck_percent"
LIMIT, GREEN, LEFT = "roads.speed_limit_mph", "signals.through_green_seconds", "signals.left_turn_green_seconds"


def engine(**values):
    if "roads.lanes_per_direction" in values:  # these tests mean every street
        values.setdefault("roads.lanes_north_south", values["roads.lanes_per_direction"])
    return LiveEngine(with_sliders(S.DEFAULTS, values))


def run(e, steps):
    for _ in range(steps):
        e.next_step()


def move(e, **values):
    e.tune(with_sliders(e.cfg, values))


class RouteTest(unittest.TestCase):
    def test_equal_routes_are_shared_and_repeatable(self):
        net = grid(3, 3)
        def routes():
            e = Engine(roadnet=net, seed=1, record=False)
            return [tuple(e._shortest("road_0_1_0", "road_3_3_0")) for _ in range(200)]
        a = routes()
        self.assertEqual(len(set(a)), 6)  # 2 across + 2 up, after the first road: 6 ways
        self.assertEqual({len(r) for r in a}, {6})
        self.assertEqual(a, routes())


class LiveSliderTest(unittest.TestCase):
    def test_demand(self):
        e = engine(**{DEMAND: 0})
        run(e, 120)
        self.assertEqual(e._num, 0)
        move(e, **{DEMAND: 600})
        run(e, 600)
        self.assertAlmostEqual(e._num, 600 * 12 / 6, delta=150)

    def test_trucks_affects_new_arrivals(self):
        e = engine(**{TRUCKS: 0})
        run(e, 120)
        before = set(e.vehicles)
        self.assertEqual({v.type for v in e.vehicles.values()}, {"car"})
        move(e, **{TRUCKS: 100})
        run(e, 120)
        new = {v.type for k, v in e.vehicles.items() if k not in before}
        self.assertEqual(new, {"truck"})

    def test_light_times(self):
        e = engine(**{DEMAND: 0})
        inter = e._controlled()[0]
        def cycle():  # seconds each phase really lasts
            seen, start = [], inter.phase
            run(e, 1)
            while inter.phase == start:
                run(e, 1)
            for _ in range(8):
                p, n = inter.phase, 0
                while inter.phase == p:
                    run(e, 1)
                    n += 1
                seen.append((p, n))
            return [n for _, n in sorted(seen)]
        self.assertEqual(cycle(), [30, 3, 15, 3] * 2)
        move(e, **{GREEN: 50, LEFT: 8})
        self.assertEqual(cycle(), [50, 3, 8, 3] * 2)

    def test_speed_limit(self):
        e = engine(**{DEMAND: 100, TRUCKS: 50})
        top = lambda: {t: max(v.speed for v in e.vehicles.values() if v.type == t) / S.MPH for t in ("car", "truck")}
        run(e, 200)
        self.assertLess(top()["car"], 40.5)
        move(e, **{LIMIT: 60})
        fastest = {"car": 0, "truck": 0}
        for _ in range(400):
            run(e, 1)
            fastest = {t: max(fastest[t], s) for t, s in top().items()}
        self.assertGreater(fastest["car"], 50)
        self.assertLess(fastest["car"], 60.5)
        self.assertGreater(fastest["truck"], 42)
        move(e, **{LIMIT: 20})
        run(e, 60)
        self.assertLess(top()["car"], 20.5)

    def test_following_gaps_reach_vehicles_already_driving(self):
        e = engine(**{TRUCKS: 50})
        run(e, 200)
        move(e, **{"cars.following_time_seconds": 2.9, "trucks.following_time_seconds": 3.9})
        gaps = {(v.type, v.p["headwayTime"]) for v in e.vehicles.values()}
        self.assertEqual(gaps, {("car", 2.9), ("truck", 3.9)})

    def test_acceleration(self):
        def zero_to_thirty(kind, rate):
            e = engine(**{DEMAND: 0, "roads.block_length_feet": 2000})
            move(e, **{f"{kind}s.acceleration_mph_per_sec": rate, DEMAND: 60, TRUCKS: 100 * (kind == "truck")})
            while not e.vehicles:
                e.next_step()
            move(e, **{DEMAND: 0})
            v = next(iter(e.vehicles.values()))
            v.speed, n = 0.0, 0
            while v.speed < 30 * S.MPH:
                e.next_step()
                n += 1
            return n
        for kind, slow, fast in (("car", 2, 9), ("truck", 1, 4)):
            self.assertGreater(zero_to_thirty(kind, slow), 1.8 * zero_to_thirty(kind, fast))
        e = engine(**{TRUCKS: 50})
        run(e, 200)
        move(e, **{"cars.acceleration_mph_per_sec": 6, "trucks.acceleration_mph_per_sec": 3})
        for v in e.vehicles.values():  # reaches vehicles already driving
            self.assertEqual(v.p["usualPosAcc"], 2.68 if v.type == "car" else 1.34)

    def test_road_sliders(self):
        e = engine(**{"roads.lanes_per_direction": 2, "roads.grid_rows": 4, "roads.block_length_feet": 600})
        self.assertEqual(len(e._controlled()), 16)
        self.assertEqual({len(r.lanes) for r in e.net.roads.values()}, {2})
        xs = sorted({i.point[0] for i in e._controlled()})
        self.assertAlmostEqual(xs[1] - xs[0], 600 * S.FT, places=3)

    def test_out_of_range_values_are_held(self):
        lo = with_sliders(S.DEFAULTS, {f"{s}.{k}": float("-inf") for s, k, *_ in SLIDERS})
        hi = with_sliders(S.DEFAULTS, {f"{s}.{k}": 1e99 for s, k, *_ in SLIDERS})
        with_sliders(S.DEFAULTS, {DEMAND: float("nan")})
        self.assertEqual((lo["roads"]["grid_rows"], hi["roads"]["grid_rows"], hi["roads"]["grid_cols"]), (1, 5, 5))

    def test_no_overlaps_while_sliders_are_yanked_around(self):
        rng = random.Random(4)
        for lanes in (1, 2, 4):
            for size in (1, 3):
                e = engine(**{"roads.lanes_per_direction": lanes, "roads.grid_rows": size, "roads.block_length_feet": 500})
                for k in range(400):
                    if k % 20 == 0:
                        move(e, **{f"{s}.{key}": rng.uniform(lo, hi) for s, key, _, lo, hi, _, _, g in SLIDERS if g[:5] != "Roads"})
                    e.next_step()
                    for lst in e._occ.values():
                        for a, b in zip(lst, lst[1:]):
                            self.assertGreaterEqual(b.pos - b.length - a.pos, -0.01)
                self.assertGreater(sum(e.finished.values()), 0)


class ArrivalTest(unittest.TestCase):
    def test_entries_and_exits_are_random_and_even(self):
        e = engine()
        ins, outs = [], Counter()
        seen = set()
        for _ in range(3600):
            e.next_step()
            for v in e.vehicles.values():
                if v.num not in seen:
                    seen.add(v.num)
                    ins.append((v.num, v.route[0].id))
                    outs[v.route[-1].id] += 1
        ins = [road for _, road in sorted(ins)]
        for counts in (Counter(ins), outs):
            self.assertEqual(len(counts), 12)
            for n in counts.values():
                self.assertAlmostEqual(n / len(ins), 1 / 12, delta=0.02)
        repeats = sum(a == b for a, b in zip(ins, ins[1:])) / len(ins)
        self.assertAlmostEqual(repeats, 1 / 12, delta=0.03)  # no pattern from one vehicle to the next


ROAD = "road_1_2_0"  # an inner block


def lane_numbers(e, *lanes):
    return [i for i, l in enumerate(e.net.lanes) if l.road.id == ROAD and l.index in lanes]


class LaneRuleTest(unittest.TestCase):
    def turns(self, e, steps):
        """(lane, movement) pairs used at the end of ROAD."""
        used = set()
        for _ in range(steps):
            e.next_step()
            used |= {(l.index, ll.road_link.type) for l in e.net.roads[ROAD].lanes for ll in l.links if e._occ.get(ll)}
        return used

    def test_turns_come_from_the_right_lanes(self):
        L, S_, R = "turn_left", "go_straight", "turn_right"
        rules = {1: {(0, L), (0, S_), (0, R)}, 2: {(0, L), (1, S_), (1, R)},
                 3: {(0, L), (1, S_), (2, S_), (2, R)}, 4: {(0, L), (1, S_), (2, S_), (3, S_), (3, R)}}
        for n, rule in rules.items():
            e = engine(**{"roads.lanes_per_direction": n, DEMAND: 500 if n > 2 else 300})
            run(e, 200)
            self.assertEqual(self.turns(e, 900), rule, n)

    def test_left_lane_is_left_only_just_for_the_last_50_feet(self):
        e = engine(**{"roads.lanes_per_direction": 2})
        before = inside = 0
        for _ in range(1200):
            e.next_step()
            for l in e.net.lanes:
                if l.index == 0 and l.left_only:
                    for v in e._occ.get(l, ()):
                        if v.route[v.ri + 1] not in l.exits:  # not turning left
                            if v.pos > l.length - 50 * S.FT:
                                inside += 1
                            else:
                                before += 1
        self.assertGreater(before, 500)
        self.assertEqual(inside, 0)

    def test_leftmost_open_lane_turns_left_when_a_lane_is_closed(self):
        L, S_, R = "turn_left", "go_straight", "turn_right"
        for shut, rule in (([0], {(1, L), (2, S_), (2, R)}), ([2], {(0, L), (1, S_), (1, R)}), ([1, 2], {(0, L), (0, S_), (0, R)})):
            e = engine()
            run(e, 200)
            e.place([(i, None) for i in lane_numbers(e, *shut)])
            run(e, 400)
            self.assertEqual(self.turns(e, 800), rule, shut)
            e.place([])
            run(e, 300)
            self.assertLessEqual(self.turns(e, 600), {(0, L), (1, S_), (2, S_), (2, R)})


    def test_no_lane_changes_within_100_feet_of_an_intersection(self):
        e = engine(**{DEMAND: 450})
        e.widen([4])  # left-turn lanes too
        moves, move_over = [], e._move_over

        def watch(v, lane, care=1.0):
            near = min(v.pos, v.d.length - v.pos)
            if move_over(v, lane, care):
                moves.append(near)
                return True
        e._move_over = watch
        stopped = 0
        for _ in range(1200):
            e.next_step()
            for v in e.vehicles.values():  # and nobody waits there to change lanes
                stopped += e._wrong_lane(v) and v.d.length - v.pos < 90 * S.FT and v.speed < 0.5
        self.assertGreater(len(moves), 500)
        self.assertGreaterEqual(min(moves), 100 * S.FT - 0.1)
        self.assertEqual(stopped, 0)


class LightTest(unittest.TestCase):
    def test_only_the_left_lane_has_its_own_light(self):
        for n in (2, 3, 4):
            e = engine(**{"roads.lanes_per_direction": n})
            for road in e.net.roads.values():
                if road.end.phases:
                    green = [[any(ll.road_link.index in links for ll in lane.links) for _, links in road.end.phases]
                             for lane in road.lanes]  # lane by lane: is it green in each phase?
                    self.assertTrue(all(g == green[1] for g in green[1:]))  # straight and right lanes match
                    self.assertFalse(any(a and b for a, b in zip(green[0], green[1])))  # left goes separately
                    self.assertEqual([sum(g) for g in green[:2]], [1, 1])

    def cross(self, route, others=(), phase=4, steps=120):
        """Send one eastbound car at a light held for north-south traffic. Returns when it entered the
        junction (or None), its slowest speed before that, and the cross traffic in the junction then."""
        flow = lambda r, t0, t1, every, kind=CAR: {"vehicle": kind, "route": r, "interval": every, "startTime": t0, "endTime": t1}
        e = Engine(roadnet=grid(1, 1, lanes=2), flows=[flow(route, 0, 0, 1)] + [flow(*o) for o in others],
                   rl_traffic_light=True, record=False)
        e.set_tl_phase("intersection_1_1", phase)
        me, slowest = next(iter(e.vehicles.values())), 99
        for _ in range(steps):
            e.next_step()
            if me.d.is_link:
                return e.time, slowest, [v for v in e.vehicles.values() if v is not me and v.d.is_link]
            slowest = min(slowest, me.speed)
        return None, slowest, []

    def test_right_turn_on_red_stops_first_then_goes_when_clear(self):
        RIGHT, STRAIGHT, LEFT = (["road_0_1_0", f"road_1_1_{d}"] for d in (3, 0, 1))
        SOUTHBOUND = ["road_1_2_3", "road_1_1_3"]  # cross traffic with the green, into the same road
        when, slowest, _ = self.cross(RIGHT)
        self.assertLess(slowest, 0.5)  # came to a stop
        self.assertLess(when, 50)
        busy, _, crossing = self.cross(RIGHT, [(SOUTHBOUND, 0, 60, 3)])
        self.assertGreater(busy, when + 20)  # waited for the stream of cross traffic
        self.assertEqual(crossing, [])
        self.assertIsNone(self.cross(STRAIGHT)[0])  # only right turns may go on red
        self.assertIsNone(self.cross(LEFT)[0])
        _, rolling, _ = self.cross(RIGHT, phase=0)
        self.assertGreater(rolling, 3)  # no need to stop on green

    def test_left_turn_on_red_arrow(self):
        LEFT = ["road_0_1_0", "road_1_1_1"]
        ONCOMING = ["road_2_1_2", "road_1_1_2"]
        when, slowest, _ = self.cross(LEFT, phase=0)  # main light green, arrow red, nobody coming
        self.assertLess(slowest, 0.5)  # came to a stop
        self.assertLess(when, 50)
        busy, _, crossing = self.cross(LEFT, [(ONCOMING, 0, 60, 3)], phase=0)
        self.assertGreater(busy, when + 20)  # waited for the oncoming stream
        self.assertEqual(crossing, [])
        parked = {**CAR, "maxSpeed": 0, "usualPosAcc": 1e-6, "maxPosAcc": 1e-6}
        self.assertIsNone(self.cross(LEFT, [(["road_1_1_1"], 0, 0, 1, parked)], phase=0)[0])  # no space past the light
        self.assertIsNone(self.cross(LEFT, phase=4)[0])  # not through the cross street's green light

    def test_left_turn_on_red_waits_for_oncoming_right_turns_too(self):
        LEFT, RIGHT = ["road_0_1_0", "road_1_1_1"], ["road_2_1_2", "road_1_1_1"]
        when = self.cross(LEFT, phase=0)[0]
        busy, _, crossing = self.cross(LEFT, [(RIGHT, 0, 60, 3)], phase=0)
        self.assertGreater(busy, when + 20)
        self.assertEqual(crossing, [])

    def test_nobody_turns_left_against_oncoming_traffic_or_a_green_cross_street(self):
        def body(v):  # points along the middle of it
            spots = [v.pos - k * v.length / 4 for k in range(5)]
            return [(v.d if s >= 0 else v.d.start).poly.at(s if s >= 0 else max(0, v.d.start.length + s))[:2] for s in spots]

        def apart(u, v):
            return min(math.dist(a, b) for a in body(u) for b in body(v))

        for lanes, demand in ((1, 200), (3, 450)):
            e = engine(**{"roads.lanes_per_direction": lanes, DEMAND: demand})
            turns, late, waited = set(), set(), set()
            for _ in range(1200):
                e.next_step()
                e._build_occ()
                for rl in (ll for i in e._controlled() for ll in i.road_links if ll.type == "turn_left"):
                    inter = rl.intersection
                    ours = {rl.start_road, *(o.start_road for o in rl.oncoming)}
                    for v in (v for ll in rl.lane_links for v in e._occ.get(ll, ())):
                        if v.out is v.d:  # pulled out to wait for a gap, clear of the oncoming traffic's path
                            self.assertLess(v.pos, e._wait_at(v.d) + 0.5)
                            waited.add(v)
                            continue
                        cross = [o for o in inter.road_links if o.start_road not in ours]
                        if v not in waited:  # (a driver caught waiting when the light changed still has to get out of there)
                            if v not in turns:
                                self.assertFalse(any(inter.is_green(o) for o in cross))
                            if any(inter.is_green(o) for o in cross):
                                late.add(v)
                        turns.add(v)
                        if e._across(rl):
                            coming = [u for o in rl.oncoming for ll in o.lane_links for u in e._occ.get(ll, ())]
                            if lanes > 1:
                                self.assertFalse(coming)
                            # (with one lane, a car that was stuck may set off as v gets out of its way)
                            self.assertTrue(all(apart(u, v) > 10 for u in coming))
                        if v in waited:  # cross traffic lets it finish
                            self.assertTrue(all(apart(u, v) > 3 for o in cross for ll in o.lane_links
                                                for u in e._occ.get(ll, ()) if u.out is not ll))
            self.assertGreater(len(turns), 200)
            self.assertLess(len(late), len(turns) / 50)  # still finishing the turn
            self.assertEqual(bool(waited), lanes == 1)  # nobody pulls out to wait where there's an arrow

    def test_a_line_starts_up_promptly_on_green(self):
        truck = S.vehicle_params(S.DEFAULTS["trucks"], "truck")
        for kind, wait, last in ((CAR, 1, 8), (truck, 2, 12)):
            flow = {"vehicle": kind, "route": ["road_0_1_0", "road_1_1_0"], "interval": 5, "startTime": 0, "endTime": 30}
            e = Engine(roadnet=grid(1, 1, lanes=1), flows=[flow], rl_traffic_light=True, record=False, reactions=False)
            e.set_tl_phase("intersection_1_1", 2)
            run(e, 90)
            line = sorted(e.vehicles.values(), key=lambda v: -v.pos)
            e.set_tl_phase("intersection_1_1", 0)
            moving = {}
            for t in range(30):
                e.next_step()
                for v in line:
                    if v.speed > 0.5:
                        moving.setdefault(v, t)
            starts = [moving[v] for v in line]
            self.assertEqual(len(starts), 7)
            self.assertLessEqual(max(b - a for a, b in zip(starts, starts[1:])), wait)  # seconds after the one ahead
            self.assertLess(starts[-1], last)

    def test_drivers_take_a_moment_to_react_to_a_green_light(self):
        delays = {}
        for name, kind in (("car", CAR), ("truck", S.vehicle_params(S.DEFAULTS["trucks"], "truck"))):
            flow = {"vehicle": kind, "route": ["road_0_1_0", "road_1_1_0"], "interval": 1, "startTime": 0, "endTime": 0}
            waits = []
            for seed in range(120):
                e = Engine(roadnet=grid(1, 1, lanes=1), flows=[flow], rl_traffic_light=True, record=False, seed=seed)
                e.set_tl_phase("intersection_1_1", 2)
                run(e, 60)
                v = next(iter(e.vehicles.values()))
                was, at = v.pos, e.time
                e.set_tl_phase("intersection_1_1", 0)
                while v.speed < 1:
                    e.next_step()
                # how long it stood there: the time taken, less the time to get up to this speed
                waits.append(e.time - at - v.speed / v.p["usualPosAcc"])
            delays[name] = sorted(waits)
        for name, typical, slowest in (("car", 1.0, 6), ("truck", 1.5, 7)):
            d = delays[name]
            self.assertAlmostEqual(d[len(d) // 2], typical, delta=0.4)
            self.assertGreater(d[0], 0.1)
            self.assertLess(d[-1], slowest)
            self.assertLess(sum(x > 3 for x in d), len(d) * 0.2)  # distracted
            self.assertGreater(sum(x > 3 for x in d), 0)
        self.assertGreater(sum(delays["truck"]), sum(delays["car"]) * 1.15)

    def test_slow_to_brake_for_yellow_but_never_runs_red(self):
        e = engine(**{TRUCKS: 40})
        yellow, seen = 0, set()
        for _ in range(1200):
            e.next_step()
            for v in e.vehicles.values():
                if v.d.is_link and v.d.road_link.type == "go_straight" and (v, v.ri) not in seen:
                    seen.add((v, v.ri))
                    inter = v.d.road_link.intersection
                    self.assertTrue(inter.is_green(v.d.road_link) or not inter.phases[inter.phase][1])
                    yellow += not inter.is_green(v.d.road_link)
        self.assertGreater(yellow, 20)

    def test_one_lane_shares_one_light(self):
        e = engine(**{"roads.lanes_per_direction": 1})
        for road in e.net.roads.values():
            if road.end.phases:
                mine = {rl.index for rl in road.end.road_links if rl.start_road is road}
                green = [mine & links for _, links in road.end.phases]
                self.assertEqual(len(green), 4)  # each way: green, yellow
                self.assertEqual(sum(g == mine for g in green), 1)  # all its turns at once...
                self.assertEqual(sum(not g for g in green), 3)  # ...and red the rest of the time

    def test_left_turn_yields_where_there_is_no_arrow(self):
        flow = lambda r, t1, every: {"vehicle": CAR, "route": r, "interval": every, "startTime": 0, "endTime": t1}
        left, oncoming = ["road_0_1_0", "road_1_1_1"], ["road_2_1_2", "road_1_1_2"]

        def crossed(flows):
            e = Engine(roadnet=grid(1, 1, lanes=1), flows=flows, rl_traffic_light=True, record=False)
            e.set_tl_phase("intersection_1_1", 0)  # held green both ways
            me = next(iter(e.vehicles.values()))
            while (not me.d.is_link or me.pos < e._wait_at(me.d) + 1) and e.time < 300:  # (it may pull out and wait)
                e.next_step()
            return e.time

        self.assertLess(crossed([flow(left, 0, 1)]), 40)
        when = crossed([flow(left, 0, 1), flow(oncoming, 80, 3)])
        self.assertGreater(when, 80)
        self.assertLess(when, 300)

    def test_no_lane_changes_in_an_intersection(self):
        for n in (2, 3, 4):
            e = engine(**{"roads.lanes_per_direction": n})
            links = lambda: [ll for ll in e.net.links if ll.road_link.type == "go_straight"]
            self.assertTrue(all(ll.start.index == ll.end.index for ll in links()))
            e.place([(i, None) for i in lane_numbers(e, n - 1)])  # still true of the paths a closure adds
            self.assertTrue(all(ll.start.index == ll.end.index for ll in links()))
            stopped, crossed = set(), set()
            for _ in range(900):
                where = {v.num: v.d for v in e.vehicles.values()}
                e.next_step()
                for v in e.vehicles.values():
                    if v.d.is_link:
                        crossed.add((v.num, v.d.id))
                        if v.speed < 0.3:
                            stopped.add((v.num, v.d.id))
                        if where.get(v.num) is not None and where[v.num].is_link:
                            self.assertIs(where[v.num], v.d)  # stays on its path all the way across
            self.assertGreater(len(crossed), 300)
            self.assertLessEqual(len(stopped), 2)

    def test_left_turns_take_the_left_lane_and_right_turns_stay_out_of_it(self):
        e = engine(**{"roads.lanes_per_direction": 3})
        for ll in e.net.links:
            if ll.road_link.type != "go_straight":
                self.assertEqual(ll.end.index == 0, ll.road_link.type == "turn_left")

    def test_right_turn_on_red_during_the_opposite_left_arrow(self):
        RIGHT, OPPOSITE_LEFT = ["road_0_1_0", "road_1_1_3"], ["road_2_1_2", "road_1_1_3"]
        when, slowest, crossing = self.cross(RIGHT, [(OPPOSITE_LEFT, 0, 60, 3)], phase=2)
        self.assertLess(slowest, 0.5)
        self.assertLess(when, 50)
        self.assertTrue(crossing)  # went while left turners were going too


class RightLaneTest(unittest.TestCase):
    def test_slider_sets_share_of_straight_traffic_using_the_right_lane(self):
        for n, want in ((3, 0), (3, 40), (4, 20), (3, 100)):
            e = engine(**{"roads.lanes_per_direction": n, "traffic.right_lane_straight_percent": want})
            run(e, 300)
            seen, count = {}, Counter()
            for _ in range(900):
                e.next_step()
                for d, lst in e._occ.items():
                    if d.is_link and d.road_link.type == "go_straight":
                        for v in lst:
                            if seen.get(v.num) is not d:
                                seen[v.num] = d
                                count[d.start.index == n - 1] += 1
            share = 100 * count[True] / sum(count.values())
            self.assertLess(abs(share - want), 8, (n, want, share))


class CountTest(unittest.TestCase):
    def test_average_stopped_over_the_last_minute(self):
        flow = {"vehicle": CAR, "route": ["road_0_1_0", "road_1_1_0"], "interval": 1, "startTime": 0, "endTime": 0}
        e = Engine(roadnet=grid(1, 1, lanes=2), flows=[flow], rl_traffic_light=True, record=False)
        self.assertEqual(e.avg_stopped(), [0])
        e.set_tl_phase("intersection_1_1", 4)  # red for this car
        for _ in range(150):
            e.next_step()
        self.assertEqual(e.avg_stopped(), [1])
        self.assertEqual(e.frame()[5], [1])
        self.assertEqual(len(e.frame()[7]), len(e.signals()))
        lanes = e.frame()[6]  # one number for each lane at a light, in the order their lights are drawn
        self.assertEqual(len(lanes), len(e.signals()))
        car = next(iter(e.vehicles.values()))
        x, y, _ = car.d.poly.at(car.d.length)
        self.assertEqual([(s[1], s[2]) for s, n in zip(e.signals(), lanes) if n], [(round(x, 2), round(y, 2))])
        e.set_tl_phase("intersection_1_1", 0)
        for _ in range(100):
            e.next_step()
        self.assertEqual(e.avg_stopped(), [0])
        self.assertFalse(any(e.lines()[0]))

    def test_green_lights_to_clear_a_lane(self):
        needed = []
        for kind in (CAR, S.vehicle_params(S.DEFAULTS["trucks"], "truck")):
            flow = {"vehicle": kind, "route": ["road_0_1_0", "road_1_1_1"], "interval": 4, "startTime": 52, "endTime": 80}
            e = Engine(roadnet=grid(1, 1, lanes=2), flows=[flow], record=False, right_on_red=False)
            inter = e.net.intersections["intersection_1_1"]
            left = next(rl for rl in inter.road_links if rl.start_road.id == "road_0_1_0" and rl.type == "turn_left")
            while e.time < 130 or not inter.is_green(left):  # line up for the arrow
                greens = max(e.lines()[1])
                e.next_step()
            needed.append(greens)
            secs = 0
            while any(not v.d.is_link and v.d.road.id == "road_0_1_0" for v in e.vehicles.values()):
                secs += inter.is_green(left)
                e.next_step()
            self.assertAlmostEqual(greens, secs / 15, delta=0.3)  # the arrow lasts 15 seconds
        self.assertGreater(needed[0], 1)  # 8 cars don't make it through one arrow
        self.assertGreater(needed[1], needed[0])  # and trucks take longer

    def test_changing_the_roads_while_someone_waits_to_turn_left(self):
        e = LiveEngine(with_sliders(S.DEFAULTS, {"roads.lanes_per_direction": 1, "traffic.vehicles_per_hour_per_entry": 500}), seed=3)
        changed = 0
        for k in range(900):
            e.next_step()
            if any(v.out is v.d for v in e._out) and k % 7 == 0:
                changed += 1
                e.widen([changed % 9] if changed % 2 else [], {}, {changed % 9: 1 + changed % 3} if changed % 3 else {})
                self.assertTrue(all(v.d.is_link and v.id in e.vehicles for v in e._out))
        self.assertGreater(changed, 20)
        self.assertGreater(sum(e.finished.values()), 150)

    def test_dials_change_one_intersections_lights(self):
        e = engine(**{"roads.lanes_per_direction": 2})
        e.dials = {4: [5, -3, -100, 20]}
        e.tune(e.cfg)
        times = lambda n: [t for t, _ in e._shown()[n].phases]
        self.assertEqual(times(4), [35, 3, 12, 3, 5, 3, 35, 3])  # never under 5 seconds
        self.assertEqual(times(0), [30, 3, 15, 3] * 2)
        e = engine(**{"roads.lanes_per_direction": 1})  # no left-turn arrow...
        e.dials = {4: [5, 7, -5, 8]}
        e.tune(e.cfg)
        self.assertEqual([t for t, _ in e._shown()[4].phases], [35, 3, 25, 3])
        e.widen([4])  # ...until there's a lane for it
        self.assertEqual([t for t, _ in e._shown()[4].phases], [35, 3, 22, 3, 25, 3, 23, 3])

    def test_line_counts_until_past_the_light_and_dials_change_the_greens_needed(self):
        flow = {"vehicle": CAR, "route": ["road_0_1_0", "road_1_1_1"], "interval": 4, "startTime": 52, "endTime": 80}
        e = Engine(roadnet=grid(1, 1, lanes=2), flows=[flow], record=False, right_on_red=False)
        inter = e.net.intersections["intersection_1_1"]
        left = next(rl for rl in inter.road_links if rl.start_road.id == "road_0_1_0" and rl.type == "turn_left")
        lane = next(l for l in e.net.roads["road_0_1_0"].lanes if l.left_only)
        while e.time < 130 or not inter.is_green(left):
            e.next_step()
        at_red = max(e.lines()[1])
        for k in range(15):
            self.assertEqual(sum(e.lines()[0]), len(e._occ.get(lane, [])))  # the line's all there, though it's rolling
            e.next_step()
        self.assertFalse(inter.is_green(left))
        self.assertGreater(at_red, 1)
        self.assertGreater(sum(e.lines()[0]), 0)  # it took more than one green, so some are left

        live = engine(**{DEMAND: 450})
        live.reroute = False  # so that long lines form
        run(live, 600)
        n, most = max(((n, g) for n, (l, g) in enumerate(zip(live._light_lanes(), live.lines()[1])) if l.left_only), key=lambda x: x[1])
        self.assertGreater(most, 1.5)
        place = live._shown().index(live._light_lanes()[n].road.end)
        for extra in (15, 30):
            live.dials = {place: [0, extra, 0, extra]}
            live.tune(live.cfg)
            fewer = live.lines()[1][n]
            self.assertLess(fewer, most * 0.85)  # the dial's extra arrow time counts right away
            most = fewer

    def test_vehicles_per_minute_through_each_intersection(self):
        flow = {"vehicle": CAR, "route": ["road_0_1_0", "road_2_1_0"], "interval": 10, "startTime": 0, "endTime": 1000}
        e = Engine(roadnet=grid(1, 2, lanes=2), flows=[flow], rl_traffic_light=True, record=False)  # lights held green
        for _ in range(60):
            e.next_step()
        first, second = e.per_minute()
        self.assertGreater(first, second)  # nobody has reached the second one yet, or fewer have
        for _ in range(600):
            e.next_step()
        self.assertEqual(e.per_minute(), [6, 6])  # one car every 10 s = 6 a minute
        self.assertEqual(e.frame()[4], [6, 6])


class ShortestLineTest(unittest.TestCase):
    def test_line_is_measured_in_distance(self):
        e = Engine(roadnet=grid(1, 1, lanes=4), flows=[], right_straight=0, record=False)
        roads = [e.net.roads[r] for r in ("road_0_1_0", "road_1_1_0")]
        lanes = roads[0].lanes
        wait = lambda kind, pos: setattr(v := Vehicle("x", 0, kind, roads, 0), "pos", pos) or v
        truck = S.vehicle_params(S.DEFAULTS["trucks"], "truck")
        e._occ = {lanes[1]: [wait(truck, 200), wait(truck, 230)], lanes[2]: [wait(CAR, p) for p in (200, 210, 220)], lanes[3]: []}
        self.assertIs(e._first_lane(Vehicle("y", 1, CAR, roads, 0)), lanes[2])  # 3 cars are a shorter line than 2 trucks

    def test_few_end_up_in_a_longer_line_than_they_need_to(self):
        e = engine(**{"roads.lanes_per_direction": 4, DEMAND: 400})
        seen, chose, longer = set(), 0, 0
        for _ in range(900):
            e.next_step()
            for v in e.vehicles.values():
                if v.speed < 0.1 and v.plan and not v.d.is_link and (v.num, v.ri) not in seen:
                    seen.add((v.num, v.ri))
                    others = [e._line(l, v.pos) for l in v.d.road.lanes if l is not v.d and e._suits(l, v, v.ri)]
                    if others:
                        chose += 1
                        longer += e._line(v.d, v.pos) - min(others) > 7
        self.assertGreater(chose, 200)
        self.assertLess(longer / chose, 0.06)


class AverageSpeedTest(unittest.TestCase):
    def test_speed_is_averaged_over_every_vehicle_and_second_of_the_last_5_minutes(self):
        e = engine()
        each = []  # (total speed, vehicles, vehicles stopped) each second
        for _ in range(420):
            if e.time < 300:
                self.assertEqual(e.frame()[8][1:4] + e.frame()[8][5:], [None] * 4)  # trips, speed, stopped: not until 5 minutes in
            e.next_step()
            stats = e.get_stats()
            each.append((sum(v.speed for v in e.vehicles.values()), len(e.vehicles), stats["waiting"] - e.frame()[8][0]))
        last = each[-300:]
        self.assertAlmostEqual(e.frame()[8][3], sum(s for s, _, _ in last) / sum(n for _, n, _ in last), places=2)
        share = 100 * sum(w for _, _, w in last) / sum(n for _, n, _ in last)
        self.assertEqual(e.frame()[8][5], round(share))  # percent stopped, the same way
        self.assertTrue(0 < share < 100)
        self.assertTrue(e.frame()[8][1] > 0 and e.frame()[8][2] > 0)  # car and truck trips by now
        self.assertNotAlmostEqual(e.frame()[8][3], e.get_stats()["avg_speed"], places=1)  # not just this second
        e.tune(with_sliders(e.cfg, {"traffic.vehicles_per_hour_per_entry": 900}))
        self.assertEqual(e.frame()[8][4], 900)  # the traffic setting goes with it, for the chart


class TurnMarkTest(unittest.TestCase):
    def test_vehicles_are_marked_with_their_next_turn(self):
        e = engine(**{TRUCKS: 50})
        told, did = {}, Counter()
        for _ in range(400):
            vs = e.frame()[3]
            marks = {vs[k]: vs[k + 5] for k in range(0, len(vs), 6)}
            for v in e.vehicles.values():
                mark = marks[v.num]
                self.assertEqual(mark & 1, v.type == "truck")
                if v.d.is_link:
                    self.assertEqual(mark >> 1, {"turn_left": 1, "go_straight": 2, "turn_right": 3}[v.d.road_link.type])
                    if (v.num, v.ri) in told:
                        self.assertEqual(told[v.num, v.ri], mark >> 1)  # it did what the mark said
                        did[mark >> 1] += 1
                elif v.d.road.end.virtual:
                    self.assertEqual(mark >> 1, 0)  # leaving the map
                elif v.d.length - v.pos < 50 * S.FT:
                    told[v.num, v.ri] = mark >> 1
            e.next_step()
        self.assertEqual(set(did), {1, 2, 3})


class RerouteTest(unittest.TestCase):
    def test_goes_another_way_to_the_same_place_when_the_line_is_long(self):
        e = Engine(roadnet=grid(2, 2), flows=[], record=False)
        ways = [[e.net.roads[r] for r in way] for way in (
            ["road_2_0_1", "road_2_1_1", "road_2_2_2", "road_1_2_1"], ["road_2_0_1", "road_2_1_2", "road_1_1_1", "road_1_2_1"])]
        v = Vehicle("me", 0, CAR, list(ways[1]), 0)  # left, right, straight on
        lane, line = v.route[0].lanes[0], []
        for n in range(25):
            u = Vehicle(str(n), n + 1, CAR, ways[1], 0)
            u.d, u.pos = lane, 60.0 + n * 8
            u.plan = e._plan(u)
            line.append(u)
        e._occ = {lane: line}  # there's a long line for left turns here...
        e.reroute = False
        e._reconsider(v, 0, -1.0)
        self.assertEqual(v.route, ways[1])
        e.reroute = True
        e._reconsider(v, 0, -1.0)
        self.assertEqual(v.route, ways[0])  # ...so turn left at the next light instead

    def test_heavy_traffic_doesnt_pile_up_in_one_lane(self):
        longest = []
        for reroute in (True, False):
            e = engine(**{DEMAND: 450})
            e.reroute, most = reroute, 0
            for _ in range(1800):
                e.next_step()
                most = max(most, *e.lines()[0])
            longest.append(most)
        self.assertLess(longest[0], 16)
        self.assertLess(longest[0], longest[1])


class TurnLaneTest(unittest.TestCase):
    def test_added_lane_takes_all_the_left_turns(self):
        for n in (1, 3):
            e = engine(**{"roads.lanes_per_direction": n})
            self.assertTrue(e.widen([4]))  # the middle intersection
            self.assertFalse(e.widen([4]))
            mid = e._shown()[4]
            before = {r.id: r.length for r in e.net.roads.values()}
            used = Counter()
            for _ in range(1200):
                e.next_step()
                for d, lst in e._occ.items():
                    if d.is_link and d.road_link.intersection is mid:
                        used[d.start.pocket > 0, d.road_link.type == "turn_left"] += len(lst)
                        if d.road_link.type == "go_straight":
                            self.assertEqual(d.start.place, d.end.place)
                    elif not d.is_link and d.pocket:
                        for v in lst:  # nobody is in it before it starts
                            self.assertGreaterEqual(v.pos - v.length, d.length - d.pocket - 1)
            self.assertEqual(set(used), {(True, True), (False, False)})  # all left turns use it, and nothing else does
            self.assertEqual(len(mid.phases), 8)  # with a left-turn arrow, even where there's one lane
            self.assertEqual(len(set(round(x, 3) for x in before.values())), 2)  # routes still see equal blocks (and equal entry roads)

    def test_old_left_lane_goes_straight(self):
        e = engine(**{"roads.lanes_per_direction": 3})
        e.widen([0])
        road = next(r for r in e.net.roads.values() if r.end is e._shown()[0])
        self.assertEqual([sorted({ll.road_link.type for ll in l.links}) for l in road.lanes],
                         [["turn_left"], ["go_straight"], ["go_straight"], ["go_straight", "turn_right"]])

    def test_lanes_come_and_go_under_running_traffic(self):
        rng = random.Random(3)
        for n in (1, 2, 4):
            e = engine(**{"roads.lanes_per_direction": n, "roads.block_length_feet": 500, DEMAND: 250 if n == 1 else 400, TRUCKS: 30})
            regular = len(e.net.lanes)
            run(e, 120)
            finished = 0
            for k in range(8):
                count = len(e.vehicles)
                e.widen(rng.sample(range(9), rng.randint(0, 9)))
                self.assertEqual(len(e.vehicles), count)  # everyone is still there
                self.assertEqual(len(e.frame()[6]), len(e.signals()))
                if n > 1:
                    e.place([(i, rng.choice([None, 60.0])) for i in rng.sample(range(regular), 8)])
                    self.assertTrue(all(i < regular for i, *_ in e.barriers))
                self.assertGreaterEqual(sum(e.finished.values()), finished)
                finished = sum(e.finished.values())
                run(e, 60)
                for road in e.net.roads.values():
                    self.assertIs(e.net.roads[road.id], road)
                for v in e.vehicles.values():
                    self.assertTrue(0 <= v.pos <= v.d.length + 0.01)
                    self.assertTrue(all(e.net.roads[r.id] is r for r in v.route))
            self.assertGreater(finished, 50)


    def test_waiting_for_a_full_left_turn_lane_doesnt_block_the_road_for_long(self):
        e = engine(**{"roads.lanes_per_direction": 2, DEMAND: 500})
        e.widen(range(9))
        blocked, longest = Counter(), 0
        for _ in range(1200):
            e.next_step()
            for lst in e._occ.values():
                for v, ahead in zip(lst, [*lst[1:], None]):
                    room = ahead.pos - ahead.length - v.pos if ahead else 99
                    blocked[v.num] = blocked[v.num] + 1 if e._turn_pocket(v) and v.speed < 0.1 and room > 14 else 0
                    longest = max(longest, blocked[v.num])
        self.assertGreater(longest, 5)
        self.assertLess(longest, 55)


class BarrierTest(unittest.TestCase):
    def test_vehicles_merge_at_the_barrier_not_before_the_block(self):
        for start, a, b in ((130, 130, 130 + 50 * S.FT), (None, 150 * S.FT, 264)):  # obstruction, whole block
            e = engine(**{"roads.lanes_per_direction": 2, DEMAND: 350})
            run(e, 200)
            i, = lane_numbers(e, 1)
            e.place([(i, start)])
            lane = e.net.lanes[i]
            run(e, 200)
            merges, seen = [], {}
            for _ in range(900):
                e.next_step()
                for v in e._occ.get(lane, ()):
                    self.assertFalse(a < v.pos and v.pos - v.length < b and v.pos < lane.length - 1, "drove through the barrier")
                for v in e.vehicles.values():
                    if v.d.is_link or v.d.road is not lane.road:
                        continue
                    if v.d is lane and v.pos <= a and v.plan:  # (without a plan it's changing lanes for its turn)
                        seen[v.num] = v.pos
                    elif v.d is lane:
                        seen.pop(v.num, None)
                    elif v.num in seen and v.d is not lane:
                        merges.append(a - seen.pop(v.num))
            self.assertGreater(len(merges), 30)  # plenty still enter the block in the blocked lane...
            at_barrier = sum(m < 80 for m in merges)  # ...and merge within about 250 ft of the barrier
            self.assertGreater(at_barrier / len(merges), 0.8)

    def test_traffic_gets_past_a_barrier_when_busy(self):
        for lanes, shut in ((2, [1]), (3, [0, 1])):
            e = engine(**{"roads.lanes_per_direction": lanes, DEMAND: 500})
            run(e, 300)
            e.place([(i, 130.0) for i in lane_numbers(e, *shut)])
            before, through = None, set()
            for _ in range(900):
                e.next_step()
                through |= {v.num for l in e.net.roads[ROAD].lanes for v in e._occ.get(l, ()) if v.pos > 150}
            self.assertGreater(len(through), 60)

    def test_some_lane_always_stays_open(self):
        e = engine()
        whole = [(i, None) for i in range(len(e.net.lanes))]
        e.place(whole)
        self.assertEqual(len(e.barriers), len(whole) * 2 // 3)
        run(e, 200)
        a, b, c = lane_numbers(e, 0, 1, 2)
        e.place([(a, 100.0), (b, 110.0), (c, 90.0)])  # side by side: the third is refused
        self.assertEqual([x[0] for x in e.barriers], [a, b])
        e.place([(a, 60.0), (b, 60.0), (c, 180.0)])  # well apart: all fine
        self.assertEqual(len(e.barriers), 3)
        e.place([(a, -500.0), (b, 9999.0)])  # held inside the block
        for _, _, x, y in e.barriers:
            self.assertTrue(0 <= x < y <= e.net.lanes[a].length + 0.01)

    def test_barriers_never_box_vehicles_in(self):
        e = engine(**{"roads.lanes_per_direction": 4})
        a, b, c, d = lane_numbers(e, 0, 1, 2, 3)
        e.place([(c, None), (d, 200.0)])  # the right lane would be a dead end beside the closed one
        self.assertEqual([x[0] for x in e.barriers], [c])
        e.place([(a, None), (b, None), (c, None)])  # but any lane can reach the last one open
        self.assertEqual(len(e.barriers), 3)

    def test_nobody_gets_stuck_beside_a_barrier(self):
        for seed in (1, 2):
            e = LiveEngine(with_sliders(S.DEFAULTS, {DEMAND: 500}), seed)
            run(e, 300)
            l, r = lane_numbers(e, 0, 2)
            e.place([(l, 140.0), (r, 180.0), (r, 197.0)])
            still = {}
            for _ in range(1800):
                e.next_step()
                here = [v for lane in e.net.roads[ROAD].lanes for v in e._occ.get(lane, ())]
                still = {v.num: still.get(v.num, 0) + 1 if v.speed < 0.1 else 0 for v in here}
                self.assertLess(max(still.values(), default=0), 150)

    def test_no_overlaps_while_barriers_come_and_go(self):
        rng = random.Random(7)
        for lanes in (2, 3, 4):
            e = engine(**{"roads.lanes_per_direction": lanes, "roads.block_length_feet": 500, DEMAND: 400, TRUCKS: 30, LIMIT: 55})
            n = len(e.net.lanes)
            for k in range(400):
                if k % 40 == 0:
                    e.place([(i, rng.choice([None, rng.uniform(0, 200)])) for i in rng.sample(range(n), rng.randint(0, n // 2))])
                e.next_step()
                for lst in e._occ.values():
                    for a, b in zip(lst, lst[1:]):
                        self.assertGreaterEqual(b.pos - b.length - a.pos, -0.01)
            self.assertGreater(sum(e.finished.values()), 20)

    def test_few_vehicles_miss_their_turn(self):
        e = engine()
        run(e, 1800)
        self.assertLess(e.missed_turns / sum(e.finished.values()), 0.02)


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.srv = make_server(S.DEFAULTS, 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def ask(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        self.addCleanup(c.close)
        c.request(method, path, body if body is None or isinstance(body, str) else json.dumps(body),
                  {"Content-Type": "application/json", **headers})
        r = c.getresponse()
        return r.status, r.read()

    def test_start_step_and_second_window(self):
        self.assertEqual(self.ask("GET", "/")[0], 200)
        first = json.loads(self.ask("POST", "/start", {"values": {}})[1])
        step = json.loads(self.ask("POST", "/step", {"sid": first["sid"], "n": 5, "values": {DEMAND: 500}})[1])
        self.assertEqual([f[0] for f in step["frames"]], [2, 3, 4, 5, 6])
        self.assertEqual(self.ask("POST", "/step", {"sid": first["sid"], "n": 1, "values": {}, "barriers": [[99999, None], [-3, 5]]})[0], 200)
        r = json.loads(self.ask("POST", "/step", {"sid": first["sid"], "n": 0, "values": {}, "barriers": [[0, None], [4, 60.5]]})[1])
        self.assertEqual((r["frames"], [x[:2] for x in r["barriers"]]), ([], [[0, None], [4, 60.5]]))
        self.assertEqual(len(first["net"]["lane_road"]), len(first["net"]["lanes"]))
        r = json.loads(self.ask("POST", "/step", {"sid": first["sid"], "n": 0, "values": {}, "turns": [4, 99, -1]})[1])
        self.assertEqual((len(r["frames"]), r["net"]["turns"]), (2, [4]))
        self.assertEqual(len(r["net"]["lanes"]), len(first["net"]["lanes"]) + 4)  # one more on each road in
        r = json.loads(self.ask("POST", "/step", {"sid": first["sid"], "n": 1, "values": {}, "turns": [4]})[1])
        self.assertNotIn("net", r)
        self.ask("POST", "/step", {"sid": first["sid"], "n": 1, "values": {}, "turns": [4], "dials": {"0": [5, 0, 0, 0]}})
        r = json.loads(self.ask("POST", "/step", {"sid": first["sid"], "n": 0, "values": {}, "turns": [4]})[1])
        self.assertEqual([len(x) for x in r["lines"]], [len(first["net"]["signals"]) + 4] * 2)
        self.ask("POST", "/start", {"values": {}})
        self.assertIn("stale", json.loads(self.ask("POST", "/step", {"sid": first["sid"], "n": 5, "values": {}})[1]))

    def test_bad_barrier_position_refused(self):
        self.assertEqual(self.ask("POST", "/start", '{"values": {}, "barriers": [[0, NaN]]}')[0], 400)

    def test_every_start_brings_different_traffic(self):
        def entries():
            sid = json.loads(self.ask("POST", "/start", {"values": {}})[1])["sid"]
            return self.ask("POST", "/step", {"sid": sid, "n": 60, "values": {}})[1]
        self.assertNotEqual(entries(), entries())

    def test_bad_requests_refused(self):
        self.assertEqual(self.ask("GET", "/", Host="evil.example")[0], 403)
        self.assertEqual(self.ask("GET", "/../settings.json")[0], 404)
        self.assertEqual(self.ask("POST", "/start", "{oops")[0], 400)
        self.assertEqual(self.ask("POST", "/start", "[1]")[0], 400)
        self.assertEqual(self.ask("POST", "/start", {"values": {}, "barriers": [[0, "x"]]})[0], 400)
        self.assertEqual(self.ask("POST", "/start", {"values": {}, "barriers": 5})[0], 400)
        self.assertEqual(self.ask("POST", "/start", {"values": {}, "turns": ["x"]})[0], 400)
        for bad in ({"4": [1, 2]}, {"x": [0, 0, 0, 0]}, {"4": [0, 0, 0, 1e9]}, [1]):
            self.assertEqual(self.ask("POST", "/start", {"values": {}, "dials": bad})[0], 400)
        self.assertEqual(self.ask("POST", "/start", {"values": {}}, **{"Content-Type": "text/plain"})[0], 400)


if __name__ == "__main__":
    unittest.main()
