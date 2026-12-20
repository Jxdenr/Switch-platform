const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const js = readFileSync(join(__dirname, '../../static/js/periodpick.js'), 'utf8');
const css = readFileSync(join(__dirname, '../../static/css/app.css'), 'utf8');

// Small DOM stand-in for checking element identity and keyboard interaction.
class Element {
  constructor(tag, doc) {
    this.tagName = tag; this.doc = doc; this.children = []; this.dataset = {};
    this.attrs = {}; this.listeners = {}; this.className = ''; this.tabIndex = -1;
    const names = () => new Set(this.className.split(/\s+/).filter(Boolean));
    const change = (name, on) => { const n = names(); if (on) n.add(name); else n.delete(name); this.className = [...n].join(' '); };
    this.classList = { add: n => change(n, true), contains: n => names().has(n), toggle: change };
  }
  set innerHTML(value) { this.children = []; }
  appendChild(el) { el.parent = this; this.children.push(el); return el; }
  append(...els) { els.forEach(el => this.appendChild(el)); }
  setAttribute(k, v) { this.attrs[k] = v; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(k, fn) { this.listeners[k] = fn; }
  fire(k, e) { this.listeners[k](e); }
  focus(options) { this.doc.active = this; this.doc.focusOptions = options; }
  matches(selector) {
    if (selector === '.pp-grid button') return this.tagName === 'button' && !!this.parent?.closest('.pp-grid');
    if (selector.startsWith('.')) return this.classList.contains(selector.slice(1));
    return this.tagName === selector;
  }
  closest(selector) { return this.matches(selector) ? this : this.parent?.closest(selector) || null; }
  querySelectorAll(selector) {
    return this.children.flatMap(c => [...(c.matches(selector) ? [c] : []), ...c.querySelectorAll(selector)]);
  }
}
function setup(max = 366) {
  const doc = { createElement(tag) { return new Element(tag, this); } };
  const ctx = { document: doc, window: { matchMedia: () => ({ matches: true }) }, Date };
  const prefix = js.slice(0, js.indexOf('  /* Only one popover'));
  runInNewContext(prefix + 'globalThis.Calendar=Calendar;globalThis.countText=countText;})();', ctx);
  const host = doc.createElement('div'), changes = [];
  const cal = ctx.Calendar(host, { today: new Date(2026, 11, 20), max, start: null, end: null,
    onChange: (a, b) => changes.push([a, b]) });
  return { host, doc, cal, changes, countText: ctx.countText };
}
test('selecting and hovering preserve day elements and show the first-day hint', () => {
  const { host, changes, countText } = setup();
  const days = host.querySelectorAll('.pp-grid button');
  const day = days.find(b => b.dataset.d === '2026-12-10');
  const last = days.find(b => b.dataset.d === '2026-12-12');
  assert.equal(countText(null, null), 'Pick the first day.');
  host.fire('click', { target: day });
  assert.ok(day.classList.contains('s'));
  host.fire('mouseover', { target: last });
  assert.ok(last.classList.contains('in'));
  host.fire('click', { target: last });
  assert.equal(changes.length, 2);
  assert.ok(last.classList.contains('e'));
  const after = host.querySelectorAll('.pp-grid button');
  assert.equal(after.length, days.length);
  after.forEach((b, i) => assert.equal(b, days[i]));
});
test('arrow navigation retains nodes within a month and moves focus across months', () => {
  const { host, doc } = setup();
  const days = host.querySelectorAll('.pp-grid button');
  const day = days.find(b => b.dataset.d === '2026-12-10');
  let prevented = false;
  host.fire('keydown', { target: day, key: 'ArrowRight', preventDefault() { prevented = true; } });
  assert.ok(prevented);
  assert.equal(doc.active.dataset.d, '2026-12-11');
  assert.equal(doc.focusOptions.preventScroll, true);
  assert.equal(host.querySelectorAll('.pp-grid button').find(b => b.dataset.d === '2026-12-10'), day);
  const first = days.find(b => b.dataset.d === '2026-11-01');
  host.fire('keydown', { target: first, key: 'ArrowLeft', preventDefault() {} });
  assert.equal(doc.active.dataset.d, '2026-10-31');
  assert.equal(host.querySelectorAll('.pp-slide-prev').length, 1);
});
test('month animations and day transitions respect reduced motion', () => {
  assert.match(css, /@media \(prefers-reduced-motion:reduce\)[\s\S]*?\.pp-slide-next,\.pp-slide-prev\{animation:none\}/);
  assert.match(css, /\.pp-grid button\{transition:/);
});

test('text input changes keep an enabled day in the tab order', () => {
  const { host, cal } = setup(1);
  cal.set(new Date(2026, 11, 10), null);
  const stops = host.querySelectorAll('.pp-grid button').filter(b => b.tabIndex === 0);
  assert.equal(stops.length, 1);
  assert.equal(stops[0].disabled, false);
  assert.equal(stops[0].dataset.d, '2026-12-10');
});
