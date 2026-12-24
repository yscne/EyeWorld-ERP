/**
 * OFTree — flat 2-level navigation sidebar for OptiFlow.
 * Vanilla JS, no dependencies.
 *
 *   data = [{title, pinned, items: [{path, label, icon, help, secondary}],
 *            hubs: [{hub, title}]}, ...]
 *
 * - pinned section: always visible, no header
 * - other sections: one header that toggles its direct links; the section
 *   holding the active route opens automatically, the rest start closed
 * - long sections tuck `secondary` links under an inline "More (N)" row
 * - open/closed state persists per storageKey (role) in sessionStorage
 * - ArrowUp/Down/Left/Right, Home/End, Enter/Space keyboard support
 * - OFTree.rail(button) wires the desktop collapse-to-icons toggle
 *   (body.sidebar-collapsed, persisted in localStorage)
 */
(function () {
  "use strict";

  var EXPANDED = "of-tree-expanded:";
  var RAIL_KEY = "of-sidebar-collapsed";
  var MORE_MIN = 7;  // sections with fewer links show them all, no "More"

  // 24×24 stroke icons drawn with currentColor (rendered at 16px)
  var ICONS = {
    "home": '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
    "cart": '<circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/><path d="M2 3h3l2.6 12.4a1.5 1.5 0 0 0 1.5 1.1h8.8a1.5 1.5 0 0 0 1.5-1.1L21 7H6"/>',
    "clipboard": '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V3h6v1"/><path d="M9 10h6M9 14h6M9 18h3"/>',
    "receipt": '<path d="M5 3h14v18l-2.5-1.5L14 21l-2-1.5L10 21l-2.5-1.5L5 21z"/><path d="M9 8h6M9 12h6M9 16h4"/>',
    "users": '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c0-3.6 2.9-6 6.5-6s6.5 2.4 6.5 6"/><path d="M16 4.6a3.5 3.5 0 0 1 0 6.8M18 14.3c2.1.7 3.5 2.8 3.5 5.7"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.2 3.6-7 8-7s8 2.8 8 7"/>',
    "user-plus": '<circle cx="10" cy="8" r="4"/><path d="M2.5 21c0-4.2 3.4-7 7.5-7 1.6 0 3 .4 4.2 1.1"/><path d="M19 14v6M16 17h6"/>',
    "eye": '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "file-text": '<path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8z"/><path d="M14 3v5h5"/><path d="M8.5 13h7M8.5 17h7"/>',
    "calendar": '<rect x="3.5" y="5" width="17" height="16" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
    "undo": '<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>',
    "wallet": '<path d="M19 7V5a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h14a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H5a2 2 0 0 1-2-2V6"/><path d="M16.5 14h.01"/>',
    "arrow-down": '<path d="M12 4v14M6 12l6 6 6-6"/><path d="M5 21h14"/>',
    "arrow-up": '<path d="M12 20V6M6 12l6-6 6 6"/><path d="M5 3h14"/>',
    "box": '<path d="M21 8 12 3 3 8v8l9 5 9-5z"/><path d="M3 8l9 5 9-5M12 13v8"/>',
    "swap": '<path d="M17 3l4 4-4 4"/><path d="M3 7h18"/><path d="M7 21l-4-4 4-4"/><path d="M21 17H3"/>',
    "activity": '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    "barcode": '<path d="M4 5v14M7 5v14M10.5 5v14M13 5v14M16.5 5v14M20 5v14"/>',
    "hash": '<path d="M5 9h15M4 15h15M10 3 8 21M16 3l-2 18"/>',
    "sliders": '<path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/>',
    "alert": '<path d="M12 3 2 20h20z"/><path d="M12 10v4.5M12 17.5h.01"/>',
    "check-square": '<rect x="3.5" y="3.5" width="17" height="17" rx="2.5"/><path d="M8 12l3 3 5-6"/>',
    "check": '<path d="M4 12.5l5 5L20 6.5"/>',
    "refresh": '<path d="M20 11a8 8 0 0 0-14.3-4.9L4 8"/><path d="M4 3v5h5"/><path d="M4 13a8 8 0 0 0 14.3 4.9L20 16"/><path d="M20 21v-5h-5"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "truck": '<path d="M2 6h12v10H2z"/><path d="M14 9h4l3 3.5V16h-7"/><circle cx="6" cy="18" r="1.8"/><circle cx="17" cy="18" r="1.8"/>',
    "factory": '<path d="M3 21V10l6 4V10l6 4V5h6v16z"/><path d="M7 18h2M12 18h2M17 18h2"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    "trending": '<path d="M3 17l6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
    "zap": '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
    "flask": '<path d="M9 3h6M10 3v6L4.5 19a1.3 1.3 0 0 0 1.1 2h12.8a1.3 1.3 0 0 0 1.1-2L14 9V3"/><path d="M7 15h10"/>',
    "tool": '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.8-3.8a6 6 0 0 1-7.9 7.9l-6.9 6.9a2.1 2.1 0 0 1-3-3l6.9-6.9a6 6 0 0 1 7.9-7.9z"/>',
    "stethoscope": '<path d="M5 3v6a4 4 0 0 0 8 0V3"/><path d="M9 13v2a5 5 0 0 0 10 0v-2"/><circle cx="19" cy="11" r="2"/>',
    "shield": '<path d="M12 3 4 6v6c0 4.5 3.4 8.2 8 9 4.6-.8 8-4.5 8-9V6z"/>',
    "umbrella": '<path d="M2.5 12a9.5 9.5 0 0 1 19 0z"/><path d="M12 12v7a2 2 0 0 1-4 0"/><path d="M12 2.5V3"/>',
    "bell": '<path d="M6 16V11a6 6 0 0 1 12 0v5l2 2H4z"/><path d="M10 21h4"/>',
    "phone": '<rect x="7" y="3" width="10" height="18" rx="2"/><path d="M11 18h2"/>',
    "tag": '<path d="M3 12V4a1 1 0 0 1 1-1h8l9 9-9 9z"/><circle cx="7.5" cy="7.5" r="1.2"/>',
    "inbox": '<path d="M3 13h5l1.5 3h5L16 13h5"/><path d="M5 5h14l2 8v6H3v-6z"/>',
    "store": '<path d="M3 9l1.5-5h15L21 9"/><path d="M3 9a3 3 0 0 0 6 0 3 3 0 0 0 6 0 3 3 0 0 0 6 0"/><path d="M5 12v9h14v-9M10 21v-5h4v5"/>',
    "briefcase": '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V5a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2M3 13h18"/>',
    "copy": '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V4a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v11a1 1 0 0 0 1 1h4"/>',
    "network": '<circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="19" r="2.5"/><path d="M12 7.5v4M12 11.5 6 17M12 11.5l6 5.5"/>',
    "archive": '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v11h14V9M10 13h4"/>',
    "layers": '<path d="M12 3 2 8l10 5 10-5z"/><path d="M2 13l10 5 10-5"/>',
    "gauge": '<path d="M4 18a9 9 0 1 1 16 0"/><path d="M12 14l4-5"/><circle cx="12" cy="14" r="1.2"/>',
    "book": '<path d="M4 4.5A1.5 1.5 0 0 1 5.5 3H20v15H5.5A1.5 1.5 0 0 0 4 19.5z"/><path d="M4 19.5A1.5 1.5 0 0 0 5.5 21H20v-3"/>',
    "book-open": '<path d="M2 5h6a4 4 0 0 1 4 4v12a3 3 0 0 0-3-3H2z"/><path d="M22 5h-6a4 4 0 0 0-4 4v12a3 3 0 0 1 3-3h7z"/>',
    "ticket": '<path d="M3 8V6a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v2a2.5 2.5 0 0 0 0 5v2a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-2a2.5 2.5 0 0 0 0-5z" transform="translate(0 1.5)"/><path d="M14 6.5v11"/>',
    "cash": '<rect x="2.5" y="6" width="19" height="12" rx="2"/><circle cx="12" cy="12" r="2.5"/><path d="M6 9.5v5M18 9.5v5"/>',
    "scale": '<path d="M12 3v18M7 21h10M5 7h14"/><path d="M5 7l-3 7a3 3 0 0 0 6 0zM19 7l-3 7a3 3 0 0 0 6 0z"/>',
    "columns": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16"/>',
    "edit": '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',
    "link": '<path d="M10 14a4.5 4.5 0 0 0 6.4 0l3-3a4.5 4.5 0 0 0-6.4-6.4l-1 1"/><path d="M14 10a4.5 4.5 0 0 0-6.4 0l-3 3a4.5 4.5 0 0 0 6.4 6.4l1-1"/>',
    "list": '<path d="M9 6h11M9 12h11M9 18h11"/><path d="M4 6h.01M4 12h.01M4 18h.01"/>',
    "repeat": '<path d="M17 2l4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="M7 22l-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>',
    "coins": '<ellipse cx="9" cy="7" rx="6" ry="3"/><path d="M3 7v5c0 1.7 2.7 3 6 3s6-1.3 6-3V7"/><path d="M9 15v2c0 1.7 2.7 3 6 3s6-1.3 6-3v-5c0-1.6-2.4-2.9-5.5-3"/>',
    "pie": '<path d="M21 12A9 9 0 1 1 12 3v9z"/><path d="M15 3.5A9 9 0 0 1 20.5 9H15z"/>',
    "target": '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/>',
    "percent": '<path d="M19 5 5 19"/><circle cx="7" cy="7" r="2.5"/><circle cx="17" cy="17" r="2.5"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9 7 7M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/>',
    "upload": '<path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
    "bar-chart": '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
    "funnel": '<path d="M3 4h18l-7 8.5V19l-4 2v-8.5z"/>',
    "grid": '<rect x="3.5" y="3.5" width="7" height="7" rx="1"/><rect x="13.5" y="3.5" width="7" height="7" rx="1"/><rect x="3.5" y="13.5" width="7" height="7" rx="1"/><rect x="13.5" y="13.5" width="7" height="7" rx="1"/>',
    "id-card": '<rect x="2.5" y="5" width="19" height="14" rx="2"/><circle cx="8.5" cy="11" r="2"/><path d="M5.5 16c.5-1.5 1.6-2.3 3-2.3s2.5.8 3 2.3M14.5 10h4M14.5 14h4"/>',
    "megaphone": '<path d="M3 10v4h4l9 5V5L7 10z"/><path d="M7 14l1.5 6h3L10 15"/><path d="M19.5 9.5a3.5 3.5 0 0 1 0 5"/>',
    "tent": '<path d="M12 4 2 20h20z"/><path d="M12 4l-4 16M12 4l4 16"/>',
    "share": '<circle cx="18" cy="5" r="2.5"/><circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="19" r="2.5"/><path d="M8.2 10.8l7.6-4.5M8.2 13.2l7.6 4.5"/>',
    "gift": '<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M5 12v9h14v-9M12 8v13"/><path d="M12 8C10.5 4 7 4 7 6s2.5 2 5 2c2.5 0 5 0 5-2s-3.5-2-5 2z"/>',
    "message": '<path d="M4 4h16a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H9l-5 4V5a1 1 0 0 1 1-1z"/>',
    "star": '<path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1 6.2L12 17.3 6.5 20.2l1-6.2L3 9.6l6.2-.9z"/>',
    "sparkle": '<path d="M12 3l1.9 5.6L19.5 10l-5.6 1.9L12 17.5l-1.9-5.6L4.5 10l5.6-1.4z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/>',
    "camera": '<path d="M3 8a1 1 0 0 1 1-1h3.5l1.5-2.5h6L16.5 7H20a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/><circle cx="12" cy="13" r="3.5"/>',
    "glasses": '<circle cx="6.5" cy="14.5" r="3.5"/><circle cx="17.5" cy="14.5" r="3.5"/><path d="M10 14.5c.6-.8 1.3-1 2-1s1.4.2 2 1"/><path d="M3 14 5 6h2M21 14l-2-8h-2"/>',
    "lock": '<rect x="4.5" y="10.5" width="15" height="10.5" rx="2"/><path d="M8 10.5V7a4 4 0 0 1 8 0v3.5"/>',
    "database": '<ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v13c0 1.7 3.6 3 8 3s8-1.3 8-3v-13"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
    "trash": '<path d="M4 7h16M10 11v6M14 11v6"/><path d="M6 7l1 13h10l1-13M9 7V4h6v3"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6M12 17h.01"/>',
    "graduation": '<path d="M2 9l10-5 10 5-10 5z"/><path d="M6 11v5c0 1.5 2.7 3 6 3s6-1.5 6-3v-5M22 9v6"/>',
    "overview": '<rect x="4" y="4" width="16" height="16" rx="2.5"/><path d="M9 15l6-6M10 9h5v5"/>',
    "more": '<circle cx="5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="19" cy="12" r="1.3"/>',
    "dot": '<circle cx="12" cy="12" r="3"/>'
  };

  function icon(name) {
    var span = document.createElement("span");
    span.className = "of-ico";
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" ' +
      'stroke="currentColor" stroke-width="1.75" stroke-linecap="round" ' +
      'stroke-linejoin="round">' + (ICONS[name] || ICONS.dot) + "</svg>";
    return span;
  }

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
    var persist = !!opts.storageKey;
    var state = persist ? loadState(opts.storageKey) : {};
    var activePath = opts.activePath || null;

    // links may carry a base-path prefix (e.g. /apps/optiflow/dashboard)
    // while activePath is the bare route — match on suffix
    function isActive(path) {
      if (!activePath || !path) return false;
      return path === activePath || path.endsWith(activePath);
    }
    function store(id, open) {
      if (!persist) return;
      state[id] = open ? 1 : 0;
      saveState(opts.storageKey, state);
    }

    container.innerHTML = "";
    var root = el("ul", "of-level");
    root.setAttribute("role", "tree");
    root.setAttribute("aria-label", "Main navigation");

    function buildLink(it) {
      var li = el("li", "of-li");
      li.setAttribute("role", "none");
      var a = el("a", "of-node of-leaf");
      a.setAttribute("role", "treeitem");
      a.href = it.path;
      a.tabIndex = -1;
      a.title = it.help ? it.label + " — " + it.help : it.label;
      a.appendChild(icon(it.icon));
      a.appendChild(el("span", "of-text", it.label));
      if (isActive(it.path)) {
        a.classList.add("active");
        a.setAttribute("aria-current", "page");
      }
      li.appendChild(a);
      return li;
    }

    // toggle row (section header or "More"): returns {row, set, get}
    function toggler(row, li, id, initial) {
      row.setAttribute("role", "treeitem");
      row.tabIndex = -1;
      function get() { return row.getAttribute("aria-expanded") === "true"; }
      function set(v, save) {
        row.setAttribute("aria-expanded", v ? "true" : "false");
        li.classList.toggle("open", v);
        if (save) store(id, v);
      }
      row.addEventListener("click", function () { set(!get(), true); });
      row.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); set(!get(), true); }
      });
      set(initial, false);
    }

    function buildSection(sec) {
      var items = sec.items || [];
      var li = el("li", "of-li of-sec" + (sec.pinned ? " of-pinned" : ""));
      li.setAttribute("role", "none");
      var list = el("ul", "of-level of-items");
      list.setAttribute("role", "group");
      var hasActive = items.some(function (it) { return isActive(it.path); });

      if (!sec.pinned) {
        var id = "s:" + sec.title;
        var head = el("div", "of-node of-head");
        head.setAttribute("aria-level", "1");
        head.appendChild(el("span", "of-text", sec.title));
        (sec.hubs || []).forEach(function (h) {
          var hub = el("a", "of-hub");
          hub.href = h.hub;
          hub.title = "Open " + h.title + " overview";
          hub.setAttribute("aria-label", hub.title);
          hub.tabIndex = -1;
          hub.appendChild(icon("overview"));
          hub.addEventListener("click", function (e) { e.stopPropagation(); });
          head.appendChild(hub);
        });
        head.appendChild(el("span", "of-chev", ""));
        li.appendChild(head);
        var stored = state[id];
        toggler(head, li, id, hasActive || stored === 1);
      } else {
        li.classList.add("open");
      }

      var useMore = items.length >= MORE_MIN &&
        items.some(function (it) { return it.secondary; });
      var primary = useMore ? items.filter(function (it) { return !it.secondary; }) : items;
      var extra = useMore ? items.filter(function (it) { return it.secondary; }) : [];
      primary.forEach(function (it) { list.appendChild(buildLink(it)); });

      if (extra.length) {
        var mid = "m:" + sec.title;
        var moreLi = el("li", "of-li of-more");
        moreLi.setAttribute("role", "none");
        var moreRow = el("div", "of-node of-more-row");
        moreRow.appendChild(icon("more"));
        moreRow.appendChild(el("span", "of-text", "More (" + extra.length + ")"));
        moreRow.appendChild(el("span", "of-chev", ""));
        moreRow.title = "More " + sec.title + " screens";
        var moreList = el("ul", "of-level of-items");
        moreList.setAttribute("role", "group");
        extra.forEach(function (it) { moreList.appendChild(buildLink(it)); });
        var moreActive = extra.some(function (it) { return isActive(it.path); });
        toggler(moreRow, moreLi, mid, moreActive || state[mid] === 1);
        moreLi.appendChild(moreRow);
        moreLi.appendChild(moreList);
        list.appendChild(moreLi);
      }
      li.appendChild(list);
      return li;
    }

    (data || []).forEach(function (sec) {
      if ((sec.items || []).length) root.appendChild(buildSection(sec));
    });
    container.appendChild(root);

    // roving tabindex + arrow-key navigation over the visible rows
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
      var expandable = node.hasAttribute("aria-expanded");
      var next = null;
      if (e.key === "ArrowDown") next = list[idx + 1] || list[0];
      else if (e.key === "ArrowUp") next = list[idx - 1] || list[list.length - 1];
      else if (e.key === "ArrowRight" && expandable &&
               node.getAttribute("aria-expanded") === "false") node.click();
      else if (e.key === "ArrowLeft" && expandable &&
               node.getAttribute("aria-expanded") === "true") node.click();
      else if (e.key === "Home") next = list[0];
      else if (e.key === "End") next = list[list.length - 1];
      if (next) {
        e.preventDefault();
        node.tabIndex = -1;
        next.tabIndex = 0;
        next.focus();
      }
    });

    var active = root.querySelector(".of-leaf.active");
    var start = active || root.querySelector(".of-node");
    if (start) start.tabIndex = 0;
    if (active && active.scrollIntoView) {
      // keep the current screen in view inside the scrolling nav
      var box = container.getBoundingClientRect();
      var r = active.getBoundingClientRect();
      if (r.bottom > box.bottom || r.top < box.top) active.scrollIntoView({ block: "center" });
    }
  }

  // Desktop collapse-to-icon-rail toggle. State lives on <body> so CSS can
  // restyle the layout; the ≤900px drawer ignores it.
  function rail(button) {
    if (!button) return;
    function get() { return document.body.classList.contains("sidebar-collapsed"); }
    function sync() {
      var c = get();
      button.setAttribute("aria-pressed", c ? "true" : "false");
      button.title = c ? "Expand sidebar" : "Collapse sidebar";
      button.setAttribute("aria-label", button.title);
    }
    button.addEventListener("click", function () {
      var c = !get();
      document.body.classList.toggle("sidebar-collapsed", c);
      try { localStorage.setItem(RAIL_KEY, c ? "1" : "0"); } catch (e) { /* ignore */ }
      sync();
    });
    sync();
  }

  function restoreRail() {
    try {
      if (localStorage.getItem(RAIL_KEY) === "1") document.body.classList.add("sidebar-collapsed");
    } catch (e) { /* ignore */ }
  }

  window.OFTree = { init: init, rail: rail, restoreRail: restoreRail };
})();
