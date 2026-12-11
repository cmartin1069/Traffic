"""Command line: `python -m traffic_sim live|demo|settings|run`."""
import argparse
import json
import os

from .engine import Engine
from .generator import grid, random_flows
from . import settings as S


def summarize(eng):
    st = eng.get_stats()
    print(f"\nSimulated {st['time']:.0f}s")
    print(f"  Completed trips : {st['finished']}  (still on road: {st['running']}, stopped/queued: {st['waiting']})")
    print(f"  Avg travel time : {st['avg_travel_time']:.0f}s")
    for t, s in st["by_type"].items():
        tt = f"{s['avg_travel_time']:.0f}s" if s["avg_travel_time"] else "n/a"
        print(f"  {t.capitalize():6}: {s['finished']} finished, avg trip {tt}")


def simulate(eng, seconds, out):
    steps = int(seconds / eng.interval)
    for k in range(steps):
        eng.next_step()
        if (k + 1) % max(steps // 10, 1) == 0:
            print(f"  {100 * (k + 1) // steps}%  t={eng.time:.0f}s  vehicles={eng.get_vehicle_count()}", flush=True)
    summarize(eng)
    if out:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        eng.save_replay_html(out)
        print(f"\nReplay saved: {os.path.abspath(out)}  (open it in a web browser)")


# quick flags: (flag, settings section, key, type, help)
FLAGS = [
    ("--minutes", "simulation", "duration_minutes", float, "minutes of traffic to simulate"),
    ("--seed", "simulation", "random_seed", int, "random seed (change for a different random day)"),
    ("--rows", "roads", "grid_rows", int, "intersections north-south"),
    ("--cols", "roads", "grid_cols", int, "intersections east-west"),
    ("--lanes", "roads", "lanes_per_direction", int, "lanes per direction"),
    ("--speed-limit", "roads", "speed_limit_mph", float, "speed limit, mph"),
    ("--demand", "traffic", "vehicles_per_hour_per_entry", float, "vehicles/hour entering on each edge road"),
    ("--trucks", "traffic", "truck_percent", float, "percent of vehicles that are trucks"),
    ("--green", "signals", "through_green_seconds", float, "green time for through traffic, s"),
    ("--left-green", "signals", "left_turn_green_seconds", float, "green arrow time for left turns, s"),
    ("--yellow", "signals", "yellow_seconds", float, "yellow time, s"),
]


def build(cfg):
    sim, rd, sg, tr = cfg["simulation"], cfg["roads"], cfg["signals"], cfg["traffic"]
    duration = sim["duration_minutes"] * 60
    net = grid(rd["grid_rows"], rd["grid_cols"], rd["block_length_feet"] * S.FT, rd["lanes_per_direction"],
               rd["speed_limit_mph"] * S.MPH, sg["through_green_seconds"], sg["left_turn_green_seconds"],
               sg["yellow_seconds"])
    flows = random_flows(net, duration, tr["vehicles_per_hour_per_entry"], tr["truck_percent"] / 100,
                         sim["random_seed"], S.vehicle_params(cfg["cars"], "car"),
                         S.vehicle_params(cfg["trucks"], "truck"), tr["driver_speed_variation_percent"] / 100)
    return net, flows, duration


def main():
    ap = argparse.ArgumentParser(prog="traffic_sim", description="Car/truck traffic simulator (CityFlow-compatible).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="build a signalized grid with random car/truck traffic and run it")
    d.add_argument("--settings", metavar="FILE", help="settings file (make one with: python -m traffic_sim settings)")
    for flag, _, _, typ, hlp in FLAGS:
        d.add_argument(flag, type=typ, help=hlp)
    d.add_argument("--save-scenario", metavar="DIR", help="also write CityFlow-format config/roadnet/flow JSON here")
    d.add_argument("--out", default="output/replay.html")

    t = sub.add_parser("settings", help="write an editable settings file with every parameter and its default")
    t.add_argument("file", nargs="?", default="settings.json")

    lv = sub.add_parser("live", help="watch live traffic in your browser, with sliders to change it")
    lv.add_argument("--settings", metavar="FILE", help="settings file to start from")
    lv.add_argument("--port", type=int, default=8765)
    lv.add_argument("--no-browser", action="store_true", help="don't open the browser")

    r = sub.add_parser("run", help="run a CityFlow-format config.json")
    r.add_argument("config")
    r.add_argument("--minutes", type=float, default=60)
    r.add_argument("--out", default="output/replay.html")

    a = ap.parse_args()
    if a.cmd == "settings":
        S.write_template(a.file)
        print(f"Wrote {os.path.abspath(a.file)}. Edit it, then run:  python -m traffic_sim demo --settings {a.file}")
    elif a.cmd == "live":
        from .live import serve
        serve(S.load(a.settings), a.port, not a.no_browser)
    elif a.cmd == "demo":
        cfg = S.load(a.settings)
        for flag, sec, key, _, _ in FLAGS:
            val = getattr(a, flag[2:].replace("-", "_"))
            if val is not None:
                cfg[sec][key] = val
        net, flows, duration = build(cfg)
        sim = cfg["simulation"]
        if a.save_scenario:
            os.makedirs(a.save_scenario, exist_ok=True)
            for name, obj in (("roadnet.json", net), ("flow.json", flows), ("config.json", {
                    "interval": sim["time_step_seconds"], "seed": sim["random_seed"], "dir": "",
                    "roadnetFile": "roadnet.json", "flowFile": "flow.json", "rlTrafficLight": False, "rightOnRed": True, "reroute": True, "reactionTimes": True,
                    "rightLaneStraight": cfg["traffic"]["right_lane_straight_percent"] / 100,
                    "laneChange": False, "saveReplay": False,
                    "turnSpeed": cfg["roads"]["turn_speed_mph"] * S.MPH})):
                with open(os.path.join(a.save_scenario, name), "w") as f:
                    json.dump(obj, f, indent=1)
            print(f"Scenario written to {a.save_scenario}/")
        rd, tr = cfg["roads"], cfg["traffic"]
        print(f"Running {rd['grid_rows']}x{rd['grid_cols']} grid, {len(flows)} vehicles, "
              f"{tr['truck_percent']:g}% trucks, {sim['duration_minutes']:g} min...")
        eng = Engine(roadnet=net, flows=flows, interval=sim["time_step_seconds"], seed=sim["random_seed"],
                     turn_speed=rd["turn_speed_mph"] * S.MPH, right_straight=tr["right_lane_straight_percent"] / 100)
        simulate(eng, duration, a.out)
    else:
        print(f"Running {a.config}...")
        simulate(Engine(a.config), a.minutes * 60, a.out)


if __name__ == "__main__":
    main()
