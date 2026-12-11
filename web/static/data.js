/* The data tab: dashboards of charts the reader builds.
 *
 * A dashboard is a list of cards; a card is either a chart request
 * ({series, transform, type, period, title}) recomputed by /api/chart/custom on
 * every load, or a ready-made figure from the standing chart pack. Layout is
 * saved to /api/dashboards on every change. */
(function () {
  "use strict";

  var D = window.ALFRED_DATA || {};
  // The panel is its own stacking context; the sheet must sit above all of it.
  ["db-scrim", "db-sheet"].forEach(function (id) { document.body.appendChild(document.getElementById(id)); });
  var boards = D.boards || [];
  var CAT = {};
  (D.catalogue || []).forEach(function (c) { CAT[c.id] = c; });
  var PALETTE = ["#2563EB", "#F2652A", "#0D9488", "#7C3AED", "#D97706", "#DB2777", "#0F172A", "#65A30D"];
  var NAMES = {
    transform: { level: "Level", rebased: "% change", yoy: "Year on year", ratio: "Ratio A/B",
                 corr: "Correlation", zscore: "Z-score", performance: "Performance" },
    type: { line: "Line", bar: "Bar", scatter: "Scatter", heatmap: "Heatmap" }
  };
  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  };
  var SVG = {
    edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    wide: '<path d="M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M3 16v3a2 2 0 0 0 2 2h3M16 21h3a2 2 0 0 0 2-2v-3"/>',
    up: '<path d="m18 15-6-6-6 6"/>', down: '<path d="m6 9 6 6 6-6"/>',
    del: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/>',
    grip: '<circle cx="9" cy="6" r="1"/><circle cx="15" cy="6" r="1"/><circle cx="9" cy="12" r="1"/><circle cx="15" cy="12" r="1"/><circle cx="9" cy="18" r="1"/><circle cx="15" cy="18" r="1"/>'
  };
  var icon = function (k) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + SVG[k] + "</svg>";
  };

  function api(method, url, body) {
    return fetch(url, {
      method: method, headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body)
    }).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        return j;
      });
    });
  }

  /* ── state ─────────────────────────────────────────────────────────── */
  var current = null;
  function board() { return boards.filter(function (b) { return b.id === current; })[0]; }
  function layout() { var b = board(); return (b && b.layout) || []; }
  function pick(id) {
    current = id;
    var u = new URL(location.href);
    u.searchParams.set("b", id);
    history.replaceState(null, "", u);
    renderTabs();
    renderGrid();
  }
  function save() {
    var b = board();
    if (!b) return;
    api("PUT", "/api/dashboards/" + b.id, { layout: b.layout }).then(function (row) {
      b.layout = row.layout;
    }).catch(function (e) { console.warn("save failed", e); });
  }

  /* ── tabs ──────────────────────────────────────────────────────────── */
  function renderTabs() {
    var t = $("db-tabs");
    t.innerHTML = boards.map(function (b) {
      return '<button type="button" data-id="' + b.id + '" class="' + (b.id === current ? "on" : "") + '">' + esc(b.name) + "</button>";
    }).join("") + '<button type="button" class="new" data-new="1">+ New</button>';
  }
  $("db-tabs").addEventListener("click", function (e) {
    var btn = e.target.closest("button");
    if (!btn) return;
    if (btn.dataset.new) {
      var name = prompt("Name the new dashboard");
      if (!name) return;
      api("POST", "/api/dashboards", { name: name, layout: [] }).then(function (row) {
        boards.push(row);
        pick(row.id);
      });
      return;
    }
    pick(Number(btn.dataset.id));
  });

  $("db-menu-btn").addEventListener("click", function (e) {
    e.stopPropagation();
    $("db-menu").hidden = !$("db-menu").hidden;
  });
  document.addEventListener("click", function () { $("db-menu").hidden = true; });
  $("db-menu").addEventListener("click", function (e) {
    var act = e.target.dataset.act, b = board();
    if (!act || !b) return;
    if (act === "rename") {
      var name = prompt("Rename dashboard", b.name);
      if (!name) return;
      api("PUT", "/api/dashboards/" + b.id, { name: name }).then(function (row) { b.name = row.name; renderTabs(); });
    } else if (act === "delete") {
      if (!confirm('Delete "' + b.name + '"? Its charts go with it.')) return;
      api("DELETE", "/api/dashboards/" + b.id).then(function () {
        boards = boards.filter(function (x) { return x.id !== b.id; });
        if (!boards.length) { location.href = "/data"; return; }   // the server makes a starter one
        pick(boards[0].id);
      });
    }
  });

  /* ── drawing ───────────────────────────────────────────────────────── */
  function scatterOption(spec) {
    var xs = spec.points.map(function (p) { return p[0]; });
    var lo = Math.min.apply(null, xs), hi = Math.max.apply(null, xs);
    var f = spec.fit || [0, 0];
    var T3 = "#6B7280", LINE = "#DDE2EE";
    var axis = function (name) {
      return { type: "value", name: name, nameLocation: "middle", nameGap: 26, scale: true,
               nameTextStyle: { color: T3, fontSize: 11 }, axisLabel: { color: T3, fontSize: 10 },
               axisLine: { lineStyle: { color: LINE } }, splitLine: { lineStyle: { color: LINE, type: [3, 4] } } };
    };
    return {
      animationDuration: 500, grid: { left: 44, right: 14, top: 14, bottom: 40 },
      tooltip: { trigger: "item", formatter: function (p) {
        return p.seriesIndex ? "Fitted line" : spec.xName + ": " + p.value[0].toFixed(2) + "<br>" + spec.yName + ": " + p.value[1].toFixed(2);
      } },
      xAxis: axis(spec.xName), yAxis: axis(spec.yName),
      series: [
        { type: "scatter", data: spec.points, symbolSize: 5, itemStyle: { color: "#2563EB", opacity: 0.45 } },
        { type: "line", data: [[lo, f[0] * lo + f[1]], [hi, f[0] * hi + f[1]]], showSymbol: false,
          lineStyle: { color: "#F2652A", width: 2 }, silent: true }
      ]
    };
  }

  function draw(node, spec) {
    if (spec.type === "scatter") {
      if (node._chart) node._chart.dispose();
      var canvas = node.querySelector(".chart-canvas");
      canvas.style.height = (window.innerWidth < 640 ? 260 : 320) + "px";
      node._chart = echarts.init(canvas, null, { renderer: "canvas" });
      node._chart.setOption(scatterOption(spec));
      return;
    }
    window.AlfredCharts.draw(node, spec);
  }
  var resizeTimer;
  window.addEventListener("resize", function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () {
      document.querySelectorAll(".chart").forEach(function (n) { if (n._chart) n._chart.resize(); });
    }, 160);
  });

  function fetchSpec(item) {
    if (item.template) {
      return fetch("/api/chart/" + encodeURIComponent(item.template)).then(function (r) {
        return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "missing"); return j; });
      });
    }
    return api("POST", "/api/chart/custom", item.req);
  }

  /* ── grid ──────────────────────────────────────────────────────────── */
  function renderGrid() {
    var g = $("db-grid"), items = layout();
    $("db-empty").hidden = items.length > 0;
    g.innerHTML = items.map(function (it, i) {
      return '<article class="db-card' + (it.wide ? " wide" : "") + '" data-i="' + i + '" draggable="false">' +
        '<div class="db-card-head"><div class="db-card-titles"><h3>' + esc((it.req && it.req.title) || "Loading…") + '</h3><p class="sub"></p></div>' +
        '<div class="db-card-tools">' +
        '<button type="button" class="grip" data-a="grip" aria-label="Drag to reorder" title="Drag to reorder">' + icon("grip") + "</button>" +
        '<button type="button" class="mv" data-a="up" aria-label="Move earlier"' + (i === 0 ? " hidden" : "") + ">" + icon("up") + "</button>" +
        '<button type="button" class="mv" data-a="down" aria-label="Move later"' + (i === items.length - 1 ? " hidden" : "") + ">" + icon("down") + "</button>" +
        (it.req ? '<button type="button" data-a="edit" aria-label="Edit chart" title="Edit">' + icon("edit") + "</button>" : "") +
        '<button type="button" data-a="wide" aria-label="Toggle full width" title="Full width">' + icon("wide") + "</button>" +
        '<button type="button" data-a="del" aria-label="Remove chart" title="Remove">' + icon("del") + "</button>" +
        "</div></div>" +
        '<div class="db-loading"></div><div class="chart" hidden><div class="chart-canvas"></div></div></article>';
    }).join("");
    items.forEach(function (it, i) {
      var card = g.querySelector('[data-i="' + i + '"]');
      fetchSpec(it).then(function (spec) {
        card.querySelector("h3").textContent = spec.title || "Chart";
        card.querySelector(".sub").textContent = spec.subtitle || "";
        card.querySelector(".db-loading").remove();
        var node = card.querySelector(".chart");
        node.hidden = false;
        draw(node, spec);
      }).catch(function (e) {
        var l = card.querySelector(".db-loading");
        if (l) l.outerHTML = '<p class="db-err">' + esc(e.message) + "</p>";
      });
    });
  }

  $("db-grid").addEventListener("click", function (e) {
    var btn = e.target.closest("button[data-a]");
    if (!btn) return;
    var card = btn.closest(".db-card"), i = Number(card.dataset.i), items = layout();
    var a = btn.dataset.a;
    if (a === "del") {
      items.splice(i, 1);
    } else if (a === "wide") {
      items[i].wide = !items[i].wide;
    } else if (a === "up" && i > 0) {
      items.splice(i - 1, 0, items.splice(i, 1)[0]);
    } else if (a === "down" && i < items.length - 1) {
      items.splice(i + 1, 0, items.splice(i, 1)[0]);
    } else if (a === "edit") {
      openSheet(i);
      return;
    } else {
      return;
    }
    save();
    renderGrid();
  });

  /* Drag to reorder (desktop): the grip arms the card, the drop moves it. */
  var dragFrom = null;
  $("db-grid").addEventListener("pointerdown", function (e) {
    var grip = e.target.closest('[data-a="grip"]');
    if (grip) grip.closest(".db-card").draggable = true;
  });
  $("db-grid").addEventListener("dragstart", function (e) {
    var card = e.target.closest(".db-card");
    if (!card) return;
    dragFrom = Number(card.dataset.i);
    card.classList.add("dragging");
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(dragFrom));
  });
  $("db-grid").addEventListener("dragover", function (e) {
    var card = e.target.closest(".db-card");
    if (dragFrom === null || !card) return;
    e.preventDefault();
    document.querySelectorAll(".db-card.over").forEach(function (c) { c.classList.remove("over"); });
    if (Number(card.dataset.i) !== dragFrom) card.classList.add("over");
  });
  $("db-grid").addEventListener("drop", function (e) {
    var card = e.target.closest(".db-card");
    if (dragFrom === null || !card) return;
    e.preventDefault();
    var to = Number(card.dataset.i), items = layout();
    if (to !== dragFrom) {
      items.splice(to, 0, items.splice(dragFrom, 1)[0]);
      save();
      renderGrid();
    }
  });
  $("db-grid").addEventListener("dragend", function () {
    dragFrom = null;
    document.querySelectorAll(".db-card").forEach(function (c) { c.classList.remove("dragging", "over"); c.draggable = false; });
  });

  /* ── builder sheet ─────────────────────────────────────────────────── */
  var draft, editing = null, mode = "build", previewTimer, previewSeq = 0, readyPick = null;

  function needs() {
    var n = draft.series.length, t = draft.transform, k = draft.type;
    if (!n) return "Pick a series to see the chart.";
    if ((t === "ratio" || t === "corr" || k === "scatter") && n !== 2) return "This needs exactly two series.";
    if (k === "heatmap" && n < 3) return "A heatmap needs three series or more.";
    return "";
  }
  function seg(el, values, names, cur, key) {
    el.innerHTML = values.map(function (v) {
      return '<button type="button" data-k="' + key + '" data-v="' + v + '" class="' + (v === cur ? "on" : "") + '">' + esc(names[v] || v) + "</button>";
    }).join("");
  }
  function renderControls() {
    seg($("db-transform"), (D.transforms || []).filter(function (t) { return t !== "performance"; }), NAMES.transform, draft.transform, "transform");
    seg($("db-type"), D.types || [], NAMES.type, draft.type, "type");
    seg($("db-period"), D.periods || [], {}, draft.period, "period");
    // A bar is performance and a heatmap is correlation: the transform row says so.
    var fixed = draft.type === "bar" || draft.type === "heatmap" || draft.type === "scatter";
    $("db-transform").querySelectorAll("button").forEach(function (b) { b.disabled = fixed; });
    $("db-picked").innerHTML = draft.series.map(function (id, i) {
      var c = CAT[id] || { label: id };
      return '<span class="chip"><span class="sw" style="background:' + PALETTE[i % PALETTE.length] + '"></span><span class="v">' + esc(c.label) +
        '</span><button type="button" class="x" data-rm="' + esc(id) + '" aria-label="Remove ' + esc(c.label) + '">×</button></span>';
    }).join("");
  }
  function renderResults() {
    var q = $("db-q").value.trim().toLowerCase();
    if (!q) { $("db-results").innerHTML = ""; return; }
    var hits = (D.catalogue || []).filter(function (c) {
      return draft.series.indexOf(c.id) === -1 && (c.label.toLowerCase().indexOf(q) !== -1 || c.id.toLowerCase().indexOf(q) !== -1 || c.group.toLowerCase().indexOf(q) !== -1);
    }).slice(0, 40);
    var html = "", group = null;
    hits.forEach(function (c) {
      if (c.group !== group) { group = c.group; html += '<div class="grp">' + esc(group) + "</div>"; }
      html += '<button type="button" data-add="' + esc(c.id) + '">' + esc(c.label) + '<span class="id">' + esc(c.id) + "</span></button>";
    });
    // Anything that looks like a ticker can be fetched on demand.
    var raw = $("db-q").value.trim().toUpperCase();
    if (/^[A-Z0-9.^=\-]{1,12}$/.test(raw) && !CAT[raw]) {
      html += '<div class="grp">Fetch</div><button type="button" data-add="' + esc(raw) + '">Use ticker ' + esc(raw) + '<span class="id">Yahoo</span></button>';
    }
    $("db-results").innerHTML = html || '<div class="grp">No series match</div>';
  }
  function preview() {
    clearTimeout(previewTimer);
    var why = needs(), hint = $("db-hint"), node = $("db-preview-chart");
    $("db-save").disabled = !!why;
    if (why) { hint.textContent = why; hint.className = "db-hint"; hint.hidden = false; node.hidden = true; return; }
    hint.textContent = "Drawing…"; hint.className = "db-hint"; hint.hidden = false;
    var seq = ++previewSeq;
    previewTimer = setTimeout(function () {
      api("POST", "/api/chart/custom", req()).then(function (spec) {
        if (seq !== previewSeq) return;
        hint.textContent = spec.subtitle || ""; node.hidden = false;
        draw(node, spec);
      }).catch(function (e) {
        if (seq !== previewSeq) return;
        hint.textContent = e.message; hint.className = "db-hint bad"; node.hidden = true;
        $("db-save").disabled = true;
      });
    }, 250);
  }
  function req() {
    return { series: draft.series.slice(), transform: draft.type === "bar" ? "performance" : draft.transform,
             type: draft.type, period: draft.period, title: $("db-title").value.trim() };
  }

  function setMode(m) {
    mode = m;
    $("db-mode").querySelectorAll("button").forEach(function (b) { b.classList.toggle("on", b.dataset.mode === m); });
    $("db-build").hidden = m !== "build";
    $("db-ready").hidden = m !== "ready";
    if (m === "ready") { renderReady(); $("db-save").disabled = readyPick === null; }
    else preview();
  }
  function renderReady() {
    var q = $("db-rq").value.trim().toLowerCase();
    $("db-ready-list").innerHTML = (D.templates || []).filter(function (t) {
      return !q || t.title.toLowerCase().indexOf(q) !== -1;
    }).map(function (t) {
      return '<button type="button" data-tpl="' + esc(t.key) + '" style="' + (t.key === readyPick ? "background:var(--hover);font-weight:600" : "") + '">' + esc(t.title) + "</button>";
    }).join("") || '<div class="grp">No ready-made charts yet</div>';
  }

  function openSheet(index) {
    editing = index === undefined ? null : index;
    var it = editing === null ? null : layout()[editing];
    draft = it && it.req ? { series: it.req.series.slice(), transform: it.req.transform, type: it.req.type, period: it.req.period }
                         : { series: [], transform: "rebased", type: "line", period: "1y" };
    if (draft.transform === "performance") draft.transform = "rebased";
    $("db-title").value = (it && it.req && it.req.title) || "";
    $("db-q").value = ""; $("db-rq").value = ""; readyPick = null;
    $("db-sheet-title").textContent = editing === null ? "Add chart" : "Edit chart";
    $("db-save").textContent = editing === null ? "Add to dashboard" : "Save";
    $("db-mode").hidden = editing !== null;
    renderControls(); renderResults(); setMode("build");
    $("db-scrim").hidden = false; $("db-sheet").hidden = false;
    document.body.classList.add("db-open");
    setTimeout(function () { $("db-q").focus(); }, 50);
  }
  function closeSheet() {
    $("db-scrim").hidden = true; $("db-sheet").hidden = true;
    document.body.classList.remove("db-open");
    var n = $("db-preview-chart");
    if (n._chart) { n._chart.dispose(); n._chart = null; }
  }

  $("db-add").addEventListener("click", function () { openSheet(); });
  $("db-close").addEventListener("click", closeSheet);
  $("db-cancel").addEventListener("click", closeSheet);
  $("db-scrim").addEventListener("click", closeSheet);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !$("db-sheet").hidden) closeSheet(); });
  $("db-mode").addEventListener("click", function (e) { if (e.target.dataset.mode) setMode(e.target.dataset.mode); });
  $("db-q").addEventListener("input", renderResults);
  $("db-rq").addEventListener("input", renderReady);
  $("db-title").addEventListener("input", function () { if (!needs()) preview(); });
  $("db-results").addEventListener("click", function (e) {
    var b = e.target.closest("[data-add]");
    if (!b || draft.series.length >= 8) return;
    draft.series.push(b.dataset.add);
    $("db-q").value = ""; renderResults(); renderControls(); preview();
    $("db-q").focus();
  });
  $("db-picked").addEventListener("click", function (e) {
    var b = e.target.closest("[data-rm]");
    if (!b) return;
    draft.series = draft.series.filter(function (s) { return s !== b.dataset.rm; });
    renderControls(); preview();
  });
  ["db-transform", "db-type", "db-period"].forEach(function (id) {
    $(id).addEventListener("click", function (e) {
      var b = e.target.closest("button[data-k]");
      if (!b || b.disabled) return;
      draft[b.dataset.k] = b.dataset.v;
      renderControls(); preview();
    });
  });
  $("db-ready-list").addEventListener("click", function (e) {
    var b = e.target.closest("[data-tpl]");
    if (!b) return;
    readyPick = b.dataset.tpl; renderReady(); $("db-save").disabled = false;
  });
  $("db-save").addEventListener("click", function () {
    var items = layout();
    if (mode === "ready") {
      if (readyPick === null) return;
      items.push({ template: readyPick, wide: false });
    } else if (editing !== null) {
      items[editing].req = req();
    } else {
      items.push({ req: req(), wide: draft.type === "heatmap" });
    }
    var b = board();
    b.layout = items;
    save();
    closeSheet();
    renderGrid();
  });

  /* ── start ─────────────────────────────────────────────────────────── */
  var want = Number(new URL(location.href).searchParams.get("b"));
  current = boards.some(function (b) { return b.id === want; }) ? want : (boards[0] && boards[0].id);
  renderTabs();
  renderGrid();
})();
