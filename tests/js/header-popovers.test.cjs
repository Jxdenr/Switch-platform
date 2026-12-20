// Header controls must be able to open without clipping or scrolling the card.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const read = path => readFileSync(join(__dirname, '../..', path), 'utf8');

test('header card allows popovers to overflow while its stripe has rounded corners', () => {
  const css = read('static/css/structure.css');
  const header = css.match(/\.pagehead\{([^}]+)\}/)[1];
  assert.doesNotMatch(header, /overflow(?:-x|-y)?\s*:\s*(?:hidden|auto|scroll|clip)/);
  assert.match(css, /\.pagehead::before\{[^}]*border-radius:12px 12px 0 0/);
});

test('calendar focus does not scroll its ancestors', () => {
  const js = read('static/js/periodpick.js');
  const focusCalls = [...js.matchAll(/\.focus\(([^)]*)\)/g)];
  assert.ok(focusCalls.length > 0);
  for (const [, args] of focusCalls) assert.match(args, /preventScroll\s*:\s*true/);
});
