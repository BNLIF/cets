/* #219: the 3D installation map — a schematic model of the FD-VD cryostat (to scale from the 2024 installation
   document), every drawn component a named position, each kind of position linked to an HWDB component type.
   Ported from the mock-up (.idea/spike/install-mock/map.html). The scene is built in code below; it becomes a
   data file when a second drawing needs the viewer. Page data: #im-data (explore_installation_map_view).
   #247: on a type with a catalogue of Detector Positions (D.dp) a kind that is one of its families (fam) calls its
   drawn positions by the catalogue's names — looked up by the codes the drawing knows (row, column, wall…), never
   built here — and takes the family's component types and the items of the who-is-where table (D.dp.held). A drawn
   place may hold several positions (a bottom CRP its two halves, a PD string its eight modules). The kinds that
   are no family (DAQ racks, the HV extender), and every kind on a type without a catalogue, keep names and links
   of their own, as before.
   #245: a catalogue with the voxel family (VOX, any item, many to a voxel — D.dp.many) has a grid to switch on:
   the cryostat cut by the CRPs' rows and columns and into the family's levels, a voxel a position like the others. */
(function(){
"use strict";
var D=JSON.parse(document.getElementById("im-data").textContent);
var $=function(id){return document.getElementById("im-"+id)};
var STEPS=["DAQ in the barracks","BDE, PD and HV roof equipment","TDE chimneys and readout crates","Set up and clean","HV extender and feedthrough","Wall and roof services","CRP support structures","Top CRPs","Cathodes","Field cage walls","Bottom CRPs, rows 1 to 19","West end wall, top rows","Bottom CRPs, row 20","West end wall, bottom row","Close the TCO"];
var DESC=["Commercial DAQ equipment goes into 16 racks in the DAQ barracks.", "Rack modules go onto the detector mezzanine. A gantry cart sets 40 vacuum crosses on the roof penetrations; each is leak tested.", "105 chimneys are lowered through the roof at the corners of the CRPs. Crates and blades follow before CRP installation starts.", "Greyroom in operation, TCO hoisting beam in, scissor lifts in, cryostat cleaned.", "The extender hangs from a roof penetration on the east wall. The feedthrough is lowered through the roof and leak checked.", "44 strings of X-ARAPUCA modules, BDE cable trays at the 40 feedthroughs, cable trays for the top CRPs below the chimneys.", "Each stainless support structure is bolted together on the floor, winched up, shimmed and surveyed.", "Two half-size CRUs are joined into a CRP, raised on a lift table, cabled, then linked to its support structure.", "Cathode modules with their X-ARAPUCAs are raised in pairs, get their PD fibres and meshes, then hang at the drift gap.", "Each support beam is raised in stages while 8 modules are hung beneath it. East end wall first, then north and south.", "Row by row: lift the false floor, lay out cables, set the CRP on the truss, connect, test, lower onto the membrane floor.", "The TCO beam comes out. The top three rows of west end wall modules are lifted onto the installation cart and hung.", "The north and south CRPs go in whole. The last two are placed as half-size CRUs.", "The last four modules are carried by hand into the 700 mm gap and bolted on.", "Clean, install the bottom purity monitor, remove ramp and ladders, close the manholes."];
var N=STEPS.length, END=0.9999, STEP_SEC=4;
/* the plan's own words for a step, when the plan has that step number */
function stepName(i){ var s=D.steps[i+1]; return (s&&s.name)||STEPS[i]; }
function stepDesc(i){ var s=D.steps[i+1]; return s?s.note:DESC[i]; }
/* kinds of displayed position; a kind's type is its link (D.links) */
var KINDS=[
 {id:"daq",name:"DAQ rack"},{id:"cross",name:"BDE/PD vacuum cross",fam:"BPP"},{id:"chim",name:"TDE chimney",fam:"TEP"},{id:"hv",name:"HV extender"},
 {id:"pds",name:"Membrane PD string",fam:"PDW"},{id:"sst",name:"CRP support structure",fam:"SST"},{id:"tcrp",name:"Top CRP",fam:"TCRP"},{id:"cath",name:"Cathode module",fam:"CAT"},
 {id:"fc",name:"Field cage module",fam:"FCM"},{id:"bcrp",name:"Bottom CRP",fam:"BCRU"},{id:"bcru",name:"Bottom CRU (half CRP)",fam:"BCRU"}
];
var DP=D.dp, HELD=DP?DP.held:{}, MANY=DP?(DP.many||{}):{};   /* #247: the catalogue's families and who is where; null on a type without one */
if(DP&&DP.families.VOX&&DP.families.VOX.many) KINDS.push({id:"vox",name:"Voxel",fam:"VOX",many:true});
var KBY={}; KINDS.forEach(function(k){ KBY[k.id]=k; k.pos=[]; k.dp=(DP&&k.fam&&DP.families[k.fam])||null; k.type=k.dp?"":(D.links[k.id]||""); });
var ITEMS={}, statusNote="reading HWDB…";   /* type id → {position name: part id}, the page's status read for the kinds with a link of their own */
function typeName(id){ return D.names[id]||""; }
function typesOf(k){ return k.dp?k.dp.types:(k.type?[k.type]:[]); }

var POS=[], COL=["NN","NC","SC","SS"];
function common(a){ var s=a[0],i; a.forEach(function(x){ for(i=0;i<s.length&&s.charAt(i)===x.charAt(i);i++){} s=s.slice(0,i); }); return s; }
/* a drawn position; picks are its codes in the family's field order — all of them, or the leading ones of a place holding several positions */
function pos(kind,name,step,c,picks){ var k=KBY[kind], p={i:POS.length,name:name,kind:kind,step:step,c:c,n:k.pos.length,ids:null};
  if(k.dp&&picks){ var pk=picks.join("|"), ids=[], key; for(key in k.dp.index) if(key===pk||key.indexOf(pk+"|")===0) ids.push(k.dp.index[key]);
    if(ids.length){ p.ids=ids; p.name=ids.length===1?ids[0]:common(ids)+"…"; } }
  POS.push(p); k.pos.push(p); return p.i; }
function pad(n){ return (n<10?"0":"")+n; }
/* the item at each of the position's names ("" for none) */
function pidsOf(p){ if(KBY[p.kind].many) return MANY[p.ids[0]]||[]; if(p.ids) return p.ids.map(function(id){ return HELD[id]||""; }); var t=KBY[p.kind].type; return [(t&&ITEMS[t]&&ITEMS[t][p.name])||""]; }
function stOf(p){ var a=pidsOf(p), n=a.filter(Boolean).length; if(KBY[p.kind].many) return n?"inst":"pend"; return !n?"pend":n===a.length?"inst":"part"; }
var STL={inst:"Installed",pend:"Pending",part:"Part installed"};
function nItems(n){ return n+" item"+(n===1?"":"s"); }

var mode="status", sel=-1, T=0, cur=-1, playing=false, stopAt=END, dirty=true, openKind={}, pickKind="", pickType="";
var reduce=window.matchMedia&&matchMedia("(prefers-reduced-motion: reduce)").matches;

/* ---------- step bar ---------- */
var chips=[];
STEPS.forEach(function(s,i){ var b=document.createElement("button"); b.type="button"; b.className="im-chip"; b.textContent=String(i+1); b.title=stepName(i);
  b.setAttribute("role","listitem"); b.setAttribute("aria-label","Step "+(i+1)+": "+stepName(i));
  b.addEventListener("click",function(){ setMode("plan"); goStep(i); }); $("chips").appendChild(b); chips.push(b); });
function goStep(i){ if(reduce){ T=i+END; playing=false; } else { T=i; stopAt=i+END; playing=true; } dirty=true; syncPlay(); }
/* transport: Play runs on through the steps from where the view is, Previous / Next replay one step */
function syncPlay(){ $("play").textContent=playing?"Pause":(T>=N-1+END-1e-6?"Replay":"Play"); }
$("play").addEventListener("click",function(){ setMode("plan");
  if(playing) playing=false; else { if(T>=N-1+END-1e-6) T=0; stopAt=N-1+END; playing=true; }
  dirty=true; syncPlay(); });
$("prev").addEventListener("click",function(){ setMode("plan"); goStep(Math.max(0,cur-1)); });
$("next").addEventListener("click",function(){ setMode("plan"); goStep(Math.min(N-1,cur+1)); });
function showCap(){
  if(mode==="status"){
    var c={inst:0,part:0,pend:0}; POS.forEach(function(p){ if(!KBY[p.kind].many) c[stOf(p)]++; });
    $("cap").innerHTML='<div class="im-legend"><span><i class="im-sw" style="background:var(--good)"></i>Installed '+c.inst+'</span>'+(DP?'<span><i class="im-sw" style="background:var(--im-part)"></i>Part installed '+c.part+'</span>':"")+'<span><i class="im-sw" style="background:var(--surface-2)"></i>Pending '+c.pend+'</span><span><i class="im-sw" style="background:var(--im-pick)"></i>Selected</span>'+(statusNote?'<span class="im-none">'+esc(statusNote)+"</span>":"")+"</div>";
    chips.forEach(function(ch){ ch.classList.remove("done"); ch.removeAttribute("aria-current"); });
  } else {
    $("cap").innerHTML="<b>Step "+(cur+1)+" · "+esc(stepName(cur))+'</b> · <a href="'+D.plan_url+"#step-"+(cur+1)+'">steps table</a><div class="im-desc">'+esc(stepDesc(cur))+"</div>";
    chips.forEach(function(ch,k){ ch.classList.toggle("done",k<cur); if(k===cur)ch.setAttribute("aria-current","step"); else ch.removeAttribute("aria-current"); });
  }
}
function setMode(m){ if(mode===m)return; mode=m; $("plan").setAttribute("aria-pressed",String(m==="plan")); $("status").setAttribute("aria-pressed",String(m==="status"));
  if(m==="status"){ playing=false; syncPlay(); goal=view(SVIEW); } else if(cur>=0) goal=view(VIEWS[cur]);
  dirty=true; showCap(); }
$("plan").addEventListener("click",function(){ setMode("plan"); goStep(Math.max(0,cur)); });
$("status").addEventListener("click",function(){ setMode("status"); });
function esc(s){ return String(s).replace(/[&<>"]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]}); }

if(!window.THREE){ $("nogl").hidden=false; $("nogl").textContent="The 3D library failed to load."; return; }
var canvas=$("gl"), stage=$("stage"), renderer;
try{ renderer=new THREE.WebGLRenderer({canvas:canvas,antialias:true}); }catch(e){ $("nogl").hidden=false; return; }
renderer.setPixelRatio(Math.min(2,window.devicePixelRatio||1));
renderer.setClearColor(0xfbf8f1,1);

/* ---------- scene (schematic, to scale from the 2024 installation plan) ---------- */
var L=62,W=15.1,H=14,hx=L/2,hz=W/2,DEG=Math.PI/180;
var scene=new THREE.Scene(), camera=new THREE.PerspectiveCamera(35,1,0.5,600);
scene.add(new THREE.HemisphereLight(0xffffff,0x9a9488,0.95));
var sun=new THREE.DirectionalLight(0xffffff,0.55); sun.position.set(40,80,50); scene.add(sun);
var BOX=new THREE.BoxGeometry(1,1,1), CYL=new THREE.CylinderGeometry(1,1,1,18);
function mat(c,o){ return new THREE.MeshStandardMaterial(Object.assign({color:c,roughness:.7,metalness:.1},o||{})); }
function box(sx,sy,sz,x,y,z,m){ var b=new THREE.Mesh(BOX,m); b.scale.set(sx,sy,sz); b.position.set(x,y,z); scene.add(b); return b; }
var shellC=0xb5ad9c, mN=mat(shellC), mS=mat(shellC), mE=mat(shellC), mWw=mat(shellC), mRoof=mat(0xbdb6a6);
box(L+1.6,0.3,W+1.6,0,-0.15,0,mat(0xc8c1b0));
box(L,H,0.8,0,H/2,-(hz+0.4),mN); box(L,H,0.8,0,H/2,(hz+0.4),mS); box(0.8,H,W+1.6,hx+0.4,H/2,0,mE);
var TW=1.8,TH=8;
box(0.8,H,(hz+0.8-TW),-(hx+0.4),H/2,-(TW+(hz+0.8-TW)/2),mWw);
box(0.8,H,(hz+0.8-TW),-(hx+0.4),H/2,(TW+(hz+0.8-TW)/2),mWw);
box(0.8,H-TH,2*TW,-(hx+0.4),TH+(H-TH)/2,0,mWw);
box(L+1.6,1,W+1.6,0,H+0.5,0,mRoof);
var edgeMat=new THREE.LineBasicMaterial({color:0x1c1812,transparent:true,opacity:.4});
var outline=new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(L+1.6,H+1,W+1.6)),edgeMat); outline.position.set(0,(H+1)/2,0); scene.add(outline);
box(44.5,0.2,3.4,0.25,H+0.9,-(hz+0.8+1.7),mat(0xa39c8c));
var barracks=new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(9.4,3.4,6.4)),edgeMat); barracks.position.set(39.2,1.7,0); scene.add(barracks);
var greyroom=new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(15.2,9,14)),edgeMat); greyroom.position.set(-39.4,4.5,0); scene.add(greyroom);
var beam=box(10,0.35,0.35,-31,7.5,0,mat(0xd8a21c));   /* TCO hoisting beam, steps 4 to 11 */
var jib=new THREE.Group();   /* jib crane at the TCO, steps 13 and 14 */
(function(){ var m=mat(0xd8a21c),a=new THREE.Mesh(BOX,m); a.scale.set(5.5,.25,.25); a.position.set(-30.4,7.2,1.2); jib.add(a);
  var q=new THREE.Mesh(BOX,m); q.scale.set(.3,7.2,.3); q.position.set(-33,3.6,1.2); jib.add(q); scene.add(jib); })();
