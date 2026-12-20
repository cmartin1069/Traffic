import unittest
from collections import Counter

from traffic_sim import settings as S
from traffic_sim.generator import highway
from traffic_sim.live import LiveEngine, with_sliders
from traffic_sim.roadnet import RoadNet


def engine(**values):
    return LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 1, **values}), seed=1)


class HighwayRoadsTest(unittest.TestCase):
    def test_every_way_on_leads_somewhere_and_ramps_join_properly(self):
        for lanes in (2, 3, 4):
            net = RoadNet(highway(lanes=lanes, interchanges=3))
            self.assertTrue(all(ll.length > 3 for ll in net.links))
            e = engine(**{"highway.lanes_per_direction": lanes, "highway.interchanges": 3})
            for entry in e.entries:
                self.assertTrue(e.ahead[entry.id])
            ramp_on = [r for r in net.roads.values() if r.id.endswith("b") and "_on" in r.id]
            self.assertEqual(len(ramp_on), 6)  # 3 interchanges, both ways
            for r in ramp_on:  # each on-ramp feeds an added lane that goes nowhere: merge or stop
                (ll,) = r.lanes[0].links
                self.assertEqual(ll.road_link.type, "enter")
                self.assertEqual(ll.end.index, lanes)
                self.assertEqual(ll.end.links, [])


class HighwayDrivingTest(unittest.TestCase):
    def test_light_traffic_flows_near_the_limit_and_everyone_gets_where_they_are_going(self):
        e = engine(**{"highway.vehicles_per_hour": 1500, "highway.ramp_vehicles_per_hour": 300})
        speeds, stopped, overlap = [], 0, 0
        for _ in range(600):
            e.next_step()
            for lst in e._occ.values():
                overlap += sum(b.pos - b.length < a.pos - 0.01 for a, b in zip(lst, lst[1:]))
            for v in e.vehicles.values():
                stopped += v.speed < 1
                if v.type == "car" and not v.d.is_link and v.d.road.id == "e_0a" and v.pos > 200 and e.time > 120:
                    speeds.append(v.speed / S.MPH)
        self.assertEqual(overlap, 0)
        self.assertLess(stopped, 50)  # vehicle-seconds, out of about 100,000
        self.assertGreater(sum(speeds) / len(speeds), 57)  # cars aim for 65 mph, give or take 10%
        self.assertLess(e.missed_turns, 10)

    def test_a_share_of_the_traffic_takes_each_off_ramp(self):
        e = engine(**{"highway.vehicles_per_hour": 2000, "highway.ramp_vehicles_per_hour": 0, "highway.exit_percent": 20})
        goes = {}  # vehicle -> where it leaves
        for _ in range(900):
            e.next_step()
            for v in e.vehicles.values():
                goes[v.id] = v.route[-1].id
        off = sum("_off" in x for x in goes.values()) / len(goes)
        self.assertGreater(off, 0.30)  # 20% at the first off-ramp, then 20% of the rest (16%) at the second
        self.assertLess(off, 0.42)

    def test_cars_pass_slow_trucks(self):
        e = engine(**{"highway.vehicles_per_hour": 1200, "traffic.truck_percent": 40, "highway.ramp_vehicles_per_hour": 0})
        speed, moved_left = {"car": [], "truck": []}, 0
        for _ in range(500):
            lanes = {v.id: v.d for v in e.vehicles.values()}
            e.next_step()
            for v in e.vehicles.values():
                was = lanes.get(v.id)
                if was and not was.is_link and not v.d.is_link and was.road is v.d.road and v.d.index < was.index and v.type == "car":
                    moved_left += 1
                if not v.d.is_link and v.d.road.id[2:] == "1a" and e.time > 120:
                    speed[v.type].append(v.speed / S.MPH)
        self.assertGreater(moved_left, 20)
        avg = {k: sum(s) / len(s) for k, s in speed.items()}
        self.assertGreater(avg["car"], avg["truck"] + 4)

    def test_trucks_keep_out_of_the_left_lane_unless_there_are_only_two(self):
        for lanes, most in ((3, 0), (2, None)):
            e = engine(**{"highway.lanes_per_direction": lanes, "highway.vehicles_per_hour": 2000, "traffic.truck_percent": 30})
            left = Counter()
            for _ in range(300):
                e.next_step()
                for v in e.vehicles.values():
                    if not v.d.is_link and v.d.index == 0 and sum(1 for l in v.d.road.lanes if l.links) > 1:  # not ramps
                        left[v.type] += 1
            self.assertGreater(left["car"], 1000)
            if most is None:
                self.assertGreater(left["truck"], 100)  # two lanes: trucks may pass on the left
            else:
                self.assertEqual(left["truck"], most)

    def test_traffic_from_the_on_ramp_merges_before_its_lane_ends(self):
        e = engine(**{"highway.vehicles_per_hour": 2400, "highway.ramp_vehicles_per_hour": 600})
        merged, stuck = 0, set()
        for _ in range(600):
            e.next_step()
            for v in e.vehicles.values():
                if not v.d.is_link and v.d.road.id.endswith("c"):
                    if v.d.index == len(v.d.road.lanes) - 1:
                        if v.speed < 1:
                            stuck.add(v.id)
                    elif v.route[0].id.startswith("ramp_"):
                        merged += 1
        self.assertGreater(merged, 1000)  # vehicle-seconds after merging
        self.assertLess(len(stuck), 10)

    def test_a_closed_right_lane_moves_the_off_ramp_traffic_over(self):
        e = engine(**{"highway.vehicles_per_hour": 1500, "highway.ramp_vehicles_per_hour": 0})
        lane = e.net.roads["e_0a"].lanes[2]
        e.place([[e.net.lanes.index(lane), None]])  # close the right lane for the block before the first off-ramp
        self.assertEqual(len(e.barriers), 1)
        exits = set()
        for t in range(600):
            e.next_step()
            for v in e.vehicles.values():
                if t > 60 and v.d.is_link and v.d.road_link.type == "exit" and v.d.road_link.start_road.id == "e_0a":
                    self.assertIsNot(v.d.start, lane)  # once those already past the barrier are gone
                if t > 60 and not v.d.is_link and v.d.road.id == "e_off1a":
                    exits.add(v.id)
        self.assertGreater(len(exits), 25)  # about 15% of 1,500 an hour, for 9 minutes


if __name__ == "__main__":
    unittest.main()
