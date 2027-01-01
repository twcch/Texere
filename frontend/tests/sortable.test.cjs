'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const http = require('../static/js/http.js');

function evaluate(name, context) {
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js', name), 'utf8'), context);
}

test('sortable passes the order captured at drag start, and can block drag during a save', () => {
  const handlers = {};
  function item(id) {
    const el = {
      id, classList: { add() {}, remove() {} },
      closest: () => el,
      getBoundingClientRect: () => ({ top: 0, height: 10 }),
    };
    return el;
  }
  const a = item('a'), b = item('b');
  let order = [a, b];
  let saving = false;
  let before;
  const container = {
    addEventListener: (type, callback) => { handlers[type] = callback; },
    querySelectorAll: () => order,
    insertBefore: () => { order = [b, a]; },
  };
  const window = {};
  evaluate('sortable.js', { window });
  window.makeSortable(container, '[data-item]', value => { before = value; }, { disabled: () => saving });
  const drag = { target: a, dataTransfer: { setData() {} }, preventDefault() {} };
  handlers.dragstart(drag);
  handlers.dragover({ ...drag, target: b, clientY: 9 });
  handlers.dragend();
  assert.deepEqual(Array.from(before, el => el.id), ['a', 'b']);
  assert.deepEqual(order.map(el => el.id), ['b', 'a']);
  saving = true;
  let blocked = false;
  handlers.dragstart({ ...drag, preventDefault: () => { blocked = true; } });
  assert.equal(blocked, true);
});

test('sort direction follows layout changes, ignoring a drop on the current side of the neighbour', () => {
  const window = {}, handlers = {}, insertions = [];
  const a = { classList: { add() {}, remove() {} }, closest: () => a };
  const b = {
    closest: () => b, previousElementSibling: a, nextSibling: null,
    getBoundingClientRect: () => ({ left: 100, width: 100, top: 0, height: 250 }),
  };
  const container = {
    addEventListener: (type, callback) => { handlers[type] = callback; },
    querySelectorAll: () => [a, b],
    insertBefore: (el, target) => insertions.push([el, target]),
  };
  evaluate('sortable.js', { window });
  let grid = false, drops = 0;
  window.makeSortable(container, '[data-item]', () => { drops++; }, { horizontal: () => grid });
  const drag = { target: a, dataTransfer: { setData() {} }, preventDefault() {} };
  for (const horizontal of [false, true]) {
    grid = horizontal;
    handlers.dragstart(drag);
    handlers.dragover({ ...drag, target: b, clientX: 180, clientY: 20 });
    handlers.dragend();
    assert.equal(drops, grid ? 1 : 0);
  }
  assert.deepEqual(insertions, [[a, null]]);
});

test('library restores the drag-start order for HTTP and network failures and unlocks dragging', async () => {
  for (const networkFailure of [false, true]) {
    const original = [1, 2, 3].map(id => ({ dataset: { bookItem: String(id) }, querySelector: () => null }));
    let order = [original[2], original[0], original[1]];
    let onDrop, options, settle;
    const hint = { textContent: 'default', classList: { toggle() {} } };
    const list = {
      dataset: { errorText: '儲存失敗' },
      addEventListener() {},
      querySelectorAll: () => order,
      appendChild(el) { order = order.filter(item => item !== el); order.push(el); },
    };
    const document = {
      querySelector(selector) {
        return selector === '[data-book-list]' ? list : selector === '[data-book-order-hint]' ? hint : null;
      },
      getElementById: () => null,
    };
    const window = {
      Texere: { http: { ...http, createClient: opts => http.createClient({ ...opts,
        fetch: () => new Promise((resolve, reject) => {
          settle = () => networkFailure ? reject(new TypeError('offline')) : resolve(new Response('{}', { status: 500 }));
        }),
      }) } },
      makeSortable(container, selector, callback, opts) { onDrop = callback; options = opts; },
    };
    evaluate('library.js', { window, document, clearTimeout() {}, setTimeout() {} });
    for (const layout of ['grid', 'list', 'compact', 'shelf']) {
      list.dataset.layout = layout;
      assert.equal(options.horizontal(), layout === 'grid' || layout === 'shelf');
    }
    onDrop(original);
    assert.equal(options.disabled(), true);
    settle();
    await new Promise(setImmediate);
    assert.deepEqual(order.map(el => el.dataset.bookItem), ['1', '2', '3']);
    assert.equal(options.disabled(), false);
    assert.equal(hint.textContent, '儲存失敗');
  }
});

