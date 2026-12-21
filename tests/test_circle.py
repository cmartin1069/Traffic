import unittest

from traffic_sim import settings as S
from traffic_sim.live import LiveEngine, with_sliders


def engine(**values):
    return LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 3, **{f"circle.{k}": v for k, v in values.items()}}), seed=1)


def run_for(e, secs):
    """(overlaps, lane changes, speeds over the last 5 minutes)"""
    overlaps = moves = 0
    speeds = []
    for t in range(secs):
        e.next_step()
        for lst in e._occ.values():
            overlaps += sum(b.pos - b.length < a.pos - 0.01 for a, b in zip(lst, lst[1:]))
        moves += sum(e.time - v.changed < 1.5 for v in e.vehicles.values())
        if t >= secs - 300:
            speeds += [v.speed / S.MPH for v in e.vehicles.values()]
    return overlaps, moves, speeds


class CircleTest(unittest.TestCase):
    def test_identical_drivers_never_jam(self):
        e = engine(driver_differences_percent=0, pedal_wobble_mph_per_sec=0)
        overlaps, _, speeds = run_for(e, 900)
        self.assertEqual(overlaps, 0)
        self.assertGreater(min(speeds), 12)  # all going round together, about 15 mph

    def test_ordinary_drivers_make_jams_out_of_nothing(self):
        e = engine()
        overlaps, _, speeds = run_for(e, 900)
        self.assertEqual(overlaps, 0)
        self.assertEqual(len(e.vehicles), 35)  # nobody leaves or joins
        self.assertLess(min(speeds), 1)  # somewhere round the circle, someone has had to stop
        self.assertGreater(sum(speeds) / len(speeds), 8)  # but it's a wave, not gridlock

    def test_drivers_change_lanes_to_get_ahead(self):
        e = engine(lanes=2, cars=70)
        overlaps, moves, _ = run_for(e, 600)
        self.assertEqual(overlaps, 0)
        self.assertGreater(moves, 50)
        self.assertEqual({v.d.road.id[:6] for v in e.vehicles.values() if not v.d.is_link}, {"circle"})

    def test_only_as_many_cars_as_fit(self):
        e = engine(cars=300, lanes=1)
        self.assertLess(len(e.vehicles), 80)
        overlaps, _, _ = run_for(e, 60)
        self.assertEqual(overlaps, 0)


if __name__ == "__main__":
    unittest.main()
