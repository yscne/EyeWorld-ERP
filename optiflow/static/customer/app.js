/* The customer app. One page; the part after # says which screen. Every price, stock figure and
   order comes from the shop's system (routers/customer_app_rt.py), nothing is worked out here. */
(() => {
'use strict';
const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
const view = $('#view'), top = $('#top'), tabs = $('#tabs'), sheet = $('#sheet');

/* ---------- safe HTML: everything put into html`` is escaped unless it is html`` itself */
class Raw { constructor(s) { this.s = s; } toString() { return this.s; } }
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const put = v => v instanceof Raw ? v.s : Array.isArray(v) ? v.map(put).join('') : v === false || v == null ? '' : esc(v);
const html = (s, ...v) => new Raw(s.reduce((a, b, i) => a + put(v[i - 1]) + b));

/* ---------- small helpers */
const rupees = n => '₹' + Number(n || 0).toLocaleString('en-IN', {minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2});
const day = (iso, o = {day: 'numeric', month: 'short', year: 'numeric'}) => iso ? new Date(iso.length === 10 ? iso + 'T00:00' : iso).toLocaleDateString('en-IN', o) : '';
const clock = t => { const [h, m] = t.split(':').map(Number); return `${h % 12 || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'am' : 'pm'}`; };
const power = v => v == null ? '–' : (v > 0 ? '+' : '') + Number(v).toFixed(2);
const icon = d => new Raw(`<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`);
const I = {
  glasses: icon('<path d="M10 14.5a2 2 0 0 1 4 0"/><rect x="2.5" y="11" width="7.5" height="6.5" rx="3"/><rect x="14" y="11" width="7.5" height="6.5" rx="3"/><path d="M2.5 13 5 6.5M21.5 13 19 6.5"/>'),
  eye: icon('<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z"/><circle cx="12" cy="12" r="2.8"/>'),
  box: icon('<path d="M4 8.5 12 4l8 4.5v7L12 20l-8-4.5z"/><path d="M4 8.5l8 4.5 8-4.5M12 13v7"/>'),
  me: icon('<circle cx="12" cy="8" r="3.8"/><path d="M4.5 20c.8-4 3.700-6 7.500-6s6.700 2 7.500 6"/>'),
  bag: icon('<path d="M5 8h14l1 12H4z"/><path d="M8.500 10.500V7a3.500 3.500 0 0 1 7 0v3.500"/>'),
  back: icon('<path d="M15 5l-7 7 7 7"/>'), down: icon('<path d="M7 10l5 5 5-5"/>'), next: icon('<path d="M9 6l6 6-6 6"/>'),
  close: icon('<path d="M6 6l12 12M18 6L6 18"/>'), find: icon('<circle cx="11" cy="11" r="6.500"/><path d="M16 16l4.500 4.500"/>'),
};
let toastTimer;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg; t.classList.add('on');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('on'), 3200);
}
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch { return false; } },
};

/* ---------- a drawing of the glasses, to the frame's own measurements (size "51-18-140") */
function sizes(raw) {
  const m = String(raw || '').match(/(\d{2})\D+(\d{1,2})(?:\D+(\d{3}))?/);
  return m && +m[1] >= 30 && +m[2] >= 8 ? {lens: +m[1], bridge: +m[2], arm: +m[3] || 0} : null;
}
function drawing(kind, size) {
  if (kind === 'contact_lens') return new Raw('<svg viewBox="0 0 120 70" fill="none" stroke="currentColor" stroke-width="2.500" aria-hidden="true"><ellipse cx="60" cy="35" rx="34" ry="22"/><path d="M34 28c8 8 44 8 52 0"/></svg>');
  if (kind !== 'frame') return new Raw('<svg viewBox="0 0 120 70" fill="none" stroke="currentColor" stroke-width="2.500" stroke-linejoin="round" aria-hidden="true"><rect x="22" y="22" width="76" height="30" rx="14"/><path d="M22 37h76M56 37v5h8v-5"/></svg>');
  return front(sizes(size) || {lens: 51, bridge: 18}, false);
}
function front(s, marks) {
  const L = s.lens, B = s.bridge, H = L * .76, x1 = 12, x2 = x1 + L + B, y = marks ? 20 : 8, W = 2 * L + B + 24, my = y + H * .32;
  const ruler = (a, b, text) => `<g stroke="#1258C4" stroke-width=".9"><path d="M${a} 6v7M${b} 6v7M${a} 9.500H${b}"/></g><text x="${(a + b) / 2}" y="3.500" text-anchor="middle">${text}</text>`;
  const lens = x => `<path d="M${x + 5} ${y}h${L - 10}c4 0 5.500 3 5 8l-2 ${H * .5}c-1 ${H * .24}-6 ${H * .34}-${L * .4} ${H * .34}s-${L * .5}-6-${L * .53}-${H * .4}l-1.500-${H * .44}c-.4-5 1-8 5-8z"/>`;
  return new Raw(`<svg viewBox="0 ${marks ? -4 : 0} ${W} ${H + y + (marks ? 10 : 8)}" fill="none" stroke="currentColor" stroke-width="2.600" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
    ${lens(x1)}${lens(x2)}<path d="M${x1 + L - .5} ${my}q${B / 2 + .5}-7 ${B + 1} 0M${x1} ${y + 8}l-8-3M${x2 + L} ${y + 8}l8-3"/>
    ${marks ? ruler(x1, x1 + L, L + ' mm') + ruler(x1 + L + 1, x2 - 1, B) : ''}</svg>`);
}
const pic = p => html`<div class="pic">${p.photo ? html`<img src="photo/${p.photo}" alt="" loading="lazy">` : drawing(p.kind, p.size)}</div>`;

/* ---------- talking to the shop */
class Trouble extends Error { constructor(msg, status, field) { super(msg); this.status = status; this.field = field; } }
async function api(path, body) {
  let r, data = {};
  try {
    r = await fetch('api/' + path, body === undefined ? {} : {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify(body)});
  } catch { throw new Trouble('There is no connection. Check the internet and try again.', 0); }
  try { data = await r.json(); } catch { /* not from the app */ }
  if (r.ok) return data;
  if (r.status === 401 && S.me) { S.me = null; go('/in'); }
  throw new Trouble(typeof data.detail === 'string' ? data.detail : 'The shop’s system did not answer. Try again in a minute.', r.status, data.field);
}

