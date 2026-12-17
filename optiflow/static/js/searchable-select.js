/* Searchable select — progressively enhances <select class="ss"> into a
 * type-to-filter combo box. Vanilla JS, no dependencies.
 * Usage: SearchSelect.init() after DOM ready (auto-wires selects with .ss),
 * or SearchSelect.enhance(selectEl) for dynamically added ones. */
(function () {
  "use strict";
  if (window.SearchSelect) return;   // a page may load it again

  const digits = s => s.replace(/\D/g, "");
  /* every typed word is in the text; names starting with it come first */
  function rank(o, q) {
    const num = digits(q);
    if (num.length >= 3 && num.length === q.replace(/[\s+().-]/g, "").length) return digits(o.text).includes(num.slice(-10)) ? 0 : -1;
    if (!q.split(/\s+/).every(w => o.lower.includes(w))) return -1;
    return o.lower.startsWith(q) ? 0 : o.lower.includes(" " + q) ? 1 : 2;
  }

  function enhance(select) {
    if (select.dataset.ssReady) return select.__ss;
    select.dataset.ssReady = "1";
    select.style.display = "none";
    /* a hidden box cannot say it is empty: the visible one does */
    if (select.required) { select.required = false; select.dataset.need = "1"; }

    const wrap = document.createElement("div");
    wrap.className = "ss-wrap";
    const box = document.createElement("input");
    box.type = "text";
    box.className = "ss-box" + (select.className.includes("wide") ? " wide" : "");
    box.placeholder = "Type to search…";
    box.autocomplete = "off";
    box.setAttribute("role", "combobox");
    box.setAttribute("aria-expanded", "false");
    if (select.getAttribute("aria-label")) box.setAttribute("aria-label", select.getAttribute("aria-label"));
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
    function check() {
      box.setCustomValidity(select.dataset.need === "1" && !+select.value && !(select.value && isNaN(select.value))
        ? "Pick one from the list." : "");
    }
    function render(q) {
      list.innerHTML = "";
      filtered = !q ? options : options.filter(o => o.value && o.value !== "0")
        .map(o => [rank(o, q), o]).filter(x => x[0] >= 0).sort((a, b) => a[0] - b[0]).map(x => x[1]);
      const max = 200;
      filtered.slice(0, max).forEach((o, i) => {
        const item = document.createElement("div");
        item.className = "ss-item" + (o.value === select.value ? " selected" : "");
        item.setAttribute("role", "option");
        item.textContent = o.text;
        item.dataset.idx = String(i);
        item.addEventListener("mousedown", ev => ev.preventDefault());
        item.addEventListener("click", ev => { ev.preventDefault(); pick(i); });
        list.appendChild(item);
      });
      if (!filtered.length) {
        const none = document.createElement("div");
        none.className = "ss-none";
        none.textContent = "No matches";
        list.appendChild(none);
      } else if (filtered.length > max) {
        const more = document.createElement("div");
        more.className = "ss-none";
        more.textContent = "Only the first " + max + " are shown. Type more to narrow it down.";
        list.appendChild(more);
      }
      list.scrollTop = 0;
      active = q && filtered.length ? 0 : -1;   // the row Enter takes
      markActive();
    }
    function pick(i) {
      const o = filtered[i];
      if (!o) return;
      select.value = o.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      close();
    }
    /* near the right edge the list opens leftwards */
    function show() {
      list.style.display = "block";
      list.style.left = list.style.right = "";
      if (list.getBoundingClientRect().right > document.documentElement.clientWidth - 8) {
        list.style.left = "auto";
        list.style.right = "0";
      }
    }
    function open() {
      box.value = "";
      render("");
      show();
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
      check();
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
    box.addEventListener("click", () => { if (list.style.display !== "block") open(); });
    box.addEventListener("input", () => { render(box.value.trim().toLowerCase()); show(); });
    box.addEventListener("blur", () => setTimeout(close, 120));
    box.addEventListener("keydown", ev => {
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        active = Math.min(active + 1, Math.min(filtered.length, 200) - 1);
        markActive(); scrollActive();
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        active = Math.max(active - 1, 0);
        markActive(); scrollActive();
      } else if (ev.key === "Enter" && list.style.display === "block") {
        const same = active >= 0 && filtered[active] && filtered[active].value === select.value;
        if (!box.value.trim() && (active < 0 || same)) { close(); return; }   // nothing typed: go on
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
