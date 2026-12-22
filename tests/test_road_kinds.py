"""A highway, ramps and a street with a light on one map: drivers go by the kind of road they're on."""
import unittest

from traffic_sim import settings as S
from traffic_sim.live import LiveEngine, with_sliders

HIGHWAY, RAMP, STREET = 29.0, 18.0, 15.0  # m/s; speed limits


def mixed_roads(ramp_green=20, street_green=20):
    """Eastbound highway; its off-ramp ends at a light on a street, and the street leads to an on-ramp back up to it."""
    nodes, roads = {}, []

    def node(id, x, y, width=5.0, virtual=False):
        nodes[id] = {"id": id, "point": {"x": x, "y": y}, "width": 0 if virtual else width, "virtual": virtual,
                     "roads": [], "roadLinks": [], "trafficLight": {"lightphases": []}}

    def road(id, kind, a, b, lanes, limit, pts=None):
        p = pts or [(n["point"]["x"], n["point"]["y"]) for n in (nodes[a], nodes[b])]
        roads.append({"id": id, "kind": kind, "speedLimit": limit, "startIntersection": a, "endIntersection": b,
                      "points": [{"x": x, "y": y} for x, y in p], "lanes": [{"width": 4.0, "maxSpeed": limit}] * lanes})

    def link(at, kind, a, b, pairs):
        nodes[at]["roadLinks"].append({"type": kind, "startRoad": a, "endRoad": b, "laneLinks": [
            {"startLaneIndex": s, "endLaneIndex": e, "points": []} for s, e in pairs]})

    for n in (("west", 0, 0, 0, True), ("diverge", 1000, 0), ("merge", 2200, 0), ("ends", 2600, 0), ("east", 4000, 0, 0, True),
              ("s_west", 700, -260, 0, True), ("light", 1300, -260, 15.0), ("s_mid", 1700, -260), ("s_east", 2300, -260, 0, True)):
        node(*n)
    road("h1", "highway", "west", "diverge", 3, HIGHWAY)
    road("h2", "highway", "diverge", "merge", 3, HIGHWAY)
    road("h3", "highway", "merge", "ends", 4, HIGHWAY)
    road("h4", "highway", "ends", "east", 3, HIGHWAY)
    road("off", "ramp", "diverge", "light", 1, RAMP, [(1000, -12), (1200, -40), (1300, -120), (1300, -260)])
    road("on", "ramp", "s_mid", "merge", 1, RAMP, [(1700, -268), (1850, -200), (2050, -30), (2200, -12)])
    road("s1", "street", "s_west", "light", 3, STREET)
    road("s2", "street", "light", "s_mid", 3, STREET)
    road("s3", "street", "s_mid", "s_east", 3, STREET)
    through = [(k, k) for k in range(3)]
    for at, a, b in (("diverge", "h1", "h2"), ("merge", "h2", "h3"), ("ends", "h3", "h4"), ("light", "s1", "s2"), ("s_mid", "s2", "s3")):
        link(at, "go_straight", a, b, through)
    link("diverge", "exit", "h1", "off", [(2, 0)])
    link("merge", "enter", "on", "h3", [(0, 3)])
    link("light", "turn_left", "off", "s2", [(0, 0), (0, 1), (0, 2)])
    link("s_mid", "turn_right", "s2", "on", [(2, 0)])
    nodes["light"]["trafficLight"]["lightphases"] = [
        {"time": street_green, "availableRoadLinks": [0], "role": 0}, {"time": 3, "availableRoadLinks": []},
        {"time": ramp_green, "availableRoadLinks": [1], "role": 2}, {"time": 3, "availableRoadLinks": []}]
    return {"intersections": list(nodes.values()), "roads": roads}


class Mixed(LiveEngine):
    def _roads(self, cfg, *_):
        return mixed_roads()


def engine(**values):
    return Mixed(with_sliders(S.DEFAULTS, values), seed=1)


class RoadKinds(unittest.TestCase):
    def test_drivers_go_by_the_road_they_are_on(self):
        e = engine(**{"traffic.vehicles_per_hour_per_entry": 700})
        speeds, overlap, both = {}, 0, set()
        for _ in range(1200):
            e.next_step()
            for lst in e._occ.values():
                overlap += sum(b.pos - b.length < a.pos - 0.01 for a, b in zip(lst, lst[1:]))
            for v in e.vehicles.values():
                if v.d.is_link:
                    continue
                speeds.setdefault(v.d.road.id, []).append(v.speed)
                self.assertAlmostEqual(v.p["maxSpeed"], v.d.road.tops[v.type] * v.pace)
                if v.route[0].id == "s1" and v.d.road.id == "h4" and v.type == "car" and v.pos > 300:
                    both.add((v.id, v.speed > 24))
        self.assertEqual(overlap, 0)
        self.assertGreater(sum(e.finished.values()), 300)
        for id in ("s1", "s2", "s3"):
            self.assertLess(max(speeds[id]), STREET + 0.5)
        self.assertLess(max(speeds["on"]), RAMP + 0.5)
        self.assertGreater(sum(speeds["h1"]) / len(speeds["h1"]), 24)
        self.assertGreater(max(speeds["h1"]), HIGHWAY)  # some go a little over the limit
        self.assertGreater(len(both), 20)  # from the street up onto the highway...
        self.assertGreater(sum(fast for _, fast in both) / len(both), 0.8)  # ...and up to its speed

    def test_highway_habits_stay_on_the_highway(self):
        e = engine(**{"traffic.truck_percent": 40, "traffic.vehicles_per_hour_per_entry": 900})
        left = {"highway": 0, "street": 0}  # trucks seen in the left lane
        for _ in range(900):
            e.next_step()
            for v in e.vehicles.values():
                if v.type == "truck" and not v.d.is_link and v.d.index == 0 and v.d.road.kind in left and v.d.road.id != "h4":
                    # (not the last stretch: the rule has never covered the road that runs off the map)
                    left[v.d.road.kind] += 1
        self.assertEqual(left["highway"], 0)  # 3 lanes: trucks keep out of the left one
        self.assertGreater(left["street"], 0)

    def test_a_short_light_backs_traffic_up_the_ramp_onto_the_highway(self):
        def standing(green):
            e = engine(**{"traffic.vehicles_per_hour_per_entry": 1500})
            light = [i.id for i in e._shown()].index("light")
            e.dials = {light: [0, 0, green, 0]}  # the ramp's green
            e.tune(e.cfg)
            stopped = 0
            for _ in range(1500):
                e.next_step()
                stopped += sum(v.speed < 1 and not v.d.is_link and v.d.road.id == "h1" for v in e.vehicles.values())
            return stopped
        self.assertGreater(standing(-25), 10000)  # vehicle-seconds standing on the highway
        self.assertLess(standing(20), 100)


if __name__ == "__main__":
    unittest.main()
