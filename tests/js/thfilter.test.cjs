// SMS records header filters: filter -> Back must leave every control usable, including the header
// controls that sit outside the <form> (form="recf"), and show the filters the page really used.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function control(name, value, tag = 'INPUT', type = 'text') {
  return { name, value, defaultValue: value, tagName: tag, type, disabled: false, dataset: {}, options: [] };
}

test('controls outside the form are switched back on and reset after Back', () => {
  const winEvents = {}, docEvents = {}, formEvents = {};
  const inside = control('date_range', '2026-12-15 00:00 - 2026-12-21 23:59');
  const headerText = control('destination', '');            // lives in a column header, outside the form
  const opt = (value, def) => ({ value, selected: def, defaultSelected: def });
  const headerSelect = { ...control('outcome', '', 'SELECT', 'select-one'), options: [opt('', true), opt('routed', false)] };
  const form = {
    elements: [inside, headerText, headerSelect],
    addEventListener: (k, fn) => { formEvents[k] = fn; },
    querySelectorAll: () => [inside],                       // only what is inside the <form> tag
  };
  const sandbox = {
    document: {
      querySelectorAll: () => [],
      getElementById: id => (id === 'recf' ? form : null),
      addEventListener: (k, fn) => { docEvents[k] = fn; },
    },
    addEventListener: (k, fn) => { winEvents[k] = fn; },
    innerWidth: 1200, innerHeight: 800,
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../static/js/thfilter.js'), 'utf8'), sandbox);

  // The person picks "Routed" in the Status header; the empty Destination box is left out of the link.
  headerSelect.options[1].selected = true; headerSelect.options[0].selected = false; headerSelect.value = 'routed';
  formEvents.submit();
  assert.equal(headerText.disabled, true);

  // Back: the page comes back from the browser's page cache.
  winEvents.pageshow({ persisted: true });
  assert.equal(headerText.disabled, false, 'header text box usable again');
  assert.equal(headerSelect.disabled, false);
  assert.equal(headerSelect.options[1].selected, false, 'shows the filter this page used, not the one picked before leaving');
  assert.equal(headerSelect.options[0].selected, true);
});
