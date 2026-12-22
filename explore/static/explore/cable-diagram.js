/* Cable-end diagram (#72): the cable body in the middle, its ENDs fanning out
   left/right (like Hajime's cabling slides), one dot per connector. Reads the
   ends from the #cable-ends-data json_script ([{name, connectors}, …]) and
   the hub label from #cable-diagram's data-label. Shared by the part page
   (live detail) and the component-type leaf page (mirror).

   Under each END, what it is plugged into — the END's name is the cable's,
   the positions are the device's: the two sides of one connection.

   On a type's page (#237): the device types cables of the type are plugged
   into there — #cable-plugs-data, [{end, types: [{name, url, part_type_id,
   positions}]}] — each a box that opens the device type, with the device's
   positions used under its name. Several under one END are alternatives:
   "plugs into one of", on a dashed line.

   On a cable's own page (Chao 2026-12-22: the same picture, with the items
   connected): a box per connected item — its type, the item, the device's
   position each connector is at, and where the item is in the detector
   (#256): the items it is inside up to the first at a Detector Position,
   the position, else its typed Device location. That comes from
   window.pdRoute, which the page fills in after it is up and then calls
   window.cblDraw again. A connection that names no END of the type hangs
   under an END box of its own. */
(function () {
  var host = document.getElementById("cable-diagram");
  var data = document.getElementById("cable-ends-data");
  if (!host || !data) return;
  var typeEnds = JSON.parse(data.textContent) || [];
  // Occupancy (item pages only): the item's connected slots as "END:n"
  // strings. Absent (type page) → no occupancy info, draw all dots solid.
  var usedEl = document.getElementById("cable-used-data");
  var used = usedEl ? JSON.parse(usedEl.textContent).reduce(
    function (s, k) { s[k] = true; return s; }, {}) : null;
  function esc(s) { var d = document.createElement("div"); d.textContent = (s == null ? "" : s); return d.innerHTML.replace(/'/g, "&#39;"); }
  function cut(t, n) { t = String(t == null ? "" : t); return t.length > n ? t.slice(0, n - 1) + "…" : t; }
  var plugEl = document.getElementById("cable-plugs-data"), plugs = {};
  (plugEl ? JSON.parse(plugEl.textContent) : []).forEach(function (p) { plugs[p.end] = p.types; });

  function meta(e) {
    var n = e.connectors, inUse = 0;
    for (var i = 1; i <= n; i++) if (used && used[e.name + ":" + i]) inUse++;
    return e.loose ? "" : used ? inUse + " / " + n + " in use"
                               : n + " connector" + (n === 1 ? "" : "s");
  }

  // "FCP Flange:1" → the END's name and the connector's number
  function slot(text) { var m = /^(.*):(\d+)$/.exec(text || ""); return m ? { end: m[1], n: m[2] } : { end: text || "", n: "" }; }
  function lines() { var R = window.pdRoute; return R && R.cable ? R.lines : []; }

  // What hangs under an END: boxes of rows, a row a list of {t, k, href, right} — k the kind of text (STYLE).
  function boxesOf(e) {
    if (plugs[e.name]) return plugs[e.name].map(function (d) {
      var at = d.positions || [];
      return { href: d.url,
               title: d.name + " (" + d.part_type_id + ")" + (at.length ? " — at position" + (at.length > 1 ? "s " : " ") + at.join(", ") : ""),
               rows: [[{ t: cut(d.name, 32), k: "name" }],
                      [{ t: at.length ? "at " + cut(at[0], 28) + (at.length > 1 ? " +" + (at.length - 1) : "") : "", k: "dim" }]] };
    });
    var by = {}, order = [];
    lines().forEach(function (l) {
      var s = slot(l.end), dev = l.chain[0];
      if (s.end !== e.name) return;
      if (!by[dev.part_id]) { order.push(dev.part_id); by[dev.part_id] = { l: l, at: [] }; }
      by[dev.part_id].at.push({ n: s.n, pos: l.position });
    });
    return order.map(function (pid) {
      var l = by[pid].l, dev = l.chain[0], rows = [];
      if (dev.type_name) rows.push([{ t: cut(dev.type_name, 32), k: "type" }]);
      rows.push([{ t: dev.part_id, k: "pid", href: dev.url }]);
      by[pid].at.forEach(function (a) {
        var n = a.n && e.connectors > 1 ? ":" + a.n + " " : "";
        if (n || a.pos) rows.push([{ t: n + (a.pos ? "at " + cut(a.pos, 28) : ""), k: "dim" }]);
      });
      l.chain.slice(1).forEach(function (s) { rows.push([{ t: "in ", k: "dim" }, { t: s.part_id, k: "pid", href: s.url }]); });
      if (l.at) rows.push([{ t: "Detector Position ", k: "dim" }, { t: l.at.name, k: "pos", href: l.at.url }].concat(
        l.at.map ? [{ t: "3D map", k: "link", href: l.at.map, right: true }] : []));
      else if (l.up) rows.push([{ t: "…", k: "dim" }]);
      else if (l.typed) rows.push([{ t: "Device location ", k: "dim" }, { t: cut(l.typed, 22), k: "ink" }]);
      else rows.push([{ t: "no Detector Position", k: "dim" }]);
      return { rows: rows };
    });
  }

  var STYLE = { name: "font-size='11' font-weight='600' style='fill:var(--accent-ink)'",
                type: "font-size='11' font-weight='600' style='fill:var(--ink)'",
                pid: "font-size='10' style='fill:var(--accent-ink);font-family:var(--font-mono)'",
                pos: "font-size='10' font-weight='600' style='fill:var(--accent-ink);font-family:var(--font-mono)'",
                link: "font-size='9.5' text-decoration='underline' style='fill:var(--accent-ink)'",
                ink: "font-size='9.5' style='fill:var(--ink)'",
                dim: "font-size='9.5' style='fill:var(--faint)'" };
  var W = 720, rowH = 50, boxW = 216, boxH = 38, pad = 10;
  var pitch = 14, gap = 4, link = 22;   // a row of a box under an END, the room between two boxes, and under the END for "plugs into"

  function draw() {
    // the type's ENDs, and one more for each name the connections give that the type does not have
    var ends = typeEnds.slice(), names = ends.map(function (e) { return e.name; });
    lines().forEach(function (l) {
      var end = slot(l.end).end;
      if (names.indexOf(end) < 0) { names.push(end); ends.push({ name: end, connectors: 0, loose: true }); }
    });
    if (!ends.length) return;

    // Past ~12 ends the fan-out becomes a very tall spider — fall back to a
    // compact chip grid (per Hajime: a list is fine when the picture is hard).
    if (ends.length > 12) {
      host.innerHTML = "<div class='cbl-end-grid'>" + ends.map(function (e) {
        return "<div class='cbl-end'><span class='cbl-end-name' title='" + esc(e.name) +
               "'>" + esc(e.name) + "</span><span class='cbl-end-meta'>" +
               meta(e) + "</span></div>";
      }).join("") + "</div>";
      return;
    }

    ends.forEach(function (e) { e.boxes = boxesOf(e); });
    var left = ends.slice(0, Math.ceil(ends.length / 2)), right = ends.slice(left.length);
    var any = ends.some(function (e) { return e.boxes.length; });
    function high(b) { return 10 + pitch * b.rows.length; }
    // an END's row is as tall as the boxes under it need
    function tall(e) { return rowH + (e.boxes.length ? link + e.boxes.reduce(function (t, b) { return t + high(b) + gap; }, 0) : 0); }
    function sum(list) { return list.reduce(function (t, e) { return t + tall(e); }, 0); }
    var inner = Math.max(sum(left), sum(right), rowH);
    var H = inner + 2 * pad;
    // Where each END's box goes: a side is centred on the hub — or, with boxes under the ENDs, starts at the top, the
    // hub level with the ENDs, so a cable of two ENDs is one straight line with what it plugs into hanging below.
    function rowsOf(list) {
      var top = pad + (any ? 0 : (inner - sum(list)) / 2);
      return list.map(function (e) { var y = top + (rowH - boxH) / 2; top += tall(e); return { e: e, y: y }; });
    }
    var L = rowsOf(left), R = rowsOf(right), all = L.concat(R);
    var hubW = 176, hubH = 34, hubX = (W - hubW) / 2;
    var midY = any ? all.reduce(function (t, r) { return t + r.y + boxH / 2; }, 0) / all.length : H / 2;
    var parts = [];

    function endBox(e, x, y) {
      var n = e.connectors, name = e.loose ? (e.name || "No END named") : cut(e.name, 26);
      parts.push("<rect x='" + x + "' y='" + y + "' width='" + boxW + "' height='" + boxH +
                 "' rx='6' style='fill:var(--surface);stroke:var(--rule-hard)'" + (e.loose ? " stroke-dasharray='4 3'" : "") + "/>");
      parts.push("<text x='" + (x + 9) + "' y='" + (y + 15) + "' font-size='11' font-weight='600' style='fill:var(--ink)'>" + esc(name) + "</text>");
      if (e.loose) return;
      parts.push("<text x='" + (x + boxW - 8) + "' y='" + (y + 14) + "' text-anchor='end' font-size='8.5' letter-spacing='.6' style='fill:var(--faint)'>END</text>");
      var dots = Math.min(n, 12), dx = x + 12;
      for (var i = 0; i < dots; i++) {
        // Connectors are numbered 1..n; hollow = free, solid = connected.
        var solid = !used || used[e.name + ":" + (i + 1)];
        parts.push("<circle cx='" + (dx + i * 9) + "' cy='" + (y + 28) + "' r='2.6' style='" +
                   (solid ? "fill:var(--accent-ink)"
                          : "fill:none;stroke:var(--faint);stroke-width:1") + "'/>");
      }
      parts.push("<text x='" + (dx + dots * 9 + 4) + "' y='" + (y + 31) + "' font-size='10' style='fill:var(--faint)'>" +
                 meta(e) + "</text>");
    }

    function seg(s) {
      var t = "<tspan " + STYLE[s.k] + ">" + esc(s.t) + "</tspan>";
      return s.href ? "<a href='" + esc(s.href) + "'>" + t + "</a>" : t;
    }

    // The boxes under one END: "plugs into" (a type's page) or "plugged into" (a cable's), then a box each, the END's width.
    function under(e, x, y) {
      var n = e.boxes.length;
      if (!n) return;
      var lx = x + 22, y0 = y + boxH, by = y0 + link, some = plugs[e.name] && n > 1;
      parts.push("<path d='M" + lx + " " + y0 + " L " + lx + " " + by + "' style='fill:none;stroke:var(--rule-hard)' stroke-width='1.5'" +
                 (some ? " stroke-dasharray='4 3'" : "") + "/>");
      parts.push("<text x='" + (lx + 8) + "' y='" + (y0 + link / 2 + 3) + "' font-size='9.5' style='fill:var(--faint)'>" +
                 (plugs[e.name] ? "plugs into" + (some ? " one of" : "") : "plugged into") + "</text>");
      e.boxes.forEach(function (b) {
        var body = (b.title ? "<title>" + esc(b.title) + "</title>" : "") +
          "<rect x='" + x + "' y='" + by + "' width='" + boxW + "' height='" + high(b) + "' rx='6' style='fill:var(--page);stroke:var(--rule)'/>";
        b.rows.forEach(function (row, i) {
          var ty = by + 15 + i * pitch;
          body += "<text x='" + (x + 9) + "' y='" + ty + "'>" + row.filter(function (s) { return !s.right; }).map(seg).join("") + "</text>";
          row.filter(function (s) { return s.right; }).forEach(function (s) {
            body += "<text x='" + (x + boxW - 9) + "' y='" + ty + "' text-anchor='end'>" + seg(s) + "</text>";
          });
        });
        parts.push(b.href ? "<a href='" + esc(b.href) + "' target='_blank' rel='noopener'>" + body + "</a>" : "<g>" + body + "</g>");
        by += high(b) + gap;
      });
    }

    function side(list, isLeft) {
      var x = isLeft ? pad : W - pad - boxW;
      list.forEach(function (r) {
        var e = r.e, y = r.y, yc = y + boxH / 2;
        var x1 = isLeft ? x + boxW : hubX + hubW, x2 = isLeft ? hubX : x;
        var w = 1.5 + 0.5 * Math.min(Math.max(e.connectors, 1) - 1, 6);
        parts.push("<path d='M" + x1 + " " + yc + " C " + (x1 + 44) + " " + yc + ", " +
                   (x2 - 44) + " " + midY + ", " + x2 + " " + midY +
                   "' style='fill:none;stroke:var(--rule-hard)' stroke-width='" + w + "'" + (e.loose ? " stroke-dasharray='4 3'" : "") + "/>");
        endBox(e, x, y);
        under(e, x, y);
      });
    }

    side(L, true);
    side(R, false);
    parts.push("<rect x='" + hubX + "' y='" + (midY - hubH / 2) + "' width='" + hubW + "' height='" + hubH +
               "' rx='6' style='fill:var(--surface);stroke:var(--accent-ink)'/>");
    parts.push("<text x='" + (W / 2) + "' y='" + (midY + 4) + "' text-anchor='middle' font-size='11' " +
               "style='fill:var(--accent-ink);font-family:var(--font-mono)'>" + esc(host.dataset.label) + "</text>");
    host.innerHTML = "<svg viewBox='0 0 " + W + " " + H + "' role='img' " +
                     "aria-label='Cable ends and connectors'>" + parts.join("") + "</svg>";
  }

  window.cblDraw = draw;
  draw();
})();