function libraryHarness({ filtered = false, success = true } = {}) {
  const document = { body: {}, activeElement: null, getElementById: () => null };
  const original = [1, 2, 3].map(id => {
    const item = { dataset: { bookItem: String(id) } };
    for (const direction of ['up', 'down']) item[direction] = {
      dataset: { bookMove: direction }, disabled: false,
      closest: selector => selector === '[data-book-item]' ? item : item[direction],
      focus() { document.activeElement = this; },
    };
    item.querySelector = selector => selector.includes('"up"') ? item.up
      : selector.includes('"down"') ? item.down : !item.up.disabled ? item.up : item.down;
    return item;
  });
  let order = original.slice(), onClick, settle, sortable = 0;
  const requests = [];
  const list = {
    dataset: { orderingEnabled: String(!filtered), savedText: '存妥', savingText: '儲存中', errorText: '未存妥' },
    addEventListener(type, callback) { if (type === 'click') onClick = callback; },
    querySelectorAll: () => order,
    insertBefore(item, target) { order = order.filter(value => value !== item); order.splice(order.indexOf(target), 0, item); },
    appendChild(item) { order = order.filter(value => value !== item); order.push(item); },
  };
  const hint = { textContent: '排序提示', classList: { toggle() {} } };
  document.querySelector = selector => selector === '[data-book-list]' ? list
    : selector === '[data-book-order-hint]' ? hint : null;
  const window = {
    makeSortable() { sortable++; },
    Texere: { http: { ...http, createClient: opts => http.createClient({ ...opts,
      fetch(url, init) {
        requests.push({ url, ...JSON.parse(init.body) });
        return new Promise(resolve => { settle = () => resolve(new Response('{}', { status: success ? 200 : 500 })); });
      },
    }) } },
  };
  evaluate('library.js', { window, document, setTimeout() {}, clearTimeout() {} });
  return { original, document, requests, hint, get sortable() { return sortable; },
    ids: () => order.map(item => Number(item.dataset.bookItem)),
    click(button) { document.activeElement = button; if (onClick) onClick({ target: button }); },
    async settle() { settle(); await new Promise(setImmediate); },
  };
}

test('keyboard ordering saves the whole sequence, blocks repeat moves and preserves usable focus at boundaries', async () => {
  const page = libraryHarness();
  assert.equal(page.original[0].up.disabled, true);
  assert.equal(page.original[2].down.disabled, true);
  page.click(page.original[1].up);
  assert.deepEqual(page.ids(), [2, 1, 3]);
  assert.deepEqual(page.requests[0].ids, [2, 1, 3]);
  page.click(page.original[2].up);
  assert.equal(page.requests.length, 1);
  // Browsers can blur a focused control when disabled during saving.
  page.document.activeElement = page.document.body;
  await page.settle();
  assert.equal(page.original[1].up.disabled, true);
  assert.equal(page.document.activeElement, page.original[1].down);
  assert.equal(page.hint.textContent, '存妥');
});

test('a failed keyboard move restores every card and leaves an actionable error', async () => {
  const page = libraryHarness({ success: false });
  page.click(page.original[0].down);
  assert.deepEqual(page.ids(), [2, 1, 3]);
  await page.settle();
  assert.deepEqual(page.ids(), [1, 2, 3]);
  assert.equal(page.hint.textContent, '未存妥');
  assert.equal(page.original[0].down.disabled, false);
});

test('a filtered library cannot send a partial order even if a move event is injected', () => {
  const page = libraryHarness({ filtered: true });
  page.click(page.original[1].up);
  assert.equal(page.sortable, 0);
  assert.equal(page.requests.length, 0);
  assert.deepEqual(page.ids(), [1, 2, 3]);
});
