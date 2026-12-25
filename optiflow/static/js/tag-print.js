/* Frame tags on the label printer, through the Silvan Eye World app for Windows.

   Browsers print a fixed-size PDF and keep calibration locally for this shop and stock.
   The app (windows/app/LabelPrinter.cs) asks the printer for a page of exactly one sticker,
   checks that it got one, and puts the server's dots on it. Nothing is chosen in a print window.

   The box is templates/_tag_printer.html. A page gives it a job to print:
     TagPrinter.print({count: 12, get: dpi => fetch(...), browser: () => ...})
   get answers with the tags as dots, browser opens them for printing in a web browser. */
(function () {
  'use strict';
  const box = document.getElementById('tagPrinter');
  if (!box) return;
  const el = name => box.querySelector('[data-tp="' + name + '"]');
  const PAPER = +box.dataset.paper, HEIGHT = +box.dataset.height, SHOP = box.dataset.shop;
  const SIZE = PAPER + ' × ' + HEIGHT + ' mm';
  const STEP = 0.5, FAR = {right: 25, down: 2};     // mm: one press of an arrow, and how far the print may be moved
  const ASK_FROM = 30;                              // more tags than this are confirmed first
  const view = window.chrome && window.chrome.webview;
  const app = window.SilvanApp && window.SilvanApp.tags && view ? view : null;
  const where = app ? 'app' : '__silvanButtonAddress' in window ? 'old' : 'web';
  let now = null, busy = false;                     // the chosen printer, as the app described it

  /* ------------------------------------------------ talking to the app */
  const waiting = new Map();
  if (app) app.addEventListener('message', function (e) {
    const answer = e.data || {}, done = waiting.get(answer.id);
    if (!done) return;
    waiting.delete(answer.id);
    answer.error ? done.no(new Error(answer.error)) : done.yes(answer);
  });
  function ask(op, more) {
    return new Promise(function (yes, no) {
      const id = Math.random().toString(36).slice(2) + Date.now();
      waiting.set(id, {yes: yes, no: no});
      app.postMessage(Object.assign({id: id, op: op, printer: now && now.name, paper: PAPER, height: HEIGHT}, more));
    });
  }

  /* ------------------------------------------------ what the box shows */
  /* The button that prints is at the top of the page and this box may be further down: whoever sees
     no answer prints again. So a message whose place is out of the window floats over the page. */
  let away = false;
  new IntersectionObserver(function (seen) {
    away = !seen[seen.length - 1].isIntersecting;
    el('message').classList.toggle('away', away);
  }, {rootMargin: '0px 0px -50px 0px'}).observe(el('spot'));
  function say(kind, text, stop) {
    const m = el('message');
    m.className = 'alert ' + kind + (away ? ' away' : '');
    m.textContent = text;
    m.hidden = !text;
    if (stop) {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'btn sm secondary tp-stop'; b.textContent = 'Stop printing';
      b.onclick = function () {
        ask('stop').then(function () { say('info', 'Stopped. Tags already in the printer still come out.'); }, trouble);
      };
      m.append(b);
    }
    const x = document.createElement('button');
    x.type = 'button'; x.className = 'tp-close'; x.textContent = '×'; x.setAttribute('aria-label', 'Close');
    x.onclick = function () { m.hidden = true; };
    m.append(x);
  }
  function trouble(e) { say('error', e.message || 'The label printer did not answer.'); }

  function show(chosen) {
    now = chosen || null;
    const state = el('state');
    state.className = 'tp-state ' + (!now ? 'warn' : !now.ok ? 'bad' : now.problem ? 'warn' : 'ok');
    state.textContent = !now ? 'Choose the printer that holds the sticker roll.'
      : !now.ok ? now.why
      : now.problem || 'Ready for ' + SIZE + ' stickers (' + now.dpi + ' dpi).';
    el('use').hidden = !now;
    if (!now) return;
    el('use').classList.toggle('off', !now.ok);         // not the label printer: nothing to test or move
    if (el('printer').value !== now.name) el('printer').value = now.name;
    showMoved();
    box.dispatchEvent(new CustomEvent('printer'));      // the preview redraws in this printer's dots
  }
  function showMoved() {
    const part = (n, more, less) => n ? Math.abs(n) + ' mm ' + (n > 0 ? more : less) : '';
    const parts = [part(now.right, 'right', 'left'), part(now.down, 'down', 'up')].filter(Boolean);
    el('moved').textContent = parts.length ? 'Moved ' + parts.join(', ') : 'Not moved';
    el('reset').hidden = !parts.length;
  }

  function choose(name) {
    if (unsaved) save().catch(trouble);                 // a move made just now belongs to the printer before
    say('', '');
    el('state').textContent = 'Asking the printer…';
    ask('choose', {printer: name}).then(function (a) { show(a.chosen); }, trouble);
  }
  function start() {
    el('state').textContent = 'Looking for the label printer…';
    ask('printers').then(function (a) {
      const list = el('printer');
      list.textContent = '';
      list.add(new Option(a.printers.length ? 'Choose the label printer' : 'No printers in Windows yet', '', true, true));
      list.options[0].disabled = true;
      a.printers.forEach(function (name) { list.add(new Option(name, name)); });
      show(a.chosen);
    }, trouble);
    el('printer').addEventListener('change', function (e) { choose(e.target.value); });
    el('again').addEventListener('click', function () { choose(now.name); });
    el('setup').addEventListener('click', function () { ask('setup').catch(trouble); });
    el('test').addEventListener('click', function () {
      print({count: 1, what: 'the test sticker', get: dpi => fetch('/inventory/labels/trial?shop=' + SHOP + '&dpi=' + dpi)});
    });
    el('reset').addEventListener('click', function () { move(0, 0); });
    box.querySelectorAll('[data-move]').forEach(function (b) {
      const by = b.dataset.move.split(',').map(Number);
      const step = function () { move(now.right + by[0] * STEP, now.down + by[1] * STEP); };
      let held = 0, again = 0;                          // holding an arrow down keeps moving
      const stop = function () { clearTimeout(held); clearInterval(again); };
      b.addEventListener('click', step);
      b.addEventListener('pointerdown', function () {
        stop();
        held = setTimeout(function () { again = setInterval(step, 90); }, 450);
      });
      ['pointerup', 'pointerleave', 'pointercancel', 'blur'].forEach(function (e) { b.addEventListener(e, stop); });
    });
  }

  /* ------------------------------------------------ moving the print */
  let unsaved = 0;
  function move(right, down) {                          // shown at once, saved when the pressing stops
    const within = (n, far) => Math.max(-far, Math.min(far, n));
    now.right = within(right, FAR.right);
    now.down = within(down, FAR.down);
    showMoved();
    clearTimeout(unsaved);
    unsaved = setTimeout(function () {
      save().then(function () { say('info', 'Saved for this printer. Print a test sticker to check it.'); }, trouble);
    }, 400);
  }
  function save() {
    clearTimeout(unsaved);
    unsaved = 0;
    return ask('move', {right: now.right, down: now.down});
  }

  /* ------------------------------------------------ printing */
  async function print(job) {
    if (busy) return;
    if (!app) { job.browser(); return; }
    if (!now) { say('error', 'Choose the label printer first.'); el('printer').focus(); return; }
    if (!now.ok) {                                      // the reason is under its name already
      say('error', 'Nothing was printed. Choose the label printer, or set this one up for the stickers first.');
      el('printer').focus();
      return;
    }
    const what = job.what || job.count.toLocaleString('en-IN') + (job.count === 1 ? ' tag' : ' tags');
    if (job.count > ASK_FROM && !await OF.confirm('Print ' + what + ' on ' + now.name + '?', {title: 'Print tags'})) return;
    busy = true;
    say('info', 'Sending ' + what + ' to the printer…');
    try {
      if (unsaved) await save();
      const r = await job.get(now.dpi);
      const drawn = await r.json().catch(function () { return {}; });       // a page instead: signed out meanwhile
      if (!r.ok || !drawn.tags) throw new Error(drawn.detail || (r.redirected ? 'You have been signed out. Reload the page and sign in again.'
        : 'The tags could not be drawn. Reload the page and try again.'));
      const a = await ask('print', {job: drawn});
      a.problem ? say('info', 'Sent ' + what + ', but nothing comes out yet. ' + a.problem, true)
                : say('ok', 'Sent ' + what + ' to ' + a.printer + '.', job.count > 3);
    } catch (e) {
      trouble(e instanceof TypeError ? new Error('The program did not answer. Try again in a moment.') : e);
    } finally { busy = false; }
  }

  // Quarter-millimetre steps, separate from the Windows driver's printer settings.
  const offset = {tx: 0, ty: 0};
  if (!app) {
    const key = 'tag-position:' + SHOP + ':' + SIZE;
    const limit = n => Number.isInteger(n) ? Math.min(3, Math.max(-3, n)) : 0;
    const trial = new URL(el('trial').href);
    function update(x, y) {
      offset.tx = limit(x);
      offset.ty = limit(y);
      trial.searchParams.set('tx', offset.tx);
      trial.searchParams.set('ty', offset.ty);
      el('trial').href = trial.href;
      const parts = [];
      if (offset.tx) parts.push(Math.abs(offset.tx) / 4 + ' mm ' + (offset.tx > 0 ? 'right' : 'left'));
      if (offset.ty) parts.push(Math.abs(offset.ty) / 4 + ' mm ' + (offset.ty > 0 ? 'down' : 'up'));
      el('offset').textContent = parts.join(', ') || 'No adjustment';
    }
    try {
      const saved = JSON.parse(localStorage.getItem(key)) || {};
      update(saved.tx, saved.ty);
    } catch { update(0, 0); }
    box.querySelectorAll('[data-shift]').forEach(button => button.addEventListener('click', () => {
      const [x, y] = button.dataset.shift.split(',').map(Number);
      if (x || y) update(offset.tx + x, offset.ty + y);
      else update(0, 0);
      try { localStorage.setItem(key, JSON.stringify(offset)); }
      catch { say('info', 'This adjustment only applies until the page closes.'); }
      box.dispatchEvent(new CustomEvent('printer'));
    }));
  }
  box.dataset.where = where;
  if (app) start();
  window.TagPrinter = {offset, print: print, box: box, dpi: function () { return now ? now.dpi : 0; }};
})();
