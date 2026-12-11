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
  // Questions go to the global Ask dock (askdock.js), focused on a story.
  $$(".askthis").forEach(function (b) {
    b.addEventListener("click", function () {
      var art = document.getElementById(b.dataset.ask);
      if (window.AlfredAsk) window.AlfredAsk.open({ edition: edition, story: b.dataset.ask,
        label: art ? art.dataset.headline : "About today's paper" });
    });
  });

  // Charts inside a closed "Read more" have no size until it opens.
  $$("details.more").forEach(function (d) {
    d.addEventListener("toggle", function () {
      if (d.open) setTimeout(function () { window.dispatchEvent(new Event("resize")); }, 30);
    });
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
