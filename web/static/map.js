/* What Alfred knows — a knowledge map.
 *
 * root → domains → topics → memories, laid out left to right. Domains and
 * topics are not chosen by us: Alfred re-clusters what it knows every
 * morning. Tapping a
 * node's ring opens or closes its branch; the tree re-flows with the tapped
 * node held still under the finger. Tapping an insight opens it in the panel:
 * why it matters, how well it is supported, what it replaced, what it
 * conflicts with, what it connects to elsewhere, and — folded away — the
 * reports it was built from. Filters reshape the whole tree.
 */
(function () {
  "use strict";
  var stage = document.getElementById("stage");
  if (!stage) return;
  var world = document.getElementById("world"), svg = document.getElementById("edges");
  var panel = document.getElementById("panel"), sub = document.getElementById("km-sub");
  var empty = document.getElementById("empty");

  var COLX = [0, 230, 460, 760];           // column x for each depth
  var GAP = 10, GAP_GROUP = 22;            // vertical gaps between siblings / branches
  var PALETTE = ["#8C2F39", "#2F4B7C", "#7A5A12", "#1F6F5C", "#5B3F8C", "#2B6C9E", "#3F7A2E", "#8A4B2A", "#4A5568"];
  var KIND = {};

  var data = null, root = null, byId = {}, open = { root: 1 }, els = {}, selected = null;
  var view = { x: 40, y: 40, k: 1 };
  var filt = { section: [], region: [], kind: [], days: "0", status: "", conf: "0", q: "", history: false };
  var firstLoad = true;

  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }

  /* ───────────────────────── data → tree ───────────────────────── */
  function build(d) {
    byId = {};
    KIND = d.types || {};
    var r = { id: "root", kind: "root", depth: 0, children: [] };
    d.domains.forEach(function (s, ix) {
      var sn = { id: "s:" + s.id, kind: "section", depth: 1, colour: s.id ? PALETTE[ix % PALETTE.length] : "#B5AFA3",
                 label: s.title, summary: s.summary, count: s.count, fresh: s.fresh, parent: r, children: [] };
      s.topics.forEach(function (t) {
        var tn = { id: "t:" + s.id + ":" + t.id, kind: "theme", depth: 2, label: t.title, summary: t.summary, count: t.items.length,
                   fresh: t.fresh, parent: sn, children: [] };
        t.items.forEach(function (i) {
          var inn = { id: "i:" + i.id, kind: "insight", depth: 3, d: i, parent: tn, children: [] };
          tn.children.push(inn); byId[inn.id] = inn;
        });
        sn.children.push(tn); byId[tn.id] = tn;
      });
      r.children.push(sn); byId[sn.id] = sn;
    });
    byId.root = r;
    return r;
  }

  function visible(n, out) {
    out.push(n);
    if (open[n.id]) n.children.forEach(function (c) { visible(c, out); });
    return out;
  }

  /* ───────────────────────── node elements ───────────────────────── */
  function nodeHTML(n) {
    if (n.kind === "root") {
      return '<div class="kn-root">What Alfred knows<small>' + data.total + ' memories' +
             (data.fresh ? ' · ' + data.fresh + ' new' : '') + '</small></div>';
    }
    if (n.kind === "section") {
      return '<div class="kn-section" style="--c:' + n.colour + '">' + esc(n.label) +
             (n.fresh ? '<span class="dot-new" title="new today"></span>' : '') +
             '<small>' + n.children.length + (n.children.length === 1 ? ' topic · ' : ' topics · ') + n.count + ' memories</small></div>';
    }
    if (n.kind === "theme") {
      return '<div class="kn-theme">' + esc(n.label) + (n.fresh ? '<span class="dot-new" title="' + n.fresh + ' new today"></span>' : '') +
             '<small>' + n.count + (n.count === 1 ? ' memory' : ' memories') + '</small></div>';
    }
    var i = n.d, bars = Math.max(1, Math.round(i.conf * 4)), ev = "";
    for (var b = 0; b < 4; b++) ev += '<i class="' + (b < bars ? "f" : "") + '"></i>';
    var tags = (i.fresh ? '<span class="tag new">New</span>' : "") +
               (i.status === "contested" ? '<span class="tag contested">Contested</span>' : "") +
               (i.status === "superseded" || i.status === "retired" ? '<span class="tag old">' + i.status + '</span>' : "");
    return '<div class="kn-insight">' + esc(i.claim) + '<div class="m">' + tags + '<span>' + (KIND[i.kind] || i.kind) +
           '</span><span class="ev" title="strength of evidence">' + ev + '</span>' +
           (i.seen > 1 ? '<span>seen ' + i.seen + '×</span>' : "") + (i.links ? '<span>↔ ' + i.links + '</span>' : "") +
           (i.status === "live" && i.left <= 5 ? '<span title="retires unless a report reconfirms it">fades in ' + i.left + 'd</span>' : "") + '</div></div>';
  }

  function ensureEl(n) {
    var e = els[n.id];
    if (!e) {
      e = document.createElement("div");
      e.className = "kn";
      e.dataset.id = n.id;
      e.innerHTML = nodeHTML(n);
      if (n.children.length) {
        var t = document.createElement("button");
        t.type = "button"; t.className = "tog"; t.setAttribute("aria-label", "Open or close");
        e.appendChild(t);
      }
      if (n.kind === "insight" && (n.d.status === "superseded" || n.d.status === "retired")) e.classList.add("retired");
      world.appendChild(e);
      els[n.id] = e;
      e._w = 0; e._h = 0;
    }
    var tog = e.querySelector(":scope > .tog");
    if (tog) tog.textContent = open[n.id] ? "−" : String(n.children.length);
    e.classList.toggle("open", !!open[n.id]);
    e.classList.toggle("sel", selected === n.id);
    return e;
  }

  /* ───────────────────────── layout ───────────────────────── */
  function layout() {
    var vis = visible(root, []), keep = {};
    vis.forEach(function (n) { var e = ensureEl(n); keep[n.id] = 1; e.style.visibility = "visible"; });
    Object.keys(els).forEach(function (id) { if (!keep[id]) { els[id].remove(); delete els[id]; } });
    vis.forEach(function (n) { var e = els[n.id]; n.w = e.offsetWidth; n.h = e.offsetHeight; });
    // subtree heights, bottom up
    (function span(n) {
      var kids = open[n.id] ? n.children : [];
      if (!kids.length) { n.span = n.h; return n.span; }
      var total = 0;
      kids.forEach(function (c, ix) { total += span(c) + (ix ? (c.kind === "insight" ? GAP : GAP_GROUP) : 0); });
      n.kidsSpan = total;
      n.span = Math.max(n.h, total);
      return n.span;
    })(root);
    // positions, top down
    (function place(n, top) {
      n.tx = COLX[n.depth];
      var kids = open[n.id] ? n.children : [];
      if (!kids.length) { n.ty = top + (n.span - n.h) / 2; return; }
      var y = top + (n.span - n.kidsSpan) / 2;
      kids.forEach(function (c, ix) {
        if (ix) y += c.kind === "insight" ? GAP : GAP_GROUP;
        place(c, y); y += c.span;
      });
      var first = kids[0], last = kids[kids.length - 1];
      n.ty = (first.ty + first.h / 2 + last.ty + last.h / 2) / 2 - n.h / 2;
    })(root, 0);
    return vis;
  }

  function edgePath(p, c) {
    var x1 = p.x + p.w, y1 = p.y + p.h / 2, x2 = c.x, y2 = c.y + c.h / 2, mx = (x1 + x2) / 2;
    return "M" + x1 + "," + y1 + " C" + mx + "," + y1 + " " + mx + "," + y2 + " " + x2 + "," + y2;
  }

  function paint(vis) {
    var paths = [], hot = {};
    if (selected && byId[selected]) { for (var n = byId[selected]; n; n = n.parent) hot[n.id] = 1; }
    vis.forEach(function (n) {
      var e = els[n.id];
      e.style.transform = "translate(" + n.x + "px," + n.y + "px)";
      if (n.parent && open[n.parent.id]) {
        paths.push('<path class="' + (hot[n.id] ? "hot" : "") + '" d="' + edgePath(n.parent, n) + '"/>');
      }
    });
    svg.innerHTML = paths.join("");
  }

  var anim = null;
  function render(anchorId) {
    var before = anchorId && byId[anchorId] && byId[anchorId].x != null ? { x: byId[anchorId].x, y: byId[anchorId].y } : null;
    var vis = layout();
    vis.forEach(function (n) {
      if (n.x == null) {   // new nodes grow out of their parent
        var p = n.parent;
        n.x = p && p.x != null ? p.x + 40 : n.tx;
        n.y = p && p.y != null ? p.y : n.ty;
      }
      n.fx = n.x; n.fy = n.y;
    });
    // hold the tapped node still on screen
    var v0 = { x: view.x, y: view.y }, v1 = { x: view.x, y: view.y };
    if (before) {
      var a = byId[anchorId];
      v1.x = view.x - (a.tx - before.x) * view.k;
      v1.y = view.y - (a.ty - before.y) * view.k;
      // An opened branch slides into view: the node and its children, as
      // much of them as fits, without losing the node itself.
      if (open[a.id] && a.children.length) {
        var W = stage.clientWidth, H = stage.clientHeight, pad = 24;
        var x0 = a.tx, x1 = a.tx, y0 = a.ty, y1 = a.ty + a.h;
        a.children.forEach(function (c) { x1 = Math.max(x1, c.tx + c.w); y0 = Math.min(y0, c.ty); y1 = Math.max(y1, c.ty + c.h); });
        var sx1 = v1.x + x1 * view.k, sx0 = v1.x + x0 * view.k;
        if (sx1 > W - pad) v1.x -= Math.min(sx1 - (W - pad), sx0 - pad);
        var sy0 = v1.y + y0 * view.k, sy1 = v1.y + y1 * view.k, ay = v1.y + a.ty * view.k;
        if (sy1 - sy0 <= H - 2 * pad) {
          if (sy0 < pad) v1.y += pad - sy0; else if (sy1 > H - pad) v1.y -= sy1 - (H - pad);
        } else {
          v1.y += Math.max(pad - sy0, 0) > 0 ? Math.min(pad - sy0, (H / 2) - ay) : 0;
        }
      }
    }
    cancelAnimationFrame(anim);
    var t0 = performance.now(), D = 280;
    (function step(now) {
      var t = Math.min(1, (now - t0) / D), e = 1 - Math.pow(1 - t, 3);
      vis.forEach(function (n) { n.x = n.fx + (n.tx - n.fx) * e; n.y = n.fy + (n.ty - n.fy) * e; });
      view.x = v0.x + (v1.x - v0.x) * e; view.y = v0.y + (v1.y - v0.y) * e;
      applyView(); paint(vis);
      if (t < 1) anim = requestAnimationFrame(step);
    })(t0);
  }

  /* ───────────────────────── pan & zoom ───────────────────────── */
  function applyView() { world.style.transform = "translate(" + view.x + "px," + view.y + "px) scale(" + view.k + ")"; }

  function bounds() {
    var vis = visible(root, []), x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    vis.forEach(function (n) { x0 = Math.min(x0, n.tx); y0 = Math.min(y0, n.ty); x1 = Math.max(x1, n.tx + n.w); y1 = Math.max(y1, n.ty + n.h); });
    return { x0: x0, y0: y0, x1: x1, y1: y1 };
  }
  function fit() {
    var b = bounds(), W = stage.clientWidth, H = stage.clientHeight, pad = 36;
    var k = Math.min(1, (W - 2 * pad) / (b.x1 - b.x0 + 24), (H - 2 * pad) / (b.y1 - b.y0));
    view.k = Math.max(0.25, k);
    view.x = pad - b.x0 * view.k;
    view.y = (H - (b.y1 - b.y0) * view.k) / 2 - b.y0 * view.k;
    applyView();
  }
  function zoomAt(f, cx, cy) {
    var k = Math.max(0.2, Math.min(2.2, view.k * f));
    view.x = cx - (cx - view.x) * (k / view.k);
    view.y = cy - (cy - view.y) * (k / view.k);
    view.k = k; applyView();
  }
  function centreOn(n) {
    var W = stage.clientWidth, H = stage.clientHeight;
    view.x = W * 0.42 - (n.tx + n.w / 2) * view.k;
    view.y = H / 2 - (n.ty + n.h / 2) * view.k;
  }

  var drag = null, pointers = {};
  stage.addEventListener("pointerdown", function (e) {
    if (e.target.closest(".kn") || e.target.closest(".km-tools")) return;
    pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
    stage.setPointerCapture(e.pointerId);
    drag = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y };
    stage.classList.add("dragging");
  });
  stage.addEventListener("pointermove", function (e) {
    if (!pointers[e.pointerId]) return;
    var ids = Object.keys(pointers);
    if (ids.length === 2) {          // pinch
      var o = pointers[ids[0]], p = pointers[ids[1]];
      var d0 = Math.hypot(o.x - p.x, o.y - p.y);
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      o = pointers[ids[0]]; p = pointers[ids[1]];
      var d1 = Math.hypot(o.x - p.x, o.y - p.y), r = stage.getBoundingClientRect();
      if (d0 > 0) zoomAt(d1 / d0, (o.x + p.x) / 2 - r.left, (o.y + p.y) / 2 - r.top);
      return;
    }
    pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
    if (drag) { view.x = drag.vx + e.clientX - drag.x; view.y = drag.vy + e.clientY - drag.y; applyView(); }
  });
  function up(e) { delete pointers[e.pointerId]; if (!Object.keys(pointers).length) { drag = null; stage.classList.remove("dragging"); } }
  stage.addEventListener("pointerup", up);
  stage.addEventListener("pointercancel", up);
  stage.addEventListener("wheel", function (e) {
    e.preventDefault();
    var r = stage.getBoundingClientRect();
    if (e.ctrlKey || e.metaKey) zoomAt(Math.exp(-e.deltaY * 0.01), e.clientX - r.left, e.clientY - r.top);
    else { view.x -= e.deltaX; view.y -= e.deltaY; applyView(); }
  }, { passive: false });

  /* ───────────────────────── interaction ───────────────────────── */
  world.addEventListener("click", function (e) {
    var el = e.target.closest(".kn");
    if (!el) return;
    var n = byId[el.dataset.id];
    if (!n) return;
    if (e.target.closest(".tog") || n.kind !== "insight") {
      if (n.children.length) toggle(n);
      if (n.kind === "theme") showTheme(n);
      if (n.kind === "section") showSection(n);
      return;
    }
    select(n.id);
  });

  function toggle(n) {
    if (open[n.id]) delete open[n.id]; else open[n.id] = 1;
    render(n.id);
  }

  function reveal(id) {
    var n = byId[id];
    if (!n) return false;
    for (var p = n.parent; p; p = p.parent) open[p.id] = 1;
    layout();
    centreOn(n);
    render(null);
    var e = els[id];
    if (e) { e.classList.remove("flash"); void e.offsetWidth; e.classList.add("flash"); }
    return true;
  }

  function select(id) {
    selected = id;
    Object.keys(els).forEach(function (k) { els[k].classList.toggle("sel", k === id); });
    paint(visible(root, []));
    showInsight(+id.split(":")[1]);
  }

  /* ───────────────────────── the panel ───────────────────────── */
  function home() {
    var all = Object.keys(byId).filter(function (k) { return k.indexOf("i:") === 0; }).map(function (k) { return byId[k]; });
    var fresh = all.filter(function (n) { return n.d.fresh; }).sort(function (a, b) { return b.d.conf - a.d.conf; }).slice(0, 8);
    var contested = all.filter(function (n) { return n.d.status === "contested"; }).slice(0, 6);
    var fading = all.filter(function (n) { return n.d.status === "live" && n.d.left <= 5; }).sort(function (a, b) { return a.d.left - b.d.left; }).slice(0, 5);
    var linked = all.filter(function (n) { return n.d.links; }).sort(function (a, b) { return b.d.links - a.d.links; }).slice(0, 5);
    function list(ns) {
      return '<ul class="plist">' + ns.map(function (n) {
        return '<li><button data-go="' + n.id + '">' + esc(n.d.claim) + '<small>' + esc(n.parent.parent.label + " › " + n.parent.label) + '</small></button></li>';
      }).join("") + '</ul>';
    }
    var h = '<div class="panel-home"><div class="kick">Today</div>';
    h += fresh.length ? '<h3 style="border:0;padding:0;margin-top:0">Learned today</h3>' + list(fresh)
                      : '<p>Nothing new was learned in the last day under these filters.</p>';
    if (contested.length) h += '<h3>Where reports disagree</h3>' + list(contested);
    if (linked.length) h += '<h3>Most connected</h3>' + list(linked);
    if (fading.length) h += '<h3>Fading — retires unless reconfirmed</h3>' + list(fading);
    h += '<h3>How this works</h3><p>Every morning, with the paper, Alfred reads the day\'s reporting and updates its memory: new knowledge is added, restated knowledge is confirmed and its clock restarts, outdated knowledge is replaced, and conflicting claims stay marked until the evidence settles them.</p>' +
         '<p>Each kind of memory ages at its own pace — an event in about two weeks, a data point in six, a policy position in two months, a trend in three, a cause in six, a structural fact in a year — and is retired if nothing reconfirms it. The domains and topics are not fixed: Alfred re-clusters everything it knows every morning, keeping a topic\'s name while most of it holds.</p>' +
         '<p>Each memory carries its reasoning and one line on what its evidence says together. The reports themselves are linked, not summarised, so a memory stays short however many sources back it.</p></div>';
    panel.innerHTML = h;
  }

  function showSection(n) {
    var h = '<button class="back" data-home>← Today</button><div class="kick">Domain</div><h2>' + esc(n.label) + '</h2>';
    h += '<p class="why">' + (n.summary ? esc(n.summary) + ' ' : '') + n.count + ' memories in ' + n.children.length + (n.children.length === 1 ? ' topic.' : ' topics.') + '</p><h3>Topics</h3><ul class="plist">' +
      n.children.map(function (t) { return '<li><button data-open="' + t.id + '">' + esc(t.label) + '<small>' + t.count + ' memories' + (t.fresh ? ' · ' + t.fresh + ' new' : '') + '</small></button></li>'; }).join("") + '</ul>';
    panel.innerHTML = h;
  }

  function showTheme(n) {
    var h = '<button class="back" data-home>← Today</button><div class="kick">' + esc(n.parent.label) + '</div><h2>' + esc(n.label) + '</h2>';
    if (n.summary) h += '<p class="why">' + esc(n.summary) + '</p>';
    h += '<h3>What is known</h3><ul class="plist">' + n.children.map(function (c) {
      return '<li><button data-go="' + c.id + '">' + esc(c.d.claim) + '<small>' + (KIND[c.d.kind] || "") + (c.d.fresh ? " · new today" : "") + (c.d.status === "contested" ? " · contested" : "") + '</small></button></li>';
    }).join("") + '</ul>';
    panel.innerHTML = h;
  }

  function showInsight(iid) {
    panel.innerHTML = '<p class="why">Loading…</p>';
    fetch("/api/mind/insight/" + iid).then(function (r) { return r.json(); }).then(function (k) {
      if (k.error) { panel.innerHTML = '<p class="why">' + esc(k.error) + '</p>'; return; }
      var h = '<button class="back" data-home>← Today</button>';
      h += '<div class="kick">' + esc(k.domain || "Emerging") + (k.topic ? " › " + esc(k.topic) : "") + '</div>';
      h += '<h2>' + esc(k.claim) + '</h2>';
      if (k.why) h += '<p class="why">' + esc(k.why) + '</p>';
      if (k.reasoning) h += '<h3>Reasoning</h3><p class="reason">' + esc(k.reasoning) + '</p>';
      // The evidence: one line for what the sources say together, then the
      // sources themselves as plain links — never summarised one by one.
      h += '<div class="evidence"><div class="ev-head">Evidence · ' + k.source_count + (k.source_count === 1 ? ' report' : ' reports') + '</div>';
      if (k.evidence) h += '<p class="ev-line">' + esc(k.evidence) + '</p>';
      if (k.outlets.length) h += '<p class="ev-outlets">' + k.outlets.map(function (o) { return esc(o.name) + (o.n > 1 ? ' <b>' + o.n + '</b>' : ''); }).join(' · ') + '</p>';
      if (k.sources.length) h += '<ul class="ev-links">' + k.sources.map(function (s) {
        return '<li><a href="' + esc(s.url) + '" target="_blank" rel="noopener">' + esc(s.title) + '</a> <span>' + esc(s.source + ', ' + s.when) + '</span></li>'; }).join("") +
        (k.source_count > k.sources.length ? '<li class="more">and ' + (k.source_count - k.sources.length) + ' earlier reports</li>' : '') + '</ul>';
      h += '</div>';
      if (k.status === "contested") h += '<p class="note contested"><b>Contested.</b> ' + esc(k.note || "Reports conflict on this.") + '</p>';
      if (k.status === "superseded" || k.status === "retired") h += '<p class="note old"><b>' + (k.status === "retired" ? "Retired" : "Replaced") + '.</b> ' + esc(k.note || "") + '</p>';
      h += '<dl class="facts">' +
        '<div><dt>Evidence</dt><dd>' + (k.confidence >= 0.85 ? "Confirmed" : k.confidence >= 0.6 ? "Several sources" : "One source") +
        '<div class="meter"><span style="width:' + Math.round(k.confidence * 100) + '%"></span></div></dd></div>' +
        '<div><dt>Memory</dt><dd>' + esc(k.type) + '</dd></div>' +
        '<div><dt>First known</dt><dd>' + esc(k.first_seen) + '</dd></div>' +
        '<div><dt>Last confirmed</dt><dd>' + esc(k.last_confirmed) + (k.confirmations > 1 ? " · " + k.confirmations + "×" : "") + '</dd></div>' +
        (k.status === "live" ? '<div><dt>Holds for</dt><dd>' + k.days_left + ' more days unless reconfirmed<div class="meter"><span style="width:' + Math.round(100 * k.days_left / k.shelf_days) + '%"></span></div></dd></div>' : "") +
        (k.regions && k.regions.length ? '<div><dt>About</dt><dd>' + esc(k.regions.join(", ")) + '</dd></div>' : "") +
        '<div><dt>Desk</dt><dd>' + esc(k.section) + '</dd></div></dl>';
      if (k.conflict) h += '<h3>In conflict with</h3><ul class="plist"><li><button data-go="i:' + k.conflict.id + '">' + esc(k.conflict.claim) + '<small>' + esc(k.conflict.status) + '</small></button></li></ul>';
      if (k.links.length) h += '<h3>Connects to</h3><ul class="plist">' + k.links.map(function (l) {
        return '<li><button data-go="i:' + l.id + '">' + esc(l.claim) + '<small>' + esc(l.where) + '</small></button></li>'; }).join("") + '</ul>';
      if (k.history.length) h += '<h3>Earlier understanding</h3><ul class="plist hist">' + k.history.map(function (p) {
        return '<li><span>' + esc(p.claim) + '</span><small>' + esc((p.note || "") + (p.when ? " · " + p.when : "")) + '</small></li>'; }).join("") + '</ul>';
      if (k.stories.length) h += '<h3>Stories it comes from</h3><ul class="plist">' + k.stories.map(function (s) {
        return '<li>' + esc(s.title) + '</li>'; }).join("") + '</ul>';
      panel.innerHTML = h;
      panel.scrollTop = 0;
    });
  }

  panel.addEventListener("click", function (e) {
    var b = e.target.closest("[data-go],[data-open],[data-home]");
    if (!b) return;
    if (b.hasAttribute("data-home")) { selected = null; render(null); home(); return; }
    if (b.dataset.open) { var n = byId[b.dataset.open]; open[n.id] = 1; reveal(n.id); showTheme(n); return; }
    var id = b.dataset.go;
    if (!byId[id]) { showInsight(+id.split(":")[1]); return; }   // filtered out of the map: still readable
    reveal(id); select(id);
  });

  /* ───────────────────────── filters ───────────────────────── */
  function qs() {
    var p = [];
    if (filt.section.length) p.push("section=" + filt.section.join(","));
    if (filt.region.length) p.push("region=" + filt.region.join(","));
    if (filt.kind.length) p.push("kind=" + filt.kind.join(","));
    if (filt.days !== "0") p.push("days=" + filt.days);
    if (filt.status) p.push("status=" + filt.status);
    if (filt.conf !== "0") p.push("conf=" + filt.conf);
    if (filt.q) p.push("q=" + encodeURIComponent(filt.q));
    if (filt.history) p.push("history=1");
    return p.join("&");
  }
  function narrowed() { return filt.section.length || filt.region.length || filt.kind.length || filt.days !== "0" || filt.status || filt.conf !== "0" || filt.q; }

  function load() {
    fetch("/api/mind?" + qs()).then(function (r) { return r.json(); }).then(function (d) {
      data = d;
      d.fresh = d.domains.reduce(function (a, s) { return a + s.fresh; }, 0);
      Object.keys(els).forEach(function (k) { els[k].remove(); });
      els = {};
      var keepOpen = open;
      root = build(d);
      open = { root: 1 };
      Object.keys(keepOpen).forEach(function (k) { if (byId[k]) open[k] = 1; });
      if (narrowed() || d.domains.length === 1) {
        d.domains.forEach(function (s) { open["s:" + s.id] = 1; });
        if (narrowed() && d.total <= 80) Object.keys(byId).forEach(function (k) { if (k.indexOf("t:") === 0) open[k] = 1; });
      }
      empty.hidden = d.total > 0;
      var contested = 0;
      d.domains.forEach(function (s) { s.topics.forEach(function (t) { t.items.forEach(function (i) { if (i.status === "contested") contested++; }); }); });
      sub.innerHTML = '<b>' + d.total + '</b> memories in <b>' + d.domains.reduce(function (a, s) { return a + s.topics.length; }, 0) + '</b> topics' + (d.fresh ? ' · <b class="r">' + d.fresh + ' new today</b>' : '') +
        (contested ? ' · ' + contested + ' contested' : '') +
        (d.refreshed ? ' · updated ' + new Date(d.refreshed).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }) : ' · not built yet');
      if (firstLoad) regionChips(d.regions);
      layout();
      Object.keys(byId).forEach(function (k) { var n = byId[k]; n.x = n.tx; n.y = n.ty; });
      if (firstLoad || narrowed()) fit();
      render(null);
      if (!selected) home();
      firstLoad = false;
    });
  }

  var NAMES = { US: "United States", AU: "Australia", IN: "India", CN: "China", GB: "United Kingdom", JP: "Japan", DE: "Germany",
                FR: "France", IL: "Israel", RU: "Russia", UA: "Ukraine", IR: "Iran", CA: "Canada", EU: "European Union",
                KE: "Kenya", BR: "Brazil", SA: "Saudi Arabia", KR: "South Korea", MX: "Mexico", ID: "Indonesia" };
  function regionChips(list) {
    var box = document.getElementById("f-region"), first = ["US", "AU", "IN"];
    var codes = first.concat(list.filter(function (c) { return first.indexOf(c) < 0; })).slice(0, 14);
    box.innerHTML = codes.map(function (c) { return '<button type="button" data-v="' + c + '">' + esc(NAMES[c] || c) + '</button>'; }).join("");
    chips(box, "region");
  }
  function chips(box, key) {
    box.addEventListener("click", function (e) {
      var b = e.target.closest("button"); if (!b) return;
      b.classList.toggle("on");
      filt[key] = Array.prototype.filter.call(box.querySelectorAll("button.on"), function () { return true; }).map(function (x) { return x.dataset.v; });
      load();
    });
  }
  function seg(box, key) {
    box.addEventListener("click", function (e) {
      var b = e.target.closest("button"); if (!b) return;
      box.querySelectorAll("button").forEach(function (x) { x.classList.toggle("on", x === b); });
      filt[key] = b.dataset.v; load();
    });
  }
  chips(document.getElementById("f-section"), "section");
  chips(document.getElementById("f-kind"), "kind");
  seg(document.getElementById("f-days"), "days");
  seg(document.getElementById("f-status"), "status");
  seg(document.getElementById("f-conf"), "conf");
  document.getElementById("f-history").addEventListener("change", function () { filt.history = this.checked; load(); });
  var qt;
  document.getElementById("f-q").addEventListener("input", function () {
    var v = this.value.trim(); clearTimeout(qt); qt = setTimeout(function () { filt.q = v; load(); }, 300);
  });
  document.getElementById("f-clear").addEventListener("click", function () {
    filt = { section: [], region: [], kind: [], days: "0", status: "", conf: "0", q: "", history: false };
    document.querySelectorAll(".km-filters .on").forEach(function (b) { b.classList.remove("on"); });
    document.querySelectorAll(".f-seg").forEach(function (s) { s.querySelector("button").classList.add("on"); });
    document.getElementById("f-history").checked = false;
    document.getElementById("f-q").value = "";
    open = { root: 1 }; firstLoad = true; load();
  });

  document.getElementById("t-fit").onclick = function () { fit(); };
  document.getElementById("t-open").onclick = function () { Object.keys(byId).forEach(function (k) { if (k[0] !== "i") open[k] = 1; }); layout(); render(null); fit(); };
  document.getElementById("t-close").onclick = function () { open = { root: 1 }; layout(); render(null); fit(); };
  document.getElementById("t-in").onclick = function () { zoomAt(1.2, stage.clientWidth / 2, stage.clientHeight / 2); };
  document.getElementById("t-out").onclick = function () { zoomAt(1 / 1.2, stage.clientWidth / 2, stage.clientHeight / 2); };
  window.addEventListener("resize", function () { if (root) fit(); });

  load();
})();
