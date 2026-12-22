/* Detector Positions page (#242, #243, of #240): a position is found on the plan of the detector or by its name,
   and an item is installed at it. Drawn from the catalogue the page carries (positions.normalize): a family's
   fields give the plan's cells (the first two fields), the drawing of the picked place (draw.place) and the name;
   the naming rule is positions.py's (name_of, parse), kept in step with it. Who is where is the server's table
   (positions.state: held, twice, unknown), handed over with the page and again with every answer to Install,
   Remove and Refresh from HWDB — the page keeps no count of its own. A family marked many (#245) is of positions any
   item may be put at, many to one: its items are the server's list per position (many), not one holder. */
(function () {
"use strict";
var app = document.getElementById("dp-app");
if (!app) return;
var D = JSON.parse(document.getElementById("dp-data").textContent), CAT, FAM, DET;
var HELD = {}, TWICE = {}, UNKNOWN = [], MANY = {}, AT = {}, NAMES = D.names || {}, PID = /^[A-Z]\d{11}-\d{5}$/, TYPE = /^[A-Z]\d{11}$/;
/* who is where, as the server's table has it: HELD position → item, AT item → position */
function take(j) {
  var n;
  HELD = j.held || {}; TWICE = j.twice || {}; UNKNOWN = j.unknown || []; MANY = j.many || {}; AT = {};
  for (n in HELD) AT[HELD[n]] = n;
  for (n in TWICE) TWICE[n].forEach(function (pid) { AT[pid] = n; });
  for (n in MANY) MANY[n].forEach(function (pid) { AT[pid] = n; });
}
take(D);
function $(id) { return document.getElementById(id); }
function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]; }); }
function pad(n, w) { n = String(n); while (n.length < w) n = "0" + n; return n; }
function copy(s) { var c = {}, x; for (x in s) c[x] = s[x]; return c; }

/* ---------- the naming rule ---------- */
var ALL, POS;
function optsOf(f, d, s) { return d.alt.length && f.short.indexOf(s[f.fields[0].key]) >= 0 ? d.alt : d.options; }
function cellN(f) { return Math.min(2, f.fields.length); }   /* the plan's cell: the first two fields */
function cellDone(f, s) { for (var i = 0; i < cellN(f); i++) if (!s[f.fields[i].key]) return false; return true; }
function cellOf(f, s) { var c = {}; for (var i = 0; i < cellN(f); i++) c[f.fields[i].key] = s[f.fields[i].key]; return c; }
function bayDone(f, s) { return f.bay.by.every(function (k) { return !!s[k]; }); }
function bayOf(f, s) { return (CAT.tables[f.bay.table] || {})[f.bay.by.map(function (k) { return s[k] || ""; }).join("")] || ""; }
/* the name of a selection; with part, as far as its leading fields are picked */
function nameOf(k, s, part) {
  var f = FAM[k], out = f.prefix + "_" + DET, n = f.fields.length, i, v;
  for (i = 0; i < n; i++) {
    v = s[f.fields[i].key];
    if (!v) return part && i ? out : "";
    if (f.bay && f.bay.at === i) out += "-" + bayOf(f, s) + "-";
    out += v;
  }
  return out + (f.bay && f.bay.at >= n ? "-" + bayOf(f, s) : "");
}
/* the picks s in words; of is the whole selection they belong to, which says whether the short walls' codes apply */
function say(k, s, of) {
  var f = FAM[k], out = [];
  f.fields.forEach(function (d) { var v = s[d.key]; if (v) optsOf(f, d, of || s).forEach(function (o) { if (o[0] === v) out.push(o[1]); }); });
  if (f.bay && bayDone(f, s)) { var b = bayOf(f, s); if (b) out.push("line " + b.charAt(0) + ", bay " + b.slice(1)); }
  return out.join(" · ");
}
function span(codes) { return /^\d+$/.test(codes[0]) ? codes[0] + " to " + codes[codes.length - 1] : codes.join(", "); }
/* the catalogue the page works on, every family's positions spelled out; handed over again by the editor's draft (#244) */
function setCat(cat) {
  CAT = cat; FAM = CAT.families; DET = CAT.detector.digit; ALL = []; POS = {};
  CAT.groups.forEach(function (g) { g[1].forEach(function (k) { ALL.push(k); }); });
  ALL.forEach(function (k) {
    var f = FAM[k], out = [];
    (function rec(i, s) {
      if (i === f.fields.length) { var c = copy(s); out.push({id: nameOf(k, c), sel: c}); return; }
      optsOf(f, f.fields[i], s).forEach(function (o) { s[f.fields[i].key] = o[0]; rec(i + 1, s); });
      delete s[f.fields[i].key];
    })(0, {});
    POS[k] = out;
  });
}
setCat(D.cat);
/* the items at a position: its holder, or everyone at a position any item may take */
function itemsAt(id) { return MANY[id] || (HELD[id] ? [HELD[id]] : []); }
function nItems(n) { return n + " item" + (n === 1 ? "" : "s"); }
function byId(k, id) { var a = POS[k]; for (var i = 0; i < a.length; i++) if (a[i].id === id) return a[i]; return null; }