var tco=box(0.8,TH,2*TW,-(hx+0.4),TH/2,0,mat(0x8f8878));
var argon=new THREE.Mesh(BOX,new THREE.MeshBasicMaterial({color:0x6fb4ea,transparent:true,opacity:.26,depthWrite:false})); scene.add(argon);

var groups=[];
function group(geo,base,m){ var g={geo:geo,base:new THREE.Color(base),mat:m||mat(0xffffff),specs:[]}; groups.push(g); return g; }
function add(g,o){ var s={p:[0,0,0],f:[0,0,0],t0:-1,t1:-0.5,out:1e9,step:-1,ry:0,rz:0,s:[1,1,1],pos:-1}; for(var k in o)s[k]=o[k]; g.specs.push(s); return s; }
function seq(k,a,b,i,n,mul){ var sp=(b-a)/n,t0=k+a+i*sp; return [t0,Math.min(k+0.97,t0+sp*(mul||1))]; }
var stripes=(function(){ var c=document.createElement("canvas"); c.width=4; c.height=64; var x=c.getContext("2d");
  for(var i=0;i<16;i++){ x.fillStyle=i%2?"#9a9488":"#f0ece2"; x.fillRect(0,i*4,4,4); }
  var t=new THREE.CanvasTexture(c); t.magFilter=THREE.NearestFilter; return t; })();
