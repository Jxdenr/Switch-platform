/* Money wave charts and volume donuts.
   Wave: point at (or tab to) a day and a guide line drops, dots sit on both curves, and a tooltip shows
   Money in, Money out and margin kept for that day. Donut: Supplier / Client switch without a reload,
   and pointing at a slice or a name lights up the matching pair and shows its volume in the middle. */
(function () {
  "use strict";

  document.querySelectorAll("svg.chart.wave").forEach(function (svg) {
    const card = svg.closest(".card") || svg.parentNode;
    const tip = svg.nextElementSibling && svg.nextElementSibling.classList.contains("wavetip") ? svg.nextElementSibling : null;
    const guide = svg.querySelector(".guide");
    const dotIn = svg.querySelector("circle.dot.in[visibility]");
    const dotOut = svg.querySelector("circle.dot.out[visibility]");
    const one = svg.classList.contains("one");

    function place(el, x, y) { if (!el) return; el.setAttribute("cx", x); el.setAttribute("cy", y); el.setAttribute("visibility", "visible"); }
    function show(g) {
      const x = +g.dataset.x;
      guide.setAttribute("x1", x); guide.setAttribute("x2", x); guide.setAttribute("visibility", "visible");
      place(dotIn, x, g.dataset.yin);
      if (!one) place(dotOut, x, g.dataset.yout);
      if (!tip) return;
      tip.textContent = "";
      const h = document.createElement("b"); h.textContent = g.dataset.label; tip.appendChild(h);
      const rows = one ? [["in", "Earned", g.dataset.in]]
        : [["in", "Money in", g.dataset.in], ["out", "Money out", g.dataset.out], ["band", "Margin kept", g.dataset.margin]];
      rows.forEach(function (r) {
        const row = document.createElement("span"); row.className = "tiprow";
        const sw = document.createElement("i"); sw.className = "sw " + (r[0] === "band" ? "band" : "ln " + r[0]);
        const k = document.createElement("span"); k.textContent = r[1];
        const v = document.createElement("strong"); v.textContent = r[2];
        row.append(sw, k, v); tip.appendChild(row);
      });
      tip.hidden = false;
      const sr = svg.getBoundingClientRect(), cr = card.getBoundingClientRect();
      const scale = sr.width / svg.viewBox.baseVal.width;
      const px = sr.left - cr.left + x * scale;
      const py = sr.top - cr.top + Math.min(+g.dataset.yin, +g.dataset.yout || 1e9) * scale;
      const half = tip.offsetWidth / 2;
      tip.style.left = Math.max(half + 6, Math.min(cr.width - half - 6, px)) + "px";
      tip.style.top = Math.max(tip.offsetHeight + 6, py - 12) + "px";
    }
    function hide() {
      if (tip) tip.hidden = true;
      [guide, dotIn, dotOut].forEach(function (el) { if (el) el.setAttribute("visibility", "hidden"); });
    }
    svg.querySelectorAll("g.col").forEach(function (g) {
      g.addEventListener("mouseenter", function () { show(g); });
      g.addEventListener("focus", function () { show(g); });
      g.addEventListener("blur", hide);
    });
    svg.addEventListener("mouseleave", hide);
  });

  document.querySelectorAll("[data-donut]").forEach(function (box) {
    const name = box.querySelector("[data-donut-name]");
    box.querySelectorAll("[data-show]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        box.querySelectorAll("[data-show]").forEach(function (b) {
          const on = b === btn; b.classList.toggle("on", on); b.setAttribute("aria-selected", on ? "true" : "false");
        });
        box.querySelectorAll("[data-pane]").forEach(function (p) { p.hidden = p.dataset.pane !== btn.dataset.show; });
        if (name) name.textContent = btn.dataset.show;
      });
    });
    box.querySelectorAll("[data-pane]").forEach(function (pane) {
      const v = pane.querySelector("[data-mid-v]"), l = pane.querySelector("[data-mid-l]");
      if (!v) return;
      const v0 = v.textContent, l0 = l.textContent, unit = l0.split(" ")[0];
      function lit(i) {
        pane.classList.toggle("focus", i !== null);
        pane.querySelectorAll("[data-i]").forEach(function (el) { el.classList.toggle("lit", el.dataset.i === i); });
        const li = i === null ? null : pane.querySelector("li[data-i='" + i + "']");
        v.textContent = li ? li.dataset.v : v0;
        l.textContent = li ? unit + " · " + li.dataset.p : l0;
      }
      pane.querySelectorAll("[data-i]").forEach(function (el) {
        el.addEventListener("mouseenter", function () { lit(el.dataset.i); });
        el.addEventListener("mouseleave", function () { lit(null); });
        el.addEventListener("focus", function () { lit(el.dataset.i); });
        el.addEventListener("blur", function () { lit(null); });
      });
    });
  });
})();
