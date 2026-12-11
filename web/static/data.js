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

  /* ── state: one of Alfred's pages, or one of the reader's dashboards ── */
  var PAGES = D.pages || [];
  var view = null;                       // {page: slug} or {board: id}
  var current = null;                    // the board id, when a board is shown
  function board() { return boards.filter(function (b) { return b.id === current; })[0]; }
  function layout() { var b = board(); return (b && b.layout) || []; }
  function show(v) {
    view = v;
    current = v.board || null;
    var u = new URL(location.href);
    u.searchParams.delete("b"); u.searchParams.delete("p");
    if (v.board) u.searchParams.set("b", v.board); else u.searchParams.set("p", v.page);
    history.replaceState(null, "", u);
    $("db-add").hidden = !v.board;
    $("db-menu-btn").hidden = !v.board;
    renderTabs();
    if (v.board) renderBoard(); else renderPage(v.page);
    window.scrollTo(0, 0);
  }
  function pick(id) { show({ board: id }); }
  function save() {
    var b = board();
    if (!b) return;
    api("PUT", "/api/dashboards/" + b.id, { layout: b.layout }).then(function (row) {
      b.layout = row.layout;
    }).catch(function (e) { console.warn("save failed", e); });
  }

  /* ── page picker: tabs on a wide screen, a dropdown on a phone ─────── */
  function key(v) { return v.board ? "b:" + v.board : "p:" + v.page; }
  function renderTabs() {
    var on = key(view);
    $("db-tabs").innerHTML = PAGES.map(function (p) {
      return '<button type="button" data-k="p:' + p.slug + '" class="' + ("p:" + p.slug === on ? "on" : "") + '">' + esc(p.title) + "</button>";
    }).join("") + '<span class="db-sep">Yours</span>' + boards.map(function (b) {
      return '<button type="button" data-k="b:' + b.id + '" class="' + ("b:" + b.id === on ? "on" : "") + '">' + esc(b.name) + "</button>";
    }).join("") + '<button type="button" class="new" data-k="new">+ New dashboard</button>';
    $("db-pick").innerHTML = '<optgroup label="Alfred\'s pages">' + PAGES.map(function (p) {
      return '<option value="p:' + p.slug + '"' + ("p:" + p.slug === on ? " selected" : "") + ">" + esc(p.title) + "</option>";
    }).join("") + '</optgroup><optgroup label="Your dashboards">' + boards.map(function (b) {
      return '<option value="b:' + b.id + '"' + ("b:" + b.id === on ? " selected" : "") + ">" + esc(b.name) + "</option>";
    }).join("") + '<option value="new">+ New dashboard</option></optgroup>';
  }
  function go(k) {
    if (k === "new") {
      var name = prompt("Name the new dashboard");
      if (!name) { renderTabs(); return; }
      api("POST", "/api/dashboards", { name: name, layout: [] }).then(function (row) {
        boards.push(row);
        pick(row.id);
      });
      return;
    }
    show(k.slice(0, 2) === "b:" ? { board: Number(k.slice(2)) } : { page: k.slice(2) });
  }
  $("db-tabs").addEventListener("click", function (e) {
    var btn = e.target.closest("button[data-k]");
    if (btn) go(btn.dataset.k);
  });
  $("db-pick").addEventListener("change", function (e) { go(e.target.value); });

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

  /* ── Alfred's pages: the read, the headline numbers, the charts ───────── */
  function fmtNum(v) {
    var a = Math.abs(v);
    return a >= 10000 ? Math.round(v).toLocaleString() : a >= 100 ? v.toFixed(1) : a >= 10 ? v.toFixed(2) : v.toFixed(a >= 1 ? 3 : 4);
  }
  function delta(v, unit, label) {
    var cls = v > 0 ? "up" : v < 0 ? "down" : "";
    var arrow = v > 0 ? "▲" : v < 0 ? "▼" : "";
    var n = unit === "bp" ? Math.round(v) : v.toFixed(Math.abs(v) < 10 ? 2 : 1);
    return '<span class="' + cls + '">' + arrow + " " + (v > 0 ? "+" : "") + n + unit + "</span> " + label;
  }
  function spark(vals, up) {
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals), r = (hi - lo) || 1;
    var pts = vals.map(function (v, i) { return (i * 100 / (vals.length - 1)).toFixed(1) + "," + (28 - (v - lo) / r * 26).toFixed(1); }).join(" ");
    return '<svg class="db-spark" viewBox="0 0 100 30" preserveAspectRatio="none"><polyline points="' + pts + '" style="stroke:' + (up ? "var(--up)" : "var(--down)") + '"/></svg>';
  }
  function paragraphs(t) {
    return String(t || "").split(/\n\s*\n/).map(function (p) { return "<p>" + esc(p.trim()) + "</p>"; }).join("");
  }
  var pageSeq = 0;
  function renderPage(slug) {
    var seq = ++pageSeq, meta = PAGES.filter(function (p) { return p.slug === slug; })[0] || { title: "" };
    $("db-page").hidden = false;
    $("db-empty").hidden = true;
    $("db-title-h").textContent = meta.title;
    $("db-asof").textContent = "";
    $("db-read").hidden = false;
    $("db-read").innerHTML = '<div class="db-read-k">Alfred\'s read</div><div class="db-loading short"></div>';
    $("db-kpis").innerHTML = "";
    $("db-grid").innerHTML = '<div class="db-loading"></div><div class="db-loading"></div>';
    fetch("/api/data/page/" + slug).then(function (r) { return r.json(); }).then(function (pg) {
      if (seq !== pageSeq) return;
      var asof = (pg.kpis[0] && pg.kpis[0].asof) || "";
      $("db-asof").textContent = asof ? "Data to " + asof : "";
      $("db-kpis").innerHTML = pg.kpis.map(function (k) {
        return '<div class="card db-kpi"><div class="db-kpi-n">' + esc(k.name) + '</div><div class="kpi-v">' +
          fmtNum(k.last) + (k.rate ? "%" : "") + '</div><div class="kpi-d">' + delta(k.day, k.unit, "day") + " · " +
          delta(k.month, k.unit, "month") + "</div>" + spark(k.spark, k.month >= 0) + "</div>";
      }).join("");
      $("db-kpis").hidden = !pg.kpis.length;
      $("db-grid").innerHTML = pg.charts.map(function (c, i) {
        var sp = c.spec || {};
        return '<article class="db-card' + (c.wide ? " wide" : "") + '" data-c="' + esc(c.id) + '">' +
          '<div class="db-card-head"><div class="db-card-titles"><h3>' + esc(sp.title || c.title) + '</h3><p class="sub">' + esc(sp.subtitle || "") + "</p></div></div>" +
          (c.spec ? '<div class="chart"><div class="chart-canvas"></div></div>' : '<p class="db-err">' + esc(c.error) + "</p>") +
          '<p class="db-card-read"></p></article>';
      }).join("");
      pg.charts.forEach(function (c) {
        if (c.spec) draw($("db-grid").querySelector('[data-c="' + c.id + '"] .chart'), c.spec);
      });
      if (pg.read && pg.read.fresh) showRead(pg.read);
      else {
        if (pg.read) showRead(pg.read, true);
        api("POST", "/api/data/page/" + slug + "/read").then(function (rd) {
          if (seq === pageSeq && rd && rd.overview) showRead(rd);
        }).catch(function (e) {
          if (seq === pageSeq && !pg.read) $("db-read").innerHTML = '<div class="db-read-k">Alfred\'s read</div><p class="db-err">' + esc(e.message) + "</p>";
        });
      }
    });
  }
  function showRead(rd, stale) {
    $("db-read").innerHTML = '<div class="db-read-k">Alfred\'s read<span>' + (stale ? "from " + esc(rd.as_of) + " · updating…" : "written " + esc(rd.written || "")) +
      "</span></div>" + paragraphs(rd.overview);
    Object.keys(rd.charts || {}).forEach(function (id) {
      var el = $("db-grid").querySelector('[data-c="' + id + '"] .db-card-read');
      if (el) el.textContent = rd.charts[id];
    });
  }

  /* ── the reader's dashboards ───────────────────────────────────────── */
  function renderBoard() {
    $("db-page").hidden = true;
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
    renderBoard();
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
      renderBoard();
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
  var PERIODS = { "1m": "1 month", "3m": "3 months", "6m": "6 months", "1y": "1 year", "3y": "3 years", "5y": "5 years", "10y": "10 years" };
  function seg(el, values, names, cur) {
    el.innerHTML = values.map(function (v) {
      return '<option value="' + v + '"' + (v === cur ? " selected" : "") + ">" + esc(names[v] || v) + "</option>";
    }).join("");
  }
  function renderControls() {
    seg($("db-transform"), (D.transforms || []).filter(function (t) { return t !== "performance"; }), NAMES.transform, draft.transform);
    seg($("db-type"), D.types || [], NAMES.type, draft.type);
    seg($("db-period"), D.periods || [], PERIODS, draft.period);
    // A bar is performance and a heatmap or scatter is daily changes: "Show" does not apply.
    $("db-transform").disabled = draft.type === "bar" || draft.type === "heatmap" || draft.type === "scatter";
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
  [["db-transform", "transform"], ["db-type", "type"], ["db-period", "period"]].forEach(function (pair) {
    $(pair[0]).addEventListener("change", function (e) {
      draft[pair[1]] = e.target.value;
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
    renderBoard();
  });

  /* ── start ─────────────────────────────────────────────────────────── */
  var qs = new URL(location.href).searchParams, want = Number(qs.get("b"));
  if (boards.some(function (b) { return b.id === want; })) show({ board: want });
  else show({ page: PAGES.some(function (p) { return p.slug === qs.get("p"); }) ? qs.get("p") : (PAGES[0] && PAGES[0].slug) });
})();