var gRack=group(BOX,0x2f5fa8), gSteel=group(CYL,0xb9c2c7), gChim=group(CYL,0xa8b2b8), gCrate=group(BOX,0x2c333a),
    gLift=group(BOX,0xe0b422), gHV=group(CYL,0xd5d9dc), gRod=group(CYL,0x7d878d), gPD=group(BOX,0x2f9ac4), gCable=group(BOX,0x8a6fb0), gTray=group(BOX,0x8a9197),
    gSST=group(BOX,0x9aa4aa), gCham=group(CYL,0x77838a), gCRP=group(BOX,0x4f9d72), gCath=group(BOX,0x3d434b), gFloor=group(BOX,0xcdb48e);
function fcMat(){ return mat(0xffffff,{map:stripes,metalness:.3,roughness:.5}); }
var gFC={N:group(BOX,0xffffff,fcMat()),S:group(BOX,0xffffff,fcMat()),E:group(BOX,0xffffff,fcMat()),W:group(BOX,0xffffff,fcMat())};
var i,j,k,m,n,tt,p;
function rowX(r){ return 28.5-3*r; } function colZ(c){ return -5.0625+3.375*c; }
for(i=0;i<16;i++){ tt=seq(0,.1,.85,i,16,1.5); var dp=[35.7+(i%8)*1.0,1.05,i<8?-1.3:1.3];
  add(gRack,{p:dp,s:[.8,2.1,.9],f:[0,3,0],t0:tt[0],t1:tt[1],step:0,pos:pos("daq","DAQ-"+pad(i+1),0,dp)}); }
for(i=0;i<30;i++){ k=i<18?1:2; tt=i<18?seq(1,.02,.14,i,18,2):seq(2,.02,.08,i-18,12,2);
  add(gRack,{p:[-20+i*1.4,H+2.05,-(hz+0.8+1.9)],s:[.8,2.1,.9],f:[0,2.5,0],t0:tt[0],t1:tt[1],step:k}); }
for(i=0;i<20;i++)for(j=0;j<2;j++){ var sg=j?1:-1; tt=seq(1,.16,.92,i*2+j,40,1.6); var cp=[rowX(i),H+1.65,sg*7.0];
  p=pos("cross","XC-"+(j?"S":"N")+pad(i+1),1,cp,[pad(i+1),j?"S":"N"]);
  add(gSteel,{p:cp,s:[.22,1.3,.22],f:[0,5,0],t0:tt[0],t1:tt[1],step:1,pos:p});
  add(gSteel,{p:[rowX(i),H+1.75,sg*7.0],s:[.18,1.15,.18],rz:90*DEG,f:[0,5,0],t0:tt[0],t1:tt[1],step:1,pos:p}); }
for(k=0;k<21;k++)for(m=0;m<5;m++){ n=k*5+m; var cx=30-3*k,cz=-6.75+3.375*m,r=(m===0||m===4)?.2:.3;
  tt=seq(2,.09,.7,n,105,3);
  add(gChim,{p:[cx,H+0.6,cz],s:[r,2.6,r],f:[0,6,0],t0:tt[0],t1:tt[1],step:2,pos:pos("chim","CH-"+pad(k+1)+"-"+(m+1),2,[cx,H+0.6,cz],[pad(k+1),["NN","NC","CC","SC","SS"][m]])});
  tt=seq(2,.72,.94,n,105,3);
  add(gCrate,{p:[cx+0.62,H+1.18,cz],s:[.5,.35,.4],f:[0,1.5,0],t0:tt[0],t1:tt[1],step:2});
  var tx=5.05+(30-cx)/60*0.78;
  add(gTray,{p:[cx,13.95,cz],s:[2.4,.05,.28],f:[0,-1.5,0],t0:tx+.04,t1:tx+.12,step:5});
}
[-1,1].forEach(function(sg){   /* step 4: scissor lifts, working until the top CRPs hang */
  add(gLift,{p:[0,0.95,0],s:[2.2,.9,1.2],t0:3.1,t1:3.11,out:6.02,step:3,lift:sg});
  add(gLift,{p:[0,5.4,0],s:[.25,8,.25],t0:3.1,t1:3.11,out:6.02,step:3,lift:sg});
  add(gLift,{p:[0,9.5,0],s:[2.2,.15,1.2],t0:3.1,t1:3.11,out:6.02,step:3,lift:sg}); });
p=pos("hv","HV extender",4,[30.65,8,0]);
add(gHV,{p:[30.65,10.4,0],s:[.22,7,.22],f:[0,-7,0],t0:4.12,t1:4.55,step:4,pos:p});
add(gHV,{p:[30.65,6.85,0],s:[.42,.3,.42],f:[0,-7,0],t0:4.12,t1:4.55,step:4,pos:p});
add(gHV,{p:[30.65,H+1.3,0],s:[.16,3.4,.16],f:[0,5,0],t0:4.6,t1:4.9,step:4,pos:p});
var pdY=[12.6,11.8,11.0,10.2,3.8,3.0,2.2,1.4];
function pdString(x,z,ry,t0,name,picks){ var q=pos("pds",name,5,[x,7,z],picks);
  add(gRod,{p:[x,7,z],s:[.035,13.2,.035],f:[0,-1,0],t0:t0,t1:t0+.08,step:5,pos:q});
  pdY.forEach(function(y){ add(gPD,{p:[x-(ry?(x>0?.08:-.08):0),y,z-(ry?0:(z>0?.08:-.08))],s:[.62,.62,.07],ry:ry,f:[0,-1,0],t0:t0+.02,t1:t0+.1,step:5,pos:q}); }); }
