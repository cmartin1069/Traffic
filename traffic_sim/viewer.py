"""Self-contained HTML replay viewer (no dependencies, open in any browser)."""
import json

CANVAS = r"""const cv=document.getElementById('c'),ctx=cv.getContext('2d');
let D,W=0,H=0,scale=1,cx=0,cy=0,drag=null;
const streets=()=>!D.layout||D.layout===4;  // a grid, or a design: are there intersections to draw?
function resize(){const r=devicePixelRatio||1;W=cv.clientWidth;H=cv.clientHeight;cv.width=W*r;cv.height=H*r;ctx.setTransform(r,0,0,r,0,0);}
resize();addEventListener('resize',resize);
function setNet(d){  // show a road network, zoomed to fit
  D=d;let x0=1e9,y0=1e9,x1=-1e9,y1=-1e9;
  for(const l of D.lanes)for(let i=1;i<l.length;i+=2){x0=Math.min(x0,l[i]);x1=Math.max(x1,l[i]);y0=Math.min(y0,l[i+1]);y1=Math.max(y1,l[i+1]);}
  scale=Math.min(W/(x1-x0+40),H/(y1-y0+40));cx=(x0+x1)/2;cy=(y0+y1)/2;
}
const X=x=>(x-cx)*scale+W/2,Y=y=>H/2-(y-cy)*scale;
cv.onmousedown=e=>{drag=[e.clientX,e.clientY];cv.style.cursor='grabbing'};
onmouseup=()=>{drag=null;cv.style.cursor='grab'};
onmousemove=e=>{if(!drag)return;cx-=(e.clientX-drag[0])/scale;cy+=(e.clientY-drag[1])/scale;drag=[e.clientX,e.clientY]};
cv.onwheel=e=>{e.preventDefault();const wx=(e.offsetX-W/2)/scale+cx,wy=cy-(e.offsetY-H/2)/scale;
  scale*=Math.exp(-e.deltaY*0.0015);cx=wx-(e.offsetX-W/2)/scale;cy=wy+(e.offsetY-H/2)/scale};
function path(a,o){ctx.beginPath();ctx.moveTo(X(a[o]),Y(a[o+1]));for(let i=o+2;i<a.length;i+=2)ctx.lineTo(X(a[i]),Y(a[i+1]));}
function stretch(l,a,b){  // draw the part of lane l from a to b metres along it
  ctx.lineWidth=Math.max(4,l[0]*scale*0.7);ctx.beginPath();
  for(let i=1,d=0;i+3<l.length;i+=2){const x=l[i],y=l[i+1],u=l[i+2]-x,w=l[i+3]-y,n=Math.hypot(u,w)||1,s=Math.max(0,a-d),e=Math.min(n,b-d);
    if(e>s){ctx.moveTo(X(x+u*s/n),Y(y+w*s/n));ctx.lineTo(X(x+u*e/n),Y(y+w*e/n))}d+=n}
  ctx.stroke()}
const idx=fr=>{const m=new Map(),v=fr[3];for(let i=0;i<v.length;i+=6)m.set(v[i],i);return m};
let cacheB=null,cacheM=null,placesOf=null,places=null;
function lanePlaces(){  // for each lane at a light: its place from the left, and metres from its middle to the road's left edge
  if(placesOf!==D.signals){placesOf=D.signals;
    const right=(s,h)=>s[1]*Math.sin(h[3])-s[2]*Math.cos(h[3]);
    places=D.signals.map(s=>{const left=D.signals.filter(o=>o[0]===s[0]&&Math.cos(o[3]-s[3])>.9&&right(o,s)<right(s,s)-.1);
      return [left.length,right(s,s)-Math.min(...[...left,s].map(o=>right(o,s)))+s[4]/2]})}
  return places}
let showTurns=false;  // mark each vehicle with where it's going at the next intersection?
const TURN=['','#ffe14d','#fff','#3dd68c','#c084fc','#c084fc'];  // left, straight, right, off-ramp, on-ramp
const AIM=[0,-1,0,1,.5,-.5];  // which way each points, in quarter turns to the right
function turnMark(turn,r){  // a triangle on the vehicle, pointing that way
  ctx.rotate(AIM[turn]*Math.PI/2);ctx.beginPath();ctx.moveTo(r,0);ctx.lineTo(-r*.8,-r);ctx.lineTo(-r*.8,r);ctx.closePath();
  ctx.strokeStyle='#14171c';ctx.lineWidth=Math.max(1,r*.3);ctx.stroke();ctx.fillStyle=TURN[turn];ctx.fill()}
const fmt=s=>{s=Math.round(s);return Math.floor(s/60)+':'+String(s%60).padStart(2,'0')};
function drawFrame(A,B,a){  // A, B: consecutive frames; a: how far between them (0-1)
  ctx.fillStyle='#14171c';ctx.fillRect(0,0,W,H);
  ctx.lineCap='butt';ctx.lineJoin='round';
  if(window.backdrop)backdrop();  // (the live page's)
  ctx.fillStyle='#2a2f37';
  if(streets())D.intersections.forEach((p,n)=>{const c=D.corners&&D.corners[n];
    if(c){ctx.beginPath();for(const [x,y] of c)ctx.lineTo(X(x),Y(y));ctx.fill();return}
    const s=p[2]*scale;ctx.fillRect(X(p[0])-s,Y(p[1])-s,2*s,2*s)});
  for(const [x,y,l,axis,w] of D.openings||[]){const a=(axis?w:l)*scale,b=(axis?l:w)*scale;ctx.fillRect(X(x)-a,Y(y)-b,2*a,2*b)}  // gaps in a median
  for(const l of D.lanes){ctx.strokeStyle='#2a2f37';ctx.lineWidth=l[0]*scale;path(l,1);ctx.stroke()}
  for(const t of D.tapers||[]){ctx.beginPath();ctx.moveTo(X(t[0]),Y(t[1]));ctx.lineTo(X(t[2]),Y(t[3]));ctx.lineTo(X(t[4]),Y(t[5]));ctx.fill()}  // merge lanes narrowing off
  if(D.layout)for(const l of D.links){ctx.lineWidth=4*scale;path(l,0);ctx.stroke()}  // no intersection boxes: pave the joins
  if(scale>0.6){ctx.strokeStyle='#454c57';ctx.lineWidth=1;ctx.setLineDash([6,8]);
    for(const l of D.lanes){ctx.lineWidth=Math.max(0.5,0.12*scale);path(l,1);ctx.stroke()}ctx.setLineDash([])}
  ctx.strokeStyle='rgba(255,255,255,.05)';ctx.lineWidth=1;for(const l of D.links){path(l,0);ctx.stroke()}
  for(const [w,c] of [[Math.max(2,scale),'#9aa3b2'],[0,'#343a44']])for(const [pts,half] of D.bridges||[]){  // railings, then the road on top
    ctx.strokeStyle=c;ctx.lineWidth=2*half*scale+w;ctx.beginPath();pts.forEach(([x,y],i)=>i?ctx.lineTo(X(x),Y(y)):ctx.moveTo(X(x),Y(y)));ctx.stroke()}
  const below=(x,y,h)=>(D.bridges||[]).some(([pts,half])=>{for(let i=1;i<pts.length;i++){const [u,v]=pts[i-1],dx=pts[i][0]-u,dy=pts[i][1]-v,n=Math.hypot(dx,dy)||1,
    s=((x-u)*dx+(y-v)*dy)/n;if(s>=-1&&s<=n+1&&Math.abs((x-u)*dy-(y-v)*dx)/n<half&&Math.abs(Math.sin(h)*dx-Math.cos(h)*dy)/n>.35)return true}return false});
  for(const [n,start,from,to] of D.barriers||[]){  // closed stretches of lane (live page); start is null for a whole block
    ctx.strokeStyle='#ff5fd2';ctx.setLineDash(start===null?[7,5]:[]);stretch(D.lanes[n],from,to)}
  ctx.setLineDash([]);
  for(const s of D.signals){const ph=A[2][s[0]],ok=s[5].some(r=>D.phases[s[0]][ph].includes(r));
    const w=s[4]*scale/2,ang=-s[3],px=X(s[1]),py=Y(s[2]);
    ctx.strokeStyle=ok?'#30a46c':'#e5484d';ctx.lineWidth=Math.max(2,0.8*scale);ctx.beginPath();
    ctx.moveTo(px-Math.sin(ang)*w,py+Math.cos(ang)*w);ctx.lineTo(px+Math.sin(ang)*w,py-Math.cos(ang)*w);ctx.stroke()}
  if(cacheB!==B){cacheM=idx(B);cacheB=B}
  const va=A[3],vb=B[3];
  for(let k=0;k<va.length;k+=6){
    let x=va[k+1],y=va[k+2],h=va[k+3];const j=cacheM.get(va[k]);let moving=true;
    if(j!==undefined){const dx=vb[j+1]-x,dy=vb[j+2]-y;moving=Math.hypot(dx,dy)>0.1*D.interval;
      x+=dx*a;y+=dy*a;let dh=vb[j+3]-h;dh=Math.atan2(Math.sin(dh),Math.cos(dh));h+=dh*a}
    if(D.bridges&&below(x,y,h))continue;  // out of sight under a bridge
    const L=va[k+4]*scale,truck=va[k+5]&1,turn=va[k+5]>>1,Wd=(truck?2.5:1.9)*scale;
    ctx.save();ctx.translate(X(x),Y(y));ctx.rotate(-h);
    ctx.fillStyle=truck?'#ffa53a':'#4ea1ff';ctx.fillRect(-L/2,-Wd/2,L,Wd);
    if(!moving){ctx.fillStyle='#e5484d';ctx.fillRect(L/2-Math.max(1.5,L*0.15),-Wd/2,Math.max(1.5,L*0.15),Wd)}
    if(showTurns&&TURN[turn]&&L>=3)turnMark(turn,Math.max(3,scale));
    ctx.restore()}
  ctx.lineJoin='round';ctx.strokeStyle='#14171c';ctx.lineWidth=3;
  // on each lane, vehicles in line and the green lights it takes to clear them:
  // just past its stop line or, zoomed out, spread apart just before it
  const far=scale<3.5;
  ctx.textAlign='center';ctx.textBaseline='middle';
  lanePlaces().forEach(([k,off],n)=>{const s=D.signals[n],c=Math.cos(s[3]),i=Math.sin(s[3]);
    const over=far?(k+.5)*(Math.abs(i)>.7?20:14)-off*scale:0;
    const put=(t,color,size,along)=>{const x=X(s[1])+c*along+i*over,y=Y(s[2])-i*along+c*over;
      ctx.font=`600 ${size}px system-ui,sans-serif`;ctx.fillStyle=color;ctx.strokeText(t,x,y);ctx.fillText(t,x,y)};
    const cars=A[6][n],greens=A[7][n];
    put(cars,cars?'#fff':'#757c88',far?11:Math.min(16,3.2*scale),far?-9:4*scale);
    if(greens)put(greens.toFixed(1),greens>1?'#ff6369':'#6fb7ff',far?11:Math.min(13,2.6*scale),far?-26:4*scale+18)});
  ctx.textBaseline='alphabetic';ctx.textAlign='left';
  const [yellow,red]=D.colors||[10,25];
  if(streets())D.intersections.forEach((p,n)=>{  // vehicles per minute and vehicles stopped, off the corner of each intersection
    const x=X(p[0]+p[2])+(far?42:4),y=Y(p[1]+p[2])-5,stopped=A[5][n],color=stopped>=red?'#ff6369':stopped>=yellow?'#ffd60a':'#3dd68c';
    for(const [num,unit,c,up] of [[A[4][n],' veh/min','#e4e6ea',17],[stopped,' stopped',color,0]]){
      let at=x;
      for(const [t,font,fill] of [[num,'600 15px system-ui,sans-serif',c],[unit,'11px system-ui,sans-serif',c==='#e4e6ea'?'#a3a9b4':c]]){
        ctx.font=font;ctx.fillStyle=fill;ctx.strokeText(t,at,y-up);ctx.fillText(t,at,y-up);at+=ctx.measureText(t).width}}})
}
"""

TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Traffic Simulation Replay</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{margin:0;background:#14171c;color:#e4e6ea;font:13px/1.45 system-ui,-apple-system,sans-serif;overflow:hidden}
canvas{display:block;width:100vw;height:100vh;cursor:grab}
#ui{position:absolute;top:12px;left:12px;background:rgba(22,25,31,.92);border:1px solid #2b3039;padding:12px 14px;border-radius:10px;width:250px}
h1{font-size:14px;margin:0 0 8px}
.row{display:flex;align-items:center;gap:8px;margin:6px 0}
button,select{background:#262b34;color:#e4e6ea;border:1px solid #3a404b;border-radius:6px;padding:4px 10px;font:inherit;cursor:pointer}
input[type=range]{width:100%}
table{width:100%;border-collapse:collapse;margin-top:6px}td{padding:1px 0}td:last-child{text-align:right;font-variant-numeric:tabular-nums}
.sw{display:inline-block;width:12px;height:8px;border-radius:2px;margin-right:5px;vertical-align:middle}
.muted{color:#8b919c;font-size:12px}
</style></head><body>
<canvas id="c"></canvas>
<div id="ui">
  <h1>Traffic replay</h1>
  <div class="row"><button id="play">Pause</button>
    <label>Speed <select id="spd"><option>1</option><option>2</option><option selected>5</option><option>10</option><option>30</option></select>x</label></div>
  <input id="seek" type="range" min="0" step="0.01" value="0">
  <table id="stats"></table>
  <div class="row muted"><span><span class="sw" style="background:#4ea1ff"></span>Car</span>
    <span><span class="sw" style="background:#ffa53a"></span>Truck</span>
    <span><span class="sw" style="background:#e5484d"></span>Stopped</span></div>
  <div class="muted">Drag to pan, scroll to zoom<br>Veh/min: averaged over the last 5 minutes<br>Stopped: averaged over the last minute<br>Small numbers: in line on each lane, and the green lights it takes to clear them (red: more than one)</div>
</div>
<script>
__CANVAS__
setNet(__DATA__);
const F=D.frames,N=F.length;
const seek=document.getElementById('seek');seek.max=N-1;
let f=0,playing=true,last=performance.now();
const playBtn=document.getElementById('play'),spd=document.getElementById('spd');
playBtn.onclick=()=>{if(f>=N-1)f=0;playing=!playing;playBtn.textContent=playing?'Pause':'Play'};
seek.oninput=()=>{f=+seek.value||0};
function draw(){
  if(!(f>=0))f=0;const i=Math.min(Math.floor(f),N-1),A=F[i];
  drawFrame(A,F[Math.min(i+1,N-1)],f-i);
  const st=A[1];
  document.getElementById('stats').innerHTML=
    `<tr><td>Sim time</td><td>${fmt(A[0])} / ${fmt(F[N-1][0])}</td></tr>
     <tr><td>Vehicles on road</td><td>${st[0]}</td></tr>
     <tr><td>Stopped / queued</td><td>${st[1]}</td></tr>
     <tr><td>Completed trips</td><td>${st[2]}</td></tr>
     <tr><td>Average speed</td><td>${(st[3]*2.237).toFixed(1)} mph</td></tr>
     <tr><td>Average trip time</td><td>${fmt(st[4])}</td></tr>`;
}
function loop(now){
  if(playing){f+=(now-last)/1000*(+spd.value)/D.interval;if(f>=N-1){f=N-1;playing=false;playBtn.textContent='Play'}seek.value=f}
  last=now;draw();requestAnimationFrame(loop)}
requestAnimationFrame(loop);
</script></body></html>
"""


def write_html(data, path):
    with open(path, "w") as f:
        f.write(TEMPLATE.replace("__CANVAS__", CANVAS).replace("__DATA__", json.dumps(data, separators=(",", ":"))))
