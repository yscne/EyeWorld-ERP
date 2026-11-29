/**
 * OFTree — accessible navigation tree for OptiFlow sidebars.
 * Vanilla JS, no dependencies. Follows the WAI-ARIA tree view pattern:
 * role="tree"/"group"/"treeitem", aria-expanded, aria-level, aria-current,
 * roving tabindex, ArrowUp/Down/Left/Right/Home/End/Enter keyboard support.
 * Expanded state persists in sessionStorage per storage key (role).
 */
(function () {
  "use strict";

  var EXPANDED = "of-tree-expanded:";

  function loadState(key) {
    try { return JSON.parse(sessionStorage.getItem(EXPANDED + key) || "{}"); }
    catch (e) { return {}; }
  }
  function saveState(key, state) {
    try { sessionStorage.setItem(EXPANDED + key, JSON.stringify(state)); }
    catch (e) { /* storage unavailable — ignore */ }
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function init(container, data, opts) {
    opts = opts || {};
    var state = opts.storageKey ? loadState(opts.storageKey) : {};
    var activePath = opts.activePath || null;
    var persist = !!opts.storageKey;

    // leaves may carry a base-path prefix (e.g. /apps/optiflow/dashboard)
    // while activePath is the bare route — match on suffix
    function isActive(path) {
      if (!activePath || !path) return false;
      return path === activePath || path.endsWith(activePath);
    }

    container.innerHTML = "";
    var root = el("ul", "of-level");
    root.setAttribute("role", "tree");
    root.setAttribute("aria-label", "Main navigation");

    function store(id, open) {
      if (!persist) return;
      if (open) state[id] = 1; else delete state[id];
      saveState(opts.storageKey, state);
    }

    function buildGroup(item, level) {
      var li = el("li", "of-li");
      li.setAttribute("role", "none");

      var row = el("div", "of-node of-group");
      row.setAttribute("role", "treeitem");
      row.setAttribute("aria-level", String(level));
      row.setAttribute("aria-expanded", "false");
      row.tabIndex = -1;

      var caret = el("span", "of-caret");
      caret.setAttribute("aria-hidden", "true");
      row.appendChild(caret);
      // group title links to the section hub (overview page) when provided
      if (item.hub) {
        var hubA = el("a", "of-label", item.title);
        hubA.href = item.hub;
        hubA.title = "Open " + item.title + " overview";
        row.appendChild(hubA);
      } else {
        row.appendChild(el("span", "of-label", item.title));
      }

      var childWrap = el("ul", "of-level of-sub");
      childWrap.setAttribute("role", "group");

      var id = "g:" + item.title;
      var open = !!state[id];

      // auto-expand groups on the active path
      var hasActive = (item.subs || []).some(function (s) {
        return (s.items || []).some(function (it) { return isActive(it.path); });
      });
      if (hasActive) open = true;

      row.addEventListener("click", function () { setOpen(!isOpen()); });
      row.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(!isOpen()); }
      });

      function isOpen() { return row.getAttribute("aria-expanded") === "true"; }
      function setOpen(v) {
        row.setAttribute("aria-expanded", v ? "true" : "false");
        li.classList.toggle("open", v);
        store(id, v);
      }

      (item.subs || []).forEach(function (sub) {
        var subLi = el("li", "of-li");
        subLi.setAttribute("role", "none");

        var subOpen = false;
        var subHasActive = (sub.items || []).some(function (it) { return isActive(it.path); });
        var subRow = el("div", "of-node of-subgroup");
        subRow.setAttribute("role", "treeitem");
        subRow.setAttribute("aria-level", String(level + 1));
        subRow.tabIndex = -1;
        var subCaret = el("span", "of-caret");
        subCaret.setAttribute("aria-hidden", "true");
        subRow.appendChild(subCaret);
        subRow.appendChild(el("span", "of-label", sub.title));

        var leafWrap = el("ul", "of-level of-leaves");
        leafWrap.setAttribute("role", "group");

        subRow.addEventListener("click", function () {
          subOpen = !subOpen;
          subRow.setAttribute("aria-expanded", subOpen ? "true" : "false");
          subLi.classList.toggle("open", subOpen);
        });
        subRow.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); subRow.click(); }
        });

        if (subHasActive) {
          subOpen = true;
          open = true;
        }

        (sub.items || []).forEach(function (it) {
          var leafLi = el("li", "of-li");
          leafLi.setAttribute("role", "none");
          var a = el("a", "of-node of-leaf", it.label);
          a.setAttribute("role", "treeitem");
          a.setAttribute("aria-level", String(level + 2));
          a.href = it.path;
          if (it.help) a.title = it.help;
          a.tabIndex = -1;
          if (isActive(it.path)) {
            a.classList.add("active");
            a.setAttribute("aria-current", "page");
          }
          leafLi.appendChild(a);
          leafWrap.appendChild(leafLi);
        });

        subRow.setAttribute("aria-expanded", subOpen ? "true" : "false");
        if (subOpen) subLi.classList.add("open");
        subLi.appendChild(subRow);
        subLi.appendChild(leafWrap);
        childWrap.appendChild(subLi);
      });

      row.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) li.classList.add("open");
      li.appendChild(row);
      li.appendChild(childWrap);
      return li;
    }

    data.forEach(function (g) { root.appendChild(buildGroup(g, 1)); });
    container.appendChild(root);

    // roving tabindex + arrow-key navigation (WAI-ARIA tree pattern)
    function visible() {
      return Array.prototype.filter.call(
        root.querySelectorAll(".of-node"),
        function (n) { return n.offsetParent !== null; }
      );
    }
    root.addEventListener("keydown", function (e) {
      var list = visible();
      var idx = list.indexOf(document.activeElement);
      if (idx < 0) return;
      var node = list[idx];
      var next = null;
      if (e.key === "ArrowDown") next = list[idx + 1] || list[0];
      else if (e.key === "ArrowUp") next = list[idx - 1] || list[list.length - 1];
      else if (e.key === "ArrowRight") {
        if (node.classList.contains("of-group") &&
            node.getAttribute("aria-expanded") === "false") node.click();
        else next = list[idx + 1];
      } else if (e.key === "ArrowLeft") {
        if (node.getAttribute("aria-expanded") === "true") node.click();
        else next = list[idx - 1];
      } else if (e.key === "Home") next = list[0];
      else if (e.key === "End") next = list[list.length - 1];
      if (next) { e.preventDefault(); next.focus(); }
    });

    var active = root.querySelector(".of-leaf.active");
    if (active) active.tabIndex = 0;
    else {
      var first = root.querySelector(".of-node");
      if (first) first.tabIndex = 0;
    }
  }

  window.OFTree = { init: init };
})();
