"""The road design editor: its part of the live page (see live.PAGE). The shapes here match design.py's, which has the last word."""

PANEL = r"""<div id="edui" hidden>
  <div class="row"><button id="edrun" class="main">Run traffic</button><button id="edundo">Undo</button><button id="ednew">New</button></div>
  <h2>Add a piece</h2>
  <div id="edtools"></div>
  <div class="row"><label>Line pieces up <select id="edsnap"><option value="100">every 100 ft</option><option value="10">every 10 ft</option><option value="1">anywhere</option></select></label></div>
  <div class="muted" id="edhint"></div>
  <div id="edprops"></div>
  <h2 id="edstate"></h2>
  <div id="edproblems"></div>
  <h2>Save and load</h2>
  <div class="row"><input id="edname" type="text" maxlength="60" placeholder="Name this design" aria-label="Design name"><button id="edsave">Save</button></div>
  <div class="row"><select id="edload" aria-label="Load a saved design"></select></div>
  <div class="muted" id="edsaved" role="status"></div>
  <h2>Bring in a real map</h2>
  <div class="muted">On openstreetmap.org, find a small area (10 to 20 intersections), press Export, then pick the file here.</div>
  <div class="row"><label>Roads <select id="edwhich"><option value="">Every street</option><option value="1">Bigger roads only</option></select></label><button id="edmap">Pick a map file</button><input id="edfile" type="file" accept=".osm,.xml" hidden></div>
  <div class="muted" id="edcame" role="status"></div>
</div>"""

STYLE = r"""#edtools{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin:6px 0}
#edtools button{text-align:left}#edtools button[aria-pressed=true]{border-color:#4ea1ff;background:#1d3550}
.main{background:#1f6feb;border-color:#1f6feb;color:#fff}
button:disabled{opacity:.45;cursor:default}
#edname,#edload{flex:1;min-width:0;background:#262b34;color:#e4e6ea;border:1px solid #3a404b;border-radius:6px;padding:4px 8px;font:inherit}
#edproblems button{display:block;width:100%;text-align:left;margin:5px 0}#edproblems button.bad{border-color:#e5484d}
#edprops .f{display:flex;justify-content:space-between;align-items:center;gap:8px;margin:7px 0}
#edprops input{width:84px;background:#262b34;color:#e4e6ea;border:1px solid #3a404b;border-radius:6px;padding:4px 8px;font:inherit;text-align:right}
"""

