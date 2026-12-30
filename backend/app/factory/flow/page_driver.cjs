// A real browser that live_page.py talks to, one JSON line in and one JSON line out.
//   {"do": "page", "person", "size": {"width", "height"}, "address"?, "cookies"?, "reload"?, "steps"?, "picture"?}
//   {"do": "forget"}   every person's pages and sign-ins are gone
// Each person has a browser of their own, which stays as it was left.
const fs = require('fs');
const readline = require('readline');
const { chromium } = require('@playwright/test');

const STEP_MS = 8000;
// A page is read once none of its calls has been open for QUIET_MS; the longest it is waited for is WAIT_MS.
const QUIET_MS = 150;
const WAIT_MS = 5000;
// Streams stay open for as long as the page does: nobody waits for their end.
const STREAMS = ['eventsource', 'websocket', 'ping'];
// What a person can fill in. A form or a group may carry the same label.
const FIELDS = 'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=image]):not([type=reset]), textarea, select, [contenteditable]:not([contenteditable=false])';
// How much of one answer or one saved file is kept, and how many of each.
const KEPT_CHARS = 200000;
const KEPT = 60;
const KEPT_BYTES = 5000000;
const people = new Map();
let browser;

// What a call of the page was answered, where it is JSON: the page shows a part of it.
async function answered(request, heard) {
  if (!['xhr', 'fetch'].includes(request.resourceType()) || heard.replies.length >= KEPT) return;
  const reply = await request.response();
  if (!reply || !/json/.test(reply.headers()['content-type'] || '')) return;
  const text = await reply.text();
  if (text.length <= KEPT_CHARS) heard.replies.push({ method: request.method(), path: new URL(request.url()).pathname, status: reply.status(), body: JSON.parse(text) });
}

// A file the page gave to keep. A text is told as it is; the bytes of any other go to the
// reader beside this (saved_files.py), when they are not too many.
async function saved(download, heard) {
  const bytes = fs.readFileSync(await download.path());
  const plain = !bytes.includes(0) && !/^(%PDF|PK)/.test(bytes.toString('latin1', 0, 4));
  heard.saved.push({
    name: download.suggestedFilename(), text: plain ? bytes.toString('utf8').slice(0, KEPT_CHARS) : null,
    ...(plain || bytes.length > KEPT_BYTES ? {} : { bytes: bytes.toString('base64') }),
  });
}

