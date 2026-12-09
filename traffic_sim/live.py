"""Live mode: a web page of sliders that change the traffic while it runs.

The page drives the clock: it asks for the next few seconds of traffic and sends the slider
positions along, so closing or pausing the page pauses the simulation.
"""
import copy
import json
import random
import threading
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import settings as S
from .engine import Engine, Vehicle
from .generator import grid
from .viewer import CANVAS

RECENT = 300.0  # s; trip-time averages cover the last 5 minutes so they react to the sliders

# settings section, key, label, min, max, step, unit, group
SLIDERS = [
    ("traffic", "vehicles_per_hour_per_entry", "Vehicles per hour, per entry road", 0, 800, 10, "", "Traffic"),
    ("traffic", "truck_percent", "Trucks (new arrivals)", 0, 100, 1, "%", "Traffic"),
    ("signals", "through_green_seconds", "Green light", 10, 90, 1, " sec", "Traffic lights"),
    ("signals", "left_turn_green_seconds", "Left-turn arrow", 5, 40, 1, " sec", "Traffic lights"),
    ("roads", "speed_limit_mph", "Speed limit", 20, 60, 1, " mph", "Driving"),
    ("cars", "following_time_seconds", "Car following gap", 0.8, 3, 0.1, " sec", "Driving"),
    ("trucks", "following_time_seconds", "Truck following gap", 1, 4, 0.1, " sec", "Driving"),
    ("roads", "lanes_per_direction", "Lanes each way", 1, 4, 1, "", "Roads (restarts the traffic)"),
    ("roads", "grid_rows", "Grid size", 1, 5, 1, "", "Roads (restarts the traffic)"),
    ("roads", "block_length_feet", "Block length", 500, 2000, 50, " ft", "Roads (restarts the traffic)"),
]


def with_sliders(cfg, values):
    """Copy of cfg with slider positions {"section.key": number} applied, held to each slider's range."""
    cfg = copy.deepcopy(cfg)
    for sec, key, _, lo, hi, step, _, _ in SLIDERS:
        val = values.get(f"{sec}.{key}")
        if val is not None:
            val = min(hi, max(lo, float(val)))
            cfg[sec][key] = int(val) if step >= 1 else val
            if key == "grid_rows":
                cfg[sec]["grid_cols"] = cfg[sec][key]
    return cfg


