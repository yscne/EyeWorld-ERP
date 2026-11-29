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
  (function () {
    const wrap = document.querySelector('.nav-more');
    if (!wrap) return;
    const btn = wrap.querySelector('.nav-more-btn');
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      const open = wrap.classList.toggle('open');
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    document.addEventListener('click', function (e) {
      if (!wrap.contains(e.target)) {
        wrap.classList.remove('open');
        btn.setAttribute('aria-expanded', 'false');
      }
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && wrap.classList.contains('open')) {
        wrap.classList.remove('open');
        btn.setAttribute('aria-expanded', 'false');
        btn.focus();
      }
    });
    wrap.querySelector('.nav-more-menu').addEventListener('click', function (e) {
      if (e.target.closest('a')) {            /* navigate → dismiss */
        wrap.classList.remove('open');
        btn.setAttribute('aria-expanded', 'false');
      }
    });
  })();
})();