/* ---------- state */
const S = {me: null, shops: [], shop: 0, bag: [], purposes: {}, name: '', find: {q: '', category: '', brand: '', sort: ''}};
const shopNow = () => S.shops.find(s => s.id === S.shop) || S.shops[0] || {name: ''};
const bagKey = () => 'bag:' + (S.me ? S.me.phone : '');
const keepBag = () => { const ok = store.set(bagKey(), S.bag); header(); return ok; };
function signedIn(me) {
  S.me = me;
  const last = store.get('shop:' + me.phone, me.shop_id);
  S.shop = (S.shops.find(s => s.id === last) || S.shops[0] || {id: 0}).id;
  S.bag = store.get(bagKey(), []);
}
const go = (path, replace) => { if (replace) { history.replaceState(null, '', '#' + path); route(); } else if (location.hash === '#' + path) route(); else location.hash = path; };

/* ---------- header and tabs */
const TABS = [['/', 'Shop', I.glasses], ['/eye', 'Eye test', I.eye], ['/orders', 'Orders', I.box], ['/me', 'Account', I.me]];
let head = {};
function header(next) {
  if (next) head = next;
  const n = S.bag.reduce((a, b) => a + b.qty, 0);
  const bag = S.me && !head.bare ? html`<a class="icon" href="#/bag" aria-label="Bag, ${n} item${n === 1 ? '' : 's'}">${I.bag}${n > 0 && html`<span class="count">${n}</span>`}</a>` : '';
  top.innerHTML = head.home
    ? html`<div class="bar"><img src="static/logo.svg" alt="${S.name}"><button class="grow store" id="pickShop" aria-label="Shop: ${shopNow().name}. Change"><span>${shopNow().name}</span>${S.shops.length > 1 && I.down}</button>${bag}</div>`
    : head.bare ? '' : html`<div class="bar"><button class="icon" id="back" aria-label="Back">${I.back}</button><b class="grow">${head.title}</b>${bag}</div>`;
  tabs.hidden = !S.me;
  tabs.innerHTML = html`${TABS.map(([p, label, ic]) => html`<a href="#${p}"${head.tab === p ? new Raw(' aria-current="page"') : ''}>${ic}${label}</a>`)}`;
  const b = $('#back'), p = $('#pickShop');
  if (b) b.onclick = () => head.up ? go(head.up) : history.back();
  if (p && S.shops.length > 1) p.onclick = chooseShop;
}
function chooseShop() {
  openSheet('Choose a shop', html`<div class="opts">${S.shops.map(s => html`<label class="opt"><input type="radio" name="s" value="${s.id}"${s.id === S.shop ? new Raw(' checked') : ''}><div class="grow">${s.name}<span>${s.address}</span></div></label>`)}</div>`, el => {
    $$('input', el).forEach(i => i.onclick = () => {
      S.shop = +i.value; store.set('shop:' + S.me.phone, S.shop);
      S.find = {q: '', category: '', brand: '', sort: S.find.sort};
      closeSheet(); route();
    });
  });
}
function openSheet(title, body, ready) {
  sheet.innerHTML = html`<div class="head"><h2>${title}</h2><button class="icon" aria-label="Close">${I.close}</button></div><div id="in">${body}</div>`;
  $('.head button', sheet).onclick = closeSheet;
  if (!sheet.open) sheet.showModal();
  sheet.scrollTop = 0;
  if (ready) ready($('#in', sheet));
}
const closeSheet = () => { if (sheet.open) sheet.close(); };
sheet.addEventListener('click', e => { if (e.target === sheet) closeSheet(); });

/* ---------- forms */
const field = (name, label, attrs = '', hint = '') => html`<div><label class="f">${label}${hint && html` <em>${hint}</em>`}<input name="${name}" ${new Raw(attrs)}></label><p class="err" data-for="${name}"></p></div>`;
const val = v => `value="${esc(v)}"`;
const genders = now => html`<fieldset><legend>Gender</legend><div class="pick">${[['f', 'Female'], ['m', 'Male'], ['o', 'Other']].map(([k, l]) => html`<label><input type="radio" name="gender" value="${k}"${k === now ? new Raw(' checked') : ''}>${l}</label>`)}</div><p class="err" data-for="gender"></p></fieldset>`;
const today = () => { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 10); };
const details = (m = {}) => html`${field('name', 'Name', 'autocomplete="name" autocapitalize="words" maxlength="120" ' + val(m.name))}
  ${genders(m.gender)}
  ${field('place', 'Town or place', 'autocomplete="address-level2" autocapitalize="words" maxlength="80" ' + val(m.place))}
  ${field('birth_date', 'Date of birth', `type="date" autocomplete="bday" max="${today()}" ` + val(m.birth_date), 'optional')}`;
const phoneBox = v => field('phone', 'Phone number', 'type="tel" autocomplete="tel" inputmode="tel" maxlength="18" ' + val(v));
const passBox = (label, auto) => field('password', label, `type="password" autocomplete="${auto}" maxlength="200"`, auto === 'new-password' ? 'at least 6 characters' : '');
const NEEDED = {phone: 'Enter your phone number.', name: 'Enter your name.', gender: 'Choose one.', place: 'Enter your town or place.', shop_id: 'Choose a shop.', password: 'Enter a password.', code: 'Enter the 6-digit code.'};
function form(el, send) {
  const btn = $('button[type=submit]', el);
  el.noValidate = true;
  el.addEventListener('submit', async e => {
    e.preventDefault();
    if (btn.disabled) return;
    $$('.err', el).forEach(p => p.textContent = '');
    $$('[aria-invalid]', el).forEach(i => i.removeAttribute('aria-invalid'));
    const d = Object.fromEntries(new FormData(el));
    const gaps = Object.keys(NEEDED).map(k => [$(`[data-for="${k}"]`, el), k]).filter(([at, k]) => at && !String(d[k] ?? '').trim());
    gaps.forEach(([at, k]) => { at.textContent = NEEDED[k]; });
    if (gaps.length) { const at = $$('.err', el).find(p => p.textContent); at.parentElement.scrollIntoView({block: 'center'}); return; }
    btn.disabled = true;
    try { await send(d); }
    catch (err) {
      if (!(err instanceof Trouble)) throw err;
      const at = err.field && $(`[data-for="${err.field}"]`, el), box = err.field && el.elements[err.field];
      (at || $('.err.all', el)).textContent = err.message;
      if (box && box.focus) { box.setAttribute('aria-invalid', 'true'); box.focus(); }
      else (at || $('.err.all', el)).scrollIntoView({block: 'center'});
    } finally { btn.disabled = false; }
  });
}

