/* Ask Alfred: the round button on every page and the chat it opens.
 *
 * On the paper, questions go to /api/paper/ask with the edition and the story
 * the reader pointed at; everywhere else to /api/ask. Other scripts open it
 * with a context: AlfredAsk.open({edition, story, label}). */
(function () {
  "use strict";
  var fab = document.getElementById("askfab"), dock = document.getElementById("askdock");
  if (!fab || !dock) return;
  var log = document.getElementById("asklog"), form = document.getElementById("askform"),
      box = document.getElementById("askq"), send = document.getElementById("asksend"),
      ctxLabel = document.getElementById("askctx");
  var reader = document.getElementById("reader");
  var ctx = { edition: reader ? reader.dataset.edition : null, story: null };

  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : s; return d.innerHTML; }
  function open(c) {
    if (c) {
      if (c.edition) ctx.edition = c.edition;
      ctx.story = c.story || null;
      if (c.label) ctxLabel.textContent = c.label;
    }
    dock.hidden = false;
    requestAnimationFrame(function () { dock.classList.add("open"); });
    fab.setAttribute("aria-expanded", "true");
    document.body.classList.add("ask-open");
    setTimeout(function () { box.focus(); }, 120);
  }
  function close() {
    dock.classList.remove("open");
    fab.setAttribute("aria-expanded", "false");
    document.body.classList.remove("ask-open");
    setTimeout(function () { if (!dock.classList.contains("open")) dock.hidden = true; }, 220);
  }
  fab.addEventListener("click", function () { dock.classList.contains("open") ? close() : open(); });
  document.getElementById("askclose").addEventListener("click", close);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && dock.classList.contains("open")) close(); });

  function grow() { box.style.height = "auto"; box.style.height = Math.min(box.scrollHeight, 140) + "px"; }
  box.addEventListener("input", grow);
  box.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
  });

  function add(cls, html) {
    var d = document.createElement("div");
    d.className = cls; d.innerHTML = html;
    log.appendChild(d); log.scrollTop = log.scrollHeight;
    return d;
  }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var q = box.value.trim();
    if (!q) return;
    var hint = log.querySelector(".askdock-hint"); if (hint) hint.remove();
    add("askmsg q", esc(q));
    var pending = add("askmsg a pending", '<span class="dots"><i></i><i></i><i></i></span>');
    box.value = ""; grow(); send.disabled = true;
    var url = ctx.edition ? "/api/paper/ask" : "/api/ask";
    var body = ctx.edition ? { question: q, edition: ctx.edition, story: ctx.story } : { question: q, depth: "quick" };
    fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (j) { return [r.ok, j]; }); })
      .then(function (res) {
        if (!res[0]) { pending.className = "askmsg a err"; pending.textContent = res[1].error || "Something went wrong."; return; }
        pending.className = "askmsg a";
        pending.innerHTML = res[1].html || "";
        if (res[1].charts && window.MIA_CHARTS) {
          Object.assign(window.MIA_CHARTS, res[1].charts);
          if (window.AlfredCharts && window.AlfredCharts.ensure) {
            Array.prototype.forEach.call(pending.querySelectorAll("[data-chart]"), window.AlfredCharts.ensure);
          }
        }
        log.scrollTop = log.scrollHeight;
      })
      .catch(function () { pending.className = "askmsg a err"; pending.textContent = "The connection dropped. Try again."; })
      .finally(function () { send.disabled = false; });
  });

  window.AlfredAsk = { open: open, close: close };
})();
