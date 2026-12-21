"""Stop signs, lanes per street, medians with U-turn openings, banned left turns, left-turn timing."""
import unittest

from traffic_sim import settings as S
from traffic_sim.engine import Engine
from traffic_sim.generator import grid, random_flows
from traffic_sim.live import LiveEngine, with_sliders


def overlaps(e):
    return sum(b.pos - b.length < a.pos - 0.01 for lst in e._occ.values() for a, b in zip(lst, lst[1:]))


def run_live(secs=600, seed=1, **sliders):
    e = LiveEngine(with_sliders(S.DEFAULTS, sliders), seed=seed)
    over = 0
    for _ in range(secs):
        e.next_step()
        over += overlaps(e)
    return e, over


class StopSigns(unittest.TestCase):
    def run_one(self, stops, demand):
        net = grid(1, 1, lanes=(1, 1), stops=stops)
        e = Engine(roadnet=net, flows=random_flows(net, 1200, demand, seed=2), record=False, reactions=True)
        over = 0
        for _ in range(1500):
            e.next_step()
            over += overlaps(e)
        return e, over

    def test_all_way_stop_moves_moderate_traffic(self):
        e, over = self.run_one({"intersection_1_1": "all"}, 200)
        self.assertEqual(over, 0)
        self.assertLess(len(e.vehicles), 10)  # no line building up

    def test_two_way_stop_main_street_rolls_through(self):
        e, over = self.run_one({"intersection_1_1": 1}, 200)
        self.assertEqual(over, 0)
        self.assertLess(len(e.vehicles), 10)

    def test_no_lights_at_a_stop(self):
        net = grid(1, 1, stops={"intersection_1_1": "all"})
        inter = next(i for i in net["intersections"] if i["id"] == "intersection_1_1")
        self.assertEqual(inter["trafficLight"]["lightphases"], [])


class LanesPerStreet(unittest.TestCase):
    def test_east_west_and_north_south_differ(self):
        net = grid(1, 1, lanes=(3, 1))
        roads = {r["id"]: len(r["lanes"]) for r in net["roads"]}
        self.assertEqual(roads["road_1_1_0"], 3)  # eastbound
        self.assertEqual(roads["road_1_1_1"], 1)  # northbound


class Medians(unittest.TestCase):
    def test_u_turns_and_no_overlaps(self):
        e, over = run_live(**{"roads.medians": 3})
        self.assertEqual(over, 0)
        self.assertTrue(any(i.opening for i in e.net.intersections.values()))
        self.assertEqual(len(e._shown()), 9)  # the openings aren't numbered on the map
        self.assertLess(e.missed_turns, 80)

    def test_banned_left_uses_the_u_turn(self):
        e = LiveEngine(with_sliders(S.DEFAULTS, {"roads.medians": 1}), seed=1)
        self.assertTrue(e.widen([], {}, {4: 1}))  # no left turns from the east-west street in the middle
        lefts = [rl for rl in e._shown()[4].road_links if rl.type == "turn_left"]
        self.assertTrue(all(rl.start_road.axis == 1 for rl in lefts))
        u, over = set(), 0
        for _ in range(600):
            e.next_step()
            over += overlaps(e)
            u |= {v.id for v in e.vehicles.values() if v.d.is_link and v.d.road_link.intersection.opening
                  and v.d.road_link.type == "turn_left"}
        self.assertEqual(over, 0)
        self.assertGreater(len(u), 0)


class LiveChanges(unittest.TestCase):
    def test_stop_signs_and_bans_while_running(self):
        e, _ = run_live(300)
        self.assertTrue(e.widen([], {4: 1, 0: 2, 8: 3}, {4: 3, 2: 1}))
        self.assertFalse(e.widen([], {4: 1, 0: 2, 8: 3}, {4: 3, 2: 1}))  # no change
        self.assertEqual([i.stop for i in e._shown()][::4], [1, "all", 0])
        over = 0
        for _ in range(600):
            e.next_step()
            over += overlaps(e)
        self.assertEqual(over, 0)
        self.assertEqual(e.frame()[-1][0], 0)  # no one stuck waiting to come on

    def test_bans_flipped_while_running(self):
        """Mid-turn drivers, and quickest ways remembered from before, must not keep a banned turn ahead (froze the page)."""
        import random
        for med, seed in ((0, 0), (3, 4)):
            rnd, bans = random.Random(seed), {}
            e = LiveEngine(with_sliders(S.DEFAULTS, {"roads.medians": med}), seed=seed)
            for t in range(1, 160):
                if t % 15 == 0:
                    bans[rnd.randrange(9)] = rnd.choice([0, 1, 2, 3])
                    bans = {n: k for n, k in bans.items() if k}
                    e.widen([], {}, dict(bans))
                e.next_step()
                for v in e.vehicles.values():
                    self.assertTrue(all(b.id in e.net.next_roads[a.id] for a, b in zip(v.route[v.ri:], v.route[v.ri + 1:])))

    def test_left_arrow_first(self):
        e = LiveEngine(with_sliders(S.DEFAULTS, {"signals.left_turn_timing": 1}), seed=1)
        self.assertEqual(e._shown()[0].roles[:3], [1, None, 0])  # arrow, yellow, then the green


if __name__ == "__main__":
    unittest.main()