pdString(30.85,-3.4,90*DEG,5.02,"PDS-E1",["00","N"]); pdString(30.85,3.4,90*DEG,5.03,"PDS-E2",["00","S"]);
for(i=0;i<20;i++)[-1,1].forEach(function(sg){ var x=rowX(i),tx=5.05+(30-x)/60*0.78;
  pdString(x+0.9,sg*7.38,0,tx,"PDS-"+(sg>0?"S":"N")+pad(i+1),[pad(i+1),sg>0?"S":"N"]);
  add(gCable,{p:[x-0.9,6.85,sg*7.42],s:[.5,13.3,.05],grow:1,t0:tx+.02,t1:tx+.12,step:5});
  add(gCable,{p:[x-0.9,0.1,sg*3.9],s:[.4,.06,7.0],t0:tx+.1,t1:tx+.12,step:5}); });
pdString(-30.85,-3.4,90*DEG,5.87,"PDS-W1",["21","N"]); pdString(-30.85,3.4,90*DEG,5.88,"PDS-W2",["21","S"]);
var sx=[[28.5,3],[22.5,9],[13.5,9],[4.5,9],[-4.5,9],[-13.5,9],[-22.5,9],[-28.5,3]];
sx.forEach(function(e,a){ [-1,1].forEach(function(sg,b){ n=a*2+b; var z=sg*3.375;
  [-1,1].forEach(function(u){[-1,1].forEach(function(v){ tt=seq(6,.02,.11,n,16,2);
    add(gCham,{p:[e[0]+u*e[1]*.33,H+1.35,z+v*2.2],s:[.28,.7,.28],f:[0,3,0],t0:tt[0],t1:tt[1],step:6}); });});
  tt=seq(6,.13,.93,n,16,1.7);
  add(gSST,{p:[e[0],13.62,z],s:[e[1]-.2,.22,6.55],f:[0,-12.4,0],t0:tt[0],t1:tt[1],step:6,pos:pos("sst","SST-"+pad(n+1),6,[e[0],13.62,z],[pad(a+1),b?"S":"N"])});
});});
function rc(i,j){ return "R"+pad(i+1)+"-C"+(j+1); }
for(i=0;i<20;i++)for(j=0;j<4;j++){ n=i*4+j;
  tt=seq(7,.03,.93,n,80,4);
  add(gCRP,{p:[rowX(i),13.36,colZ(j)],s:[2.92,.12,3.3],f:[0,-12,0],t0:tt[0],t1:tt[1],step:7,pos:pos("tcrp","TCRP "+rc(i,j),7,[rowX(i),13.36,colZ(j)],[pad(i+1),COL[j],"TP"])});
  tt=seq(8,.03,.93,Math.floor(n/2),40,3);
  add(gCath,{p:[rowX(i),6.75,colZ(j)],s:[2.92,.1,3.3],f:[0,-5.6,0],t0:tt[0],t1:tt[1],step:8,pos:pos("cath","CATH "+rc(i,j),8,[rowX(i),6.75,colZ(j)],[pad(i+1),COL[j]])});
}
var fcTop=11.65,fcH=3.2;
function fcMod(g,x,z,ry,w,row,a,b,step,name,pk){ var y=fcTop-fcH*row; add(g,{p:[x,y,z],s:[w,3.1,.07],ry:ry,t0:a,t1:b,step:step,hang:row,pos:pos("fc",name+"-"+(row+1),step,[x,y,z],pk.concat(String(row+1)))}); }
/* the catalogue's field cage: rows 01 to 10 along the long walls, two panels (E, W) each; 00 and 11 the short walls, a north and a south half of two columns (N, S) */
function fcShort(row,col){ return [row,col<2?"N":"S",col%2?"S":"N"]; }
for(var e=0;e<2;e++)for(var c=0;c<2;c++)for(r=0;r<4;r++){ var a0=9.03+e*.055; fcMod(gFC.E,30.25,colZ(e*2+c),90*DEG,3.3,r,a0,a0+.055,9,"FC-E"+(e*2+c+1),fcShort("00",e*2+c)); }
for(i=0;i<10;i++)for(c=0;c<2;c++)for(r=0;r<4;r++){ var a1=9.15+i*.078;
  fcMod(gFC.N,rowX(2*i+c),-6.95,0,2.92,r,a1,a1+.075,9,"FC-N"+pad(2*i+c+1),[pad(i+1),"N",c?"W":"E"]); fcMod(gFC.S,rowX(2*i+c),6.95,0,2.92,r,a1,a1+.075,9,"FC-S"+pad(2*i+c+1),[pad(i+1),"S",c?"W":"E"]); }
for(c=0;c<4;c++){ var a2=11.2+(c<2?0:1)*.36;
  for(r=0;r<3;r++) fcMod(gFC.W,-30.25,colZ(c),90*DEG,3.3,r,a2,a2+.34,11,"FC-W"+(c+1),fcShort("11",c));
  tt=seq(13,.1,.9,c,4,1); var wp=[-30.25,fcTop-fcH*3,colZ(c)];
  add(gFC.W,{p:wp,s:[3.3,3.1,.07],ry:90*DEG,f:[1.6,0,0],t0:tt[0],t1:tt[1],step:13,pos:pos("fc","FC-W"+(c+1)+"-4",13,wp,fcShort("11",c).concat("4"))});
}
var rowDur=.92/19; function rowT(r){ return 10.03+r*rowDur; }
for(i=0;i<20;i++) add(gFloor,{p:[rowX(i),.46,0],s:[2.98,.08,13.3],out:i<19?rowT(i):12.05,floor:1});
add(gFloor,{p:[30.5,.46,0],s:[1,.08,13.3],out:10.03,floor:1});
add(gFloor,{p:[-30.5,.46,0],s:[1,.08,13.3],out:14.05,floor:1});
for(i=0;i<19;i++)for(j=0;j<4;j++){ var b0=rowT(i)+rowDur*(.15+.2*j), bp=[rowX(i),.3,colZ(j)];
  add(gCRP,{p:bp,s:[2.92,.12,3.3],f:[-4,1.6,0],t0:b0,t1:b0+rowDur*.25,step:10,pos:pos("bcrp","BCRP "+rc(i,j),10,bp,[pad(i+1),COL[j]])}); }
[[0,12.2],[3,12.38]].forEach(function(q){ var bp=[rowX(19),.3,colZ(q[0])];
  add(gCRP,{p:bp,s:[2.92,.12,3.3],f:[-5,3,-colZ(q[0])*.8],t0:q[1],t1:q[1]+.22,step:12,pos:pos("bcrp","BCRP "+rc(19,q[0]),12,bp,[pad(20),COL[q[0]]])}); });
n=0; [1,2].forEach(function(jj){ [-.73,.73].forEach(function(dx,h){ var c0=12.62+n*.08; n++; var bp=[rowX(19)+dx,.3,colZ(jj)];
  add(gCRP,{p:bp,s:[1.44,.12,3.3],f:[-5,3,-colZ(jj)*.8],t0:c0,t1:c0+.1,step:12,pos:pos("bcru","BCRU "+rc(19,jj)+(h?"b":"a"),12,bp,[pad(20),COL[jj],h?"B1":"B2"])}); }); });   /* B1 is the east half */

