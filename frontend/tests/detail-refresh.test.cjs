'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/js/detail-editor.js'), 'utf8');

function block(count) {
  const handlers = new Map();
  const rows = { children: [] };
  const add = { disabled: false };
  const node = {
    dataset: {},
    matches(selector) { return selector === '[data-detail-block]'; },
    querySelector(selector) {
      return { '[data-detail-rows]': rows, '[data-detail-add]': add }[selector] || null;
    },
    querySelectorAll(selector) {
      return selector === '[data-detail-value]' ? rows.children.map(row => row.value) : [];
    },
    addEventListener(type, callback) {
      handlers.set(type, [...(handlers.get(type) || []), callback]);
    },
    replace(count) {
      rows.children = Array.from({ length: count }, (_, index) => ({
        value: { style: {}, scrollHeight: 45 + index, value: 'AI 補完內容 ' + index },
      }));
    },
    rows, add, handlers,
  };
  node.replace(count);
  return node;
}

function container(blocks) {
  return {
    querySelectorAll(selector) {
      if (selector === '[data-detail-block]') return blocks;
      if (selector === '[data-detail-value]') return blocks.flatMap(item => item.querySelectorAll(selector));
      return [];
    },
  };
}

function editor(blocks) {
  const document = container(blocks);
  const window = { document };
  vm.runInNewContext(source, { window });
  const saves = [];
  const result = window.Texere.details.createEditor({
    document, limits: { rows: 40, label: 40 }, texts: {},
    debounce(key, save) { save(); },
  });
  blocks.forEach((item, index) => {
    result.bind({ block: item, key: 'entity-' + index, save: rows => saves.push(rows) });
  });
  return { editor: result, saves };
}

test('AI replacing 40 details with fewer rows re-enables adding without rebinding or saving', () => {
  const fields = block(40);
  const page = editor([fields]);
  assert.equal(fields.add.disabled, true);
  fields.replace(2);
  page.editor.regrow(fields);
  assert.equal(fields.add.disabled, false);
  assert.deepEqual(fields.rows.children.map(row => row.value.style.height), ['45px', '46px']);
  assert.equal(fields.handlers.get('input').length, 1);
  assert.equal(fields.handlers.get('click').length, 1);
  assert.deepEqual(page.saves, []);
});

test('AI replacement reaching the row limit disables adding using the current rows', () => {
  const fields = block(2);
  const page = editor([fields]);
  assert.equal(fields.add.disabled, false);
  fields.replace(40);
  page.editor.regrow(fields);
  assert.equal(fields.add.disabled, true);
  fields.replace(41);
  page.editor.regrow(fields);
  assert.equal(fields.add.disabled, true);
});

test('refreshing one entity form leaves other forms unchanged and document refresh updates all', () => {
  const first = block(40), second = block(2);
  const page = editor([first, second]);
  first.replace(2);
  second.replace(40);
  page.editor.regrow(container([first]));
  assert.equal(first.add.disabled, false);
  assert.equal(second.add.disabled, false);
  assert.equal(second.rows.children[0].value.style.height, undefined);
  page.editor.regrow();
  assert.equal(first.add.disabled, false);
  assert.equal(second.add.disabled, true);
  assert.equal(second.rows.children[0].value.style.height, '45px');
});

test('refresh can update an unbound replacement block without installing listeners', () => {
  const fields = block(40);
  const page = editor([]);
  page.editor.regrow(fields);
  assert.equal(fields.add.disabled, true);
  assert.equal(fields.dataset.detailBound, undefined);
  assert.equal(fields.handlers.size, 0);
  assert.deepEqual(page.saves, []);
});