/* what follows the prefix, read as family k's codes while it is typed → {k, sel, error, miss}; sel holds the parts read so far */
function parseIn(k, t) {
  var f = FAM[k], s = {}, typed = "", n = f.fields.length, i;
  function fin(e, miss) {
    if (!e && typed && bayDone(f, s) && bayOf(f, s) !== typed) e = "That place is at " + bayOf(f, s) + ", not " + typed;
    return {k: k, sel: s, error: e || "", miss: miss || null};
  }
  function eatBay() {
    var b = /^-?([A-Z]\d\d)-?/.exec(t);
    if (b) { typed = b[1]; t = t.slice(b[0].length); }
    else if (/^-[A-Z]\d?$/.test(t)) t = "";   /* the line and bay half typed */
    else if (t.charAt(0) === "-") t = t.slice(1);
  }
  if (!t) return fin();
  if (t.charAt(0) !== DET) return fin("Detector " + t.charAt(0) + " — these are detector " + DET + "’s positions");
  t = t.slice(1);
  for (i = 0; i < n; i++) {
    if (f.bay && f.bay.at === i) eatBay();
    if (!t) return fin();
    var d = f.fields[i], codes = optsOf(f, d, s).map(function (o) { return o[0]; }), got = "";
    codes.forEach(function (c) { if (t.indexOf(c) === 0 && c.length > got.length) got = c; });
    if (!got) {
      var w = codes[0].length;
      if (t.length < w && codes.some(function (c) { return c.indexOf(t) === 0; })) return fin();
      return fin(d.label + " " + t.slice(0, w) + " — " + span(codes), {label: d.label, text: t.slice(0, w), codes: codes});
    }
    s[d.key] = got; t = t.slice(got.length);
  }
  if (f.bay && f.bay.at >= n) eatBay();
  return fin(t ? "Too long — " + t : "");
}
/* what was typed, pasted or scanned: the prefix picks the families (the shown one first), the first whose codes fit is the one */
function parse(text) {
  var t = text.toUpperCase().replace(/[‐-―]/g, "-").replace(/[\s_.]/g, ""), f = FAM[fk], pm, cands, tried, i, near, r;
  if (!t) return {k: fk, sel: {}, error: ""};
  if (f.bay && /^[A-Z]\d\d$/.test(t)) {   /* a line and bay alone: the shown family's place there */
    var hit = null, s = {};
    POS[fk].forEach(function (p) { if (!hit && bayOf(f, p.sel) === t) hit = p.sel; });
    if (!hit) return {k: fk, sel: {}, error: "No " + f.name + " at " + t};
    f.bay.by.forEach(function (key) { s[key] = hit[key]; });
    return {k: fk, sel: s, error: ""};
  }
  pm = /^([A-Z]+)(?=\d)/.exec(t);
  if (!pm) {
    var typing = /^[A-Z]+$/.test(t) && ALL.some(function (k) { return FAM[k].prefix.indexOf(t) === 0; });
    return {k: fk, sel: {}, error: typing ? "" : "A name starts with a family’s letters and the detector’s digit"};
  }
  cands = ALL.filter(function (k) { return FAM[k].prefix === pm[1]; });
  if (!cands.length) return {k: fk, sel: {}, error: "No " + pm[1] + " family"};
  if (cands.indexOf(fk) > 0) cands = [fk].concat(cands.filter(function (k) { return k !== fk; }));
  tried = cands.map(function (k) { return parseIn(k, t.slice(pm[1].length)); });
  for (i = 0; i < tried.length; i++) if (!tried[i].error) return tried[i];
  function got(x) { return Object.keys(x.sel).length; }
  near = tried.filter(function (x) { return got(x) === Math.max.apply(null, tried.map(got)); });
  r = near[0];
  if (near.length > 1 && near.every(function (x) { return x.miss; })) {   /* a shared prefix: the codes of all its families */
    var codes = [];
    near.forEach(function (x) { x.miss.codes.forEach(function (c) { if (codes.indexOf(c) < 0) codes.push(c); }); });
    r.error = r.miss.label + " " + r.miss.text + " — " + span(codes);
  }
  return r;
}