/* ---------- signing up and in */
function signUp() {
  header({bare: true});
  view.innerHTML = html`<form class="narrow stack"><div class="hello"><img src="static/logo.svg" alt=""><h1>${S.name}</h1>
      <p class="soft">Tell us who you are, so the shop knows whose glasses to make.</p></div>
    ${phoneBox('')}${details()}
    ${S.shops.length > 1 ? html`<div><label class="f">Your shop<select name="shop_id"><option value="">Choose a shop</option>${S.shops.map(s => html`<option value="${s.id}">${s.name}</option>`)}</select></label><p class="err" data-for="shop_id"></p></div>` : html`<input type="hidden" name="shop_id" value="${shopNow().id}">`}
    ${passBox('Password', 'new-password')}
    <p class="err all"></p><button class="btn" type="submit">Create account</button>
    <a class="btn quiet" href="#/in">I have an account</a></form>`;
  form($('form'), async d => { signedIn(await api('signup', d)); go('/', true); });
}
function logIn() {
  header({bare: true});
  view.innerHTML = html`<form class="narrow stack"><div class="hello"><img src="static/logo.svg" alt=""><h1>Log in</h1></div>
    ${phoneBox('')}${passBox('Password', 'current-password')}
    <p class="err all"></p><button class="btn" type="submit">Log in</button>
    <a class="btn quiet" href="#/up">Create an account</a><a class="btn quiet" href="#/forgot">I forgot my password</a></form>`;
  form($('form'), async d => { signedIn(await api('login', d)); go('/', true); });
}
function forgot() {
  header({title: 'New password', up: S.me ? '/me' : '/in'});
  view.innerHTML = html`<form class="narrow stack"><p>Ask your shop for a code, on the phone or at the counter. Then choose a new password here.</p>
    ${phoneBox(S.me ? S.me.phone : '')}${field('code', 'Code from the shop', 'inputmode="numeric" autocomplete="one-time-code" maxlength="6"')}${passBox('New password', 'new-password')}
    <p class="err all"></p><button class="btn" type="submit">Save password</button>
    ${callList()}</form>`;
  form($('form'), async d => { signedIn(await api('reset', d)); toast('Password saved'); go('/', true); });
}
const callList = () => html`<div class="rows">${S.shops.filter(s => s.phone).map(s => html`<a class="row" href="tel:${s.phone.replace(/[^\d+]/g, '')}"><span class="grow">${s.name}</span><span class="link">Call ${s.phone}</span></a>`)}</div>`;

/* ---------- the shop */
let homeAt = 0, homeList = null;
async function home() {
  header({home: true, tab: '/'});
  const f = S.find;
  view.innerHTML = html`<div class="find">${I.find}<input type="search" aria-label="Search" placeholder="Search by name, brand or colour" value="${f.q}" enterkeyhint="search"></div>
    <div class="chips" role="group" aria-label="Type"></div><div id="list"><p class="wait">Looking on the shelves…</p></div>`;
  let page = 1, run = 0;
  const list = $('#list'), box = $('.find input');
  const card = p => html`<a class="item" href="#/p/${p.id}">${pic(p)}<p class="soft">${p.brand}</p><p class="n">${p.name}</p><p class="price">${rupees(p.price)}${p.price < p.mrp && html`<s>${rupees(p.mrp)}</s>`}</p></a>`;
  async function load(more) {
    const mine = ++run;
    page = more ? page + 1 : 1;
    let d;
    try { d = await api('products?' + new URLSearchParams({shop: S.shop, ...f, page})); }
    catch (e) { if (mine === run) failed(list, e, () => load()); return; }
    if (mine !== run || !list.isConnected) return;
    const chips = $('.chips');
    chips.hidden = d.categories.length < 2;
    chips.innerHTML = html`${['', ...d.categories].map(c => html`<button aria-pressed="${c === f.category}" data-c="${c}">${c || 'All'}</button>`)}`;
    $$('button', chips).forEach(b => b.onclick = () => { f.category = b.dataset.c; load(); });
    if (more) { $('.grid', list).insertAdjacentHTML('beforeend', html`${d.items.map(card)}`); $('#more').hidden = !d.more; return; }
    const narrowed = f.q || f.category || f.brand;
    list.innerHTML = d.items.length || narrowed ? html`<div class="sorts"><select id="brand" aria-label="Brand"><option value="">All brands</option>${d.brands.map(b => html`<option${b === f.brand ? new Raw(' selected') : ''}>${b}</option>`)}</select>
        <select id="sort" aria-label="Order">${[['', 'By type'], ['new', 'Newest first'], ['low', 'Lowest price first'], ['high', 'Highest price first']].map(([k, l]) => html`<option value="${k}"${k === f.sort ? new Raw(' selected') : ''}>${l}</option>`)}</select></div>
        ${d.items.length ? html`<div class="grid">${d.items.map(card)}</div><button class="btn plain section" id="more"${d.more ? '' : new Raw(' hidden')}>Show more</button>`
          : html`<div class="none"><h2>Nothing matches</h2><p>${shopNow().name} has no item like that right now.</p><button class="btn plain" id="clear">Show everything</button></div>`}`
      : html`<div class="none">${drawing('frame')}<h2>Nothing to show yet</h2><p>${shopNow().name} has not put any items in the app.</p>${S.shops.length > 1 && html`<button class="btn plain" id="other">Choose another shop</button>`}</div>`;
    const on = (id, ev, fn) => { const x = $('#' + id, list); if (x) x[ev] = fn; };
    on('brand', 'onchange', e => { f.brand = e.target.value; load(); });
    on('sort', 'onchange', e => { f.sort = e.target.value; load(); });
    on('more', 'onclick', () => load(true));
    on('other', 'onclick', chooseShop);
    on('clear', 'onclick', () => { Object.assign(f, {q: '', category: '', brand: ''}); box.value = ''; load(); });
  }
  let t;
  box.oninput = () => { clearTimeout(t); t = setTimeout(() => { f.q = box.value.trim(); load(); }, 300); };
  await load();
  homeList = load;
  if (homeAt) { scrollTo(0, homeAt); homeAt = 0; }
}
function failed(el, e, again) {
  el.innerHTML = html`<div class="none"><h2>${e.status === 0 ? 'You are offline' : 'That did not work'}</h2><p>${e.message}</p><button class="btn plain narrow">Try again</button></div>`;
  $('button', el).onclick = again;
}