/* #245: the voxels — rows and columns the CRPs', the outer ones out to the walls; levels the family's: 0 the 3 m above the roof, the others
   the cryostat in equal heights from the roof down (five put the middle one at the cathode). Drawn with the grid on alone: the lattice, the voxels of the level shown (faint), and of every level those holding an item or picked */
var VOX=KBY.vox, gridOn=false, gridLvl=0, lattice=null;
if(VOX){ (function(){
  var lv=[], key, c, l, xb=[], zb=[], yb=[], ys=[], pts=[], nIn, kIn=0;
  for(key in VOX.dp.index){ c=key.split("|")[2]; if(lv.indexOf(c)<0) lv.push(c); }
  for(i=0;i<=20;i++) xb.push(i===0?hx:i===20?-hx:30-3*i);
  for(j=0;j<=4;j++) zb.push(j===0?-hz:j===4?hz:-6.75+3.375*j);
  nIn=lv.filter(function(c){ return c!=="0"; }).length;
  lv.forEach(function(c){ var b=c==="0"?[H+4,H+1]:[H-H*kIn/nIn,H-H*(kIn+1)/nIn]; if(c!=="0") kIn++; yb.push(b);
    b.forEach(function(y){ if(ys.indexOf(y)<0) ys.push(y); }); });
  VOX.levels=lv; VOX.inside=nIn; gridLvl=lv[0]==="0"&&lv.length>1?1:0;
  /* drawn over the model, not hidden by it: the grid is a way to read the volume, and the roof's equipment would cover it */
  function over(c,o){ var g=group(BOX,c,new THREE.MeshBasicMaterial({color:0xffffff,transparent:true,opacity:o,depthWrite:false,depthTest:false})); g.over=1; return g; }
  var gSoft=over(0x6f8fc8,.2), gFull=over(0x3f8a55,.62);
  for(i=0;i<20;i++)for(j=0;j<4;j++)for(l=0;l<lv.length;l++){
    if(!VOX.dp.index[pad(i+1)+"|"+COL[j]+"|"+lv[l]]) continue;
    var ctr=[(xb[i]+xb[i+1])/2,(yb[l][0]+yb[l][1])/2,(zb[j]+zb[j+1])/2], sz=[xb[i]-xb[i+1],yb[l][0]-yb[l][1],zb[j+1]-zb[j]], sc=[sz[0]-.16,sz[1]-.16,sz[2]-.16];
    p=pos("vox","",-1,ctr,[pad(i+1),COL[j],lv[l]]); POS[p].size=sz; POS[p].lvl=l;
    add(gSoft,{p:ctr,s:sc,vox:1,pos:p}); add(gFull,{p:ctr,s:sc,vox:2,pos:p}); }
  xb.forEach(function(x){ ys.forEach(function(y){ pts.push(x,y,-hz,x,y,hz); }); zb.forEach(function(z){ yb.forEach(function(b){ pts.push(x,b[1],z,x,b[0],z); }); }); });
  zb.forEach(function(z){ ys.forEach(function(y){ pts.push(-hx,y,z,hx,y,z); }); });
  var geo=new THREE.BufferGeometry(); geo.setAttribute("position",new THREE.Float32BufferAttribute(pts,3));
  lattice=new THREE.LineSegments(geo,new THREE.LineBasicMaterial({color:0x1c1812,transparent:true,opacity:.3,depthTest:false})); lattice.renderOrder=4; lattice.visible=false; scene.add(lattice);
})(); }

var meshes=[];
groups.forEach(function(g){ g.mesh=new THREE.InstancedMesh(g.geo,g.mat,g.specs.length); g.mesh.frustumCulled=false; g.mesh.userData.g=g;
  if(g.over) g.mesh.renderOrder=5;
  for(var q=0;q<g.specs.length;q++) g.mesh.setColorAt(q,g.base); scene.add(g.mesh); meshes.push(g.mesh); });

/* ---------- camera ---------- */
var VIEWS=[[8,7,0,92,60,62],[0,14,0,80,70,46],[0,14,0,80,70,46],[-27,5,0,50,112,66],[25,8,0,42,112,72],[0,7,0,78,75,66],[0,9,0,76,75,78],[0,9,0,76,75,80],[0,7,0,74,75,78],[0,7,0,78,62,64],[0,3,0,72,75,80],[-22,7,0,56,76,70],[-22,5,0,54,76,72],[-22,6,0,56,76,70],[-20,7,0,62,116,66]];
var SVIEW=[4,7,0,84,68,64];
var cam={t:new THREE.Vector3(4,7,0),r:84,th:68*DEG,ph:64*DEG}, goal=null;
function fit(){ return Math.max(1,Math.min(2.6,1.45/camera.aspect)); }
function view(v){ return {t:new THREE.Vector3(v[0],v[1],v[2]),r:v[3]*fit(),th:v[4]*DEG,ph:v[5]*DEG}; }
function applyGoal(a){ cam.t.lerp(goal.t,a); cam.r+=(goal.r-cam.r)*a; cam.th+=(goal.th-cam.th)*a; cam.ph+=(goal.ph-cam.ph)*a; }
function placeCamera(){ var sp=Math.sin(cam.ph);
  camera.position.set(cam.t.x+cam.r*sp*Math.cos(cam.th),cam.t.y+cam.r*Math.cos(cam.ph),cam.t.z+cam.r*sp*Math.sin(cam.th)); camera.lookAt(cam.t); }
var ptrs={}, lastPinch=0, ray=new THREE.Raycaster(), ndc=new THREE.Vector2();
canvas.addEventListener("contextmenu",function(e){e.preventDefault()});
canvas.addEventListener("pointerdown",function(e){ canvas.setPointerCapture(e.pointerId); ptrs[e.pointerId]={x:e.clientX,y:e.clientY,b:e.button,sh:e.shiftKey,moved:0}; lastPinch=0; });
canvas.addEventListener("pointermove",function(e){
  var q=ptrs[e.pointerId]; if(!q)return; var dx=e.clientX-q.x,dy=e.clientY-q.y; q.x=e.clientX; q.y=e.clientY; q.moved+=Math.abs(dx)+Math.abs(dy);
  if(q.moved<5)return; goal=null;
  var ids=Object.keys(ptrs);
  if(ids.length>=2){ var a=ptrs[ids[0]],b=ptrs[ids[1]],d=Math.hypot(a.x-b.x,a.y-b.y); if(lastPinch)cam.r=Math.max(6,Math.min(260,cam.r*lastPinch/d)); lastPinch=d; return; }
  if(q.b===2||q.sh){ var s=cam.r*.0011,right=new THREE.Vector3(),up=new THREE.Vector3(); camera.matrixWorld.extractBasis(right,up,new THREE.Vector3()); cam.t.addScaledVector(right,-dx*s).addScaledVector(up,dy*s); }
  else { cam.th+=dx*.006; cam.ph=Math.max(.08,Math.min(Math.PI-.08,cam.ph-dy*.006)); }
});
function endPtr(e){ var q=ptrs[e.pointerId]; delete ptrs[e.pointerId]; lastPinch=0;
  if(q&&q.moved<5&&e.type==="pointerup"&&q.b===0){
    var rct=canvas.getBoundingClientRect(); ndc.set((e.clientX-rct.left)/rct.width*2-1,-((e.clientY-rct.top)/rct.height)*2+1);
    ray.setFromCamera(ndc,camera); var hits=ray.intersectObjects(meshes,false), found=-1;
    for(var h=0;h<hits.length;h++){ var s=hits[h].object.userData.g.specs[hits[h].instanceId]; if(s&&s.vis&&s.pos>=0&&(s.vox||found<0)){ found=s.pos; if(s.vox||!gridOn) break; } }   /* with the grid on a click is a voxel's, whatever part is in front */
    select(found,false);
  } }