/* ---------- the plan, seen from above: north up, TCO at the west end ---------- */
function drawPlan(k, cur) {
  var f = FAM[k], fa = f.fields[0], fb = f.fields[1] || {key: "", label: "", options: [["", ""]]}, st = {}, W = 720, T = 24, h = "", H;
  POS[k].forEach(function (p) { var key = p.sel[fa.key] + "|" + (p.sel[fb.key] || ""), c = st[key] || (st[key] = {tot: 0, taken: 0, items: 0}); c.tot++; if (HELD[p.id]) c.taken++; c.items += (MANY[p.id] || []).length; });
  function lab(v) { for (var i = 0; i < fb.options.length; i++) if (fb.options[i][0] === v) return fb.options[i][1]; return v; }
  function txt(x, y, s, c) { return '<text x="' + x.toFixed(1) + '" y="' + y + '"' + (c ? ' class="' + c + '"' : "") + ' text-anchor="middle">' + esc(s) + "</text>"; }
  function cell(x, y, w, hh, r, b) {
    var c = st[r + "|" + b] || {tot: 0, taken: 0, items: 0}, fr = c.tot ? c.taken / c.tot : 0, on = cur[fa.key] === r && (cur[fb.key] || "") === b;
    var tip = fa.label + " " + r + (b ? " · " + lab(b) : "") + " · " + (f.many ? nItems(c.items) : c.tot > 1 ? c.taken + " of " + c.tot + " filled" : c.taken ? "filled" : "free");
    return '<g class="dp-pc' + (f.many ? (c.items ? " part" : "") : fr === 0 ? "" : fr === 1 ? " full" : " part") + (on ? " on" : "") + '" data-r="' + r + '" data-b="' + b + '" tabindex="0" role="button" aria-pressed="' + on + '" aria-label="' + esc(tip) + '"><title>' + esc(tip) + "</title>" +
      '<rect x="' + x.toFixed(1) + '" y="' + y + '" width="' + (w - 2).toFixed(1) + '" height="' + (hh - 2) + '" rx="2"/>' +
      (fr > 0 && fr < 1 ? '<rect class="bar" x="' + (x + 2).toFixed(1) + '" y="' + (y + hh - 7) + '" width="' + ((w - 6) * fr).toFixed(1) + '" height="3"/>' : "") + "</g>";
  }
  function tco(yc) { return '<rect class="tco" x="2" y="' + (yc - 11) + '" width="36" height="22" rx="3"/>' + txt(20, yc + 4, "TCO"); }
  if (f.draw.plan === "walls") {
    var sw = 34, xl = 46 + sw + 4, xr = W - 10 - sw - 4, y2 = T + 34, y3 = T + 34 + 68 + 4;
    var lng = fa.options.filter(function (o) { return f.short.indexOf(o[0]) < 0; }), n2 = lng.length, cw2 = (xr - xl) / n2;
    h += '<rect class="hull" x="' + xl + '" y="' + y2 + '" width="' + (xr - xl - 2) + '" height="66" rx="2"/>' + txt((xl + xr) / 2, y2 + 16, "North wall", "faint ax-b") + txt((xl + xr) / 2, y2 + 58, "South wall", "faint ax-b");
    lng.forEach(function (o, i) { var x = xl + (n2 - 1 - i) * cw2; h += txt(x + cw2 / 2 - 1, T - 7, o[0], "ax-a") + cell(x, T, cw2, 32, o[0], "N") + cell(x, y3, cw2, 32, o[0], "S"); });
    if (f.short.length === 2) [[f.short[0], xr + 4], [f.short[1], xl - 4 - sw]].forEach(function (p) { h += txt(p[1] + sw / 2 - 1, y2 - 5, p[0], "ax-a") + cell(p[1], y2, sw, 34, p[0], "N") + cell(p[1], y2 + 34, sw, 34, p[0], "S"); });
    H = y3 + 32 + 8; h += tco(y2 + 34);
  } else {   /* a grid: the first field runs east to west, the second north to south */
    var L = 46, R = 40, wt = f.draw.spanW, tot = 0, acc = 0, m = fb.options.length, ch = m <= 2 ? 50 : 34, yb = T + m * ch;
    fa.options.forEach(function (o, i) { tot += wt ? wt[i] : 1; });
    fa.options.forEach(function (o, i) {
      var w = (wt ? wt[i] : 1) * (W - L - R) / tot; acc += w; var x = W - R - acc;
      h += txt(x + w / 2 - 1, T - 7, o[0], "ax-a");
      fb.options.forEach(function (c, j) { h += cell(x, T + j * ch, w, ch, o[0], c[0]); });
    });
    fb.options.forEach(function (c, j) { h += txt(W - R + 20, T + j * ch + ch / 2 + 3, c[0], "ax-b"); });
    H = yb + 8; h += tco((T + yb) / 2);
  }
  h += txt(W - 18, 12, "N ↑");
  return '<svg class="dp-plan" viewBox="0 0 ' + W + " " + H + '" role="group" aria-label="Plan, seen from above">' + h + "</svg>";
}
/* ---------- the picked place, drawn with its units: each unit a position to pick ---------- */
function drawPlace(k, cur) {
  var f = FAM[k], place = f.draw.place, h = "", H = 0, curId = nameOf(k, cur), sub = f.fields.slice(cellN(f));
  if (!place || !cellDone(f, cur)) return "";
  function T(x, y, s, c) { return '<text x="' + Math.round(x) + '" y="' + Math.round(y) + '" class="' + c + '" text-anchor="middle">' + esc(s) + "</text>"; }
  function find(o) {
    var a = POS[k], i, j, p, ok;
    for (i = 0; i < a.length; i++) {
      p = a[i]; ok = true;
      for (j = 0; j < cellN(f); j++) if (p.sel[f.fields[j].key] !== cur[f.fields[j].key]) ok = false;
      for (j in o) if (p.sel[j] !== o[j]) ok = false;
      if (ok) return p;
    }
    return null;
  }
  function slot(x, y, w, hh, o, label) {
    var p = find(o); if (!p) return "";
    var on = p.id === curId, who = MANY[p.id] ? nItems(MANY[p.id].length) : HELD[p.id], tip = p.id + " · " + (who || "free");
    x = Math.round(x); y = Math.round(y);
    return '<g class="dp-pc' + (who ? " full" : "") + (on ? " on" : "") + '" data-id="' + p.id + '" tabindex="0" role="button" aria-pressed="' + on + '" aria-label="' + tip + '"><title>' + tip + "</title>" +
      '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + hh + '" rx="2"/>' + T(x + w / 2, y + hh / 2 + 4, label, "in") + "</g>";
  }
  function fld(key) { for (var i = 0; i < f.fields.length; i++) if (f.fields[i].key === key) return f.fields[i]; }
  if (place === "crp") {   /* the bottom plane's two halves under the top CRP */
    h += '<rect class="hull" x="200" y="24" width="320" height="40" rx="2"/>' + T(360, 48, "top CRP", "faint") + T(140, 107, "bottom plane", "faint") +
      slot(200, 78, 156, 50, {unit: "B2"}, "B2") + slot(364, 78, 156, 50, {unit: "B1"}, "B1") + T(278, 144, "west", "faint") + T(442, 144, "east", "faint"); H = 152;
  } else if (place === "cpp") {
    [["B2", 40, "2nd half"], ["B1", 380, "1st half"]].forEach(function (u) {
      var fx = u[1], fy = 22;
      h += '<rect class="hull" x="' + fx + '" y="' + fy + '" width="300" height="100" rx="3"/>' + T(fx + 150, fy + 70, u[0] + " · " + u[2], "faint") + slot(fx + 105, fy + 8, 40, 26, {unit: u[0], pp: "01"}, "01") + slot(fx + 155, fy + 8, 40, 26, {unit: u[0], pp: "02"}, "02");
    });
    h += T(20, 76, "W", "faint") + T(700, 76, "E", "faint"); H = 130;
  } else if (place === "bundles") {
    [["W", 196, "West tray"], ["E", 372, "East tray"]].forEach(function (u) {
      var tx = u[1], i;
      h += T(tx + 76, 30, u[2], "faint") + '<rect class="hull" x="' + tx + '" y="38" width="152" height="92" rx="3"/>';
      for (i = 0; i < 4; i++) h += slot(tx + 8 + i * 35, 46, 31, 76, {tray: u[0], bun: String(4 - i)}, String(4 - i));
    });
    h += T(150, 88, "← TCO", "faint"); H = 140;
  } else if (place === "quad") {
    h += '<rect class="hull" x="284" y="20" width="152" height="112" rx="3"/>' + slot(292, 28, 66, 46, {q: "NW"}, "NW") + slot(362, 28, 66, 46, {q: "NE"}, "NE") + slot(292, 78, 66, 46, {q: "SW"}, "SW") + slot(362, 78, 66, 46, {q: "SE"}, "SE"); H = 142;
  } else if (place === "ceb") {
    [["B2", 40, "2nd half"], ["B1", 380, "1st half"]].forEach(function (u) {
      var fx = u[1], fy = 22, i;
      h += '<rect class="hull" x="' + fx + '" y="' + fy + '" width="300" height="156" rx="3"/>' + T(fx + 150, fy + 62, u[0] + " · " + u[2], "faint");
      for (i = 0; i < 3; i++) h += slot(fx + 6, fy + 10 + i * 36, 40, 26, {unit: u[0], box: pad(i + 1, 2)}, pad(i + 1, 2)) + slot(fx + 254, fy + 10 + i * 36, 40, 26, {unit: u[0], box: pad(12 - i, 2)}, pad(12 - i, 2));
      for (i = 0; i < 6; i++) h += slot(fx + 6 + i * 49.6, fy + 122, 40, 26, {unit: u[0], box: pad(i + 4, 2)}, pad(i + 4, 2));
    });
    h += T(20, 104, "W", "faint") + T(700, 104, "E", "faint"); H = 186;
  } else if (place === "stack" && sub.length) {
    var st = f.draw.stack || {}, colF = st.col ? fld(st.col) : null, rowF = st.row === null ? null : fld(st.row || sub[sub.length - 1].key);
    var cols = colF ? optsOf(f, colF, cur) : [["", ""]], rws = rowF ? rowF.options : [["", ""]];
    var sw = colF ? 112 : 64, sh = !rowF ? 64 : colF || rws.length <= 4 ? 26 : rws.length > 10 ? 13 : 17, x0 = 360 - (cols.length * (sw + 8) - 8) / 2, y0 = colF ? 38 : 22, y = y0;
    cols.forEach(function (c, ci) {
      var x = x0 + ci * (sw + 8); y = y0;
      if (c[0]) h += T(x + sw / 2, y0 - 8, c[1].charAt(0).toUpperCase() + c[1].slice(1), "faint");
      rws.forEach(function (o, ri) { var q = {}; if (rowF) q[rowF.key] = o[0]; if (colF) q[colF.key] = c[0]; h += slot(x, y, sw, sh, q, rowF ? o[0] + (st.both ? c[0] : "") : c[0]); y += sh + 3 + (f.draw.gapAfter === ri + 1 ? 12 : 0); });
    });
    if (rowF) h += T(x0 - 26, y0 + 13, "top", "faint") + T(x0 - 32, y - 8, "bottom", "faint");
    H = y + 8;
  } else if (place === "cross") {
    h += '<rect class="hull" x="345" y="24" width="30" height="100" rx="2"/><rect class="hull" x="333" y="12" width="54" height="12" rx="2"/><rect class="hull" x="292" y="56" width="53" height="20"/><rect class="hull" x="375" y="56" width="53" height="20"/>' +
      T(432, 22, "PDS flange", "faint") + slot(250, 46, 42, 40, {fl: "2"}, "2") + slot(428, 46, 42, 40, {fl: "1"}, "1"); H = 134;
  } else return "";
  return '<svg class="dp-plan" viewBox="0 0 720 ' + H + '" role="group" aria-label="The picked place and its positions">' + h + "</svg>";
}
/* on a narrow screen the plan scrolls sideways: bring the picked place into view */
function showPicked() {
  var box = $("dp-planbox"), on = box.querySelector(".dp-pc.on rect"); if (!on || box.scrollWidth <= box.clientWidth) return;
  var r = on.getBoundingClientRect(), b = box.getBoundingClientRect();
  if (r.left < b.left || r.right > b.right) box.scrollLeft += r.left - b.left - b.width / 2;
}