async function product(id) {
  header({title: '', tab: '/'});
  const p = await api(`products/${id}?shop=${S.shop}`), s = p.kind === 'frame' ? sizes(p.size) : null;
  header({title: p.brand || p.category, tab: '/'});
  const facts = [['Colour', p.colour], ['Model', p.model], ['Size', s ? '' : p.size]].filter(x => x[1]);
  view.innerHTML = html`<div class="product"><div>
      ${p.photos.length ? html`<div class="gallery">${p.photos.map((f, i) => html`<div class="pic"><img src="photo/${f}" alt="${p.name}, photo ${i + 1}"></div>`)}</div>` : pic(p)}</div>
    <div class="stack"><div><h1>${p.name}</h1><p class="price">${rupees(p.price)}${p.price < p.mrp && html`<s>${rupees(p.mrp)}</s>`}</p>
        <p class="soft small">${p.power ? 'For one box, GST included' : 'GST included'}</p></div>
      ${p.left ? html`<p class="good">In stock at ${shopNow().name}${p.left <= 2 ? `, ${p.left} left` : ''}</p>`
        : html`<p class="warn">Not in stock at ${shopNow().name}.${p.elsewhere && p.elsewhere.length ? ` You can get it at ${p.elsewhere.join(' and ')}.` : ''}</p>`}
      ${p.colours.length > 0 && html`<div><h2>Colours</h2><div class="chips">${p.colours.map(c => html`<button data-go="${c.id}" aria-pressed="${c.id === p.id}">${c.colour}</button>`)}</div></div>`}
      ${p.description && html`<p>${p.description}</p>`}
      ${s && html`<div class="fit"><h2>How it measures</h2>${front(s, true)}<p class="small">Each lens is ${s.lens} mm wide, with ${s.bridge} mm between them${s.arm ? `. The arms are ${s.arm} mm long` : ''}. Compare with the numbers inside the arm of your own glasses.</p></div>`}
      ${facts.length > 0 && html`<div class="rows">${facts.map(([k, v]) => html`<div class="row"><span class="grow soft">${k}</span><span>${v}</span></div>`)}</div>`}
    </div></div>
    ${p.left > 0 && html`<div class="foot">${p.lenses ? html`<button class="btn plain" id="only">Frame only</button><button class="btn" id="fit">Add lenses</button>`
      : p.power ? html`<button class="btn" id="cl">Choose your power</button>` : html`<button class="btn" id="only">Add to bag</button>`}</div>`}`;
  $$('[data-go]').forEach(b => b.onclick = () => go('/p/' + b.dataset.go, true));
  const base = {product_id: p.id, name: p.name, photo: p.photo, kind: p.kind, size: p.size, qty: 1};
  const on = (id, fn) => { const x = $('#' + id); if (x) x.onclick = fn; };
  on('only', () => {
    const same = S.bag.find(b => b.product_id === p.id && !b.lens_id && !b.rx);
    if (same && same.qty >= Math.min(p.left, 10)) return toast(`Your bag already has all ${same.qty} of them`);
    if (same) same.qty++; else S.bag.push(base);
    keepBag(); toast('Added to your bag');
  });
  on('fit', () => chooseLens(base));
  on('cl', () => choosePower(base, true));
}

/* ---------- lenses, then the power */
async function chooseLens(item) {
  let list;
  try { list = await api('lenses?shop=' + S.shop); } catch (e) { return toast(e.message); }
  if (!list.length) return openSheet('Lenses', html`<p>The shop has not put its lenses in the app yet. Order the frame here and choose lenses when you visit, or call the shop.</p>${callList()}`);
  openSheet('Choose your lenses', html`<form class="stack"><div class="opts">${list.map((l, i) => html`<label class="opt"><input type="radio" name="l" value="${l.id}"${i ? '' : new Raw(' checked')}><div class="grow">${l.name}<span>${l.description || l.brand}</span></div><span class="price">${rupees(l.pair)}</span></label>`)}</div>
      <p class="soft small">Prices are for a pair, GST included.</p><button class="btn">Next: your power</button></form>`, el => {
    $('form', el).onsubmit = e => {
      e.preventDefault();
      const l = list.find(x => x.id === +new FormData(e.target).get('l'));
      choosePower({...item, lens_id: l.id, lens_name: l.name});
    };
  });
}
const steps = (from, to) => { const out = []; for (let v = from; Math.abs(v) <= Math.abs(to) + .001; v += Math.sign(to) * .25) out.push(v); return out; };
const SPH = [0, ...steps(-.25, -20), ...steps(.25, 20)], CYL = [...steps(-.25, -6), ...steps(.25, 6)], ADD = steps(.75, 3.5);
const powers = (name, vals, label) => html`<select name="${name}" aria-label="${label}"><option value="">–</option>${vals.map(v => html`<option value="${v}">${v ? power(v) : '0.00'}</option>`)}</select>`;
const eyeTable = rx => html`<table class="eyes"><thead><tr><th></th><th>SPH</th><th>CYL</th><th>Axis</th><th>ADD</th></tr></thead><tbody>${[['od', 'Right'], ['os', 'Left']].map(([k, l]) => html`<tr><th>${l}</th>${['sph', 'cyl'].map(x => html`<td class="val">${power(rx[k][x])}</td>`)}<td class="val">${rx[k].axis ?? '–'}</td><td class="val">${power(rx[k].add)}</td></tr>`)}</tbody></table>`;