async function pageOf(person, size) {
  if (!people.has(person)) {
    const context = await browser.newContext({ viewport: size });
    const page = await context.newPage();
    const heard = { errors: [], dialogs: [], failed: [], replies: [], saved: [], reading: [], status: null };
    const read = (done) => heard.reading.push(done.catch(() => {}));
    page.on('pageerror', (e) => heard.errors.push(String(e.message || e)));
    page.on('console', (m) => { if (m.type() === 'error') heard.errors.push(m.text()); });
    page.on('dialog', async (d) => { heard.dialogs.push(d.message()); await d.accept().catch(() => {}); });
    page.on('response', (r) => { if (r.status() >= 400) heard.failed.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`); });
    const open = new Set();
    page.on('request', (r) => { if (!STREAMS.includes(r.resourceType())) open.add(r); });
    page.on('requestfinished', (r) => { open.delete(r); read(answered(r, heard)); });
    page.on('download', (d) => read(saved(d, heard)));
    page.on('requestfailed', (r) => open.delete(r));
    people.set(person, { context, page, heard, open });
  }
  const one = people.get(person);
  await one.page.setViewportSize(size);
  return one;
}

async function quiet({ page, open }) {
  const end = Date.now() + WAIT_MS;
  let since = Date.now();
  while (Date.now() - since < QUIET_MS) {
    if (Date.now() > end) { open.clear(); return; }  // waited for once, and not again at the next step
    await page.waitForTimeout(25);
    if (open.size) since = Date.now();
  }
}

async function visible(option) {
  const seen = [];
  for (let i = 0; i < Math.min(await option.count(), 50); i += 1) {
    if (await option.nth(i).isVisible().catch(() => false)) seen.push(option.nth(i));
  }
  return seen;
}

// The first visible thing of the first kind that has one, and how many of the kinds beside it say the same.
async function shown(groups) {
  for (const group of groups) {
    for (const option of group) {
      const [found] = await visible(option);
      if (found) return { found, many: (await visible(group.reduce((one, other) => one.or(other)))).length };
    }
  }
  return null;
}

// Inside the row, card or form that holds the words in `where`, else on the whole page.
function places(page, where) {
  if (!where) return [page];
  const holders = page.locator('tr, li, article, fieldset, form, section, div').filter({ hasText: where });
  return [holders];
}

async function find(page, step, kinds) {
  const deadline = Date.now() + STEP_MS;
  for (;;) {
    for (const place of places(page, step.where)) {
      const scopes = place === page ? [page] : [];
      if (place !== page) {
        const count = await place.count();
        for (let i = count - 1; i >= 0; i -= 1) scopes.push(place.nth(i));
      }
      for (const scope of scopes) {
        const one = await shown(kinds(scope));
        if (one) return one;
      }
    }
    if (Date.now() > deadline) return null;
    await page.waitForTimeout(200);
  }
}

const pressable = (name) => (s) => [
  [s.getByRole('button', { name, exact: true }), s.getByRole('link', { name, exact: true }), s.getByRole('tab', { name, exact: true })],
  [s.getByRole('button', { name }), s.getByRole('link', { name }), s.getByRole('menuitem', { name }), s.getByRole('tab', { name })],
  [s.getByLabel(name, { exact: true })], [s.getByText(name, { exact: true })], [s.getByText(name)],
];
const fillable = (page, name) => (s) => [
  s.getByLabel(name, { exact: true }), s.getByLabel(name), s.getByPlaceholder(name, { exact: true }), s.getByPlaceholder(name),
  s.locator(`[name=${JSON.stringify(name)}]`),
].map((option) => [option.and(page.locator(FIELDS))]);

async function take(page, step, several) {
  if (step.press !== undefined) {
    const target = await find(page, step, pressable(step.press));
    if (!target) return `nothing on the page can be pressed that says "${step.press}"`;
    if (target.many > 1) several.push({ says: step.press, many: target.many });
    await target.found.click({ timeout: STEP_MS });
    return '';
  }
  if (step.fill === undefined) return 'a step on a page has "press" or "fill"';
  const target = await find(page, step, fillable(page, step.fill));
  if (!target) return `the page has no field called "${step.fill}"`;
  const field = target.found;
  const kind = await field.evaluate((e) => (e.tagName === 'SELECT' ? 'select' : (e.type || e.tagName).toLowerCase()));
  const value = step.with;
  if (kind === 'select') {
    await field.selectOption({ label: String(value) }, { timeout: 1000 }).catch(() => field.selectOption(String(value), { timeout: STEP_MS }));
  } else if (kind === 'checkbox' || kind === 'radio') {
    await field.setChecked(value !== false, { timeout: STEP_MS });
  } else if (kind === 'file') {
    await field.setInputFiles({ name: value.filename, mimeType: value.type || 'application/octet-stream', buffer: Buffer.from(value.content, value.base64 ? 'base64' : 'utf8') });
  } else {
    await field.fill(String(value), { timeout: STEP_MS });
  }
  return '';
}

const LOOK = () => {
  const seen = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim().slice(0, 120);
  const own = (l) => { const c = l.cloneNode(true); c.querySelectorAll('input, select, textarea, button').forEach((e) => e.remove()); return c.textContent; };
  const named = (e) => clean((e.labels && e.labels[0] && own(e.labels[0])) || e.getAttribute('aria-label') || e.placeholder || e.name || e.id);
  const fields = [...document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]), select, textarea')].filter(seen).map((e) => ({
    label: named(e), name: e.name || e.id || '', type: e.tagName === 'INPUT' ? e.type : e.tagName.toLowerCase(), placeholder: e.placeholder || '',
    required: !!e.required, value: e.type === 'password' ? '' : clean(e.type === 'checkbox' || e.type === 'radio' ? String(e.checked) : e.value),
    ...(e.tagName === 'SELECT' ? { options: [...e.options].slice(0, 15).map((o) => clean(o.text)), option_count: e.options.length } : {}),
  }));
  const buttons = [...document.querySelectorAll('button, [role=button], [role=tab], input[type=submit], input[type=button]')].filter(seen).map((e) => clean(e.innerText || e.value || e.getAttribute('aria-label')));
  const links = [...document.querySelectorAll('a[href]')].filter(seen).map((e) => ({ text: clean(e.innerText || e.getAttribute('aria-label')), to: e.getAttribute('href') }));
  // A list that scrolls inside its own box is as long to its reader as one that scrolls the page.
  const boxes = [...document.querySelectorAll('*')].filter((e) => e.scrollHeight > e.clientHeight + 4 && e.clientHeight > window.innerHeight / 2 && /auto|scroll/.test(getComputedStyle(e).overflowY));
  const page_height = Math.max(document.documentElement.scrollHeight, ...boxes.map((e) => e.scrollHeight));
  return {
    title: document.title, width: window.innerWidth, height: window.innerHeight, page_height, screens: Math.round((page_height / window.innerHeight) * 10) / 10,
    sideways: document.documentElement.scrollWidth > window.innerWidth + 1, text: (document.body ? document.body.innerText : '').slice(0, 20000), fields, buttons, links,
  };
};

async function look(ask) {
  const one = await pageOf(ask.person || '', ask.size);
  const { context, page, heard } = one;
  Object.assign(heard, { errors: [], dialogs: [], failed: [], replies: [], saved: [], reading: [] });
  if (ask.cookies && ask.cookies.length) await context.addCookies(ask.cookies);
  let status = null;
  if (ask.address) {
    const reply = await page.goto(ask.address, { waitUntil: 'load', timeout: 20000 });
    status = reply ? reply.status() : null;
  }
  let before;
  if (ask.reload) {
    before = (await page.evaluate(LOOK)).fields;
    const reply = await page.reload({ waitUntil: 'load', timeout: 20000 });
    status = reply ? reply.status() : null;
  }
  await quiet(one);
  let stopped = '';
  const several = [];
  for (const [at, step] of (ask.steps || []).entries()) {
    const wrong = await take(page, step, several).catch((e) => String(e.message || e).split('\n')[0]);
    if (wrong) { stopped = `step ${at + 1}: ${wrong}`; break; }
    await quiet(one);
  }
  const facts = await page.evaluate(LOOK);
  await Promise.all(heard.reading);
  const picture = await page.screenshot({ type: 'jpeg', quality: 60 });
  return {
    status, at: new URL(page.url()).pathname + new URL(page.url()).search, ...facts, stopped, several, errors: heard.errors.slice(0, 10), messages: heard.dialogs, refused_calls: heard.failed.slice(0, 20),
    replies: heard.replies, saved: heard.saved, ...(before ? { before } : {}),
    picture_bytes: picture.length, ...(ask.picture ? { picture: picture.toString('base64') } : {}), cookies: await context.cookies(),
  };
}

async function main() {
  browser = await chromium.launch();
  process.stdout.write('{"ready": true}\n');
  for await (const line of readline.createInterface({ input: process.stdin })) {
    let said;
    try {
      const ask = JSON.parse(line);
      if (ask.do === 'forget') {
        for (const { context } of people.values()) await context.close();
        people.clear();
        said = { ok: true };
      } else {
        said = { ok: true, seen: await look(ask) };
      }
    } catch (error) {
      said = { ok: false, why: String(error && error.message ? error.message : error).split('\n')[0] };
    }
    process.stdout.write(JSON.stringify(said) + '\n');
  }
  await browser.close();
}

main().catch((error) => {
  process.stderr.write(String(error && error.message ? error.message : error) + '\n');
  process.exit(1);
});