SCRIPT = r"""
// ------------------------------------------------------------ the design editor. Lengths are in feet, y to the north
const TYPES={cross:['Intersection','A street intersection, with lights or stop signs. Two to six roads can join, at any angle.'],
  round:['Roundabout','Traffic goes round counterclockwise, and those coming in give way. Two to eight roads can join, one on each dot.'],
  bridge:['Bridge','Two roads cross here without meeting. You rarely need one: roads that cross get a bridge by themselves.'],
  pair:['Ramp pair','An off-ramp for traffic going one way and an on-ramp for traffic going the other way. Two pairs facing each other, with a bridge between, make an interchange.'],
  off:['Off-ramp','Leaves the right-hand side of a highway.'],on:['On-ramp','Joins the right-hand side of a highway, with a merge lane.'],
  edge:['Map edge','Where traffic comes in and leaves.']};
const PORTS={edge:['0'],bridge:['0','1','2','3'],round:[...'01234567'],off:['outer','inner','off'],on:['outer','inner','on'],pair:['outer','inner','off','on']};
const WAYS=[[1,0],[0,1],[-1,0],[0,-1]],STUB=100,RAMP_LONG=800,RAMP_OUT=100,TAPER=300,LANE=4/FT;
let SNAP=100;
const portsOf=p=>p.type==='cross'?p.arms.map((_,k)=>String(k)):PORTS[p.type];
const toward=d=>d%90?[Math.cos(d*Math.PI/180),Math.sin(d*Math.PI/180)]:WAYS[(d/90%4+4)%4];  // a step of 1 in this direction (degrees)
const angle=(a,b)=>(Math.atan2(b[1]-a[1],b[0]-a[0])*180/Math.PI+360)%360,apart=(a,b)=>{const d=Math.abs(a-b)%360;return Math.min(d,360-d)};
const square=p=>p.arms.every(a=>a%90===0);
const ed={on:false,d:{name:'',pieces:[],roads:[]},tool:null,sel:null,undo:[],problems:[],notes:{},act:null,mouse:null,saved:[],from:'',sure:false};
const byId=(list,id)=>list.find(x=>x.id===id),piece=id=>byId(ed.d.pieces,id);
const ramps=p=>p.type==='off'||p.type==='on'||p.type==='pair';
const outerEnd=p=>p.type==='off'?0:p.merge+TAPER;
function spot(p,along,right=0){const [x,y]=WAYS[p.dir];return [p.x+x*along+y*right,p.y+y*along-x*right]}
function portAt(p,k){  // [where the port is, which way it faces (null: any)]
  if(p.type==='edge')return [[p.x,p.y],null];
  if(p.type==='round'){const a=k*Math.PI/4,w=[Math.cos(a),Math.sin(a)].map(c=>Math.abs(c)<1e-9?0:c),r=p.diameter/2+50;return [[p.x+w[0]*r,p.y+w[1]*r],w]}
  if(!ramps(p)){const w=p.type==='cross'?toward(p.arms[k]):WAYS[k];return [[p.x+w[0]*STUB,p.y+w[1]*STUB],w]}
  const f=WAYS[p.dir];
  return k==='outer'?[spot(p,-outerEnd(p)),[-f[0],-f[1]]]:[spot(p,RAMP_LONG,{inner:0,off:RAMP_OUT,on:-RAMP_OUT}[k]),f]}
function bend(a,ha,b,hb,n=24){  // as design.curve
  const dx=b[0]-a[0],dy=b[1]-a[1],far=Math.hypot(dx,dy);if(!far)return [a,b];
  const lined=(h,s)=>!h||Math.abs(h[0]*dy-h[1]*dx)<1e-6*far&&s*(h[0]*dx+h[1]*dy)>0;
  if(lined(ha,1)&&lined(hb,-1))return [a,b];
  const k=.4*far,handle=(p,h,o)=>{if(!h){const d=Math.hypot(o[0]-p[0],o[1]-p[1])||1;h=[(o[0]-p[0])/d,(o[1]-p[1])/d]}return [p[0]+h[0]*k,p[1]+h[1]*k]};
  let c=ha?handle(a,ha,b):null;const d=handle(b,hb,c||a);c=c||handle(a,null,d);
  return Array.from({length:n+1},(_,i)=>{const t=i/n,u=1-t;return [0,1].map(j=>u**3*a[j]+3*u*u*t*c[j]+3*u*t*t*d[j]+t**3*b[j])})}
function winding(a,ha,b,hb,via){  // as design.winding
  let pts=[a,...via,b];pts=pts.filter((q,i)=>!i||near(q,pts[i-1])>1);if(pts.length<3||!via.length)return bend(a,ha,b,hb);
  const dir=k=>{const p=pts[k-1],q=pts[k+1],n=near(p,q)||1;return [(q[0]-p[0])/n,(q[1]-p[1])/n]},out=[a];
  for(let i=0;i+1<pts.length;i++)out.push(...bend(pts[i],i?dir(i):ha,pts[i+1],i+2<pts.length?dir(i+1).map(c=>-c):hb,12).slice(1));
  return out}
function beside(pts,d){return pts.map((p,i)=>{const a=pts[Math.max(i-1,0)],b=pts[Math.min(i+1,pts.length-1)],x=b[0]-a[0],y=b[1]-a[1],n=Math.hypot(x,y)||1;
  return [p[0]+y/n*d,p[1]-x/n*d]})}
function roadPoints(r){  // along the road's line; a ramp's in the direction it's driven
  let a=r.a,b=r.b,via=r.via||[];if(r.kind==='ramp'&&(a[1]==='on'||b[1]==='off')){[a,b]=[b,a];via=[...via].reverse()}
  const p=piece(a[0]),q=piece(b[0]),[u,hu]=portAt(p,a[1]),[v,hv]=portAt(q,b[1]),pts=winding(u,hu,v,hv,via);
  const inner=(p,k)=>p.type==='cross'||p.type==='bridge'?[p.x,p.y]:p.type==='round'?portAt(p,k)[1].map((c,i)=>[p.x,p.y][i]+c*(p.diameter/2-3)):null,s=inner(p,a[1]),e=inner(q,b[1]);
  if(s)pts.unshift(s);if(e)pts.push(e);
  return pts}
const joined=(id,k)=>ed.d.roads.find(r=>r.a[0]===id&&r.a[1]===k||r.b[0]===id&&r.b[1]===k);
const across=(p,k)=>k==='inner'?'outer':k==='outer'?'inner':p.type==='bridge'?String((+k+2)%4):p.type==='cross'?opposite(p,k):p.type==='round'?String((+k+4)%8):null;
function opposite(p,k){const o=portsOf(p).filter(j=>j!==k).sort((i,j)=>apart(p.arms[j],p.arms[k])-apart(p.arms[i],p.arms[k]))[0];return o&&apart(p.arms[o],p.arms[k])>=135?o:null}
const canOneWay=r=>r.kind!=='ramp'&&![r.a[1],r.b[1]].some(k=>k==='inner'||k==='outer');
const halfOf=r=>r.lanes*LANE/(r.oneway||r.kind==='ramp'?2:1);
function kindOf(ends,want){const k=ends.map(e=>e[1]);
  return k.some(x=>x==='off'||x==='on')?'ramp':k.some(x=>x==='inner'||x==='outer')?'highway':want==='highway'?'highway':'street'}
function flip(r){[r.a,r.b]=[r.b,r.a];if(r.via)r.via.reverse()}
function oneWayAll(r,all,one){  // make a whole road one-way, on through its bridges, or two-way again
  for(const s of all)s.oneway=one;if(!one)return;
  const done=[r];for(const s of done)for(const [id,k] of [s.a,s.b]){const p=piece(id);if(p.type!=='bridge')continue;
    const t=joined(id,across(p,k));if(!t||done.includes(t))continue;if((s.b[0]===id)===(t.b[0]===id))flip(t);done.push(t)}}
function wholeRoad(r){  // the road r is part of: on through bridges and past ramps
  const out=[r];
  for(const s of out)for(const [id,k] of [s.a,s.b]){const p=piece(id);if(p.type==='cross'||p.type==='round'||p.type==='edge'||k==='off'||k==='on')continue;
    const t=joined(id,across(p,k));if(t&&!out.includes(t))out.push(t)}
  return out}
// --- roads that cross with no piece between them: a bridge, as in design.bridges
function meets(one,two){  // where two lines cross: [point, how far along each, each one's direction there]
  const side=(a,b,c)=>(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]),out=[];let s1=0;
  for(const i of [0,1])if(Math.max(...one.map(q=>q[i]))<Math.min(...two.map(q=>q[i]))||Math.max(...two.map(q=>q[i]))<Math.min(...one.map(q=>q[i])))return out;
  for(let i=1;i<one.length;i++){const a=one[i-1],b=one[i],L1=near(a,b);let s2=0;
    for(let j=1;j<two.length;j++){const c=two[j-1],d=two[j],L2=near(c,d),p=side(a,b,c),q=side(a,b,d),u=side(c,d,a),v=side(c,d,b);
      if(p!==q&&u!==v&&p*q<=0&&u*v<=0){const t=u/(u-v),w=p/(p-q),at=[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t];
        if(!out.some(o=>near(o[0],at)<.1))out.push([at,s1+t*L1,s2+w*L2,[(b[0]-a[0])/L1,(b[1]-a[1])/L1],[(d[0]-c[0])/L2,(d[1]-c[1])/L2]])}
      s2+=L2}
    s1+=L1}
  return out}
function between(pts,from,to){  // the part of a line this far along it
  const out=[];let s=0;const at=(a,b,t)=>[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t];
  for(let i=1;i<pts.length;i++){const a=pts[i-1],b=pts[i],n=near(a,b);if(!n)continue;
    if(s+n>from&&s<to){if(!out.length)out.push(at(a,b,Math.max(0,(from-s)/n)));out.push(at(a,b,Math.min(1,(to-s)/n)))}s+=n}
  return out}
const trimmed=pts=>{const n=pts.reduce((s,q,i)=>s+(i?near(q,pts[i-1]):0),0);return between(pts,Math.min(4,n*.4),n-Math.min(4,n*.4))};
let crossKey='',crossList=[];
function crossings(){const key=JSON.stringify([ed.d.pieces,ed.d.roads,ed.d.over]);if(key===crossKey)return crossList;crossKey=key;crossList=[];
  const lines=[];
  for(const p of ed.d.pieces)if(ramps(p)){const s=rampShapes(p);for(const [pts,n,two] of [[s.main,s.n,1],[s.off,.5,0],[s.on,.5,0]])if(pts)lines.push({id:p.id,by:[p.id],pts,half:n*LANE,two})}
  for(const r of ed.d.roads){const ramp=r.kind==='ramp',pts=roadPoints(r);
    lines.push({id:r.id,by:[r.a[0],r.b[0]],raw:pts,pts:ramp?beside(pts,r.lanes*LANE/2):pts,half:halfOf(r),two:!ramp&&!r.oneway})}
  lines.forEach((a,i)=>{for(const b of lines.slice(i+1)){if(a.id===b.id)continue;
    const meet=a.by.some(x=>b.by.includes(x));let n=0;
    for(const [at,s1,s2,w1,w2] of meet?meets(trimmed(a.raw||a.pts),trimmed(b.raw||b.pts)):meets(a.pts,b.pts)){
      const first=(ed.d.over||[]).some(o=>o[0]===a.id&&o[1]===b.id),sin=Math.max(.3,Math.abs(w1[0]*w2[1]-w1[1]*w2[0])),cos=Math.abs(w1[0]*w2[0]+w1[1]*w2[1]),
        [top,low,s]=first?[a,b,s1]:[b,a,s2],reach=(low.half+top.half*cos)/sin+4/FT;
      crossList.push({key:`x:${a.id}:${b.id}:${n++}`,at,top:top.id,low:low.id,pts:between(top.pts,s-reach,s+reach),half:top.half,two:top.two,
        flat:Math.abs(w1[0])>=Math.abs(w2[0])?a.id:b.id,dirs:{[a.id]:w1,[b.id]:w2}})}}});
  return crossList}
const crossUnder=m=>crossings().find(c=>near(m,px(c.at))<Math.max(12,c.half*FT*scale));
function crossName(c,id){const r=byId(ed.d.roads,id);return (c.flat===id?'East-west ':'North-south ')+(r?r.kind:'highway')}
function setOver(top,low){ed.d.over=(ed.d.over||[]).filter(o=>!(o.includes(top)&&o.includes(low)));ed.d.over.push([top,low])}
const canMeet=c=>[c.top,c.low].every(id=>{const r=byId(ed.d.roads,id);return r&&r.kind!=='ramp'});
function makeMeet(c,type){  // an intersection or roundabout where two roads cross, each cut in two
  const p=addPiece(type,...c.at),used=[];if(type==='cross'){p.x=Math.round(c.at[0]);p.y=Math.round(c.at[1]);p.arms=[]}
  const dot=w=>{const a=angle([0,0],w);if(type==='cross'){const m=Math.round(a/90)*90;p.arms.push(Math.abs(m-a)<2?m%360:Math.round(a)%360);return String(p.arms.length-1)}
    const k=PORTS.round.filter(k=>!used.includes(k)).sort((i,j)=>apart(i*45,a)-apart(j*45,a))[0];used.push(k);return k};
  for(const id of [c.top,c.low]){const r=byId(ed.d.roads,id),w=c.dirs[id],pts=roadPoints(r),here=alongTo(pts,c.at),flip=r.kind!=='ramp'?r.via||[]:[];
    const from=dot([-w[0],-w[1]]),to=dot(w);
    const rest={...r,id:newId(ed.d.roads,'r'),a:[p.id,to],b:r.b,via:flip.filter(q=>alongTo(pts,q)>here+STUB)};
    r.via=flip.filter(q=>alongTo(pts,q)<here-STUB);r.b=[p.id,from];ed.d.roads.push(rest);
    for(const o of [...(ed.d.over||[])])if(o.includes(id))ed.d.over.push(o.map(x=>x===id?rest.id:x))}
  ed.sel=p.id}
function alongTo(pts,q){  // how far along a line of points its nearest place to q is
  let best=1e12,at=0,s=0;for(let i=1;i<pts.length;i++){const a=pts[i-1],b=pts[i],n=near(a,b)||1,
    t=Math.max(0,Math.min(1,((q[0]-a[0])*(b[0]-a[0])+(q[1]-a[1])*(b[1]-a[1]))/(n*n))),d=near(q,[a[0]+t*(b[0]-a[0]),a[1]+t*(b[1]-a[1])]);
    if(d<best){best=d;at=s+t*n}s+=n}
  return at}
function crossField(label,c,names){  // names: what to call [the first choice, the second], for these roads on top
  const s=document.createElement('select');for(const [id,t] of names)s.add(new Option(t,id));if(canMeet(c)){s.add(new Option('Make it an intersection','cross'));s.add(new Option('Make it a roundabout','round'))}
  s.value=c.top;s.onchange=()=>{const v=s.value;change(()=>{if(v==='cross'||v==='round')return makeMeet(c,v);setOver(v,v===c.top?c.low:c.top)})};field(label,s)}
// --- the map
const px=q=>[X(q[0]*FT),Y(q[1]*FT)],feet=(x,y)=>[((x-W/2)/scale+cx)/FT,(cy-(y-H/2)/scale)/FT],snap=v=>Math.round(v/SNAP)*SNAP;
function portSpot(p,k){  // where a port is drawn: never so close to the next one that they can't be told apart
  const [q]=portAt(p,k),[x,y]=px(q);
  if(p.type==='edge')return [x,y];
  if(ramps(p)){if(k==='inner'||k==='outer')return [x,y];
    const [mx,my]=px(spot(p,RAMP_LONG)),d=Math.hypot(x-mx,y-my)||1,m=Math.max(1,20/d);return [mx+(x-mx)*m,my+(y-my)*m]}
  const [mx,my]=px([p.x,p.y]),m=Math.max(1,p.type==='round'?30/((p.diameter/2+50)*FT*scale):20/(STUB*FT*scale));return [mx+(x-mx)*m,my+(y-my)*m]}
const near=(a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1]);
function lineDist(m,pts){let best=1e9;for(let i=1;i<pts.length;i++){const a=px(pts[i-1]),b=px(pts[i]),dx=b[0]-a[0],dy=b[1]-a[1],
  t=Math.max(0,Math.min(1,((m[0]-a[0])*dx+(m[1]-a[1])*dy)/(dx*dx+dy*dy||1)));best=Math.min(best,near(m,[a[0]+t*dx,a[1]+t*dy]))}return best}
function portUnder(m,far=13){let best=null,d=far;
  for(const p of ed.d.pieces)for(const k of portsOf(p)){const e=near(m,portSpot(p,k));if(e<d){d=e;best={p,k,d:e}}}return best}
function pieceUnder(m){let best=null,d=1e9;
  for(const p of ed.d.pieces){let e=near(m,px([p.x,p.y]))-Math.max(10,ramps(p)?0:p.type==='round'?p.diameter/2*FT*scale:30*scale);
    if(ramps(p))e=Math.min(e,lineDist(m,[spot(p,-outerEnd(p)),spot(p,RAMP_LONG)])-Math.max(7,14*scale));
    if(e<0&&e<d){d=e;best=p}}return best}
function roadUnder(m){let best=null,d=1e9;for(const r of ed.d.roads){const e=lineDist(m,roadPoints(r))-Math.max(6,r.lanes*4*scale);if(e<0&&e<d){d=e;best=r}}return best}
const bendSpot=(r,m)=>(r&&r.via||[]).findIndex(q=>near(m,px(q))<10);  // the bend of the road selected that's under the mouse
function armSpot(p,k){const [mx,my]=px([p.x,p.y]),[x,y]=portSpot(p,k),d=Math.hypot(x-mx,y-my)||1;return [mx+(x-mx)*(1+24/d),my+(y-my)*(1+24/d)]}  // handles to swing its roads by
const armUnder=(p,m)=>p&&p.type==='cross'?portsOf(p).find(k=>near(m,armSpot(p,k))<9):undefined;
function addBend(r,q){  // where in the order of its bends the new one at q goes
  const pts=roadPoints(r),s=alongTo(pts,q),v=r.via=r.via||[],back=r.kind==='ramp'&&(r.a[1]==='on'||r.b[1]==='off');
  let i=v.findIndex(o=>back?alongTo(pts,o)<s:alongTo(pts,o)>s);if(i<0)i=v.length;v.splice(i,0,q);return i}
function aim(p){  // point each of an intersection's roads straight at where it goes
  for(const k of portsOf(p)){const r=joined(p.id,k);if(!r)continue;const first=r.a[0]===p.id&&r.a[1]===k,via=r.via||[],[id,j]=first?r.b:r.a,q=piece(id);
    const to=via.length?(first?via[0]:via[via.length-1]):ramps(q)?portAt(q,j)[0]:[q.x,q.y];p.arms[k]=Math.round(angle([p.x,p.y],to))%360}}
function setArms(p,n){  // more or fewer places for roads to join
  while(p.arms.length<n){const s=[...p.arms].sort((a,b)=>a-b),gaps=s.map((a,i)=>[(s[(i+1)%s.length]-a+360)%360||360,a]).sort((a,b)=>b[0]-a[0])[0];p.arms.push(Math.round(gaps[1]+gaps[0]/2)%360)}
  for(let k=p.arms.length-1;k>=0&&p.arms.length>n;k--)if(!joined(p.id,String(k))){p.arms.splice(k,1);
    for(const r of ed.d.roads)for(const e of [r.a,r.b])if(e[0]===p.id&&+e[1]>k)e[1]=String(e[1]-1)}}
// --- changes
function remember(){ed.undo.push(JSON.stringify(ed.d));if(ed.undo.length>100)ed.undo.shift()}
function change(f){remember();f();changed()}
let checking=0;
function changed(){
  for(const r of ed.d.roads){r.kind=kindOf([r.a,r.b],r.kind);if(!canOneWay(r))delete r.oneway}
  ed.d.over=(ed.d.over||[]).filter(o=>o.every(id=>piece(id)||byId(ed.d.roads,id)));  // (so a new road can't inherit an old one's place)
  try{localStorage.setItem('traffic-design',JSON.stringify(ed.d))}catch(e){}
  ed.sure=false;panel();clearTimeout(checking);checking=setTimeout(check,250)}
async function check(){const was=JSON.stringify(ed.d);
  try{const r=await post('/check',{design:ed.d});if(was!==JSON.stringify(ed.d))return;ed.problems=r.problems;ed.notes=r.notes;say('');panel()}catch(e){lost()}}
const newId=(list,c)=>{let n=1;while(byId(list,c+n))n++;return c+n};
function addPiece(type,x,y){const p={id:newId(ed.d.pieces,'p'),type,x:snap(x),y:snap(y)};
  if(type==='edge')Object.assign(p,{vph:300,popular:10});else if(type==='cross')Object.assign(p,{control:'lights',arms:[0,90,180,270]});else if(type==='bridge')p.over=0;else if(type==='round')Object.assign(p,{diameter:180,ring:2});
  else{p.dir=0;if(type!=='off')p.merge=1000}
  ed.d.pieces.push(p);return p}
function addRoad(a,b){
  const kind=kindOf([a,b]);let like=null;
  for(const [id,k] of [a,b]){const o=across(piece(id),k);like=like||o&&joined(id,o)}
  if(like&&like.kind==='ramp')like=null;
  const r={id:newId(ed.d.roads,'r'),a,b,kind,lanes:kind==='highway'?3:kind==='ramp'?1:2,mph:kind==='highway'?65:kind==='ramp'?45:40};
  if(like&&kind!=='ramp'&&(kind===like.kind||kind==='street'))Object.assign(r,{kind:like.kind,lanes:like.lanes,mph:like.mph});
  if(like&&like.oneway&&canOneWay(r)){r.oneway=true;const here=[a,b].find(e=>[like.a,like.b].some(o=>o[0]===e[0])),into=like.b[0]===here[0];  // the same way on
    if((r.a===here)!==into)[r.a,r.b]=[r.b,r.a]}
  ed.d.roads.push(r);return r}
function remove(){const id=ed.sel;if(!piece(id)&&!byId(ed.d.roads,id))return;change(()=>{ed.sel=null;
  ed.d.pieces=ed.d.pieces.filter(p=>p.id!==id);ed.d.roads=ed.d.roads.filter(r=>r.id!==id&&r.a[0]!==id&&r.b[0]!==id)})}
function undo(){if(ed.undo.length){ed.d=JSON.parse(ed.undo.pop());ed.sel=null;$('edname').value=ed.d.name;changed()}}
function turn(){const p=piece(ed.sel);if(p&&ramps(p))change(()=>p.dir=(p.dir+1)%4);else if(p&&p.type==='bridge')change(()=>p.over=1-p.over);
  const c=crossings().find(c=>c.key===ed.sel);if(c)change(()=>setOver(c.low,c.top))}
function finishRoad(m){  // let go of a road being drawn
  const {p,k}=ed.act.from,start=portSpot(p,k);if(near(m,start)<15)return;
  let to=portUnder(m);
  if(!to){const q=pieceUnder(m);if(q&&q!==p){  // dropped on the piece itself: its nearest free port
    const free=portsOf(q).filter(j=>!joined(q.id,j)).sort((i,j)=>near(portSpot(q,i),start)-near(portSpot(q,j),start));if(free.length)to={p:q,k:free[0]};
    else if(q.type==='cross'&&q.arms.length<6)to={p:q,k:String(q.arms.length),arm:Math.round(angle([q.x,q.y],[p.x,p.y]))%360}}}
  if(to&&to.p===p)return hint('A road can\'t lead back to the piece it starts from.');
  if(to&&joined(to.p.id,to.k))return hint('There\'s already a road there.');
  if(to&&k===to.k&&(k==='off'||k==='on'))return hint(k==='off'?'Two off-ramps can\'t feed each other.':'Two on-ramps can\'t feed each other.');
  change(()=>{if(to&&to.arm!==undefined)to.p.arms.push(to.arm);const q=to?to.p:addPiece('edge',...feet(...m));const r=addRoad([p.id,k],[q.id,to?to.k:'0']);ed.sel=r.id;
    if(!to&&r.kind==='highway')Object.assign(q,{vph:2000,popular:80})})}
// --- the mouse and keys
const at=e=>{const b=cv.getBoundingClientRect();return [e.clientX-b.left,e.clientY-b.top]};
cv.addEventListener('mousedown',e=>{if(!ed.on)return;e.stopImmediatePropagation();e.preventDefault();if(document.activeElement!==document.body)document.activeElement.blur();if(e.button)return;
  const m=at(e),f=feet(...m);
  if(ed.tool){change(()=>{ed.sel=addPiece(ed.tool,...f).id;ed.tool=null});return}
  const chosen=piece(ed.sel),arm=armUnder(chosen,m),road=byId(ed.d.roads,ed.sel),b=bendSpot(road,m);
  if(arm!==undefined){ed.act={kind:'arm',p:chosen,k:arm,was:JSON.stringify(ed.d),from:chosen.arms[arm]};return}
  if(b>=0){ed.act={kind:'bend',r:road,i:b,was:JSON.stringify(ed.d),m};return}
  const port=portUnder(m),p=pieceUnder(m),open=port&&!joined(port.p.id,port.k);
  if(open&&(port.p.type!=='edge'||!e.shiftKey)&&!(p&&p!==port.p&&near(m,px([p.x,p.y]))<port.d)&&!(port.p.type!=='edge'&&near(m,px([port.p.x,port.p.y]))<port.d)){ed.act={kind:'road',from:port};ed.sel=port.p.id}
  else if(p){ed.sel=p.id;ed.act={kind:'move',p,by:[p.x-f[0],p.y-f[1]],was:JSON.stringify(ed.d),x:p.x,y:p.y}}
  else{const c=crossUnder(m),r=roadUnder(m);
    if(!c&&r&&r.id===ed.sel){ed.act={kind:'pull',r,m,f};return}  // pulling a road that's already selected bends it
    ed.sel=c?c.key:r?r.id:null;ed.act={kind:'pan',m}}
  panel()},true);
addEventListener('mousemove',e=>{if(!ed.on)return;const m=ed.mouse=at(e),a=ed.act;if(!a)return;
  if(a.kind==='pan'){cx-=(m[0]-a.m[0])/scale;cy+=(m[1]-a.m[1])/scale;a.m=m}
  else if(a.kind==='arm'){const d=angle([a.p.x,a.p.y],feet(...m));a.p.arms[a.k]=(Math.round(d/5)*5)%360}
  else if(a.kind==='pull'){if(near(m,a.m)>5){const was=JSON.stringify(ed.d),i=addBend(a.r,a.f);ed.act={kind:'bend',r:a.r,i,was,m:a.m,moved:true}}}
  else if(a.kind==='bend'){if(a.moved||near(m,a.m)>3){a.moved=true;a.r.via[a.i]=feet(...m).map(c=>SNAP>1?Math.round(c/10)*10:Math.round(c))}}
  else if(a.kind==='move'){const f=feet(...m);a.p.x=snap(f[0]+a.by[0]);a.p.y=snap(f[1]+a.by[1])}},true);
addEventListener('mouseup',e=>{if(!ed.on||!ed.act)return;const a=ed.act;
  if(a.kind==='road')finishRoad(at(e));
  else if(a.kind==='arm'&&a.p.arms[a.k]!==a.from||a.kind==='bend'&&a.moved){ed.undo.push(a.was);changed()}
  else if(a.kind==='move'&&(a.p.x!==a.x||a.p.y!==a.y)){ed.undo.push(a.was);changed()}
  ed.act=null},true);
cv.addEventListener('dblclick',e=>{if(!ed.on)return;const r=byId(ed.d.roads,ed.sel),i=bendSpot(r,at(e));if(i>=0)change(()=>r.via.splice(i,1))},true);
for(const t of ['mousemove','click','dblclick'])cv.addEventListener(t,e=>{if(!ed.on)return;
  if(t==='mousemove')cv.style.cursor=ed.tool?'crosshair':ed.act?'grabbing':overWhat(at(e));e.stopImmediatePropagation()},true);
function overWhat(m){if(armUnder(piece(ed.sel),m)!==undefined||bendSpot(byId(ed.d.roads,ed.sel),m)>=0)return 'move';const q=portUnder(m);return q&&!joined(q.p.id,q.k)?'crosshair':pieceUnder(m)||crossUnder(m)||roadUnder(m)?'pointer':'grab'}
addEventListener('keydown',e=>{if(!ed.on||/INPUT|SELECT|TEXTAREA/.test(e.target.tagName))return;
  if(e.key==='Delete'||e.key==='Backspace')remove();
  else if(e.key==='Escape'){ed.tool=null;ed.act=null;ed.sel=null;panel()}
  else if(e.key==='z'&&(e.ctrlKey||e.metaKey))undo();
  else if(e.key.toLowerCase()==='r'&&!e.ctrlKey&&!e.metaKey)turn();else return;
  e.preventDefault()});
// --- drawing
function line(pts,w,color,dash){ctx.beginPath();pts.forEach((q,i)=>{const [x,y]=px(q);i?ctx.lineTo(x,y):ctx.moveTo(x,y)});
  ctx.lineWidth=w;ctx.strokeStyle=color;ctx.setLineDash(dash||[]);ctx.stroke();ctx.setLineDash([])}
const wide=(lanes,least=3)=>Math.max(least,lanes*4*scale);
function arrow(pts,color){  // halfway along, pointing the way it's driven
  const i=Math.max(1,Math.floor(pts.length/2)),a=px(pts[i-1]),b=px(pts[i]),t=pts.length>2?1:.5,s=Math.max(5,3*scale);
  ctx.save();ctx.translate(a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t);ctx.rotate(Math.atan2(b[1]-a[1],b[0]-a[0]));
  ctx.beginPath();ctx.moveTo(s,0);ctx.lineTo(-s*.7,-s*.8);ctx.lineTo(-s*.7,s*.8);ctx.closePath();ctx.fillStyle=color;ctx.fill();ctx.restore()}
function twoWay(pts,lanes,color){line(pts,wide(2*lanes,4),color);
  if(scale*lanes>.8)for(let k=1;k<lanes;k++)for(const s of [-1,1])line(beside(pts,s*k*LANE),Math.max(.5,.12*scale),'#6b7380',[6,8]);
  line(pts,Math.max(1,.3*scale),'#d9a514')}
function oneWay(pts,lanes,color){line(pts,wide(lanes),color);
  if(scale*lanes>.8)for(let k=1;k<lanes;k++)line(beside(pts,(k-lanes/2)*LANE),Math.max(.5,.12*scale),'#6b7380',[6,8]);
  const n=pts.reduce((s,q,i)=>s+(i?near(q,pts[i-1]):0),0);for(const f of [.25,.5,.75])arrow(between(pts,n*f-20,n*f+20),'#cdd3dc')}
function rampShapes(p){const r=joined(p.id,'inner')||joined(p.id,'outer'),n=r?r.lanes:3,f=WAYS[p.dir],b=[-f[0],-f[1]],out={n,main:[spot(p,-outerEnd(p)),spot(p,RAMP_LONG)]};
  if(p.type!=='on')out.off=beside(bend(spot(p,0,n*LANE),f,portAt(p,'off')[0],b),LANE/2);
  if(p.type!=='off'){out.on=beside(bend(portAt(p,'on')[0],b,spot(p,0,-n*LANE),f),LANE/2);
    out.merge=[spot(p,0,-(n+.5)*LANE),spot(p,-p.merge,-(n+.5)*LANE),spot(p,-p.merge-TAPER,-n*LANE)]}
  return out}
const SHORT={Northeast:'NE',Northwest:'NW',Southeast:'SE',Southwest:'SW',North:'N',South:'S',East:'E',West:'W',Street:'St',Avenue:'Ave',Court:'Ct',Place:'Pl',Terrace:'Ter',Drive:'Dr',Boulevard:'Blvd',Road:'Rd',Lane:'Ln'};
function onlyDrawn(names){  // streets that came with a map but have no traffic: a thin line each, or else their names, once each
  const best={};for(const l of ed.d.lines||[]){const pts=l.pts;if(!names){line(pts,Math.max(1.5,3*FT*scale),'#566072');continue}
    const n=pts.reduce((s,q,i)=>s+(i?near(q,pts[i-1]):0),0);if(!best[l.name]||n>best[l.name][0])best[l.name]=[n,pts]}
  for(const r of ed.d.roads)delete best[r.name];
  ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineJoin='round';ctx.font='10px system-ui,sans-serif';ctx.lineWidth=3;ctx.strokeStyle='#14171c';ctx.fillStyle='#8b919c';
  for(const [name,[n,pts]] of Object.entries(best)){const t=name.replace(/\w+/g,w=>SHORT[w]||w);
    if(n*FT*scale<ctx.measureText(t).width*.9)continue;  // no room for it yet: zoom in
    const [a,b]=[.4,.6].map(f=>px(between(pts,n*f,n)[0])),turn=Math.atan2(b[1]-a[1],b[0]-a[0]);
    ctx.save();ctx.translate((a[0]+b[0])/2,(a[1]+b[1])/2);ctx.rotate(Math.abs(turn)>Math.PI/2+.01?turn+Math.PI:turn);ctx.strokeText(t,0,0);ctx.fillText(t,0,0);ctx.restore()}}
// --- street names while it runs: beside the road, clear of other roads, of the numbers and dials at the lights, and of each other
let namesFor=[],nameSpots=[],zoomed=[0,0];  // zoomed: [the last zoom, when it changed]
function placeNames(){  // [{t, x, y: from the middle of the map, on the screen, turn, road: has it traffic?}] at this zoom
  const k=FT*scale,flat=pts=>pts.map(q=>[q[0]*k,-q[1]*k]),long=pts=>pts.reduce((s,q,i)=>s+(i?near(q,pts[i-1]):0),0),ways=[],names={},out=[];
  const add=(name,raw,half,road)=>{const pts=flat(raw),xs=pts.map(q=>q[0]),ys=pts.map(q=>q[1]),w={pts,half,road,n:long(pts),box:[Math.min(...xs),Math.min(...ys),Math.max(...xs),Math.max(...ys)]};
    ways.push(w);if(name)(names[name.replace(/\w+/g,x=>SHORT[x]||x)]||=[]).push(w)};
  for(const r of ed.d.roads){const pts=roadPoints(r);add(r.name,r.kind==='ramp'?beside(pts,r.lanes*LANE/2):pts,halfOf(r)*k,true)}
  for(const l of ed.d.lines||[])add(l.name,l.pts,1.5*k,false);
  const x0=W/2-cx*scale,y0=H/2+cy*scale,far=scale<3.5,taken=[];  // taken: [x, y, how far to stay from it]
  for(const p of D.intersections){const x=X(p[0]+p[2])+(far?42:4)-x0,y=Y(p[1]+p[2])-14-y0;for(let i=0;i<5;i++)taken.push([x+8+i*16,y,20])}
  for(const d of dialSpots())taken.push([d.x-x0,d.y-y0,20],[d.x-21-x0,d.y-y0,16],[d.x-x0,d.y-19-y0,14]);
  if(far)lanePlaces().forEach(([j,off],n)=>{const s=D.signals[n],c=Math.cos(s[3]),i=Math.sin(s[3]),over=(j+.5)*(Math.abs(i)>.7?20:14)-off*scale;
    for(const along of [-9,-26])taken.push([X(s[1])+c*along+i*over-x0,Y(s[2])-i*along+c*over-y0,15])});
  const clear=dots=>{const xs=dots.map(q=>q[0]),ys=dots.map(q=>q[1]),a=Math.min(...xs),b=Math.max(...xs),c=Math.min(...ys),d=Math.max(...ys);
    for(const [x,y,r] of taken)if(x>a-r&&x<b+r&&y>c-r&&y<d+r&&dots.some(q=>near(q,[x,y])<r))return false;
    for(const w of ways){const r=w.half+7;if(w.box[0]>b+r||w.box[2]<a-r||w.box[1]>d+r||w.box[3]<c-r)continue;
      for(let i=1;i<w.pts.length;i++){const [u,v]=w.pts[i-1],[g,h]=w.pts[i];if(Math.min(u,g)>b+r||Math.max(u,g)<a-r||Math.min(v,h)>d+r||Math.max(v,h)<c-r)continue;
        const n=(g-u)**2+(h-v)**2||1;if(dots.some(([x,y])=>{const f=Math.max(0,Math.min(1,((x-u)*(g-u)+(y-v)*(h-v))/n));return Math.hypot(x-u-f*(g-u),y-v-f*(h-v))<r}))return false}}
    return true};
  const tries=Object.entries(names).map(([t,all])=>{all.sort((a,b)=>b.n-a.n);ctx.font=(all[0].road?'600 12px':'10px')+' system-ui,sans-serif';
    return {t,all,wide:ctx.measureText(t).width,road:all[0].road,put:[]}}).sort((a,b)=>b.road-a.road||b.all[0].half-a.all[0].half||b.all[0].n-a.all[0].n);
  for(const most of [1,99])for(const o of tries)for(const w of o.all){  // every name once, then again further along
    if(w.n<o.wide*.6)continue;
    const steps=Math.max(1,Math.floor(w.n/40)),order=Array.from({length:steps},(_,i)=>(i+.5)/steps).sort((a,b)=>Math.abs(a-.5)-Math.abs(b-.5));
    for(const f of order){if(o.put.length>=most)break;
      const s=f*w.n,mid=between(w.pts,s,w.n)[0];if(!mid||o.put.some(q=>near(q,mid)<500))continue;
      const a=between(w.pts,Math.max(0,s-o.wide/2),w.n)[0],b=w.pts.length&&between(w.pts,Math.min(w.n-.01,s+o.wide/2),w.n)[0];if(!a||!b)continue;
      let turn=Math.atan2(b[1]-a[1],b[0]-a[0]);if(turn>Math.PI/2-.01)turn-=Math.PI;else if(turn<-Math.PI/2-.01)turn+=Math.PI;  // never upside down; north-south names read upward
      const c=Math.cos(turn),i=Math.sin(turn),gap=w.half+10;
      for(const side of [-1,1]){const x=mid[0]-i*gap*side,y=mid[1]+c*gap*side,m=Math.ceil(o.wide/8),dots=Array.from({length:m+1},(_,j)=>{const e=(j/m-.5)*o.wide;return [x+c*e,y+i*e]});
        if(clear(dots)){o.put.push(mid);out.push({t:o.t,x,y,turn,road:o.road});for(const q of dots)taken.push([...q,14]);break}}}}
  return out}
function sideNames(){
  const now=performance.now();if(zoomed[0]!==scale)zoomed=[scale,now];
  if(namesFor[0]!==D||namesFor[1]!==scale&&now-zoomed[1]>150){namesFor=[D,scale];nameSpots=placeNames()}  // once the zooming stops: it takes a moment
  const grown=scale/namesFor[1];
  ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineJoin='round';ctx.lineWidth=3;ctx.strokeStyle='#14171c';
  for(const n of nameSpots){const x=n.x*grown+W/2-cx*scale,y=n.y*grown+H/2+cy*scale;if(x<-200||x>W+200||y<-200||y>H+200)continue;
    ctx.font=(n.road?'600 12px':'10px')+' system-ui,sans-serif';ctx.fillStyle=n.road?'#cdd3dc':'#8b919c';
    ctx.save();ctx.translate(x,y);ctx.rotate(n.turn);ctx.strokeText(n.t,0,0);ctx.fillText(n.t,0,0);ctx.restore()}}
function backdrop(){if(layout()===4){onlyDrawn();sideNames()}}  // under the traffic
function drawEditor(){
  ctx.fillStyle='#14171c';ctx.fillRect(0,0,W,H);ctx.lineCap='butt';ctx.lineJoin='round';
  const step=[100,500,1000,5000].find(s=>s*FT*scale>14)||10000,[x0,y0]=feet(0,H),[x1,y1]=feet(W,0);
  ctx.lineWidth=1;ctx.strokeStyle='#1d2128';ctx.beginPath();
  for(let x=Math.ceil(x0/step)*step;x<x1;x+=step){ctx.moveTo(X(x*FT),0);ctx.lineTo(X(x*FT),H)}
  for(let y=Math.ceil(y0/step)*step;y<y1;y+=step){ctx.moveTo(0,Y(y*FT));ctx.lineTo(W,Y(y*FT))}ctx.stroke();
  const wrong=new Set(ed.problems.filter(p=>!p.todo).flatMap(p=>[p.on,p.also])),tint=(id,c)=>id===ed.sel?'#2f6fb5':wrong.has(id)?'#8a3338':c;
  // under bridges first, then the rest, then what goes over
  const over=r=>[r.a,r.b].some(([id,k])=>piece(id).type==='bridge'&&k%2===piece(id).over);
  const road=r=>{const pts=roadPoints(r),c=tint(r.id,r.kind==='highway'?'#434b58':r.kind==='ramp'?'#4a4560':'#363d47');
    if(r.kind==='ramp'){const mid=beside(pts,r.lanes*LANE/2);line(mid,wide(r.lanes),c);arrow(mid,'#c084fc')}else if(r.oneway)oneWay(pts,r.lanes,c);else twoWay(pts,r.lanes,c)};
  onlyDrawn();
  ed.d.roads.filter(r=>!over(r)).forEach(road);
  for(const p of ed.d.pieces)if(p.type==='bridge'){const r=joined(p.id,String(p.over))||joined(p.id,String(p.over+2)),n=r?r.lanes:2,w=WAYS[p.over],e=STUB*.8;
    line([[p.x-w[0]*e,p.y-w[1]*e],[p.x+w[0]*e,p.y+w[1]*e]],wide(r&&r.oneway?n:2*n,4)+Math.max(5,3*scale),'#9aa3b2')}
  ed.d.roads.filter(over).forEach(road);
  for(const p of ed.d.pieces){const c=tint(p.id,'#434b58');
    if(ramps(p)){const s=rampShapes(p);if(s.merge)line(s.merge,wide(1,2),c);
      if(s.off){line(s.off,wide(1),tint(p.id,'#4a4560'));arrow(s.off,'#c084fc')}if(s.on){line(s.on,wide(1),tint(p.id,'#4a4560'));arrow(s.on,'#c084fc')}
      twoWay(s.main,s.n,c)}
    else{const [x,y]=px([p.x,p.y]),sel=p.id===ed.sel;
      if(p.type==='cross'){const roads=portsOf(p).map(k=>joined(p.id,k)).filter(Boolean),s=Math.max(8,(Math.max(2,...roads.map(r=>r.lanes))*4+2)*scale);
        ctx.fillStyle=tint(p.id,'#59616e');if(square(p))ctx.fillRect(x-s,y-s,2*s,2*s);else{ctx.beginPath();ctx.arc(x,y,s*1.15,0,7);ctx.fill()}
        ctx.font='600 11px system-ui,sans-serif';ctx.textAlign='center';ctx.textBaseline='middle';
        if(p.control==='lights')['#e5484d','#ffd60a','#30a46c'].forEach((q,i)=>{ctx.fillStyle=q;ctx.beginPath();ctx.arc(x,y+(i-1)*5,2.2,0,7);ctx.fill()});
        else{ctx.beginPath();for(let i=0;i<8;i++){const a=Math.PI/8+i*Math.PI/4;ctx.lineTo(x+7*Math.cos(a),y+7*Math.sin(a))}ctx.closePath();ctx.fillStyle='#e5484d';ctx.fill();ctx.strokeStyle='#fff';ctx.lineWidth=1;ctx.stroke()}}
      else if(p.type==='round'){const mid=p.diameter/2-3-p.ring*LANE/2,arc=(a,b)=>Array.from({length:25},(_,i)=>{const t=a+(b-a)*i/24;return [p.x+mid*Math.cos(t),p.y+mid*Math.sin(t)]});
        ctx.beginPath();ctx.arc(x,y,Math.max(4,mid*FT*scale),0,7);ctx.fillStyle='#24402f';ctx.fill();ctx.lineWidth=wide(p.ring,4);ctx.strokeStyle=tint(p.id,'#59616e');ctx.stroke();
        if(mid*FT*scale>12)for(const a of [.4,.4+Math.PI])arrow(arc(a-.5,a+.5),'#cdd3dc')}
      else if(p.type==='edge'){ctx.beginPath();ctx.arc(x,y,9,0,7);ctx.fillStyle=tint(p.id,'#2a7d53');ctx.fill();ctx.lineWidth=2;ctx.strokeStyle=sel?'#fff':'#3dd68c';ctx.stroke();
        ctx.font='600 12px system-ui,sans-serif';ctx.textAlign='center';ctx.textBaseline='alphabetic';ctx.fillStyle='#e4e6ea';ctx.fillText(outOnly(p)?'way out':p.vph.toLocaleString()+'/hr in',x,y-15)}
      else if(!joined(p.id,'0')&&!joined(p.id,'1')){ctx.font='11px system-ui,sans-serif';ctx.textAlign='center';ctx.fillStyle='#e4e6ea';ctx.fillText('bridge',x,y+34)}}}
  const longest={};for(const r of ed.d.roads)if(r.name){const pts=roadPoints(r),n=pts.reduce((s,q,i)=>s+(i?near(q,pts[i-1]):0),0);if(!longest[r.name]||n>longest[r.name][0])longest[r.name]=[n,pts]}
  for(const c of crossings()){const r=byId(ed.d.roads,c.top),w=wide(2*c.half/LANE,c.two?4:3),rail=Math.max(5,3*scale),on=c.key===ed.sel;  // bridges, railings and all
    line(c.pts,w+rail,on?'#fff':'#9aa3b2');const color=on?'#2f6fb5':tint(c.top,!r||r.kind==='highway'?'#434b58':r.kind==='ramp'?'#4a4560':'#363d47');
    if(c.two)twoWay(c.pts,Math.round(c.half/LANE),color);else{line(c.pts,w,color);if(r&&r.oneway)arrow(c.pts,'#cdd3dc')}}
  ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineJoin='round';
  const label=(t,x,y,font,color)=>{ctx.font=font;ctx.lineWidth=3;ctx.strokeStyle='#14171c';ctx.strokeText(t,x,y);ctx.fillStyle=color;ctx.fillText(t,x,y)};
  for(const [t,[n,pts]] of Object.entries(longest))if(n*FT*scale>90){const [x,y]=px(between(pts,n/2,n)[0]);label(t,x,y,'11px system-ui,sans-serif','#cdd3dc')}  // street names, once each
  onlyDrawn(true);ctx.textAlign='center';ctx.textBaseline='middle';
  for(const p of ed.d.pieces)if(p.type==='cross'&&guessed(p,'control')){const [x,y]=px([p.x,p.y]);label('?',x+15,y-13,'700 14px system-ui,sans-serif','#ffb224')}
  const drawing=ed.act&&ed.act.kind==='road';
  for(const p of ed.d.pieces)for(const k of portsOf(p))if(!joined(p.id,k)&&(p.type!=='edge'||drawing)){const [x,y]=portSpot(p,k),on=ed.mouse&&near(ed.mouse,[x,y])<13;
    ctx.beginPath();ctx.arc(x,y,on?8:6,0,7);ctx.fillStyle=k==='off'||k==='on'?'#c084fc':k==='inner'||k==='outer'?'#ffd60a':'#4ea1ff';ctx.fill();ctx.lineWidth=1.5;ctx.strokeStyle='#fff';ctx.stroke()}
  const chosen=piece(ed.sel),bent=byId(ed.d.roads,ed.sel),handle=([x,y],on)=>{ctx.fillStyle=on?'#4ea1ff':'#fff';ctx.strokeStyle='#14171c';ctx.lineWidth=1.5;ctx.fillRect(x-5,y-5,10,10);ctx.strokeRect(x-5,y-5,10,10)};
  if(chosen&&chosen.type==='cross'&&!drawing)for(const k of portsOf(chosen))handle(armSpot(chosen,k),ed.mouse&&near(ed.mouse,armSpot(chosen,k))<9);
  for(const q of bent&&bent.via||[])handle(px(q),ed.mouse&&near(ed.mouse,px(q))<10);
  if(drawing&&ed.mouse){const {p,k}=ed.act.from,[a,ha]=portAt(p,k),to=portUnder(ed.mouse),m=feet(...ed.mouse),
      [b,hb]=to&&to.p!==p?portAt(to.p,to.k):[[snap(m[0]),snap(m[1])],null];line(bend(a,ha,b,hb),3,'#4ea1ff',[8,6])}
  if(ed.tool&&ed.mouse&&ed.mouse[0]>=0){const m=feet(...ed.mouse),[x,y]=px([snap(m[0]),snap(m[1])]);
    ctx.strokeStyle='#4ea1ff';ctx.lineWidth=2;ctx.strokeRect(x-11,y-11,22,22);ctx.font='12px system-ui,sans-serif';ctx.textAlign='left';ctx.textBaseline='middle';ctx.fillStyle='#e4e6ea';ctx.fillText(TYPES[ed.tool][0],x+17,y)}
  const bar=[100,500,1000,5000,10000].find(s=>s*FT*scale>60)||50000,w=bar*FT*scale;  // how big things are
  ctx.strokeStyle='#8b919c';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(W-20-w,H-18);ctx.lineTo(W-20,H-18);ctx.stroke();
  ctx.font='11px system-ui,sans-serif';ctx.textAlign='center';ctx.textBaseline='alphabetic';ctx.fillStyle='#8b919c';ctx.fillText(bar.toLocaleString()+' ft',W-20-w/2,H-24);
  if(ed.d.credit){ctx.textAlign='right';ctx.fillText('Map data © OpenStreetMap contributors',W-20,H-42)}}
// --- the panel
const outOnly=p=>{const r=joined(p.id,'0');return !!r&&(r.oneway?r.b[0]===p.id:r.kind==='ramp'&&(r.a[1]==='off'||r.b[1]==='off'))};  // an off-ramp or one-way road only leads out here
function hint(t){$('edhint').textContent=t||(ed.tool?`${TYPES[ed.tool][1]} Click the map to place it. Esc: never mind.`:
  'Click a piece above, then the map. Drag from a colored dot to another to join them with a road; let go on empty map to end it at a map edge. Roads that cross get a bridge: click it to say which is on top, or to make it an intersection or a roundabout. Click a road, then pull it anywhere to bend it; double-click a bend to take it out. Click an intersection, then drag its white squares to change its angles. Drag a piece to move it, or the map to pan. Scroll to zoom.')}
function field(label,make){const l=document.createElement('label');l.className='f';l.append(label,make);$('edprops').append(l)}
const guessed=(o,key)=>(o.guess||[]).includes(key),sure=(o,key)=>{if(guessed(o,key))o.guess=o.guess.filter(k=>k!==key)};  // what a map didn't say
function number(label,o,key,lo,hi,step,then){if(guessed(o,key))label+=' (a guess)';const i=document.createElement('input');Object.assign(i,{type:'number',min:lo,max:hi,step,value:o[key]});
  i.onchange=()=>{const v=Math.min(hi,Math.max(lo,Math.round(+i.value)||0));change(()=>{o[key]=v;sure(o,key);if(then)then(v)})};field(label,i)}
function choose(label,o,key,opts,then){if(guessed(o,key))label+=' (a guess)';const s=document.createElement('select');for(const [v,t] of opts)s.add(new Option(t,v));s.value=o[key];
  s.onchange=()=>{const v=typeof o[key]==='number'?+s.value:s.value;change(()=>{o[key]=v;sure(o,key);if(then)then(v)})};field(label,s)}
function act(label,f){const b=document.createElement('button');b.textContent=label;b.onclick=f;$('edprops').lastChild.append(b)}
function buttons(){const d=document.createElement('div');d.className='row';$('edprops').append(d)}
function note(t){const d=document.createElement('div');d.className='muted';d.textContent=t;$('edprops').append(d)}
function note2(t){const d=document.createElement('div');d.className='muted';d.textContent=t;$('edproblems').append(d)}
function panel(){
  for(const b of $('edtools').children)b.setAttribute('aria-pressed',b.dataset.type===ed.tool);
  $('edundo').disabled=!ed.undo.length;hint();
  const box=$('edprops'),p=piece(ed.sel),r=byId(ed.d.roads,ed.sel);box.textContent='';
  if(p||r){const h=document.createElement('h2');h.textContent='Selected: '+(p?TYPES[p.type][0].toLowerCase():(r.name?r.name+', ':'')+{street:'street',highway:'highway',ramp:'ramp'}[r.kind]);box.append(h)}
  if(p){
    if(p.type==='edge'){if(outOnly(p))note('The road here only leads out, so no traffic comes in.');else number('Vehicles an hour coming in',p,'vph',0,9000,50);
      number('How popular to go to (0-100)',p,'popular',0,100,5);
      note('Popularity is compared with the other map edges: one set to 80 gets eight times the traffic of one set to 10.')}
    if(p.type==='cross')choose('Who goes when',p,'control',[['lights','Traffic lights'],['all','All-way stop'],['ns',square(p)?'North-south stops':'All but east-west stop'],['ew','East-west stops']]);
    if(p.type==='cross'){const has=portsOf(p).filter(k=>joined(p.id,k)).length,s=document.createElement('select');for(let n=Math.max(2,has);n<=6;n++)s.add(new Option(n,n));
      s.value=p.arms.length;s.onchange=()=>{const n=+s.value;change(()=>setArms(p,n))};field('Places for roads to join',s)}
    if(p.type==='round'){choose('Lanes round the circle',p,'ring',[[1,'One'],[2,'Two']]);number('Across the circle, feet',p,'diameter',120,400,10);
      note(p.ring===2?'As US ones are marked: traffic in the outside lane must leave at the next road. Where a road out has only one lane, the two lanes merge into it.':
        'Where a road has more than one lane coming in, only the right-hand lane goes in. The others end there.')}
    if(p.type==='bridge')choose('On top',p,'over',[[0,'East-west road'],[1,'North-south road']]);
    if(ramps(p)){const D4=['east','north','west','south'],o=(p.dir+2)%4;
      choose(p.type==='on'?'On-ramp is for traffic going':'Off-ramp is for traffic going',p,'dir',[0,1,2,3].map(k=>[p.type==='on'?(k+2)%4:k,D4[k]]));
      if(p.type==='pair')note(`The on-ramp is for traffic going ${D4[o]}.`);
      if(p.type!=='off')number('Merge lane, feet',p,'merge',200,2000,100)}
    buttons();if(ramps(p))act('Turn (R)',turn);if(p.type==='cross'){act('Straighten its roads',()=>change(()=>aim(p)));act('Make it a roundabout',()=>change(()=>{const arms=p.arms,used=[];
      const dots=arms.map((a,k)=>{if(!joined(p.id,String(k)))return null;const d=PORTS.round.filter(j=>!used.includes(j)).sort((i,j)=>apart(i*45,a)-apart(j*45,a))[0];used.push(d);return d});
      delete p.control;delete p.arms;Object.assign(p,{type:'round',diameter:180,ring:2});
      for(const s of ed.d.roads)for(const e of [s.a,s.b])if(e[0]===p.id)e[1]=dots[e[1]]}))}act('Delete',remove)}
  if(r){
    const all=wholeRoad(r),ports=[r.a[1],r.b[1]];
    if(r.kind!=='ramp'&&!all.some(s=>[s.a[1],s.b[1]].some(k=>k==='inner'||k==='outer')))choose('Kind of road',r,'kind',[['street','Street'],['highway','Highway']],v=>all.forEach(s=>s.kind=v));
    if(canOneWay(r)&&all.every(canOneWay)){const s=document.createElement('select');s.add(new Option('Both ways','two'));s.add(new Option('One way','one'));s.value=r.oneway?'one':'two';
      s.onchange=()=>{const one=s.value==='one';change(()=>oneWayAll(r,all,one))};field('Traffic goes',s)}
    if(r.kind!=='ramp')choose(r.oneway?'Lanes':'Lanes each way',r,'lanes',[1,2,3,4].map(n=>[n,n]),v=>all.forEach(s=>{s.lanes=v;sure(s,'lanes')}));
    else if(!ports.includes('on'))choose('Lanes at the end of the ramp',r,'lanes',[1,2,3].map(n=>[n,n]));
    number('Speed limit, mph',r,'mph',10,80,5);
    if(ed.notes[r.id])note(`Its bend is too tight for that: drivers will slow to about ${ed.notes[r.id]} mph there.`);
    buttons();if(r.oneway)act('Turn it round',()=>change(()=>all.forEach(flip)));if((r.via||[]).length)act('Take out its bends',()=>change(()=>r.via=[]));if(all.length>1&&all.some(s=>s.mph!==r.mph))act('Same speed all along',()=>change(()=>all.forEach(s=>s.mph=r.mph)));act('Delete',remove)}
  for(const c of crossings()){
    if(c.key===ed.sel){const h=document.createElement('h2');h.textContent='Selected: bridge';box.append(h);
      crossField('On top',c,[c.flat,c.flat===c.top?c.low:c.top].map(id=>[id,crossName(c,id)]));note('The road on top is shown in blue. R swaps them.')}
    else if(r&&(c.top===r.id||c.low===r.id)){const o=c.top===r.id?c.low:c.top;
      crossField(`Where it crosses the ${crossName(c,o).toLowerCase()}`,c,[[r.id,'This road on top'],[o,'This road underneath']])}}
  const todo=ed.problems.filter(q=>q.todo),wrong=ed.problems.filter(q=>!q.todo),n=wrong.length;
  $('edstate').textContent=n?`To fix before it can run (${n})`:todo.length?'Not finished yet':'Ready to run';$('edrun').disabled=!!ed.problems.length;
  $('edproblems').textContent='';
  if(todo.length&&!wrong.length)note2(`${todo.length===1?'One thing still needs':todo.length+' things still need'} a road. For example:`);
  for(const q of wrong.length?wrong:todo.slice(0,1)){const b=document.createElement(q.on?'button':'div');b.textContent=q.text;if(q.on&&!q.todo)b.className='bad';
    if(q.on)b.onclick=()=>{ed.sel=q.on;const s=piece(q.on),t=byId(ed.d.roads,q.on),c=s?[s.x,s.y]:t&&roadPoints(t)[Math.floor(roadPoints(t).length/2)];if(c){cx=c[0]*FT;cy=c[1]*FT}panel()};
    $('edproblems').append(b)}
  const known=ed.saved.some(s=>s.name===ed.d.name.trim());
  $('edsave').textContent=ed.sure?'Replace the saved one?':'Save';$('edsave').disabled=!ed.d.name.trim();
  $('edsave').onclick=async()=>{
    if(known&&ed.from!==ed.d.name.trim()&&!ed.sure){ed.sure=true;panel();return}
    try{const s=await post('/save',{design:ed.d});ed.sure=false;if(s.ok){ed.saved=s.designs;ed.from=ed.d.name=s.name;$('edname').value=s.name}
      list();panel();$('edsaved').textContent=s.ok?`Saved as "${s.name}".`:'That name won\'t work as a file name. Use letters and numbers.'}catch(e){lost()}}}
function list(){const s=$('edload');s.textContent='';s.add(new Option(ed.saved.length?'Load a saved design…':'No saved designs yet',''));ed.saved.forEach((d,i)=>s.add(new Option(d.name,i)))}
$('edload').onchange=()=>{const d=ed.saved[$('edload').value];$('edload').value='';if(!d)return;
  remember();ed.d=JSON.parse(JSON.stringify(d));ed.from=d.name;ed.sel=ed.tool=null;$('edname').value=d.name;$('edsaved').textContent='';changed();fit()};
$('edname').oninput=()=>{ed.d.name=$('edname').value;$('edsaved').textContent='';changed()};
$('ednew').onclick=()=>{change(()=>{ed.d={name:'',pieces:[],roads:[],over:[]};ed.sel=null;ed.from=''});$('edname').value='';$('edsaved').textContent='';fit()};
$('edundo').onclick=undo;
$('edmap').onclick=()=>$('edfile').click();
$('edfile').onchange=async()=>{const f=$('edfile').files[0],say=t=>{$('edcame').textContent='';for(const s of t){const d=document.createElement('p');d.textContent=s;$('edcame').append(d)}};$('edfile').value='';if(!f)return;
  if(f.size>30e6)return say(['That file is too big. Export a smaller area.']);
  say(['Reading the map…']);$('edmap').disabled=true;
  try{const r=await post('/import',{map:await f.text(),bigger:!!$('edwhich').value});if(!ed.on)return;if(r.error)return say([r.error]);
    remember();ed.d=r.design;ed.from='';ed.sel=ed.tool=null;ed.d.name=f.name.replace(/\.[^.]*$/,'').slice(0,60);$('edname').value=ed.d.name;$('edsaved').textContent='';changed();fit();
    say([...r.say,'An orange ? is an intersection whose lights or stop signs are a guess.','Undo brings back what you had before.'])}
  catch(e){say(['The map couldn\'t be read.'])}finally{$('edmap').disabled=false}};
$('edsnap').onchange=()=>{SNAP=+$('edsnap').value;$('edsnap').blur()};
for(const [t,[label,about]] of Object.entries(TYPES)){const b=document.createElement('button');b.textContent=label;b.title=about;b.dataset.type=t;
  b.onclick=()=>{ed.tool=ed.tool===t?null:t;panel()};$('edtools').append(b)}
function fit(){  // show the whole design
  const pts=[...ed.d.roads.flatMap(roadPoints),...ed.d.pieces.flatMap(p=>[[p.x,p.y],...portsOf(p).map(k=>portAt(p,k)[0])])];
  if(!pts.length)pts.push([-3000,-2000],[3000,2000]);
  const xs=pts.map(q=>q[0]*FT),ys=pts.map(q=>q[1]*FT),a=Math.min(...xs),b=Math.max(...xs),c=Math.min(...ys),d=Math.max(...ys);
  scale=Math.min((W-120)/(b-a+100),(H-120)/(d-c+100));cx=(a+b)/2;cy=(c+d)/2}
async function openEditor(){  // show the editor in place of the traffic
  startNo++;sid=null;q=[];hover=null;$('tip').hidden=true;const first=!ed.on&&!ed.seen;ed.on=ed.seen=true;
  $('runui').hidden=true;$('edui').hidden=false;
  if(first){try{const d=JSON.parse(localStorage.getItem('traffic-design'));if(d&&d.pieces&&d.roads){for(const p of d.pieces)if(p.type==='cross'&&!p.arms)p.arms=[0,90,180,270];ed.d=d}}  // (from before there were angles)
    catch(e){}$('edname').value=ed.d.name;
    try{ed.saved=(await post('/designs',{})).designs;ed.from=ed.saved.some(s=>s.name===ed.d.name)?ed.d.name:''}catch(e){lost()}list()}
  if(ed.on){changed();fit()}}
function closeEditor(){ed.on=false;ed.act=ed.tool=null;$('edui').hidden=true;$('runui').hidden=false;$('edit').hidden=layout()!==4;cv.style.cursor='grab'}
$('edrun').onclick=()=>{barriers=[];dials={};closeEditor();start()};
$('edit').onclick=openEditor;
"""
