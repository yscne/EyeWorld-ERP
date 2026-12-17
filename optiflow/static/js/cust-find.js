/* Customer search: every match in a list under the box.
   The highlighted row is the one Enter takes: the first, until the arrow keys move it.
     CustFind.attach(input, {pick: customer => …, …options below})
   or on a plain search box:
     data-cust-find="open"    picking opens the customer's page (the rest of the app is one row away)
     data-cust-find="filter"  picking fills the box and runs its search form */
(function () {
  'use strict';
  if (window.CustFind) return;
  var MOST = 100;   // what the server sends at most (services/customers.py)

  function make(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text) n.textContent = text;
    return n;
  }
  function detail(c) {
    return [c.phone, c.place, c.who && c.who.length ? 'Patient: ' + c.who.join(', ') : ''].filter(Boolean).join(' · ');
  }

  /* opts, all but pick optional:
       url(q)          where to ask; answers a list
       row(hit)        [title, detail]
       enter(q)        false: Enter takes a row only after the arrow keys chose it
       ready(q)        false: too little typed to search
       found(q, hits)  true: dealt with, show no list
       more(q, hits)   rows to add at the end: [{title, run}]
       none(q)         what to say when nobody matches; blank shows nothing
       noneEnter()     Enter was pressed and nobody matches */
  function attach(input, opts) {
    if (input.custFind) return input.custFind;
    var url = opts.url || function (q) { return '/api/customers/search?q=' + encodeURIComponent(q); };
    var row = opts.row || function (c) { return [c.name, detail(c)]; };
    var ready = opts.ready || function (q) { return q.length >= 2; };
    var list = make('div', 'ss-list cf-list');
    list.id = 'cf' + Math.random().toString(36).slice(2, 9);
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Matching customers');
    input.parentNode.classList.add('cf-host');
    input.parentNode.appendChild(list);
    input.autocomplete = 'off';
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', list.id);
    input.setAttribute('aria-expanded', 'false');

    var rows = [], active = -1, run = 0, timer = null;
    var waiting = false, enterWaits = false;   // Enter pressed before the answer came
    var settled = input.value;                 // text that needs no list: picked, or there from the start

    function isOpen() { return list.style.display === 'block'; }
    function hide() {
      list.style.display = 'none'; active = -1;
      input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant');
    }
    function close() { run++; clearTimeout(timer); waiting = enterWaits = false; rows = []; hide(); }
    function mark(i) {
      active = i;
      rows.forEach(function (r, n) { r.el.classList.toggle('active', n === i); r.el.setAttribute('aria-selected', n === i); });
      if (rows[i]) { rows[i].el.scrollIntoView({block: 'nearest'}); input.setAttribute('aria-activedescendant', rows[i].el.id); }
      else input.removeAttribute('aria-activedescendant');
    }
    function take(i) {
      var r = rows[i];
      if (!r) return;
      close(); r.run(); settled = input.value;
    }
    function add(title, sub, go, cls) {
      var d = make('div', 'ss-item' + (cls ? ' ' + cls : ''), title), at = rows.length;
      d.id = list.id + '-' + at;
      d.setAttribute('role', 'option');
      if (sub) d.appendChild(make('div', 'muted small', sub));
      d.addEventListener('mousedown', function (e) { e.preventDefault(); });   // the box keeps the focus
      d.addEventListener('click', function (e) { e.preventDefault(); take(at); });
      list.appendChild(d);
      rows.push({el: d, run: go});
    }
    function show(q, hits) {
      var go = enterWaits;
      waiting = enterWaits = false;
      if (opts.found && opts.found(q, hits)) { close(); settled = input.value; return; }
      rows = []; list.textContent = '';
      hits.forEach(function (h) { var t = row(h); add(t[0], t[1], function () { opts.pick(h); }); });
      if (hits.length >= MOST) list.appendChild(make('div', 'ss-none', 'Only the first ' + MOST + ' are shown. Type more to narrow it down.'));
      var say = !hits.length && opts.none ? opts.none(q) : '';
      if (say) list.appendChild(make('div', 'ss-none', say));
      if (hits.length && opts.more) opts.more(q, hits).forEach(function (m) { add(m.title, '', m.run, 'cf-more'); });
      if (!list.childNodes.length) { hide(); if (go && opts.noneEnter) opts.noneEnter(); return; }
      var first = hits.length && (!opts.enter || opts.enter(q)) ? 0 : -1;
      if (go && first === 0) { take(0); return; }
      list.style.left = list.style.right = '';
      list.style.display = 'block'; list.scrollTop = 0;
      /* near the right edge it opens to the left */
      if (list.getBoundingClientRect().right > document.documentElement.clientWidth - 8) { list.style.left = 'auto'; list.style.right = '0'; }
      input.setAttribute('aria-expanded', 'true');
      mark(first);
      if (go && !hits.length && opts.noneEnter) opts.noneEnter();
    }
    function ask(now) {
      clearTimeout(timer);
      var q = input.value.trim(), mine = ++run;
      if (input.readOnly || !ready(q)) { close(); return; }
      waiting = true;
      timer = setTimeout(function () {
        fetch((window.OF_BASE || '') + url(q), {credentials: 'same-origin'})
          .then(function (r) { if (!r.ok) throw r; return r.json(); })
          .then(function (hits) { if (mine === run && document.activeElement === input) show(q, hits); },
                function () { if (mine !== run) return; var go = enterWaits; close(); if (go && opts.noneEnter) opts.noneEnter(); });
      }, now ? 0 : 160);
    }
    input.addEventListener('input', function () { settled = null; enterWaits = false; ask(); });
    input.addEventListener('focus', function () { if (input.value !== settled) ask(true); });
    input.addEventListener('blur', close);
    input.addEventListener('keydown', function (e) {
      if (e.isComposing) return;
      if (e.key === 'Escape') { if (isOpen() || waiting) { e.preventDefault(); close(); } return; }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (!isOpen() || !rows.length) return;
        e.preventDefault();
        mark((active + (e.key === 'ArrowDown' ? 1 : active < 0 ? 0 : -1) + rows.length) % rows.length);
        return;
      }
      if (e.key !== 'Enter' || input.readOnly) return;
      if (waiting) {
        /* typed and pressed Enter at once: take the first match of what is typed now, not of the older list */
        if (opts.enter && !opts.enter(input.value.trim())) { close(); return; }
        e.preventDefault(); enterWaits = true;
      } else if (isOpen() && active >= 0) { e.preventDefault(); take(active); }
      else if (isOpen()) close();
    });
    return (input.custFind = {close: close, settle: function () { settled = input.value; }});
  }

  /* a name, or a whole phone number. Other numbers are barcodes and bill numbers: Enter searches for those */
  function person(q) { return /[^\d\s+().-]/.test(q) || q.replace(/\D/g, '').length === 10; }

  function auto(input) {
    if (input.custFind) return;
    var form = input.form, how = input.dataset.custFind;
    var go = function () { if (form.requestSubmit) form.requestSubmit(); else form.submit(); };
    attach(input, {
      enter: person, noneEnter: go,
      pick: how === 'open' ? function (c) { location.href = (window.OF_BASE || '') + '/customers/' + c.id; }
                           : function (c) { input.value = c.phone || c.name; go(); },
      more: function (q) { return [{title: 'Search for “' + q + '”', run: go}]; }
    });
  }
  /* on first use, so a search box copied into the phone menu works as well */
  document.addEventListener('focusin', function (e) { if (e.target.matches && e.target.matches('input[data-cust-find]')) auto(e.target); });
  document.addEventListener('DOMContentLoaded', function () { document.querySelectorAll('input[data-cust-find]').forEach(auto); });

  window.CustFind = {attach: attach, detail: detail};
})();
