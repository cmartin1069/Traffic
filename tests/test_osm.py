"""Bringing OpenStreetMap files in as designs. The maps here are made up."""
import json
import math
import threading
import unittest
import urllib.request

from traffic_sim import design as D
from traffic_sim import osm
from traffic_sim import settings as S
from traffic_sim.live import LiveEngine, make_server, with_sliders


def osm_file(ways, signs=None, box=(-500, -400, 500, 400)):
    """A map file. ways: [([(x, y), ...], {tag: value})], in metres; signs: {(x, y): {tag: value}}."""
    ids, out = {}, []
    lat, lon = lambda y: 40 + y / 111_320, lambda x: -95 + x / (111_320 * math.cos(math.radians(40)))
    tags = lambda t: "".join(f'<tag k="{k}" v="{v}"/>' for k, v in t.items())
    for pts, t in ways:
        out.append("<way>" + "".join(f'<nd ref="{ids.setdefault(p, len(ids) + 1)}"/>' for p in pts) + tags(t) + "</way>")
    spots = [f'<node id="{i}" lat="{lat(y):.8f}" lon="{lon(x):.8f}">{tags((signs or {}).get((x, y), {}))}</node>' for (x, y), i in ids.items()]
    b = f'<bounds minlat="{lat(box[1])}" minlon="{lon(box[0])}" maxlat="{lat(box[3])}" maxlon="{lon(box[2])}"/>' if box else ""
    return '<?xml version="1.0" encoding="UTF-8"?>\n<osm version="0.6">' + b + "".join(spots + out) + "</osm>"


def street(*pts, kind="residential", **tags):
    return list(pts), {"highway": kind, **tags}


def cross(signs=None, **tags):
    """A busy road and a small one that meet in the middle."""
    return osm_file([street((-900, 0), (0, 0), (900, 0), kind="secondary", name="Main", **tags), street((0, -900), (0, 0), (0, 900), name="Side")], signs)