canvas.addEventListener("pointerup",endPtr); canvas.addEventListener("pointercancel",endPtr);
canvas.addEventListener("wheel",function(e){ e.preventDefault(); goal=null; cam.r=Math.max(6,Math.min(260,cam.r*Math.exp(e.deltaY*.001))); },{passive:false});

/* ---------- draw ---------- */
function clamp(v,a,b){ return v<a?a:(v>b?b:v); } function ease(q){ return q*q*(3-2*q); } function lerp(a,b,q){ return a+(b-a)*clamp(q,0,1); }
function liftX(t){ return t<3.6?lerp(-35,-22,(t-3.1)/.5):t<4.05?-22:t<4.35?lerp(-22,26,(t-4.05)/.3):t<5.03?26:lerp(26,-26,(t-5.03)/.87); }
function liftZ(t){ return t<3.35?.9:lerp(.9,5.4,(t-3.35)/.25); }
var cWork=new THREE.Color(0xc9560f), cSel=new THREE.Color(0x2f55d4), cSt={inst:new THREE.Color(0x4a8a5a),part:new THREE.Color(0xa9cdb0),pend:new THREE.Color(0xe2dccb)};
var M=new THREE.Matrix4(),P=new THREE.Vector3(),Q=new THREE.Quaternion(),S=new THREE.Vector3(),E=new THREE.Euler(),ZERO=new THREE.Matrix4().makeScale(0,0,0);
function apply(){
  T=clamp(T,0,N-1+END);
  var c=Math.floor(T); if(c!==cur){ cur=c; if(mode==="plan"){ goal=view(VIEWS[c]); } showCap(); }
  var status=mode==="status";
  for(var gi=0;gi<groups.length;gi++){ var g=groups[gi],me=g.mesh;
    for(var q=0;q<g.specs.length;q++){ var s=g.specs[q],x=s.p[0],y=s.p[1],z=s.p[2],sy=s.s[1],col=g.base;
      if(s.vox){ var full=s.pos===sel||stOf(POS[s.pos])==="inst"; s.vis=gridOn&&(s.vox===2?full:!full&&POS[s.pos].lvl===gridLvl); }
      else if(status){
        s.vis=s.pos>=0||(!s.floor&&!s.lift&&s.step<=6);
        if(s.pos>=0) col=cSt[stOf(POS[s.pos])];
      } else {
        s.vis=T>s.t0&&T<s.out;
        if(s.vis){ var pr=clamp((T-s.t0)/(s.t1-s.t0),0,1),e=ease(pr);
          if(s.hang!==undefined){ var qq=pr*3; if(qq<s.hang-1e-6)s.vis=false; else y-=fcH*clamp(3-qq,0,3); }
          else if(s.grow){ sy=Math.max(.001,s.s[1]*e); y=(s.p[1]-s.s[1]/2)+sy/2; }
          else if(s.lift){ x=liftX(T); z=s.lift*liftZ(T); }
          else { x+=s.f[0]*(1-e); y+=s.f[1]*(1-e); z+=s.f[2]*(1-e); }
          if(s.step===cur) col=cWork; }
      }
      if(!s.vis){ me.setMatrixAt(q,ZERO); continue; }
      if(s.pos>=0&&s.pos===sel) col=cSel;
      P.set(x,y,z); E.set(0,s.ry,s.rz); Q.setFromEuler(E); S.set(s.s[0],sy,s.s[2]); M.compose(P,Q,S);
      me.setMatrixAt(q,M); me.setColorAt(q,col);
    }
    me.instanceMatrix.needsUpdate=true; if(me.instanceColor)me.instanceColor.needsUpdate=true;
  }
  greyroom.visible=status||T>3.04; beam.visible=!status&&T>3.25&&T<11.06; jib.visible=!status&&T>12.04&&T<14.04;
  tco.visible=!status&&T>14.2; tco.position.x=-(hx+0.4)-4*(1-ease(clamp((T-14.2)/.36,0,1)));
  var lv=status?0:13.7*clamp((T-14.62)/.36,0,1); argon.visible=lv>0; argon.scale.set(L-.05,Math.max(.01,lv),W-.05); argon.position.set(0,lv/2,0);
}
function fade(mt,on,op){ if(mt.transparent!==on){ mt.transparent=on; mt.depthWrite=!on; mt.needsUpdate=true; } mt.opacity=on?op:1; }
function cutaway(){ var c=camera.position;
  fade(mN,c.z<-hz,.1); fade(mS,c.z>hz,.1); fade(mE,c.x>hx,.1); fade(mWw,c.x<-hx,.1);
  fade(gFC.N.mat,c.z<-6.9,.2); fade(gFC.S.mat,c.z>6.9,.2); fade(gFC.E.mat,c.x>30.2,.2); fade(gFC.W.mat,c.x<-30.2,.2);
  var see=roofUser===null?(mode==="status"||cur>=3):roofUser;
  if(see!==roofSee){ roofSee=see; $("roof").setAttribute("aria-pressed",String(see)); }
  fade(mRoof,see,.13); }
/* the grid's switch and its levels; a voxel picked from the list or the address switches it on at its level */
function setGrid(on,l){ if(!VOX)return; gridOn=on; if(l!==undefined) gridLvl=l; lattice.visible=on; dirty=true;
  $("vox").setAttribute("aria-pressed",String(on)); $("lvls").hidden=!on;
  [].forEach.call($("lvls").querySelectorAll("button"),function(b,q){ b.setAttribute("aria-pressed",String(q===gridLvl)); });
  if(!on&&sel>=0&&KBY[POS[sel].kind].many) select(-1,false); }
function lvlSay(c,q){ var k=q-(VOX.levels[0]==="0"?1:0), n=VOX.inside; return c==="0"?" · above the roof":k===0?" · top":k===n-1?" · bottom":n%2&&k===(n-1)/2?" · middle":""; }
if(VOX){ $("grid").hidden=false;
  $("lvls").innerHTML='<span class="im-note">Level</span>'+VOX.levels.map(function(c,q){ return '<button type="button" class="btn btn-sm" data-l="'+q+'" aria-pressed="false" title="Level '+esc(c)+lvlSay(c,q)+'">'+esc(c)+"</button>"; }).join("");
  $("vox").addEventListener("click",function(){ setGrid(!gridOn); });
  $("lvls").addEventListener("click",function(e){ var b=e.target.closest("button"); if(b) setGrid(true,+b.dataset.l); }); }