class LiveEngine(Engine):
    """Engine whose traffic arrives as it runs and whose settings can change mid-run."""

    def __init__(self, cfg):
        sim, rd, sg = cfg["simulation"], cfg["roads"], cfg["signals"]
        net = grid(rd["grid_rows"], rd["grid_cols"], rd["block_length_feet"] * S.FT, rd["lanes_per_direction"],
                   rd["speed_limit_mph"] * S.MPH, sg["through_green_seconds"], sg["left_turn_green_seconds"],
                   sg["yellow_seconds"])
        super().__init__(roadnet=net, interval=sim["time_step_seconds"], seed=sim["random_seed"],
                         turn_speed=rd["turn_speed_mph"] * S.MPH, record=False)
        self.arrivals = random.Random(self.seed)
        self.entries = [r for r in self.net.roads.values() if r.start.virtual]
        self.exits = [r for r in self.net.roads.values() if r.end.virtual]
        self.trips = deque()  # (finish time, type, seconds) for recently finished vehicles
        self.tune(cfg)

    def tune(self, cfg):
        """Apply settings to the running traffic (everything except the road layout)."""
        self.cfg = cfg
        limit, turn = cfg["roads"]["speed_limit_mph"] * S.MPH, cfg["roads"]["turn_speed_mph"] * S.MPH
        for lane in self.net.lanes:
            lane.max_speed = limit
        for ll in self.net.links:
            ll.max_speed = limit if ll.road_link.type == "go_straight" else min(limit, turn)
        sg = cfg["signals"]
        cycle = [sg["through_green_seconds"], sg["yellow_seconds"], sg["left_turn_green_seconds"], sg["yellow_seconds"]] * 2
        for inter in self._controlled():  # same phase order as generator.grid
            inter.phases = [(t, links) for t, (_, links) in zip(cycle, inter.phases)]
        # raising the limit past its default raises top speeds too, or vehicles couldn't use it
        boost = max(1.0, cfg["roads"]["speed_limit_mph"] / S.DEFAULTS["roads"]["speed_limit_mph"])
        self.params = {}
        for kind in ("car", "truck"):
            p = S.vehicle_params(cfg[kind + "s"], kind)
            self.params[kind] = {**p, "maxSpeed": p["maxSpeed"] * boost}
        for v in [*self.vehicles.values(), *(v for q in self.pending.values() for v in q)]:
            self._adjust(v)

    def _adjust(self, v):
        p = self.params[v.type]
        v.p["headwayTime"] = p["headwayTime"]
        v.p["maxSpeed"] = p["maxSpeed"] * v.pace

    def next_step(self):
        tr = self.cfg["traffic"]
        rate, spread = tr["vehicles_per_hour_per_entry"] / 3600, tr["driver_speed_variation_percent"] / 100
        rng = self.arrivals
        for entry in self.entries if rate > 0 else ():
            t = rng.expovariate(rate)
            while t < self.interval:
                kind = "truck" if rng.random() * 100 < tr["truck_percent"] else "car"
                exit_ = rng.choice([x for x in self.exits if x.end is not entry.start])
                v = Vehicle(f"live_{self._num}", self._num, self.params[kind], self._resolve([entry.id, exit_.id]), self.time)
                v.pace = rng.uniform(1 - spread, 1 + spread)
                self._adjust(v)
                self._num += 1
                self.pending[entry.id].append(v)
                t += rng.expovariate(rate)
        super().next_step()

    def _finish(self, v):
        super()._finish(v)
        self.trips.append((self.time, v.type, self.time + self.interval - v.created))

    def frame(self):
        while self.trips and self.trips[0][0] < self.time - RECENT:
            self.trips.popleft()
        avg = []
        for kind in ("car", "truck"):
            secs = [s for _, k, s in self.trips if k == kind]
            avg.append(round(sum(secs) / len(secs)) if secs else None)
        queued = sum(len(q) for q in self.pending.values())
        return super().frame() + [[queued, *avg]]


class Simulation:
    """The one running simulation behind the page."""

    def __init__(self, cfg):
        self.base, self.eng, self.sid = cfg, None, 0
        self.lock = threading.Lock()

    def start(self, req):
        with self.lock:
            self.eng = LiveEngine(with_sliders(self.base, req.get("values", {})))
            self.sid += 1
            frames = [self.eng.frame()]
            self.eng.next_step()
            return {"sid": self.sid, "net": self.eng.replay_data(), "frames": frames + [self.eng.frame()]}

    def step(self, req):
        with self.lock:
            if req.get("sid") != self.sid:
                return {"stale": True}
            cfg = with_sliders(self.base, req.get("values", {}))
            if cfg != self.eng.cfg:
                self.eng.tune(cfg)
            frames = []
            for _ in range(min(60, max(1, int(req.get("n", 1))))):
                self.eng.next_step()
                frames.append(self.eng.frame())
            return {"frames": frames}


