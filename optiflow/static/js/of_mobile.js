/* Phones: tables as cards, the quarter-step bar for powers, and saving safely on weak Wi-Fi.
   Saving once (the _once mark) is for every screen size; the rest only runs on phones. */
(function () {
  'use strict';
  var BASE = window.OF_BASE || '';
  var phone = window.matchMedia('(max-width: 760px)');

  /* ------------------------------------------------ one save, once
     Each page gets a mark, kept with its place in the history, and a save carries
     the mark plus a fingerprint of what was typed. If the answer to a save is lost and
     the same thing is sent again, the server gives the first answer instead of saving twice. */
  function pageMark() {
    var st = history.state || {};
    if (!st.ofPage) {
      st = Object.assign({}, st, {ofPage: Date.now().toString(36) + Math.random().toString(36).slice(2, 12)});
      try { history.replaceState(st, ''); } catch (e) { /* not allowed in this view */ }
    }
    return st.ofPage;
  }
  var MARK = pageMark();
  function fingerprint(text) {
    var a = 5381, b = 52711, i = text.length;
    while (i--) { var c = text.charCodeAt(i); a = (a * 33) ^ c; b = (b * 33) ^ c; }
    return (a >>> 0).toString(36) + (b >>> 0).toString(36);
  }
  function isSave(form) {
    return form instanceof HTMLFormElement && (form.getAttribute('method') || 'get').toLowerCase() === 'post'
      && !form.hasAttribute('data-prehash');
  }
  window.addEventListener('submit', function (e) {
    var form = e.target, by = e.submitter;
    if (e.defaultPrevented || !isSave(form)) return;
    var via = by && by.hasAttribute('formaction') ? by : null;
    var raw = via ? via.getAttribute('formaction') : (form.getAttribute('action') || location.pathname + location.search);
    var url;
    try { url = new URL(raw, location.href); } catch (x) { return; }
    if (url.origin !== location.origin) return;
    var typed = [];
    new FormData(form).forEach(function (v, k) { typed.push(k + '=' + (v instanceof File ? v.name + v.size : v)); });
    if (by && by.name) typed.push(by.name + '=' + by.value);
    url.searchParams.delete('_once');
    url.searchParams.set('_once', MARK + '-' + fingerprint(url.pathname + '|' + typed.join('&')));
    var to = url.pathname + url.search;
    if (via) via.setAttribute('formaction', to); else form.setAttribute('action', to);
    if (form.target !== '_blank') busy(by || form.querySelector('button:not([type=button]), input[type=submit]'));
  });
  function busy(btn) {
    if (!btn || !phone.matches) return;
    btn.classList.add('is-saving'); btn.setAttribute('aria-busy', 'true');
    setTimeout(function () { btn.classList.remove('is-saving'); btn.removeAttribute('aria-busy'); }, 15000);
  }

  /* ------------------------------------------------ can the shop computer be reached? */
  var bar = null, down = false, timer = null;
  function reach() {
    var stop = new AbortController(), t = setTimeout(function () { stop.abort(); }, 4000);
    return fetch(BASE + '/healthz', {cache: 'no-store', signal: stop.signal})
      .then(function (r) { return r.ok; }, function () { return false; })
      .then(function (ok) { clearTimeout(t); return ok; });
  }
  function show(ok, text) {
    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'net-bar no-print'; bar.setAttribute('role', 'status'); bar.hidden = true;
      document.body.appendChild(bar);
    }
    bar.textContent = text; bar.classList.toggle('ok', ok); bar.hidden = false;
    if (ok) setTimeout(function () { if (!down) bar.hidden = true; }, 2500);
  }
  function setDown(is) {
    if (is === down) return;
    down = is;
    show(!is, is ? 'No connection to the shop computer. Keep this page open: what you typed is still here.' : 'Connected again. You can save now.');
  }
  function watch() {
    clearTimeout(timer);
    if (!phone.matches || document.hidden) return;
    reach().then(function (ok) { setDown(!ok); timer = setTimeout(watch, down ? 3000 : 20000); });
  }
  if (document.getElementById('sidebar-nav')) {
    timer = setTimeout(watch, 8000);
    document.addEventListener('visibilitychange', watch);
    window.addEventListener('offline', watch);
    window.addEventListener('online', watch);
  }
  /* before a save leaves the page, make sure someone is there to take it: otherwise the
     browser swaps the form for its own error page */
  window.addEventListener('submit', function (e) {
    var form = e.target, by = e.submitter;
    if (!phone.matches || !isSave(form) || form.target === '_blank' || (by && by.formTarget === '_blank')) return;
    if (form.ofReached) { form.ofReached = false; return; }
    e.preventDefault(); e.stopImmediatePropagation();
    if (form.ofAsking) return;
    form.ofAsking = true;
    reach().then(function (ok) {
      form.ofAsking = false;
      if (!ok) { down = false; setDown(true); watch(); return; }
      setDown(false);
      form.ofReached = true;
      if (by && by.form === form && !by.disabled) form.requestSubmit(by); else form.requestSubmit();
      form.ofReached = false;
    });
  }, true);

  /* ------------------------------------------------ what was typed survives a closed page
     Forms marked data-draft="name". Kept on this phone for 12 hours, for this user only,
     and dropped once saved or signed out. */
  var WHO = document.body.dataset.who || '', PRE = 'of.draft.';
  function drafts(fn) { try { Object.keys(localStorage).filter(function (k) { return k.indexOf(PRE) === 0; }).forEach(fn); } catch (e) { /* storage off */ } }
  window.addEventListener('submit', function (e) {
    if (/\/logout$/.test(e.target.action || '')) drafts(function (k) { localStorage.removeItem(k); });
  });
  drafts(function (k) {
    var d = null; try { d = JSON.parse(localStorage.getItem(k)); } catch (e) { /* unreadable */ }
    if (!d || (WHO && d.who !== WHO) || Date.now() - d.at > 12 * 3600e3) localStorage.removeItem(k);
  });
  var form = WHO && phone.matches ? document.querySelector('form[data-draft]') : null;
  if (form) {
    var key = PRE + form.dataset.draft, t2, touched = false;
    var read = function () {
      var out = {};
      form.querySelectorAll('input, select, textarea').forEach(function (el, i) {
        if (el.type === 'file' || el.type === 'password') return;
        out[el.name || el.id || i] = out[el.name || el.id || i] || [];
        out[el.name || el.id || i].push(/checkbox|radio/.test(el.type) ? el.checked : el.value);
      });
      return out;
    };
    var blank = JSON.stringify(read());
    var keep = function () {
      var now = read();
      try {
        if (JSON.stringify(now) === blank) localStorage.removeItem(key);
        else localStorage.setItem(key, JSON.stringify({who: WHO, at: Date.now(), v: now}));
      } catch (e) { /* storage full or off */ }
    };
    var later = function (e) { if (!e.isTrusted && !touched) return; touched = true; clearTimeout(t2); t2 = setTimeout(keep, 400); };
    form.addEventListener('input', later); form.addEventListener('change', later);
    form.addEventListener('click', later);
    window.addEventListener('pagehide', function () { if (touched && !form.ofSent) keep(); });
    window.addEventListener('submit', function (e) {
      if (e.target !== form || e.defaultPrevented) return;
      form.ofSent = true; clearTimeout(t2);
      /* kept until the next page says it was saved: a lost answer must not lose the work */
      try { sessionStorage.setItem('of.sent', key); } catch (x) { /* storage off */ }
    });
    var saved = null; try { saved = JSON.parse(localStorage.getItem(key)); } catch (e) { /* none */ }
    if (saved) offer(saved);
  }
  function offer(d) {
    var box = document.createElement('div');
    box.className = 'alert info draft-offer';
    var when = new Date(d.at).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    box.innerHTML = '<span></span><span class="actions"><button type="button" class="btn sm">Put it back</button><button type="button" class="btn sm secondary">Start fresh</button></span>';
    box.firstChild.textContent = 'You started this form at ' + when + ' and did not save it.';
    var b = box.querySelectorAll('button');
    b[0].addEventListener('click', function () {
      box.remove();
      var seen = {};
      form.querySelectorAll('input, select, textarea').forEach(function (el, i) {
        var k = el.name || el.id || i; if (!d.v[k]) return;
        var v = d.v[k][seen[k] = (seen[k] || 0)]; seen[k]++;
        if (v === undefined) return;
        if (/checkbox|radio/.test(el.type)) el.checked = v; else if (el.type !== 'file') el.value = v;
      });
      form.dispatchEvent(new CustomEvent('draft:back', {detail: d.v}));
      touched = true;
    });
    b[1].addEventListener('click', function () { localStorage.removeItem(PRE + form.dataset.draft); box.remove(); });
    form.parentNode.insertBefore(box, form);
  }
  /* arrived somewhere after a save: the draft has done its job */
  try {
    var sent = sessionStorage.getItem('of.sent');
    var nav = performance.getEntriesByType('navigation')[0];
    var refused = nav && nav.responseStatus >= 400;
    if (sent && WHO && !refused && !(form && PRE + form.dataset.draft === sent && document.querySelector('.alert.error, .alert.bad:not([hidden])'))) {
      localStorage.removeItem(sent);
      document.querySelectorAll('.draft-offer').forEach(function (x) { x.remove(); });
    }
    sessionStorage.removeItem('of.sent');
  } catch (e) { /* storage off */ }

  if (!document.querySelector('main.content')) return;
  /* browsers only lend the camera to a secure address, so the button would do nothing */
  if (!window.isSecureContext || !navigator.mediaDevices) document.body.classList.add('no-cam');

  /* ------------------------------------------------ tables as cards */
  var TITLE = /^(patient|customer|name|account|product|item|description|particulars)/i;
  var TABLES = 'main.content table.tbl, main.content table.grid';
  function toCards(table) {
    if (table.matches('.visit-power, .no-cards, .so-table, .cart-tbl, .m-matrix')) return;
    var heads = table.tHead && table.tHead.rows.length === 1 ? Array.from(table.tHead.rows[0].cells) : null;
    if (!heads || !table.tBodies.length) { if (table.rows.length) table.style.display = 'table'; return; }
    if (!table.classList.contains('m-cards')) {
      var box = table.parentElement;
      while (box && box.clientWidth === 0) box = box.parentElement;
      if (!table.offsetParent) return;       /* folded away: done when it opens */
      /* right eye, left eye: easier to compare side by side */
      if (!heads[0].textContent.trim() && table.tBodies[0].rows.length <= 4 && heads.length <= 8) { table.classList.add('m-matrix'); return; }
      /* measured as a plain table: style.css makes it a scrolling block on phones */
      table.style.display = 'table';
      if (table.offsetWidth <= box.clientWidth + 1 && heads.length <= 4) return;
      table.style.display = '';
    }
    var names = [];
    heads.forEach(function (h) { for (var n = 0; n < h.colSpan; n++) names.push((h.dataset.m || h.textContent).trim().replace(/\s+/g, ' ')); });
    var title = names.findIndex(function (n) { return TITLE.test(n); });
    if (title < 0) title = names.findIndex(Boolean);
    Array.from(table.rows).forEach(function (tr) {
      if (tr.parentElement.tagName === 'THEAD' || tr.dataset.m) return;
      tr.dataset.m = '1';
      var at = 0;
      Array.from(tr.cells).forEach(function (td) {
        var name = names[at] || '', i = at; at += td.colSpan;
        if (td.colSpan > 1) return;
        td.dataset.label = name;
        var wrap = document.createElement('div'); wrap.className = 'm-val';
        while (td.firstChild) wrap.appendChild(td.firstChild);
        td.appendChild(wrap);
        var text = wrap.textContent.trim();
        if (wrap.querySelector('.btn, button, form')) td.classList.add('m-act');
        else if (wrap.querySelector('input:not([type=hidden]), select, textarea')) td.classList.add('m-field');
        else if (!text || text === '—') td.classList.add('m-empty');
        else if (i === title) td.classList.add('m-title');
        else if (text.length > 26) td.classList.add('m-long');
      });
    });
    table.classList.add('m-cards');
  }
  function cards(root) { if (phone.matches) root.querySelectorAll(TABLES).forEach(toCards); }
  cards(document);
  phone.addEventListener('change', function () { if (phone.matches) cards(document); else if (document.querySelector('table.m-cards')) location.reload(); });
  document.addEventListener('toggle', function (e) { if (phone.matches && e.target.open) e.target.querySelectorAll('table.tbl, table.grid').forEach(toCards); }, true);

  /* ------------------------------------------------ waiting lists keep themselves up to date:
     what one person saves shows on everyone else's screen without a refresh */
  var live = Array.from(document.querySelectorAll('[data-live][id]')), last = {};
  function refresh() {
    if (document.hidden || down || document.querySelector('.of-modal-wrap')) return;
    fetch(location.href, {credentials: 'same-origin', cache: 'no-store'}).then(function (r) { return r.ok && !r.redirected ? r.text() : ''; }).then(function (html) {
      if (!html) return;
      var page = new DOMParser().parseFromString(html, 'text/html'), changed = false;
      live.forEach(function (el) {
        var now = page.getElementById(el.id); if (!now) return;
        var raw = now.innerHTML.replace(/\?v=\w+/g, '');
        if (last[el.id] === raw || el.contains(document.activeElement) && document.activeElement.matches('input, select, textarea')) return;
        last[el.id] = raw; el.innerHTML = now.innerHTML; changed = true;
      });
      if (changed) { cards(document); document.dispatchEvent(new Event('live')); }
    }).catch(function () { /* no connection: the next try will do it */ });
  }
  if (live.length) { setInterval(refresh, 15000); document.addEventListener('visibilitychange', refresh); }

  /* where it stands now, not the first step */
  if (phone.matches) document.querySelectorAll('.lab-steps').forEach(function (ol) {
    var now = ol.querySelector('.now'); if (now) ol.scrollLeft = now.offsetLeft - ol.offsetLeft - 40;
  });

  /* ------------------------------------------------ filters: the search stays, the rest folds away */
  document.querySelectorAll('form.m-filter').forEach(function (f) {
    var row = f.querySelector('.form-row') || f, btn = f.querySelector('.m-filter-btn');
    var rest = Array.from(f.querySelectorAll('.m-more'));
    if (!btn || !rest.length) return;
    var used = rest.filter(function (x) { return Array.from(x.querySelectorAll('input, select')).some(function (i) { return i.type !== 'hidden' && i.value; }); }).length;
    if (used) btn.textContent = 'Filters (' + used + ')';
    btn.addEventListener('click', function () { btn.setAttribute('aria-expanded', f.classList.toggle('open')); });
  });

  /* ------------------------------------------------ number boxes get the right keyboard */
  function keyboard(root) {
    root.querySelectorAll('input[type=number]:not([inputmode])').forEach(function (i) {
      var s = i.getAttribute('step');
      i.setAttribute('inputmode', s && s !== 'any' && +s === Math.round(+s) ? 'numeric' : 'decimal');
    });
  }
  keyboard(document);
  new MutationObserver(function (list) {
    list.forEach(function (m) { m.addedNodes.forEach(function (n) { if (n.nodeType !== 1) return;
      keyboard(n);
      var t = phone.matches && n.tagName === 'TR' && n.closest(TABLES); if (t) toCards(t); }); });
  }).observe(document.querySelector('main.content'), {childList: true, subtree: true});

  /* ------------------------------------------------ powers: plus/minus and quarter steps under the box.
     Phone number keyboards often have no minus key. */
  var pow = null, powFor = null;
  function isPower(el) { return el && el.tagName === 'INPUT' && el.type === 'number' && el.getAttribute('step') === '0.25' && !el.readOnly && !el.disabled; }
  function signed(el) { return !(el.min !== '' && +el.min >= 0) && !/add/i.test(el.name + (el.dataset.f || '') + el.id); }
  function place() {
    if (!powFor) return;
    var r = powFor.getBoundingClientRect(), w = Math.min(window.innerWidth - 24, 340);
    pow.style.width = w + 'px';
    pow.style.left = Math.max(12, Math.min(r.left + r.width / 2 - w / 2, window.innerWidth - w - 12)) + window.scrollX + 'px';
    pow.style.top = r.bottom + window.scrollY + 6 + 'px';
  }
  function setPow(v) {
    var el = powFor, lo = el.min === '' ? -Infinity : +el.min, hi = el.max === '' ? Infinity : +el.max;
    el.value = Math.max(lo, Math.min(hi, v)).toFixed(2);
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
  }
  function makePow() {
    pow = document.createElement('div');
    pow.className = 'pow-bar no-print'; pow.setAttribute('role', 'group'); pow.setAttribute('aria-label', 'Change the power');
    [['sign', '+ / −'], ['less', '−0.25'], ['more', '+0.25'], ['next', 'Next']].forEach(function (b) {
      var x = document.createElement('button');
      x.type = 'button'; x.tabIndex = -1; x.dataset.do = b[0]; x.textContent = b[1];
      pow.appendChild(x);
    });
    pow.addEventListener('mousedown', function (e) { e.preventDefault(); });   /* the box keeps the keyboard */
    pow.addEventListener('click', function (e) {
      var what = e.target.dataset.do, v = parseFloat(powFor && powFor.value);
      if (!what || !powFor) return;
      if (what === 'sign') { if (v) setPow(-v); }
      else if (what === 'next') {
        var all = Array.from((powFor.form || document).querySelectorAll('input:not([type=hidden]), select, textarea, button:not([type=button])'))
          .filter(function (x) { return x.offsetParent && !x.disabled && !x.readOnly && x.tabIndex >= 0; });
        var n = all[all.indexOf(powFor) + 1]; if (n) n.focus(); else powFor.blur();
      } else setPow((v || 0) + (what === 'more' ? .25 : -.25));
    });
    document.body.appendChild(pow);
  }
  document.addEventListener('focusin', function (e) {
    if (!phone.matches) return;
    var el = e.target, text = /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) && !/checkbox|radio|button|submit|file|date/.test(el.type);
    document.body.classList.toggle('typing', text && el.tagName !== 'SELECT');
    if (!isPower(el)) return;
    if (!pow) makePow();
    powFor = el; pow.hidden = false; pow.style.display = '';
    pow.querySelector('[data-do=sign]').disabled = !signed(el);
    place();
    setTimeout(place, 320);   /* after the keyboard has opened */
  });
  document.addEventListener('focusout', function () {
    setTimeout(function () {
      var a = document.activeElement;
      if (!isPower(a) && pow) { pow.style.display = 'none'; powFor = null; }
      if (!a || !/^(INPUT|TEXTAREA)$/.test(a.tagName)) document.body.classList.remove('typing');
    }, 60);
  });
  window.addEventListener('resize', place);
})();
