"""Designs made in the road editor: checking them, building them, driving on them, saving them."""
import json
import math
import os
import tempfile
import unittest

from traffic_sim import design as D
from traffic_sim import settings as S
from traffic_sim.live import LiveEngine, with_sliders


def piece(id, type, x, y, **more):
    return {"id": id, "type": type, "x": x, "y": y, **more}


def road(id, a, b, **more):
    return {"id": id, "a": a.split("."), "b": b.split("."), **more}


def example():
    with open(os.path.join(D.FOLDER, "Highway over a street.json"), encoding="utf-8") as f:
        return json.load(f)


def crossroads(control="lights", sides=4, lanes=2):
    ends = [(2000, 0), (0, 2000), (-2000, 0), (0, -2000)][:sides]
    return {"name": "x", "pieces": [piece("c", "cross", 0, 0, control=control)] + [
        piece(f"e{k}", "edge", x, y, vph=200) for k, (x, y) in enumerate(ends)],
        "roads": [road(f"r{k}", f"c.{k}", f"e{k}.0", lanes=lanes) for k in range(sides)]}


def roundabout(ports="0246", lanes=2, ring=2, diameter=180, vph=200):
    """A roundabout with a road on each of these ports; lanes: of all of them, or of each."""
    lanes = [lanes] * len(ports) if isinstance(lanes, int) else lanes
    out = lambda k: (round(2000 * math.cos(int(k) * math.pi / 4)), round(2000 * math.sin(int(k) * math.pi / 4)))
    return {"name": "x", "pieces": [piece("c", "round", 0, 0, diameter=diameter, ring=ring)] + [piece(f"e{k}", "edge", *out(k), vph=vph) for k in ports],
            "roads": [road(f"r{k}", f"c.{k}", f"e{k}.0", lanes=n) for k, n in zip(ports, lanes)]}


def star(arms, lanes=2, control="lights", vph=200, oneway=()):
    """An intersection with roads at these angles. oneway: {which road: "in" or "out"}."""
    out = [(round(2000 * math.cos(math.radians(a))), round(2000 * math.sin(math.radians(a)))) for a in arms]
    ends = [(f"c.{k}", f"e{k}.0") for k in range(len(arms))]
    return {"name": "x", "pieces": [piece("c", "cross", 0, 0, control=control, arms=list(arms))] + [
        piece(f"e{k}", "edge", x, y, vph=vph) for k, (x, y) in enumerate(out)],
        "roads": [road(f"r{k}", *(e[::-1] if k in oneway and oneway[k] == "in" else e), lanes=lanes, oneway=k in oneway) for k, e in enumerate(ends)]}


def engine(d, **values):
    net, problems, _ = D.build(D.clean(d))
    assert net, problems
    return LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 4, **values}), seed=1, roadnet=net)


def problems(d):
    return " ".join(p["text"] for p in D.build(D.clean(d))[1])