test('a removed detail row can be restored in place for ten seconds and is saved again', () => {
  const rowList = [];
  const timers = [];
  function fakeElement() {
    const listeners = new Map();
    return {
      children: [], attributes: {}, hidden: false, textContent: '',
      appendChild(child) { this.children.push(child); },
      setAttribute(name, value) { this.attributes[name] = value; },
      addEventListener(type, fn) { listeners.set(type, fn); },
      click() { listeners.get('click')(); },
    };
  }
  function row(label) {
    const labelInput = { value: label, focused: false, focus() { this.focused = true; } };
    const value = { value: label + '的內容', style: {}, scrollHeight: 30 };
    const item = {
      labelInput, value,
      remove() { rowList.splice(rowList.indexOf(item), 1); },
      get nextElementSibling() { return rowList[rowList.indexOf(item) + 1] || null; },
      get previousElementSibling() { return rowList[rowList.indexOf(item) - 1] || null; },
      querySelector(selector) {
        return { '[data-detail-label-input]': labelInput, '[data-detail-value]': value }[selector] || null;
      },
    };
    return item;
  }
  rowList.push(row('動機'), row('弱點'), row('口頭禪'));
  let undoBar = null;
  const rows = {
    get children() { return rowList; },
    insertBefore(item, before) { rowList.splice(before ? rowList.indexOf(before) : rowList.length, 0, item); },
    insertAdjacentElement(position, element) { undoBar = element; },
  };
  const handlers = new Map();
  const add = { disabled: false, focus() {} };
  const blockNode = {
    dataset: {},
    querySelector(selector) { return { '[data-detail-rows]': rows, '[data-detail-add]': add }[selector] || null; },
    querySelectorAll(selector) {
      if (selector === '[data-detail-row]') return rowList.slice();
      if (selector === '[data-detail-value]') return rowList.map(item => item.value);
      return [];
    },
    addEventListener(type, callback) { handlers.set(type, callback); },
  };
  const document = { createElement: () => fakeElement(), querySelectorAll: () => [] };
  const window = { document };
  vm.runInNewContext(source, { window, setTimeout(fn, delay) { timers.push({ fn, delay }); return timers.length; }, clearTimeout() {} });
  const saves = [];
  const editor = window.Texere.details.createEditor({
    document, limits: { rows: 40, label: 40 }, texts: {}, debounce(key, save) { save(); },
    undoTexts: { removed: '已移除一個細項。', undo: '復原' },
  });
  editor.bind({ block: blockNode, key: 'global-details', save: rows => saves.push(Array.from(rows, r => r.label)) });
  const removed = rowList[1];
  const removeButton = { closest: selector => (selector === '[data-detail-remove]' ? removeButton
    : selector === '[data-detail-row]' ? removed : null) };
  handlers.get('click')({ target: removeButton });
  assert.deepEqual(saves, [['動機', '口頭禪']]);
  assert.equal(undoBar.hidden, false);
  assert.equal(undoBar.attributes.role, 'status');
  assert.equal(timers[0].delay, 10000);
  undoBar.children[1].click();
  assert.deepEqual(rowList.map(item => item.labelInput.value), ['動機', '弱點', '口頭禪'], 'the row returns to its original position');
  assert.deepEqual(saves[1], ['動機', '弱點', '口頭禪']);
  assert.equal(removed.labelInput.focused, true);
  assert.equal(undoBar.hidden, true);
});

test('an over-limit detail value keeps the whole block unsent and reports the field', () => {
  const fields = block(2);
  const document = container([fields]);
  const window = { document };
  vm.runInNewContext(source, { window });
  const saves = [], invalid = [], valid = [];
  const editor = window.Texere.details.createEditor({
    document, limits: { rows: 40, label: 40, value: 12 }, texts: {},
    debounce(key, save) { save(); },
    onInvalid: (key, field) => invalid.push([key, field.value]), onValid: key => valid.push(key),
  });
  editor.bind({ block: fields, key: 'chapter-details', save: rows => saves.push(rows) });
  fields.rows.children[0].value.value = '這一段細項內容超過了十二個字';
  fields.handlers.get('input')[0]({ target: { style: {}, scrollHeight: 30, hasAttribute: name => name === 'data-detail-value' } });
  assert.deepEqual(saves, []);
  assert.deepEqual(invalid, [['chapter-details', '這一段細項內容超過了十二個字']]);
  fields.rows.children[0].value.value = '短內容';
  fields.handlers.get('input')[0]({ target: { style: {}, scrollHeight: 30, hasAttribute: name => name === 'data-detail-value' } });
  assert.deepEqual(valid, ['chapter-details']);
});
