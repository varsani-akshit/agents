/* Knowledge: the mind map.
 *
 * Domains → topics → memories, laid out left to right as a tidy tree with no
 * root. Nodes are HTML (crisp text, real focus), edges an SVG layer under
 * them. Every change animates: nodes glide to their new places, new ones grow
 * out of their parent, the camera follows what you opened. Drag to pan,
 * pinch or ctrl-scroll to zoom, plain scroll to move.
 *
 * Data: /api/mind (the tree, filtered), /api/mind/fields (the Filter menu),
 * /api/mind/search, /api/mind/insight/:id and its /analyse.
 */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var stage = $("#stage"), world = $("#world"), edgesSvg = $("#edges"), drawer = $("#drawer"),
      body = $("#drawer-body"), meta = $("#km-meta"), empty = $("#empty");
  if (!stage) return;

  var PALETTE = ["#2563EB", "#0D9488", "#D97706", "#DB2777", "#7C3AED", "#059669", "#DC2626", "#0891B2", "#65A30D"];
  var EMERGING = "#64748B";
  var GLYPH = {
    event: '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>',
    data: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
    stance: '<path d="M4 22V4M4 4h13l-2 4 2 4H4"/>',
    risk: '<path d="M12 3 2 20h20L12 3Z"/><path d="M12 10v4M12 17v.01"/>',
    trend: '<path d="m3 17 6-6 4 4 8-8"/><path d="M14 7h7v7"/>',
    cause: '<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="M8 8l8 8"/>',
    structure: '<path d="M3 21h18M5 21V10M10 21V10M14 21V10M19 21V10M2 10l10-6 10 6"/>',
  };
  var TYPE_LABEL = {};
  function glyph(kind) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + (GLYPH[kind] || GLYPH.event) + "</svg>";
  }
  var CHEV = '<svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg>';
  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
  function phone() { return window.innerWidth < 1024; }

  /* ── state ─────────────────────────────────────────────────────────── */
  var data = null, filters = window.Filters ? Filters.fromURL() : [];
  var openDom = {}, openTop = {}, selected = null;
  var nodes = {};            // id -> {el, x, y, w, h, tx, ty, parent, color}
  var cam = { x: 24, y: 24, k: 1 };
  var colorOf = {};

  /* ── camera ────────────────────────────────────────────────────────── */
  function applyCam() { world.style.transform = "translate(" + cam.x + "px," + cam.y + "px) scale(" + cam.k + ")"; }
  var camAnim = null;
  function animateCam(to, ms) {
    cancelAnimationFrame(camAnim);
    var from = { x: cam.x, y: cam.y, k: cam.k }, t0 = performance.now(), dur = ms || 420;
    (function step(t) {
      var p = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - p, 3);
      cam.x = from.x + (to.x - from.x) * e; cam.y = from.y + (to.y - from.y) * e; cam.k = from.k + (to.k - from.k) * e;
      applyCam();
      if (p < 1) camAnim = requestAnimationFrame(step);
    })(t0);
  }
  function clampK(k) { return Math.max(0.25, Math.min(2.2, k)); }
  function zoomAt(px, py, k) {
    k = clampK(k);
    cam.x = px - (px - cam.x) * (k / cam.k); cam.y = py - (py - cam.y) * (k / cam.k); cam.k = k; applyCam();
  }
  function bbox(ids) {
    var x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    ids.forEach(function (id) {
      var n = nodes[id]; if (!n || n.dying) return;
      x0 = Math.min(x0, n.tx); y0 = Math.min(y0, n.ty); x1 = Math.max(x1, n.tx + n.w); y1 = Math.max(y1, n.ty + n.h);
    });
    return isFinite(x0) ? { x0: x0, y0: y0, x1: x1, y1: y1 } : null;
  }
  function frame(ids, opts) {
    var b = bbox(ids); if (!b) return;
    opts = opts || {};
    var W = stage.clientWidth, H = stage.clientHeight, pad = 24, bottom = phone() ? 70 : 0;
    var k = Math.min((W - pad * 2) / (b.x1 - b.x0), (H - pad * 2 - bottom) / (b.y1 - b.y0));
    k = clampK(Math.min(k, opts.maxK || 1.05));
    if (opts.minK) k = Math.max(k, opts.minK);
    var x = pad - b.x0 * k + Math.max(0, (W - pad * 2 - (b.x1 - b.x0) * k) / 2);
    var y = pad - b.y0 * k + (opts.top ? 0 : Math.max(0, (H - pad * 2 - bottom - (b.y1 - b.y0) * k) / 2));
    animateCam({ x: x, y: y, k: k });
  }

  /* pan, zoom, pinch, inertia */
  var ptrs = {}, drag = null, moved = 0, vel = { x: 0, y: 0 }, inertia = null;
  stage.addEventListener("pointerdown", function (e) {
    if (e.target.closest(".km-tools, .km-legend")) return;
    cancelAnimationFrame(inertia); cancelAnimationFrame(camAnim);
    ptrs[e.pointerId] = { x: e.clientX, y: e.clientY };
    var ids = Object.keys(ptrs);
    if (ids.length === 1) { drag = { x: e.clientX, y: e.clientY, t: performance.now() }; moved = 0; }
    if (ids.length === 2) {
      var a = ptrs[ids[0]], b = ptrs[ids[1]];
      drag = { pinch: Math.hypot(a.x - b.x, a.y - b.y), k: cam.k };
    }
  });
  window.addEventListener("pointermove", function (e) {
    if (!ptrs[e.pointerId]) return;
    ptrs[e.pointerId] = { x: e.clientX, y: e.clientY };
    var ids = Object.keys(ptrs);
    if (ids.length === 2 && drag && drag.pinch) {
      var a = ptrs[ids[0]], b = ptrs[ids[1]], r = stage.getBoundingClientRect();
      zoomAt((a.x + b.x) / 2 - r.left, (a.y + b.y) / 2 - r.top, drag.k * Math.hypot(a.x - b.x, a.y - b.y) / drag.pinch);
      moved = 99;
      return;
    }
    if (!drag || drag.pinch) return;
    var dx = e.clientX - drag.x, dy = e.clientY - drag.y, now = performance.now(), dt = Math.max(1, now - drag.t);
    moved += Math.abs(dx) + Math.abs(dy);
    if (moved > 4) stage.classList.add("dragging");
    cam.x += dx; cam.y += dy; applyCam();
    vel = { x: dx / dt * 16, y: dy / dt * 16 };
    drag.x = e.clientX; drag.y = e.clientY; drag.t = now;
  });
  function release(e) {
    if (!ptrs[e.pointerId]) return;
    delete ptrs[e.pointerId];
    stage.classList.remove("dragging");
    var left = Object.keys(ptrs);
    if (left.length) { drag = { x: ptrs[left[0]].x, y: ptrs[left[0]].y, t: performance.now() }; return; }
    var wasDrag = drag && !drag.pinch && moved > 4;
    drag = null;
    if (wasDrag && Math.hypot(vel.x, vel.y) > 1) {
      (function glide() {
        vel.x *= 0.92; vel.y *= 0.92; cam.x += vel.x; cam.y += vel.y; applyCam();
        if (Math.hypot(vel.x, vel.y) > 0.3) inertia = requestAnimationFrame(glide);
      })();
    }
  }
  window.addEventListener("pointerup", release);
  window.addEventListener("pointercancel", release);
  stage.addEventListener("wheel", function (e) {
    e.preventDefault();
    cancelAnimationFrame(camAnim); cancelAnimationFrame(inertia);
    var r = stage.getBoundingClientRect();
    if (e.ctrlKey || e.metaKey) zoomAt(e.clientX - r.left, e.clientY - r.top, cam.k * Math.exp(-e.deltaY * 0.01));
    else { cam.x -= e.deltaX; cam.y -= e.deltaY; applyCam(); }
  }, { passive: false });
  // A tap that was really a drag must not open a node.
  stage.addEventListener("click", function (e) { if (moved > 4) { e.stopPropagation(); e.preventDefault(); } }, true);

  function centreZoom(f) { zoomAt(stage.clientWidth / 2, stage.clientHeight / 2, cam.k * f); }
  $("#t-in").addEventListener("click", function () { centreZoom(1.25); });
  $("#t-out").addEventListener("click", function () { centreZoom(1 / 1.25); });
  $("#t-fit").addEventListener("click", function () { frame(Object.keys(nodes)); });
  $("#t-collapse").addEventListener("click", function () { openDom = {}; openTop = {}; layout(function () { frame(Object.keys(nodes), { maxK: 1, top: true }); }); });
  stage.addEventListener("keydown", function (e) {
    if (e.target !== stage) return;
    var step = 60;
    if (e.key === "ArrowLeft") cam.x += step; else if (e.key === "ArrowRight") cam.x -= step;
    else if (e.key === "ArrowUp") cam.y += step; else if (e.key === "ArrowDown") cam.y -= step;
    else if (e.key === "+" || e.key === "=") { centreZoom(1.2); return; }
    else if (e.key === "-") { centreZoom(1 / 1.2); return; }
    else return;
    e.preventDefault(); applyCam();
  });

  /* ── layout ────────────────────────────────────────────────────────── */
  function dims() {
    return window.innerWidth < 640
      ? { dw: 168, tw: 186, mw: 236, gap: 34, vg: 8, dg: 16 }
      : { dw: 210, tw: 232, mw: 290, gap: 56, vg: 9, dg: 22 };
  }
  function domId(d) { return "d:" + d.id; }
  function topId(d, t) { return "t:" + d.id + ":" + t.id; }

  function visible() {
    var out = [];
    (data ? data.domains : []).forEach(function (d) {
      var did = domId(d);
      out.push({ id: did, type: "dom", d: d, parent: null });
      if (!openDom[did]) return;
      d.topics.forEach(function (t) {
        var tid = topId(d, t);
        out.push({ id: tid, type: "top", d: d, t: t, parent: did });
        if (!openTop[tid]) return;
        t.items.forEach(function (m) { out.push({ id: "m:" + m.id, type: "mem", d: d, t: t, m: m, parent: tid }); });
      });
    });
    return out;
  }

  function ensureEl(v, D) {
    var n = nodes[v.id];
    if (!n || n.dying) {
      if (n) n.el.remove();
      var el = document.createElement("div");
      el.tabIndex = 0;
      el.setAttribute("role", "button");
      var p = v.parent && nodes[v.parent];
      n = nodes[v.id] = { el: el, x: p ? p.x : 0, y: p ? p.y : 0, w: 0, h: 0, parent: v.parent, fresh: true };
      el.style.opacity = "0";
      el.style.transform = "translate(" + n.x + "px," + n.y + "px)";
      el.addEventListener("click", function () { act(n.v); });
      el.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); act(n.v); } });
      world.appendChild(el);
    }
    n.v = v; n.parent = v.parent; n.color = colorOf[v.d.id];
    var el2 = n.el;
    el2.style.setProperty("--c", n.color);
    var w = v.type === "dom" ? D.dw : v.type === "top" ? D.tw : D.mw;
    el2.style.width = w + "px";
    if (v.type === "dom") {
      el2.className = "kn kn-dom" + (openDom[v.id] ? " open" : "");
      el2.innerHTML = '<span class="t">' + esc(v.d.title) + '</span><span class="cnt">' + v.d.count + "</span>" + CHEV;
      el2.setAttribute("aria-expanded", openDom[v.id] ? "true" : "false");
    } else if (v.type === "top") {
      el2.className = "kn kn-top" + (openTop[v.id] ? " open" : "");
      el2.innerHTML = '<span class="t">' + esc(v.t.title) + '</span><span class="cnt">' + v.t.items.length + "</span>" + CHEV;
      el2.setAttribute("aria-expanded", openTop[v.id] ? "true" : "false");
    } else {
      el2.className = "kn kn-mem" + (v.m.status === "contested" ? " contested" : "") + (selected === v.m.id ? " sel" : "");
      el2.innerHTML = '<span class="g" title="' + esc(TYPE_LABEL[v.m.kind] || v.m.kind) + '">' + glyph(v.m.kind) + '</span><span class="t">' + esc(v.m.claim) + "</span>";
    }
    n.w = w;
    return n;
  }

  var anim = null;
  function layout(after) {
    var D = dims(), vis = visible(), keep = {};
    vis.forEach(function (v) { keep[v.id] = ensureEl(v, D); });
    vis.forEach(function (v) { keep[v.id].h = keep[v.id].el.offsetHeight; });   // measure once, after all writes
    var X = { dom: 0, top: D.dw + D.gap, mem: D.dw + D.tw + D.gap * 2 };
    var byParent = {};
    vis.forEach(function (v) { if (v.parent) (byParent[v.parent] = byParent[v.parent] || []).push(v); });
    function place(v, top) {
      var n = keep[v.id], kids = byParent[v.id] || [], gap = v.type === "dom" ? D.vg + 3 : D.vg;
      n.tx = X[v.type];
      if (!kids.length) { n.ty = top; return n.h; }
      var cy = top, first = null, last = null;
      kids.forEach(function (k, i) {
        var h = place(k, cy);
        if (i === 0) first = keep[k.id];
        last = keep[k.id];
        cy += h + gap;
      });
      var blockH = cy - gap - top;
      // A short list centres on its parent; a long one hangs from it, so the
      // parent stays beside what you are reading.
      var mid = (first.ty + first.h / 2 + last.ty + last.h / 2) / 2;
      n.ty = kids.length > 5 ? first.ty : Math.max(top, mid - n.h / 2);
      return Math.max(blockH, n.ty + n.h - top);
    }
    var y = 0;
    vis.forEach(function (v) { if (v.type === "dom") y += place(v, y) + D.dg; });
    Object.keys(nodes).forEach(function (id) {      // gone: shrink into the parent
      if (keep[id]) return;
      var n = nodes[id], p = keep[n.parent] || keep[(nodes[n.parent] || {}).parent];
      n.tx = p ? p.tx : n.x; n.ty = p ? p.ty : n.y; n.dying = true;
    });
    run(after);
  }

  function run(after) {
    cancelAnimationFrame(anim);
    var t0 = performance.now(), dur = 380, from = {};
    Object.keys(nodes).forEach(function (id) { from[id] = { x: nodes[id].x, y: nodes[id].y }; });
    (function step(t) {
      var p = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - p, 3);
      Object.keys(nodes).forEach(function (id) {
        var n = nodes[id], f = from[id] || { x: n.tx, y: n.ty };
        n.x = f.x + (n.tx - f.x) * e; n.y = f.y + (n.ty - f.y) * e;
        n.el.style.transform = "translate(" + n.x + "px," + n.y + "px)";
        n.el.style.opacity = n.dying ? String(1 - e) : n.fresh ? String(e) : "";
      });
      drawEdges();
      if (p < 1) { anim = requestAnimationFrame(step); return; }
      Object.keys(nodes).forEach(function (id) {
        var n = nodes[id];
        if (n.dying) { n.el.remove(); delete nodes[id]; } else { n.fresh = false; n.el.style.opacity = ""; }
      });
      drawEdges();
      if (after) after();
    })(t0);
  }

  function drawEdges() {
    var out = [];
    Object.keys(nodes).forEach(function (id) {
      var n = nodes[id], p = n.parent && nodes[n.parent];
      if (!p) return;
      var x1 = p.x + p.w, y1 = p.y + p.h / 2, x2 = n.x, y2 = n.y + Math.min(n.h / 2, 18), mx = (x1 + x2) / 2;
      out.push('<path d="M' + x1 + "," + y1 + " C" + mx + "," + y1 + " " + mx + "," + y2 + " " + x2 + "," + y2 +
        '" stroke="' + n.color + '" stroke-opacity="' + (n.dying ? 0.15 : 0.5) + '"/>');
    });
    edgesSvg.innerHTML = out.join("");
  }

  /* ── actions ───────────────────────────────────────────────────────── */
  function act(v) {
    if (v.type === "dom") {
      var id = v.id, opening = !openDom[id];
      if (opening) openDom[id] = 1;
      else { delete openDom[id]; v.d.topics.forEach(function (t) { delete openTop[topId(v.d, t)]; }); }
      layout(function () {
        if (opening) frame([id].concat(v.d.topics.slice(0, phone() ? 6 : 14).map(function (t) { return topId(v.d, t); })), { maxK: 1, minK: phone() ? 0.8 : 0.6, top: true });
      });
      if (!phone()) showDomain(v.d);
    } else if (v.type === "top") {
      var tid = v.id, op = !openTop[tid];
      if (op) openTop[tid] = 1; else delete openTop[tid];
      layout(function () {
        if (op) frame(phone() ? v.t.items.slice(0, 4).map(function (m) { return "m:" + m.id; })
                              : [tid].concat(v.t.items.slice(0, 12).map(function (m) { return "m:" + m.id; })),
                      { maxK: 1, minK: phone() ? 0.9 : 0.6, top: true });
      });
      if (!phone()) showTopic(v.d, v.t);
    } else {
      select(v.m.id);
    }
  }

  function select(id) {
    if (selected && nodes["m:" + selected]) nodes["m:" + selected].el.classList.remove("sel");
    selected = id;
    if (nodes["m:" + id]) nodes["m:" + id].el.classList.add("sel");
    showMemory(id);
  }

  function find(pred) {
    var hit = null;
    (data ? data.domains : []).forEach(function (d) { d.topics.forEach(function (t) { if (!hit && pred(d, t)) hit = { d: d, t: t }; }); });
    return hit;
  }
  // Open the branch that holds a memory and bring it into view.
  function reveal(id) {
    var hit = find(function (d, t) { return t.items.some(function (m) { return m.id === id; }); });
    if (hit) {
      openDom[domId(hit.d)] = 1; openTop[topId(hit.d, hit.t)] = 1;
      layout(function () { frame(["m:" + id], { maxK: 1.05, minK: 0.85 }); });
    }
    select(id);
  }
  function revealTopic(tid) {
    var hit = find(function (d, t) { return String(t.id) === String(tid); });
    if (!hit) return;
    openDom[domId(hit.d)] = 1; openTop[topId(hit.d, hit.t)] = 1;
    layout(function () { frame([topId(hit.d, hit.t)].concat(hit.t.items.map(function (m) { return "m:" + m.id; })), { maxK: 1, top: true }); });
    if (!phone()) showTopic(hit.d, hit.t); else closeDrawer();
  }
  function revealDomain(did) {
    (data ? data.domains : []).forEach(function (d) {
      if (String(d.id) !== String(did)) return;
      openDom[domId(d)] = 1;
      layout(function () { frame([domId(d)].concat(d.topics.map(function (t) { return topId(d, t); })), { maxK: 1, top: true }); });
      if (!phone()) showDomain(d); else closeDrawer();
    });
  }

  /* ── drawer ────────────────────────────────────────────────────────── */
  function openDrawer() {
    drawer.hidden = false;
    requestAnimationFrame(function () { drawer.classList.add("open"); });
  }
  function closeDrawer() {
    if (selected && nodes["m:" + selected]) nodes["m:" + selected].el.classList.remove("sel");
    selected = null; showing = 0;
    if (phone()) {
      drawer.classList.remove("open");
      setTimeout(function () { if (!drawer.classList.contains("open")) drawer.hidden = true; }, 300);
    } else showHome();
  }
  $("#drawer-x").addEventListener("click", closeDrawer);
  (function () {   // swipe the sheet down to close it
    var y0 = null;
    $("#grip").addEventListener("pointerdown", function (e) { y0 = e.clientY; });
    window.addEventListener("pointerup", function (e) { if (y0 != null && e.clientY - y0 > 60) closeDrawer(); y0 = null; });
  })();

  function memCard(m, d) {
    var c = d ? colorOf[d.id] : (colorOf[m.domain_id] || EMERGING);
    return '<button type="button" class="lk" data-mem="' + m.id + '"><small><i style="background:' + (c || EMERGING) + '"></i>' + esc(m.topic || (d && d.title) || "") + "</small>" + esc(m.claim) + "</button>";
  }
  function wireLinks(root) {
    Array.prototype.forEach.call(root.querySelectorAll("[data-mem]"), function (b) { b.addEventListener("click", function () { reveal(+b.dataset.mem); }); });
    Array.prototype.forEach.call(root.querySelectorAll("[data-topic]"), function (b) { b.addEventListener("click", function () { revealTopic(b.dataset.topic); }); });
    Array.prototype.forEach.call(root.querySelectorAll("[data-dom]"), function (b) { b.addEventListener("click", function () { revealDomain(b.dataset.dom); }); });
  }

  function showHome() {
    if (!data) return;
    if (phone()) { drawer.classList.remove("open"); drawer.hidden = true; return; }
    var all = [];
    data.domains.forEach(function (d) { d.topics.forEach(function (t) { t.items.forEach(function (m) { all.push({ m: m, d: d, t: t }); }); }); });
    var fresh = all.filter(function (x) { return x.m.fresh; }).slice(0, 6);
    var contested = all.filter(function (x) { return x.m.status === "contested"; }).slice(0, 4);
    var linked = all.slice().sort(function (a, b) { return b.m.links - a.m.links; }).slice(0, 5);
    var nTopics = data.domains.reduce(function (s, d) { return s + d.topics.length; }, 0);
    function list(xs) { return '<div class="links">' + xs.map(function (x) { return memCard({ id: x.m.id, claim: x.m.claim, topic: x.t.title }, x.d); }).join("") + "</div>"; }
    var h = '<div class="dr-stats"><div><b>' + data.total + '</b><span>memories</span></div><div><b>' + nTopics + '</b><span>topics</span></div><div><b>' + data.domains.length + '</b><span>domains</span></div></div>';
    if (fresh.length) h += '<div class="dcard"><h3>Learned today</h3>' + list(fresh) + "</div>";
    if (contested.length) h += '<div class="dcard"><h3>Where reports disagree</h3>' + list(contested) + "</div>";
    if (linked.length) h += '<div class="dcard"><h3>Most connected</h3>' + list(linked) + "</div>";
    h += '<div class="dcard"><h3>How this works</h3><p>Every morning Alfred turns the day\'s reporting into memories: one line of knowledge, the reasoning behind it and the evidence for it. Each kind of memory ages at its own pace, from an event (two weeks) to a structural fact (a year). Restatements confirm a memory, newer facts replace it, and conflicts are flagged. Topics and domains form themselves from what the memories mean.</p></div>';
    body.innerHTML = h; wireLinks(body);
    drawer.hidden = false; drawer.classList.add("open");
  }

  function showDomain(d) {
    var c = colorOf[d.id];
    body.innerHTML = '<div class="dr-crumbs"><span class="dr-dom" style="--c:' + c + '">Domain</span></div>' +
      '<h2 class="dr-claim">' + esc(d.title) + "</h2>" + (d.summary ? '<p class="dr-why">' + esc(d.summary) + "</p>" : "") +
      '<div class="dcard"><h3>Topics <small>' + d.topics.length + '</small></h3><div class="links">' +
      d.topics.map(function (t) { return '<button type="button" class="lk" data-topic="' + t.id + '"><small><i style="background:' + c + '"></i>' + t.items.length + " memories</small>" + esc(t.title) + "</button>"; }).join("") +
      "</div></div>";
    wireLinks(body); openDrawer(); body.scrollTop = 0;
  }
  function showTopic(d, t) {
    var c = colorOf[d.id];
    body.innerHTML = '<div class="dr-crumbs"><button type="button" data-dom="' + d.id + '" class="dr-dom" style="--c:' + c + '">' + esc(d.title) + "</button></div>" +
      '<h2 class="dr-claim">' + esc(t.title) + "</h2>" + (t.summary ? '<p class="dr-why">' + esc(t.summary) + "</p>" : "") +
      '<div class="dcard"><h3>Memories <small>' + t.items.length + '</small></h3><div class="links">' +
      t.items.map(function (m) { return memCard({ id: m.id, claim: m.claim, topic: TYPE_LABEL[m.kind] }, d); }).join("") + "</div></div>";
    wireLinks(body); openDrawer(); body.scrollTop = 0;
  }

  function analysisHTML(a) {
    if (!a) return "";
    return '<div class="an-sec"><h4>What is happening</h4><p>' + esc(a.now) + "</p></div>" +
      '<div class="an-sec"><h4>Why</h4><p>' + esc(a.why) + "</p></div>" +
      '<div class="an-sec mk"><h4>What it means for markets</h4><p>' + esc(a.markets) + "</p></div>" +
      '<div class="an-sec"><h4>What would change the view</h4><p>' + esc(a.change) + "</p></div>";
  }

  var showing = 0;
  function showMemory(id) {
    showing = id;
    openDrawer();
    body.innerHTML = '<div class="skel" style="width:40%"></div><div class="skel" style="height:20px"></div><div class="skel" style="width:80%;height:20px"></div><div class="skel"></div><div class="skel"></div>';
    fetch("/api/mind/insight/" + id).then(function (r) { return r.json(); }).then(function (k) {
      if (showing !== id || k.error) return;
      var c = colorOf[k.domain_id || 0] || EMERGING;
      var ageTxt = k.status === "live" ? (k.days_left + " days left") : k.status;
      var h = '<div class="dr-crumbs">' + (k.domain ? '<button type="button" class="dr-dom" data-dom="' + (k.domain_id || 0) + '" style="--c:' + c + '">' + esc(k.domain) + "</button>" : "") +
        (k.topic ? '<button type="button" data-topic="' + (k.topic_id || 0) + '">' + esc(k.topic) + "</button>" : "") + "</div>" +
        '<h2 class="dr-claim">' + esc(k.claim) + "</h2>" +
        '<div class="dr-meta"><span class="tag">' + glyph(k.kind) + esc(TYPE_LABEL[k.kind] || k.kind) + "</span>" +
        '<span class="dr-meter" title="How well supported">Support <i><b style="width:' + Math.round((k.confidence || 0) * 100) + '%"></b></i></span>' +
        '<span class="tag">' + esc(ageTxt) + "</span>" + (k.status === "contested" ? '<span class="tag" style="background:var(--warn-soft);color:var(--warn)">Contested</span>' : "") + "</div>";
      if (k.why) h += '<p class="dr-why">' + esc(k.why) + "</p>";
      h += '<div class="dcard" id="an"><h3>Analysis <small>' + (k.analysis_at && !k.analysis_stale ? "updated " + String(k.analysis_at).slice(0, 10) : "") + "</small></h3>" +
        (k.analysis ? analysisHTML(k.analysis) : (k.reasoning ? '<div class="an-sec"><h4>Reasoning</h4><p>' + esc(k.reasoning) + "</p></div>" : "")) +
        (k.analysis_stale ? '<div class="an-wait" id="an-wait"><span class="dots"><i></i><i></i><i></i></span>' + (k.analysis ? "Refreshing with the newest sources…" : "Writing the full analysis…") + "</div>" : "") + "</div>";
      h += '<div id="an-chart"></div>';
      var total = k.source_count || 0, cols = ["#0F172A", "#475569", "#94A3B8", "#CBD5E1", "#E2E8F0"];
      h += '<div class="dcard"><h3>Evidence <small>' + total + (total === 1 ? " report" : " reports") + "</small></h3>" +
        (k.evidence ? '<p class="ev-line">' + esc(k.evidence) + "</p>" : "") +
        (k.outlets && k.outlets.length ? '<div class="ev-bar">' + k.outlets.slice(0, 5).map(function (o, i) { return '<span style="width:' + (o.n / Math.max(1, total) * 100) + "%;background:" + cols[i] + '"></span>'; }).join("") + "</div>" +
          '<div class="ev-out">' + k.outlets.slice(0, 5).map(function (o, i) { return '<span><i style="background:' + cols[i] + '"></i>' + esc(o.name) + " " + o.n + "</span>"; }).join("") + "</div>" : "") +
        (k.sources && k.sources.length ? '<ul class="ev-links">' + k.sources.map(function (s) {
          return '<li><a href="' + esc(s.url) + '" target="_blank" rel="noopener">' + esc(s.title) + "</a><span>" + esc(s.source + " · " + s.when) + "</span></li>"; }).join("") +
          (total > k.sources.length ? '<li class="more">and ' + (total - k.sources.length) + " earlier reports</li>" : "") + "</ul>" : "") + "</div>";
      if ((k.history && k.history.length) || k.conflict) {
        h += '<div class="dcard"><h3>History</h3><ul class="tl"><li class="now">Now: ' + esc(k.claim) + "</li>" +
          (k.history || []).map(function (p) { return "<li>" + esc(p.claim) + "<span>" + esc((p.note || "replaced") + (p.when ? " · " + p.when : "")) + "</span></li>"; }).join("") + "</ul>" +
          (k.conflict ? '<h3 style="margin-top:10px">Disputed by</h3><div class="links">' + memCard({ id: k.conflict.id, claim: k.conflict.claim, topic: k.conflict.status }) + "</div>" : "") + "</div>";
      }
      if (k.links && k.links.length) {
        h += '<div class="dcard"><h3>Connected knowledge</h3><div class="links">' + k.links.map(function (l) { return memCard({ id: l.id, claim: l.claim, topic: l.topic || l.domain, domain_id: l.domain_id }); }).join("") + "</div></div>";
      }
      body.innerHTML = h; wireLinks(body); body.scrollTop = 0;
      drawChart(k.chart);
      if (k.analysis_stale) {
        fetch("/api/mind/insight/" + id + "/analyse", { method: "POST" }).then(function (r) { return r.json(); }).then(function (res) {
          if (showing !== id) return;
          var wait = $("#an-wait"); if (wait) wait.remove();
          if (res.analysis && res.fresh) {
            $("#an").innerHTML = "<h3>Analysis <small>just written</small></h3>" + analysisHTML(res.analysis);
          } else if (res.capped) {
            $("#an").insertAdjacentHTML("beforeend", '<p class="an-wait">Today\'s fresh analyses are used up; this one refreshes tomorrow.</p>');
          }
          drawChart(res.chart);
        }).catch(function () { var w = $("#an-wait"); if (w) w.textContent = "Could not write the analysis just now."; });
      }
    });
  }
  function drawChart(spec) {
    var box = $("#an-chart"); if (!box || !spec || box.dataset.done) return;
    box.dataset.done = "1";
    box.innerHTML = '<div class="dcard dchart"><h3>In the market</h3><figure class="chart" data-chart="' + esc(spec.key) + '"><figcaption class="chart-head"><div class="t">' + esc(spec.title) + '</div><div class="s">' + esc(spec.subtitle || "") + '</div></figcaption><div class="chart-canvas"></div></figure></div>';
    window.MIA_CHARTS = window.MIA_CHARTS || {};
    window.MIA_CHARTS[spec.key] = spec;
    if (window.AlfredCharts) window.AlfredCharts.ensure(box.querySelector("[data-chart]"));
  }

  /* ── legend ────────────────────────────────────────────────────────── */
  function legend() {
    $("#legend-body").innerHTML = '<div><h4>Domains</h4>' + data.domains.map(function (d) {
      return '<div class="lg-row"><span class="lg-sw" style="background:' + colorOf[d.id] + '"></span>' + esc(d.title) + "</div>"; }).join("") + "</div>" +
      '<div><h4>Memory types</h4>' + Object.keys(GLYPH).map(function (k) {
        return '<div class="lg-row"><span class="lg-g">' + glyph(k) + "</span>" + esc(TYPE_LABEL[k] || k) + "</div>"; }).join("") +
      '<div class="lg-row"><span class="lg-dash"></span>Contested: reports disagree</div></div>';
  }

  /* ── load ──────────────────────────────────────────────────────────── */
  function load(first) {
    var q = filters.length ? "?f=" + encodeURIComponent(JSON.stringify(filters)) : "";
    return fetch("/api/mind" + q).then(function (r) { return r.json(); }).then(function (d) {
      data = d;
      TYPE_LABEL = d.types || TYPE_LABEL;
      colorOf = {};
      d.domains.forEach(function (dm, i) { colorOf[dm.id] = dm.id === 0 ? EMERGING : PALETTE[i % PALETTE.length]; });
      var nTopics = d.domains.reduce(function (s, x) { return s + x.topics.length; }, 0);
      meta.textContent = d.total + " memories · " + nTopics + " topics";
      empty.hidden = d.total > 0;
      Object.keys(nodes).forEach(function (id) { nodes[id].el.remove(); });
      nodes = {}; openDom = {}; openTop = {};
      if (filters.length && d.total <= 80) {
        d.domains.forEach(function (dm) { openDom[domId(dm)] = 1; dm.topics.forEach(function (t) { openTop[topId(dm, t)] = 1; }); });
      } else if (filters.length || d.domains.length === 1) {
        d.domains.forEach(function (dm) { openDom[domId(dm)] = 1; });
      }
      legend();
      layout(function () { frame(Object.keys(nodes), { maxK: 1, top: true }); });
      if (!selected) showHome();
    });
  }

  if (window.Filters) {
    Filters.mount($("#km-filters"), {
      value: filters,
      fields: function () { return fetch("/api/mind/fields").then(function (r) { return r.json(); }); },
      onChange: function (f) { filters = f; Filters.toURL(f); load(); },
    });
  }
  if (window.XSearch) {
    XSearch.mount($("#km-search"), {
      placeholder: "Search knowledge…",
      search: function (q) {
        return fetch("/api/mind/search?q=" + encodeURIComponent(q)).then(function (r) { return r.json(); }).then(function (r) {
          return [
            { group: "Domains", icon: "domain", items: r.domains.map(function (d) { return { label: d.title, data: { dom: d.id } }; }) },
            { group: "Topics", icon: "topic", items: r.topics.map(function (t) { return { label: t.title, sub: (t.n || 0) + " memories", data: { topic: t.id } }; }) },
            { group: "Memories", icon: "kind", items: r.memories.map(function (m) { return { label: m.claim, sub: m.topic, data: { mem: m.id } }; }) },
          ];
        });
      },
      pick: function (it) {
        if (it.data.mem) reveal(it.data.mem);
        else if (it.data.topic) revealTopic(it.data.topic);
        else if (it.data.dom) revealDomain(it.data.dom);
      },
    });
  }
  var rt;
  window.addEventListener("resize", function () { clearTimeout(rt); rt = setTimeout(function () { layout(); }, 160); });
  applyCam();
  load(true).then(function () {
    var m = /[?&]m=(\d+)/.exec(location.search);
    if (m) reveal(+m[1]);
  });
})();
