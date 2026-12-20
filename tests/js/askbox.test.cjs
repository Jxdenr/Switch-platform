// Exercise the actual chat box script with a small DOM and a controllable clock.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

class Element {
  constructor(tag = 'div') {
    this.tag = tag;
    this.children = [];
    this.events = {};
    this.dataset = {};
    this.style = {};
    this.textContent = '';
    this.innerHTML = '';
    this.disabled = false;
    const classes = new Set();
    this.classList = {
      add: (...names) => names.forEach(n => classes.add(n)),
      remove: (...names) => names.forEach(n => classes.delete(n)),
      contains: n => classes.has(n),
      toggle: (n, on) => on ? classes.add(n) : classes.delete(n)
    };
  }
  appendChild(n) { this.children.push(n); return n; }
  append(...nodes) { nodes.forEach(n => this.appendChild(n)); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(k, v) { this[k] = v; }
  addEventListener(k, fn) { this.events[k] = fn; }
  click() { this.events.click(); }
  focus() {}
  querySelector(selector) { return this.find(n => n.className === selector.slice(1)); }
  querySelectorAll() { return []; }
  find(fn) {
    if (fn(this)) return this;
    for (const c of this.children) { const hit = c.find(fn); if (hit) return hit; }
    return null;
  }
}

function browser(resultAt, firstResponse) {
  let now = 1000, next = 0;
  const tasks = new Map();
  function timer(fn, delay, repeat = false) {
    const id = ++next;
    tasks.set(id, { fn, at: now + delay, delay, repeat });
    return id;
  }
  const box = new Element(), panel = new Element(), opener = new Element(), log = new Element();
  const form = new Element(), input = new Element('textarea'), send = new Element('button');
  const hello = new Element(), full = new Element(), fresh = new Element();
  const selectors = {
    '.askbox-panel': panel, '.askbox-open': opener, '.askbox-log': log,
    '.askbox-hello': hello, '.askbox-form': form, '.askbox-new': new Element(),
    '[data-ask="full"]': full, '[data-ask="close"]': new Element(), '[data-ask="new"]': new Element()
  };
  box.querySelector = s => selectors[s];
  opener.querySelector = () => new Element();
  form.querySelector = s => s === 'textarea' ? input : send;
  const document = {
    getElementById: id => id === 'askbox' ? box : null,
    createElement: tag => new Element(tag)
  };
  const storage = new Map([['askbox:c', '123']]);
  let requests = 0, savedRating = null;
  const posts = [];
  class ClockDate extends Date { static now() { return now; } }
  const context = {
    document, Date: ClockDate, URLSearchParams, window: { matchMedia: () => ({ matches: false }) },
    sessionStorage: {
      getItem: k => storage.get(k) || null, setItem: (k, v) => storage.set(k, v),
      removeItem: k => storage.delete(k)
    },
    setTimeout: (fn, d) => timer(fn, d), clearTimeout: id => tasks.delete(id),
    setInterval: (fn, d) => timer(fn, d, true), clearInterval: id => tasks.delete(id),
    fetch: async (url, opts) => {
      requests++;
      if (opts && opts.method === 'POST') {
        posts.push([url, opts.body.get('rating')]);
        savedRating = opts.body.get('rating') === 'good' ? 1 : -1;
        return { status: 200, ok: true, json: async () => ({ ok: true, rating: savedRating }) };
      }
      if (requests === 1 && firstResponse) await firstResponse;
      const data = resultAt(now - 1000);
      data.messages.forEach(m => { if (m.role === 'assistant') m.rating = savedRating; });
      return { status: 200, ok: true, json: async () => data };
    }
  };
  const source = fs.readFileSync(path.join(__dirname, '../../static/js/askbox.js'), 'utf8');
  vm.runInNewContext(source, context);
  const flush = () => new Promise(resolve => setImmediate(resolve));
  async function advance(ms) {
    await flush();
    const end = now + ms;
    while (true) {
      let chosen;
      for (const entry of tasks) {
        if (entry[1].at <= end && (!chosen || entry[1].at < chosen[1].at)) chosen = entry;
      }
      if (!chosen) break;
      const [id, task] = chosen;
      now = task.at;
      if (task.repeat) task.at += task.delay;
      else tasks.delete(id);
      task.fn();
      await flush();
    }
    now = end;
    await flush();
  }
  return { box, log, send, advance, flush, posts, newChat: () => selectors['[data-ask="new"]'].click(), requests: () => requests };
}

function chat(ready, partial = false) {
  const messages = [{ role: 'user', who: 'Owner', at: '10:00', html: 'Question' }];
  if (partial || ready) messages.push({ id: 2, role: 'assistant', at: '10:01', html: ready ? 'Final answer' : 'Partial answer' });
  return { status: ready ? 'ready' : 'thinking', step: 'Checking', messages, drafts: [], full: '/help/?c=123', at_limit: false };
}

test('a response finishing after 180 seconds reaches the bubble and enables sending', async () => {
  const b = browser(ms => chat(ms >= 180000, ms >= 2000));
  await b.advance(179000);
  assert.equal(b.send.disabled, true);
  assert.equal(b.box.classList.contains('busy'), true);
  assert.ok(b.log.find(n => n.innerHTML === 'Partial answer'));
  await b.advance(5000);
  assert.ok(b.log.find(n => n.innerHTML === 'Final answer'));
  assert.equal(b.send.disabled, false);
  assert.equal(b.box.classList.contains('busy'), false);
  assert.ok(b.requests() > 60);
});

test('a long wait offers a retry that can recover the final answer', async () => {
  let ready = false;
  const b = browser(() => chat(ready));
  await b.advance(905000);
  const retry = b.log.find(n => n.tag === 'button' && n.textContent === 'Check again');
  assert.ok(retry);
  ready = true;
  retry.click();
  await b.flush();
  assert.ok(b.log.find(n => n.innerHTML === 'Final answer'));
  assert.equal(b.send.disabled, false);
});


test('a completed answer can be rated and shows the saved selection', async () => {
  const b = browser(() => chat(true));
  await b.flush();
  const helpful = b.log.find(n => n['aria-label'] === 'Helpful');
  assert.ok(helpful);
  assert.equal(helpful['aria-pressed'], 'false');
  helpful.click();
  await b.flush();
  assert.deepEqual(b.posts, [['/help/123/messages/2/rate/', 'good']]);
  const selected = b.log.find(n => n['aria-label'] === 'Helpful');
  assert.equal(selected['aria-pressed'], 'true');
});

test('New chat ignores a delayed response and does not schedule old polls', async () => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const b = browser(() => chat(false, true), pending);
  b.newChat();
  release();
  await b.advance(10000);
  assert.equal(b.requests(), 1);
  assert.equal(b.box.classList.contains('busy'), false);
  assert.equal(b.log.find(n => n.innerHTML === 'Partial answer'), null);
  assert.equal(b.send.disabled, false);
});
