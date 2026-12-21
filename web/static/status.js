/* Status: every part of Alfred, its state now and a bar per day.
 * Data from /api/status, refreshed every minute; search, section, history
 * length and "problems only" filter in place, and each section pages itself. */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var PER = 15, EV_PER = 15;
  var data = null, pages = {}, evPage = 0;
  var LABEL = { ok: "Working", warn: "Degraded", fail: "Failing", stale: "Not checked lately", none: "Waiting for first check" };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function ago(iso) {
    if (!iso) return "never";
    var s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (s < 90) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400 * 2) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " days ago";
  }
  function day(d) {
    return new Date(d + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  }

  function load() {
    var days = $("st-days").value;
    return fetch("/api/status?days=" + days, { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (d) { data = d; render(); })
      .catch(function (e) { $("st-asof").textContent = "Could not load status: " + e.message; });
  }

  function banner() {
    var c = data.counts, el = $("st-banner");
    var bad = c.fail, mid = c.warn + c.stale;
    el.className = "st-banner " + (bad ? "fail" : mid ? "warn" : "ok");
    var head = bad ? bad + (bad === 1 ? " part is failing" : " parts are failing")
      : mid ? "Everything is running, with " + mid + (mid === 1 ? " part" : " parts") + " to look at"
        : "Everything is working";
    var sub = bad || mid ? "Failing and degraded parts are listed first in each section."
      : data.total + " parts checked, none with a problem.";
    el.innerHTML = '<span class="dot"></span><div>' + esc(head) + '<span class="sub">' + esc(sub) + "</span></div>" +
      '<div class="counts"><span>' + c.ok + ' working</span><span class="c-warn">' + c.warn + ' degraded</span>' +
      '<span class="c-fail">' + c.fail + ' failing</span><span class="c-stale">' + c.stale + " not checked lately</span></div>";
    $("st-asof").textContent = data.total + " parts · updated " + new Date(data.as_of).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function matches(c) {
    var q = $("st-q").value.trim().toLowerCase();
    if ($("st-bad").checked && !(c.state === "fail" || c.state === "warn" || c.state === "stale")) return false;
    return !q || c.name.toLowerCase().indexOf(q) !== -1 || (c.detail || "").toLowerCase().indexOf(q) !== -1;
  }

  function row(c, gi, ci) {
    var long = c.bars.length > 60 ? " long" : "";
    var bars = c.bars.map(function (b, i) {
      return '<i class="' + b.c + '" data-g="' + gi + '" data-c="' + ci + '" data-b="' + i + '"></i>';
    }).join("");
    var up = c.uptime == null ? "" : (c.uptime >= 99.995 ? "100" : c.uptime.toFixed(c.uptime >= 99 ? 2 : 1)) + "% up";
    return '<div class="st-row ' + c.state + '">' +
      '<div class="st-top"><span class="st-name" title="' + esc(c.name) + '">' + esc(c.name) + '</span>' +
      '<span class="st-up">' + up + '</span><span class="st-pill ' + c.state + '">' + LABEL[c.state] + "</span></div>" +
      '<div class="st-bars' + long + '">' + bars + "</div>" +
      '<div class="st-meta"><span class="detail">' + esc(c.detail || "") + '</span><span class="when">' +
      (c.at ? "checked " + ago(c.at) : "") + "</span></div></div>";
  }

  function render() {
    banner();
    var sel = $("st-group"), keep = sel.value;
    sel.innerHTML = '<option value="">All sections</option>' + data.groups.map(function (g) {
      return '<option' + (g.name === keep ? " selected" : "") + ">" + esc(g.name) + "</option>";
    }).join("");
    var html = "";
    data.groups.forEach(function (g, gi) {
      if (sel.value && g.name !== sel.value) return;
      var list = [];
      g.components.forEach(function (c, ci) { if (matches(c)) list.push([c, ci]); });
      if (!list.length) return;
      var n = Math.ceil(list.length / PER), p = Math.min(pages[g.name] || 0, n - 1);
      pages[g.name] = p;
      var k = g.counts, flags = (k.fail ? " · <b>" + k.fail + " failing</b>" : "") + (k.warn ? " · <i>" + k.warn + " degraded</i>" : "");
      html += '<section class="st-block"><div class="st-gh"><h2>' + esc(g.name) + '</h2><span class="st-gc">' +
        g.components.length + " parts" + flags + "</span></div><div class=\"st-card\">" +
        list.slice(p * PER, p * PER + PER).map(function (x) { return row(x[0], gi, x[1]); }).join("") +
        (n > 1 ? '<div class="st-pager"><span>' + (p * PER + 1) + "–" + Math.min(list.length, p * PER + PER) + " of " + list.length +
          '</span><span class="btns"><button type="button" data-pg="' + esc(g.name) + '" data-d="-1"' + (p ? "" : " disabled") +
          '>Previous</button><button type="button" data-pg="' + esc(g.name) + '" data-d="1"' + (p < n - 1 ? "" : " disabled") +
          ">Next</button></span></div>" : "") + "</div></section>";
    });
    $("st-groups").innerHTML = html || '<div class="st-card"><div class="st-empty">Nothing matches.</div></div>';
    events();
  }

  function events() {
    var ev = data.events || [], n = Math.ceil(ev.length / EV_PER);
    evPage = Math.min(evPage, Math.max(0, n - 1));
    $("st-events-n").textContent = ev.length ? ev.length + (ev.length >= 200 ? "+" : "") + " recent" : "";
    $("st-events").innerHTML = ev.length ? ev.slice(evPage * EV_PER, evPage * EV_PER + EV_PER).map(function (e) {
      return '<li class="' + e.state + '"><span class="sw"></span><span class="what">' + esc(e.component) +
        " <span>· " + esc(e.grp) + '</span></span><span class="at">' + ago(e.at) + "</span>" +
        (e.detail ? '<span class="why">' + esc(e.detail) + "</span>" : "") + "</li>";
    }).join("") : '<li class="st-empty" style="display:block">No problems recorded.</li>';
    $("st-events-pager").innerHTML = n > 1 ? "<span>Page " + (evPage + 1) + " of " + n + '</span><span class="btns">' +
      '<button type="button" data-ev="-1"' + (evPage ? "" : " disabled") + '>Newer</button><button type="button" data-ev="1"' +
      (evPage < n - 1 ? "" : " disabled") + ">Older</button></span>" : "";
  }

  /* bar tooltips: hover on a computer, tap on a phone */
  var tip = $("st-tip");
  function showTip(el) {
    var b = data.groups[+el.dataset.g].components[+el.dataset.c].bars[+el.dataset.b];
    var what = !b.n ? "No checks" : b.f ? b.f + " of " + b.n + " checks failed" : b.w ? b.w + " of " + b.n + " checks degraded" : "All " + b.n + " checks passed";
    tip.innerHTML = "<b>" + day(b.d) + "</b><br>" + esc(what) + (b.e ? '<span class="e">' + esc(b.e) + "</span>" : "");
    tip.hidden = false;
    var r = el.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left + r.width / 2 - w / 2)) + "px";
    tip.style.top = (r.top - h - 8 < 8 ? r.bottom + 8 : r.top - h - 8) + "px";
  }
  document.addEventListener("mouseover", function (e) {
    var el = e.target.closest && e.target.closest(".st-bars i");
    if (el) showTip(el); else tip.hidden = true;
  });
  document.addEventListener("click", function (e) {
    var el = e.target.closest(".st-bars i");
    if (el) { showTip(el); return; }
    tip.hidden = true;
    var pg = e.target.closest("[data-pg]");
    if (pg) { pages[pg.dataset.pg] = (pages[pg.dataset.pg] || 0) + +pg.dataset.d; render(); }
    var ev = e.target.closest("[data-ev]");
    if (ev) { evPage += +ev.dataset.ev; events(); }
  });
  window.addEventListener("scroll", function () { tip.hidden = true; }, { passive: true });

  function reset() { pages = {}; render(); }
  $("st-q").addEventListener("input", function () { if (data) reset(); });
  $("st-group").addEventListener("change", function () { if (data) reset(); });
  $("st-bad").addEventListener("change", function () { if (data) reset(); });
  $("st-days").addEventListener("change", load);

  load();
  setInterval(function () { if (document.visibilityState === "visible") load(); }, 60000);
})();
