"""User-editable scenario settings in everyday (US) units, converted to simulator units."""
import copy
import json

MPH, FT = 0.44704, 0.3048  # -> m/s, m

DEFAULTS = {
    "simulation": {
        "_notes": "How long to simulate. Same seed + same settings = identical run.",
        "duration_minutes": 30,
        "time_step_seconds": 1.0,
        "random_seed": 0,
    },
    "roads": {
        "_notes": "A grid of signalized intersections; traffic enters and leaves at the edges. "
                  "left_turn_lane = length of the left-turn lanes you can add on the live page.",
        "grid_rows": 3,
        "grid_cols": 3,
        "block_length_feet": 1000,
        "lanes_per_direction": 3,
        "speed_limit_mph": 40,
        "turn_speed_mph": 19,
        "left_turn_lane_feet": 200,
    },
    "signals": {
        "_notes": "Fixed-time cycle: E-W through, E-W left, N-S through, N-S left, each followed by yellow.",
        "through_green_seconds": 30,
        "left_turn_green_seconds": 15,
        "yellow_seconds": 3,
    },
    "traffic": {
        "_notes": "Demand is per entry road. 3x3 grid has 12 entries, so 300 = 3,600 vehicles/hour total. "
                  "right_lane_straight = share of vehicles going straight that use the right lane, holding up right turns (3 or more lanes).",
        "vehicles_per_hour_per_entry": 300,
        "truck_percent": 15,
        "right_lane_straight_percent": 30,
        "driver_speed_variation_percent": 10,
    },
    "highway": {
        "_notes": "The highway layout on the live page: a straight highway both ways, with an off-ramp and an on-ramp "
                  "at each interchange. Traffic: vehicles_per_hour come on at each end, ramp_vehicles_per_hour at each "
                  "on-ramp; exit_percent of the traffic passing each off-ramp takes it.",
        "lanes_per_direction": 3,
        "interchanges": 2,
        "interchange_spacing_feet": 5000,
        "merge_lane_feet": 1000,
        "speed_limit_mph": 65,
        "ramp_speed_mph": 45,
        "vehicles_per_hour": 3000,
        "ramp_vehicles_per_hour": 600,
        "exit_percent": 15,
    },
    "map": {
        "_notes": "Color of an intersection's stopped-vehicle count: yellow or red from this many up, otherwise green. "
                  "layout (live page): 0 = city grid, 1 = highway with ramps.",
        "layout": 0,
        "yellow_at_stopped": 10,
        "red_at_stopped": 25,
    },
    "cars": {
        "_notes": "Braking = normal comfortable braking; max_braking = emergency limit.",
        "length_feet": 15,
        "top_speed_mph": 45,
        "acceleration_mph_per_sec": 4.5,
        "braking_mph_per_sec": 6.7,
        "max_braking_mph_per_sec": 13.4,
        "gap_when_stopped_feet": 8,
        "following_time_seconds": 1.5,
    },
    "trucks": {
        "_notes": "Defaults approximate a loaded tractor-trailer.",
        "length_feet": 40,
        "top_speed_mph": 34,
        "acceleration_mph_per_sec": 1.8,
        "braking_mph_per_sec": 4.5,
        "max_braking_mph_per_sec": 9.0,
        "gap_when_stopped_feet": 12,
        "following_time_seconds": 2.2,
    },
}


def load(path=None):
    s = copy.deepcopy(DEFAULTS)
    if path:
        with open(path) as f:
            user = json.load(f)
        for sec, vals in user.items():
            if sec not in s:
                raise ValueError(f"unknown settings section '{sec}' (expected one of {', '.join(s)})")
            for k, v in vals.items():
                if k not in s[sec]:
                    raise ValueError(f"unknown setting '{sec}.{k}' (expected one of {', '.join(x for x in s[sec] if x[0] != '_')})")
                s[sec][k] = v
    return s


def write_template(path):
    with open(path, "w") as f:
        json.dump(DEFAULTS, f, indent=2)


def vehicle_params(v, kind):
    """Settings section -> CityFlow vehicle parameters (metres, m/s)."""
    return {
        "type": kind,
        "length": round(v["length_feet"] * FT, 2),
        "width": 2.5 if kind == "truck" else 1.9,
        "maxSpeed": round(v["top_speed_mph"] * MPH, 2),
        "usualPosAcc": round(v["acceleration_mph_per_sec"] * MPH, 2),
        "maxPosAcc": round(v["acceleration_mph_per_sec"] * MPH * 1.5, 2),
        "usualNegAcc": round(v["braking_mph_per_sec"] * MPH, 2),
        "maxNegAcc": round(v["max_braking_mph_per_sec"] * MPH, 2),
        "minGap": round(v["gap_when_stopped_feet"] * FT, 2),
        "headwayTime": v["following_time_seconds"],
    }