/* ---------- the page ---------- */
var fk = ALL[0], sel = {}, err = "", refocus = "", item = PID.test(D.item || "") ? D.item : "", picking = false, busy = false;
function pidLink(pid) { return '<a class="mono" href="' + D.part_url.replace("X00000000000-00000", pid) + '">' + pid + "</a>"; }
function famOf(type) {
  var i;
  for (i = 0; i < ALL.length; i++) if (FAM[ALL[i]].types.indexOf(type) >= 0) return ALL[i];
  for (i = 0; i < ALL.length; i++) if (FAM[ALL[i]].many) return ALL[i];   /* no family takes it: one any item may be put at */
  return "";
}
function readout() {
  var f = FAM[fk], h = '<div class="dp-rb fix"><b>' + f.prefix + '_</b><span>&nbsp;</span></div><div class="dp-rb"><b>' + DET + "</b><span>detector</span></div>";
  function bay() { var ok = bayDone(f, sel); return '<div class="dp-rb calc' + (ok ? "" : " unset") + '"><b>-' + (ok ? bayOf(f, sel) : "···") + "</b><span>line · bay</span></div>"; }
  f.fields.forEach(function (d, i) {
    if (f.bay && f.bay.at === i) h += bay();
    var v = sel[d.key], dash = f.bay && i >= f.bay.at ? "-" : "";
    h += '<div class="dp-rb' + (v ? "" : " unset") + '" data-i="' + i + '"><b>' + dash + (v || new Array(d.options[0][0].length + 1).join("·")) + "</b><span>" + esc(d.label.toLowerCase()) + "</span></div>";
  });
  if (f.bay && f.bay.at >= f.fields.length) h += bay();
  return h;
}
/* the fields after the plan's cell, a button per code; a field with one code is picked by itself */
function groups() {
  var f = FAM[fk], h = "";
  if (!cellDone(f, sel)) return '<p class="dp-hint">Pick a place on the plan.</p>';
  f.fields.slice(cellN(f)).forEach(function (d) {
    var os = optsOf(f, d, sel), wide = os.length <= 5;
    if (os.length < 2) return;
    h += '<div class="dp-grp"><div class="dp-lbl">' + esc(d.label) + (d.note ? '<span class="dp-note">' + esc(d.note) + "</span>" : "") + '</div><div class="dp-chips' + (os.length > 8 ? " many" : "") + '">' +
      os.map(function (o) { return '<button type="button" class="dp-chip" data-k="' + d.key + '" data-v="' + o[0] + '" aria-pressed="' + (sel[d.key] === o[0]) + '" title="' + esc(o[1]) + '">' + o[0] + (wide ? "<small>" + esc(o[1]) + "</small>" : "") + "</button>"; }).join("") + "</div></div>";
  });
  return h;
}
/* the component types the family takes, each linked to its page; the picker for those who may change them */
function typesLine() {
  if (FAM[fk].many) return '<span class="dp-hint">Any item, many to a position</span>';
  var f = FAM[fk], h = f.types.map(function (t) {
    return '<span class="dp-type"><a class="mono" href="' + D.type_url + t + '">' + t + "</a>" + (NAMES[t] ? " " + esc(NAMES[t]) : "") +
      (D.can_link ? '<button type="button" class="dp-x" data-unlink="' + t + '" title="No longer takes this type" aria-label="Remove ' + t + '">×</button>' : "") + "</span>";
  }).join("");
  if (!f.types.length) h = '<span class="dp-hint">No component type</span>';
  if (D.can_link) h += '<button type="button" class="btn btn-sm" id="dp-link" aria-expanded="' + picking + '">' + (f.types.length ? "Add type" : "Link type") + "</button>";
  if (picking) h += '<div class="dp-pick"><input type="search" id="dp-tq" placeholder="Type name or ID" aria-label="Find a component type" autocomplete="off"><ul id="dp-tlist"></ul></div>';
  return h;
}
/* what the table has wrong: a position two items name, an item naming what the catalogue does not have */
function problems() {
  var rows = [], n;
  for (n in TWICE) rows.push('<button type="button" class="dp-go mono" data-go="' + n + '">' + n + "</button> is named by " + TWICE[n].map(pidLink).join(", "));
  UNKNOWN.forEach(function (u) { rows.push(pidLink(u.part_id) + ' names <span class="mono">' + esc(u.position) + "</span>, which is not a position"); });
  return rows.slice(0, 20).map(function (r) { return "<li>" + r + "</li>"; }).join("") + (rows.length > 20 ? "<li>and " + (rows.length - 20) + " more</li>" : "");
}
/* the picked position: free with Install, or its item with Remove — asked in a dialog before it is written; no "next free":
   which position comes next is the installer's to say (Chao 2026-12-02) */