async function choosePower(item, boxes) {
  let saved = [];
  if (S.me.confirmed) { try { saved = await api('prescriptions'); } catch (e) { return toast(e.message); } }
  const ways = [
    ...saved.slice(0, 5).map(r => ['s' + r.id, `${r.for}, ${day(r.date)}`, `Right ${power(r.od.sph)}, left ${power(r.os.sph)}`]),
    ['photo', 'Send a photo', 'Of the prescription on paper'], ['typed', 'Type it in', 'From your prescription'],
    ['shop', 'Test my eyes at the shop', boxes ? 'We order them after the test' : 'We make the lenses after the test']];
  openSheet('Your power', html`<form class="stack"><div class="opts">${ways.map(([k, l, d], i) => html`<label class="opt"><input type="radio" name="way" value="${k}"${i ? '' : new Raw(' checked')}><div class="grow">${l}<span>${d}</span></div></label>`)}</div>
    <div id="more"></div>
    ${boxes && html`<div class="row"><span class="grow">Boxes for each eye</span>${stepper(1)}</div>`}
    <p class="err" role="alert"></p><button class="btn">Add to bag</button></form>`, el => {
    const f = $('form', el), more = $('#more', el), err = $('.err', el);
    let shot = '';
    const show = () => {
      const way = f.elements.way.value;
      err.textContent = '';
      more.hidden = !['photo', 'typed'].includes(way);
      if (way === 'photo') {
        more.innerHTML = html`<label class="shot">${shot ? html`<img src="${shot}" alt="Your prescription">` : html`<span>Take or choose a photo</span>`}<input type="file" accept="image/*" aria-label="Take or choose a photo"></label>`;
        $('input', more).onchange = async e => {
          if (!e.target.files[0]) return;
          try { shot = await shrink(e.target.files[0]); } catch { err.textContent = 'That file is not a photo. Choose another.'; return; }
          show();
        };
      } else if (way === 'typed') {
        more.innerHTML = html`<table class="eyes"><thead><tr><th></th><th>SPH</th><th>CYL</th><th>Axis</th><th>ADD</th></tr></thead><tbody>
          ${[['od', 'Right'], ['os', 'Left']].map(([k, l]) => html`<tr><th scope="row">${l}</th><td>${powers(k + '.sph', SPH, l + ' SPH')}</td><td>${powers(k + '.cyl', CYL, l + ' CYL')}</td>
            <td><select name="${k}.axis" aria-label="${l} axis"><option value="">–</option>${Array.from({length: 181}, (_, a) => html`<option>${a}</option>`)}</select></td><td>${powers(k + '.add', ADD, l + ' ADD')}</td></tr>`)}</tbody></table>
          <label class="f">PD <em>optional, the distance between your eyes in mm</em><input name="pd" inputmode="decimal" maxlength="5"></label>`;
      }
    };
    $$('input[name=way]', el).forEach(i => i.onchange = show);
    let qty = 1;
    if (boxes) wireStepper($('.step', el), () => qty, n => qty = n, 1);
    f.onsubmit = e => {
      e.preventDefault();
      const d = Object.fromEntries(new FormData(f)), way = d.way;
      let rx, said;
      if (way === 'photo') {
        if (!shot) { err.textContent = 'Add a photo of the prescription.'; return; }
        rx = {mode: 'photo', photo: shot}; said = 'Photo of your prescription';
      } else if (way === 'typed') {
        const eye = k => Object.fromEntries(['sph', 'cyl', 'axis', 'add'].map(x => [x, d[`${k}.${x}`] === '' ? null : +d[`${k}.${x}`]]));
        rx = {mode: 'typed', od: eye('od'), os: eye('os'), pd: d.pd.trim() || null};
        if (rx.od.sph == null || rx.os.sph == null) { err.textContent = 'Choose the SPH of both eyes. Use 0.00 for an eye without power.'; return; }
        for (const [k, l] of [['od', 'right'], ['os', 'left']]) if (rx[k].cyl && rx[k].axis == null) { err.textContent = `The ${l} eye has a CYL, so it needs an axis too.`; return; }
        if (rx.pd && !(+rx.pd >= 40 && +rx.pd <= 80 && +rx.pd * 2 % 1 === 0)) { err.textContent = 'Check the PD: it is between 40 and 80, in halves.'; return; }
        said = `Right ${power(rx.od.sph)}, left ${power(rx.os.sph)}`;
      } else if (way === 'shop') { rx = {mode: 'shop'}; said = 'Eyes tested at the shop'; }
      else { const r = saved.find(x => 's' + x.id === way); rx = {mode: 'saved', id: r.id}; said = `Prescription of ${day(r.date)}`; }
      S.bag.push({...item, qty, rx, rx_text: said});
      if (!keepBag()) { S.bag.pop(); header(); err.textContent = 'Your phone has no room for another photo. Order what is in your bag first.'; return; }
      closeSheet(); toast('Added to your bag');
    };
    show();
  });
}
/* phone photos are 5 to 10 MB: 1500 px is enough to read a prescription */
async function shrink(file) {
  const img = new Image();
  img.src = await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = no; r.readAsDataURL(file); });
  await img.decode();
  const k = Math.min(1, 1500 / Math.max(img.naturalWidth, img.naturalHeight));
  const c = Object.assign(document.createElement('canvas'), {width: Math.round(img.naturalWidth * k), height: Math.round(img.naturalHeight * k)});
  c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
  return c.toDataURL('image/jpeg', .72);
}
const stepper = n => html`<span class="step"><button type="button" aria-label="One less">−</button><b aria-live="polite">${n}</b><button type="button" aria-label="One more">+</button></span>`;
function wireStepper(el, get, set, least) {
  const [less, more] = $$('button', el);
  const turn = by => { const n = Math.min(10, Math.max(least, get() + by)); if (n !== get()) { set(n); $('b', el).textContent = n; } };
  less.onclick = () => turn(-1); more.onclick = () => turn(1);
}

