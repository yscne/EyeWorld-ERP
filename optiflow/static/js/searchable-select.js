/* Searchable select — progressively enhances <select class="ss"> into a
 * type-to-filter combo box. Vanilla JS, no dependencies.
 * Usage: SearchSelect.init() after DOM ready (auto-wires selects with .ss),
 * or SearchSelect.enhance(selectEl) for dynamically added ones. */
(function () {
  "use strict";

  function enhance(select) {
    if (select.dataset.ssReady) return select.__ss;
    select.dataset.ssReady = "1";
    select.style.display = "none";

    const wrap = document.createElement("div");
    wrap.className = "ss-wrap";
    const box = document.createElement("input");
    box.type = "text";
    box.className = "ss-box" + (select.className.includes("wide") ? " wide" : "");
    box.placeholder = "Type to search…";
    box.autocomplete = "off";
    box.setAttribute("role", "combobox");
    box.setAttribute("aria-expanded", "false");
    const list = document.createElement("div");
    list.className = "ss-list";
    list.setAttribute("role", "listbox");
    wrap.appendChild(box);
    wrap.appendChild(list);
    select.parentNode.insertBefore(wrap, select.nextSibling);

    const options = Array.from(select.options).map(o => ({
      el: o, value: o.value, text: o.textContent.trim(), lower: o.textContent.toLowerCase()
    }));
    if (select.dataset.placeholder) box.placeholder = select.dataset.placeholder;
    let filtered = options;
    let active = -1;

    function label() {
      const sel = select.options[select.selectedIndex];
      return sel && sel.value !== "" ? sel.textContent.trim() : "";
    }
    function render(q) {
      list.innerHTML = "";
      filtered = options.filter(o =>
        !q || o.lower.includes(q) || o.value.toLowerCase().includes(q));
      const max = 200;
      filtered.slice(0, max).forEach((o, i) => {
        const item = document.createElement("div");
        item.className = "ss-item" + (o.value === select.value ? " selected" : "");
        item.setAttribute("role", "option");
        item.textContent = o.text;
        item.dataset.idx = String(i);
        item.addEventListener("mousedown", ev => {
          ev.preventDefault();
          pick(i);
        });
        list.appendChild(item);
      });
      if (!filtered.length) {
        const none = document.createElement("div");
        none.className = "ss-none";
        none.textContent = "No matches";
        list.appendChild(none);
      }
      active = -1;
    }
    function pick(i) {
      const o = filtered[i];
      if (!o) return;
      select.value = o.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      close();
    }
    function open() {
      box.value = "";
      render("");
      list.style.display = "block";
      box.setAttribute("aria-expanded", "true");
      if (select.value) {
        const cur = filtered.findIndex(o => o.value === select.value);
        if (cur >= 0) { active = cur; markActive(); scrollActive(); }
      }
    }
    function close() {
      list.style.display = "none";
      box.setAttribute("aria-expanded", "false");
      box.value = label();
    }
    function markActive() {
      Array.from(list.children).forEach(c => c.classList.remove("active"));
      if (active >= 0 && list.children[active]) list.children[active].classList.add("active");
    }
    function scrollActive() {
      const el = list.children[active];
      if (el) el.scrollIntoView({ block: "nearest" });
    }

    box.addEventListener("focus", open);
    box.addEventListener("input", () => { render(box.value.trim().toLowerCase()); list.style.display = "block"; });
    box.addEventListener("blur", () => setTimeout(close, 120));
    box.addEventListener("keydown", ev => {
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        active = Math.min(active + 1, filtered.length - 1);
        markActive(); scrollActive();
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        active = Math.max(active - 1, 0);
        markActive(); scrollActive();
      } else if (ev.key === "Enter" && list.style.display === "block") {
        ev.preventDefault();
        pick(active >= 0 ? active : 0);
      } else if (ev.key === "Escape") {
        close();
      }
    });

    close();
    const api = { select, box, refresh: close };
    select.__ss = api;
    return api;
  }

  function init(root) {
    (root || document).querySelectorAll("select.ss").forEach(enhance);
  }

  window.SearchSelect = { enhance, init };
  document.addEventListener("DOMContentLoaded", () => init());
})();