class Driving(unittest.TestCase):
    def drive(self, e, seconds):
        """Run e, checking no one drives through anyone and everyone leaves at a map edge. Returns {vehicle: (from, to)}."""
        went = {}
        for _ in range(seconds):
            before = dict(e.vehicles)
            e.next_step()
            e.frame()
            for lst in e._occ.values():
                self.assertFalse(any(b.pos - b.length < a.pos - 0.01 for a, b in zip(lst, lst[1:])))
            for id, v in before.items():
                if id not in e.vehicles:
                    self.assertTrue(not v.d.is_link and v.d.road.end.virtual)
                    went[id] = v.route[0].start.id, v.d.road.end.id
        return went

    def test_highway_over_a_street(self):
        e = engine(example())
        went = list(self.drive(e, 1500).values())
        self.assertGreater(len(went), 1500)
        west = [b for a, b in went if a == "p1"]
        self.assertAlmostEqual(west.count("p2") / len(west), 0.8, delta=0.07)  # popularity 80, 10 and 10
        self.assertTrue(any(a == "p3" and b == "p2" for a, b in went))  # up from the street onto the highway

    def test_every_way_of_running_an_intersection(self):
        for control in ("lights", "all", "ns", "ew"):
            for sides in (3, 4):
                for lanes in (1, 3):
                    with self.subTest(control=control, sides=sides, lanes=lanes):
                        e = engine(crossroads(control, sides, lanes))
                        went = set(self.drive(e, 1500).values())
                        self.assertEqual(len(went), sides * (sides - 1))  # from every side to every other

    def test_roads_that_cross_get_a_bridge(self):
        d = {"pieces": [piece("a", "edge", -2000, 0, vph=900), piece("b", "edge", 2000, 0, vph=900), piece("c", "edge", -700, -1500, vph=900),
                        piece("d", "edge", 700, 1500, vph=900)], "roads": [road("one", "a.0", "b.0"), road("two", "c.0", "d.0", lanes=3)]}
        for over, wide in ((None, 12), ([["two", "one"]], 12), ([["one", "two"]], 8), ([["gone", "one"]], 12)):
            net, bad, _ = D.build(D.clean({**d, "over": over} if over else d))
            self.assertEqual(bad, [])
            ((pts, half),) = net["bridges"]
            self.assertEqual(half, wide + 1)  # the road on top's
            self.assertAlmostEqual(sum(x for x, _ in pts) / len(pts), 0, delta=0.1)
        went = set(self.drive(engine(d), 400).values())
        self.assertEqual(went, {("a", "b"), ("b", "a"), ("c", "d"), ("d", "c")})  # no one changes road at a bridge

    def test_over_one_and_under_the_next(self):
        d = {"pieces": [piece("a", "edge", -2000, 0), piece("b", "edge", 2000, 0)], "roads": [road("main", "a.0", "b.0")]}
        for k, x in enumerate((0, 70)):
            d["pieces"] += [piece(f"n{k}", "edge", x, 1500), piece(f"s{k}", "edge", x, -1500)]
            d["roads"].append(road(f"st{k}", f"n{k}.0", f"s{k}.0"))
        self.assertEqual(problems({**d, "over": [["main", "st0"], ["main", "st1"]]}), "")
        self.assertIn("right away under", problems({**d, "over": [["main", "st0"], ["st1", "main"]]}))

    def test_drivers_take_the_fastest_way(self):
        # a short slow street, or a longer way round that's quicker
        for control in ("lights", "all"):
            with self.subTest(control=control):
                d = {"pieces": [piece("w", "edge", -3000, 0, vph=200, popular=0), piece("c", "cross", -1500, 0, control=control),
                                piece("k", "cross", 1500, 0, control=control), piece("e", "edge", 3000, 0, vph=0, popular=100)],
                     "roads": [road("in", "w.0", "c.2"), road("slow", "c.0", "k.2", lanes=1, mph=15),
                               road("fast", "c.1", "k.1", lanes=3, mph=65, kind="highway"), road("out", "k.0", "e.0")]}
                e, on = engine(d), {}
                for _ in range(1200):
                    e.next_step()
                    on.update((v.id, v.d.road.id) for v in e.vehicles.values() if not v.d.is_link and v.d.road.id in ("d_slowf", "d_fastf"))
                self.assertGreater(list(on.values()).count("d_fastf") / len(on), 0.7)

    def test_a_long_line_at_a_stop_sign_sends_drivers_another_way(self):
        # two ways as good as each other, but one too narrow for all the traffic
        d = {"pieces": [piece("w", "edge", -3000, 0, vph=700, popular=0), piece("c", "cross", -1500, 0, control="all"),
                        piece("k", "cross", 1500, 0, control="all"), piece("e", "edge", 3000, 0, vph=0, popular=100)],
             "roads": [road("in", "w.0", "c.2"), road("near", "c.0", "k.2", lanes=1, mph=40), road("round", "c.1", "k.1", lanes=1, mph=40),
                       road("out", "k.0", "e.0")]}
        e, on = engine(d), {}
        for _ in range(1500):
            e.next_step()
            on.update((v.id, v.d.road.id) for v in e.vehicles.values() if not v.d.is_link and v.d.road.id in ("d_nearf", "d_roundf"))
        self.assertGreater(list(on.values()).count("d_roundf") / len(on), 0.15)

    def test_roundabouts_of_all_shapes(self):
        for ports, lanes, ring, feet in (("0246", 1, 1, 140), ("0246", 2, 2, 180), ("0246", 2, 1, 140), ("0246", 1, 2, 180), ("04", 2, 2, 180),
                                         ("035", 2, 2, 260), ("02467", [2, 1, 3, 1, 1], 2, 280), ("01234567", 1, 1, 250), ("01234567", 2, 2, 320)):
            with self.subTest(ports=ports, lanes=lanes, ring=ring):
                e = engine(roundabout(ports, lanes, ring, feet, 800 // len(ports)))
                went = set(self.drive(e, 1800).values())
                self.assertEqual(len(went), len(ports) * (len(ports) - 1))  # from every road to every other
                self.assertEqual(sum(map(len, e.pending.values())), 0)
                self.assertFalse(e.per_minute())  # it isn't one of the numbered intersections

    def test_a_swamped_roundabout_keeps_moving(self):
        # (the second once filled its inside lane solid after 17 minutes)
        for ports, lanes, ring, feet, vph in (("0246", 1, 1, 120, 1200), ("0246", 2, 2, 180, 900), ("02467", 1, 2, 230, 1200), ("01234567", 1, 2, 250, 1200)):
            with self.subTest(ports=ports, ring=ring):
                e = engine(roundabout(ports, lanes, ring, feet, vph))
                for _ in range(6):
                    self.assertGreater(len(self.drive(e, 300)), 50)

    def test_a_roundabout_takes_about_as_many_as_traffic_engineers_expect(self):
        for lanes, low, high in ((1, 950, 1400), (2, 1900, 2600)):  # into an empty circle; the US standard (2010): about 1,130 and 2,260 an hour
            d = roundabout(lanes=lanes, ring=lanes, vph=0)
            d["pieces"][1]["vph"] = 1500 * lanes
            e, seen = engine(d, **{"traffic.truck_percent": 0}), set()
            for t in range(900):
                e.next_step()
                seen |= {v.id for v in e.vehicles.values() if v.d.is_link and v.d.road_link.give_way and t >= 300}
            self.assertGreater(len(seen) * 6, low)
            self.assertLess(len(seen) * 6, high)

    def test_ramps_can_end_at_roundabouts(self):
        d = example()
        for p in d["pieces"]:
            if p["type"] == "cross":
                p.update(type="round", diameter=180, ring=2)
                for r in d["roads"]:
                    for end in (r["a"], r["b"]):
                        if end[0] == p["id"]:
                            end[1] = str(2 * int(end[1]))
        self.assertEqual(problems(d), "")
        went = set(self.drive(engine(d), 1500).values())
        self.assertGreaterEqual(went, {(a, b) for a in ("p1", "p2", "p3", "p4") for b in ("p1", "p2", "p3", "p4") if a != b})

    def test_intersections_at_any_angle(self):
        for arms in ((0, 45, 180, 225), (20, 110, 200, 290), (90, 210, 330), (0, 130, 180), (0, 60, 135, 180, 270), (0, 60, 120, 180, 240, 300), (0, 120)):
            for control in ("lights", "all", "ns", "ew"):
                with self.subTest(arms=arms, control=control):
                    e = engine(star(arms, 2, control))
                    self.assertEqual(len(set(self.drive(e, 1800).values())), len(arms) * (len(arms) - 1))  # from every road to every other
                    self.assertEqual(sum(map(len, e.pending.values())), 0)

    def test_green_lights_never_let_crossing_traffic_go_together(self):
        for arms in ((0, 90, 180, 270), (0, 45, 180, 225), (90, 210, 330), (0, 60, 135, 180, 270), (0, 60, 120, 180, 240, 300)):
            for lanes in (1, 2, 3):
                net = engine(star(arms, lanes)).net
                inter = net.intersections["c"]
                self.assertEqual({k for _, ok in inter.phases for k in ok}, set(range(len(inter.road_links))))  # everyone gets a green
                for _, ok in inter.phases:
                    for k in ok:
                        rl = inter.road_links[k]
                        for o in rl.clash:
                            if o.index in ok:  # only a left turn, which waits for a gap
                                self.assertTrue(o in rl.oncoming + rl.brush or rl in o.oncoming, (arms, lanes, rl.start_road.id, o.start_road.id))

    def test_left_turns_finish_on_the_yellow(self):
        for arms in ((0, 90, 180), (0, 45, 180, 225)):  # one lane, with too much oncoming traffic to find a gap in
            with self.subTest(arms=arms):
                e = engine(star(arms, 1, "lights", 1000))
                lefts, late, seen = {rl for rl in e.net.intersections["c"].road_links if rl.oncoming}, 0, set()
                for _ in range(1500):
                    before = {v.id for v in e._out if v.out is v.d}
                    e.next_step()
                    for v in e.vehicles.values():
                        if v.id in before and v.out is None and not v.d.road_link.intersection.is_green(v.d.road_link) if v.d.is_link else False:
                            late += 1  # it waited in the middle, and went once the light changed
                        if v.d.is_link and v.d.road_link in lefts and v.out is v.d:
                            seen.add(v.id)
                            self.assertLess(v.pos, e._wait_at(v.d) + 0.6)  # out of the oncoming traffic's way
                    for q in e._occ.values():
                        for a, b in zip(q, q[1:]):
                            self.assertLess(a.pos, b.pos - b.length + 0.01)
                self.assertGreater(late, 10)
                self.assertGreater(len(seen), 15)

    def test_one_way_streets(self):
        for control in ("lights", "all", "ns"):
            with self.subTest(control=control):
                # east-west runs west to east only
                went = set(self.drive(engine(star((0, 90, 180, 270), 2, control, oneway={0: "out", 2: "in"})), 1500).values())
                self.assertEqual(went, {("e2", "e0"), ("e2", "e1"), ("e2", "e3"), ("e1", "e0"), ("e3", "e0"), ("e1", "e3"), ("e3", "e1")})
        self.assertIn("no traffic can get to", problems(star((0, 180), oneway={0: "out", 1: "out"})))
        self.assertIn("nowhere to go", problems(star((0, 90, 180), oneway={0: "in", 1: "in", 2: "in"})))

    def test_one_way_streets_at_bridges_and_roundabouts(self):
        d = {"pieces": [piece("b", "bridge", 0, 0), *(piece(f"e{k}", "edge", *xy) for k, xy in enumerate(((2000, 0), (0, 2000), (-2000, 0), (0, -2000))))],
             "roads": [road("w", "e2.0", "b.2", oneway=True), road("e", "b.0", "e0.0", oneway=True), road("n", "e1.0", "b.1"), road("s", "b.3", "e3.0")]}
        self.assertEqual(set(self.drive(engine(d), 400).values()), {("e2", "e0"), ("e1", "e3"), ("e3", "e1")})
        d["roads"][1].update(a=["e0", "0"], b=["b", "0"])
        self.assertIn("one-way the same way", problems(d))
        d = roundabout()
        d["roads"][0]["oneway"] = True  # (from the circle)
        d["roads"][2].update(a=["e4", "0"], b=["c", "4"], oneway=True)
        went = set(self.drive(engine(d), 1500).values())
        self.assertEqual(went, {("e2", "e0"), ("e2", "e6"), ("e4", "e0"), ("e4", "e2"), ("e4", "e6"), ("e6", "e0"), ("e6", "e2")})

    def test_a_winding_road(self):
        for oneway in (False, True):
            with self.subTest(oneway=oneway):
                via = [[-1200, 500], [-500, -400], [200, 500], [900, -300]]
                d = {"pieces": [piece("a", "edge", -2000, 0, vph=400), piece("b", "edge", 2000, 0, vph=400)], "roads": [road("w", "a.0", "b.0", via=via, mph=50, oneway=oneway)]}
                net, bad, notes = D.build(D.clean(d))
                self.assertEqual(bad, [])
                pts = [(p["x"] / D.FT, p["y"] / D.FT) for p in net["roads"][0]["points"]]
                for q in via:
                    self.assertLess(D.from_line(q, pts), 15)
                e, fast, over = engine(d), 0, []
                for _ in range(400):
                    e.next_step()
                    for v in e.vehicles.values():
                        for a, b, top in v.d.slows:
                            if a < v.pos < b:
                                over.append(v.speed - top)
                        fast = max(fast, v.speed)
                self.assertLess(sorted(over)[int(0.95 * len(over))], 1.5)
                self.assertGreater(fast, 14.5 + 3)  # the tightest allows 14.5 m/s: slowing for the bends, not all the way along
                self.assertGreater(sum(e.finished.values()), 20)

    def test_a_change_of_speed_limit_partway(self):
        d = example()
        next(r for r in d["roads"] if r["id"] == "r2")["mph"] = 45
        self.drive(engine(d), 300)

    def test_drivers_slow_for_a_bend(self):
        d = {"pieces": [piece("c", "cross", 0, 0), piece("k", "cross", 900, 900), piece("a", "edge", -1500, 0), piece("b", "edge", 900, 2500)],
             "roads": [road("in", "a.0", "c.2"), road("bend", "c.0", "k.3", lanes=1, mph=60), road("out", "k.1", "b.0")]}
        net, bad, notes = D.build(D.clean(d))
        self.assertEqual(bad, [])
        self.assertLess(notes["bend"], 60)
        e = engine(d)
        tops = [top for l in e.net.lanes if l.road.id == "d_bendf" for _, _, top in l.slows]
        self.assertLess(abs(min(tops) / S.MPH - notes["bend"]), 1)


class Checking(unittest.TestCase):
    def test_says_what_is_wrong(self):
        self.assertIn("nothing here", problems({"pieces": [], "roads": []}))
        d = example()
        self.assertEqual(problems(d), "")
        without = lambda id: {**d, "roads": [r for r in d["roads"] if r["id"] != id]}
        self.assertIn("off-ramp here isn't joined", problems(without("r9")))
        self.assertIn("onto this bridge but not off", problems(without("r3")))
        narrow = example()
        next(r for r in narrow["roads"] if r["id"] == "r2")["lanes"] = 2
        self.assertIn("must match", problems(narrow))
        x = crossroads()
        x["pieces"] += [piece("f", "edge", -1500, 700), piece("g", "edge", 1500, 700)]
        x["roads"].append(road("over", "f.0", "g.0"))
        self.assertEqual(problems(x), "")  # they cross squarely: a bridge
        x["pieces"][-1]["y"] = x["pieces"][-2]["y"] = 80
        self.assertIn("too close to an intersection", problems(x))
        slant = {"pieces": [piece("a", "edge", -2000, 0), piece("b", "edge", 2000, 0), piece("c", "edge", -2000, -400), piece("d", "edge", 2000, 400)],
                 "roads": [road("one", "a.0", "b.0"), road("two", "c.0", "d.0")]}
        self.assertIn("too sharp an angle", problems(slant))
        slant["pieces"][2]["y"] = slant["pieces"][3]["y"] = 30
        self.assertIn("overlap", problems(slant))
        close = crossroads()
        close["pieces"][1]["x"] = 150
        self.assertIn("too short", problems(close))

    def test_says_when_roads_meet_too_sharply(self):
        self.assertIn("too sharply", problems(star((0, 20, 180))))
        self.assertIn("can't meet this sharply", problems(star((0, 30, 180), lanes=4)))
        self.assertEqual(problems(star((0, 30, 180), lanes=1)), "")
        with self.assertRaises(ValueError):
            D.clean(star((0, 40, 80, 120, 160, 200, 240)))
        d = star((0, 90, 180))
        d["roads"][0]["a"] = ["c", "3"]
        with self.assertRaises(ValueError):
            D.clean(d)

    def test_says_what_is_wrong_with_a_roundabout(self):
        self.assertEqual(problems(roundabout()), "")
        self.assertIn("at least two roads", problems(roundabout("0")))
        self.assertIn("at least 260 feet", problems(roundabout("01")))
        self.assertEqual(problems(roundabout("01", diameter=260)), "")
        self.assertEqual(problems(roundabout("01234567", lanes=4, diameter=400)), "")  # the biggest fits any
        d = roundabout("04")
        d["pieces"] += [piece("n", "edge", 100, 1500), piece("s", "edge", 100, -1500)]
        d["roads"].append(road("over", "n.0", "s.0"))
        self.assertIn("across a roundabout", problems(d))
        d["pieces"][-1]["x"] = d["pieces"][-2]["x"] = 700
        self.assertEqual(problems(d), "")  # clear of it: a bridge over the road in

    def test_wont_take_nonsense(self):
        for bad in ([], {"pieces": 5}, {"pieces": [{"id": "a"}]}, {"pieces": [piece("a", "castle", 0, 0)]}, {"pieces": [piece("../a", "edge", 0, 0)]},
                    {"pieces": [piece("a", "edge", math.nan, 0)]}, {"pieces": [], "roads": [road("r", "a.0", "b.0")]}):
            with self.assertRaises((ValueError, TypeError, LookupError, AttributeError)):
                D.clean(bad)


class Saving(unittest.TestCase):
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as folder:
            d = D.clean({**example(), "name": "My ../road: 2"})
            self.assertTrue(D.save(d, folder))
            self.assertEqual(os.listdir(folder), ["My road 2.json"])
            with open(os.path.join(folder, "junk.json"), "w") as f:
                f.write("{")
            (back,) = D.saved(folder)
            self.assertEqual({**back, "name": d["name"]}, d)
            self.assertFalse(D.save({**d, "name": "../"}, folder))
            self.assertFalse(D.save({**d, "name": "CON"}, folder))


if __name__ == "__main__":
    unittest.main()
