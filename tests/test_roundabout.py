import unittest

from traffic_sim import settings as S
from traffic_sim.generator import roundabout
from traffic_sim.live import LiveEngine, with_sliders
from traffic_sim.roadnet import RoadNet


def engine(**values):
    return LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 2, **values}), seed=1)


class RoundaboutRoadsTest(unittest.TestCase):
    def test_every_road_in_leads_to_every_other_road_out(self):
        for legs in (3, 4, 5, 6):
            for feet in (100, 140, 300):
                net = RoadNet(roundabout(legs, feet * S.FT))
                self.assertTrue(all(l.length > 3 for l in net.links))
                self.assertTrue(all(l.length > 3 for l in net.lanes))
                e = engine(**{"roundabout.legs": legs, "roundabout.diameter_feet": feet})
                for entry in e.entries:
                    for out in e.exits:
                        self.assertTrue(e._shortest(entry.id, out.id) or out.end is entry.start)

    def test_lanes_in_and_round_are_marked_as_in_the_us(self):
        for lanes in (1, 2, 3):
            for ring in (1, 2):
                net = RoadNet(roundabout(4, lanes=lanes, ring_lanes=ring))
                self.assertTrue(all(l.length > 3 for l in net.links))
                entry = net.next_roads["in0"]["ring0b"]
                into = {ll.end.index for ll in entry.lane_links}
                self.assertEqual(into, set(range(ring)))  # every lane of the circle is fed
                self.assertIn(lanes - 1, {ll.start.index for ll in entry.lane_links})  # and the right lane in is used
                if ring > 1:
                    outer = net.roads["ring0b"].lanes[-1]
                    self.assertEqual({ll.end.road.id for ll in outer.links}, {"out1"})  # the outside lane leaves next
                self.assertEqual(len(net.roads["out1"].lanes), max(lanes, ring))

    def test_no_barriers_on_a_roundabouts_roads_yet(self):
        e = engine(**{"roundabout.lanes": 2, "roundabout.ring_lanes": 2})
        self.assertEqual(e.set_barriers([(l, None) for l in e.net.lanes]), [])

    def test_only_those_coming_in_yield(self):
        net = RoadNet(roundabout())
        joins = [rl for i in net.intersections.values() for rl in i.road_links if rl.give_way]
        self.assertEqual(len(joins), 4)
        for rl in joins:
            self.assertTrue(rl.start_road.id.startswith("in"))
            self.assertEqual([o.start_road.id[:4] for o in rl.give_way], ["ring"])


class RoundaboutDrivingTest(unittest.TestCase):
    def run_for(self, e, secs):
        overlaps = hard = 0
        for _ in range(secs):
            before = {v.id: v.speed for v in e.vehicles.values()}
            e.next_step()
            for lst in e._occ.values():
                overlaps += sum(b.pos - b.length < a.pos - 0.01 for a, b in zip(lst, lst[1:]))
            for lane in e.net.lanes:  # two vehicles reaching the same join at once, from different ways
                overlaps += len({u.d for ll in lane.in_links for u in e._occ.get(ll, ()) if ll.length - u.pos < 3}) > 1
            hard += sum(before.get(v.id, 0) - v.speed > 4 for v in e.vehicles.values())
        return overlaps, hard

    def test_light_traffic_flows_without_crashes_or_much_hard_braking(self):
        e = engine()
        overlaps, hard = self.run_for(e, 600)
        self.assertEqual(overlaps, 0)
        self.assertLess(hard, 80)  # out of about 180 trips
        self.assertGreater(e.finished["car"] + e.finished["truck"], 150)
        self.assertEqual(sum(len(q) for q in e.pending.values()), 0)
        car_trip = e.frame()[-1][1]
        self.assertLess(car_trip, 90)  # about 1,000 ft in, a quarter to three quarters round, 1,000 ft out

    def test_drivers_going_round_keep_to_what_the_bend_allows(self):
        e = engine(**{"roundabout.vehicles_per_hour_per_entry": 100})
        speeds = []
        for _ in range(300):
            e.next_step()
            speeds += [v.speed / S.MPH for v in e.vehicles.values() if not v.d.is_link and v.d.road.id.startswith("ring")]
        self.assertLess(max(speeds), 17.5)
        self.assertGreater(sum(speeds) / len(speeds), 13)

    def test_heavy_traffic_backs_up_on_the_roads_in_but_keeps_moving(self):
        e = engine(**{"roundabout.vehicles_per_hour_per_entry": 900})
        overlaps, _ = self.run_for(e, 600)
        self.assertEqual(overlaps, 0)
        done = e.finished["car"] + e.finished["truck"]
        self.run_for(e, 120)
        self.assertGreater(e.finished["car"] + e.finished["truck"] - done, 30)  # still getting through
        self.assertGreater(sum(len(q) for q in e.pending.values()), 0)  # more want in than fit

    def test_a_small_circle_with_many_roads_never_locks_up(self):
        # stretches shorter than a car: drivers once drove through whoever had stopped just past one, or filled the circle solid
        for lanes, vph in ((1, 300), (2, 500)):
            for seed in (0, 1):
                with self.subTest(lanes=lanes, seed=seed):
                    e = LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 2, "roundabout.legs": 6, "roundabout.diameter_feet": 100, "roundabout.lanes": lanes,
                                                             "roundabout.ring_lanes": lanes, "roundabout.vehicles_per_hour_per_entry": vph}), seed=seed)
                    for _ in range(6):
                        done = sum(e.finished.values())
                        self.assertEqual(self.run_for(e, 200)[0], 0)
                        self.assertGreater(sum(e.finished.values()) - done, 20)

    def test_an_empty_circle_lets_in_about_as_many_as_traffic_engineers_expect(self):
        e = LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 2, "traffic.truck_percent": 0}), seed=1)
        e._rate = lambda entry: (2000 if entry.id == "in0" else 0) / 3600
        seen = set()
        for t in range(900):
            e.next_step()
            seen |= {v.id for v in e.vehicles.values() if v.d.is_link and v.d.road_link.give_way and t >= 300}
        per_hour = len(seen) * 6
        self.assertGreater(per_hour, 950)  # the US standard (2010): about 1,130 an hour
        self.assertLess(per_hour, 1400)

    def test_two_lanes_take_about_twice_as_many(self):
        e = LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 2, "traffic.truck_percent": 0,
                                                 "roundabout.lanes": 2, "roundabout.ring_lanes": 2}), seed=1)
        e._rate = lambda entry: (3000 if entry.id == "in0" else 0) / 3600
        seen = set()
        for t in range(900):
            e.next_step()
            seen |= {v.id for v in e.vehicles.values() if v.d.is_link and v.d.road_link.give_way and t >= 300}
        self.assertGreater(len(seen) * 6, 1900)  # the US standard (2010): about 2,260 an hour
        self.assertLess(len(seen) * 6, 2600)

    def test_two_lanes_carry_heavy_traffic_without_crashes(self):
        e = engine(**{"roundabout.lanes": 2, "roundabout.ring_lanes": 2, "roundabout.vehicles_per_hour_per_entry": 700})
        overlaps, _ = self.run_for(e, 600)
        self.assertEqual(overlaps, 0)
        self.assertEqual(sum(len(q) for q in e.pending.values()), 0)  # one lane can't keep up with this; two can
        self.assertLess(e.missed_turns, 40)  # a few in the wrong lane take the next exit


if __name__ == "__main__":
    unittest.main()