function stateOf() {
  var f = FAM[fk], id = err ? "" : nameOf(fk, sel), who = id ? HELD[id] : "", h = "";
  if (item && AT[item] !== id) h += '<div class="dp-held"><span class="dp-lbl">To install</span>' + pidLink(item) + "</div>";
  if (!id) return h + (item && !AT[item] ? '<p class="dp-hint">Pick a ' + (f.many ? "" : "free ") + 'position.</p>' : "");
  if (f.many) {
    var at = MANY[id] || [];
    return h + '<div class="dp-held"><span class="dp-lbl">Items</span><span>' + at.length + "</span></div>" +
      (at.length ? '<ul class="dp-many">' + at.map(function (pid) {
        return "<li>" + pidLink(pid) + '<span class="dp-btns">' + (D.can_place ? '<button type="button" class="btn btn-sm" data-rm="' + pid + '">Remove</button>' : "") +
          '<button type="button" class="btn btn-sm" data-print="' + pid + '">Print label</button></span></li>';
      }).join("") + "</ul>" : "") +
      (D.can_place ? '<div class="dp-btns"><button type="button" class="btn btn-sm" id="dp-install">Add item</button></div>' : "");
  }
  if (who) return h + '<div class="dp-held"><span class="dp-lbl">Item</span>' + pidLink(who) + "</div>" +
    (TWICE[id] ? '<div class="dp-warn">Also named by ' + TWICE[id].filter(function (x) { return x !== who; }).map(pidLink).join(", ") + "</div>" : "") +
    '<div class="dp-btns">' + (D.can_place ? '<button type="button" class="btn btn-sm" id="dp-remove">Remove</button>' : "") + '<button type="button" class="btn btn-sm" id="dp-print">Print label</button></div>';
  if (!f.types.length) return h;
  return h + '<div><span class="dp-pill">Free</span></div>' + (D.can_place ? '<div class="dp-btns"><button type="button" class="btn btn-sm" id="dp-install">Install</button></div>' : "");
}
/* with the way to the picked position on the 3D map, for a family the map draws */
function stateBox() {
  var h = stateOf(), id = err ? "" : nameOf(fk, sel);
  return h + (id && (D.drawn || []).indexOf(fk) >= 0 ? '<a class="dp-map" href="' + D.map_url + "?pos=" + encodeURIComponent(id) + '">Show on 3D map</a>' : "");
}
/* the positions of the picked place — of the picked row, for a family with one position to a place */
function scope() {
  var f = FAM[fk], a = f.fields[0].key, b = f.fields.length > 1 ? f.fields[1].key : "", sub = f.fields.length > cellN(f);
  return POS[fk].filter(function (p) { return p.sel[a] === sel[a] && (!sub || p.sel[b] === sel[b]); });
}
function placeRows() {
  var f = FAM[fk], box = $("dp-place-list"), ok = cellDone(f, sel), sub = f.fields.length > cellN(f), cur = nameOf(fk, sel), n = 0, list, c;
  box.hidden = !ok; if (!ok) return;
  list = scope(); list.forEach(function (p) { n += f.many ? itemsAt(p.id).length : HELD[p.id] ? 1 : 0; });
  c = cellOf(f, sel); if (!sub && f.fields.length > 1) delete c[f.fields[1].key];
  $("dp-cap").textContent = say(fk, c) + " · " + (D.draft ? list.length + " position" + (list.length === 1 ? "" : "s") : f.many ? nItems(n) : n + " of " + list.length + " filled");
  $("dp-print-all").hidden = !n;
  $("dp-rows").innerHTML = list.map(function (p) {
    var w = copy(p.sel), who = HELD[p.id], m = MANY[p.id]; delete w[f.fields[0].key]; if (sub) delete w[f.fields[1].key];
    return '<tr class="dp-row' + (p.id === cur ? " dp-tgt" : "") + '" data-id="' + p.id + '"><td class="mono">' + p.id + "</td><td>" + esc(say(fk, w, p.sel)) + "</td><td>" + (m ? nItems(m.length) : who ? pidLink(who) : "—") + "</td></tr>";
  }).join("");
}
function refresh(src) {
  var f = FAM[fk], m = $("dp-msg"), n = 0, svg, id, q, pr;
  f.fields.forEach(function (d, i) {
    var os = optsOf(f, d, sel), v = sel[d.key];
    if (v && !os.some(function (o) { return o[0] === v; })) delete sel[d.key];   /* a code the short walls do not have */
    if (!sel[d.key] && os.length === 1 && !err && i && sel[f.fields[i - 1].key]) sel[d.key] = os[0][0];
  });
  id = err ? "" : nameOf(fk, sel);
  POS[fk].forEach(function (p) { n += f.many ? itemsAt(p.id).length : HELD[p.id] ? 1 : 0; });
  if (src !== "type") $("dp-id").value = nameOf(fk, sel, true);
  $("dp-id").placeholder = POS[fk][0].id;
  $("dp-fam-line").innerHTML = '<b class="mono">' + f.prefix + "</b> " + esc(f.name) + " · " + (f.many ? nItems(n) + " at " + POS[fk].length.toLocaleString("en-US") + " positions" : n.toLocaleString("en-US") + " of " + POS[fk].length.toLocaleString("en-US") + " filled");
  if (src !== "type" || !picking) $("dp-types").innerHTML = typesLine();
  pr = problems(); $("dp-probs").hidden = !pr; $("dp-probs").innerHTML = pr;
  $("dp-read").innerHTML = readout();
  m.className = "dp-msg" + (err ? " bad" : ""); m.textContent = err || say(fk, sel);
  $("dp-groups").innerHTML = groups();
  $("dp-state").innerHTML = stateBox();
  $("dp-planbox").innerHTML = drawPlan(fk, sel); showPicked();
  svg = drawPlace(fk, sel); $("dp-place-box").hidden = !svg;
  if (svg) { $("dp-place").innerHTML = svg; $("dp-place-cap").textContent = say(fk, cellOf(f, sel)); $("dp-place-note").textContent = f.draw.placeNote || ""; }
  placeRows();
  q = (id ? ["pos=" + encodeURIComponent(id)] : []).concat(item ? ["item=" + item] : []);
  if (!D.draft) try { history.replaceState(null, "", q.length ? "?" + q.join("&") : location.pathname); } catch (e) { /* too many in a row: the address lags */ }
  if (refocus) { var el = app.querySelector(refocus); if (el) el.focus(); refocus = ""; }
}
function setFam(k) {
  fk = k; picking = false;
  [].forEach.call(app.querySelectorAll("[data-fam]"), function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-fam") === k)); });
  $("dp-fam-sel").value = k;
}
function label(k) { return esc(FAM[k].name) + ' <span class="code">' + FAM[k].prefix + "</span>"; }
app.innerHTML =
  '<aside class="dp-fams" aria-label="Family">' + CAT.groups.map(function (g) { return '<div class="dp-fgp"><div class="dp-lbl">' + esc(g[0]) + "</div>" + g[1].map(function (k) { return '<button type="button" data-fam="' + k + '" aria-pressed="false">' + label(k) + "</button>"; }).join("") + "</div>"; }).join("") + "</aside>" +
  '<div class="dp-main"><select class="dp-fam-sel" id="dp-fam-sel" aria-label="Family">' + CAT.groups.map(function (g) { return '<optgroup label="' + esc(g[0]) + '">' + g[1].map(function (k) { return '<option value="' + k + '">' + esc(FAM[k].name) + " — " + FAM[k].prefix + "</option>"; }).join("") + "</optgroup>"; }).join("") + "</select>" +
  '<div class="dp-head"><div class="dp-headl"><p class="dp-fam-line" id="dp-fam-line"></p><div class="dp-types" id="dp-types"></div></div>' +
  '<button type="button" class="btn btn-sm" id="dp-refresh" title="Read the linked types’ items again: who is where, as HWDB has it">Refresh from HWDB</button></div>' +
  '<ul class="dp-bad" id="dp-probs" hidden></ul>' +
  '<section class="dp-panel" aria-label="Positions"><div class="dp-pk">' +
  '<div class="dp-planwrap"><div class="dp-planbox" id="dp-planbox"></div><div class="dp-legend"><span><i></i>Free</span><span><i class="part"></i>Part filled</span><span><i class="full"></i>Full</span><span><i class="on"></i>Picked</span></div>' +
  '<div class="dp-planwrap" id="dp-place-box" hidden><div class="dp-lbl" id="dp-place-cap"></div><div class="dp-planbox" id="dp-place"></div><p class="dp-hint" id="dp-place-note"></p></div></div>' +
  '<div class="dp-side"><div class="dp-field"><label class="dp-lbl" for="dp-id">Detector Position or item</label><input id="dp-id" class="dp-input" autocomplete="off" autocapitalize="characters" spellcheck="false"></div>' +
  '<div class="dp-readout" id="dp-read" aria-hidden="true"></div><div class="dp-msg" id="dp-msg" role="status"></div><div id="dp-groups"></div><div id="dp-state"></div><div class="dp-msg" id="dp-toast" role="status"></div></div></div>' +
  '<div class="dp-field" id="dp-place-list" hidden><div class="dp-caprow"><div class="dp-lbl" id="dp-cap"></div><button type="button" class="btn btn-sm" id="dp-print-all" hidden>Print labels</button></div><div class="dp-scroll"><table><thead><tr><th>Position</th><th>Where</th><th>Item</th></tr></thead><tbody id="dp-rows"></tbody></table></div></div></section></div>' +
  '<dialog class="dp-dlg" id="dp-dlg" aria-labelledby="dp-dlg-h"><div class="dp-dbody"><h2 id="dp-dlg-h">Install at <span class="mono" id="dp-dlg-pos"></span></h2><p class="dp-hint" id="dp-dlg-say"></p>' +
  '<div class="dp-scan"><input id="dp-pid" class="dp-input" aria-label="Item" autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="Scan or type a PID">' +
  '<button type="button" class="btn btn-sm cl-scan" data-target="dp-pid">Scan</button></div><div class="dp-msg" id="dp-dlg-msg" role="status"></div>' +
  '<div class="dp-field" id="dp-dlg-list"><div class="dp-lbl" id="dp-dlg-cap"></div><div class="dp-scroll short"><table><thead><tr><th>Item</th><th>Serial number</th><th>Status</th><th>Location</th></tr></thead><tbody id="dp-dlg-rows"></tbody></table></div></div>' +
  '<div class="dp-btns"><button type="button" class="btn btn-sm btn-primary" id="dp-dlg-ok">Install</button><button type="button" class="btn btn-sm" id="dp-dlg-cancel">Cancel</button></div></div></dialog>';

/* ---------- the server ---------- */
function toast(text, bad) { var t = $("dp-toast"); t.className = "dp-msg" + (bad ? " bad" : " good"); t.textContent = text || ""; }
function post(o) {
  var fd = new FormData(), k; for (k in o) fd.append(k, o[k]);
  return fetch(D.page_url, {method: "POST", body: fd, credentials: "same-origin", headers: {"X-CSRFToken": D.csrf}})
    .then(function (r) { return r.json().catch(function () { return {error: "The server answered " + r.status}; }); })
    .catch(function () { return {error: "No answer from the server"}; });
}
function hwdbRefresh() {
  var b = $("dp-refresh"); if (busy) return; busy = true; b.disabled = true; toast("Reading HWDB…");
  post({action: "refresh"}).then(function (j) {
    busy = false; b.disabled = false;
    if (j.held) take(j);
    refresh();
    toast(j.error || ((j.failed || []).length ? j.failed.join(", ") + " could not be read — kept as it was" : "Read from HWDB"), !!j.error || !!(j.failed || []).length);
  });
}
/* the family takes the type, or no longer: a new version of the catalogue; a new type's items are read at once */
function link(type, on) {
  if (busy) return; busy = true; toast("Saving to HWDB…");
  post({action: "link", family: fk, type: type, on: on ? "1" : "0"}).then(function (j) {
    busy = false;
    if (j.error) return toast(j.error, true);
    FAM[fk].types = j.types; if (j.name) NAMES[type] = j.name; picking = false; refresh(); toast("");
    hwdbRefresh();
  });
}
var timer = null;
function fillTypes() {
  var v = $("dp-tq").value.trim(); clearTimeout(timer);
  if (v.length < 2) { $("dp-tlist").innerHTML = ""; return; }
  timer = setTimeout(function () {
    fetch(D.search + "?q=" + encodeURIComponent(v), {credentials: "same-origin"}).then(function (r) { return r.json(); }).then(function (j) {
      var ts = j.types || []; if (!ts.length && TYPE.test(v.toUpperCase())) ts = [{part_type_id: v.toUpperCase(), name: ""}];
      if (!$("dp-tlist")) return;
      $("dp-tlist").innerHTML = ts.map(function (t) { return '<li><button type="button" data-type="' + t.part_type_id + '"><span>' + esc(t.name || t.part_type_id) + '</span><span class="mono">' + t.part_type_id + "</span></button></li>"; }).join("");
    }).catch(function () {});
  }, 200);
}

/* ---------- Install: a PID typed or scanned, or picked from the family's items without a position ---------- */
function tell(c, t) { var m = $("dp-dlg-msg"); m.className = "dp-msg " + c; m.textContent = t; }
function dlgRows() {
  var q = $("dp-pid").value.trim().toUpperCase(), k = fk; clearTimeout(timer);
  if (FAM[k].many) return;   /* any item: nothing to list, a PID is scanned or typed */
  timer = setTimeout(function () {
    fetch(D.page_url + "?items=" + k + "&q=" + encodeURIComponent(PID.test(q) ? "" : q), {credentials: "same-origin"}).then(function (r) { return r.json(); }).then(function (j) {
      $("dp-dlg-cap").textContent = FAM[k].name + " · without a position" + (j.more ? " · the first " + j.items.length : "");
      $("dp-dlg-rows").innerHTML = j.items.length ? j.items.map(function (r) {
        return '<tr class="dp-row' + (r.part_id === q ? " dp-tgt" : "") + '" data-pid="' + r.part_id + '"><td class="mono">' + r.part_id + "</td><td>" + esc(r.serial_number || "") + "</td><td>" + esc(r.status || "") + "</td><td>" + esc(r.institution || "") + "</td></tr>";
      }).join("") : '<tr><td colspan="4" class="dp-hint">None</td></tr>';
    }).catch(function () {});
  }, 200);
}
/* the dialog's button: Install writes to HWDB; for a type whose checklist installs it opens that checklist, and is no write */
function unpend() {
  var b = $("dp-dlg-ok"), cl = (D.checklists || {})[$("dp-pid").value.trim().toUpperCase().slice(0, 12)];
  b.textContent = cl ? "Open checklist" : "Install"; b.classList.toggle("btn-primary", !cl); tell("", "");
}
function openDlg() {
  var d = $("dp-dlg");
  $("dp-dlg-pos").textContent = nameOf(fk, sel); $("dp-dlg-say").textContent = say(fk, sel); $("dp-pid").value = item && AT[item] !== nameOf(fk, sel) ? item : "";
  $("dp-dlg-rows").innerHTML = ""; $("dp-dlg-cap").textContent = FAM[fk].name + " · without a position"; $("dp-dlg-list").hidden = FAM[fk].many; unpend(); dlgRows();
  d.showModal(); $("dp-pid").focus();
}
/* an item that is at a position already is moved only after the question (Chao 2026-12-22: nobody changes an installed item's position unasked) */
function doInstall(move) {
  var f = FAM[fk], id = nameOf(fk, sel), pid = $("dp-pid").value.trim().toUpperCase(), ok = $("dp-dlg-ok");
  if (busy) return;
  if (!PID.test(pid)) return tell("bad", "Not a PID");
  if (!f.many && f.types.indexOf(pid.slice(0, 12)) < 0) return tell("bad", "Not of a type " + f.name + " takes");
  /* the plan names an installation checklist for this type that records the position: the checklist installs, the position filled in */
  var cl = (D.checklists || {})[pid.slice(0, 12)];
  if (cl) { location.href = D.checklist_url.replace("X00000000000-00000", pid).replace("NAME", encodeURIComponent(cl)) + "?pos=" + encodeURIComponent(id); return; }
  busy = true; ok.disabled = true; tell("", "Writing to HWDB…");
  post({action: "install", part_id: pid, position: id, move: move === true ? "1" : ""}).then(function (j) {
    busy = false; ok.disabled = false;
    if (j.held) take(j);
    if (j.at) { refresh(); tell("warn", pid + " is at " + j.at);
      return window.rmAsk({title: "Move this item?", at: j.at + " → " + id, what: pid, note: "It is installed at " + j.at + ". Its Detector Position changes in HWDB.", go: "Move"}, function () { doInstall(true); }); }
    if (!j.ok) { refresh(); return tell("bad", j.error || "Not saved"); }
    $("dp-dlg").close(); if (item === pid) item = "";
    refocus = '.dp-pc[data-id="' + id + '"]'; refresh(); toast((j.moved ? "Moved " : "Installed ") + pid);
  });
}
function doRemove(pid) {
  var id = nameOf(fk, sel); pid = pid || HELD[id]; if (busy || !pid) return;
  window.rmAsk({title: "Remove from this position?", at: id, what: pid, note: "The item’s Detector Position is cleared in HWDB."}, function () {
    busy = true; toast("Writing to HWDB…");
    post({action: "remove", part_id: pid, position: id}).then(function (j) {
      busy = false;
      if (j.held) take(j);
      refresh(); toast(j.ok ? "Removed " + pid : j.error || "Not removed", !j.ok);
    });
  });
}

/* ---------- events ---------- */
function pickPos(id) { sel = copy(byId(fk, id).sel); err = ""; toast(""); refocus = '.dp-pc[data-id="' + id + '"]'; refresh(); }
function pickCell(r, b) {
  var f = FAM[fk]; sel[f.fields[0].key] = r; if (f.fields.length > 1) sel[f.fields[1].key] = b;
  err = ""; toast(""); refocus = '.dp-pc[data-r="' + r + '"][data-b="' + b + '"]'; refresh();
}
/* a name as it is typed; an item's PID shows where the item is */
function typed(text, src) {
  var v = text.replace(/\s/g, "").toUpperCase(), r;
  if (PID.test(v) && !AT[v]) { sel = {}; err = v + " has no position"; return refresh(src); }
  r = parse(PID.test(v) ? AT[v] : text); if (r.k !== fk) setFam(r.k); sel = r.sel; err = r.error; refresh(src);
}
app.addEventListener("click", function (e) {
  var t = e.target, x;
  if ((x = t.closest("[data-fam]"))) { setFam(x.getAttribute("data-fam")); sel = {}; err = ""; toast(""); refocus = '[data-fam="' + fk + '"]'; return refresh(); }
  if ((x = t.closest(".dp-pc"))) return x.hasAttribute("data-id") ? pickPos(x.getAttribute("data-id")) : pickCell(x.getAttribute("data-r"), x.getAttribute("data-b"));
  if ((x = t.closest(".dp-chip"))) {
    var k = x.getAttribute("data-k"), v = x.getAttribute("data-v");
    if (sel[k] === v) delete sel[k]; else sel[k] = v;
    err = ""; toast(""); refocus = '.dp-chip[data-k="' + k + '"][data-v="' + v + '"]'; return refresh();
  }
  if (t.closest("a")) return;   /* an item's or a type's page */
  if (t.closest("#dp-refresh")) return hwdbRefresh();
  if (t.closest("#dp-link")) { picking = !picking; refresh(); if (picking) $("dp-tq").focus(); return; }
  if ((x = t.closest("[data-type]"))) return link(x.getAttribute("data-type"), true);
  if ((x = t.closest("[data-unlink]"))) { if (confirm(FAM[fk].name + " no longer takes " + x.getAttribute("data-unlink") + "?")) link(x.getAttribute("data-unlink"), false); return; }
  if ((x = t.closest("[data-go]"))) { $("dp-id").value = x.getAttribute("data-go"); return typed(x.getAttribute("data-go")); }
  if (t.closest("#dp-install")) return openDlg();
  /* labels: the picked position's item, or every item of the picked place in the place's order — a free position has none */
  if (t.closest("#dp-print")) { x = nameOf(fk, sel); return window.plPrint([x], "", "Print label · " + x, HELD[x]); }
  if (t.closest("#dp-print-all")) { x = scope().map(function (p) { return p.id; }).filter(function (id) { return itemsAt(id).length; }); return window.plPrint(x, "", "Print labels", $("dp-cap").textContent.replace(/ · [^·]*$/, "")); }
  if (t.closest("#dp-remove")) return doRemove();
  if ((x = t.closest("[data-rm]"))) return doRemove(x.getAttribute("data-rm"));
  if ((x = t.closest("[data-print]"))) return window.plPrint([nameOf(fk, sel)], x.getAttribute("data-print"), "Print label · " + nameOf(fk, sel), x.getAttribute("data-print"));
  if (t.closest("#dp-dlg-cancel")) return $("dp-dlg").close();
  if (t.closest("#dp-dlg-ok")) return doInstall();
  if ((x = t.closest("tr[data-pid]"))) { $("dp-pid").value = x.getAttribute("data-pid"); unpend(); dlgRows(); $("dp-dlg-ok").focus(); return; }
  if ((x = t.closest("tr[data-id]"))) { sel = copy(byId(fk, x.getAttribute("data-id")).sel); err = ""; toast(""); return refresh(); }
});
app.addEventListener("keydown", function (e) {
  var x = e.target.closest && e.target.closest(".dp-pc");
  if (x && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); x.dispatchEvent(new MouseEvent("click", {bubbles: true})); }
  if (e.target.id === "dp-pid" && e.key === "Enter") { e.preventDefault(); doInstall(); }
});
app.addEventListener("input", function (e) {
  if (e.target.id === "dp-id") { toast(""); typed(e.target.value, "type"); }
  if (e.target.id === "dp-tq") fillTypes();
  if (e.target.id === "dp-pid") { unpend(); dlgRows(); }
});
app.addEventListener("change", function (e) {
  if (e.target.id === "dp-fam-sel") { setFam(e.target.value); sel = {}; err = ""; refresh(); $("dp-fam-sel").focus(); return; }
  if (e.target.id === "dp-id" && !err && nameOf(fk, sel)) e.target.value = nameOf(fk, sel);   /* the name as the convention writes it */
});
/* the editor's picture (#244): one family of a catalogue not yet saved, drawn again with each change of its form —
   the position picked is kept while the draft still has it, else the family's first */
if (D.draft) {
  window.dpDraft = function (cat, k) {
    setCat(cat); fk = k; err = "";
    sel = copy((byId(k, nameOf(k, sel)) || POS[k][0]).sel); refresh();
  };
  if (FAM[D.fam]) window.dpDraft(CAT, D.fam);
  return;
}
setFam(fk);
if (D.pos) { $("dp-id").value = D.pos; typed(D.pos, "type"); if (!err && nameOf(fk, sel)) $("dp-id").value = nameOf(fk, sel); }
else if (item && AT[item]) typed(AT[item]);
else if (FAM[D.fam]) { setFam(D.fam); refresh(); }
else if (item && famOf(item.slice(0, 12))) { setFam(famOf(item.slice(0, 12))); refresh(); }   /* an item to install: its family, the position to be picked */
else refresh();
})();
