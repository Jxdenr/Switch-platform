const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const read = p => readFileSync(join(__dirname, '../..', p), 'utf8');
const js = read('static/js/periodpick.js');
const start = js.indexOf('  function popupBounds(');
const end = js.indexOf('  /* 2. "Date range"', start);
assert.ok(start >= 0 && end > start);
const bounds = runInNewContext(js.slice(start, end) + '\npopupBounds');

test('opens above the input when there is room above', () => {
  const p = bounds({left: 100, top: 600, bottom: 634}, 560, 400, 1440, 900, 0);
  assert.equal(p.top, 194);
  assert.ok(p.top + 400 <= 900);
});
test('tall phone dialog stays below navigation and inside the viewport', () => {
  const p = bounds({left: 320, top: 550, bottom: 584}, 366, 900, 390, 844, 76);
  assert.equal(p.left, 12);
  assert.equal(p.top, 88);
  assert.equal(p.top + p.maxHeight, 832);
});
test('dialog provides a scroll area and a visible action row', () => {
  const css = read('static/css/app.css');
  assert.match(css, /\.dr-wrap \.dr-pop\{[^}]*overflow:auto/);
  assert.match(css, /\.dr-pop \.pp-actions\{position:sticky/);
  assert.match(css, /\.dr-pop \.pp-fields\{display:grid/);
});

test('scrolling the anchor below the viewport keeps the dialog usable', () => {
  const p = bounds({left: 50, top: 1300, bottom: 1334}, 560, 400, 1440, 900, 0);
  assert.ok(p.top >= 12);
  assert.ok(p.top + 400 <= 888);
  assert.ok(p.maxHeight >= 400);
});
