/* Vercel serves the customer app's own pages and passes api/ and photo/ on to the main computer
   (vercel.json). This puts the pages in dist/vercel, filled in as routers/customer_app_rt.py does. */
import {createHash} from 'node:crypto';
import {cpSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync} from 'node:fs';

const {ERP_URL = '', ERP_KEY = '', APP_NAME = 'Silvan Eye Optics'} = process.env;
const wrong = [];
if (!/^https:\/\/[A-Za-z0-9.-]+(:\d+)?\/app$/.test(ERP_URL))
  wrong.push('ERP_URL must be the main computer’s public address, like https://main-pc.tail1234.ts.net:8443/app (ending in /app).');
if (ERP_KEY.length < 32) wrong.push('ERP_KEY must be the key from Customer App, Settings in the ERP.');
if (wrong.length) {
  console.error(['The customer app cannot be built. In Vercel, open Settings, Environment Variables:', ...wrong, 'See CUSTOMER-APP.md.'].join('\n'));
  process.exit(1);
}

const from = new URL('../optiflow/static/customer/', import.meta.url), out = new URL('../dist/vercel/', import.meta.url);
const pages = ['index.html', 'manifest.json', 'sw.js'], files = readdirSync(from).filter(f => !f.startsWith('.'));
const hash = createHash('sha256');
files.sort().forEach(f => hash.update(readFileSync(new URL(f, from))));
const v = hash.digest('hex').slice(0, 10);
const html = s => s.replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`), json = s => JSON.stringify(s).slice(1, -1);

rmSync(out, {recursive: true, force: true});
mkdirSync(new URL('app/static/', out), {recursive: true});
for (const f of files) {
  if (!pages.includes(f)) { cpSync(new URL(f, from), new URL('app/static/' + f, out)); continue; }
  const text = readFileSync(new URL(f, from), 'utf8');
  writeFileSync(new URL('app/' + f, out), text.replaceAll('{{name}}', (f === 'index.html' ? html : json)(APP_NAME)).replaceAll('{{v}}', v));
}
console.log(`Customer app ${v} is ready for ${new URL(ERP_URL).host}.`);
