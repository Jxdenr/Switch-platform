// Prevent repeated submissions while the browser is navigating to the result.
(function () {
  const pending = new Map();

  function restore(form) {
    const state = pending.get(form);
    if (!state) return;
    state.button.disabled = false;
    if (state.button.tagName === "INPUT") state.button.value = state.label;
    else state.button.textContent = state.label;
    if (state.hidden) state.hidden.remove();
    if (state.busy === null) form.removeAttribute("aria-busy");
    else form.setAttribute("aria-busy", state.busy);
    pending.delete(form);
  }

  document.addEventListener("submit", function (event) {
    const form = event.target;
    if (!form.matches("form[data-once]") || event.defaultPrevented) return;
    if (pending.has(form)) {
      event.preventDefault();
      return;
    }
    const target = form.querySelector("[data-once-submit]");
    const button = event.submitter || target || form.querySelector("button[type=submit], button:not([type]), input[type=submit]");
    if (!button || (target && button !== target)) return;
    const label = button.tagName === "INPUT" ? button.value : button.textContent;
    // Disabled submitters are omitted from form data. Preserve their name and value.
    let hidden = null;
    if (button.name) {
      hidden = document.createElement("input");
      hidden.type = "hidden";
      hidden.name = button.name;
      hidden.value = button.value;
      form.appendChild(hidden);
    }
    pending.set(form, { button, label, hidden, busy: form.getAttribute("aria-busy") });
    form.setAttribute("aria-busy", "true");
    button.disabled = true;
    const working = form.dataset.onceLabel || "Working…";
    if (button.tagName === "INPUT") button.value = working;
    else button.textContent = working;
    // Other listeners may cancel submission after this listener runs.
    setTimeout(function () { if (event.defaultPrevented) restore(form); }, 0);
  });

  window.addEventListener("pageshow", function () {
    Array.from(pending.keys()).forEach(restore);
  });
})();