var roofUser=null, roofSee=null;
$("roof").addEventListener("click",function(){ roofUser=!roofSee; });
var cw=0,ch=0;
function resize(){ var w=stage.clientWidth,h=stage.clientHeight; if(!w||!h||(w===cw&&h===ch))return; var first=!cw; cw=w; ch=h;
  renderer.setSize(w,h,false); camera.aspect=w/h; camera.updateProjectionMatrix(); if(first){ goal=view(SVIEW); applyGoal(1); goal=null; if(startSel>=0) select(startSel,true); } }
var last=null;
function frame(now){ var dt=last===null?0:Math.min(.1,(now-last)/1000); last=now; resize();
  if(playing){ T+=dt/STEP_SEC; if(T>=stopAt){ T=stopAt; playing=false; syncPlay(); } dirty=true; }
  if(dirty){ apply(); dirty=false; }
  if(goal){ if(reduce){ applyGoal(1); goal=null; } else { applyGoal(1-Math.exp(-dt*2.6)); if(Math.abs(goal.r-cam.r)<.02&&Math.abs(goal.th-cam.th)<.001&&goal.t.distanceTo(cam.t)<.02)goal=null; } }
  placeCamera(); camera.updateMatrixWorld(); cutaway(); renderer.render(scene,camera); requestAnimationFrame(frame); }

/* ---------- side panel ---------- */
function select(i,fly){ sel=i; dirty=true;
  if(i>=0&&KBY[POS[i].kind].many) setGrid(true,POS[i].lvl);
  if(i>=0){ var p=POS[i]; openKind[p.kind]=true; if(fly) goal={t:new THREE.Vector3(p.c[0],p.c[1],p.c[2]),r:(p.size?58:30)*fit(),th:cam.th,ph:cam.ph}; }
  renderSel(); renderKinds();
  if(i>=0&&!fly){ var el=document.querySelector('.im-plist button[aria-current="true"]'); if(el&&el.scrollIntoView) el.scrollIntoView({block:"nearest"}); } }
function typeLink(t){ return '<a class="im-tid" href="'+D.type_url+t+'">'+t+"</a> "+esc(typeName(t)); }
function itemLink(pid){ return '<a class="im-tid" href="'+D.part_url.replace("X00000000000-00000",pid)+'">'+esc(pid)+"</a>"; }
function posUrl(id){ return DP.url+"?pos="+encodeURIComponent(id); }
function renderSel(){
  if(sel<0){ $("sel").innerHTML=""; return; }
  var p=POS[sel],k=KBY[p.kind],pids=pidsOf(p),ts=typesOf(k),n=pids.filter(Boolean).length,many=pids.length>1;
  if(k.many){ $("sel").innerHTML='<div class="im-card"><div class="im-nm">'+esc(p.name)+'</div><dl class="im-kv">'+
    "<dt>Kind</dt><dd>"+esc(k.name)+"</dd>"+
    '<dt>Size</dt><dd title="Along the rows × across the columns × height">'+p.size[0].toFixed(1)+" × "+p.size[2].toFixed(1)+" × "+p.size[1].toFixed(1)+" m</dd>"+
    "<dt>Items</dt><dd>"+(n||'<span class="im-none">none yet</span>')+"</dd></dl>"+
    (n?'<ul class="im-ids im-many">'+pids.map(function(pid){ return "<li>"+itemLink(pid)+"</li>"; }).join("")+"</ul>":"")+
    '<a href="'+posUrl(p.ids[0])+'">Open in Detector Positions ▸</a></div>'; return; }
  $("sel").innerHTML='<div class="im-card"><div class="im-nm">'+esc(p.name)+'</div><dl class="im-kv">'+
    "<dt>Kind</dt><dd>"+esc(k.name)+"</dd>"+
    "<dt>Type</dt><dd>"+(ts.length?ts.map(typeLink).join("<br>"):'<span class="im-none">not linked</span>')+"</dd>"+
    '<dt>Step</dt><dd><a href="'+D.plan_url+"#step-"+(p.step+1)+'">'+(p.step+1)+" · "+esc(stepName(p.step))+"</a></dd>"+
    "<dt>Status</dt><dd>"+STL[stOf(p)]+(many?" · "+n+" of "+pids.length:"")+"</dd>"+
    (many?"":"<dt>Item</dt><dd>"+(pids[0]?itemLink(pids[0]):'<span class="im-none">'+(ts.length?"none yet":"link a type first")+"</span>")+"</dd>")+"</dl>"+
    (many?'<ul class="im-ids">'+p.ids.map(function(id,q){ return '<li><a class="im-tid" href="'+posUrl(id)+'">'+id+"</a>"+(pids[q]?itemLink(pids[q]):'<span class="im-none">—</span>')+"</li>"; }).join("")+"</ul>":"")+
    (p.ids?'<a href="'+posUrl(p.ids[0])+'">Open in Detector Positions ▸</a>':"")+
    ts.filter(function(t){ return D.plans.indexOf(t)>=0; }).map(function(t){ return '<a href="'+D.plan_of.replace("X00000000000",t)+'">'+esc(typeName(t)||k.name)+" plan ▸</a>"; }).join("")+"</div>";
}
function renderKinds(){
  var q=$("q").value.trim().toLowerCase(), h="";
  function hit(p){ return p.name.toLowerCase().indexOf(q)>=0||(p.ids||[]).some(function(id){ return id.toLowerCase().indexOf(q)>=0; }); }
  KINDS.forEach(function(k){
    var list=q?k.pos.filter(hit):k.pos;
    if(q&&!list.length&&k.name.toLowerCase().indexOf(q)<0)return;
    if(q&&!list.length)list=k.pos;
    var op=!!openKind[k.id]||(!!q&&list.length<k.pos.length), inst=0, tot=0, ts=typesOf(k);
    k.pos.forEach(function(p){ var a=pidsOf(p); tot+=a.length; inst+=a.filter(Boolean).length; });   /* counted in positions: a place of several counts each */
    h+='<div class="im-kind"><div class="im-krow"><button class="im-tog" type="button" data-open="'+k.id+'" aria-expanded="'+op+'" aria-label="Show positions of '+esc(k.name)+'">'+(op?"▾":"▸")+'</button><span class="im-kname">'+esc(k.name)+'</span><span class="im-kcount">'+(k.many?nItems(inst):inst+" / "+tot)+'</span><div class="im-klink">'+
      (k.many?'<span class="im-none">any item</span>':ts.length?ts.map(function(t){ return (D.can_edit?'<button class="im-tchip" type="button" data-pick="'+k.id+'" data-t="'+t+'" title="'+(k.dp?"Remove this type, or add another":"Change the linked type")+'">'+t+"</button>":'<span class="im-tid">'+t+"</span>")+"<span>"+esc(typeName(t))+"</span>"; }).join("")
               :'<span class="im-none">no HWDB type</span>'+(D.can_edit?'<button class="btn btn-sm" type="button" data-pick="'+k.id+'">Link type</button>':""))+"</div>";
    if(pickKind===k.id){
      h+='<div class="im-pick"><input type="search" id="im-tq" placeholder="Type name or ID" aria-label="Find a component type"><ul id="im-tlist"></ul>'+(pickType?'<button class="btn btn-sm" type="button" data-unlink="'+k.id+'" data-t="'+pickType+'" style="justify-self:start">Remove link</button>':"")+"</div>";
    }
    h+="</div>";
    if(op){ h+='<ul class="im-plist">'+list.map(function(p){ var st=stOf(p), a=pidsOf(p);
      return '<li><button type="button" data-pos="'+p.i+'" aria-current="'+(p.i===sel)+'"><i class="im-dot" style="background:var(--'+(st==="inst"?"good":st==="part"?"im-part":"surface-2")+')"></i><span>'+esc(p.name)+'</span><span class="im-none">'+(k.many?(a.length?nItems(a.length):""):st==="inst"?"installed":st==="part"?a.filter(Boolean).length+" of "+a.length:"")+"</span></button></li>"; }).join("")+"</ul>"; }
    h+="</div>";
  });
  $("kinds").innerHTML=h||'<p class="im-note" style="padding:8px">No position matches.</p>';
}
/* the families the drawing does not draw: how many of their positions are filled, the way to them */
function renderRest(){
  if(!DP)return; var used={}, h="";
  KINDS.forEach(function(k){ if(k.dp) used[k.fam]=1; });
  DP.order.forEach(function(key){ var f=DP.families[key], n=0, tot=0, c; if(used[key])return;
    for(c in f.index){ tot++; n+=f.many?(MANY[f.index[c]]||[]).length:HELD[f.index[c]]?1:0; }
    h+='<a href="'+DP.url+"?fam="+key+'"><span>'+esc(f.name)+'</span><span class="im-kcount">'+(f.many?nItems(n):n+" / "+tot)+"</span></a>"; });
  $("rest").innerHTML=h;
}
/* the type picker: the instant search's types, off the mirror */
var ID=/^[A-Z]\d{11}$/, timer=null;
function fillTypes(){ var el=$("tlist"); if(!el)return; var v=$("tq").value.trim();
  clearTimeout(timer); if(v.length<2){ el.innerHTML=""; return; }
  timer=setTimeout(function(){
    fetch(D.search+"?q="+encodeURIComponent(v),{credentials:"same-origin"}).then(function(r){return r.json()}).then(function(j){
      var ts=j.types||[]; if(!ts.length&&ID.test(v.toUpperCase())) ts=[{part_type_id:v.toUpperCase(),name:""}];
      if(!$("tlist"))return;
      $("tlist").innerHTML=ts.map(function(t){ return '<li><button type="button" data-type="'+t.part_type_id+'" data-n="'+esc(t.name)+'"><span>'+esc(t.name||t.part_type_id)+'</span><span class="im-tid">'+t.part_type_id+"</span></button></li>"; }).join("");
    }).catch(function(){});
  },200); }