def make_server(cfg, port):
    sim = Simulation(cfg)
    sliders = [{"id": f"{sec}.{key}", "label": label, "min": lo, "max": hi, "step": step, "unit": unit,
                "group": group, "value": cfg[sec][key]} for sec, key, label, lo, hi, step, unit, group in SLIDERS]
    page = PAGE.replace("__CANVAS__", CANVAS).replace("__SLIDERS__", json.dumps(sliders)).encode()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def reply(self, body, code=200, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if code >= 400:
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            """Only answer pages served from here, not other websites open in the same browser."""
            ok = self.headers.get("Host") in (f"localhost:{self.server.server_port}", f"127.0.0.1:{self.server.server_port}")
            if not ok:
                self.reply(b"{}", 403)
            return ok

        def do_GET(self):
            if self.local():
                self.reply(page, ctype="text/html") if self.path == "/" else self.reply(b"{}", 404)

        def do_POST(self):
            if not self.local():
                return
            action = {"/start": sim.start, "/step": sim.step}.get(self.path)
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not action or size > 10_000 or self.headers.get("Content-Type") != "application/json":
                    return self.reply(b"{}", 400)
                req = json.loads(self.rfile.read(size))
                values = req.get("values", {})
                values = {k: float(v) for k, v in values.items()}
                req = {"sid": req.get("sid"), "n": int(req.get("n", 1)), "values": values}
            except (ValueError, TypeError, AttributeError, OverflowError):
                return self.reply(b"{}", 400)
            self.reply(json.dumps(action(req), separators=(",", ":")).encode())

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False  # on Windows, reuse would let two copies share one port
        daemon_threads = True

        def handle_error(self, request, client_address):
            import sys
            if not isinstance(sys.exc_info()[1], ConnectionError):  # browser closed the page: fine
                super().handle_error(request, client_address)

    return Server(("127.0.0.1", port), Handler)


def serve(cfg, port=8765, browser=True):
    try:
        server = make_server(cfg, port)
    except OSError:
        server = make_server(cfg, 0)  # port taken: use any free one
    url = f"http://localhost:{server.server_port}/"
    print(f"Live traffic is running at {url}\nKeep this window open. To stop, press Ctrl+C or close it.", flush=True)
    if browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Live Traffic</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;background:#14171c;color:#e4e6ea;font:13px/1.45 system-ui,-apple-system,sans-serif;overflow:hidden}
#ui{position:absolute;inset:0 auto 0 0;width:290px;overflow-y:auto;background:#1a1e25;border-right:1px solid #2b3039;padding:14px 16px}
canvas{position:absolute;left:290px;top:0;width:calc(100vw - 290px);height:100vh;cursor:grab}
@media(max-width:640px){#ui{inset:45vh 0 0 0;width:auto;border-right:0;border-top:1px solid #2b3039}canvas{left:0;width:100vw;height:45vh}}
h1{font-size:15px;margin:0 0 10px}h2{font-size:12px;font-weight:600;color:#8b919c;margin:16px 0 4px}
.row{display:flex;align-items:center;gap:8px;margin:6px 0;flex-wrap:wrap}
button,select{background:#262b34;color:#e4e6ea;border:1px solid #3a404b;border-radius:6px;padding:4px 10px;font:inherit;cursor:pointer}
.s{display:block;margin:7px 0}.s span{display:flex;justify-content:space-between;gap:8px}
output{font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
input[type=range]{width:100%;margin:3px 0 0;accent-color:#4ea1ff}
table{width:100%;border-collapse:collapse;margin-top:8px}td{padding:1px 0}td:last-child{text-align:right;font-variant-numeric:tabular-nums}
.sw{display:inline-block;width:12px;height:8px;border-radius:2px;margin-right:5px;vertical-align:middle}
.muted{color:#8b919c;font-size:12px}
#msg{background:#4a2226;border:1px solid #e5484d;border-radius:6px;padding:8px 10px;margin:8px 0}
</style></head><body>
<canvas id="c"></canvas>
<div id="ui">
  <h1>Live traffic</h1>
  <div id="msg" role="alert" hidden></div>
  <div class="row"><button id="play">Pause</button>
    <label>Speed <select id="spd"><option>1</option><option>2</option><option>5</option><option selected>10</option><option>30</option></select>x</label>
    <button id="again">Restart</button></div>
  <table id="stats"></table>
  <div class="row muted"><span><span class="sw" style="background:#4ea1ff"></span>Car</span>
    <span><span class="sw" style="background:#ffa53a"></span>Truck</span>
    <span><span class="sw" style="background:#e5484d"></span>Stopped</span></div>
  <div id="sliders"></div>
  <div class="row"><button id="reset">Reset sliders</button></div>
  <div class="muted">Drag the map to pan, scroll to zoom</div>
</div>
<script>
__CANVAS__
const SL=__SLIDERS__,$=id=>document.getElementById(id);
let values={},sid=null,q=[],f=0,busy=false,playing=true,last=performance.now();
const restarts=s=>s.group.startsWith('Roads');
const text=(s,v)=>s.id==='roads.grid_rows'?`${v} × ${v}`:v+s.unit;
function say(t){$('msg').textContent=t;$('msg').hidden=!t}
async function post(path,body){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!r.ok)throw Error(r.status);return r.json()}
const lost=()=>say('Lost contact with the simulator. Start it again, then refresh this page.');
let startNo=0;
async function start(){
  const me=++startNo;sid=null;
  try{const r=await post('/start',{values});if(me!==startNo)return;
    setNet(r.net);q=r.frames;f=0;sid=r.sid;say('')}catch(e){lost()}}
const ahead=()=>Math.ceil(spd.value*0.1/D.interval);  // keep little in hand so slider moves show quickly
async function more(){
  if(busy||sid===null)return;busy=true;const mine=sid;
  try{const r=await post('/step',{sid:mine,n:ahead(),values});
    if(mine===sid){if(r.stale){sid=null;say('Live traffic was opened in another window. Press Restart to use this one.')}else q.push(...r.frames)}}
  catch(e){if(mine===sid){sid=null;lost()}}finally{busy=false}}
let group='';
for(const s of SL){
  if(s.group!==group){group=s.group;const h=document.createElement('h2');h.textContent=group;$('sliders').append(h)}
  const l=document.createElement('label');l.className='s';
  l.innerHTML='<span><span></span><output></output></span><input type="range">';
  l.querySelector('span span').textContent=s.label;
  const i=s.input=l.querySelector('input'),o=s.out=l.querySelector('output');
  i.min=s.min;i.max=s.max;i.step=s.step;i.value=s.value;o.textContent=text(s,s.value);
  i.oninput=()=>{o.textContent=text(s,+i.value);values[s.id]=+i.value};
  if(restarts(s))i.onchange=start;
  $('sliders').append(l)}
$('reset').onclick=()=>{const re=SL.some(s=>restarts(s)&&s.id in values);values={};
  for(const s of SL){s.input.value=s.value;s.out.textContent=text(s,s.value)}if(re)start()};
$('again').onclick=start;
const spd=$('spd');
$('play').onclick=()=>{playing=!playing;$('play').textContent=playing?'Pause':'Play'};
const trip=s=>s===null?'-':fmt(s);
function loop(now){
  const dt=Math.min((now-last)/1000,0.25);last=now;
  if(q.length>1){
    if(playing){f+=dt*spd.value/D.interval;
      while(f>=1&&q.length>2){q.shift();f-=1}
      f=Math.min(f,1);
      if(q.length<ahead()+2)more()}
    const A=q[0],st=A[1],x=A[4];
    drawFrame(A,q[1],f);
    $('stats').innerHTML=
      `<tr><td>Time</td><td>${fmt(A[0])}</td></tr>
       <tr><td>Vehicles on the road</td><td>${st[0]}</td></tr>
       <tr><td>Stopped</td><td>${st[1]-x[0]}</td></tr>
       <tr><td>Waiting to get in</td><td>${x[0]}</td></tr>
       <tr><td>Average speed</td><td>${(st[3]*2.237).toFixed(1)} mph</td></tr>
       <tr><td>Finished trips</td><td>${st[2]}</td></tr>
       <tr><td>Car trip, last 5 min</td><td>${trip(x[1])}</td></tr>
       <tr><td>Truck trip, last 5 min</td><td>${trip(x[2])}</td></tr>`}
  requestAnimationFrame(loop)}
addEventListener('resize',()=>{if(D)setNet(D)});  // refit the map
start();requestAnimationFrame(loop);
</script></body></html>
"""