/* ---------- the bag */
const plain = () => S.bag.map(({product_id, qty, lens_id, rx}) => ({product_id, qty, ...(lens_id && {lens_id}), ...(rx && {rx})}));
/* photos stay on the phone until the order is placed */
const light = () => plain().map(({rx, ...b}) => b);
async function bag() {
  header({title: 'Your bag'});
  if (!S.bag.length) {
    view.innerHTML = html`<div class="none narrow">${drawing('frame')}<h2>Your bag is empty</h2><p>Choose a frame and we make the glasses to your power.</p><a class="btn" href="#/">See the frames</a></div>`;
    return;
  }
  const note = $('#note') ? $('#note').value : '';
  const q = await api('quote', {shop_id: S.shop, items: light()});
  view.innerHTML = html`<div class="narrow"><div class="rows">${S.bag.map((b, i) => { const r = q.rows[i] || {}; return html`<div class="row top">${pic(b)}<div class="grow"><b>${b.name}</b>
        ${b.lens_name && html`<p class="small">${b.lens_name}</p>`}${b.rx_text && html`<p class="small soft">${b.rx_text}</p>`}
        ${b.kind === 'contact_lens' && b.rx && html`<p class="small soft">${b.qty} box${b.qty === 1 ? '' : 'es'} for each eye</p>`}
        ${r.problem && html`<p class="small bad">${r.problem}</p>`}
        <div class="sorts">${b.lens_id ? '' : stepper(b.qty)}<button class="link" data-out="${i}">Remove</button></div></div><span class="price">${r.gone ? '' : rupees(r.amount)}</span></div>`; })}</div>
    <div class="sum"><span>Total, GST included</span><span>${rupees(q.total)}</span></div>
    <div class="stack"><div class="row"><div class="grow"><p>Collect and pay at <b>${shopNow().name}</b></p><p class="small soft">${shopNow().address}</p></div>${S.shops.length > 1 && html`<button class="link" id="other">Change</button>`}</div>
      <label class="f">Note for the shop <em>optional</em><textarea id="note" rows="2" maxlength="120">${note}</textarea></label>
      <p class="soft small">You pay nothing now. The shop checks your order first, and you can follow each step under Orders.</p>
      <p class="err" role="alert">${q.problem}</p>
      <button class="btn" id="place"${q.problem ? new Raw(' disabled') : ''}>Place order for ${rupees(q.total)}</button></div></div>`;
  $$('[data-out]').forEach(b => b.onclick = () => { S.bag.splice(+b.dataset.out, 1); keepBag(); again(); });
  $$('.rows > .row').forEach((row, i) => { const st = $('.step', row); if (st) wireStepper(st, () => S.bag[i].qty, n => { S.bag[i].qty = n; keepBag(); again(); }, 1); });
  const o = $('#other'); if (o) o.onclick = chooseShop;
  $('#place').onclick = async e => {
    const btn = e.currentTarget; btn.disabled = true;
    try {
      const order = await api('orders', {shop_id: S.shop, items: plain(), total: q.total, note: $('#note').value});
      S.bag = []; keepBag(); toast('Order placed'); go('/o/' + order.id, true);
    } catch (err) {
      if (err.field === 'total' || err.status === 409) { await again(); }
      const p = $('.narrow .err'); if (p) { p.textContent = err.message; p.scrollIntoView({block: 'center'}); }
      if (btn.isConnected) btn.disabled = false;
    }
  };
}
let turnNo = 0;
async function again() { const n = ++turnNo; try { await bag(); } catch (e) { if (n === turnNo) failed(view, e, route); } }

