import http.client
import json
import random
import threading
import unittest
from collections import Counter

from traffic_sim import Engine, grid
from traffic_sim import settings as S
from traffic_sim.live import SLIDERS, LiveEngine, make_server, with_sliders

DEMAND, TRUCKS = "traffic.vehicles_per_hour_per_entry", "traffic.truck_percent"
LIMIT, GREEN, LEFT = "roads.speed_limit_mph", "signals.through_green_seconds", "signals.left_turn_green_seconds"


def engine(**values):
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
        self.assertLess(top()["car"], 37.5)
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


class LaneClosureTest(unittest.TestCase):
    def test_closed_lane_empties_and_traffic_still_turns(self):
        for close in ([0], [1], [2], [0, 1], [1, 2]):  # which lanes of one 3-lane block
            e = engine()
            road = e.net.roads["road_1_1_0"]
            shut = [i for i, l in enumerate(e.net.lanes) if l.road is road and l.index in close]
            run(e, 300)
            e.set_closed(shut)
            run(e, 300)  # drain
            used = set()
            for _ in range(600):
                run(e, 1)
                for i in shut:
                    self.assertEqual(e._load(e.net.lanes[i]), 0)
                for l in road.lanes:
                    used |= {ll.road_link.end_road.id for ll in l.links if e._load(ll)}
            self.assertEqual(used, set(e.net.next_roads[road.id]), close)  # straight, left and right all still happen
            e.set_closed([])
            back = set()
            for _ in range(400):
                run(e, 1)
                back |= {l.index for l in road.lanes if e._load(l)}
            self.assertEqual(back, {0, 1, 2})  # reopened lanes fill up again
            self.assertFalse(any(ll.covers and ll.usable for l in road.lanes for ll in l.links))  # stand-in turns retired

    def test_last_lane_stays_open(self):
        e = engine()
        e.set_closed([i for i, l in enumerate(e.net.lanes)])
        self.assertEqual({sum(not l.closed for l in r.lanes) for r in e.net.roads.values()}, {1})
        run(e, 300)

    def test_no_overlaps_while_lanes_open_and_close(self):
        rng = random.Random(7)
        for lanes in (2, 3, 4):
            e = engine(**{"roads.lanes_per_direction": lanes, "roads.block_length_feet": 500, DEMAND: 400})
            for k in range(900):
                if k % 30 == 0:
                    e.set_closed(rng.sample(range(len(e.net.lanes)), rng.randint(0, len(e.net.lanes) // 2)))
                e.next_step()
                for lst in e._occ.values():
                    for a, b in zip(lst, lst[1:]):
                        self.assertGreaterEqual(b.pos - b.length - a.pos, -0.01)
            self.assertGreater(sum(e.finished.values()), 20)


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
        self.assertEqual(self.ask("POST", "/step", {"sid": first["sid"], "n": 1, "values": {}, "closed": [0, 4, 99999, -3]})[0], 200)
        self.assertEqual(len(first["net"]["lane_road"]), len(first["net"]["lanes"]))
        self.ask("POST", "/start", {"values": {}})
        self.assertIn("stale", json.loads(self.ask("POST", "/step", {"sid": first["sid"], "n": 5, "values": {}})[1]))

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
        self.assertEqual(self.ask("POST", "/start", {"values": {}, "closed": ["x"]})[0], 400)
        self.assertEqual(self.ask("POST", "/start", {"values": {}, "closed": 5})[0], 400)
        self.assertEqual(self.ask("POST", "/start", {"values": {}}, **{"Content-Type": "text/plain"})[0], 400)


if __name__ == "__main__":
    unittest.main()
