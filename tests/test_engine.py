import os
import unittest

from traffic_sim import Engine, grid, random_flows

HERE = os.path.dirname(__file__)


class EngineTest(unittest.TestCase):
    def run_grid(self, steps=600, **kw):
        net = grid(2, 2)
        e = Engine(roadnet=net, flows=random_flows(net, steps, seed=3, **kw), record=False)
        for _ in range(steps):
            e.next_step()
            for lst in e._occ.values():  # no vehicle overlaps its leader
                for a, b in zip(lst, lst[1:]):
                    self.assertGreaterEqual(b.pos - b.length - a.pos, -0.01)
        return e

    def test_traffic_flows_through_grid(self):
        e = self.run_grid(truck_share=0.2)
        st = e.get_stats()
        self.assertGreater(st["finished"], 100)
        self.assertGreater(st["by_type"]["truck"]["finished"], 0)

    def test_lone_truck_slower_than_lone_car(self):
        from traffic_sim import CAR, TRUCK
        net = grid(1, 1)
        times = {}
        for name, params in (("car", CAR), ("truck", TRUCK)):
            flow = [{"vehicle": params, "route": ["road_0_1_0", "road_1_1_0"],
                     "interval": 1, "startTime": 0, "endTime": 0}]
            e = Engine(roadnet=net, flows=flow, rl_traffic_light=True, record=False)
            e.set_tl_phase("intersection_1_1", 0)  # hold east-west green
            while e.get_vehicle_count():
                e.next_step()
            times[name] = e.get_stats()["by_type"][name]["avg_travel_time"]
        self.assertGreater(times["truck"], times["car"])

    def test_red_light_stops_vehicle(self):
        net = grid(1, 1, lanes=1)
        inter = next(i for i in net["intersections"] if not i["virtual"])
        for p in inter["trafficLight"]["lightphases"]:
            p["availableRoadLinks"] = []  # permanent red
        flows = random_flows(net, 120, demand=600, seed=1)
        e = Engine(roadnet=net, flows=flows, record=False, right_on_red=False)
        for _ in range(300):
            e.next_step()
        self.assertEqual(e.get_stats()["finished"], 0)

    def test_cityflow_example_config(self):
        e = Engine(os.path.join(HERE, "..", "examples", "cityflow", "config.json"))
        for _ in range(300):
            e.next_step()
        self.assertGreater(e.get_stats()["finished"], 0)
        self.assertIn("road_0_1_0_0", e.get_lane_vehicle_count())
        e.set_tl_phase("intersection_1_1", 2)
        self.assertGreater(e.get_average_travel_time(), 0)


class SettingsTest(unittest.TestCase):
    def test_units_and_validation(self):
        from traffic_sim import settings as S
        p = S.vehicle_params(S.DEFAULTS["trucks"], "truck")
        self.assertAlmostEqual(p["length"], 12.19, places=1)
        self.assertAlmostEqual(p["maxSpeed"], 15.2, places=1)
        import json, tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"traffic": {"truck_pct": 5}}, f)
        with self.assertRaises(ValueError):
            S.load(f.name)


if __name__ == "__main__":
    unittest.main()
