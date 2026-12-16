'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

function harness(save) {
  class Node {
    constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.handlers = {}; this._value = ''; this._text = ''; }
    appendChild(child) { if (child.parentNode) child.parentNode.children = child.parentNode.children.filter(x => x !== child); this.children.push(child); child.parentNode = this; return child; }
    insertBefore(child, target) { if (child.parentNode) child.parentNode.children = child.parentNode.children.filter(x => x !== child); const i = this.children.indexOf(target); this.children.splice(i < 0 ? this.children.length : i, 0, child); child.parentNode = this; }
    get nextSibling() { return this.parentNode.children[this.parentNode.children.indexOf(this) + 1] || null; }
    querySelectorAll() { return this.children; }
    setAttribute(k, v) { this.attrs[k] = v; }
    addEventListener(k, cb) { this.handlers[k] = cb; }
    set textContent(v) { this._text = v; this.children = []; }
    get textContent() { return this._text; }
    set value(v) { this._value = String(v); }
    get value() { return this.children.some(x => x.value === this._value) ? this._value : this.children[0]?.value || this._value; }
    get selectedIndex() { return this.children.findIndex(x => x.value === this.value); }
  }
  let drop, dragOptions, observer;
  const window = { makeSortable(list, selector, callback, opts) { drop = callback; dragOptions = opts; } };
  const context = { window, document: { createElement: tag => new Node(tag) }, MutationObserver: class { constructor(cb) { observer = cb; } observe() {} } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/studio-accessibility.js'), 'utf8'), context);
  const parent = new Node('div'), list = new Node('nav'); parent.appendChild(list);
  [1, 2, 3].forEach(id => { const item = new Node('a'); item.itemId = String(id); list.appendChild(item); });
  const before = [...list.children]; let error;
  window.Texere.studioAccessibility.bindOrder(list, '[item]', save, {
    id: el => el.itemId, name: el => 'item-' + el.itemId, label: 'select', up: 'up', down: 'down',
    saving: 'saving', saved: 'saved', failed: 'restored', error: e => { error = e; },
  });
  const [label, select, up, down, status] = parent.children[0].children;
  return { Node, window, list, before, label, select, up, down, status, drop: x => drop(x), locked: () => dragOptions.disabled(), observe: () => observer(), error: () => error };
}
const tick = () => new Promise(resolve => setImmediate(resolve));

test('single-point and keyboard-native controls move, save once, and keep selection', async () => {
  let ids, resolve;
  const h = harness(items => { ids = items.map(el => el.itemId); return new Promise(r => { resolve = r; }); });
  assert.equal(h.label.htmlFor, h.select.id);
  h.select.value = '2'; h.select.handlers.change();
  h.up.handlers.click();
  assert.equal(h.locked(), true);
  h.down.handlers.click();
  await tick();
  assert.deepEqual(Array.from(ids), ['2', '1', '3']);
  resolve(); await tick();
  assert.equal(h.status.textContent, 'saved');
  assert.equal(h.select.value, '2');
  assert.equal(h.up.attrs['aria-disabled'], 'true');
  assert.equal(h.locked(), false);
});

test('HTTP and network rejections restore original order for buttons and dragging', async () => {
  for (const dragging of [false, true]) {
    const failure = new Error('offline');
    const h = harness(() => Promise.reject(failure));
    if (dragging) { h.list.appendChild(h.before[0]); h.drop(h.before); }
    else { h.select.value = '2'; h.up.handlers.click(); }
    await tick();
    assert.deepEqual(h.list.children, h.before);
    assert.equal(h.status.textContent, 'restored');
    assert.equal(h.error(), failure);
    assert.equal(h.locked(), false);
  }
});

test('new items refresh options and empty lists disable selection', () => {
  const h = harness(() => Promise.resolve());
  const item = new h.Node('button'); item.itemId = '4'; h.list.appendChild(item); h.observe();
  assert.equal(h.select.children.length, 4);
  h.list.children = []; h.observe();
  assert.equal(h.select.disabled, true);
});

test('initial and newly cloned entity fields get distinct visible labels', () => {
  const h = harness(() => Promise.resolve());
  for (const prefix of ['character-1', 'character-2', 'prop-1']) {
    const label = {}, input = { dataset: { field: 'name' } };
    const form = { querySelectorAll: () => [{ querySelector: s => s === 'label' ? label : input }] };
    h.window.Texere.studioAccessibility.bindLabels(form, prefix);
    assert.equal(label.htmlFor, prefix + '-name');
    assert.equal(input.id, label.htmlFor);
  }
});