function post(url,o){ var fd=new FormData(), key; for(key in o) fd.append(key,o[key]);
  return fetch(url,{method:"POST",body:fd,credentials:"same-origin",headers:{"X-CSRFToken":D.csrf}})
    .then(function(r){ return r.json().catch(function(){ return r.ok?{ok:true}:{error:"The server answered "+r.status}; }); })
    .catch(function(){ return {error:"No answer from the server"}; }); }
/* a kind's type: a family's is the catalogue's (a new version of it, by the Detector Positions page's own action; on adds, off removes),
   another kind's is the map's own link (type "" removes it) */
function link(kind,type,name,on){ var k=KBY[kind];
  if(k.dp){ post(DP.url,{action:"link",family:k.fam,type:type,on:on?"1":"0"}).then(function(j){
      if(!j.types){ alert(j.error||"The link was not saved."); return; }
      k.dp.types=j.types; if(j.name) D.names[type]=j.name; pickKind=""; renderKinds(); renderSel(); refreshTable(); });
    return; }
  post(D.page_url,{action:"link",kind:kind,type:type}).then(function(j){
    if(!j.ok){ alert("The link was not saved."); return; }
    k.type=type; if(type&&name) D.names[type]=name; pickKind="";
    $("sync").hidden=false; $("synced").hidden=true;
    renderKinds(); renderSel(); readStatus();
  });
}
$("kinds").addEventListener("click",function(e){
  var t=e.target.closest("button"); if(!t)return;
  if(t.dataset.open){ openKind[t.dataset.open]=t.getAttribute("aria-expanded")!=="true"; renderKinds(); }
  else if(t.dataset.pick){ var same=pickKind===t.dataset.pick&&pickType===(t.dataset.t||""); pickKind=same?"":t.dataset.pick; pickType=t.dataset.t||""; renderKinds(); var f=$("tq"); if(f)f.focus(); }
  else if(t.dataset.type){ link(pickKind,t.dataset.type,t.dataset.n,true); }
  else if(t.dataset.unlink){ var uk=KBY[t.dataset.unlink]; link(uk.id,uk.dp?t.dataset.t:"","",false); }
  else if(t.dataset.pos){ select(+t.dataset.pos,true); }
});
$("kinds").addEventListener("input",function(e){ if(e.target.id==="im-tq") fillTypes(); });
$("q").addEventListener("input",renderKinds);

function redraw(){ dirty=true; showCap(); renderKinds(); renderSel(); renderRest(); }
/* the kinds with a link of their own: which linked type's items name which position — one read after the page is up, again after a link changes */
function readStatus(){
  if(!KINDS.some(function(k){return k.type})){ ITEMS={}; statusNote=DP?"":"no kind is linked to a type yet"; return redraw(); }
  statusNote="reading HWDB…"; showCap();
  fetch(D.page_url+"?status=1&kinds="+KINDS.filter(function(k){return k.type}).map(function(k){return k.id}).join(","),{credentials:"same-origin"}).then(function(r){return r.json()}).then(function(j){
    ITEMS=j.types||{}; statusNote=(j.failed||[]).length?"not read: "+j.failed.join(", "):"";
  }).catch(function(){ statusNote="HWDB could not be read"; }).then(redraw);
}
/* the families' items: the who-is-where table read again from HWDB, by the Detector Positions page's own action */
function refreshTable(){
  if(!DP)return; var b=$("refresh"); if(b)b.disabled=true; statusNote="reading HWDB…"; showCap();
  post(DP.url,{action:"refresh"}).then(function(j){
    if(b)b.disabled=false;
    if(j.held){ HELD=j.held; MANY=j.many||{}; }
    statusNote=j.held?((j.failed||[]).length?"not read: "+j.failed.join(", "):""):(j.error||"HWDB could not be read"); redraw(); });
}
if($("refresh")) $("refresh").addEventListener("click",refreshTable);

/* ?pos=<name>: the drawn position of that name, or the place holding it */
var startSel=-1;
if(D.pos) POS.forEach(function(p){ if(startSel<0&&(p.name===D.pos||(p.ids||[]).indexOf(D.pos)>=0)) startSel=p.i; });
showCap(); renderKinds(); renderRest(); apply(); requestAnimationFrame(frame); readStatus();
})();
