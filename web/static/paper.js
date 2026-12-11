/* The paper's side panel and reading record.
 *
 * Questions go to /api/paper/ask with the story being read, so the answer
 * starts from what the reader is looking at. Reading is recorded coarsely —
 * which sections came into view, and for how long the page was open — so the
 * paper can learn what gets read without tracking anything else. */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };

  var reader = $("#reader");
  if (!reader) return;
  var edition = reader.dataset.edition;
  var side = $("#side"), log = $("#log"), form = $("#askform"), box = $("#askq"),
      send = $("#asksend"), ctxLabel = $("#askctx");
  var focus = null;  // {anchor, headline}

  function openSide() { side.classList.add("open"); setTimeout(function () { box.focus(); }, 60); }
  function closeSide() { side.classList.remove("open"); }
  $("#askfab").addEventListener("click", openSide);
  $("#sideclose").addEventListener("click", closeSide);

  $$(".askthis").forEach(function (b) {
    b.addEventListener("click", function () {
      var art = document.getElementById(b.dataset.ask);
      focus = { anchor: b.dataset.ask, headline: art ? art.dataset.headline : "" };
      ctxLabel.textContent = focus.headline || "About today's paper";
      openSide();
    });
  });

  function grow() { box.style.height = "auto"; box.style.height = Math.min(box.scrollHeight, 160) + "px"; }
  box.addEventListener("input", grow);
  box.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
  });

  function add(cls, html) {
    var d = document.createElement("div");
    d.className = cls;
    d.innerHTML = html;
    log.appendChild(d);
    log.scrollTop = log.scrollHeight;
    return d;
  }
  function esc(s) { var d = document.createElement("div"); d.textContent = s; return d.innerHTML; }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var q = box.value.trim();
    if (!q) return;
    var hint = $(".hint", log); if (hint) hint.remove();
    add("msg-q", (focus ? "<small>" + esc(focus.headline) + "</small>" : "") + esc(q));
    var pending = add("msg-a pending", "Reading the paper and the archive…");
    box.value = ""; grow(); send.disabled = true;
    var started = Date.now();
    var tick = setInterval(function () {
      var s = Math.round((Date.now() - started) / 1000);
      pending.textContent = s < 20 ? "Reading the paper and the archive…" : "Still working — " + s + "s";
    }, 1000);
    fetch("/api/paper/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q, edition: edition, story: focus && focus.anchor })
    }).then(function (r) { return r.json().then(function (j) { return [r.ok, j]; }); })
      .then(function (res) {
        clearInterval(tick);
        if (!res[0]) { pending.className = "msg-a err"; pending.textContent = res[1].error || "Something went wrong."; return; }
        pending.className = "msg-a";
        pending.innerHTML = res[1].html;
        if (res[1].charts && window.MIA_CHARTS) {
          Object.assign(window.MIA_CHARTS, res[1].charts);
          if (window.AlfredCharts && window.AlfredCharts.ensure) {
            $$("[data-chart]", pending).forEach(window.AlfredCharts.ensure);
          }
        }
        log.scrollTop = log.scrollHeight;
      })
      .catch(function () { clearInterval(tick); pending.className = "msg-a err"; pending.textContent = "The connection dropped. Try again."; })
      .finally(function () { send.disabled = false; });
  });

  /* section nav highlight + reading record */
  var links = {};
  $$(".sections a").forEach(function (a) { links[a.getAttribute("href").slice(1)] = a; });
  var seen = {};
  function beacon(event, section, seconds) {
    var body = JSON.stringify({ edition: edition, event: event, section: section || null, seconds: seconds || null });
    if (navigator.sendBeacon) navigator.sendBeacon("/api/paper/read", new Blob([body], { type: "application/json" }));
  }
  if ("IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (!en.isIntersecting) return;
        var id = en.target.id, sec = en.target.dataset.section;
        Object.keys(links).forEach(function (k) { links[k].classList.toggle("on", k === id); });
        if (sec && !seen[sec]) { seen[sec] = 1; beacon(sec === "end" ? "finished" : "section_seen", sec); }
      });
    }, { rootMargin: "-40% 0px -55% 0px" });
    $$("[data-section]").forEach(function (el) { io.observe(el); });
  }
  var opened = Date.now();
  beacon("open");
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") beacon("time", null, Math.round((Date.now() - opened) / 1000));
  });
})();
