/* Detector Positions page (#242, of #240): a position is found on the plan of the detector or by its name.
   Drawn from the catalogue the page carries (positions.normalize): a family's fields give the plan's cells (the
   first two fields), the drawing of the picked place (draw.place) and the name; the naming rule is positions.py's
   (name_of, parse), kept in step with it. No items yet — who is where arrives with the items ticket. */
(function () {
"use strict";
var app = document.getElementById("dp-app");
if (!app) return;
var D = JSON.parse(document.getElementById("dp-data").textContent), CAT = D.cat, FAM = CAT.families, DET = CAT.detector.digit;
function $(id) { return document.getElementById(id); }
function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]; }); }
function pad(n, w) { n = String(n); while (n.length < w) n = "0" + n; return n; }
function copy(s) { var c = {}, x; for (x in s) c[x] = s[x]; return c; }

/* ---------- the naming rule ---------- */
var ALL = [], POS = {};
CAT.groups.forEach(function (g) { g[1].forEach(function (k) { ALL.push(k); }); });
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
ALL.forEach(function (k) {
  var f = FAM[k], out = [];
  (function rec(i, s) {
    if (i === f.fields.length) { var c = copy(s); out.push({id: nameOf(k, c), sel: c}); return; }
    optsOf(f, f.fields[i], s).forEach(function (o) { s[f.fields[i].key] = o[0]; rec(i + 1, s); });
    delete s[f.fields[i].key];
  })(0, {});
  POS[k] = out;
});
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
  POS[k].forEach(function (p) { var key = p.sel[fa.key] + "|" + (p.sel[fb.key] || ""); st[key] = (st[key] || 0) + 1; });
  function lab(v) { for (var i = 0; i < fb.options.length; i++) if (fb.options[i][0] === v) return fb.options[i][1]; return v; }
  function txt(x, y, s, c) { return '<text x="' + x.toFixed(1) + '" y="' + y + '"' + (c ? ' class="' + c + '"' : "") + ' text-anchor="middle">' + esc(s) + "</text>"; }
  function cell(x, y, w, hh, r, b) {
    var n = st[r + "|" + b] || 0, on = cur[fa.key] === r && (cur[fb.key] || "") === b;
    var tip = fa.label + " " + r + (b ? " · " + lab(b) : "") + " · " + n + (n === 1 ? " position" : " positions");
    return '<g class="dp-pc' + (on ? " on" : "") + '" data-r="' + r + '" data-b="' + b + '" tabindex="0" role="button" aria-pressed="' + on + '" aria-label="' + esc(tip) + '"><title>' + esc(tip) + "</title>" +
      '<rect x="' + x.toFixed(1) + '" y="' + y + '" width="' + (w - 2).toFixed(1) + '" height="' + (hh - 2) + '" rx="2"/></g>';
  }
  function tco(yc) { return '<rect class="tco" x="2" y="' + (yc - 11) + '" width="36" height="22" rx="3"/>' + txt(20, yc + 4, "TCO"); }
  if (f.draw.plan === "walls") {
    var sw = 34, xl = 46 + sw + 4, xr = W - 10 - sw - 4, y2 = T + 34, y3 = T + 34 + 68 + 4;
    var lng = fa.options.filter(function (o) { return f.short.indexOf(o[0]) < 0; }), n2 = lng.length, cw2 = (xr - xl) / n2;
    h += '<rect class="hull" x="' + xl + '" y="' + y2 + '" width="' + (xr - xl - 2) + '" height="66" rx="2"/>' + txt((xl + xr) / 2, y2 + 16, "North wall", "faint") + txt((xl + xr) / 2, y2 + 58, "South wall", "faint");
    lng.forEach(function (o, i) { var x = xl + (n2 - 1 - i) * cw2; h += txt(x + cw2 / 2 - 1, T - 7, o[0]) + cell(x, T, cw2, 32, o[0], "N") + cell(x, y3, cw2, 32, o[0], "S"); });
    if (f.short.length === 2) [[f.short[0], xr + 4], [f.short[1], xl - 4 - sw]].forEach(function (p) { h += txt(p[1] + sw / 2 - 1, y2 - 5, p[0]) + cell(p[1], y2, sw, 34, p[0], "N") + cell(p[1], y2 + 34, sw, 34, p[0], "S"); });
    H = y3 + 32 + 8; h += tco(y2 + 34);
  } else {   /* a grid: the first field runs east to west, the second north to south */
    var L = 46, R = 40, wt = f.draw.spanW, tot = 0, acc = 0, m = fb.options.length, ch = m <= 2 ? 50 : 34, yb = T + m * ch;
    fa.options.forEach(function (o, i) { tot += wt ? wt[i] : 1; });
    fa.options.forEach(function (o, i) {
      var w = (wt ? wt[i] : 1) * (W - L - R) / tot; acc += w; var x = W - R - acc;
      h += txt(x + w / 2 - 1, T - 7, o[0]);
      fb.options.forEach(function (c, j) { h += cell(x, T + j * ch, w, ch, o[0], c[0]); });
    });
    fb.options.forEach(function (c, j) { h += txt(W - R + 20, T + j * ch + ch / 2 + 3, c[0]); });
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
    var on = p.id === curId;
    x = Math.round(x); y = Math.round(y);
    return '<g class="dp-pc' + (on ? " on" : "") + '" data-id="' + p.id + '" tabindex="0" role="button" aria-pressed="' + on + '" aria-label="' + p.id + '"><title>' + p.id + "</title>" +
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
var fk = ALL[0], sel = {}, err = "", refocus = "";
function readout() {
  var f = FAM[fk], h = '<div class="dp-rb fix"><b>' + f.prefix + '_</b><span>&nbsp;</span></div><div class="dp-rb"><b>' + DET + "</b><span>detector</span></div>";
  function bay() { var ok = bayDone(f, sel); return '<div class="dp-rb calc' + (ok ? "" : " unset") + '"><b>-' + (ok ? bayOf(f, sel) : "···") + "</b><span>line · bay</span></div>"; }
  f.fields.forEach(function (d, i) {
    if (f.bay && f.bay.at === i) h += bay();
    var v = sel[d.key], dash = f.bay && i >= f.bay.at ? "-" : "";
    h += '<div class="dp-rb' + (v ? "" : " unset") + '"><b>' + dash + (v || new Array(d.options[0][0].length + 1).join("·")) + "</b><span>" + esc(d.label.toLowerCase()) + "</span></div>";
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
/* the positions of the picked place — of the picked row, for a family with one position to a place */
function scope() {
  var f = FAM[fk], a = f.fields[0].key, b = f.fields.length > 1 ? f.fields[1].key : "", sub = f.fields.length > cellN(f);
  return POS[fk].filter(function (p) { return p.sel[a] === sel[a] && (!sub || p.sel[b] === sel[b]); });
}
function placeRows() {
  var f = FAM[fk], box = $("dp-place-list"), ok = cellDone(f, sel), sub = f.fields.length > cellN(f), cur = nameOf(fk, sel), list, c;
  box.hidden = !ok; if (!ok) return;
  list = scope(); c = cellOf(f, sel); if (!sub && f.fields.length > 1) delete c[f.fields[1].key];
  $("dp-cap").textContent = say(fk, c) + " · " + list.length + (list.length === 1 ? " position" : " positions");
  $("dp-rows").innerHTML = list.map(function (p) {
    var w = copy(p.sel); delete w[f.fields[0].key]; if (sub) delete w[f.fields[1].key];
    return '<tr class="dp-row' + (p.id === cur ? " dp-tgt" : "") + '" data-id="' + p.id + '"><td class="mono">' + p.id + "</td><td>" + esc(say(fk, w, p.sel)) + "</td></tr>";
  }).join("");
}
function refresh(src) {
  var f = FAM[fk], m = $("dp-msg"), svg, id;
  f.fields.forEach(function (d, i) {
    var os = optsOf(f, d, sel), v = sel[d.key];
    if (v && !os.some(function (o) { return o[0] === v; })) delete sel[d.key];   /* a code the short walls do not have */
    if (!sel[d.key] && os.length === 1 && !err && i && sel[f.fields[i - 1].key]) sel[d.key] = os[0][0];
  });
  id = err ? "" : nameOf(fk, sel);
  if (src !== "type") $("dp-id").value = nameOf(fk, sel, true);
  $("dp-id").placeholder = POS[fk][0].id;
  $("dp-fam-line").innerHTML = '<b class="mono">' + f.prefix + "</b> " + esc(f.name) + " · " + POS[fk].length.toLocaleString("en-US") + " positions";
  $("dp-read").innerHTML = readout();
  m.className = "dp-msg" + (err ? " bad" : ""); m.textContent = err || say(fk, sel);
  $("dp-groups").innerHTML = groups();
  $("dp-planbox").innerHTML = drawPlan(fk, sel); showPicked();
  svg = drawPlace(fk, sel); $("dp-place-box").hidden = !svg;
  if (svg) { $("dp-place").innerHTML = svg; $("dp-place-cap").textContent = say(fk, cellOf(f, sel)); $("dp-place-note").textContent = f.draw.placeNote || ""; }
  placeRows();
  try { history.replaceState(null, "", id ? "?pos=" + encodeURIComponent(id) : location.pathname); } catch (e) { /* too many in a row: the address lags */ }
  if (refocus) { var el = app.querySelector(refocus); if (el) el.focus(); refocus = ""; }
}
function setFam(k) {
  fk = k;
  [].forEach.call(app.querySelectorAll("[data-fam]"), function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-fam") === k)); });
  $("dp-fam-sel").value = k;
}
function label(k) { return esc(FAM[k].name) + ' <span class="code">' + FAM[k].prefix + "</span>"; }
app.innerHTML =
  '<aside class="dp-fams" aria-label="Family">' + CAT.groups.map(function (g) { return '<div class="dp-fgp"><div class="dp-lbl">' + esc(g[0]) + "</div>" + g[1].map(function (k) { return '<button type="button" data-fam="' + k + '" aria-pressed="false">' + label(k) + "</button>"; }).join("") + "</div>"; }).join("") + "</aside>" +
  '<div class="dp-main"><select class="dp-fam-sel" id="dp-fam-sel" aria-label="Family">' + CAT.groups.map(function (g) { return '<optgroup label="' + esc(g[0]) + '">' + g[1].map(function (k) { return '<option value="' + k + '">' + esc(FAM[k].name) + " — " + FAM[k].prefix + "</option>"; }).join("") + "</optgroup>"; }).join("") + "</select>" +
  '<p class="dp-fam-line" id="dp-fam-line"></p>' +
  '<section class="dp-panel" aria-label="Positions"><div class="dp-pk">' +
  '<div class="dp-planwrap"><div class="dp-planbox" id="dp-planbox"></div><div class="dp-planwrap" id="dp-place-box" hidden><div class="dp-lbl" id="dp-place-cap"></div><div class="dp-planbox" id="dp-place"></div><p class="dp-hint" id="dp-place-note"></p></div></div>' +
  '<div class="dp-side"><div class="dp-field"><label class="dp-lbl" for="dp-id">Detector Position</label><input id="dp-id" class="dp-input" autocomplete="off" autocapitalize="characters" spellcheck="false"></div>' +
  '<div class="dp-readout" id="dp-read" aria-hidden="true"></div><div class="dp-msg" id="dp-msg" role="status"></div><div id="dp-groups"></div></div></div>' +
  '<div class="dp-field" id="dp-place-list" hidden><div class="dp-lbl" id="dp-cap"></div><div class="dp-scroll"><table><thead><tr><th>Position</th><th>Where</th></tr></thead><tbody id="dp-rows"></tbody></table></div></div></section></div>';

/* ---------- events ---------- */
function pickPos(id) { sel = copy(byId(fk, id).sel); err = ""; refocus = '.dp-pc[data-id="' + id + '"]'; refresh(); }
function pickCell(r, b) {
  var f = FAM[fk]; sel[f.fields[0].key] = r; if (f.fields.length > 1) sel[f.fields[1].key] = b;
  err = ""; refocus = '.dp-pc[data-r="' + r + '"][data-b="' + b + '"]'; refresh();
}
function typed(text, src) { var r = parse(text); if (r.k !== fk) setFam(r.k); sel = r.sel; err = r.error; refresh(src); }
app.addEventListener("click", function (e) {
  var t = e.target, x;
  if ((x = t.closest("[data-fam]"))) { setFam(x.getAttribute("data-fam")); sel = {}; err = ""; refocus = '[data-fam="' + fk + '"]'; return refresh(); }
  if ((x = t.closest(".dp-pc"))) return x.hasAttribute("data-id") ? pickPos(x.getAttribute("data-id")) : pickCell(x.getAttribute("data-r"), x.getAttribute("data-b"));
  if ((x = t.closest(".dp-chip"))) {
    var k = x.getAttribute("data-k"), v = x.getAttribute("data-v");
    if (sel[k] === v) delete sel[k]; else sel[k] = v;
    err = ""; refocus = '.dp-chip[data-k="' + k + '"][data-v="' + v + '"]'; return refresh();
  }
  if ((x = t.closest("tr[data-id]"))) { sel = copy(byId(fk, x.getAttribute("data-id")).sel); err = ""; return refresh(); }
});
app.addEventListener("keydown", function (e) {
  var x = e.target.closest && e.target.closest(".dp-pc");
  if (x && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); x.dispatchEvent(new MouseEvent("click", {bubbles: true})); }
});
app.addEventListener("input", function (e) { if (e.target.id === "dp-id") typed(e.target.value, "type"); });
app.addEventListener("change", function (e) {
  if (e.target.id === "dp-fam-sel") { setFam(e.target.value); sel = {}; err = ""; refresh(); $("dp-fam-sel").focus(); return; }
  if (e.target.id === "dp-id" && !err && nameOf(fk, sel)) e.target.value = nameOf(fk, sel);   /* the name as the convention writes it */
});
setFam(fk);
if (D.pos) { $("dp-id").value = D.pos; typed(D.pos, "type"); if (!err && nameOf(fk, sel)) $("dp-id").value = nameOf(fk, sel); }
else refresh();
})();
