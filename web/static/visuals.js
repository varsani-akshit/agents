/* The paper's visuals: they animate in as they scroll into view, and any
 * chart or image opens full screen on a click (charts redraw at full size,
 * so zoom and the tooltip work properly there). Cards are rendered on the
 * server; nothing here is needed to read them.
 */
(function () {
  "use strict";
  var cards = Array.prototype.slice.call(document.querySelectorAll(".viz"));
  if ("IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (es) {
      es.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } });
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.12 });
    cards.forEach(function (c) { io.observe(c); });
  } else {
    cards.forEach(function (c) { c.classList.add("in"); });
  }

  var modal = null;
  function close() {
    if (!modal) return;
    var m = modal; modal = null;
    m.classList.remove("open");
    var ch = m.querySelector(".chart"); if (ch && ch._chart) ch._chart.dispose();
    setTimeout(function () { m.remove(); }, 200);
    document.body.style.overflow = "";
  }
  function open(node) {
    close();
    modal = document.createElement("div");
    modal.className = "vz-modal";
    modal.innerHTML = '<div class="vz-box" role="dialog" aria-modal="true"><button type="button" class="vz-x" aria-label="Close">' +
      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg></button></div>';
    var box = modal.querySelector(".vz-box");
    if (node.tagName === "IMG") {
      var img = document.createElement("img"); img.src = node.src; img.alt = node.alt; box.appendChild(img);
    } else {
      var key = node.dataset.chart, spec = (window.MIA_CHARTS || {})[key];
      var fig = document.createElement("figure");
      fig.className = "chart";
      fig.innerHTML = node.querySelector(".chart-head").outerHTML + '<div class="chart-canvas"></div>';
      box.appendChild(fig);
      if (spec && window.AlfredCharts) requestAnimationFrame(function () { window.AlfredCharts.draw(fig, spec); });
    }
    modal.addEventListener("click", function (e) { if (e.target === modal || e.target.closest(".vz-x")) close(); });
    document.body.appendChild(modal);
    document.body.style.overflow = "hidden";
    requestAnimationFrame(function () { modal.classList.add("open"); });
    modal.querySelector(".vz-x").focus();
  }
  document.addEventListener("click", function (e) {
    var t = e.target.closest("[data-expand]");
    if (!t || e.target.closest(".chart-canvas, details, a, button")) return;
    open(t);
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") close(); });
})();
