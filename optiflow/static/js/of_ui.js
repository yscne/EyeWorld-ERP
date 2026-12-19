/* OptiFlow shared UI behaviours:
   1. HTML confirmation dialogs (no native confirm()) for forms marked data-confirm
   2. Screen description injected under each page title (body[data-help])
   3. Inline narration validator shared by entry forms            */
(function () {
  'use strict';

  /* ------------------------------------------------ confirmation dialog */
  function confirmDialog(message, opts) {
    opts = opts || {};
    return new Promise(function (resolve) {
      const wrap = document.createElement('div');
      wrap.className = 'of-modal-wrap';
      wrap.innerHTML =
        '<div class="of-modal" role="dialog" aria-modal="true" aria-labelledby="ofCfTitle">' +
        '<div class="card of-modal-card">' +
        '<h3 id="ofCfTitle">' + (opts.title || 'Please confirm') + '</h3>' +
        '<p class="of-modal-msg"></p>' +
        '<div class="actions mt"><button class="btn primary of-yes">Confirm</button>' +
        '<button class="btn secondary of-no">Cancel</button></div>' +
        '</div></div>';
      wrap.querySelector('.of-modal-msg').textContent = message;
      document.body.appendChild(wrap);
      const done = function (yes) {
        document.body.removeChild(wrap);
        document.removeEventListener('keydown', onKey);
        resolve(yes);
      };
      wrap.querySelector('.of-yes').addEventListener('click', function () { done(true); });
      wrap.querySelector('.of-no').addEventListener('click', function () { done(false); });
      wrap.querySelector('.of-modal').addEventListener('click', function (e) {
        if (e.target === wrap.querySelector('.of-modal')) done(false);
      });
      function onKey(e) {
        if (e.key === 'Escape') done(false);
        if (e.key === 'Enter') { e.preventDefault(); done(true); }
      }
      document.addEventListener('keydown', onKey);
      wrap.querySelector('.of-yes').focus();
    });
  }

  /* Single capture-phase submit handler:
     1. validate every [data-narration] field (inline error, no submit)
     2. if form has data-confirm, show the HTML dialog first
     3. only then let the form through (re-entrant via data-confirmed)   */
  document.addEventListener('submit', function (e) {
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    if (form.dataset.confirmed === '1') { delete form.dataset.confirmed; return; }
    if (form.dataset.busy === '1') { e.preventDefault(); return; }

    for (const f of form.querySelectorAll('[data-narration]')) {
      const err = window.OF.validateNarration(f.value);
      const box = form.querySelector('.of-err[data-for="' + f.name + '"]');
      if (err) {
        e.preventDefault(); e.stopPropagation();
        if (box) { box.textContent = err; box.style.display = 'block'; }
        else { confirmDialog(err, { title: 'Narration needed' }); }
        f.focus();
        return;
      } else if (box) { box.style.display = 'none'; }
    }

    if (form.dataset.confirm) {
      e.preventDefault(); e.stopPropagation();
      form.dataset.busy = '1';
      confirmDialog(form.dataset.confirm, { title: form.dataset.confirmTitle || 'Please confirm' })
        .then(function (ok) {
          delete form.dataset.busy;
          if (!ok) return;
          form.dataset.confirmed = '1';
          if (typeof form.requestSubmit === 'function') form.requestSubmit();
          else form.submit();
        });
      return;
    }
  }, true);

  window.OF = window.OF || {};
  window.OF.confirm = confirmDialog;

  /* --------------------------------------------- narration validation */
  /* Business rule: a genuine narration — at least two words, every word at
     least two letters, no junk placeholders like "test" / "asdf".        */
  const JUNK = new Set(['test', 'tests', 'testing', 'tested', 'asdf', 'asdfg',
    'qwer', 'qwert', 'xyz', 'abc', 'abcd', 'demo', 'dummy', 'sample', 'na',
    'n/a', 'none', 'nil', 'tmp', 'temp', 'junk', 'blah', 'foo', 'bar', 'zzz',
    'aaa', 'bbb', 'xxx', 'hello']);

  window.OF.validateNarration = function (raw) {
    const text = (raw || '').trim().replace(/\s+/g, ' ');
    if (!text) return 'Please enter a narration describing the reason.';
    const words = text.split(' ');
    if (words.length < 2) return 'Narration must be at least two words (e.g. "damaged during display").';
    for (const w of words) {
      const letters = w.replace(/[^A-Za-z]/g, '');
      if (letters.length < 2) return 'Each word needs at least two letters — please describe the reason properly.';
      if (JUNK.has(w.toLowerCase().replace(/[^a-z]/g, ''))) {
        return '"' + w + '" is not a valid description — please write what actually happened.';
      }
    }
    return '';
  };

  /* ------------------------------------------- page description (help) */
  function injectPageDesc() {
    const help = document.body.dataset.help;
    if (!help) return;
    const h1 = document.querySelector('h1.page-title');
    if (!h1) return;
    if (h1.parentElement.querySelector('.page-desc')) return;
    const p = document.createElement('p');
    p.className = 'muted page-desc';
    p.textContent = help;
    h1.insertAdjacentElement('afterend', p);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', injectPageDesc);
  } else { injectPageDesc(); }

  /* -------------------------------------- page name on the browser tab */
  /* Every page starts with the company name as its title, so open tabs all
     look alike: put the page heading in front. Only its own words count:
     badges, filters and the shop picker also sit inside the heading.     */
  function nameTab() {
    const h1 = document.querySelector('h1.page-title') || document.querySelector('main h1, h1');
    if (!h1) return;
    const name = Array.from(h1.childNodes).filter(function (n) {
      return n.nodeType === Node.TEXT_NODE || /^(B|STRONG|EM|I)$/.test(n.nodeName);
    }).map(function (n) { return n.textContent; }).join('').trim().replace(/\s+/g, ' ');
    const company = document.title.trim();
    if (name && name !== company) document.title = name + (company ? ' \u00b7 ' + company : '');
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', nameTab);
  } else { nameTab(); }

  /* ------------------------------------- responsive sidebar drawer ---- */
  /* ≤900px the sidebar becomes an off-canvas drawer: hamburger toggles it,
     backdrop/Escape/link-tap closes it. CSS owns the layout; this only
     toggles classes and aria state. */
  (function () {
    const toggle = document.getElementById('nav-toggle');
    const sidebar = document.getElementById('sidebar-nav');
    const backdrop = document.getElementById('nav-backdrop');
    if (!toggle || !sidebar || !backdrop) return;

    function setOpen(open) {
      sidebar.classList.toggle('open', open);
      backdrop.classList.toggle('show', open);
      backdrop.hidden = false;               /* CSS .show controls visibility */
      document.body.classList.toggle('nav-open', open);
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    }

    toggle.addEventListener('click', function () {
      setOpen(!sidebar.classList.contains('open'));
    });
    backdrop.addEventListener('click', function () { setOpen(false); });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && sidebar.classList.contains('open')) setOpen(false);
    });
    sidebar.addEventListener('click', function (e) {
      if (e.target.closest('a')) setOpen(false);   /* navigate → close */
    });
    /* leaving the drawer viewport (resize to desktop) resets state */
    window.matchMedia('(min-width: 901px)').addEventListener('change', function (e) {
      if (e.matches) setOpen(false);
    });

    /* phones hide the topbar search; clone it to the top of the drawer */
    const topsearch = document.querySelector('.topsearch');
    if (topsearch && !sidebar.querySelector('.topsearch')) {
      const clone = topsearch.cloneNode(true);
      clone.classList.add('drawer-search');
      sidebar.insertBefore(clone, sidebar.firstChild);
    }
  })();

  /* ---------------------------------------- "More" overflow dropdown -- */
  /* Click/tap toggle + close on outside tap or Escape (touch-friendly). */
  document.querySelectorAll('.nav-more').forEach(function (wrap) {
    const btn = wrap.querySelector('.nav-more-btn');
    const menu = wrap.querySelector('.nav-more-menu');
    if (!btn || !menu) return;
    function close() {
      wrap.classList.remove('open');
      btn.setAttribute('aria-expanded', 'false');
    }
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      const open = wrap.classList.toggle('open');
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    document.addEventListener('click', function (e) {
      if (!wrap.contains(e.target)) close();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && wrap.classList.contains('open')) { close(); btn.focus(); }
    });
    menu.addEventListener('click', function (e) {
      if (e.target.closest('a')) close();     /* navigate → dismiss */
    });
  });

  /* ------------------------------- Enter advances to next form field --- */
  /* Prevents accidental premature form saves when pressing Enter inside
     data-entry POST forms: moves focus to the next visible field (and
     finally to the submit button), leaving textareas, buttons, GET
     search/filter forms, auth forms (data-prehash), and widgets that
     already handled Enter (defaultPrevented) intact.                   */
  (function () {
    function isVisible(el) {
      if (!el || el.disabled) return false;
      if (el.tagName === 'INPUT' && el.type === 'hidden') return false;
      if (el.getAttribute('aria-hidden') === 'true') return false;
      if (el.offsetParent === null && el.getClientRects().length === 0) return false;
      return true;
    }

    function isEnterTarget(el) {
      if (!el) return false;
      const tag = el.tagName;
      if (tag === 'SELECT') return !el.multiple;
      if (tag !== 'INPUT') return false;
      const type = (el.type || 'text').toLowerCase();
      return !['submit', 'button', 'reset', 'image', 'file', 'hidden'].includes(type);
    }

    function focusables(form, cur) {
      return Array.from(form.querySelectorAll('input, select, textarea, button')).filter(function (el) {
        if (!isVisible(el) || el.tabIndex < 0) return false;
        if (el.readOnly && el !== cur) return false;
        if (el.tagName === 'BUTTON') return (el.type || 'submit').toLowerCase() === 'submit';
        if (el.tagName === 'INPUT') {
          const t = (el.type || 'text').toLowerCase();
          if (t === 'button' || t === 'reset') return false;
        }
        return true;
      });
    }

    document.addEventListener('keydown', function (e) {
      if (e.defaultPrevented) return;
      if (e.key !== 'Enter' || e.shiftKey || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.isComposing || e.keyCode === 229) return;

      const target = e.target;
      if (!isEnterTarget(target)) return;

      const form = target.form || (target.closest && target.closest('form'));
      if (!form) {
        if (target.id === 'walkinName') {
          const phone = document.getElementById('walkinPhone');
          if (phone && isVisible(phone)) {
            e.preventDefault();
            phone.focus();
          }
        }
        return;
      }
      if ((form.getAttribute('method') || 'get').toLowerCase() !== 'post') return;
      if (form.hasAttribute('data-prehash') || form.hasAttribute('data-enter-submit')) return;
      if (target.hasAttribute('data-enter-submit')) return;

      const list = focusables(form, target);
      const idx = list.indexOf(target);
      if (idx < 0) return;

      const next = list[idx + 1];
      e.preventDefault();
      if (next) {
        next.focus();
        if (next.tagName === 'INPUT' && typeof next.select === 'function') {
          const t = (next.type || 'text').toLowerCase();
          if (['text', 'number', 'tel', 'email', 'url', 'search'].includes(t)) {
            try { next.select(); } catch (_) {}
          }
        }
      }
    });
  })();
})();
