# Traffic — car & truck traffic simulator

A small, dependency-free traffic simulator (pure Python 3.9+), modelled on
[CityFlow](https://github.com/cityflow-project/CityFlow). It reads and writes CityFlow's
`roadnet.json` / `flow.json` / `config.json` formats, mirrors CityFlow's `Engine` API, and
adds distinct **car** and **truck** behaviour plus a browser replay viewer.

## Quick start (no programming needed)

1. Install Python 3 from https://www.python.org/downloads/ (on Windows, tick **"Add Python to PATH"**).
2. Download this repo: on GitHub click **Code → Download ZIP**, then unzip it.
3. Open a terminal in the unzipped folder:
   - **Windows:** open the folder in File Explorer, click the address bar, type `cmd`, press Enter.
   - **Mac:** right-click the folder → **New Terminal at Folder**.
4. Run:
   ```bash
   python -m traffic_sim demo
   ```
   (Mac: use `python3` instead of `python`.)
5. Open `output/replay.html` in your web browser. Press **Play**, drag to pan, scroll to zoom.

### Change the traffic live

```bash
python -m traffic_sim live
```

This opens a page in your web browser with sliders for demand, trucks, right-lane use, light times, speed limit, acceleration, following
gaps and the road layout. Move one and watch the traffic react. Keep the black window open while you use it; close it to stop.

- Click a lane on the map to add a barrier (pink): a 50 ft obstruction, or a closure that starts 150 ft into the block and
  runs to the next light. Click it again to remove it. Vehicles merge into the next lane when they reach it.
- The number beside each intersection is how many vehicles a minute get through it, averaged over the last 5 minutes.
- Below it is how many vehicles are stopped there or on the blocks leading to it, averaged over the last minute. It's green,
  yellow or red; the two color sliders set the cutoffs. The small
  numbers at each light are how many are in line on each lane (each counts until it's past the light), then how many green lights it
  takes to clear that line: 0.5 is half of one green, and over 1 (red) means the green is too short for it. This assumes
  the road ahead is clear, counts on about as many turns on red as there have been lately, and leaves out waiting for
  oncoming traffic.
- The dials by each intersection add seconds to, or take them off, its own lights: the green light (●) and the left-turn
  arrow (↰), east-west (↔) and north-south (↕). Scroll on a dial, or drag it up or down; double-click sets it back to 0.
- The right-lane slider is the share of vehicles going straight that do it from the right lane, holding up right turns, on
  roads with 3 or 4 lanes. The rest use the center lanes.
- Choose "Left-turn lanes" and click an intersection to widen all its roads with an added left-turn-only lane, 200 ft long
  (`left_turn_lane_feet` in the settings). The old left lane becomes a straight lane, and one-lane roads gain a left-turn
  arrow. Click again to remove it. Traffic keeps running.
- Choose "Stop signs" and click an intersection: each click goes lights → all-way stop → two-way stop where north-south
  traffic stops → two-way stop where east-west traffic stops → lights. Every driver at a stop sign comes to a full stop.
  At an all-way stop the first to stop goes first. At a two-way stop drivers wait for a gap in the street that doesn't
  stop. Drivers whose paths don't cross go together, and a driver can start once the car crossing in front is halfway
  through.
- Choose "No left turns" and click an intersection: each click bans left turns from the east-west street, then from the
  north-south street, then from both, then allows them again. Drivers who wanted that turn find another way; with a
  median, that's a U-turn at the next opening and a right turn back.
- "Lanes each way" has one slider for the east-west streets and one for the north-south streets.
- "Medians" puts a 26 ft median down the east-west streets, the north-south streets, or all of them. Before each
  intersection a left-turn lane is cut into it (100 ft, the "Turn lane cut into the median" slider). Halfway along
  each block is an opening with its own turn lane each way, for U-turns, which drivers take at up to 10 mph, giving way
  to traffic coming along the road they turn into.
- "Left-turn timing" picks how left turns work at the lights: the arrow after the green, with a flashing red during the
  green (stop, then go when clear; the default); the arrow before the green, with no left turns during it; or the arrow
  after the green, with a flashing yellow during it (go when clear, no need to stop first).
- Every start brings different traffic (the live page ignores `random_seed`).
- Percent stopped is the share of cars and trucks on the road that are standing still, averaged over the last 5 minutes.
  It, the average speed and the trip times show only once the traffic has run a full 5 minutes.
- Average speed is over the last 5 minutes: every vehicle on the road, every second, with stopped vehicles counted as 0.
  The chart under it tracks that speed for the whole run, with the vehicles-per-hour setting drawn beside it.
- Each vehicle has a small triangle pointing where it'll go at the next intersection: yellow for left, white for straight,
  green for right, purple for a ramp, and none if it's leaving the map. They're left off vehicles too small to see.
  Untick "Show where each vehicle turns next" to hide them.
- The truck slider only affects vehicles that arrive after you move it.
- The road sliders (lanes, grid size, block length, medians) restart the traffic and remove barriers, left-turn lanes,
  stop signs and banned turns, and zero the dials.
- Raising the speed limit above 37 mph also raises top speeds, so vehicles can use it.

#### Highway with ramps

Pick **Highway with ramps** in the Roads menu at the top of the page. It's a straight highway, both ways, with an
off-ramp and an on-ramp at each interchange, and no traffic lights. Its own sliders set the traffic coming on at each
end and at each on-ramp, the share taking each off-ramp, the speed limits, and (restarting the traffic) lanes,
interchanges, the distance between them and the merge-lane length. Barriers work as on the grid.

- Cars aim for the speed limit and trucks for 90% of it, each driver a little faster or slower (the speed-variation
  setting). Nobody goes more than 20% over.
- A driver held up by a slower vehicle moves left to pass if that lane is moving faster. Afterwards all truck drivers
  and half of car drivers move back right once the way is clear. Half of drivers in the right lane move left to make
  room for traffic coming up an on-ramp.
- With 3 or more lanes, trucks keep out of the left lane, as many states require. With 2 lanes they may pass on the
  left. A barrier can still force a truck into the left lane.
- Drivers taking an off-ramp head for the right lane from about a mile before it, and stop passing.
- Traffic from an on-ramp speeds up on the ramp and in the merge lane, and moves over into a safe gap. The highway
  driver behind eases off to let it in. After its full length the merge lane narrows to nothing over 300 ft (as is usual in the US); drivers
  can use the first half of that, and if no gap comes they stop where it gets too narrow for a car until one does.
- Off-ramps leave from the right lane. Drivers slow down on the ramp itself, to the ramp speed limit.
- Vehicles come on at the map's edge only where there's a safe gap; the rest wait ("Waiting to get in").
- Shortcuts for now: the ramps begin and end in the open (no cross street or ramp lights), and there's no
  separate slowing lane before an off-ramp.

#### Roundabout

Pick **Roundabout** in the Roads menu. It's a roundabout, counterclockwise, with 3 to 6 two-way roads in and
out, evenly spaced. Its sliders set the traffic coming in on each road, the speed limit on the roads in, and (restarting
the traffic) how many roads, lanes on the roads in (1 to 3), lanes around the circle (1 or 2), the circle's size and
the roads' length. Each vehicle leaves by any other road, at random.

- Drivers ease off well before the circle, to about 10 mph at the yield line, and go only if the next car coming round
  will get there long enough after them. They let any car that will get there just before them go first.
- Drivers going round keep to what the bend allows: about 16 mph on a 140 ft circle.
- With no one else coming, a road in lets in about 1,100 cars an hour, close to what US traffic engineers expect.
  When the circle is busy it lets in 15 to 20% fewer than their figure.
- With two lanes round, it's marked as US two-lane roundabouts are: the right lane in joins the outside lane, which
  must leave at the next exit; the left lane in joins the inside lane, which can leave at any exit. Drivers pick their
  lane on the way in; a few can't get over in time and take the next exit instead. Lanes in beyond what the circle
  takes end before it, and the roads out have as many lanes as the circle. With no one else coming, two lanes in let
  in about 2,080 an hour (US engineers expect about 2,260).
- Cars come on at the map's edge only where there's a safe gap behind the one ahead.
- Shortcuts for now: no pedestrians, no U-turns, and drivers waiting to come in can tell which cars on
  the circle are about to leave (real drivers often can't). Barriers can't be placed on any of the roundabout's
  roads yet.

#### Circle (traffic waves)

Pick **Circle (traffic waves)** in the Roads menu: a plain loop, 1 to 4 lanes, with no way on or off. Pick how many cars
(they start evenly spaced, standing still) and watch jams start for no outside reason, as in the 2008 experiment where
22 drivers on a 230 m circle formed a stop-and-go wave on their own.

- Each driver's acceleration, braking, following distance, top speed, reaction time and eagerness to change lanes are
  set at random, up to "How different drivers are" above or below the usual (default 30%).
- Drivers react a moment late while moving, not just when pulling away from a stop, and their feet aren't steady on
  the pedals ("Unsteady feet on the pedals", default 1 mph per second).
- With more than one lane, a driver held up moves one lane to the left (inwards) to pass if that lane is
  moving faster; half of drivers move back out afterwards.
- What we found: drivers who react instantly never jam, however different they are. With the delay, 35 identical
  drivers on 2,000 ft circle smoothly at about 15 mph; with the default differences they form waves that bring
  cars to a stop. More cars make waves even with identical drivers.
- Shortcuts: cars only; the circle is drawn as four joined quarters; the speed limit is capped by what each lane's bend
  allows.

#### Your own design

Pick **Your own design** in the Roads menu to build roads from pieces, then press **Run traffic**. There's an example to
start from under "Load a saved design".

- Click a piece, then the map, to place it: an intersection, a roundabout, a bridge, a ramp pair (an off-ramp for one direction and an
  on-ramp for the other), a single off-ramp or on-ramp, or a map edge. Pieces line up to a 100 ft grid, a 10 ft one, or none: your choice.
- Drag from one colored dot to another to join them with a road. Let go on empty map to end the road at a new map edge.
  Roads curve to fit. Drag a piece to move it and its roads come along.
- Roads that cross get a bridge by themselves. Click the bridge, or either road, to say which is on top or to make it an
  intersection or a roundabout instead. An intersection goes right where they cross, at the angle they cross. A bridge
  needs roads that cross at 30 degrees or more, with some room before the next intersection.
- Click a piece or road to change it: lights or stop signs, lanes, speed limit, merge lane, which road is on top. R turns
  a ramp piece, Delete removes, Ctrl+Z undoes. Changing a road's lanes changes them all along it, past ramps and bridges.
- Two to six roads can meet at an intersection, at any angle of 30 degrees or more. Click it, then drag its white squares to swing its
  roads round, or press "Straighten its roads" to point each one at where it goes. The sharper the angle and the wider the roads, the
  bigger it gets; past a point the page says they won't fit. Roads that carry straight on into each other share a green light; one
  with nothing across from it gets a green of its own. With stop signs on one street only, "East-west" is the street nearest to that.
- To bend a road, click it, then pull it anywhere along its length. Drag a bend to move it; double-click one to take it out.
- A road can be one-way ("Traffic goes"), and "Turn it round" reverses it. Ramp pieces need a two-way highway through them.
- A roundabout has eight dots, so two to eight roads can join it, ramps included. Set how far across it is (120 to 400 ft) and
  one or two lanes round it. The page says if it's too small for its roads. "Make it a roundabout" swaps an intersection for one,
  roads and all, to compare the two. With two lanes, the outside one must leave at the next road, as in the US; where that road
  has only one lane, the two merge into it.
- Each map edge has the vehicles an hour coming in, and how popular it is as a place to go compared with the others.
- The page says what's missing or wrong, and where. It runs only once that's fixed.
- Designs are saved as files in the `designs` folder. Work you haven't saved is still there when you come back in the same browser.
- Two ramp pairs facing each other with a bridge between, and an intersection either side of the highway, make an interchange.
- Drivers take the way that looks fastest when they set off, going by speed limits, bends, turns, slow traffic, and the lines at
  lights and stop signs. Each one's guess is up to 20% off. They think again at every new road, and switch if another way looks
  at least 20 seconds quicker. (On the city grid they start out on the shortest way, and think again only on the way to a light.)
- Where left turns share the green (one lane, no left arrow), a driver waiting to turn left pulls out into the intersection, and
  finishes the turn when there's a gap or when the light changes and oncoming traffic stops. This holds for every layout.
- Drivers slow down for bends too tight for the speed limit, then speed up again.
- Shortcuts for now: a road keeps the same lanes from one
  intersection to the next; no road can pass over a roundabout; no medians, added left-turn lanes or banned left turns in a design; and an
  off-ramp has no separate slowing lane before it.

#### Bringing in a real map

On [openstreetmap.org](https://www.openstreetmap.org), find a small area (10 to 20 intersections is a good size), press **Export**, and save the
file. Then, in the design editor, press **Pick a map file** under "Bring in a real map". The roads come in as a design like any other, to change and save.

- What comes in: each road's shape, name, lanes, speed limit and one-way direction; roundabouts; traffic lights and stop signs; and which road
  is on top where two cross.
- Street names show beside the roads while the traffic runs. Where there's no room for a name it's left out until you zoom in.
- What the map leaves out is guessed from the type of road, and says "(a guess)" when you click it. An orange ? marks an intersection whose
  lights or stop signs are a guess. Changing a setting clears its mark.
- Maps have no traffic counts. Every "vehicles an hour" at a map edge is a guess, and light timing is the simulator's own.
- Left out: ramps and separate turning lanes, driveways and parking lots, dead ends under 300 ft, and loops back to the same intersection.
  Those that have a name, and private streets with a name, are drawn as thin lines with no traffic, to help you find your way. (Not with
  "Bigger roads only".)
  A highway comes in as two one-way roads.
- Changed to fit: a road keeps one number of lanes and one speed limit between intersections (whichever covers most of it); roads that meet at
  under 30 degrees are swung apart; and a road that leaves the map right after an intersection is lengthened, up to 500 ft.
  If something is in its way it's turned a little, and if there's still no room it's left out.
- A divided road comes in as one road, without the strip down the middle, so cars can turn left across it where the real strip may stop them.
  Intersections under 150 ft apart are made one, and those only a little farther apart are moved to leave room between them. So is one that's a little too close to a bridge.
- Anything that still can't run as it is is listed to fix in the editor.
- A design can have up to 200 pieces and 400 roads. For more than that, pick a smaller area or "Bigger roads only".

#### Kinds of road

Each road in a `roadnet.json` can have a `kind`: `highway`, `ramp` or `street` (the default). Drivers go by the kind of road
they're on, so one map can mix them: on a highway they pass slower vehicles, make room for merging traffic and pick their own
speed around the limit; on a street they line up in the lane for their next turn. On the live page a road can also have its
own `speedLimit`, in metres per second.

### Tweak the parameters

Open **`settings.json`** in Notepad (Windows) or TextEdit (Mac), change numbers, save, then run:

```bash
python -m traffic_sim demo --settings settings.json
```

| Section | Settings |
|---|---|
| `simulation` | `duration_minutes`, `time_step_seconds`, `random_seed` (change for a different random day) |
| `roads` | `grid_rows`, `grid_cols`, `block_length_feet`, `lanes_per_direction`, `speed_limit_mph`, `turn_speed_mph` |
| `signals` | `through_green_seconds`, `left_turn_green_seconds`, `yellow_seconds` |
| `traffic` | `vehicles_per_hour_per_entry`, `truck_percent`, `driver_speed_variation_percent` |
| `cars`, `trucks` | `length_feet`, `top_speed_mph`, `acceleration_mph_per_sec`, `braking_mph_per_sec`, `max_braking_mph_per_sec`, `gap_when_stopped_feet`, `following_time_seconds` |

Lost the file or made a mess? `python -m traffic_sim settings` writes a fresh copy with the defaults.
A misspelled setting name stops the run with a message listing the valid names.

**Quick flags** override the settings file for one run:

```bash
python -m traffic_sim demo --trucks 40 --demand 450 --green 45
```

`--minutes`, `--seed`, `--rows`, `--cols`, `--lanes`, `--speed-limit` (mph), `--demand` (vehicles/hour per entry road),
`--trucks` (percent), `--green`, `--left-green`, `--yellow` (seconds), `--save-scenario DIR` (also save CityFlow-format JSON).

Tip: a 3×3 grid has 12 entry roads, so `--demand 300` means 3,600 vehicles/hour in total. Above roughly 400 per entry (200 with one lane) the
grid saturates and queues spill back between intersections, as they would in a real city.

Run any CityFlow scenario:

```bash
python -m traffic_sim run examples/cityflow/config.json --minutes 15
```

## How it works

| Piece | Approach |
|---|---|
| Car-following | Intelligent Driver Model (IDM) using CityFlow's vehicle parameters (`usualPosAcc`, `usualNegAcc`, `minGap`, `headwayTime`, `maxSpeed`), except that drivers move off as soon as the one ahead does |
| Reaction time | When a light turns green, a car driver takes about 1 second to react and a truck driver 1.5 (each driver's is half to one and a half times that), and 1 start in 10 is by a distracted driver who takes 1-4 seconds longer. Up to a second to start braking for a yellow (both off for CityFlow files unless they set `reactionTimes`) |
| Cars vs trucks | Trucks: 12 m long, slower acceleration (0.8 vs 2.0 m/s²), gentler braking, 15 m/s top speed, larger gaps and headway. Set `"type": "truck"` on a flow's vehicle, or any vehicle ≥ 8 m long counts as a truck. |
| Signals | Left lane has its own arrow; straight and right share a light. One-lane roads have a single light and no arrow. CityFlow `lightphases` (fixed time), or external control via `set_tl_phase` with `rlTrafficLight: true` |
| Intersections | Stop on red unless too close to stop safely (dilemma zone); turn right on red after stopping, when clear, and left on a red arrow after stopping, when the main light is green and nobody's coming the other way, going straight or right (both off for CityFlow files unless they set `rightOnRed`); don't start a left turn without time to finish before the cross street's green; don't enter a blocked intersection; left turns end in the left lane, and yield to oncoming traffic where there's no arrow; yield at merges; slow down for turns |
| Lanes | The left lane is left-turn only for the last 50 ft before a light, and free for any direction before that. The rightmost lane goes straight or right; lanes between go straight. If a lane is closed at the light, the same rule applies to the lanes still open |
| Lane changes | Never inside an intersection: vehicles going straight keep their lane across it. Past it, they move over when there's a safe gap, and traffic beside them eases off to let them in. Never within 100 ft of an intersection either, except to get round a barrier: one that isn't in the lane for its turn by then takes another turn and re-routes. So does one that has held up the road for 45 seconds waiting beside a full left-turn lane, or blocked a green light for 8 |
| Routing | Routes are filled in with shortest paths between the listed roads (as CityFlow does), picking at random when several are equally short. At the start of each block, and every 10 seconds in a long line, a driver goes another way to the same place if the lines at the lights make that at least 20 seconds quicker (off for CityFlow files unless they set `reroute`); vehicles join the shortest line, measured in distance, among the lanes that suit their turn, and move over if another gets shorter as they roll up |
| Time step | `interval` seconds (default 1.0) |

Not modelled (yet): overtaking, pedestrians.

## Python API

```python
from traffic_sim import Engine

eng = Engine("examples/cityflow/config.json")       # or Engine(roadnet=dict, flows=list)
for _ in range(3600):
    eng.next_step()
print(eng.get_average_travel_time(), eng.get_stats())
eng.save_replay_html("output/replay.html")
```

CityFlow-compatible methods: `next_step`, `get_current_time`, `get_vehicle_count`, `get_vehicles`,
`get_lane_vehicles`, `get_lane_vehicle_count`, `get_lane_waiting_vehicle_count`,
`get_vehicle_speed`, `get_vehicle_info`, `get_average_travel_time`, `set_tl_phase`,
`set_vehicle_speed`, `reset`. Extras: `get_stats` (with a car/truck breakdown) and `save_replay_html`.

## Layout

```
traffic_sim/
  engine.py     simulation core + API
  roadnet.py    road network model (CityFlow roadnet format)
  geometry.py   lane geometry and curves
  generator.py  grid network + random car/truck demand
  settings.py   settings file (US units) -> simulator units
  viewer.py     self-contained HTML replay
  live.py       live page with sliders
  __main__.py   command line
examples/cityflow/   CityFlow's own example scenario (runs unchanged)
examples/grid3x3/    generated 3×3 grid scenario in CityFlow format
settings.json        editable parameters (defaults)
tests/               python -m unittest discover tests
```
