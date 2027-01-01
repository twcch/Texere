'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const mount = require('../static/js/studio-read-time.js');
const { countWords } = require('../static/js/form-assist.js');

function studio(value) {
  const label = { textContent: '' };
  const note = {
    hidden: true, querySelector: () => label,
    dataset: { defaultChars: '8000', text: '閱讀約 {n} 分鐘', hint: '正文', draftText: '預計閱讀 {n} 分鐘', draftHint: '預設' },
  };
  const focus = { hidden: true }, count = { dataset: {} }, editor = { hidden: true, value };
  const generating = { hidden: true }, meta = {};
  const nodes = {
    'studio-read-time': note, 'studio-focus-time': focus, 'content-editor-count': count,
    'content-editor': editor, 'gen-indicator': generating, 'chapter-meta': meta,
  };
  class Observer {
    constructor(callback) { this.callback = callback; }
    observe(node, options) {
      node.change = name => {
        if (options.childList || options.attributeFilter.includes(name)) this.callback();
      };
    }
  }
  let scans = 0;
  mount({ getElementById: id => nodes[id] }, text => { scans++; return countWords(text); }, Observer);
  return { note, label, focus, count, editor, generating, meta, scans: () => scans };
}

test('only a blank preview uses the configured chapter length, never an empty editor', () => {
  const s = studio('  \n　');
  assert.equal(s.label.textContent, '預計閱讀 20 分鐘');
  assert.equal(s.note.title, '預設');
  s.editor.hidden = false;
  s.count.dataset.words = '0';
  s.count.change('hidden');
  assert.equal(s.note.hidden, true);
  assert.equal(s.focus.hidden, true);
});

test('editing reuses formatted word counts and updates the focus bar without rescanning', () => {
  const s = studio('甲'.repeat(399) + '\n　🙂');
  assert.equal(s.label.textContent, '閱讀約 1 分鐘');
  assert.equal(s.note.title, '正文');
  s.editor.hidden = false;
  for (const [words, minutes] of [['401', 2], ['1,200', 3], ['1 201', 4]]) {
    s.count.dataset.words = words;
    s.count.change('data-words');
    assert.equal(s.label.textContent, '閱讀約 ' + minutes + ' 分鐘');
    assert.equal(s.focus.textContent, s.label.textContent);
  }
  assert.equal(s.scans(), 1);
});

test('generation suppresses the previous duration and server updates replace it with the retained text', () => {
  const s = studio('舊稿');
  s.generating.hidden = false;
  s.generating.change('hidden');
  assert.equal(s.note.hidden, true);
  s.editor.value = '新稿'.repeat(500);
  s.generating.hidden = true;
  s.generating.change('hidden');
  assert.equal(s.note.hidden, false);
  assert.equal(s.label.textContent, '閱讀約 3 分鐘');
  s.editor.value = '修訂稿';
  s.meta.change();
  assert.equal(s.label.textContent, '閱讀約 1 分鐘');
});
