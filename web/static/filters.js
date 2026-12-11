/* Filters and search, shared by the map, the data tab and past papers.
 *
 *   Filters.mount(el, {fields, value, onChange})
 *     fields: [{key, label, group, icon, type:"enum", values:[{v, label, n}]}]
 *     value:  [{k, op:"is"|"not", v:[...]}]
 *   A Filter button opens a popover (a bottom sheet on phones): search, tabs
 *   by group, then the field's values with counts. Each filter becomes a chip
 *   "Field is A, B ×"; tapping "is" flips it to "is not", tapping the values
 *   reopens them, × removes it, + adds another.
 *
 *   XSearch.mount(el, {placeholder, search(q) -> Promise<[{group, items:[{label, sub, data}]}]>, pick(item)})
 *   An icon that opens wide; ⌘K / Ctrl-K opens it from anywhere.
 */
(function () {
  "use strict";
  var ICON = {
    filter: '<path d="M3 6h18M7 12h10M10 18h4"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    x: '<path d="M18 6 6 18M6 6l12 12"/>',
    back: '<path d="m15 18-6-6 6-6"/>',
    domain: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
    topic: '<path d="M4 6h16M4 12h10M4 18h7"/>',
    kind: '<path d="M12 2 2 7l10 5 10-5-10-5Z"/><path d="m2 17 10 5 10-5M2 12l10 5 10-5"/>',
    region: '<path d="M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11Z"/><circle cx="12" cy="10" r="2.5"/>',
    section: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 8h10M7 12h10M7 16h6"/>',
    status: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    age: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
    evidence: '<path d="M9 12l2 2 4-4"/><path d="M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6l-8-3Z"/>',
    series: '<path d="M3 3v18h18"/><path d="m7 15 4-4 3 3 5-6"/>',
  };
  function svg(name, size) {
    return '<svg viewBox="0 0 24 24" width="' + (size || 14) + '" height="' + (size || 14) + '" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (ICON[name] || ICON.filter) + "</svg>";
  }
  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
  function el(tag, cls, html) { var e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; }

  /* ── one popover at a time ─────────────────────────────────────────── */
  var openPop = null;
  function closePop() {
    if (!openPop) return;
    openPop.pop.remove(); openPop.scrim.remove();
    document.removeEventListener("keydown", openPop.key);
    window.removeEventListener("resize", openPop.place);
    openPop = null;
  }
  function popover(anchor, build) {
    closePop();
    var scrim = el("div", "pop-scrim"), pop = el("div", "pop");
    pop.setAttribute("role", "dialog");
    document.body.appendChild(scrim); document.body.appendChild(pop);
    function place() {
      var r = anchor.getBoundingClientRect(), w = pop.offsetWidth;
      pop.style.top = Math.min(r.bottom + 6, window.innerHeight - 120) + "px";
      pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - w - 8)) + "px";
    }
    var key = function (e) { if (e.key === "Escape") closePop(); };
    scrim.addEventListener("click", closePop);
    document.addEventListener("keydown", key);
    window.addEventListener("resize", place);
    openPop = { pop: pop, scrim: scrim, key: key, place: place };
    build(pop);
    place();
    return pop;
  }

  /* ── Filters ───────────────────────────────────────────────────────── */
  function mount(root, opts) {
    var state = (opts.value || []).map(function (f) { return { k: f.k, op: f.op || "is", v: [].concat(f.v || []) }; });
    var fields = [];
    var byKey = {};
    root.classList.add("filters");

    function setFields(fs) {
      fields = Array.isArray(fs) ? fs : []; byKey = {};
      fields.forEach(function (f) { byKey[f.key] = f; });
      render();
    }
    function emit() { render(); if (opts.onChange) opts.onChange(state.slice()); }
    function labelOf(f, v) {
      var x = (f.values || []).find(function (o) { return String(o.v) === String(v); });
      return x ? x.label : v;
    }

    function render() {
      root.innerHTML = "";
      var btn = el("button", "btn" + (state.length ? " btn-ghost" : ""), svg("filter") + "<span>Filter</span>");
      btn.type = "button";
      if (state.length) btn.innerHTML = svg("plus");
      btn.setAttribute("aria-label", state.length ? "Add filter" : "Filter");
      btn.addEventListener("click", function () { pickField(btn); });
      state.forEach(function (f, i) {
        var def = byKey[f.k]; if (!def) return;
        var chip = el("span", "chip");
        var names = f.v.map(function (v) { return labelOf(def, v); });
        var shown = names.length > 2 ? names.slice(0, 2).join(", ") + " +" + (names.length - 2) : names.join(", ");
        chip.innerHTML = '<span class="k">' + esc(def.label) + '</span>' +
          '<button type="button" class="op" title="Switch is / is not">' + (f.op === "not" ? "is not" : "is") + "</button>" +
          '<button type="button" class="v">' + esc(shown || "Select…") + "</button>" +
          '<button type="button" class="x" aria-label="Remove filter">' + svg("x", 13) + "</button>";
        chip.querySelector(".op").addEventListener("click", function () { f.op = f.op === "not" ? "is" : "not"; emit(); });
        chip.querySelector(".v").addEventListener("click", function (e) { pickValues(e.currentTarget, def, f); });
        chip.querySelector(".x").addEventListener("click", function () { state.splice(i, 1); emit(); });
        root.appendChild(chip);
      });
      root.appendChild(btn);
    }

    function pickField(anchor) {
      var groups = [];
      fields.forEach(function (f) { if (groups.indexOf(f.group) < 0) groups.push(f.group); });
      var tab = "All", query = "";
      popover(anchor, function (pop) {
        pop.innerHTML = '<div class="pop-search">' + svg("search") + '<input type="text" placeholder="Filter by…" aria-label="Find a field or value"></div>' +
          '<div class="pop-tabs"></div><div class="pop-body"></div>';
        var input = pop.querySelector("input"), tabs = pop.querySelector(".pop-tabs"), body = pop.querySelector(".pop-body");
        ["All"].concat(groups).forEach(function (g) {
          var b = el("button", g === tab ? "on" : "", esc(g)); b.type = "button";
          b.addEventListener("click", function () { tab = g; tabs.querySelectorAll("button").forEach(function (x) { x.classList.toggle("on", x === b); }); draw(); });
          tabs.appendChild(b);
        });
        function draw() {
          body.innerHTML = "";
          var q = query.toLowerCase(), any = false;
          groups.forEach(function (g) {
            if (tab !== "All" && tab !== g) return;
            var rows = [];
            fields.forEach(function (f) {
              if (f.group !== g) return;
              if (!q) { rows.push({ f: f }); return; }
              if (f.label.toLowerCase().indexOf(q) >= 0) rows.push({ f: f });
              (f.values || []).forEach(function (v) { if (String(v.label).toLowerCase().indexOf(q) >= 0) rows.push({ f: f, v: v }); });
            });
            if (!rows.length) return;
            any = true;
            body.appendChild(el("div", "pop-group", esc(g)));
            rows.slice(0, 40).forEach(function (r) {
              var b = el("button", "pop-row", '<span class="ic">' + svg(r.f.icon) + '</span><span class="lbl">' +
                (r.v ? esc(r.f.label) + ": <b>" + esc(r.v.label) + "</b>" : esc(r.f.label)) + '</span>' +
                (r.v && r.v.n != null ? '<span class="n">' + r.v.n + "</span>" : (!r.v ? '<span class="n">' + (r.f.values || []).length + "</span>" : "")));
              b.type = "button";
              b.addEventListener("click", function () {
                if (r.v) { add(r.f.key, r.v.v); closePop(); }
                else pickValues(anchor, r.f, null);
              });
              body.appendChild(b);
            });
          });
          if (!any) body.appendChild(el("div", "pop-empty", "Nothing matches."));
        }
        input.addEventListener("input", function () { query = input.value.trim(); draw(); });
        draw();
        setTimeout(function () { input.focus(); }, 30);
      });
    }

    function add(k, v) {
      var f = state.find(function (x) { return x.k === k && x.op !== "not"; });
      if (f) { if (f.v.indexOf(String(v)) < 0) f.v.push(String(v)); }
      else state.push({ k: k, op: "is", v: [String(v)] });
      emit();
    }

    function pickValues(anchor, def, existing) {
      var f = existing || { k: def.key, op: "is", v: [] };
      var single = def.single;
      popover(anchor, function (pop) {
        pop.innerHTML = '<div class="pop-search"><button type="button" class="iconbtn" style="width:24px;height:24px;border:0" aria-label="Back">' + svg("back") + '</button>' +
          '<input type="text" placeholder="' + esc(def.label) + '…"></div><div class="pop-body"></div>' +
          '<div class="pop-foot"><button type="button" class="btn clear">Clear</button><button type="button" class="btn btn-accent done">Done</button></div>';
        var input = pop.querySelector("input"), body = pop.querySelector(".pop-body");
        pop.querySelector(".iconbtn").addEventListener("click", function () { pickField(anchor); });
        var chosen = f.v.slice();
        function draw() {
          var q = input.value.trim().toLowerCase();
          body.innerHTML = "";
          var vals = (def.values || []).filter(function (v) { return !q || String(v.label).toLowerCase().indexOf(q) >= 0; });
          if (!vals.length) { body.appendChild(el("div", "pop-empty", "No values.")); return; }
          vals.slice(0, 200).forEach(function (v) {
            var on = chosen.indexOf(String(v.v)) >= 0;
            var b = el("label", "pop-row", '<input type="' + (single ? "radio" : "checkbox") + '" name="fv"' + (on ? " checked" : "") + '><span class="lbl">' + esc(v.label) + "</span>" +
              (v.n != null ? '<span class="n">' + v.n + "</span>" : ""));
            b.querySelector("input").addEventListener("change", function (e) {
              var s = String(v.v);
              if (single) chosen = [s];
              else if (e.target.checked) { if (chosen.indexOf(s) < 0) chosen.push(s); }
              else chosen = chosen.filter(function (x) { return x !== s; });
              commit(false);
            });
            body.appendChild(b);
          });
        }
        function commit(close) {
          var i = state.indexOf(f);
          if (!chosen.length) { if (i >= 0) state.splice(i, 1); }
          else { f.v = chosen.slice(); if (i < 0) state.push(f); }
          emit();
          if (close) closePop();
        }
        pop.querySelector(".clear").addEventListener("click", function () { chosen = []; commit(true); });
        pop.querySelector(".done").addEventListener("click", function () { closePop(); });
        input.addEventListener("input", draw);
        draw();
        setTimeout(function () { input.focus(); }, 30);
      });
    }

    if (typeof opts.fields === "function") opts.fields().then(setFields);
    else setFields(opts.fields);
    return {
      get: function () { return state.slice(); },
      set: function (v) { state = (v || []).slice(); render(); },
      clear: function () { state = []; emit(); },
      fields: setFields,
    };
  }

  /* URL state: ?f=<json> */
  function fromURL() {
    try { var f = new URLSearchParams(location.search).get("f"); return f ? JSON.parse(f) : []; } catch (e) { return []; }
  }
  function toURL(filters, extra) {
    var p = new URLSearchParams(location.search);
    if (filters && filters.length) p.set("f", JSON.stringify(filters)); else p.delete("f");
    Object.keys(extra || {}).forEach(function (k) { if (extra[k]) p.set(k, extra[k]); else p.delete(k); });
    var s = p.toString();
    history.replaceState(null, "", location.pathname + (s ? "?" + s : "") + location.hash);
  }

  /* ── search that opens wide ────────────────────────────────────────── */
  function xsearch(root, opts) {
    root.classList.add("xsearch");
    root.innerHTML = '<button type="button" class="iconbtn" aria-label="Search">' + svg("search", 15) + '</button>' +
      '<input type="search" placeholder="' + esc(opts.placeholder || "Search…") + '" aria-label="Search">';
    var btn = root.querySelector("button"), input = root.querySelector("input");
    var results = null, timer = null, items = [], hl = -1;
    function open() { root.classList.add("open"); setTimeout(function () { input.focus(); }, 20); }
    function close() { root.classList.remove("open"); input.value = ""; hide(); }
    function hide() { if (results) { results.remove(); results = null; } items = []; hl = -1; }
    function show(groups) {
      hide();
      results = el("div", "pop xresults");
      var r = input.getBoundingClientRect();
      results.style.top = (r.bottom + 6) + "px";
      results.style.left = Math.max(8, Math.min(r.left, window.innerWidth - Math.min(520, window.innerWidth * .94) - 8)) + "px";
      var body = el("div", "pop-body");
      var any = false;
      (groups || []).forEach(function (g) {
        if (!g.items || !g.items.length) return;
        any = true;
        body.appendChild(el("div", "pop-group", esc(g.group)));
        g.items.forEach(function (it) {
          var b = el("button", "pop-row", '<span class="ic">' + svg(it.icon || g.icon || "topic") + '</span><span class="lbl">' + esc(it.label) +
            (it.sub ? ' <span class="n">· ' + esc(it.sub) + "</span>" : "") + "</span>");
          b.type = "button";
          b.addEventListener("mousedown", function (e) { e.preventDefault(); });
          b.addEventListener("click", function () { opts.pick(it); close(); });
          items.push({ b: b, it: it });
          body.appendChild(b);
        });
      });
      if (!any) body.appendChild(el("div", "pop-empty", "Nothing found."));
      results.appendChild(body);
      document.body.appendChild(results);
    }
    btn.addEventListener("click", function () { root.classList.contains("open") ? close() : open(); });
    input.addEventListener("input", function () {
      clearTimeout(timer);
      var q = input.value.trim();
      if (q.length < 2) { hide(); return; }
      timer = setTimeout(function () { opts.search(q).then(function (g) { if (input.value.trim() === q) show(g); }); }, 180);
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { close(); input.blur(); }
      else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && items.length) {
        e.preventDefault();
        hl = (hl + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        items.forEach(function (x, i) { x.b.classList.toggle("hl", i === hl); });
      } else if (e.key === "Enter" && items.length) { e.preventDefault(); items[Math.max(0, hl)].b.click(); }
    });
    input.addEventListener("blur", function () { setTimeout(function () { if (!input.value) close(); else hide(); }, 150); });
    document.addEventListener("keydown", function (e) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); open(); }
    });
    return { open: open, close: close };
  }

  window.Filters = { mount: mount, fromURL: fromURL, toURL: toURL, icon: svg, close: closePop };
  window.XSearch = { mount: xsearch };
})();