/* ---------- orders */
async function orders() {
  header({title: 'Your orders', tab: '/orders', up: '/'});
  const list = await api('orders');
  view.innerHTML = list.length ? html`<div class="narrow rows">${list.map(o => html`<a class="row" href="#/o/${o.id}"><div class="grow"><b>${o.items[0] || o.number}</b>${o.items.length > 1 && html` <span class="soft">and ${o.items.length - 1} more</span>`}
      <p class="small ${o.step === 'ready' ? 'good' : 'soft'}">${o.label}</p><p class="small soft">${day(o.at)}, ${rupees(o.total)}</p></div><span class="soft">${I.next}</span></a>`)}</div>`
    : html`<div class="none narrow">${drawing('frame')}<h2>No orders yet</h2><p>What you order shows here, with each step until you collect it.</p><a class="btn" href="#/">See the frames</a></div>`;
}
const WAY = [['placed', 'Order placed'], ['confirmed', 'Confirmed by the shop'], ['making', 'Being made'], ['ready', 'Ready to collect'], ['collected', 'Collected']];
async function order(id, given) {
  header({title: 'Order', tab: '/orders', up: '/orders'});
  const o = given || await api('orders/' + id), at = WAY.findIndex(w => w[0] === o.step);
  header({title: o.number, tab: '/orders', up: '/orders'});
  view.innerHTML = html`<div class="narrow stack"><h1>${o.label}</h1>
    ${o.step === 'ready' && html`<p>Your order is at ${o.shop}. Bring this number: <b>${o.number}</b></p>`}
    ${o.expected && at >= 0 && at < 3 && html`<p>Expected by ${day(o.expected)}</p>`}
    ${at >= 0 && html`<ol class="way section">${WAY.map(([k, l], i) => html`<li class="${i < at || (i === at && k === 'collected') ? 'past' : i === at ? 'now' : ''}">${k === 'placed' ? `${l} ${day(o.at)}` : l}</li>`)}</ol>`}
    <div class="rows section">${o.lines.map(l => html`<div class="row top"><div class="grow">${l.name}${l.qty !== 1 && ` × ${l.qty}`}${l.eye && html`<p class="small soft">${l.eye}${l.power && `: ${l.power}`}</p>`}</div><span>${rupees(l.total)}</span></div>`)}</div>
    <div class="sum"><span>Total</span><span>${rupees(o.total)}</span></div>
    ${o.paid > 0 && html`<p>Paid ${rupees(o.paid)}</p>`}${o.due > 0 && html`<p>${rupees(o.due)} to pay at the shop</p>`}
    ${o.photos > 0 && html`<p class="small soft">You sent a photo of your prescription.</p>`}
    <div><b>${o.shop}</b><p class="soft">${o.shop_address}</p></div>
    ${o.shop_phone && html`<a class="btn plain" href="tel:${o.shop_phone.replace(/[^\d+]/g, '')}">Call the shop</a>`}
    ${o.can_cancel && html`<button class="btn stop" id="cancel">Cancel this order</button>`}</div>`;
  const c = $('#cancel');
  if (c) c.onclick = () => sure('Cancel this order?', 'The shop will put the items back on the shelf.', 'Cancel order', 'Keep it', async () => {
    const now = await api(`orders/${o.id}/cancel`, {}); toast('Order cancelled'); order(id, now);
  });
}
function sure(title, text, yes, no, act) {
  openSheet(title, html`<div class="stack"><p>${text}</p><p class="err" role="alert"></p><button class="btn" id="yes">${yes}</button><button class="btn quiet" id="no">${no}</button></div>`, el => {
    $('#no', el).onclick = closeSheet;
    $('#yes', el).onclick = async e => {
      e.currentTarget.disabled = true;
      try { await act(); closeSheet(); } catch (err) { $('.err', el).textContent = err.message; $('#yes', el).disabled = false; }
    };
  });
}

/* ---------- eye tests */
async function eyeTest() {
  header({title: 'Book a visit', tab: '/eye', up: '/'});
  const mine = await api('bookings'), soon = mine.filter(b => b.can_cancel).reverse();
  const days = Array.from({length: S.book_days}, (_, i) => { const d = new Date(); d.setDate(d.getDate() + i); return d; });
  const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const pick = {purpose: 'exam', date: '', time: ''};
  view.innerHTML = html`<div class="narrow">
    ${soon.length > 0 && html`<h2>Your bookings</h2><div class="rows">${soon.map(b => html`<div class="row"><div class="grow"><b>${day(b.slot, {weekday: 'short', day: 'numeric', month: 'short'})}, ${clock(b.slot.slice(11))}</b><p class="small soft">${b.purpose} at ${b.shop}</p></div><button class="link" data-x="${b.id}">Cancel</button></div>`)}</div>`}
    <div class="stack ${soon.length ? 'section' : ''}"><h2>What do you need?</h2>
      <div class="opts">${Object.entries(S.purposes).map(([k, l], i) => html`<label class="opt"><input type="radio" name="purpose" value="${k}"${i ? '' : new Raw(' checked')}><div class="grow">${l}</div></label>`)}</div>
      <div class="row"><span class="grow">At <b>${shopNow().name}</b></span>${S.shops.length > 1 && html`<button class="link" id="other">Change</button>`}</div>
      <h2>Day</h2><div class="days">${days.map(d => html`<button aria-pressed="false" data-d="${iso(d)}" aria-label="${d.toLocaleDateString('en-IN', {weekday: 'long', day: 'numeric', month: 'long'})}">${d.toLocaleDateString('en-IN', {weekday: 'short'})}<b>${d.getDate()}</b></button>`)}</div>
      <div id="times"></div><p class="err" role="alert"></p><button class="btn" id="book" disabled>Choose a time</button></div></div>`;
  const times = $('#times'), book = $('#book'), err = $('.err'), o = $('#other');
  if (o) o.onclick = chooseShop;
  $$('[name=purpose]').forEach(i => i.onchange = () => pick.purpose = i.value);
  async function choose(date) {
    Object.assign(pick, {date, time: ''});
    book.disabled = true; book.textContent = 'Choose a time';
    $$('.days button').forEach(b => b.setAttribute('aria-pressed', b.dataset.d === date));
    times.innerHTML = '<p class="soft">Looking for free times…</p>';
    let free;
    try { free = await api(`slots?shop=${S.shop}&date=${date}`); } catch (e) { times.textContent = e.message; return; }
    if (pick.date !== date) return;
    times.innerHTML = free.length ? html`<h2>Time</h2><div class="slots">${free.map(t => html`<button aria-pressed="false" data-t="${t}">${clock(t)}</button>`)}</div>` : html`<p>No free times that day. Choose another day.</p>`;
    $$('button', times).forEach(b => b.onclick = () => {
      pick.time = b.dataset.t;
      $$('button', times).forEach(x => x.setAttribute('aria-pressed', x === b));
      book.disabled = false; book.textContent = `Book ${day(date, {weekday: 'short', day: 'numeric', month: 'short'})}, ${clock(pick.time)}`;
    });
  }
  $$('.days button').forEach(b => b.onclick = () => { err.textContent = ''; choose(b.dataset.d); });
  book.onclick = async () => {
    book.disabled = true; err.textContent = '';
    try { await api('bookings', {...pick, shop_id: S.shop}); toast('Booked'); route(); }
    catch (e) { if (e.field === 'time') await choose(pick.date); err.textContent = e.message; book.disabled = !pick.time; }
  };
  $$('[data-x]').forEach(b => b.onclick = () => sure('Cancel this booking?', 'Someone else can take the time.', 'Cancel booking', 'Keep it', async () => { await api(`bookings/${b.dataset.x}/cancel`, {}); toast('Booking cancelled'); route(); }));
  await choose(iso(days[0]));
  if (!$('button', times) && pick.date === iso(days[0])) choose(iso(days[1]));  /* the shop has closed for today */
}