class MapFiles(unittest.TestCase):
    def ready(self, text, **more):
        d, say = osm.read(text, **more)
        net, problems, _ = D.build(d)
        self.assertEqual(problems, [])
        self.assertEqual(D.clean(json.loads(json.dumps(d))), d)  # it can be saved as it is
        return d, net, " ".join(say)

    def one(self, d, type):
        [p] = [p for p in d["pieces"] if p["type"] == type]
        return p

    def test_a_crossroads(self):
        d, net, say = self.ready(cross())
        p = self.one(d, "cross")
        self.assertEqual(sorted(p["arms"]), [0, 90, 180, 270])
        self.assertAlmostEqual(math.hypot(p["x"], p["y"]), 0, delta=1)
        ends = sorted(round(math.hypot(q["x"], q["y"])) for q in d["pieces"] if q["type"] == "edge")
        for far, want in zip(ends, (400, 400, 500, 500)):  # cut off where the map ends
            self.assertAlmostEqual(far * D.FT, want, delta=1)
        self.assertEqual({r["name"] for r in d["roads"]}, {"Main", "Side"})
        self.assertIn("1 intersection,", say)
        e = LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 4}), seed=1, roadnet=net)
        for _ in range(900):
            e.next_step()
        self.assertGreater(len(e.crossings), 20)

    def test_what_the_map_says_and_what_is_guessed(self):
        for tags, lanes, mph, guess in (({}, 2, 40, ["lanes", "mph"]), ({"lanes": "2", "maxspeed": "35 mph"}, 1, 35, []), ({"lanes": "5"}, 2, 40, ["mph"]),
                                        ({"maxspeed": "50"}, 2, 30, ["lanes"]), ({"lanes:forward": "3", "lanes:backward": "2", "maxspeed": "fast"}, 3, 40, ["mph"]),
                                        ({"lanes": "3", "oneway": "yes"}, 3, 40, ["mph"])):
            d, _, _ = self.ready(cross(**tags))
            r = next(r for r in d["roads"] if r["name"] == "Main")
            self.assertEqual((r["lanes"], r["mph"], r.get("guess", [])), (lanes, mph, guess), tags)

    def test_who_goes_when(self):
        light, stop = {"highway": "traffic_signals"}, {"highway": "stop"}
        at = lambda signs: self.one(self.ready(cross(signs))[0], "cross")
        self.assertEqual((at({})["control"], at({}).get("guess")), ("ns", ["control"]))  # the smaller street stops
        self.assertEqual((at({(0, 0): light})["control"], at({(0, 0): light}).get("guess")), ("lights", None))
        self.assertEqual(at({(0, 0): {**stop, "stop": "all"}})["control"], "all")
        # signs a little way up the roads that have to stop
        ways = lambda: [street((-900, 0), (-15, 0), (0, 0), (15, 0), (900, 0)), street((0, -900), (0, -15), (0, 0), (0, 15), (0, 900))]
        for signs, want in ((((-15, 0), (15, 0)), "ew"), (((0, 15), (0, -15)), "ns"), (((0, 15), (0, -15), (15, 0), (-15, 0)), "all")):
            p = self.one(self.ready(osm_file(ways(), dict.fromkeys(signs, stop)))[0], "cross")
            self.assertEqual((p["control"], p.get("guess")), (want, None))
        self.assertEqual(self.one(self.ready(osm_file(ways(), {(15, 0): light}))[0], "cross")["control"], "lights")

    def test_one_way_streets_and_which_way(self):
        for tag, x in (("yes", -1), ("-1", 1)):
            d, _, _ = self.ready(cross(oneway=tag))
            at = {p["id"]: p for p in d["pieces"]}
            mine = [r for r in d["roads"] if r["oneway"]]
            self.assertEqual(len(mine), 2)
            for r in mine:
                self.assertGreater((at[r["a"][0]]["x"] - at[r["b"][0]]["x"]) * x, 0)

    def test_which_road_is_on_top(self):
        a, b = ((-900, 0), (900, 0)), ((0, -900), (0, 900))
        for one, two, top in (({"bridge": "yes", "layer": "1"}, {}, "A"), ({}, {"bridge": "yes"}, "B"), ({"tunnel": "yes"}, {}, "B"), ({"layer": "-1"}, {}, "B")):
            d, _, _ = self.ready(osm_file([street(*a, name="A", **one), street(*b, name="B", **two)]))
            names = {r["id"]: r["name"] for r in d["roads"]}
            self.assertEqual([names[r] for r in d["over"][0]][0], top)

    def test_a_highway_comes_in_without_its_ramps(self):
        h = [street((-900, 15), (900, 15), kind="motorway", oneway="-1", lanes="3", ref="I 1"), street((-900, -15), (-200, -15), (900, -15), kind="motorway", lanes="3", ref="I 1")]
        d, _, say = self.ready(osm_file(h + [street((-200, -15), (0, -200), kind="motorway_link"), street((0, -900), (0, -200), (0, 900), kind="primary", bridge="yes")]))
        self.assertEqual(sorted((r["kind"], r["oneway"]) for r in d["roads"]), [("highway", True), ("highway", True), ("street", False)])
        self.assertEqual(len(d["over"]), 2)
        self.assertIn("ramps and separate turning lanes (1 on the map)", say)

    def test_a_roundabout_with_islands(self):
        at = lambda deg, r=20: (round(r * math.cos(math.radians(deg)), 3), round(r * math.sin(math.radians(deg)), 3))
        ring = [at(k) for k in range(0, 360, 15)]
        ways = [(ring[:13], {"highway": "tertiary", "junction": "roundabout"}), (ring[12:] + ring[:1], {"highway": "tertiary", "junction": "roundabout"})]
        for deg in (0, 90, 195, 270):
            ways += [street(at(deg, 60), at(deg + 15), oneway="yes", kind="tertiary"), street(at(deg - 15), at(deg, 60), oneway="yes", kind="tertiary"),
                     street(at(deg, 60), at(deg, 900), kind="tertiary")]
        d, _, _ = self.ready(osm_file(ways))
        p = self.one(d, "round")
        self.assertAlmostEqual(p["diameter"] * D.FT, 46, delta=4)
        self.assertEqual(sorted(k for r in d["roads"] for q, k in (r["a"], r["b"]) if q == p["id"]), ["0", "2", "4", "6"])
        self.assertEqual([r["oneway"] for r in d["roads"]], [False] * 4)

    def test_a_road_follows_its_shape_on_the_map(self):
        shape = [(x, 100 * math.sin(x / 120)) for x in range(-900, 901, 30)]
        d, _, _ = self.ready(osm_file([street(*shape, kind="tertiary")]))
        [r] = d["roads"]
        at = {p["id"]: p for p in d["pieces"]}
        line = D.winding(D.port(at[r["a"][0]], "0")[0], None, D.port(at[r["b"][0]], "0")[0], None, r["via"])
        want = [(x / D.FT, y / D.FT) for x, y in shape if abs(x) < 480]
        self.assertLess(max(D.from_line(q, line) for q in want), 30)

    def test_dead_ends_and_loops(self):
        main = street((-900, 0), (-200, 0), (0, 0), (200, 0), (900, 0), kind="tertiary")
        d, _, say = self.ready(osm_file([main, street((-200, 0), (-200, 50)), street((200, 0), (200, 200)),
                                         street((0, 0), (0, -200)), street((0, -200), (50, -250), (0, -300), (-50, -250), (0, -200))]))
        self.assertIn("1 dead end shorter", say)
        self.assertIn("1 loop", say)
        self.assertEqual(sum(p["type"] == "cross" for p in d["pieces"]), 2)
        self.assertEqual(sum(p["type"] == "edge" for p in d["pieces"]), 4)

    def test_divided_roads(self):
        two = lambda name, line, **t: [street(*line(10), oneway="yes", kind="tertiary", name=name, lanes="2", **t),
                                       street(*line(-10)[::-1], oneway="yes", kind="tertiary", name=name, lanes="2", **t)]
        # two of them cross, and a side street meets only the near side of one
        ways = two("First", lambda y: [(900, y), (200, y), (10, y), (-10, y), (-900, y)] if y > 0 else [(900, y), (10, y), (-10, y), (-900, y)]) + \
            two("Second", lambda x: [(x, -900), (x, -10), (x, 10), (x, 900)]) + [street((200, 10), (200, 900), name="Side")]
        d, net, say = self.ready(osm_file(ways, {(10, 10): {"highway": "traffic_signals"}}))
        self.assertEqual(sorted(len(p["arms"]) for p in d["pieces"] if p["type"] == "cross"), [3, 4])
        self.assertEqual(max((p for p in d["pieces"] if p["type"] == "cross"), key=lambda p: len(p["arms"]))["control"], "lights")
        self.assertEqual({(r["oneway"], r["lanes"]) for r in d["roads"] if r["name"] != "Side"}, {(False, 2)})
        self.assertIn("without the strip down the middle: First, Second", say)
        e = LiveEngine(with_sliders(S.DEFAULTS, {"map.layout": 4}), seed=1, roadnet=net)
        for _ in range(900):
            e.next_step()
        self.assertGreater(len(e.crossings), 20)

    def test_a_divided_road_with_a_dead_end(self):
        d, _, say = self.ready(osm_file([street((0, -900), (0, 0), (0, 900), kind="tertiary"), street((300, 0), (320, 0)),
                                         street((0, 0), (20, -8), (280, -8), (300, 0), oneway="yes", name="Out"),
                                         street((300, 0), (280, 8), (20, 8), (0, 0), oneway="yes", name="Out")]))
        [r] = [r for r in d["roads"] if r.get("name") == "Out"]
        self.assertFalse(r["oneway"])
        self.assertNotIn("loop", say)

    def test_both_sides_mapped_going_the_same_way(self):
        side = lambda x: street((0, -40), (x, -20), (x, 20), (0, 40), kind="tertiary", oneway="yes", name="Ave")
        d, _, say = self.ready(osm_file([street((0, -900), (0, -40), kind="tertiary", name="Ave"), side(6), side(-6),
                                         street((0, 40), (0, 900), kind="tertiary", name="Ave")]))
        self.assertEqual([r["oneway"] for r in d["roads"]], [False])
        self.assertIn("both sides of a stretch of Ave going the same way", say)

    def test_intersections_close_together(self):
        for gap, want in ((30, 1), (65, 2)):  # really one; or two, moved a little apart
            d, _, _ = self.ready(osm_file([street((-900, 0), (0, 0), (gap, 0), (900, 0), kind="tertiary"), street((0, 0), (0, 900)), street((gap, 0), (gap, -900))]))
            self.assertEqual(sum(p["type"] == "cross" for p in d["pieces"]), want)

    def test_an_intersection_moved_past_the_edge_of_the_map(self):
        # the last two are a little too close together, and the map ends right after the last
        d, _, _ = self.ready(osm_file([street((0, -900), (0, -394), (0, -326), (0, -100), (0, 900), kind="tertiary", name="Ave"),
                                       *(street((-900, y), (0, y), (900, y), name=f"{-y} St") for y in (-394, -326, -100))]))
        low = min((p for p in d["pieces"] if p["type"] == "cross"), key=lambda p: p["y"])
        out = [p for p in d["pieces"] if p["type"] == "edge" and abs(p["x"]) < 50 and p["y"] < 0]
        self.assertEqual(len(out), 1)
        self.assertLess(out[0]["y"], low["y"] - 400)

    def test_roads_cut_off_right_after_an_intersection(self):
        main = [street((-900, 300), (0, 300), (900, 300), kind="tertiary"), street((0, 900), (0, 300), (0, -900))]
        # a scrap of road in the corner, with a highway close by on each side: no room for it
        close = [street((-900, y), (900, y), kind="motorway", oneway="yes", name=f"I {y}") for y in (-370, -400)]
        corner = [street((495, -385), (900, -385), oneway="yes", name="Scrap"), street((495, -385), (495, -384), (900, -384), name="Bit")]
        d, _, say = self.ready(osm_file(main[:1] + close[:1] + corner + close[1:], box=(-500, -430, 500, 400)))
        self.assertFalse({"Scrap", "Bit"} & {r.get("name") for r in d["roads"]})
        self.assertIn("cut off by the edge of the map right after an intersection", say)

    def test_a_divided_road_that_leaves_right_after_an_intersection(self):
        side = lambda x, up: street(*[(x, y) for y in ((-900, 370, 900) if up else (900, 370, -900))], oneway="yes", kind="primary", name="Blvd", lanes="3")
        d, _, say = self.ready(osm_file([side(10, True), side(-10, False), street((-900, 370), (-10, 370), (10, 370), (900, 370), kind="tertiary", name="St")]))
        self.assertEqual([r["name"] for r in d["roads"]].count("Blvd"), 2)  # it isn't lost
        self.assertEqual(sum(p["type"] == "edge" for p in d["pieces"]), 4)
        self.assertNotIn("cut off", say)

    def test_a_divided_road_that_dips_off_the_map_and_comes_back(self):
        ways = [street((0, 900), (0, -391), (3, -900), name="Ave"), street((0, -391), (150, -385), (300, -390), (420, -430), oneway="yes", name="Drive"),
                street((420, -445), (300, -399), (30, -399), (-6, -401), (0, -391), oneway="yes", name="Drive")]
        d, _, _ = self.ready(osm_file(ways))
        self.assertEqual(sum(p["type"] == "cross" for p in d["pieces"]), 1)

    def test_a_divided_road_that_parts_just_off_the_map(self):
        ways = [street((0, 900), (0, -391), (3, -401), name="Ave"), street((3, -401), (20, -394), (150, -388), (300, -402), (420, -430), oneway="yes", name="Drive"),
                street((420, -418), (300, -392), (150, -378), (0, -391), (-15, -398), (-150, -440), oneway="yes", name="Drive")]
        d, _, _ = self.ready(osm_file(ways))
        [r] = [r for r in d["roads"] if r.get("name") == "Drive" and not r["oneway"]]
        self.assertEqual(sum(p["type"] == "cross" for p in d["pieces"]), 1)

    def test_a_bridge_close_to_an_intersection(self):
        for far in (24, 28, 32):
            top = [street((-900, y), (900, y), kind="motorway", oneway="yes", lanes="3", bridge="yes", layer="1", name=f"I {y}") for y in (0, 24)]
            d, _, _ = self.ready(osm_file(top + [street((0, -900), (0, -far), (0, 60), (0, 900), kind="secondary", lanes="4"),
                                                 street((-900, -far - 60), (0, -far), (900, -far - 60), kind="tertiary"), street((0, 60), (400, 200), (900, 200), kind="tertiary")]))
            self.assertEqual(len(d["over"]), 2)

    def test_named_streets_without_traffic_are_only_drawn(self):
        plain = [street((-900, 0), (0, 0), (100, 0), (900, 0), kind="tertiary", name="Main"), street((0, 0), (0, 900), name="Side")]
        more = [street((0, 0), (0, -150), (-60, -160), kind="service", access="private", name="27th Court"), street((100, 0), (100, 300), access="private", name="Gate"),
                street((-200, 100), (-300, 100), kind="service"), street((-450, 200), (-900, 200), kind="service", name="Way Out"),
                street((-100, 0), (-100, -40), name="Short"), street((-100, -40), (-130, -60), name="Shorter")]
        plain[0][0].insert(1, (-100, 0))
        d, net, say = self.ready(osm_file(plain + more))
        lines = {l["name"]: l["pts"] for l in d["lines"]}
        self.assertEqual(set(lines), {"27th Court", "Gate", "Way Out", "Short", "Shorter"})  # not the one with no name
        self.assertEqual([[round(c * D.FT) for c in q] for q in lines["27th Court"]], [[0, 0], [0, -150], [-60, -160]])
        for name, want in (("Short", {(-100, 0), (-100, -40)}), ("Shorter", {(-100, -40), (-130, -60)})):  # each where it belongs
            self.assertEqual({tuple(round(c * D.FT) for c in q) for q in lines[name]}, want)
        self.assertAlmostEqual(min(x for x, _ in lines["Way Out"]) * D.FT, -500, delta=1)  # cut off where the map ends
        self.assertIn("no traffic: 5 named streets", say)
        # nothing else is any different
        bare, _, _ = self.ready(osm_file(plain))
        self.assertEqual((len(d["pieces"]), len(d["roads"]), {r["name"] for r in d["roads"]}), (len(bare["pieces"]), len(bare["roads"]), {"Main", "Side"}))
        self.assertNotIn("lines", bare)
        self.assertNotIn("lines", self.ready(osm_file(plain + more), bigger_only=True)[0])

    def test_only_the_bigger_roads(self):
        d, _, _ = self.ready(cross(), bigger_only=True)
        self.assertEqual([r["name"] for r in d["roads"]], ["Main"])
        with self.assertRaisesRegex(osm.MapError, "no bigger roads"):
            osm.read(osm_file([street((-900, 0), (900, 0))]), bigger_only=True)

    def test_tilted_grids_come_in_ready_to_run(self):
        for tilt in range(0, 90, 15):
            c, s = math.cos(math.radians(tilt)), math.sin(math.radians(tilt))
            at = lambda x, y: (round(x * c - y * s, 2), round(x * s + y * c, 2))
            xs, ys = (-240, -80, 80, 240), (-120, 0, 120)
            self.ready(osm_file([street(*(at(x, y) for x in (-900, *xs, 900))) for y in ys] + [street(*(at(x, y) for y in (-900, *ys, 900))) for x in xs]))

    def test_no_bounds_and_a_road_that_leaves_right_at_a_point(self):
        self.ready(osm_file([street((-900, 0), (0, 0), (900, 0)), street((0, -900), (0, 0), (0, 900))], box=None))
        d, _, _ = self.ready(osm_file([street((-900, 0), (-500, 0), (0, 0), (500, 0), (900, 0)), street((0, -900), (0, 0), (0, 900))]))
        self.assertEqual(len(d["roads"]), 4)

    def test_files_that_will_not_do(self):
        big = [street((x, -900), *((x, y) for y in range(-390, 391, 60)), (x, 900)) for x in range(-480, 481, 60)] + \
              [street((-900, y), *((x, y) for x in range(-480, 481, 60)), (900, y)) for y in range(-390, 391, 60)]
        for text, why in (("", "isn't an OpenStreetMap file"), ("<osm", "isn't an OpenStreetMap file"), ("<html></html>", "isn't an OpenStreetMap file"),
                          ("PK\x00\x01", "isn't an OpenStreetMap file"), ("<osm></osm>", "no roads"), ('<!DOCTYPE x [<!ENTITY a "b">]><osm/>', "isn't"),
                          ('<osm><node id="1" lat="x" lon="2"/></osm>', "damaged"), ('<osm><node id="1" lat="nan" lon="2"/></osm>', "damaged"),
                          (osm_file([([(0, 0), (9, 9)], {"highway": "footway"})]), "no roads"), (osm_file(big), "too big")):
            with self.assertRaisesRegex(osm.MapError, why):
                osm.read(text)

    def test_the_page_can_send_one(self):
        server = make_server(S.DEFAULTS, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def send(text):
            url = f"http://127.0.0.1:{server.server_port}/import"
            with urllib.request.urlopen(urllib.request.Request(url, json.dumps({"map": text}).encode(), {"Content-Type": "application/json"})) as r:
                return json.load(r)
        self.assertEqual(len(send(cross())["design"]["roads"]), 4)
        self.assertIn("isn't an OpenStreetMap file", send("hello")["error"])


if __name__ == "__main__":
    unittest.main()