/* ---------- account */
const iphone = /iPhone|iPad/.test(navigator.userAgent) && !navigator.standalone;
async function account() {
  header({title: 'Account', tab: '/me', up: '/'});
  const m = S.me;
  view.innerHTML = html`<div class="narrow stack"><div><h1>${m.name}</h1><p class="soft">${m.phone}, ${m.place}</p>${m.points > 0 && html`<p>${m.points} loyalty points</p>`}</div>
    ${!m.confirmed && html`<form class="fit stack"><h2>Been to our shop before?</h2><p>Ask the shop for a code to see your prescriptions and earlier orders here.</p>${field('code', 'Code from the shop', 'inputmode="numeric" autocomplete="one-time-code" maxlength="6"')}<p class="err all"></p><button class="btn plain" type="submit">Show my records</button></form>`}
    <div class="rows">${[m.confirmed && ['/me/rx', 'Prescriptions'], ['/me/edit', 'Your details'], ['/me/shops', 'Our shops'], ['/forgot', 'Change password']].filter(Boolean).map(([p, l]) => html`<a class="row" href="#${p}"><span class="grow">${l}</span><span class="soft">${I.next}</span></a>`)}</div>
    ${iphone && html`<p class="small soft">To keep this app on your iPhone: tap Share in Safari, then Add to Home Screen.</p>`}
    <button class="btn plain" id="out">Log out</button><button class="btn stop" id="close">Delete my account</button></div>`;
  const f = $('form'); if (f) form(f, async d => { S.me = await api('code', d); toast('Your records are here now'); route(); });
  const leave = () => { localStorage.removeItem(bagKey()); S.me = null; S.bag = []; go('/in'); };
  $('#out').onclick = async () => { try { await api('logout', {}); leave(); } catch (e) { toast(e.message); } };
  $('#close').onclick = () => openSheet('Delete your account?', html`<form class="stack"><p>You will be logged out and your app account is removed. The shop keeps its own records of your orders and prescriptions.</p>${passBox('Password', 'current-password')}<p class="err all"></p><button class="btn" type="submit">Delete account</button></form>`,
    el => form($('form', el), async d => { await api('close', d); closeSheet(); leave(); toast('Account deleted'); }));
}
function editMe() {
  header({title: 'Your details', tab: '/me', up: '/me'});
  view.innerHTML = html`<form class="narrow stack">${details(S.me)}${field('email', 'Email', 'type="email" autocomplete="email" maxlength="120" ' + val(S.me.email), 'optional')}<p class="soft small">To change your phone number, call the shop.</p><p class="err all"></p><button class="btn" type="submit">Save</button></form>`;
  form($('form'), async d => { S.me = await api('me', d); toast('Saved'); go('/me'); });
}
async function myRx() {
  header({title: 'Prescriptions', tab: '/me', up: '/me'});
  const list = await api('prescriptions');
  view.innerHTML = list.length ? html`<div class="narrow rows">${list.map(r => html`<div class="row top"><div class="grow"><b>${r.for}</b><p class="small soft">${day(r.date)}${r.number && `, ${r.number}`}</p>${eyeTable(r)}${r.pd && html`<p class="small">PD ${r.pd} mm</p>`}</div></div>`)}</div>`
    : html`<div class="none narrow"><h2>No prescriptions yet</h2><p>After an eye test at the shop, your power shows here.</p><a class="btn" href="#/eye">Book an eye test</a></div>`;
}
function ourShops() {
  header({title: 'Our shops', tab: '/me', up: '/me'});
  view.innerHTML = html`<div class="narrow rows">${S.shops.map(s => html`<div class="row"><div class="grow"><b>${s.name}</b>${s.address && html`<p><a target="_blank" rel="noopener" href="https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(s.name + ', ' + s.address)}">${s.address}</a></p>`}</div>${s.phone && html`<a class="link" href="tel:${s.phone.replace(/[^\d+]/g, '')}">Call</a>`}</div>`)}</div>`;
}

/* ---------- which screen */
const OUT = {'/in': logIn, '/up': signUp, '/forgot': forgot};
const IN = {'/': home, '/bag': bag, '/orders': orders, '/eye': eyeTest, '/me': account, '/me/edit': editMe, '/me/rx': myRx, '/me/shops': ourShops, '/forgot': forgot};
let was = '', moves = 0;
async function route() {
  const path = location.hash.slice(1) || '/', n = ++moves;
  closeSheet();
  if (was === '/' && path !== '/') homeAt = scrollLast;
  was = path;
  if (!S.me) return OUT[path] ? OUT[path]() : go(store.get('known', false) ? '/in' : '/up', true);
  store.set('known', true);
  if (path === '/in' || path === '/up') return go('/', true);
  const m = path.match(/^\/(p|o)\/(\d+)$/);
  if (path !== '/bag') view.innerHTML = '<p class="wait">Opening…</p>';
  scrollTo(0, 0);
  try { await (m ? (m[1] === 'p' ? product : order)(m[2]) : (IN[path] || home)()); }
  catch (e) {
    if (n !== moves || !S.me) return;
    if (!(e instanceof Trouble)) console.error(e);
    failed(view, e instanceof Trouble ? e : new Trouble('Something went wrong on this screen.', 500), route);
  }
}
let scrollLast = 0;
addEventListener('scroll', () => { if (was === '/') scrollLast = scrollY; }, {passive: true});
addEventListener('hashchange', route);
/* back from another app: an order may have moved on */
document.addEventListener('visibilitychange', () => { if (!document.hidden && S.me && /^\/o/.test(was) && !sheet.open) route(); });

async function start() {
  try {
    const d = await api('start');
    Object.assign(S, {shops: d.shops, purposes: d.purposes, name: d.name, book_days: d.book_days, shop: d.shops[0] ? d.shops[0].id : 0});
    if (d.me) signedIn(d.me);
    route();
  } catch (e) { failed(view, e instanceof Trouble ? e : new Trouble('The app could not open.', 500), start); if (!(e instanceof Trouble)) console.error(e); }
}
start();
if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register('sw.js').catch(() => {});
})();
